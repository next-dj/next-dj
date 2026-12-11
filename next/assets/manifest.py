"""The startup wiring of the asset pipeline, its built-in kinds and the assets port."""

from next.manifest import Bind, Manifest
from next.ports import assets_slot

from . import checks, codes, signals
from .defaults import register_defaults
from .ports import AssetsImpl


manifest = Manifest(
    "assets",
    ports=(Bind(assets_slot, AssetsImpl()),),
    startup=(register_defaults,),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
