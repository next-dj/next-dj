"""Declare every form action once per process, never on the request path of a miss.

Startup, the checks and the first request after the routes or the settings move walk.
"""

from next.caches import FRAMEWORK, ROUTES, memo
from next.components.sources import import_live_component_modules
from next.conf import next_framework_settings
from next.discovery import discover_page_registrations
from next.utils import import_app_modules


def autodiscover_forms() -> None:
    """Import the `forms` submodule of each project app."""
    if not next_framework_settings.FORM_AUTODISCOVER:
        return
    import_app_modules("forms")


def declare_every_action() -> None:
    """Run every routed `page.py` and every `component.py` through its own loader.

    A broken file is recorded by its loader and reported by the checks, as on a render.
    """
    _declare()


@memo(ROUTES, FRAMEWORK)
def _declare() -> None:
    """Walk the pages and the components once until the routes or the settings move."""
    discover_page_registrations()
    import_live_component_modules()


def declare_before_request(**kwargs: object) -> None:
    """Redo the walk a move dropped before the request reaches any action.

    A process whose walk stands pays one cache hit.
    """
    del kwargs
    _declare()


__all__ = ["autodiscover_forms", "declare_before_request", "declare_every_action"]
