"""The startup wiring of consent."""

from next.manifest import Manifest

from . import checks, codes, signals


manifest = Manifest("consent", checks=checks, codes=codes, signals=signals)


__all__ = ["manifest"]
