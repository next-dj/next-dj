from datetime import UTC, datetime, timedelta

from next_dj_examples_shared.counters import CacheCounters


PREFIX = "obs:metric:"
BUCKET = "bucket:"
STORE = CacheCounters(PREFIX)
INDEX_KEY = STORE.index_key
BUCKET_PREFIX = STORE.key(BUCKET)

BUCKET_TTL_SECONDS = 3700

RENDERED_KIND = "pages.rendered"
DURATION_KIND = "pages.duration_ms_total"


class CounterLostError(LookupError):
    """A counter is gone from the store while the counter it pairs with survives."""

    def __init__(self, kind: str, key: str) -> None:
        """Name the counter the store lost."""
        super().__init__(f"the {kind!r} counter of {key!r} is gone from the store")
        self.kind = kind
        self.key = key


def _now() -> datetime:
    """Return the current UTC moment.

    Centralised so `time_machine.travel` can drive bucket-boundary tests through it.
    """
    return datetime.now(tz=UTC)


_MINUTE_FORMAT = "%Y%m%d%H%M"


def _floor_minute(moment: datetime) -> str:
    """Return the minute-floor of `moment` as a colon-free stamp.

    Colon-free output lets `rpartition(":")` split the key even when `key` has colons.
    """
    return moment.replace(second=0, microsecond=0).strftime(_MINUTE_FORMAT)


def incr(kind: str, key: str, by: int = 1) -> int:
    """Add `by` to the cumulative counter and to the current minute bucket.

    Returns the new cumulative value.
    """
    cumulative = STORE.bump(f"{kind}:{key}", by)
    minute = _floor_minute(_now())
    STORE.bump(f"{BUCKET}{kind}:{key}:{minute}", by, ttl=BUCKET_TTL_SECONDS)
    return cumulative


def read_all() -> dict[tuple[str, str], int]:
    """Return every cumulative counter as a `(kind, key) -> value` mapping."""
    out: dict[tuple[str, str], int] = {}
    for name, value in STORE.read().items():
        if name.startswith(BUCKET):
            continue
        kind, _, key = name.partition(":")
        out[(kind, key)] = value
    return out


def read_kind(kind: str) -> dict[str, int]:
    """Return the cumulative `(key -> value)` mapping for a single kind."""
    return {key: value for (k, key), value in read_all().items() if k == kind}


def read_window(kind: str, minutes: int) -> dict[str, int]:
    """Return per-key totals across every bucket in the last `minutes` minutes.

    Only expired bucket entries leave the index, so a narrow window evicts nothing live.
    """
    cutoff = _now() - timedelta(minutes=minutes)
    buckets = [name for name in STORE.names() if name.startswith(f"{BUCKET}{kind}:")]
    live = STORE.read(buckets)
    STORE.forget(name for name in buckets if name not in live)
    out: dict[str, int] = {}
    for name, value in live.items():
        key, _, minute_iso = name[len(BUCKET) + len(kind) + 1 :].rpartition(":")
        ts = datetime.strptime(minute_iso, _MINUTE_FORMAT).replace(tzinfo=UTC)
        if ts >= cutoff:
            out[key] = out.get(key, 0) + value
    return out


def total_for_kind(kind: str) -> int:
    """Return the sum of every cumulative counter under `kind`."""
    return sum(read_kind(kind).values())


def top_by_kind(kind: str, *, limit: int | None = None) -> list[tuple[str, int]]:
    """Return cumulative `(key, value)` pairs sorted by value descending."""
    pairs = sorted(read_kind(kind).items(), key=lambda item: -item[1])
    if limit is None:
        return pairs
    return pairs[:limit]


def latency_by_page(*, limit: int | None = None) -> list[tuple[str, float]]:
    """Return the mean render milliseconds per page, slowest first.

    A duration total with no render count left means the cache culled half the pair.
    """
    renders = read_kind(RENDERED_KIND)
    rows: list[tuple[str, float]] = []
    for page, total in read_kind(DURATION_KIND).items():
        count = renders.get(page)
        if count is None:
            raise CounterLostError(RENDERED_KIND, page)
        rows.append((page, round(total / count, 1)))
    rows.sort(key=lambda row: -row[1])
    if limit is None:
        return rows
    return rows[:limit]


def top_by_window(
    kind: str, minutes: int, *, limit: int | None = None
) -> list[tuple[str, int]]:
    """Return windowed `(key, value)` pairs sorted by value descending."""
    pairs = sorted(read_window(kind, minutes).items(), key=lambda item: -item[1])
    if limit is None:
        return pairs
    return pairs[:limit]


def flush() -> list[tuple[str, str, int]]:
    """Drain every counter, clear the index, and return the snapshot.

    Bucket entries drain too, but only cumulative triples come back, sorted by kind.
    """
    rows: list[tuple[str, str, int]] = []
    for name, value in STORE.drain().items():
        if name.startswith(BUCKET):
            continue
        kind, _, key = name.partition(":")
        rows.append((kind, key, value))
    rows.sort(key=lambda row: (row[0], row[1]))
    return rows
