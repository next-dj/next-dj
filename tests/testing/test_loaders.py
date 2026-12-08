import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from django.test import override_settings

from next import discovery
from next.components import ComponentModuleImportError, components_manager
from next.forms.checks import check_form_action_collisions
from next.pages.errors import PageModuleImportError
from next.pages.loaders import load_page_module
from next.testing import (
    eager_load_components,
    eager_load_pages,
    loaded_module,
    loaders,
    reset_check_caches,
    reset_loaded_pages,
)
from tests.support import DummyComponentsBackend, isolated_form_registries
from tests.support.access import CONTEXT_CALLS


@pytest.fixture(autouse=True)
def _reset_loader_memo() -> None:
    reset_loaded_pages()


def _write_page(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


def _component_backend_config(
    root: Path, component_name: str, marker: Path
) -> dict[str, object]:
    """Write a component tree whose ``component.py`` touches ``marker`` on import."""
    comp_dir = root / "_components" / component_name
    comp_dir.mkdir(parents=True)
    (comp_dir / "component.djx").write_text("<div/>")
    (comp_dir / "component.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('loaded')\n"
    )
    return {"DIRS": [str(root / "_components")], "COMPONENTS_DIR": "_components"}


_COUNTED_ACTION = """
from next.forms import action
from tests.support.access import note_call

note_call("counted")


@action("counted_ping")
def counted_ping():
    return None
"""


_COUNTED = """
from tests.support.access import note_call

note_call("counted")
"""


_PACKAGED_PAGE = """
from next.forms import Form, action


class ContactForm(Form):
    pass


@action("send")
def send() -> None:
    return None
"""
_PACKAGE = "collision_app"


@pytest.fixture()
def packaged_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Write a page tree inside an importable package and drop its modules after."""
    package = tmp_path / _PACKAGE
    _write_page(package / "__init__.py", "")
    _write_page(package / "contact" / "__init__.py", "")
    _write_page(package / "contact" / "page.py", _PACKAGED_PAGE)
    monkeypatch.syspath_prepend(str(tmp_path))
    yield package
    for name in [name for name in sys.modules if name.startswith(_PACKAGE)]:
        del sys.modules[name]


class TestEagerLoadPages:
    """eager_load_pages imports page.py modules under the directory."""

    def test_loads_all_page_py_files(self, tmp_path: Path) -> None:
        _write_page(tmp_path / "page.py", "VALUE = 1\n")
        _write_page(tmp_path / "nested" / "page.py", "VALUE = 2\n")
        loaded = eager_load_pages(tmp_path)
        assert len(loaded) == 2
        assert all(p.name == "page.py" for p in loaded)

    def test_accepts_string_path(self, tmp_path: Path) -> None:
        _write_page(tmp_path / "page.py", "VALUE = 3\n")
        loaded = eager_load_pages(str(tmp_path))
        assert len(loaded) == 1

    def test_a_repeat_call_answers_the_pages_and_executes_nothing(
        self, tmp_path: Path
    ) -> None:
        _write_page(tmp_path / "page.py", _COUNTED)
        CONTEXT_CALLS.clear()
        first = eager_load_pages(tmp_path)
        assert eager_load_pages(tmp_path) == first
        assert CONTEXT_CALLS == ["counted"]

    def test_a_check_cache_reset_loads_the_pages_again(self, tmp_path: Path) -> None:
        _write_page(tmp_path / "page.py", _COUNTED)
        CONTEXT_CALLS.clear()
        eager_load_pages(tmp_path)
        reset_check_caches()
        assert eager_load_pages(tmp_path) == [(tmp_path / "page.py").resolve()]
        assert CONTEXT_CALLS == ["counted", "counted"]

    def test_missing_directory_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="Pages directory not found"):
            eager_load_pages(tmp_path / "missing")

    def test_errors_in_page_bubble_up(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        _write_page(page_file, "raise RuntimeError('boom')\n")
        with pytest.raises(PageModuleImportError) as caught:
            eager_load_pages(tmp_path)
        assert caught.value.file_path == page_file.resolve()
        assert isinstance(caught.value.__cause__, RuntimeError)

    def test_handles_bracket_segments(self, tmp_path: Path) -> None:
        _write_page(tmp_path / "[int:id]" / "page.py", "VALUE = 5\n")
        loaded = eager_load_pages(tmp_path)
        assert len(loaded) == 1

    def test_a_page_runs_once_with_the_request_loader(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        _write_page(page_file, _COUNTED_ACTION)
        CONTEXT_CALLS.clear()
        with isolated_form_registries():
            eager_load_pages(tmp_path)
            module, error = load_page_module(page_file.resolve())
            collisions = check_form_action_collisions()
        assert error is None
        assert module is not None
        assert CONTEXT_CALLS == ["counted"]
        assert collisions == []

    def test_a_page_imported_by_its_dotted_path_is_no_collision(
        self, packaged_page: Path
    ) -> None:
        with (
            override_settings(BASE_DIR=packaged_page.parent),
            isolated_form_registries(),
        ):
            eager_load_pages(packaged_page)
            importlib.import_module(f"{_PACKAGE}.contact.page")
            collisions = check_form_action_collisions()
        assert collisions == []

    def test_reset_loaded_pages_executes_the_pages_again(self, tmp_path: Path) -> None:
        _write_page(tmp_path / "page.py", _COUNTED)
        CONTEXT_CALLS.clear()
        eager_load_pages(tmp_path)
        reset_loaded_pages()
        assert len(eager_load_pages(tmp_path)) == 1
        assert CONTEXT_CALLS == ["counted", "counted"]


class TestLoadedModule:
    """`loaded_module` answers the module the framework runs, executing it once."""

    def test_a_page_is_the_module_a_request_loads(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        _write_page(page_file, _COUNTED)
        CONTEXT_CALLS.clear()
        module = loaded_module(str(page_file))
        assert load_page_module(page_file.resolve())[0] is module
        assert loaded_module(page_file) is module
        assert CONTEXT_CALLS == ["counted"]

    def test_a_broken_page_raises_its_import_error(self, tmp_path: Path) -> None:
        page_file = tmp_path / "page.py"
        _write_page(page_file, "raise RuntimeError('boom')\n")
        with pytest.raises(PageModuleImportError) as caught:
            loaded_module(page_file)
        assert isinstance(caught.value.__cause__, RuntimeError)

    def test_a_missing_page_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="Page module not found"):
            loaded_module(tmp_path / "page.py")

    def test_a_component_is_the_module_its_render_loads(self, tmp_path: Path) -> None:
        module_file = tmp_path / "_components" / "card" / "component.py"
        _write_page(module_file, _COUNTED)
        CONTEXT_CALLS.clear()
        module = loaded_module(module_file)
        assert components_manager.module(module_file.resolve()) is module
        assert loaded_module(module_file) is module
        assert CONTEXT_CALLS == ["counted"]

    def test_a_broken_component_raises_with_its_cause(self, tmp_path: Path) -> None:
        module_file = tmp_path / "component.py"
        _write_page(module_file, "raise RuntimeError('boom')\n")
        with pytest.raises(ComponentModuleImportError) as caught:
            loaded_module(module_file)
        assert isinstance(caught.value.__cause__, RuntimeError)

    def test_a_missing_component_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="Component module not found"):
            loaded_module(tmp_path / "component.py")

    def test_another_file_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match=r"neither a page\.py nor a component\.py"):
            loaded_module(tmp_path / "views.py")


def test_reset_loaded_pages_drops_the_page_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(discovery._route_manager_cache, "pages", (object(), []))
    reset_loaded_pages()
    assert discovery._route_manager_cache.pages is None


class _RecordingBackend(DummyComponentsBackend):
    """Backend that answers both eager hooks and notes each call."""

    def __init__(self, label: str, calls: list[str]) -> None:
        super().__init__({})
        self._label = label
        self._calls = calls

    def discover(self) -> None:
        self._calls.append(f"discover:{self._label}")

    def import_component_modules(self) -> tuple[Path, ...]:
        self._calls.append(f"import:{self._label}")
        return ()


class _StubManager:
    """Components manager double exposing only the public backend list."""

    def __init__(self, *backends: DummyComponentsBackend) -> None:
        self._backends = backends
        self.reads = 0
        self.walked: list[tuple[Path, Path, str]] = []

    @property
    def backends(self) -> tuple[DummyComponentsBackend, ...]:
        self.reads += 1
        return self._backends

    def register_router_walk_folder(
        self, folder: Path, tree_root: Path, scope_trail: str
    ) -> None:
        self.walked.append((folder, tree_root, scope_trail))


class TestEagerLoadComponents:
    def test_calls_both_hooks_on_every_backend(self, monkeypatch) -> None:
        calls: list[str] = []
        manager = _StubManager(
            _RecordingBackend("b1", calls), _RecordingBackend("b2", calls)
        )

        monkeypatch.setattr(loaders, "components_manager", manager)
        eager_load_components()
        assert calls == ["discover:b1", "import:b1", "discover:b2", "import:b2"]
        assert manager.reads == 1

    def test_imports_component_py_when_lazy_modules_enabled(
        self, tmp_path: Path
    ) -> None:
        """``eager_load_components`` loads each ``component.py`` under lazy startup."""
        marker = tmp_path / "imported.txt"
        config = _component_backend_config(tmp_path, "eager_widget", marker)
        try:
            with override_settings(
                NEXT_FRAMEWORK={
                    "COMPONENT_BACKENDS": [config],
                    "LAZY_COMPONENT_MODULES": True,
                }
            ):
                components_manager.reload()
                assert not marker.exists()
                eager_load_components()
                assert marker.read_text() == "loaded"
        finally:
            components_manager.reload()

    def test_a_backend_that_implements_neither_hook_keeps_working(
        self, monkeypatch
    ) -> None:
        # A backend resolving names on demand owns no modules, so both hooks no-op.
        backend = DummyComponentsBackend({})
        manager = _StubManager(backend)
        monkeypatch.setattr(loaders, "components_manager", manager)
        eager_load_components()
        assert backend.import_component_modules() == ()
        assert backend.get_component("card", Path("t.djx")) is None


class TestEagerLoadComponentsPageTrees:
    """A live registry holds a page tree only once a request walked it."""

    def test_the_components_folder_of_a_page_tree_is_registered(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        manager = _StubManager()
        folder = tmp_path / "panels" / "_components"
        route_manager = MagicMock()
        route_manager.backends = (object(),)

        monkeypatch.setattr(loaders, "components_manager", manager)
        monkeypatch.setattr(loaders, "get_route_manager", lambda: (route_manager, []))
        monkeypatch.setattr(
            loaders,
            "iter_page_tree_component_folders",
            lambda _router: [(folder, tmp_path, "panels")],
        )
        eager_load_components()

        assert manager.walked == [(folder, tmp_path, "panels")]

    def test_no_route_manager_registers_nothing(self, monkeypatch) -> None:
        manager = _StubManager()

        monkeypatch.setattr(loaders, "components_manager", manager)
        monkeypatch.setattr(loaders, "get_route_manager", lambda: (None, []))
        eager_load_components()

        assert manager.walked == []
