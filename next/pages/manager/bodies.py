"""How a page resolves its body, the static source or what `render()` returns."""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from django.http.response import HttpResponseBase
from django.template import Origin
from django.template.backends.django import Template as BackendTemplate
from django.template.base import Template

from next import djx
from next.caches import SETTINGS, PageCache
from next.deps.context import ResolutionContext
from next.deps.resolver import current_resolver
from next.deps.runner import run_segment
from next.introspect import is_coroutine_callable
from next.pages.graph import blaming
from next.pages.loaders import (
    BoundaryChain,
    build_registered_loaders,
    load_page_module,
    page_boundaries,
)
from next.pages.nodes import BODY_KEY

from .containment import PageContainment


if TYPE_CHECKING:
    import types
    from collections.abc import Callable, Mapping
    from pathlib import Path

    from django.http import HttpRequest
    from django.template import Context

    from next.pages.boundaries import Caught


type PageBody = str | Template
"""What fills the body slot, a compiled template or text escaped unless marked safe."""


@dataclass(frozen=True, slots=True)
class BodyResolution:
    """The per-request outcome of `Page.resolve_page_body`.

    `http_response` may stream, and a `dynamic` body has no source to render a zone.
    """

    body: PageBody | None = None
    http_response: HttpResponseBase | None = None
    dynamic: bool = False


_STATIC: PageCache[Path, tuple[str, Template]] = PageCache(depends=(SETTINGS,))


@dataclass(frozen=True, slots=True)
class Filled:
    """The compiled layout skeleton of a page with the body of one request in it."""

    skeleton: Template
    body: PageBody

    def render(self, context: Context) -> str:
        """Render the skeleton with the body at its slot, in `context`."""
        with context.push({BODY_KEY: self.body}):
            return self.skeleton.render(context)


def _classified(result: object, file_path: Path) -> BodyResolution:
    """Classify what a page `render()` returned, refusing anything but a body.

    A string is data, so only a compiled template renders as template code.
    """
    if isinstance(result, HttpResponseBase):
        return BodyResolution(http_response=result)
    if isinstance(result, BackendTemplate):
        return BodyResolution(body=result.template, dynamic=True)
    if isinstance(result, str | Template):
        return BodyResolution(body=result, dynamic=True)
    msg = (
        f"page.py render() at {file_path} must return a str, a compiled Template or "
        f"an HttpResponseBase, got {type(result).__name__}."
    )
    raise TypeError(msg)


class PageBodies(PageContainment):
    """Resolve the body of a page per request, inside its boundaries when guarded."""

    def _load_static_body(
        self, file_path: Path, module: types.ModuleType | None
    ) -> str:
        """Return the static body for `file_path` without invoking `render()`.

        No source becomes empty, so an ancestor layout still has a slot to fill.
        """
        if module is not None:
            template_attr = getattr(module, "template", None)
            if isinstance(template_attr, str):
                return template_attr
        for loader in build_registered_loaders():
            if loader.can_load(file_path):
                return loader.load_template(file_path) or ""
        return ""

    def resolve_page_body(
        self,
        file_path: Path,
        module: types.ModuleType | None,
        request: HttpRequest | None = None,
        url_kwargs: Mapping[str, object] | None = None,
        *,
        dep_cache: dict[str, Any],
    ) -> BodyResolution:
        """Resolve the page body per-request.

        An `HttpResponseBase` from `render()` bypasses the layout and asset pipelines.
        """
        if module is not None:
            render_func = getattr(module, "render", None)
            if callable(render_func):
                return self._call_render_function(
                    render_func, file_path, request, url_kwargs or {}, dep_cache
                )
        return BodyResolution(body=self._static_template(file_path, module))

    def _static_template(
        self, file_path: Path, module: types.ModuleType | None
    ) -> Template:
        """Return the static body of `file_path` compiled, held while its source holds.

        A static body is template code, so it fills a layout skeleton as one.
        """
        source = self._load_static_body(file_path, module)
        held = _STATIC.get(file_path)
        if held is not None and held[0] == source:
            return held[1]
        compiled = djx.Template(
            source, origin=Origin(str(file_path)), name=str(file_path)
        )
        _STATIC[file_path] = (source, compiled)
        return compiled

    async def aresolve_page_body(
        self,
        file_path: Path,
        module: types.ModuleType | None,
        request: HttpRequest | None = None,
        url_kwargs: Mapping[str, object] | None = None,
        *,
        dep_cache: dict[str, Any],
    ) -> BodyResolution:
        """Resolve the page body on the async path, awaiting an `async def render`.

        Any other body resolves in one blocking segment, as `resolve_page_body` does.
        """
        render_func = None if module is None else getattr(module, "render", None)
        if not is_coroutine_callable(render_func):
            return await run_segment(
                partial(
                    self.resolve_page_body,
                    file_path,
                    module,
                    request,
                    url_kwargs,
                    dep_cache=dep_cache,
                )
            )
        context = ResolutionContext.for_page(request, url_kwargs or {}, dep_cache)
        result = await current_resolver().acall(render_func, context)
        return _classified(result, file_path)

    def _call_render_function(
        self,
        render_func: Callable[..., object],
        file_path: Path,
        request: HttpRequest | None,
        url_kwargs: Mapping[str, object],
        dep_cache: dict[str, Any],
    ) -> BodyResolution:
        """Invoke `render_func` with DI-resolved arguments and classify the result."""
        resolved = current_resolver().resolve_dependencies(
            render_func, request=request, _cache=dep_cache, _stack=[], **url_kwargs
        )
        return _classified(render_func(**resolved), file_path)

    def resolve_guarded(
        self,
        file_path: Path,
        module: types.ModuleType | None,
        request: HttpRequest | None,
        url_kwargs: Mapping[str, object],
        *,
        dep_cache: dict[str, Any],
        chain: BoundaryChain | None = None,
    ) -> BodyResolution | Caught:
        """Resolve the body as `resolve_page_body` does, inside the page boundaries."""
        chain = page_boundaries(file_path) if chain is None else chain
        if not chain.errors:
            return self.resolve_page_body(
                file_path, module, request, url_kwargs, dep_cache=dep_cache
            )
        with blaming() as blamed:
            return self._contained(
                chain,
                file_path,
                blamed,
                partial(
                    self.resolve_page_body,
                    file_path,
                    module,
                    request,
                    url_kwargs,
                    dep_cache=dep_cache,
                ),
            )

    def renders(self, file_path: Path) -> bool:
        """Return whether a `render()` builds the body of `file_path`, read unrun.

        Such a body has no template source, so no zone of it composes out of band.
        """
        module, _error = load_page_module(file_path)
        return callable(getattr(module, "render", None))


__all__ = ["BodyResolution", "Filled", "PageBodies", "PageBody"]
