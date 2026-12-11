"""Background job heartbeats: is the scheduler alive, and is every scheduled job running?

Sweeps, invoicing, reconciliation, suspensions and automatic payouts all run on Celery beat.
If beat dies, or a job crashes on every run, nothing errors in front of anyone: the work
just stops. These Celery signal handlers record, per scheduled task, when it last started,
succeeded and failed (JobStatus), and log EVERY crashed task (JobFailure). The platform
reads that in System Health to answer "is it running, and did it work?" without a shell.

Recording must never break the task it watches: every handler swallows its own errors.
"""

import logging
import random
import time
from datetime import timedelta

from celery.signals import task_failure, task_postrun, task_prerun
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

#: The scheduler counts as alive if ANY scheduled job started this recently. The fastest
#: jobs run every 20-30s, so a few minutes of silence means beat is down.
SCHEDULER_SILENT_AFTER = timedelta(minutes=3)
FAILURE_RETENTION_DAYS = 30

_started: dict[str, float] = {}


def scheduled_tasks() -> dict[str, dict]:
    """task name -> {"name": beat entry name, "schedule": the schedule}."""
    out = {}
    for name, entry in (getattr(settings, "CELERY_BEAT_SCHEDULE", {}) or {}).items():
        out[entry["task"]] = {"name": name, "schedule": entry["schedule"]}
    return out


def _task_name(sender) -> str:
    return getattr(sender, "name", "") or str(sender or "")


@task_prerun.connect(weak=False)
def _on_prerun(sender=None, task_id=None, **kw):
    try:
        name = _task_name(sender)
        if task_id:
            _started[task_id] = time.monotonic()
        if name not in scheduled_tasks():
            return
        from .models import JobStatus

        row, _ = JobStatus.objects.get_or_create(task=name)
        JobStatus.objects.filter(pk=row.pk).update(last_started_at=timezone.now())
    except Exception:  # noqa: BLE001 - never break the task being watched
        logger.debug("job heartbeat (start) not recorded", exc_info=True)


@task_postrun.connect(weak=False)
def _on_postrun(sender=None, task_id=None, state=None, **kw):
    try:
        began = _started.pop(task_id, None)
        name = _task_name(sender)
        if name not in scheduled_tasks() or state != "SUCCESS":
            return
        from django.db.models import F

        from .models import JobStatus

        ms = int((time.monotonic() - began) * 1000) if began else None
        JobStatus.objects.filter(task=name).update(
            last_succeeded_at=timezone.now(), last_duration_ms=ms, runs=F("runs") + 1
        )
    except Exception:  # noqa: BLE001
        logger.debug("job heartbeat (success) not recorded", exc_info=True)


@task_failure.connect(weak=False)
def _on_failure(sender=None, task_id=None, exception=None, args=None, kwargs=None,
                einfo=None, **kw):
    try:
        from django.db.models import F

        from .models import JobFailure, JobStatus

        name = _task_name(sender)
        error = f"{type(exception).__name__}: {exception}"[:500]
        JobFailure.objects.create(
            task=name, task_id=str(task_id or "")[:100],
            args=repr((args or (), kwargs or {}))[:300], error=error,
            traceback=str(einfo or "")[-8000:],
        )
        if name in scheduled_tasks():
            JobStatus.objects.filter(task=name).update(
                last_failed_at=timezone.now(), last_error=error, failures=F("failures") + 1
            )
        if random.random() < 0.02:  # occasional, cheap pruning
            JobFailure.objects.filter(
                failed_at__lt=timezone.now() - timedelta(days=FAILURE_RETENTION_DAYS)
            ).delete()
    except Exception:  # noqa: BLE001
        logger.debug("job failure not recorded", exc_info=True)


# ---- reading it back ---------------------------------------------------------------


def _as_schedule(s):
    from celery.schedules import schedule

    if hasattr(s, "remaining_estimate"):
        return s
    if isinstance(s, timedelta):
        return schedule(s)
    return schedule(timedelta(seconds=float(s)))


def _describe(s) -> str:
    if hasattr(s, "remaining_estimate") and not hasattr(s, "run_every"):
        return f"cron {s._orig_minute} {s._orig_hour} {s._orig_day_of_month} " \
               f"{s._orig_month_of_year} {s._orig_day_of_week}"
    seconds = _as_schedule(s).run_every.total_seconds()
    if seconds < 120:
        return f"every {int(seconds)}s"
    if seconds < 7200:
        return f"every {int(seconds // 60)} min"
    return f"every {seconds / 3600:g} h"


def _app_tz():
    from config.celery import app

    return app.timezone


def job_report(now=None) -> dict:
    """Every scheduled job with its state: ok / failing / overdue / never; plus whether the
    scheduler itself is alive. The worst state decides the headline."""
    from .models import JobStatus

    now = now or timezone.now()
    rows = {r.task: r for r in JobStatus.objects.all()}
    jobs = []
    for task, info in sorted(scheduled_tasks().items(), key=lambda kv: kv[1]["name"]):
        sched = _as_schedule(info["schedule"])
        r = rows.get(task)
        last = r.last_started_at if r else None
        state, next_due, period = "never", None, None
        if last:
            # Crontab reads the HOUR of the datetime it is given, so hand it the scheduler's
            # own zone (as beat does); a UTC timestamp would put every cron 3 hours out.
            remaining = sched.remaining_estimate(last.astimezone(_app_tz()))
            # Celery computes this against its own clock a few ms later: round to the second
            # so 06:30 doesn't read as 06:29.
            next_due = (now + remaining + timedelta(milliseconds=500)).replace(microsecond=0)
            period = (next_due - last).total_seconds()
            grace = max(300.0, period * 0.25)
            failing = r.last_failed_at and (
                not r.last_succeeded_at or r.last_failed_at > r.last_succeeded_at
            )
            if failing:
                state = "failing"
            elif (now - next_due).total_seconds() > grace:
                state = "overdue"
            else:
                state = "ok"
        jobs.append({
            "task": task,
            "name": info["name"],
            "schedule": _describe(info["schedule"]),
            "state": state,
            "last_started_at": last,
            "last_succeeded_at": r.last_succeeded_at if r else None,
            "last_failed_at": r.last_failed_at if r else None,
            "last_error": r.last_error if r else "",
            "last_duration_ms": r.last_duration_ms if r else None,
            "next_due_at": next_due,
            "runs": r.runs if r else 0,
            "failures": r.failures if r else 0,
            "period_seconds": period,
        })
    starts = [r.last_started_at for r in rows.values()
              if r.last_started_at and r.task in scheduled_tasks()]
    last_beat = max(starts) if starts else None
    alive = bool(last_beat and now - last_beat <= SCHEDULER_SILENT_AFTER)
    return {
        "scheduler": {"alive": alive, "last_activity_at": last_beat},
        "jobs": jobs,
        "counts": {s: sum(1 for j in jobs if j["state"] == s)
                   for s in ("ok", "failing", "overdue", "never")},
    }


def run_now(task: str):
    """Queue one scheduled job immediately. Only names in the beat schedule: this is not a
    way to run arbitrary code."""
    if task not in scheduled_tasks():
        raise ValueError("Not a scheduled job.")
    from config.celery import app

    return app.send_task(task)
