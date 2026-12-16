"""The startup wiring of the component backends and their render pipeline."""

from next.manifest import Manifest
from next.reads import own_reads

from . import checks, codes, signals
from .manager import forget_render_pipeline
from .nodes import ComponentTagNode, SetSlotTagNode, SlotTagNode
from .tags import component_reads, set_slot_reads


manifest = Manifest(
    "components",
    setting_changed=(forget_render_pipeline,),
    reads=(
        (ComponentTagNode, component_reads),
        (SlotTagNode, own_reads),
        (SetSlotTagNode, set_slot_reads),
    ),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
