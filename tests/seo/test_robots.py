import logging
import types
from pathlib import Path

import pytest
from django.http import HttpRequest
from django.test import RequestFactory

from next.deps import Depends
from next.errors import AsyncCallableError
from next.pages.responses import NO_STORE, cache_control
from next.seo import RobotsRule
from next.seo.discovery import BrokenSource, declared_cache
from next.seo.robots import (
    DeclaredRobots,
    declared_rules,
    is_sitemap_url,
    load_robots,
    module_file,
    render_group,
    render_robots,
    rule_pattern,
    rules_of,
)
from tests.support import (
    bound_dependency,
    touch_later,
    write_packaged_robots,
    write_robots,
)


def _module(**attributes: object) -> types.ModuleType:
    module = types.ModuleType("robots")
    for name, value in attributes.items():
        setattr(module, name, value)
    return module


def _host_sitemaps(request: HttpRequest) -> list[str]:
    return [f"https://{request.get_host()}/sitemap-site.xml"]


def _unsafe_sitemaps(request: HttpRequest) -> list[str]:
    return [*_host_sitemaps(request), "https://x.example/a.xml\nUser-agent: evil"]


class TestRender:
    """Groups render in order, an empty one allowing everything, sitemaps last."""

    def test_no_rules_allow_everything_explicitly(self) -> None:
        assert render_robots((), ()) == "User-agent: *\nDisallow:\n"

    def test_an_empty_group_before_another_keeps_its_own_rule(self) -> None:
        text = render_robots(
            (RobotsRule(), RobotsRule(user_agent="BadBot", disallow="/")), ()
        )
        assert text == ("User-agent: *\nDisallow:\n\nUser-agent: BadBot\nDisallow: /\n")

    def test_groups_render_in_order_with_every_sitemap_last(self) -> None:
        rules = (
            RobotsRule(user_agent="*", disallow=["/private/"], crawl_delay=10),
            RobotsRule(user_agent=("a", "b"), allow=["/"], crawl_delay=0.5),
        )
        text = render_robots(
            rules, ("https://acme.example/sitemap.xml", "https://cdn.example/news.xml")
        )
        assert text == (
            "User-agent: *\n"
            "Disallow: /private/\n"
            "Crawl-delay: 10\n"
            "\n"
            "User-agent: a\n"
            "User-agent: b\n"
            "Allow: /\n"
            "Crawl-delay: 0.5\n"
            "\n"
            "Sitemap: https://acme.example/sitemap.xml\n"
            "Sitemap: https://cdn.example/news.xml\n"
        )

    def test_an_allow_alone_needs_no_empty_disallow(self) -> None:
        assert render_group(RobotsRule(allow="/")) == "User-agent: *\nAllow: /"


class TestDeclaredRules:
    """The robots module lists its groups or resolves them per request."""

    def test_a_list_keeps_only_the_groups(self) -> None:
        rule = RobotsRule(disallow="/x/")
        assert rules_of([rule, "junk"]) == (rule,)
        assert rules_of("junk") == ()
        assert declared_rules(_module(rules=(rule,))) == (rule,)
        assert declared_rules(_module()) == ()

    def test_a_callable_is_left_to_the_request(self) -> None:
        assert declared_rules(_module(rules=list)) == ()

    def test_a_callable_takes_the_request_through_the_resolver(self) -> None:
        def rules(request: HttpRequest) -> list[RobotsRule]:
            return [
                RobotsRule(user_agent="Bingbot", disallow=f"/{request.get_host()}/")
            ]

        robots = DeclaredRobots(Path("robots.py"), _module(rules=rules))
        request = RequestFactory().get("/robots.txt", HTTP_HOST="testserver")
        assert robots.rules(request) == (
            RobotsRule(user_agent="Bingbot", disallow="/testserver/"),
        )

    def test_a_callable_reads_an_async_named_dependency(self) -> None:
        async def agent() -> str:
            return "Bingbot"

        def rules(agent: str = Depends("async_agent")) -> list[RobotsRule]:
            return [RobotsRule(user_agent=agent, disallow="/")]

        robots = DeclaredRobots(Path("robots.py"), _module(rules=rules))
        with bound_dependency("async_agent", agent):
            assert robots.rules(None) == (
                RobotsRule(user_agent="Bingbot", disallow="/"),
            )

    def test_an_async_callable_is_still_refused(self) -> None:
        async def rules() -> list[RobotsRule]:
            return []

        robots = DeclaredRobots(Path("robots.py"), _module(rules=rules))
        with pytest.raises(AsyncCallableError, match="is async") as caught:
            robots.rules(None)
        assert any("robots.py" in note for note in caught.value.__notes__)

    def test_the_render_puts_the_own_sitemap_first(self) -> None:
        module = _module(
            rules=[RobotsRule(disallow="/x/")],
            sitemaps=["https://cdn.example/news.xml"],
        )
        robots = DeclaredRobots(Path("robots.py"), module)
        assert robots.render(None, "https://acme.example/sitemap.xml").endswith(
            "Sitemap: https://acme.example/sitemap.xml\n"
            "Sitemap: https://cdn.example/news.xml\n"
        )
        assert "Sitemap: https://acme" not in robots.render(None, None)

    @pytest.mark.parametrize(
        ("declared", "expected"),
        [
            (
                ["https://cdn.example/news.xml", "not a url"],
                ("https://cdn.example/news.xml",),
            ),
            ("https://x.example", ()),
            (_host_sitemaps, ("https://testserver/sitemap-site.xml",)),
            (_unsafe_sitemaps, ("https://testserver/sitemap-site.xml",)),
        ],
        ids=["list", "string", "callable", "callable-with-an-invalid-url"],
    )
    def test_sitemaps_keep_the_absolute_urls_for_the_request(
        self, declared, expected
    ) -> None:
        robots = DeclaredRobots(Path("robots.py"), _module(sitemaps=declared))
        request = RequestFactory().get("/robots.txt")
        assert robots.sitemaps(request) == expected

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (3600, cache_control({"public": True, "max_age": 3600})),
            (0, cache_control({"public": True, "max_age": 0})),
            ({"max_age": 60}, cache_control({"public": True, "max_age": 60})),
            (
                {"max_age": 60, "immutable": True, "vary": ["Accept"]},
                cache_control(
                    {
                        "public": True,
                        "max_age": 60,
                        "immutable": True,
                        "vary": ["Accept"],
                    }
                ),
            ),
            ({"public": True}, cache_control({"public": True})),
            (False, NO_STORE),
            (
                {"no_store": True, "max_age": 60},
                cache_control({"no_store": True, "max_age": 60}),
            ),
            ({"no_cache": True}, cache_control({"no_cache": True})),
            ({"vary": ["Accept"]}, cache_control({"vary": ["Accept"]})),
            ({"s_maxage": 60}, cache_control({"s_maxage": 60})),
            (None, None),
            (-1, None),
            (True, None),
            ("60", None),
            (lambda: 60, None),
        ],
    )
    def test_the_cache_reads_every_static_page_form(self, value, expected) -> None:
        assert declared_cache(_module(cache=value)) == expected
        assert DeclaredRobots(Path("r.py"), _module(cache=value)).cache == expected

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://acme.example/sitemap.xml", True),
            ("http://acme.example/s.xml", True),
            ("/sitemap.xml", False),
            ("ftp://acme.example/s.xml", False),
            ("https://acme.example/s.xml\nUser-agent: evil", False),
            ("https:///s.xml", False),
            ("https://[::1/s.xml", False),
            (3, False),
        ],
    )
    def test_a_sitemap_line_is_an_absolute_http_url(self, url, expected) -> None:
        assert is_sitemap_url(url) is expected


class TestLoadRobots:
    """The module a dotted path names loads through the import system."""

    def test_a_module_that_imports_is_declared(self, tmp_path, monkeypatch) -> None:
        robots = write_robots(tmp_path, monkeypatch, "rules = []\n")
        source = load_robots(robots.name)
        assert isinstance(source, DeclaredRobots)
        assert (source.path, source.module.rules) == (robots.path, [])

    def test_a_raising_module_keeps_its_cause_and_logs_once(
        self, tmp_path, monkeypatch, caplog
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, "raise RuntimeError('boom')\n")
        with caplog.at_level(logging.ERROR, logger="next.seo"):
            source = load_robots(robots.name)
        assert isinstance(source, BrokenSource)
        assert source.path == robots.path
        assert isinstance(source.cause, RuntimeError)
        assert source.stamps[0][0] == robots.path
        assert source.stamps[0][1] is not None
        assert caplog.text.count(f"{robots.name} failed to import") == 1

    @pytest.mark.parametrize(
        "helper_source",
        ["raise RuntimeError('boom')\n", "def broken(:\n"],
        ids=["raising-helper", "syntax-error-helper"],
    )
    def test_a_failed_import_watches_every_file_it_ran_through(
        self, tmp_path, monkeypatch, helper_source
    ) -> None:
        helper = write_robots(tmp_path, monkeypatch, helper_source)
        robots = write_robots(tmp_path, monkeypatch, f"import {helper.name}\n")
        source = load_robots(robots.name)
        assert isinstance(source, BrokenSource)
        watched = [path for path, _stamp in source.stamps]
        assert watched[0] == robots.path
        assert helper.path in watched
        assert source.stale() is False
        touch_later(helper.path, "rules = []\n")
        assert source.stale() is True

    @pytest.mark.parametrize(
        ("package_source", "raised"),
        [
            ("1/0\n", ZeroDivisionError),
            ("import absent_dependency_name\n", ModuleNotFoundError),
        ],
        ids=["raising", "missing-dependency"],
    )
    def test_a_raising_parent_package_keeps_its_cause_without_a_path(
        self, tmp_path, monkeypatch, package_source, raised
    ) -> None:
        robots = write_packaged_robots(tmp_path, monkeypatch, package_source)
        source = load_robots(robots.name)
        assert isinstance(source, BrokenSource)
        assert source.path is None
        assert type(source.cause) is raised
        assert robots.path.parent / "__init__.py" in [p for p, _s in source.stamps]

    @pytest.mark.parametrize(
        "dotted",
        ["absent_robots_name", "absent_package.robots", ".relative", "sys"],
        ids=["no-module", "no-package", "relative", "built-in"],
    )
    def test_a_name_without_a_module_file_holds_no_path(self, dotted) -> None:
        source = load_robots(dotted)
        assert module_file(dotted) is None
        assert source == BrokenSource(None)
        assert source.stale() is False


class TestRulePattern:
    """A robots path matches like a crawler, `*` anywhere and `$` at the end."""

    @pytest.mark.parametrize(
        ("rule", "path", "matches"),
        [
            ("/private/", "/private/x", True),
            ("/private/", "/public/", False),
            ("/*.pdf$", "/a/b.pdf", True),
            ("/*.pdf$", "/a/b.pdf?x", False),
            ("*", "/anything", True),
        ],
    )
    def test_matches_like_a_crawler(self, rule, path, matches) -> None:
        assert (rule_pattern(rule).match(path) is not None) is matches
