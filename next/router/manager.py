"""The façade over the cut, digest and shed backends and the `$router` entry."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from django.apps import apps
from django.conf import settings
from django.urls import NoReverseMatch, get_script_prefix, reverse
from django.utils.translation import get_language

from next.backends import BackendRoot, resolve_setting_class
from next.caches import FORK, FRAMEWORK, ROUTES, SETTINGS, LruCache, lock
from next.conf.merge import FROZEN_DEFAULTS
from next.conf.router import (
    SCOPE,
    RouterScope,
    router_enabled,
    router_settings,
    speculation_eagerness,
)
from next.errors import SettingShapeError
from next.pages.manager import page
from next.pages.responses import shared_render
from next.partial.headers import CONTENT_TYPE
from next.partial.manager import partial_backend_manager
from next.paths import home_paths
from next.urlconfs import Urlconf, current_urlconf
from next.urls.scope import (
    RouteScope,
    moves_with_language,
    public_routes,
    route_scope,
    scope_url,
    visitor_scope,
)

from .backends import ChromeDigest, LoadShed, NavigationCut, VerifiedCut, ZoneShed
from .signals import router_backend_loaded
from .speculation import encoded_rules


if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.http import HttpRequest


type _DocumentKey = tuple[Urlconf | None, str, str | None, str | None]
"""The URLconf, the script prefix, the language and the digest a visitor alone gets.

The language is `None` where no address moves with it, the digest where all rows show.
"""

_ADMIN_APP: Final = "django.contrib.admin"
_ADMIN_INDEX: Final = "admin:index"
_DOCUMENTS: Final = 128
_KEYS: Final = ("CUT", "DIGEST", "SHED")


def _path_prefix(url: object) -> str | None:
    """Return the path a `STATIC_URL` or `MEDIA_URL` names, `None` for none."""
    if not isinstance(url, str) or not url:
        return None
    path = urlsplit(url).path
    return path if path.startswith("/") else f"/{path}"


def _admin_prefix(urlconf: Urlconf | None = None) -> str | None:
    """Return the URL prefix of the admin site when it is installed and mounted."""
    if not apps.is_installed(_ADMIN_APP):
        return None
    try:
        return reverse(_ADMIN_INDEX, urlconf=urlconf)
    except NoReverseMatch:
        return None


def _partial(prefixes: Iterable[str | None]) -> tuple[str, ...]:
    """Return each prefix once, less the empty ones and those of the whole site."""
    whole = {"/", get_script_prefix()}
    return tuple(dict.fromkeys(p for p in prefixes if p and p not in whole))


def asset_prefixes() -> tuple[str, ...]:
    """Return the paths of `STATIC_URL` and `MEDIA_URL`, served outside the URLconf.

    Django reads an unset `MEDIA_URL` as the script prefix, which names no path of it.
    """
    urls = (getattr(settings, "STATIC_URL", None), getattr(settings, "MEDIA_URL", None))
    return _partial(map(_path_prefix, urls))


def exclude_prefixes(urlconf: Urlconf | None = None) -> tuple[str, ...]:
    """Return the path prefixes the client router never owns, derived ones first.

    The admin is looked up in `urlconf`, the active one by default. Under `pages` the
    table bounds the router, so no document names the admin.
    """
    current = router_settings()
    bounded = current.scope is RouterScope.PAGES
    admin = None if bounded else _admin_prefix(urlconf)
    return _partial((*asset_prefixes(), admin, *current.exclude))


def _seconds(value: float) -> float | int:
    """Return a whole number of seconds as an integer, which encodes shorter."""
    return int(value) if value.is_integer() else value


def _gated(request: HttpRequest, urlconf: Urlconf | None) -> RouteScope | None:
    """Return the table the visitor of `request` alone gets, `None` while all rows show.

    A render a shared cache may store reads it as signed out, so it shows no visitor.
    """
    if public_routes(urlconf):
        return None
    return visitor_scope(None if shared_render(request) else request)


def router_entry(table: RouteScope | None) -> str:
    """Return the encoded `$router` entry naming `table`, `None` outside `pages`.

    `routes` stands in for `scope` under `pages`, `type` names a custom content type.
    """
    current = router_settings()
    owned: dict[str, object] = (
        {"scope": current.scope} if table is None else {"routes": scope_url(table)}
    )
    entry: dict[str, object] = {
        **owned,
        "exclude": list(exclude_prefixes()),
        "foreign": current.foreign,
        "prefetch": current.prefetch,
        "prefetch_delay": _seconds(current.prefetch_delay),
        "prefetch_ttl": _seconds(current.prefetch_ttl),
        "prefetch_shell_ttl": _seconds(current.prefetch_shell_ttl),
        "prefetch_entries": current.prefetch_entries,
        "press": current.press,
        "snapshots": current.snapshots,
        "progress": current.progress,
        "progress_delay": _seconds(current.progress_delay),
        "transitions": current.transitions,
        "intercept": current.intercept,
        "links": list(current.links_containers) if current.links_enabled else None,
        "homes": sorted(home_paths()) if current.links_enabled else None,
    }
    content_type = partial_backend_manager.get().content_type
    if content_type != CONTENT_TYPE:
        entry["type"] = content_type
    return json.dumps(entry, separators=(",", ":"))


def speculation_rules(table: RouteScope | None) -> str:
    """Return the encoded rules `ROUTER["SPECULATION"]` asks for, empty while unset.

    Under `pages` the rules name the routes of `table`, the one the visitor gets.
    """
    current = router_settings()
    eagerness = speculation_eagerness(current.speculation)
    if eagerness is None:
        return ""
    if table is None:
        return encoded_rules(eagerness, current.scope, exclude_prefixes())
    pages = table.patterns(page=True)
    if not pages:
        return ""
    others = table.patterns(page=False)
    return encoded_rules(eagerness, current.scope, exclude_prefixes(), pages, others)


def _seam[T](
    key: str,
    dotted: str,
    *,
    base: BackendRoot[T],
    shipped: BackendRoot[T],
    base_path: str,
) -> T:
    """Build the backend a seam path names, read from `router_settings()`."""
    if dotted == FROZEN_DEFAULTS[SCOPE][key]:
        return shipped()
    return resolve_setting_class(
        key, scope=SCOPE, base=base, shipped=shipped, base_path=base_path
    )()


@dataclass(frozen=True, slots=True)
class _Seams:
    """The cut, the digest and the shed one read of the `ROUTER` settings builds."""

    cut: NavigationCut
    digest: ChromeDigest
    shed: ZoneShed
    paths: tuple[str, str, str]

    def announce(self) -> None:
        """Send `router_backend_loaded` per backend, its `ROUTER` entry as `config`."""
        backends = (self.cut, self.digest, self.shed)
        for key, dotted, backend in zip(_KEYS, self.paths, backends, strict=True):
            router_backend_loaded.send(
                sender=type(backend), config={key: dotted}, instance=backend
            )


def _seams() -> _Seams:
    """Build the cut, the digest and the shed their `ROUTER` keys name."""
    current = router_settings()
    return _Seams(
        paths=(current.cut, current.digest, current.shed),
        cut=_seam(
            "CUT",
            current.cut,
            base=NavigationCut,
            shipped=VerifiedCut,
            base_path="next.router.NavigationCut",
        ),
        digest=_seam(
            "DIGEST",
            current.digest,
            base=ChromeDigest,
            shipped=ChromeDigest,
            base_path="next.router.ChromeDigest",
        ),
        shed=_seam(
            "SHED",
            current.shed,
            base=ZoneShed,
            shipped=LoadShed,
            base_path="next.router.ZoneShed",
        ),
    )


class ClientRouterManager:
    """Hold the cut, digest and shed backends, built once, and the `$router` entry.

    The backends are named by `ROUTER["CUT"]`, `ROUTER["DIGEST"]` and `ROUTER["SHED"]`.
    """

    def __init__(self) -> None:
        """Hold nothing until the first navigation or routed document."""
        self.composed: bool | None = None
        self._lock = lock()
        self._seams: _Seams | None = None
        self._documents = LruCache[_DocumentKey, tuple[str, str]](_DOCUMENTS)

    def forget(self) -> None:
        """Drop the backends, the entry and the rules, so a next use reads settings.

        It waits out a build under way, so no backend of the old settings outlives it.
        """
        with self._lock:
            self._seams = None
            self._documents.clear()

    def _built(self) -> _Seams:
        """Build the backends under the lock unless a racer did, then announce them."""
        built = None
        with self._lock:
            seams = self._seams
            if seams is None:
                seams = self._seams = built = _seams()
        if built is not None:
            built.announce()
        return seams

    def cut(self) -> NavigationCut:
        """Return the cut `ROUTER["CUT"]` names, built on the first call."""
        return (self._seams or self._built()).cut

    def digest(self) -> ChromeDigest:
        """Return the digest `ROUTER["DIGEST"]` names, built on the first call."""
        return (self._seams or self._built()).digest

    def shed(self) -> ZoneShed:
        """Return the prefetch shed `ROUTER["SHED"]` names, built on the first call."""
        return (self._seams or self._built()).shed

    def document(self, request: HttpRequest) -> tuple[str, str]:
        """Return the `$router` entry and the rules of the table `request` gets.

        A table all visitors share is held per place alone. The language is read only
        where it moves an address, as this runs on every routed page.
        """
        urlconf = current_urlconf()
        language = get_language() if moves_with_language(urlconf) else None
        pages = router_settings().scope is RouterScope.PAGES
        gated = _gated(request, urlconf) if pages else None
        digest = None if gated is None else gated.digest
        key = (urlconf, get_script_prefix(), language, digest)
        found = self._documents.get(key)
        if found is None:
            table = route_scope() if pages and gated is None else gated
            found = self._documents[key] = (
                router_entry(table),
                speculation_rules(table),
            )
        return found

    def entry(self, request: HttpRequest) -> str:
        """Return the encoded `$router` entry of the table `request` gets."""
        return self.document(request)[0]

    def speculation(self, request: HttpRequest) -> str:
        """Return the encoded speculation rules of the table `request` gets."""
        return self.document(request)[1]


client_router = ClientRouterManager()
FORK.attach(client_router.forget)


def forget_router(**kwargs: object) -> None:
    """Reset the router on a settings reload, recomposing pages once it switches.

    Only an enabled router splices the slot tag, so a misshapen `ROUTER` recomposes too.
    """
    client_router.forget()
    try:
        enabled: bool | None = router_enabled()
    except SettingShapeError:
        enabled = None
    if client_router.composed is not enabled:
        page.clear_template_caches()
    client_router.composed = enabled


SETTINGS.attach(client_router.forget)
ROUTES.attach(client_router.forget)
FRAMEWORK.attach(forget_router)


__all__ = [
    "ClientRouterManager",
    "asset_prefixes",
    "client_router",
    "exclude_prefixes",
    "forget_router",
    "router_entry",
    "speculation_rules",
]
