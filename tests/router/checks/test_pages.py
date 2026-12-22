from collections.abc import Iterator
from pathlib import Path

import pytest

from next.pages.declarations import page_declarations
from next.pages.loaders import load_python_module_memo
from next.router.checks import check_no_store_pages, check_router_declarations
from tests.support import routed, write_page
from tests.support.checks import located, run_check, write_file


_ROUTER_ON = {"ENABLED": True}
_NO_STORE = 'template = "ok"\ncache = False\n'


class TestNoStorePages:
    """`next.router.W003` names a page whose cache forbids every store."""

    def test_no_store(self, root: Path) -> None:
        write_page(root, "a", _NO_STORE)
        write_page(root, "b", 'template = "ok"\ncache = 60\n')
        write_page(root, "c")

        messages = run_check(check_no_store_pages, root, ROUTER=_ROUTER_ON)

        assert located(messages, root) == [("next.router.W003", "a/page.py")]

    def test_a_page_the_router_skips_is_neither_run_nor_named(
        self, root: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        write_page(root, "_drafts", "raise RuntimeError\n")
        write_page(root, "_drafts/old", _NO_STORE)

        assert run_check(check_no_store_pages, root, ROUTER=_ROUTER_ON) == []
        assert caplog.records == []

    @pytest.mark.parametrize(
        ("trail", "source"),
        [("(.)a", _NO_STORE), ("guard", "cache = False\n")],
        ids=["intercept", "no-body"],
    )
    def test_a_page_that_serves_no_url_is_silent(
        self, root: Path, trail: str, source: str
    ) -> None:
        write_page(root, "a")
        write_page(root, trail, source)

        assert run_check(check_no_store_pages, root, ROUTER=_ROUTER_ON) == []

    def test_a_page_of_a_nested_tree_is_named_once(self, root: Path) -> None:
        write_page(root, "inner/a", _NO_STORE)

        with routed(root, root / "inner", ROUTER=_ROUTER_ON):
            messages = check_no_store_pages()

        assert located(messages, root) == [("next.router.W003", "inner/a/page.py")]


class TestDeclarations:
    """`next.router.E001` names a `page.router()` call made outside a `page.py`."""

    @pytest.fixture(autouse=True)
    def _fresh(self) -> Iterator[None]:
        page_declarations.reset()
        yield
        page_declarations.reset()

    def test_a_misplaced_call(self, tmp_path: Path) -> None:
        load_python_module_memo(
            write_file(
                tmp_path / "a" / "page.py",
                "from next.pages import page\npage.router(prefetch=False)\n",
            )
        )
        load_python_module_memo(
            write_file(
                tmp_path / "helpers.py", "from next.pages import page\npage.router()\n"
            )
        )
        (message,) = check_router_declarations()
        assert message.id == "next.router.E001"
        assert "outside a page.py" in message.msg
