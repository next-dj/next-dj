import copy
from collections.abc import Iterator

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from kanban.demo import seed_demo, seed_members

from next.testing import override_next_settings


VITE_TEST_ORIGIN = "http://test-vite.invalid"


@pytest.fixture(autouse=True)
def vite_dev_origin(request: pytest.FixtureRequest) -> Iterator[None]:
    """Load Vite assets from a dev origin no test reaches, so no build is needed.

    A browser test keeps the settings, since it drives the built bundle.
    """
    if request.node.get_closest_marker("e2e") is not None:
        yield
        return
    backends = copy.deepcopy(settings.NEXT_FRAMEWORK["ASSET_BACKENDS"])
    backends[0]["OPTIONS"]["DEV_ORIGIN"] = VITE_TEST_ORIGIN
    with override_next_settings(ASSET_BACKENDS=backends):
        yield


@pytest.fixture(autouse=True)
def fast_passwords(settings) -> None:
    """Hash demo passwords with MD5 so signing members in costs no PBKDF2 rounds."""
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture()
def demo_data(db) -> None:
    """Seed the shipped demo boards for tests that read them."""
    seed_demo()


@pytest.fixture()
def ada(db) -> User:
    """Return the demo member Ada Lovelace."""
    seed_members()
    return User.objects.get(username="ada")


@pytest.fixture()
def grace(db) -> User:
    """Return the demo member Grace Hopper."""
    seed_members()
    return User.objects.get(username="grace")
