"""Shared helpers used by per-subpackage system-check modules.

It also re-exports the discovery helpers and the `next.conf` errors and path probes.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings

from next.caches import IdentityMemo, Source
from next.conf.checks import error_for_wrong_shape, errors_for_unknown_keys
from next.conf.defaults import USER_SETTING
from next.conf.imports import callable_problem, class_problem, import_backend_class
from next.discovery import (
    PageRootsError,
    discover_page_registrations,
    first_visit,
    get_page_roots,
    get_pages_directories,
    get_route_manager,
    iter_page_tree_component_folders,
    iter_scanned_page_pairs,
    iter_scanned_pages,
    page_tree_skip_names,
    read_page_roots,
    reset_route_manager_cache,
)
from next.errors import AsyncCallableError


if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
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
    raw = getattr(settings, USER_SETTING, None)
    if not isinstance(raw, dict):
        return None
    scope = raw.get(name)
    return scope if isinstance(scope, dict) else None


def takes_request(func: Callable[..., Any]) -> bool:
    """Whether `func` can be called with the request as its one positional argument.

    A callable whose signature cannot be inspected counts as taking the request.
    """
    try:
        inspect.signature(func).bind(None)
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
    "WALK_HINT",
    "DeclaringCall",
    "PageRootsError",
    "RegistrationSubject",
    "RunMemo",
    "async_callable_error",
    "async_refusal",
    "callable_problem",
    "class_problem",
    "discover_page_registrations",
    "error_for_wrong_shape",
    "errors_for_unknown_keys",
    "first_visit",
    "forget_run_memos",
    "get_page_roots",
    "get_pages_directories",
    "get_route_manager",
    "import_backend_class",
    "iter_page_tree_component_folders",
    "iter_scanned_page_pairs",
    "iter_scanned_pages",
    "misplaced_error",
    "misplaced_errors",
    "page_tree_skip_names",
    "raw_scope",
    "read_page_roots",
    "registration_file_errors",
    "reset_route_manager_cache",
    "takes_request",
]
