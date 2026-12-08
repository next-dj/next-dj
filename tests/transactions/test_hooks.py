from types import SimpleNamespace

import pytest
from django.db import connection, transaction

from next.transactions.hooks import hook_waits


def _hook() -> None:
    pass


class _UndoError(Exception):
    pass


def _register_then_undo() -> None:
    with transaction.atomic():
        transaction.on_commit(_hook)
        assert hook_waits(connection, _hook) is True
        raise _UndoError


@pytest.mark.django_db(transaction=True)
class TestDjangoCommitHooks:
    """Django keeps each commit hook as the `(sids, func, robust)` triple it reads."""

    def test_on_commit_appends_the_triple(self) -> None:
        with transaction.atomic():
            transaction.on_commit(_hook, robust=True)
            entries = connection.run_on_commit
            assert isinstance(entries, list)
            sids, func, robust = entries[-1]
            assert isinstance(sids, set)
            assert func is _hook
            assert robust is True

    def test_a_waiting_hook_is_found(self) -> None:
        with transaction.atomic():
            assert hook_waits(connection, _hook) is False
            transaction.on_commit(_hook)
            assert hook_waits(connection, _hook) is True
        assert hook_waits(connection, _hook) is False

    def test_a_savepoint_rollback_drops_the_hooks_it_covers(self) -> None:
        with transaction.atomic():
            with pytest.raises(_UndoError):
                _register_then_undo()
            assert hook_waits(connection, _hook) is False


class TestUnknownShape:
    """A list of another shape reads as unknown, never as a missing hook."""

    def test_no_list_is_unknown(self) -> None:
        assert hook_waits(SimpleNamespace(run_on_commit=None), _hook) is None

    def test_an_entry_of_another_width_is_unknown(self) -> None:
        held = SimpleNamespace(run_on_commit=[(set(), _hook)])
        assert hook_waits(held, _hook) is None
