"""The `.djx` template dialect, whose framework block tags may span lines.

Only the framework backend compiles it, so every other engine lexes as Django does.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Final, Protocol, cast, override

import django
from django.template import (
    TemplateDoesNotExist,
    TemplateSyntaxError,
    base as template_base,
    engines,
)
from django.template.backends.django import DjangoTemplates, Template as Wrapped
from django.template.base import UNKNOWN_SOURCE
from django.template.loaders import (
    app_directories,
    base as loader_base,
    cached,
    filesystem,
)
from django.utils.module_loading import import_string

from next.caches import SETTINGS, Lazy, memo
from next.errors import SettingError
from next.ports import template_pass_slot


if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

    from django.template import Origin
    from django.template.base import NodeList, Token
    from django.template.engine import Engine


_NAME: Final = "next.templates.NextTemplates"
_ENTRY: Final = f'{{"BACKEND": "{_NAME}", "APP_DIRS": True}}'
FILESYSTEM_LOADER: Final = "next.djx.FilesystemLoader"
APP_DIRECTORIES_LOADER: Final = "next.djx.AppDirectoriesLoader"
CACHED_LOADER: Final = "next.djx.CachedLoader"
# Django names the template in a syntax error from 6.0 on, so 5.2 keeps the bare one.
_NAMES_ORIGIN: Final = django.VERSION >= (6, 0)


class _Located(Protocol):
    """An exception the parser tagged with the token it failed on."""

    token: Token
    template_debug: dict[str, Any]
    raw_error_message: str


def tag_pattern(names: Iterable[str]) -> re.Pattern[str]:
    """Return Django's tag pattern with a line-spanning branch for the tags `names`."""
    spelled = "|".join(map(re.escape, sorted(set(names), key=len, reverse=True)))
    spanning = rf"{{%\s*(?:{spelled})(?=\s|%\}})(?s:.*?)%}}|" if spelled else ""
    return re.compile(rf"({spanning}{{%.*?%}}|{{{{.*?}}}}|{{#.*?#}})")


@memo(SETTINGS, maxsize=16)
def pattern_of(engine: Engine) -> re.Pattern[str]:
    """Return the pattern `engine` lexes by, the framework block tags alone spanning.

    The last builtin to define a tag owns it, as in Django's parser.
    """
    framework = frozenset(name for each in backends() for name in each.libraries())
    owners: dict[str, str] = {}
    for name, library in zip(engine.builtins, engine.template_builtins, strict=True):
        owners.update(dict.fromkeys(library.tags, name))
    return tag_pattern(tag for tag, name in owners.items() if name in framework)


class Lexer(template_base.Lexer):
    """Django's lexer over a pattern of its own, leaving the module global alone."""

    def __init__(
        self, template_string: str, pattern: re.Pattern[str] | None = None
    ) -> None:
        """Lex `template_string` by `pattern`, the framework engine's when omitted."""
        super().__init__(template_string)
        self.pattern = pattern_of(engine()) if pattern is None else pattern

    def spans(self) -> Iterator[tuple[str, tuple[int, int] | None]]:
        """Yield the text and tag pieces in turn, a text piece first, without bounds."""
        for piece in self.pattern.split(self.template_string):
            yield piece, None

    @override
    def tokenize(self) -> list[Token]:
        """Return the tokens of the source, the pieces alternating text and tag."""
        in_tag = False
        lineno = 1
        result: list[Token] = []
        for piece, position in self.spans():
            if piece:
                result.append(self.create_token(piece, position, lineno, in_tag))
                lineno += piece.count("\n")
            in_tag = not in_tag
        return result


class DebugLexer(Lexer):
    """The lexer that records the source bounds of every token, as debug needs."""

    @override
    def spans(self) -> Iterator[tuple[str, tuple[int, int] | None]]:
        """Yield the text and tag pieces in turn, each with its bounds in the source."""
        source = self.template_string
        last = 0
        for match in self.pattern.finditer(source):
            start, end = match.span()
            yield source[last:start], (last, start)
            yield source[start:end], (start, end)
            last = end
        yield source[last:], (last, len(source))


class Backend(DjangoTemplates):
    """A Django backend that adds `libraries` as builtins and compiles the dialect.

    It wraps the project's `OPTIONS`, its builtins last, and loads through the dialect.
    """

    @classmethod
    def libraries(cls) -> tuple[str, ...]:
        """Return the tag libraries the backend adds, whose block tags span lines."""
        return ()

    def __init__(self, params: Mapping[str, Any]) -> None:
        """Build the engine with the project options and the framework builtins."""
        options = dict(params.get("OPTIONS") or {})
        listed = list(options.get("builtins", ()))
        added = [name for name in self.libraries() if name not in listed]
        options["builtins"] = [*added, *listed]
        settings = {**params, "OPTIONS": options}
        if "loaders" not in options:
            found = [FILESYSTEM_LOADER]
            if params.get("APP_DIRS"):
                found.append(APP_DIRECTORIES_LOADER)
            options["loaders"] = [(CACHED_LOADER, found)]
            settings["APP_DIRS"] = False
        super().__init__(settings)

    @override
    def from_string(self, template_code: str) -> Wrapped:
        """Return `template_code` compiled in the dialect, wrapped as backends do."""
        return Wrapped(Template(template_code, engine=self.engine), self)


def backends() -> Iterator[Backend]:
    """Yield the configured backends of the dialect, building no other engine."""
    built = (
        engines[alias]
        for alias, entry in engines.templates.items()
        if issubclass(import_string(entry["BACKEND"]), Backend)
    )
    return (engine for engine in built if isinstance(engine, Backend))


def _framework() -> Backend:
    """Return the first configured backend that compiles the dialect."""
    found = next(backends(), None)
    if found is not None:
        return found
    msg = (
        "No TEMPLATES entry names the next.dj template backend. Replace the BACKEND "
        f"of the DjangoTemplates entry with {_NAME!r}, keeping its OPTIONS, or add "
        f"{_ENTRY} where settings.TEMPLATES lists none."
    )
    raise SettingError(msg)


_backend: Final = Lazy(_framework, depends=(SETTINGS,))


def backend() -> Backend:
    """Return the backend the framework compiles its templates on."""
    return _backend.get()


def engine() -> Engine:
    """Return the Django engine of the framework backend."""
    return _backend.get().engine


class Template(template_base.Template):
    """A template compiled in the dialect, on the framework engine unless given one.

    With `passes` the framework passes rewrite its nodes, for a template rendered often.
    """

    def __init__(
        self,
        template_string: str,
        origin: Origin | None = None,
        name: str | None = None,
        engine: Engine | None = None,
        *,
        passes: bool = False,
    ) -> None:
        """Compile `template_string` on `engine`, the framework one when omitted."""
        held = _backend.get().engine if engine is None else engine
        self.pattern = pattern_of(held)
        self.passes = passes
        super().__init__(template_string, origin, name, held)

    @override
    def compile_nodelist(self) -> NodeList:
        """Lex the source by the dialect, parse it, then run the bound passes."""
        engine = self.engine
        lexer = (DebugLexer if engine.debug else Lexer)(self.source, self.pattern)
        parser = template_base.Parser(
            lexer.tokenize(),
            engine.template_libraries,
            engine.template_builtins,
            self.origin,
        )
        try:
            nodelist = parser.parse()
        except Exception as error:
            self._locate(error)
            raise
        compile_pass = template_pass_slot.peek() if self.passes else None
        if compile_pass is not None:
            compile_pass(nodelist, parser)
        self.extra_data = parser.extra_data
        return nodelist

    def _locate(self, error: Exception) -> None:
        """Tell `error` where it arose, as the compile of the running Django does."""
        located = cast("_Located", error)
        if self.engine.debug:
            located.template_debug = self.get_exception_info(error, located.token)
        if (
            _NAMES_ORIGIN
            and isinstance(error, TemplateSyntaxError)
            and self.origin.name != UNKNOWN_SOURCE
            and error.args
        ):
            raw = error.args[0]
            located.raw_error_message = raw
            error.args = (f"Template: {self.origin.name}, {raw}", *error.args[1:])


class DialectLoader(loader_base.Loader):
    """A template loader that compiles what it reads in the dialect.

    A concrete loader lists it after Django's, which supplies the sources it reads.
    """

    def get_contents(self, origin: Origin) -> str:
        """Return the source at `origin`, which the concrete loader reads."""
        raise NotImplementedError

    @override
    def get_template(
        self, template_name: str, skip: list[Origin] | None = None
    ) -> Template:
        """Return the first source of `template_name` compiled in the dialect."""
        tried: list[tuple[Origin, str]] = []
        for origin in self.get_template_sources(template_name):
            if skip is not None and origin in skip:
                tried.append((origin, "Skipped to avoid recursion"))
                continue
            try:
                contents = self.get_contents(origin)
            except TemplateDoesNotExist:
                tried.append((origin, "Source does not exist"))
                continue
            return Template(contents, origin, template_name, self.engine)
        raise TemplateDoesNotExist(template_name, tried=tried)


class FilesystemLoader(filesystem.Loader, DialectLoader):
    """Django's filesystem loader, compiling in the dialect."""


class AppDirectoriesLoader(app_directories.Loader, DialectLoader):
    """Django's app directories loader, compiling in the dialect."""


class CachedLoader(cached.Loader, DialectLoader):
    """Django's cached loader, compiling in the dialect whatever its loaders read."""


__all__ = [
    "APP_DIRECTORIES_LOADER",
    "CACHED_LOADER",
    "FILESYSTEM_LOADER",
    "AppDirectoriesLoader",
    "Backend",
    "CachedLoader",
    "DebugLexer",
    "DialectLoader",
    "FilesystemLoader",
    "Lexer",
    "Template",
    "backend",
    "backends",
    "engine",
    "pattern_of",
    "tag_pattern",
]
