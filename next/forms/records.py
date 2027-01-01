"""The name a form gives the saved record it edits, so two records never mix."""

import json
import re
from typing import TYPE_CHECKING, Final, cast

from django.db.models import Model
from django.forms.models import BaseModelForm, BaseModelFormSet

from next.identity import subject_digest
from next.requests import held_next, next_of


if TYPE_CHECKING:
    from django.http import HttpRequest


RECORD_FIELD_NAME: Final = "_next_form_record"
"""The hidden field with the action of a form and the name its page gave it, or none."""

_SALT: Final = "next.forms.record"

_LENGTH: Final = 16
"""The hex digits kept of the digest, enough to tell the records of a page apart."""

_SHOWN: Final = re.compile(rf"(?:[0-9a-f]{{{_LENGTH}}})?")
"""The names a page gives, so an answer repeats nothing else."""

_MODEL_FORMS: Final = (BaseModelForm, BaseModelFormSet)

_NOTED: Final = "_next_record_name"


def note_record(form: object) -> None:
    """Keep the name `form` was built under, before its handler writes the record.

    A refused create leaves an instance with a key, and an edited key names another.
    """
    setattr(form, _NOTED, _named(form))


def record_name(form: object) -> str | None:
    """Return the name of the saved record `form` edits, `None` for any other form.

    An inline formset edits its parent, and a key that is not loaded names nothing.
    """
    return getattr(form, _NOTED) if hasattr(form, _NOTED) else _named(form)


def note_renamed_record(request: "HttpRequest", uid: str | None, form: object) -> None:
    """Give the posted `form` of the action `uid` the name its page gave it.

    A hook that picks the record by the body picks none, or another, for the page. A
    button may post the fields of one form to the action of another, which says nothing.
    """
    sender, found, shown = request.POST.get(RECORD_FIELD_NAME, "").rpartition(":")
    name = shown_record(form)
    if name in {None, shown} or not found or sender != (uid or ""):
        return
    if _SHOWN.fullmatch(shown):
        setattr(form, _NOTED, shown or None)
        next_of(request).renamed_record = (uid, name, shown)


def shown_record(form: object) -> str | None:
    """Return the name a render gives a model form, empty without a saved record."""
    return record_name(form) or "" if isinstance(form, _MODEL_FORMS) else None


def redrawn_record(request: "HttpRequest", uid: str | None, form: object) -> str | None:
    """Return the name of a `form` built anew on a POST, as its page gave it.

    The client matches forms by it, so an answer that renames one replaces its fields.
    A visit has no body, so its hooks pick the record its own page shows. A form that
    creates one takes no name, or a text typed for the record of the page would stay.
    """
    name = shown_record(form)
    held = held_next(request) if request.method == "POST" else None
    renamed = None if held is None else held.renamed_record
    if not name or renamed is None or renamed[:2] != (uid, name):
        return name
    return renamed[2]


def record_field(uid: str | None, name: str) -> str:
    """Return what a form of the action `uid` posts about its name."""
    return f"{uid or ''}:{name}"


def _named(form: object) -> str | None:
    """Return the digest of the model and the loaded key of the record of `form`."""
    if not isinstance(form, _MODEL_FORMS):
        return None
    record = getattr(form, "instance", None)
    if not isinstance(record, Model) or record._state.adding:
        return None
    key = [record.__dict__.get(field.attname) for field in record._meta.pk_fields]
    if any(value is None for value in key):
        return None
    model = cast("type[Model]", record._meta.concrete_model)
    text = json.dumps([model._meta.label, *map(str, key)])
    return subject_digest(text, _SALT)[:_LENGTH]


__all__ = [
    "RECORD_FIELD_NAME",
    "note_record",
    "note_renamed_record",
    "record_field",
    "record_name",
    "redrawn_record",
    "shown_record",
]
