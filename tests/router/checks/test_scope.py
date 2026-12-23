import types
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from django.http import HttpRequest, HttpResponse
from django.test import override_settings
from django.test.utils import override_script_prefix
from django.urls import (
    URLPattern,
    URLResolver,
    clear_url_caches,
    include,
    path,
    re_path,
)
from django.urls.converters import REGISTERED_CONVERTERS, get_converters

from next.router.checks import check_router_scope, check_stranded_pages
from next.testing import override_next_settings
from tests.support import write_app
from tests.support.urlconfs import two_hosts


def plain(request: HttpRequest, **kwargs: object) -> HttpResponse:
    return HttpResponse(b"plain")


def _urlconf(count: int = 2) -> types.ModuleType:
    module = types.ModuleType("scope_check_urls")
    module.urlpatterns = [
        *(path(f"extra{n}/", plain) for n in range(count - 2)),
        path("accounts/login/", plain),
        path("api/", include([path("items/", plain), path("<int:pk>/", plain)])),
        path("<slug:any>/", plain),
        path("", include("next.urls")),
    ]
    return module


def _messages(count: int = 2, **router: object) -> list[str]:
    with (
        override_settings(ROOT_URLCONF=_urlconf(count)),
        override_next_settings(ROUTER={"SCOPE": "all", **router}),
    ):
        messages = check_router_scope()
    assert {message.id for message in messages} <= {"next.router.W006"}
    return [f"{message.msg} {message.hint}" for message in messages]


class TestRouterScope:
    """`next.router.W006` names the non-page routes the `all` scope fetches first."""

    @pytest.fixture(autouse=True)
    def _caches(self) -> Iterator[None]:
        yield
        clear_url_caches()

    def test_the_routes_beyond_pages_are_named_with_their_exclusion(self) -> None:
        (text,) = _messages()
        assert "under '/accounts/', '/api/'." in text
        assert "'EXCLUDE'] to ['/accounts/', '/api/']" in text

    def test_a_written_exclusion_keeps_its_routes_out(self) -> None:
        (text,) = _messages(EXCLUDE=["/api/"])
        assert "under '/accounts/'." in text
        assert "to ['/api/', '/accounts/']" in text

    def test_every_route_excluded_is_silent(self) -> None:
        assert _messages(EXCLUDE=["/api/", "/accounts/"]) == []

    def test_a_long_list_is_cut(self) -> None:
        (text,) = _messages(count=9)
        assert "and 4 more." in text

    def test_the_script_prefix_leads_each_route(self) -> None:
        with override_script_prefix("/app/"):
            (text,) = _messages()
        assert "'/app/accounts/'" in text

    @pytest.mark.parametrize(
        "router", [{"SCOPE": "pages"}, {"SCOPE": "opt_in"}, {"ENABLED": False}]
    )
    def test_another_scope_or_no_router_is_silent(self, router: dict) -> None:
        with (
            override_settings(ROOT_URLCONF=_urlconf()),
            override_next_settings(ROUTER=router),
        ):
            assert check_router_scope() == []


class _DigitYear:
    """A converter whose Unicode digit class the route table cannot carry."""

    regex = r"\d{4}"

    def to_python(self, value: str) -> int:
        return int(value)

    def to_url(self, value: int) -> str:
        return str(value)


class _PageView:
    """A view the URLconf names directly, marked as a page as the file router marks one."""

    next_page_path = Path("x/page.py")

    def __call__(self, request: HttpRequest, **kwargs: object) -> HttpResponse:
        return HttpResponse(b"page")


page_view = _PageView()


def _stranded(*patterns: URLPattern | URLResolver, **router: object) -> list[str]:
    module = types.ModuleType("stranded_check_urls")
    module.urlpatterns = list(patterns)
    with override_settings(ROOT_URLCONF=module), override_next_settings(ROUTER=router):
        messages = check_stranded_pages()
    assert {message.id for message in messages} <= {"next.router.W007"}
    return [f"{message.msg} {message.hint}" for message in messages]


class TestStrandedPages:
    """`next.router.W007` names the pages the `pages` scope loads as a document."""

    @pytest.fixture(autouse=True)
    def _caches(self) -> Iterator[None]:
        get_converters.cache_clear()
        with patch.dict(REGISTERED_CONVERTERS, {"dyear": _DigitYear()}):
            yield
        get_converters.cache_clear()
        clear_url_caches()

    def test_a_page_the_table_cannot_carry_is_named(self) -> None:
        (text,) = _stranded(path("year/<dyear:y>/", page_view))
        assert "'year/<dyear:y>/' (a converter or a regex" in text
        assert "data-next-router" in text

    def test_a_page_behind_a_wider_row_names_that_row(self) -> None:
        (text,) = _stranded(
            re_path(r"^blog/\d+/$", plain), path("blog/<slug:s>/", page_view)
        )
        assert "'blog/<slug:s>/' (behind '^blog/\\\\d+/$'" in text

    def test_a_page_in_an_include_the_table_cannot_read_is_named(self) -> None:
        (text,) = _stranded(path("f/<path:p>/", include([path("view/", page_view)])))
        assert "'f/<path:p>/view/'" in text

    def test_a_long_list_is_cut(self) -> None:
        (text,) = _stranded(*(path(f"y{n}/<dyear:y>/", page_view) for n in range(7)))
        assert "and 2 more" in text

    def test_carried_pages_are_silent(self) -> None:
        assert _stranded(path("blog/<slug:s>/", page_view), path("x/", plain)) == []

    @pytest.mark.parametrize(
        "router", [{"SCOPE": "all"}, {"SCOPE": "opt_in"}, {"ENABLED": False}]
    )
    def test_another_scope_or_no_router_is_silent(self, router: dict) -> None:
        assert _stranded(path("year/<dyear:y>/", page_view), **router) == []


_ADMIN_APP = "django.contrib.admin.apps.SimpleAdminConfig"
_ADMIN = 'path("admin/", admin.site.urls)'
_FEED = 'path("feed/", plain)'
_WIDER = r're_path(r"^blog/\d+/$", plain)'


def _write_urls(root: Path, name: str, *entries: str) -> str:
    """Write a URLconf of `entries` ahead of `next.urls` and return its name."""
    listed = "".join(f"    {entry},\n" for entry in entries)
    (root / f"{name}.py").write_text(
        "from django.contrib import admin\n"
        "from django.urls import include, path, re_path\n\n"
        f"from {__name__} import plain\n\n\n"
        f'urlpatterns = [\n{listed}    path("", include("next.urls")),\n]\n'
    )
    return name


class TestScopePerUrlconf:
    """Each served URLconf reports its own routes and pages, by its name."""

    @pytest.mark.parametrize(
        ("main", "sub", "expected"),
        [
            pytest.param((), (_ADMIN,), {}, id="admin-in-the-second"),
            pytest.param((_ADMIN,), (), {}, id="admin-in-the-root"),
            pytest.param(
                (_FEED,), (_ADMIN,), {"scope_main_urls": "'/feed/'"}, id="root-route"
            ),
            pytest.param(
                (_ADMIN,),
                (_ADMIN, _FEED),
                {"scope_sub_urls": "'/feed/'"},
                id="second-route",
            ),
            pytest.param(
                (_FEED,),
                (_FEED, 'path("api/", plain)'),
                {"scope_main_urls": "'/feed/'", "scope_sub_urls": "'/api/', '/feed/'"},
                id="both",
            ),
        ],
    )
    def test_the_routes_that_are_no_page(
        self, tmp_path: Path, main, sub, expected
    ) -> None:
        with two_hosts(
            tmp_path,
            _ADMIN_APP,
            main=_write_urls(tmp_path, "scope_main_urls", *main),
            sub=_write_urls(tmp_path, "scope_sub_urls", *sub),
            framework={"ROUTER": {"ENABLED": True, "SCOPE": "all"}},
        ):
            messages = check_router_scope()

        assert [message.id for message in messages] == ["next.router.W006"] * len(
            expected
        )
        for (name, prefixes), message in zip(expected.items(), messages, strict=True):
            assert f"no page under {prefixes} in the URLconf {name!r}." in message.msg

    @pytest.mark.parametrize(
        ("main", "sub", "named"),
        [
            pytest.param((_WIDER,), (), ["pages_main_urls"], id="root"),
            pytest.param((), (_WIDER,), ["pages_sub_urls"], id="second"),
            pytest.param(
                (_WIDER,), (_WIDER,), ["pages_main_urls", "pages_sub_urls"], id="both"
            ),
            pytest.param((), (), [], id="neither"),
        ],
    )
    def test_the_pages_the_table_cannot_own(
        self, tmp_path: Path, main, sub, named
    ) -> None:
        write_app(tmp_path, "blog", {"pages": ("blog/[slug]",)})

        with two_hosts(
            tmp_path,
            "blog",
            main=_write_urls(tmp_path, "pages_main_urls", *main),
            sub=_write_urls(tmp_path, "pages_sub_urls", *sub),
            framework={"ROUTER": {"ENABLED": True, "SCOPE": "pages"}},
        ):
            messages = check_stranded_pages()

        assert [message.id for message in messages] == ["next.router.W007"] * len(named)
        for name, message in zip(named, messages, strict=True):
            assert "own the pages 'blog/<str:slug>/' (behind" in message.msg
            assert f" in the URLconf {name!r}. The client router" in message.msg
