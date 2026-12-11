from collections.abc import Iterator

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.db import connection, transaction

from next.bridge.atomic import (
    InheritingAtomic,
    atomic_contract,
    from_testcase,
    require_atomic_contract,
)
from next.bridge.checks import check_atomic_surface


_BUILD = transaction.Atomic.__init__


def _renamed(block: transaction.Atomic, *args, **kwargs) -> None:
    _BUILD(block, *args, **kwargs)
    block._testcase = vars(block).pop("_from_testcase")


def _unset(block: transaction.Atomic, *args, **kwargs) -> None:
    _BUILD(block, *args, **kwargs)
    block._from_testcase = None


@pytest.fixture()
def fresh_contract() -> Iterator[None]:
    atomic_contract.cache_clear()
    yield
    atomic_contract.cache_clear()


class TestInstalledDjango:
    """The installed Django marks a test case's block where the bridge reads it."""

    def test_a_new_block_is_no_test_case_block(self) -> None:
        block = transaction.Atomic("default", savepoint=True, durable=False)
        assert from_testcase(block) is False

    def test_the_contract_holds_and_the_check_is_silent(self, fresh_contract) -> None:
        assert atomic_contract() is None
        require_atomic_contract()
        assert check_atomic_surface() == []


@pytest.mark.django_db()
class TestInheritingAtomic:
    """A block opened inside a test case's takes its mark, any other block does not."""

    def test_a_block_inside_the_test_case_block_takes_its_mark(self) -> None:
        [below] = connection.atomic_blocks[-1:]
        assert from_testcase(below) is True
        assert from_testcase(InheritingAtomic(connection)) is True

    def test_a_block_inside_a_plain_block_stays_plain(self) -> None:
        with transaction.atomic():
            assert from_testcase(InheritingAtomic(connection)) is False


class TestOutsideTransactions:
    """With no block open on the connection a new one carries no mark."""

    def test_a_block_with_nothing_below_stays_plain(self) -> None:
        assert connection.atomic_blocks == []
        assert from_testcase(InheritingAtomic(connection)) is False


class TestMovedMark:
    """A Django that moves the mark fails the check and the first protected block."""

    @pytest.mark.parametrize("build", [_renamed, _unset], ids=["renamed", "unset"])
    def test_the_check_and_the_block_refuse_with_one_text(
        self, build, monkeypatch: pytest.MonkeyPatch, fresh_contract
    ) -> None:
        monkeypatch.setattr(transaction.Atomic, "__init__", build)
        problem = atomic_contract()
        assert problem is not None
        assert problem.startswith("django.db.transaction.Atomic no longer")
        [error] = check_atomic_surface()
        assert (error.id, error.msg) == ("next.bridge.E006", problem)
        assert error.hint == "Install a supported Django release."
        with pytest.raises(ImproperlyConfigured) as raised:
            InheritingAtomic(connection)
        assert str(raised.value) == problem
