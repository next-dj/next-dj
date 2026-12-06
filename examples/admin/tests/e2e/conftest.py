from urllib.parse import urlparse

import pytest
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.db import SessionStore
from e2e_support.suite import (
    base_url,
    browser_context_args,
    django_db_modify_db_settings,
    ignore_browser_suite,
)


__all__ = ["base_url", "browser_context_args", "django_db_modify_db_settings"]


def pytest_ignore_collect(config: pytest.Config) -> bool | None:
    return ignore_browser_suite(config)


def hand_session(context, live_server, user) -> None:
    """Hand the browser a session cookie signed in as `user`."""
    session = SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session.save()
    context.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": session.session_key,
                "domain": urlparse(live_server.url).hostname,
                "path": "/",
            }
        ]
    )


@pytest.fixture()
def signed_in(context, live_server, admin_user) -> None:
    """Hand the browser a session cookie for the superuser."""
    hand_session(context, live_server, admin_user)


@pytest.fixture()
def editor_signed_in(context, live_server, editor) -> None:
    """Hand the browser a session cookie for the seeded staff editor."""
    hand_session(context, live_server, editor)
