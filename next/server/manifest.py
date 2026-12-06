"""The startup wiring of the development server, its checks and signals."""

from next.manifest import Manifest

from . import checks, codes, signals


manifest = Manifest("server", checks=checks, codes=codes, signals=signals)


__all__ = ["manifest"]
