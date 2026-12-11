"""Platform Control: statement import, reconciliation results, and the flags to resolve.

Platform-only. Importing and resolving move what ISPs may withdraw, so they are OWNER-only;
platform support can read everything.
"""

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.permissions import IsPlatformOwner, IsPlatformStaff
from apps.core.schema import OBJECT_REQUEST, OBJECT_RESPONSE

from .engine import import_statement, resolve
from .models import ReconException, StatementImport, StatementLine
from .parsing import StatementError

#: Statement CSVs arrive as text in the JSON body. Plenty for months of a busy paybill.
MAX_STATEMENT_CHARS = 2_000_000


def _import_row(imp: StatementImport) -> dict:
    return {
        "id": imp.pk, "source": imp.source, "account_label": imp.account_label,
        "filename": imp.filename, "period_start": imp.period_start,
        "period_end": imp.period_end, "closing_balance": imp.closing_balance,
        "row_count": imp.row_count, "new_rows": imp.new_rows, "summary": imp.summary,
        "uploaded_by": str(imp.uploaded_by or ""), "created_at": imp.created_at,
    }


def _exception_row(e: ReconException) -> dict:
    return {
        "id": e.pk, "kind": e.kind, "kind_label": e.get_kind_display(),
        "isp": e.operator.name if e.operator else "", "operator_id": e.operator_id,
        "reference": e.reference, "amount": e.amount, "detail": e.detail,
        "statement_id": e.statement_id, "detected_at": e.detected_at,
        "resolved_at": e.resolved_at, "resolved_by": str(e.resolved_by or ""),
        "resolution_note": e.resolution_note,
        "blocks_withdrawals": e.kind in ReconException.BLOCKING and not e.resolved_at,
    }


class StatementImportsView(APIView):
    def get_permissions(self):
        return [IsPlatformOwner()] if self.request.method == "POST" else [IsPlatformStaff()]

    @extend_schema(responses=OBJECT_RESPONSE, summary="Imported statements")
    def get(self, request):
        rows = [_import_row(i) for i in StatementImport.objects.select_related("uploaded_by")[:100]]
        latest = {
            src: StatementImport.objects.filter(source=src).exclude(period_end=None)
            .order_by("-period_end").values_list("period_end", flat=True).first()
            for src in StatementImport.Source.values
        }
        return Response({"results": rows, "covered_until": latest})

    @extend_schema(request=OBJECT_REQUEST, responses=OBJECT_RESPONSE,
                   summary="Import an M-Pesa or bank statement (CSV) and reconcile it")
    def post(self, request):
        content = request.data.get("content") or ""
        if len(content) > MAX_STATEMENT_CHARS:
            return Response({"detail": "That file is too large; import a shorter period."},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            imp = import_statement(
                source=str(request.data.get("source", "")),
                content=content,
                filename=str(request.data.get("filename", "")),
                account_label=str(request.data.get("account_label", "")),
                user=request.user,
            )
        except StatementError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_import_row(imp), status=status.HTTP_201_CREATED)


class StatementLinesView(APIView):
    permission_classes = [IsPlatformStaff]

    @extend_schema(responses=OBJECT_RESPONSE, summary="Lines of one imported statement")
    def get(self, request, pk):
        qs = StatementLine.objects.filter(statement_id=pk)
        match = request.query_params.get("match")
        if match:
            qs = qs.filter(match=match)
        return Response({"results": [
            {"line_no": ln.line_no, "reference": ln.reference, "occurred_at": ln.occurred_at,
             "description": ln.description, "paid_in": ln.paid_in, "withdrawn": ln.withdrawn,
             "kind": ln.kind, "match": ln.match, "note": ln.note}
            for ln in qs[:1000]
        ]})


class ReconExceptionsView(APIView):
    permission_classes = [IsPlatformStaff]

    @extend_schema(responses=OBJECT_RESPONSE, summary="Reconciliation flags")
    def get(self, request):
        qs = ReconException.objects.select_related("operator", "resolved_by")
        if request.query_params.get("status", "open") == "open":
            qs = qs.filter(resolved_at__isnull=True)
        return Response({"results": [_exception_row(e) for e in qs[:300]]})


class ResolveReconExceptionView(APIView):
    permission_classes = [IsPlatformOwner]

    @extend_schema(request=OBJECT_REQUEST, responses=OBJECT_RESPONSE,
                   summary="Resolve a reconciliation flag (owner, with a note)")
    def post(self, request, pk):
        exc = ReconException.objects.filter(pk=pk).first()
        if exc is None:
            return Response({"detail": "No such flag."}, status=status.HTTP_404_NOT_FOUND)
        try:
            exc = resolve(exc, actor=request.user, note=str(request.data.get("note", "")))
        except StatementError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_exception_row(exc))
