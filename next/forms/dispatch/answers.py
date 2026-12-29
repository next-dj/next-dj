"""The answer of an action as its run keeps it for a repeat, and the codec of it."""

import enum
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from django.http import HttpResponse, HttpResponseBase
from django.template.response import SimpleTemplateResponse

from next.utils import redirects

from .responses import HTTP_ERROR_FLOOR


if TYPE_CHECKING:
    from next.forms.runs import Outcome


_ON_SCREEN: Final = frozenset({204, 205})
"""The statuses that leave the page with the form where it is."""

_BODY_PREFIXES: Final = ("content-", "location", "x-next-")
_BODY_LENGTH: Final = "content-length"
_MAX_BODY: Final = 256 * 1024
"""The longest body kept for a repeat, as a cache may drop a claim with a larger one."""

_TEXT: Final = "utf-8"
_BYTES: Final = "latin-1"
"""The codec of a body that is no text, one character for every byte."""


@dataclass(frozen=True, slots=True)
class KeptPage:
    """The page of the form, which a repeat renders anew."""


@dataclass(frozen=True, slots=True)
class KeptRedirect:
    """A redirect, made again for the repeat."""

    status: int
    url: str


@dataclass(frozen=True, slots=True)
class KeptBody:
    """The bytes of an answer, for a repeat that is a partial request like the first."""

    is_partial: bool
    status: int
    content: bytes
    headers: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class KeptApart:
    """An answer in a slot of its own, kept for less time than the end of its run."""

    slot: str


type KeptAnswer = KeptPage | KeptRedirect | KeptBody | KeptApart


class _Kind(enum.StrEnum):
    """What tells one encoded answer from another."""

    PAGE = "page"
    REDIRECT = "redirect"
    BODY = "body"
    APART = "apart"


def spends(raw: HttpResponseBase | str | None, *, shown: bool) -> bool:
    """Whether the answer `raw` spends the number of its form.

    An error does not, nor does an answer that leaves the form on the screen, whose next
    press is a new one. `shown` tells that a `None` shows the page rather than a 204.
    """
    if raw is None:
        return shown
    if isinstance(raw, str):
        return True
    disposition = str(raw.get("Content-Disposition", "")).lower()
    return not (
        raw.streaming
        or raw.status_code in _ON_SCREEN
        or raw.status_code >= HTTP_ERROR_FLOOR
        or disposition.startswith("attachment")
    )


def _of_body(name: str) -> bool:
    """Whether the header `name` belongs to the body and goes with it to a repeat."""
    lowered = name.lower()
    return lowered != _BODY_LENGTH and lowered.startswith(_BODY_PREFIXES)


def kept_answer(
    raw: HttpResponseBase | str | None, *, is_partial: bool
) -> KeptAnswer | None:
    """Return what a repeat gets of the answer `raw`, `None` for one given only once."""
    if raw is None:
        return KeptPage()
    response = HttpResponse(raw) if isinstance(raw, str) else raw
    if redirects(response):
        return KeptRedirect(response.status_code, response["Location"])
    if not isinstance(response, HttpResponse) or (
        isinstance(response, SimpleTemplateResponse) and not response.is_rendered
    ):
        return None
    if len(response.content) > _MAX_BODY:
        return None
    headers = tuple((name, value) for name, value in response.items() if _of_body(name))
    return KeptBody(is_partial, response.status_code, response.content, headers)


def _spelled(content: bytes) -> tuple[str, str]:
    """Return `content` as text and the codec that gives the bytes back."""
    try:
        return content.decode(_TEXT), _TEXT
    except UnicodeDecodeError:
        return content.decode(_BYTES), _BYTES


def encode_answer(answer: KeptAnswer) -> "Outcome":
    """Return the plain JSON of `answer`, which any store keeps as it is."""
    match answer:
        case KeptRedirect(status, url):
            return {"kind": _Kind.REDIRECT.value, "status": status, "url": url}
        case KeptBody(is_partial, status, content, headers):
            body, codec = _spelled(content)
            return {
                "kind": _Kind.BODY.value,
                "partial": is_partial,
                "status": status,
                "body": body,
                "codec": codec,
                "headers": [list(pair) for pair in headers],
            }
        case KeptApart(slot):
            return {"kind": _Kind.APART.value, "slot": slot}
    return {"kind": _Kind.PAGE.value}


def decode_answer(outcome: "Outcome | None") -> KeptAnswer | None:
    """Return the answer `outcome` spells, `None` for any other kind."""
    match outcome:
        case {"kind": _Kind.PAGE}:
            return KeptPage()
        case {"kind": _Kind.REDIRECT, "status": int(status), "url": str(url)}:
            return KeptRedirect(status, url)
        case {
            "kind": _Kind.BODY,
            "partial": bool(is_partial),
            "status": int(status),
            "body": str(body),
            "codec": str(codec),
            "headers": list(headers),
        }:
            pairs = tuple((name, value) for name, value in headers)
            return KeptBody(is_partial, status, body.encode(codec), pairs)
        case {"kind": _Kind.APART, "slot": str(slot)}:
            return KeptApart(slot)
        case _:
            return None


__all__ = [
    "KeptAnswer",
    "KeptApart",
    "KeptBody",
    "KeptPage",
    "KeptRedirect",
    "decode_answer",
    "encode_answer",
    "kept_answer",
    "spends",
]
