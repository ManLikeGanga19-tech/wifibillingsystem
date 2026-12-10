"""Tell the platform team when an ISP onboards.

Signup is self-serve and activation is automatic (an ISP goes live the moment it
adds a settlement account), so nobody at the platform sees a new tenant arrive
unless something tells them. This is that something: a short internal email so a
person can follow up on how the ISP's first days are going.

Two moments are worth a follow-up, and each sends one email:

* SIGNED_UP: the wizard finished and the ISP has a console (status PENDING).
* WENT_LIVE: the ISP added a settlement account and was activated for the first
  time, so it can now take payments.

Rules:

* Off unless PLATFORM_ONBOARDING_ALERT_EMAILS is set (comma-separated).
* Sent from Celery after the transaction commits, never inside the request.
* Never breaks signup or activation: a broker or SMTP failure is logged and dropped.
"""

import logging

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction as db_transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

SIGNED_UP = "signed_up"
WENT_LIVE = "went_live"
EVENTS = {SIGNED_UP, WENT_LIVE}


def alert_recipients() -> list[str]:
    raw = getattr(settings, "PLATFORM_ONBOARDING_ALERT_EMAILS", "") or ""
    return [a.strip() for a in raw.split(",") if a.strip()]


def queue_onboarding_alert(operator_id: int, event: str) -> None:
    """Schedule the alert for after commit. Safe to call from any request path."""
    if event not in EVENTS or not alert_recipients():
        return

    def _enqueue():
        try:
            send_onboarding_alert.delay(operator_id, event)
        except Exception:
            # Broker down must not surface as a failed signup.
            logger.exception("Could not queue onboarding alert (%s, op=%s)", event, operator_id)

    db_transaction.on_commit(_enqueue)


def _fmt(dt) -> str:
    if not dt:
        return "-"
    return timezone.localtime(dt).strftime("%d %b %Y, %H:%M %Z")


def build_alert(operator, event: str) -> tuple[str, str]:
    from apps.accounts.models import User

    from .models import SignupApplication

    owner = (
        User.objects.filter(operator=operator).order_by("id").first()
    )
    draft = SignupApplication.objects.filter(operator=operator).first()
    signed_up_at = (draft.tos_accepted_at if draft else None) or operator.created_at

    admin_url = getattr(settings, "PLATFORM_ADMIN_URL", "https://admin.wifios.co.ke").rstrip("/")
    console = f"https://{operator.slug}.wifios.co.ke"

    if event == WENT_LIVE:
        subject = f"[WIFI.OS] ISP went live: {operator.name}"
        lead = (
            f"{operator.name} added a settlement account and is now live. "
            "It can take customer payments from now on."
        )
    else:
        subject = f"[WIFI.OS] New ISP signed up: {operator.name}"
        lead = (
            f"{operator.name} just completed signup. It has a console but cannot "
            "take payments until it adds a settlement account."
        )

    lines = [
        lead,
        "",
        f"ISP:           {operator.name}",
        f"Subdomain:     {console}",
        f"Owner:         {operator.owner_name or (owner.name if owner else '-')}",
        f"Email:         {(owner.email if owner else '') or operator.contact_email or '-'}",
        f"Phone:         {(owner.phone if owner else '') or operator.contact_phone or '-'}",
        f"County:        {operator.county or '-'}",
        f"Heard about:   {operator.referral_source or '-'}",
        f"Signed up:     {_fmt(signed_up_at)}",
        f"Status:        {operator.get_status_display()}",
    ]
    if event == WENT_LIVE:
        lines += [
            f"Went live:     {_fmt(operator.approved_at)}",
            f"Trial ends:    {operator.trial_ends_at or '-'}",
        ]
    lines += [
        "",
        f"Open in Platform Control: {admin_url}/#/tenants",
        "",
        "This is an internal notification. Reply-all is not monitored.",
    ]
    return subject, "\n".join(lines)


@shared_task(ignore_result=True)
def send_onboarding_alert(operator_id: int, event: str) -> None:
    from apps.core.models import Operator

    to = alert_recipients()
    if not to:
        return
    try:
        operator = Operator.objects.get(pk=operator_id)
        subject, body = build_alert(operator, event)
        send_mail(
            subject,
            body,
            getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@wifios.co.ke"),
            to,
            fail_silently=False,
        )
    except Exception:
        logger.exception("Onboarding alert failed (%s, op=%s)", event, operator_id)
