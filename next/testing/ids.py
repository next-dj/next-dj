"""Find the faults of a codes module, for a test suite to assert there are none."""

import re
from collections import defaultdict
from types import ModuleType

from next.checks import declared_codes


def _retired(module: ModuleType, label: str) -> tuple[frozenset[str], list[str]]:
    """Return the retired ids of `module` that carry `label`, and a fault per other."""
    held: object = getattr(module, "RETIRED", frozenset())
    where = f"{module.__name__}.RETIRED"
    if not isinstance(held, frozenset):
        return frozenset(), [f"{where} is a {type(held).__name__}, not a frozenset."]
    shape = re.compile(rf"{re.escape(label)}\.[CDEIW][0-9]{{3}}")
    kept = frozenset(
        item for item in held if isinstance(item, str) and shape.fullmatch(item)
    )
    faults = [
        f"{where} holds {item!r}, no id under the label {label!r}."
        for item in sorted(held - kept, key=repr)
    ]
    return kept, faults


def _gaps(module: ModuleType, label: str, taken: set[str]) -> list[str]:
    """Name each level whose numbers do not run from 001 without a gap."""
    numbers: dict[str, set[int]] = defaultdict(set)
    for check_id in taken:
        tail = check_id.removeprefix(f"{label}.")
        numbers[tail[0]].add(int(tail[1:]))
    faults = []
    for letter, held in sorted(numbers.items()):
        if 0 in held:
            faults.append(f"{module.__name__} uses {label}.{letter}000, below 001.")
        missing = sorted(set(range(1, max(held) + 1)) - held)
        if missing:
            skipped = ", ".join(f"{label}.{letter}{number:03d}" for number in missing)
            faults.append(f"{module.__name__} skips {skipped}.")
    return faults


def code_problems(module: ModuleType, label: str) -> list[str]:
    """Return a line per fault of the codes `module` declares under `label`.

    A module may hold `RETIRED`, a frozenset of ids once issued and never issued again.
    """
    retired, faults = _retired(module, label)
    names: dict[str, list[str]] = defaultdict(list)
    taken = set(retired)
    for name, code in declared_codes(module).items():
        names[code.id].append(name)
        where = f"{module.__name__}.{name}"
        if not name.startswith(f"{code.id[-4]}_"):
            faults.append(f"{where} is {code.id}, so its name starts {code.id[-4]}_.")
        if code.id.rpartition(".")[0] != label:
            faults.append(f"{where} is {code.id}, outside the label {label!r}.")
        elif code.id in retired:
            faults.append(f"{where} is {code.id}, which is retired.")
        else:
            taken.add(code.id)
    faults.extend(
        f"{module.__name__} declares {check_id} as {' and '.join(held)}."
        for check_id, held in names.items()
        if len(held) > 1
    )
    return [*faults, *_gaps(module, label, taken)]


__all__ = ["code_problems"]
