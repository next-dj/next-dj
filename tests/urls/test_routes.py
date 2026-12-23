from pathlib import Path

import pytest
from django.urls import reverse

from next.intercept import Intercept, intercepts
from next.testing import capture_signals
from next.urls.routes import (
    PageRoute,
    Route,
    collect_routes,
    page_routes,
    with_intercepts,
)
from next.urls.signals import intercept_registered, route_registered
from next.utils import PageRoot, TreeMount
from tests.support import (
    ENTRY_ROUTER,
    file_router_config_entry,
    installed_apps,
    routers_from,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import zone_body


def _rows(root: Path) -> list[tuple[str, str, str]]:
    return [
        (route.url, route.name, str(route.file.relative_to(root)))
        for route in collect_routes()
    ]


def _project(root: Path, *entries: str) -> str:
    write_app(root, "wallets", {"pages": ("ops/[int:pk]",)})
    write_app(root, "blog", {"pages": ("", "about")})
    write_app(root, "audit", {"pages": ("log",)})
    return write_urlconf(root, "rows_urls", *entries)


class TestCollectRoutes:
    """One row per page in resolution order, from the URLconf root."""

    def test_every_tree_around_the_framework_include(self, tmp_path) -> None:
        urlconf = _project(
            tmp_path,
            'path("org/<int:org>/audit/", pages("audit"))',
            'path("app/", include("next.urls"))',
            'path("crew/", pages("blog", namespace="crew"))',
        )

        with installed_apps(tmp_path, "wallets", "blog", "audit", urlconf=urlconf):
            rows = _rows(tmp_path)

        assert rows == [
            ("/org/<int:org>/audit/log/", "audit:page_log", "audit/pages/log/page.py"),
            (
                "/app/ops/<int:pk>/",
                "next:page_ops_int_pk",
                "wallets/pages/ops/[int:pk]/page.py",
            ),
            ("/crew/", "crew:page_", "blog/pages/page.py"),
            ("/crew/about/", "crew:page_about", "blog/pages/about/page.py"),
        ]

    def test_a_tree_inside_a_namespaced_include_reverses_by_the_full_name(
        self, tmp_path
    ) -> None:
        urlconf = _project(
            tmp_path,
            'path("o/", include(([path("blog/", pages("blog"))], "outer"), '
            'namespace="outer"))',
        )

        with installed_apps(tmp_path, "wallets", "blog", "audit", urlconf=urlconf):
            rows = _rows(tmp_path)
            reversed_about = reverse("outer:blog:page_about")

        assert (
            "/o/blog/about/",
            "outer:blog:page_about",
            "blog/pages/about/page.py",
        ) in rows
        assert reversed_about == "/o/blog/about/"

    def test_auto_trees_are_listed_only_where_the_framework_is_included(
        self, tmp_path
    ) -> None:
        urlconf = _project(tmp_path, 'path("audit/", pages("audit"))')

        with installed_apps(tmp_path, "wallets", "blog", "audit", urlconf=urlconf):
            rows = _rows(tmp_path)

        assert [url for url, _name, _file in rows] == ["/audit/log/"]

    def test_the_rows_of_each_urlconf_follow_the_root_ones(self, tmp_path) -> None:
        main = _project(
            tmp_path,
            'path("a/", include("next.urls"))',
            'path("b/", include("next.urls", namespace="again"))',
        )
        sub = write_urlconf(
            tmp_path,
            "sub_rows_urls",
            'path("audit/", pages("audit"))',
            'path("blog/", pages("blog"))',
            'path("", include("next.urls"))',
        )

        with installed_apps(
            tmp_path,
            "wallets",
            "blog",
            "audit",
            urlconf=main,
            framework={"URLCONFS": [sub]},
        ):
            rows = [(row.urlconf, row.url, row.name) for row in collect_routes()]

        assert rows == [
            (main, "/a/ops/<int:pk>/", "next:page_ops_int_pk"),
            (main, "/b/ops/<int:pk>/", "again:page_ops_int_pk"),
            (sub, "/audit/log/", "audit:page_log"),
            (sub, "/blog/", "blog:page_"),
            (sub, "/blog/about/", "blog:page_about"),
            (sub, "/ops/<int:pk>/", "next:page_ops_int_pk"),
        ]

    def test_a_project_root_tree_and_a_virtual_page(self, tmp_path) -> None:
        site = tmp_path / "site"
        write_page(site, "contact")
        (site / "about").mkdir()
        (site / "about" / "template.djx").write_text("<p>about</p>\n")

        with installed_apps(tmp_path, dirs=[site]):
            routes = collect_routes()

        assert routes == [
            Route(
                url="/contact/",
                name="page_contact",
                file=site.resolve() / "contact" / "page.py",
                urlconf="next.urls",
            ),
            Route(
                url="/about/",
                name="page_about",
                file=site.resolve() / "about" / "template.djx",
                urlconf="next.urls",
            ),
        ]

    def test_a_page_whose_trail_does_not_parse_is_left_out(self, tmp_path) -> None:
        write_app(tmp_path, "shop", {"pages": ("cart", "item/[id]/[id]")})

        with installed_apps(tmp_path, "shop"):
            rows = _rows(tmp_path)

        assert [url for url, *_rest in rows] == ["/cart/"]

    def test_without_a_file_router_there_are_no_routes(self) -> None:
        with routers_from(ENTRY_ROUTER):
            routes = collect_routes()

        assert routes == []


class TestPageRoutes:
    """A page has one route per address of its tree, each with the kwargs it hands on."""

    @pytest.mark.parametrize(
        ("mounts", "entries", "expected"),
        [
            pytest.param(
                (
                    TreeMount("main", "a/<int:org>/", kwargs=frozenset({"org"})),
                    TreeMount("sub", "b/"),
                ),
                (),
                (
                    PageRoute(
                        "/a/<int:org>/log/<int:pk>/", frozenset({"org", "pk"}), "main"
                    ),
                    PageRoute("/b/log/<int:pk>/", frozenset({"pk"}), "sub"),
                ),
                id="mounted-twice",
            ),
            pytest.param(
                (),
                ('path("app/", include("next.urls"))',),
                (
                    PageRoute(
                        "/app/log/<int:pk>/", frozenset({"pk"}), "page_routes_urls"
                    ),
                ),
                id="with-next-urls",
            ),
            pytest.param(
                (),
                (),
                (PageRoute("/log/<int:pk>/", frozenset({"pk"}), ""),),
                id="not-included",
            ),
        ],
    )
    def test_a_route_per_address(self, tmp_path, mounts, entries, expected) -> None:
        urlconf = write_urlconf(tmp_path, "page_routes_urls", *entries)

        with installed_apps(tmp_path, urlconf=urlconf):
            found = page_routes(PageRoot(tmp_path, "x", mounts=mounts), "log/[int:pk]")

        assert found == expected

    def test_a_refused_trail_has_no_route(self, tmp_path) -> None:
        assert page_routes(PageRoot(tmp_path, "x"), "item/[id]/[id]") == ()


class TestOnlyRoutedPages:
    """The table lists the pages the router routes and nothing else on disk."""

    def test_a_page_without_a_body_source_is_left_out(self, tmp_path) -> None:
        write_app(tmp_path, "blog", {"pages": ("", "about")})
        write_page(tmp_path / "blog" / "pages", "draft", "title = 'no body'\n")

        with installed_apps(tmp_path, "blog"):
            rows = [route.url for route in collect_routes()]

        assert rows == ["/", "/about/"]

    def test_a_page_the_parser_refuses_is_left_out(self, tmp_path) -> None:
        write_app(tmp_path, "blog", {"pages": ("", "twice/[x]/[x]")})

        with installed_apps(tmp_path, "blog"):
            rows = [route.url for route in collect_routes()]

        assert rows == ["/"]


class TestRouteGroups:
    """The table lists a grouped page at its group-free URL and name."""

    def test_the_row_leaves_the_group_out_and_the_file_keeps_it(self, tmp_path) -> None:
        site = tmp_path / "site"
        page_file = write_page(site, "(auth)/login")

        with installed_apps(tmp_path, dirs=[site]):
            routes = collect_routes()

        assert routes == [
            Route(
                url="/login/",
                name="page_login",
                file=page_file.resolve(),
                urlconf="next.urls",
            )
        ]


def _intercept_site(root: Path) -> tuple[Path, Path]:
    target = write_page(root, "feed/photo")
    rule = write_page(root, "feed/(.)photo", PAGE_HEAD, body=zone_body("peek"))
    return target, rule


class TestWithIntercepts:
    """An intercept row follows the row of its target and carries its rule."""

    def test_the_row_follows_its_target(self, tmp_path) -> None:
        site = tmp_path / "site"
        target, rule = _intercept_site(site)
        write_page(site, "about")

        with installed_apps(tmp_path, dirs=[site]):
            routes = with_intercepts(collect_routes())

        assert [(route.url, route.name, route.file) for route in routes] == [
            ("/about/", "page_about", site.resolve() / "about" / "page.py"),
            ("/feed/photo/", "page_feed_photo", target.resolve()),
            ("/feed/photo/", "", rule.resolve()),
        ]
        assert routes[2].intercept == Intercept(target.resolve(), rule.resolve(), "(.)")
        assert routes[1].intercept is None

    def test_a_virtual_intercept_is_listed_by_its_template(self, tmp_path) -> None:
        site = tmp_path / "site"
        target = write_page(site, "feed/photo")
        directory = site / "feed" / "(.)photo"
        directory.mkdir(parents=True)
        (directory / "template.djx").write_text(zone_body("peek"))

        with installed_apps(tmp_path, dirs=[site]):
            routes = with_intercepts(collect_routes())

        assert [route.file for route in routes] == [
            target.resolve(),
            directory.resolve() / "template.djx",
        ]

    def test_rules_over_one_target_follow_in_file_order(self, tmp_path) -> None:
        site = tmp_path / "site"
        write_page(site, "feed/photo")
        near = write_page(site, "feed/(.)photo", PAGE_HEAD, body=zone_body("a"))
        far = write_page(site, "(...)feed/photo", PAGE_HEAD, body=zone_body("b"))

        with installed_apps(tmp_path, dirs=[site]):
            routes = with_intercepts(collect_routes())

        assert [route.file for route in routes[1:]] == [far.resolve(), near.resolve()]

    def test_a_tree_without_intercepts_comes_back_unchanged(self, tmp_path) -> None:
        site = tmp_path / "site"
        write_page(site, "feed/photo")

        with installed_apps(tmp_path, dirs=[site]):
            routes = collect_routes()

        assert with_intercepts(routes) == routes

    def test_a_tree_mounted_twice_lists_the_intercept_under_both_urls(
        self, tmp_path
    ) -> None:
        write_app(tmp_path, "blog", {"pages": ("feed/photo",)})
        write_page(
            tmp_path / "blog" / "pages",
            "feed/(.)photo",
            PAGE_HEAD,
            body=zone_body("peek"),
        )
        urlconf = write_urlconf(
            tmp_path,
            "twice_urls",
            'path("a/", pages("blog", namespace="a"))',
            'path("b/", pages("blog", namespace="b"))',
        )

        with installed_apps(tmp_path, "blog", urlconf=urlconf):
            routes = with_intercepts(collect_routes())

        assert [(route.url, route.intercept is not None) for route in routes] == [
            ("/a/feed/photo/", False),
            ("/a/feed/photo/", True),
            ("/b/feed/photo/", False),
            ("/b/feed/photo/", True),
        ]

    @pytest.mark.parametrize("cleared", [False, True], ids=["built", "cleared"])
    def test_a_cleared_table_lists_the_intercept_again(
        self, tmp_path, *, cleared: bool
    ) -> None:
        site = tmp_path / "site"
        target, rule = _intercept_site(site)

        with installed_apps(tmp_path, dirs=[site]):
            routes = collect_routes()
            if cleared:
                intercepts.clear()
            listed = with_intercepts(routes)

        assert [route.intercept for route in listed] == [
            None,
            Intercept(target.resolve(), rule.resolve(), "(.)"),
        ]


def _mounted_site(root: Path) -> tuple[Path, Path, str]:
    write_app(root, "blog", {"pages": ("feed/photo",)})
    pages = root / "blog" / "pages"
    rule = write_page(pages, "feed/(.)photo", PAGE_HEAD, body=zone_body("peek"))
    urlconf = write_urlconf(root, "mounted_urls", 'path("a/", pages("blog"))')
    return pages / "feed" / "photo" / "page.py", rule, urlconf


class TestPublishIntercepts:
    """A read of the table publishes every tree the routers route, built or not."""

    @pytest.mark.parametrize("built", [False, True], ids=["read-first", "built-first"])
    @pytest.mark.parametrize("mounted", [False, True], ids=["auto", "mounted"])
    def test_a_rule_is_found_and_announced_once(
        self, tmp_path, *, built: bool, mounted: bool
    ) -> None:
        if mounted:
            target, rule, urlconf = _mounted_site(tmp_path)
            context = installed_apps(tmp_path, "blog", urlconf=urlconf)
        else:
            target, rule = _intercept_site(tmp_path / "site")
            context = installed_apps(tmp_path, dirs=[tmp_path / "site"])

        with (
            context,
            capture_signals(route_registered, intercept_registered) as recorder,
        ):
            if built:
                collect_routes()
            found = intercepts.of(target.resolve())
            collect_routes()

        assert [found_rule.file for found_rule in found] == [rule.resolve()]
        assert len(recorder.events_for(intercept_registered)) == 1
        assert len(recorder.events_for(route_registered)) == 1

    @pytest.mark.parametrize("built", [False, True], ids=["read-first", "built-first"])
    @pytest.mark.parametrize(
        ("target_trail", "target_source"),
        [
            pytest.param("twice/[x]/[x]", 'template = "ok"\n', id="refused-trail"),
            pytest.param("feed/photo", "title = 'no body'\n", id="no-body"),
        ],
    )
    def test_an_unrouted_target_takes_no_rule(
        self, tmp_path, target_trail: str, target_source: str, *, built: bool
    ) -> None:
        site = tmp_path / "site"
        target = write_page(site, target_trail, target_source)
        head, _slash, tail = target_trail.rpartition("/")
        write_page(site, f"{head}/(.){tail}", PAGE_HEAD, body=zone_body("peek"))

        with installed_apps(tmp_path, dirs=[site]):
            if built:
                collect_routes()
            found = intercepts.of(target.resolve())

        assert found == ()

    def test_a_router_of_another_kind_beside_it_adds_no_rule(self, tmp_path) -> None:
        site = tmp_path / "site"
        target, rule = _intercept_site(site)

        with routers_from(ENTRY_ROUTER, file_router_config_entry(pages_dir=site)):
            found = intercepts.all()

        assert found == (Intercept(target.resolve(), rule.resolve(), "(.)"),)
