"""Find the faults of a codes module, for a test suite to assert there are none."""

from collections import defaultdict
from types import ModuleType

from next.checks import declared_codes


def code_problems(module: ModuleType, label: str) -> list[str]:
    """Return a line per fault of the codes `module` declares under `label`."""
    faults = []
    names: dict[str, list[str]] = defaultdict(list)
    for name, code in declared_codes(module).items():
        names[code.id].append(name)
        where = f"{module.__name__}.{name}"
        if not name.startswith(f"{code.id[-4]}_"):
            faults.append(f"{where} is {code.id}, so its name starts {code.id[-4]}_.")
        if code.id.rpartition(".")[0] != label:
            faults.append(f"{where} is {code.id}, outside the label {label!r}.")
    faults.extend(
        f"{module.__name__} declares {check_id} as {' and '.join(held)}."
        for check_id, held in names.items()
        if len(held) > 1
    )
    faults.extend(
        f"{module.__name__} uses {check_id}, below 001."
        for check_id in names
        if check_id.rpartition(".")[0] == label and check_id.endswith("000")
    )
    return faults


__all__ = ["code_problems"]
