from __future__ import annotations

from dataclasses import dataclass

from tests.support.backends import PROJECT_STATIC_FILES_FINDER


@dataclass(frozen=True, slots=True)
class StaticNameCase:
    """One reference the name reader takes, pinned to the verdict it must give.

    `expected` says it is an authored name, `name` the lookup key, unset for URLs.
    """

    id: str
    reference: str
    expected: bool
    name: str | None = None
    traverses: bool = False


STATIC_NAME_CASES: tuple[StaticNameCase, ...] = (
    StaticNameCase("bare_name", "css/theme.css", True, name="css/theme.css"),
    StaticNameCase("rooted_path", "/static/x.css", False),
    StaticNameCase("protocol_relative", "//cdn/x.css", False),
    StaticNameCase("absolute_url", "https://cdn/x.css", False),
    StaticNameCase("data_url", "data:text/css,body{}", False),
    StaticNameCase("query_only", "?v=1", False),
    StaticNameCase("fragment_only", "#anchor", False),
    StaticNameCase("windows_drive", "C:\\x.css", False),
    StaticNameCase("empty", "", False),
    StaticNameCase("name_with_query", "app.css?v=2", False),
    StaticNameCase("dot_segment", "./css/x.css", True, name="css/x.css"),
    StaticNameCase("double_slash_inside", "css//x.css", True, name="css/x.css"),
    StaticNameCase("trailing_slash", "css/theme/", True, name="css/theme"),
    StaticNameCase("contained_parent", "a/../b.css", True, name="b.css"),
    StaticNameCase("trailing_newline", "css/x.css\n", True, name="css/x.css"),
    StaticNameCase("embedded_tab", "css/\tx.css", True, name="css/x.css"),
    StaticNameCase("climbs_once", "../b.css", True, traverses=True),
    StaticNameCase("climbs_past_root", "a/../../b.css", True, traverses=True),
    StaticNameCase("bare_parent", "..", True, traverses=True),
    StaticNameCase("climbs_to_etc", "site/../../../etc/x.svg", True, traverses=True),
)


@dataclass(frozen=True, slots=True)
class VersionedUrlCase:
    """One URL and one version value, pinned to the URL the stamp has to yield."""

    id: str
    url: str
    version: object
    expected: str


VERSIONED_URL_CASES: tuple[VersionedUrlCase, ...] = (
    VersionedUrlCase("bare_url", "/static/a.css", "7", "/static/a.css?v=7"),
    VersionedUrlCase(
        "existing_query", "/static/a.css?x=1", "7", "/static/a.css?x=1&v=7"
    ),
    VersionedUrlCase(
        "reserved_character", "/static/a.css", "a&b", "/static/a.css?v=a%26b"
    ),
    VersionedUrlCase("coerced_int", "/static/a.css", 42, "/static/a.css?v=42"),
    VersionedUrlCase(
        "fragment_kept", "/static/a.css#top", "7", "/static/a.css?v=7#top"
    ),
    VersionedUrlCase("none_is_dropped", "/static/a.css", None, "/static/a.css"),
    VersionedUrlCase("empty_is_dropped", "/static/a.css", "", "/static/a.css"),
    VersionedUrlCase("absolute_url", "https://cdn/a.css", "7", "https://cdn/a.css?v=7"),
    VersionedUrlCase("existing_v", "site/app.css?v=2", "b17", "site/app.css?v=b17"),
    VersionedUrlCase(
        "existing_v_among_others",
        "/static/a.css?x=1&v=2&y=3",
        "7",
        "/static/a.css?x=1&y=3&v=7",
    ),
    VersionedUrlCase(
        "neighbours_are_not_re_encoded",
        "/static/a.css?a=b%20c&flag",
        "7",
        "/static/a.css?a=b%20c&flag&v=7",
    ),
    VersionedUrlCase(
        "data_uri",
        "data:text/css;base64,Ym9keXt9",
        "7",
        "data:text/css;base64,Ym9keXt9",
    ),
    VersionedUrlCase(
        "blob_uri",
        "blob:https://example.com/9a38-0f21",
        "7",
        "blob:https://example.com/9a38-0f21",
    ),
    VersionedUrlCase(
        "mailto_uri", "mailto:team@example.com", "7", "mailto:team@example.com"
    ),
)


_STOCK_APP_FINDER = "django.contrib.staticfiles.finders.AppDirectoriesFinder"
_FILESYSTEM_FINDER = "django.contrib.staticfiles.finders.FileSystemFinder"
_NEXT_FINDER = "next.assets.NextStaticFilesFinder"


@dataclass(frozen=True, slots=True)
class AssetFinderCase:
    """One ``STATICFILES_FINDERS`` list, pinned to whether the check reports it."""

    id: str
    finders: tuple[object, ...]
    reported: bool


ASSET_FINDER_CASES: tuple[AssetFinderCase, ...] = (
    AssetFinderCase(
        "framework_finder", (_FILESYSTEM_FINDER, _STOCK_APP_FINDER, _NEXT_FINDER), False
    ),
    AssetFinderCase("project_subclass", (PROJECT_STATIC_FILES_FINDER,), False),
    AssetFinderCase("stock_finders", (_FILESYSTEM_FINDER, _STOCK_APP_FINDER), True),
    AssetFinderCase("unimportable", ("tests.support.nowhere.Missing",), True),
    AssetFinderCase("not_a_class", ("next.assets.register_defaults",), True),
    AssetFinderCase("not_a_string", (123,), True),
    AssetFinderCase("empty", (), True),
)


@dataclass(frozen=True, slots=True)
class EmptyAssetCase:
    """One ``{% asset %}`` reference the tag refuses before the manager is asked."""

    id: str
    reference: object


EMPTY_ASSET_CASES: tuple[EmptyAssetCase, ...] = (
    EmptyAssetCase("empty_string", ""),
    EmptyAssetCase("none", None),
    EmptyAssetCase("integer", 123),
    EmptyAssetCase("bytes", b"css/app.css"),
)


@dataclass(frozen=True, slots=True)
class NestedRootCase:
    """Two nested page trees keyed as given, and the names the inner page gets."""

    id: str
    outer_key: str | None
    inner_key: str | None
    expected: tuple[str, ...]


NESTED_ROOT_CASES: tuple[NestedRootCase, ...] = (
    NestedRootCase(
        "deepest_root_names_the_page",
        "outer",
        "inner",
        ("next/inner/about.css", "next/inner/layout.css"),
    ),
    NestedRootCase("keyless_inner_root_serves_nothing", "outer", None, ()),
    NestedRootCase(
        "keyless_outer_root_leaves_the_inner_one",
        None,
        "inner",
        ("next/inner/about.css", "next/inner/layout.css"),
    ),
)


@dataclass(frozen=True, slots=True)
class LogicalNameCase:
    """One directory the resolver names, pinned to the logical name it must give.

    `rel` is the directory under the page root, `None` puts it outside the root.
    `root_key` is the key of the page root, `None` passes no page root at all.
    """

    id: str
    method: str
    rel: str | None
    root_key: str | None
    expected: str | None


LOGICAL_NAME_CASES: tuple[LogicalNameCase, ...] = (
    LogicalNameCase("template_root", "template", "", "site", "site/index"),
    LogicalNameCase(
        "template_nested", "template", "blog/post", "site", "site/blog/post"
    ),
    LogicalNameCase("template_no_root", "template", "about", None, "about"),
    LogicalNameCase("template_outside_root", "template", None, "site", None),
    LogicalNameCase("layout_root", "layout", "", "site", "site/layout"),
    LogicalNameCase("layout_nested", "layout", "docs", "site", "site/docs/layout"),
    LogicalNameCase("layout_no_root", "layout", "section", None, "section/layout"),
    LogicalNameCase("layout_outside_root", "layout", None, "site", None),
)
