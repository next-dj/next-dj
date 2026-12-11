"""The startup wiring of the page view and the container pass held templates run."""

from next.manifest import Bind, Manifest
from next.ports import page_views_slot, template_pass_slot

from .containers import mark_containers
from .pages import page_view


manifest = Manifest(
    "views",
    ports=(Bind(page_views_slot, page_view), Bind(template_pass_slot, mark_containers)),
)


__all__ = ["manifest"]
