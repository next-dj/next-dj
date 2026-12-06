"""The `CheckCode` value every system-check message of the framework goes through."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType, ModuleType
from typing import Final, override

from django.core.checks import (
    CheckMessage,
    Critical,
    Debug,
    Error,
    Info,
    Warning as DjangoWarning,
)


type Level = type[Critical | Debug | Error | Info | DjangoWarning]

_ID: Final = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*\.[CDEIW][0-9]{3}")

_LEVELS: Final[Mapping[str, Level]] = MappingProxyType(
    {"C": Critical, "D": Debug, "E": Error, "I": Info, "W": DjangoWarning}
)


@dataclass(frozen=True, slots=True, eq=False)
class CheckCode:
    """One system-check id, whose level letter names the message class it builds.

    It compares and hashes as its id, so it matches a message id and silences one.
    """

    id: str

    def __post_init__(self) -> None:
        """Refuse an id other than a dotted label, a level letter and three digits."""
        if not isinstance(self.id, str) or _ID.fullmatch(self.id) is None:
            msg = (
                f"{self.id!r} is no check id, which is a dotted lowercase label, "
                "a level letter of C, D, E, I or W and three digits, as "
                "'next.pages.E001'."
            )
            raise ValueError(msg)

    @property
    def level(self) -> Level:
        """Return the `django.core.checks` message class the level letter names."""
        return _LEVELS[self.id[-4]]

    def emit(
        self, msg: str, *, hint: str | None = None, obj: object = None
    ) -> CheckMessage:
        """Build the message of this code at its level."""
        return self.level(msg, hint=hint, obj=obj, id=self.id)

    @override
    def __eq__(self, other: object) -> bool:
        """Equal another code or a string that carries the same id."""
        if isinstance(other, CheckCode | str):
            return str(other) == self.id
        return NotImplemented

    @override
    def __hash__(self) -> int:
        """Hash as the id, so a code and its id share one set or dict slot."""
        return hash(self.id)

    @override
    def __str__(self) -> str:
        """Return the id."""
        return self.id


def declared_codes(module: ModuleType) -> dict[str, CheckCode]:
    """Map the name of each `CheckCode` constant of `module` to it, in source order."""
    return {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, CheckCode)
    }


__all__ = ["CheckCode", "declared_codes"]
