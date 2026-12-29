"""The pass of a wizard a page shows, sent back so `done` reads no unseen answer.

Two tabs on one pass show forms with numbers of their own, and the pass completes once.
"""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self, override

from next.pages.responses import (
    follows_visitor,
    mark_fresh_render,
    reused_render,
    shared_render,
)
from next.requests import next_of

from .drafts import posted_digest
from .runs import RunState, form_run, read_run, run_slot


if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.http import HttpRequest

    from .drafts import StepData
    from .wizard import FormWizard


WIZARD_FIELD_NAME: Final = "_next_form_pass"
"""The hidden field naming the wizard pass a page shows and what it shows of it."""

_TOKEN: Final = re.compile(r"([0-9a-f]{32})(?:\.([0-9a-f]{32}))?")
_SEAL_SALT: Final = "next.forms.wizard.shown"
_SEAL_LENGTH: Final = 32


@dataclass(frozen=True, slots=True)
class PassToken:
    """The pass a page shows and the digest of the earlier answers it shows."""

    run: str
    sealed: str = ""

    @classmethod
    def parse(cls, raw: str) -> Self | None:
        """Return the token `raw` spells, `None` for anything a page never carries."""
        found = _TOKEN.fullmatch(raw)
        return None if found is None else cls(found[1], found[2] or "")

    @override
    def __str__(self) -> str:
        """Spell the token as the hidden field carries it."""
        return f"{self.run}.{self.sealed}" if self.sealed else self.run


def seal(earlier: "Iterable[tuple[str, StepData]]") -> str:
    """Return a keyed digest of the earlier answers, an empty row after each step."""
    rows: list[tuple[str, ...]] = []
    for name, data in earlier:
        fields = ((field, *values) for field, values in sorted(data.items()))
        rows += [(name,), *fields, ()]
    return posted_digest(_SEAL_SALT, rows)[:_SEAL_LENGTH]


def _earlier(wizard: "FormWizard") -> "list[tuple[str, StepData]]":
    """Return the stored answers of the listed steps before the current one."""
    names = wizard.step_names()
    before = names[: names.index(wizard.current_step())]
    stored = wizard.draft.steps
    return [(name, stored[name]) for name in before if name in stored]


def _kept(request: "HttpRequest") -> dict[tuple[str, str], PassToken | None]:
    """Return the tokens the renders of `request` show again, creating the memo."""
    namespace = next_of(request)
    memo = namespace.wizard_passes
    if memo is None:
        memo = namespace.wizard_passes = {}
    return memo


def shown_token(wizard: "FormWizard") -> PassToken | None:
    """Return the token of what the current step shows, `None` for no token.

    A page a shared cache may keep carries none, or every visitor would post one pass. A
    first step the browser may show again carries none until an answer is stored, and
    any page that names a pass is asked for again.
    """
    step = wizard.current_step()
    if not step:
        return None
    memo = _kept(wizard.request)
    key = (wizard.storage_id, step)
    if key in memo:
        return memo[key]
    # The draft is read first, as stored answers keep the page of one visitor private.
    draft = wizard.draft
    if shared_render(wizard.request) and not follows_visitor(wizard.request):
        return None
    if reused_render(wizard.request) and not draft.version and wizard.is_first():
        return None
    mark_fresh_render(wizard.request)
    earlier = _earlier(wizard)
    return PassToken(draft.run, seal(earlier) if earlier else "")


def posted_token(request: "HttpRequest") -> PassToken | None:
    """Return the token the posting page carried, `None` for none or a misfit."""
    if WIZARD_FIELD_NAME not in request.POST:
        return None
    return PassToken.parse(request.POST.get(WIZARD_FIELD_NAME, ""))


def keep_token(wizard: "FormWizard", token: PassToken | None) -> None:
    """Have the renders of this request show the token the page posted, or none.

    A fresh token would pass answers another tab changed since off as seen.
    """
    _kept(wizard.request)[wizard.storage_id, wizard.current_step()] = token


def renew_token(wizard: "FormWizard") -> None:
    """Have the renders of this request show a token of what is stored now."""
    _kept(wizard.request).pop((wizard.storage_id, wizard.current_step()), None)


def pass_names(wizard: "FormWizard") -> tuple[str, ...]:
    """Return the names the pass of the request completes under, its own first.

    The token of the posting page names it. A page without one is named by its stored
    draft and by the number of its form, as a repeat finds the draft already dropped.
    """
    token = posted_token(wizard.request)
    if token is not None:
        return (token.run,)
    draft = wizard.draft
    number = form_run(wizard.request)
    if number is None:
        return (draft.run,)
    return (draft.run, number) if draft.version else (number,)


def pass_of(wizard: "FormWizard") -> str:
    """Return the name of the pass of the request, the same for a send and its retry."""
    return pass_names(wizard)[0]


def pass_slot(storage_id: str, run: str) -> str:
    """Return the slot under which the completion of the pass `run` is claimed."""
    return run_slot(storage_id, run)


def completed(storage_id: str, run: str) -> bool:
    """Whether the pass `run` ran to its end."""
    record = read_run(pass_slot(storage_id, run))
    return record is not None and record.finished


def drifted(wizard: "FormWizard", token: PassToken | None) -> RunState | None:
    """Return how the stored answers left the page behind `token`, `None` when they fit.

    The first step has no earlier answers, and a page without a token names none.
    """
    if token is None or (not token.sealed and wizard.is_first()):
        return None
    earlier = _earlier(wizard)
    if earlier and token == PassToken(wizard.draft.run, seal(earlier)):
        return None
    return RunState.CHANGED if wizard.draft.steps else RunState.EXPIRED


__all__ = [
    "WIZARD_FIELD_NAME",
    "PassToken",
    "completed",
    "drifted",
    "keep_token",
    "pass_names",
    "pass_of",
    "pass_slot",
    "posted_token",
    "renew_token",
    "seal",
    "shown_token",
]
