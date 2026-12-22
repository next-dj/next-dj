import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from typing import Any

import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.contrib.auth.models import Group
from django.db import (
    DatabaseError,
    IntegrityError,
    connection,
    connections,
    transaction,
)
from django.db.backends.signals import connection_created
from django.db.transaction import TransactionManagementError
from django.utils.connection import ConnectionDoesNotExist

from next.boundaries.protection import aguarded, guarded, protect
from next.transactions import AtomicScope, on_commit, request_atomic
from next.transactions.policy import probe_atomic_aliases
from next.transactions.savepoints import WRITES, LazySavepoint, keep_savepoints
from tests.support.statements import fresh_default, query_missing_table, statement_log


LAZY = AtomicScope(("default",), atomic=WRITES)


class _Abort(BaseException):
    pass


def _names() -> list[str]:
    return sorted(Group.objects.values_list("name", flat=True))


def _refuse(*args: object) -> None:
    msg = "refused"
    raise DatabaseError(msg)


@pytest.fixture()
def manual() -> Iterator[None]:
    """Run the test with autocommit off, as a manual transaction, and restore it."""
    transaction.set_autocommit(False)
    yield
    transaction.set_autocommit(True)


def _create_then_fail(name: str) -> None:
    with request_atomic(AtomicScope(("default",), atomic=True)):
        Group.objects.create(name=name)
        msg = "view failed"
        raise ValueError(msg)


def _create_and_raise(name: str) -> None:
    with LazySavepoint(("default",)):
        Group.objects.create(name=name)
        msg = "subtree failed"
        raise ValueError(msg)


def _write_then_durable() -> None:
    with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()):
        Group.objects.create(name="first")
        with transaction.atomic(durable=True):
            Group.objects.create(name="durable")


def _durable(name: str) -> None:
    with transaction.atomic(durable=True):
        Group.objects.create(name=name)


def _create_then_refuse(monkeypatch: pytest.MonkeyPatch, method: str) -> None:
    with LazySavepoint(("default",)):
        Group.objects.create(name="doomed")
        monkeypatch.setattr(type(connections["default"]), method, _refuse)


def _create_with_savepoints_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with transaction.atomic():
        monkeypatch.setattr(connections["default"], "savepoint", _refuse)
        with LazySavepoint(probe_atomic_aliases()):
            Group.objects.create(name="never")


def _write_then_catch() -> None:
    with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()):
        Group.objects.create(name="first")
        with pytest.raises(IntegrityError):
            Group.objects.create(name="taken")
        Group.objects.count()


def _bulk_create_with_and_without_pk() -> None:
    Group.objects.bulk_create([Group(name="bulk"), Group(pk=10**6, name="keyed")])


def _abort_after_a_write() -> None:
    with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()):
        Group.objects.create(name="aborted")
        raise _Abort


@pytest.mark.django_db(transaction=True)
class TestLazySavepointInsideATransaction:
    """Inside a transaction the outermost subtree takes its savepoint as `atomic` does."""

    def test_a_query_free_subtree_takes_its_savepoint_on_entry(self) -> None:
        with (
            transaction.atomic(),
            statement_log() as log,
            LazySavepoint(probe_atomic_aliases()),
        ):
            pass
        assert log == ["SAVEPOINT sp", "RELEASE SAVEPOINT sp"]
        assert connection.execute_wrappers == []

    def test_one_query_is_wrapped_in_one_savepoint(self) -> None:
        with (
            transaction.atomic(),
            statement_log() as log,
            LazySavepoint(probe_atomic_aliases()),
        ):
            list(Group.objects.all())
        assert log == ["SAVEPOINT sp", "SELECT", "RELEASE SAVEPOINT sp"]

    def test_a_failure_rolls_back_only_the_subtree(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="before")
            with statement_log() as log, LazySavepoint(probe_atomic_aliases()) as point:
                Group.objects.create(name="failed")
                point.rollback()
            Group.objects.create(name="after")
        assert log == [
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
        ]
        assert _names() == ["after", "before"]
        assert connection.execute_wrappers == []

    def test_an_on_commit_hook_of_a_rolled_back_subtree_is_dropped(self) -> None:
        committed: list[str] = []
        with transaction.atomic():
            with LazySavepoint(probe_atomic_aliases()) as point:
                Group.objects.create(name="failed")
                transaction.on_commit(lambda: committed.append("hook"))
                point.rollback()
            transaction.on_commit(lambda: committed.append("outer"))
        assert committed == ["outer"]
        assert _names() == []

    def test_a_database_error_leaves_the_outer_block_usable(self) -> None:
        Group.objects.create(name="taken")
        with transaction.atomic():
            with LazySavepoint(probe_atomic_aliases()) as point:
                with pytest.raises(IntegrityError):
                    Group.objects.create(name="taken")
                assert transaction.get_rollback()
                point.rollback()
            assert not transaction.get_rollback()
            Group.objects.create(name="after")
        assert _names() == ["after", "taken"]

    def test_an_exception_through_the_block_rolls_back(self) -> None:
        with transaction.atomic():
            with pytest.raises(ValueError, match="subtree failed"):
                _create_and_raise("failed")
            Group.objects.create(name="after")
        assert _names() == ["after"]

    def test_a_clean_exit_with_a_pending_rollback_undoes_the_subtree(self) -> None:
        with transaction.atomic():
            with LazySavepoint(("default",)):
                Group.objects.create(name="doomed")
                transaction.set_rollback(True)
            Group.objects.create(name="after")
        assert _names() == ["after"]

    def test_a_broken_transaction_takes_no_savepoint(self) -> None:
        with transaction.atomic():
            transaction.set_rollback(True)
            with statement_log() as log, LazySavepoint(("default",)) as point:
                with pytest.raises(TransactionManagementError):
                    list(Group.objects.all())
                point.rollback()
            assert log == ["SELECT"]
            assert transaction.get_rollback()

    def test_a_failed_savepoint_rollback_dooms_the_outer_block(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with transaction.atomic():
            with LazySavepoint(("default",)) as point:
                Group.objects.create(name="doomed")
                wrapper_class = type(connections["default"])
                monkeypatch.setattr(wrapper_class, "savepoint_rollback", _refuse)
                point.rollback()
            assert transaction.get_rollback()
            assert connection.execute_wrappers == []
        assert _names() == []

    def test_a_failed_savepoint_release_raises_and_dooms_the_outer_block(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with transaction.atomic():
            with pytest.raises(DatabaseError, match="refused"):
                _create_then_refuse(monkeypatch, "savepoint_commit")
            assert transaction.get_rollback()
        assert _names() == []

    def test_a_failed_savepoint_leaves_the_outer_block_to_roll_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with pytest.raises(DatabaseError, match="refused"):
            _create_with_savepoints_refused(monkeypatch)
        monkeypatch.undo()
        with transaction.atomic(durable=True):
            Group.objects.create(name="durable")
        assert _names() == ["durable"]
        assert connection.execute_wrappers == []

    def test_nested_subtrees_roll_back_their_own_work(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    Group.objects.create(name="inner")
                    inner.rollback()
                with LazySavepoint(aliases):
                    Group.objects.create(name="sibling")
                assert _names() == ["outer", "sibling"]
                outer.rollback()
            Group.objects.create(name="after")
        assert _names() == ["after"]

    def test_an_inner_first_query_takes_the_outer_savepoint_first(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with statement_log() as log, LazySavepoint(aliases):
                with LazySavepoint(aliases) as inner:
                    Group.objects.create(name="inner")
                    inner.rollback()
                Group.objects.create(name="outer")
        assert log == [
            "SAVEPOINT sp",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "INSERT INTO auth_group",
            "RELEASE SAVEPOINT sp",
        ]
        assert _names() == ["outer"]

    def test_a_user_block_takes_its_savepoint_after_the_subtree(self) -> None:
        with (
            transaction.atomic(),
            statement_log() as log,
            LazySavepoint(probe_atomic_aliases()) as point,
        ):
            with transaction.atomic():
                Group.objects.create(name="user")
            point.rollback()
        assert log == [
            "SAVEPOINT sp",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "RELEASE SAVEPOINT sp",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
        ]
        assert _names() == []

    def test_a_block_without_a_savepoint_after_the_first_write_is_undone(self) -> None:
        with transaction.atomic():
            with LazySavepoint(probe_atomic_aliases()) as point:
                Group.objects.create(name="first")
                with transaction.atomic(savepoint=False):
                    Group.objects.create(name="inside")
                assert point.rollback()
            Group.objects.create(name="kept")
        assert _names() == ["kept"]

    def test_a_block_without_a_savepoint_first_is_still_undone(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="kept")
            with LazySavepoint(probe_atomic_aliases()) as point:
                with transaction.atomic(savepoint=False):
                    Group.objects.create(name="inside")
                Group.objects.create(name="after")
                assert point.rollback()
            assert not transaction.get_rollback()
        assert _names() == ["kept"]

    def test_a_first_bulk_create_is_undone_with_the_subtree(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="kept")
            with LazySavepoint(probe_atomic_aliases()) as point:
                _bulk_create_with_and_without_pk()
                assert point.rollback()
            assert not transaction.get_rollback()
        assert _names() == ["kept"]

    def test_an_inner_write_inside_such_a_block_leaves_the_undo_outward(self) -> None:
        with transaction.atomic():
            Group.objects.create(name="kept")
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                with LazySavepoint(aliases) as inner:
                    _bulk_create_with_and_without_pk()
                    Group.objects.create(name="after")
                    assert not inner.rollback()
                assert outer.rollback()
            assert not transaction.get_rollback()
        assert _names() == ["kept"]

    def test_an_inner_subtree_opened_inside_such_a_block_holds_its_own(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases):
                Group.objects.create(name="outer")
                with transaction.atomic(savepoint=False):
                    with LazySavepoint(aliases) as inner:
                        Group.objects.create(name="inner")
                        assert inner.rollback()
                    Group.objects.create(name="inside")
        assert _names() == ["inside", "outer"]

    def test_a_block_without_a_savepoint_first_keeps_a_clean_subtree(self) -> None:
        with transaction.atomic():
            with LazySavepoint(probe_atomic_aliases()):
                with transaction.atomic(savepoint=False):
                    Group.objects.create(name="inside")
                Group.objects.create(name="after")
            assert not transaction.get_rollback()
        assert _names() == ["after", "inside"]

    def test_a_durable_block_still_cannot_nest(self) -> None:
        with (
            transaction.atomic(),
            LazySavepoint(probe_atomic_aliases()),
            pytest.raises(RuntimeError, match="durable atomic block cannot be"),
        ):
            _durable("durable")
        assert _names() == []

    def test_the_handle_belongs_to_its_thread(self) -> None:
        refused: list[BaseException] = []
        with transaction.atomic(), LazySavepoint(("default",)) as point:
            Group.objects.create(name="kept")

            def close() -> None:
                try:
                    point.rollback()
                except RuntimeError as exc:
                    refused.append(exc)

            worker = threading.Thread(target=close)
            worker.start()
            worker.join()
        assert [str(exc) for exc in refused] == [
            "A lazy savepoint must be closed on the thread that opened it."
        ]
        assert _names() == ["kept"]


WRITES_OF = {
    "create": lambda name: Group.objects.create(name=name),
    "get_or_create": lambda name: Group.objects.get_or_create(name=name),
}


@pytest.fixture(params=["transaction", "view"])
def aliases(request: pytest.FixtureRequest) -> Iterator[tuple[str, ...]]:
    if request.param == "transaction":
        with transaction.atomic():
            yield probe_atomic_aliases()
    else:
        with request_atomic(LAZY):
            yield probe_atomic_aliases()


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("write", WRITES_OF.values(), ids=WRITES_OF.keys())
class TestNestedSubtreeRollback:
    """An inner subtree undoes its own work and an outer one undoes the finished inner."""

    def test_an_inner_rollback_keeps_the_outer_work(
        self, aliases: tuple[str, ...], write: Callable[[str], object]
    ) -> None:
        with LazySavepoint(aliases):
            Group.objects.create(name="outer")
            with LazySavepoint(aliases) as inner:
                write("inner")
                assert inner.rollback()
            Group.objects.create(name="after")
        assert _names() == ["after", "outer"]

    def test_an_outer_rollback_undoes_the_finished_inner_work(
        self, aliases: tuple[str, ...], write: Callable[[str], object]
    ) -> None:
        with LazySavepoint(aliases) as outer:
            Group.objects.create(name="outer")
            with LazySavepoint(aliases):
                write("inner")
            assert outer.rollback()
        assert _names() == []


@pytest.mark.django_db(transaction=True)
class TestSubtreeAroundAnEarlierOne:
    """A subtree opened after a level may render around it and close after it."""

    @pytest.mark.parametrize(
        "content",
        [
            pytest.param(lambda: None, id="no-write"),
            pytest.param(lambda: Group.objects.create(name="content"), id="write"),
            pytest.param(_bulk_create_with_and_without_pk, id="bulk-write"),
        ],
    )
    def test_a_failed_level_takes_back_its_writes_and_the_later_ones(
        self, content: Callable[[], object]
    ) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as level:
                Group.objects.create(name="level")
                with LazySavepoint(aliases) as wrapper:
                    content()
                    assert level.rollback()
                    assert _names() == []
                    Group.objects.create(name="wrapper")
                    assert wrapper.rollback()
            assert connection.savepoint_ids == []
            Group.objects.create(name="after")
        assert _names() == ["after"]

    def test_a_kept_level_goes_with_the_subtree_around_it(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            level = LazySavepoint(aliases)
            with level, LazySavepoint(aliases) as wrapper:
                Group.objects.create(name="content")
                level.__exit__(None, None, None)
                assert wrapper.rollback()
            assert connection.savepoint_ids == []
        assert _names() == []

    def test_the_subtree_left_open_holds_a_failed_read(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            level = LazySavepoint(aliases)
            with level, LazySavepoint(aliases) as wrapper:
                level.__exit__(None, None, None)
                with pytest.raises(DatabaseError):
                    query_missing_table()
                assert wrapper.rollback()
            assert connection.savepoint_ids == []


@pytest.mark.django_db(transaction=True)
class TestNestedReadsShareTheOuterSavepoint:
    """Inside a transaction an inner subtree takes a savepoint before its first write."""

    def test_inner_reads_issue_one_savepoint_pair(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with statement_log() as log, LazySavepoint(aliases):
                list(Group.objects.all())
                for _ in range(3):
                    with LazySavepoint(aliases):
                        list(Group.objects.all())
        assert log == ["SAVEPOINT sp", *["SELECT"] * 4, "RELEASE SAVEPOINT sp"]

    def test_an_inner_first_read_takes_only_the_outer_savepoint(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with (
                statement_log() as log,
                LazySavepoint(aliases),
                LazySavepoint(aliases) as inner,
            ):
                list(Group.objects.all())
                Group.objects.create(name="inner")
                assert inner.rollback()
        assert log == [
            "SAVEPOINT sp",
            "SELECT",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
        ]
        assert _names() == []

    def test_a_failed_inner_read_leaves_the_undo_to_the_outer_savepoint(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    with pytest.raises(DatabaseError):
                        query_missing_table()
                    assert not inner.rollback()
                assert outer.rollback()
            Group.objects.create(name="after")
        assert _names() == ["after"]

    def test_an_inner_doom_without_a_savepoint_is_left_to_the_outer_one(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                list(Group.objects.all())
                inner = LazySavepoint(aliases)
                with inner:
                    transaction.set_rollback(True)
                assert not inner.rollback()
                assert outer.rollback()
            assert not transaction.get_rollback()

    def test_an_inner_atomic_block_makes_the_failed_read_contained_there(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases):
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    with pytest.raises(DatabaseError), transaction.atomic():
                        query_missing_table()
                    assert inner.rollback()
                assert not transaction.get_rollback()
                assert _names() == ["outer"]
            assert not transaction.get_rollback()
        assert _names() == ["outer"]

    def test_an_inner_write_makes_the_failed_read_contained_there(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    Group.objects.create(name="inner")
                    with pytest.raises(DatabaseError):
                        query_missing_table()
                    assert inner.rollback()
                assert _names() == ["outer"]
                assert outer.rollback() is True
        assert _names() == []

    def test_a_failed_read_before_the_view_opens_breaks_nothing(self) -> None:
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()) as point:
            with pytest.raises(DatabaseError):
                query_missing_table()
            assert point.rollback()

    def test_an_inner_failed_read_after_a_view_write_goes_outward(self) -> None:
        with request_atomic(LAZY):
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases) as outer:
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    with pytest.raises(DatabaseError):
                        query_missing_table()
                    assert not inner.rollback()
                assert outer.rollback()
        assert _names() == []
        assert connection.get_autocommit()

    def test_an_outermost_failed_read_rolls_back_to_its_own_savepoint(self) -> None:
        with transaction.atomic():
            with LazySavepoint(probe_atomic_aliases()) as point:
                with pytest.raises(DatabaseError):
                    query_missing_table()
                assert point.rollback()
            Group.objects.create(name="after")
        assert _names() == ["after"]


@pytest.mark.django_db(transaction=True)
class TestUserBlocksInsideNestedSubtrees:
    """An inner subtree takes its savepoint before a user block's, never inside it."""

    def test_a_first_get_or_create_keeps_both_savepoints_valid(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with statement_log() as log, LazySavepoint(aliases):
                list(Group.objects.all())
                with LazySavepoint(aliases):
                    Group.objects.get_or_create(name="inner")
        assert log == [
            "SAVEPOINT sp",
            "SELECT",
            "SELECT",
            "SAVEPOINT sp",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "RELEASE SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
        ]
        assert _names() == ["inner"]

    def test_a_caught_user_rollback_leaves_the_subtree_savepoint(self) -> None:
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases):
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    with pytest.raises(ValueError, match="view failed"):
                        _create_then_fail("caught")
                    Group.objects.create(name="inner")
                    assert inner.rollback()
                Group.objects.create(name="sibling")
        assert _names() == ["outer", "sibling"]

    def test_a_caught_integrity_error_leaves_the_subtree_savepoint(self) -> None:
        Group.objects.create(name="taken")
        with transaction.atomic():
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases):
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    with pytest.raises(IntegrityError), transaction.atomic():
                        Group.objects.create(name="taken")
                    Group.objects.create(name="inner")
                    assert inner.rollback()
        assert _names() == ["outer", "taken"]

    def test_a_user_block_in_a_view_nests_after_the_inner_savepoint(self) -> None:
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()) as outer:
            Group.objects.create(name="outer")
            with LazySavepoint(probe_atomic_aliases()) as inner:
                Group.objects.get_or_create(name="inner")
                assert inner.rollback()
            Group.objects.create(name="sibling")
            assert _names() == ["outer", "sibling"]
            assert outer.rollback()
        assert _names() == []


@pytest.mark.django_db(transaction=True)
class TestLazySavepointOutsideATransaction:
    """In autocommit a subtree opens no transaction, so its writes stay as they ran."""

    def test_a_subtree_issues_nothing_of_its_own(self) -> None:
        with statement_log() as log, LazySavepoint(("default",)) as point:
            list(Group.objects.all())
            Group.objects.create(name="one")
            Group.objects.create(name="two")
            assert not connection.in_atomic_block
            assert connection.execute_wrappers == []
            assert point.rollback()
        assert log == ["SELECT", "INSERT INTO auth_group", "INSERT INTO auth_group"]
        assert _names() == ["one", "two"]

    def test_the_probe_names_no_alias(self) -> None:
        list(Group.objects.all())
        assert probe_atomic_aliases() == ()

    def test_a_manual_transaction_is_left_to_its_owner(self, manual: None) -> None:
        with LazySavepoint(probe_atomic_aliases()) as point:
            with transaction.atomic():
                Group.objects.create(name="manual")
            point.rollback()
        transaction.commit()
        assert _names() == ["manual"]


@pytest.mark.django_db(transaction=True)
class TestLazySavepointInAWaitingView:
    """A subtree in a `"writes"` view nests in the transaction its first write opens."""

    def test_a_query_free_subtree_issues_nothing(self) -> None:
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()),
        ):
            pass
        assert log == []

    def test_reads_open_nothing(self) -> None:
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()),
        ):
            list(Group.objects.all())
        assert log == ["SELECT"]

    def test_a_failure_between_two_writes_leaves_nothing(self) -> None:
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()) as point,
        ):
            list(Group.objects.all())
            Group.objects.create(name="one")
            Group.objects.create(name="two")
            point.rollback()
        assert log == [
            "SELECT",
            "BEGIN",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "COMMIT",
        ]
        assert _names() == []
        assert connection.get_autocommit()

    def test_a_base_exception_rolls_back_and_unwinds(self) -> None:
        with pytest.raises(_Abort):
            _abort_after_a_write()
        assert _names() == []
        assert connection.execute_wrappers == []
        assert connection.get_autocommit()

    def test_a_statement_that_refuses_a_transaction_opens_none(self) -> None:
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()),
            connection.cursor() as cursor,
        ):
            cursor.execute("VACUUM")
        assert log == ["VACUUM"]

    def test_a_caught_error_on_the_first_write_leaves_autocommit_usable(self) -> None:
        Group.objects.create(name="taken")
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()) as point,
        ):
            with pytest.raises(IntegrityError):
                Group.objects.create(name="taken")
            assert connection.get_autocommit()
            assert Group.objects.count() == 1
            Group.objects.create(name="after")
            point.rollback()
        assert log == [
            "BEGIN",
            "SAVEPOINT sp",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "ROLLBACK",
            "INSERT INTO auth_group",
            "SELECT",
            "BEGIN",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "COMMIT",
        ]
        assert _names() == ["taken"]

    def test_a_caught_error_after_a_write_dooms_the_transaction(self) -> None:
        Group.objects.create(name="taken")
        with pytest.raises(TransactionManagementError):
            _write_then_catch()
        assert _names() == ["taken"]
        assert connection.get_autocommit()

    def test_a_user_block_opened_first_commits_on_its_own(self) -> None:
        with (
            statement_log() as log,
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()) as point,
        ):
            with transaction.atomic():
                Group.objects.create(name="user")
            Group.objects.create(name="subtree")
            point.rollback()
        assert log == [
            "BEGIN",
            "INSERT INTO auth_group",
            "COMMIT",
            "BEGIN",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "COMMIT",
        ]
        assert _names() == ["user"]

    def test_a_user_block_inside_the_transaction_rolls_back_with_it(self) -> None:
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()) as point:
            Group.objects.create(name="first")
            with transaction.atomic():
                Group.objects.create(name="user")
            point.rollback()
        assert _names() == []

    def test_a_block_django_opens_first_keeps_its_commit(self) -> None:
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()) as point:
            Group.objects.get_or_create(name="created")
            point.rollback()
        assert _names() == ["created"]

    def test_a_failed_user_block_keeps_autocommit_usable(self) -> None:
        Group.objects.create(name="taken")
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()):
            with pytest.raises(IntegrityError), transaction.atomic():
                Group.objects.create(name="taken")
            Group.objects.create(name="after")
        assert _names() == ["after", "taken"]

    def test_a_durable_block_first_keeps_its_commit(self) -> None:
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()) as point:
            with transaction.atomic(durable=True):
                Group.objects.create(name="durable")
            Group.objects.create(name="failed")
            point.rollback()
        assert _names() == ["durable"]

    def test_a_durable_block_after_a_write_cannot_nest(self) -> None:
        with pytest.raises(RuntimeError, match="durable atomic block cannot be nested"):
            _write_then_durable()
        assert _names() == []

    def test_nested_subtrees_share_the_transaction(self) -> None:
        with statement_log() as log, request_atomic(LAZY):
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases):
                Group.objects.create(name="outer")
                with LazySavepoint(aliases) as inner:
                    Group.objects.create(name="inner")
                    inner.rollback()
                Group.objects.create(name="after")
        assert log == [
            "BEGIN",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "INSERT INTO auth_group",
            "RELEASE SAVEPOINT sp",
            "COMMIT",
        ]
        assert _names() == ["after", "outer"]

    def test_subtrees_pushed_before_the_first_write_each_take_a_savepoint(self) -> None:
        with statement_log() as log, request_atomic(LAZY):
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases), LazySavepoint(aliases) as inner:
                Group.objects.create(name="inner")
                inner.rollback()
        assert log == [
            "BEGIN",
            "SAVEPOINT sp",
            "SAVEPOINT sp",
            "INSERT INTO auth_group",
            "ROLLBACK TO SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "RELEASE SAVEPOINT sp",
            "COMMIT",
        ]
        assert _names() == []

    def test_a_failed_savepoint_while_opening_rolls_the_transaction_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with request_atomic(LAZY):
            aliases = probe_atomic_aliases()
            with LazySavepoint(aliases), LazySavepoint(aliases):
                monkeypatch.setattr(connections["default"], "savepoint", _refuse)
                with pytest.raises(DatabaseError, match="refused"):
                    Group.objects.create(name="never")
                monkeypatch.undo()
                assert connection.get_autocommit()
                Group.objects.create(name="after")
        with transaction.atomic(durable=True):
            Group.objects.create(name="durable")
        assert _names() == ["after", "durable"]

    def test_a_subtree_after_the_first_write_holds_a_failed_read(self) -> None:
        with request_atomic(LAZY):
            Group.objects.create(name="view")
            with LazySavepoint(probe_atomic_aliases()) as point:
                with pytest.raises(DatabaseError):
                    query_missing_table()
                assert point.rollback()
            Group.objects.create(name="after")
        assert _names() == ["after", "view"]

    def test_an_inner_subtree_inside_a_user_block(self) -> None:
        with (
            request_atomic(LAZY),
            LazySavepoint(probe_atomic_aliases()),
            transaction.atomic(),
        ):
            with LazySavepoint(probe_atomic_aliases()) as inner:
                Group.objects.create(name="inner")
                inner.rollback()
            Group.objects.create(name="user")
        assert _names() == ["user"]


@pytest.mark.django_db(transaction=True)
class TestLazySavepointConnections:
    """The handles of one thread share one wrapper per connection and one receiver."""

    def test_a_connection_opened_inside_the_subtree_stays_bare(self) -> None:
        with LazySavepoint(probe_atomic_aliases()) as point, fresh_default():
            fresh = connections["default"]
            Group.objects.create(name="one")
            assert not fresh.in_atomic_block
            assert fresh.execute_wrappers == []
            point.rollback()
        assert _names() == ["one"]

    def test_a_view_and_its_subtrees_share_one_wrapper(self) -> None:
        with fresh_default():
            fresh = connections["default"]
            with request_atomic(LAZY):
                with LazySavepoint(probe_atomic_aliases()):
                    fresh.ensure_connection()
                    assert len(fresh.execute_wrappers) == 1
                assert len(fresh.execute_wrappers) == 1
            assert fresh.execute_wrappers == []

    def test_no_handle_connects_a_receiver(self) -> None:
        receivers = list(connection_created.receivers)
        with request_atomic(LAZY), LazySavepoint(probe_atomic_aliases()):
            assert connection_created.receivers == receivers
        assert connection_created.receivers == receivers

    def test_a_failed_enter_undoes_what_it_installed(self) -> None:
        with transaction.atomic():
            point = LazySavepoint(("default", "missing"))
            with pytest.raises(ConnectionDoesNotExist):
                point.__enter__()
            assert connection.execute_wrappers == []

    def test_closing_twice_is_harmless(self) -> None:
        point = LazySavepoint(("default",))
        with point:
            point.rollback()
        point.rollback()
        assert connection.execute_wrappers == []


@pytest.mark.django_db(transaction=True)
class TestKeptSavepoints:
    """A block keeps the guards on between the handles opened inside it."""

    def test_sibling_handles_share_the_guards(self) -> None:
        with transaction.atomic(), keep_savepoints():
            with LazySavepoint(probe_atomic_aliases()):
                assert len(connection.execute_wrappers) == 1
            assert len(connection.execute_wrappers) == 1
            with LazySavepoint(probe_atomic_aliases()) as point:
                Group.objects.create(name="undone")
                point.rollback()
            Group.objects.create(name="kept")
        assert connection.execute_wrappers == []
        assert _names() == ["kept"]

    def test_a_block_without_a_handle_installs_nothing(self) -> None:
        with keep_savepoints():
            assert connection.execute_wrappers == []
        assert connection.execute_wrappers == []

    def test_nested_blocks_close_with_the_outermost(self) -> None:
        with transaction.atomic(), keep_savepoints():
            with keep_savepoints(), LazySavepoint(probe_atomic_aliases()):
                pass
            assert len(connection.execute_wrappers) == 1
        assert connection.execute_wrappers == []

    def test_a_handle_left_open_closes_the_session_itself(self) -> None:
        with transaction.atomic():
            point = LazySavepoint(probe_atomic_aliases())
            with keep_savepoints():
                point.__enter__()
            assert len(connection.execute_wrappers) == 1
            point.__exit__(None, None, None)
            assert connection.execute_wrappers == []


SITES = ("transaction", "view")


@contextmanager
def _site(where: str) -> Iterator[None]:
    if where == "transaction":
        with transaction.atomic():
            yield
    else:
        with request_atomic(LAZY):
            yield


def _written(ran: list[str], name: str) -> None:
    Group.objects.create(name=name)
    transaction.on_commit(lambda: ran.append(name))


def _failing_card(ran: list[str]) -> str:
    _written(ran, "card")
    msg = "card failed"
    raise ValueError(msg)


def _held(exc: Exception) -> str:
    return "fallback"


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("where", SITES)
class TestCommitHooksFollowAtomic:
    """A subtree keeps or drops its commit hooks as a nested `atomic` block does."""

    def test_nested_subtrees_that_commit_keep_every_hook(self, where: str) -> None:
        ran: list[str] = []
        with _site(where), LazySavepoint(probe_atomic_aliases()):
            _written(ran, "outer")
            with LazySavepoint(probe_atomic_aliases()):
                _written(ran, "inner")
            assert ran == []
        assert ran == ["outer", "inner"]
        assert _names() == ["inner", "outer"]

    def test_an_inner_rollback_drops_only_the_inner_hook(self, where: str) -> None:
        ran: list[str] = []
        with _site(where), LazySavepoint(probe_atomic_aliases()):
            _written(ran, "outer")
            with LazySavepoint(probe_atomic_aliases()) as inner:
                _written(ran, "inner")
                assert inner.rollback()
        assert ran == ["outer"]
        assert _names() == ["outer"]

    def test_an_outer_rollback_drops_the_hook_of_a_kept_inner(self, where: str) -> None:
        ran: list[str] = []
        with _site(where):
            with LazySavepoint(probe_atomic_aliases()) as outer:
                _written(ran, "outer")
                with LazySavepoint(probe_atomic_aliases()):
                    _written(ran, "inner")
                assert outer.rollback()
            transaction.on_commit(lambda: ran.append("after"))
        assert ran == ["after"]
        assert _names() == []

    def test_an_error_boundary_between_drops_the_hook_of_its_work(
        self, where: str
    ) -> None:
        ran: list[str] = []
        with _site(where), LazySavepoint(probe_atomic_aliases()):
            _written(ran, "outer")
            work = partial(_failing_card, ran)
            assert guarded(protect(), work, _held) == "fallback"
            transaction.on_commit(lambda: ran.append("after"))
        assert ran == ["outer", "after"]
        assert _names() == ["outer"]

    def test_an_async_boundary_drops_the_hook_of_its_work(self, where: str) -> None:
        ran: list[str] = []

        async def render() -> str:
            card = sync_to_async(_failing_card, thread_sensitive=True)(ran)
            return await aguarded(card, _held)

        with _site(where), LazySavepoint(probe_atomic_aliases()):
            _written(ran, "outer")
            assert async_to_sync(render)() == "fallback"
            transaction.on_commit(lambda: ran.append("after"))
        assert ran == ["outer", "after"]
        assert _names() == ["outer"]

    def test_a_hook_before_the_first_statement_goes_with_the_subtree(
        self, where: str
    ) -> None:
        ran: list[str] = []
        with _site(where):
            with LazySavepoint(probe_atomic_aliases()) as point:
                on_commit(lambda: ran.append("early"))
                Group.objects.create(name="failed")
                assert point.rollback()
            transaction.on_commit(lambda: ran.append("after"))
        assert ran == ["after"]
        assert _names() == []

    def test_a_django_hook_before_the_first_statement_follows_its_block(
        self, where: str
    ) -> None:
        ran: list[str] = []
        with _site(where), LazySavepoint(probe_atomic_aliases()) as point:
            transaction.on_commit(lambda: ran.append("early"))
            Group.objects.create(name="failed")
            assert point.rollback()
        assert ran == ([] if where == "transaction" else ["early"])
        assert _names() == []


@pytest.mark.django_db()
class TestDurableBlockUnderATestCase:
    """A durable block nests in a subtree wherever the test case lets it nest alone."""

    def test_an_outermost_subtree_lets_it_nest(self) -> None:
        with LazySavepoint(probe_atomic_aliases()):
            _durable("durable")
        assert _names() == ["durable"]

    def test_an_inner_subtree_holding_its_savepoint_lets_it_nest(self) -> None:
        aliases = probe_atomic_aliases()
        with LazySavepoint(aliases), LazySavepoint(aliases):
            Group.objects.create(name="inner")
            _durable("durable")
        assert _names() == ["durable", "inner"]

    def test_a_view_transaction_waiting_for_writes_lets_it_nest(self) -> None:
        with request_atomic(AtomicScope(("default",), atomic=WRITES)):
            _durable("durable")
        assert _names() == ["durable"]

    def test_a_failed_subtree_undoes_it_with_the_rest(self) -> None:
        with LazySavepoint(probe_atomic_aliases()) as point:
            _durable("durable")
            assert point.rollback()
        assert _names() == []

    def test_a_user_block_between_still_refuses_it(self) -> None:
        with (
            LazySavepoint(probe_atomic_aliases()),
            transaction.atomic(),
            pytest.raises(RuntimeError, match="durable atomic block cannot be"),
        ):
            _durable("durable")

    def test_its_commit_hooks_are_kept_as_without_the_subtree(
        self, django_capture_on_commit_callbacks: Callable[..., Any]
    ) -> None:
        ran: list[str] = []
        with (
            django_capture_on_commit_callbacks(execute=True),
            LazySavepoint(probe_atomic_aliases()),
            transaction.atomic(durable=True),
        ):
            on_commit(lambda: ran.append("hook"))
        assert ran == ["hook"]


@pytest.mark.django_db(transaction=True)
class TestOnCommit:
    """The framework's `on_commit` opens what a write would, then registers as Django."""

    def test_outside_any_subtree_it_runs_at_once(self) -> None:
        ran: list[str] = []
        on_commit(lambda: ran.append("now"))
        assert ran == ["now"]

    def test_a_subtree_that_watches_no_connection_takes_nothing(self) -> None:
        ran: list[str] = []
        with LazySavepoint(("default",)):
            on_commit(lambda: ran.append("now"), "default")
            assert not connection.in_atomic_block
        assert ran == ["now"]

    def test_a_robust_hook_keeps_django_logging_its_failure(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with LazySavepoint(("default",)):
            on_commit(_refuse, robust=True)
        assert "Error calling" in caplog.text
