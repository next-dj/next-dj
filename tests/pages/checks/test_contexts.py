from pathlib import Path
from typing import Literal
from unittest.mock import patch

import pytest

from next.deps import Depends
from next.pages.checks.contexts import (
    annotation_mismatch,
    check_async_context_reads,
    check_async_dependency_cycles,
    check_context_cycles,
    check_context_registration_files,
    check_inheritable_reads,
)
from next.pages.loaders import load_python_module_memo
from tests.support import (
    bound_dependency,
    patch_checks_route_manager,
    routed,
    write_page,
)
from tests.support.access import page_source


_ORG = 'from next.pages import context\n\n@context("org")\ndef org():\n    return 1\n'
_LOOP_A = Depends("loop_a")
_LOOP_B = Depends("loop_b")


def _returns_dict() -> dict:
    return {}


def _returns_mapping() -> dict[str, int]:
    return {}


def _returns_str() -> str:
    return ""


def _unannotated():
    return {}


def _returns_literal() -> Literal["x"]:
    return "x"


class _UnanswerableCheck(type):
    def __subclasscheck__(cls, subclass) -> bool:
        raise TypeError


class _UnanswerableMapping(metaclass=_UnanswerableCheck):
    pass


class TestReturnAnnotationHelpers:
    """The return-shape probe both the context and the metadata checks share."""

    @pytest.mark.parametrize(
        ("func", "expected"),
        [
            (_returns_dict, None),
            (_returns_mapping, None),
            (_returns_str, "str"),
            (_unannotated, None),
            (_returns_literal, "Literal"),
        ],
        ids=["dict", "generic_dict", "str", "unannotated", "non_type"],
    )
    def test_the_mismatch_is_read_off_the_resolved_hint(self, func, expected) -> None:
        assert annotation_mismatch(func) == expected

    def test_a_subclass_probe_that_raises_reads_as_a_mismatch(self) -> None:
        # A third-party ABC hook may raise TypeError from inside issubclass.
        with patch("next.pages.checks.contexts.Mapping", _UnanswerableMapping):
            assert annotation_mismatch(_returns_dict) == "dict"


class TestStrayContexts:
    """next.pages.E015 flags a `@context` outside a `page.py`, which no render reads."""

    def test_a_helper_context_is_flagged(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(root, "a", page_source())
        declaring = root / "a" / "helpers.py"
        declaring.write_text(_ORG)
        load_python_module_memo(declaring)

        with routed(root):
            messages = check_context_registration_files()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.E015", str(declaring))
        ]
        assert "is not a page.py" in messages[0].msg


_SERIAL = (
    "from next.pages import context\n\n"
    "@context('a_rows')\n"
    "async def a_rows():\n    return [1]\n\n"
    "@context('b_count')\n"
    "def b_count(a_rows):\n    return len(a_rows)\n\n"
    "@context('c_free')\n"
    "def c_free():\n    return 0\n\n"
    "template = 'ok'\n"
)

_SERIALISING = _SERIAL + ("\n@context('a_more')\nasync def a_more():\n    return 2\n")

_INDIRECT = (
    "from next.pages import Context, context\n\n"
    "@context\n"
    "async def a_spread() -> dict:\n    return {'x': 1}\n\n"
    "@context('a_rows')\n"
    "async def a_rows():\n    return [1]\n\n"
    "@context('b_spread')\n"
    "def b_spread(x=None):\n    return x\n\n"
    "@context('b_count')\n"
    "def b_count(total=Context(lambda a_rows: len(a_rows))):\n    return total\n\n"
    "template = 'ok'\n"
)

_ASYNC_ONLY = (
    "from next.pages import context\n\n"
    "@context('a_rows')\n"
    "async def a_rows():\n    return [1]\n\n"
    "@context('b_count')\n"
    "async def b_count(a_rows):\n    return len(a_rows)\n\n"
    "template = 'ok'\n"
)

_CYCLING = (
    "from next.deps import Depends\n"
    "from next.pages import context\n\n"
    "@context('rows')\n"
    "async def rows(value=Depends('loop_a')):\n    return value\n\n"
    "@context('plain')\n"
    "def plain():\n    return 1\n\n"
    "template = 'ok'\n"
)


async def _loop_a(value=_LOOP_B) -> object:
    return value


async def _loop_b(value=_LOOP_A) -> object:
    return value


async def _leaf() -> int:
    return 1


@pytest.mark.usefixtures("framework_providers")
class TestAsyncContextReads:
    """next.pages.W029 flags a sync `@context` waiting on an async one read by name."""

    def test_a_sync_reader_of_an_async_key_is_flagged(self, tmp_path: Path) -> None:
        page_file = write_page(tmp_path, "", _SERIALISING)

        with patch_checks_route_manager(pages_directory=tmp_path):
            messages = check_async_context_reads()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.W029", str(page_file))
        ]
        assert "'b_count'" in messages[0].msg
        assert "a_rows" in messages[0].msg

    @pytest.mark.parametrize("source", [_SERIAL, _INDIRECT], ids=["serial", "indirect"])
    def test_a_read_that_loses_no_overlap_is_not_flagged(
        self, tmp_path: Path, source: str
    ) -> None:
        write_page(tmp_path, "", source)

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_async_context_reads() == []

    def test_an_async_reader_is_not_flagged(self, tmp_path: Path) -> None:
        write_page(tmp_path, "", _ASYNC_ONLY)

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_async_context_reads() == []

    def test_a_sync_page_is_not_flagged(self, tmp_path: Path) -> None:
        write_page(tmp_path, "", _ORG + "\ntemplate = 'ok'\n")

        with patch_checks_route_manager(pages_directory=tmp_path):
            assert check_async_context_reads() == []


def _reading(signature: str, *, options: str = "", rows: str = "") -> str:
    return (
        "from next.deps import Depends\n"
        "from next.pages import Context, context\n"
        "from next.urls import DUrl\n\n"
        f"@context('total'{options})\n"
        f"def total({signature}):\n    return 1\n\n"
        f"@context('rows')\n"
        f"def rows({rows}):\n    return []\n"
    )


_BARE = "\ntemplate = 'ok'\n"
_PASSING = ", inherit_context=True"


@pytest.mark.usefixtures("framework_providers")
class TestContextCycles:
    """next.pages.E063 names the callables of one `page.py` that read each other."""

    @pytest.mark.parametrize(
        ("signature", "expected"),
        [
            pytest.param("rows=()", ["next.pages.E063"], id="name"),
            pytest.param("x=Context('rows')", ["next.pages.E063"], id="marker"),
            pytest.param("rows: DUrl[int]", [], id="segment"),
            pytest.param("other=0", [], id="outside"),
        ],
    )
    def test_a_circle_is_an_error(
        self, tmp_path: Path, signature: str, expected: list[str]
    ) -> None:
        page_file = write_page(tmp_path, "", _reading(signature, rows="total") + _BARE)

        with routed(tmp_path):
            messages = check_context_cycles()

        assert [(m.id, m.obj) for m in messages] == [
            (code, str(page_file)) for code in expected
        ]
        assert all("total -> rows -> total" in m.msg for m in messages)
        assert all("DUrl" in m.msg for m in messages)

    def test_an_ancestor_without_a_body_is_reported_once(self, tmp_path: Path) -> None:
        above = write_page(tmp_path, "a", _reading("rows=()", rows="total"))
        write_page(tmp_path, "a/b", _BARE)
        write_page(tmp_path, "a/c", _BARE)

        with routed(tmp_path):
            messages = check_context_cycles()

        assert [m.obj for m in messages] == [str(above)]


@pytest.mark.usefixtures("framework_providers")
class TestInheritableReads:
    """next.pages.W034 names an inheritable callable reading a key its page keeps."""

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            pytest.param(_reading("rows", options=_PASSING), 1, id="name"),
            pytest.param(_reading("rows=()", options=_PASSING), 1, id="default"),
            pytest.param(
                _reading("x=Context('rows')", options=_PASSING), 1, id="marker"
            ),
            pytest.param(
                _reading("x=Depends(lambda rows: 0)", options=_PASSING), 1, id="factory"
            ),
            pytest.param(_reading("rows: DUrl[int]", options=_PASSING), 0, id="url"),
            pytest.param(_reading("total=0", options=_PASSING), 0, id="own-key"),
            pytest.param(_reading("rows"), 0, id="page-callable"),
            pytest.param(
                _reading("rows", options=_PASSING).replace(
                    "'rows')", f"'rows'{_PASSING})"
                ),
                0,
                id="inheritable-key",
            ),
        ],
    )
    def test_the_read_is_warned_about(
        self, tmp_path: Path, source: str, expected: int
    ) -> None:
        page_file = write_page(tmp_path, "", source + _BARE)

        with routed(tmp_path):
            messages = check_inheritable_reads()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.W034", str(page_file))
        ] * expected
        assert all("'total'" in m.msg and "'rows'" in m.msg for m in messages)


class TestAsyncDependencyCycles:
    """next.pages.W030 flags an async `@context` reaching a cycle of dependencies."""

    def test_a_cycle_is_flagged_without_running_anything(self, tmp_path: Path) -> None:
        page_file = write_page(tmp_path, "", _CYCLING)

        with (
            bound_dependency("loop_a", _loop_a),
            bound_dependency("loop_b", _loop_b),
            patch_checks_route_manager(pages_directory=tmp_path),
        ):
            messages = check_async_dependency_cycles()

        assert [(m.id, m.obj) for m in messages] == [
            ("next.pages.W030", str(page_file))
        ]
        assert "'rows'" in messages[0].msg

    def test_an_acyclic_dependency_is_not_flagged(self, tmp_path: Path) -> None:
        write_page(tmp_path, "", _CYCLING)

        with (
            bound_dependency("loop_a", _leaf),
            patch_checks_route_manager(pages_directory=tmp_path),
        ):
            assert check_async_dependency_cycles() == []
