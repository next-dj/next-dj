import os
import threading
from pathlib import Path
from types import TracebackType
from unittest.mock import patch

import pytest
from django.test import Client, override_settings

from next.caches import DEFAULT_CACHE_SIZE
from next.components import components_manager, modules
from next.components.modules import (
    Loaded,
    component_load,
    forget_component_modules,
    last_load_error,
    load_component_module,
)
from next.components.sources import import_component_modules
from next.errors import AsyncCallableError
from next.forms.signals import action_registered
from next.introspect import current_load
from next.testing import (
    SignalEvent,
    SignalRecorder,
    capture_signals,
    eager_load_components,
    loaded_module,
)
from tests.support import rewrite_in_tick, routed, touch_later
from tests.support.access import COMPONENTS
from tests.support.components import CALLS
from tests.support.trees import layout_root, templated_page
from tests.support.waits import QUIET, WAIT


BODIES_THAT_RAISE = [
    pytest.param("MISSPELLED_NAME\n", NameError, id="undefined-name"),
    pytest.param("raise RuntimeError('boom')\n", RuntimeError, id="bare-raise"),
    pytest.param("1 / 0\n", ZeroDivisionError, id="arithmetic"),
    pytest.param("def broken(\n", SyntaxError, id="syntax"),
    pytest.param("from nowhere_at_all import BRAND\n", ImportError, id="import"),
]

_COUNTED = """
from django import forms

from next.components import component
from next.forms import Form, action
from tests.support.components import CALLS

CALLS.append("{label}")


class CardForm(Form):
    name = forms.CharField()


@action("card_save", form_class=CardForm)
def card_save(form: CardForm) -> None:
    return None


@component.context("title")
def title() -> str:
    return "{label}"
"""


@pytest.fixture(autouse=True)
def _calls():
    CALLS.clear()
    yield
    CALLS.clear()


def _site(tmp_path: Path) -> tuple[Path, Path]:
    pages = layout_root(tmp_path)
    folder = pages / "_components" / "card"
    folder.mkdir(parents=True)
    (folder / "component.djx").write_text("<b>{{ title }}</b>")
    module = folder / "component.py"
    module.write_text(_COUNTED.format(label="first"))
    templated_page(pages / "home", "x = 1\n", '{% component "card" %}')
    return pages, module


def _body() -> str:
    response = Client().get("/home/")
    assert response.status_code == 200
    return response.content.decode()


def _own(registered: SignalRecorder, module: Path) -> list[SignalEvent]:
    """Return the registrations `module` made, not the ones a backend rebuild replays."""
    return [
        event
        for event in registered.events
        if Path(str(event.kwargs["file_path"])).resolve() == module.resolve()
    ]


@pytest.mark.usefixtures("form_registries")
class TestOneExecutionPerEdit:
    """Discovery, the checks and every render share one execution of `component.py`."""

    def test_discovery_checks_and_two_renders_run_the_file_once(
        self, tmp_path: Path
    ) -> None:
        pages, module = _site(tmp_path)
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            capture_signals(action_registered) as registered,
        ):
            eager_load_components()
            import_component_modules()
            bodies = (_body(), _body())
            loaded = components_manager.module(module)
            assert loaded is load_component_module(module)
            assert loaded is loaded_module(module)

        assert CALLS == ["first"]
        assert len(_own(registered, module)) == 1
        assert all("<b>first</b>" in body for body in bodies)

    def test_an_edit_under_debug_runs_the_file_once_more(self, tmp_path: Path) -> None:
        pages, module = _site(tmp_path)
        with (
            routed(pages, COMPONENT_BACKENDS=COMPONENTS),
            capture_signals(action_registered) as registered,
        ):
            eager_load_components()
            _body()
            with override_settings(DEBUG=True):
                _body()
                touch_later(module, _COUNTED.format(label="second"))
                bodies = (_body(), _body())

        assert CALLS == ["first", "second"]
        assert len(_own(registered, module)) == 2
        assert all("<b>second</b>" in body for body in bodies)

    def test_an_edit_outside_debug_keeps_the_running_module(
        self, tmp_path: Path
    ) -> None:
        """Without watched edits a read never stats, so the autoreloader restarts."""
        pages, module = _site(tmp_path)
        with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
            _body()
            touch_later(module, _COUNTED.format(label="second"))
            body = _body()

        assert CALLS == ["first"]
        assert "<b>first</b>" in body


class TestTheLoadIsShared:
    """Every reader gets the same module object until a reset or an edit."""

    def test_two_reads_answer_one_module(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text(
            "from tests.support.components import CALLS\nCALLS.append('x')\n"
        )

        assert load_component_module(path) is load_component_module(path)
        assert CALLS == ["x"]

    def test_a_framework_reload_runs_the_file_again(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text(
            "from tests.support.components import CALLS\nCALLS.append('x')\n"
        )
        first = load_component_module(path)

        with override_settings(NEXT_FRAMEWORK={}):
            second = load_component_module(path)

        assert first is not second
        assert CALLS == ["x", "x"]

    def test_forgetting_the_loads_runs_the_file_again(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text("VALUE = 1\n")
        stamp = path.stat().st_mtime_ns
        first = load_component_module(path)
        path.write_text("VALUE = 2\n")
        os.utime(path, ns=(stamp + 1, stamp + 1))

        forget_component_modules()

        second = load_component_module(path)
        assert (first.VALUE, second.VALUE) == (1, 2)

    def test_a_load_another_thread_stored_while_this_one_waited_is_kept(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text("VALUE = 1\n")
        won = Loaded(None)

        with (
            patch.object(modules, "_FILLS", _WonElsewhere(path, won)),
            patch.object(modules, "_execute", side_effect=AssertionError),
        ):
            assert component_load(path) is won


class TestFillLocks:
    """Each file loads under a lock of its own, so one slow file holds up no other."""

    def test_a_file_runs_once_while_more_files_than_any_bound_load_around_it(
        self, tmp_path: Path
    ) -> None:
        held = tmp_path / "held.py"
        entered, rerun, release = (threading.Event() for _ in range(3))
        runs: list[Path] = []

        def execute(path: Path) -> Loaded:
            runs.append(path)
            if path == held:
                if entered.is_set():
                    rerun.set()
                entered.set()
                release.wait(WAIT)
            return Loaded(None, stamp=1)

        with patch.object(modules, "_execute", side_effect=execute):
            first = threading.Thread(target=component_load, args=(held,))
            second = threading.Thread(target=component_load, args=(held,))
            first.start()
            try:
                assert entered.wait(WAIT)
                for index in range(DEFAULT_CACHE_SIZE + 1):
                    component_load(tmp_path / f"{index}.py")
                second.start()
                assert not rerun.wait(QUIET)
            finally:
                release.set()
                first.join(WAIT)
            second.join(WAIT)
        assert runs.count(held) == 1
        assert len(modules._FILLS) == 0

    def test_a_slow_load_holds_up_no_other_file(self, tmp_path: Path) -> None:
        slow, quick = tmp_path / "slow.py", tmp_path / "quick.py"
        entered, release = threading.Event(), threading.Event()

        def execute(path: Path) -> Loaded:
            if path == slow:
                entered.set()
                release.wait(WAIT)
            return Loaded(None, stamp=1)

        with patch.object(modules, "_execute", side_effect=execute):
            worker = threading.Thread(target=component_load, args=(slow,))
            worker.start()
            try:
                assert entered.wait(WAIT)
                assert component_load(quick) == Loaded(None, stamp=1)
                assert not release.is_set()
            finally:
                release.set()
                worker.join(WAIT)
        assert not worker.is_alive()

    def test_a_module_that_loads_another_while_it_runs_gets_it(
        self, tmp_path: Path
    ) -> None:
        inner = tmp_path / "inner" / "component.py"
        outer = tmp_path / "outer" / "component.py"
        inner.parent.mkdir()
        outer.parent.mkdir()
        inner.write_text("VALUE = 'inner'\n")
        outer.write_text(
            "from pathlib import Path\n"
            "from next.components.modules import load_component_module\n"
            f"INNER = load_component_module(Path({str(inner)!r}))\n"
        )

        loaded = load_component_module(outer)

        assert loaded is not None
        assert loaded.INNER is load_component_module(inner)
        assert loaded.INNER.VALUE == "inner"


class _WonElsewhere:
    """A stand-in lock that stores a load for `path` the moment it is entered."""

    def __init__(self, path: Path, entry: Loaded) -> None:
        """Hold the load the winning thread would have stored."""
        self.path = path
        self.entry = entry

    def hold(self, key: Path) -> "_WonElsewhere":
        assert key == self.path
        return self

    def __enter__(self) -> None:
        modules._LOADS[self.path] = self.entry

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        return


class TestWatchedEdits:
    """Under `DEBUG` a read revalidates the stamp of the file it loaded."""

    def test_an_unchanged_file_is_not_run_again(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text(
            "from tests.support.components import CALLS\nCALLS.append('x')\n"
        )

        with override_settings(DEBUG=True):
            first = load_component_module(path)
            second = load_component_module(path)

        assert first is second
        assert CALLS == ["x"]

    @pytest.mark.usefixtures("tick")
    def test_a_write_inside_the_racy_window_is_run_again(self, tmp_path: Path) -> None:
        """An mtime of the current tick may hide a second write, so it is not trusted."""
        path = tmp_path / "component.py"
        rewrite_in_tick(
            path, "from tests.support.components import CALLS\nCALLS.append('x')\n"
        )

        with override_settings(DEBUG=True):
            load_component_module(path)
            load_component_module(path)

        assert CALLS == ["x", "x"]

    def test_a_fixed_import_is_retried_after_the_edit(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text("MISSPELLED_NAME\n")

        with override_settings(DEBUG=True):
            assert load_component_module(path) is None
            touch_later(path, "TITLE = 'card'\n")
            assert load_component_module(path).TITLE == "card"

        assert last_load_error(path) is None

    def test_a_removed_file_loads_as_none_under_watched_edits(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text("TITLE = 'card'\n")
        loaded = load_component_module(path)
        path.unlink()

        with override_settings(DEBUG=True):
            assert load_component_module(path) is None
            assert load_component_module(path) is None

        assert loaded.TITLE == "card"


class TestTheComponentLoadIsNamed:
    """The loader marks the `component.py` it executes as the owner of its forms."""

    def test_the_module_body_runs_inside_the_load_of_its_file(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text(
            "from next.introspect import current_load\n\nLOAD = current_load()\n"
        )

        module = load_component_module(path)

        assert module.LOAD.file == path
        assert module.__name__ == module.LOAD.module_name
        assert current_load() is None


class TestAFailingComponentModuleDegradesTheRender:
    """A `component.py` body runs arbitrary user code and may raise anything.

    The loader catches and records it, so the render degrades instead of a 500.
    """

    @pytest.mark.parametrize(("body", "raised"), BODIES_THAT_RAISE)
    def test_a_module_body_that_raises_loads_as_none(
        self, tmp_path: Path, body: str, raised: type[BaseException]
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text(body)

        assert load_component_module(path) is None
        assert isinstance(last_load_error(path), raised)

    def test_a_body_ending_the_process_is_left_to_end_it(self, tmp_path: Path) -> None:
        """`SystemExit` is no render failure, so the guard never swallows it."""
        path = tmp_path / "component.py"
        path.write_text("import sys\n\nsys.exit(2)\n")

        with pytest.raises(SystemExit):
            load_component_module(path)

    def test_a_suffix_without_a_loader_loads_as_none(self, tmp_path: Path) -> None:
        path = tmp_path / "component.txt"
        path.write_text("pass\n")

        assert load_component_module(path) is None

    def test_the_recorded_error_carries_what_the_body_raised(
        self, tmp_path: Path
    ) -> None:
        """The check quotes the message, so the exception itself is what is kept."""
        path = tmp_path / "component.py"
        path.write_text("raise RuntimeError('the card needs a title')\n")

        load_component_module(path)

        assert str(last_load_error(path)) == "the card needs a title"

    def test_the_record_keeps_no_frames_of_the_module_that_failed(
        self, tmp_path: Path
    ) -> None:
        """A live traceback would pin the module globals for the life of the entry."""
        path = tmp_path / "component.py"
        path.write_text(
            "PAYLOAD = bytearray(1024)\n"
            "try:\n"
            "    1 / 0\n"
            "except ZeroDivisionError as e:\n"
            "    raise RuntimeError('the card needs a title') from e\n"
        )

        load_component_module(path)

        error = last_load_error(path)
        assert isinstance(error, RuntimeError)
        assert str(error) == "the card needs a title"
        assert error.__traceback__ is None
        assert error.__cause__ is None
        assert error.__context__ is None

    def test_a_failure_is_logged_for_the_developer_reading_the_console(
        self, tmp_path: Path, caplog
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text("MISSPELLED_NAME\n")

        with caplog.at_level("ERROR", logger="next.components.modules"):
            load_component_module(path)

        assert any(str(path) in record.message for record in caplog.records)
        assert any(record.exc_info is not None for record in caplog.records)

    def test_a_module_that_imports_cleanly_records_no_error(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text("TITLE = 'card'\n")

        assert load_component_module(path) is not None
        assert last_load_error(path) is None

    def test_a_file_never_loaded_records_no_error(self, tmp_path: Path) -> None:
        assert last_load_error(tmp_path / "component.py") is None

    def test_a_failed_import_is_not_retried_while_its_load_stands(
        self, tmp_path: Path
    ) -> None:
        """The recorded failure is what spares every later render the same failure."""
        path = tmp_path / "component.py"
        path.write_text("MISSPELLED_NAME\n")
        assert load_component_module(path) is None

        path.write_text("TITLE = 'card'\n")

        assert load_component_module(path) is None


class TestAsyncComponentRender:
    """The load records an `async def render`, and refuses an async generator one."""

    def test_async_render_loads_and_is_recorded(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text("async def render():\n    return 'hi'\n")

        loaded = component_load(path)
        assert loaded.module is not None
        assert loaded.error is None
        assert loaded.awaiting is True

    def test_async_generator_render_is_recorded_as_the_load_error(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text("async def render():\n    yield 'hi'\n")

        assert component_load(path).module is None
        error = last_load_error(path)
        assert isinstance(error, AsyncCallableError)
        assert "is an async generator" in str(error)

    def test_sync_render_loads(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text("def render():\n    return 'hi'\n")

        loaded = component_load(path)
        assert loaded.module is not None
        assert loaded.error is None
        assert loaded.awaiting is False
        assert loaded.resolves is True

    @pytest.mark.parametrize(
        ("source", "resolves"),
        [
            (
                (
                    "from next.components import context\n\n"
                    "@context('title')\ndef title():\n    return 'hi'\n"
                ),
                True,
            ),
            ("value = 1\n", False),
        ],
        ids=["context", "plain"],
    )
    def test_the_load_records_whether_a_render_resolves(
        self, tmp_path: Path, source: str, *, resolves: bool
    ) -> None:
        path = tmp_path / "component.py"
        path.write_text(source)
        assert component_load(path).resolves is resolves

    def test_a_reload_without_the_async_render_forgets_it(self, tmp_path: Path) -> None:
        path = tmp_path / "component.py"
        path.write_text("async def render():\n    return 'hi'\n")
        assert component_load(path).awaiting is True

        touch_later(path, "def render():\n    return 'hi'\n")
        with override_settings(DEBUG=True):
            assert component_load(path).awaiting is False
