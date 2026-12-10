from __future__ import annotations

import tempfile
from typing import TYPE_CHECKING

import pytest
from django.utils.autoreload import StatReloader


if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture()
def autoreload_sender(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> StatReloader:
    """Return a stopped reloader, so the observer its signal starts ends at once.

    The sentinel directory goes to the test's own folder, never the shared one.
    """
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    reloader = StatReloader()
    reloader.stop()
    return reloader
