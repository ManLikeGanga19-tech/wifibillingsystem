"""Find — and optionally reset — every login still using a password that is printed in
this repository (seed scripts, README, test fixtures).

Those passwords are public: anyone who has seen the repo can sign in with them. A
production database that was ever seeded (or copied from dev) carries them forward
silently, because nothing ever asks the owner to change them (audit 2026-11-16).

    python manage.py reset_seed_passwords            # report only, changes nothing
    python manage.py reset_seed_passwords --apply    # reset every match

--apply gives each match a random temporary password, forces a change at next sign-in
(must_change_password), signs out every existing session, and writes an audit entry.
The temporary passwords are printed ONCE, here, and stored nowhere else.

The read-only demo tenant (is_demo) is skipped: its published login is the point.
"""

import secrets

from django.core.management.base import BaseCommand

from apps.accounts.models import User
from apps.core.services import audit

#: Every password that appears in plain text anywhere in the repo or its docs.
KNOWN_PUBLIC_PASSWORDS = (
    "admin12345",
    "attackpass123",
    "victimpass123",
    "demo1234",
    "password",
    "password123",
    "changeme",
)


def _temp_password() -> str:
    # ~96 bits, URL-safe so it survives being pasted from a terminal.
    return secrets.token_urlsafe(12)


class Command(BaseCommand):
    help = "Report (or --apply to reset) logins whose password is one published in the repo."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Reset the matches (default: report only)."
        )

    def handle(self, *args, apply=False, **options):
        users = User.objects.select_related("operator").order_by("id")
        hits = []
        for user in users:
            if not user.has_usable_password():
                continue
            if user.operator is not None and getattr(user.operator, "is_demo", False):
                continue
            if any(user.check_password(p) for p in KNOWN_PUBLIC_PASSWORDS):
                hits.append(user)

        if not hits:
            self.stdout.write(self.style.SUCCESS("No login uses a published password."))
            return

        self.stdout.write(
            self.style.WARNING(f"{len(hits)} login(s) use a password published in the repo:")
        )
        for user in hits:
            tenant = user.operator.slug if user.operator else "(platform)"
            line = f"  {user.phone:<14} {user.get_role_display():<22} {tenant:<16} {user.name}"
            if apply:
                temp = _temp_password()
                user.set_password(temp)
                user.must_change_password = True
                user.save(update_fields=["password", "must_change_password"])
                user.revoke_sessions()
                audit(
                    "seed_password_reset",
                    operator=user.operator,
                    target=user,
                    reason="password was one published in the repository",
                )
                line += f"\n      temporary password: {temp}"
            self.stdout.write(line)

        if apply:
            self.stdout.write(
                self.style.SUCCESS(
                    "\nDone. Each user must choose a new password at next sign-in; all "
                    "their existing sessions were signed out. Hand the temporary "
                    "passwords over privately — they are not stored anywhere."
                )
            )
        else:
            self.stdout.write("\nNothing changed. Re-run with --apply to reset them.")
