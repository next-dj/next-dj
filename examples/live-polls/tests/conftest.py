import copy
from collections.abc import Iterator

import pytest
from django.conf import settings
from polls.demo import seed_demo
from polls.models import Poll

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


@pytest.fixture()
def demo_data(db) -> None:
    """Seed the shipped demo polls for tests that read them."""
    seed_demo()


@pytest.fixture()
def poll(demo_data) -> Poll:
    """Return the first demo poll with its two choices."""
    return Poll.objects.get(question="Tabs or spaces?")


@pytest.fixture()
def second_poll(demo_data) -> Poll:
    """Return the second demo poll, used to exercise cross-poll validation."""
    return Poll.objects.get(question="Vim or Emacs?")
