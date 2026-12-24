"""Diagnostics buffers accumulated during form registration."""

import copy
from dataclasses import dataclass, field, fields

from next.conf.transactions import atomic_choice
from next.transactions import AtomicOverride
from next.transactions.policy import override_of, override_problem


@dataclass(slots=True)
class RegistrationDiagnostics:
    """What form registration leaves behind for the forms system checks."""

    abstract_forms: dict[tuple[str, str], type] = field(default_factory=dict)
    """Forms that serve no action, by module and qualified name, so a reload wins."""
    outside_base_dir: list[tuple[str, str]] = field(default_factory=list)
    invalid_meta_scope: list[tuple[str, str]] = field(default_factory=list)
    invalid_action_scope: list[tuple[str, str]] = field(default_factory=list)
    invalid_transport: list[tuple[str, str]] = field(default_factory=list)
    invalid_atomic: list[tuple[str, str]] = field(default_factory=list)
    instance_from_url_unknown_field: list[tuple[str, str, str]] = field(
        default_factory=list
    )
    instance_from_url_on_non_model_form: list[str] = field(default_factory=list)
    action_collisions: dict[str, set[tuple[str, str]]] = field(default_factory=dict)
    shared_name_collisions: dict[str, set[str]] = field(default_factory=dict)
    action_applied_to_class: list[str] = field(default_factory=list)
    wizard_without_steps: list[str] = field(default_factory=list)

    def clear(self) -> None:
        """Empty every buffer in place."""
        for name in _BUFFER_NAMES:
            getattr(self, name).clear()

    def snapshot(self) -> "RegistrationDiagnostics":
        """Return an independent deep copy of every buffer."""
        return copy.deepcopy(self)

    def restore(self, snapshot: "RegistrationDiagnostics") -> None:
        """Replace the buffer contents in place with deep copies of a snapshot."""
        self.clear()
        for name in _BUFFER_NAMES:
            buffer = getattr(self, name)
            value = copy.deepcopy(getattr(snapshot, name))
            if isinstance(buffer, dict):
                buffer.update(value)
            else:
                buffer.extend(value)


# Resolved once, because dataclasses.fields() is too slow for a per-test clear().
_BUFFER_NAMES: tuple[str, ...] = tuple(
    spec.name for spec in fields(RegistrationDiagnostics)
)


registration_diagnostics = RegistrationDiagnostics()


def checked_atomic(value: object, owner: str) -> AtomicOverride | None:
    """Return the override an `atomic` declaration makes, recording an unusable one."""
    if value is None:
        return None
    if atomic_choice(value):
        return AtomicOverride(atomic=value)
    if isinstance(value, AtomicOverride):
        problem = override_problem(value.atomic, value.aliases)
        if problem is None:
            return override_of(value.atomic, value.aliases)
    else:
        problem = (
            "atomic must be True, False, 'writes', None or an AtomicOverride, "
            f"got {type(value).__name__!r}"
        )
    registration_diagnostics.invalid_atomic.append((owner, problem))
    return None


__all__ = ["RegistrationDiagnostics", "checked_atomic", "registration_diagnostics"]
