from pathlib import Path

import pytest
from django.http import HttpResponse
from django.test import Client

from tests.support import write_app, write_urlconf
from tests.support.urlconfs import (
    MAIN_HOST,
    SUB_HOST,
    submitted,
    two_hosts,
    two_languages,
    write_ask_page,
    write_language_urlconf,
)


pytestmark = pytest.mark.django_db

_PAGES = {MAIN_HOST: "/ask/", SUB_HOST: "/app/ask/"}


def _asking_app(root: Path) -> None:
    write_app(root, "asking", {"pages": ()})
    write_ask_page(root / "asking" / "pages", "ask")


def _posted(response: HttpResponse) -> tuple[str, int]:
    """Return the prefix of the action address a form posted to and the answer."""
    prefix = response.request["PATH_INFO"].partition("_next/")[0]
    return prefix, response.status_code


class TestActionAddresses:
    """A form posts to the address its action has where the page was rendered."""

    @pytest.mark.parametrize(
        "order",
        [
            pytest.param(("en", "fr"), id="english-first"),
            pytest.param(("fr", "en"), id="french-first"),
        ],
    )
    def test_each_language_posts_to_its_own_address(self, tmp_path, order) -> None:
        _asking_app(tmp_path)
        urlconf = write_language_urlconf(tmp_path, 'path("", include("next.urls"))')
        client = Client()

        with two_languages(tmp_path, "asking", urlconf=urlconf):
            posted = [_posted(submitted(client, f"/{code}/ask/")) for code in order]

        assert posted == [(f"/{code}/", 302) for code in order]

    @pytest.mark.parametrize(
        "order",
        [
            pytest.param((MAIN_HOST, SUB_HOST), id="main-first"),
            pytest.param((SUB_HOST, MAIN_HOST), id="sub-first"),
        ],
    )
    def test_each_host_posts_to_its_own_address(self, tmp_path, order) -> None:
        _asking_app(tmp_path)
        main = write_urlconf(
            tmp_path, "root_include_urls", 'path("", include("next.urls"))'
        )
        sub = write_urlconf(
            tmp_path, "prefixed_include_urls", 'path("app/", include("next.urls"))'
        )
        client = Client()

        with two_hosts(tmp_path, "asking", main=main, sub=sub):
            posted = {
                host: _posted(submitted(client, _PAGES[host], host=host))
                for host in order
            }

        assert posted == {MAIN_HOST: ("/", 302), SUB_HOST: ("/app/", 302)}
