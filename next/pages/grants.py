"""The admissions one request already holds, so a page is asked once a request."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from next.requests import held_next, next_of

from .visits import hand_back, opened, visit_request


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping
    from pathlib import Path

    from django.http import HttpRequest

    from next.deps.context import ResolutionContext

    from .graph import Step
    from .visits import Visit


_NONE: Final[Mapping[int, object]] = MappingProxyType({})
_NO_ROWS: Final[Mapping[str, object]] = MappingProxyType({})
_NO_STEPS: Final[frozenset[int]] = frozenset()


def _declared(steps: tuple[Step, ...] | None, among: Iterable[int]) -> frozenset[int]:
    """Return the indices among `among` whose step `steps` declares a guard step."""
    if steps is None:
        return _NO_STEPS
    return frozenset(index for index in among if steps[index].guard)


@dataclass(slots=True)
class Grant:
    """One admission of a page to a user under the URL kwargs it was asked with.

    `taken` and `rows` hold what it ran and loaded, `asked` what a render asks again,
    and `sectioned` whether the answer of the section over an intercept still stands.
    """

    page_path: Path
    url_kwargs: dict[str, object]
    user: object
    visit: Visit | None = None
    steps: tuple[Step, ...] | None = None
    taken: Mapping[int, object] = _NONE
    rows: Mapping[str, object] = _NO_ROWS
    asked: frozenset[int] = _NO_STEPS
    sectioned: bool = False

    def holds(self, steps: tuple[Step, ...], visit: Visit | None) -> bool:
        """Whether the guard `steps` already answered `visit`."""
        return self.steps is steps and self.visit == visit

    def keep_answers(
        self, steps: tuple[Step, ...], taken: Mapping[int, object]
    ) -> None:
        """Keep what asking `steps` again took, in place of the last answers."""
        self.steps = steps
        self.taken = taken
        self.rows = _NO_ROWS
        self.asked = _NO_STEPS
        self.sectioned = True

    def rides(self, visit: Visit) -> bool:
        """Whether a render of `visit` takes it, a rule alone only one without a URL."""
        if self.steps is None:
            return visit.url is None
        return self.visit == visit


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

    __slots__ = ("_built", "request", "steps", "visit")

    def __init__(
        self, steps: frozenset[int], request: HttpRequest, visit: Visit
    ) -> None:
        """Hold the guard steps to ask and their visit, its request built later."""
        self.steps = steps
        self.request = request
        self.visit = visit
        self._built: HttpRequest | None = None

    @contextmanager
    def asking(self, context: ResolutionContext) -> Iterator[ResolutionContext]:
        """Yield `context` over the visit, handed back to the live request on exit."""
        built = self._built
        if built is None:
            visit = self.visit
            built = self._built = visit_request(self.request, visit.url, visit.match)
        try:
            yield replace(context, request=built)
        finally:
            hand_back(built, self.request)


@dataclass(frozen=True, slots=True)
class GuardSeed:
    """What an admission hands a context run of its page, `taken` in place of a call.

    `rows` holds the rows its visit loaded, which the run reads instead of a query.
    """

    taken: Mapping[int, object] = _NONE
    visit: GuardVisit | None = None
    rows: Mapping[str, object] = _NO_ROWS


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
    grant = granted(request, page_path, url_kwargs)
    if grant is None or grant.steps is not steps:
        return _NO_SEED
    visit = grant.visit
    if not grant.asked or visit is None:
        return GuardSeed(grant.taken, rows=grant.rows)
    return GuardSeed(grant.taken, GuardVisit(grant.asked, request, visit), grant.rows)


def _held(request: object) -> Iterable[Grant]:
    """Return the grants `request` keeps, none while no admission made one."""
    namespace = held_next(request)
    return () if namespace is None else namespace.grants or ()


def _spend(grants: Iterable[Grant]) -> None:
    """Drop what the guard steps of `grants` returned and loaded."""
    for grant in grants:
        grant.asked = _declared(grant.steps, range(len(grant.steps or ())))
        grant.taken = _NONE
        grant.rows = _NO_ROWS
        grant.sectioned = False


def spend_grants(request: object) -> None:
    """Drop what the guard steps of every grant returned and loaded, the grants kept.

    A handler may change what any step reads, so a render after it calls each again.
    """
    _spend(_held(request))


@contextmanager
def admitted_visit(request: HttpRequest, visit: Visit) -> Iterator[HttpRequest]:
    """Yield the request one render reads of a page `request` admitted on `visit`.

    It takes the guard answers held for the visit and spends them, so a write between
    two renders is asked about again. A step without an answer runs on the visit itself.
    """
    held = [grant for grant in _held(request) if grant.rides(visit)]
    built = opened(request, visit)
    next_of(built).grants = [replace(grant, asked=_NO_STEPS) for grant in held]
    try:
        yield built
    finally:
        _spend(held)
        hand_back(built, request)


def forget_result(request: object, value: object) -> None:
    """Drop every guard result that is `value`, so the step that gave it runs again."""
    for grant in _held(request):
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
    "admitted_visit",
    "forget_result",
    "granted",
    "guard_seed",
    "keep_grant",
    "spend_grants",
]
