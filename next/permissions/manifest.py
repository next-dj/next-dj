"""The startup wiring of page and component access."""

from next.manifest import Manifest

from . import checks, codes, signals
from .nodes import HasPermNode, has_perm_reads


manifest = Manifest(
    "permissions",
    reads=((HasPermNode, has_perm_reads),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
