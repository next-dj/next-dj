"""Import every module that declares form actions, the app `forms` ones on startup."""

from django.utils.module_loading import autodiscover_modules

from next.caches import FRAMEWORK, ROUTES, memo
from next.components.sources import import_component_modules
from next.conf import next_framework_settings
from next.discovery import discover_page_registrations


def autodiscover_forms() -> None:
    """Import the `forms` submodule of each installed app."""
    if not next_framework_settings.FORM_AUTODISCOVER:
        return
    autodiscover_modules("forms")


@memo(FRAMEWORK, ROUTES)
def declare_every_action() -> None:
    """Run every routed `page.py` and every `component.py` once per configuration.

    A tree `pages()` mounts and a lazy component register only once they run.
    """
    discover_page_registrations()
    import_component_modules()


__all__ = ["autodiscover_forms", "declare_every_action"]
