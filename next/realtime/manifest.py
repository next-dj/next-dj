"""The startup wiring of realtime streams, their receivers and checks."""

from next.manifest import Manifest

from . import checks, codes, signals
from .offer import RealtimeScripts


manifest = Manifest(
    "realtime",
    providers=(RealtimeScripts(),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
