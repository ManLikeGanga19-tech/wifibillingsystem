"""System Health > Background jobs: is the scheduler alive, is every scheduled job running?

A dead scheduler (or a job crashing every run) errors in front of nobody: the work just
stops. These tests hold that it is SEEN: heartbeats per scheduled job, a log of every
crashed task, overdue/failing states, a red health board, and an owner-only "run now"
that can only run jobs that are in the schedule.
"""

from datetime import timedelta
from unittest import mock

import pytest
from celery import shared_task
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Role
from apps.core.jobs import job_report
from apps.core.models import AuditLog, JobFailure, JobStatus

from .factories import OperatorFactory, UserFactory

pytestmark = pytest.mark.django_db

OK_TASK = "tests.jobs.ok_job"
BAD_TASK = "tests.jobs.bad_job"


@shared_task(name=OK_TASK)
def ok_job():
    return "done"


@shared_task(name=BAD_TASK)
def bad_job(x=1):
    raise RuntimeError("router API refused the login")


@pytest.fixture(autouse=True)
def schedule(settings):
    settings.CELERY_BEAT_SCHEDULE = {
        "fast-sweep": {"task": OK_TASK, "schedule": 60.0},
        "nightly-bad": {"task": BAD_TASK, "schedule": 3600.0},
    }


def crash(**kwargs):
    # throw=False: behave like a real worker (test settings re-raise eagerly, which skips
    # Celery's failure signal).
    assert bad_job.apply(kwargs=kwargs, throw=False).failed()


def job(task):
    return next(j for j in job_report()["jobs"] if j["task"] == task)


def api(user):
    c = APIClient()
    c.force_authenticate(user)
    return c


def staff(role=Role.PLATFORM_SUPPORT):
    return UserFactory(operator=None, is_staff=True, role=role)


class TestHeartbeats:
    def test_a_successful_scheduled_run_is_recorded(self):
        ok_job.apply()
        row = JobStatus.objects.get(task=OK_TASK)
        assert row.last_started_at and row.last_succeeded_at and row.runs == 1
        assert row.last_duration_ms is not None
        assert job(OK_TASK)["state"] == "ok"
        assert job_report()["scheduler"]["alive"] is True

    def test_a_crash_is_logged_and_the_job_reads_failing(self):
        crash(x=7)
        f = JobFailure.objects.get(task=BAD_TASK)
        assert "RuntimeError: router API refused the login" == f.error
        assert "x" in f.args and "RuntimeError" in f.traceback
        j = job(BAD_TASK)
        assert j["state"] == "failing" and "refused" in j["last_error"]
        assert j["failures"] == 1

    def test_a_later_success_clears_failing(self):
        crash()
        JobStatus.objects.filter(task=BAD_TASK).update(
            last_failed_at=timezone.now() - timedelta(minutes=5),
            last_succeeded_at=timezone.now(),
        )
        assert job(BAD_TASK)["state"] == "ok"

    def test_unscheduled_tasks_are_not_tracked_but_their_crashes_are_logged(self, settings):
        settings.CELERY_BEAT_SCHEDULE = {}
        ok_job.apply()
        crash()
        assert not JobStatus.objects.exists()
        assert JobFailure.objects.filter(task=BAD_TASK).count() == 1

    def test_recording_never_breaks_the_task(self):
        with mock.patch.object(JobStatus.objects, "get_or_create", side_effect=RuntimeError):
            assert ok_job.apply().get() == "done"


class TestStates:
    def test_never_ran(self):
        assert job(OK_TASK)["state"] == "never"
        report = job_report()
        assert report["scheduler"]["alive"] is False and report["counts"]["never"] == 2

    def test_overdue_and_a_silent_scheduler(self):
        ok_job.apply()
        old = timezone.now() - timedelta(minutes=30)
        JobStatus.objects.filter(task=OK_TASK).update(last_started_at=old,
                                                      last_succeeded_at=old)
        assert job(OK_TASK)["state"] == "overdue"
        assert job_report()["scheduler"]["alive"] is False

    def test_a_job_within_its_window_is_ok(self):
        ok_job.apply()
        JobStatus.objects.filter(task=BAD_TASK).delete()
        hour_job_started = timezone.now() - timedelta(minutes=50)
        JobStatus.objects.create(task=BAD_TASK, last_started_at=hour_job_started,
                                 last_succeeded_at=hour_job_started)
        assert job(BAD_TASK)["state"] == "ok"


class TestHealthBoard:
    def test_a_dead_scheduler_turns_health_red(self):
        resp = api(staff()).get("/api/v1/platform/health/")
        checks = {c["key"]: c for c in resp.data["checks"]}
        assert checks["scheduler"]["state"] == "crit"
        assert "STOPPED" in checks["scheduler"]["detail"]
        assert resp.data["status"] == "crit"

    def test_a_failing_job_is_critical(self):
        ok_job.apply()
        crash()
        checks = {c["key"]: c for c in
                  api(staff()).get("/api/v1/platform/health/").data["checks"]}
        assert checks["scheduler"]["state"] == "ok"
        assert checks["jobs_unhealthy"]["state"] == "crit"
        assert checks["jobs_unhealthy"]["value"] == 1


class TestApi:
    def test_staff_read_isps_cannot(self):
        crash()
        isp = UserFactory(operator=OperatorFactory(slug="jobs-isp"), is_staff=True,
                          role=Role.TENANT_OWNER)
        assert api(isp).get("/api/v1/platform/jobs/").status_code == 403
        resp = api(staff()).get("/api/v1/platform/jobs/")
        assert resp.status_code == 200
        assert {j["task"] for j in resp.data["jobs"]} == {OK_TASK, BAD_TASK}
        assert resp.data["failures"][0]["task"] == BAD_TASK
        assert resp.data["failures_24h"] == 1
        filtered = api(staff()).get(f"/api/v1/platform/jobs/?task={OK_TASK}")
        assert filtered.data["failures"] == []

    def test_run_now_is_owner_only_audited_and_schedule_only(self):
        url = "/api/v1/platform/jobs/run/"
        assert api(staff()).post(url, {"task": OK_TASK}, format="json").status_code == 403
        owner = staff(Role.PLATFORM_OWNER)
        with mock.patch("config.celery.app.send_task") as send:
            send.return_value = mock.Mock(id="abc")
            bad = api(owner).post(url, {"task": "apps.anything.delete_everything"},
                                  format="json")
            assert bad.status_code == 400 and not send.called
            resp = api(owner).post(url, {"task": OK_TASK}, format="json")
        assert resp.status_code == 200 and resp.data["queued"] == OK_TASK
        send.assert_called_once_with(OK_TASK)
        assert AuditLog.objects.filter(action="platform_job_run").exists()


def test_schedules_run_on_nairobi_time(settings):
    """Crontab hours in CELERY_BEAT_SCHEDULE are written as Nairobi time. Unset, Celery
    reads them as UTC and every job runs 3 hours late."""
    from config.celery import app

    assert settings.CELERY_TIMEZONE == settings.TIME_ZONE == "Africa/Nairobi"
    assert str(app.conf.timezone) == "Africa/Nairobi"


def test_cron_next_run_is_read_in_nairobi_time(settings):
    from zoneinfo import ZoneInfo

    from celery.schedules import crontab

    settings.CELERY_BEAT_SCHEDULE = {"morning": {"task": OK_TASK,
                                                 "schedule": crontab(minute=30, hour=6)}}
    nbo = ZoneInfo("Africa/Nairobi")
    last = timezone.now().astimezone(nbo).replace(hour=6, minute=30, second=0,
                                                  microsecond=0) - timedelta(days=1)
    JobStatus.objects.create(task=OK_TASK, last_started_at=last, last_succeeded_at=last)
    due = job(OK_TASK)["next_due_at"].astimezone(nbo)
    assert (due.hour, due.minute) == (6, 30)
