import contextlib

import pytest
from django.contrib.auth.models import Group
from django.db import connection, connections, transaction

from next.transactions import (
    AtomicMode,
    AtomicScope,
    on_commit,
    request_atomic,
    savepoints,
)
from next.transactions.policy import probe_atomic_aliases
from next.transactions.savepoints import WRITES, LazySavepoint
from tests.support.statements import fresh_default, statement_log


LAZY = AtomicScope(("default",), atomic=WRITES)


def _names() -> list[str]:
    return sorted(Group.objects.values_list("name", flat=True))


def _fail() -> None:
    msg = "view failed"
    raise ValueError(msg)


def _write_twice_then_fail() -> None:
    with request_atomic(LAZY):
        Group.objects.create(name="one")
        Group.objects.create(name="two")
        _fail()


def _read_then_fail() -> None:
    with request_atomic(LAZY):
        list(Group.objects.all())
        _fail()


def _get_or_create_then_fail() -> None:
    with request_atomic(LAZY):
        Group.objects.get_or_create(name="created")
        Group.objects.create(name="after")
        _fail()


def _hooks_then_fail(events: list[str]) -> None:
    with request_atomic(LAZY):
        on_commit(lambda: events.append("early"))
        Group.objects.create(name="written")
        on_commit(lambda: events.append("late"))
        _fail()


def _boundary_write_then_view_fails() -> None:
    with request_atomic(LAZY):
        with LazySavepoint(probe_atomic_aliases()):
            Group.objects.create(name="boundary")
        _fail()


@pytest.mark.django_db(transaction=True)
class TestLazyViewTransaction:
    """A `"writes"` view opens its transaction before its first write and not sooner."""

    def test_a_query_free_view_issues_nothing(self) -> None:
        with statement_log() as log, request_atomic(LAZY):
            assert not connection.in_atomic_block
        assert log == []
        assert connection.execute_wrappers == []

    def test_a_query_free_view_opens_no_connection(self) -> None:
        with fresh_default():
            fresh = connections["default"]
            with request_atomic(LAZY):
                pass
            assert fresh.connection is None

    def test_reads_run_in_autocommit_until_the_first_write(self) -> None:
        with statement_log() as log, request_atomic(LAZY):
            list(Group.objects.all())
            assert not connection.in_atomic_block
            Group.objects.create(name="one")
            assert connection.in_atomic_block
            Group.objects.create(name="two")
        assert log == [
            "SELECT",
            "BEGIN",
            "INSERT INTO auth_group",
            "INSERT INTO auth_group",
            "COMMIT",
        ]
        assert _names() == ["one", "two"]
        assert connection.get_autocommit()

    def test_a_failure_after_the_first_write_rolls_the_whole_view_back(self) -> None:
        with pytest.raises(ValueError, match="view failed"):
            _write_twice_then_fail()
        assert _names() == []
        assert connection.get_autocommit()
        assert connection.execute_wrappers == []

    def test_a_failure_before_any_write_leaves_nothing_open(self) -> None:
        with pytest.raises(ValueError, match="view failed"):
            _read_then_fail()
        assert not connection.in_atomic_block
        assert connection.execute_wrappers == []

    def test_inside_a_transaction_the_view_rolls_back_to_its_savepoint(self) -> None:
        with transaction.atomic():
            with pytest.raises(ValueError, match="view failed"):
                _write_twice_then_fail()
            Group.objects.create(name="outer")
        assert _names() == ["outer"]

    def test_a_block_django_opens_before_the_first_write_commits_on_its_own(
        self,
    ) -> None:
        with pytest.raises(ValueError, match="view failed"):
            _get_or_create_then_fail()
        assert _names() == ["created"]

    def test_a_connection_a_subtree_meets_later_stays_out_of_the_view(self) -> None:
        subtree = LazySavepoint(("default",))
        with request_atomic(LAZY), subtree as point, fresh_default():
            fresh = connections["default"]
            Group.objects.create(name="subtree")
            point.rollback()
            assert not fresh.in_atomic_block
            assert fresh.execute_wrappers == []
        assert _names() == ["subtree"]


@pytest.mark.django_db(transaction=True)
class TestOnCommitByMode:
    """When an `on_commit` hook runs follows the mode the view's transaction opens in."""

    @pytest.mark.parametrize(
        ("atomic", "expected"),
        [
            (True, ["write", "end", "early", "late"]),
            (WRITES, ["write", "end", "early", "late"]),
            (False, ["early", "write", "late", "end"]),
        ],
    )
    def test_a_hook_before_and_after_the_first_write(
        self, atomic: AtomicMode, expected: list[str]
    ) -> None:
        events: list[str] = []
        with request_atomic(AtomicScope(("default",), atomic=atomic)):
            on_commit(lambda: events.append("early"))
            Group.objects.create(name="written")
            events.append("write")
            on_commit(lambda: events.append("late"))
            events.append("end")
        assert events == expected

    def test_djangos_hook_before_the_first_write_runs_at_once(self) -> None:
        events: list[str] = []
        with request_atomic(LAZY):
            transaction.on_commit(lambda: events.append("early"))
            assert events == ["early"]
            assert not connection.in_atomic_block
            Group.objects.create(name="written")
            transaction.on_commit(lambda: events.append("late"))
            assert events == ["early"]
        assert events == ["early", "late"]

    def test_a_rollback_drops_the_hooks_set_before_the_first_write_too(self) -> None:
        events: list[str] = []
        with pytest.raises(ValueError, match="view failed"):
            _hooks_then_fail(events)
        assert events == []
        assert _names() == []

    def test_a_hook_opens_the_transaction_a_write_would(self) -> None:
        events: list[str] = []
        with request_atomic(LAZY):
            assert not connection.in_atomic_block
            on_commit(lambda: events.append("hook"))
            assert connection.in_atomic_block
            assert events == []
        assert events == ["hook"]

    def test_a_hook_after_the_block_closes_runs_at_once(self) -> None:
        events: list[str] = []
        with request_atomic(LAZY):
            pass
        on_commit(lambda: events.append("now"))
        assert events == ["now"]


@pytest.mark.django_db(transaction=True)
class TestBoundaryInsideALazyView:
    """A boundary inside a view transaction still waiting nests in it once it opens."""

    def test_a_write_only_in_the_boundary_rolls_back_with_it(self) -> None:
        with request_atomic(LAZY):
            with LazySavepoint(probe_atomic_aliases()) as boundary:
                Group.objects.create(name="boundary")
                assert boundary.rollback()
            assert connection.in_atomic_block
            Group.objects.create(name="view")
        assert _names() == ["view"]

    def test_a_view_write_outlives_a_failed_boundary(self) -> None:
        with request_atomic(LAZY):
            Group.objects.create(name="view")
            with LazySavepoint(probe_atomic_aliases()) as boundary:
                Group.objects.create(name="boundary")
                assert boundary.rollback()
        assert _names() == ["view"]

    def test_a_kept_boundary_write_rolls_back_with_the_view(self) -> None:
        with pytest.raises(ValueError, match="view failed"):
            _boundary_write_then_view_fails()
        assert _names() == []


@pytest.mark.django_db(transaction=True)
class TestPendingViewProbe:
    """A view transaction waiting for its first write counts as an open one."""

    def test_the_probe_names_a_waiting_view_alias(self) -> None:
        with request_atomic(LAZY):
            assert probe_atomic_aliases() == ("default",)
            Group.objects.create(name="written")
            assert probe_atomic_aliases() == ("default",)
        assert probe_atomic_aliases() == ()

    def test_a_waiting_subtree_is_no_view_transaction(self) -> None:
        with LazySavepoint(("default",)):
            assert probe_atomic_aliases() == ()

    def test_a_subtree_skips_an_alias_no_view_waits_on(self) -> None:
        with LazySavepoint(("default",)):
            assert connection.execute_wrappers == []


class _RefusedError(Exception):
    pass


def _settling(
    monkeypatch: pytest.MonkeyPatch, *, refused: str | None
) -> list[tuple[str, bool]]:
    replica = {**connections.settings["default"], "NAME": "replica"}
    monkeypatch.setitem(connections.settings, "replica", replica)
    settled: list[tuple[str, bool]] = []
    settle = savepoints._Guard.settle

    def recording(guard: savepoints._Guard, frame: object, *, failed: bool) -> None:
        alias = guard.connection.alias
        settled.append((alias, failed))
        settle(guard, frame, failed=failed)
        if alias == refused:
            raise _RefusedError(alias)

    monkeypatch.setattr(savepoints._Guard, "settle", recording)
    return settled


@pytest.mark.parametrize(
    ("refused", "expected"),
    [
        pytest.param(None, [("default", False), ("replica", False)], id="kept"),
        pytest.param(
            "default", [("default", False), ("replica", True)], id="first-refused"
        ),
    ],
)
def test_the_aliases_settle_in_order_and_fail_after_a_refused_one(
    monkeypatch: pytest.MonkeyPatch,
    refused: str | None,
    expected: list[tuple[str, bool]],
) -> None:
    settled = _settling(monkeypatch, refused=refused)
    try:
        with (
            contextlib.suppress(_RefusedError),
            request_atomic(AtomicScope(("default", "replica"), atomic=WRITES)),
        ):
            pass
    finally:
        del connections["replica"]
    assert settled == expected
