"""The startup wiring of the settings area, which reloads first on a change."""

from next.manifest import Manifest

from . import checks, codes, signals
from .settings import reload_on_setting_changed


manifest = Manifest(
    "conf",
    setting_changed=(reload_on_setting_changed,),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
