import inspect
import sys
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Final, NamedTuple

import pytest
from django import forms
from django.contrib.auth.models import Group, Permission, User
from django.contrib.contenttypes.models import ContentType
from django.db.models import QuerySet

from next.deps import ResolutionContext
from next.deps.loader import count_job
from next.deps.plan import InjectionPlan, ParameterFiller, ParameterPlan
from next.deps.providers import ParameterProvider
from next.deps.resolver import DependencyResolver
from next.deps.scope import RequestScope
from next.pages.loaders import _load_python_module


# Python 3.14 defers every annotation by itself, an earlier one needs the future import.
DEFERRED_ANNOTATIONS: Final = (
    "" if sys.version_info >= (3, 14) else "from __future__ import annotations\n"
)


def deferred_module(path: Path, source: str) -> ModuleType:
    """Load `source` from `path` with its annotations deferred as Python 3.14 does."""
    path.write_text(DEFERRED_ANNOTATIONS + source)
    module = _load_python_module(path)
    assert module is not None
    return module


class PlanEntry(NamedTuple):
    """One compiled plan entry read by field name instead of by position.

    Unpacking the raw tuple fails loudly when the plan grows a field.
    """

    name: str
    candidates: tuple[ParameterProvider, ...]
    claims: tuple[ParameterFiller, ...]
    fallback: object
    param: inspect.Parameter
    filler: ParameterFiller | None


def plan_entry(entry: ParameterPlan) -> PlanEntry:
    """Return the named view of one compiled plan entry, its candidates split apart."""
    name, candidates, fallback, param, filler = entry
    providers = tuple(provider for provider, _claim in candidates)
    claims = tuple(claim for _provider, claim in candidates)
    return PlanEntry(name, providers, claims, fallback, param, filler)


def plan_entries(plan: InjectionPlan) -> tuple[PlanEntry, ...]:
    """Return every entry of `plan` in compile order, read by field name."""
    return tuple(plan_entry(entry) for entry in plan)


def plan_by_name(plan: InjectionPlan) -> dict[str, PlanEntry]:
    """Index the entries of `plan` by the parameter name each one fills."""
    return {entry.name: entry for entry in plan_entries(plan)}


class AForm(forms.Form):
    """A form class the `DForm[...]` and annotation matches are pinned against."""


class OtherForm(forms.Form):
    """A second form class, so a mismatch has something to mismatch with."""


class DeferringProvider:
    """Protocol provider that defers every static verdict and claims one name.

    Records every parameter and context it is asked about, proving the replay ran.
    """

    def __init__(self, name: str | None = "flag", value: object = "STUB") -> None:
        """Claim `name` and answer `value` for it."""
        self.name = name
        self.value = value
        self.seen: list[str] = []
        self.contexts: list[ResolutionContext] = []

    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        self.seen.append(param.name)
        self.contexts.append(context)
        return param.name == self.name

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        return self.value

    def static_can_handle(self, param: inspect.Parameter) -> bool | None:
        return None


def _visible_content_types(scope: object) -> QuerySet[ContentType]:
    return ContentType.objects.filter(app_label=scope)


def _visible_permissions(scope: object) -> QuerySet[Permission]:
    return Permission.objects.filter(content_type__app_label=scope)


def _visible_groups(scope: object) -> QuerySet[Group]:
    if isinstance(scope, User):
        return scope.groups.all()
    return Group.objects.filter(name__startswith=f"{scope}:")


def install_visibility_hooks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give the auth and contenttypes default managers a `visible_to` hook.

    A group is visible to a member user or a name prefix, the rest to an app label.
    """
    for model, hook in (
        (ContentType, _visible_content_types),
        (Permission, _visible_permissions),
        (Group, _visible_groups),
    ):
        monkeypatch.setattr(model._default_manager, "visible_to", hook, raising=False)


@contextmanager
def counted(scope: RequestScope | None, deadline: float) -> Generator[None]:
    """Count the code of the block as one job of the request, admitted as it starts."""
    job = count_job(scope, deadline)
    if job is None:
        yield
        return
    try:
        with job.running():
            yield
    finally:
        job.end()


@dataclass(slots=True)
class UnhashableHandler:
    """Callable object no mapping can key, the way an `eq=True` dataclass is."""

    tag: str = "x"

    def __call__(self, plain: int = 3) -> int:
        return plain


def themed_resolver() -> DependencyResolver:
    """Fresh resolver with its providers loaded and the `theme` dependency bound."""
    planned = DependencyResolver()
    planned.dependency("theme")(lambda: "dark")
    planned._sync_providers()
    return planned
