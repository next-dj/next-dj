from __future__ import annotations

import logging
from functools import partial
from http import HTTPStatus
from typing import TYPE_CHECKING

import pytest
from django.urls import resolve

from next.pages import page
from next.pages.access import ADMITTED, PageRefusal, forget_page_access
from next.requests import next_of
from tests.benchmarks.factories import (
    REQUEST_ROUNDS,
    REQUEST_WARMUP_ROUNDS,
    STAND_IN_PK,
    each_round,
)
from tests.support import PermissionHolder, QuietHolder, plain_get, routed, write_page
from tests.support.access import PAGE_HEAD, write_guard


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from django.http import HttpRequest
    from django.http.response import HttpResponseBase

    from next.pages.access import Admission


_URL = f"/seg_0/{STAND_IN_PK}/seg_2/"
_LEVELS = ("", "seg_0", "seg_0/[int:group]")
_ACCESS = (
    "page.login_required(inherit=True)\n",
    'page.permission_required("auth.view_user", inherit=True)\n',
    (
        "from django.contrib.auth.models import Group\n"
        "from next.deps import DObject\n\n"
        "page.permission_required(\n"
        '    "auth.change_user", obj=DObject[Group], inherit=True\n'
        ")\n"
    ),
)
_HELD = ("auth.view_user", "auth.change_user")
_ASKED = {
    "bare": [],
    "plain": [],
    "declared": [("auth.view_user",), ("auth.change_user", STAND_IN_PK)],
}


def _write_chain(root: Path, shape: str) -> None:
    """Write a page under three `layout.djx` levels, each with a guarding `page.py`.

    A `plain` chain declares nothing in them, a `declared` one an inherited line each.
    """
    for index, trail in enumerate(_LEVELS):
        directory = root / trail
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "layout.djx").write_text(
            f'<div class="l{index}">{{% template %}}</div>'
        )
    leaf = root / "seg_0" / "[int:group]" / "seg_2"
    leaf.mkdir()
    (leaf / "page.py").write_text("x = 1\n")
    (leaf / "template.djx").write_text("<main><h1>bench</h1></main>")
    if shape == "bare":
        return
    for trail, access in zip(_LEVELS, _ACCESS, strict=True):
        write_guard(root / trail, access if shape == "declared" else "")


def _asked(asked: list[tuple[object, ...]]) -> list[tuple[object, ...]]:
    """Spell each `has_perm` call with the pk of its row, so the rows compare."""
    return [tuple(getattr(item, "pk", item) for item in call) for call in asked]


def _holder(*perms: str) -> HttpRequest:
    """Return the GET of a user holding `perms`, every one of `_HELD` when none."""
    request = plain_get(_URL)
    request.user = QuietHolder(*(perms or _HELD))
    return request


def _refused(
    view: Callable[..., HttpResponseBase], request: object, kwargs: dict
) -> bool:
    """Return whether `view` answers `request` with a 403, as a timed call."""
    return view(request, **kwargs).status_code == HTTPStatus.FORBIDDEN


@pytest.mark.usefixtures("stand_in_scope")
class TestBenchPageAccess:
    """A full render of a page under three `page.py` files, by what they hold."""

    @pytest.mark.walltime()
    @pytest.mark.parametrize("shape", ["bare", "plain", "declared"])
    @pytest.mark.benchmark(group="pages.page_access")
    def test_full_render(self, tmp_path: Path, shape: str, benchmark) -> None:
        root = tmp_path / "pages"
        root.mkdir()
        _write_chain(root, shape)
        request = plain_get(_URL)
        request.user = PermissionHolder(*_HELD)
        with routed(root):
            match = resolve(_URL)
            response = match.func(request, **match.kwargs)
            assert response.status_code == 200
            assert _asked(request.user.asked) == _ASKED[shape]
            benchmark.pedantic(
                match.func,
                setup=each_round(_holder, **match.kwargs),
                rounds=REQUEST_ROUNDS,
                warmup_rounds=REQUEST_WARMUP_ROUNDS,
            )

    @pytest.mark.walltime()
    @pytest.mark.parametrize("shape", ["plain", "declared"])
    @pytest.mark.benchmark(group="pages.page_access")
    def test_full_render_after_the_rules_drop(
        self, tmp_path: Path, shape: str, benchmark
    ) -> None:
        """The first render after a reload, which reads the `page.py` chain again."""
        root = tmp_path / "pages"
        root.mkdir()
        _write_chain(root, shape)
        request = plain_get(_URL)
        request.user = QuietHolder(*_HELD)
        with routed(root):
            match = resolve(_URL)
            assert match.func(request, **match.kwargs).status_code == 200

            benchmark.pedantic(
                match.func,
                setup=each_round(_holder, before=forget_page_access, **match.kwargs),
                rounds=200,
                iterations=1,
            )

    @pytest.mark.benchmark(group="pages.page_access")
    def test_declared_chain_renders_the_403_of_a_missing_permission(
        self, tmp_path: Path, benchmark, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The 403 page Django's handler renders for the `obj=` requirement.

        Its warning stays out of pytest's capture, which would format the traceback.
        """
        logger = logging.getLogger("django.request")
        monkeypatch.setattr(logger, "handlers", [logging.NullHandler()])
        monkeypatch.setattr(logger, "propagate", False)
        root = tmp_path / "pages"
        root.mkdir()
        _write_chain(root, "declared")
        request = plain_get(_URL)
        request.user = PermissionHolder("auth.view_user")
        with routed(root):
            match = resolve(_URL)
            assert _refused(match.func, request, match.kwargs) is True
            assert _asked(request.user.asked) == [
                ("auth.view_user",),
                ("auth.change_user", STAND_IN_PK),
            ]
            refused = benchmark.pedantic(
                partial(_refused, match.func),
                setup=each_round(partial(_holder, "auth.view_user"), match.kwargs),
                rounds=REQUEST_ROUNDS,
                warmup_rounds=REQUEST_WARMUP_ROUNDS,
            )
            assert refused is True


_CHECKS = {
    "guard": """
from next.pages import context


@context("member", guard=True, inherit_context=True)
def member() -> str:
    return "member"
""",
    "row": """
from django.contrib.auth.models import Group

from next.deps import DObject
from next.pages import context


@context("group", inherit_context=True)
def group(group: DObject[Group]) -> Group:
    return group
""",
}


def _admitted(file_path: Path, request: object, url_kwargs: dict[str, object]) -> bool:
    """Return whether a page admits `request` over a cache that holds no row yet."""
    return first_admission(file_path, request, url_kwargs, {}) is ADMITTED


@pytest.mark.usefixtures("stand_in_scope")
class TestBenchContextAdmission:
    """The first admission of a page whose `@context` checks an ancestor passes down."""

    @pytest.mark.parametrize("check", list(_CHECKS))
    @pytest.mark.benchmark(group="pages.page_access")
    def test_a_check_above_admits(self, tmp_path: Path, check: str, benchmark) -> None:
        write_page(tmp_path, "[int:group]", _CHECKS[check])
        leaf = write_page(tmp_path, "[int:group]/leaf")
        request = plain_get(f"/{STAND_IN_PK}/leaf/")
        kwargs = {"group": STAND_IN_PK}
        with routed(tmp_path):
            assert _admitted(leaf, request, kwargs) is True
            assert page.guarded(leaf) is True
            assert benchmark(_admitted, leaf, request, kwargs) is True


_PHOTO_URL = "/photo/3/"
_INTERCEPT_RULE = 'page.permission_required("auth.view_user")\n'
_TARGET_RULE = 'page.permission_required("auth.add_user")\n'


def first_admission(
    file_path: Path, request: object, url_kwargs: dict[str, object], cache: dict
) -> Admission:
    """Admit a request to a page with no grant held, which keeps one when it admits."""
    next_of(request).grants = None
    return page.admits(file_path, request, url_kwargs, cache)


def _refused_file(file_path: Path, request: object) -> bool:
    """Return whether the page at `file_path` refuses `request` with a 403."""
    outcome = first_admission(file_path, request, {"pk": 3}, {})
    return isinstance(outcome, PageRefusal) and outcome.status == HTTPStatus.FORBIDDEN


def _write_photo_site(root: Path) -> tuple[Path, Path]:
    """Write a guarded target and the guarded intercept over it, returned in order."""
    target = write_page(
        root, "photo/[int:pk]", f"{PAGE_HEAD}{_TARGET_RULE}", body="<p>x</p>"
    )
    intercept = write_page(
        root, "(.)photo/[int:pk]", f"{PAGE_HEAD}{_INTERCEPT_RULE}", body="<p>y</p>"
    )
    return target, intercept


class TestBenchInterceptAdmission:
    """The first admission an intercept page owes a request, against its target's."""

    @pytest.mark.benchmark(group="pages.page_access")
    def test_intercept_admits_by_the_joined_rule(
        self, tmp_path: Path, benchmark
    ) -> None:
        _target, intercept = _write_photo_site(tmp_path)
        request = plain_get(_PHOTO_URL)
        request.user = PermissionHolder("auth.view_user", "auth.add_user")
        with routed(tmp_path):
            assert first_admission(intercept, request, {"pk": 3}, {}) is ADMITTED
            assert _asked(request.user.asked) == [
                ("auth.add_user",),
                ("auth.view_user",),
            ]
            request.user = QuietHolder("auth.view_user", "auth.add_user")
            benchmark(first_admission, intercept, request, {"pk": 3}, {})

    @pytest.mark.benchmark(group="pages.page_access")
    def test_target_admits_with_its_guards(self, tmp_path: Path, benchmark) -> None:
        target, _intercept = _write_photo_site(tmp_path)
        request = plain_get(_PHOTO_URL)
        request.user = PermissionHolder("auth.view_user", "auth.add_user")
        with routed(tmp_path):
            assert first_admission(target, request, {"pk": 3}, {}) is ADMITTED
            assert _asked(request.user.asked) == [("auth.add_user",)]
            request.user = QuietHolder("auth.view_user", "auth.add_user")
            benchmark(first_admission, target, request, {"pk": 3}, {})

    @pytest.mark.benchmark(group="pages.page_access")
    def test_intercept_refuses_by_the_joined_rule(
        self, tmp_path: Path, benchmark
    ) -> None:
        _target, intercept = _write_photo_site(tmp_path)
        request = plain_get(_PHOTO_URL)
        request.user = PermissionHolder("auth.add_user")
        with routed(tmp_path):
            assert _refused_file(intercept, request) is True
            request.user = QuietHolder("auth.add_user")
            assert benchmark(_refused_file, intercept, request) is True
