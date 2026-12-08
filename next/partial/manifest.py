"""The startup wiring of the partial protocol, its layer pass and participant."""

from next.manifest import Manifest

from . import checks, codes, signals
from .layers import LayerPass
from .lifecycle import PartialParticipant
from .release import ReleaseScripts


manifest = Manifest(
    "partial",
    providers=(ReleaseScripts(),),
    passes=(LayerPass(),),
    participants=(PartialParticipant(),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
