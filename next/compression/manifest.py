"""The startup wiring of response compression."""

from next.manifest import Manifest

from . import checks, codes, signals


manifest = Manifest("compression", checks=checks, codes=codes, signals=signals)


__all__ = ["manifest"]
