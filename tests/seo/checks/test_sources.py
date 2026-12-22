from collections.abc import Iterator

import pytest
from django.contrib.sitemaps import Sitemap
from django.http import HttpRequest
from django.test import override_settings

from next.seo import SitemapBackend
from next.seo.checks import (
    check_seo_module_annotations,
    check_seo_module_attributes,
    check_seo_module_imports,
    check_sitemap_items_files,
    check_sitemap_on_closed_site,
    check_sitemaps_below_root,
)
from next.seo.checks.sources import imports_future_annotations
from next.seo.registry import SitemapItemsEntry, sitemap_items_registry
from tests.seo.sources import listed_elsewhere
from tests.support import (
    POSTS_ITEMS,
    check_ids,
    routed,
    write_packaged_robots,
    write_robots,
    write_tree,
)


FUTURE_ITEMS = "from __future__ import annotations\n" + POSTS_ITEMS


BAD_SITEMAP = """
changefreq = "sometimes"
priority = 2
limit = 50001
cache = -1
exclude = "admin/**"
languages = ["en", 1]
i18n = "yes"
alternates = 1
x_default = None
protocol = "ftp"
section = "not a slug"
"""


GOOD_SITEMAP = """
changefreq = "daily"
priority = 0.5
limit = 100
cache = 0
exclude = ["admin/**"]
languages = ["en", "de"]
i18n = True
alternates = True
x_default = False
protocol = "https"
section = "blog"
"""


BAD_ROBOTS = """
rules = [1]
sitemaps = ["/sitemap.xml", "https://a.example/s.xml\\nUser-agent: evil"]
cache = True
"""


GOOD_ROBOTS = """
from next.seo import RobotsRule

rules = [RobotsRule(user_agent="*", disallow=["/private/"])]
sitemaps = ["https://cdn.example/news.xml"]
cache = 3600
"""


CALLABLE_ROBOTS = """
from django.http import HttpRequest

from next.seo import RobotsRule


def rules(request: HttpRequest) -> list[RobotsRule]:
    return [RobotsRule()]


def sitemaps(request: HttpRequest) -> list[str]:
    return [f"https://{request.get_host()}/sitemap-site.xml"]
"""


REFUSED_RULE = """
from next.seo import RobotsRule

rules = [RobotsRule(disallow="/x\\nAllow: /")]
"""


class TestModuleImports:
    """A source failing to import is next.seo.E015, deferred ones next.seo.E016."""

    def test_a_sitemap_that_raises_is_reported_with_its_cause(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap='raise RuntimeError("boom")\n')
        with routed(root):
            messages = check_seo_module_imports()
        assert check_ids(messages) == ["next.seo.E015"]
        assert "RuntimeError: boom" in messages[0].msg
        assert messages[0].obj == str(root / "sitemap.py")

    @pytest.mark.parametrize(
        ("source", "cause"),
        [
            ('raise RuntimeError("boom")\n', "RuntimeError: boom"),
            (REFUSED_RULE, "RobotsRuleError: RobotsRule.disallow is"),
        ],
        ids=["raising", "refused-rule"],
    )
    def test_a_robots_module_that_raises_is_reported_with_its_cause(
        self, tmp_path, monkeypatch, source, cause
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, source)
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            [error] = check_seo_module_imports()
        assert error.id == "next.seo.E015"
        assert cause in error.msg
        assert error.obj == str(robots.path)

    def test_a_robots_module_whose_package_raises_is_reported_by_name(
        self, tmp_path, monkeypatch
    ) -> None:
        robots = write_packaged_robots(
            tmp_path, monkeypatch, 'raise RuntimeError("boom")\n'
        )
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            [error] = check_seo_module_imports()
        assert error.id == "next.seo.E015"
        assert "RuntimeError: boom" in error.msg
        assert error.obj == robots.name

    def test_deferred_annotations_are_refused_in_both_resolved_sources(
        self, tmp_path, monkeypatch
    ) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=FUTURE_ITEMS
        )
        robots = write_robots(
            tmp_path, monkeypatch, "from __future__ import annotations\n"
        )
        with routed(root, **robots.seo):
            assert check_seo_module_imports() == []
            messages = check_seo_module_annotations()
        assert check_ids(messages) == ["next.seo.E016", "next.seo.E016"]
        assert [m.obj for m in messages] == [str(root / "sitemap.py"), str(robots.path)]
        assert "__future__" in messages[0].msg

    def test_a_robots_module_without_a_file_is_left_to_the_settings_check(
        self, tmp_path
    ) -> None:
        with routed(write_tree(tmp_path / "pages"), SEO={"ROBOTS": "absent_robots"}):
            assert check_seo_module_imports() == []
            assert check_seo_module_annotations() == []

    @pytest.mark.parametrize(
        "content",
        [None, b"def broken(:\n", b"\xff\xfe\x00"],
        ids=["missing", "syntax_error", "undecodable"],
    )
    def test_an_unreadable_source_imports_no_future(self, tmp_path, content) -> None:
        source = tmp_path / "sitemap.py"
        if content is not None:
            source.write_bytes(content)
        assert imports_future_annotations(source) is False

    def test_importing_modules_pass(self, tmp_path, monkeypatch) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("posts/[slug]",), sitemap=POSTS_ITEMS
        )
        robots = write_robots(tmp_path, monkeypatch, GOOD_ROBOTS)
        with routed(root, **robots.seo):
            assert check_seo_module_imports() == []


class TestModuleAttributes:
    """Every module attribute of the wrong shape is named (`next.seo.E014`)."""

    def test_every_wrong_shape_is_named(self, tmp_path, monkeypatch) -> None:
        root = write_tree(tmp_path / "pages", sitemap=BAD_SITEMAP)
        robots = write_robots(tmp_path, monkeypatch, BAD_ROBOTS)
        with routed(root, **robots.seo):
            messages = check_seo_module_attributes()
        assert check_ids(messages) == ["next.seo.E014"] * 13
        named = [m.msg.split(" declares ")[1].split(" = ")[0] for m in messages]
        assert named == [
            "changefreq",
            "priority",
            "limit",
            "cache",
            "exclude",
            "languages",
            "i18n",
            "alternates",
            "protocol",
            "section",
            "rules",
            "sitemaps",
            "cache",
        ]
        assert "one of always, daily" in messages[0].msg
        assert messages[0].obj == str(root / "sitemap.py")
        assert messages[-1].obj == str(robots.path)

    def test_a_bool_cache_is_named(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="cache = True\n")
        with routed(root):
            [error] = check_seo_module_attributes()
        assert error.id == "next.seo.E014"
        assert (
            "cache = True, expected seconds as an int, False, or a valid" in error.msg
        )

    @pytest.mark.parametrize(
        "cache", ["False", "{'public': True, 's_maxage': 300, 'vary': ['Accept']}"]
    )
    def test_the_page_cache_forms_pass(self, tmp_path, monkeypatch, cache) -> None:
        root = write_tree(tmp_path / "pages", sitemap=f"cache = {cache}\n")
        robots = write_robots(tmp_path, monkeypatch, f"cache = {cache}\n")
        with routed(root, **robots.seo):
            assert check_seo_module_attributes() == []

    @pytest.mark.parametrize(
        "cache",
        ["{'public': True, 'no_store': True}", "{'maxage': 60}", "lambda: 60"],
        ids=["contradiction", "unknown-key", "callable"],
    )
    def test_a_cache_the_route_cannot_read_is_an_error(
        self, tmp_path, monkeypatch, cache
    ) -> None:
        robots = write_robots(tmp_path, monkeypatch, f"cache = {cache}\n")
        with routed(write_tree(tmp_path / "pages"), **robots.seo):
            [error] = check_seo_module_attributes()
        assert error.id == "next.seo.E014"

    def test_two_items_callables_on_one_trail_are_an_error(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages",
            pages=("posts/[slug]",),
            sitemap=(
                "from next.seo import sitemap\n\n"
                "@sitemap.items('posts/[slug]')\n"
                "def drafts():\n    return []\n\n"
                "@sitemap.items('posts/[slug]')\n"
                "def published():\n    return []\n"
            ),
        )
        with routed(root):
            [error] = check_seo_module_attributes()
        assert error.id == "next.seo.E012"
        assert "on drafts and then on published" in error.msg
        assert error.obj == str(root / "sitemap.py")

    @pytest.mark.parametrize(
        "robots_source", [GOOD_ROBOTS, CALLABLE_ROBOTS], ids=["lists", "callables"]
    )
    def test_the_documented_shapes_pass(
        self, tmp_path, monkeypatch, robots_source
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap=GOOD_SITEMAP)
        robots = write_robots(tmp_path, monkeypatch, robots_source)
        with routed(root, **robots.seo):
            assert check_seo_module_attributes() == []


class TestSitemapsBelowRoot:
    """A `sitemap.py` below the top of its tree is never read (`next.seo.W016`)."""

    @pytest.mark.parametrize(
        ("directory", "warned"),
        [("", []), ("blog", ["next.seo.W016"]), ("_drafts", [])],
        ids=["top", "below", "private"],
    )
    def test_only_a_sitemap_of_a_routed_directory_below_the_top_warns(
        self, tmp_path, directory, warned
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "blog", "_drafts"))
        file_path = root / directory / "sitemap.py"
        file_path.write_text("")
        with routed(root):
            messages = check_sitemaps_below_root()
        assert check_ids(messages) == warned
        assert [m.obj for m in messages] == [str(file_path)] * len(warned)
        assert all(f"Move it to {root / 'sitemap.py'}" in m.msg for m in messages)


class TestItemsFiles:
    """`@sitemap.items` outside the root `sitemap.py` is an error (next.seo.E009)."""

    def test_the_sitemap_py_of_a_root_is_silent(self, tmp_path) -> None:
        root = write_tree(
            tmp_path / "pages", pages=("", "posts/[slug]"), sitemap=POSTS_ITEMS
        )
        with routed(root):
            assert check_sitemap_items_files() == []

    def test_a_sitemap_py_below_the_root_is_reported(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=("", "blog"), sitemap="")
        nested = root / "blog" / "sitemap.py"
        sitemap_items_registry.register(
            SitemapItemsEntry(nested, "blog", listed_elsewhere)
        )
        with routed(root):
            [error] = check_sitemap_items_files()
        assert error.id == "next.seo.E009"
        assert error.obj == str(nested)
        assert "runs @sitemap.items on listed_elsewhere" in error.msg
        assert "only the sitemap.py at the top of a routed page tree" in error.msg

    def test_a_callable_imported_into_the_root_sitemap_is_silent(
        self, tmp_path
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=("posts/[slug]",), sitemap="")
        sitemap_items_registry.register(
            SitemapItemsEntry(root / "sitemap.py", "posts/[slug]", listed_elsewhere)
        )
        with routed(root):
            assert check_sitemap_items_files() == []

    def test_a_decorator_run_by_a_page_py_is_reported(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        sitemap_items_registry.register(
            SitemapItemsEntry(root / "page.py", "", listed_elsewhere)
        )
        with routed(root):
            [error] = check_sitemap_items_files()
        assert error.obj == str(root / "page.py")


def preview_hosts(request: HttpRequest | None) -> bool:
    return request is None


class ListedBackend(SitemapBackend):
    """A sitemap backend of the project, serving outside the page trees."""

    def sections(self, request: HttpRequest | None) -> dict[str, Sitemap]:
        """Answer one empty section."""
        return {"extra": Sitemap()}


@pytest.fixture()
def production() -> Iterator[None]:
    with override_settings(DEBUG=False):
        yield


@pytest.mark.usefixtures("production")
class TestSitemapOnAClosedSite:
    """`next.seo.W015` warns when a site closed to search mounts `/sitemap.xml`."""

    @pytest.mark.parametrize(
        ("sitemap", "site", "warned"),
        [
            ("", {"INDEXABLE": False}, ["next.seo.W015"]),
            (None, {"INDEXABLE": False}, []),
            ("", {"INDEXABLE": True}, []),
            ("", {"INDEXABLE": preview_hosts}, []),
            ("", {}, []),
        ],
        ids=["closed", "closed-without-sitemap", "open", "callable", "auto"],
    )
    def test_a_closed_site_mounting_a_sitemap_is_a_warning(
        self, tmp_path, monkeypatch, sitemap, site, warned
    ) -> None:
        root = write_tree(tmp_path / "pages", sitemap=sitemap)
        robots = write_robots(tmp_path, monkeypatch)
        with routed(root, SITE=site, **robots.seo):
            messages = check_sitemap_on_closed_site()
        assert check_ids(messages) == warned
        assert all("/sitemap.xml answers 404" in m.msg for m in messages)

    def test_a_sitemap_backend_of_its_own_is_a_source(self, tmp_path) -> None:
        backends = [{"BACKEND": "tests.seo.checks.test_sources.ListedBackend"}]
        with routed(
            write_tree(tmp_path / "pages"),
            SITE={"INDEXABLE": False},
            SEO={"SITEMAP_BACKENDS": backends},
        ):
            assert check_ids(check_sitemap_on_closed_site()) == ["next.seo.W015"]

    def test_debug_does_not_silence_the_warning(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", sitemap="")
        with routed(root, SITE={"INDEXABLE": False}), override_settings(DEBUG=True):
            assert check_ids(check_sitemap_on_closed_site()) == ["next.seo.W015"]
