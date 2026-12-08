from __future__ import annotations

from next_dj_examples_shared.counters import CacheCounters


RENDERS = CacheCounters("flags:renders:")
EVENTS = CacheCounters("flags:events:")


def record_render(page_path: str) -> int:
    """Increment the render counter for `page_path` and return the new total."""
    return RENDERS.bump(page_path)


def render_counts() -> dict[str, int]:
    """Return `{page_path: count}` for every page tracked so far."""
    return dict(sorted(RENDERS.read().items()))


def record_event(name: str) -> int:
    """Increment the process-lifetime counter of the event `name`."""
    return EVENTS.bump(name)


def event_count(name: str) -> int:
    """Return how often the event `name` was recorded, zero before the first."""
    return EVENTS.read([name]).get(name, 0)
