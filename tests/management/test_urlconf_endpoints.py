from collections.abc import Iterator
from pathlib import Path

import pytest

from next.checks.urlconfs import active_urlconf
from next.management.endpoints import (
    endpoints,
    resolve_page,
    resolve_view,
    view_endpoints,
)
from tests.support import write_app, write_urlconf
from tests.support.urlconfs import two_hosts


_MAIN = "endpoint_main_urls"
_SUB = "endpoint_sub_urls"


@pytest.fixture(autouse=True)
def tree(tmp_path: Path) -> Iterator[Path]:
    write_app(tmp_path, "blog", {"pages": ("about",)})
    include = 'path("", include("next.urls"))'
    main = write_urlconf(tmp_path, _MAIN, 'path("m/", pages("blog"))', include)
    sub = write_urlconf(
        tmp_path,
        _SUB,
        'path("s/", pages("blog"))',
        'path("again/", pages("blog", namespace="again"))',
        'path("own/", include("next.urls"))',
    )
    with two_hosts(tmp_path, "blog", main=main, sub=sub):
        yield tmp_path / "blog" / "pages"


class TestPageRows:
    """A page has a row per address, those of one URLconf alone when it is named."""

    @pytest.mark.parametrize(
        ("urlconf", "rows"),
        [
            pytest.param(
                None,
                [("/m/about/", _MAIN), ("/s/about/", _SUB), ("/again/about/", _SUB)],
                id="every",
            ),
            pytest.param(_MAIN, [("/m/about/", _MAIN)], id="root"),
            pytest.param(
                _SUB, [("/s/about/", _SUB), ("/again/about/", _SUB)], id="second"
            ),
            pytest.param("absent_urls", [], id="unserved"),
        ],
    )
    @pytest.mark.parametrize("one_page", [False, True], ids=["project", "one-page"])
    def test_the_rows_of_a_urlconf(self, tree, urlconf, rows, *, one_page) -> None:
        page_path = tree / "about" / "page.py" if one_page else None

        found = endpoints(page_path, urlconf)

        assert [(e.name, e.urlconf) for e in found if e.kind == "page"] == rows


class TestResolvedUrl:
    """A URL resolves in the URLconf named, in the active one without a name."""

    @pytest.mark.parametrize(
        ("url", "urlconf", "routed"),
        [
            pytest.param("/s/about/", _SUB, True, id="named"),
            pytest.param("/s/about/", None, False, id="active"),
            pytest.param("/m/about/", None, True, id="active-hit"),
            pytest.param("/m/about/", _SUB, False, id="another"),
        ],
    )
    def test_a_page(self, tree, url, urlconf, routed) -> None:
        expected = tree / "about" / "page.py" if routed else None

        assert resolve_page(url, urlconf) == expected

    @pytest.mark.parametrize(
        ("url", "active", "urlconf", "found"),
        [
            pytest.param("/own/_next/csrf/", _MAIN, _SUB, _SUB, id="named"),
            pytest.param("/own/_next/csrf/", _SUB, None, _SUB, id="active"),
            pytest.param("/_next/csrf/", _MAIN, None, _MAIN, id="active-root"),
            pytest.param("/own/_next/csrf/", _MAIN, None, None, id="missed"),
        ],
    )
    def test_a_view_names_its_urlconf(self, url, active, urlconf, found) -> None:
        with active_urlconf(active):
            view = resolve_view(url, urlconf)

        assert (None if view is None else view.urlconf) == found


def test_every_served_urlconf_lists_its_views() -> None:
    csrf = [
        (view.route, view.urlconf)
        for view in view_endpoints()
        if view.route.endswith("_next/csrf/")
    ]

    assert csrf == [("/_next/csrf/", _MAIN), ("/own/_next/csrf/", _SUB)]
