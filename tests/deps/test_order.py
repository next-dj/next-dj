import inspect
from collections.abc import Callable

import pytest

from next.deps.order import FileOrder, file_order
from next.deps.reads import Analysis
from next.deps.resolver import current_resolver
from next.testing import override_provider


pytestmark = pytest.mark.usefixtures("framework_providers")

type Declared = tuple[tuple[str | None, str], ...]
"""The callables of one file as their key and the names of their parameters."""


class _Unknown:
    """A provider silent on its reads, which claims the parameter `custom` for good."""

    def static_can_handle(self, param: inspect.Parameter) -> bool:
        return param.name == "custom"

    def can_handle(self, param: inspect.Parameter, context: object) -> bool:
        return param.name == "custom"

    def resolve(self, param: inspect.Parameter, context: object) -> object:
        return "custom"


def _taking(names: str) -> Callable[..., object]:
    def func(**given: object) -> object:
        return given

    func.__signature__ = inspect.Signature(
        [
            inspect.Parameter(name, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for name in names.split()
        ]
    )
    return func


def _ordered(declared: Declared) -> FileOrder:
    return file_order(
        [(key, _taking(names)) for key, names in declared], Analysis(current_resolver())
    )


def _keys(declared: Declared) -> list[str | None]:
    return [declared[index][0] for index in _ordered(declared).indices]


class TestFileOrder:
    """The keyless callable leads, then the file order, each after what it reads."""

    @pytest.mark.parametrize(
        ("declared", "order"),
        [
            pytest.param((), [], id="empty"),
            pytest.param(
                (("b", ""), (None, ""), ("a", "")), [None, "b", "a"], id="independent"
            ),
            pytest.param(
                (("a", "b c"), ("b", "c"), ("c", "")),
                ["c", "b", "a"],
                id="shared-read-placed-once",
            ),
            pytest.param(
                (("a", "c b"), ("b", ""), ("c", "")),
                ["b", "c", "a"],
                id="reads-in-file-order",
            ),
            pytest.param(
                (("a", "a elsewhere"), (None, "a")),
                ["a", None],
                id="own-and-outside-keys",
            ),
        ],
    )
    def test_the_order(self, declared: Declared, order: list[str | None]) -> None:
        assert _keys(declared) == order
        assert _ordered(declared).cycle == ()

    @pytest.mark.parametrize(
        ("declared", "order"),
        [
            pytest.param(
                (("loose", "custom"), (None, "custom"), ("free", "")),
                [None, "loose", "free"],
                id="where-declared",
            ),
            pytest.param(
                (("a", "custom b"), ("b", "custom")),
                ["b", "a"],
                id="after-a-named-read",
            ),
        ],
    )
    def test_a_callable_of_unknown_reads(
        self, declared: Declared, order: list[str | None]
    ) -> None:
        with override_provider(_Unknown()):
            assert _keys(declared) == order
            assert _ordered(declared).cycle == ()

    @pytest.mark.parametrize(
        ("declared", "readers"),
        [
            pytest.param((), [], id="empty"),
            pytest.param((("a", "a"), ("b", "")), [set(), set()], id="no-reader"),
            pytest.param(
                (("c", "b"), ("b", "a"), ("a", "")),
                [set(), {0}, {0, 1}],
                id="through-another",
            ),
            pytest.param(
                (("a", ""), (None, "a"), ("b", "")),
                [{1}, set(), set()],
                id="the-keyless-one",
            ),
            pytest.param(
                (("a", ""), ("loose", "custom"), ("b", "")),
                [{1}, set(), set()],
                id="unknown-reads-take-all-before",
            ),
        ],
    )
    def test_the_readers_of_each_callable(
        self, declared: Declared, readers: list[set[int]]
    ) -> None:
        with override_provider(_Unknown()):
            assert list(_ordered(declared).readers()) == readers

    @pytest.mark.parametrize(
        ("declared", "cycle"),
        [
            pytest.param((("a", "b"), ("b", "a")), ("a", "b", "a"), id="pair"),
            pytest.param(
                ((None, "a"), ("a", "b"), ("b", "c"), ("c", "b")),
                ("b", "c", "b"),
                id="reached-from-outside",
            ),
            pytest.param(
                (("a", "b"), ("b", "a"), ("c", "d"), ("d", "c")),
                ("a", "b", "a"),
                id="first-of-two",
            ),
        ],
    )
    def test_a_circle_is_carried_with_every_callable(
        self, declared: Declared, cycle: tuple[str, ...]
    ) -> None:
        found = _ordered(declared)

        assert found.cycle == cycle
        assert sorted(found.indices) == list(range(len(declared)))
