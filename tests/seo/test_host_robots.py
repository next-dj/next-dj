from collections.abc import Iterator

import pytest
from django.core.cache import cache
from django.test import Client

from tests.support import BASE, WITH_BASE, write_app, write_robots, write_urlconf
from tests.support.urlconfs import MAIN_HOST, SUB_HOST, two_hosts


_NEXT_URLS = 'path("", include("next.urls"))'
_RULES = "User-agent: *\nDisallow:\n"
_SITEMAP_LINE = f"\nSitemap: {BASE}/sitemap.xml\n"


@pytest.fixture(autouse=True)
def _empty_cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.mark.parametrize(
    "holders",
    [
        pytest.param(("shop",), id="root"),
        pytest.param(("press",), id="second"),
        pytest.param(("shop", "press"), id="both"),
        pytest.param((), id="neither"),
    ],
)
def test_robots_names_the_sitemap_of_its_host_alone(
    tmp_path, monkeypatch, holders
) -> None:
    for app in ("shop", "press"):
        write_app(tmp_path, app, {"pages": ("about",)})
    for app in holders:
        (tmp_path / app / "pages" / "sitemap.py").write_text("")
    main = write_urlconf(
        tmp_path, "robots_main_urls", 'path("shop/", pages("shop"))', _NEXT_URLS
    )
    sub = write_urlconf(
        tmp_path, "robots_sub_urls", 'path("press/", pages("press"))', _NEXT_URLS
    )
    robots = write_robots(tmp_path, monkeypatch, "cache = 60\n")
    client = Client()

    with two_hosts(
        tmp_path,
        "shop",
        "press",
        main=main,
        sub=sub,
        framework={**WITH_BASE, **robots.seo},
    ):
        bodies = {
            app: client.get("/robots.txt", HTTP_HOST=host).content.decode()
            for app, host in (("shop", MAIN_HOST), ("press", SUB_HOST))
        }

    assert bodies == {
        app: _RULES + (_SITEMAP_LINE if app in holders else "") for app in bodies
    }


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((MAIN_HOST, SUB_HOST), id="root-first"),
        pytest.param((SUB_HOST, MAIN_HOST), id="second-first"),
    ],
)
def test_the_sitemap_is_cached_as_the_trees_of_its_host_declare(
    tmp_path, order
) -> None:
    urlconfs = {}
    for place, app, age in (("main", "shop", 600), ("sub", "press", 60)):
        write_app(tmp_path, app, {"pages": ("about",)})
        (tmp_path / app / "pages" / "sitemap.py").write_text(f"cache = {age}\n")
        urlconfs[place] = write_urlconf(
            tmp_path, f"aged_{app}_urls", f'path("{app}/", pages("{app}"))', _NEXT_URLS
        )
    client = Client()

    with two_hosts(tmp_path, "shop", "press", **urlconfs, framework=WITH_BASE):
        ages = {
            host: client.get("/sitemap.xml", HTTP_HOST=host)["Cache-Control"]
            for host in order
        }

    assert ages == {MAIN_HOST: "public, max-age=600", SUB_HOST: "public, max-age=60"}
