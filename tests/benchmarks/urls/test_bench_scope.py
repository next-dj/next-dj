from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest
from django.conf.urls.i18n import i18n_patterns
from django.http import HttpResponse
from django.test import override_settings
from django.urls import path

from next.caches import ROUTES
from next.urls.scope import route_scope, visitor_scope
from tests.support import QuietHolder, plain_get, routed, write_page
from tests.support.access import page_source, restored_declarations


if TYPE_CHECKING:
    from collections.abc import Iterator

    from django.http import HttpRequest
    from django.urls import URLPattern


_PAGES = 1000
_SECTIONS = 100
_PERMS = (
    "auth.view_user",
    "auth.add_user",
    "auth.change_user",
    "auth.delete_user",
    "auth.view_group",
    "auth.add_group",
    "auth.change_group",
    "auth.delete_group",
)


def _write_tree(root: Path, sets: int) -> None:
    """Write a public index, a login page and one page per permission set."""
    write_page(root, "", page_source("page.public()\n"))
    write_page(root, "members", page_source("page.login_required()\n"))
    for index, perm in enumerate(_PERMS[:sets]):
        write_page(
            root, f"p{index}", page_source(f"page.permission_required({perm!r})\n")
        )


@pytest.fixture(params=[1, 8], ids=["sets_1", "sets_8"])
def gated(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[int]:
    """Route a tree of 1 or 8 permission sets, its gates and tables warm."""
    sets: int = request.param
    _write_tree(tmp_path, sets)
    with restored_declarations(), routed(tmp_path):
        yield sets


class _PageView:
    """A view marked as a page the way the file router marks one."""

    next_page_path = Path("bench/page.py")

    def __call__(self, request: HttpRequest, **kwargs: object) -> HttpResponse:
        return HttpResponse(b"page")


def _plain(request: HttpRequest, **kwargs: object) -> HttpResponse:
    return HttpResponse(b"plain")


def _crowded(others: int) -> list[URLPattern]:
    """Return `others` plain routes, half of them beside a page, then the pages."""
    page = _PageView()
    return [
        *(
            path(f"section-{index % _SECTIONS}/item-{index}/feed/", _plain)
            if index % 2
            else path(f"api/resource-{index}/<int:pk>/", _plain)
            for index in range(others)
        ),
        *(
            path(f"section-{index % _SECTIONS}/item-{index}/<slug:part>/", page)
            if index % 2
            else path(f"section-{index % _SECTIONS}/topic-{index}/", page)
            for index in range(_PAGES)
        ),
    ]


@pytest.fixture(params=[100, 1000], ids=["others_100", "others_1000"])
def crowded(request: pytest.FixtureRequest) -> Iterator[int]:
    """Serve 1000 pages beside 100 or 1000 routes that are no page."""
    others: int = request.param
    module = ModuleType("bench_crowded_urls")
    module.urlpatterns = _crowded(others)
    with override_settings(ROOT_URLCONF=module):
        yield others


def _forgotten() -> tuple[tuple[()], dict[str, object]]:
    """Move the routes, so the next table is built anew."""
    ROUTES.move()
    return (), {}


class TestBenchRouteTable:
    """The table of a large URLconf, walked and pruned anew once its routes move."""

    @pytest.mark.benchmark(group="urls.scope")
    def test_route_table_cold(self, crowded: int, benchmark) -> None:
        table = benchmark.pedantic(
            route_scope, setup=_forgotten, rounds=20, iterations=1
        )
        assert sum(row.page for row in table.rows) == _PAGES
        assert len(table.others) == crowded // 2

    @pytest.mark.benchmark(group="urls.scope")
    def test_route_table_cold_in_every_language(self, benchmark) -> None:
        """A prefix per language of Django gives each row a start per language."""
        module = ModuleType("bench_language_urls")
        module.urlpatterns = i18n_patterns(*_crowded(100))

        with override_settings(ROOT_URLCONF=module):
            table = benchmark.pedantic(
                route_scope, setup=_forgotten, rounds=5, iterations=1
            )

        assert sum(row.page for row in table.rows) == _PAGES
        assert len(table.others) == 50


class TestBenchVisitorScope:
    """The table a routed document names, read warm per visitor profile."""

    @pytest.mark.benchmark(group="urls.scope")
    def test_anonymous(self, gated: int, benchmark) -> None:
        table = visitor_scope(None)
        assert not table.owns("p0/")
        assert benchmark(visitor_scope, None) is table

    @pytest.mark.benchmark(group="urls.scope")
    def test_permission_holder(self, gated: int, benchmark) -> None:
        request = plain_get("/")
        request.user = QuietHolder(*_PERMS)
        table = visitor_scope(request)
        assert table.owns(f"p{gated - 1}/")
        assert benchmark(visitor_scope, request) is table

    @pytest.mark.benchmark(group="urls.scope")
    def test_anonymous_cold(self, gated: int, benchmark) -> None:
        def forgotten() -> tuple[tuple[None], dict[str, object]]:
            ROUTES.move()
            return (None,), {}

        table = benchmark.pedantic(
            visitor_scope, setup=forgotten, rounds=20, iterations=1
        )
        assert not table.owns("p0/")

    @pytest.mark.benchmark(group="urls.scope")
    def test_permission_holder_cold(self, gated: int, benchmark) -> None:
        request = plain_get("/")
        request.user = QuietHolder(*_PERMS)

        def forgotten() -> tuple[tuple[HttpRequest], dict[str, object]]:
            ROUTES.move()
            return (request,), {}

        table = benchmark.pedantic(
            visitor_scope, setup=forgotten, rounds=20, iterations=1
        )
        assert table.owns(f"p{gated - 1}/")
