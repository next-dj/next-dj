import pytest
from django.conf import settings
from django.test import override_settings

from next.seo.checks import (
    check_seo_route_collisions,
    check_seo_routes_at_host_root,
    check_seo_routes_behind_static_root,
)
from tests.support import (
    NAMESPACED_URLCONF,
    PREFIX_ONLY_URLCONF,
    PREFIXED_URLCONF,
    SHADOWED_URLCONF,
    USER_URLCONF,
    check_ids,
    installed_apps,
    routed,
    write_app,
    write_tree,
    write_urlconf,
)


ROBOTS_NAMED = {"SEO": {"ROBOTS": "absent_robots_name"}}


class TestRouteCollisions:
    """A page on a served SEO address is an error (`next.seo.E006`)."""

    def test_a_page_on_a_served_address_is_an_error(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("sitemap.xml", "sitemap-a.xml", "robots.txt"),
            sitemap="",
        )
        with routed(root, **ROBOTS_NAMED):
            messages = check_seo_route_collisions()
        assert check_ids(messages) == ["next.seo.E006"] * 3
        assert {m.obj for m in messages} == {
            str(root / "sitemap.xml" / "page.py"),
            str(root / "sitemap-a.xml" / "page.py"),
            str(root / "robots.txt" / "page.py"),
        }

    def test_the_message_names_the_page_path_and_the_served_address(
        self, tmp_path
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("sitemap.xml",), sitemap="")
        with routed(root):
            [message] = check_seo_route_collisions()
        assert message.msg == (
            f"{root / 'sitemap.xml' / 'page.py'} routes /sitemap.xml/, beside the "
            "/sitemap.xml the framework serves from the SEO sources, so crawlers and "
            "visitors reach two different documents. Rename the directory."
        )

    def test_a_nested_trail_takes_no_section_address(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("sitemap-a/b.xml", "sitemap-.xml"), sitemap=""
        )
        with routed(root):
            assert check_seo_route_collisions() == []

    def test_a_page_on_the_address_passes_without_a_source(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("sitemap.xml", "robots.txt"))
        with routed(root):
            assert check_seo_route_collisions() == []


class TestRoutesAtHostRoot:
    """The SEO routes resolve at the host root or warn (next.seo.W005)."""

    def test_routes_under_a_prefix_warn(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, urlconf=PREFIX_ONLY_URLCONF, **ROBOTS_NAMED):
            messages = check_seo_routes_at_host_root()
        assert check_ids(messages) == ["next.seo.W005", "next.seo.W005"]
        assert messages[0].msg.startswith("/sitemap.xml does not resolve")
        assert messages[1].msg.startswith("/robots.txt does not resolve")
        assert "include('next.seo.urls')" in messages[0].msg
        assert all(m.obj is settings for m in messages)

    def test_a_urlpattern_ahead_of_the_framework_warns(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, urlconf=SHADOWED_URLCONF, **ROBOTS_NAMED):
            messages = check_seo_routes_at_host_root()
        assert check_ids(messages) == ["next.seo.W005", "next.seo.W005"]
        assert "/sitemap.xml resolves to tests.support.sites.mine" in messages[0].msg
        assert "/robots.txt resolves to tests.support.sites.mine" in messages[1].msg

    @pytest.mark.parametrize(
        "urlconf",
        [NAMESPACED_URLCONF, PREFIXED_URLCONF, USER_URLCONF],
        ids=["next_urls_at_root", "host_root_mount", "pattern_behind_the_include"],
    )
    def test_the_framework_route_at_the_host_root_passes(
        self, tmp_path, urlconf: str
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, urlconf=urlconf, **ROBOTS_NAMED):
            assert check_seo_routes_at_host_root() == []


class TestRoutesBehindStaticRoot:
    """A `WHITENOISE_ROOT` file on a mounted SEO address warns (`next.seo.W018`)."""

    @pytest.mark.parametrize("mounted", [True, False], ids=["mounted", "unmounted"])
    @pytest.mark.parametrize("name", ["robots.txt", "sitemap.xml", "sitemap-a.xml"])
    def test_a_static_file_on_a_mounted_address_warns(
        self, tmp_path, name, mounted
    ) -> None:
        public = tmp_path / "public"
        (public / "assets").mkdir(parents=True)
        (public / "index.html").write_text("")
        (public / name).write_text("")
        root = write_tree(tmp_path / "pages", sitemap="" if mounted else None)
        robots = "absent_robots_name" if mounted else None
        with (
            routed(root, SEO={"ROBOTS": robots}),
            override_settings(WHITENOISE_ROOT=public),
        ):
            messages = check_seo_routes_behind_static_root()
        assert check_ids(messages) == ["next.seo.W018"] * mounted
        assert [m.obj for m in messages] == [str(public / name)] * mounted
        assert all(f"answers /{name} before URL" in m.msg for m in messages)

    @pytest.mark.parametrize("value", [None, ""], ids=["none", "empty"])
    def test_an_unset_static_root_reads_no_file(
        self, tmp_path, monkeypatch, value
    ) -> None:
        (tmp_path / "robots.txt").write_text("")
        monkeypatch.chdir(tmp_path)
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, **ROBOTS_NAMED), override_settings(WHITENOISE_ROOT=value):
            assert check_seo_routes_behind_static_root() == []


class TestMountedTreeRouteCollisions:
    """A page collides with a served address only where its prefix routes it."""

    @pytest.mark.parametrize(
        ("entry", "collides"),
        [
            ('path("", include("next.urls"))', True),
            ('path("", pages("shop"))', True),
            ('path("shop/", pages("shop"))', False),
        ],
        ids=["unprefixed", "pages_at_root", "pages_under_prefix"],
    )
    def test_a_sitemap_named_page(self, tmp_path, entry, collides) -> None:
        write_app(tmp_path, "shop", {"pages": ("", "sitemap.xml")})
        (tmp_path / "shop" / "pages" / "sitemap.py").write_text("")
        urlconf = write_urlconf(
            tmp_path, "collide_urls", entry, 'path("", include("next.seo.urls"))'
        )

        with installed_apps(tmp_path, "shop", urlconf=urlconf):
            messages = check_seo_route_collisions()

        assert check_ids(messages) == (["next.seo.E006"] if collides else [])
