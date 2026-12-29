from __future__ import annotations

from functools import partial

from django.core.cache import cache
from django.db import transaction
from django.db.models import F

from next.transactions import on_commit

from .models import Link


CLICK_PREFIX = "shortener:click:"


def _key(slug: str) -> str:
    return f"{CLICK_PREFIX}{slug}"


def increment_clicks(slug: str, by: int = 1) -> int:
    """Add `by` to the hot click counter for `slug` in LocMemCache and return it."""
    key = _key(slug)
    cache.add(key, 0)
    return cache.incr(key, by)


def pending_clicks() -> dict[str, int]:
    """Return the slug → pending-clicks map held in cache."""
    keys = [_key(slug) for slug in Link.objects.values_list("slug", flat=True)]
    snapshot = cache.get_many(keys)
    return {k.removeprefix(CLICK_PREFIX): int(v) for k, v in snapshot.items() if v}


def reset_clicks(slug: str) -> int:
    """Drop the hot click counter for `slug` and return the clicks it held."""
    key = _key(slug)
    held = cache.get(key, 0)
    cache.delete(key)
    return held


def _settle(pending: dict[str, int]) -> None:
    for slug, delta in pending.items():
        key = _key(slug)
        try:
            remaining = cache.decr(key, delta)
        except ValueError:
            continue
        if remaining <= 0:
            cache.delete(key)


def apply_clicks() -> int:
    """Add the cached counters to the database and subtract them once it commits.

    Atomic ``cache.decr`` subtracts only the snapshot delta, keeping racing increments.
    A rollback drops the hook, so the cache keeps every click the database lost.
    """
    pending = pending_clicks()
    if not pending:
        return 0
    for slug, delta in pending.items():
        Link.objects.filter(slug=slug).update(clicks=F("clicks") + delta)
    on_commit(partial(_settle, pending))
    return sum(pending.values())


def flush_clicks() -> int:
    """Persist the cached counters in one transaction and reset the cache."""
    with transaction.atomic():
        return apply_clicks()
