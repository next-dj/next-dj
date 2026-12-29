from pathlib import Path
from typing import ClassVar

import pytest
from django import forms as django_forms
from django.http import HttpRequest, HttpResponseRedirect

from next.deps.resolver import current_resolver
from next.forms import ActionRegistration, Form, RegistryFormActionBackend
from next.forms.dispatch import FormActionDispatch
from next.forms.manager import form_action_manager
from next.forms.wizard import FormWizard
from tests.forms.actions import SimpleForm
from tests.support import GuardedTenantForm, bound_dependency, build_post_request
from tests.support.caches import spied_store


class BudgetIdentityStep(Form):
    """First budget-wizard step."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=100)


class BudgetScopeStep(Form):
    """Second budget-wizard step."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    scope = django_forms.CharField(max_length=100)


class BudgetExtraStep(Form):
    """Conditional budget-wizard step."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    extra = django_forms.CharField(max_length=100)


class BudgetWizard(FormWizard):
    """Static two-step wizard for storage round-trip budgets."""

    class Meta:
        """Two ordered steps with the default URL parameter."""

        public = True

        steps: ClassVar = [("identity", BudgetIdentityStep), ("scope", BudgetScopeStep)]

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Redirect once the last step validates."""
        return HttpResponseRedirect("/thanks/")


class ConditionalBudgetWizard(FormWizard):
    """Wizard whose step list consults stored data on every evaluation."""

    class Meta:
        """Two declared steps that get_steps can expand."""

        public = True

        steps: ClassVar = [("identity", BudgetIdentityStep), ("scope", BudgetScopeStep)]

    def get_steps(self) -> list:
        """Append an extra step when the first answer asks for it."""
        steps = [("identity", BudgetIdentityStep), ("scope", BudgetScopeStep)]
        if self.get_all_cleaned_data().get("name") == "expand":
            steps.append(("extra", BudgetExtraStep))
        return steps

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Redirect once the last step validates."""
        return HttpResponseRedirect("/thanks/")


def _post_step(client, action: str, step: str, data: dict):
    url = form_action_manager.get_action_url(action)
    payload = {"_next_form_origin": f"/request/{step}/", **data}
    return client.post(url, data=payload, follow=False)


@pytest.mark.django_db(transaction=True)
class TestWizardStorageRoundTripBudgets:
    """Deterministic storage budgets for the wizard dispatch hot paths.

    A failure means a change added a storage round-trip to a wizard POST.
    """

    def test_mid_step_submit_budget(
        self, client_no_csrf, counting_wizard_backend
    ) -> None:
        """A valid mid-wizard step pays one load for the version it follows, one save."""
        resp = _post_step(client_no_csrf, "budget_wizard", "identity", {"name": "Ada"})
        assert resp.status_code == 302
        assert resp.url == "/request/scope/"
        assert counting_wizard_backend.saves == 1
        assert counting_wizard_backend.loads == 1
        assert counting_wizard_backend.clears == 0

    def test_final_step_submit_budget(
        self, client_no_csrf, counting_wizard_backend
    ) -> None:
        """Finalisation pays one load and one clear, and stores nothing."""
        _post_step(client_no_csrf, "budget_wizard", "identity", {"name": "Ada"})
        counting_wizard_backend.reset_counts()
        resp = _post_step(client_no_csrf, "budget_wizard", "scope", {"scope": "ops"})
        assert resp.status_code == 302
        assert resp.url == "/thanks/"
        assert counting_wizard_backend.saves == 0
        # The order check and the revalidation share one load.
        assert counting_wizard_backend.loads == 1
        assert counting_wizard_backend.clears == 1

    def test_invalid_step_rerender_budget(
        self, client_no_csrf, counting_wizard_backend
    ) -> None:
        """An invalid step re-renders without touching wizard storage."""
        resp = _post_step(client_no_csrf, "budget_wizard", "identity", {"name": ""})
        assert resp.status_code == 200
        assert resp["X-Next-Form"] == "invalid"
        assert counting_wizard_backend.saves == 0
        assert counting_wizard_backend.loads == 0
        assert counting_wizard_backend.clears == 0

    def test_conditional_steps_submit_budget(
        self, client_no_csrf, counting_wizard_backend
    ) -> None:
        """A get_steps override that reads storage still pays a single load."""
        resp = _post_step(
            client_no_csrf, "conditional_budget_wizard", "identity", {"name": "expand"}
        )
        assert resp.status_code == 302
        assert resp.url == "/request/scope/"
        assert counting_wizard_backend.saves == 1
        # Exact count today: the write-through after save keeps get_steps off storage.
        assert counting_wizard_backend.loads == 1
        assert counting_wizard_backend.clears == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("action", "data"),
    [
        pytest.param(
            "simple_form", {"name": "Ada", "_next_form_number": "0" * 32}, id="form"
        ),
        pytest.param("budget_wizard", {"scope": "ops"}, id="last-step"),
    ],
)
def test_a_valid_submission_costs_one_claim_and_one_end(
    client_no_csrf, monkeypatch, action: str, data: dict[str, str]
) -> None:
    _post_step(client_no_csrf, "budget_wizard", "identity", {"name": "Ada"})
    calls = spied_store(monkeypatch, "next.form.run.")
    assert _post_step(client_no_csrf, action, "scope", data).status_code < 400
    assert calls == ["add", "set"]


class TestErrorRerenderFileReadBudget:
    """File-read budget for the validation-error re-render path."""

    def test_warm_rerender_reads_no_files(
        self, http_request, tmp_path, monkeypatch
    ) -> None:
        """The first re-render reads the sources, a warm one reads nothing."""
        (tmp_path / "layout.djx").write_text("<html>{% template %}</html>")
        leaf = tmp_path / "leaf"
        leaf.mkdir()
        page_file = leaf / "page.py"
        page_file.write_text("")
        (leaf / "template.djx").write_text(
            "<main>{{ form.name }}{{ form.errors }}</main>"
        )
        backend = form_action_manager.default_backend
        backend.register_action(
            ActionRegistration(
                name="budget_rerender_action",
                file_path=str(page_file),
                scope="page",
                form_class=SimpleForm,
                public=True,
            )
        )

        reads = {"count": 0}
        original_read_text = Path.read_text

        def counting_read_text(self, *args, **kwargs) -> str:
            reads["count"] += 1
            return original_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", counting_read_text)

        request = http_request(method="GET")
        form = SimpleForm(data={"name": ""})
        assert not form.is_valid()
        html = backend.render_invalid_page(
            request, "budget_rerender_action", form, page_file_path=page_file
        )
        assert "<main>" in html
        # The template.djx body and one layout.djx.
        assert reads["count"] == 2

        reads["count"] = 0
        backend.render_invalid_page(
            request, "budget_rerender_action", form, page_file_path=page_file
        )
        assert reads["count"] == 0


class _UnguardedBudgetForm(Form):
    """No permission hooks, so dispatch resolves only get_initial and on_valid."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=50)

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        """Redirect on a valid submission."""
        return HttpResponseRedirect("/")


@pytest.mark.django_db()
class TestPermissionHookResolveBudgets:
    """Deterministic resolve-call budgets for the permission-hook dispatch path.

    A failure means an absent hook costs a resolver call or a provider skips the cache.
    """

    def _dispatch_counting(self, form_class, http_request, monkeypatch):
        calls = {"n": 0}
        held = current_resolver()
        original = held.resolve_dependencies

        def counting(*args, **kwargs) -> object:
            calls["n"] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(held, "resolve_dependencies", counting)
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="budget_hook_action",
                file_path="/fake/myapp/forms.py",
                scope="shared",
                form_class=form_class,
                public=True,
            )
        )
        meta = backend.get_meta("budget_hook_action")
        assert meta is not None
        request = build_post_request(http_request)
        response = FormActionDispatch.dispatch(
            backend, request, "budget_hook_action", meta
        )
        return response, calls["n"]

    def test_unguarded_form_pays_only_get_initial_and_on_valid(
        self, http_request, monkeypatch
    ) -> None:
        """An absent hook adds no third resolve beyond get_initial and on_valid."""
        response, count = self._dispatch_counting(
            _UnguardedBudgetForm, http_request, monkeypatch
        )
        assert response.status_code == 302
        # Exact count today: 2, the get_initial and on_valid resolves only.
        assert count == 2

    def test_guarded_form_resolves_hook_with_shared_provider(
        self, http_request, monkeypatch
    ) -> None:
        """The view hook adds one resolve, the shared provider runs once."""

        def tenant_provider() -> str:
            GuardedTenantForm.resolutions.append("tenant")
            return "acme"

        with bound_dependency("tenant", tenant_provider):
            response, count = self._dispatch_counting(
                GuardedTenantForm, http_request, monkeypatch
            )
        assert response.status_code == 302
        # Exact count today: 3, check_permissions plus get_initial plus on_valid.
        assert count == 3
        # The shared Depends provider resolved once across all three phases.
        assert GuardedTenantForm.resolutions == ["tenant"]
