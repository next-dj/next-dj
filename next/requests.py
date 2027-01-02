"""The request vocabulary every layer shares, and `request.next` that carries it.

Foundation holds the namespace so an area of any layer keeps its state in one slot.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, Literal, final, overload, override

from django.core.exceptions import ImproperlyConfigured

from next.caches import lock
from next.conf.sentinels import UNSET
from next.utils import meta_key
from next.wire import SEC_FETCH_SITE


if TYPE_CHECKING:
    from django.http import HttpRequest

    from next.components.info import ComponentInfo
    from next.conf.sentinels import Unset
    from next.consent.markers import Consent
    from next.defer.state import RequestState
    from next.forms.origin import OriginMatch
    from next.forms.passes import PassToken
    from next.forms.runs import FormNumbers
    from next.forms.uid import SentForm
    from next.pages.access import PageRefusal
    from next.pages.grants import Grant
    from next.pages.metadata.markers import ResolvedMetadata
    from next.pages.responses import SharedOffer
    from next.partial.headers import PartialIntent
    from next.site.config import DeclaredOrigin


class RequestKind(enum.StrEnum):
    """What a request to a next.dj view asks for."""

    PAGE = "page"
    """A full page, a browser document or speculation."""

    ACTION = "action"
    """A form action dispatch."""

    ZONE = "zone"
    """The zones of a page a partial request names."""

    BOUNDARY = "boundary"
    """One boundary a token reloads."""

    NAVIGATE = "navigate"
    """A client router navigation or prefetch."""

    BARE = "bare"
    """Any request to a page outside the protocol, which no participant claims."""


class PrefetchDepth(enum.StrEnum):
    """How much of a page a router prefetch asks for, which `request.next.depth` names.

    A shell runs no deferred job, and a full prefetch is the page a press may show.
    """

    SHELL = "shell"
    FULL = "full"


class Purpose(enum.StrEnum):
    """Why a page view rendered, which `request.next.purpose` names."""

    DOCUMENT = "document"
    NAVIGATE = "navigate"
    PREFETCH = "prefetch"
    SPECULATION = "speculation"


@dataclass(frozen=True, slots=True)
class RequestInfo:
    """What next.dj tells user code about the request a page view serves."""

    purpose: Purpose = Purpose.DOCUMENT
    depth: PrefetchDepth | None = None


NEXT_ATTR: Final = "next"
"""The request attribute next.dj keeps its state under, read by user code."""

CSRF_HELD_META: Final = "CSRF_COOKIE"
"""The `META` key Django holds the CSRF secret under, which `token_contract` checks."""

COOKIE: Final = "Cookie"
"""The request header that marks a response as one visitor's, never shared."""

_MARKING: Final = lock()

_INFOS: Final[dict[tuple[Purpose, PrefetchDepth | None], RequestInfo]] = {
    key: RequestInfo(*key)
    for key in (
        (Purpose.DOCUMENT, None),
        (Purpose.NAVIGATE, None),
        (Purpose.SPECULATION, None),
        (Purpose.PREFETCH, PrefetchDepth.SHELL),
        (Purpose.PREFETCH, PrefetchDepth.FULL),
    )
}
_DOCUMENT: Final = _INFOS[Purpose.DOCUMENT, None]


@final
class RequestNext:
    """What next.dj keeps on one request, which user code reads as `request.next`.

    Only `purpose` and `depth` are public, every other attribute is internal.
    """

    __slots__ = (
        "boundary_token",
        "component_lookups",
        "consent",
        "csrf_deferred",
        "csrf_payload",
        "defer",
        "dep_cache",
        "form_numbers",
        "fresh_render",
        "grants",
        "info",
        "intent",
        "metadata",
        "nonce",
        "origin_match",
        "personal_render",
        "realtime_visitor",
        "refusal",
        "renamed_record",
        "response_id",
        "reused_render",
        "root",
        "router_clear",
        "sent_form",
        "session_ended",
        "shared_offer",
        "shared_render",
        "signings",
        "site_declared",
        "site_indexable",
        "site_origin",
        "vary",
        "wizard_loads",
        "wizard_passes",
    )

    def __init__(self) -> None:
        """Store every slot once, so no read of an unset one ever raises."""
        self.info: RequestInfo = _DOCUMENT
        self.root: RequestNext | None = None
        self.defer: RequestState | None = None
        self.boundary_token: str | None = None
        self.intent: PartialIntent | None = None
        self.grants: list[Grant] | None = None
        self.csrf_deferred = False
        self.csrf_payload: tuple[str | None, dict[str, str]] | None = None
        self.nonce: str | Unset | None = UNSET
        self.component_lookups: dict[tuple[str, str], ComponentInfo] | None = None
        self.origin_match: OriginMatch | Unset | None = UNSET
        self.wizard_loads: dict[str, object] | None = None
        self.wizard_passes: dict[tuple[str, str], PassToken | None] | None = None
        self.form_numbers: FormNumbers | None = None
        self.sent_form: SentForm | None = None
        self.renamed_record: tuple[str | None, str | None, str] | None = None
        self.signings = 0
        self.session_ended = False
        self.dep_cache: dict[str, Any] | None = None
        self.consent: Consent | None = None
        self.site_origin: tuple[str, str] | None = None
        self.site_declared: DeclaredOrigin | Unset = UNSET
        self.site_indexable: bool | Unset = UNSET
        self.shared_render = False
        self.shared_offer: SharedOffer | None = None
        self.personal_render = False
        self.reused_render = False
        self.fresh_render = False
        self.vary: tuple[str, ...] = ()
        self.response_id: str | None = None
        self.metadata: ResolvedMetadata | None = None
        self.router_clear: str | None = None
        self.realtime_visitor: str | None = None
        self.refusal: PageRefusal | None = None

    @property
    def purpose(self) -> Purpose:
        """Return why the page view rendered, a document when no view named one."""
        return self.info.purpose

    @property
    def depth(self) -> PrefetchDepth | None:
        """Return how much of the page a router prefetch asks for."""
        return self.info.depth

    @override
    def __repr__(self) -> str:
        """Show the public attributes only."""
        return f"<RequestNext purpose={self.purpose!r} depth={self.depth!r}>"

    def fork(self) -> RequestNext:
        """Return the namespace of a visit, every slot by value and its root this one's.

        The dependency cache, the token, the origin match and the grants start afresh.
        """
        made = RequestNext.__new__(RequestNext)
        for name in RequestNext.__slots__:
            setattr(made, name, getattr(self, name))
        made.dep_cache = None
        made.boundary_token = None
        made.origin_match = UNSET
        made.grants = None
        made.root = self.root or self
        return made

    def mark_vary(self, header: str) -> None:
        """Add `header` to `vary`, under a lock as the jobs of a render mark at once."""
        if header not in self.vary:
            with _MARKING:
                self.vary = tuple(dict.fromkeys((*self.vary, header)))

    def adopt(self, visit: RequestNext) -> None:
        """Take from `visit` what its render set for the live response to follow."""
        if visit.personal_render:
            self.personal_render = True
        if visit.fresh_render:
            self.fresh_render = True
        for header in visit.vary:
            self.mark_vary(header)
        if visit.nonce is not UNSET:
            self.nonce = visit.nonce


def _foreign(held: object) -> ImproperlyConfigured:
    """Return the error for a value under `request.next` that next.dj did not set."""
    return ImproperlyConfigured(
        f"request.{NEXT_ATTR} holds a {type(held).__name__}, but next.dj owns "
        f"request.{NEXT_ATTR} and refuses any other value there. Keep project state "
        "under another attribute name."
    )


def next_of(request: object) -> RequestNext:
    """Return `request.next`, made on the first call whichever thread asks."""
    held = getattr(request, NEXT_ATTR, UNSET)
    if type(held) is RequestNext:
        return held
    if held is not UNSET:
        raise _foreign(held)
    made: object = vars(request).setdefault(NEXT_ATTR, RequestNext())
    if type(made) is not RequestNext:
        raise _foreign(made)
    return made


def fork_next(request: object, visit: object) -> None:
    """Give `visit` a fork of `request.next`, the namespace of a visit of its own."""
    vars(visit)[NEXT_ATTR] = next_of(request).fork()


def held_next(request: object) -> RequestNext | None:
    """Return `request.next`, `None` while no writer has made one yet."""
    held = getattr(request, NEXT_ATTR, UNSET)
    if type(held) is RequestNext:
        return held
    if held is UNSET:
        return None
    raise _foreign(held)


@overload
def mark_purpose(
    request: HttpRequest, purpose: Literal[Purpose.PREFETCH], depth: PrefetchDepth
) -> None: ...
@overload
def mark_purpose(
    request: HttpRequest,
    purpose: Literal[Purpose.DOCUMENT, Purpose.NAVIGATE, Purpose.SPECULATION],
) -> None: ...
def mark_purpose(
    request: HttpRequest, purpose: Purpose, depth: PrefetchDepth | None = None
) -> None:
    """Point `request.next` at the shared info of `purpose` at `depth`.

    Only a prefetch carries a depth, and any other pair is a `KeyError`.
    """
    next_of(request).info = _INFOS[purpose, depth]


def mark_vary(request: HttpRequest | None, header: str) -> None:
    """Mark the response of `request` as one that depends on the request `header`."""
    if request is not None:
        next_of(request).mark_vary(header)


def vary_of(request: object) -> tuple[str, ...]:
    """Return the request headers the response of `request` is marked to depend on."""
    held = held_next(request)
    return () if held is None else held.vary


def root_of(request: object) -> RequestNext:
    """Return the namespace `request.next` forked from, itself outside a visit."""
    namespace = next_of(request)
    return namespace.root or namespace


def purpose_of(request: object) -> Purpose:
    """Return the purpose `request.next` names, a document when no view set one."""
    held = held_next(request)
    return Purpose.DOCUMENT if held is None else held.info.purpose


_SITE_KEY: Final = meta_key(SEC_FETCH_SITE)
_SAME_ORIGIN: Final = "same-origin"


def cross_site(request: HttpRequest) -> bool:
    """Whether the browser reports the request as made from another origin."""
    site = request.META.get(_SITE_KEY)
    return site is not None and site != _SAME_ORIGIN


def depth_of(request: object) -> PrefetchDepth | None:
    """Return the prefetch depth `request.next` names, `None` for any other request."""
    held = held_next(request)
    return None if held is None else held.info.depth


__all__ = [
    "COOKIE",
    "CSRF_HELD_META",
    "NEXT_ATTR",
    "PrefetchDepth",
    "Purpose",
    "RequestInfo",
    "RequestKind",
    "RequestNext",
    "cross_site",
    "depth_of",
    "fork_next",
    "held_next",
    "mark_purpose",
    "mark_vary",
    "next_of",
    "purpose_of",
    "root_of",
    "vary_of",
]
