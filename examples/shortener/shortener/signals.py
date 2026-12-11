from __future__ import annotations

from django.dispatch import receiver
from next_dj_examples_shared.counters import CacheCounters

from next.forms.signals import action_dispatched


ACTIONS = CacheCounters("shortener:action:")


@receiver(action_dispatched)
def _on_action_dispatched(action_name: str, **kwargs: object) -> None:
    """Bump the counter of `action_name`, which also indexes the name for readout."""
    ACTIONS.bump(action_name)


def action_counts() -> dict[str, int]:
    """Return `{action_name: count}` for every dispatched action."""
    return ACTIONS.read()
