"""The startup wiring of the async runtime, its checks alone."""

from next.manifest import Manifest

from . import checks, codes


manifest = Manifest("bridge", checks=checks, codes=codes)


__all__ = ["manifest"]
