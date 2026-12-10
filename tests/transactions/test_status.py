from types import SimpleNamespace

import pytest

from next.transactions.status import transaction_open


def _wrapper(driver: object) -> SimpleNamespace:
    return SimpleNamespace(connection=driver)


def _psycopg(status: int) -> SimpleNamespace:
    return SimpleNamespace(info=SimpleNamespace(transaction_status=status))


class TestTransactionOpen:
    """The driver's own status tells whether a transaction runs on it."""

    def test_no_driver_holds_no_transaction(self) -> None:
        assert transaction_open(_wrapper(None)) is False

    @pytest.mark.parametrize("held", [True, False])
    def test_sqlite_tells_it_by_in_transaction(self, *, held: bool) -> None:
        assert transaction_open(_wrapper(SimpleNamespace(in_transaction=held))) is held

    @pytest.mark.parametrize(
        ("status", "held"), [(0, False), (1, True), (2, True), (3, True)]
    )
    def test_psycopg_tells_it_by_its_status(self, status: int, *, held: bool) -> None:
        assert transaction_open(_wrapper(_psycopg(status))) is held

    @pytest.mark.parametrize("driver", [_psycopg(4), SimpleNamespace(), object()])
    def test_a_driver_that_cannot_tell_answers_none(self, driver: object) -> None:
        assert transaction_open(_wrapper(driver)) is None
