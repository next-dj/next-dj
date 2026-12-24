import types
from pathlib import Path

import pytest
from django.http import HttpRequest, HttpResponse
from django.urls import include, path, re_path

from next.router.checks import (
    check_inline_scripts,
    check_layout_page_reads,
    check_layout_slots,
    check_no_store_pages,
    check_root_layout_paths,
    check_router_outside_protocol,
    check_stranded_pages,
)
from tests.support import write_page
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.cases.protocol import (
    DECLARING_CASES,
    INSIDE,
    LEAF,
    OUTSIDE,
    SIDES,
    ProtocolCase,
)
from tests.support.checks import located, run_check, write_files


_ON = {"ENABLED": True}
_SCRIPT = "<script>go()</script>"
_KEYED = (
    '\nfrom next.pages import context\n\n\n@context("tab")\ndef tab():\n    return 1\n'
)


def plain(request: HttpRequest, **kwargs: object) -> HttpResponse:
    return HttpResponse(b"plain")


def _behind_a_wider_route() -> types.ModuleType:
    module = types.ModuleType("protocol_wider_urls")
    module.urlpatterns = [
        re_path(r"^blog/\d+/$", plain),
        path("", include("next.urls")),
    ]
    return module


class TestRouterOutsideProtocol:
    """next.router.W008 names a `page.router()` of a page outside the protocol."""

    @pytest.mark.parametrize("case", DECLARING_CASES, ids=lambda c: c.id)
    def test_the_call_follows_the_nearest_declaration(
        self, root: Path, case: ProtocolCase
    ) -> None:
        case.write(root, "<p>leaf</p>", "page.router(prefetch=False)\n")

        messages = run_check(check_router_outside_protocol, root)

        assert located(messages, root) == (
            [("next.router.W008", LEAF)] if case.outside else []
        )

    @pytest.mark.parametrize(
        ("call", "flagged"),
        [
            pytest.param("", [], id="no-call"),
            pytest.param("page.router()\n", ["next.router.W008"], id="defaults"),
        ],
    )
    def test_a_call_with_defaults_counts(
        self, root: Path, call: str, flagged: list[str]
    ) -> None:
        write_page(root, "hidden", f"{OUTSIDE}{call}", body="<p>x</p>")

        messages = run_check(check_router_outside_protocol, root)

        assert [message.id for message in messages] == flagged

    def test_an_intercept_is_judged_by_its_target(self, root: Path) -> None:
        write_page(root, "photo")
        write_page(
            root, "(.)photo", f"{OUTSIDE}page.router()\n", body=zone_body("peek")
        )

        assert run_check(check_router_outside_protocol, root) == []


class TestPageChecks:
    """The checks of what a navigation meets skip a page outside the protocol."""

    @SIDES
    def test_a_no_store_cache(self, root: Path, head: str, *, flagged: bool) -> None:
        write_page(root, "home", f"{head}cache = False\n", body="<p>x</p>")

        messages = run_check(check_no_store_pages, root, ROUTER=_ON)

        assert [m.id for m in messages] == (["next.router.W003"] if flagged else [])

    @SIDES
    def test_an_inline_script(self, root: Path, head: str, *, flagged: bool) -> None:
        write_page(root, "home", head, body=_SCRIPT)

        messages = run_check(check_inline_scripts, root, ROUTER=_ON)

        assert [m.id for m in messages] == (["next.router.W002"] if flagged else [])

    @SIDES
    def test_a_page_behind_a_wider_route(
        self, root: Path, head: str, *, flagged: bool
    ) -> None:
        write_page(root, "blog/[slug]", head, body="<p>x</p>")

        messages = run_check(
            check_stranded_pages,
            root,
            urlconf=_behind_a_wider_route(),
            ROUTER={**_ON, "SCOPE": "pages"},
        )

        assert ["'blog/<str:slug>/' (behind" in m.msg for m in messages] == (
            [True] if flagged else []
        )


class TestLayoutChecks:
    """A layout that wraps pages outside the protocol alone meets no navigation."""

    @pytest.mark.parametrize(
        ("check", "layout", "code"),
        [
            pytest.param(
                check_layout_slots,
                "<title>{% template %}</title>",
                "next.router.E002",
                id="slot",
            ),
            pytest.param(
                check_root_layout_paths,
                "<p>{{ request.path }}</p><main>{% template %}</main>",
                "next.router.W001",
                id="path",
            ),
            pytest.param(
                check_inline_scripts,
                f"{_SCRIPT}<main>{{% template %}}</main>",
                "next.router.W002",
                id="script",
            ),
            pytest.param(
                check_layout_page_reads,
                "<p>{{ tab }}</p><main>{% template %}</main>",
                "next.router.W004",
                id="page-key",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("other", "flagged"),
        [
            pytest.param(PAGE_HEAD, False, id="every-page-outside"),
            pytest.param(INSIDE, True, id="one-page-inside"),
        ],
    )
    def test_one_page_in_the_protocol_is_enough(
        self, root: Path, check, layout: str, code: str, other: str, *, flagged: bool
    ) -> None:
        write_files(root, {"area/layout.djx": layout})
        write_page(root, "area", f"{OUTSIDE}{_KEYED}", body="<p>x</p>")
        write_page(root, "area/other", f"{other}{_KEYED}", body="<p>x</p>")

        messages = run_check(check, root, ROUTER=_ON)

        assert [message.id for message in messages] == ([code] if flagged else [])
