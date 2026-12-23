"""Exceptions the URL area raises for a route it cannot build or a value it refuses."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, Self, get_args, get_origin, override

from django.core.exceptions import BadRequest, ImproperlyConfigured


if TYPE_CHECKING:
    from pathlib import Path

    from next.urlconfs import Urlconf


class UndeclaredUrlconfError(ImproperlyConfigured):
    """Raised when a `pages()` tree that no served URLconf mounts builds its routes.

    The page trees, their assets and their actions are read off the served ones alone.
    """

    def __init__(self, app: str, subdir: str, urlconf: Urlconf | None) -> None:
        """Name the tree the `pages()` call mounts and the URLconf that was active."""
        super().__init__(
            f"No served URLconf mounts pages({app!r}, {subdir!r}), read while "
            f"{urlconf!r} is active, so the forms of the tree would be refused and its "
            "assets not found. Add the dotted path of the URLconf that includes it to "
            "NEXT_FRAMEWORK['URLCONFS']. A served URLconf that includes it through a "
            "lazy pattern sequence is not read either, so list it in a plain list."
        )


class URLParameterError(ValueError):
    """Raised when the parser refuses to turn a bracket segment into a route.

    The parser knows the route but not the file, so one base carries the page file.
    """

    def __init__(
        self, param_name: str, url_path: str, file_path: Path | None = None
    ) -> None:
        """Store the refused name, its route, and the page file when one is known."""
        self.param_name = param_name
        self.url_path = url_path
        self.file_path = file_path
        super().__init__(self._reason())

    def with_file(self, file_path: Path) -> Self:
        """Return the same refusal with `file_path` named in its message.

        Cloned past the constructor, so a subclass may take a shape of its own.
        """
        named = type(self).__new__(type(self))
        named.args = self.args
        named.__dict__.update(self.__dict__)
        named.file_path = file_path
        return named

    @override
    def __str__(self) -> str:
        """Render the reason, naming the page file once one is known."""
        reason = super().__str__()
        if self.file_path is None:
            return reason
        return f"{reason} Page file: {self.file_path}."

    def _reason(self) -> str:
        """Return the sentence explaining why the route cannot be built."""
        return (
            f"URL parameter '{self.param_name}' in URL pattern "
            f"'{self.url_path}' cannot be turned into a Django route."
        )


class DuplicateURLParameterError(URLParameterError):
    """Raised when bracket segments in one route conflict after normalisation.

    A repeated normalised name and a second `[[wildcard]]` both resolve ambiguously.
    """

    @override
    def _reason(self) -> str:
        """Name the conflicting parameter and the rule it breaks."""
        return (
            f"Duplicate URL parameter '{self.param_name}' in URL pattern "
            f"'{self.url_path}'. Parameter names must be unique after '-' to "
            "'_' normalisation and a route can hold at most one [[wildcard]] "
            "segment."
        )


class InvalidURLParameterError(URLParameterError):
    """Raised when a bracket segment names something Django refuses as a route.

    Django compiles a route as the pattern is built, so a bad name would fail late.
    """

    @override
    def _reason(self) -> str:
        """Name the refused parameter and the rule Django applies to it."""
        return (
            f"URL parameter '{self.param_name}' in URL pattern "
            f"'{self.url_path}' is no valid Python identifier once '-' is read "
            "as '_'. Django refuses such a name when it compiles the route."
        )


class ReservedURLParameterError(InvalidURLParameterError):
    """Raised when a bracket segment takes a name dependency injection reserves."""

    @override
    def _reason(self) -> str:
        """Name the refused parameter and why the page call would break on it."""
        return (
            f"URL parameter '{self.param_name}' in URL pattern "
            f"'{self.url_path}' is a name dependency injection reserves, so no "
            "callable parameter of that name would receive the URL value."
        )


class ParameterValueError(BadRequest):
    """Raised when a request carries a value its parameter cannot read as its type.

    Django answers it with a 400, and the message names the parameter, never the value.
    """

    def __init__(self, name: str, expected: object) -> None:
        """Store the name of the parameter and the type or `Literal` it was read as."""
        self.name = name
        self.expected = expected
        if get_origin(expected) is Literal:
            choices = ", ".join(repr(choice) for choice in get_args(expected))
            takes = f"one of {choices}"
        else:
            takes = f"a value of type {getattr(expected, '__name__', expected)}"
        super().__init__(f"Parameter {name!r} takes {takes}.")


__all__ = [
    "DuplicateURLParameterError",
    "InvalidURLParameterError",
    "ParameterValueError",
    "ReservedURLParameterError",
    "URLParameterError",
    "UndeclaredUrlconfError",
]
