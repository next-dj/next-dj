"""The startup wiring of pages, their caches, scan port and declarations."""

from next.manifest import Bind, Manifest
from next.ports import page_scan_slot
from next.reads import own_reads

from . import checks, codes, signals
from .compression import compress_declaration
from .defer import defer_declaration
from .manager import page
from .metadata.nodes import BreadcrumbsNode, MetadataNode
from .nodes import EndNode, FailedNode, LayoutSlotNode, PageBoundaryNode, boundary_reads
from .ports import PageScanImpl
from .protocol import protocol_declaration
from .transactions import transaction_declaration


manifest = Manifest(
    "pages",
    ports=(Bind(page_scan_slot, PageScanImpl()),),
    declarations=(
        transaction_declaration,
        compress_declaration,
        defer_declaration,
        protocol_declaration,
    ),
    reads=(
        (LayoutSlotNode, own_reads),
        (EndNode, own_reads),
        (FailedNode, own_reads),
        (PageBoundaryNode, boundary_reads),
        (MetadataNode, page.metadata_node_reads),
        (BreadcrumbsNode, page.metadata_node_reads),
    ),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
