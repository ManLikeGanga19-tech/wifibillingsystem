"""Tell the platform team when an ISP joins or goes live.

ISPs sign themselves up and activate themselves (settlement account set = live), with
no human in the loop. That is the point of the product, but it also means the team can
miss a new customer entirely. These emails close that gap so someone can follow up
while the ISP is still setting up.

Recipients come from PLATFORM_ALERT_EMAILS (comma-separated). Unset = no emails.
Sending happens in a Celery task after the transaction commits, so a slow or failing
mail provider can never block or roll back a signup or an activation.
"""

import logging

from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

PLATFORM_CONSOLE_URL = "https://admin.wifios.co.ke"


def recipients() -> list[str]:
    raw = getattr(settings, "PLATFORM_ALERT_EMAILS", "") or ""
    return [e.strip() for e in raw.split(",") if e.strip()]


def _dispatch(subject: str, body: str) -> None:
    """Hand the email to Celery. If the broker is down this must NOT raise: it runs
    inside on_commit of a signup or an activation, and the ISP would see an error for
    something that already succeeded. Log and move on."""
    from apps.notifications.tasks import send_platform_alert

    try:
        send_platform_alert.delay(subject, body)
    except Exception:
        logger.exception("Could not queue platform alert %r", subject)


def _queue(subject: str, body: str) -> None:
    if not recipients():
        return
    transaction.on_commit(lambda: _dispatch(subject, body))


def _owner(operator):
    from apps.accounts.models import Role, User

    return (
        User.objects.filter(operator=operator, role=Role.TENANT_OWNER)
        .order_by("date_joined", "pk")
        .first()
    )


def _details(operator) -> str:
    # The owner's LOGIN phone/email, not operator.contact_*: those are editable from
    # Settings and may drift. Contact fields are shown too when they differ.
    owner = _owner(operator)
    name = (owner.name if owner else "") or operator.owner_name or "-"
    phone = (owner.phone if owner else "") or operator.contact_phone or "-"
    email = (owner.email if owner else "") or operator.contact_email or "-"
    signed_up = timezone.localtime(operator.created_at).strftime("%d %b %Y, %H:%M EAT")
    lines = [
        f"    ISP:        {operator.name}",
        f"    Console:    https://{operator.slug}.wifios.co.ke",
        f"    Owner:      {name}",
        f"    Phone:      {phone}",
        f"    Email:      {email}",
    ]
    if operator.contact_phone and operator.contact_phone != phone:
        lines.append(f"    Contact ph: {operator.contact_phone}")
    if operator.contact_email and operator.contact_email.lower() != email.lower():
        lines.append(f"    Contact em: {operator.contact_email}")
    lines.append(f"    Signed up:  {signed_up}")
    if getattr(operator, "county", ""):
        lines.append(f"    County:     {operator.county}")
    if getattr(operator, "referral_source", ""):
        lines.append(f"    Heard via:  {operator.referral_source}")
    return "\n".join(lines)


def isp_signed_up(operator) -> None:
    _queue(
        f"New ISP signed up: {operator.name}",
        "A new ISP has just signed up on WIFI.OS.\n\n"
        f"{_details(operator)}\n\n"
        "They are not live yet. They go live as soon as they add a payout account.\n\n"
        f"Open their profile in Platform Control: {PLATFORM_CONSOLE_URL}/#/tenants\n\n"
        "- WIFI.OS",
    )


def isp_went_live(operator, *, reason: str = "") -> None:
    trial = operator.trial_ends_at.isoformat() if operator.trial_ends_at else "-"
    _queue(
        f"ISP is live: {operator.name}",
        "An ISP has just gone live on WIFI.OS and can now take payments.\n\n"
        f"{_details(operator)}\n"
        f"    Trial ends: {trial}\n"
        f"    Why:        {reason or '-'}\n\n"
        "A good moment to check in: help them connect their first router and "
        "make their first sale.\n\n"
        f"Open their profile in Platform Control: {PLATFORM_CONSOLE_URL}/#/tenants\n\n"
        "- WIFI.OS",
    )
