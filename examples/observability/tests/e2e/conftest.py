from collections.abc import Iterator

import pytest
from e2e_support.server import DrainedServers
from e2e_support.suite import (
    base_url,
    browser_context_args,
    django_db_modify_db_settings,
    ignore_browser_suite,
)


__all__ = ["base_url", "browser_context_args", "django_db_modify_db_settings"]


def pytest_ignore_collect(config: pytest.Config) -> bool | None:
    return ignore_browser_suite(config)


@pytest.fixture()
def asgi_server(drained_servers: DrainedServers) -> Iterator[str]:
    """Serve the realtime-wrapped app under uvicorn, so pages negotiate a WebSocket."""
    with drained_servers.realtime() as server:
        yield server.url
