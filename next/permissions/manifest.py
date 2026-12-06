"""The startup wiring of page and component access."""

from next.manifest import Manifest

from . import checks, codes


manifest = Manifest("permissions", checks=checks, codes=codes)


__all__ = ["manifest"]
