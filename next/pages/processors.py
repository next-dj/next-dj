"""Context-processor discovery and loading, and the context a page renders in.

Processors come from `PAGE_BACKENDS`, then from the engine every page compiles on.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Final, cast

from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest
from django.template import Context

from next import djx
from next.caches import SETTINGS, memo
from next.conf import next_framework_settings
from next.conf.imports import import_callable


if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


logger = logging.getLogger(__name__)


def _import_context_processor(
    processor_path: str,
) -> Callable[[Any], dict[str, Any]] | None:
    """Import a context processor callable, warning and returning `None` on failure."""
    processor = import_callable(processor_path)
    if processor is None:
        logger.warning("Could not import context processor %s", processor_path)
    return cast("Callable[[Any], dict[str, Any]] | None", processor)


def _engine_processors() -> list[str]:
    """Return the processor paths of the engine a page compiles on, none without one.

    A page compiles on the framework backend, the first `TEMPLATES` entry naming it.
    """
    try:
        engine = djx.engine()
    except ImproperlyConfigured:
        return []
    paths: object = engine.context_processors
    if not isinstance(paths, list | tuple):
        return []
    return [path for path in paths if isinstance(path, str)]


@memo(SETTINGS)
def _get_context_processors() -> list[Callable[[Any], dict[str, Any]]]:
    """Merge the router and `TEMPLATES` processor paths and import each one.

    The merge depends on settings alone, so it is memoised until one of them changes.
    """
    configs = next_framework_settings.PAGE_BACKENDS
    from_next = [
        path
        for c in configs
        if isinstance(c, dict)
        for path in (c.get("OPTIONS", {}).get("context_processors") or [])
        if isinstance(path, str)
    ]
    from_templates = _engine_processors()
    processor_paths = list(dict.fromkeys(from_next + from_templates))
    return [p for path in processor_paths if (p := _import_context_processor(path))]


def context_processors() -> list[Callable[[Any], dict[str, Any]]]:
    """Return the context processors a page render runs, in the order it runs them."""
    return _get_context_processors()


_WRITTEN: Final[Mapping[str, frozenset[str]]] = {
    "django.contrib.auth.context_processors.auth": frozenset({"perms", "user"}),
    "django.contrib.messages.context_processors.messages": frozenset(
        {"DEFAULT_MESSAGE_LEVELS", "messages"}
    ),
    "django.template.context_processors.csrf": frozenset({"csrf_token"}),
    "django.template.context_processors.i18n": frozenset(
        {"LANGUAGES", "LANGUAGE_BIDI", "LANGUAGE_CODE"}
    ),
    "django.template.context_processors.media": frozenset({"MEDIA_URL"}),
    "django.template.context_processors.request": frozenset({"request"}),
    "django.template.context_processors.static": frozenset({"STATIC_URL"}),
    "django.template.context_processors.tz": frozenset({"TIME_ZONE"}),
}
"""The names each Django context processor writes on every call, read off its source.

A processor that writes a name only sometimes, such as `debug`, is left out.
"""


def processor_names() -> frozenset[str]:
    """Return the names the configured processors write on every page render.

    They run after the context callables, so no callable writes what they hold.
    """
    return frozenset[str]().union(
        *(
            _WRITTEN.get(f"{processor.__module__}.{processor.__qualname__}", ())
            for processor in _get_context_processors()
        )
    )


class PageContext(Context):
    """A template context that carries its request, as a `RequestContext` does.

    The page ran its processors already, so binding a template runs none again.
    """

    def __init__(
        self,
        dict_: dict[str, object],
        request: HttpRequest,
        *,
        autoescape: bool = True,
        use_l10n: bool | None = None,
        use_tz: bool | None = None,
    ) -> None:
        """Hold `dict_` and the request a tag such as `{% url %}` reads its app from."""
        super().__init__(dict_, autoescape=autoescape, use_l10n=use_l10n, use_tz=use_tz)
        self.request = request


def page_context(
    data: dict[str, object],
    request: object,
    *,
    autoescape: bool = True,
    use_l10n: bool | None = None,
    use_tz: bool | None = None,
) -> Context:
    """Return the context a page or a boundary renders in, carrying its request."""
    if isinstance(request, HttpRequest):
        return PageContext(
            data, request, autoescape=autoescape, use_l10n=use_l10n, use_tz=use_tz
        )
    return Context(data, autoescape=autoescape, use_l10n=use_l10n, use_tz=use_tz)
