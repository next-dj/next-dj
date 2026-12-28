import json
import sys
from collections.abc import Iterable, Iterator


_TRIGGER = "desc: Trigger: Client Request: "


def cost(counts: dict[str, int]) -> int:
    """Weigh the accesses of one bench by the cache level that answered each."""
    refs = counts["Ir"] + counts["Dr"] + counts["Dw"]
    first = counts["I1mr"] + counts["D1mr"] + counts["D1mw"]
    last = counts["ILmr"] + counts["DLmr"] + counts["DLmw"]
    return (refs - first) + 5 * (first - last) + 35 * last


def benches(lines: Iterable[str]) -> Iterator[tuple[str, int]]:
    """Yield the id and the cost of every bench a callgrind dump holds."""
    names: list[str] = []
    bench = ""
    for line in lines:
        if line.startswith("part:"):
            bench = ""
        elif line.startswith("events:"):
            names = line.split()[1:]
        elif line.startswith(_TRIGGER):
            bench = line.removeprefix(_TRIGGER).strip().removeprefix("/work/")
        elif line.startswith("totals:") and "::" in bench:
            counts = map(int, line.split()[1:])
            yield bench, cost(dict(zip(names, counts, strict=True)))


if __name__ == "__main__":
    json.dump(dict(benches(sys.stdin)), sys.stdout)
