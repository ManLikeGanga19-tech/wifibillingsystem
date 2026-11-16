"""Set a login's email and password from the server, without the password ever touching a
command line (shell history, `ps`, CI logs). The password is PROMPTED for.

    python manage.py set_login --phone 254700000000 --email you@example.com
    python manage.py set_login --owner-of homelink --email owner@example.com
    python manage.py set_login --phone 254700000000 --new-phone 0797233957

Run it with a TTY (`docker compose exec api ...`, or `ssh -t` from outside). Signs out
every existing session of that login and writes an audit entry.
"""

import getpass

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import Role, User
from apps.core.phone import InvalidPhoneError, normalize_msisdn
from apps.core.services import audit

MIN_LENGTH = 8


class Command(BaseCommand):
    help = "Set a login's email and (prompted) password."

    def add_arguments(self, parser):
        who = parser.add_mutually_exclusive_group(required=True)
        who.add_argument("--phone", help="The login's phone, e.g. 254700000000")
        who.add_argument("--owner-of", dest="owner_of", help="An ISP slug: its owner login")
        parser.add_argument("--email", help="New sign-in email (optional)")
        parser.add_argument("--new-phone", dest="new_phone", help="New sign-in phone (optional)")

    def handle(
        self, *args, phone=None, owner_of=None, email=None, new_phone=None, **options
    ):
        if phone:
            user = User.objects.filter(phone=phone).first()
            if user is None:
                raise CommandError(f"No login with phone {phone}.")
        else:
            owners = User.objects.filter(operator__slug=owner_of, role=Role.TENANT_OWNER)
            if owners.count() != 1:
                raise CommandError(
                    f"Expected exactly one owner for '{owner_of}', found {owners.count()}. "
                    "Use --phone instead."
                )
            user = owners.get()

        if email:
            email = email.strip().lower()
            clash = User.objects.filter(email__iexact=email).exclude(pk=user.pk).first()
            if clash:
                # Email is a sign-in identifier: two logins sharing one is ambiguous.
                raise CommandError(f"{email} already belongs to another login ({clash.phone}).")

        if new_phone:
            try:
                new_phone = normalize_msisdn(new_phone)
            except InvalidPhoneError as exc:
                raise CommandError(str(exc)) from exc
            if User.objects.filter(phone=new_phone).exclude(pk=user.pk).exists():
                raise CommandError(f"{new_phone} already belongs to another login.")

        tenant = user.operator.slug if user.operator else "(platform)"
        self.stdout.write(f"Login: {user.phone}  {user.get_role_display()}  {tenant}  {user.name}")

        password = getpass.getpass("New password: ")
        if len(password) < MIN_LENGTH:
            raise CommandError(f"Use at least {MIN_LENGTH} characters. Nothing changed.")
        if getpass.getpass("Again: ") != password:
            raise CommandError("The two entries differ. Nothing changed.")

        fields = ["password", "must_change_password"]
        user.set_password(password)
        user.must_change_password = False
        if email:
            user.email = email
            fields.append("email")
        if new_phone:
            user.phone = new_phone
            fields.append("phone")
        user.save(update_fields=fields)
        user.revoke_sessions()
        audit("login_reset_from_server", operator=user.operator, target=user,
              email_changed=bool(email), phone_changed=bool(new_phone))
        self.stdout.write(
            self.style.SUCCESS(
                f"Done. {user.phone} can sign in with "
                f"{user.email or 'their phone'} and the new password. Old sessions were "
                "signed out."
            )
        )
