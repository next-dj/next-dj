import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.template import Template
from django.test import override_settings

from next.components import ComponentInfo, FileComponentsBackend, sources
from next.components.manager import components_manager
from next.components.renderers import TemplateSource
from next.components.sources import (
    get_components_manager,
    import_live_component_modules,
    iter_serialized_component_context_keys,
    reached_components,
    reset_components_manager_cache,
)
from next.conf import next_framework_settings
from tests.support import DummyComponentsBackend, routed
from tests.support.access import COMPONENTS
from tests.support.pages import write_page


@pytest.fixture(autouse=True)
def _clean_components_manager_cache():
    reset_components_manager_cache()
    yield
    reset_components_manager_cache()


class TestComponentsManagerCache:
    """`get_components_manager` reuses one manager per run."""

    def test_built_once_across_repeated_calls(self) -> None:
        with patch("next.components.sources.ComponentsManager") as mock_cls:
            first = get_components_manager()
            second = get_components_manager()
            third = get_components_manager()
        assert first is second is third
        assert mock_cls.call_count == 1
        assert mock_cls.return_value.reload.call_count == 1

    def test_explicit_reset_forces_rebuild(self) -> None:
        with patch("next.components.sources.ComponentsManager") as mock_cls:
            get_components_manager()
            reset_components_manager_cache()
            get_components_manager()
        assert mock_cls.call_count == 2
        assert mock_cls.return_value.reload.call_count == 2

    def test_settings_reloaded_signal_resets_cache(self) -> None:
        with patch("next.components.sources.ComponentsManager") as mock_cls:
            get_components_manager()
            next_framework_settings.reload()
            get_components_manager()
        assert mock_cls.call_count == 2


class TestLiveComponentModules:
    """`import_live_component_modules` runs each module in the loader a render reads."""

    def test_a_module_the_live_manager_loaded_runs_once(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(root, "", "from next.pages import page\npage.public()\n", body="x")
        folder = tmp_path / "kit" / "card"
        folder.mkdir(parents=True)
        (folder / "component.djx").write_text("card")
        (folder / "component.py").write_text(
            "import pathlib\n"
            "runs = pathlib.Path(__file__).with_name('runs')\n"
            "runs.write_text(runs.read_text() + 'x' if runs.exists() else 'x')\n"
        )
        backends = [{**COMPONENTS[0], "DIRS": [str(tmp_path / "kit")]}]
        with routed(root, COMPONENT_BACKENDS=backends):
            components_manager.backends[0].import_component_modules()
            paths = import_live_component_modules()
        assert paths == (folder / "component.py",)
        assert (folder / "runs").read_text() == "x"

    def test_nothing_runs_without_a_listed_backend(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"COMPONENT_BACKENDS": []}):
            assert import_live_component_modules() == ()


class TestSerializedComponentContextKeys:
    """iter_serialized_component_context_keys reports what a component.py declares."""

    def _backend(self, tmp_path: Path, body: str) -> FileComponentsBackend:
        """Write a composite component with `body` as its component.py."""
        comp_dir = tmp_path / "widget"
        comp_dir.mkdir()
        (comp_dir / "component.djx").write_text("<div/>")
        (comp_dir / "component.py").write_text(textwrap.dedent(body))
        return FileComponentsBackend(
            {"DIRS": [str(tmp_path)], "COMPONENTS_DIR": "_components"}
        )

    def _keys(self, *backends: object) -> list[tuple[Path, str]]:
        """Enumerate serialized keys with a components manager over `backends`."""
        manager = MagicMock()
        manager.backends = tuple(backends)
        with patch(
            "next.components.sources.get_components_manager", return_value=manager
        ):
            return list(iter_serialized_component_context_keys())

    def test_keyed_serialized_key_is_reported(self, tmp_path: Path) -> None:
        backend = self._backend(
            tmp_path,
            """
            from next.components import context


            @context("$csrf", serialize=True)
            def csrf_token():
                return {"token": "app"}
            """,
        )
        assert self._keys(backend) == [(tmp_path / "widget" / "component.py", "$csrf")]

    def test_unserialized_and_keyless_contexts_are_skipped(
        self, tmp_path: Path
    ) -> None:
        backend = self._backend(
            tmp_path,
            """
            from next.components import context


            @context("plain")
            def plain():
                return 1


            @context(serialize=True)
            def spread():
                return {"$dev": True}
            """,
        )
        assert self._keys(backend) == []

    def test_backend_without_component_files_is_skipped(self) -> None:
        assert self._keys(DummyComponentsBackend({})) == []


class _Sources:
    """Hand back the template text a stub manager holds for a component."""

    def __init__(self, texts: dict[str, str | None], root: Path) -> None:
        self.texts = texts
        self.root = root

    def load_source(self, info: ComponentInfo) -> TemplateSource | None:
        text = self.texts[info.name]
        return None if text is None else TemplateSource(text, self.root / info.name)


class _Reached:
    """A components manager resolving only the names it holds a template text for."""

    def __init__(self, root: Path, **texts: str | None) -> None:
        self.root = root
        self.template_loader = _Sources(texts, root)

    def get_component(self, name: str, anchor: Path) -> ComponentInfo | None:
        if name not in self.template_loader.texts:
            return None
        return ComponentInfo(
            name=name,
            scope_root=self.root,
            scope_relative="",
            template_path=self.root / f"{name}.djx",
            module_path=None,
            is_simple=True,
        )


class TestLiteral:
    """Only a template named by a plain string literal is followed."""

    @pytest.mark.parametrize(
        ("expression", "name"),
        [
            pytest.param(
                Template('{% include "a.html" %}').nodelist[0].template,
                "a.html",
                id="literal",
            ),
            pytest.param(
                Template("{% include a %}").nodelist[0].template, None, id="variable"
            ),
            pytest.param(
                Template('{% include "a.html"|lower %}').nodelist[0].template,
                None,
                id="filtered",
            ),
            pytest.param(Template("x"), None, id="a-compiled-template"),
        ],
    )
    def test_literal(self, expression, name) -> None:
        assert sources._literal(expression) == name


class TestReachedComponents:
    """`reached_components` follows the tags of every template it reaches, once each."""

    def test_nested_tags_are_followed_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manager = _Reached(
            tmp_path,
            outer='{% component "inner" %}{% component "outer" %}',
            inner='{% component "unread" %}{% component "broken" %}',
            unread=None,
            broken='{% component "hidden" %}{% if %}',
            hidden="x",
        )
        monkeypatch.setattr(sources, "get_components_manager", lambda: manager)
        nodelist = Template(
            '{% component "outer" %}{% component "ghost" %}{% component "outer" %}'
        ).nodelist
        reached = reached_components(nodelist, tmp_path / "template.djx")
        assert [info.name for info in reached] == ["outer", "inner", "unread", "broken"]
