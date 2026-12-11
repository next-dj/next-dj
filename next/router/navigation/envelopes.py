"""The envelopes a navigation answers with, and the responses passed in their place."""

from __future__ import annotations

import re
from html import unescape
from typing import TYPE_CHECKING, Final

from django.conf import settings
from django.http import HttpResponse
from django.template.response import SimpleTemplateResponse
from django.utils.html import escape

from next.assets.nonce import resolve_nonce
from next.assets.runtime import (
    CONSENT_PAYLOAD_KEY,
    RESERVED_PAYLOAD_KEYS,
    SCRIPTS_PAYLOAD_KEY,
    dropped_script,
)
from next.csrf import csrf_payload, secret_changed
from next.pages.loaders import layout_chain, template_source
from next.pages.metadata.resolve import published_metadata
from next.pages.paths import page_template_path
from next.pages.responses import never_store
from next.partial import keys
from next.partial.headers import set_partial_vary
from next.partial.manager import partial_backend_manager
from next.partial.patches import Patches, PatchResponse, redirected
from next.router.digest import body_bounds, chrome_zones, zone_html
from next.router.markers import CutKind

from .clearing import clearing, stamp
from .intent import origin_path, target_href
from .shell import layouts_payload, swapped


if TYPE_CHECKING:
    from pathlib import Path

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    from next.assets.collector import AssetCollector
    from next.router.markers import Cut, ScannedLayout, ScannedPage

    from .state import Routing


_REDIRECTS: Final = range(300, 400)
_ERRORS: Final = 400
_HTML: Final = "text/html"
_TITLE: Final = re.compile(
    r"<title(?:\s[^>]*)?>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL
)
_REPRESENTATION: Final = frozenset(
    {
        "cache-control",
        "content-encoding",
        "content-length",
        "content-type",
        "etag",
        "expires",
        "last-modified",
        "vary",
    }
)
"""The headers of an error page that describe its HTML, which its envelope replaces."""


def _assets(patches: Patches, collector: AssetCollector | None) -> None:
    """Record the assets of the whole page, which the client registry deduplicates."""
    if collector is not None:
        patches.page_assets(collector)


def _context(collector: AssetCollector | None) -> dict[str, object]:
    """Return the client context of the page without the framework payload keys."""
    if collector is None:
        return {}
    return {
        name: value
        for name, value in collector.js_context_wire().items()
        if name not in RESERVED_PAYLOAD_KEYS
    }


def _chrome_zones(patches: Patches, shell: ScannedPage, layout: ScannedLayout) -> None:
    """Morph every zone in the kept chrome, a DOM no-op for one that did not change."""
    html = shell.html
    for name, bounds in chrome_zones(html, shell.response_id, layout.slot):
        patches.morph({keys.ZONE: name}, zone_html(html, bounds, shell.response_id))


def _dropped(page: Path, script: str) -> dict[str, str | None]:
    """Return the script that sent the page to load and the template that holds it.

    Of the page template and its layouts, the first whose source holds the tag counts.
    """
    sources = (page_template_path(page), *layout_chain(page))
    held = (path for path in sources if script in (template_source(path) or ""))
    found = next(held, None)
    return {"script": script, "template": None if found is None else str(found)}


def navigation_envelope(
    request: HttpRequest,
    routed: Routing,
    shell: ScannedPage,
    cut: Cut,
    *,
    shared: bool,
    complete: bool,
) -> Patches:
    """Build the envelope of one navigation through `Patches`.

    `complete` marks a prefetch that the navigation after it applies without a refetch.
    """
    patches = Patches(request)
    href = target_href(request)
    kept_count = len(cut.kept)
    fields: dict[str, object] = {
        keys.LAYOUTS: layouts_payload(shell, kept_count),
        keys.ROOT: shell.root,
    }
    if cut.kind is CutKind.VISIT or (cut.kind is CutKind.BODY and shell.body is None):
        patches.redirect(href)
        if cut.script is not None and settings.DEBUG:
            fields[keys.DROPPED] = _dropped(routed.file_path, cut.script)
        return patches.navigation(fields)
    if cut.kind is CutKind.SLOT:
        layout = shell.layouts[kept_count - 1]
        patches.morph({keys.SLOT: layout.ident}, swapped(shell, cut))
        _chrome_zones(patches, shell, layout)
    else:
        patches.morph({keys.BODY: True}, swapped(shell, cut))
    _history(patches, request)
    resolved = published_metadata(request)
    if resolved is not None:
        patches.head(resolved)
    collector = routed.render.collector
    patches.replace_context(_context(collector))
    _assets(patches, collector)
    if secret_changed(request):
        patches.set_csrf(csrf_payload(request))
    payload = routed.render.payload
    fields[keys.NONCE] = resolve_nonce(request)
    fields[keys.SCRIPTS] = payload.get(SCRIPTS_PAYLOAD_KEY)
    fields[keys.CONSENT] = payload.get(CONSENT_PAYLOAD_KEY)
    fields[keys.SHARED] = shared
    if complete:
        fields[keys.COMPLETE] = True
    return patches.navigation(fields)


def visit_envelope(request: HttpRequest) -> Patches:
    """Build the envelope that answers a navigation with a hard load of its URL.

    A path opening with `//` loads as the single-slash path, never as another host.
    """
    return Patches(request).redirect(target_href(request))


def answered(patches: Patches, status: int = 200) -> HttpResponse:
    """Return the envelope response of a navigation, never stored."""
    backend = partial_backend_manager.get()
    body = backend.serialize_envelope(patches.envelope())
    return PatchResponse(
        body, content_type=backend.content_type, version=patches.version, status=status
    )


def _history(patches: Patches, request: HttpRequest) -> None:
    """Queue the url op of the target, a replace when the client already shows it."""
    href = target_href(request)
    if origin_path(request) == href:
        patches.replace_url(href)
    else:
        patches.push_url(href)


def _error_page(response: HttpResponse) -> tuple[str, str]:
    """Return the body markup and the title of an error page, other text escaped."""
    if isinstance(response, SimpleTemplateResponse):
        response.render()
    text = response.content.decode(response.charset, errors="replace")
    if not response.get("Content-Type", "").startswith(_HTML):
        return escape(text), ""
    bounds = body_bounds(text)
    body = text if bounds is None else text[bounds[0] : bounds[1]]
    found = _TITLE.search(text)
    title = "" if found is None else " ".join(unescape(found[1]).split())
    return body, title


def failed(response: HttpResponseBase, request: HttpRequest) -> HttpResponseBase:
    """Answer a navigation with the envelope of its error page, its status kept.

    The page replaces the body. A stream, and a page whose inline script no swap would
    run, go out as they are, the client landing or loading them itself.
    """
    if not isinstance(response, HttpResponse):
        return response
    body, title = _error_page(response)
    if dropped_script(body, lambda: resolve_nonce(request)) is not None:
        return response
    patches = Patches(request).morph({keys.BODY: True}, body)
    _history(patches, request)
    patches.title(title)
    patches.navigation({keys.LAYOUTS: [], keys.NONCE: resolve_nonce(request)})
    sent = answered(patches, response.status_code)
    for name, value in response.items():
        if name.lower() not in _REPRESENTATION:
            sent[name] = value
    sent.cookies.update(response.cookies)
    return sent


def redirects(response: HttpResponseBase) -> bool:
    """Whether `response` is a redirect with a `Location` the router's fetch follows."""
    return response.status_code in _REDIRECTS and response.has_header("Location")


def _hidden(response: HttpResponseBase, request: HttpRequest) -> bool:
    """Whether `response` redirects past a clear or a CSRF token the client must see."""
    if not redirects(response):
        return False
    return clearing(request) or secret_changed(request)


def _visit(response: HttpResponseBase, request: HttpRequest) -> HttpResponse:
    """Return the envelope that loads the target of `response`, with its cookies.

    A `Location` that is no http or https URL raises `UnsafeHrefError`, a 400.
    """
    patches = redirected(request, response["Location"], base=target_href(request))
    sent = answered(patches)
    sent.cookies.update(response.cookies)
    return sent


def errs(response: HttpResponseBase) -> bool:
    """Whether `response` answers with a client or a server error status."""
    return response.status_code >= _ERRORS


def passed(response: HttpResponseBase, request: HttpRequest) -> HttpResponseBase:
    """Send a response the page answered in place of its render, private and stamped.

    The router's fetch follows a redirect unseen, so one that must clear rides a visit,
    and an error page lands as an envelope.
    """
    if _hidden(response, request):
        return stamp(_visit(response, request), request)
    if errs(response):
        response = failed(response, request)
    never_store(response)
    set_partial_vary(response)
    return stamp(response, request)


__all__ = [
    "answered",
    "errs",
    "failed",
    "navigation_envelope",
    "passed",
    "redirects",
    "visit_envelope",
]
