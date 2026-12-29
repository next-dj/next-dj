"""Wizard step dispatch and the validate-only short circuit."""

import logging
import time
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest

from next.deps.resolver import current_resolver
from next.forms.drafts import posted_fields
from next.forms.formsets import forget_errors
from next.forms.passes import (
    drifted,
    keep_token,
    pass_names,
    pass_of,
    posted_token,
    renew_token,
)
from next.forms.runs import FormRefusal, RunRecord, read_run, run_slot, wait_run
from next.pages.grants import spend_grants

from .permissions import enforce_object_permissions
from .responses import (
    ActionOutcome,
    ActionOutcomeKind,
    RunRefusalError,
    normalize_handler_response,
    refusable,
)
from .runs import RepeatAnswer, Submission


if TYPE_CHECKING:
    from django import forms as django_forms
    from django.http import HttpRequest

    from next.forms.backends import FormActionBackend
    from next.forms.wizard import FormWizard

    from . import DispatchState


logger = logging.getLogger(__name__)


def maybe_validate_only(
    backend: "FormActionBackend",
    request: "HttpRequest",
    form: "django_forms.Form | None",
    action_name: str,
    state: "DispatchState",
    *,
    wizard: "FormWizard | None" = None,
) -> "HttpResponse | None":
    """Return a validate-only response when the request asks for one.

    Runs only after both authorization layers pass, so no validator is an oracle. The
    `form` is `None` for an action without one, which such a pass must not run either.
    """
    if not backend.shaper.validating(request):
        return None
    return backend.shaper.validate(
        backend,
        request,
        form,
        action_name=action_name,
        uid=state.uid or "",
        wizard=wizard,
    )


@dataclass(frozen=True, slots=True)
class _PostedStep:
    """One submission of a step, its form bound and its page up to date."""

    wizard: "FormWizard"
    name: str
    form: "django_forms.Form"


def _sent(
    backend: "FormActionBackend", request: "HttpRequest", state: "DispatchState"
) -> Submission:
    """Return the submission of a step, told from another step by its page."""
    token = str(posted_token(request) or "")
    return Submission.of(backend.shaper, request, state.origin_match.path, token)


def open_wizard(
    backend: "FormActionBackend",
    request: "HttpRequest",
    wizard_class: "type[FormWizard]",
    state: "DispatchState",
) -> "FormWizard":
    """Return the wizard of the request once a completion of its pass is waited for.

    A transaction held open meanwhile could keep the first one from its commit, so this
    comes ahead of it. A page without a token names no pass until its last step.
    """
    wizard = wizard_class(
        request=request, url_kwargs=state.url_kwargs, base_path=state.origin_match.path
    )
    named = posted_token(request) is not None or wizard.next_step() is None
    if named and not backend.shaper.validating(request):
        wait_run(run_slot(wizard.storage_id, pass_of(wizard)))
    return wizard


def _detour(wizard: "FormWizard") -> str | None:
    """Return the step a refused page leads to, `None` when its own can still show.

    A step behind a gap, or one the answers no longer list, has no form to show.
    """
    step = wizard.current_step()
    gap = wizard.first_incomplete_step(before=step)
    return step if gap is None and wizard.asked_step not in {None, step} else gap


def _turned_away(
    wizard: "FormWizard", reason: FormRefusal, form: "django_forms.Form | None" = None
) -> RunRefusalError:
    """Return the refusal of a page that is out of date, on `form` while it can show.

    The form comes back with what is stored now, so its next submission passes. A run
    under way keeps the posted token, so no second press completes it again, and so does
    a step that was not saved, whose page showed what is stored.
    """
    step = _detour(wizard)
    if step is not None:
        return RunRefusalError(reason, None, wizard, wizard.goto(step))
    if reason not in {FormRefusal.RUNNING, FormRefusal.UNSAVED}:
        renew_token(wizard)
    return RunRefusalError(reason, form, wizard)


def _told(
    wizard: "FormWizard",
    name: str,
    record: RunRecord,
    sent: Submission,
    state: "DispatchState",
) -> RepeatAnswer | FormRefusal:
    """Return what `sent` gets from the `record` that holds the pass `name`.

    The draft is read anew, and that of a completed pass reads as empty from then on, so
    a refusal leads to the first step and a stale one answers nothing.
    """
    met = state.run.meet(sent, record)
    wizard.reread_draft(name if record.finished else None)
    return met


def _take_pass(
    backend: "FormActionBackend",
    request: "HttpRequest",
    wizard: "FormWizard",
    state: "DispatchState",
) -> RepeatAnswer | FormRefusal | None:
    """Claim the pass of the request, or return what the press that holds it left.

    A pass without a token has more names than one, and each of them is claimed.
    """
    sent = _sent(backend, request, state)
    names = {run_slot(wizard.storage_id, name): name for name in pass_names(wizard)}
    held = state.run.take(sent, names)
    if held is None:
        wizard.hold_pass(pass_of(wizard))
        return None
    slot, record = held
    return _told(wizard, names[slot], record, sent, state)


def _held_off(
    backend: "FormActionBackend",
    request: "HttpRequest",
    wizard: "FormWizard",
    state: "DispatchState",
) -> RepeatAnswer | FormRefusal | None:
    """Return what answers the step in place of its form, `None` for nothing.

    The last step claims its pass first of all, as the first press may have used up the
    right, the row or the answer its form asks for. A validate pass claims nothing.
    """
    token, checking = posted_token(request), backend.shaper.validating(request)
    if not checking and wizard.next_step() is None:
        return _take_pass(backend, request, wizard, state) or drifted(wizard, token)
    drift = drifted(wizard, token)
    if drift is None:
        return None
    name = pass_of(wizard)
    record = read_run(run_slot(wizard.storage_id, name))
    if record is None:
        return drift
    if checking:
        return record.refusal
    return _told(wizard, name, record, _sent(backend, request, state), state)


def _bind_wizard_step(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    wizard: "FormWizard",
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome | _PostedStep":
    """Bind the step form and check its object, or return an early answer.

    A step whose earlier steps hold no data goes back to the first of them. A page that
    is out of date is refused once its form is bound, a validate pass answering first,
    and the last step of a completed pass gets the answer of `done` again.
    """
    step_name = wizard.current_step()
    form_class = wizard.step_form_class(step_name)
    if form_class is None:
        return HttpResponseBadRequest("Unknown wizard step")
    reason = _held_off(backend, request, wizard, state)
    if isinstance(reason, RepeatAnswer):
        return reason.outcome(action_name, state.uid)
    if reason is None:
        gap = wizard.first_incomplete_step(before=step_name)
        if gap is not None:
            return state.advance(action_name, wizard, wizard.goto(gap))
    elif _detour(wizard) is not None:
        raise _turned_away(wizard, reason)
    keep_token(wizard, posted_token(request))
    form = form_class(request.POST, request.FILES, **wizard.step_kwargs(step_name))
    denial = enforce_object_permissions(form, request, state)
    if denial is not None:
        return denial
    validated = maybe_validate_only(
        backend, request, form, action_name, state, wizard=wizard
    )
    if validated is not None:
        return validated
    if reason is not None:
        if state.run.refusal is not None:
            forget_errors(form)
        raise _turned_away(wizard, reason, form)
    return _PostedStep(wizard, step_name, form)


def _submitted(
    request: "HttpRequest",
    wizard: "FormWizard",
    state: "DispatchState",
    step: str,
    form: "django_forms.Form",
) -> None:
    """Announce the accepted `step` once the action commits."""
    cleaned = dict(form.cleaned_data)
    state.prelude.append(
        partial(state.emit_wizard_step_submitted, request, type(wizard), step, cleaned)
    )


def _revalidated(
    request: "HttpRequest",
    action_name: str,
    posted: _PostedStep,
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome | dict[str, Any]":
    """Bind every listed step to its stored data and merge it, or answer the first gap.

    Each step answers its object check again, so a row lost since cannot complete.
    The posted step merges its validated form, the uploads included.
    """
    wizard = posted.wizard
    merged: dict[str, Any] = {}
    for name in wizard.step_names():
        if name == posted.name:
            merged.update(posted.form.cleaned_data)
            continue
        stored = wizard.bind_step(name)
        if stored is None or not stored.is_valid():
            return state.advance(action_name, wizard, wizard.goto(name))
        denial = enforce_object_permissions(stored, request, state)
        if denial is not None:
            return denial
        merged.update(stored.cleaned_data)
    return merged


def _drop_draft(wizard: "FormWizard", pass_id: str) -> None:
    """Drop the draft of the completed pass `pass_id`, its failure logged.

    `done` took place by then, so its visitor and its receivers are told either way.
    """
    try:
        wizard.clear_storage(pass_id)
    except Exception:
        logger.exception("A completed %s kept its draft", type(wizard).__name__)


def _complete(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    posted: _PostedStep,
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome":
    """Run `done` over the revalidated steps once, for the request that claims the pass.

    A step only its posted answer made the last one claims the pass here. A request that
    loses it is refused, or answered as the last step it repeats. The pass ends once the
    action commits, whatever status `done` answers with.
    """
    wizard, form = posted.wizard, posted.form
    if not state.run.taken:
        met = _take_pass(backend, request, wizard, state)
        if isinstance(met, RepeatAnswer):
            renew_token(wizard)
            return met.outcome(action_name, state.uid)
        if met is not None:
            raise _turned_away(wizard, met, form)
    merged = _revalidated(request, action_name, posted, state)
    if not isinstance(merged, dict):
        return merged
    pass_id = wizard.pass_id
    _submitted(request, wizard, state, posted.name, form)
    resolved = current_resolver().resolve_dependencies(
        wizard.done,
        request=request,
        form=form,
        cleaned_data=merged,
        _cache=state.dep_cache,
        _stack=state.dep_stack,
        **state.url_kwargs,
    )
    start = time.perf_counter()
    raw = refusable(wizard.done, resolved, state, form, wizard)
    duration_ms = (time.perf_counter() - start) * 1000
    result = normalize_handler_response(raw, wizard.done)
    renew_token(wizard)
    # A page of the pass may come back for as long as the session that holds its draft.
    state.prelude += state.run.finish(result, settings.SESSION_COOKIE_AGE)
    state.succeed(request, wizard, rerenders=result is None, merged=merged)
    state.prelude += [
        partial(_drop_draft, wizard, pass_id),
        partial(state.emit_wizard_completed, request, type(wizard), merged),
    ]
    state.reports.append(
        partial(state.emit_action_dispatched, request, action_name, form, duration_ms)
    )
    return ActionOutcome(
        kind=ActionOutcomeKind.RESULT,
        action_name=action_name,
        uid=state.uid,
        raw=result,
        form=form,
        wizard=wizard,
    )


def dispatch_wizard(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    wizard: "FormWizard",
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome":
    """Validate the current wizard step, then route forward or finalise.

    Only a step another step follows is stored, so the last never leaves the request.
    """
    posted = _bind_wizard_step(backend, request, action_name, wizard, state)
    if not isinstance(posted, _PostedStep):
        return posted
    step_name, form = posted.name, posted.form
    if not form.is_valid():
        state.emit_form_validation_failed(request, action_name, form)
        return state.invalid(request, action_name, form, wizard)

    spend_grants(request)
    wizard.hold_step(step_name, form)
    if wizard.next_step(step_name) is None:
        gap = wizard.first_incomplete_step()
        if gap is not None:
            return state.advance(action_name, wizard, wizard.goto(gap))
        return _complete(backend, request, action_name, posted, state)
    if not wizard.save_step(step_name, posted_fields(request)):
        # The writes that won may have changed an earlier answer the page showed.
        found = _held_off(backend, request, wizard, state)
        if isinstance(found, RepeatAnswer):
            return found.outcome(action_name, state.uid)
        raise _turned_away(wizard, found or FormRefusal.UNSAVED, form)
    _submitted(request, wizard, state, step_name, form)
    state.reports.append(
        partial(state.emit_action_dispatched, request, action_name, form, 0.0)
    )
    # The save may have met other answers, so the step after it is asked for again.
    next_step = wizard.next_step(step_name) or step_name
    return state.advance(action_name, wizard, wizard.goto(next_step))
