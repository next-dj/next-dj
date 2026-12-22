"""Pytest plugin wiring the next.dj test scaffold to ini options and fixtures.

Enabled with `-p next.testing.plugin` since entry points import before pytest-cov.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.core.cache import cache

from .boundaries import boundary_errors
from .client import NextClient
from .clock import ManualClock
from .loaders import eager_load_components, eager_load_pages


if TYPE_CHECKING:
    from collections.abc import Iterator


PAGES_INI = "next_pages"
COMPONENTS_INI = "next_components"
CACHE_INI = "next_clear_cache"


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the ini options that drive the next.dj fixtures."""
    parser.addini(
        PAGES_INI,
        "Page directories whose `page.py` modules load once per session, "
        "relative to the ini file.",
        type="paths",
        default=[],
    )
    parser.addini(
        COMPONENTS_INI,
        "Import every registered `component.py` once per session.",
        type="bool",
        default=False,
    )
    parser.addini(
        CACHE_INI,
        "Clear the default Django cache before each test.",
        type="bool",
        default=False,
    )


@pytest.fixture(scope="session", autouse=True)
def next_pages(pytestconfig: pytest.Config) -> None:
    """Import the page and component modules named by the ini options.

    Page decorators register on import, so this must run before the first request.
    """
    for directory in pytestconfig.getini(PAGES_INI):
        eager_load_pages(directory)
    if pytestconfig.getini(COMPONENTS_INI):
        eager_load_components()


@pytest.fixture(autouse=True)
def next_cache_isolation(pytestconfig: pytest.Config) -> None:
    """Clear the default cache before each test when `next_clear_cache` is on."""
    if pytestconfig.getini(CACHE_INI):
        cache.clear()


@pytest.fixture()
def next_client() -> NextClient:
    """Return a fresh `NextClient` for one test."""
    return NextClient()


@pytest.fixture()
def manual_clock() -> Iterator[ManualClock]:
    """Bind a `ManualClock` for one test, the clock it replaced bound again after."""
    with ManualClock() as clock:
        yield clock


@pytest.fixture()
def rendered_boundary_errors() -> Iterator[None]:
    """Render the error UI of every contained failure instead of re-raising it."""
    with boundary_errors("render"):
        yield


__all__ = [
    "manual_clock",
    "next_cache_isolation",
    "next_client",
    "next_pages",
    "pytest_addoption",
    "rendered_boundary_errors",
]
