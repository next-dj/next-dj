from __future__ import annotations

import types
from typing import ClassVar

import pytest
from django import forms
from django.contrib.sessions.backends.cache import SessionStore
from django.http import HttpRequest, HttpResponseRedirect
from django.test import RequestFactory

from next.forms.dispatch import FormActionDispatch
from next.forms.drafts import (
    CacheFormWizardBackend,
    SessionFormWizardBackend,
    WizardDraft,
)
from next.forms.manager import form_action_manager
from next.forms.passes import shown_token
from next.forms.wizard import FormWizard


class _StepOne(forms.Form):
    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = forms.CharField()


class _StepTwo(forms.Form):
    class Meta:
        """Open to everyone on purpose."""

        public = True

    email = forms.EmailField()


class _StepThree(forms.Form):
    class Meta:
        """Open to everyone on purpose."""

        public = True

    note = forms.CharField()


class _BenchWizard(FormWizard):
    class Meta:
        """Open to everyone on purpose."""

        public = True
        steps: ClassVar = [("one", _StepOne), ("two", _StepTwo), ("three", _StepThree)]
        url_param = "step"


class BenchDispatchWizard(FormWizard):
    class Meta:
        """Three ordered steps with the default URL parameter."""

        public = True

        steps: ClassVar = [("one", _StepOne), ("two", _StepTwo), ("three", _StepThree)]
        url_param = "step"

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        """Redirect once the last step validates."""
        return HttpResponseRedirect("/done/")


class _FakeSession:
    def __init__(self) -> None:
        self.session_key = "bench-session"

    def create(self) -> None:
        """Do nothing since the benchmark uses a fixed session key."""


def _wizard(step: str = "two") -> _BenchWizard:
    request = types.SimpleNamespace(path="/wizard/")
    return _BenchWizard(request=request, url_kwargs={"step": step})


class TestBenchWizardNavigation:
    """Per-request step routing the form tag drives. No storage round-trip."""

    @pytest.mark.benchmark(group="forms.wizard")
    def test_current_step(self, benchmark) -> None:
        benchmark(_wizard().current_step)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_step_names(self, benchmark) -> None:
        benchmark(_wizard().step_names)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_next_step(self, benchmark) -> None:
        benchmark(_wizard().next_step)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_goto(self, benchmark) -> None:
        wizard = _wizard()
        benchmark(wizard.goto, "three")

    @pytest.mark.benchmark(group="forms.wizard")
    def test_current_form(self, benchmark) -> None:
        """Build an unbound step form. Sessionless storage returns no prefill."""
        benchmark(_wizard().current_form)


@pytest.mark.django_db(transaction=True)
class TestBenchWizardDispatch:
    """End-to-end wizard step submit through `FormActionDispatch.dispatch`."""

    @pytest.mark.benchmark(group="forms.wizard")
    def test_dispatch_wizard_draft_submit(self, benchmark) -> None:
        backend = form_action_manager.default_backend
        meta = backend.get_meta("bench_dispatch_wizard")
        assert meta is not None
        request = RequestFactory().post(
            "/form/action/", {"_next_form_origin": "/request/one/", "name": "Ada"}
        )
        request.session = SessionStore()

        def run():
            return FormActionDispatch.dispatch(
                backend, request, "bench_dispatch_wizard", meta
            )

        response = run()
        assert response.status_code == 302
        assert response.url == "/request/two/"
        benchmark(run)

    @staticmethod
    def _last_step(**posted: str) -> HttpRequest:
        """Return a POST of the last step with an empty session behind it."""
        data = {"_next_form_origin": "/request/three/", "note": "x", **posted}
        request = RequestFactory().post("/form/action/", data)
        request.session = SessionStore()
        return request

    @pytest.mark.benchmark(group="forms.wizard")
    def test_dispatch_wizard_completion(self, benchmark) -> None:
        """Finish a new run each time, its two stored steps written first."""
        backend = form_action_manager.default_backend
        meta = backend.get_meta("bench_dispatch_wizard")
        assert meta is not None

        def run():
            request = self._last_step()
            storage_id = BenchDispatchWizard(request, {"step": "three"}).storage_id
            draft = WizardDraft.fresh().with_step("one", {"name": ("Ada",)})
            store = SessionFormWizardBackend({})
            store.save(request, storage_id, draft)
            store.save(
                request, storage_id, draft.with_step("two", {"email": ("a@b.co",)})
            )
            return FormActionDispatch.dispatch(
                backend, request, "bench_dispatch_wizard", meta
            )

        response = run()
        assert (response.status_code, response.url) == (302, "/done/")
        benchmark(run)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_dispatch_wizard_outdated_page(self, benchmark) -> None:
        """Turn away a page whose earlier answers are gone."""
        backend = form_action_manager.default_backend
        meta = backend.get_meta("bench_dispatch_wizard")
        assert meta is not None
        request = self._last_step(_next_form_pass=f"{'0' * 32}.{'0' * 32}")

        def run():
            return FormActionDispatch.dispatch(
                backend, request, "bench_dispatch_wizard", meta
            )

        response = run()
        assert (response.status_code, response.url) == (302, "/request/one/")
        benchmark(run)


class TestBenchWizardToken:
    """The token a step page carries, a digest of the answers before it."""

    @pytest.mark.benchmark(group="forms.wizard")
    def test_shown(self, benchmark) -> None:
        request = RequestFactory().get("/wizard/")
        request.session = SessionStore()
        wizard = _BenchWizard(request, {"step": "three"})
        for step in ("one", "two"):
            assert wizard.save_step(step, _STEP)
        assert shown_token(wizard)
        benchmark(shown_token, wizard)


_STEP = {"name": ("x",), "age": ("30",), "day": ("2026-06-11",), "amount": ("9.50",)}


def _draft() -> WizardDraft:
    return WizardDraft(pass_id="bench").with_step("one", _STEP)


class TestBenchCacheWizardBackend:
    """Cache-backed draft persistence, one draft table per visitor."""

    @staticmethod
    def _request() -> types.SimpleNamespace:
        return types.SimpleNamespace(session=_FakeSession(), method="POST")

    @pytest.mark.benchmark(group="forms.wizard")
    def test_save(self, benchmark) -> None:
        backend = CacheFormWizardBackend({})
        request = self._request()
        draft = _draft()

        def run() -> None:
            backend.clear(request, "wiz", draft.pass_id)
            backend.save(request, "wiz", draft)

        benchmark(run)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_load_draft(self, benchmark) -> None:
        backend = CacheFormWizardBackend({})
        request = self._request()
        backend.save(request, "wiz", _draft())
        benchmark(backend.load, request, "wiz")


class TestBenchSessionWizardBackend:
    """Session-backed draft persistence through the shared codec."""

    @staticmethod
    def _request() -> types.SimpleNamespace:
        return types.SimpleNamespace(session={}, method="POST")

    @pytest.mark.benchmark(group="forms.wizard")
    def test_save(self, benchmark) -> None:
        backend = SessionFormWizardBackend({})
        request = self._request()
        draft = _draft()

        def run() -> None:
            request.session.clear()
            backend.save(request, "wiz", draft)

        benchmark(run)

    @pytest.mark.benchmark(group="forms.wizard")
    def test_load_draft(self, benchmark) -> None:
        backend = SessionFormWizardBackend({})
        request = self._request()
        backend.save(request, "wiz", _draft())
        benchmark(backend.load, request, "wiz")
