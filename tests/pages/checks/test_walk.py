import os
from collections import Counter
from pathlib import Path
from unittest import mock

import pytest
from django.test import override_settings

from next.forms.checks.actions import check_empty_branches
from next.pages.checks import walk
from next.pages.checks.groups import (
    check_parenthesised_directory_names,
    check_pointless_route_groups,
)
from next.pages.checks.intercepts import check_intercept_scope, check_nested_intercepts
from next.pages.checks.structure import check_pages_structure
from next.pages.checks.walk import holds_files, tree_listing, tree_walk
from next.utils import PageDir
from tests.support import file_router_config_entry, routed, write_page
from tests.support.cases.directories import (
    DIRECTORY_CONTENT_CASES,
    REMOVED_PAGE_CASES,
    DirectoryContentCase,
    RemovedPageCase,
)
from tests.support.checks import fill
from tests.support.imports import statements
from tests.support.trees import NAMESPACED_URLCONF


_TREE_CHECKS = (
    check_pages_structure,
    check_empty_branches,
    check_parenthesised_directory_names,
    check_pointless_route_groups,
    check_intercept_scope,
    check_nested_intercepts,
)


def _report(root: Path) -> list[tuple[str, str]]:
    with routed(root):
        return [
            (message.id, message.msg) for check in _TREE_CHECKS for message in check()
        ]


class TestHoldsFiles:
    """A directory is there for the checks once it holds a file of the project."""

    @pytest.mark.parametrize("case", DIRECTORY_CONTENT_CASES, ids=lambda c: c.id)
    def test_content_decides(self, tmp_path: Path, case: DirectoryContentCase) -> None:
        fill(tmp_path / "a", case.entries)

        assert holds_files(tmp_path / "a") is case.present

    @pytest.mark.parametrize("name", ["linked", ".linked"])
    def test_a_link_to_a_directory_is_content(self, tmp_path: Path, name: str) -> None:
        fill(tmp_path / "target", ("page.py",))
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / name).symlink_to(tmp_path / "target")

        assert holds_files(tmp_path / "a")

    def test_a_missing_path_and_a_file_hold_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "notes.txt").write_text("")

        assert not holds_files(tmp_path / "missing")
        assert not holds_files(tmp_path / "notes.txt")

    def test_an_unreadable_directory_is_there(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        locked = tmp_path / "a" / "locked"
        locked.mkdir(parents=True)
        listing = os.scandir

        def refuse(path: Path) -> object:
            if Path(path) == locked:
                raise PermissionError(path)
            return listing(path)

        monkeypatch.setattr("next.utils.os.scandir", refuse)

        assert holds_files(tmp_path / "a")
        assert tree_listing(locked) == PageDir(frozenset(), ())


@pytest.mark.usefixtures("form_registries")
class TestLeftoverOfARemovedPage:
    """What a removed page leaves behind changes no report of the page checks."""

    @pytest.fixture()
    def tree(self, root: Path) -> Path:
        write_page(root)
        write_page(root, "a")
        write_page(root, "(shop)/x")
        return root

    @pytest.mark.parametrize(
        "entries",
        [(), ("__pycache__/page.pyc",), (".DS_Store",)],
        ids=["empty", "bytecode", "hidden"],
    )
    @pytest.mark.parametrize(
        "trail", [*(case.trail for case in REMOVED_PAGE_CASES), "(shop)/y"]
    )
    def test_the_report_is_that_of_a_clone(
        self, tree: Path, trail: str, entries: tuple[str, ...]
    ) -> None:
        clone = _report(tree)
        fill(tree / trail, entries)

        assert [found[0] for found in clone] == ["next.pages.W024"]
        assert _report(tree) == clone

    @pytest.mark.parametrize("case", REMOVED_PAGE_CASES, ids=lambda c: c.trail)
    def test_a_file_brings_the_directory_back(
        self, tree: Path, case: RemovedPageCase
    ) -> None:
        fill(tree / case.trail, ("notes.txt",))

        found = sorted(code for code, _message in _report(tree))

        assert found == sorted((*case.codes, "next.pages.W024"))

    def test_a_tree_of_leftovers_alone_is_silent(self, root: Path) -> None:
        fill(root, ("__pycache__/page.pyc", "[id]/__pycache__/page.pyc"))

        assert _report(root) == []

    @pytest.mark.parametrize("trail", ["foo", "[id]", "(shop)/y", "(shop)/.y"])
    def test_a_link_to_a_leftover_reads_as_the_dangling_link_of_a_clone(
        self, tree: Path, trail: str
    ) -> None:
        shared = tree.parent / "shared"
        (tree / trail).symlink_to(shared)
        clone = _report(tree)
        fill(shared, ("__pycache__/page.pyc",))

        assert _report(tree) == clone

    @pytest.mark.parametrize("directory", ["", "a", "_drafts"])
    def test_a_link_loop_stops_no_check(self, tree: Path, directory: str) -> None:
        clone = _report(tree)
        fill(tree / directory, ())
        loop = tree / directory / "loop"
        loop.symlink_to(loop)

        assert _report(tree) == clone

    def test_a_run_reads_each_directory_once(self, tree: Path) -> None:
        fill(tree, ("b/c/d/e/template.djx", "(.)photo/f/g/template.djx"))

        with mock.patch.object(walk, "read_page_dir", wraps=walk.read_page_dir) as read:
            _report(tree)
        reads = Counter(call.args[0] for call in read.call_args_list)

        assert reads[tree / "b/c/d/e"] == 1
        assert set(reads.values()) == {1}

    def test_the_checks_list_directories_through_the_walk_alone(self) -> None:
        listings = {"next.utils.list_page_dir", "next.utils.read_page_dir"}
        readers = {
            module
            for module, name, _line, _kind in statements()
            if module.startswith("next.pages.checks") and name in listings
        }

        assert readers == {"next.pages.checks.walk"}


def _targets(root: Path | None = None) -> list[tuple[str, str]]:
    return sorted(
        (hit.root.path.name, hit.target_trail)
        for hit in tree_walk().intercepts
        if root is None or hit.root.path == root
    )


class TestRouterMirror:
    """The checks walk enters the trees as the routers that report them do."""

    def test_a_router_over_a_nested_tree_does_not_hide_it_from_another(
        self, root: Path
    ) -> None:
        inner = root / "inner"
        write_page(root, "inner/photo")
        write_page(root, "inner/(.)photo", body="<p/>")
        outer = file_router_config_entry(pages_dir=root)
        nested = file_router_config_entry(pages_dir=inner)

        with override_settings(
            ROOT_URLCONF=NAMESPACED_URLCONF,
            NEXT_FRAMEWORK={"PAGE_BACKENDS": [outer, nested]},
        ):
            found = _targets()

        assert found == [("inner", "photo"), ("pages", "inner/photo")]

    def test_a_tree_nested_in_another_of_one_router_is_left_to_its_own_walk(
        self, root: Path
    ) -> None:
        inner = root / "inner"
        write_page(root, "inner/photo")
        write_page(root, "inner/(.)photo", body="<p/>")

        with routed(root, inner):
            found = _targets()

        assert found == [("inner", "photo")]

    def test_a_symlinked_alias_of_a_directory_is_walked_under_its_own_trail(
        self, root: Path
    ) -> None:
        write_page(root, "a/photo")
        write_page(root, "a/(.)photo", body="<p/>")
        (root / "b").symlink_to(root / "a", target_is_directory=True)

        with routed(root):
            found = _targets()

        assert found == [("pages", "a/photo"), ("pages", "b/photo")]

    def test_a_tree_two_routers_share_is_walked_once(self, root: Path) -> None:
        write_page(root, "photo")
        write_page(root, "(.)photo", body="<p/>")
        entry = file_router_config_entry(pages_dir=root)

        with override_settings(
            ROOT_URLCONF=NAMESPACED_URLCONF,
            NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry, dict(entry)]},
        ):
            found = _targets()

        assert found == [("pages", "photo")]

    def test_a_failed_route_manager_walks_nothing(self) -> None:
        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": [{"BACKEND": "no.such.Router"}]}
        ):
            assert tree_walk().intercepts == ()
