from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import (
    EquipmentViewSet,
    ExpenseViewSet,
    LeadViewSet,
    PlatformFeesView,
    ProfitView,
    RecurringCostViewSet,
    TicketViewSet,
)

router = SimpleRouter()
router.register("tickets", TicketViewSet, basename="ticket")
router.register("leads", LeadViewSet, basename="lead")
router.register("expenses", ExpenseViewSet, basename="expense")
router.register("equipment", EquipmentViewSet, basename="equipment")
router.register("recurring-costs", RecurringCostViewSet, basename="recurring-cost")

urlpatterns = [
    path("platform-fees/", PlatformFeesView.as_view(), name="platform-fees"),
    path("profit/", ProfitView.as_view(), name="profit"),
    *router.urls,
]
