import dataclasses
from contextlib import contextmanager
from functools import partial
from typing import ClassVar
from unittest.mock import patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.messages import get_messages
from django.core.checks import Error
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import DatabaseError, transaction
from django.dispatch import Signal
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import Client, override_settings
from django.urls import path as url_path
from django.views.decorators.csrf import csrf_exempt

from next.forms import (
    ActionRegistration,
    Form,
    FormWizard,
    RegistryFormActionBackend,
    action,
)
from next.forms.backends import (
    CSRF_ENFORCED_ATTR,
    ActionGuard,
    ActionMeta,
    FormActionBackend,
)
from next.forms.checks import check_action_routes_csrf
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.effects import _Join, after_commit
from next.forms.drafts import StepData
from next.forms.manager import form_action_manager
from next.forms.runs import RunRecord, claim_run, run_slot
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    form_access_denied,
    form_validation_failed,
    wizard_completed,
    wizard_step_submitted,
)
from next.forms.uid import (
    ORIGIN_FIELD_NAME,
    SCOPE_DIGEST_LENGTH,
    make_action_uid,
    scope_digest,
)
from next.forms.wizard import wizard_backend_manager
from next.testing import capture_signals, override_next_settings
from next.transactions import request_atomic
from tests.support.caches import spied_store
from tests.support.forms import serve_form_backends


class EffectsStepOne(Form):
    """First step of the effects wizard."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=20)


class EffectsStepTwo(Form):
    """Second step of the effects wizard, its object check switchable."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    allowed: ClassVar[list[bool | HttpResponse]] = [True]

    scope = django_forms.CharField(max_length=20)

    def has_object_permission(self) -> bool | HttpResponse:
        return self.allowed[0]


class EffectsStepThree(Form):
    """Last step of the effects wizard."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    approver = django_forms.CharField(max_length=20)


class EffectsWizard(FormWizard):
    """Three steps whose completion records, flashes, or raises on demand."""

    class Meta:
        """Open to everyone, flashing on completion."""

        public = True
        success_message = "Done %(name)s."
        steps: ClassVar = [
            ("identity", EffectsStepOne),
            ("scope", EffectsStepTwo),
            ("approval", EffectsStepThree),
        ]

    done_payloads: ClassVar[list[dict]] = []
    done_reads: ClassVar[list[tuple]] = []
    raises: ClassVar[list[Exception | None]] = [None]

    def done(
        self, request: HttpRequest, cleaned_data: dict, form: EffectsStepThree
    ) -> HttpResponseRedirect:
        Group.objects.create(name=f"wizard-{cleaned_data['name']}")
        if self.raises[0] is not None:
            raise self.raises[0]
        type(self).done_payloads.append(cleaned_data)
        type(self).done_reads.append(
            (
                form.cleaned_data,
                self.get_cleaned_data_for_step("approval"),
                self.get_all_cleaned_data(),
                self.completed_steps(),
            )
        )
        return HttpResponseRedirect("/thanks/")


class GrowingWizard(FormWizard):
    """Two steps, a third one listed once the second answers `more`."""

    class Meta:
        """Open to everyone on purpose."""

        public = True
        steps: ClassVar = [("identity", EffectsStepOne), ("scope", EffectsStepTwo)]

    done_payloads: ClassVar[list[dict]] = []

    def get_steps(self) -> list:
        steps = self.static_steps()
        if self.get_all_cleaned_data().get("scope") == "more":
            steps.append(("approval", EffectsStepThree))
        return steps

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/thanks/")


class InsertingWizard(GrowingWizard):
    """The growing wizard, its third step listed ahead of the second."""

    def get_steps(self) -> list:
        steps = super().get_steps()
        return [steps[0], *steps[2:], steps[1]]


class UploadStep(Form):
    """Last step of the upload wizard, its file field required on demand."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    attachment = django_forms.FileField(required=False)


class UploadWizard(FormWizard):
    """A name, then an upload `done` reads."""

    class Meta:
        """Open to everyone on purpose."""

        public = True
        steps: ClassVar = [("identity", EffectsStepOne), ("attachment", UploadStep)]

    received: ClassVar[list[tuple[bytes, bool]]] = []

    def done(
        self, request: HttpRequest, cleaned_data: dict, form: UploadStep
    ) -> HttpResponseRedirect:
        upload = cleaned_data["attachment"]
        type(self).received.append(
            (upload.read(), form.cleaned_data["attachment"] is upload)
        )
        return HttpResponseRedirect("/thanks/")


class EffectsForm(Form):
    """A form that writes, flashes and can raise after its write."""

    class Meta:
        """Open to everyone, flashing on success."""

        public = True
        success_message = "Saved %(name)s."

    raises: ClassVar[list[Exception | None]] = [None]

    name = django_forms.CharField(max_length=20)

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        Group.objects.create(name=self.cleaned_data["name"])
        if self.raises[0] is not None:
            raise self.raises[0]
        return HttpResponseRedirect("/done/")


@action("effects_handler", public=True)
def effects_handler() -> HttpResponseRedirect:
    Group.objects.create(name="handler")
    raise EffectsForm.raises[0]


class LoginFirstForm(Form):
    """A form whose Meta asks a login."""

    class Meta:
        """Signed-in users only."""

        login_required = True

    name = django_forms.CharField(max_length=20)


class UndeclaredForm(Form):
    """A form outside every page tree that states no access."""

    name = django_forms.CharField(max_length=20)


@pytest.fixture(autouse=True)
def _reset() -> None:
    EffectsWizard.done_payloads.clear()
    EffectsWizard.done_reads.clear()
    EffectsWizard.raises[0] = None
    GrowingWizard.done_payloads.clear()
    UploadWizard.received.clear()
    EffectsStepTwo.allowed[0] = True
    EffectsForm.raises[0] = None


def _post(client: Client, action: str, data: dict, origin: str = "/"):
    url = form_action_manager.get_action_url(action)
    return client.post(url, data={ORIGIN_FIELD_NAME: origin, **data}, follow=False)


def _step(client: Client, step: str, data: dict):
    return _post(client, "effects_wizard", data, f"/request/{step}/")


def _messages(response) -> list[str]:
    return [message.message for message in get_messages(response.wsgi_request)]


def _complete_two_steps(client: Client) -> None:
    assert _step(client, "identity", {"name": "Ada"}).url == "/request/scope/"
    assert _step(client, "scope", {"scope": "ops"}).url == "/request/approval/"


@pytest.mark.django_db(transaction=True)
class TestWizardOrder:
    """The server decides which step may be posted and what completes."""

    def test_a_step_past_a_gap_goes_back_to_the_gap(self, client_no_csrf) -> None:
        response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/request/identity/"
        assert EffectsWizard.done_payloads == []

    def test_every_step_revalidates_before_done(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        with patch.object(EffectsStepOne, "clean_name", create=True) as clean:
            clean.side_effect = django_forms.ValidationError("gone")
            response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/request/identity/"
        assert EffectsWizard.done_payloads == []

    def test_an_earlier_object_check_runs_again(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        EffectsStepTwo.allowed[0] = False
        response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.status_code == 403
        assert EffectsWizard.done_payloads == []

    def test_an_earlier_object_check_may_answer(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        EffectsStepTwo.allowed[0] = HttpResponseRedirect("/elsewhere/")
        response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/elsewhere/"
        assert EffectsWizard.done_payloads == []

    def test_a_validate_only_step_saves_nothing(self, client_no_csrf) -> None:
        answer = HttpResponse("checked")
        shaper = form_action_manager.default_backend.shaper
        with patch.multiple(
            shaper,
            validating=lambda _request: True,
            validate=lambda *_args, **_kwargs: answer,
        ):
            response = _step(client_no_csrf, "identity", {"name": "Ada"})
        assert response.content == b"checked"
        request = HttpRequest()
        request.session = client_no_csrf.session
        assert EffectsWizard(request).completed_steps() == []

    def test_done_gets_the_revalidated_steps(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        with capture_signals(wizard_completed) as recorder:
            response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/thanks/"
        expected = {"name": "Ada", "scope": "ops", "approver": "Bo"}
        assert EffectsWizard.done_payloads == [expected]
        assert [event.kwargs["cleaned_data"] for event in recorder.events] == [expected]
        assert _messages(response) == ["Done Ada."]

    def test_a_resent_completion_goes_back_to_the_first_step(
        self, client_no_csrf
    ) -> None:
        _complete_two_steps(client_no_csrf)
        assert _step(client_no_csrf, "approval", {"approver": "Bo"}).url == "/thanks/"
        response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/request/identity/"
        assert len(EffectsWizard.done_payloads) == 1
        assert Group.objects.filter(name="wizard-Ada").count() == 1

    def test_a_save_lost_to_other_writes_keeps_the_typed_answer(
        self, client_no_csrf
    ) -> None:
        with (
            patch.object(EffectsWizard, "save_step", return_value=False),
            capture_signals(*_DISPATCH_SIGNALS) as recorder,
        ):
            response = _step(client_no_csrf, "identity", {"name": "Ada"})
        assert response.status_code == 200
        assert b'value="Ada"' in response.content
        [refused] = recorder
        assert refused.signal is action_refused
        assert refused.kwargs["error"].code == "unsaved"

    def test_a_failing_done_keeps_the_draft_and_announces_nothing(
        self, client_no_csrf
    ) -> None:
        _complete_two_steps(client_no_csrf)
        EffectsWizard.raises[0] = RuntimeError("done failed")
        with (
            capture_signals(wizard_completed) as completed,
            capture_signals(action_dispatched) as dispatched,
            pytest.raises(RuntimeError, match="done failed"),
        ):
            _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert (completed.events, dispatched.events) == ([], [])
        assert not Group.objects.filter(name="wizard-Ada").exists()
        assert _drafted(client_no_csrf) == ["identity", "scope"]
        assert wizard_backend_manager.get() is not None

    def test_done_reads_the_posted_last_step(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        _step(client_no_csrf, "approval", {"approver": "Bo"})
        [(posted, step, merged, completed)] = EffectsWizard.done_reads
        assert posted == step == {"approver": "Bo"}
        assert merged == {"name": "Ada", "scope": "ops", "approver": "Bo"}
        assert completed == ["identity", "scope", "approval"]

    def test_a_step_the_posted_answer_adds_is_stored_first(
        self, client_no_csrf
    ) -> None:
        post = partial(_post, client_no_csrf, "growing_wizard")
        assert post({"name": "Ada"}, "/request/identity/").url == "/request/scope/"
        assert post({"scope": "more"}, "/request/scope/").url == "/request/approval/"
        assert post({"approver": "Bo"}, "/request/approval/").url == "/thanks/"
        expected = {"name": "Ada", "scope": "more", "approver": "Bo"}
        assert GrowingWizard.done_payloads == [expected]

    def test_a_last_step_an_answer_puts_another_after_gives_its_pass_back(
        self, client_no_csrf, monkeypatch
    ) -> None:
        post = partial(_post, client_no_csrf, "growing_wizard")
        post({"name": "Ada"}, "/request/identity/")
        calls = spied_store(monkeypatch, "next.form.run.")
        assert post({"scope": "more"}, "/request/scope/").url == "/request/approval/"
        assert calls == ["add", "delete"]
        assert post({"approver": "Bo"}, "/request/approval/").url == "/thanks/"

    def test_a_last_step_whose_answer_opens_a_gap_is_dropped(
        self, client_no_csrf
    ) -> None:
        post = partial(_post, client_no_csrf, "inserting_wizard")
        post({"name": "Ada"}, "/request/identity/")
        response = post({"scope": "more"}, "/request/scope/")
        assert response.url == "/request/approval/"
        assert _drafted(client_no_csrf, InsertingWizard) == ["identity"]

    def test_a_new_pass_follows_its_own_answers(self, client_no_csrf) -> None:
        request = HttpRequest()
        request.session = client_no_csrf.session
        wizard = InsertingWizard(request)
        wizard.save_step("identity", {"name": ("Ada",)})
        wizard.save_step("scope", {"scope": ("more",)})
        request.session.save()
        claim = claim_run(run_slot(wizard.storage_id, wizard.pass_id))
        claim.finish(RunRecord(finished=True))
        post = partial(_post, client_no_csrf, "inserting_wizard")
        assert post({"name": "Bo"}, "/request/identity/").url == "/request/scope/"
        assert _drafted(client_no_csrf, InsertingWizard) == ["identity"]

    def test_a_step_no_longer_listed_is_swapped_where_it_stands(
        self, client_no_csrf
    ) -> None:
        request = HttpRequest()
        request.session = client_no_csrf.session
        address = "/request/approval/edit/"
        wizard = InsertingWizard(request, {"step": "approval"}, address)
        assert wizard.goto("identity") == "/request/identity/edit/"

    def test_a_step_another_write_took_off_the_list_still_redirects(
        self, client_no_csrf, monkeypatch
    ) -> None:
        request = HttpRequest()
        request.session = client_no_csrf.session
        wizard = InsertingWizard(request)
        wizard.save_step("identity", {"name": ("Ada",)})
        wizard.save_step("scope", {"scope": ("more",)})
        request.session.save()
        save = InsertingWizard.save_step

        def raced(self: InsertingWizard, step: str, data: StepData) -> bool:
            if step == "approval":
                other = HttpRequest()
                other.session = self.request.session
                save(InsertingWizard(other), "scope", {"scope": ("ops",)})
            return save(self, step, data)

        monkeypatch.setattr(InsertingWizard, "save_step", raced)
        post = partial(_post, client_no_csrf, "inserting_wizard")
        response = post({"approver": "Bo"}, "/request/approval/")
        assert response.url == "/request/approval/"

    @pytest.mark.parametrize("required", [True, False], ids=["required", "optional"])
    def test_the_last_step_upload_reaches_done(
        self, client_no_csrf, monkeypatch, *, required: bool
    ) -> None:
        field = UploadStep.base_fields["attachment"]
        monkeypatch.setattr(field, "required", required)
        post = partial(_post, client_no_csrf, "upload_wizard")
        post({"name": "Ada"}, "/request/identity/")
        upload = SimpleUploadedFile("egress.conf", b"PrivateKey = x")
        response = post({"attachment": upload}, "/request/attachment/")
        assert response.url == "/thanks/"
        assert UploadWizard.received == [(b"PrivateKey = x", True)]


_BACKENDS = pytest.mark.parametrize(
    "backend",
    ["next.forms.SessionFormWizardBackend", "next.forms.CacheFormWizardBackend"],
    ids=["session", "cache"],
)


def _drafted(
    client: Client, wizard_class: type[FormWizard] = EffectsWizard
) -> list[str]:
    request = HttpRequest()
    request.session = client.session
    return list(wizard_class(request).draft.steps)


def _failing_commit(scope: object):
    @contextmanager
    def block():
        with transaction.atomic():
            yield
            msg = "commit failed"
            raise DatabaseError(msg)

    return block()


@pytest.mark.django_db(transaction=True)
class TestWizardRetry:
    """The last step never reaches storage, and a run that did not commit retries."""

    @_BACKENDS
    @pytest.mark.parametrize(
        ("raises", "stored"),
        [
            pytest.param(None, [], id="success"),
            pytest.param(
                ValidationError("Sold out"), ["identity", "scope"], id="refusal"
            ),
            pytest.param(
                RuntimeError("done failed"), ["identity", "scope"], id="error"
            ),
        ],
    )
    def test_the_last_step_is_never_stored(
        self, backend: str, raises: Exception | None, stored: list[str]
    ) -> None:
        client = Client(raise_request_exception=False)
        EffectsWizard.raises[0] = raises
        with override_next_settings(FORM_WIZARD_BACKEND={"BACKEND": backend}):
            _complete_two_steps(client)
            _step(client, "approval", {"approver": "Bo"})
            assert _drafted(client) == stored

    @pytest.mark.parametrize(
        ("raises", "block", "status"),
        [
            pytest.param(
                ValidationError("Sold out"), request_atomic, 200, id="refusal"
            ),
            pytest.param(RuntimeError("done failed"), request_atomic, 500, id="error"),
            pytest.param(None, _failing_commit, 500, id="commit"),
        ],
    )
    def test_a_run_that_did_not_commit_completes_on_retry(
        self, raises: Exception | None, block: object, status: int
    ) -> None:
        client = Client(raise_request_exception=False)
        _complete_two_steps(client)
        EffectsWizard.raises[0] = raises
        with patch("next.forms.dispatch.request_atomic", block):
            response = _step(client, "approval", {"approver": "Bo"})
        assert response.status_code == status
        assert not Group.objects.exists()
        EffectsWizard.raises[0] = None
        assert _step(client, "approval", {"approver": "Bo"}).url == "/thanks/"
        assert Group.objects.filter(name="wizard-Ada").count() == 1


_DISPATCH_SIGNALS = (
    action_dispatched,
    action_refused,
    form_access_denied,
    form_validation_failed,
    wizard_completed,
    wizard_step_submitted,
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("action", "text", "errors", "step"),
    [
        pytest.param("form", {"name": "Taken"}, {"name": ["Taken"]}, None, id="field"),
        pytest.param("form", "Sold out", {"__all__": ["Sold out"]}, None, id="message"),
        pytest.param(
            "wizard", {"name": "Taken"}, {"__all__": ["Taken"]}, "approval", id="wizard"
        ),
    ],
)
def test_a_refusal_rolls_back_and_is_announced_once(
    client_no_csrf, action: str, text: object, errors: dict, step: str | None
) -> None:
    error = ValidationError(text)
    if action == "wizard":
        _complete_two_steps(client_no_csrf)
        EffectsWizard.raises[0] = error
        submit = partial(_step, client_no_csrf, "approval", {"approver": "Bo"})
    else:
        EffectsForm.raises[0] = error
        submit = partial(_post, client_no_csrf, "effects_form", {"name": "Ada"})
    with capture_signals(*_DISPATCH_SIGNALS) as recorder:
        response = submit()
    assert response.status_code == 200
    assert response["X-Next-Form"] == "invalid"
    [refused] = recorder
    assert refused.signal is action_refused
    assert refused.kwargs["action_name"] == f"effects_{action}"
    assert refused.kwargs["uid"] == response["X-Next-Action"]
    assert refused.kwargs["request"] is response.wsgi_request
    assert refused.kwargs["url_kwargs"] == ({} if step is None else {"step": step})
    assert (refused.kwargs["error"], refused.kwargs["step"]) == (error, step)
    assert refused.kwargs["form"].errors == errors
    assert not Group.objects.exists()
    assert _messages(response) == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("action", ["form", "wizard", "handler"])
def test_a_denial_from_the_body_rolls_back_and_names_the_handler(
    client_no_csrf, action: str
) -> None:
    denied = PermissionDenied("not yours")
    if action == "wizard":
        _complete_two_steps(client_no_csrf)
        EffectsWizard.raises[0] = denied
        submit = partial(_step, client_no_csrf, "approval", {"approver": "Bo"})
    else:
        EffectsForm.raises[0] = denied
        submit = partial(_post, client_no_csrf, f"effects_{action}", {"name": "Ada"})
    with capture_signals(*_DISPATCH_SIGNALS) as recorder:
        response = submit()
    assert response.status_code == 403
    [event] = recorder
    assert event.signal is form_access_denied
    assert (event.kwargs["layer"], event.kwargs["reason"]) == ("handler", "raised")
    assert not Group.objects.exists()


@pytest.mark.django_db(transaction=True)
class TestPostCommitEffects:
    """Signals and flashes follow the commit and never a rollback."""

    def test_a_failure_after_the_write_flashes_and_announces_nothing(
        self, client_no_csrf
    ) -> None:
        EffectsForm.raises[0] = RuntimeError("on_valid failed")
        with (
            capture_signals(action_dispatched) as recorder,
            pytest.raises(RuntimeError, match="on_valid failed"),
        ):
            _post(client_no_csrf, "effects_form", {"name": "Ada"})
        assert recorder.events == []
        assert not Group.objects.filter(name="Ada").exists()

    def test_a_success_flashes_and_announces_after_the_commit(
        self, client_no_csrf
    ) -> None:
        seen: list[bool] = []

        def receiver(**kwargs: object) -> None:
            seen.append(Group.objects.filter(name="Ada").exists())
            msg = "a raising receiver"
            raise RuntimeError(msg)

        action_dispatched.connect(receiver)
        try:
            response = _post(client_no_csrf, "effects_form", {"name": "Ada"})
        finally:
            action_dispatched.disconnect(receiver)
        assert response.status_code == 302
        assert seen == [True]
        assert _messages(response) == ["Saved Ada."]

    @pytest.mark.parametrize(
        ("signal", "action", "name", "status"),
        [
            pytest.param(form_validation_failed, "effects_form", "", 200, id="invalid"),
            pytest.param(
                form_access_denied, "undeclared_form", "Ada", 403, id="denied"
            ),
        ],
    )
    def test_a_receiver_that_raises_changes_no_answer(
        self,
        client_no_csrf,
        caplog,
        signal: Signal,
        action: str,
        name: str,
        status: int,
    ) -> None:
        def receiver(**kwargs: object) -> None:
            raise LookupError

        with capture_signals(signal) as recorder:
            signal.connect(receiver)
            try:
                response = _post(client_no_csrf, action, {"name": name})
            finally:
                signal.disconnect(receiver)
        assert response.status_code == status
        assert len(recorder.events) == 1
        logged = [r for r in caplog.records if r.name == "django.dispatch"]
        assert [record.exc_info[0] for record in logged] == [LookupError]

    def test_effects_wait_for_every_open_transaction(self) -> None:
        ran: list[str] = []
        with transaction.atomic():
            after_commit([lambda: ran.append("effect")])
            assert ran == []
        assert ran == ["effect"]

    def test_a_rolled_back_transaction_drops_the_effects(self) -> None:
        ran: list[str] = []
        with pytest.raises(RuntimeError, match="rolled back"):
            _roll_back(lambda: ran.append("effect"))
        assert ran == []

    def test_the_last_of_several_commits_runs_the_effects(self) -> None:
        ran: list[str] = []
        join = _Join(2, (lambda: ran.append("effect"),))
        join.committed()
        assert ran == []
        join.committed()
        assert ran == ["effect"]

    def test_an_effect_that_raises_holds_back_none_after_it(self) -> None:
        ran: list[str] = []

        def failing() -> None:
            ran.append("failing")
            raise LookupError

        with pytest.raises(LookupError):
            after_commit([failing, lambda: ran.append("next")])
        assert ran == ["failing", "next"]

    def test_a_flash_that_raises_still_announces_the_action(
        self, client_no_csrf
    ) -> None:
        with (
            patch.object(Form, "get_success_message", side_effect=LookupError),
            capture_signals(action_dispatched) as recorder,
            pytest.raises(LookupError),
        ):
            _post(client_no_csrf, "effects_form", {"name": "Ada"})
        [event] = recorder.events
        assert event.kwargs["response_status"] == 500
        assert Group.objects.filter(name="Ada").exists()

    def test_a_commit_hook_that_raises_changes_no_answer(
        self, client_no_csrf, monkeypatch
    ) -> None:
        def failing() -> None:
            raise LookupError

        def hooked(form: Form, *_args: object) -> HttpResponseRedirect:
            Group.objects.create(name=form.cleaned_data["name"])
            transaction.on_commit(failing)
            return HttpResponseRedirect("/")

        monkeypatch.setattr(EffectsForm, "on_valid", hooked)
        with capture_signals(action_hook_failed, action_dispatched) as recorder:
            response = _post(client_no_csrf, "effects_form", {"name": "Ada"})
        failed, dispatched = recorder.events
        assert (failed.kwargs["action_name"], failed.kwargs["hook"]) == (
            "effects_form",
            failing,
        )
        assert dispatched.kwargs["response_status"] == response.status_code == 302
        assert _messages(response) == ["Saved Ada."]

    @pytest.mark.parametrize("answer", ["/", None], ids=["redirect", "none"])
    def test_a_block_marked_for_rollback_flashes_and_announces_nothing(
        self, client_no_csrf, monkeypatch, answer: str | None
    ) -> None:
        def marked(form: Form, *_args: object) -> HttpResponseRedirect | None:
            Group.objects.create(name=form.cleaned_data["name"])
            transaction.set_rollback(True)
            return None if answer is None else HttpResponseRedirect(answer)

        monkeypatch.setattr(EffectsForm, "on_valid", marked)
        with capture_signals(*_DISPATCH_SIGNALS) as recorder:
            response = _post(client_no_csrf, "effects_form", {"name": "Ada"})
        assert response.status_code == (200 if answer is None else 302)
        assert (recorder.events, _messages(response)) == ([], [])
        assert not Group.objects.exists()

    def test_nothing_to_run_registers_nothing(self) -> None:
        with transaction.atomic():
            after_commit([])
            assert transaction.get_connection().run_on_commit == []


def _roll_back(effect) -> None:
    with transaction.atomic():
        after_commit([effect])
        msg = "rolled back"
        raise RuntimeError(msg)


@pytest.mark.django_db()
class TestAccessOrder:
    """The cheap login of the Meta guard answers before any page admission."""

    def test_an_anonymous_post_never_reaches_an_admission(self, client_no_csrf) -> None:
        with patch(
            "next.forms.dispatch.check_tree_access", side_effect=AssertionError
        ) as tree:
            response = _post(client_no_csrf, "login_first_form", {"name": "Ada"})
        assert response.status_code == 302
        assert "/login/" in response["Location"]
        tree.assert_not_called()

    def test_an_undeclared_shared_form_is_refused(self, client_no_csrf) -> None:
        with capture_signals(action_dispatched) as recorder:
            response = _post(client_no_csrf, "undeclared_form", {"name": "Ada"})
        assert response.status_code == 403
        assert recorder.events == []

    def test_the_refusal_is_announced(self, client_no_csrf) -> None:
        with capture_signals(form_access_denied) as recorder:
            _post(client_no_csrf, "undeclared_form", {"name": "Ada"})
        reasons = [(e.kwargs["layer"], e.kwargs["reason"]) for e in recorder.events]
        assert reasons == [("page", "denied")]


class TestActionMeta:
    """The stored registration is a frozen value that states its access."""

    def test_meta_is_read_only(self) -> None:
        meta = form_action_manager.get_action_meta("effects_form")
        with pytest.raises(dataclasses.FrozenInstanceError):
            meta.public = False

    @pytest.mark.parametrize(
        ("guard", "public", "declares"),
        [
            (None, False, False),
            (None, True, True),
            (ActionGuard(login_required=True), False, True),
        ],
    )
    def test_declares_access(self, guard, public, declares) -> None:
        meta = ActionMeta(
            name="x",
            uid="u",
            file_path="/x.py",
            scope="shared",
            guard=guard,
            public=public,
        )
        assert meta.declares_access is declares

    def test_the_uid_opens_with_the_scope_digest(self) -> None:
        uid = make_action_uid("app.forms", "save")
        assert uid[:SCOPE_DIGEST_LENGTH] == scope_digest("app.forms")
        assert uid != make_action_uid("app.forms", "load")


@pytest.mark.django_db()
class TestCsrf:
    """The action view enforces CSRF itself, and a check names an unguarded route."""

    def test_a_post_without_a_token_is_refused(self, settings) -> None:
        settings.MIDDLEWARE = [
            entry
            for entry in settings.MIDDLEWARE
            if entry != "django.middleware.csrf.CsrfViewMiddleware"
        ]
        client = Client(enforce_csrf_checks=True)
        response = _post(client, "effects_form", {"name": "Ada"})
        assert response.status_code == 403
        assert not Group.objects.filter(name="Ada").exists()

    def test_the_bundled_route_is_clean(self) -> None:
        assert check_action_routes_csrf() == []

    def test_an_exempt_route_is_an_error(self, monkeypatch) -> None:
        serve_form_backends(monkeypatch, _RouteBackend(csrf_exempt(_view)))
        [error] = check_action_routes_csrf()
        assert isinstance(error, Error)
        assert error.id == "next.forms.E030"

    @pytest.mark.parametrize(
        ("middleware", "errors"),
        [([], 1), (["django.middleware.csrf.CsrfViewMiddleware"], 0)],
    )
    def test_an_unmarked_route_needs_the_middleware(
        self, monkeypatch, middleware, errors
    ) -> None:
        serve_form_backends(monkeypatch, _RouteBackend(_view))
        with override_settings(MIDDLEWARE=middleware):
            assert len(check_action_routes_csrf()) == errors

    def test_the_bundled_view_carries_the_mark(self) -> None:
        backend = RegistryFormActionBackend()
        [pattern] = backend.generate_urls()
        assert getattr(pattern.callback, CSRF_ENFORCED_ATTR) is True


def _view(_request: HttpRequest, **_kwargs: str) -> HttpResponse:
    return HttpResponse()


class _RouteBackend(FormActionBackend):
    def __init__(self, view) -> None:
        self.view = view

    def register_action(self, registration: ActionRegistration) -> None:
        pass

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        return ""

    def generate_urls(self):
        return [url_path("_x/<str:uid>/", self.view)]

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        return HttpResponse()


class _OutcomeBackend(RegistryFormActionBackend):
    """A backend that shapes every outcome into its kind and its raw answer."""

    def shape_response(self, request, outcome) -> HttpResponse:
        return HttpResponse(f"{outcome.kind} {outcome.raw['Location']}", status=401)


def test_a_backend_shapes_the_redirect_of_a_denied_action(rf) -> None:
    request = rf.post("/", {ORIGIN_FIELD_NAME: "/"})
    request.user = AnonymousUser()
    meta = ActionMeta(
        name="x",
        uid="u",
        file_path="/elsewhere/x.py",
        scope="shared",
        guard=ActionGuard(login_required=True),
        handler=lambda: None,
    )
    response = FormActionDispatch.dispatch(_OutcomeBackend(), request, "x", meta)
    assert response.status_code == 401
    assert response.content == b"denied /accounts/login/?next=/"
