from collections.abc import Callable
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from next.intercept import Intercept, InterceptTable, intercepts
from next.ports import PortSlot, RouteAccess
from tests.support.cases.intercepts import RULE_FOR_CASES, RuleForCase


def _rule(target: str, name: str, marker: str = "(.)") -> Intercept:
    return Intercept(
        Path(f"/tree/{target}/page.py"), Path(f"/tree/{name}/page.py"), marker
    )


@pytest.fixture()
def table() -> InterceptTable:
    return InterceptTable()


class TestPublish:
    """A publish replaces the rules of one page root in a single swap."""

    def test_a_new_table_is_empty(self, table: InterceptTable) -> None:
        assert table.all() == ()
        assert table.of(Path("/tree/x/page.py")) == ()

    def test_published_rules_are_found_by_target(self, table: InterceptTable) -> None:
        rule = _rule("feed", "feed/(.)photo")

        table.publish(Path("/tree"), [rule])

        assert table.of(rule.target_file) == (rule,)
        assert table.all() == (rule,)

    def test_a_miss_answers_an_empty_tuple(self, table: InterceptTable) -> None:
        table.publish(Path("/tree"), [_rule("feed", "feed/(.)photo")])

        assert table.of(Path("/tree/other/page.py")) == ()

    def test_a_republish_keeps_the_rules_other_roots_hold_over_a_target(
        self, table: InterceptTable
    ) -> None:
        one = _rule("feed", "feed/(.)alpha")
        two = _rule("feed", "feed/(.)zeta")
        table.publish(Path("/one"), [one])
        table.publish(Path("/two"), [two])

        table.publish(Path("/one"), [])

        assert table.of(one.target_file) == (two,)

    def test_a_republish_moves_a_rule_to_its_new_target(
        self, table: InterceptTable
    ) -> None:
        old = _rule("feed", "feed/(.)photo")
        new = _rule("blog", "blog/(.)post")
        table.publish(Path("/tree"), [old])

        table.publish(Path("/tree"), [new])

        assert table.of(old.target_file) == ()
        assert table.all() == (new,)

    def test_the_rules_of_one_target_follow_the_file_order(
        self, table: InterceptTable
    ) -> None:
        late = _rule("feed", "feed/(.)zeta")
        early = _rule("feed", "feed/(.)alpha")
        middle = _rule("feed", "feed/(.)mid")

        table.publish(Path("/tree"), [late, early, middle])

        assert table.of(late.target_file) == (early, middle, late)

    def test_equal_rules_publish_once(self, table: InterceptTable) -> None:
        rule = _rule("feed", "feed/(.)photo")

        table.publish(Path("/tree"), [rule, _rule("feed", "feed/(.)photo")])

        assert table.all() == (rule,)

    def test_a_second_publish_of_a_root_replaces_its_rules(
        self, table: InterceptTable
    ) -> None:
        old = _rule("feed", "feed/(.)old")
        new = _rule("feed", "feed/(.)new")
        table.publish(Path("/tree"), [old])

        table.publish(Path("/tree"), [new])

        assert table.of(new.target_file) == (new,)
        assert table.all() == (new,)

    def test_an_empty_publish_clears_the_root(self, table: InterceptTable) -> None:
        rule = _rule("feed", "feed/(.)photo")
        table.publish(Path("/tree"), [rule])

        table.publish(Path("/tree"), [])

        assert table.of(rule.target_file) == ()
        assert table.all() == ()

    def test_two_roots_merge_and_replace_independently(
        self, table: InterceptTable
    ) -> None:
        first = _rule("feed", "feed/(.)photo")
        second = _rule("blog", "blog/(.)post")
        table.publish(Path("/one"), [first])
        table.publish(Path("/two"), [second])

        assert sorted(table.all(), key=lambda rule: rule.file) == [second, first]

        table.publish(Path("/one"), [])

        assert table.all() == (second,)
        assert table.of(first.target_file) == ()

    def test_rules_of_two_roots_over_one_target_merge_in_file_order(
        self, table: InterceptTable
    ) -> None:
        beta = _rule("feed", "feed/(.)beta")
        alpha = _rule("feed", "feed/(.)alpha")
        table.publish(Path("/one"), [beta])
        table.publish(Path("/two"), [alpha])

        assert table.of(alpha.target_file) == (alpha, beta)

    def test_a_reader_keeps_the_tuple_it_took_before_a_publish(
        self, table: InterceptTable
    ) -> None:
        rule = _rule("feed", "feed/(.)photo")
        table.publish(Path("/tree"), [rule])
        held = table.of(rule.target_file)

        table.publish(Path("/tree"), [])

        assert held == (rule,)


class TestClear:
    """A clear drops every root."""

    def test_clear_drops_every_rule(self, table: InterceptTable) -> None:
        rule = _rule("feed", "feed/(.)photo")
        table.publish(Path("/one"), [rule])
        table.publish(Path("/two"), [_rule("blog", "blog/(.)post")])

        table.clear()

        assert table.all() == ()
        assert table.of(rule.target_file) == ()

    def test_clear_moves_the_generation_to_its_version(
        self, table: InterceptTable
    ) -> None:
        before = table.generation

        table.clear()

        assert table.generation != before
        assert table.generation == table.version

    def test_a_publish_leaves_the_generation(self, table: InterceptTable) -> None:
        before = table.generation

        table.publish(Path("/tree"), [_rule("feed", "feed/(.)photo")])

        assert table.generation == before


def _publish_one(table: InterceptTable) -> None:
    table.publish(Path("/tree"), [_rule("feed", "feed/(.)photo")])


def _refuse_stale(table: InterceptTable) -> None:
    table.publish(Path("/tree"), [], generation=table.generation - 1)


@pytest.mark.parametrize(
    ("move", "moves"),
    [
        pytest.param(_publish_one, True, id="publish"),
        pytest.param(InterceptTable.clear, True, id="clear"),
        pytest.param(_refuse_stale, False, id="stale_publish"),
    ],
)
def test_a_change_draws_a_version(table: InterceptTable, move, moves) -> None:
    before = table.version

    move(table)

    assert (table.version != before) is moves


_HELD = (_rule("feed", "feed/(.)a"), _rule("feed", "feed/(.)b"))


def _hold_nothing(_table: InterceptTable) -> None:
    return None


def _hold_rules(table: InterceptTable) -> None:
    table.publish(Path("/tree"), _HELD)


@pytest.mark.parametrize(
    ("hold", "held"),
    [
        pytest.param(_hold_nothing, (), id="nothing-held"),
        pytest.param(_hold_rules, _HELD, id="rules"),
    ],
)
def test_a_publish_of_the_rules_held_is_no_change(
    table: InterceptTable,
    hold: Callable[[InterceptTable], None],
    held: tuple[Intercept, ...],
) -> None:
    hold(table)
    before = table.version

    published = table.publish(Path("/tree"), reversed(held))

    assert (published, table.version, table.holds(Path("/tree"))) == (
        False,
        before,
        True,
    )


class TestRuleFor:
    """The rule of an intercept page is found by its own file with one dict get."""

    @pytest.mark.parametrize("spell", [Path, str], ids=["path", "string"])
    @pytest.mark.parametrize("case", RULE_FOR_CASES, ids=lambda case: case.id)
    def test_the_rule_of_a_file(
        self, table: InterceptTable, case: RuleForCase, spell: Callable[[str], object]
    ) -> None:
        rules = [_rule(target, name) for target, name in case.published]
        table.publish(Path("/tree"), rules)

        found = table.rule_for(spell(f"/tree/{case.asked}/page.py"))

        assert found == (None if case.expected is None else rules[case.expected])

    @pytest.mark.parametrize(
        ("after", "expected"),
        [
            pytest.param([], None, id="dropped"),
            pytest.param([_rule("blog", "feed/(.)photo")], 0, id="retargeted"),
        ],
    )
    def test_a_republish_replaces_the_rule_of_a_file(
        self, table: InterceptTable, after, expected
    ) -> None:
        rule = _rule("feed", "feed/(.)photo")
        table.publish(Path("/tree"), [rule])

        table.publish(Path("/tree"), after)

        assert table.rule_for(rule.file) == (None if expected is None else after[0])

    def test_another_root_keeps_its_rules(self, table: InterceptTable) -> None:
        kept = _rule("blog", "blog/(.)post")
        table.publish(Path("/one"), [_rule("feed", "feed/(.)photo")])
        table.publish(Path("/two"), [kept])

        table.publish(Path("/one"), [])

        assert table.rule_for(kept.file) == kept

    def test_clear_drops_every_file(self, table: InterceptTable) -> None:
        rule = _rule("feed", "feed/(.)photo")
        table.publish(Path("/tree"), [rule])

        table.clear()

        assert table.rule_for(rule.file) is None


@pytest.mark.parametrize(
    ("name", "host"),
    [
        pytest.param("feed/(.)photo", "/tree/feed", id="marked-page"),
        pytest.param("feed/(.)photo/[int:pk]", "/tree/feed", id="page-below-marker"),
        pytest.param("(shop)/(..)cart/(group)", "/tree/(shop)", id="groups-around"),
        pytest.param("(...)login", "/tree", id="marker-at-root"),
    ],
)
def test_the_host_holds_the_marked_directory(name: str, host: str) -> None:
    assert _rule("feed", name).host == Path(host)


class TestGeneration:
    """A publish naming a stale generation is refused and changes nothing."""

    def test_no_generation_always_publishes(self, table: InterceptTable) -> None:
        table.clear()

        assert table.publish(Path("/tree"), [_rule("feed", "feed/(.)photo")]) is True
        assert len(table.all()) == 1

    def test_the_current_generation_publishes(self, table: InterceptTable) -> None:
        table.clear()

        published = table.publish(
            Path("/tree"), [_rule("feed", "feed/(.)photo")], generation=table.generation
        )

        assert published is True
        assert len(table.all()) == 1

    def test_a_stale_generation_is_refused(self, table: InterceptTable) -> None:
        stale = table.generation
        table.clear()

        published = table.publish(
            Path("/tree"), [_rule("feed", "feed/(.)photo")], generation=stale
        )

        assert published is False
        assert table.all() == ()


_FILLED = _rule("feed", "feed/(.)photo")


def _filled_table(*, ready: bool = True) -> tuple[InterceptTable, list[int]]:
    calls: list[int] = []

    def source() -> bool:
        calls.append(len(calls))
        table.publish(Path("/tree"), [_FILLED])
        return ready

    table = InterceptTable(source)
    return table, calls


def _of(table: InterceptTable) -> object:
    return table.of(_FILLED.target_file)


def _rule_for(table: InterceptTable) -> object:
    return table.rule_for(_FILLED.file)


def _all(table: InterceptTable) -> object:
    return table.all()


def _version(table: InterceptTable) -> object:
    return table.version


_READS = [
    pytest.param(_of, id="of"),
    pytest.param(_rule_for, id="rule_for"),
    pytest.param(_all, id="all"),
    pytest.param(_version, id="version"),
]


class TestFill:
    """A read fills the table from its source once per clear."""

    @pytest.mark.parametrize("read", _READS)
    def test_every_read_fills_once_per_clear(
        self, read: Callable[[InterceptTable], object]
    ) -> None:
        table, calls = _filled_table()

        read(table)
        read(table)
        table.clear()
        read(table)

        assert len(calls) == 2

    def test_a_version_read_first_stamps_the_filled_table(self) -> None:
        table, _calls = _filled_table()

        stamp = table.version
        rules = (table.of(_FILLED.target_file), table.rule_for(_FILLED.file))

        assert (rules, table.version) == (((_FILLED,), _FILLED), stamp)

    def test_a_source_not_ready_is_asked_again(self) -> None:
        table, calls = _filled_table(ready=False)

        table.all()
        table.all()

        assert len(calls) == 2

    def test_a_clear_inside_the_fill_leaves_the_table_unfilled(self) -> None:
        calls: list[int] = []

        def source() -> bool:
            calls.append(len(calls))
            if len(calls) == 1:
                table.clear()
            return True

        table = InterceptTable(source)

        stamps = {table.version for _read in range(3)}

        assert (stamps, len(calls)) == ({table.generation}, 2)

    def test_a_read_inside_the_fill_takes_the_table_as_is(self) -> None:
        seen: list[tuple[Intercept, ...]] = []

        def source() -> bool:
            seen.append(table.all())
            table.publish(Path("/tree"), [_FILLED])
            return True

        table = InterceptTable(source)

        assert table.all() == (_FILLED,)
        assert seen == [()]


@pytest.mark.parametrize(
    ("published", "after", "held"),
    [
        pytest.param(Path("/tree"), _hold_nothing, True, id="published"),
        pytest.param(Path("/other"), _hold_nothing, False, id="another-root"),
        pytest.param(Path("/tree"), InterceptTable.clear, False, id="cleared"),
    ],
)
def test_a_root_is_held_from_its_publish_to_the_next_clear(
    table: InterceptTable,
    published: Path,
    after: Callable[[InterceptTable], None],
    *,
    held: bool,
) -> None:
    table.publish(published, [])

    after(table)

    assert table.holds(Path("/tree")) is held


def test_the_process_table_fills_through_the_route_access_port_once_bound() -> None:
    slot: PortSlot[RouteAccess] = PortSlot("route access port")
    access = MagicMock(spec=RouteAccess)
    intercepts.clear()

    with patch("next.intercept.route_access_slot", slot):
        intercepts.all()
        slot.set(access)
        intercepts.all()
        intercepts.all()

    assert access.publish_intercepts.call_count == 1
