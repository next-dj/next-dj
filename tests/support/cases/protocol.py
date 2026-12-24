from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pytest

from tests.support.access import PAGE_HEAD
from tests.support.checks import write_files


if TYPE_CHECKING:
    from pathlib import Path


OUTSIDE: Final = f"{PAGE_HEAD}page.protocol(enabled=False)\n"
INSIDE: Final = f"{PAGE_HEAD}page.protocol(enabled=True)\n"
LEAF: Final = "section/leaf/page.py"

SIDES: Final = pytest.mark.parametrize(
    ("head", "flagged"),
    [
        pytest.param(PAGE_HEAD, True, id="inside"),
        pytest.param(OUTSIDE, False, id="outside"),
    ],
)
"""The head of a page in the protocol and out of it, and whether a check flags it."""

ACTING: Final = (
    "\nfrom next.forms import action\n\n\n"
    '@action("save_note")\n'
    "def save_note():\n"
    "    return None\n"
)
"""The source of a page beneath its head that registers the form action `save_note`."""

HIDING_GUARD: Final = """
from django.http import Http404

from next.pages import context, page

page.public()


@context("gate", guard=True)
def gate() -> str:
    raise Http404
"""
"""A public page whose guard answers as a missing address."""


@dataclass(frozen=True, slots=True)
class ProtocolCase:
    """What the `page.py` of a section and of its page declare, and where it ends.

    `own` is `None` for a page of a lone `template.djx`.
    """

    id: str
    above: str | None
    own: str | None
    outside: bool

    def write(self, root: Path, body: str, source: str = "") -> None:
        """Write the page with `body` as its template and `source` in its `page.py`."""
        files = {"section/leaf/template.djx": body}
        if self.above is not None:
            files["section/page.py"] = self.above
        if self.own is not None:
            files[LEAF] = f"{self.own}{source}"
        write_files(root, files)


DECLARING_CASES: tuple[ProtocolCase, ...] = (
    ProtocolCase("undeclared", None, PAGE_HEAD, outside=False),
    ProtocolCase("own", None, OUTSIDE, outside=True),
    ProtocolCase("inherited", OUTSIDE, PAGE_HEAD, outside=True),
    ProtocolCase("brought_back", OUTSIDE, INSIDE, outside=False),
)

PROTOCOL_CASES: tuple[ProtocolCase, ...] = (
    *DECLARING_CASES,
    ProtocolCase("virtual_page", OUTSIDE, None, outside=True),
)
