"""Outcome effects an action owes once its writes are durable."""

from collections.abc import Callable, Sequence

from django.db import connections
from django.dispatch import Signal

from next.transactions import on_commit


type Effect = Callable[[], None]


class _Join:
    """Run the effects when the last of the transactions they wait on commits.

    A rollback drops its hook, so the effects of a refused write never run.
    """

    __slots__ = ("_effects", "_waiting")

    def __init__(self, waiting: int, effects: tuple[Effect, ...]) -> None:
        """Wait on `waiting` commits before running `effects` in order."""
        self._waiting = waiting
        self._effects = effects

    def committed(self) -> None:
        """Count one commit, running the effects on the last."""
        self._waiting -= 1
        if not self._waiting:
            run_effects(self._effects)


def run_effects(effects: Sequence[Effect]) -> None:
    """Run every effect in order, one that raises holding back none after it."""
    waiting = iter(tuple(effects))
    for effect in waiting:
        try:
            effect()
        except BaseException:
            run_effects(tuple(waiting))
            raise


def open_transactions() -> list[str]:
    """Return the alias of every connection inside a transaction."""
    return [
        connection.alias
        for connection in connections.all(initialized_only=True)
        if connection.in_atomic_block
    ]


def after_commit(
    effects: Sequence[Effect], waiting: Sequence[str] | None = None
) -> None:
    """Run `effects` now outside any transaction, else once every open one commits.

    A caller deferring several lists passes `waiting` from one `open_transactions`.
    """
    if not effects:
        return
    if waiting is None:
        waiting = open_transactions()
    if not waiting:
        run_effects(effects)
        return
    join = _Join(len(waiting), tuple(effects))
    for alias in waiting:
        on_commit(join.committed, using=alias, robust=True)


def announce(signal: Signal, sender: object, **kwargs: object) -> None:
    """Send `signal` to every receiver, a raising one logged by Django and passed over.

    The action has committed or rolled back by then, so no receiver can change that.
    """
    if signal.has_listeners(sender):
        signal.send_robust(sender=sender, **kwargs)


__all__ = ["Effect", "after_commit", "announce", "open_transactions"]
