from __future__ import annotations

from typing import TYPE_CHECKING, cast

from django.http import HttpRequest

from access.forms import POLICY_FIELD
from access.models import AuditEntry
from next.forms import RegistryFormActionBackend, resolve_origin


if TYPE_CHECKING:
    from django.http import HttpResponse

    from access.models import AccessRequest


_RESERVED_FORM_KEYS = frozenset(
    {"csrfmiddlewaretoken", "_next_form_origin", POLICY_FIELD}
)


class FilingRequest(HttpRequest):
    """A request whose handler filed an access request during this dispatch."""

    filed_request_id: int


def note_filing(request: HttpRequest, access_request: AccessRequest) -> None:
    """Name the request this dispatch filed, for the `dispatched` row that follows."""
    cast("FilingRequest", request).filed_request_id = access_request.pk


def _safe_form_payload(request: HttpRequest) -> dict[str, list[str]]:
    """Capture POST keys for the audit row, dropping framework-internal fields.

    A real project adds its secret field names to `_RESERVED_FORM_KEYS`.
    """
    return {
        key: values
        for key, values in request.POST.lists()
        if key not in _RESERVED_FORM_KEYS
    }


def _origin_step(request: HttpRequest) -> str:
    """Return the wizard step the posted origin page serves, empty outside a wizard."""
    origin = resolve_origin(request)
    if origin is None:
        return ""
    return str(origin.url_kwargs.get("step", ""))


class AuditedFormActionBackend(RegistryFormActionBackend):
    """Registry backend that writes backend-sourced `AuditEntry` rows per POST."""

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        """Wrap a POST dispatch with `request_started` and `dispatched` rows.

        Any other method writes nothing, since a read must leave no trace to flood.
        """
        action_name = self.action_name(uid)
        if action_name is None or request.method != "POST":
            return super().dispatch(request, uid)
        step = _origin_step(request)
        AuditEntry.objects.create(
            action_name=action_name,
            kind=AuditEntry.KIND_REQUEST_STARTED,
            source=AuditEntry.SOURCE_BACKEND,
            step=step,
            payload=_safe_form_payload(request),
        )
        response = super().dispatch(request, uid)
        AuditEntry.objects.create(
            action_name=action_name,
            kind=AuditEntry.KIND_DISPATCHED,
            source=AuditEntry.SOURCE_BACKEND,
            request_id=getattr(request, "filed_request_id", None),
            step=step,
            response_status=response.status_code,
            payload={"redirect": response.get("Location", "")},
        )
        return response
