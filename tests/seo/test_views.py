import logging
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import PropertyMock, patch

import pytest
from django.conf import settings
from django.core.cache import cache
from django.template import TemplateSyntaxError
from django.template.response import SimpleTemplateResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import NoReverseMatch, reverse

from next.conf import next_framework_settings
from next.pages.loaders import has_load_errors
from next.seo import SitemapTrailError, views
from next.seo.manager import seo_manager
from next.testing import override_next_settings, parse_sitemap
from tests.seo.sources import CALLS
from tests.support import (
    BASE,
    CLOSED_SITE,
    I18N,
    I18N_URLCONF,
    NOINDEX,
    PREFIXED_URLCONF,
    SEO_I18N_AFTER_URLCONF,
    SEO_I18N_PREFIXED_URLCONF,
    SEO_I18N_URLCONF,
    USER_URLCONF,
    WITH_BASE,
    routed,
    touch_later,
    write_page,
    write_robots,
    write_tree,
)
from tests.support.access import (
    login_required_middleware,
    login_required_setting,
    page_source,
    write_guard,
)


I18N_ROOT_URLCONFS = [SEO_I18N_URLCONF, SEO_I18N_AFTER_URLCONF]
HOSTS = {"ALLOWED_HOSTS": ["testserver", "req.example", "docs.example"]}
NOINDEX_TEXT = 'template = "x"\nmetadata = {"robots": "noindex, nofollow"}\n'
ITEMS = """
from datetime import date

from django.http import HttpRequest

from next import Depends
from next.seo import SitemapEntry, sitemap
from tests.seo.sources import CALLS


def slugs() -> list[str]:
    return ["a", "b"]


@sitemap.items("posts/[slug]")
def posts(request: HttpRequest, names: list[str] = Depends(slugs)):
    CALLS.append(request.path)
    for name in names:
        yield SitemapEntry(kwargs={"slug": name}, lastmod=date(2026, 1, 2))
    yield {"slug": "c"}
"""
DATED = """
from datetime import date

from next.seo import SitemapEntry, sitemap


@sitemap.items("posts/[slug]")
def posts():
    return [SitemapEntry(kwargs={"slug": "a"}, lastmod=date(2026, 1, 2))]
"""
STAMPED = """
from datetime import UTC, datetime

from next.seo import SitemapEntry, sitemap


@sitemap.items("docs/[slug]")
def docs():
    return [SitemapEntry(kwargs={"slug": "z"}, lastmod=datetime(2026, 1, 3, tzinfo=UTC))]
"""
NAMES = """
from next.seo import sitemap


@sitemap.items("tags/[str:name]")
def tags():
    return [{"name": "a&b c"}, {"name": "café"}]
"""
RAISING = """
from next.seo import sitemap
from tests.seo.sources import CALLS


@sitemap.items("posts/[slug]")
def posts():
    CALLS.append("call")
    raise RuntimeError("database down")
"""
UNKNOWN = """
from next.seo import sitemap


@sitemap.items("nope/[slug]")
def nope():
    return [{"slug": "a"}]
"""
CACHED = "cache = 60\n" + ITEMS
ROBOTS = """
from next.seo import RobotsRule

sitemaps = ["https://cdn.example/news.xml"]
rules = [
    RobotsRule(user_agent="*", disallow=["/private/"], crawl_delay=10),
    RobotsRule(user_agent=("a", "b"), allow=["/"]),
]
"""
HOST_RULES = """
from django.http import HttpRequest

from next.seo import RobotsRule


def rules(request: HttpRequest) -> list[RobotsRule]:
    groups = [
        RobotsRule(disallow=["/search/"]),
        RobotsRule(user_agent=("GPTBot", "ClaudeBot"), disallow="/"),
    ]
    if request.get_host().startswith("docs."):
        groups.append(RobotsRule(user_agent="Bingbot", crawl_delay=2))
    return groups
"""
URLSET = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
    'xmlns:xhtml="http://www.w3.org/1999/xhtml">\n{}\n</urlset>\n'
)
HOST_ROBOTS = """
from next.seo import RobotsRule

rules = [RobotsRule(user_agent="GPTBot", disallow="/")]
sitemaps = ["https://cdn.example/news.xml"]
"""
HOST_GROUPS = "User-agent: GPTBot\nDisallow: /\n\n"
OWN_SITEMAP = f"Sitemap: {BASE}/sitemap.xml\n"
CDN_SITEMAP = "Sitemap: https://cdn.example/news.xml\n"
OPENING = {"open": {"HTTP_X_OPEN": "1"}, "closed": {}}
HOST_SITEMAPS = """
from django.http import HttpRequest


def sitemaps(request: HttpRequest) -> list[str]:
    return [f"https://{request.get_host()}/sitemap-site.xml"]
"""
INJECTED = """
from next.seo import RobotsRule

rules = [RobotsRule(disallow="/x\\nUser-agent: evil\\nAllow: /")]
"""


def _opened_by_header(request) -> bool:
    return request is not None and request.headers.get("X-Open") == "1"


def _closed(request) -> bool:
    return False


@pytest.fixture(autouse=True)
def _fresh_calls() -> Iterator[None]:
    CALLS.clear()
    yield
    CALLS.clear()


def _locs(response) -> list[str]:
    return sorted(url.loc for url in parse_sitemap(response))


class TestNoSource:
    """Without a source the SEO routes are not mounted, so the project keeps the path."""

    def test_no_route_is_mounted_without_a_source(self, tmp_path) -> None:
        with routed(write_tree(tmp_path / "pages")):
            for name in ("sitemap", "robots"):
                with pytest.raises(NoReverseMatch):
                    reverse(f"next:{name}")
            assert Client().get("/sitemap.xml").status_code == 404
            assert Client().get("/robots.txt").status_code == 404

    def test_a_user_pattern_after_the_include_answers(self, tmp_path) -> None:
        with routed(write_tree(tmp_path / "pages"), urlconf=USER_URLCONF):
            sitemap = Client().get("/sitemap.xml")
            robots = Client().get("/robots.txt")
        assert (sitemap.status_code, sitemap.content) == (200, b"mine")
        assert (robots.status_code, robots.content) == (200, b"mine")

    def test_a_source_puts_the_framework_route_ahead(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch)
        with routed(root, urlconf=USER_URLCONF, **robots.seo):
            sitemap = Client().get("/sitemap.xml")
            robots = Client().get("/robots.txt")
        assert sitemap.status_code == robots.status_code == 200
        assert sitemap["Content-Type"] == "application/xml"
        assert sitemap.content.decode() == URLSET.format(
            "<url><loc>http://testserver/</loc></url>"
        )
        assert robots.content.decode() == (
            "User-agent: *\nDisallow:\n\nSitemap: http://testserver/sitemap.xml\n"
        )

    def test_the_views_answer_a_plain_404_without_a_source(self, tmp_path) -> None:
        factory = RequestFactory()
        with routed(write_tree(tmp_path / "pages")):
            for view, path in (
                (views.sitemap_view, "/sitemap.xml"),
                (views.robots_view, "/robots.txt"),
            ):
                response = view(factory.get(path))
                assert response.status_code == 404
                assert response["Content-Type"] == "text/plain; charset=utf-8"
                assert response.content == b"Not found"

    @override_settings(DEBUG=True)
    def test_debug_names_the_reason_in_the_body(self, tmp_path) -> None:
        factory = RequestFactory()
        with routed(write_tree(tmp_path / "pages")):
            for view, path, reason in (
                (
                    views.sitemap_view,
                    "/sitemap.xml",
                    b"No backend lists a sitemap, or the site is closed to search",
                ),
                (
                    views.robots_view,
                    "/robots.txt",
                    b"NEXT_FRAMEWORK['SEO']['ROBOTS'] names no robots module",
                ),
            ):
                response = view(factory.get(path))
                assert response.status_code == 404
                assert response["Content-Type"] == "text/plain; charset=utf-8"
                assert response.content == reason


class TestSafeMethods:
    """Every SEO view answers `GET` and `HEAD`, and 405 to anything else."""

    def test_head_answers_without_a_body_and_post_is_refused(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch)
        with routed(root, **WITH_BASE, **robots.seo):
            for path in ("/sitemap.xml", "/robots.txt"):
                head = Client().head(path)
                post = Client().post(path)
                assert head.status_code == 200, path
                assert head.content == b""
                assert post.status_code == 405, path
                assert post["Allow"] == "GET, HEAD"


class TestStaticSitemap:
    """A bare `sitemap.py` lists every static route a crawler may index."""

    def test_lists_every_static_route_and_nothing_else(self, tmp_path, client) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("", "about", "posts/[slug]", "admin/users"),
            sitemap="exclude = ['admin/*']\n",
        )
        write_page(root, "secret", NOINDEX)
        write_page(root, "hidden", NOINDEX_TEXT)
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert response.status_code == 200
        assert response["Content-Type"] == "application/xml"
        assert response["X-Robots-Tag"] == "noindex, noodp, noarchive"
        assert _locs(response) == [f"{BASE}/", f"{BASE}/about/"]

    @override_settings(**HOSTS)
    def test_without_a_site_url_the_request_host_is_the_origin(
        self, tmp_path, client
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        with routed(root):
            response = client.get("/sitemap.xml", HTTP_HOST="req.example")
        assert _locs(response) == ["http://req.example/about/"]

    def test_a_disallowed_host_answers_400(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        with routed(root):
            response = client.get("/sitemap.xml", HTTP_HOST="evil.example")
        assert response.status_code == 400

    def test_module_defaults_render_for_every_url(self, tmp_path, client) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("about",),
            sitemap="changefreq = 'weekly'\npriority = 0.4\n",
        )
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert response.status_code == 200
        assert response.content.decode() == URLSET.format(
            f"<url><loc>{BASE}/about/</loc><changefreq>weekly</changefreq>"
            "<priority>0.4</priority></url>"
        )

    def test_a_loc_escapes_every_character_it_carries(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("tags/[str:name]",), sitemap=NAMES)
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert response.content.decode() == URLSET.format(
            f"<url><loc>{BASE}/tags/a&amp;b%20c/</loc></url>"
            f"<url><loc>{BASE}/tags/caf%C3%A9/</loc></url>"
        )
        assert _locs(response) == [f"{BASE}/tags/a&b%20c/", f"{BASE}/tags/caf%C3%A9/"]

    @override_settings(**I18N)
    def test_an_accept_language_leaves_the_urls_alone(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        middleware = [
            *settings.MIDDLEWARE[:2],
            "django.middleware.locale.LocaleMiddleware",
            *settings.MIDDLEWARE[2:],
        ]
        with (
            override_settings(MIDDLEWARE=middleware),
            routed(root, urlconf=SEO_I18N_URLCONF, **WITH_BASE),
        ):
            english = Client().get("/sitemap.xml")
            german = Client().get("/sitemap.xml", HTTP_ACCEPT_LANGUAGE="de")
        assert english.content == german.content
        assert _locs(german) == [f"{BASE}/about/"]

    def test_a_broken_sitemap_py_answers_404_and_marks_no_page(
        self, tmp_path, client
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="1/0\n")
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
            assert has_load_errors() is False
        assert response.status_code == 404


class TestBrokenSources:
    """A `sitemap.py` that fails to import keeps its route, which answers 404."""

    def test_a_broken_sitemap_holds_its_route_and_logs_once(
        self, tmp_path, caplog
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="1/0\n")
        with (
            routed(root, **WITH_BASE),
            caplog.at_level(logging.ERROR, logger="next.seo"),
        ):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
        assert first.status_code == second.status_code == 404
        assert first.content == b"Not found"
        assert caplog.text.count(f"{root / 'sitemap.py'} failed to import") == 1

    def test_one_broken_tree_ships_no_partial_sitemap(self, tmp_path) -> None:
        good = write_tree(tmp_path / "a" / "pages", pages=("about",), sitemap="")
        broken = write_tree(tmp_path / "b" / "pages", pages=("team",), sitemap="1/0\n")
        with routed(good, broken, **WITH_BASE):
            index = Client().get("/sitemap.xml")
            section = Client().get("/sitemap-pages.xml")
        assert index.status_code == section.status_code == 404


class TestDeclaredItems:
    """`@sitemap.items` fills a dynamic route through the page URL."""

    def test_entries_reverse_through_the_page_url(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "posts/[slug]"), sitemap=ITEMS)
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        urls = parse_sitemap(response)
        assert sorted(url.loc for url in urls) == [
            f"{BASE}/",
            f"{BASE}/posts/a/",
            f"{BASE}/posts/b/",
            f"{BASE}/posts/c/",
        ]
        assert [url.lastmod for url in urls].count("2026-01-02") == 2
        assert "Last-Modified" not in response
        assert CALLS == ["/sitemap.xml"]

    def test_last_modified_needs_every_item_dated(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=DATED)
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert response["Last-Modified"] == "Fri, 02 Jan 2026 00:00:00 GMT"

    @override_settings(TIME_ZONE="America/Chicago")
    def test_a_date_renders_as_declared_west_of_utc(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=DATED)
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert parse_sitemap(response)[0].lastmod == "2026-01-02"
        assert response["Last-Modified"] == "Fri, 02 Jan 2026 06:00:00 GMT"

    def test_an_unknown_trail_answers_503_and_logs_once(self, tmp_path, caplog) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap=UNKNOWN)
        with routed(root), caplog.at_level(logging.ERROR, logger="next.seo"):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
        assert first.status_code == second.status_code == 503
        assert first["Retry-After"] == "300"
        assert first.content == b""
        [record] = [r for r in caplog.records if r.name == "next.seo.views"]
        assert "/sitemap.xml raised SitemapTrailError" in record.getMessage()

    def test_a_failing_template_answers_503(self, tmp_path, caplog, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=DATED)
        broken = PropertyMock(side_effect=TemplateSyntaxError("bad tag"))
        with (
            routed(root, **WITH_BASE),
            patch.object(SimpleTemplateResponse, "rendered_content", broken),
            caplog.at_level(logging.ERROR, logger="next.seo"),
        ):
            response = client.get("/sitemap.xml")
        assert response.status_code == 503
        assert response["Retry-After"] == "300"
        [record] = [r for r in caplog.records if r.name == "next.seo.views"]
        assert "/sitemap.xml raised TemplateSyntaxError" in record.getMessage()

    @override_settings(DEBUG=True)
    def test_debug_raises_an_unknown_trail(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap=UNKNOWN)
        with routed(root), pytest.raises(SitemapTrailError, match="nope") as caught:
            client.get("/sitemap.xml")
        assert "answers 503" in caught.value.__notes__[-1]

    def test_an_items_trail_under_exclude_lists_nothing(self, tmp_path, client) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("", "posts/[slug]"),
            sitemap="exclude = ['posts/*']\n" + ITEMS,
        )
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap.xml")
        assert _locs(response) == [f"{BASE}/"]
        assert CALLS == []


class TestIndex:
    """Several sections or pages answer an index that links each one."""

    def test_two_roots_answer_an_index_absolute_on_the_site_url(self, tmp_path) -> None:
        first = write_tree(tmp_path / "a" / "pages", pages=("about",), sitemap="")
        second = write_tree(tmp_path / "b" / "pages", pages=("team",), sitemap="")
        with routed(first, second, **WITH_BASE):
            index = Client().get("/sitemap.xml")
            sections = [
                Client().get("/sitemap-pages.xml"),
                Client().get("/sitemap-pages-2.xml"),
            ]
        assert index["Content-Type"] == "application/xml"
        assert index["X-Robots-Tag"] == "noindex, noodp, noarchive"
        assert _locs(index) == [
            f"{BASE}/sitemap-pages-2.xml",
            f"{BASE}/sitemap-pages.xml",
        ]
        assert "Last-Modified" not in index
        assert [_locs(section) for section in sections] == [
            [f"{BASE}/about/"],
            [f"{BASE}/team/"],
        ]

    def test_a_paginated_section_links_every_page(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("about", "team"), sitemap="limit = 1\n"
        )
        with routed(root, **WITH_BASE):
            index = Client().get("/sitemap.xml")
            first = Client().get("/sitemap-pages.xml")
            second = Client().get("/sitemap-pages.xml?p=2")
            missing = Client().get("/sitemap-pages.xml?p=3")
            garbled = Client().get("/sitemap-pages.xml?p=x")
            unknown = Client().get("/sitemap-other.xml")
        assert _locs(index) == [
            f"{BASE}/sitemap-pages.xml",
            f"{BASE}/sitemap-pages.xml?p=2",
        ]
        assert first.status_code == second.status_code == 200
        assert _locs(first) == [f"{BASE}/about/"]
        assert _locs(second) == [f"{BASE}/team/"]
        assert missing.status_code == garbled.status_code == unknown.status_code == 404

    def test_last_modified_takes_the_latest_when_every_section_is_dated(
        self, tmp_path, client
    ) -> None:
        first = write_tree(tmp_path / "a", pages=("posts/[slug]",), sitemap=DATED)
        second = write_tree(tmp_path / "b", pages=("docs/[slug]",), sitemap=STAMPED)
        with routed(first, second, **WITH_BASE):
            index = client.get("/sitemap.xml")
        assert index["Last-Modified"] == "Sat, 03 Jan 2026 00:00:00 GMT"
        assert [url.lastmod for url in parse_sitemap(index)] == [
            "2026-01-02T00:00:00+00:00",
            "2026-01-03T00:00:00+00:00",
        ]

    def test_an_undated_section_drops_the_header(self, tmp_path, client) -> None:
        first = write_tree(tmp_path / "a", pages=("about",), sitemap="")
        second = write_tree(tmp_path / "b", pages=("docs/[slug]",), sitemap=STAMPED)
        with routed(first, second, **WITH_BASE):
            index = client.get("/sitemap.xml")
        assert "Last-Modified" not in index

    @override_settings(**I18N)
    def test_i18n_alternates_travel_through_the_index_pages(
        self, tmp_path, client
    ) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("about",),
            sitemap="i18n = True\nalternates = True\nx_default = True\n",
        )
        with routed(root, urlconf=I18N_URLCONF, **WITH_BASE):
            [url, _german] = parse_sitemap(client.get("/sitemap.xml"))
        assert url.alternates == (
            ("en", f"{BASE}/about/"),
            ("de", f"{BASE}/de/about/"),
            ("x-default", f"{BASE}/about/"),
        )


class TestCache:
    """`cache` caches the view under a key the sources fingerprint."""

    @pytest.fixture(autouse=True)
    def _empty_cache(self) -> Iterator[None]:
        cache.clear()
        yield
        cache.clear()

    def test_the_sitemap_is_cached_and_a_plain_robots_is_not(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=CACHED)
        robots = write_robots(tmp_path, monkeypatch)
        with routed(root, **WITH_BASE, **robots.seo):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
            robots = Client().get("/robots.txt")
        assert first.content == second.content
        assert CALLS == ["/sitemap.xml"]
        assert "max-age=60" in second["Cache-Control"]
        assert "Cache-Control" not in robots

    def test_the_key_prefix_carries_the_fingerprint(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=CACHED)
        with (
            routed(root, **WITH_BASE),
            patch("next.seo.views.cache_page", wraps=views.cache_page) as wrapper,
        ):
            client.get("/sitemap.xml")
            fingerprint = seo_manager.fingerprint()
            urlconf = settings.ROOT_URLCONF
        wrapper.assert_called_once_with(
            60, key_prefix=f"next-seo-{fingerprint}-{urlconf}-1"
        )

    @pytest.mark.parametrize(
        "cached", ["3600", "{'max_age': 3600}"], ids=["int", "dict"]
    )
    def test_a_declared_robots_cache_caches_robots(
        self, tmp_path, monkeypatch, client, cached: str
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, f"cache = {cached}\n")
        with routed(write_tree(tmp_path / "pages"), **WITH_BASE, **robots.seo):
            response = client.get("/robots.txt")
        assert response["Cache-Control"] == "public, max-age=3600"

    @pytest.mark.parametrize(
        "order",
        [("open", "closed"), ("closed", "open")],
        ids=["open-first", "closed-first"],
    )
    def test_a_closed_copy_never_carries_the_sitemap_line(
        self, tmp_path, monkeypatch, order
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch, "cache = 60\n" + HOST_ROBOTS)
        site = {"URL": BASE, "INDEXABLE": _opened_by_header}
        with routed(root, SITE=site, **robots.seo):
            bodies = {
                kind: Client().get("/robots.txt", **OPENING[kind]).content.decode()
                for kind in order
            }
        assert bodies["open"] == HOST_GROUPS + OWN_SITEMAP + CDN_SITEMAP
        assert bodies["closed"] == HOST_GROUPS + CDN_SITEMAP

    def test_a_cache_dict_sets_its_directives_and_caches_its_age(
        self, tmp_path
    ) -> None:
        cached = "cache = {'public': True, 's_maxage': 300, 'vary': ['Accept']}\n"
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=cached + ITEMS
        )
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
        assert first["Cache-Control"].startswith("public, s-maxage=300")
        assert "Accept" in first["Vary"]
        assert second.content == first.content
        assert CALLS == ["/sitemap.xml"]

    @pytest.mark.parametrize("cached", ["60", "{'max_age': 60}"], ids=["int", "dict"])
    def test_an_age_alone_is_public_and_cached(self, tmp_path, cached: str) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("posts/[slug]",),
            sitemap=f"cache = {cached}\n" + ITEMS,
        )
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
        assert first["Cache-Control"] == second["Cache-Control"] == "public, max-age=60"
        assert second.content == first.content
        assert CALLS == ["/sitemap.xml"]

    @pytest.mark.parametrize(
        ("cached", "header"),
        [
            ("False", "private, no-store"),
            ("{'no_store': True, 'max_age': 60}", "no-store, max-age=60"),
        ],
    )
    def test_no_store_is_sent_and_never_cached(self, tmp_path, cached, header) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("posts/[slug]",),
            sitemap=f"cache = {cached}\n" + ITEMS,
        )
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            Client().get("/sitemap.xml")
        assert first["Cache-Control"] == header
        assert CALLS == ["/sitemap.xml", "/sitemap.xml"]

    def test_a_404_carries_no_declared_cache(self, tmp_path, client) -> None:
        root = write_tree(tmp_path / "pages", sitemap="cache = 60\n")
        with routed(root, **WITH_BASE):
            response = client.get("/sitemap-ghost.xml")
        assert response.status_code == 404
        assert "public" not in response.get("Cache-Control", "")

    def test_a_failing_items_callable_is_never_cached(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("posts/[slug]",),
            sitemap="cache = 60\n" + RAISING,
        )
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            second = Client().get("/sitemap.xml")
        assert first.status_code == second.status_code == 503
        assert "Cache-Control" not in first
        assert CALLS == ["call", "call"]

    def test_an_edited_cache_takes_effect_once_the_manager_resets(
        self, tmp_path
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=CACHED)
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            (root / "sitemap.py").write_text("cache = 120\n" + ITEMS)
            touch_later(root / "sitemap.py")
            seo_manager.reset()
            second = Client().get("/sitemap.xml")
            third = Client().get("/sitemap.xml")
        assert first["Cache-Control"] == "public, max-age=60"
        assert (
            second["Cache-Control"] == third["Cache-Control"] == "public, max-age=120"
        )
        assert CALLS == ["/sitemap.xml", "/sitemap.xml"]

    def test_without_cache_every_request_builds_afresh(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap=ITEMS)
        with routed(root, **WITH_BASE):
            first = Client().get("/sitemap.xml")
            Client().get("/sitemap.xml")
        assert CALLS == ["/sitemap.xml", "/sitemap.xml"]
        assert "Cache-Control" not in first


class TestReloadKeepsDeclaredItems:
    """A settings reload loads the sources again, so their entries stay."""

    def test_entries_survive_a_settings_reload(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "posts/[slug]"), sitemap=ITEMS)
        with routed(root, **WITH_BASE):
            before = _locs(Client().get("/sitemap.xml"))
            next_framework_settings.reload()
            after = _locs(Client().get("/sitemap.xml"))
        assert before == after
        assert f"{BASE}/posts/a/" in after


class TestRobots:
    """`/robots.txt` renders the groups of the module `SEO["ROBOTS"]` names."""

    def test_the_groups_render_with_every_sitemap_line(
        self, tmp_path, monkeypatch, client
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch, ROBOTS)
        with routed(root, **WITH_BASE, **robots.seo):
            response = client.get("/robots.txt")
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        assert response.content.decode() == (
            "User-agent: *\n"
            "Disallow: /private/\n"
            "Crawl-delay: 10\n"
            "\n"
            "User-agent: a\n"
            "User-agent: b\n"
            "Allow: /\n"
            "\n"
            f"Sitemap: {BASE}/sitemap.xml\n"
            "Sitemap: https://cdn.example/news.xml\n"
        )

    def test_an_empty_module_allows_everything(
        self, tmp_path, monkeypatch, client
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch)
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            response = client.get("/robots.txt")
        assert response.content.decode() == "User-agent: *\nDisallow:\n"

    @pytest.mark.parametrize(
        ("configured", "status"),
        [(False, 404), (True, 200)],
        ids=["none", "dotted-path"],
    )
    def test_the_route_follows_the_setting(
        self, tmp_path, monkeypatch, client, configured, status
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, HOST_ROBOTS)
        named = robots.name if configured else None
        with routed(write_tree(tmp_path / "pages"), SEO={"ROBOTS": named}):
            response = client.get("/robots.txt")
        served = response.content.decode() == HOST_GROUPS + CDN_SITEMAP
        assert (response.status_code, served) == (status, configured)

    @override_settings(**HOSTS)
    @pytest.mark.parametrize("host", ["req.example", "docs.example"])
    def test_the_sitemaps_callable_answers_per_host(
        self, tmp_path, monkeypatch, host
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, HOST_SITEMAPS)
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            response = Client().get("/robots.txt", HTTP_HOST=host)
        assert response.content.decode() == (
            f"User-agent: *\nDisallow:\n\nSitemap: https://{host}/sitemap-site.xml\n"
        )

    @override_settings(**HOSTS)
    def test_rules_resolve_per_request_host(self, tmp_path, monkeypatch) -> None:
        robots = write_robots(tmp_path, monkeypatch, HOST_RULES)
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            main = Client().get("/robots.txt", HTTP_HOST="req.example")
            docs = Client().get("/robots.txt", HTTP_HOST="docs.example")
            again = Client().get("/robots.txt", HTTP_HOST="docs.example")
        assert main.content.decode() == (
            "User-agent: *\n"
            "Disallow: /search/\n"
            "\n"
            "User-agent: GPTBot\n"
            "User-agent: ClaudeBot\n"
            "Disallow: /\n"
        )
        assert docs.content.decode().endswith(
            "User-agent: Bingbot\nDisallow:\nCrawl-delay: 2\n"
        )
        assert docs.content == again.content

    def test_an_injected_line_break_never_renders(
        self, tmp_path, monkeypatch, client
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, INJECTED)
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            response = client.get("/robots.txt")
        assert response.status_code == 503


class TestHostRobots:
    """`/robots.txt` publishes the rules of the host whether the site is open or not."""

    @pytest.mark.parametrize(
        ("site", "debug", "own", "stamped"),
        [
            ({"INDEXABLE": True}, False, True, False),
            ({"INDEXABLE": False}, False, False, True),
            ({"INDEXABLE": _closed}, False, False, True),
            ({}, True, True, True),
        ],
        ids=["open", "closed", "closed-by-callable", "auto-under-debug"],
    )
    def test_the_declared_groups_answer_on_every_site(
        self, tmp_path, monkeypatch, site, debug, own, stamped
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch, HOST_ROBOTS)
        with (
            override_settings(DEBUG=debug),
            routed(root, SITE={"URL": BASE, **site}, **robots.seo),
        ):
            response = Client().get("/robots.txt")
        assert response.status_code == 200
        assert response.content.decode() == (
            HOST_GROUPS + (OWN_SITEMAP if own else "") + CDN_SITEMAP
        )
        assert ("X-Robots-Tag" in response) is stamped

    @pytest.mark.parametrize(
        "site", [{"INDEXABLE": True}, {"INDEXABLE": False}], ids=["open", "closed"]
    )
    def test_a_module_that_fails_to_import_answers_503(
        self, tmp_path, monkeypatch, caplog, site
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, "1/0\n")
        with (
            routed(write_tree(tmp_path / "pages"), SITE=site, **robots.seo),
            caplog.at_level(logging.ERROR, logger="next.seo"),
        ):
            first = Client().get("/robots.txt")
            second = Client().get("/robots.txt")
        assert first.status_code == second.status_code == 503
        assert first["Retry-After"] == "300"
        assert first.content == b""
        assert caplog.text.count(f"{robots.name} failed to import") == 1


class TestClosedSite:
    """A site closed to search lists no URL and stamps noindex on what it serves."""

    def test_the_sitemap_answers_404_while_the_site_is_closed(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        with routed(root):
            assert Client().get("/sitemap.xml").status_code == 200
            with override_next_settings(SITE={"INDEXABLE": False}):
                assert Client().get("/sitemap.xml").status_code == 404
                assert Client().get("/sitemap-pages.xml").status_code == 404
            assert Client().get("/sitemap.xml").status_code == 200

    @pytest.mark.parametrize(
        ("path", "status", "tag"),
        [("/sitemap.xml", 404, None), ("/robots.txt", 200, "noindex, nofollow")],
    )
    def test_a_served_route_alone_carries_the_closed_header(
        self, tmp_path, monkeypatch, path, status, tag
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch)
        with routed(root, **CLOSED_SITE, **robots.seo):
            head = Client().head(path)
            post = Client().post(path)
        assert (head.status_code, head.get("X-Robots-Tag")) == (status, tag)
        assert (post.status_code, post.get("X-Robots-Tag")) == (405, None)

    @override_settings(DEBUG=True)
    def test_debug_under_auto_previews_the_sitemap_under_noindex(
        self, tmp_path
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        with routed(root):
            sitemap = Client().get("/sitemap.xml")
        assert sitemap.status_code == 200
        assert _locs(sitemap) == ["http://testserver/about/"]
        assert sitemap["X-Robots-Tag"] == "noindex, nofollow"

    @override_settings(DEBUG=True)
    def test_debug_keeps_an_explicitly_closed_site_closed(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        robots = write_robots(tmp_path, monkeypatch, HOST_ROBOTS)
        with routed(root, **CLOSED_SITE, **robots.seo):
            assert Client().get("/sitemap.xml").status_code == 404
            served = Client().get("/robots.txt")
        assert served.content.decode() == HOST_GROUPS + CDN_SITEMAP


class TestHostRootMount:
    """`next.seo.urls` at the host root serves a tree mounted under a prefix."""

    def test_the_seo_urls_serve_at_the_host_root_and_only_there(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        seo = write_robots(tmp_path, monkeypatch).seo
        with routed(root, urlconf=PREFIXED_URLCONF, **seo):
            assert reverse("next_seo:robots") == "/robots.txt"
            assert reverse("next_seo:sitemap") == "/sitemap.xml"
            assert reverse("next:sitemap") == "/prefix/sitemap.xml"
            robots = Client().get("/robots.txt")
            top = Client().get("/sitemap.xml")
            prefixed = Client().get("/prefix/sitemap.xml")
            prefixed_robots = Client().get("/prefix/robots.txt")
        assert robots.content.decode().endswith(
            "Sitemap: http://testserver/sitemap.xml\n"
        )
        assert _locs(top) == ["http://testserver/prefix/about/"]
        assert prefixed.status_code == prefixed_robots.status_code == 404

    def test_the_index_links_the_sections_under_the_serving_mount(
        self, tmp_path
    ) -> None:
        first = write_tree(tmp_path / "a", pages=("about",), sitemap="")
        second = write_tree(tmp_path / "b", pages=("team",), sitemap="")
        with routed(first, second, urlconf=PREFIXED_URLCONF):
            top = Client().get("/sitemap.xml")
            section = Client().get("/sitemap-a.xml")
            prefixed = Client().get("/prefix/sitemap-a.xml")
        assert _locs(top) == [
            "http://testserver/sitemap-a.xml",
            "http://testserver/sitemap-b.xml",
        ]
        assert _locs(section) == ["http://testserver/prefix/about/"]
        assert prefixed.status_code == 404

    @override_settings(**I18N)
    def test_a_prefixed_default_language_lists_every_prefixed_url(
        self, tmp_path
    ) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("", "about"),
            sitemap="i18n = True\nalternates = True\nx_default = True\n",
        )
        with routed(root, urlconf=SEO_I18N_PREFIXED_URLCONF, **WITH_BASE):
            response = Client().get("/sitemap.xml")
            copies = [
                Client().get(path) for path in ("/en/sitemap.xml", "/de/robots.txt")
            ]
        urls = parse_sitemap(response)
        assert [url.loc for url in urls] == [
            f"{BASE}/en/",
            f"{BASE}/de/",
            f"{BASE}/en/about/",
            f"{BASE}/de/about/",
        ]
        assert urls[3].alternates == (
            ("en", f"{BASE}/en/about/"),
            ("de", f"{BASE}/de/about/"),
            ("x-default", f"{BASE}/en/about/"),
        )
        assert [copy.status_code for copy in copies] == [404, 404]

    @override_settings(**I18N)
    @pytest.mark.parametrize("urlconf", I18N_ROOT_URLCONFS)
    def test_a_language_prefix_serves_no_copy(
        self, tmp_path, monkeypatch, urlconf
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("about",), sitemap="")
        seo = write_robots(tmp_path, monkeypatch).seo
        with routed(root, urlconf=urlconf, **seo):
            robots = Client().get("/robots.txt")
            top = Client().get("/sitemap.xml")
            copies = [
                Client().get("/de/sitemap.xml"),
                Client().get("/de/sitemap-pages.xml"),
                Client().get("/de/robots.txt"),
            ]
        assert robots.content.decode().endswith(
            "Sitemap: http://testserver/sitemap.xml\n"
        )
        assert _locs(top) == ["http://testserver/about/"]
        assert [copy.status_code for copy in copies] == [404, 404, 404]


@pytest.mark.parametrize(
    "view", [views.robots_view, views.sitemap_view], ids=["robots", "sitemap"]
)
def test_an_seo_view_is_exempt_from_the_login_middleware(view) -> None:
    assert view.login_required is False


@pytest.mark.django_db()
@pytest.mark.parametrize("path", ["/robots.txt", "/sitemap.xml"])
def test_an_anonymous_visitor_reads_it_under_the_login_middleware(
    tmp_path, monkeypatch, path: str, client
) -> None:
    root = write_tree(tmp_path / "pages", sitemap="")
    seo = write_robots(tmp_path, monkeypatch).seo
    with login_required_middleware(), routed(root, urlconf=USER_URLCONF, **seo):
        response = client.get(path)
    assert response.status_code == 200


def _closed_tree(root: Path) -> Path:
    write_tree(root, pages=("", "open"), sitemap="")
    write_page(root, "public", page_source("page.public()\n"))
    write_page(root, "login", page_source("page.login_required()\n"))
    write_page(
        root,
        "staff",
        page_source('page.permission_required("auth.view_user", inherit=True)\n'),
    )
    return root


@pytest.mark.django_db()
class TestClosedPagesInTheSitemap:
    """The sitemap lists only the static pages an anonymous request may open."""

    def test_a_declared_requirement_keeps_a_page_out(self, tmp_path, client) -> None:
        root = _closed_tree(tmp_path / "pages")
        with routed(root, urlconf=USER_URLCONF):
            response = client.get("/sitemap.xml")
        assert _locs(response) == [
            "http://testserver/",
            "http://testserver/open/",
            "http://testserver/public/",
        ]

    @pytest.mark.parametrize(
        "framing",
        [login_required_middleware, login_required_setting],
        ids=["middleware", "setting"],
    )
    def test_the_default_login_leaves_only_public_pages(
        self, tmp_path, framing, client
    ) -> None:
        root = _closed_tree(tmp_path / "pages")
        with routed(root, urlconf=USER_URLCONF):
            before = client.get("/sitemap.xml")
            with framing():
                closed = client.get("/sitemap.xml")
        assert len(_locs(before)) == 3
        assert _locs(closed) == ["http://testserver/public/"]

    def test_a_page_under_a_broken_chain_is_left_out(self, tmp_path, client) -> None:
        root = tmp_path / "pages"
        write_tree(root, pages=("",), sitemap="")
        write_page(root, "broken", page_source("raise RuntimeError('boom')\n"))
        write_page(root, "broken/child", page_source())
        with routed(root, urlconf=USER_URLCONF):
            response = client.get("/sitemap.xml")
        assert _locs(response) == ["http://testserver/"]

    def test_a_guard_page_is_left_out(self, tmp_path, client) -> None:
        root = tmp_path / "pages"
        write_tree(root, pages=("",), sitemap="")
        write_guard(root / "docs", "page.public(inherit=True)\n")
        write_page(root, "docs/intro", page_source())
        with routed(root, urlconf=USER_URLCONF):
            response = client.get("/sitemap.xml")
        assert _locs(response) == [
            "http://testserver/",
            "http://testserver/docs/intro/",
        ]
