"""The boundary state one top-level render shares and the wrapper ids it mints."""

from __future__ import annotations

import threading
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar, Token
from typing import TYPE_CHECKING, Final, override

from next.conf.boundaries import BoundarySettings, boundary_settings
from next.transactions.savepoints import keep_savepoints

from .ids import current_deferral, new_response_id, wire_id
from .protection import Held


if TYPE_CHECKING:
    from collections.abc import Generator, Hashable
    from types import TracebackType


class Render:
    """What every boundary of one top-level render on one thread shares."""

    __slots__ = ("count", "errors", "failing", "held", "response_id", "thread")

    def __init__(self) -> None:
        """Start before any boundary of the render."""
        self.thread = threading.get_ident()
        self.errors: BoundarySettings | None = None
        self.failing: set[Hashable] = set()
        self.held: Held | None = None
        self.response_id = ""
        self.count = 0

    def holding(self) -> Held:
        """Return the protections the render holds for its template parts."""
        held = self.held
        if held is None:
            held = self.held = Held()
        return held

    def settings(self) -> BoundarySettings:
        """Return the `BOUNDARIES` values of the render, read once."""
        errors = self.errors
        if errors is None:
            errors = self.errors = boundary_settings()
        return errors

    def next_id(self) -> str:
        """Return an id unique within the response, the render session minting first."""
        held = current_deferral()
        minted = None if held is None else held.minted()
        if minted is not None:
            return minted
        if not self.response_id:
            self.response_id = new_response_id()
        self.count += 1
        return wire_id(self.response_id, self.count)


_KEPT: Final = keep_savepoints()
_render: ContextVar[Render | None] = ContextVar("next_boundary_render", default=None)
_wrapper: ContextVar[str | None] = ContextVar("next_boundary_wrapper", default=None)


@contextmanager
def wrapping(ident: str) -> Generator[None]:
    """Hand the id of the wrapper drawn around the block to the boundary claiming it."""
    token = _wrapper.set(ident)
    try:
        yield
    finally:
        _wrapper.reset(token)


def claim_wrapper() -> str | None:
    """Return the id `wrapping` bound and clear it, so a nested boundary mints anew."""
    ident = _wrapper.get()
    if ident is not None:
        _wrapper.set(None)
    return ident


class Scope(AbstractContextManager[None]):
    """The block one top-level render shares its boundary state in.

    It keeps the savepoint guards on between sibling boundaries inside a transaction.
    """

    __slots__ = ("_token", "state")

    _token: Token[Render | None]

    def __init__(self) -> None:
        """Start the state of a render no boundary met yet."""
        self.state = Render()

    @override
    def __enter__(self) -> None:
        """Make the state the one every boundary of the block shares."""
        _KEPT.__enter__()
        self._token = _render.set(self.state)

    @override
    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """Restore the state, close what the render still holds, let the guards go."""
        _render.reset(self._token)
        held = self.state.held
        try:
            if held is not None:
                held.close(failed=exc_type is not None)
        finally:
            _KEPT.__exit__(exc_type, exc, tb)


_NESTED: Final[AbstractContextManager[None]] = nullcontext()


def current() -> Render | None:
    """Return the state of the render under way on this thread, if any."""
    state = _render.get()
    if state is not None and state.thread == threading.get_ident():
        return state
    return None


def keep_held(key: str | None = None) -> None:
    """Keep what the callables of the part `key` wrote, of every part without a key.

    No template part takes it over then, so each part after it undoes its own work.
    """
    state = current()
    if state is not None and state.held is not None:
        state.held.keep(key)


def render_boundaries() -> AbstractContextManager[None]:
    """Return the block every boundary of one top-level render shares its state in.

    An entry point opens it around its render, and a boundary outside one opens its own.
    """
    return _NESTED if current() is not None else Scope()


__all__ = [
    "Render",
    "Scope",
    "claim_wrapper",
    "current",
    "keep_held",
    "render_boundaries",
    "wrapping",
]
