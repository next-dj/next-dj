import json
import re
import sys
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping


_TRIGGER = "desc: Trigger: Client Request: "

# CodSpeed leaves the allocator out, as its price follows the heap other benches left.
_ALLOCATOR = re.compile(
    r"(_int_|__libc_)?(malloc|calloc|realloc|free)(_\w+)?(\.\w+)*('\d+)?"
    r"|(unlink_chunk|sysmalloc|systrim|tcache_\w+|alloc_perturb)(\.\w+)*('\d+)?"
)


def cost(counts: Mapping[str, int]) -> int:
    """Weigh the accesses of one bench by the cache level that answered each."""
    refs = counts["Ir"] + counts["Dr"] + counts["Dw"]
    first = counts["I1mr"] + counts["D1mr"] + counts["D1mw"]
    last = counts["ILmr"] + counts["DLmr"] + counts["DLmw"]
    return (refs - first) + 5 * (first - last) + 35 * last


def benches(lines: Iterable[str]) -> Iterator[tuple[str, int]]:
    """Yield the id and the cost of every bench a callgrind dump holds.

    A cost line drops its trailing zeros, and the one after `calls=` repeats a callee.
    """
    names: list[str] = []
    counts: Counter[str] = Counter()
    bench = ""
    counted = called = False
    for line in lines:
        if line.startswith("part:"):
            bench, counts = "", Counter()
        elif line.startswith("events:"):
            names = line.split()[1:]
        elif line.startswith(_TRIGGER):
            bench = line.removeprefix(_TRIGGER).strip().removeprefix("/work/")
        elif line.startswith("fn="):
            name = line.removeprefix("fn=").strip()
            counted = _ALLOCATOR.fullmatch(name) is None
        elif line.startswith("calls="):
            called = True
        elif line[:1].isdigit() or line[:1] in "+-*":
            if counted and not called:
                spent = map(int, line.split()[1:])
                counts.update(dict(zip(names, spent, strict=False)))
            called = False
        elif line.startswith("totals:") and "::" in bench:
            yield bench, cost(counts)


if __name__ == "__main__":
    json.dump(dict(benches(sys.stdin)), sys.stdout)
