"""System checks for next-dj template engine wiring."""

from __future__ import annotations

from itertools import dropwhile
from typing import TYPE_CHECKING, Final

from django.apps import apps
from django.conf import settings
from django.core.checks import CheckMessage, Tags
from django.core.exceptions import ImproperlyConfigured
from django.utils.module_loading import import_string

from next.checks import NEXT, CheckCode, declared_codes, register
from next.csrf import csrf_header_name, token_contract
from next.djx import (
    APP_DIRECTORIES_LOADER,
    CACHED_LOADER,
    FILESYSTEM_LOADER,
    Backend,
    DialectLoader,
    backend,
    backends,
)
from next.urlconfs import routed_views, served_urlconfs

from .areas import CODE_MODULES
from .codes import (
    E_APPS_ADMIN_AFTER_NEXT,
    E_APPS_CSRF_HEADER_UNSENDABLE,
    E_APPS_CSRF_TOKEN_STATE_UNREADABLE,
    E_APPS_TEMPLATES_BACKEND_MISSING,
    E_APPS_TEMPLATES_BUILTIN_COLLISION,
    E_APPS_TEMPLATES_LOADER_FOREIGN,
    W_APPS_SILENCED_CHECK_UNKNOWN,
)


if TYPE_CHECKING:
    from collections.abc import Iterator

    from django.apps import AppConfig
    from django.contrib.admin import AdminSite
    from django.db.models import Model
    from django.template import Library


_NEXT: Final = "next"
_ADMIN: Final = "django.contrib.admin"
_ADMIN_CONFIG: Final = "django.contrib.admin.apps.AdminConfig"
_LOADER_HINT: Final = (
    f"List only {FILESYSTEM_LOADER}, {APP_DIRECTORIES_LOADER} and {CACHED_LOADER}, "
    f"or drop the loaders option. {CACHED_LOADER} may wrap any other loader, as "
    "Django's cached loader does."
)


@register(Tags.templates, NEXT)
def check_templates_backend(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require a `TEMPLATES` entry that names the next.dj template backend."""
    try:
        backend()
    except ImproperlyConfigured as error:
        return [E_APPS_TEMPLATES_BACKEND_MISSING.emit(str(error), obj=settings)]
    return []


def _foreign_loaders(configured: Backend) -> list[str]:
    """Return the loaders of `configured` that compile outside the dialect."""
    return [
        f"{type(loader).__module__}.{type(loader).__qualname__}"
        for loader in configured.engine.template_loaders
        if not isinstance(loader, DialectLoader)
    ]


@register(Tags.templates, NEXT)
def check_templates_loaders(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require every loader of a framework backend to compile in the dialect."""
    return [
        E_APPS_TEMPLATES_LOADER_FOREIGN.emit(
            f"The TEMPLATES entry {configured.name!r} lists the loaders "
            f"{', '.join(foreign)}, which compile outside the next.dj dialect, so a "
            "framework tag they read stays on one line and a {% cache %} around a "
            "deferred call goes unseen.",
            hint=_LOADER_HINT,
            obj=settings,
        )
        for configured in backends()
        if (foreign := _foreign_loaders(configured))
    ]


def _registered(library: Library) -> Iterator[tuple[str, str]]:
    """Yield the kind and the name of every tag and filter `library` registers."""
    yield from (("tag", name) for name in library.tags)
    yield from (("filter", name) for name in library.filters)


def _collisions(configured: Backend) -> Iterator[tuple[str, str, str, str]]:
    """Yield each name a project builtin of `configured` shares with the framework.

    Each item is the kind, the name, the project library and the framework library.
    """
    engine = configured.engine
    framework = frozenset(configured.libraries())
    defaults = frozenset(engine.default_builtins)
    owners: dict[tuple[str, str], str] = {}
    project: list[tuple[str, Library]] = []
    for name, library in zip(engine.builtins, engine.template_builtins, strict=True):
        if name in framework:
            owners.update(dict.fromkeys(_registered(library), name))
        elif name not in defaults:
            project.append((name, library))
    for name, library in project:
        for kind, registered in _registered(library):
            if (owner := owners.get((kind, registered))) is not None:
                yield kind, registered, name, owner


@register(Tags.templates, NEXT)
def check_templates_builtins(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Refuse a project builtin that registers a name a framework library registers."""
    return [
        E_APPS_TEMPLATES_BUILTIN_COLLISION.emit(
            f"The TEMPLATES entry {configured.name!r} lists the builtin {project!r}, "
            f"whose {kind} {name!r} the next.dj library {owner!r} registers too, so "
            f"it replaces the framework {kind} in every template the engine compiles.",
            hint=f"Rename the {kind} of {project!r} or drop the library from the "
            "builtins of the entry and load it where a template needs it.",
            obj=settings,
        )
        for configured in backends()
        for kind, name, project, owner in _collisions(configured)
    ]


def _silences_nothing(entry: str) -> CheckMessage:
    """Build the warning for a `SILENCED_SYSTEM_CHECKS` entry that silences nothing."""
    return W_APPS_SILENCED_CHECK_UNKNOWN.emit(
        f"SILENCED_SYSTEM_CHECKS lists {entry!r}, which is no check id of "
        "next-dj, so it silences nothing.",
        hint="Correct the entry or remove it. `manage.py check` prints the id "
        "of every message, and the system checks reference lists them all.",
        obj=settings,
    )


@register(NEXT)
def check_silenced_checks_known(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Warn on a `SILENCED_SYSTEM_CHECKS` entry that names no declared `next.` id."""
    known = {
        code.id for module in CODE_MODULES for code in declared_codes(module).values()
    }
    unknown = dict.fromkeys(
        str(entry)
        for entry in getattr(settings, "SILENCED_SYSTEM_CHECKS", [])
        if isinstance(entry, str | CheckCode)
        and str(entry).startswith("next.")
        and str(entry) not in known
    )
    return [_silences_nothing(entry) for entry in unknown]


@register(NEXT)
def check_csrf_token_state(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `get_token` to set the request state a read token is told by.

    The guard middleware refuses to load with the same text, where no check runs.
    """
    problem = token_contract()
    if problem is None:
        return []
    return [E_APPS_CSRF_TOKEN_STATE_UNREADABLE.emit(problem, obj=settings)]


@register(NEXT)
def check_csrf_header_name(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Require `CSRF_HEADER_NAME` to be a `META` key a request header sets."""
    if csrf_header_name() is not None:
        return []
    return [
        E_APPS_CSRF_HEADER_UNSENDABLE.emit(
            f"settings.CSRF_HEADER_NAME is {settings.CSRF_HEADER_NAME!r}, a META key "
            "no request header sets, so no client can send the CSRF token in a "
            "header and the runtime posts without one.",
            hint="Name the key as META holds the header, with the HTTP_ prefix, as "
            "in 'HTTP_X_CSRFTOKEN'.",
            obj=settings,
        )
    ]


def _late_admin() -> AppConfig | None:
    """Return the app config that discovers the admin after `next` started, if any.

    `SimpleAdminConfig` discovers nothing, so its order changes no admin URL.
    """
    if not apps.is_installed(_ADMIN):
        return None
    discovering = import_string(_ADMIN_CONFIG)
    after = dropwhile(lambda config: config.name != _NEXT, apps.get_app_configs())
    return next((config for config in after if isinstance(config, discovering)), None)


def _unrouted_model() -> type[Model] | None:
    """Return a model a routed admin site registers and routes no view of, if any."""
    views = [view for urlconf in served_urlconfs() for view in routed_views(urlconf)]
    # Django marks each admin view with the site and the model admin it belongs to.
    sites: set[AdminSite | None] = {getattr(view, "admin_site", None) for view in views}
    admins = {getattr(view, "model_admin", None) for view in views}
    routed = {held.model for held in admins if held is not None}
    lost = (
        model
        for site in sites
        if site is not None
        for model in apps.get_models()
        if site.is_registered(model) and model not in routed
    )
    return next(lost, None)


@register(NEXT)
def check_admin_order(*args: object, **kwargs: object) -> list[CheckMessage]:
    """Report the admin URLs `next` above the admin app loses (`next.apps.E008`)."""
    late = _late_admin()
    lost = None if late is None else _unrouted_model()
    if late is None or lost is None:
        return []
    return [
        E_APPS_ADMIN_AFTER_NEXT.emit(
            f"INSTALLED_APPS lists 'next' above {late.name!r}, which registers the "
            "admin models as it starts. next.dj imported the URLconf before that, so "
            f"the admin routes no page of {lost._meta.label}.",
            hint=f"Move {late.name!r} above 'next' in INSTALLED_APPS.",
            obj=settings,
        )
    ]


__all__ = [
    "check_admin_order",
    "check_csrf_header_name",
    "check_csrf_token_state",
    "check_silenced_checks_known",
    "check_templates_backend",
    "check_templates_builtins",
    "check_templates_loaders",
]
