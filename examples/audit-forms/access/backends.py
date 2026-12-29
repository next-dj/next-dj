from __future__ import annotations

from typing import TYPE_CHECKING, cast

from django.http import HttpRequest

from access.forms import POLICY_FIELD
from access.models import AuditEntry
from next.forms import RegistryFormActionBackend, form_origin, posted_fields


if TYPE_CHECKING:
    from django.http import HttpResponse

    from access.models import AccessRequest


class FilingRequest(HttpRequest):
    """A request whose handler filed an access request during this dispatch."""

    filed_request_id: int
    filed_pass_id: str


def note_filing(
    request: HttpRequest, access_request: AccessRequest, *, pass_id: str
) -> None:
    """Name the filed request and its pass, for the `dispatched` row that follows."""
    filing = cast("FilingRequest", request)
    filing.filed_request_id = access_request.pk
    filing.filed_pass_id = pass_id


def _safe_form_payload(request: HttpRequest) -> dict[str, list[str]]:
    """Capture the posted answers for the audit row, the policy acknowledgement aside.

    A real project leaves its secret fields out the same way.
    """
    return {
        name: list(values)
        for name, values in posted_fields(request).items()
        if name != POLICY_FIELD
    }


def _origin_step(request: HttpRequest) -> str:
    """Return the wizard step the posted origin page serves, empty outside a wizard."""
    origin = form_origin(request)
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
        payload = {"redirect": response.get("Location", "")}
        if pass_id := getattr(request, "filed_pass_id", None):
            payload["pass"] = pass_id
        AuditEntry.objects.create(
            action_name=action_name,
            kind=AuditEntry.KIND_DISPATCHED,
            source=AuditEntry.SOURCE_BACKEND,
            request_id=getattr(request, "filed_request_id", None),
            step=step,
            response_status=response.status_code,
            payload=payload,
        )
        return response
