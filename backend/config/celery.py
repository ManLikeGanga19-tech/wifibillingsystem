import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

app = Celery("wifi_billing")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Heartbeats for every scheduled job + a log of crashed tasks (System Health > Jobs).
import apps.core.jobs  # noqa: E402,F401
