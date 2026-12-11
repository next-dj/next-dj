"""The startup wiring of the partial protocol, its layer pass and participant."""

from next.manifest import Bind, Manifest
from next.ports import pending_answer_slot

from . import checks, codes, signals
from .layers import LayerPass
from .lifecycle import PartialParticipant
from .patches import unchanged
from .release import ReleaseScripts


manifest = Manifest(
    "partial",
    ports=(Bind(pending_answer_slot, unchanged),),
    providers=(ReleaseScripts(),),
    passes=(LayerPass(),),
    participants=(PartialParticipant(),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
