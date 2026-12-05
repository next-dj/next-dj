import dataclasses
from types import ModuleType

import pytest
from django.core.checks import (
    CRITICAL,
    DEBUG,
    ERROR,
    INFO,
    WARNING,
    Critical,
    Debug,
    Error,
    Info,
    Warning as DjangoWarning,
)

from next.checks import CheckCode, declared_codes


class TestFormat:
    """`CheckCode` takes a dotted lowercase label, a level letter and three digits."""

    @pytest.mark.parametrize(
        "check_id", ["shop.E001", "shop.cart.W002", "my_app.sub.I999", "a.b.c.D000"]
    )
    def test_a_well_formed_id_is_kept(self, check_id: str) -> None:
        assert CheckCode(check_id).id == check_id

    @pytest.mark.parametrize(
        "check_id",
        [
            "",
            "E001",
            "shop.E01",
            "shop.E0001",
            "shop.X001",
            "shop.e001",
            "Shop.E001",
            "shop..E001",
            ".shop.E001",
            "shop.1cart.E001",
            "shop.E001 ",
            "shop-app.E001",
            "shop.E\u0661\u0662\u0663",
        ],
    )
    def test_a_malformed_id_is_refused(self, check_id: str) -> None:
        with pytest.raises(ValueError, match="is no check id"):
            CheckCode(check_id)

    @pytest.mark.parametrize("check_id", [None, b"shop.E001", 1])
    def test_an_id_that_is_no_string_is_refused(self, check_id: object) -> None:
        with pytest.raises(ValueError, match="is no check id"):
            CheckCode(check_id)  # type: ignore[arg-type]

    def test_the_code_is_frozen(self) -> None:
        code = CheckCode("shop.E001")
        with pytest.raises(dataclasses.FrozenInstanceError):
            code.id = "shop.cart.E001"

    def test_the_code_equals_its_id_and_another_code_of_it(self) -> None:
        code = CheckCode("shop.E001")
        assert code == "shop.E001"
        assert code == CheckCode("shop.E001")
        assert code != "shop.E002"
        assert code != CheckCode("shop.E002")
        assert code != 1

    def test_a_string_finds_the_code_in_a_list(self) -> None:
        # Django tests a message id against SILENCED_SYSTEM_CHECKS with `in`.
        assert "shop.E001" in ["shop.E002", CheckCode("shop.E001")]

    def test_the_code_hashes_as_its_id(self) -> None:
        code = CheckCode("shop.E001")
        assert "shop.E001" in {code, CheckCode("shop.E002")}
        assert code in {"shop.E001", "shop.E002"}
        assert {code: 1}["shop.E001"] == 1

    def test_str_returns_the_id(self) -> None:
        assert str(CheckCode("shop.cart.W002")) == "shop.cart.W002"


class TestLevel:
    """The level letter names the `django.core.checks` class a code builds."""

    @pytest.mark.parametrize(
        ("letter", "level", "number"),
        [
            ("C", Critical, CRITICAL),
            ("D", Debug, DEBUG),
            ("E", Error, ERROR),
            ("I", Info, INFO),
            ("W", DjangoWarning, WARNING),
        ],
    )
    def test_each_letter_builds_its_class(
        self, letter: str, level: type, number: int
    ) -> None:
        code = CheckCode(f"shop.cart.{letter}001")
        message = code.emit("broken")
        assert code.level is level
        assert type(message) is level
        assert message.level == number


class TestEmit:
    """`emit` builds the message under the code's id, its text and hint as given."""

    def test_emit_without_hint_and_obj_leaves_them_none(self) -> None:
        message = CheckCode("shop.E001").emit("broken")
        assert (message.msg, message.hint, message.obj, message.id) == (
            "broken",
            None,
            None,
            "shop.E001",
        )

    def test_emit_with_hint_and_obj_builds_the_message(self) -> None:
        target = object()
        message = CheckCode("shop.W001").emit("broken", hint="fix it", obj=target)
        assert message == DjangoWarning(
            "broken", hint="fix it", obj=target, id="shop.W001"
        )


class TestDeclaredCodes:
    """`declared_codes` maps each `CheckCode` constant of a module by name."""

    def test_constants_in_source_order_and_nothing_else(self) -> None:
        module = ModuleType("shop.codes")
        module.W_LATE = CheckCode("shop.W001")
        module.HINT = "shop.E002"
        module.E_EARLY = CheckCode("shop.E001")
        assert declared_codes(module) == {
            "W_LATE": CheckCode("shop.W001"),
            "E_EARLY": CheckCode("shop.E001"),
        }
        assert list(declared_codes(module)) == ["W_LATE", "E_EARLY"]

    def test_a_module_without_codes(self) -> None:
        assert declared_codes(ModuleType("shop.codes")) == {}
