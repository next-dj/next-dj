import sys
import uuid
from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from types import ModuleType

import pytest
from django.core.cache import cache
from django.test import Client, override_settings
from django.urls import include, path

from next.testing import parse_sitemap
from next.urls import pages
from tests.support import BASE, WITH_BASE, write_app, write_urlconf
from tests.support.urlconfs import MAIN_HOST, SUB_HOST, two_hosts


_SHOP = (200, [f"{BASE}/shop/about/"])
_PRESS = (200, [f"{BASE}/press/about/"])
_REFUSED = (404, [])
_ROOT_INCLUDE = '"", include("next.urls")'


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


def _hosts(root: Path, broken: str | None = None) -> AbstractContextManager[None]:
    """Mount the tree of `shop` on the main host and that of `press` on the other."""
    urlconfs = []
    for app in ("shop", "press"):
        write_app(root, app, {"pages": ("about",)})
        source = "1/0\n" if app == broken else ""
        (root / app / "pages" / "sitemap.py").write_text(source)
        urlconfs.append(
            write_urlconf(
                root,
                f"{app}_sitemap_urls",
                f'path("{app}/", pages("{app}"))',
                'path("", include("next.urls"))',
            )
        )
    main, sub = urlconfs
    return two_hosts(root, "shop", "press", main=main, sub=sub, framework=WITH_BASE)


def _sitemap(
    client: Client, host: str, url: str = "/sitemap.xml"
) -> tuple[int, list[str]]:
    response = client.get(url, HTTP_HOST=host)
    if response.status_code != 200:
        return response.status_code, []
    return 200, [url.loc for url in parse_sitemap(response)]


class TestSitemapPerHost:
    """`/sitemap.xml` lists the addresses of the URLconf that answers it alone."""

    @pytest.mark.parametrize(
        "order",
        [
            pytest.param((MAIN_HOST, SUB_HOST), id="main-first"),
            pytest.param((SUB_HOST, MAIN_HOST), id="sub-first"),
        ],
    )
    def test_each_host_lists_its_own_addresses(self, tmp_path, order) -> None:
        client = Client()

        with _hosts(tmp_path):
            answers = {host: _sitemap(client, host) for host in order}

        assert answers == {MAIN_HOST: _SHOP, SUB_HOST: _PRESS}

    @pytest.mark.parametrize(
        ("broken", "expected"),
        [
            pytest.param("press", {MAIN_HOST: _SHOP, SUB_HOST: _REFUSED}, id="sub"),
            pytest.param("shop", {MAIN_HOST: _REFUSED, SUB_HOST: _PRESS}, id="main"),
        ],
    )
    def test_a_broken_source_refuses_the_sitemap_of_its_host_alone(
        self, tmp_path, broken, expected
    ) -> None:
        client = Client()

        with _hosts(tmp_path, broken):
            answers = {host: _sitemap(client, host) for host in expected}

        assert answers == expected

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            pytest.param(
                "/sitemap-site.xml", {MAIN_HOST: _SHOP, SUB_HOST: _PRESS}, id="shared"
            ),
            pytest.param(
                "/sitemap-site-2.xml",
                {MAIN_HOST: _REFUSED, SUB_HOST: _REFUSED},
                id="numbered",
            ),
        ],
    )
    def test_a_section_name_two_hosts_share_takes_no_number(
        self, tmp_path, url, expected
    ) -> None:
        client = Client()
        hosts = _hosts(tmp_path)
        for app in ("shop", "press"):
            source = tmp_path / app / "pages" / "sitemap.py"
            source.write_text('section = "site"\n')

        with hosts:
            answers = {host: _sitemap(client, host, url) for host in expected}

        assert answers == expected

    def test_a_stored_sitemap_stays_with_its_urlconf_on_one_host(
        self, tmp_path
    ) -> None:
        hosts = _hosts(tmp_path)
        for app in ("shop", "press"):
            (tmp_path / app / "pages" / "sitemap.py").write_text("cache = 60\n")

        with hosts:
            shop = _sitemap(Client(), MAIN_HOST)
            with override_settings(HOST_URLCONFS={MAIN_HOST: "press_sitemap_urls"}):
                press = _sitemap(Client(), MAIN_HOST)

        assert (shop, press) == (_SHOP, _PRESS)

    @pytest.mark.parametrize(
        ("prefixes", "listed"),
        [
            pytest.param(("shop/", "again/"), "shop", id="shop-first"),
            pytest.param(("again/", "shop/"), "again", id="again-first"),
        ],
    )
    def test_a_tree_included_twice_is_listed_at_its_first_address(
        self, tmp_path, prefixes, listed
    ) -> None:
        write_app(tmp_path, "shop", {"pages": ("about",)})
        (tmp_path / "shop" / "pages" / "sitemap.py").write_text("")
        urlconf = write_urlconf(
            tmp_path,
            "twice_sitemap_urls",
            *(
                f'path("{prefix}", pages("shop", namespace="{prefix[:-1]}"))'
                for prefix in prefixes
            ),
            'path("", include("next.urls"))',
        )

        with two_hosts(
            tmp_path, "shop", main=urlconf, sub=urlconf, framework=WITH_BASE
        ):
            answer = _sitemap(Client(), MAIN_HOST)

        assert answer == (200, [f"{BASE}/{listed}/about/"])

    @pytest.mark.parametrize(
        ("entries", "listed"),
        [
            pytest.param(
                ('"old/", include("next.urls", namespace="old")', _ROOT_INCLUDE),
                "",
                id="named-first",
            ),
            pytest.param(
                ('"t/<slug:x>/", include("next.urls", namespace="t")', _ROOT_INCLUDE),
                "",
                id="parameter-first",
            ),
            pytest.param(
                (_ROOT_INCLUDE, '"new/", include("next.urls", namespace="new")'),
                "",
                id="named-last",
            ),
            pytest.param(
                (
                    '"a/", include("next.urls", namespace="a")',
                    '"b/", include("next.urls", namespace="b")',
                ),
                "a/",
                id="both-named",
            ),
        ],
    )
    def test_a_second_include_of_the_framework_keeps_the_plain_address(
        self, tmp_path, entries, listed
    ) -> None:
        write_app(tmp_path, "shop", {"pages": ("about",)})
        (tmp_path / "shop" / "pages" / "sitemap.py").write_text("")
        urlconf = write_urlconf(
            tmp_path,
            "framework_twice_urls",
            *(f"path({entry})" for entry in entries),
            'path("", include("next.seo.urls"))',
        )

        with two_hosts(
            tmp_path, "shop", main=urlconf, sub=urlconf, framework=WITH_BASE
        ):
            answer = _sitemap(Client(), MAIN_HOST)

        assert answer == (200, [f"{BASE}/{listed}about/"])

    def test_a_urlconf_made_per_request_lists_its_own_addresses(
        self, tmp_path, monkeypatch
    ) -> None:
        for app in ("shop", "press"):
            write_app(tmp_path, app, {"pages": ("about",)})
            (tmp_path / app / "pages" / "sitemap.py").write_text("")
        main = write_urlconf(
            tmp_path,
            "declaring_sitemap_urls",
            'path("shop/", pages("shop"))',
            'path("press/", pages("press"))',
            'path("", include("next.urls"))',
        )
        tenant = ModuleType(f"tenant_sitemap_urls_{uuid.uuid4().hex}")
        monkeypatch.setitem(sys.modules, tenant.__name__, tenant)

        with two_hosts(
            tmp_path,
            "shop",
            "press",
            main=main,
            sub=tenant.__name__,
            declared=[],
            framework=WITH_BASE,
        ):
            tenant.urlpatterns = [
                path("tenant/", pages("press")),
                path("", include("next.urls")),
            ]
            answer = _sitemap(Client(), SUB_HOST)

        assert answer == (200, [f"{BASE}/tenant/about/"])
