from typing import ClassVar, override

import pytest
from django.core.checks import run_checks
from django.test import override_settings

from next.checks import NEXT
from next.discovery import require_page_roots
from next.urls import PageRoot
from tests.support import EntryRouter, RaisingRootsRouter


class ListedRouter(EntryRouter):
    """A third-party router that notes each listing of its trees."""

    listed: ClassVar[list[str]] = []

    @override
    def page_roots(self) -> list[PageRoot]:
        self.listed.append(self.config["NAME"])
        return []


class FailingRouter(EntryRouter, RaisingRootsRouter):
    """A third-party router whose tree listing raises."""


def _entry(router: type[EntryRouter], name: str = "") -> dict[str, object]:
    return {"BACKEND": f"{__name__}.{router.__name__}", "NAME": name}


@pytest.mark.parametrize(
    "listed", ["sub_urls", [""], [1]], ids=["string", "empty", "number"]
)
def test_a_mistyped_urlconfs_draws_one_report(listed) -> None:
    with override_settings(NEXT_FRAMEWORK={"URLCONFS": listed}):
        messages = run_checks(tags=[NEXT])

    assert [message.id for message in messages if "URLCONFS" in message.msg] == [
        "next.conf.E005"
    ]


class TestRequirePageRoots:
    """`collectstatic` reads the trees of every router and stops at one that fails."""

    @pytest.fixture(autouse=True)
    def _unlisted(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(ListedRouter, "listed", [])

    def test_every_router_lists_its_trees(self) -> None:
        entries = [_entry(ListedRouter, "first"), _entry(ListedRouter, "second")]

        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": entries}):
            ListedRouter.listed.clear()
            require_page_roots()

        assert ListedRouter.listed == ["first", "second"]

    def test_a_failing_router_raises_its_own_error(self) -> None:
        entries = [_entry(ListedRouter, "first"), _entry(FailingRouter)]

        with (
            override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": entries}),
            pytest.raises(RuntimeError, match="database is down"),
        ):
            require_page_roots()
