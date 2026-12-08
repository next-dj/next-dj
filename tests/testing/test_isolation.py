import logging
from pathlib import Path

import pytest
from django.http import HttpRequest, HttpResponse
from django.template import Template

from next.components import (
    CachedComponentTemplateLoader,
    ComponentInfo,
    render_component,
)
from next.components.manager import components_manager
from next.components.modules import load_component_module
from next.diagnostics import FailureLog
from next.forms import ActionRegistration, RegistryFormActionBackend
from next.forms.backends import FormActionBackend
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.pages.manager import page
from next.testing import (
    reset_component_templates,
    reset_components,
    reset_failure_logs,
    reset_form_actions,
    reset_form_registration_state,
    reset_page_cache,
    reset_registries,
    reset_scripts,
)
from tests.scripts.trees import get, write_tree


class TestResetFormActions:
    """reset_form_actions clears registries on every backend."""

    def test_clears_registry_and_can_be_repopulated(self) -> None:
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="alpha",
                file_path="/fake/forms.py",
                scope="shared",
                handler=lambda: None,
            )
        )
        assert any(name == "alpha" for _, name in backend._registry)
        backend.clear_registry()
        assert not backend._registry
        backend.register_action(
            ActionRegistration(
                name="alpha",
                file_path="/fake/forms.py",
                scope="shared",
                handler=lambda: None,
            )
        )
        assert any(name == "alpha" for _, name in backend._registry)

    def test_reset_form_actions_clears_global_manager(self) -> None:
        original = form_action_manager.default_backend
        try:
            reset_form_actions()
            assert not form_action_manager.default_backend._registry
            assert form_action_manager.default_backend._uid_to_name == {}
        finally:
            # The reload built fresh backends, so the populated one replaces them.
            form_action_manager._backends = [original]

    def test_clear_registries_accepts_a_stateless_backend(self) -> None:
        form_action_manager._ensure_backends()
        manager_backends = form_action_manager._backends
        stub = _StatelessBackend()
        form_action_manager._backends = [*manager_backends, stub]
        try:
            saved = form_action_manager.snapshot_actions()
            before = form_action_manager.version
            try:
                form_action_manager.clear_registries()
                assert form_action_manager.version != before
                assert not form_action_manager.default_backend._registry
                assert stub in form_action_manager._backends
            finally:
                form_action_manager.restore_actions(saved)
        finally:
            form_action_manager._backends = manager_backends


class TestResetComponents:
    """reset_components rebuilds the component backends list."""

    def test_reset_forces_next_access_to_reload(self) -> None:
        components_manager._ensure_backends()
        original = list(components_manager._backends)
        sentinel = object()
        components_manager._backends.append(sentinel)
        try:
            reset_components()
            components_manager._ensure_backends()
            assert sentinel not in components_manager._backends
        finally:
            components_manager._backends = original

    def test_reset_executes_a_loaded_component_module_again(
        self, tmp_path: Path
    ) -> None:
        module_path = tmp_path / "component.py"
        module_path.write_text("value = 1\n")
        first = load_component_module(module_path)
        assert load_component_module(module_path) is first
        reset_components()
        assert load_component_module(module_path) is not first


class TestResetRegistries:
    """reset_registries clears form and component state in one call."""

    def test_clears_form_actions_and_reloads_components(self) -> None:
        original = form_action_manager.default_backend
        saved_registry = dict(original._registry)
        saved_uids = dict(original._uid_to_name)
        components_manager._ensure_backends()
        saved_components = list(components_manager._backends)
        sentinel = object()
        components_manager._backends.append(sentinel)
        try:
            reset_registries()
            refreshed = form_action_manager.default_backend
            assert not refreshed._registry
            assert refreshed._uid_to_name == {}
            components_manager._ensure_backends()
            assert sentinel not in components_manager._backends
        finally:
            form_action_manager._backends = [original]
            original._registry.update(saved_registry)
            original._uid_to_name.update(saved_uids)
            components_manager._backends = saved_components


class TestResetFormRegistrationState:
    """reset_form_registration_state clears every registry and warning buffer."""

    def test_reset_clears_all_buffers(self) -> None:
        """The aggregate reset empties the registry and every tracking list."""
        backend = form_action_manager.default_backend
        saved = form_action_manager.snapshot_actions()
        backend.register_action(
            ActionRegistration(
                name="reset_probe",
                file_path="/x/page.py",
                scope="page",
                handler=lambda _request: None,
            )
        )
        registration_diagnostics.outside_base_dir.append(("Probe", "/x/forms.py"))
        registration_diagnostics.action_applied_to_class.append("Probe")

        try:
            reset_form_registration_state()

            assert not backend._registry
            assert backend._name_index == {}
            assert registration_diagnostics.outside_base_dir == []
            assert registration_diagnostics.action_applied_to_class == []
        finally:
            form_action_manager.restore_actions(saved)


class TestResetComponentTemplates:
    """reset_component_templates drops the compiled templates of the pipeline."""

    def test_clears_the_compiled_templates(self, tmp_path: Path) -> None:
        path = tmp_path / "card.djx"
        path.write_text("<i>one</i>")
        info = ComponentInfo("card", tmp_path, "", path, None, True)
        assert render_component(info, {}) == "<i>one</i>"
        loader = components_manager.template_loader
        assert isinstance(loader, CachedComponentTemplateLoader)
        assert loader._compiled

        reset_component_templates()

        assert not loader._compiled
        path.write_text("<i>two</i>")
        assert render_component(info, {}) == "<i>two</i>"


class TestResetPageCache:
    """reset_page_cache drops the template caches and mtime bookkeeping."""

    def test_clears_all_dicts(self) -> None:
        fp = Path("/tmp/synthetic_page.py")
        page._templates.composed[fp] = "<p>x</p>"
        page._templates.compiled[fp] = Template("<p>x</p>")
        page._templates.composed_sources[fp] = {}
        reset_page_cache()
        assert fp not in page._templates.composed
        assert fp not in page._templates.compiled
        assert fp not in page._templates.composed_sources


class TestResetScripts:
    """reset_scripts reads a rewritten `scripts.py` on the next render."""

    def test_a_rewritten_source_shows_after_the_reset(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages")
        assert 'data-next-script="base"' in get(root).content.decode()
        (root / "scripts.py").write_text(
            "from next.scripts import Script\nscripts = (Script('new', init='1'),)\n"
        )
        reset_scripts()
        html = get(root).content.decode()
        assert 'data-next-script="new"' in html
        assert 'data-next-script="base"' not in html


class TestResetFailureLogs:
    """reset_failure_logs makes a failure logged earlier in the process log again."""

    def test_a_logged_key_logs_again_after_the_reset(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        failures = FailureLog(logging.getLogger("next.tests.isolation"))
        with caplog.at_level(logging.WARNING, logger="next.tests.isolation"):
            failures.warn("key", "missing x.js")
            failures.warn("key", "missing x.js")
            reset_failure_logs()
            failures.warn("key", "missing x.js")

        assert caplog.text.count("missing x.js") == 2


class _StatelessBackend(FormActionBackend):
    def register_action(self, registration: ActionRegistration) -> None:
        raise NotImplementedError

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        raise NotImplementedError

    def generate_urls(self) -> list:
        return []

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        raise NotImplementedError
