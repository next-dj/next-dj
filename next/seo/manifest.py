"""The startup wiring of the SEO routes and the port the file router reads."""

from next.manifest import Bind, Manifest
from next.ports import seo_routes_slot
from next.urls.manager import SEO_ROUTES

from . import checks, codes, signals
from .ports import SeoRoutesImpl


manifest = Manifest(
    "seo",
    ports=(Bind(seo_routes_slot, SeoRoutesImpl()),),
    startup=(SEO_ROUTES.move,),
    checks=checks,
    codes=codes,
    signals=signals,
)


__all__ = ["manifest"]
