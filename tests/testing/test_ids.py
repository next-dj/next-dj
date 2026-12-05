from types import ModuleType

import pytest

from next.checks import CheckCode
from next.testing import code_problems


def _codes(*ids: str, retired: object = None, **named: str) -> ModuleType:
    """Build a `shop.codes` module with a constant per id and `RETIRED` if given."""
    module = ModuleType("shop.codes")
    for index, check_id in enumerate(ids, start=1):
        setattr(module, f"{check_id[-4]}_CONDITION_{index}", CheckCode(check_id))
    for name, check_id in named.items():
        setattr(module, name, CheckCode(check_id))
    if retired is not None:
        module.RETIRED = retired
    return module


class TestSound:
    """A module whose ids carry the label and run from 001 is sound."""

    def test_an_empty_module(self) -> None:
        assert code_problems(ModuleType("shop.codes"), "shop") == []

    def test_each_level_runs_from_one(self) -> None:
        module = _codes("shop.E001", "shop.E002", "shop.W001")
        assert code_problems(module, "shop") == []

    def test_a_retired_number_fills_its_place(self) -> None:
        module = _codes("shop.E001", "shop.E003", retired=frozenset({"shop.E002"}))
        assert code_problems(module, "shop") == []

    def test_a_dotted_label(self) -> None:
        module = _codes("shop.cart.E001")
        assert code_problems(module, "shop.cart") == []

    def test_other_module_attributes_are_ignored(self) -> None:
        module = _codes("shop.E001")
        module.HINT = "shop.E009"
        assert code_problems(module, "shop") == []


class TestLabel:
    """Every id carries exactly the label the caller names."""

    @pytest.mark.parametrize(
        "check_id", ["shelf.E001", "shop.cart.E001", "shopping.E001"]
    )
    def test_an_id_outside_the_label(self, check_id: str) -> None:
        module = _codes(E_STRAY=check_id)
        assert code_problems(module, "shop") == [
            f"shop.codes.E_STRAY is {check_id}, outside the label 'shop'."
        ]


class TestName:
    """A constant name starts with the level letter of its id and an underscore."""

    @pytest.mark.parametrize("name", ["W_SWAPPED", "CURRENCY_UNKNOWN", "E"])
    def test_a_name_that_does_not_lead_with_the_level(self, name: str) -> None:
        module = _codes(**{name: "shop.E001"})
        assert code_problems(module, "shop") == [
            f"shop.codes.{name} is shop.E001, so its name starts E_."
        ]


class TestDuplicate:
    """No two constants share an id."""

    def test_two_constants_with_one_id(self) -> None:
        module = _codes(E_FIRST="shop.E001", E_SECOND="shop.E001")
        assert code_problems(module, "shop") == [
            "shop.codes declares shop.E001 as E_FIRST and E_SECOND."
        ]


class TestGaps:
    """The numbers of a level run from 001 without a gap."""

    def test_a_skipped_number(self) -> None:
        module = _codes("shop.W001", "shop.W004")
        assert code_problems(module, "shop") == [
            "shop.codes skips shop.W002, shop.W003."
        ]

    def test_a_level_that_does_not_start_at_one(self) -> None:
        module = _codes("shop.E002")
        assert code_problems(module, "shop") == ["shop.codes skips shop.E001."]

    def test_number_zero(self) -> None:
        module = _codes("shop.E000", "shop.E001")
        assert code_problems(module, "shop") == [
            "shop.codes uses shop.E000, below 001."
        ]

    def test_levels_are_counted_apart(self) -> None:
        module = _codes("shop.E001", "shop.W002")
        assert code_problems(module, "shop") == ["shop.codes skips shop.W001."]


class TestRetired:
    """A retired id is never declared again, and `RETIRED` is a frozenset of ids."""

    def test_a_retired_id_declared_again(self) -> None:
        module = _codes(E_BACK="shop.E001", retired=frozenset({"shop.E001"}))
        assert code_problems(module, "shop") == [
            "shop.codes.E_BACK is shop.E001, which is retired."
        ]

    def test_retired_must_be_a_frozenset(self) -> None:
        module = _codes("shop.E001", retired={"shop.E002"})
        assert code_problems(module, "shop") == [
            "shop.codes.RETIRED is a set, not a frozenset."
        ]

    def test_a_retired_entry_that_is_no_id_of_the_label(self) -> None:
        module = _codes("shop.E001", retired=frozenset({"shelf.E002", 2, "shop.X001"}))
        assert code_problems(module, "shop") == [
            "shop.codes.RETIRED holds 'shelf.E002', no id under the label 'shop'.",
            "shop.codes.RETIRED holds 'shop.X001', no id under the label 'shop'.",
            "shop.codes.RETIRED holds 2, no id under the label 'shop'.",
        ]

    def test_problems_come_together_in_a_stable_order(self) -> None:
        module = _codes(
            E_BACK="shop.E001",
            E_TWICE="shop.E003",
            E_AGAIN="shop.E003",
            W_STRAY="shelf.W001",
            retired=frozenset({"shop.E001"}),
        )
        assert code_problems(module, "shop") == [
            "shop.codes.E_BACK is shop.E001, which is retired.",
            "shop.codes.W_STRAY is shelf.W001, outside the label 'shop'.",
            "shop.codes declares shop.E003 as E_TWICE and E_AGAIN.",
            "shop.codes skips shop.E002.",
        ]
