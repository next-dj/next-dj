from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from tests.support.access import PAGE_HEAD
from tests.support.checks import write_files


if TYPE_CHECKING:
    from pathlib import Path


OUTSIDE: Final = f"{PAGE_HEAD}page.protocol(enabled=False)\n"
INSIDE: Final = f"{PAGE_HEAD}page.protocol(enabled=True)\n"
LEAF: Final = "section/leaf/page.py"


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
