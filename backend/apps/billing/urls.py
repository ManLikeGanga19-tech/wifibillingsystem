from django.urls import path
from rest_framework.routers import SimpleRouter

from .report_views import (
    LedgerCsvView,
    PppoePaymentsCsvView,
    RevenueSummaryView,
    TransactionsCsvView,
)
from .topup_views import (
    B2BTopUpView,
    LowBalanceAlertView,
    PlatformAccountView,
    PlatformInvoicesView,
    TopUpB2BCallbackView,
    TopUpB2BStatusResultView,
    TopUpB2BStatusTimeoutView,
    TopUpCallbackView,
    TopUpK2CallbackView,
    TopUpStatusView,
    TopUpView,
)
from .views import (
    LedgerViewSet,
    MyPayoutsViewSet,
    PayoutAutomationView,
    PayoutResultView,
    PayoutTimeoutView,
    PlatformPayoutViewSet,
    WalletSummaryView,
)

router = SimpleRouter()
router.register("ledger", LedgerViewSet, basename="ledger")
router.register("payouts", MyPayoutsViewSet, basename="payout")
router.register("platform/payouts", PlatformPayoutViewSet, basename="platform-payout")

urlpatterns = [
    path("wallet/", WalletSummaryView.as_view(), name="wallet-summary"),
    # Daraja's answers to our B2C/B2B payouts (before the router's "payouts/<pk>/").
    path("payouts/result/<str:token>/", PayoutResultView.as_view(), name="payout-result"),
    path("payouts/timeout/<str:token>/", PayoutTimeoutView.as_view(), name="payout-timeout"),
    path("platform/payout-automation/", PayoutAutomationView.as_view(),
         name="payout-automation"),
    # The ISP's account WITH US: what they owe, and topping it up by STK.
    path("account/", PlatformAccountView.as_view(), name="platform-account"),
    path("account/alerts/", LowBalanceAlertView.as_view(), name="platform-account-alerts"),
    path("account/invoices/", PlatformInvoicesView.as_view(), name="platform-invoices"),
    path("topup/", TopUpView.as_view(), name="topup"),
    path("topup/<int:pk>/", TopUpStatusView.as_view(), name="topup-status"),
    # Its OWN callback — this money flows the other way and must never be mistaken for a
    # subscriber payment.
    path("topup/callback/<str:token>/", TopUpCallbackView.as_view(), name="topup-callback"),
    # Kopo Kopo's STK result for a top-up (signed; see TopUpK2CallbackView).
    path("topup/k2-callback/<str:token>/", TopUpK2CallbackView.as_view(),
         name="topup-k2-callback"),
    # From the ISP's business TILL (B2B Express Checkout), and Daraja's answers about it.
    path("topup/b2b/", B2BTopUpView.as_view(), name="topup-b2b"),
    path("topup/b2b/callback/<str:token>/", TopUpB2BCallbackView.as_view(),
         name="topup-b2b-callback"),
    path("topup/b2b/status-result/<str:token>/", TopUpB2BStatusResultView.as_view(),
         name="topup-b2b-status-result"),
    path("topup/b2b/status-timeout/<str:token>/", TopUpB2BStatusTimeoutView.as_view(),
         name="topup-b2b-status-timeout"),
    # Reports & exports (tenant-scoped).
    path("reports/revenue/", RevenueSummaryView.as_view(), name="report-revenue"),
    path("reports/transactions.csv", TransactionsCsvView.as_view(), name="export-transactions"),
    path("reports/pppoe-payments.csv", PppoePaymentsCsvView.as_view(), name="export-pppoe"),
    path("reports/ledger.csv", LedgerCsvView.as_view(), name="export-ledger"),
    *router.urls,
]
