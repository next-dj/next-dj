from access.models import AccessRequest, AuditEntry

from next import context, page
from next.deps import DObject
from next.pages import MetadataDict


@context("entries")
def entries(access_request: DObject[AccessRequest]) -> list[AuditEntry]:
    """Return the rows linked to the request, the one query a poll of the peek runs."""
    return list(access_request.audit_entries.order_by("-created_at", "-pk"))


@context("entries_poll")
def entries_poll(entries: list[AuditEntry]) -> str | None:
    """Return the trail's poll interval until the backend links the final dispatch."""
    return None if any(entry.is_final_dispatch() for entry in entries) else "5s"


@context("entries_done")
def entries_done(entries: list[AuditEntry]) -> int | None:
    """Return the pk of the final dispatch, the result that accepts an open peek."""
    return next((entry.pk for entry in entries if entry.is_final_dispatch()), None)


@page.metadata
def peek_meta(access_request: DObject[AccessRequest]) -> MetadataDict:
    """Retitle the tab while the peek is open, the layer restores the host on close."""
    return {"title": f"Audit peek · Request #{access_request.pk}"}
