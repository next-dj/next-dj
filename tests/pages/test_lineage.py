from collections.abc import Callable
from pathlib import Path

import pytest

from next.intercept import Intercept, intercepts
from next.pages.lineage import HostSection, LinePage, lineage
from tests.support.cases.intercepts import (
    LINE_CASES,
    SECTION_CASES,
    LineCase,
    SectionCase,
)


ROOT = Path("/t")


def _file(trail: str) -> Path:
    return ROOT / trail / "page.py"


def _publish(*rules: tuple[str, str]) -> list[Intercept]:
    published = [Intercept(_file(target), _file(file), "(.)") for target, file in rules]
    intercepts.publish(ROOT, published)
    return published


class TestLine:
    """A routed page runs its ancestors, an intercept the line of its target first."""

    @pytest.mark.parametrize("case", LINE_CASES, ids=lambda case: case.id)
    def test_the_pages_of_a_line(self, case: LineCase) -> None:
        _publish(*case.rules)

        line = lineage(_file(case.trail))

        assert line.pages == tuple(
            LinePage(_file(page), level, role) for page, level, role in case.expected
        )
        assert line.target == (None if case.target is None else _file(case.target))

    @pytest.mark.parametrize("case", SECTION_CASES, ids=lambda case: case.id)
    def test_the_section_of_an_intercept(self, case: SectionCase) -> None:
        _publish((case.target, case.file))

        line = lineage(_file(case.file))
        assert line.target is not None
        section = HostSection.over(line.above[-1], line.target)

        assert line.above == tuple(map(_file, case.pages))
        assert section.file == _file(case.pages[-1])
        assert (section.lost, section.foreign) == (case.lost, case.foreign)

    @pytest.mark.parametrize(
        ("rule", "file"),
        [
            pytest.param(("feed", "feed/(.)b"), "/t/feed/page.py", id="routed-page"),
            pytest.param(("feed", "wide"), "/t/wide/page.py", id="no-marker"),
        ],
    )
    def test_any_other_page_sits_in_no_section(
        self, rule: tuple[str, str], file: str
    ) -> None:
        _publish(rule)

        assert lineage(Path(file)).above == ()

    def test_a_marker_at_the_filesystem_root_has_nothing_above(self) -> None:
        file = Path("/(.)a/page.py")
        intercepts.publish(Path("/"), [Intercept(Path("/a/page.py"), file, "(.)")])

        assert lineage(file).above == ()


def _republish_empty() -> None:
    intercepts.publish(ROOT, [])


class TestMemo:
    """A line is held until the intercept table changes."""

    def test_an_unchanged_table_serves_the_held_line(self) -> None:
        _publish(("feed/[id]", "feed/(.)[id]"))

        first = lineage(_file("feed/(.)[id]"))

        assert lineage(_file("feed/(.)[id]")) is first

    @pytest.mark.parametrize(
        "move",
        [
            pytest.param(_republish_empty, id="republish"),
            pytest.param(intercepts.clear, id="clear"),
        ],
    )
    def test_a_table_change_rebuilds_the_line(self, move: Callable[[], None]) -> None:
        _publish(("feed/[id]", "feed/(.)[id]"))
        assert lineage(_file("feed/(.)[id]")).target == _file("feed/[id]")

        move()

        assert lineage(_file("feed/(.)[id]")).target is None
