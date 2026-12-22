import enum

import pytest

from next.conf.frozen import freeze
from next.conf.shapes import (
    Misfit,
    Section,
    Shape,
    alternatives,
    choice,
    count,
    flag,
    int_between,
    is_int,
    member,
    misfits,
    modes,
    non_negative_number,
    number,
    owned,
    pick,
    positive_number,
    require,
    shown,
    text,
    texts,
)
from next.errors import SettingShapeError


class Mode(enum.StrEnum):
    FAST = "fast"
    SLOW = "slow"


FLAG = Shape(flag, "True or False")
NESTED = Section({"DEPTH": Shape(count(1), "an integer from 1")})
SWITCHED = Section({"ON": FLAG}, other=FLAG)
OWNED = Section(
    {"BACKEND": Shape(text, "a dotted path"), "OPTIONS": Section({"SIZE": FLAG})}
)
FOREIGN = Section({"SIZE": FLAG}, default="shipped.Backend")
BOUNDED = Section(
    {
        "LOW": Shape(count(0), "an integer from 0"),
        "HIGH": Shape(count(1), "an integer from 1"),
    },
    below=(("LOW", "HIGH"),),
)
SHAPE = Section(
    {
        "FLAG": FLAG,
        "MODE": modes(Mode),
        "NESTED": NESTED,
        "SWITCHED": SWITCHED,
        "PLUGIN": Section(
            {"BACKEND": Shape(text, "a dotted path"), "OPTIONS": FOREIGN}
        ),
        "BOUNDED": BOUNDED,
    }
)


class TestShown:
    @pytest.mark.parametrize(
        ("value", "named"),
        [
            (None, "None"),
            (3, "3"),
            (1.5, "1.5"),
            (True, "True"),
            ("a", "'a'"),
            ([1], "a list"),
            ({}, "a dict"),
            (freeze([1]), "a list"),
            (freeze({"A": 1}), "a dict"),
            ((1,), "a tuple"),
        ],
    )
    def test_a_scalar_by_its_repr_else_by_its_type(self, value, named) -> None:
        assert shown(value) == named

    @pytest.mark.parametrize(
        ("value", "named"), [("pw", "a str"), (3, "3"), (None, "None"), ([1], "a list")]
    )
    def test_a_secret_string_by_its_type(self, value, named) -> None:
        assert shown(value, secret=True) == named


class TestAlternatives:
    @pytest.mark.parametrize(
        ("values", "named"),
        [
            (("a", "b"), "'a' or 'b'"),
            (("state", "always", False), "'state', 'always' or False"),
            (Mode, "'fast' or 'slow'"),
        ],
    )
    def test_the_last_value_follows_or(self, values, named) -> None:
        assert alternatives(values) == named


class TestPredicates:
    @pytest.mark.parametrize(
        ("usable", "value", "fits"),
        [
            (flag, False, True),
            (flag, 0, False),
            (text, "a", True),
            (text, "", False),
            (text, 1, False),
            (texts, ("a", "b"), True),
            (texts, ["a", ""], False),
            (texts, "ab", False),
            (count(0), 0, True),
            (count(1), 0, False),
            (count(0), True, False),
            (count(0), 1.0, False),
            (number(positive=True), 0.5, True),
            (number(positive=True), 0, False),
            (number(positive=False), 0, True),
            (number(positive=False), -1, False),
            (number(positive=False), float("inf"), False),
            (number(positive=False), False, False),
            (number(positive=False), "1", False),
            (member(Mode), "fast", True),
            (member(Mode), Mode.SLOW, True),
            (member(Mode), "quick", False),
            (member(Mode), 1, False),
        ],
    )
    def test_the_predicate(self, usable, value, fits) -> None:
        assert usable(value) is fits

    @pytest.mark.parametrize(
        ("value", "fits"),
        [("state", True), (False, True), (0, False), ("False", False), (True, False)],
    )
    def test_a_choice_matches_the_type_too(self, value, fits) -> None:
        shape = choice(("state", False))
        assert shape.usable(value) is fits
        assert shape.expected == "'state' or False"

    def test_modes_name_the_members(self) -> None:
        assert modes(Mode).expected == "'fast' or 'slow'"


class TestMisfits:
    def test_a_clean_scope(self) -> None:
        assert (
            misfits({"FLAG": True, "MODE": "slow", "NESTED": {"DEPTH": 2}}, SHAPE) == []
        )

    def test_unknown_keys_at_every_level_name_the_allowed_ones(self) -> None:
        found = misfits({"EXTRA": 1, "NESTED": {"WIDTH": 1}}, SHAPE)
        assert found == [
            Misfit((), unknown=("EXTRA",), allowed=tuple(sorted(SHAPE.keys))),
            Misfit(("NESTED",), unknown=("WIDTH",), allowed=("DEPTH",)),
        ]

    def test_a_value_outside_its_shape(self) -> None:
        assert misfits({"MODE": "quick", "NESTED": {"DEPTH": 0}}, SHAPE) == [
            Misfit(("MODE",), "'fast' or 'slow'", "'quick'"),
            Misfit(("NESTED", "DEPTH"), "an integer from 1", "0"),
        ]

    def test_a_section_takes_a_dict_alone_by_default(self) -> None:
        assert misfits({"NESTED": True}, SHAPE) == [
            Misfit(("NESTED",), "a dict", "True")
        ]

    def test_a_section_may_take_another_shape(self) -> None:
        assert misfits({"SWITCHED": False}, SHAPE) == []
        assert misfits({"SWITCHED": "off"}, SHAPE) == [
            Misfit(("SWITCHED",), "True or False", "'off'")
        ]

    def test_the_section_of_a_foreign_backend_passes_unread(self) -> None:
        scope = {"PLUGIN": {"BACKEND": "my.Backend", "OPTIONS": {"ANY": object()}}}
        assert misfits(scope, SHAPE) == []

    def test_the_section_of_the_shipped_backend_is_read(self) -> None:
        scope = {"PLUGIN": {"BACKEND": "shipped.Backend", "OPTIONS": {"SIZE": 1}}}
        assert misfits(scope, SHAPE) == [
            Misfit(("PLUGIN", "OPTIONS", "SIZE"), "True or False", "1")
        ]

    @pytest.mark.parametrize(
        ("bounded", "defaults", "found"),
        [
            ({"LOW": 5, "HIGH": 5}, {}, ["5"]),
            ({"LOW": 4, "HIGH": 5}, {}, []),
            ({"LOW": 5}, {"HIGH": 5}, ["5"]),
            ({"LOW": 5}, {}, []),
            ({"LOW": 5, "HIGH": 0}, {}, []),
        ],
    )
    def test_a_key_stays_below_its_ceiling(self, bounded, defaults, found) -> None:
        misfit = [
            m.found
            for m in misfits({"BOUNDED": bounded}, SHAPE, {"BOUNDED": defaults})
            if m.path == ("BOUNDED", "LOW")
        ]
        assert misfit == found

    def test_a_ceiling_names_its_value(self) -> None:
        [misfit] = misfits({"BOUNDED": {"LOW": 7, "HIGH": 3}}, SHAPE)
        assert misfit.expected == "an integer below HIGH, which is 3, or None"


class TestOwned:
    @pytest.mark.parametrize(
        ("parent", "known"),
        [({}, True), ({"BACKEND": "shipped.Backend"}, True), ({"BACKEND": "x"}, False)],
    )
    def test_the_shipped_backend_owns_its_section(self, parent, known) -> None:
        assert owned(FOREIGN, parent) is known

    def test_a_section_without_a_backend_is_always_known(self) -> None:
        assert owned(NESTED, {"BACKEND": "x"}) is True


class TestPick:
    @pytest.mark.parametrize(("scope", "value"), [({"FLAG": False}, False), ({}, True)])
    def test_the_value_else_the_default_of_an_omitted_key(self, scope, value) -> None:
        assert pick(scope, "FLAG", flag, {"FLAG": True}) is value

    def test_a_value_the_reader_refuses_raises(self) -> None:
        with pytest.raises(
            SettingShapeError, match=r"'FLAG' must be a value its reader"
        ):
            pick({"FLAG": 1}, "FLAG", flag, {"FLAG": True})


class TestRequire:
    def test_a_usable_value_is_returned(self) -> None:
        assert require("X", "on", text, "a string") == "on"

    @pytest.mark.parametrize(("value", "found"), [("", "''"), ([1], "a list")])
    def test_any_other_value_raises_naming_where_and_what(self, value, found) -> None:
        with pytest.raises(SettingShapeError) as raised:
            require("NEXT_FRAMEWORK['K']", value, text, "a string")
        assert raised.value.problems == (
            f"NEXT_FRAMEWORK['K'] must be a string, got {found}.",
        )

    def test_a_secret_value_is_never_quoted(self) -> None:
        with pytest.raises(SettingShapeError) as raised:
            require("K", "hunter2", flag, "a bool", secret=True)
        assert raised.value.problems == ("K must be a bool, got a str.",)


class TestSection:
    def test_added_keys_join_the_known_ones(self) -> None:
        base = Section({"A": Shape(flag, "a bool")}, default="B")
        merged = base | {"C": Shape(flag, "a bool", secret=True)}
        assert merged.default == "B"
        assert misfits({"A": 1, "C": "hunter2"}, merged) == [
            Misfit(("A",), "a bool", "1"),
            Misfit(("C",), "a bool", "a str"),
        ]
        assert set(base.keys) == {"A"}


def test_owned_sections_are_walked_below_a_backend() -> None:
    scope = {"BACKEND": "my.Backend", "OPTIONS": {"SIZE": 1}}
    assert misfits(scope, OWNED) == [Misfit(("OPTIONS", "SIZE"), "True or False", "1")]


class TestTypePredicates:
    @pytest.mark.parametrize(
        ("value", "integer"),
        [(True, False), (0, True), (1.5, False), ("1", False)],
        ids=["bool", "int", "float", "str"],
    )
    def test_a_bool_is_never_an_int(self, value: object, *, integer: bool) -> None:
        assert is_int(value) is integer

    @pytest.mark.parametrize(
        ("value", "inside"),
        [(0, False), (1, True), (3, True), (4, False), (True, False), (2.0, False)],
        ids=["below", "low", "high", "above", "bool", "float"],
    )
    def test_int_between_takes_only_ints_inside_both_bounds(
        self, value: object, *, inside: bool
    ) -> None:
        assert int_between(value, 1, 3) is inside

    @pytest.mark.parametrize(
        ("value", "inside"),
        [
            (0, False),
            (0.5, True),
            (2, True),
            (2.5, False),
            (float("inf"), False),
            (float("nan"), False),
            (True, False),
            ("1", False),
            (10**400, False),
            (-(10**400), False),
        ],
        ids=[
            "zero",
            "float",
            "ceiling",
            "above",
            "inf",
            "nan",
            "bool",
            "str",
            "huge-int",
            "huge-negative",
        ],
    )
    def test_positive_number_takes_finite_numbers_up_to_the_ceiling(
        self, value: object, *, inside: bool
    ) -> None:
        assert positive_number(value, 2) is inside

    @pytest.mark.parametrize(
        ("value", "inside"),
        [
            (0, True),
            (2.0, True),
            (-0.5, False),
            (2.5, False),
            (float("nan"), False),
            (10**400, False),
        ],
        ids=["zero", "ceiling", "negative", "above", "nan", "huge-int"],
    )
    def test_non_negative_number_takes_zero_too(
        self, value: object, *, inside: bool
    ) -> None:
        assert non_negative_number(value, 2) is inside

    @pytest.mark.parametrize("check", [positive_number, non_negative_number])
    def test_an_unbounded_ceiling_takes_a_big_int_but_not_one_past_float(
        self, check
    ) -> None:
        assert check(2**1023, float("inf")) is True
        assert check(10**400, float("inf")) is False
