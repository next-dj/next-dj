from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from next.pages.checks import addresses
from next.pages.checks.addresses import page_urlconfs, urlconfs_of
from tests.support import write_app, write_page, write_urlconf
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.urlconfs import two_hosts


_MAIN = "addressed_main_urls"
_SUB = "addressed_sub_urls"
_API = "addressed_api_urls"

_HOME = "home/pages/page.py"
_BOTH = "both/pages/page.py"
_LINK = "subs/link/photo/page.py"
_PEEK = "subs/link/feed/(..)photo/page.py"
_LOOSE = "home/pages/loose/page.py"


class TestSeveralUrlconfs:
    """A page belongs to each served URLconf that includes its tree."""

    @pytest.fixture(autouse=True)
    def project(self, tmp_path: Path) -> Iterator[None]:
        for app, trees in (
            ("home", {"pages": ("",)}),
            ("both", {"pages": ("",)}),
            ("subs", {"link": ("photo",)}),
        ):
            write_app(tmp_path, app, trees)
        write_page(
            tmp_path / "subs" / "link",
            "feed/(..)photo",
            PAGE_HEAD,
            body=zone_body("peek"),
        )
        both = 'path("both/", pages("both"))'
        main = write_urlconf(tmp_path, _MAIN, 'path("home/", pages("home"))', both)
        sub = write_urlconf(tmp_path, _SUB, 'path("l/", pages("subs", "link"))', both)
        api = write_urlconf(tmp_path, _API)
        with two_hosts(
            tmp_path, "home", "both", "subs", main=main, sub=sub, declared=[api, sub]
        ):
            yield

    @pytest.mark.parametrize(
        ("pages", "urlconfs"),
        [
            pytest.param([_HOME], (_MAIN,), id="root"),
            pytest.param([_LINK], (_SUB,), id="second"),
            pytest.param([_BOTH], (_MAIN, _SUB), id="both"),
            pytest.param([_PEEK], (_SUB,), id="intercept"),
            pytest.param([_LINK, _BOTH, _HOME], (_SUB, _MAIN), id="each-once"),
            pytest.param([_LOOSE], (), id="unrouted"),
            pytest.param([], (), id="no-page"),
        ],
    )
    def test_the_urlconfs_of_some_pages(self, tmp_path, pages, urlconfs) -> None:
        assert urlconfs_of(tmp_path / page for page in pages) == urlconfs

    def test_the_urlconfs_of_every_page(self) -> None:
        assert page_urlconfs() == (_MAIN, _SUB)

    def test_failed_routers_place_no_page(self, tmp_path) -> None:
        with patch.object(addresses, "get_route_manager", return_value=(None, ["x"])):
            found = page_urlconfs(), urlconfs_of([tmp_path / _HOME])

        assert found == ((), ())


def test_a_tree_no_urlconf_includes_has_no_urlconf(tmp_path) -> None:
    write_app(tmp_path, "home")
    main = write_urlconf(tmp_path, "treeless_main_urls")
    sub = write_urlconf(tmp_path, "treeless_sub_urls")

    with two_hosts(tmp_path, "home", main=main, sub=sub):
        assert urlconfs_of([tmp_path / _HOME]) == ()


@pytest.mark.parametrize("listed", [[], ["lone_main_urls"]], ids=["none", "root"])
def test_a_lone_urlconf_answers_for_any_page(tmp_path, listed) -> None:
    lone = write_urlconf(tmp_path, "lone_main_urls")

    with two_hosts(tmp_path, main=lone, sub=lone, declared=listed):
        found = page_urlconfs(), urlconfs_of([tmp_path / _LOOSE])

    assert found == ((lone,), (lone,))
