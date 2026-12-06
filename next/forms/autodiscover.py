"""Import every module that declares form actions, the app `forms` ones on startup."""

import threading
from typing import Final

from django.utils.module_loading import autodiscover_modules

from next.caches import FRAMEWORK, memo
from next.components.sources import import_live_component_modules
from next.conf import next_framework_settings
from next.discovery import discover_page_registrations


def autodiscover_forms() -> None:
    """Import the `forms` submodule of each installed app."""
    if not next_framework_settings.FORM_AUTODISCOVER:
        return
    autodiscover_modules("forms")


_DECLARING: Final = threading.Lock()


def declare_every_action() -> None:
    """Run every routed `page.py` and every `component.py` once per configuration.

    Misses that reach a cold process together wait on one lock, so one walk runs.
    """
    with _DECLARING:
        _declare()


@memo(FRAMEWORK)
def _declare() -> None:
    """Walk every page and component, a `pages()` tree and a lazy component included.

    The route manager of the checks drives the walk, so a framework reload drops both.
    """
    discover_page_registrations()
    import_live_component_modules()


__all__ = ["autodiscover_forms", "declare_every_action"]
