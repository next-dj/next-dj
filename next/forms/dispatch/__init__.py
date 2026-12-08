"""POST dispatch pipeline for form actions."""

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, cast

from django.core.exceptions import BadRequest
from django.db.models import Model
from django.http import (
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)

from next.deps import UnboundObjectError, bind_dep_cache
from next.deps.resolver import current_resolver
from next.forms.errors import SessionRotationError
from next.forms.formsets import error_field_names, error_message_count
from next.forms.origin import resolve_origin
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
from next.pages import page
from next.pages.grants import forget_result, spend_grants
from next.pages.graph import GuardAnswer
from next.pages.responses import frame_page_response
from next.permissions.markers import OPEN
from next.ports import marked_zones, stamp_router
from next.requests import RequestKind
from next.transactions import atomic_scope, request_atomic
from next.wire import RESPONSE_ACTION, RESPONSE_FORM

from .build import _construct_form, _form_for_class, _resolve_form_class
from .permissions import (
    _branch,
    _check_access,
    _check_tree_access,
    _declared_view_permissions,
    _emit_form_access_denied,
    _enforce_object_permissions,
    _enforce_registered_permissions,
    _enforce_view_permissions,
    _object_permissions,
    guard_rule,
)
from .responses import (
    _HTTP_ERROR_FLOOR,
    MISSING_ORIGIN,
    NO_ORIGIN_PAGE,
    ActionOutcome,
    ActionOutcomeKind,
    _flash_success_before_rerender,
    _normalize_handler_response,
    _send_success_message,
    ensure_http_response,
)
from .wizard import _dispatch_wizard, _maybe_validate_only


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from django import forms as django_forms
    from django.forms import BaseForm, BaseFormSet
    from django.http import HttpRequest, HttpResponseBase

    from next.forms.backends import ActionMeta, FormActionBackend
    from next.forms.base import BaseForm as NextBaseForm
    from next.forms.origin import OriginMatch
    from next.forms.transport import SessionPin
    from next.forms.wizard import FormWizard
    from next.permissions.markers import AccessRule

    from .permissions import DenialReason, HookLayer


logger = logging.getLogger(__name__)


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
        A login or logout inside the action clears the client router.
        """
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
        transport = meta.get("transport", "http")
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
        """Admit the action, a 400 for an origin that lacks a URL kwarg it needs.

        A guard step a render after the handler asks again may answer its response.
        """
        try:
            return FormActionDispatch._admitted(
                backend, request, action_name, meta, pin
            )
        except GuardAnswer as answered:
            return answered.response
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
        """Route the action once its owner, the origin page and its guard admit it."""
        origin_match = resolve_origin(request)
        if origin_match is None:
            raise BadRequest(MISSING_ORIGIN)
        dep_cache: dict[str, Any] = {}
        guard = guard_rule(meta)
        refusal = FormActionDispatch._refuse_access(
            request, meta, origin_match, action_name, dep_cache, guard=guard
        )
        if refusal is not None:
            return refusal
        state = _DispatchState(
            url_kwargs=dict(origin_match.url_kwargs),
            dep_cache=dep_cache,
            dep_stack=[],
            uid=meta.get("uid"),
            origin_match=origin_match,
            guard=guard,
        )
        bind_dep_cache(request, state.dep_cache)
        try:
            return FormActionDispatch._atomic(
                backend, request, action_name, meta, state, pin
            )
        finally:
            state.emit_form_access_denied(request, action_name)

    @staticmethod
    def _atomic(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "_DispatchState",
        pin: "SessionPin | None",
    ) -> "HttpResponseBase":
        """Run the declared class's view check, then route inside the transaction.

        A rotation the action swallowed still raises here, so the block rolls back.
        """
        denial = _declared_view_permissions(meta, request, state)
        if denial is not None:
            return denial
        scope = atomic_scope(request, RequestKind.ACTION, meta.get("atomic"))
        with request_atomic(scope):
            response = FormActionDispatch._route(
                backend, request, action_name, meta, state
            )
            if pin is not None and pin.rotated:
                raise SessionRotationError
        return response

    @staticmethod
    def _route(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "_DispatchState",
    ) -> "HttpResponseBase":
        """Run the wizard, handler-only or form branch the action declares."""
        branch = _branch(meta)
        if branch == "wizard":
            wizard_class = cast("type[FormWizard]", meta.get("wizard_class"))
            return _dispatch_wizard(backend, request, action_name, wizard_class, state)
        if branch == "handler":
            handler = cast("Callable[..., Any]", meta.get("handler"))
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
            meta["file_path"],
        )
        return HttpResponseBadRequest(
            f"Action {action_name!r} has no handler, form_class, or wizard_class."
        )

    @staticmethod
    def _refuse_access(
        request: "HttpRequest",
        meta: "ActionMeta",
        origin_match: "OriginMatch",
        action_name: str,
        dep_cache: dict[str, Any],
        *,
        guard: "AccessRule",
    ) -> "HttpResponseBase | None":
        """Return the denial of the owner, of the origin page or of the `Meta` guard.

        The page admissions answer first, their guard steps run before any handler.
        """
        denial: HttpResponseBase | None = _check_tree_access(
            request,
            meta,
            origin_match,
            dep_cache,
            action_name=action_name,
            sender=_DispatchState.signal_sender,
        )
        if denial is not None:
            return denial
        return _check_access(request, guard)

    @staticmethod
    def _dispatch_form_class(
        backend: "FormActionBackend",
        request: "HttpRequest",
        action_name: str,
        meta: "ActionMeta",
        state: "_DispatchState",
    ) -> "HttpResponseBase":
        """Resolve the form class, then bind and dispatch.

        A class a factory produced answers its view check here, inside the transaction.
        """
        declared = meta.get("form_class")
        resolved_form_class, init_kwargs = _resolve_form_class(
            declared,
            request,
            state.url_kwargs,
            (state.dep_cache, state.dep_stack),
            action_name=action_name,
        )
        if not isinstance(declared, type):
            denial = _enforce_view_permissions(resolved_form_class, request, state)
            if denial is not None:
                return denial
        params = _FormDispatchParams(
            action_name=action_name,
            handler=meta.get("handler"),
            form_class=resolved_form_class,
            init_kwargs=init_kwargs,
            object_permissions=_object_permissions(state.guard),
        )
        return FormActionDispatch._dispatch_with_form(backend, request, params, state)

    @staticmethod
    def _dispatch_handler_only(
        backend: "FormActionBackend",
        handler: "Callable[..., Any]",
        request: "HttpRequest",
        action_name: str,
        state: "_DispatchState",
    ) -> "HttpResponseBase":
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
        response = backend.shape_response(
            request,
            ActionOutcome(
                kind=ActionOutcomeKind.RESULT,
                action_name=action_name,
                uid=state.uid,
                raw=_normalize_handler_response(raw, handler),
            ),
        )
        state.emit_action_dispatched(request, action_name, None, duration_ms, response)
        return response

    @staticmethod
    def _dispatch_with_form(
        backend: "FormActionBackend",
        request: "HttpRequest",
        params: "_FormDispatchParams",
        state: "_DispatchState",
    ) -> "HttpResponseBase":
        if params.init_kwargs:
            form = _construct_form(
                params.form_class, params.init_kwargs, request=request
            )
        else:
            form = _form_for_class(
                params.form_class,
                request,
                state.url_kwargs,
                deps=(state.dep_cache, state.dep_stack),
                bound=True,
                action_name=params.action_name,
            )
        _enforce_registered_permissions(form, request, params.object_permissions, state)
        denial = _enforce_object_permissions(form, request, state)
        if denial is not None:
            return denial
        validated = _maybe_validate_only(
            backend, request, form, params.action_name, state
        )
        if validated is not None:
            return validated
        if not form.is_valid():
            state.emit_form_validation_failed(request, params.action_name, form)
            state.forget_row(request, getattr(form, "instance", None))
            return backend.shape_response(
                request,
                ActionOutcome(
                    kind=ActionOutcomeKind.INVALID,
                    action_name=params.action_name,
                    uid=state.uid,
                    form=form,
                    url_kwargs=state.url_kwargs,
                    page_path=state.page_path,
                    origin=state.origin,
                ),
            )

        spend_grants(request)
        if params.handler is None:
            next_form = cast("NextBaseForm", form)
            resolved = current_resolver().resolve_dependencies(
                next_form.on_valid,
                request=request,
                _cache=state.dep_cache,
                _stack=state.dep_stack,
                **state.url_kwargs,
            )
            start = time.perf_counter()
            raw = next_form.on_valid(**resolved)
            answered: Callable[..., object] = next_form.on_valid
        else:
            resolved = current_resolver().resolve_dependencies(
                params.handler,
                request=request,
                form=form,
                _cache=state.dep_cache,
                _stack=state.dep_stack,
                **state.url_kwargs,
            )
            start = time.perf_counter()
            raw = params.handler(**resolved)
            answered = params.handler

        duration_ms = (time.perf_counter() - start) * 1000
        result = _normalize_handler_response(raw, answered)
        flashed = _flash_success_before_rerender(
            request, form, form.cleaned_data, result, state.page_path
        )
        response = backend.shape_response(
            request,
            ActionOutcome(
                kind=ActionOutcomeKind.RESULT,
                action_name=params.action_name,
                uid=state.uid,
                raw=result,
                form=form,
            ),
        )
        if not flashed and response.status_code < _HTTP_ERROR_FLOOR:
            _send_success_message(request, form, form.cleaned_data)
        state.emit_action_dispatched(
            request, params.action_name, form, duration_ms, response
        )
        return response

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
            html = backend.render_invalid_page(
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
class _DispatchState:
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
        _emit_form_access_denied(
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

    def forget_row(self, request: "HttpRequest", row: object) -> None:
        """Drop every cache entry holding `row`, so the re-render loads it afresh.

        A failed `ModelForm` still writes posted values into the row the contexts read.
        """
        if not isinstance(row, Model):
            return
        forget_result(request, row)
        stale = [key for key, value in self.dep_cache.items() if value is row]
        for key in stale:
            del self.dep_cache[key]

    def emit_action_dispatched(
        self,
        request: "HttpRequest",
        action_name: str,
        form: "django_forms.Form | None",
        duration_ms: float,
        response: "HttpResponseBase",
    ) -> None:
        """Send `action_dispatched` when a receiver listens for this sender."""
        sender = self.signal_sender
        if action_dispatched.has_listeners(sender):
            action_dispatched.send(
                sender=sender,
                action_name=action_name,
                uid=self.uid,
                request=request,
                form=form,
                url_kwargs=dict(self.url_kwargs),
                duration_ms=duration_ms,
                response_status=response.status_code,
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
        """Send `wizard_step_submitted` when a receiver listens for this sender."""
        if wizard_step_submitted.has_listeners(wizard_class):
            wizard_step_submitted.send(
                sender=wizard_class,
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
        """Send `wizard_completed` when a receiver listens for this sender."""
        if wizard_completed.has_listeners(wizard_class):
            wizard_completed.send(
                sender=wizard_class, cleaned_data=merged, uid=self.uid, request=request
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
