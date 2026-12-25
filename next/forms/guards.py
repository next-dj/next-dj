"""The access guard of a form action, read off its options and the `Meta` of its form.

It stands below the backends and the dispatcher, which both read it.
"""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from django.forms import BaseFormSet


if TYPE_CHECKING:
    from collections.abc import Iterable


_ACCESS_KEYS: Final = ("login_required", "permission_required", "public")


@dataclass(frozen=True, slots=True)
class ActionGuard:
    """Access requirements enforced before a form action dispatches."""

    login_required: bool = False
    permissions: tuple[str, ...] = ()


def build_action_guard(
    *,
    login_required: bool = False,
    permission_required: "str | Iterable[str] | None" = None,
) -> ActionGuard | None:
    """Return an `ActionGuard` for the declared requirements, or None when unset."""
    if permission_required is None:
        permissions: tuple[str, ...] = ()
    elif isinstance(permission_required, str):
        permissions = (permission_required,)
    else:
        permissions = tuple(permission_required)
    if not login_required and not permissions:
        return None
    return ActionGuard(login_required=bool(login_required), permissions=permissions)


def joined_guard(*guards: ActionGuard | None) -> ActionGuard | None:
    """Return the guard that asks what every one of `guards` asks, None for none."""
    stated = [guard for guard in guards if guard is not None]
    permissions = dict.fromkeys(perm for guard in stated for perm in guard.permissions)
    return build_action_guard(
        login_required=any(guard.login_required for guard in stated),
        permission_required=tuple(permissions),
    )


def _meta_access(cls: type) -> dict[str, object]:
    """Return each access key the nearest `Meta` along the MRO states, in one walk.

    An own `Meta` overrides only the access keys it states, so a heir never drops one.
    """
    found: dict[str, object] = {}
    for klass in cls.__mro__:
        meta = vars(klass).get("Meta")
        if meta is None:
            continue
        for key in _ACCESS_KEYS:
            if key not in found and hasattr(meta, key):
                found[key] = getattr(meta, key)
    return found


def meta_policy(cls: type) -> tuple[ActionGuard | None, bool]:
    """Return the access guard and the public statement the `Meta` classes declare."""
    access = _meta_access(cls)
    guard = build_action_guard(
        login_required=bool(access.get("login_required")),
        permission_required=cast(
            "str | Iterable[str] | None", access.get("permission_required")
        ),
    )
    return guard, bool(access.get("public"))


def form_guard(form_class: type) -> ActionGuard | None:
    """Return the guard the `Meta` of a form class states, a formset's rows included."""
    guard = meta_policy(form_class)[0]
    if not issubclass(form_class, BaseFormSet):
        return guard
    row = getattr(form_class, "form", None)
    return guard if row is None else joined_guard(guard, meta_policy(row)[0])


__all__ = [
    "ActionGuard",
    "build_action_guard",
    "form_guard",
    "joined_guard",
    "meta_policy",
]
