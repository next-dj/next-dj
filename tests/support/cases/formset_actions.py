from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from django import forms
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.forms import generic_inlineformset_factory
from django.contrib.contenttypes.models import ContentType
from django.http import HttpResponse, HttpResponseRedirect


if TYPE_CHECKING:
    from collections.abc import Callable


class NameRow(forms.Form):
    """A plain row with one name."""

    name = forms.CharField(max_length=20)


NameRows = forms.formset_factory(NameRow)
GroupRows = forms.modelformset_factory(Group, fields=["name"], extra=0)


class SeededGroupRows(GroupRows):
    """A model formset that sets its rows on construction."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """Offer no row at all."""
        super().__init__(*args, **{**kwargs, "queryset": Group.objects.none()})


class NarrowedGroupRows(GroupRows):
    """A model formset that names its rows in `get_queryset`."""

    def get_queryset(self) -> object:
        """Offer no row at all."""
        return Group.objects.none()


def plain_factory() -> object:
    """Return the formset class alone."""
    return NameRows


def empty_kwargs_factory() -> object:
    """Return the formset class with no constructor kwargs."""
    return NameRows, {}


def kwargs_factory() -> object:
    """Return the formset class with constructor kwargs."""
    return NameRows, {"initial": [{"name": "Draft"}]}


def unscoped_factory() -> object:
    """Return a model formset with kwargs that name no rows."""
    return GroupRows, {"auto_id": False}


def scoped_factory() -> object:
    """Return a model formset with the rows it may edit."""
    return GroupRows, {"queryset": Group.objects.none()}


SCOPED_MODEL_FORMSETS: dict[str, object] = {
    "queryset-kwarg": scoped_factory,
    "queryset-in-init": SeededGroupRows,
    "own-get-queryset": NarrowedGroupRows,
    "inline": forms.inlineformset_factory(
        ContentType, Permission, fields=["name"], extra=0
    ),
    "generic-inline": generic_inlineformset_factory(
        Permission, fk_field="codename", fields=["name"], extra=0
    ),
}


@dataclass(frozen=True, slots=True)
class RowsCase:
    """The posted rows of a set over saved groups, and the rows a permission is asked of.

    `saved` posts one row per saved group by its new name, `fresh` one row per new name.
    """

    id: str
    asked: list[str | None]
    saved: dict[str, str] = field(default_factory=dict)
    fresh: tuple[str, ...] = ()


ROWS_CASES: tuple[RowsCase, ...] = (
    RowsCase("unchanged-saved-row", ["ada"], saved={"ada": "ada"}),
    RowsCase("changed-saved-row", ["ada"], saved={"ada": "eve"}),
    RowsCase("every-saved-row", ["ada", "bob"], saved={"ada": "ada", "bob": "eve"}),
    RowsCase("changed-new-row", [None], fresh=("eve",)),
    RowsCase("blank-new-row", ["ada"], saved={"ada": "ada"}, fresh=("",)),
    RowsCase("saved-then-new", ["ada", None], saved={"ada": "ada"}, fresh=("eve",)),
)


@dataclass(frozen=True, slots=True)
class DenialCase:
    """What a permission hook makes to refuse, and the answer the client gets."""

    id: str
    refuse: Callable[[], object]
    status: int
    reason: str
    location: str | None = None


DENIAL_CASES: tuple[DenialCase, ...] = (
    DenialCase("false", lambda: False, 403, "denied"),
    DenialCase("response", lambda: HttpResponse("no", status=409), 409, "response"),
    DenialCase(
        "redirect",
        lambda: HttpResponseRedirect("/paywall/"),
        302,
        "response",
        "/paywall/",
    ),
)
