from collections.abc import Callable, Generator
from pathlib import Path

import pytest

from next.pages.declarations import page_declarations
from next.pages.loaders import forget_layout_texts
from next.pages.signals import (
    context_registered,
    metadata_registered,
    page_rendered,
    template_loaded,
)
from next.testing import SignalRecorder, capture_signals
from tests.support import rewrite_in_tick
from tests.support.pages import write_page


@pytest.fixture()
def capture_template_loaded() -> Generator[SignalRecorder, None, None]:
    """Record ``template_loaded`` emissions."""
    with capture_signals(template_loaded) as recorder:
        yield recorder


@pytest.fixture()
def capture_context_registered() -> Generator[SignalRecorder, None, None]:
    """Record ``context_registered`` emissions."""
    with capture_signals(context_registered) as recorder:
        yield recorder


@pytest.fixture()
def capture_page_rendered() -> Generator[SignalRecorder, None, None]:
    """Record ``page_rendered`` emissions."""
    with capture_signals(page_rendered) as recorder:
        yield recorder


@pytest.fixture()
def capture_metadata_registered() -> Generator[SignalRecorder, None, None]:
    """Record ``metadata_registered`` emissions."""
    with capture_signals(metadata_registered) as recorder:
        yield recorder


@pytest.fixture()
def fresh_declarations() -> Generator[None, None, None]:
    """Start and end the test with no `page` declaration of any kind."""
    page_declarations.reset()
    yield
    page_declarations.reset()


@pytest.fixture()
def page_declaring() -> Callable[[Path, str], Path]:
    """Return a writer of a `page.py` that runs a declaration and serves a template."""

    def write(directory: Path, declaration: str) -> Path:
        return write_page(
            directory,
            source=f"from next.pages import page\n\n{declaration}\n\ntemplate = '<p>x</p>'\n",
        )

    return write


@pytest.fixture()
def error_file(tmp_path: Path) -> Path:
    """Write an `error.djx` that shows its frame, its kind and any leaked key."""
    path = tmp_path / "error.djx"
    rewrite_in_tick(path, "{{ frame }}|{{ error.kind }}|{{ leaked|default:'clean' }}")
    forget_layout_texts()
    return path


@pytest.fixture()
def loading_file(tmp_path: Path) -> Path:
    """Write a `loading.djx` that shows its frame."""
    path = tmp_path / "loading.djx"
    rewrite_in_tick(path, "<i>wait {{ frame|default:'' }}</i>")
    forget_layout_texts()
    return path
