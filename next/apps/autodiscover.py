"""Import the conventional modules of every project app when the framework starts."""

from next.conf import next_framework_settings
from next.forms.autodiscover import autodiscover_forms, declare_every_action
from next.realtime.handlers import autodiscover_handlers
from next.utils import import_app_modules


def install() -> None:
    """Import `deps`, `permissions`, `forms`, `realtime` and `signals` of every app.

    A name finishes across all apps first, so a form sees the providers of every app.
    Pages and components declare their actions last, unless their modules load lazily.
    """
    import_app_modules("deps")
    import_app_modules("permissions")
    autodiscover_forms()
    autodiscover_handlers()
    import_app_modules("signals")
    if not next_framework_settings.LAZY_COMPONENT_MODULES:
        declare_every_action()


__all__ = ["install"]
