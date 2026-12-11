from celery import shared_task


@shared_task
def send_password_reset_email(user_id: int, link: str) -> None:
    """Sent from a worker so the reset endpoint answers in the same time whether or not
    the account exists."""
    from .models import User
    from .password_reset import send_mail_safely

    user = User.objects.filter(pk=user_id).first()
    if user is None or not user.email:
        return
    send_mail_safely(
        "Reset your WIFI.OS password",
        f"Hi {user.name or 'there'},\n\n"
        "Someone (hopefully you) asked to reset the password for your WIFI.OS console. "
        "Open this link within 30 minutes to choose a new one:\n\n"
        f"    {link}\n\n"
        "The link works once. If you didn't ask for this, ignore this email: your "
        "password stays as it is.\n\n"
        "— WIFI.OS",
        user.email,
    )


@shared_task
def prune_login_attempts() -> int:
    from .login_audit import prune

    return prune()
