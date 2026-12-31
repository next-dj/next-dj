"""POST dispatch pipeline for form actions."""

import logging
import time
from copy import copy
from dataclasses import dataclass, field, replace
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, ClassVar, Final, cast

from django.contrib import messages
from django.core.exceptions import BadRequest, ObjectDoesNotExist, PermissionDenied
from django.db.models import Model, QuerySet
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)

from next.boundaries.failures import kind_of
from next.conf.settings import refuse_mistyped
from next.deps import UnboundObjectError, bind_dep_cache
from next.deps.resolver import current_resolver
from next.forms.build import build_form, resolve_form_class
from next.forms.errors import SessionRotationError
from next.forms.formsets import error_field_names, error_message_count, forget_errors
from next.forms.origin import form_origin
from next.forms.records import note_renamed_record
from next.forms.rendering import forget_edited, render_origin_page
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    form_validation_failed,
    wizard_completed,
    wizard_step_submitted,
)
from next.forms.transport import (
    TRANSPORT_HEADER,
    claim_refused,
    http_only,
    mark_dispatched,
    pin_session,
    roll_back,
    rotation_refused,
    tunneled,
)
from next.forms.uid import posted_origin_path
from next.pages import page
from next.pages.grants import spend_grants
from next.pages.graph import GuardAnswer
from next.pages.responses import frame_page_response
from next.permissions.markers import OPEN
from next.ports import marked_zones, stamp_router
from next.requests import RequestKind
from next.transactions import HookedBlock, atomic_scope, request_atomic
from next.utils import announce, redirects
from next.wire import RESPONSE_ACTION, RESPONSE_FORM

from .effects import Effect, after_commit, open_transactions
from .permissions import (
    action_branch,
    check_login,
    check_permissions,
    check_tree_access,
    declared_view_permissions,
    emit_form_access_denied,
    enforce_object_permissions,
    enforce_registered_permissions,
    enforce_view_permissions,
    guard_rule,
    object_permissions,
    produced_rule,
)
from .responses import (
    HTTP_ERROR_FLOOR,
    NO_ORIGIN_PAGE,
    ActionOutcome,
    ActionOutcomeKind,
    RefusalError,
    RunRefusalError,
    called,
    ensure_http_response,
    lay_error,
    normalize_handler_response,
    refusable,
    refused_origin,
    send_success_message,
)
from .runs import FormRun, RepeatAnswer, UnguardedRepeatError, UnguardedSendError
from .wizard import dispatch_wizard, maybe_validate_only, open_wizard


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from django import forms as django_forms
    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    from next.forms.backends import ActionMeta, FormActionBackend
    from next.forms.base import BaseForm as NextBaseForm
    from next.forms.origin import OriginMatch
    from next.forms.transport import SessionPin
    from next.forms.wizard import FormWizard
    from next.permissions.markers import AccessRule
    from next.transactions.hooks import Hook

    from .permissions import DenialLayer, DenialReason
    from .responses import SuccessMessageSource


logger = logging.getLogger(__name__)

_SERVER_ERROR: Final = 500
_UNGUARDED: Final = "Nothing tells whether this form ran before, so its repeat did not."
_ROWS: Final = (Model, QuerySet)
_USED_UP: Final = (PermissionDenied, Http404, ObjectDoesNotExist)
"""What a form raises whose right or row an earlier press of it used up."""


class FormActionDispatch:
    """Shared POST pipeline and response shaping for backends.

    Sends its signals with itself as sender and the wizard signals with the wizard.
    """

    # Documented address for custom backends driving the pipeline, so it is public.
    ensure_http_response = staticmethod(ensure_http_response)

    @staticmethod
    def dispatch(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
    ) -> "HttpResponseBase":
        """Authorize the action, then validate the form and run the handler atomically.

        A denied request opens no transaction, so a denial receiver's writes survive. A
        login or logout inside the action clears the client router.
        """
        refuse_mistyped()
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        with marked_zones(request):
            response = FormActionDispatch._transported(
                backend, request, action_name, meta
            )
        return stamp_router(response, request)

    @staticmethod
    def _transported(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
    ) -> "HttpResponseBase":
        """Run the action the posted origin authorizes, a tunnel needing `"any"`."""
        transport = meta.transport
        if not tunneled(request):
            response = FormActionDispatch._unbound(
                backend, request, action_name, meta, None
            )
            if transport != "http":
                response[TRANSPORT_HEADER] = transport
            return response
        mark_dispatched(request)
        if transport == "http":
            return http_only()
        return FormActionDispatch._pinned(backend, request, action_name, meta)

    @staticmethod
    def _pinned(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
    ) -> "HttpResponseBase":
        """Run a tunneled action whose session key may not change.

        A rotation stops it before the store writes and rolls its transaction back. A
        form no store claimed is refused before it runs, so it comes over HTTP instead.
        """
        pin = pin_session(request)
        try:
            response = FormActionDispatch._unbound(
                backend, request, action_name, meta, pin
            )
        except UnguardedSendError:
            return claim_refused()
        except SessionRotationError:
            pass
        else:
            if not pin.rotated:
                response[TRANSPORT_HEADER] = "any"
                return response
        roll_back(request)
        pin.discard()
        logger.warning(
            "action %r rotated the session over the tunnel and was refused", action_name
        )
        return rotation_refused()

    @staticmethod
    def _unbound(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase":
        """Admit the action, a 400 for an origin that lacks a URL kwarg it needs.

        A repeat the runtime sends that nothing tells from a first send gets a 503.
        """
        try:
            return FormActionDispatch._claimed(backend, request, action_name, meta, pin)
        except UnguardedRepeatError:
            logger.warning(
                "action %r refused a repeat, as nothing tells what its first copy did",
                action_name,
            )
            return HttpResponse(_UNGUARDED, status=HTTPStatus.SERVICE_UNAVAILABLE)
        except UnboundObjectError as exc:
            if exc.parent:
                raise
            logger.warning(
                "action %r received an origin without the URL kwarg %r",
                action_name,
                exc.key,
            )
            return HttpResponseBadRequest(
                f"Action {action_name!r} needs a URL kwarg the origin lacks."
            )

    @staticmethod
    def _claimed(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase":
        """Admit the action under the number of its form, or repeat its answer.

        The number comes before the access checks and the form, as the first press may
        have taken away the row or the right a repeat would be asked for.
        """
        with FormRun.of(backend, request, meta) as run:
            met = run.met
            if isinstance(met, RepeatAnswer) and met.raw is not None:
                again = met.outcome(action_name, meta.uid)
                return backend.shape_response(request, again)
            return FormActionDispatch._admitted(
                backend, request, action_name, meta, pin, run
            )

    @staticmethod
    def _admitted(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        pin: "SessionPin | None",
        run: FormRun,
    ) -> "HttpResponseBase":
        """Answer the outcome of the action, or the denial that came in place of one.

        The `Meta` login comes before the origin, so an anonymous POST gets one answer.
        """
        guard = guard_rule(meta)
        login = check_login(request, guard)
        if login is not None:
            return backend.shape_response(
                request,
                ActionOutcome(
                    kind=ActionOutcomeKind.DENIED,
                    action_name=action_name,
                    uid=meta.uid,
                    raw=login,
                    origin=posted_origin_path(request),
                ),
            )
        origin_match = form_origin(request)
        if origin_match is None:
            raise refused_origin(request)
        state = DispatchState(
            url_kwargs=dict(origin_match.url_kwargs),
            dep_cache={},
            dep_stack=[],
            uid=meta.uid,
            origin_match=origin_match,
            guard=guard,
            run=run,
        )
        try:
            routed = FormActionDispatch._authorized(
                backend, request, action_name, meta, state, pin
            )
            if isinstance(routed, ActionOutcome):
                return state.answer(backend, request, routed)
        except GuardAnswer as answered:
            routed = answered.response
        finally:
            state.emit_form_access_denied(request, action_name)
        return state.answer_denial(backend, request, action_name, routed)

    @staticmethod
    def _authorized(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "DispatchState",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase | ActionOutcome":
        """Route the action once its owner, the origin page and its guard admit it."""
        denial = FormActionDispatch._refuse_access(request, meta, action_name, state)
        if denial is not None:
            return denial
        bind_dep_cache(request, state.dep_cache)
        return FormActionDispatch._atomic(
            backend, request, action_name, meta, state, pin
        )

    @staticmethod
    def _atomic(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "DispatchState",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase | ActionOutcome":
        """Run the declared class's view check, then route inside the transaction.

        A refusal rolls the block back and answers as an invalid form. A repeat of an
        action that shows its page again is answered by that page alone. One turned away
        reads why, never of the right or the row its first press used up.
        """
        denial = declared_view_permissions(meta, request, state)
        if denial is not None:
            return denial
        if state.run.shows_again:
            state.committed = True
            return RepeatAnswer(None).outcome(action_name, state.uid)
        if meta.wizard_class is not None:
            state.wizard = open_wizard(backend, request, meta.wizard_class, state)
        try:
            routed = FormActionDispatch._transacted(
                backend, request, action_name, meta, state, pin
            )
        except RefusalError as refusal:
            return state.refused(request, action_name, refusal)
        except _USED_UP:
            if state.run.refusal is None:
                raise
        else:
            if state.run.refusal is None:
                return routed
        state.denial = None
        spent = RunRefusalError(state.run.refusal, wizard=state.wizard)
        return state.refused(request, action_name, spent)

    @staticmethod
    def _transacted(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "DispatchState",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase | ActionOutcome":
        """Route the action inside its transaction.

        A rotation the action swallowed still raises here, so the block rolls back. A
        block undone without an exception leaves the answer alone and announces nothing.
        """
        scope = atomic_scope(request, RequestKind.ACTION, meta.atomic)
        failed = partial(state.emit_action_hook_failed, request, action_name)
        with HookedBlock(request_atomic(scope), failed) as block:
            state.run.block = block
            routed = FormActionDispatch._route(
                backend, request, action_name, meta, state
            )
            if pin is not None and pin.rotated:
                raise SessionRotationError
        if block.undone:
            state.drop_effects()
            logger.warning(
                "action %r was rolled back without an exception, so its answer goes "
                "out and nothing announces it",
                action_name,
            )
            return routed
        state.committed = (
            isinstance(routed, ActionOutcome)
            and routed.kind != ActionOutcomeKind.INVALID
        )
        return routed

    @staticmethod
    def _route(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "DispatchState",
    ) -> "HttpResponseBase | ActionOutcome":
        """Run the wizard, handler-only or form branch the action declares."""
        if state.wizard is not None:
            return dispatch_wizard(backend, request, action_name, state.wizard, state)
        branch = action_branch(meta)
        if branch == "handler":
            validated = maybe_validate_only(backend, request, None, action_name, state)
            if validated is not None:
                return validated
            handler = cast("Callable[..., Any]", meta.handler)
            return FormActionDispatch._dispatch_handler_only(
                handler, request, action_name, state
            )
        if branch == "form":
            return FormActionDispatch._dispatch_form_class(
                backend, request, action_name, meta, state
            )

        # The registration path names a server location, so the client never reads it.
        logger.warning(
            "action %r declared in %s has no handler, form_class, or wizard_class",
            action_name,
            meta.file_path,
        )
        return HttpResponseBadRequest(
            f"Action {action_name!r} has no handler, form_class, or wizard_class."
        )

    @staticmethod
    def _refuse_access(
        request: "HttpRequest",
        meta: "ActionMeta",
        action_name: str,
        state: "DispatchState",
    ) -> "HttpResponseBase | None":
        """Return the denial of the origin page or the owner, raising that of a perm."""
        denial = check_tree_access(
            request,
            meta,
            state.origin_match,
            state.dep_cache,
            action_name=action_name,
            sender=state.signal_sender,
        )
        if denial is not None:
            return denial
        check_permissions(request, state.guard)
        return None

    @staticmethod
    def _dispatch_form_class(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "DispatchState",
    ) -> "HttpResponseBase | ActionOutcome":
        """Resolve the form class, then bind and dispatch.

        A class a factory produced answers its `Meta` guard and its view check here,
        inside the transaction.
        """
        declared = meta.form_class
        resolved_form_class, init_kwargs = resolve_form_class(
            declared,
            request,
            state.url_kwargs,
            (state.dep_cache, state.dep_stack),
            action_name=action_name,
        )
        produced = OPEN
        if not isinstance(declared, type):
            produced = produced_rule(resolved_form_class, meta)
            login = check_login(request, produced)
            if login is not None:
                return login
            check_permissions(request, produced)
            denial = enforce_view_permissions(resolved_form_class, request, state)
            if denial is not None:
                return denial
        params = _FormDispatchParams(
            action_name=action_name,
            handler=meta.handler,
            form_class=resolved_form_class,
            init_kwargs=init_kwargs,
            object_permissions=(
                *object_permissions(state.guard),
                *object_permissions(produced),
            ),
        )
        return FormActionDispatch._dispatch_with_form(backend, request, params, state)

    @staticmethod
    def _dispatch_handler_only(
        handler: "Callable[..., Any]",
        request: "HttpRequest",
        action_name: str,
        state: "DispatchState",
    ) -> ActionOutcome:
        reason = state.run.refusal
        if reason is not None:
            raise RunRefusalError(reason)
        resolved = current_resolver().resolve_dependencies(
            handler,
            request=request,
            _cache=state.dep_cache,
            _stack=state.dep_stack,
            **state.url_kwargs,
        )
        spend_grants(request)
        start = time.perf_counter()
        raw = called(handler, resolved, state)
        duration_ms = (time.perf_counter() - start) * 1000
        result = normalize_handler_response(raw, handler)
        state.keep(result, has_form=False)
        state.reports.append(
            partial(
                state.emit_action_dispatched, request, action_name, None, duration_ms
            )
        )
        return ActionOutcome(
            kind=ActionOutcomeKind.RESULT,
            action_name=action_name,
            uid=state.uid,
            raw=result,
        )

    @staticmethod
    def _dispatch_with_form(
        backend: "FormActionBackend",
        request: "HttpRequest",
        params: "_FormDispatchParams",
        state: "DispatchState",
    ) -> "HttpResponseBase | ActionOutcome":
        form = build_form(
            params.form_class,
            params.init_kwargs,
            request,
            state.url_kwargs,
            deps=(state.dep_cache, state.dep_stack),
            bound=True,
            action_name=params.action_name,
        )
        note_renamed_record(request, state.uid, form)
        enforce_registered_permissions(form, request, params.object_permissions, state)
        denial = enforce_object_permissions(form, request, state)
        if denial is not None:
            return denial
        validated = maybe_validate_only(
            backend, request, form, params.action_name, state
        )
        if validated is not None:
            return validated
        reason = state.run.refusal
        if reason is not None:
            forget_errors(form)
            raise RunRefusalError(reason, form)
        if not form.is_valid():
            state.emit_form_validation_failed(request, params.action_name, form)
            return state.invalid(request, params.action_name, form)

        spend_grants(request)
        answered: Callable[..., object]
        if params.handler is None:
            answered = cast("NextBaseForm", form).on_valid
            resolved = current_resolver().resolve_dependencies(
                answered,
                request=request,
                _cache=state.dep_cache,
                _stack=state.dep_stack,
                **state.url_kwargs,
            )
        else:
            answered = params.handler
            resolved = current_resolver().resolve_dependencies(
                answered,
                request=request,
                form=form,
                _cache=state.dep_cache,
                _stack=state.dep_stack,
                **state.url_kwargs,
            )
        start = time.perf_counter()
        raw = refusable(answered, resolved, state, form)
        duration_ms = (time.perf_counter() - start) * 1000
        result = normalize_handler_response(raw, answered)
        state.keep(result, has_form=True)
        state.succeed(request, form, rerenders=result is None)
        state.reports.append(
            partial(
                state.emit_action_dispatched,
                request,
                params.action_name,
                form,
                duration_ms,
            )
        )
        return ActionOutcome(
            kind=ActionOutcomeKind.RESULT,
            action_name=params.action_name,
            uid=state.uid,
            raw=result,
            form=form,
        )

    @staticmethod
    def shape_response(
        backend: "FormActionBackend", request: "HttpRequest", outcome: ActionOutcome
    ) -> "HttpResponseBase":
        """Build the default envelope for one pipeline outcome.

        Invalid and running ones re-render the origin with HTTP 200, advances redirect.
        """
        if outcome.redirect_to is not None:
            return HttpResponseRedirect(outcome.redirect_to)
        if outcome.kind in {ActionOutcomeKind.INVALID, ActionOutcomeKind.RUNNING}:
            if outcome.page_path is None:
                raise BadRequest(NO_ORIGIN_PAGE)
            html = render_origin_page(
                backend,
                request,
                outcome.action_name,
                outcome.form,
                outcome.page_path,
                outcome.url_kwargs,
                uid=outcome.uid,
            )
            response = HttpResponse(html)
            frame_page_response(page, outcome.page_path, request, response)
            response[RESPONSE_FORM] = "invalid"
            if outcome.uid:
                response[RESPONSE_ACTION] = outcome.uid
            return response
        if outcome.form is None and not outcome.replayed:
            return ensure_http_response(outcome.raw, request=request)
        return ensure_http_response(
            outcome.raw,
            request=request,
            action_name=outcome.action_name,
            backend=backend,
            uid=outcome.uid,
        )


@dataclass(slots=True)
class DispatchState:
    """Bundle of mutable dispatch state threaded through helper methods."""

    # The pipeline submodules cannot import the facade without a cycle.
    signal_sender: ClassVar[type] = FormActionDispatch

    url_kwargs: dict[str, object]
    dep_cache: dict[str, Any]
    dep_stack: list[str]
    origin_match: "OriginMatch"
    uid: str | None = None
    guard: "AccessRule" = OPEN
    run: FormRun = field(default_factory=FormRun)
    """The number of the posted form, which the action finishes once it commits."""
    wizard: "FormWizard | None" = None
    """The one wizard of a wizard action, opened ahead of its transaction."""
    denial: "tuple[DenialLayer, DenialReason] | None" = None
    committed: bool = False
    """Whether the action ran to its end and kept its work, so no redirect denies it.

    A guard step stopping it midway leaves this unset, its rows kept if `atomic=False`.
    """
    prelude: list[Effect] = field(default_factory=list)
    """Effects the response waits on, the end of a wizard run and an in-place flash."""
    reports: "list[Callable[[int], None]]" = field(default_factory=list)
    """Signals that carry the status of the answer."""
    flash: Effect | None = None
    """The success flash of an answer that shows no page, sent unless it is an error."""

    def answer(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        outcome: ActionOutcome,
    ) -> "HttpResponseBase":
        """Shape the committed outcome, its effects run once every transaction commits.

        An action whose flash or render raises still ran, so its reports are sent first.
        """
        if outcome.kind == ActionOutcomeKind.INVALID:
            answered = self.answer_invalid(request, outcome.form)
            if answered is not None:
                name, kind = outcome.action_name, ActionOutcomeKind.RESULT
                return self._sent(backend, request, name, answered, kind)
        waiting = open_transactions() if self.prelude or self.reports else ()
        try:
            after_commit(self.prelude, waiting)
            response = self._shaped(backend, request, outcome)
            if self.flash is not None and response.status_code < HTTP_ERROR_FLOOR:
                after_commit([self.flash], waiting)
        except Exception as error:
            self._report(kind_of(error).status or _SERVER_ERROR, waiting)
            raise
        self._report(response.status_code, waiting)
        return response

    def _shaped(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        outcome: ActionOutcome,
    ) -> "HttpResponseBase":
        """Shape the outcome, or the answer of a guard step the render asks again."""
        try:
            return backend.shape_response(request, outcome)
        except GuardAnswer as answer:
            name = outcome.action_name
            return self.answer_denial(backend, request, name, answer.response)

    def _report(self, status: int, waiting: "Sequence[str]") -> None:
        """Run the reports of an answer of `status` once `waiting` commits."""
        after_commit([partial(report, status) for report in self.reports], waiting)

    def answer_denial(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        response: "HttpResponseBase",
    ) -> "HttpResponseBase":
        """Send the response that came in place of an outcome.

        A guard step that redirects after the commit answers the action it follows.
        """
        kind = ActionOutcomeKind.RESULT if self.committed else ActionOutcomeKind.DENIED
        return self._sent(backend, request, action_name, response, kind)

    def _sent(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        response: "HttpResponseBase",
        kind: ActionOutcomeKind,
    ) -> "HttpResponseBase":
        """Shape a redirect as an outcome of `kind`, another response passing as is."""
        if not redirects(response):
            return response
        outcome = ActionOutcome(
            kind=kind,
            action_name=action_name,
            uid=self.uid,
            raw=response,
            url_kwargs=self.url_kwargs,
            page_path=self.page_path,
            origin=self.origin,
        )
        return backend.shape_response(request, outcome)

    def keep(self, raw: "HttpResponseBase | str | None", *, has_form: bool) -> None:
        """Owe the end of the run to the commit, with the answer `raw` for a repeat.

        The effects run ahead of the render, so one that raises leaves the run finished.
        """
        self.prelude += self.run.end(raw, has_form=has_form)

    def drop_effects(self) -> None:
        """Forget what the action owed to its commit, once its block came undone."""
        self.prelude.clear()
        self.reports.clear()
        self.flash = None

    def succeed(
        self,
        request: "HttpRequest",
        source: object,
        *,
        rerenders: bool,
        merged: dict[str, Any] | None = None,
    ) -> None:
        """Flash the success message of `source` once the action commits.

        It reads a copy of the data `source` cleaned, or what a wizard `merged`. An
        in-place re-render shows it, so it goes ahead of the response there.
        """
        if not hasattr(source, "get_success_message"):
            return
        worded = cast("SuccessMessageSource", source)
        cleaned = copy(worded.cleaned_data) if merged is None else merged
        flash: Effect = partial(send_success_message, request, worded, cleaned)
        if rerenders and self.page_path is not None:
            self.prelude.append(flash)
        else:
            self.flash = flash

    def deny(self, layer: "DenialLayer", reason: "DenialReason") -> None:
        """Record the denial of a hook or a handler, announced once its block closes."""
        self.denial = (layer, reason)

    def emit_form_access_denied(self, request: "HttpRequest", action_name: str) -> None:
        """Send `form_access_denied` for the recorded denial, outside any transaction.

        A check inside the transaction is announced only after its refusal rolled back.
        """
        if self.denial is None:
            return
        layer, reason = self.denial
        emit_form_access_denied(
            request,
            action_name,
            self.uid,
            layer=layer,
            reason=reason,
            sender=self.signal_sender,
        )

    @property
    def page_path(self) -> "Path | None":
        """Return the origin page source path, `None` for a route with no page."""
        return self.origin_match.page_path

    @property
    def origin(self) -> str:
        """Return the validated origin URL path."""
        return self.origin_match.origin

    def invalid(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "BaseForm | BaseFormSet[BaseForm]",
        wizard: "FormWizard | None" = None,
    ) -> ActionOutcome:
        """Return the outcome that re-renders the origin with the bound `form`.

        A failed form or a rolled back handler wrote into the rows the cache and the
        guard results hold, so an `on_invalid` hook and the render load them again.
        """
        forget_edited(request, form)
        cache = self.dep_cache
        for key in [k for k, held in cache.items() if isinstance(held, _ROWS)]:
            del cache[key]
        return ActionOutcome(
            kind=ActionOutcomeKind.INVALID,
            action_name=action_name,
            uid=self.uid,
            form=cast("django_forms.Form", form),
            url_kwargs=self.url_kwargs,
            wizard=wizard,
            page_path=self.page_path,
            origin=self.origin,
        )

    def advance(
        self, action_name: str, wizard: "FormWizard | None", url: str | None
    ) -> ActionOutcome:
        """Return the outcome that sends the visitor to a step of `wizard` at `url`."""
        return ActionOutcome(
            kind=ActionOutcomeKind.WIZARD_ADVANCE,
            action_name=action_name,
            uid=self.uid,
            redirect_to=url,
            wizard=wizard,
            page_path=self.page_path,
        )

    def refused(
        self, request: "HttpRequest", action_name: str, refusal: RefusalError
    ) -> ActionOutcome:
        """Answer a refusal once the block rolled back, the effects it owed dropped.

        Its error lands on the form, or goes with the visitor to the step to start from
        or back to the page of an action without a form.
        """
        self.drop_effects()
        form, wizard = refusal.form, refusal.wizard
        if form is not None:
            lay_error(form, refusal.error)
        step = None
        if wizard is not None:
            step = wizard.current_step()
            wizard.forget_held_step()
        announce(
            action_refused,
            self.signal_sender,
            action_name=action_name,
            uid=self.uid,
            request=request,
            form=form,
            url_kwargs=dict(self.url_kwargs),
            error=refusal.error,
            step=step,
        )
        running = isinstance(refusal, RunRefusalError) and refusal.running
        if form is not None:
            outcome = self.invalid(request, action_name, form, wizard)
            if running:
                return replace(outcome, kind=ActionOutcomeKind.RUNNING)
            return outcome
        for text in refusal.error.messages:
            messages.warning(request, text, fail_silently=True)
        if running:
            return self._under_way(action_name, wizard, refusal.redirect_to)
        if refusal.redirect_to is not None:
            return self.advance(action_name, wizard, refusal.redirect_to)
        return ActionOutcome(
            kind=ActionOutcomeKind.DENIED,
            action_name=action_name,
            uid=self.uid,
            raw=HttpResponseRedirect(self.origin),
            origin=self.origin,
        )

    def _under_way(
        self, action_name: str, wizard: "FormWizard | None", url: str | None
    ) -> ActionOutcome:
        """Return the outcome of a repeat with no form to show, its first press running.

        The page shows the number of the POST again, a route without a page only links
        back to it, and a wizard step that cannot show leads to the one at `url`.
        """
        if url is None and self.page_path is None:
            url = self.origin
        return ActionOutcome(
            kind=ActionOutcomeKind.RUNNING,
            action_name=action_name,
            uid=self.uid,
            url_kwargs=self.url_kwargs,
            redirect_to=url,
            wizard=wizard,
            page_path=self.page_path,
            origin=self.origin,
        )

    def answer_invalid(
        self, request: "HttpRequest", form: "django_forms.Form | None"
    ) -> "HttpResponseBase | None":
        """Return what the `on_invalid` hook of `form` answers, `None` for the shaper.

        A form without the override costs no resolver call.
        """
        if not getattr(form, "_has_on_invalid", False):
            return None
        hook = cast("NextBaseForm", form).on_invalid
        resolved = current_resolver().resolve_dependencies(
            hook,
            request=request,
            _cache=self.dep_cache,
            _stack=self.dep_stack,
            **self.url_kwargs,
        )
        result = normalize_handler_response(hook(**resolved), hook)
        return None if result is None else ensure_http_response(result)

    def emit_action_dispatched(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "django_forms.Form | None",
        duration_ms: float,
        status: int,
    ) -> None:
        """Send `action_dispatched` to every receiver of this sender."""
        announce(
            action_dispatched,
            self.signal_sender,
            action_name=action_name,
            uid=self.uid,
            request=request,
            form=form,
            url_kwargs=dict(self.url_kwargs),
            duration_ms=duration_ms,
            response_status=status,
            dep_cache=dict(self.dep_cache),
        )

    def emit_action_hook_failed(
        self,
        request: "HttpRequest",
        action_name: str,
        hook: "Hook",
        using: str | None,
        error: Exception,
    ) -> None:
        """Send `action_hook_failed` for a commit or a rollback hook that raised."""
        announce(
            action_hook_failed,
            self.signal_sender,
            action_name=action_name,
            uid=self.uid,
            request=request,
            url_kwargs=dict(self.url_kwargs),
            event="rollback" if using is None else "commit",
            using=using,
            hook=hook,
            error=error,
        )

    def emit_form_validation_failed(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "BaseForm | BaseFormSet[BaseForm]",
    ) -> None:
        """Send `form_validation_failed`, its errors counted only for a receiver."""
        sender = self.signal_sender
        if form_validation_failed.has_listeners(sender):
            announce(
                form_validation_failed,
                sender,
                action_name=action_name,
                uid=self.uid,
                request=request,
                error_count=error_message_count(form),
                field_names=error_field_names(form),
            )

    def emit_wizard_step_submitted(
        self,
        request: "HttpRequest",
        wizard_class: "type[FormWizard]",
        step_name: str,
        cleaned: dict[str, Any],
    ) -> None:
        """Send `wizard_step_submitted` to every receiver of the wizard."""
        announce(
            wizard_step_submitted,
            wizard_class,
            step=step_name,
            cleaned_data=cleaned,
            uid=self.uid,
            request=request,
        )

    def emit_wizard_completed(
        self,
        request: "HttpRequest",
        wizard_class: "type[FormWizard]",
        merged: dict[str, Any],
    ) -> None:
        """Send `wizard_completed` to every receiver of the wizard."""
        announce(
            wizard_completed,
            wizard_class,
            cleaned_data=merged,
            uid=self.uid,
            request=request,
        )


@dataclass(slots=True)
class _FormDispatchParams:
    """Bundle of form-specific params threaded into `_dispatch_with_form`."""

    action_name: str
    handler: "Callable[..., Any] | None"
    form_class: "type[django_forms.Form]"
    init_kwargs: dict[str, Any] = field(default_factory=dict)
    object_permissions: tuple[str, ...] = ()


__all__ = ["FormActionDispatch"]
