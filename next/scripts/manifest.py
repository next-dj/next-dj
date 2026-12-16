"""The startup wiring of third-party scripts, their receivers and checks."""

from next.manifest import Manifest
from next.reads import own_reads

from . import checks, codes, signals
from .nodes import ConsentedTagNode
from .ports import PageScriptsImpl


manifest = Manifest(
    "scripts",
    providers=(PageScriptsImpl(),),
    reads=((ConsentedTagNode, own_reads),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
