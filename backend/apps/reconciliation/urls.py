from django.urls import path

from .views import (
    ReconExceptionsView,
    ResolveReconExceptionView,
    StatementImportsView,
    StatementLinesView,
)

urlpatterns = [
    path("statements/", StatementImportsView.as_view(), name="recon-statements"),
    path("statements/<int:pk>/lines/", StatementLinesView.as_view(), name="recon-lines"),
    path("flags/", ReconExceptionsView.as_view(), name="recon-flags"),
    path("flags/<int:pk>/resolve/", ResolveReconExceptionView.as_view(), name="recon-resolve"),
]
