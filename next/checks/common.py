"""Shared helpers used by per-subpackage system-check modules."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.core.cache.backends.db import DatabaseCache
from django.core.cache.backends.dummy import DummyCache
from django.core.cache.backends.filebased import FileBasedCache
from django.core.cache.backends.locmem import LocMemCache
from django.core.cache.backends.memcached import BaseMemcachedCache
from django.core.cache.backends.redis import RedisCache

from next.caches import IdentityMemo, Source
from next.conf.imports import import_backend_class
from next.conf.settings import user_settings
from next.errors import AsyncCallableError
from next.introspect import signature_of


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable
    from pathlib import Path

    from django.core.checks import CheckMessage

    from next.checks.codes import CheckCode


WALK_HINT = (
    "Every DIRS entry and every app pages folder must be a readable directory, "
    "and a custom router's page_roots() must answer next.urls.PageRoot entries."
)


def raw_scope(name: str) -> Mapping[str, object] | None:
    """Return the `NEXT_FRAMEWORK[name]` mapping as written, `None` when it is no dict.

    A `NEXT_FRAMEWORK` that is no dict is `next.conf.E006`, a scope `next.conf.E005`.
    """
    raw = user_settings()
    if raw is None:
        return None
    scope = raw.get(name)
    return scope if isinstance(scope, dict) else None


class CacheFault(enum.Enum):
    """Why a cache cannot hold a claim every process of a deployment respects."""

    MISSING = "missing"
    DUMMY = "dummy"
    PROCESS_LOCAL = "process-local"
    TWO_STEP_ADD = "two-step add"


DEFAULT_CEILING: Final = 300
"""The `MAX_ENTRIES` Django gives a cache that names none."""


def cache_fault(alias: str) -> CacheFault | None:
    """Return what is wrong with the cache under `alias`, `None` when nothing is known.

    A backend that does not import is left to Django, which raises on its first use.
    """
    config = settings.CACHES.get(alias)
    if not isinstance(config, Mapping):
        return CacheFault.MISSING
    klass = _cache_class(config)
    return None if klass is None else _class_fault(klass)


_SHARED: Final = (RedisCache, BaseMemcachedCache, DatabaseCache)
"""The caches of Django that take one claim in one step for every process."""


def cache_shared(alias: str) -> bool:
    """Whether the cache under `alias` is known to hold a claim every process respects.

    Nothing tells that of a class outside Django, so it counts as local to a process.
    """
    config = settings.CACHES.get(alias)
    klass = _cache_class(config) if isinstance(config, Mapping) else None
    return klass is not None and issubclass(klass, _SHARED)


def _cache_class(config: Mapping[str, object]) -> type | None:
    """Return the class a `CACHES` entry names, `None` for one that does not import."""
    backend = config.get("BACKEND")
    try:
        klass = import_backend_class(backend) if isinstance(backend, str) else None
    except ImportError:
        return None
    return klass if isinstance(klass, type) else None


_CULLING: Final = (DatabaseCache, FileBasedCache, LocMemCache)
"""The caches of Django that drop live entries past `MAX_ENTRIES`."""


def cache_ceiling(alias: str) -> int | None:
    """Return how many entries the cache under `alias` keeps before it drops live ones.

    `None` stands for a cache that counts none, or one nothing is known of.
    """
    config = settings.CACHES.get(alias)
    if not isinstance(config, Mapping):
        return None
    klass = _cache_class(config)
    if klass is None or not issubclass(klass, _CULLING):
        return None
    options = config.get("OPTIONS")
    inner = options if isinstance(options, Mapping) else {}
    # Django takes both names, and any text `int` reads, over its default.
    named: Any = config.get("max_entries", inner.get("MAX_ENTRIES"))
    try:
        return int(named)
    except (TypeError, ValueError):
        return DEFAULT_CEILING


def _class_fault(klass: type) -> CacheFault | None:
    """Return the fault the class of a cache backend brings, `None` for none."""
    if issubclass(klass, DummyCache):
        return CacheFault.DUMMY
    if issubclass(klass, LocMemCache):
        return CacheFault.PROCESS_LOCAL
    # A subclass that makes the step atomic brings an `add` of its own.
    if getattr(klass, "add", None) is FileBasedCache.add:
        return CacheFault.TWO_STEP_ADD
    return None


@dataclass(frozen=True, slots=True)
class CacheUse:
    """One setting that names a cache, and what each fault of that cache leads to."""

    where: str
    alias: str
    consequences: Mapping[CacheFault, str]

    def reports(
        self, codes: Mapping[CacheFault, tuple[CheckCode, str]]
    ) -> list[CheckMessage]:
        """Return the message of the fault of the cache, none for one `codes` lacks."""
        fault = cache_fault(self.alias)
        if fault is None or fault not in codes:
            return []
        code, hint = codes[fault]
        message = f"{self.where} {self.alias!r} {self.consequences[fault]}"
        return [code.emit(message, hint=hint, obj=settings)]


def takes_request(func: Callable[..., Any]) -> bool:
    """Whether `func` can be called with the request as its one positional argument.

    A callable whose signature cannot be inspected counts as taking the request.
    """
    try:
        signature_of(func).bind(None)
    except TypeError:
        return False
    except ValueError:
        return True
    return True


CHECK_RUN: Final = Source("check run")
"""Moves when a check run starts over, so every run memo builds from disk again."""


class RunMemo[T](IdentityMemo[T]):
    """Hold one value a check run builds once, dropped when `CHECK_RUN` moves."""

    __slots__ = ()

    def __init__(self) -> None:
        """Start empty and attach to `CHECK_RUN`."""
        super().__init__()
        CHECK_RUN.attach(self.forget)


def forget_run_memos() -> None:
    """Drop the value of every run memo, so the next run rebuilds from disk."""
    CHECK_RUN.move()


@dataclass(frozen=True, slots=True)
class RegistrationSubject:
    """The wording one context decorator uses in its registration-file check."""

    decorator: str
    anchor_name: str
    render: str
    code: CheckCode


def registration_file_errors(
    subject: RegistrationSubject,
    *,
    registrations: dict[Path, tuple[str, ...]],
    misattributed: Iterable[tuple[Path, Path, str]],
) -> list[CheckMessage]:
    """Report registrations that no render of the intended file collects.

    A registration is keyed on its declaring file, so an imported helper binds there.
    """
    records = sorted(misattributed, key=_by_paths)
    errors = _cross_file_errors(subject, records)
    errors.extend(_dead_file_errors(subject, registrations, _names_by_file(records)))
    return errors


@dataclass(frozen=True, slots=True)
class DeclaringCall:
    """How the errors of one declaring call, as `page.router()`, read."""

    call: str
    code: CheckCode
    module: str
    owner: str
    declares: str = "nothing"


def misplaced_error(subject: DeclaringCall, file_path: Path) -> CheckMessage:
    """Build the error of a call made outside the module kind it is for."""
    return subject.code.emit(
        f"{subject.call} in {file_path} declares {subject.declares}, since the call "
        f"sits outside a {subject.module} and so names no {subject.owner}.",
        hint=f"Call {subject.call} at the top of the {subject.module} of the "
        f"{subject.owner} it is for.",
        obj=str(file_path),
    )


def misplaced_errors(
    subject: DeclaringCall, outside: Iterable[Path]
) -> list[CheckMessage]:
    """Report each call made outside the module kind it is for.

    A call off the top level or outside its shape raised already, so this is all left.
    """
    return [misplaced_error(subject, file_path) for file_path in outside]


def async_refusal(error: BaseException | None) -> AsyncCallableError | None:
    """Return the `AsyncCallableError` behind a failed load, the error or its cause."""
    for candidate in (error, None if error is None else error.__cause__):
        if isinstance(candidate, AsyncCallableError):
            return candidate
    return None


def async_callable_error(
    code: CheckCode, path: Path, refusal: AsyncCallableError
) -> CheckMessage:
    """Build the `code` error for the module at `path` and the callable it refused."""
    return code.emit(f"{path} did not load. {refusal}", obj=str(path))


def _names_by_file(records: list[tuple[Path, Path, str]]) -> dict[Path, set[str]]:
    """Group the misattributed names by the file they are bound to."""
    grouped: dict[Path, set[str]] = {}
    for _registered_from, declared_in, name in records:
        grouped.setdefault(declared_in, set()).add(name)
    return grouped


def _cross_file_errors(
    subject: RegistrationSubject, records: list[tuple[Path, Path, str]]
) -> list[CheckMessage]:
    """Report each registration bound to a file other than the one that runs it."""
    errors: list[CheckMessage] = []
    for registered_from, declared_in, name in records:
        errors.append(
            subject.code.emit(
                f"{registered_from} runs {subject.decorator} on {name}, declared in "
                f"{declared_in}, so the registration binds to {declared_in} and no "
                f"{subject.render} of {registered_from} collects it. Declare the "
                f"callable in {registered_from}, wrapping the shared helper.",
                obj=str(registered_from),
            )
        )
    return errors


def _dead_file_errors(
    subject: RegistrationSubject,
    registrations: dict[Path, tuple[str, ...]],
    already_reported: dict[Path, set[str]],
) -> list[CheckMessage]:
    """Report registrations bound to a file the renderer never reads.

    A name in `already_reported` is skipped, since the cross-file report names it.
    """
    errors: list[CheckMessage] = []
    for file_path in sorted(registrations, key=str):
        if file_path.name == subject.anchor_name:
            continue
        unreported = set(registrations[file_path]) - already_reported.get(
            file_path, set()
        )
        if not unreported:
            continue
        names = ", ".join(sorted(unreported))
        errors.append(
            subject.code.emit(
                f"{file_path} registers {subject.decorator} callables ({names}) but "
                f"is not a {subject.anchor_name}, so no {subject.render} collects "
                f"them. Declare the callable in the {subject.anchor_name} that "
                "needs it, wrapping this helper.",
                obj=str(file_path),
            )
        )
    return errors


def _by_paths(record: tuple[Path, Path, str]) -> tuple[str, str, str]:
    """Order misattribution records so the report is stable across runs."""
    registered_from, declared_in, name = record
    return (str(registered_from), str(declared_in), name)


__all__ = [
    "CHECK_RUN",
    "DEFAULT_CEILING",
    "WALK_HINT",
    "CacheFault",
    "DeclaringCall",
    "RegistrationSubject",
    "RunMemo",
    "async_callable_error",
    "async_refusal",
    "cache_ceiling",
    "cache_fault",
    "cache_shared",
    "forget_run_memos",
    "misplaced_error",
    "misplaced_errors",
    "raw_scope",
    "registration_file_errors",
    "takes_request",
]
