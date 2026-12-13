"""The startup wiring of the partial protocol, its layer pass and participant."""

from next.manifest import Bind, Manifest
from next.ports import pending_answer_slot
from next.reads import own_reads

from . import checks, codes, signals
from .layers import LayerPass
from .lifecycle import PartialParticipant
from .more import MoreLinkNode, MoreNode
from .patches import unchanged
from .release import ReleaseScripts
from .zone import ZoneNode, zone_reads


manifest = Manifest(
    "partial",
    ports=(Bind(pending_answer_slot, unchanged),),
    providers=(ReleaseScripts(),),
    passes=(LayerPass(),),
    participants=(PartialParticipant(),),
    reads=((ZoneNode, zone_reads), (MoreNode, own_reads), (MoreLinkNode, own_reads)),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
