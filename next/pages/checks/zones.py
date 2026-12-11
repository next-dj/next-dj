"""System check for a `@context` reading a key another callable binds to a zone.

It reports the reader, which raises `UnansweredParameterError` outside that zone.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING, Any, NamedTuple

from django.core.checks import CheckMessage, Tags
from django.http import HttpRequest

from next.checks import NEXT, register
from next.deps import RESERVED_KEYS, ResolutionContext, current_resolver
from next.deps.cache import DependencyCache
from next.introspect import signature_of
from next.pages.codes import E_PAGE_ZONE_CONTEXT_UNANSWERED
from next.ports import route_access_slot

from .contexts import loaded_page_contexts


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from next.pages.registry import ZoneBinding
    from next.urls import URLPatternParser


class _BoundProvider(NamedTuple):
    """The callable name and bound zones of a keyed zone-bound `@context`."""

    name: str
    zones: frozenset[str]


@register(Tags.templates, NEXT)
def check_context_reads_foreign_zone(
    *args: object, **kwargs: object
) -> list[CheckMessage]:
    """Refuse a `@context` reading a key bound to a zone it misses (`next.pages.E052`).

    A zone request not naming the bound zone skips the provider, so the reader raises.
    """
    errors: list[CheckMessage] = []
    for entry in loaded_page_contexts():
        errors.extend(
            _foreign_zone_reads(entry.page_path, entry.url_path, entry.bindings)
        )
    return errors


def _foreign_zone_reads(
    page_path: Path, url_path: str, bindings: tuple[ZoneBinding, ...]
) -> list[CheckMessage]:
    """Return an error for each parameter reading a key bound to a foreign zone."""
    providers = _zone_bound_providers(bindings)
    if not providers:
        return []
    context = _zone_request_context(url_path)
    errors: list[CheckMessage] = []
    for binding in bindings:
        for param in _context_parameters(binding.func):
            provider = providers.get(param.name)
            if provider is None or param.name == binding.key:
                continue
            if current_resolver().provides(binding.func, param, context):
                continue
            if binding.zones is not None and not binding.zones.isdisjoint(
                provider.zones
            ):
                continue
            errors.append(
                _foreign_zone_error(page_path, binding.name, param.name, provider)
            )
    return errors


def _zone_request_context(url_path: str) -> ResolutionContext:
    """Build the resolution context of a zone request that carries no context data.

    With empty `context_data`, a parameter another provider fills is not zone-bound.
    """
    return ResolutionContext(
        request=HttpRequest(),
        form=None,
        url_kwargs=dict.fromkeys(_url_parameter_names(url_path), ""),
        context_data={},
        cache=DependencyCache(),
    )


def _zone_bound_providers(
    bindings: tuple[ZoneBinding, ...],
) -> dict[str, _BoundProvider]:
    """Return the callable name and zones of every keyed zone-bound `@context`."""
    providers: dict[str, _BoundProvider] = {}
    for binding in bindings:
        zones = binding.zones
        if binding.key is None or zones is None:
            continue
        providers[binding.key] = _BoundProvider(name=binding.name, zones=zones)
    return providers


def _context_parameters(func: Callable[..., Any]) -> list[inspect.Parameter]:
    """Return the parameters of a context callable that the context alone fills.

    A parameter with a default is left out, and so is a `Depends` or `Context` marker.
    """
    try:
        parameters = signature_of(func).parameters
    except (TypeError, ValueError):
        return []
    return [
        param
        for param in parameters.values()
        if param.default is inspect.Parameter.empty
        and not current_resolver().skips(param)
        and param.name not in RESERVED_KEYS
    ]


def _url_parameter_names(url_path: str) -> list[str]:
    """Return the URL kwarg names the route captures, as the router parses them.

    A refused route captures nothing, `next.pages.E001` or `next.pages.E002` flags it.
    """
    parser = _url_parser()
    try:
        _pattern, parameters = parser.parse_url_pattern(url_path)
    except ValueError:
        return []
    return list(parameters)


def _url_parser() -> URLPatternParser:
    """Return the parser the file router routes bracket segments through."""
    return route_access_slot.get().url_parser()


def _foreign_zone_error(
    page_path: Path, reader: str, param_name: str, provider: _BoundProvider
) -> CheckMessage:
    """Return the `next.pages.E052` error naming the reader and the bound provider."""
    provider_name = provider.name
    joined = ", ".join(repr(zone) for zone in sorted(provider.zones))
    return E_PAGE_ZONE_CONTEXT_UNANSWERED.emit(
        f"Context callable {reader} in {page_path} takes the parameter "
        f"'{param_name}', which {provider_name} provides under that key while "
        f"bound to zone {joined}. A zone request that names another zone skips "
        f"{provider_name}, so {reader} raises UnansweredParameterError there. Bind "
        f"{reader} to the same zone with zone=, or give {param_name} a default "
        "it takes outside that zone.",
        obj=str(page_path),
    )


__all__ = ["check_context_reads_foreign_zone"]
