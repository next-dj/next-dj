import dataclasses
from typing import ClassVar
from unittest.mock import patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import AnonymousUser, Group
from django.contrib.messages import get_messages
from django.core.checks import Error
from django.db import transaction
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import Client, override_settings
from django.urls import path as url_path
from django.views.decorators.csrf import csrf_exempt

from next.forms import ActionRegistration, Form, FormWizard, RegistryFormActionBackend
from next.forms.backends import (
    CSRF_ENFORCED_ATTR,
    ActionGuard,
    ActionMeta,
    FormActionBackend,
)
from next.forms.checks import check_action_routes_csrf
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.effects import _Join, after_commit
from next.forms.manager import form_action_manager
from next.forms.signals import action_dispatched, form_access_denied, wizard_completed
from next.forms.uid import (
    ORIGIN_FIELD_NAME,
    SCOPE_DIGEST_LENGTH,
    make_action_uid,
    scope_digest,
)
from next.forms.wizard import wizard_backend_manager
from next.testing import capture_signals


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
    """Three steps whose completion records, flashes, or fails on demand."""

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
    fail: ClassVar[list[bool]] = [False]

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        Group.objects.create(name=f"wizard-{cleaned_data['name']}")
        if self.fail[0]:
            msg = "done failed"
            raise RuntimeError(msg)
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/thanks/")


class EffectsForm(Form):
    """A form that writes, flashes and can fail after its write."""

    class Meta:
        """Open to everyone, flashing on success."""

        public = True
        success_message = "Saved %(name)s."

    fail: ClassVar[list[bool]] = [False]

    name = django_forms.CharField(max_length=20)

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        Group.objects.create(name=self.cleaned_data["name"])
        if self.fail[0]:
            msg = "on_valid failed"
            raise RuntimeError(msg)
        return HttpResponseRedirect("/done/")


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
    EffectsWizard.fail[0] = False
    EffectsStepTwo.allowed[0] = True
    EffectsForm.fail[0] = False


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
        backend = form_action_manager.default_backend
        with patch.object(backend.shaper, "validate", return_value=answer):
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

    def test_a_lost_claim_goes_back_to_the_first_step(self, client_no_csrf) -> None:
        _complete_two_steps(client_no_csrf)
        with patch.object(EffectsWizard, "claim", return_value=False):
            response = _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert response.url == "/request/identity/"
        assert EffectsWizard.done_payloads == []

    def test_a_second_completion_of_one_version_is_refused(self, rf, client) -> None:
        request = rf.post("/")
        request.session = client.session
        wizard = EffectsWizard(request)
        wizard.save_step("identity", {"name": ("Ada",)})
        assert wizard.claim() is True
        assert EffectsWizard(request).claim() is False

    def test_a_save_lost_to_other_writes_shows_the_step_again(
        self, client_no_csrf
    ) -> None:
        with patch.object(EffectsWizard, "save_step", return_value=False):
            response = _step(client_no_csrf, "identity", {"name": "Ada"})
        assert response.url == "/request/identity/"

    def test_a_failing_done_keeps_the_draft_and_announces_nothing(
        self, client_no_csrf
    ) -> None:
        _complete_two_steps(client_no_csrf)
        EffectsWizard.fail[0] = True
        with (
            capture_signals(wizard_completed) as completed,
            capture_signals(action_dispatched) as dispatched,
            pytest.raises(RuntimeError, match="done failed"),
        ):
            _step(client_no_csrf, "approval", {"approver": "Bo"})
        assert (completed.events, dispatched.events) == ([], [])
        assert not Group.objects.filter(name="wizard-Ada").exists()
        session = client_no_csrf.session
        request = HttpRequest()
        request.session = session
        assert EffectsWizard(request).completed_steps() == ["identity", "scope"]
        assert wizard_backend_manager.get() is not None


@pytest.mark.django_db(transaction=True)
class TestPostCommitEffects:
    """Signals and flashes follow the commit and never a rollback."""

    def test_a_failure_after_the_write_flashes_and_announces_nothing(
        self, client_no_csrf
    ) -> None:
        EffectsForm.fail[0] = True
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

    def test_an_exempt_route_is_an_error(self) -> None:
        backend = _RouteBackend(csrf_exempt(_view))
        with patch.object(form_action_manager, "_backends", [backend]):
            [error] = check_action_routes_csrf()
        assert isinstance(error, Error)
        assert error.id == "next.forms.E030"

    @pytest.mark.parametrize(
        ("middleware", "errors"),
        [([], 1), (["django.middleware.csrf.CsrfViewMiddleware"], 0)],
    )
    def test_an_unmarked_route_needs_the_middleware(self, middleware, errors) -> None:
        backend = _RouteBackend(_view)
        with (
            override_settings(MIDDLEWARE=middleware),
            patch.object(form_action_manager, "_backends", [backend]),
        ):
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
        del registration

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        return ""

    def generate_urls(self):
        return [url_path("_x/<str:uid>/", self.view)]

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        return HttpResponse()


def test_anonymous_meta_dispatch_needs_no_backend(rf) -> None:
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
    response = FormActionDispatch.dispatch(None, request, "x", meta)
    assert response.status_code == 302
