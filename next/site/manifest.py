"""The startup wiring of the site configuration."""

from next.manifest import Manifest

from . import checks, codes


manifest = Manifest("site", checks=checks, codes=codes)


__all__ = ["manifest"]
