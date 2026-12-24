"""Template tags for static asset injection slots and reference resolution.

Collect tags emit placeholders and use tags register assets for injection.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast, override

from django import template
from django.template.base import Node, NodeList
from django.utils.safestring import SafeString

from next.assets import (
    AssetCollector,
    CollectedAsset,
    default_placeholders,
    get_asset_manager,
)
from next.seeding import COLLECTOR_KEY, REQUEST_KEY
from next.utils import text_of


if TYPE_CHECKING:
    from django.http import HttpRequest
    from django.template.base import Parser, Token

    from next.pages.metadata.dicts import Url


register = template.Library()


_KIND_CSS = "css"
_KIND_JS = "js"
_KIND_MODULE = "module"
_END_BLOCK_USE_STYLE = ("/use_style",)
_END_BLOCK_USE_SCRIPT = ("/use_script",)


def _slot_token(name: str) -> str:
    slot = default_placeholders.get(name)
    return slot.token if slot is not None else ""


@register.simple_tag
def collect_head() -> SafeString:
    """Mark where head scripts are injected, before `</head>` without the mark."""
    return SafeString(_slot_token("head"))


@register.simple_tag
def collect_styles() -> SafeString:
    """Mark where collected CSS link tags will be injected after rendering."""
    return SafeString(_slot_token("styles"))


@register.simple_tag
def collect_scripts() -> SafeString:
    """Mark where collected JS script tags will be injected after rendering."""
    return SafeString(_slot_token("scripts"))


@register.simple_tag(takes_context=True)
def use_style(context: template.Context, url: Url) -> str:
    """Register an external CSS URL on the active collector for later injection."""
    _register_asset(context, url, _KIND_CSS)
    return ""


@register.simple_tag(takes_context=True)
def use_script(context: template.Context, url: Url, kind: str = _KIND_JS) -> str:
    """Register an external URL on the active collector under the given kind.

    The kind reaches the registry unchanged, so a custom kind needs no tag of its own.
    """
    _register_asset(context, url, kind)
    return ""


@register.simple_tag(takes_context=True)
def use_module(context: template.Context, url: Url) -> str:
    """Register an ES module URL, the ``kind="module"`` shorthand for use_script."""
    _register_asset(context, url, _KIND_MODULE)
    return ""


@register.simple_tag(takes_context=True)
def asset(context: template.Context, reference: Url, *, version: object = None) -> str:
    """Return the public URL a reference names, ready for a raw `href` or `src`.

    An empty reference renders nothing, and no collector is needed or touched.
    """
    text = text_of(reference)
    if not text:
        return ""
    manager = get_asset_manager()
    request = cast("HttpRequest | None", context.get(REQUEST_KEY))
    url = manager.resolve_url(text)
    return manager.asset_url(url, request=request, version=version)


def _register_asset(context: template.Context, url: Url, kind: str) -> None:
    """Prepend an asset to the render's ``AssetCollector`` when context carries one.

    URL-tag assets are shared dependencies, so they go ahead of co-located files.
    """
    text = text_of(url)
    if not text:
        return
    collector = context.get(COLLECTOR_KEY)
    if not isinstance(collector, AssetCollector):
        return
    resolved = get_asset_manager().resolve_url(text)
    collector.add(CollectedAsset(url=resolved, kind=kind), prepend=True)


class InlineAssetNode(Node):
    """Render an inline asset body and push it onto the active collector.

    Nothing is emitted in place, the collector owns final placement in its slot.
    """

    def __init__(self, kind: str, nodelist: NodeList) -> None:
        """Store the asset kind and the block body for the render pass."""
        self.kind = kind
        self.nodelist = nodelist

    @override
    def render(self, context: template.Context) -> str:
        """Render the body, register the HTML on the collector, and emit nothing."""
        collector = context.get(COLLECTOR_KEY)
        if not isinstance(collector, AssetCollector):
            return ""
        body = self.nodelist.render(context)
        stripped = body.strip()
        if not stripped:
            return ""
        collector.add(CollectedAsset(url="", kind=self.kind, inline=stripped))
        return ""


@register.tag(name="#use_style")
def do_block_use_style(parser: Parser, _token: Token) -> InlineAssetNode:
    """Compile ``{% #use_style %}`` … ``{% /use_style %}`` into an inline CSS block."""
    nodelist = parser.parse(_END_BLOCK_USE_STYLE)
    parser.delete_first_token()
    return InlineAssetNode(kind=_KIND_CSS, nodelist=nodelist)


@register.tag(name="#use_script")
def do_block_use_script(parser: Parser, _token: Token) -> InlineAssetNode:
    """Compile ``{% #use_script %}`` … ``{% /use_script %}`` into an inline JS block."""
    nodelist = parser.parse(_END_BLOCK_USE_SCRIPT)
    parser.delete_first_token()
    return InlineAssetNode(kind=_KIND_JS, nodelist=nodelist)
