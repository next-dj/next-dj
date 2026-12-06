import pytest
from e2e_support.suite import (
    base_url,
    browser_context_args,
    django_db_modify_db_settings,
    ignore_browser_suite,
)


__all__ = ["base_url", "browser_context_args", "django_db_modify_db_settings"]


def pytest_ignore_collect(config: pytest.Config) -> bool | None:
    return ignore_browser_suite(config)
