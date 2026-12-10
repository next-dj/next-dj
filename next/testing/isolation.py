"""Put the framework back as a freshly configured process holds it, between tests.

Opt-in, since most Django tests expect module-level registrations to persist.
"""

from __future__ import annotations

from next.assets.assets import default_kinds
from next.assets.collector import default_placeholders
from next.assets.defaults import register_defaults
from next.assets.discovery import default_stems
from next.caches import FRAMEWORK, ROUTES
from next.checks.common import CHECK_RUN
from next.components.manager import components_manager
from next.components.modules import forget_component_modules
from next.components.sources import reset_components_manager_cache
from next.pages.manager import page, reset_page_registrations
from next.seo.manager import reset_seo_sources


def reset_framework() -> None:
    """Drop every settings, route and check-run memo, compiled template and added kind.

    Registrations a module makes on import stay, since nothing would import it again.
    """
    for source in (FRAMEWORK, ROUTES, CHECK_RUN):
        source.move()
    forget_component_modules()
    components_manager.clear_template_caches()
    reset_components_manager_cache()
    page.clear_template_caches()
    reset_page_registrations()
    reset_seo_sources()
    for registry in (default_kinds, default_placeholders, default_stems):
        registry.reset()
    register_defaults()


__all__ = ["reset_framework"]
