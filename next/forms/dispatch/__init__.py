"""POST dispatch pipeline for form actions."""

import logging
import time
from copy import copy
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, ClassVar, Final, cast

from django.core.exceptions import BadRequest
from django.db.models import Model, QuerySet
from django.http import (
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
from next.forms.formsets import error_field_names, error_message_count
from next.forms.idempotency import run_once
from next.forms.origin import form_origin
from next.forms.rendering import forget_edited, render_origin_page
from next.forms.signals import (
    action_dispatched,
    form_validation_failed,
    wizard_completed,
    wizard_step_submitted,
)
from next.forms.transport import (
    TRANSPORT_HEADER,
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
from next.transactions import atomic_scope, request_atomic
from next.utils import redirects
from next.wire import RESPONSE_ACTION, RESPONSE_FORM

from .effects import Effect, after_commit, announce, open_transactions, run_effects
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
    ensure_http_response,
    lay_error,
    normalize_handler_response,
    refusable,
    refused_origin,
    send_success_message,
)
from .wizard import dispatch_wizard, maybe_validate_only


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

    from .permissions import DenialReason, HookLayer
    from .responses import SuccessMessageSource


logger = logging.getLogger(__name__)

_SERVER_ERROR: Final = 500
_ROWS: Final = (Model, QuerySet)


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

        A refused request opens no transaction, so a denial receiver's writes survive.
        A keyed submission runs once, and each resend of its key replays that answer.
        """
        refuse_mistyped()
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        run = partial(FormActionDispatch._stamped, backend, request, action_name, meta)
        return run_once(request, meta.uid, run)

    @staticmethod
    def _stamped(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
    ) -> "HttpResponseBase":
        """Run the action, a login or logout inside it clearing the client router."""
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

        A rotation stops it before the store writes and rolls its transaction back.
        """
        pin = pin_session(request)
        try:
            response = FormActionDispatch._unbound(
                backend, request, action_name, meta, pin
            )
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
        """Admit the action, a 400 for an origin that lacks a URL kwarg it needs."""
        try:
            return FormActionDispatch._admitted(
                backend, request, action_name, meta, pin
            )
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
    def _admitted(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        pin: "SessionPin | None",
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

        A refusal rolls the block back and answers as an invalid form.
        """
        denial = declared_view_permissions(meta, request, state)
        if denial is not None:
            return denial
        try:
            routed = FormActionDispatch._transacted(
                backend, request, action_name, meta, state, pin
            )
        except RefusalError as refusal:
            run_effects(state.aborts)
            return state.refused(request, action_name, refusal)
        except BaseException:
            run_effects(state.aborts)
            raise
        state.committed = (
            isinstance(routed, ActionOutcome)
            and routed.kind != ActionOutcomeKind.INVALID
        )
        return routed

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

        A rotation the action swallowed still raises here, so the block rolls back.
        """
        scope = atomic_scope(request, RequestKind.ACTION, meta.atomic)
        with request_atomic(scope):
            routed = FormActionDispatch._route(
                backend, request, action_name, meta, state
            )
            if pin is not None and pin.rotated:
                raise SessionRotationError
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
        branch = action_branch(meta)
        if branch == "wizard":
            wizard_class = cast("type[FormWizard]", meta.wizard_class)
            return dispatch_wizard(backend, request, action_name, wizard_class, state)
        if branch == "handler":
            handler = cast("Callable[..., Any]", meta.handler)
            return FormActionDispatch._dispatch_handler_only(
                backend, handler, request, action_name, state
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
        backend: "FormActionBackend",
        handler: "Callable[..., Any]",
        request: "HttpRequest",
        action_name: str,
        state: "DispatchState",
    ) -> ActionOutcome:
        del backend
        resolved = current_resolver().resolve_dependencies(
            handler,
            request=request,
            _cache=state.dep_cache,
            _stack=state.dep_stack,
            **state.url_kwargs,
        )
        spend_grants(request)
        start = time.perf_counter()
        raw = handler(**resolved)
        duration_ms = (time.perf_counter() - start) * 1000
        result = normalize_handler_response(raw, handler)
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
        enforce_registered_permissions(form, request, params.object_permissions, state)
        denial = enforce_object_permissions(form, request, state)
        if denial is not None:
            return denial
        validated = maybe_validate_only(
            backend, request, form, params.action_name, state
        )
        if validated is not None:
            return validated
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
        raw = refusable(answered, resolved, form)
        duration_ms = (time.perf_counter() - start) * 1000
        result = normalize_handler_response(raw, answered)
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

        Invalid ones re-render the origin with HTTP 200, wizard advances redirect.
        """
        if outcome.kind == ActionOutcomeKind.INVALID:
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
        if outcome.kind == ActionOutcomeKind.WIZARD_ADVANCE:
            return HttpResponseRedirect(cast("str", outcome.redirect_to))
        if outcome.form is None:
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
    denial: "tuple[HookLayer, DenialReason] | None" = None
    committed: bool = False
    """Whether the action ran to its end and kept its work, so no redirect denies it.

    A guard step stopping it midway leaves this unset, its rows kept if `atomic=False`.
    """
    prelude: list[Effect] = field(default_factory=list)
    """Effects the response waits on, the end of a wizard run and an in-place flash."""
    reports: "list[Callable[[int], None]]" = field(default_factory=list)
    """Effects that read the status of the answer, the signals and a success flash."""
    aborts: list[Effect] = field(default_factory=list)
    """Effects owed when the action block exits by an exception, a refusal included."""

    def answer(
        self,
        backend: "FormActionBackend",
        request: "HttpRequest",
        outcome: ActionOutcome,
    ) -> "HttpResponseBase":
        """Shape the committed outcome, its effects run once every transaction commits.

        An action whose answer fails to render still ran, so its reports are sent first.
        """
        if outcome.kind == ActionOutcomeKind.INVALID:
            answered = self.answer_invalid(request, outcome.form)
            if answered is not None:
                name, kind = outcome.action_name, ActionOutcomeKind.RESULT
                return self._sent(backend, request, name, answered, kind)
        waiting = open_transactions() if self.prelude or self.reports else ()
        after_commit(self.prelude, waiting)
        try:
            response = self._shaped(backend, request, outcome)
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
            return

        def flash_success(status: int) -> None:
            if status < HTTP_ERROR_FLOOR:
                flash()

        self.reports.append(flash_success)

    def refuse(self, layer: "HookLayer", reason: "DenialReason") -> None:
        """Record the denial of a permission hook, announced once its block closes."""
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

    def refused(
        self, request: "HttpRequest", action_name: str, refusal: RefusalError
    ) -> ActionOutcome:
        """Lay a refusal on its form once the block rolled back, its effects dropped."""
        self.prelude.clear()
        self.reports.clear()
        form, wizard = refusal.form, refusal.wizard
        lay_error(form, refusal.error)
        if wizard is not None:
            wizard.forget_held_step()
        self.emit_form_validation_failed(request, action_name, form)
        return self.invalid(request, action_name, form, wizard)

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

    def emit_form_validation_failed(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "BaseForm | BaseFormSet[BaseForm]",
    ) -> None:
        """Send `form_validation_failed` when a receiver listens for this sender."""
        sender = self.signal_sender
        if form_validation_failed.has_listeners(sender):
            form_validation_failed.send(
                sender=sender,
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
