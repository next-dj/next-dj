"""Wizard step dispatch and the validate-only short circuit."""

import time
from functools import partial
from typing import TYPE_CHECKING, Any

from django.http import HttpResponse, HttpResponseBadRequest

from next.deps.resolver import current_resolver
from next.forms.drafts import step_payload
from next.pages.grants import spend_grants

from .permissions import enforce_object_permissions
from .responses import (
    HTTP_ERROR_FLOOR,
    ActionOutcome,
    ActionOutcomeKind,
    normalize_handler_response,
)


if TYPE_CHECKING:
    from django import forms as django_forms
    from django.http import HttpRequest, HttpResponseBase

    from next.forms.backends import FormActionBackend
    from next.forms.wizard import FormWizard

    from . import DispatchState


def maybe_validate_only(
    backend: "FormActionBackend",
    request: "HttpRequest",
    form: "django_forms.Form",
    action_name: str,
    state: "DispatchState",
    *,
    wizard: "FormWizard | None" = None,
) -> "HttpResponse | None":
    """Return a validate-only response when the request asks for one.

    Runs only after both authorization layers pass, so no validator is an oracle.
    """
    return backend.shaper.validate(
        backend,
        request,
        form,
        action_name=action_name,
        uid=state.uid or "",
        wizard=wizard,
    )


def _advance(
    action_name: str, wizard: "FormWizard", step: str, state: "DispatchState"
) -> ActionOutcome:
    """Return the redirect to `step` of the wizard."""
    return ActionOutcome(
        kind=ActionOutcomeKind.WIZARD_ADVANCE,
        action_name=action_name,
        uid=state.uid,
        redirect_to=wizard.goto(step),
        wizard=wizard,
        page_path=state.page_path,
    )


def _bind_wizard_step(
    backend: "FormActionBackend",
    request: "HttpRequest",
    action_name: str,
    wizard_class: "type[FormWizard]",
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome | tuple[FormWizard, str, django_forms.Form]":
    """Bind the step form and check its object, or return an early answer.

    A step whose earlier steps hold no data goes back to the first of them.
    """
    wizard = wizard_class(
        request=request, url_kwargs=state.url_kwargs, base_path=state.origin_match.path
    )
    step_name = wizard.current_step()
    form_class = wizard.step_form_class(step_name)
    if form_class is None:
        return HttpResponseBadRequest("Unknown wizard step")
    gap = wizard.first_incomplete_step(before=step_name)
    if gap is not None:
        return _advance(action_name, wizard, gap, state)
    form_kwargs = wizard.get_form_kwargs(step_name)
    form = form_class(request.POST, request.FILES, **form_kwargs)
    denial = enforce_object_permissions(form, request, state)
    if denial is not None:
        return denial
    validated = maybe_validate_only(
        backend, request, form, action_name, state, wizard=wizard
    )
    if validated is not None:
        return validated
    return wizard, step_name, form


def _revalidated(
    request: "HttpRequest",
    action_name: str,
    wizard: "FormWizard",
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome | dict[str, Any]":
    """Bind every live step to its stored data and merge it, or answer the first gap.

    Each step answers its object check again, so a row lost since cannot complete.
    """
    merged: dict[str, Any] = {}
    for name in wizard.step_names():
        form = wizard.bind_step(name)
        if form is None or not form.is_valid():
            return _advance(action_name, wizard, name, state)
        denial = enforce_object_permissions(form, request, state)
        if denial is not None:
            return denial
        merged.update(form.cleaned_data)
    return merged


def _complete(
    request: "HttpRequest",
    action_name: str,
    wizard: "FormWizard",
    state: "DispatchState",
    form: "django_forms.Form",
) -> "HttpResponse | ActionOutcome":
    """Run `done` over the revalidated steps once, for the request that claims the run.

    A request that loses the claim goes back to the first step, the run being done.
    """
    merged = _revalidated(request, action_name, wizard, state)
    if not isinstance(merged, dict):
        return merged
    if not wizard.claim():
        return _advance(action_name, wizard, wizard.step_names()[0], state)
    resolved = current_resolver().resolve_dependencies(
        wizard.done,
        request=request,
        cleaned_data=merged,
        _cache=state.dep_cache,
        _stack=state.dep_stack,
        **state.url_kwargs,
    )
    start = time.perf_counter()
    raw = wizard.done(**resolved)
    duration_ms = (time.perf_counter() - start) * 1000
    result = normalize_handler_response(raw, wizard.done)
    state.succeed(request, wizard, merged, rerenders=result is None)
    wizard_class = type(wizard)

    def finish(response: "HttpResponseBase") -> None:
        if response.status_code < HTTP_ERROR_FLOOR:
            wizard.clear_storage()
            state.emit_wizard_completed(request, wizard_class, merged)

    state.reports.append(finish)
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
    wizard_class: "type[FormWizard]",
    state: "DispatchState",
) -> "HttpResponse | ActionOutcome":
    """Validate the current wizard step, then route forward or finalise."""
    bound = _bind_wizard_step(backend, request, action_name, wizard_class, state)
    if not isinstance(bound, tuple):
        return bound
    wizard, step_name, form = bound
    if not form.is_valid():
        state.emit_form_validation_failed(request, action_name, form)
        return ActionOutcome(
            kind=ActionOutcomeKind.INVALID,
            action_name=action_name,
            uid=state.uid,
            form=form,
            url_kwargs=state.url_kwargs,
            wizard=wizard,
            page_path=state.page_path,
            origin=state.origin,
        )

    spend_grants(request)
    if not wizard.save_step(step_name, step_payload(request)):
        return _advance(action_name, wizard, step_name, state)
    cleaned = dict(form.cleaned_data)
    state.prelude.append(
        partial(
            state.emit_wizard_step_submitted, request, wizard_class, step_name, cleaned
        )
    )
    # A direct POST to the last step must not finalise over a gap, so reroute to it.
    next_step = wizard.next_step(step_name) or wizard.first_incomplete_step()
    if next_step is None:
        return _complete(request, action_name, wizard, state, form)
    state.reports.append(
        partial(state.emit_action_dispatched, request, action_name, form, 0.0)
    )
    return _advance(action_name, wizard, next_step, state)
