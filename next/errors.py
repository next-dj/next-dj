"""Exceptions a misconfigured project raises across every area."""

from typing import TYPE_CHECKING

from django.core.exceptions import ImproperlyConfigured


if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class DurationError(ValueError):
    """Raised for a duration that is no seconds count or `"2s"` literal up to a day."""


class InvalidDirsError(ImproperlyConfigured):
    """Raised when a ``DIRS`` value is no sequence of trees, a string included."""

    def __init__(self, entries: object) -> None:
        """Store the offending value and build a readable message."""
        self.entries = entries
        super().__init__(
            f"A backend entry takes a sequence of trees under DIRS, got {entries!r}."
        )


class BackendPathError(ImproperlyConfigured):
    """Raised when a backend entry names its class by anything but a dotted path."""

    def __init__(self, root_name: str, config: "Mapping[str, object]") -> None:
        """Store the family root and the entry that names no path.

        The other keys of an entry may hold a credential, so the message skips them.
        """
        self.root_name = root_name
        self.config = config
        super().__init__(
            f"A {root_name} entry names its backend by a dotted path "
            f"under BACKEND, got {config.get('BACKEND')!r}."
        )


class BackendImportError(ImproperlyConfigured):
    """Raised when the backend an entry under one settings key names does not import.

    The entry is a mapping carrying no path of its own, so the key is all it names.
    """

    def __init__(self, setting: str, exc: object) -> None:
        """Store the settings key whose entry named the backend."""
        self.setting = setting
        super().__init__(
            f"NEXT_FRAMEWORK[{setting!r}] names a backend that cannot be "
            f"imported: {exc}"
        )


def _setting_address(setting: str, scope: str | None = None) -> str:
    """Return how a message names one settings key, nested under `scope` if given."""
    keys = (setting,) if scope is None else (scope, setting)
    return "NEXT_FRAMEWORK" + "".join(f"[{key!r}]" for key in keys)


class SettingError(ImproperlyConfigured):
    """Raised for a setting value a system check names as unusable.

    A check that meets one yields to the check of that value, so it reports once.
    """


class SettingImportError(SettingError):
    """Raised when the class one dotted-path settings key names does not import."""

    def __init__(
        self, setting: str, dotted: str, exc: object, *, scope: str | None = None
    ) -> None:
        """Store the settings key, the scope holding it and the dotted path."""
        self.setting = setting
        self.scope = scope
        self.dotted = dotted
        super().__init__(
            f"{_setting_address(setting, scope)} {dotted!r} could not be imported: "
            f"{exc}"
        )


class SettingBuildError(SettingError):
    """Raised when the class one dotted-path settings key names fails to build."""

    def __init__(
        self, setting: str, dotted: object, exc: Exception, *, scope: str | None = None
    ) -> None:
        """Store the settings key, the scope holding it and the dotted path."""
        self.setting = setting
        self.scope = scope
        self.dotted = dotted
        super().__init__(
            f"{_setting_address(setting, scope)} {dotted!r} could not be instantiated: "
            f"{type(exc).__name__}: {exc}"
        )


class BackendNotSubclassError(ImproperlyConfigured):
    """Raised when the class a backend entry names is outside its family."""

    def __init__(self, dotted: str, base_name: str) -> None:
        """Store the named class and the family root it stands outside of."""
        self.dotted = dotted
        self.base_name = base_name
        super().__init__(f"Backend {dotted!r} is not a subclass of {base_name}.")


class SettingNotSubclassError(SettingError):
    """Raised when the class one dotted-path key names stands outside its family."""

    def __init__(
        self,
        setting: str,
        dotted: object,
        base_name: str,
        *,
        scope: str | None = None,
        methods: "Iterable[str]" = (),
    ) -> None:
        """Store the settings key, its scope, the named value and the family root.

        A protocol root names the `methods` it asks for, as no subclassing is needed.
        """
        self.setting = setting
        self.scope = scope
        self.dotted = dotted
        self.base_name = base_name
        asked = ", ".join(methods)
        fault = (
            f"names no class that defines {asked}, which {base_name} asks for"
            if asked
            else f"is not a subclass of {base_name}"
        )
        super().__init__(f"{_setting_address(setting, scope)} {dotted!r} {fault}.")


class AbstractBackendError(ImproperlyConfigured):
    """Raised when a settings entry names a backend class that is still abstract."""

    def __init__(self, dotted: str, missing: "Iterable[str]" = ()) -> None:
        """Store the abstract class the entry named and the methods it leaves open."""
        self.dotted = dotted
        self.missing = tuple(sorted(missing))
        unimplemented = (
            f" It does not implement {', '.join(self.missing)}." if self.missing else ""
        )
        super().__init__(
            f"Backend {dotted!r} is abstract, so it names no usable backend."
            f"{unimplemented}"
        )


class SettingShapeError(SettingError):
    """Raised for a `NEXT_FRAMEWORK` value written outside the shape its key takes."""

    def __init__(self, problems: "Iterable[str]") -> None:
        """Store one sentence per misfit value, each naming the key, value and shape."""
        self.problems = tuple(problems)
        super().__init__(" ".join(self.problems))


class AsyncCallableError(ImproperlyConfigured):
    """Raised for an `async def` action or form hook, and for any async generator."""

    def __init__(self, role: str, subject: str, *, generator: bool = False) -> None:
        """Store the role, the described callable and whether it is an async generator.

        The message names the kind refused, then what each role takes.
        """
        self.role = role
        self.subject = subject
        self.generator = generator
        kind = "an async generator" if generator else "an 'async def' function"
        super().__init__(
            f"The {role} {subject} is {kind}, which its call cannot take. A render, "
            "a context or a metadata callable may be 'async def' and return its "
            "value, but never an async generator. An action handler, a form hook and "
            "a form factory are plain 'def' functions that reach async code through "
            "asgiref.sync.async_to_sync."
        )


__all__ = [
    "AbstractBackendError",
    "AsyncCallableError",
    "BackendImportError",
    "BackendNotSubclassError",
    "BackendPathError",
    "DurationError",
    "InvalidDirsError",
    "SettingBuildError",
    "SettingError",
    "SettingImportError",
    "SettingNotSubclassError",
    "SettingShapeError",
]
