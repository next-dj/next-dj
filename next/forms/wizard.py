"""Declarative multi-step form wizard over a pluggable draft-storage backend."""

import copy
import hashlib
import types
from typing import TYPE_CHECKING, Any, ClassVar, Final, override

from django.core.exceptions import ImproperlyConfigured
from django.db.models import Model
from django.http import HttpRequest
from django.utils.datastructures import MultiValueDict
from django.utils.encoding import escape_uri_path

from next.backends import SingleBackendManager
from next.caches import FRAMEWORK
from next.pages.responses import mark_fresh_render, mark_personal_render
from next.requests import next_of

from .backends import ActionRegistration
from .base import (
    ActionAnswer,
    PermissionOutcome,
    declared,
    format_success_message,
    meta_value,
    refuse_async_hooks,
    registration_gate,
    stamp_hook_flag,
    to_snake_case,
    when_owned,
)
from .drafts import FormWizardBackend, StepData, WizardDraft
from .guards import meta_policy
from .manager import form_action_manager
from .passes import completed, pass_of
from .registration import registration_diagnostics
from .signals import wizard_backend_loaded
from .uid import scope_key_for


if TYPE_CHECKING:
    from collections.abc import Container

    from django.forms import Form as DjangoForm

    type Steps = list[tuple[str, type[DjangoForm]]]


WIZARD_BACKEND_KEY: Final[str] = "FORM_WIZARD_BACKEND"

_SAVE_ATTEMPTS: Final = 3
"""How often a step save reloads the draft another request moved before it gives up."""


def _request_drafts(request: "HttpRequest") -> dict[str, object]:
    """Return the request-scoped `{storage_id: draft}` memo, creating it."""
    namespace = next_of(request)
    memo = namespace.wizard_loads
    if memo is None:
        memo = namespace.wizard_loads = {}
    return memo


# The settings key carries its own default path, so no fallback here.
wizard_backend_manager = SingleBackendManager(
    WIZARD_BACKEND_KEY, base=FormWizardBackend, signal=wizard_backend_loaded
)


def _replace_step_segment(path: str, current: str, target: str) -> str:
    """Return `path` with the segment naming `current` swapped for `target`."""
    if not path:
        return path
    parts = path.split("/")
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] == current:
            parts[index] = target
            return "/".join(parts)
    for index in range(len(parts) - 1, -1, -1):
        if parts[index]:
            parts[index] = target
            return "/".join(parts)
    return path


def _of_steps(listed: "Steps", names: "Container[str]") -> "Steps":
    """Return the pairs of `listed` whose step is among `names`."""
    return [pair for pair in listed if pair[0] in names]


def _storage_scope_hash(scope_key: str) -> str:
    """Return a short stable hash of the registration scope key."""
    return hashlib.sha256(scope_key.encode()).hexdigest()[:16]


WIZARD_HOOKS: Final = (
    "check_permissions",
    "get_steps",
    "get_form_kwargs",
    "done",
    "get_success_message",
)
"""Hooks a wizard declares, each refused at class creation when async."""


def _refuse_repeatable(cls: "type[FormWizard]") -> None:
    """Refuse `Meta.repeatable`, as a pass completes once whatever its page declares."""
    if meta_value(cls, "repeatable"):
        msg = (
            f"{cls.__name__} sets Meta.repeatable, which a FormWizard does not take. "
            "One pass runs done once, and a new pass starts from the first step."
        )
        raise TypeError(msg)


def _auto_register_wizard_class(cls: "type[FormWizard]") -> None:
    """Register a FormWizard subclass with form_action_manager once a file owns it."""
    when_owned(cls, _register_wizard_class)


def _register_wizard_class(cls: "type[FormWizard]", file_path: str) -> None:
    """Register a wizard class as the action of the file that owns it."""
    gate = registration_gate(cls, file_path)
    if gate is None:
        return
    scope, name, file_path = gate
    if not list(getattr(getattr(cls, "Meta", None), "steps", []) or []):
        registration_diagnostics.wizard_without_steps.append(cls.__qualname__)
    cls._storage_scope_key = scope_key_for(file_path, scope)
    guard, public = meta_policy(cls)
    runs = declared(cls)
    form_action_manager.register_action(
        ActionRegistration(
            name=name,
            file_path=file_path,
            scope=scope,
            wizard_class=cls,
            guard=guard,
            public=public,
            requires_runtime=runs.requires_runtime,
            transport=runs.transport,
            atomic=runs.atomic,
        )
    )


class FormWizard:
    """Routes a sequence of forms across requests and finalises on the last step."""

    _storage_scope_key: ClassVar[str]
    _has_check_permissions: ClassVar[bool] = False

    class Meta:
        """Default wizard options, overridden on subclasses."""

        steps: ClassVar[list[tuple[str, "type[DjangoForm]"]]] = []
        url_param: str = "step"
        shared_fields: ClassVar[tuple[str, ...]] = ()

    @override
    def __init_subclass__(cls, **kwargs: object) -> None:
        """Register the wizard subclass automatically and stamp the hook flag."""
        super().__init_subclass__(**kwargs)
        refuse_async_hooks(cls, WIZARD_HOOKS)
        _refuse_repeatable(cls)
        cls._has_check_permissions = stamp_hook_flag(
            FormWizard.check_permissions, cls.check_permissions
        )
        _auto_register_wizard_class(cls)

    @classmethod
    def check_permissions(cls) -> PermissionOutcome:
        """View-level gate per step POST, DI-resolved. None or True allows."""
        return None

    def __init__(
        self,
        request: "HttpRequest",
        url_kwargs: dict[str, object] | None = None,
        base_path: str | None = None,
    ) -> None:
        """Bind the wizard to a request, its URL kwargs, and a page path."""
        self.request = request
        self.url_kwargs = dict(url_kwargs or {})
        if base_path is not None:
            self.base_path = base_path
        else:
            self.base_path = escape_uri_path(request.path)
        self.wizard_id = to_snake_case(type(self).__name__)
        # Read the own namespace so a subclass never borrows its ancestor's bucket.
        scope_key = (
            type(self).__dict__.get("_storage_scope_key") or type(self).__module__
        )
        # Each URL a wizard serves, its step aside, keeps a draft of its own.
        bound = sorted(
            (name, str(value))
            for name, value in self.url_kwargs.items()
            if name != self.url_param
        )
        if bound:
            scope_key = f"{scope_key}|{bound!r}"
        self.storage_id = f"{_storage_scope_hash(scope_key)}:{self.wizard_id}"
        self._backend = wizard_backend_manager.get()
        self._draft: WizardDraft | None = None
        self._bound: dict[str, DjangoForm | None] = {}
        self._steps_cache: Steps | None = None
        self._found: Steps | None = None
        self._asking: str | None = None
        self._held: tuple[str, DjangoForm] | None = None
        self._pass_id: str | None = None

    @property
    def pass_id(self) -> str:
        """Return the id of this pass, the same again when a refused `done` is resent.

        `done` runs once under it, so it keys an outside call that must happen once.
        """
        return self._pass_id or pass_of(self)

    def hold_pass(self, pass_id: str) -> None:
        """Take `pass_id` as the pass this request completes, whatever storage holds."""
        self._pass_id = pass_id

    @classmethod
    def _meta(cls) -> object:
        return getattr(cls, "Meta", None)

    @classmethod
    def static_steps(cls) -> "list[tuple[str, type[DjangoForm]]]":
        """Return the steps declared on `Meta.steps`, ignoring `get_steps` overrides."""
        return list(getattr(cls._meta(), "steps", []) or [])

    @property
    def url_param(self) -> str:
        """Return the URL kwarg name that carries the current step."""
        return getattr(self._meta(), "url_param", "step")

    def get_steps(self) -> "list[tuple[str, type[DjangoForm]]]":
        """Return the step list. Override for conditional steps."""
        return self.static_steps()

    def get_form_kwargs(self, step: str) -> dict[str, Any]:
        """Return extra kwargs for the `step` form. Override for cross-step inputs."""
        return {}

    @property
    def draft(self) -> WizardDraft:
        """Return the stored draft of this pass, loaded once per request.

        The memo on the request lets sibling wizard instances share one backend load. A
        page that reads stored answers belongs to one visitor and to this moment.
        """
        if self._draft is None:
            memo = _request_drafts(self.request)
            held = memo.get(self.storage_id)
            if not isinstance(held, WizardDraft):
                held = self._backend.load(self.request, self.storage_id)
                if held is None:
                    held = WizardDraft.fresh()
                else:
                    mark_personal_render(self.request)
                    mark_fresh_render(self.request)
                memo[self.storage_id] = held
            self._draft = held
        return self._draft

    def _hold(self, draft: WizardDraft) -> None:
        """Take `draft` as the current one, so every derived answer is read again."""
        self._take(draft)
        self._forget_answers()

    def _take(self, draft: WizardDraft) -> None:
        """Take `draft` as the current one, keeping the answers it cannot change."""
        _request_drafts(self.request)[self.storage_id] = draft
        self._draft = draft

    def step_kwargs(self, step: str) -> dict[str, Any]:
        """Return what `get_form_kwargs` gives for `step`, a model instance as a copy.

        A bound form writes the answers into its instance, which the page may print. The
        hook reads the merged answers of the steps before its own, whoever asks for it.
        """
        outer, self._asking = self._asking, step
        try:
            kwargs = dict(self.get_form_kwargs(step))
        finally:
            self._asking = outer
        instance = kwargs.get("instance")
        if isinstance(instance, Model):
            kwargs["instance"] = copy.copy(instance)
        return kwargs

    def bind_step(self, step: str) -> "DjangoForm | None":
        """Return the form of `step` bound to its stored data, `None` when none is."""
        data = self.draft.steps.get(step)
        form_class = self.step_form_class(step)
        if data is None or form_class is None:
            return None
        posted = MultiValueDict({name: list(values) for name, values in data.items()})
        return form_class(posted, **self.step_kwargs(step))

    def _held_step(self) -> str | None:
        """Return the name of the step this request holds, `None` for none."""
        return None if self._held is None else self._held[0]

    def get_cleaned_data_for_step(self, step: str) -> dict[str, Any] | None:
        """Return the revalidated cleaned data of `step`, `None` unstored or invalid.

        Each read binds the stored data afresh, so a row or a choice gone since fails.
        A hook of the step that reads the step itself while it binds reads no data.
        The step this request holds reads its validated form, whatever storage holds.
        """
        if self._held is not None and self._held[0] == step:
            return dict(self._held[1].cleaned_data)
        if step not in self._bound:
            self._bound[step] = None
            bound = self.bind_step(step)
            if bound is not None:
                bound.full_clean()
            self._bound[step] = bound
        form = self._bound[step]
        return dict(form.cleaned_data) if form is not None and form.is_valid() else None

    def get_all_cleaned_data(self) -> dict[str, Any]:
        """Return the merged cleaned data of every listed step that revalidates.

        Within `get_form_kwargs` only the steps before the asked one merge, as a later
        one may be built from it. Within `get_steps` the steps found so far merge.
        """
        merged: dict[str, Any] = {}
        for name in self.step_names():
            if name == self._asking:
                break
            merged.update(self.get_cleaned_data_for_step(name) or {})
        return merged

    def completed_steps(self) -> list[str]:
        """Return the steps with stored data, then the step this request holds."""
        names = list(self.draft.steps)
        held = self._held_step()
        if held is not None and held not in names:
            names.append(held)
        return names

    def first_incomplete_step(self, before: str | None = None) -> str | None:
        """Return the first step without data, only up to `before` when given.

        The first step has nothing before it, so asking for it reads no storage.
        """
        held = self._held_step()
        for name in self.step_names():
            if name == before:
                return None
            if name not in self.draft.steps and name != held:
                return name
        return None

    def hold_step(self, step: str, form: "DjangoForm") -> None:
        """Take the validated `form` as the data of `step` for the rest of the request.

        Every read sees it, and the dispatcher stores it only when another step follows.
        """
        self._held = (step, form)
        self._forget_answers()

    def forget_held_step(self) -> None:
        """Drop the step this request holds, so every read sees storage alone again."""
        self._held = None
        self._forget_answers()

    def save_step(self, step: str, data: StepData) -> bool:
        """Store the posted data of `step` as the next version of the draft.

        A draft another request moved first is read again, so its write is never lost.
        The first step over a draft whose pass completed starts a new pass.
        """
        for _attempt in range(_SAVE_ATTEMPTS):
            if self._completed_before(step):
                self.clear_storage()
            draft = self.draft.with_step(step, data)
            if self._backend.save(self.request, self.storage_id, draft):
                if self._held_step() == step:
                    self._take(draft)
                else:
                    self._hold(draft)
                return True
            stored = self._backend.load(self.request, self.storage_id)
            self._hold(WizardDraft.fresh() if stored is None else stored)
        return False

    def _completed_before(self, step: str) -> bool:
        """Whether `step` opens a pass over a stored draft whose own completed.

        Such a draft stays when `done` answers a server error, or when a request that
        read the session earlier writes it back.
        """
        if not self.draft.version or self.step_names()[:1] != [step]:
            return False
        return completed(self.storage_id, self.draft.pass_id)

    def clear_storage(self, pass_id: str | None = None) -> None:
        """Drop the stored draft of `pass_id`, the stored one unless named.

        A draft of any other pass stays, as another tab may still be filling it in.
        """
        stored = self.draft.pass_id
        self._backend.clear(self.request, self.storage_id, pass_id or stored)
        if pass_id in {None, stored}:
            self._hold(WizardDraft.fresh())

    def reread_draft(self, completed: str | None) -> None:
        """Read the draft from storage anew, that of the pass `completed` as empty.

        Its storage is left as it is, as the first step of the next pass drops it.
        """
        _request_drafts(self.request).pop(self.storage_id, None)
        self._draft = None
        self._forget_answers()
        if completed == self.draft.pass_id:
            self._hold(WizardDraft.fresh())

    def _forget_answers(self) -> None:
        """Drop the bound forms and the steps, so both are read from the data again."""
        self._bound = {}
        self._steps_cache = None

    def _resolved_steps(self) -> "Steps":
        """Return the `get_steps` output, cached until stored data changes.

        A hook that lists the steps while `get_steps` runs reads the ones found so far.
        """
        if self._found is not None:
            return self._found
        if self._steps_cache is None:
            outer = self._bound, self._asking
            try:
                self._steps_cache = self._settled_steps()
            finally:
                self._bound, self._asking = outer
                self._found = None
        return self._steps_cache

    def _settled_steps(self) -> "Steps":
        """Ask `get_steps` until its answer changes no stored step it can read.

        A step it adds reads its stored data by the added class, and that answer may add
        one more. No form bound meanwhile is kept, as the class of its step may change.
        Each round but the last reads one more step, so a list that never settles ends.
        """
        self._asking = None
        known, rounds = self.static_steps(), 0
        while True:
            self._found, self._bound = known, {}
            listed = list(self.get_steps())
            names = {name for name, _form_class in listed}
            found = listed + [pair for pair in known if pair[0] not in names]
            if found == known:
                return listed
            stored = self.completed_steps()
            settled = _of_steps(found, stored) == _of_steps(known, stored)
            if settled or rounds == len(stored):
                return listed
            known, rounds = found, rounds + 1

    def step_names(self) -> list[str]:
        """Return the ordered step names for this request."""
        return [name for name, _ in self._resolved_steps()]

    def _asked_step(self) -> str | None:
        """Return the step the URL names, listed or not, `None` when it names none."""
        raw = self.url_kwargs.get(self.url_param)
        return None if raw is None else str(raw)

    def current_step(self) -> str:
        """Return the active step from the URL kwarg, defaulting to the first.

        URL kwargs without the `Meta.url_param` key name another segment and raise.
        """
        names = self.step_names()
        asked = self._asked_step()
        if asked is not None and asked in names:
            return asked
        if asked is None and self.url_kwargs:
            captured = ", ".join(repr(key) for key in self.url_kwargs)
            msg = (
                f"{type(self).__name__} reads its current step from the "
                f"{self.url_param!r} URL kwarg (Meta.url_param), but the "
                f"request only captured {captured}. Name the route segment "
                f"[{self.url_param}] or point Meta.url_param at the "
                "captured kwarg."
            )
            raise ImproperlyConfigured(msg)
        return names[0] if names else ""

    def is_first(self) -> bool:
        """Return True when the current step is the first step."""
        names = self.step_names()
        return bool(names) and self.current_step() == names[0]

    def is_last(self) -> bool:
        """Return True when the current step is the last step."""
        names = self.step_names()
        return bool(names) and self.current_step() == names[-1]

    def next_step(self, step: str | None = None) -> str | None:
        """Return the step following `step` (or the current step), or None."""
        names = self.step_names()
        target = step or self.current_step()
        if target not in names:
            return None
        index = names.index(target)
        return names[index + 1] if index + 1 < len(names) else None

    def goto(self, step: str) -> str:
        """Return the page URL for `step`, derived from the wizard page path."""
        shown = self._asked_step() or self.current_step()
        return _replace_step_segment(self.base_path, shown, step)

    def step_form_class(self, step: str | None = None) -> "type[DjangoForm] | None":
        """Return the form class registered for `step` (or the current step)."""
        target = step or self.current_step()
        return dict(self._resolved_steps()).get(target)

    def current_form(self) -> "DjangoForm | None":
        """Return the form of the current step, a stored answer over any `initial`.

        A stored step that no longer validates comes back bound, showing its errors.
        """
        step = self.current_step()
        form_class = self.step_form_class(step)
        if form_class is None:
            return None
        stored = self.get_cleaned_data_for_step(step)
        if stored is None and step in self.draft.steps:
            return self._bound[step]
        kwargs = self.step_kwargs(step)
        if stored is not None:
            kwargs["initial"] = {**(kwargs.get("initial") or {}), **stored}
        return form_class(**kwargs)

    def template_namespace(self) -> types.SimpleNamespace:
        """Return the `{form, wizard}` namespace consumed by the form tag."""
        return types.SimpleNamespace(form=self.current_form(), wizard=self)

    def get_success_message(self, cleaned_data: dict[str, Any]) -> str:
        """Return the flash message sent after `done`, empty string for none."""
        return format_success_message(type(self), cleaned_data)

    def done(self, request: HttpRequest, cleaned_data: dict[str, Any]) -> ActionAnswer:
        """Finalise the wizard after the last step. Subclasses must override.

        It may take `form`, the last step form, and refuse with a `ValidationError`.
        """
        msg = f"{type(self).__name__} must implement done(request, cleaned_data)."
        raise NotImplementedError(msg)


FRAMEWORK.attach(wizard_backend_manager.reset)


__all__ = ["WIZARD_BACKEND_KEY", "FormWizard", "wizard_backend_manager"]
