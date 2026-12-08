"""The admissions one request already holds, so a page is asked once a request."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from next.conf.sentinels import UNSET
from next.requests import held_next, next_of

from .visits import hand_back, visit_request


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.conf.sentinels import Unset
    from next.deps.context import ResolutionContext

    from .graph import Step


_NONE: Final[Mapping[int, object]] = MappingProxyType({})
_NO_STEPS: Final[frozenset[int]] = frozenset()


def _declared(steps: tuple[Step, ...] | None, among: Iterable[int]) -> frozenset[int]:
    """Return the indices among `among` whose step `steps` declares a guard step."""
    if steps is None:
        return _NO_STEPS
    return frozenset(index for index in among if steps[index].guard)


@dataclass(slots=True)
class Grant:
    """One admission of a page to a user under the URL kwargs it was asked with.

    `taken` holds guard step returns by index, `asked` the steps a render asks again.
    """

    page_path: Path
    url_kwargs: dict[str, object]
    user: object
    visit_url: str | Unset | None = None
    steps: tuple[Step, ...] | None = None
    taken: Mapping[int, object] = _NONE
    asked: frozenset[int] = _NO_STEPS

    def holds(self, steps: tuple[Step, ...], visit_url: str | Unset | None) -> bool:
        """Whether the guard `steps` already answered a visit of `visit_url`."""
        return self.steps is steps and self.visit_url == visit_url


def granted(
    request: object, page_path: Path, url_kwargs: Mapping[str, object]
) -> Grant | None:
    """Return the grant `request` holds for a page, its URL kwargs and its user."""
    namespace = held_next(request)
    held = None if namespace is None else namespace.grants
    if held is None:
        return None
    user = getattr(request, "user", None)
    for grant in held:
        if (
            grant.user is user
            and grant.page_path == page_path
            and grant.url_kwargs == url_kwargs
        ):
            return grant
    return None


def keep_grant(request: object, grant: Grant) -> None:
    """Keep `grant` on `request`, making the list on the first one."""
    namespace = next_of(request)
    held = namespace.grants
    if held is None:
        namespace.grants = [grant]
    else:
        held.append(grant)


class GuardVisit:
    """The visit an admission asked, built once a later render asks a guard step."""

    __slots__ = ("_visit", "request", "steps", "url")

    def __init__(
        self, steps: frozenset[int], request: HttpRequest, url: str | None
    ) -> None:
        """Hold the guard steps to ask and the URL of their visit, built later."""
        self.steps = steps
        self.request = request
        self.url = url
        self._visit: HttpRequest | None = None

    @contextmanager
    def asking(self, context: ResolutionContext) -> Iterator[ResolutionContext]:
        """Yield `context` over the visit, handed back to the live request on exit."""
        visit = self._visit
        if visit is None:
            visit = self._visit = visit_request(self.request, self.url)
        try:
            yield replace(context, request=visit)
        finally:
            hand_back(visit, self.request)


@dataclass(frozen=True, slots=True)
class GuardSeed:
    """What an admission hands a context run of its page, `taken` in place of a call."""

    taken: Mapping[int, object] = _NONE
    visit: GuardVisit | None = None


_NO_SEED: Final = GuardSeed()


def guard_seed(
    request: HttpRequest | None,
    page_path: Path,
    url_kwargs: Mapping[str, object],
    steps: tuple[Step, ...],
) -> GuardSeed:
    """Return what the admission of a page on `request` hands a run of `steps`.

    A guard step a handler spent or a re-render forgot asks the visit, never the POST.
    """
    if request is None:
        return _NO_SEED
    namespace = held_next(request)
    held = None if namespace is None else namespace.grants
    if held is None:
        return _NO_SEED
    for grant in held:
        if (
            grant.steps is steps
            and grant.user is getattr(request, "user", None)
            and grant.page_path == page_path
            and grant.url_kwargs == url_kwargs
        ):
            url = grant.visit_url
            if not grant.asked or url is UNSET:
                return GuardSeed(grant.taken)
            return GuardSeed(grant.taken, GuardVisit(grant.asked, request, url))
    return _NO_SEED


def spend_grants(request: object) -> None:
    """Drop what the guard steps of every grant returned, the grants themselves kept.

    A handler may change what any step reads, so a render after it calls each again.
    """
    namespace = held_next(request)
    held = None if namespace is None else namespace.grants
    for grant in held or ():
        grant.asked = _declared(grant.steps, range(len(grant.steps or ())))
        grant.taken = _NONE


def forget_result(request: object, value: object) -> None:
    """Drop every guard result that is `value`, so the step that gave it runs again."""
    namespace = held_next(request)
    held = None if namespace is None else namespace.grants
    for grant in held or ():
        dropped = [index for index, taken in grant.taken.items() if taken is value]
        if dropped:
            grant.asked |= _declared(grant.steps, dropped)
            grant.taken = {
                index: taken
                for index, taken in grant.taken.items()
                if index not in dropped
            }


__all__ = [
    "Grant",
    "GuardSeed",
    "GuardVisit",
    "forget_result",
    "granted",
    "guard_seed",
    "keep_grant",
    "spend_grants",
]
