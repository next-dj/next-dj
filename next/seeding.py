"""The context every template renders in, its shared keys and the frame it inherits.

It sits outside `next.assets` because the page render reaches that area through a port.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast, override

from django.middleware.csrf import get_token
from django.template import Context

from next.ports import assets_slot
from next.requests import CSRF_HELD_META


if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from django.http import HttpRequest

    from next.assets import AssetCollector


TEMPLATE_PATH_KEY: Final = "current_template_path"
"""Context key naming the template a component name is resolved from."""

PAGE_MODULE_PATH_KEY: Final = "current_page_module_path"
"""Context key naming the `page.py` a page-scoped action resolves against."""

COMPONENT_MODULE_PATH_KEY: Final = "current_component_module_path"
"""Context key naming the `component.py` of the component being rendered."""

ACTION_ANCHOR_KEY: Final = "current_action_anchor"
"""Context key naming the module the actions of the enclosing form resolve against."""

REQUEST_KEY: Final = "request"
"""Context key the render binds the live request under."""

CSRF_KEY: Final = "csrf_token"
"""Context key every render answers with the CSRF token of its request."""

COLLECTOR_KEY: Final = "_asset_collector"
"""Context key the render binds its `AssetCollector` under."""

JS_CONTEXT_KEY: Final = "_next_js_context"
"""Context key carrying the `serialize=True` subset a render collected."""

JS_SERIALIZERS_KEY: Final = "_next_js_context_serializers"
"""Context key carrying the serializer chosen per `JS_CONTEXT_KEY` entry."""

METADATA_KEY: Final = "_next_metadata"
"""Context key carrying the metadata thunk the `{% metadata %}` tag resolves."""

DEP_CACHE_KEY: Final = "_next_dep_cache"
"""Context key carrying the dependency cache the contexts of a page render filled."""


class CsrfToken:
    """The CSRF token of a request as lazy text, masked anew once a login moved it.

    Only its text mints a token, so a copy or an `isinstance` of it sets no cookie.
    """

    __slots__ = ("_held", "_request")

    def __init__(self, request: HttpRequest) -> None:
        """Hold the request and no token yet."""
        self._request = request
        self._held: tuple[str | None, str] = (None, "")

    @override
    def __str__(self) -> str:
        """Return the token, masked once per secret the request holds."""
        meta = self._request.META
        secret, token = self._held
        if secret is None or meta.get(CSRF_HELD_META) != secret:
            token = get_token(self._request)
            self._held = (meta[CSRF_HELD_META], token)
        return token

    @override
    def __eq__(self, other: object) -> bool:
        """Compare as the text of the token does."""
        if isinstance(other, str | CsrfToken):
            return str(self) == str(other)
        return NotImplemented

    @override
    def __hash__(self) -> int:
        """Hash as the text of the token does."""
        return hash(str(self))

    def __bool__(self) -> bool:
        """Return True with no token minted, as the text is never empty."""
        return True

    def __len__(self) -> int:
        """Return the length of the text."""
        return len(str(self))

    def __add__(self, other: str) -> str:
        """Return the text followed by `other`."""
        return str(self) + other

    def __radd__(self, other: str) -> str:
        """Return the text behind `other`."""
        return other + str(self)

    def __getattr__(self, name: str) -> object:
        """Return a public `str` method over the text, a miss minting no token."""
        if name.startswith("_") or not hasattr(str, name):
            msg = f"{type(self).__name__!r} object has no attribute {name!r}"
            raise AttributeError(msg)
        return getattr(str(self), name)


def base_layer(request: HttpRequest | None) -> dict[str, Any]:
    """Return the bottom layer of a context, Django's constants and the lazy token."""
    layer: dict[str, Any] = {"True": True, "False": False, "None": None}
    if request is not None:
        layer[CSRF_KEY] = CsrfToken(request)
    return layer


class RenderContext(Context):
    """The context a template renders in, its request and token as a view gives them.

    The token sits in the bottom layer, where any data of that name shadows it. The page
    ran its context processors already, so binding a template runs none again.
    """

    def __init__(
        self,
        data: dict[str, Any] | None = None,
        request: HttpRequest | None = None,
        *,
        autoescape: bool = True,
        use_l10n: bool | None = None,
        use_tz: bool | None = None,
    ) -> None:
        """Hold `data` and the request a tag such as `{% url %}` reads its app from."""
        super().__init__(data, autoescape=autoescape, use_l10n=use_l10n, use_tz=use_tz)
        self.request = request
        if request is not None:
            self.dicts[0][CSRF_KEY] = CsrfToken(request)

    @override
    def new(self, values: Any | None = None) -> RenderContext:
        """Return a context over `values` alone, the request and the token kept."""
        made = cast("RenderContext", super().new(values))
        made.dicts[0] = dict(self.dicts[0])
        return made


def beside(data: dict[str, Any], context: Context) -> RenderContext:
    """Return a context over `data` with the request and the formats of `context`."""
    return RenderContext(
        data,
        context.get(REQUEST_KEY),
        autoescape=context.autoescape,
        use_l10n=context.use_l10n,
        use_tz=context.use_tz,
    )


@dataclass(frozen=True, slots=True)
class RenderFrame:
    """The ambient values a component render inherits from the page around it."""

    template_path: Path | str | None = None
    page_module_path: Path | str | None = None
    action_anchor: Path | str | None = None
    request: HttpRequest | None = None
    collector: AssetCollector | None = None

    def seed(self, context_data: dict[str, Any]) -> None:
        """Write the ambient keys into a context the caller is still building.

        The request stays out, because the render strategies stamp it themselves.
        """
        context_data[TEMPLATE_PATH_KEY] = self.template_path
        context_data[PAGE_MODULE_PATH_KEY] = self.page_module_path
        context_data[ACTION_ANCHOR_KEY] = self.action_anchor
        context_data[COLLECTOR_KEY] = self.collector


EMPTY_FRAME: Final = RenderFrame()
"""The frame a widget carries until a render binds the surrounding page to it."""


_ambient_frame: ContextVar[RenderFrame] = ContextVar(
    "next_ambient_frame", default=EMPTY_FRAME
)


@contextmanager
def ambient_frame(frame: RenderFrame) -> Generator[None]:
    """Publish `frame` for the widgets a binder had no instance to reach.

    A formset builds `empty_form` on access, so its widgets are born after the bind.
    """
    token = _ambient_frame.set(frame)
    try:
        yield
    finally:
        _ambient_frame.reset(token)


def current_ambient_frame() -> RenderFrame:
    """Return the frame published around the render under way."""
    return _ambient_frame.get()


def seed_collector(page_path: Path, context_data: dict[str, object]) -> AssetCollector:
    """Return a collector hydrated from `context_data` and bound back into it.

    A page render and a standalone zone render each seed one collector the same way.
    """
    assets = assets_slot.get()
    collector = assets.create_collector()
    js_context = context_data.pop(JS_CONTEXT_KEY, None)
    js_serializers = context_data.pop(JS_SERIALIZERS_KEY, None)
    if isinstance(js_context, dict):
        # A zone render gets whatever context its caller kept, so trust neither key.
        serializers = js_serializers if isinstance(js_serializers, dict) else {}
        for key, value in js_context.items():
            collector.add_js_context(key, value, serializer=serializers.get(key))
    assets.discover_page_assets(page_path, collector)
    context_data[COLLECTOR_KEY] = collector
    return collector


__all__ = [
    "ACTION_ANCHOR_KEY",
    "COLLECTOR_KEY",
    "COMPONENT_MODULE_PATH_KEY",
    "CSRF_KEY",
    "DEP_CACHE_KEY",
    "EMPTY_FRAME",
    "JS_CONTEXT_KEY",
    "JS_SERIALIZERS_KEY",
    "METADATA_KEY",
    "PAGE_MODULE_PATH_KEY",
    "REQUEST_KEY",
    "TEMPLATE_PATH_KEY",
    "CsrfToken",
    "RenderContext",
    "RenderFrame",
    "ambient_frame",
    "base_layer",
    "beside",
    "current_ambient_frame",
    "seed_collector",
]
