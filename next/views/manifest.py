"""The startup wiring of the page view and the container pass held templates run."""

from next.manifest import Bind, Manifest
from next.marks import ContainerNode
from next.ports import page_views_slot, template_pass_slot
from next.reads import own_reads

from .containers import mark_containers
from .pages import page_view


manifest = Manifest(
    "views",
    ports=(Bind(page_views_slot, page_view), Bind(template_pass_slot, mark_containers)),
    reads=((ContainerNode, own_reads),),
)


__all__ = ["manifest"]
