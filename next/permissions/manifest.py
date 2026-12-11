"""The startup wiring of page and component access."""

from next.manifest import Manifest

from . import checks, codes, signals


manifest = Manifest("permissions", checks=checks, codes=codes, signals=signals)


__all__ = ["manifest"]
