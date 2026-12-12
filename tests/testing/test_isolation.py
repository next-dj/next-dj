import logging
from pathlib import Path

import pytest
from django.http import HttpRequest, HttpResponse
from django.template import Template

from next.assets.assets import default_kinds
from next.assets.collector import default_placeholders
from next.assets.discovery import default_stems
from next.caches import FRAMEWORK, ROUTES
from next.checks.common import CHECK_RUN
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
from next.pages.manager import page
from next.testing import reset_framework
from tests.scripts.trees import get, write_tree
from tests.support.logs import count_logged


class TestFormActionRegistries:
    """A registry backend and the manager clear the way a test isolates forms."""

    def test_clears_registry_and_can_be_repopulated(self) -> None:
        backend = RegistryFormActionBackend()
        registration = ActionRegistration(
            name="alpha", file_path="/fake/forms.py", scope="shared", handler=lambda: 0
        )
        backend.register_action(registration)
        assert any(name == "alpha" for _, name in backend._registry)
        backend.clear_registry()
        assert not backend._registry
        backend.register_action(registration)
        assert any(name == "alpha" for _, name in backend._registry)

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


class TestResetFramework:
    """`reset_framework` puts the framework back as a freshly configured process."""

    def test_every_source_moves(self) -> None:
        before = (FRAMEWORK.version, ROUTES.version, CHECK_RUN.version)
        reset_framework()
        after = (FRAMEWORK.version, ROUTES.version, CHECK_RUN.version)
        assert all(new > old for old, new in zip(before, after, strict=True))

    def test_the_component_backends_rebuild(self) -> None:
        components_manager._ensure_backends()
        original = list(components_manager._backends)
        sentinel = object()
        components_manager._backends.append(sentinel)
        try:
            reset_framework()
            components_manager._ensure_backends()
            assert sentinel not in components_manager._backends
        finally:
            components_manager._backends = original

    def test_a_loaded_component_module_executes_again(self, tmp_path: Path) -> None:
        module_path = tmp_path / "component.py"
        module_path.write_text("value = 1\n")
        first = load_component_module(module_path)
        assert load_component_module(module_path) is first
        reset_framework()
        assert load_component_module(module_path) is not first

    def test_the_compiled_component_templates_leave(self, tmp_path: Path) -> None:
        path = tmp_path / "card.djx"
        path.write_text("<i>one</i>")
        info = ComponentInfo("card", tmp_path, "", path, None, True)
        assert render_component(info, {}) == "<i>one</i>"
        loader = components_manager.template_loader
        assert isinstance(loader, CachedComponentTemplateLoader)
        assert loader._compiled

        reset_framework()

        path.write_text("<i>two</i>")
        assert render_component(info, {}) == "<i>two</i>"

    def test_the_page_template_caches_leave(self) -> None:
        fp = Path("/tmp/synthetic_page.py")
        page._templates.composed[fp] = "<p>x</p>"
        page._templates.compiled[fp] = Template("<p>x</p>")
        page._templates.composed_sources[fp] = {}
        reset_framework()
        assert fp not in page._templates.composed
        assert fp not in page._templates.compiled
        assert fp not in page._templates.composed_sources

    def test_a_rewritten_scripts_source_shows(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages")
        assert 'data-next-script="base"' in get(root).content.decode()
        (root / "scripts.py").write_text(
            "from next.scripts import Script\nscripts = (Script('new', init='1'),)\n"
        )
        reset_framework()
        html = get(root).content.decode()
        assert 'data-next-script="new"' in html
        assert 'data-next-script="base"' not in html

    def test_a_logged_failure_logs_again(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        failures = FailureLog(logging.getLogger("next.tests.isolation"))
        with caplog.at_level(logging.WARNING, logger="next.tests.isolation"):
            failures.warn("key", "missing x.js")
            failures.warn("key", "missing x.js")
            reset_framework()
            failures.warn("key", "missing x.js")

        assert count_logged(caplog, "next.tests.isolation", "missing x.js") == 2

    def test_the_asset_registries_hold_their_built_ins_alone(self) -> None:
        default_kinds.register(
            "wasm", extension=".wasm", slot="scripts", renderer="render_script_tag"
        )
        default_placeholders.register("extra", token="<!-- extra -->")
        default_stems.register("component", "widget")

        reset_framework()

        assert "wasm" not in default_kinds.kinds()
        assert default_placeholders.get("extra") is None
        assert default_placeholders.get("head") is not None
        assert default_kinds.extension("css") == ".css"
        assert default_stems.stems("component") == ("component",)

    def test_an_import_time_form_registration_stays(self) -> None:
        saved = form_action_manager.snapshot_actions()
        form_action_manager.register_action(
            ActionRegistration(
                name="kept_probe",
                file_path="/x/forms.py",
                scope="shared",
                handler=lambda _request: None,
                public=True,
            )
        )
        try:
            reset_framework()
            assert form_action_manager.get_action_url("kept_probe")
        finally:
            form_action_manager.restore_actions(saved)


class _StatelessBackend(FormActionBackend):
    def register_action(self, registration: ActionRegistration) -> None:
        raise NotImplementedError

    def get_action_url(self, action_name: str, *, page_path: str | None = None) -> str:
        raise NotImplementedError

    def generate_urls(self) -> list:
        return []

    def dispatch(self, request: HttpRequest, uid: str) -> HttpResponse:
        raise NotImplementedError
