"""Point every router's captive portal at ITS OWN ISP's payment wall, right now.

The hourly heal does the same thing; this is the immediate version, run after each deploy so a
router whose login page names a wrong address (another operator's, an old subdomain, the console
root) is fixed in seconds, not within the hour. Idempotent: a router already pointing at the
right place is only read, never rewritten. Each address is derived from the router's own
operator, so a router can only ever send customers to the ISP that owns it.

    python manage.py repoint_portals            # every active, reachable router
    python manage.py repoint_portals --router 34
"""

from django.core.management.base import BaseCommand

from apps.provisioning.models import Router
from apps.provisioning.tasks import _ensure_router_portal


class Command(BaseCommand):
    help = "Re-point every router's captive portal at its own ISP's payment wall."

    def add_arguments(self, parser):
        parser.add_argument("--router", type=int, help="Only this router id.")

    def handle(self, *args, **opts):
        routers = Router.objects.filter(is_active=True).select_related("operator")
        if opts.get("router"):
            routers = routers.filter(pk=opts["router"])
        ok = failed = skipped = 0
        for router in routers:
            if not router.is_reachable:
                skipped += 1
                self.stdout.write(f"  skip  {router.pk} {router.name}: not reachable")
                continue
            try:
                _ensure_router_portal(router)
                router.refresh_from_db()
                ok += 1
                self.stdout.write(f"  ok    {router.pk} {router.name} -> {router.portal_url}")
            except Exception as exc:  # one router's failure never stops the rest
                failed += 1
                self.stdout.write(f"  FAIL  {router.pk} {router.name}: {exc}")
        self.stdout.write(f"repointed {ok}, failed {failed}, skipped {skipped}")
