from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group, User
from django.contrib.sessions.backends.cache import SessionStore
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.test import RequestFactory, override_settings

from next.forms import Form, ModelForm, PermissionOutcome
from next.forms.drafts import CacheFormWizardBackend, SessionFormWizardBackend
from next.forms.manager import form_action_manager
from next.forms.passes import shown_token
from next.forms.registration import registration_diagnostics
from next.forms.wizard import FormWizard, _replace_step_segment, wizard_backend_manager
from next.testing import NextClient
from tests.support.cases.wizards import wizard_site


class IdentityStep(Form):
    """First wizard step capturing a name."""

    name = django_forms.CharField(max_length=100)


class ScopeStep(Form):
    """Second wizard step capturing a scope."""

    scope = django_forms.CharField(max_length=100)


class ApprovalStep(Form):
    """Final wizard step capturing an approver."""

    approver = django_forms.CharField(max_length=100)


class OptionalStep(Form):
    """Conditional wizard step toggled by earlier answers."""

    detail = django_forms.CharField(max_length=100)


class DemoWizard(FormWizard):
    """Three-step wizard storing drafts through the default session backend."""

    class Meta:
        """Three ordered steps with the default URL parameter."""

        steps: ClassVar = [
            ("identity", IdentityStep),
            ("scope", ScopeStep),
            ("approval", ApprovalStep),
        ]
        url_param = "step"

    done_payloads: ClassVar[list] = []

    def done(self, request, cleaned_data) -> HttpResponse:
        """Record the merged cleaned data and return a redirect."""
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/done/")


class CountingStepsWizard(FormWizard):
    """Two-step wizard counting `get_steps` evaluations per instance."""

    class Meta:
        """Two ordered steps with the default URL parameter."""

        steps: ClassVar = [("identity", IdentityStep), ("scope", ScopeStep)]
        url_param = "step"

    def get_steps(self):
        """Count each evaluation and delegate to the declared steps."""
        self.get_steps_calls = getattr(self, "get_steps_calls", 0) + 1
        return super().get_steps()


class FickleWizard(CountingStepsWizard):
    """Wizard that reads an answer by one form and then lists another for it."""

    def get_steps(self):
        """Swap the form of the first step as soon as it reads the answer."""
        answered = bool(self.get_all_cleaned_data())
        [(name, _form_class), *rest] = super().get_steps()
        return [(name, OptionalStep if answered else IdentityStep), *rest]


class PrefillStep(Form):
    """Step with an optional field a hook gives a default."""

    name = django_forms.CharField(max_length=100)
    code = django_forms.CharField(max_length=100, required=False)


class PrefillWizard(FormWizard):
    """Wizard whose `get_form_kwargs` names the `initial` of its first step."""

    class Meta:
        """The step under test, then one that keeps it stored."""

        steps: ClassVar = [("prefill", PrefillStep), ("scope", ScopeStep)]

    initial: ClassVar[dict | None] = {}

    def get_form_kwargs(self, step=None):
        """Return the `initial` the test asks for."""
        return {"initial": self.initial}


def _request(*, path: str = "/wizard/identity/"):
    """Return a POST request with a cache-backed session attached."""
    request = RequestFactory().post(path)
    request.session = SessionStore()
    return request


class TestReplaceStepSegment:
    """`_replace_step_segment` covers empty paths, found segments, and fallback."""

    def test_empty_path_returns_path(self) -> None:
        """An empty path is returned unchanged."""
        assert _replace_step_segment("", "identity", "scope") == ""

    def test_swaps_matching_segment(self) -> None:
        """The segment naming the current step is replaced with the target."""
        result = _replace_step_segment("/request/identity/", "identity", "scope")
        assert result == "/request/scope/"

    def test_falls_back_to_last_nonempty_segment(self) -> None:
        """When the current step is absent, the last real segment is replaced."""
        result = _replace_step_segment("/request/landing/", "identity", "scope")
        assert result == "/request/scope/"

    def test_all_empty_segments_returns_path(self) -> None:
        """A path with no non-empty segments is returned unchanged."""
        assert _replace_step_segment("/", "identity", "scope") == "/"


class TestWizardRegistration:
    """`FormWizard.__init_subclass__` registers wizards as one action."""

    def test_auto_name_is_snake_case_of_class(self) -> None:
        """A wizard registers under the snake_case of its class name."""
        meta = form_action_manager.default_backend.get_meta("demo_wizard")
        assert meta is not None
        assert meta.wizard_class is DemoWizard

    def test_abstract_meta_skips_registration(self) -> None:
        """A wizard with Meta.abstract = True is not registered."""

        class AbstractWizard(FormWizard):
            class Meta:
                abstract = True
                steps: ClassVar = []

        assert form_action_manager.default_backend.get_meta("abstract_wizard") is None

    def test_concrete_subclass_of_abstract_base_registers(self) -> None:
        """A subclass inheriting Meta.abstract from its base still registers."""

        class AbstractFlowWizard(FormWizard):
            class Meta:
                abstract = True
                steps: ClassVar = [("identity", IdentityStep)]

        class ConcreteFlowWizard(AbstractFlowWizard):
            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        backend = form_action_manager.default_backend
        assert backend.get_meta("abstract_flow_wizard") is None
        meta = backend.get_meta("concrete_flow_wizard")
        assert meta is not None
        assert meta.wizard_class is ConcreteFlowWizard

    def test_subclass_redeclaring_abstract_skips_registration(self) -> None:
        """A subclass with its own Meta.abstract = True stays unregistered."""

        class ReabstractedWizard(DemoWizard):
            class Meta:
                abstract = True
                steps: ClassVar = [("identity", IdentityStep)]

        assert (
            form_action_manager.default_backend.get_meta("reabstracted_wizard") is None
        )

    def test_empty_steps_records_wizard_without_steps(self) -> None:
        """A wizard with empty Meta.steps is flagged for the next.forms.E008 check."""

        class SteplessWizard(FormWizard):
            class Meta:
                steps: ClassVar = []

        assert (
            SteplessWizard.__qualname__ in registration_diagnostics.wizard_without_steps
        )

    def test_invalid_scope_skips_registration(self) -> None:
        """A wizard with an invalid Meta.scope is not registered."""

        class BadScopeWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep)]
                scope = "global"

        assert form_action_manager.default_backend.get_meta("bad_scope_wizard") is None

    def test_explicit_shared_scope_registers(self) -> None:
        """A wizard with Meta.scope = 'shared' registers under that scope."""

        class SharedScopeWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep)]
                scope = "shared"

        meta = form_action_manager.default_backend.get_meta("shared_scope_wizard")
        assert meta is not None
        assert meta.scope == "shared"

    def test_diagnostics_clear_empties_wizard_list(self) -> None:
        """`registration_diagnostics.clear` drops accumulated registration state."""
        snapshot = registration_diagnostics.snapshot()
        registration_diagnostics.clear()
        assert registration_diagnostics.wizard_without_steps == []
        registration_diagnostics.restore(snapshot)

    def test_a_wizard_of_a_module_without_a_file_serves_no_action(self) -> None:
        """A wizard naming a module no import holds has no owner and registers nothing."""
        body = {"__module__": "next_dj_virtual_module"}

        with pytest.warns(RuntimeWarning, match="'VirtualWizard'"):
            type("VirtualWizard", (FormWizard,), body)

        assert form_action_manager.default_backend.get_meta("virtual_wizard") is None

    def test_outside_base_dir_records_warning(self, settings, tmp_path) -> None:
        """A wizard outside BASE_DIR is flagged by next.forms.W001, not registered."""
        settings.BASE_DIR = tmp_path / "project_root"
        outside = tmp_path / "outside"
        outside.mkdir()
        fake_path = str(outside / "wizards.py")
        Path(fake_path).write_text("")

        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class OutsideWizard(FormWizard):
                class Meta:
                    steps: ClassVar = [("identity", IdentityStep)]

        assert any(
            "OutsideWizard" in name
            for name, _ in registration_diagnostics.outside_base_dir
        )
        assert form_action_manager.default_backend.get_meta("outside_wizard") is None


class TestWizardStepIntrospection:
    """Where a wizard is in its step order, read without touching storage."""

    def test_step_names_in_declaration_order(self) -> None:
        """`step_names` returns names in the order steps were declared."""
        wizard = DemoWizard(_request())
        assert wizard.step_names() == ["identity", "scope", "approval"]

    def test_current_step_defaults_to_first(self) -> None:
        """With no URL kwarg, the current step is the first step."""
        wizard = DemoWizard(_request())
        assert wizard.current_step() == "identity"

    def test_current_step_reads_url_kwarg(self) -> None:
        """A valid url_param kwarg selects the matching step."""
        wizard = DemoWizard(_request(), url_kwargs={"step": "scope"})
        assert wizard.current_step() == "scope"

    def test_current_step_invalid_kwarg_falls_back_to_first(self) -> None:
        """An unknown step value falls back to the first step."""
        wizard = DemoWizard(_request(), url_kwargs={"step": "ghost"})
        assert wizard.current_step() == "identity"

    def test_current_step_non_string_kwarg_falls_back(self) -> None:
        """A non-string step value falls back to the first step."""
        wizard = DemoWizard(_request(), url_kwargs={"step": 7})
        assert wizard.current_step() == "identity"

    def test_current_step_mismatched_kwarg_name_raises(self) -> None:
        """Captured kwargs without the url_param key name the misconfiguration."""
        wizard = DemoWizard(_request(), url_kwargs={"stage": "scope"})
        with pytest.raises(ImproperlyConfigured, match=r"'step'.*'stage'") as excinfo:
            wizard.current_step()
        assert "Meta.url_param" in str(excinfo.value)
        assert "[step]" in str(excinfo.value)

    def test_current_step_matches_int_coerced_kwarg(self) -> None:
        """A url kwarg coerced to int still resolves to its string step name."""

        class NumericStepWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("1", IdentityStep), ("2", ScopeStep)]

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponseRedirect("/done/")

        wizard = NumericStepWizard(_request(), url_kwargs={"step": 2})
        assert wizard.current_step() == "2"

    def test_is_first_on_first_step(self) -> None:
        """`is_first` is True on the first step and False elsewhere."""
        assert DemoWizard(_request()).is_first() is True
        assert DemoWizard(_request(), url_kwargs={"step": "scope"}).is_first() is False

    def test_is_last_on_last_step(self) -> None:
        """`is_last` is True only on the last step."""
        assert DemoWizard(_request()).is_last() is False
        assert DemoWizard(_request(), url_kwargs={"step": "approval"}).is_last() is True

    def test_next_step_advances(self) -> None:
        """`next_step` returns the following step name."""
        wizard = DemoWizard(_request())
        assert wizard.next_step("identity") == "scope"
        assert wizard.next_step("scope") == "approval"

    def test_next_step_on_last_returns_none(self) -> None:
        """`next_step` returns None past the last step."""
        wizard = DemoWizard(_request())
        assert wizard.next_step("approval") is None

    def test_next_step_unknown_returns_none(self) -> None:
        """`next_step` returns None for an unknown step."""
        wizard = DemoWizard(_request())
        assert wizard.next_step("ghost") is None

    def test_next_step_defaults_to_current(self) -> None:
        """`next_step` with no argument advances from the current step."""
        wizard = DemoWizard(_request(), url_kwargs={"step": "scope"})
        assert wizard.next_step() == "approval"


class TestWizardGoto:
    """`goto` rewrites the page path segment for a target step."""

    def test_goto_swaps_current_segment(self) -> None:
        """`goto` rewrites the current-step segment to the target step."""
        wizard = DemoWizard(
            _request(), url_kwargs={"step": "identity"}, base_path="/request/identity/"
        )
        assert wizard.goto("scope") == "/request/scope/"

    def test_goto_falls_back_when_current_absent_from_path(self) -> None:
        """`goto` rewrites the last segment when the current step is absent."""
        wizard = DemoWizard(
            _request(), url_kwargs={"step": "identity"}, base_path="/request/landing/"
        )
        assert wizard.goto("scope") == "/request/scope/"


class TestWizardStorageInteraction:
    """What the wizard writes to storage and reads back out of it."""

    def test_save_step_then_get_all_cleaned_data_merges(self) -> None:
        """Saved steps revalidate into a single cleaned-data mapping."""
        wizard = DemoWizard(_request())
        assert wizard.save_step("identity", {"name": ("Ada",)}) is True
        wizard.save_step("scope", {"scope": ("ops",)})
        assert wizard.get_all_cleaned_data() == {"name": "Ada", "scope": "ops"}

    def test_get_cleaned_data_for_step_returns_step_data(self) -> None:
        """`get_cleaned_data_for_step` returns one step's revalidated mapping."""
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        assert wizard.get_cleaned_data_for_step("identity") == {"name": "Ada"}

    def test_get_cleaned_data_for_step_missing_returns_none(self) -> None:
        """`get_cleaned_data_for_step` returns None for an unstored step."""
        assert DemoWizard(_request()).get_cleaned_data_for_step("identity") is None

    def test_get_cleaned_data_for_an_invalid_step_is_none(self) -> None:
        """Stored data that no longer validates reads as no data."""
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("x" * 200,)})
        assert wizard.get_cleaned_data_for_step("identity") is None

    def test_get_cleaned_data_for_step_returns_copy(self) -> None:
        """Mutating the returned mapping never leaks into the memo."""
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        first = wizard.get_cleaned_data_for_step("identity")
        first["name"] = "mutated"
        assert wizard.get_cleaned_data_for_step("identity") == {"name": "Ada"}

    def test_completed_steps_lists_saved_steps(self) -> None:
        """`completed_steps` reports the saved step names in order."""
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        assert wizard.completed_steps() == ["identity"]

    def test_first_incomplete_step_stops_at_before(self) -> None:
        """A step whose earlier steps are stored has no gap before it."""
        wizard = DemoWizard(_request())
        assert wizard.first_incomplete_step(before="identity") is None
        assert wizard.first_incomplete_step(before="scope") == "identity"
        wizard.save_step("identity", {"name": ("Ada",)})
        assert wizard.first_incomplete_step(before="scope") is None
        assert wizard.first_incomplete_step() == "scope"

    def test_each_save_moves_the_version(self) -> None:
        """Every stored step is the next version of the same run."""
        wizard = DemoWizard(_request())
        run = wizard.draft.pass_id
        wizard.save_step("identity", {"name": ("Ada",)})
        wizard.save_step("identity", {"name": ("Bo",)})
        assert (wizard.draft.pass_id, wizard.draft.version) == (run, 2)
        assert wizard.completed_steps() == ["identity"]

    def test_a_draft_another_request_moved_is_read_again(self) -> None:
        """A save over a stale version reloads and keeps the other write."""
        request = _request()
        stale = DemoWizard(request)
        assert stale.draft.version == 0
        moved = stale.draft.with_step("scope", {"scope": ("ops",)})
        assert wizard_backend_manager.get().save(request, stale.storage_id, moved)
        assert stale.save_step("identity", {"name": ("Ada",)}) is True
        assert stale.completed_steps() == ["scope", "identity"]

    def test_a_save_that_keeps_losing_gives_up(self) -> None:
        """A backend that refuses every write answers False after the attempts."""
        wizard = DemoWizard(_request())
        with patch.object(wizard._backend, "save", return_value=False) as save:
            assert wizard.save_step("identity", {"name": ("Ada",)}) is False
        assert save.call_count == 3
        assert wizard.completed_steps() == []

    def test_clear_storage_drops_saved_steps(self) -> None:
        """`clear_storage` removes every saved step and starts a new run."""
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        run = wizard.draft.pass_id
        wizard.clear_storage()
        assert wizard.get_all_cleaned_data() == {}
        assert wizard.completed_steps() == []
        assert wizard.draft.pass_id != run

    def test_clear_storage_of_another_run_keeps_the_draft(self) -> None:
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        run = wizard.draft.pass_id
        wizard.clear_storage("another")
        assert (wizard.draft.pass_id, wizard.completed_steps()) == (run, ["identity"])
        assert DemoWizard(wizard.request).draft.pass_id == run
        wizard.clear_storage(run)
        assert wizard.completed_steps() == []

    def test_wizard_id_and_url_param_defaults(self) -> None:
        """The wizard exposes its derived id and URL parameter."""
        wizard = DemoWizard(_request())
        assert wizard.url_param == "step"
        assert wizard.wizard_id == "demo_wizard"
        assert wizard.storage_id.endswith(":demo_wizard")
        assert wizard.storage_id != wizard.wizard_id


def _hold(wizard: FormWizard, step: str, data: dict) -> None:
    form = wizard.step_form_class(step)(data)
    assert form.is_valid()
    wizard.hold_step(step, form)


class TestWizardHeldStep:
    """The step a request holds counts as data for every read, never for storage."""

    def test_every_read_sees_the_held_step(self) -> None:
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        _hold(wizard, "scope", {"scope": "ops"})
        assert wizard.get_cleaned_data_for_step("scope") == {"scope": "ops"}
        assert wizard.get_all_cleaned_data() == {"name": "Ada", "scope": "ops"}
        assert wizard.completed_steps() == ["identity", "scope"]
        assert wizard.first_incomplete_step() == "approval"
        assert list(wizard.draft.steps) == ["identity"]

    def test_the_held_step_wins_over_its_stored_data(self) -> None:
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        _hold(wizard, "identity", {"name": "Bo"})
        assert wizard.get_cleaned_data_for_step("identity") == {"name": "Bo"}
        assert wizard.completed_steps() == ["identity"]

    def test_get_steps_reads_the_held_step_afresh(self) -> None:
        class HeldConditionalWizard(CountingStepsWizard):
            def get_steps(self):
                steps = super().get_steps()
                if self.get_all_cleaned_data().get("name") == "needs-detail":
                    steps.insert(1, ("optional", OptionalStep))
                return steps

        wizard = HeldConditionalWizard(_request())
        assert wizard.step_names() == ["identity", "scope"]
        _hold(wizard, "identity", {"name": "needs-detail"})
        assert wizard.step_names() == ["identity", "optional", "scope"]
        assert wizard.get_steps_calls == 2

    @pytest.mark.parametrize(
        ("saved", "data", "calls"),
        [
            pytest.param("identity", {"name": ("Ada",)}, 2, id="held-step"),
            pytest.param("scope", {"scope": ("ops",)}, 3, id="another-step"),
        ],
    )
    def test_only_storing_the_held_step_keeps_the_step_list(
        self, saved: str, data: dict, calls: int
    ) -> None:
        wizard = CountingStepsWizard(_request())
        _hold(wizard, "identity", {"name": "Ada"})
        wizard.step_names()
        assert wizard.save_step(saved, data)
        wizard.step_names()
        assert wizard.get_steps_calls == calls
        assert list(wizard.draft.steps) == [saved]

    def test_a_forgotten_step_leaves_storage_alone(self) -> None:
        wizard = DemoWizard(_request())
        wizard.save_step("identity", {"name": ("Ada",)})
        _hold(wizard, "scope", {"scope": "ops"})
        wizard.forget_held_step()
        assert wizard.get_cleaned_data_for_step("scope") is None
        assert wizard.completed_steps() == ["identity"]
        assert wizard.first_incomplete_step() == "scope"


class TestWizardRequestLoadMemo:
    """Per-request load memo shared by sibling instances."""

    def test_sibling_instances_share_one_backend_load(self) -> None:
        """Two instances bound to one request pay a single backend load."""
        request = _request()
        first = DemoWizard(request)
        second = DemoWizard(request)
        with patch.object(
            first._backend, "load", wraps=first._backend.load
        ) as load_mock:
            first.completed_steps()
            second.completed_steps()
        assert load_mock.call_count == 1

    def test_save_after_load_skips_the_reload(self) -> None:
        """A save after a load holds the new draft without a reload."""
        wizard = DemoWizard(_request())
        wizard.completed_steps()
        with patch.object(
            wizard._backend, "load", wraps=wizard._backend.load
        ) as load_mock:
            wizard.save_step("identity", {"name": ("Ada",)})
            assert wizard.get_cleaned_data_for_step("identity") == {"name": "Ada"}
        assert load_mock.call_count == 0

    def test_save_reaches_a_fresh_sibling(self) -> None:
        """A save is what a sibling built after it reads."""
        request = _request()
        DemoWizard(request).save_step("identity", {"name": ("Ada",)})
        assert DemoWizard(request).get_cleaned_data_for_step("identity") == {
            "name": "Ada"
        }

    def test_clear_storage_reaches_a_fresh_sibling(self) -> None:
        """`clear_storage` leaves a sibling reading an empty draft."""
        request = _request()
        wizard = DemoWizard(request)
        wizard.save_step("identity", {"name": ("Ada",)})
        wizard.clear_storage()
        assert DemoWizard(request).completed_steps() == []


class TestWizardStorageScopeIsolation:
    """Same-named wizards from different modules use distinct storage buckets."""

    def _make_wizard(self, fake_path: str) -> type[FormWizard]:
        with patch("next.forms.base._module_file_of", return_value=fake_path):

            class CheckoutWizard(FormWizard):
                class Meta:
                    """Open to everyone on purpose."""

                    public = True
                    steps: ClassVar = [("identity", IdentityStep)]

                def done(self, request, cleaned_data) -> HttpResponse:
                    return HttpResponse("ok")

        return CheckoutWizard

    def _two_same_named_wizards(
        self, base_dir: Path
    ) -> tuple[type[FormWizard], type[FormWizard]]:
        paths = []
        for app in ("appone", "apptwo"):
            app_dir = base_dir / app
            app_dir.mkdir()
            (app_dir / "__init__.py").write_text("")
            wizards_file = app_dir / "wizards.py"
            wizards_file.write_text("")
            paths.append(str(wizards_file))
        return self._make_wizard(paths[0]), self._make_wizard(paths[1])

    def test_same_named_wizards_do_not_share_drafts(self, settings, tmp_path) -> None:
        """Equally named wizards in one session keep separate stored steps."""
        settings.BASE_DIR = tmp_path
        first_cls, second_cls = self._two_same_named_wizards(tmp_path)
        request = _request()
        first = first_cls(request)
        first.save_step("identity", {"name": ("Ada",)})
        second = second_cls(request)
        assert first.wizard_id == second.wizard_id == "checkout_wizard"
        assert first.storage_id != second.storage_id
        assert second.completed_steps() == []

    def test_clear_storage_does_not_wipe_other_wizard(self, settings, tmp_path) -> None:
        """`clear_storage` on one wizard leaves the same-named wizard's draft alone."""
        settings.BASE_DIR = tmp_path
        first_cls, second_cls = self._two_same_named_wizards(tmp_path)
        request = _request()
        first_cls(request).save_step("identity", {"name": ("Ada",)})
        second_cls(request).clear_storage()
        assert first_cls(request).get_all_cleaned_data() == {"name": "Ada"}

    def test_page_scope_wizard_storage_scope_is_page_path(
        self, settings, tmp_path
    ) -> None:
        """A page-scoped wizard keys its storage by the path under BASE_DIR."""
        settings.BASE_DIR = tmp_path
        page_dir = tmp_path / "shop"
        page_dir.mkdir()
        page_file = page_dir / "page.py"
        page_file.write_text("")
        wizard_cls = self._make_wizard(str(page_file))
        assert wizard_cls.__dict__["_storage_scope_key"] == ":shop/page.py"

    def test_unregistered_wizard_falls_back_to_module_scope(self) -> None:
        """An unregistered wizard derives its storage scope from its module."""

        class GhostWizard(FormWizard):
            class Meta:
                abstract = True
                steps: ClassVar = [("identity", IdentityStep)]

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        assert "_storage_scope_key" not in GhostWizard.__dict__
        request = _request()
        wizard = GhostWizard(request)
        assert wizard.storage_id.endswith(":ghost_wizard")
        wizard.save_step("identity", {"name": ("Ada",)})
        assert GhostWizard(request).get_all_cleaned_data() == {"name": "Ada"}


class TestWizardFormResolution:
    """Resolving a step name to its form class and bound instance."""

    def test_step_form_class_resolves_by_name(self) -> None:
        """`step_form_class` resolves the form class registered for a step."""
        wizard = DemoWizard(_request())
        assert wizard.step_form_class("scope") is ScopeStep

    def test_step_form_class_defaults_to_current(self) -> None:
        """`step_form_class` with no argument uses the current step."""
        wizard = DemoWizard(_request(), url_kwargs={"step": "scope"})
        assert wizard.step_form_class() is ScopeStep

    def test_current_form_is_unbound_instance(self) -> None:
        """`current_form` returns an unbound instance of the step form."""
        wizard = DemoWizard(_request())
        form = wizard.current_form()
        assert isinstance(form, IdentityStep)
        assert form.is_bound is False

    def test_current_form_prefills_from_storage(self) -> None:
        """`current_form` prefills initial values from previously saved data."""
        request = _request()
        wizard = DemoWizard(request)
        wizard.save_step("identity", {"name": ("Ada",)})
        form = DemoWizard(request).current_form()
        assert form.initial == {"name": "Ada"}

    @pytest.mark.parametrize(
        ("initial", "stored", "expected"),
        [
            pytest.param({}, "c1", "c1", id="empty-initial"),
            pytest.param(None, "c1", "c1", id="none-initial"),
            pytest.param({"code": "x"}, "c1", "c1", id="stored-answer-wins"),
            pytest.param({"code": "x"}, "", "", id="erased-answer-stays-erased"),
            pytest.param({"code": "x"}, None, "x", id="default-of-an-unsaved-step"),
        ],
    )
    def test_a_stored_answer_wins_over_the_initial_of_a_hook(
        self, monkeypatch, initial: dict | None, stored: str | None, expected: str
    ) -> None:
        monkeypatch.setattr(PrefillWizard, "initial", initial)
        request = _request()
        if stored is not None:
            answers = {"name": ("Ada",), "code": (stored,)}
            assert PrefillWizard(request).save_step("prefill", answers)
        form = PrefillWizard(request).current_form()
        assert form.is_bound is False
        assert form["code"].value() == expected
        assert form["name"].value() == (None if stored is None else "Ada")

    def test_a_stored_step_that_fails_now_shows_what_was_typed(self) -> None:
        request = _request()
        DemoWizard(request).save_step("identity", {"name": ("x" * 200,)})
        form = DemoWizard(request).current_form()
        assert form.is_bound is True
        assert form["name"].value() == "x" * 200
        assert list(form.errors) == ["name"]

    def test_a_stored_step_is_validated_once_to_show_it(self, monkeypatch) -> None:
        request = _request()
        DemoWizard(request).save_step("identity", {"name": ("x" * 200,)})
        cleaned: list[IdentityStep] = []

        def clean(form: IdentityStep) -> None:
            cleaned.append(form)

        monkeypatch.setattr(IdentityStep, "clean", clean)
        assert DemoWizard(request).current_form().errors
        assert len(cleaned) == 1

    def test_a_wizard_without_steps_shows_no_form(self) -> None:

        class EmptyWizard(FormWizard):
            class Meta:
                steps: ClassVar = []

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        wizard = EmptyWizard(_request())
        assert wizard.current_form() is None
        assert shown_token(wizard) is None

    def test_template_namespace_exposes_form_and_wizard(self) -> None:
        """`template_namespace` carries the current form and the wizard."""
        wizard = DemoWizard(_request())
        namespace = wizard.template_namespace()
        assert isinstance(namespace.form, IdentityStep)
        assert namespace.wizard is wizard


class TestWizardStepCache:
    """Step lookups reuse one `get_steps` evaluation until stored data changes."""

    def test_repeated_lookups_call_get_steps_once(self) -> None:
        """`step_names`, `is_first`, `is_last` and `step_form_class` share a pass."""
        wizard = CountingStepsWizard(_request())
        wizard.step_names()
        wizard.is_first()
        wizard.is_last()
        assert wizard.step_form_class("scope") is ScopeStep
        assert wizard.get_steps_calls == 1

    def test_save_step_invalidates_step_cache(self) -> None:
        """`save_step` drops the cache so conditional steps see fresh data."""
        wizard = CountingStepsWizard(_request())
        wizard.step_names()
        wizard.save_step("identity", {"name": ("x",)})
        wizard.step_names()
        assert wizard.get_steps_calls == 2

    def test_clear_storage_invalidates_step_cache(self) -> None:
        """`clear_storage` drops the cache alongside the stored data."""
        wizard = CountingStepsWizard(_request())
        wizard.step_names()
        wizard.clear_storage()
        wizard.step_names()
        assert wizard.get_steps_calls == 2

    def test_a_list_that_never_settles_ends(self) -> None:
        """A step whose own answer swaps its form class is asked once per answer."""
        wizard = FickleWizard(_request())
        wizard.save_step("identity", {"name": ("x",)})
        assert wizard.step_form_class("identity") in {IdentityStep, OptionalStep}
        assert wizard.get_steps_calls == 2

    def test_step_form_class_reuses_cached_mapping(self) -> None:
        """Repeated `step_form_class` lookups reuse one cached mapping."""
        wizard = CountingStepsWizard(_request())
        assert wizard.step_form_class("identity") is IdentityStep
        assert wizard.step_form_class("scope") is ScopeStep
        assert wizard.get_steps_calls == 1


class TestWizardHooks:
    """`get_steps` and `get_form_kwargs` override hooks."""

    def test_get_steps_default_returns_static_steps(self) -> None:
        """The default `get_steps` returns the declared steps."""
        wizard = DemoWizard(_request())
        assert [name for name, _ in wizard.get_steps()] == [
            "identity",
            "scope",
            "approval",
        ]

    def test_get_steps_override_adds_conditional_step(self) -> None:
        """A `get_steps` override can insert a conditional step."""

        class ConditionalWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep), ("scope", ScopeStep)]

            def get_steps(self):
                base = [("identity", IdentityStep), ("scope", ScopeStep)]
                if self.get_all_cleaned_data().get("name") == "needs-detail":
                    base.insert(1, ("optional", OptionalStep))
                return base

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        request = _request()
        plain = ConditionalWizard(request)
        assert plain.step_names() == ["identity", "scope"]

        plain.save_step("identity", {"name": ("needs-detail",)})
        expanded = ConditionalWizard(request)
        assert expanded.step_names() == ["identity", "optional", "scope"]

    def test_done_data_skips_a_step_an_edited_answer_dropped(self) -> None:
        """A draft of a step `get_steps` no longer lists stays out of `done`."""

        class ConditionalWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep), ("scope", ScopeStep)]

            def get_steps(self):
                base = [("identity", IdentityStep), ("scope", ScopeStep)]
                if self.get_all_cleaned_data().get("name") == "needs-detail":
                    base.insert(1, ("optional", OptionalStep))
                return base

        request = _request()
        wizard = ConditionalWizard(request)
        wizard.save_step("identity", {"name": ("needs-detail",)})
        wizard.save_step("optional", {"detail": ("stale",)})
        wizard.save_step("identity", {"name": ("plain",)})
        assert ConditionalWizard(request).get_all_cleaned_data() == {"name": "plain"}

    def test_each_url_keeps_its_own_draft_whatever_the_step(self) -> None:
        """Two orders keep two drafts, and the step kwarg names none of them."""
        request = _request()
        first = DemoWizard(request, url_kwargs={"order": 1, "step": "identity"})
        first.save_step("identity", {"name": ("Ada",)})
        same = DemoWizard(request, url_kwargs={"order": "1", "step": "scope"})
        other = DemoWizard(request, url_kwargs={"order": 2, "step": "identity"})
        assert same.get_all_cleaned_data() == {"name": "Ada"}
        assert other.get_all_cleaned_data() == {}
        assert DemoWizard(request).storage_id not in {
            first.storage_id,
            other.storage_id,
        }

    def test_get_form_kwargs_default_is_empty(self) -> None:
        """The default `get_form_kwargs` returns an empty mapping."""
        assert DemoWizard(_request()).get_form_kwargs("identity") == {}

    def test_get_form_kwargs_override_feeds_current_form(self) -> None:
        """A `get_form_kwargs` override flows into the constructed step form."""

        class PrefixField(Form):
            label = django_forms.CharField(max_length=50)

        class KwargsWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("only", PrefixField)]

            def get_form_kwargs(self, step=None):
                return {"prefix": "wiz"}

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        form = KwargsWizard(_request()).current_form()
        assert form.prefix == "wiz"

    def test_current_form_passes_step_to_get_form_kwargs(self) -> None:
        """`current_form` feeds the current step name into `get_form_kwargs`."""

        class StepEchoWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep), ("scope", ScopeStep)]

            seen_steps: ClassVar[list] = []

            def get_form_kwargs(self, step=None):
                type(self).seen_steps.append(step)
                return {}

            def done(self, request, cleaned_data) -> HttpResponse:
                return HttpResponse("ok")

        StepEchoWizard.seen_steps.clear()
        StepEchoWizard(_request(), url_kwargs={"step": "scope"}).current_form()
        assert StepEchoWizard.seen_steps == ["scope"]


class TestWizardDoneContract:
    """The base `done` raises until a subclass overrides it."""

    def test_base_done_raises_not_implemented(self) -> None:
        """`FormWizard.done` is abstract and raises NotImplementedError."""

        class NoDoneWizard(FormWizard):
            class Meta:
                steps: ClassVar = [("identity", IdentityStep)]

        wizard = NoDoneWizard(_request())
        with pytest.raises(NotImplementedError, match="must implement done"):
            wizard.done(_request(), {})

    def test_base_path_defaults_to_request_path(self) -> None:
        """With no explicit base_path, the wizard uses the request path."""
        request = _request(path="/wizard/identity/")
        wizard = DemoWizard(request)
        assert wizard.base_path == "/wizard/identity/"

    def test_default_base_path_is_percent_encoded(self) -> None:
        """A `?` in a segment stays encoded, so a step URL keeps it in the path."""
        wizard = DemoWizard(_request(path="/wizard/a%3Fb/identity/"))
        assert wizard.base_path == "/wizard/a%3Fb/identity/"


class TestWizardBackendSelection:
    """The shared manager serves the backend named by `FORM_WIZARD_BACKEND`."""

    def test_default_setting_yields_the_session_backend(self) -> None:
        """The bundled default resolves to session-backed draft storage."""
        assert isinstance(wizard_backend_manager.get(), SessionFormWizardBackend)

    def test_configured_backend_replaces_the_default(self) -> None:
        """A reloaded config swaps the backend the manager hands out."""
        config = {
            "BACKEND": "next.forms.CacheFormWizardBackend",
            "OPTIONS": {"CACHE_ALIAS": "alt"},
        }
        with override_settings(NEXT_FRAMEWORK={"FORM_WIZARD_BACKEND": config}):
            backend = wizard_backend_manager.get()

        assert isinstance(backend, CacheFormWizardBackend)
        assert backend.cache_alias == "alt"

    def test_backend_without_a_dotted_path_is_refused(self) -> None:
        """A BACKEND that is not a dotted path raises instead of a bare KeyError."""
        with (
            override_settings(
                NEXT_FRAMEWORK={"FORM_WIZARD_BACKEND": {"BACKEND": None}}
            ),
            pytest.raises(ImproperlyConfigured, match="under BACKEND"),
        ):
            wizard_backend_manager.get()

    def test_backend_outside_the_family_is_refused(self) -> None:
        """A class that is no `FormWizardBackend` never reaches wizard storage."""
        config = {"BACKEND": "next.forms.RegistryFormActionBackend"}
        with (
            override_settings(NEXT_FRAMEWORK={"FORM_WIZARD_BACKEND": config}),
            pytest.raises(
                ImproperlyConfigured, match="not a subclass of FormWizardBackend"
            ),
        ):
            wizard_backend_manager.get()


def _body(response) -> bytes:
    if response.streaming:
        return b"".join(response.streaming_content)
    return response.content


@pytest.mark.django_db()
class TestWizardOnASharedPage:
    """A page a shared cache may keep turns private once it shows stored answers."""

    @pytest.mark.parametrize(
        "backend",
        [
            pytest.param("next.forms.CacheFormWizardBackend", id="cache"),
            pytest.param("tests.support.wizard.KeyedWizardBackend", id="own"),
        ],
    )
    @pytest.mark.parametrize(
        ("action", "address"),
        [
            pytest.param("open_wizard", "/open/city/", id="page"),
            pytest.param("late_wizard", "/late/city/", id="streamed-component"),
        ],
    )
    def test_stored_answers_stay_out_of_a_shared_cache(
        self, tmp_path, backend: str, action: str, address: str
    ) -> None:
        entry = {"BACKEND": backend, "OPTIONS": {}}
        with wizard_site(tmp_path, FORM_WIZARD_BACKEND=entry):
            client = NextClient()
            saved = client.post_action(action, {"city": "Riga"}, origin=address)
            assert saved.status_code == 302
            page = client.get(address)
            assert b"Riga" in _body(page)
        assert "private" in page["Cache-Control"]
        assert "public" not in page["Cache-Control"]

    def test_a_page_with_nothing_stored_stays_shared_and_names_no_run(
        self, tmp_path
    ) -> None:
        entry = {"BACKEND": "next.forms.CacheFormWizardBackend", "OPTIONS": {}}
        with wizard_site(tmp_path, FORM_WIZARD_BACKEND=entry):
            page = NextClient().get("/open/city/")
        assert "public" in page["Cache-Control"]
        assert b'name="city"' in page.content
        assert b"_next_form_pass" not in page.content
        assert b'name="_next_form_number" value=""' in page.content

    @pytest.mark.parametrize("address", ["/open/city/", "/late/city/"])
    def test_a_page_the_session_keeps_private_names_its_run(
        self, tmp_path, address: str
    ) -> None:
        with wizard_site(tmp_path):
            page = NextClient().get(address)
            shown = _body(page)
        assert "public" not in page["Cache-Control"]
        assert b"_next_form_pass" in shown
        assert b"_next_form_number" not in shown


class PermStep(Form):
    """Step form for the dynamically guarded wizard."""

    name = django_forms.CharField(max_length=100)


class PermGuardedWizard(FormWizard):
    """Wizard whose check_permissions denies anonymous users per step POST."""

    class Meta:
        """One step routed through the wizard backend."""

        public = True
        steps: ClassVar = [("identity", PermStep)]

    @classmethod
    def check_permissions(cls, request: HttpRequest) -> PermissionOutcome:
        """Deny anonymous users, allow authenticated ones."""
        return not request.user.is_anonymous

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        """Finalise with a redirect once the only step validates."""
        return HttpResponseRedirect("/thanks/")


class RedirectGuardedWizard(FormWizard):
    """Wizard whose check_permissions short-circuits with a redirect response."""

    class Meta:
        """One step routed through the wizard backend."""

        public = True
        steps: ClassVar = [("identity", PermStep)]

    @classmethod
    def check_permissions(cls, request: HttpRequest) -> PermissionOutcome:
        """Send anonymous users to a paywall instead of denying outright."""
        if request.user.is_anonymous:
            return HttpResponseRedirect("/paywall/")
        return None

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        """Finalise with a redirect once the only step validates."""
        return HttpResponseRedirect("/thanks/")


@pytest.mark.django_db()
class TestWizardDynamicPermissionHook:
    """A FormWizard check_permissions override gates every step POST."""

    def _post(self, client, action: str = "perm_guarded_wizard") -> HttpResponse:
        url = form_action_manager.get_action_url(action)
        return client.post(
            url,
            data={"_next_form_origin": "/request/identity/", "name": "Ada"},
            follow=False,
        )

    def test_anonymous_step_post_is_denied(self, client_no_csrf) -> None:
        assert PermGuardedWizard._has_check_permissions is True
        resp = self._post(client_no_csrf)
        assert resp.status_code == 403

    def test_authenticated_step_post_advances(self, client_no_csrf) -> None:
        client_no_csrf.force_login(User.objects.create_user("eve", password="pw"))
        resp = self._post(client_no_csrf)
        assert resp.status_code == 302
        assert resp.url == "/thanks/"

    def test_redirect_outcome_short_circuits_the_step(self, client_no_csrf) -> None:
        resp = self._post(client_no_csrf, "redirect_guarded_wizard")
        assert resp.status_code == 302
        assert resp.url == "/paywall/"


class ObjectGuardedStep(ModelForm):
    """Step ModelForm whose object hook gates the bound instance by name."""

    class Meta:
        """Bind to Group, edit only its name."""

        model = Group
        fields: ClassVar[list[str]] = ["name"]

    def has_object_permission(self, request: HttpRequest) -> PermissionOutcome:
        """Allow only the owner's submission, deny everyone else."""
        return self.data.get("name") == "owner"


class ObjectGuardedStepWizard(FormWizard):
    """One-step wizard whose step form carries an object-level permission hook."""

    class Meta:
        """A single step bound to the object-guarded ModelForm."""

        public = True
        steps: ClassVar = [("identity", ObjectGuardedStep)]

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        """Finalise with a redirect once the only step validates."""
        return HttpResponseRedirect("/thanks/")


class RedirectObjectGuardedStep(ModelForm):
    """Step ModelForm whose object hook short-circuits with a redirect response."""

    class Meta:
        """Bind to Group, edit only its name."""

        model = Group
        fields: ClassVar[list[str]] = ["name"]

    def has_object_permission(self, request: HttpRequest) -> PermissionOutcome:
        """Send non-owner submissions to a paywall instead of denying outright."""
        if self.data.get("name") == "owner":
            return None
        return HttpResponseRedirect("/paywall/")


class RedirectObjectGuardedStepWizard(FormWizard):
    """One-step wizard whose step form redirects through its object hook."""

    class Meta:
        """A single step bound to the redirect-guarded ModelForm."""

        public = True
        steps: ClassVar = [("identity", RedirectObjectGuardedStep)]

    def done(self, request, cleaned_data) -> HttpResponseRedirect:
        """Finalise with a redirect once the only step validates."""
        return HttpResponseRedirect("/thanks/")


@pytest.mark.django_db()
class TestWizardStepObjectPermissionHook:
    """A wizard step ModelForm has_object_permission gates the step POST."""

    def _post(
        self, client, name: str, action: str = "object_guarded_step_wizard"
    ) -> HttpResponse:
        url = form_action_manager.get_action_url(action)
        return client.post(
            url,
            data={"_next_form_origin": "/request/identity/", "name": name},
            follow=False,
        )

    def test_denying_step_object_hook_returns_403(self, client_no_csrf) -> None:
        assert ObjectGuardedStep._has_object_permission is True
        resp = self._post(client_no_csrf, "stranger")
        assert resp.status_code == 403

    def test_allowing_step_object_hook_proceeds(self, client_no_csrf) -> None:
        assert ObjectGuardedStep._has_object_permission is True
        resp = self._post(client_no_csrf, "owner")
        assert resp.status_code == 302
        assert resp.url == "/thanks/"

    def test_redirect_outcome_short_circuits_the_step(self, client_no_csrf) -> None:
        resp = self._post(
            client_no_csrf, "stranger", "redirect_object_guarded_step_wizard"
        )
        assert resp.status_code == 302
        assert resp.url == "/paywall/"
