from __future__ import annotations

import pytest
from django.utils.autoreload import StatReloader


@pytest.fixture()
def autoreload_sender() -> StatReloader:
    """Return a stopped reloader, so the observer its signal starts ends at once."""
    reloader = StatReloader()
    reloader.stop()
    return reloader
