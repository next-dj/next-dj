import json
import os
import types
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import unquote, urlsplit

import pytest
from django.conf.urls.i18n import i18n_patterns
from django.contrib.admin import AdminSite
from django.contrib.auth.models import Group
from django.core.exceptions import ImproperlyConfigured
from django.http import Http404, HttpRequest, HttpResponse
from django.test import RequestFactory, override_settings
from django.test.utils import override_script_prefix
from django.urls import (
    Resolver404,
    URLPattern,
    URLResolver,
    clear_url_caches,
    get_urlconf,
    include,
    path,
    re_path,
    resolve,
)
from django.urls.converters import REGISTERED_CONVERTERS, get_converters
from django.utils import translation
from django.utils.functional import lazy
from django.utils.translation import get_language_from_path, gettext_lazy

from next.testing import override_next_settings
from next.urls import PageBackend, PageRuleVisibility, RouteVisibility, route_manager
from next.urls.scope import (
    LONGEST,
    OTHER_ROW,
    PAGE_ROW,
    ScopeRow,
    Stranded,
    moves_with_language,
    public_routes,
    regex_head,
    route_rows,
    route_scope,
    scope_url,
    scope_view,
    stranded_pages,
    visitor_scope,
)
from tests.support import (
    PermissionHolder,
    file_router_config_entry,
    installed_apps,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.access import (
    COMPONENTS,
    LOGIN_REQUIRED_MIDDLEWARE,
    login_required_setting,
    page_source,
    restored_declarations,
)
from tests.support.navigation import ROOT_LAYOUT


GOLDEN = Path(__file__).parent / "golden" / "scope.json"
_UPDATE = os.environ.get("GOLDEN_UPDATE") == "1"
_PREFIX = "/app/"
_COMMON = "django.middleware.common.CommonMiddleware"
_PAGES = (
    "",
    "about",
    "blog/[slug]",
    "blog/[int:year]/archive",
    "docs/[[rest]]",
    "items/[uuid:key]",
    "tags/[slug:tag]",
    "(marketing)/pricing",
    "café",
)


def plain(request: HttpRequest, **kwargs: object) -> HttpResponse:
    return HttpResponse(b"plain")


class _PageView:
    """A view the URLconf names directly, marked as a page as the file router marks one."""

    next_page_path = Path("intl/page.py")

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return HttpResponse(b"page")


page_view = _PageView()


class GuessBackend(PageBackend):
    """Routes a plain view it cannot tell from a page."""

    def __init__(self, config: object) -> None:
        """Keep the entry, which names nothing more."""
        self.config = config

    def generate_urls(self) -> list[URLPattern | URLResolver]:
        return [path("guessed/", plain)]


class RefusingBackend(GuessBackend):
    """Routes a plain view and says it is no page."""

    def generate_urls(self) -> list[URLPattern | URLResolver]:
        return [path("refused/", plain)]

    def serves_page(self, pattern: URLPattern) -> bool | None:
        return False


class _Year:
    """A converter of its own whose regex the table carries."""

    regex = "[0-9]{4}"

    def to_python(self, value: str) -> int:
        return int(value)

    def to_url(self, value: int) -> str:
        return str(value)


class _DigitYear(_Year):
    """A converter of its own whose Unicode digit class the table cannot carry."""

    regex = r"\d{4}"


@pytest.fixture(autouse=True)
def converters() -> Iterator[None]:
    get_converters.cache_clear()
    with patch.dict(REGISTERED_CONVERTERS, {"yyyy": _Year(), "dyear": _DigitYear()}):
        yield
    get_converters.cache_clear()


def _urlconf() -> types.ModuleType:
    module = types.ModuleType("scope_urls")
    module.urlpatterns = [
        path("login/", plain),
        path("blog/feed/", plain),
        path("admin/", include([path("", plain), path("<path:rest>", plain)])),
        re_path(r"^archive/(?P<n>\d+)/$", plain),
        re_path(r"^(?P<free>[a-z]{2})x/$", plain),
        path("news/rss", plain),
        path("news/<slug:s>/", page_view),
        path("feed", plain),
        path("feed/", page_view),
        re_path(r"^posts/(?P<s>[a-z]+)/$", page_view),
        path("posts/5/like/", plain),
        path("tenant/", include([_language_include()])),
        path("shelf/", include([path("<slug:s>/", page_view), path("about", plain)])),
        path("cal/<yyyy:y>/", page_view),
        path("cal/logout/", plain),
        path("year/<dyear:y>/", page_view),
        re_path(r"^old/(?P<n>\d+)/$", page_view),
        path("files/<path:p>/", include([path("view/", page_view)])),
        path("", include("next.urls")),
        *i18n_patterns(path("intl/", page_view), prefix_default_language=False),
    ]
    return module


def _language_include() -> URLResolver:
    return re_path(
        r"^(?P<lang>en|de)/", include([path("a/", page_view), path("logout/", plain)])
    )


@pytest.fixture()
def site(tmp_path: Path) -> Iterator[None]:
    for trail in _PAGES:
        write_page(tmp_path, trail, body="<p>x</p>")
    backends = [
        file_router_config_entry(pages_dir=tmp_path),
        {"BACKEND": f"{__name__}.GuessBackend"},
        {"BACKEND": f"{__name__}.RefusingBackend"},
    ]
    framework: dict[str, Any] = {
        "PAGE_BACKENDS": backends,
        "COMPONENT_BACKENDS": COMPONENTS,
    }
    with (
        override_settings(
            ROOT_URLCONF=_urlconf(),
            NEXT_FRAMEWORK=framework,
            LANGUAGES=[("en", "English"), ("de", "German")],
            LANGUAGE_CODE="en",
            MIDDLEWARE=["django.middleware.common.CommonMiddleware"],
            APPEND_SLASH=True,
        ),
        override_script_prefix(_PREFIX),
    ):
        yield
    clear_url_caches()


def _cases() -> list[dict[str, Any]]:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))["cases"]


def _lands_on_page(path: str, *, slash: bool = True) -> bool:
    try:
        match = resolve(path)
    except Resolver404:
        if not slash or path.endswith("/"):
            return False
        return _lands_on_page(f"{path}/", slash=False)
    return getattr(match.func, "next_page_path", None) is not None


def _resolves_to_page(href: str) -> bool:
    raw = unquote(urlsplit(href).path)
    if not raw.startswith(_PREFIX):
        return False
    rest = "/" + raw.removeprefix(_PREFIX)
    language = get_language_from_path(rest) or "en"
    with translation.override(language):
        try:
            match = resolve(rest)
        except Resolver404:
            return False
    return getattr(match.func, "next_page_path", None) is not None


class TestGolden:
    """The table and its cases are the fixture the client suite reads as well."""

    def test_the_table_is_the_golden_one(self, site: None) -> None:
        table = json.loads(route_scope().body)
        if _UPDATE:
            held = json.loads(GOLDEN.read_text(encoding="utf-8"))
            held["table"] = table
            GOLDEN.write_text(json.dumps(held, indent=2) + "\n", encoding="utf-8")
        assert table == json.loads(GOLDEN.read_text(encoding="utf-8"))["table"]

    @pytest.mark.parametrize("case", _cases(), ids=lambda case: case["href"])
    def test_the_table_owns_each_case_as_written(
        self, site: None, case: dict[str, Any]
    ) -> None:
        raw = unquote(urlsplit(case["href"]).path)
        owned = raw.startswith(_PREFIX) and route_scope().owns(
            raw.removeprefix(_PREFIX)
        )
        assert owned is case["owns"]

    @pytest.mark.parametrize("case", _cases(), ids=lambda case: case["href"])
    def test_every_page_of_the_urlconf_is_owned(
        self, site: None, case: dict[str, Any]
    ) -> None:
        page = _resolves_to_page(case["href"])
        assert page is case["page"]
        assert not page or case["owns"] or case.get("document") is True


class TestRows:
    """Each route reads as a row the client regex and the server regex agree on."""

    def test_rows_open_with_their_mark(self, site: None) -> None:
        rows = json.loads(route_scope().body)["routes"]
        assert {row[0] for row in rows} == {PAGE_ROW, OTHER_ROW}

    def test_a_route_no_page_overlaps_is_pruned(self, site: None) -> None:
        heads = {head for row in route_scope().rows for head in row.heads}
        assert "login/" not in heads
        assert "blog/feed/" in heads

    def test_the_url_patterns_name_each_page_from_the_root(self, site: None) -> None:
        patterns = route_scope().patterns(page=True)
        assert "/app/blog/{:p0}/" in patterns
        assert "/app/docs/*/" in patterns
        assert "/app/{(de)/}?intl/" in patterns
        assert "/app/posts/*" in patterns

    def test_the_others_come_from_every_row_by_their_starts(self, site: None) -> None:
        others = route_scope().patterns(page=False)
        assert "/app/blog/feed/" in others
        assert "/app/login/" not in others
        assert "/app/archive/*" not in others

    @pytest.mark.parametrize(
        ("patterns", "others"),
        [
            pytest.param(
                [path("blog/feed/", plain), path("blog/<int:y>/", page_view)],
                ["/blog/feed/"],
                id="pruned-row",
            ),
            pytest.param(
                [re_path(r"^p/[a-z]+$", page_view), path("p/feed/", plain)],
                ["/p/feed/", "/p/feed"],
                id="appended-slash",
            ),
        ],
    )
    def test_speculation_leaves_each_route_a_page_pattern_reaches(
        self, patterns: list[URLPattern], others: list[str]
    ) -> None:
        module = types.ModuleType("scope_speculation_urls")
        module.urlpatterns = patterns
        settled = {"MIDDLEWARE": [_COMMON], "APPEND_SLASH": True}
        with override_settings(ROOT_URLCONF=module, **settled):
            assert route_scope().patterns(page=False) == others
        clear_url_caches()

    def test_a_literal_page_keeps_a_route_that_matches_it(self, tmp_path: Path) -> None:
        write_page(tmp_path, "help", body="<p>x</p>")
        module = types.ModuleType("scope_literal_urls")
        module.urlpatterns = [path("<str:any>/", plain), path("", include("next.urls"))]
        framework = {
            "PAGE_BACKENDS": [file_router_config_entry(pages_dir=tmp_path)],
            "COMPONENT_BACKENDS": COMPONENTS,
        }
        with override_settings(ROOT_URLCONF=module, NEXT_FRAMEWORK=framework):
            table = route_scope()
            assert not table.owns("help/")
            assert table.patterns(page=False) == ["/{:p0}/"]
        clear_url_caches()

    def test_a_free_include_with_a_page_loads_it_as_a_document(self) -> None:
        module = types.ModuleType("scope_free_urls")
        module.urlpatterns = [
            re_path(r"^t/(?P<tenant>\w+)/", include([path("x/", page_view)])),
            re_path(r"^(?P<tenant>\w+)/", include([path("y/", plain)])),
            path("p/", page_view),
        ]
        with override_settings(ROOT_URLCONF=module):
            rows = route_scope().rows
            assert [(row.source, row.page) for row in rows] == [
                ("", False),
                ("p/$", True),
            ]
            assert not route_scope().owns("t/acme/x/")
            assert not route_scope().owns("p/")
            assert stranded_pages() == [
                Stranded(r"^t/(?P<tenant>\w+)/x/"),
                Stranded("p/", by=r"^(?P<tenant>\w+)/"),
            ]
        clear_url_caches()

    def test_a_nested_include_under_a_free_one_names_its_pages(self) -> None:
        module = types.ModuleType("scope_nested_urls")
        inner = include([path("y/", include([path("z/", page_view)]))])
        module.urlpatterns = [re_path(r"^n/\w+/", inner)]
        with override_settings(ROOT_URLCONF=module):
            assert stranded_pages() == [Stranded(r"^n/\w+/y/z/")]
        clear_url_caches()

    def test_a_path_with_no_slash_is_not_retried_without_the_middleware(
        self, site: None
    ) -> None:
        with override_settings(MIDDLEWARE=[]):
            assert route_scope().owns("about/")
            assert not route_scope().owns("about")

    def test_a_path_past_the_longest_is_never_owned(self, site: None) -> None:
        room = LONGEST - len(_PREFIX) - len("docs//")
        assert route_scope().owns(f"docs/{'a' * room}/")
        assert not route_scope().owns(f"docs/{'a' * (room + 1)}/")

    @pytest.mark.parametrize(
        "char", ["\n", "\r", "\x00", "\x1f", "\x7f", "\x85", "\u2028", "\u2029"]
    )
    def test_a_path_with_a_control_character_is_never_owned(
        self, site: None, char: str
    ) -> None:
        assert not route_scope().owns(f"blog/a{char}b/")


class TestLanguages:
    """A language prefix reads as the prefixes the languages of the site give it."""

    @pytest.mark.parametrize(
        ("languages", "prefix", "source", "glob"),
        [
            pytest.param(
                [("en", "English"), ("de", "German")],
                {"prefix_default_language": True},
                "(?:de/|en/)x/$",
                "/(de|en)/x/",
                id="every-language-named",
            ),
            pytest.param(
                [("en", "English")],
                {"prefix_default_language": False},
                "x/$",
                "/x/",
                id="one-language-unnamed",
            ),
        ],
    )
    def test_the_prefix_names_each_language(
        self,
        languages: list[tuple[str, str]],
        prefix: dict[str, bool],
        source: str,
        glob: str,
    ) -> None:
        module = types.ModuleType("scope_language_urls")
        module.urlpatterns = i18n_patterns(path("x/", page_view), **prefix)
        with override_settings(
            ROOT_URLCONF=module, LANGUAGES=languages, LANGUAGE_CODE="en"
        ):
            (row,) = route_scope().rows
            assert row.source == source
            assert route_scope().patterns(page=True) == [glob]
        clear_url_caches()


class TestTrees:
    """A `pages()` mount and a route of two converters read as the page rows they are."""

    def test_a_mounted_tree_lists_its_pages_under_its_prefix(
        self, tmp_path: Path
    ) -> None:
        write_app(tmp_path, "audit", {"pages": ("log/[int:entry]/[slug:part]",)})
        urlconf = write_urlconf(
            tmp_path, "scope_mount_urls", 'path("org/<int:org>/audit/", pages("audit"))'
        )
        with installed_apps(tmp_path, "audit", urlconf=urlconf):
            table = route_scope()
            assert table.owns("org/7/audit/log/2/intro/")
            assert not table.owns("org/x/audit/log/2/intro/")
        clear_url_caches()

    @pytest.mark.parametrize(
        ("route", "source"),
        [
            pytest.param("n/<yyyy:n>/", "n/(?:[0-9]{4})/$", id="carried"),
            pytest.param("n/<dyear:n>/", "n/", id="unicode-class"),
        ],
    )
    def test_a_converter_of_its_own_is_carried_once_translated(
        self, route: str, source: str
    ) -> None:
        module = types.ModuleType("scope_converter_urls")
        module.urlpatterns = [path(route, page_view)]
        with override_settings(ROOT_URLCONF=module):
            (row,) = route_rows()
        clear_url_caches()
        assert row.source == source


def _confs() -> dict[str, list[URLPattern | URLResolver]]:
    return {
        "slash-before": [path("blog/rss", plain), path("blog/<slug:s>/", page_view)],
        "slash-twin": [path("feed", plain), path("feed/", page_view)],
        "slash-after": [path("<slug:s>/", page_view), path("about", plain)],
        "regex-page": [
            re_path(r"^blog/(?P<s>[a-z]+)/$", page_view),
            path("blog/5/like/", plain),
        ],
        "free-include": [
            re_path(
                r"^(?P<lang>en|de)/",
                include([path("a/", page_view), path("logout/", plain)]),
            ),
            path("api/x/", plain),
            path("api/<slug:s>/", page_view),
        ],
        "own-converter": [path("<yyyy:y>/", page_view), path("logout/", plain)],
        "digit-converter": [path("<dyear:y>/", page_view), path("logout/", plain)],
        "free-regex": [
            re_path(r"^blog/\d+/$", plain),
            path("blog/<slug:s>/", page_view),
        ],
        "unanchored": [
            re_path(r"x/", plain),
            path("ax/", page_view),
            path("b/", page_view),
        ],
        "open-regex": [re_path(r"^open/", page_view), path("open/x/", plain)],
        "tail-prefix": [
            path("files/<path:p>/", include([path("view/", page_view)])),
            path("files/x/", page_view),
        ],
        "bounded-prefix": [
            path(
                "org/<int:org>/",
                include([path("edit/", plain), path("<slug:s>/", page_view)]),
            )
        ],
        "unbounded-prefix": [
            path("org/<int:org>", include([path("5/", page_view)])),
            path("org/<slug:s>/", page_view),
        ],
        "three-tails": [
            path("t/<path:a>/<path:b>/<path:c>/x/", page_view),
            path("t/<path:a>/<path:b>/", page_view),
        ],
        "slug-prefix": [
            path("u/<slug:s>-", include([path("x/", page_view)])),
            path("u/<slug:s>/", plain),
        ],
    }


_OWNED: dict[str, tuple[str, ...]] = {
    "slash-before": ("blog/5/", "blog/abc/", "blog/rss/", "blog/x", "blog/x/"),
    "slash-twin": ("feed/",),
    "slash-after": (
        "about/",
        "a/",
        "ax/",
        "b/",
        "bx/",
        "blog/",
        "feed",
        "feed/",
        "logout/",
        "open/",
        "x/",
        "2024/",
        "2024",
    ),
    "regex-page": ("blog/abc/", "blog/rss", "blog/rss/", "blog/x", "blog/x/"),
    "free-include": (),
    "own-converter": ("2024/", "2024"),
    "digit-converter": (),
    "free-regex": (),
    "unanchored": (),
    "open-regex": ("open/", "open/x/", "open/y"),
    "tail-prefix": (),
    "bounded-prefix": ("org/1/x/",),
    "unbounded-prefix": (),
    "slug-prefix": (),
    "three-tails": (),
}
_PROBES = (
    "",
    "about",
    "about/",
    "api/x/",
    "api/y/",
    "a/",
    "ax/",
    "b/",
    "bx/",
    "blog/",
    "blog/5/",
    "blog/5/like/",
    "blog/abc/",
    "blog/rss",
    "blog/rss/",
    "blog/x",
    "blog/x/",
    "de/a/",
    "en/a/",
    "en/logout/",
    "feed",
    "feed/",
    "files/a/b/view/",
    "files/x/",
    "files/x/view/",
    "logout/",
    "open/",
    "open/x/",
    "open/y",
    "org/1/",
    "org/1/edit/",
    "org/1/x/",
    "org/15/",
    "org/x/",
    "u/a-x/",
    "u/a-b-x/",
    "u/a/",
    "x/",
    "t/a/b/",
    "t/a/b/c/x/",
    "2024/",
    "2024",
    "٢٠٢٤/",
)


class TestOwnership:
    """A path the table owns lands on a page, as Django resolves it."""

    @pytest.mark.parametrize("name", sorted(_OWNED))
    def test_an_owned_path_resolves_to_a_page(self, name: str) -> None:
        module = types.ModuleType(f"scope_{name}_urls")
        module.urlpatterns = _confs()[name]
        settled = {"MIDDLEWARE": [_COMMON], "APPEND_SLASH": True}
        with override_settings(ROOT_URLCONF=module, **settled):
            table = route_scope()
            owned = [probe for probe in _PROBES if table.owns(probe)]
            wrong = [probe for probe in owned if not _lands_on_page(f"/{probe}")]
        clear_url_caches()
        assert wrong == []
        assert tuple(owned) == _OWNED[name]


class TestEndpoint:
    """The table is served under its digest, cached for good only at that digest."""

    def test_the_url_names_the_digest(self, site: None) -> None:
        table = route_scope()
        assert scope_url(table) == f"/app/_next/routes/{table.digest}/"

    def test_no_url_without_the_framework_urls(self) -> None:
        module = types.ModuleType("scope_bare_urls")
        module.urlpatterns = [path("x/", plain)]
        with override_settings(ROOT_URLCONF=module):
            assert scope_url(route_scope()) is None
        clear_url_caches()

    def test_a_table_open_to_everyone_is_shared_at_its_digest(self, site: None) -> None:
        found = route_scope()
        with restored_declarations():
            response = scope_view(RequestFactory().get("/"), found.digest)
        assert response.content == found.body
        assert response["Content-Type"] == "application/json"
        assert response["Cache-Control"] == "public, max-age=31536000, immutable"

    def test_another_digest_gets_the_current_table_revalidated(
        self, site: None
    ) -> None:
        with restored_declarations():
            response = scope_view(RequestFactory().get("/"), "00000000")
        assert response.content == route_scope().body
        assert response["Cache-Control"] == "private, no-cache"

    @pytest.mark.parametrize(
        "router",
        [
            pytest.param({"ENABLED": False}, id="off"),
            pytest.param({"SCOPE": "all"}, id="all"),
            pytest.param({"SCOPE": "opt_in"}, id="opt-in"),
        ],
    )
    def test_no_table_is_served_while_no_document_names_one(
        self, site: None, router: dict[str, object]
    ) -> None:
        digest = route_scope().digest
        with override_next_settings(ROUTER=router), pytest.raises(Http404):
            scope_view(RequestFactory().get("/"), digest)

    def test_the_view_is_routed(self, site: None) -> None:
        digest = route_scope().digest
        match = resolve(f"/_next/routes/{digest}/")
        assert match.func is scope_view

    def test_a_routes_reload_moves_the_digest(self, site: None, tmp_path: Path) -> None:
        before = route_scope().digest
        write_page(tmp_path, "fresh", body="<p>x</p>")
        route_manager.reload()
        after = route_scope()
        assert after.digest != before
        assert after.owns("fresh/")


_NOTE = """
from django.contrib.auth.models import Group

from next.deps import DObject

page.permission_required("auth.change_group", obj=DObject[Group])
"""

_GUARDED = {
    "": page_source("page.public()\n"),
    "open": page_source(),
    "members": page_source("page.login_required()\n"),
    "staff/[slug]": page_source('page.permission_required("auth.view_user")\n'),
    "notes/[int:group]": page_source(_NOTE),
    "broken": page_source("raise RuntimeError('boom')\n"),
}

_MIDDLEWARE = [
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]


class _PageAt:
    """A view the URLconf names directly, rendering the `page.py` it is given."""

    def __init__(self, page_file: object) -> None:
        self.next_page_path = page_file

    def __call__(self, request: HttpRequest, **kwargs: object) -> HttpResponse:
        return HttpResponse(b"page")


def _guarded_urlconf(*extra: URLPattern | URLResolver) -> types.ModuleType:
    module = types.ModuleType("scope_guarded_urls")
    module.urlpatterns = [
        path("staff/feed/", plain),
        *extra,
        path("", include("next.urls")),
    ]
    return module


@contextmanager
def _guarded_tree(
    root: Path,
    pages: dict[str, str],
    *extra: URLPattern | URLResolver,
    **framework: object,
) -> Iterator[None]:
    for trail, source in pages.items():
        write_page(root, trail, source)
    written: dict[str, Any] = {
        "PAGE_BACKENDS": [file_router_config_entry(pages_dir=root)],
        "COMPONENT_BACKENDS": COMPONENTS,
        **framework,
    }
    with (
        restored_declarations(),
        override_settings(
            ROOT_URLCONF=_guarded_urlconf(*extra),
            NEXT_FRAMEWORK=written,
            MIDDLEWARE=_MIDDLEWARE,
        ),
    ):
        yield
    clear_url_caches()


@pytest.fixture()
def guarded(tmp_path: Path) -> Iterator[None]:
    with _guarded_tree(tmp_path, _GUARDED):
        yield


class _SignedInWithoutPerms:
    is_authenticated = True


def _visit(user: object | None = None) -> HttpRequest:
    request = RequestFactory().get("/")
    if user is not None:
        request.user = user
    return request


def _opened(request: HttpRequest | None) -> set[str]:
    table = visitor_scope(request)
    paths = ("", "open/", "members/", "staff/a/", "notes/1/", "broken/")
    return {path for path in paths if table.owns(path)}


class TestVisitorScope:
    """A visitor gets the rows of the pages their access opens, nothing more."""

    def test_an_anonymous_visitor_gets_the_open_pages(self, guarded: None) -> None:
        assert _opened(None) == {"", "open/"}
        assert _opened(_visit()) == {"", "open/"}

    def test_a_signed_in_visitor_gets_the_pages_of_a_login(self, guarded: None) -> None:
        assert _opened(_visit(PermissionHolder())) == {
            "",
            "open/",
            "members/",
            "notes/1/",
        }

    def test_a_holder_gets_the_pages_of_the_permission(self, guarded: None) -> None:
        assert _opened(_visit(PermissionHolder("auth.view_user"))) == {
            "",
            "open/",
            "members/",
            "staff/a/",
            "notes/1/",
        }

    def test_a_user_without_has_perm_passes_the_login_alone(
        self, guarded: None
    ) -> None:
        assert _opened(_visit(_SignedInWithoutPerms())) == {
            "",
            "open/",
            "members/",
            "notes/1/",
        }

    def test_the_default_login_closes_every_page_not_public(
        self, guarded: None
    ) -> None:
        with login_required_setting():
            assert _opened(None) == {""}
            assert "open/" in _opened(_visit(PermissionHolder()))

    def test_a_route_only_a_hidden_page_takes_from_is_left_out(
        self, guarded: None
    ) -> None:
        anonymous = json.loads(visitor_scope(None).body)["routes"]
        holder = visitor_scope(_visit(PermissionHolder("auth.view_user")))
        assert f"{OTHER_ROW}staff/feed/$" not in anonymous
        assert f"{OTHER_ROW}staff/feed/$" in json.loads(holder.body)["routes"]
        assert not holder.owns("staff/feed/")

    def test_a_revoked_permission_reads_as_the_new_profile(self, guarded: None) -> None:
        user = PermissionHolder("auth.view_user")
        held = visitor_scope(_visit(user))
        user.held = frozenset()
        revoked = visitor_scope(_visit(user))
        assert revoked is not held
        assert revoked is visitor_scope(_visit(PermissionHolder()))
        assert not revoked.owns("staff/a/")

    def test_each_profile_digests_its_own_table(self, guarded: None) -> None:
        anonymous = visitor_scope(None)
        holder = visitor_scope(_visit(PermissionHolder("auth.view_user")))
        assert anonymous.digest != holder.digest
        assert visitor_scope(None) is anonymous
        assert visitor_scope(_visit(PermissionHolder("auth.view_user"))) is holder

    def test_a_moved_stamp_reads_the_gates_again(self, guarded: None) -> None:
        held = visitor_scope(None)
        with patch("next.urls.scope.access_stamp", return_value=(-1, -1, -1)):
            moved = visitor_scope(None)
            assert visitor_scope(None) is moved
        assert moved is not held
        assert moved.body == held.body

    def test_a_first_read_that_moves_the_stamp_reads_the_gates_again(
        self, guarded: None
    ) -> None:
        stamps = iter([(-2, -2, -2)])

        def stamp() -> tuple[int, int, int]:
            return next(stamps, (-3, -3, -3))

        held = visitor_scope(None)
        with patch("next.urls.scope.access_stamp", side_effect=stamp):
            moved = visitor_scope(None)
            assert visitor_scope(None) is moved
        assert moved.body == held.body

    def test_watched_template_edits_hold_no_table(self, guarded: None) -> None:
        with patch("next.urls.scope.access_stamp", return_value=None):
            first = visitor_scope(None)
            assert visitor_scope(None) is not first
        assert first.body == visitor_scope(None).body

    def test_a_tree_open_to_everyone_is_the_whole_table(self, site: None) -> None:
        with restored_declarations():
            assert visitor_scope(_visit(PermissionHolder())) is route_scope()
            assert public_routes(get_urlconf()) is True

    def test_a_gated_row_makes_the_table_private(self, guarded: None) -> None:
        assert public_routes(get_urlconf()) is False

    def test_the_view_serves_the_table_of_the_visitor(self, guarded: None) -> None:
        mine = visitor_scope(None)
        response = scope_view(_visit(), mine.digest)
        assert response.content == mine.body
        assert response["Cache-Control"] == "private, max-age=31536000, immutable"
        other = scope_view(_visit(), route_scope().digest)
        assert other.content == mine.body
        assert other["Cache-Control"] == "private, no-cache"

    def test_the_view_is_open_to_everyone(self) -> None:
        assert scope_view.next_open is True
        assert scope_view.login_required is False

    def test_the_login_middleware_lets_a_visitor_fetch_their_table(
        self, guarded: None, client
    ) -> None:
        with override_settings(MIDDLEWARE=[*_MIDDLEWARE, LOGIN_REQUIRED_MIDDLEWARE]):
            mine = visitor_scope(None)
            response = client.get(scope_url(mine))
        assert response.status_code == 200
        assert response.content == mine.body
        assert json.loads(mine.body)["routes"] == [f"{PAGE_ROW}$"]


_FALLBACK = {
    "": page_source("page.public()\n"),
    "docs/secret": page_source("page.login_required()\n"),
    "docs/[[rest]]": page_source(),
}


class _Roles(RouteVisibility):
    """Show the `open` page to an editor alone, every other row to everyone."""

    def gate(self, row: ScopeRow) -> bool | frozenset[frozenset[str]]:
        opened = any(file.parent.name == "open" for file in row.files)
        return frozenset({frozenset({"editor"})}) if opened else True

    def held(
        self, request: HttpRequest | None, sets: tuple[frozenset[str], ...]
    ) -> frozenset[frozenset[str]]:
        roles = getattr(getattr(request, "user", None), "roles", frozenset())
        return frozenset(found for found in sets if found <= roles)


class _Editor:
    is_authenticated = True
    roles = frozenset({"editor"})


def _row_of(route: str) -> ScopeRow:
    return next(row for row in route_rows() if row.route == route)


class TestHiddenRows:
    """A row standing only for pages a visitor may not open leaves their table."""

    def test_a_cut_row_of_a_hidden_page_leaves_the_table(self, tmp_path: Path) -> None:
        members = tmp_path / "members" / "page.py"
        cut = re_path(r"^open/\d+/$", _PageAt(members))
        with _guarded_tree(tmp_path, _GUARDED, cut):
            row = _row_of(r"^open/\d+/$")
            assert (row.page, row.files) == (False, (members,))
            anonymous = json.loads(visitor_scope(None).body)["routes"]
            signed_in = visitor_scope(_visit(PermissionHolder()))
        assert f"{OTHER_ROW}open/" not in anonymous
        assert f"{OTHER_ROW}open/" in json.loads(signed_in.body)["routes"]
        assert not signed_in.owns("open/1/")

    def test_a_cut_include_of_pages_carries_the_gate_of_each(
        self, tmp_path: Path
    ) -> None:
        members = tmp_path / "members" / "page.py"
        staff = tmp_path / "staff" / "[slug]" / "page.py"
        pages = include([path("a/", _PageAt(members)), path("b/", _PageAt(staff))])
        mixed = include([path("a/", _PageAt(staff)), path("b/", plain)])
        with _guarded_tree(
            tmp_path,
            _GUARDED,
            re_path(r"^vault/\d+/", pages),
            re_path(r"^mixed/\d+/", mixed),
        ):
            vault, other = _row_of(r"^vault/\d+/"), _row_of(r"^mixed/\d+/")
            assert vault.files == (members, staff)
            assert PageRuleVisibility().gate(vault) == frozenset(
                {frozenset(), frozenset({"auth.view_user"})}
            )
            assert other.files == ()
            assert PageRuleVisibility().gate(other) is True

    def test_a_page_a_later_page_matches_is_left_to_the_router(
        self, tmp_path: Path
    ) -> None:
        with _guarded_tree(tmp_path, _FALLBACK):
            anonymous = visitor_scope(None)
            holder = visitor_scope(_visit(PermissionHolder()))
        assert not any("secret" in row.source for row in anonymous.rows)
        assert any("secret" in row.source for row in holder.rows)
        assert anonymous.owns("docs/secret/")


_CATCH_ALL = {
    "": page_source("page.public()\n"),
    "secret": page_source("page.protocol(enabled=False)\n"),
    "secret/below/[slug]": page_source(),
    "[[rest]]": page_source(),
}


class _HiddenAt(_PageAt):
    """A page the URLconf names directly, outside the protocol."""

    next_protocol = False


class _Vault(AdminSite):
    """An admin site of the project's own class."""


def _admin(site: AdminSite) -> URLResolver:
    """Return the include of `site` with one model under it."""
    site.register(Group)
    return path("vault/", site.urls)


class TestUnlistedRoutes:
    """A table names no page outside the protocol and no address of an admin site."""

    def test_no_page_outside_the_protocol_is_named_beside_a_catch_all(
        self, tmp_path: Path
    ) -> None:
        with _guarded_tree(tmp_path, _CATCH_ALL):
            table = route_scope()
            served = scope_view(_visit(), table.digest)
            listed = {row.route: row.listed for row in route_rows()}
            stranded = stranded_pages()
        assert b"secret" not in served.content
        assert served.content == table.body
        assert b"staff/feed/" in table.body
        globs = [*table.patterns(page=True), *table.patterns(page=False)]
        assert not [glob for glob in globs if "secret" in glob]
        hidden = [route for route, shown in listed.items() if not shown]
        assert len(hidden) == 2
        assert all(route.startswith("secret/") for route in hidden)
        assert not [found for found in stranded if "secret" in found.route]

    @pytest.mark.parametrize(
        "site",
        [
            pytest.param(AdminSite, id="plain"),
            pytest.param(partial(AdminSite, name="ops"), id="renamed"),
            pytest.param(partial(_Vault, name="ops"), id="own-class"),
        ],
    )
    def test_no_address_of_an_admin_is_named_beside_a_catch_all(
        self, tmp_path: Path, site: Callable[[], AdminSite]
    ) -> None:
        with _guarded_tree(tmp_path, _CATCH_ALL, _admin(site())):
            table = route_scope()
            rows = [row for row in route_rows() if row.route.startswith("vault/")]
        assert b"vault" not in table.body
        assert "vault" not in "".join(table.patterns(page=False))
        assert any("auth/group" in row.route for row in rows)
        assert not any(row.listed for row in rows)

    def test_an_include_borrowing_the_name_of_the_admin_is_named(
        self, tmp_path: Path
    ) -> None:
        views = include(([path("x/", plain)], "admin"), namespace="own")
        with _guarded_tree(tmp_path, _CATCH_ALL, path("vault/", views)):
            assert f"{OTHER_ROW}vault/x/$" in json.loads(route_scope().body)["routes"]

    def test_a_cut_include_stands_for_what_it_may_name(self, tmp_path: Path) -> None:
        members = tmp_path / "members" / "page.py"
        secret = tmp_path / "secret" / "page.py"
        mixed = include([path("a/", _PageAt(members)), path("b/", _HiddenAt(secret))])
        hidden = include([path("a/", _HiddenAt(secret))])
        with _guarded_tree(
            tmp_path,
            {**_GUARDED, **_CATCH_ALL},
            re_path(r"^mixed/\d+/", mixed),
            re_path(r"^hidden/\d+/", hidden),
            re_path(r"^empty/\d+/", include([])),
            re_path(r"^loose/\d+/$", _HiddenAt(secret)),
        ):
            rows = {
                name: _row_of(route)
                for name, route in (
                    ("mixed", r"^mixed/\d+/"),
                    ("hidden", r"^hidden/\d+/"),
                    ("empty", r"^empty/\d+/"),
                    ("loose", r"^loose/\d+/$"),
                )
            }
            body = route_scope().body
        assert {name: row.listed for name, row in rows.items()} == {
            "mixed": True,
            "hidden": False,
            "empty": True,
            "loose": False,
        }
        assert rows["mixed"].files == (members,)
        assert rows["mixed"].lost == (r"^mixed/\d+/a/",)
        assert (rows["hidden"].lost, rows["loose"].lost) == ((), ())
        assert b"mixed/" in body
        assert b"hidden/" not in body
        assert b"loose/" not in body

    @pytest.mark.parametrize(
        ("declared", "varies"),
        [
            pytest.param("page.protocol(enabled=False)\n", False, id="outside"),
            pytest.param("", True, id="inside"),
        ],
    )
    def test_a_ruled_page_outside_the_protocol_leaves_the_table_public(
        self, tmp_path: Path, client, declared: str, varies
    ) -> None:
        pages = {
            "open": page_source(),
            "members": page_source(f"page.login_required()\n{declared}"),
        }
        (tmp_path / "layout.djx").write_text(ROOT_LAYOUT)
        with _guarded_tree(tmp_path, pages):
            assert public_routes(get_urlconf()) is not varies
            document = client.get("/open/")
        assert b"$router" in document.content
        assert ("Cookie" in document.get("Vary", "")) is varies


_RULES = {
    "public": "page.public()\n",
    "login": "page.login_required()\n",
    "a": 'page.permission_required("app.a")\n',
    "b": 'page.permission_required("app.b")\n',
    "ab": 'page.permission_required(("app.a", "app.b"))\n',
    "bc": 'page.permission_required(("app.b", "app.c"))\n',
    "broken": "raise RuntimeError('boom')\n",
}


def _vault_shown(root: Path, rules: tuple[str, ...], held: tuple[str, ...] | None):
    """Return whether a cut include over a page per rule shows to the visitor."""
    pages = {"": page_source(_RULES["public"]), "vault/[slug]": page_source()}
    pages |= {f"p{at}": page_source(_RULES[rule]) for at, rule in enumerate(rules)}
    inner = [
        path(f"{at}/", _PageAt(root / f"p{at}" / "page.py")) for at in range(len(rules))
    ]
    visitor = None if held is None else _visit(PermissionHolder(*held))
    with _guarded_tree(root, pages, re_path(r"^vault/\d+/", include(inner))):
        routes = json.loads(visitor_scope(visitor).body)["routes"]
    return f"{OTHER_ROW}vault/" in routes


class TestPageRuleVisibility:
    """The shipped visibility shows a row to a visitor one of its pages admits."""

    @pytest.mark.parametrize(
        ("gates", "joined"),
        [
            ((), True),
            ((False, True), True),
            ((False, False), False),
            ((False, frozenset({"a", "b"})), frozenset({frozenset({"a", "b"})})),
            (
                (frozenset({"a"}), frozenset({"b"})),
                frozenset({frozenset({"a"}), frozenset({"b"})}),
            ),
            (
                (frozenset({"a", "b"}), frozenset({"b", "c"})),
                frozenset({frozenset({"a", "b"}), frozenset({"b", "c"})}),
            ),
            (
                (frozenset(), frozenset({"a"})),
                frozenset({frozenset(), frozenset({"a"})}),
            ),
        ],
    )
    def test_a_row_carries_the_gate_of_each_of_its_pages(self, gates, joined) -> None:
        files = tuple(Path(f"p{index}/page.py") for index in range(len(gates)))
        row = Mock(spec=ScopeRow, files=files)
        with patch("next.urls.backends.static_gate", side_effect=gates):
            assert PageRuleVisibility().gate(row) == joined

    @pytest.mark.parametrize(
        ("rules", "held", "shown"),
        [
            (("a", "b"), None, False),
            (("a", "b"), (), False),
            (("a", "b"), ("app.c",), False),
            (("a", "b"), ("app.a",), True),
            (("a", "b"), ("app.b",), True),
            (("ab", "bc"), ("app.b",), False),
            (("ab", "bc"), ("app.a", "app.c"), False),
            (("ab", "bc"), ("app.a", "app.b"), True),
            (("ab", "bc"), ("app.b", "app.c"), True),
            (("public", "a"), None, True),
            (("public", "a"), (), True),
            (("login", "a"), None, False),
            (("login", "a"), (), True),
            (("broken", "a"), None, False),
            (("broken", "a"), (), False),
            (("broken", "a"), ("app.a",), True),
            (("broken", "broken"), None, False),
            (("broken", "broken"), ("app.a", "app.b", "app.c"), False),
        ],
    )
    def test_a_row_shows_to_a_visitor_one_of_its_pages_admits(
        self, tmp_path: Path, rules, held, shown
    ) -> None:
        assert _vault_shown(tmp_path, rules, held) is shown

    def test_a_view_of_no_page_file_stands_for_no_page(self, tmp_path: Path) -> None:
        with _guarded_tree(tmp_path, _GUARDED, path("named/", _PageAt("named.py"))):
            row = _row_of("named/")
        assert (row.page, row.files) == (True, ())


class TestRouteVisibilitySetting:
    """`ROUTE_VISIBILITY` replaces what decides which rows a visitor gets."""

    def test_a_named_visibility_decides_the_rows(self, tmp_path: Path) -> None:
        with _guarded_tree(tmp_path, _GUARDED, ROUTE_VISIBILITY=f"{__name__}._Roles"):
            assert not visitor_scope(None).owns("open/")
            assert visitor_scope(None).owns("members/")
            assert visitor_scope(_visit(_Editor())).owns("open/")

    def test_an_unusable_visibility_raises(self, tmp_path: Path) -> None:
        with (
            _guarded_tree(tmp_path, _GUARDED, ROUTE_VISIBILITY="nowhere.Missing"),
            pytest.raises(ImproperlyConfigured, match="ROUTE_VISIBILITY"),
        ):
            visitor_scope(None)


class TestRegexHead:
    """The literal start of a pattern regex stops where the regex stops being literal."""

    @pytest.mark.parametrize(
        ("regex", "head", "rest"),
        [
            pytest.param(r"^a\.b/\Z", "a.b/", r"\Z", id="escaped"),
            pytest.param(r"\Aa/\Z", "a/", r"\Z", id="string-start"),
            pytest.param(r"^ab?c/$", "a", "b?c/$", id="quantified"),
            pytest.param(r"^a\-?b/$", "a", r"\-?b/$", id="quantified-escape"),
            pytest.param(r"^a/(?P<x>\d+)/$", "a/", r"(?P<x>\d+)/$", id="group"),
            pytest.param(r"^a/\d+/$", "a/", r"\d+/$", id="class-escape"),
            pytest.param(r"^a/$|^b/$", "", r"^a/$|^b/$", id="alternation"),
        ],
    )
    def test_the_head_and_the_rest(self, regex: str, head: str, rest: str) -> None:
        assert regex_head(regex) == (head, rest)


class TestBackendContract:
    """A backend tells a page from a plain view, or says it cannot tell."""

    def test_a_page_view_is_a_page(self) -> None:
        assert GuessBackend({}).serves_page(path("x/", page_view)) is True

    def test_a_plain_view_is_unknown(self) -> None:
        assert GuessBackend({}).serves_page(path("x/", plain)) is None


def _worded() -> str:
    return "ueber/" if translation.get_language() == "de" else "about/"


def _worded_regex() -> str:
    return f"^{_worded()}$"


_BILINGUAL = {"LANGUAGES": [("en", "English"), ("de", "German")], "LANGUAGE_CODE": "en"}


class TestTranslatedRoutes:
    """A translated route gives each language a table of its own, read in it."""

    @pytest.mark.parametrize("regex", [False, True], ids=["path", "re_path"])
    @pytest.mark.parametrize("nested", [False, True], ids=["route", "include"])
    @pytest.mark.usefixtures("router_on")
    def test_each_language_gets_its_own_table(self, nested, regex) -> None:
        module = types.ModuleType("scope_translated_urls")
        worded = (
            re_path(lazy(_worded_regex, str)(), page_view)
            if regex
            else path(lazy(_worded, str)(), page_view)
        )
        module.urlpatterns = [
            path("x/", plain),
            path("in/", include([worded])) if nested else worded,
        ]
        head = "in/" if nested else ""
        with override_settings(ROOT_URLCONF=module, **_BILINGUAL):
            english = route_scope()
            with translation.override("de"):
                german = route_scope()
                assert visitor_scope(None) is german
                response = scope_view(RequestFactory().get("/"), german.digest)
                assert response.content == german.body
                assert "immutable" in response["Cache-Control"]
            assert route_scope() is english
        clear_url_caches()
        assert english.owns(f"{head}about/")
        assert not english.owns(f"{head}ueber/")
        assert german.owns(f"{head}ueber/")
        assert not german.owns(f"{head}about/")
        assert english.digest != german.digest

    def test_a_gettext_lazy_regex_keys_the_table_on_the_language(self) -> None:
        module = types.ModuleType("scope_gettext_urls")
        module.urlpatterns = [re_path(gettext_lazy("^about/$"), page_view)]
        with override_settings(ROOT_URLCONF=module, **_BILINGUAL):
            english = route_scope()
            with translation.override("de"):
                german = route_scope()
            assert route_scope() is english
        clear_url_caches()
        assert german is not english
        assert english.owns("about/")
        assert german.owns("about/")

    def test_untranslated_routes_share_one_table_across_languages(self) -> None:
        module = types.ModuleType("scope_plain_urls")
        module.urlpatterns = [path("x/", include([path("about/", page_view)]))]
        with override_settings(ROOT_URLCONF=module, **_BILINGUAL):
            table = route_scope()
            with translation.override("de"):
                assert route_scope() is table
        clear_url_caches()

    def test_the_rows_of_a_urlconf_are_read_once(self) -> None:
        module = types.ModuleType("scope_held_urls")
        module.urlpatterns = [path("x/", page_view)]
        with override_settings(ROOT_URLCONF=module, **_BILINGUAL):
            rows = route_rows()
            with translation.override("de"):
                assert route_rows() is rows
            assert route_rows(module) is rows
        clear_url_caches()

    @pytest.mark.parametrize(
        ("build", "moves"),
        [
            pytest.param(lambda: [path("x/", page_view)], False, id="plain"),
            pytest.param(
                lambda: i18n_patterns(path("x/", page_view)), True, id="language-prefix"
            ),
            pytest.param(
                lambda: [path(lazy(_worded, str)(), page_view)],
                True,
                id="translated-route",
            ),
            pytest.param(
                lambda: [
                    path("in/", include([re_path(lazy(_worded_regex, str)(), plain)]))
                ],
                True,
                id="translated-inside",
            ),
            pytest.param(
                lambda: [
                    path(lazy(_worded, str)(), include([path("x/", page_view)])),
                    path("y/", page_view),
                ],
                True,
                id="translated-include",
            ),
        ],
    )
    def test_whether_an_address_moves_with_the_language(self, build, moves) -> None:
        module = types.ModuleType("scope_moving_urls")
        with override_settings(ROOT_URLCONF=module, **_BILINGUAL):
            module.urlpatterns = build()
            assert moves_with_language(module) is moves
        clear_url_caches()


def _crowds() -> dict[str, list[URLPattern | URLResolver]]:
    return {
        "empty-head": [
            path("a/", plain),
            path("", page_view),
            path("<slug:s>", plain),
            path("b/<slug:s>/", plain),
            re_path(r"x/$", plain),
            path("<slug:s>/", page_view),
        ],
        "catch-all-first": [
            path("<path:rest>/", page_view),
            path("a/", plain),
            path("a/b", plain),
            path("c/<slug:s>/", page_view),
        ],
        "catch-all-last": [
            path("a/", plain),
            path("a/b", plain),
            re_path(r"^c/\d+/$", plain),
            path("c/<slug:s>/", page_view),
            path("<path:rest>/", page_view),
        ],
        "nested-heads": [
            path("a/b/c/", plain),
            path("a/<slug:s>/", page_view),
            path("a/b/<slug:s>/", plain),
            path("a/b/", page_view),
            path("a/", plain),
            path("a-b/", plain),
            path("ab/", plain),
            path("ab/<path:rest>/", page_view),
            path("a", plain),
            path("a/<path:rest>/", page_view),
        ],
        "equal-heads": [
            path("a/<int:n>/", plain),
            path("a/<slug:s>/", page_view),
            path("a/<uuid:u>/", plain),
            path("a/<path:p>/", page_view),
            path("a/", plain),
            path("a/", page_view),
            path("a/", plain),
        ],
        "several-heads": [
            path("de/x/", plain),
            path("x/", plain),
            path("en/x/", plain),
            path("de/y/", page_view),
            path("y", plain),
            *i18n_patterns(
                path("x/", page_view),
                path("y/", plain),
                path("<slug:s>/", page_view),
                prefix_default_language=False,
            ),
            path("dex/", plain),
        ],
        "pages-alone": [path("a/", page_view), path("a/<slug:s>/", page_view)],
        "no-page": [path("a/", plain), path("<path:rest>", plain)],
    }


_CROWD_PROBES = (
    "",
    "a",
    "a/",
    "a/5/",
    "a/b",
    "a/b/",
    "a/b/c/",
    "a/b/d/",
    "a-b/",
    "ab/",
    "ab/c/d/",
    "b/c/",
    "c/5/",
    "c/d",
    "c/d/",
    "de/x/",
    "de/y",
    "de/y/",
    "de/z/",
    "dex/",
    "en/x/",
    "x/",
    "y",
    "y/",
    "z/",
)


def _overlap(one: ScopeRow, other: ScopeRow) -> bool:
    return any(
        head.startswith(start) or start.startswith(head)
        for head in one.heads
        for start in other.heads
    )


def _wins(row: ScopeRow, page: ScopeRow, *, later: bool, bare: bool) -> bool:
    if not _overlap(row, page) or not (later or bare):
        return False
    paths: list[str] = []
    if row.literal and row.whole:
        paths = [row.heads[0]]
    elif page.literal and page.whole:
        paths = [page.heads[0], page.heads[0].removesuffix("/")]
    if not paths:
        return True
    return any(
        (later and row.matches(found) and page.matches(found))
        or (bare and row.matches(found) and page.matches(f"{found}/"))
        for found in paths
    )


def _read_by_pairs(rows: tuple[ScopeRow, ...], *, slash: bool) -> list[ScopeRow]:
    return [
        row
        for index, row in enumerate(rows)
        if row.page
        or any(
            _wins(
                row,
                page,
                later=at > index,
                bare=slash and not (row.whole and row.source.endswith("/$")),
            )
            for at, page in enumerate(rows)
            if page.page
        )
    ]


def _others_by_pairs(rows: tuple[ScopeRow, ...], *, slash: bool) -> tuple[str, ...]:
    pages = [row for row in rows if row.page]
    found = [
        row.glob
        for row in rows
        if not row.page
        and any(
            _overlap(row, page)
            and (not (page.literal and page.whole) or row.matches(page.heads[0]))
            for page in pages
        )
    ]
    open_ended = [page for page in pages if not (page.literal and page.whole)]
    if slash and any(not page.glob.endswith("/") for page in open_ended):
        found += [glob.removesuffix("/") for glob in found if glob.endswith("/")]
    return tuple(dict.fromkeys(found))


def _first_is_page(rows: tuple[ScopeRow, ...], probe: str, *, slash: bool) -> bool:
    candidates = [probe, f"{probe}/"] if slash and not probe.endswith("/") else [probe]
    found = (row.page for held in candidates for row in rows if row.matches(held))
    return next(found, False)


class TestStartIndex:
    """The index over literal starts leaves the table a reading of every pair gives."""

    @pytest.mark.parametrize("slash", [True, False], ids=["append-slash", "as-is"])
    @pytest.mark.parametrize("name", sorted(_crowds()))
    def test_the_table_is_the_one_every_pair_gives(self, name, slash) -> None:
        module = types.ModuleType(f"scope_crowd_{name}_urls")
        settled = {"MIDDLEWARE": [_COMMON], "APPEND_SLASH": slash, **_BILINGUAL}
        with override_settings(ROOT_URLCONF=module, **settled):
            module.urlpatterns = _crowds()[name]
            rows = route_rows()
            table = route_scope()
            owned = [table.owns(probe) for probe in _CROWD_PROBES]
        clear_url_caches()

        assert list(table.rows) == _read_by_pairs(rows, slash=slash)
        assert table.others == _others_by_pairs(rows, slash=slash)
        assert owned == [
            _first_is_page(rows, probe, slash=slash) for probe in _CROWD_PROBES
        ]
