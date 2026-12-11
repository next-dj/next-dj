"""The startup wiring of the development server, its reloader, checks and signals."""

from django.utils.autoreload import autoreload_started

from next.manifest import Manifest

from . import checks, codes, signals
from .autoreload import watch_next_filesystem


manifest = Manifest(
    "server",
    connects=((autoreload_started, watch_next_filesystem),),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
