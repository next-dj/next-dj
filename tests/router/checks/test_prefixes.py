import re
from collections.abc import Iterator
from types import ModuleType

import pytest
from django.conf.urls.i18n import i18n_patterns
from django.test import override_settings
from django.test.utils import override_script_prefix
from django.urls import path

from next.router.checks import check_exclude_prefixes
from next.testing import override_next_settings
from tests.router.urls_exclude import view


HOLDS = re.compile(r"holds '([^']*)', which")


def _unmatched(*prefixes: str, enabled: bool = True) -> list[str]:
    with override_next_settings(ROUTER={"ENABLED": enabled, "EXCLUDE": prefixes}):
        messages = check_exclude_prefixes()
    assert {message.id for message in messages} <= {"next.router.W005"}
    return [HOLDS.search(message.msg)[1] for message in messages]


class TestExcludePrefixes:
    """`next.router.W005` names an `EXCLUDE` prefix that starts no URLconf path."""

    @pytest.fixture(autouse=True)
    def _urls(self) -> Iterator[None]:
        with override_settings(
            ROOT_URLCONF="tests.router.urls_exclude",
            LANGUAGES=[("en", "English"), ("de", "German")],
            MEDIA_URL="/uploads/",
        ):
            yield

    @pytest.mark.parametrize(
        "prefix",
        [
            "/legacy/",
            "/legacy",
            "/legacy/reports/7/",
            "/about",
            "/old-site/post/",
            "/feed",
            "/col",
            "/color/",
            "/raw/any/depth/",
            "/de/shop/",
            "/static/admin/",
            "/uploads/",
        ],
    )
    def test_a_prefix_some_route_serves_is_silent(self, prefix: str) -> None:
        assert _unmatched(prefix) == []

    @pytest.mark.parametrize(
        "prefix",
        ["/legcy/", "/legacy/nope/", "/about/team/", "/feed.json", "/fr/shop/"],
    )
    def test_a_prefix_no_route_serves_warns(self, prefix: str) -> None:
        assert _unmatched(prefix) == [prefix]

    @pytest.mark.parametrize(
        ("prefixed", "warned"),
        [
            pytest.param(True, ["/shop/"], id="default-prefixed"),
            pytest.param(False, [], id="default-unprefixed"),
        ],
    )
    def test_a_prefix_without_its_language_follows_the_default_one(
        self, prefixed, warned
    ) -> None:
        module = ModuleType("exclude_language_urls")
        module.urlpatterns = i18n_patterns(
            path("shop/", view), prefix_default_language=prefixed
        )

        with override_settings(ROOT_URLCONF=module):
            assert _unmatched("/shop/") == warned

    @pytest.mark.parametrize("media_url", ["", None], ids=["empty", "none"])
    def test_an_unset_media_url_covers_no_prefix(self, media_url) -> None:
        with override_settings(MEDIA_URL=media_url):
            assert _unmatched("/legacy/", "/legcy/", "/uploads/") == [
                "/legcy/",
                "/uploads/",
            ]

    def test_the_message(self) -> None:
        with override_next_settings(ROUTER={"ENABLED": True, "EXCLUDE": ["/legcy/"]}):
            (message,) = check_exclude_prefixes()
        assert message.msg == (
            "NEXT_FRAMEWORK['ROUTER']['EXCLUDE'] holds '/legcy/', which starts no "
            "path the URLconf serves, so it keeps nothing out of the client router."
        )
        assert "Silence next.router.W005" in str(message.hint)

    def test_a_disabled_router_is_silent(self) -> None:
        assert _unmatched("/legcy/", enabled=False) == []

    def test_no_prefixes_is_silent(self) -> None:
        assert _unmatched() == []

    def test_the_script_prefix_is_read_off_the_prefix(self) -> None:
        with override_script_prefix("/app/"):
            assert _unmatched("/app/legacy/", "/app/legcy/", "/elsewhere/") == [
                "/app/legcy/"
            ]
