from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from next.caches import ROUTES
from next.urls.scope import visitor_scope
from tests.support import QuietHolder, plain_get, routed, write_page
from tests.support.access import page_source, restored_declarations


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from django.http import HttpRequest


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
