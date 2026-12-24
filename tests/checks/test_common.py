from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from django.core.checks import Error, Warning as DjangoWarning, run_checks
from django.core.checks.registry import registry
from django.test import override_settings

from next.assets.manager import forget_manager_page_roots, get_asset_manager
from next.checks import NEXT, CheckCode
from next.checks.common import (
    DeclaringCall,
    RegistrationSubject,
    RunMemo,
    async_callable_error,
    async_refusal,
    forget_run_memos,
    misplaced_errors,
    raw_scope,
    registration_file_errors,
    takes_request,
)
from next.conf.imports import callable_problem, class_problem, instance_problem
from next.deps import current_resolver
from next.deps.introspect import introspect_key
from next.deps.resolver import forget_dep_caches
from next.discovery import _page_backends_for_watch, _state, forget_watch_state
from next.errors import AsyncCallableError
from next.pages.codes import E_PAGE_CONTEXT_UNCOLLECTED
from next.pages.loaders import _page_roots, forget_page_roots
from next.router import NavigationCut, VerifiedCut
from next.testing import reset_framework
from next.urls import PageBackend, PageRoot, checks as urls_checks
from next.urls.checks import check_reverse_name_collisions, check_url_patterns
from tests.support import patch_checks_route_manager_with_routers, write_page
from tests.support.checks import written


if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


def _labelled_root(index: int, tree: Path) -> PageRoot:
    return PageRoot(path=tree, label="Root" if index == 0 else f"Root ({tree})")


class _RootTreeRouter(PageBackend):
    """Third-party backend that reports root page trees and nothing else."""

    def __init__(self, root_trees: list[Path]) -> None:
        self._root_trees = list(root_trees)

    def generate_urls(self) -> list:
        return []

    def page_roots(self) -> list[PageRoot]:
        return [
            _labelled_root(index, tree) for index, tree in enumerate(self._root_trees)
        ]


class TestCollectAllPatternsDedup:
    """The two URL checks share one collection walk within a run."""

    def test_two_url_checks_collect_once_with_stable_messages(
        self, tmp_path: Path
    ) -> None:
        tree_a = tmp_path / "a"
        tree_b = tmp_path / "b"
        write_page(tree_a, "blog")
        write_page(tree_b, "blog")
        router = _RootTreeRouter(root_trees=[tree_a, tree_b])

        with (
            patch_checks_route_manager_with_routers(routers=[router]),
            patch(
                "next.urls.checks._collect_all_patterns_uncached",
                wraps=urls_checks._collect_all_patterns_uncached,
            ) as spy,
        ):
            memo_url = check_url_patterns(None)
            memo_rev = check_reverse_name_collisions(None)

        assert spy.call_count == 1
        assert any(m.id == "next.urls.E007" for m in memo_url)

        urls_checks.reset_collected_patterns_cache()
        with patch_checks_route_manager_with_routers(routers=[router]):
            control_url = check_url_patterns(None)
            urls_checks.reset_collected_patterns_cache()
            control_rev = check_reverse_name_collisions(None)

        assert [(m.id, m.msg) for m in memo_url] == [(m.id, m.msg) for m in control_url]
        assert [(m.id, m.msg) for m in memo_rev] == [(m.id, m.msg) for m in control_rev]


class TestRunMemo:
    """A run memo forgets its value on a check-cache reset."""

    @pytest.mark.parametrize("forget", [forget_run_memos, reset_framework])
    def test_a_reset_drops_every_memo(self, forget) -> None:
        memo: RunMemo[str] = RunMemo()
        key = object()
        memo.get(key, lambda: "before")
        forget()
        assert memo.get(key, lambda: "after") == "after"


class _UnbuildableCut(VerifiedCut):
    """A concrete cut whose constructor raises."""

    def __init__(self) -> None:
        msg = "no cut"
        raise RuntimeError(msg)


class TestDottedPaths:
    """A dotted settings path is checked for what it names, never raising."""

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("next.router.VerifiedCut", None),
            ("missing.module.Cut", "does not import ("),
            ("tests.support.broken.Cut", "does not import (tests.support.broken.Cut "),
            ("next.router.manager.client_router", "names no class"),
            ("next.router.ChromeDigest", "is no subclass of NavigationCut"),
            ("next.router.NavigationCut", "is an abstract class"),
        ],
    )
    def test_a_class_path(self, dotted: str, problem: str | None) -> None:
        found = class_problem(dotted, NavigationCut)
        if problem is None:
            assert found is None
        else:
            assert found is not None
            assert found.startswith(problem)

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("next.router.VerifiedCut", None),
            ("next.router.NavigationCut", "is an abstract class"),
            (
                f"{__name__}._UnbuildableCut",
                "cannot be instantiated (RuntimeError: no cut)",
            ),
        ],
        ids=["usable", "abstract", "raising"],
    )
    def test_a_path_built_without_arguments(
        self, dotted: str, problem: str | None
    ) -> None:
        assert instance_problem(dotted, NavigationCut) == problem

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("django.utils.timezone.now", None),
            ("missing.module.rule", "does not import ("),
            ("tests.support.broken.rule", "does not import ("),
            ("next.checks.common.WALK_HINT", "names no callable"),
        ],
    )
    def test_a_callable_path(self, dotted: str, problem: str | None) -> None:
        found = callable_problem(dotted)
        if problem is None:
            assert found is None
        else:
            assert found is not None
            assert found.startswith(problem)


class TestNextTag:
    """The `next` tag selects only `next-dj` checks for `manage.py check`."""

    def test_next_tag_runs_next_checks(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"__unknown_top_level__": True}):
            messages = run_checks(tags=[NEXT])
        assert messages
        assert any(message.id == "next.conf.E001" for message in messages)
        assert all(message.id.startswith("next.") for message in messages)

    def test_unregistered_tag_runs_nothing(self) -> None:
        assert run_checks(tags=["__not_a_real_tag__"]) == []

    def test_no_next_check_carries_compatibility_tag(self) -> None:
        next_checks = [
            check
            for check in registry.registered_checks
            if getattr(check, "__module__", "").startswith("next.")
        ]
        assert next_checks
        assert all("compatibility" not in check.tags for check in next_checks)


class TestMisplacedErrors:
    """`misplaced_errors` reports each call outside its module under the call's code."""

    def test_each_call_reports_under_its_code(self, tmp_path: Path) -> None:
        subject = DeclaringCall("page.cut()", CheckCode("shop.W001"), "page.py", "page")
        first, second = tmp_path / "a.py", tmp_path / "b.py"
        messages = misplaced_errors(subject, [first, second])
        assert messages == [
            DjangoWarning(
                f"page.cut() in {first} declares nothing, since the call sits outside "
                "a page.py and so names no page.",
                hint="Call page.cut() at the top of the page.py of the page it is for.",
                obj=str(first),
                id="shop.W001",
            ),
            DjangoWarning(
                f"page.cut() in {second} declares nothing, since the call sits "
                "outside a page.py and so names no page.",
                hint="Call page.cut() at the top of the page.py of the page it is for.",
                obj=str(second),
                id="shop.W001",
            ),
        ]


class TestAsyncCallableError:
    """An async refusal behind a failed load reports under the code it is handed."""

    refusal = AsyncCallableError("action", "handler")

    def test_the_refusal_is_found_as_the_error_or_its_cause(self) -> None:
        wrapped = ImportError("no")
        wrapped.__cause__ = self.refusal
        assert async_refusal(self.refusal) is self.refusal
        assert async_refusal(wrapped) is self.refusal
        assert async_refusal(ImportError("no")) is None
        assert async_refusal(None) is None

    def test_the_error_carries_the_code_and_the_module(self, tmp_path: Path) -> None:
        module = tmp_path / "component.py"
        message = async_callable_error(
            CheckCode("next.components.E015"), module, self.refusal
        )
        assert message == Error(
            f"{module} did not load. {self.refusal}",
            obj=str(module),
            id="next.components.E015",
        )


class TestRegistrationFileErrors:
    """`registration_file_errors` turns registry state into check messages."""

    subject = RegistrationSubject(
        decorator="@context",
        anchor_name="page.py",
        render="page render",
        code=E_PAGE_CONTEXT_UNCOLLECTED,
    )

    def test_anchor_file_registration_reports_nothing(self, tmp_path: Path) -> None:
        errors = registration_file_errors(
            self.subject,
            registrations={tmp_path / "page.py": ("greeting",)},
            misattributed=[],
        )
        assert errors == []

    def test_helper_file_registration_reports_the_dead_binding(
        self, tmp_path: Path
    ) -> None:
        helper = tmp_path / "helpers.py"
        errors = registration_file_errors(
            self.subject,
            registrations={helper: ("greeting", "farewell")},
            misattributed=[],
        )
        assert [e.id for e in errors] == ["next.pages.E015"]
        assert "farewell, greeting" in errors[0].msg

    def test_misattributed_name_is_not_repeated_by_the_helper_arm(
        self, tmp_path: Path
    ) -> None:
        helper = tmp_path / "helpers.py"
        page_file = tmp_path / "page.py"
        errors = registration_file_errors(
            self.subject,
            registrations={helper: ("greeting", "farewell")},
            misattributed=[(page_file, helper, "greeting")],
        )
        assert [e.id for e in errors] == ["next.pages.E015", "next.pages.E015"]
        assert "greeting" in errors[0].msg
        assert errors[1].msg.count("farewell") == 1
        assert "greeting" not in errors[1].msg

    def test_fully_misattributed_helper_reports_once(self, tmp_path: Path) -> None:
        helper = tmp_path / "helpers.py"
        page_file = tmp_path / "page.py"
        errors = registration_file_errors(
            self.subject,
            registrations={helper: ("greeting",)},
            misattributed=[(page_file, helper, "greeting")],
        )
        assert len(errors) == 1
        assert str(page_file) in errors[0].msg

    def test_records_are_ordered_by_their_paths(self, tmp_path: Path) -> None:
        helper = tmp_path / "helpers.py"
        first = tmp_path / "a" / "page.py"
        second = tmp_path / "b" / "page.py"
        errors = registration_file_errors(
            self.subject,
            registrations={},
            misattributed=[(second, helper, "later"), (first, helper, "earlier")],
        )
        assert [str(first) in errors[0].msg, str(second) in errors[1].msg] == [
            True,
            True,
        ]


@pytest.fixture()
def live_caches() -> Iterator[None]:
    """Empty the process-wide memos a check run must leave alone."""
    _forget_live_caches()
    yield
    _forget_live_caches()


def _forget_live_caches() -> None:
    forget_dep_caches()
    forget_page_roots()
    forget_watch_state()
    forget_manager_page_roots()


def _injected_view(request) -> None:
    """Plain callable the resolver compiles a plan for."""


class TestACheckRunLeavesTheLiveCachesWarm:
    """The managers a check run builds are its own, so no live memo is evicted."""

    def test_the_compiled_plan_cache_survives(self, live_caches) -> None:
        """The DI plans stay compiled, so the first request after a check is warm."""
        current_resolver().resolve_dependencies(_injected_view)
        key = introspect_key(_injected_view)
        entry = current_resolver()._plan_cache[key]

        run_checks(tags=[NEXT])

        assert current_resolver()._plan_cache[key] is entry

    def test_the_page_root_memos_survive(self, live_caches) -> None:
        """Both page-root memos stay filled, so no walk asks the routers again."""
        roots = _page_roots()
        static_roots = get_asset_manager().page_roots()
        # An empty tuple is interned, so identity would pass a dropped memo too.
        assert roots
        assert static_roots

        run_checks(tags=[NEXT])

        assert _page_roots() is roots
        assert get_asset_manager()._cached_page_roots is static_roots

    def test_the_watch_state_survives(self, live_caches) -> None:
        """The routers the watcher holds outlive a check run."""
        with override_settings(DEBUG=False):
            _page_backends_for_watch()
            memo = _state.memo
            assert memo is not None

            run_checks(tags=[NEXT])

            assert _state.memo is memo


class TestRawScope:
    """A scope reads as written, `None` where it or `NEXT_FRAMEWORK` is no dict."""

    @pytest.mark.parametrize(
        ("framework", "expected"),
        [
            ({"SITE": {"URL": None}}, {"URL": None}),
            ({"SITE": "x"}, None),
            ({}, None),
            ([], None),
        ],
        ids=["dict", "not_a_dict", "absent", "framework_not_a_dict"],
    )
    def test_the_scope_reads_as_written(self, framework, expected) -> None:
        with written(framework):
            assert raw_scope("SITE") == expected


def _one(request: object) -> None:
    """Take the request."""


def _none() -> None:
    """Take nothing."""


class TestTakesRequest:
    """A callable takes the request when it binds to one positional argument."""

    @pytest.mark.parametrize(
        ("func", "expected"),
        [(_one, True), (_none, False), (len, True), (max, True)],
        ids=["one", "none", "builtin", "no_signature"],
    )
    def test_the_signature_is_bound(self, func, expected) -> None:
        assert takes_request(func) is expected
