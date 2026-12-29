import contextlib
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import Context, copy_context
from functools import partial
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.contrib.auth.models import Group
from django.db import IntegrityError, connections, transaction
from django.db.transaction import TransactionManagementError

from next.transactions import (
    AtomicMode,
    AtomicScope,
    HookedBlock,
    on_rollback,
    request_atomic,
)
from next.transactions.hooks import leave_block, part_hooks
from next.transactions.savepoints import WRITES


pytestmark = pytest.mark.django_db(transaction=True)


def _raise(error: BaseException | None = None) -> None:
    raise error or LookupError


def _write() -> None:
    Group.objects.create(name="written")


def _written() -> bool:
    return Group.objects.filter(name="written").exists()


def _run(
    failed: Mock,
    *steps: Callable[[], object],
    mode: AtomicMode = True,
    block: AbstractContextManager[object] | None = None,
) -> None:
    opened = block or request_atomic(AtomicScope(("default",), atomic=mode))
    with HookedBlock(opened, failed):
        for step in steps:
            step()


def _failures(failed: Mock) -> list[tuple[object, object, type]]:
    calls = [call.args for call in failed.call_args_list]
    return [(hook, using, type(error)) for hook, using, error in calls]


@contextmanager
def _before_another(events: list[str]) -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except LookupError:
        events.append("the other alias rolled back")
        raise
    events.append("the other alias committed")


def _on_commit(func: Callable[[], object]) -> Callable[[], None]:
    return partial(transaction.on_commit, func)


class TestCommitHooks:
    """A commit hook that raises changes neither the block nor the hooks after it."""

    @pytest.mark.parametrize("mode", [True, WRITES])
    def test_the_hooks_after_it_run(self, caplog, mode: AtomicMode) -> None:
        events: list[str] = []
        failed = Mock()
        after = _on_commit(partial(events.append, "after"))
        _run(failed, _write, _on_commit(_raise), after, mode=mode)
        assert events == ["after"]
        assert _written()
        assert _failures(failed) == [(_raise, "default", LookupError)]
        assert "raised after the commit on 'default'" in caplog.text

    @pytest.mark.parametrize("mode", [True, WRITES, False])
    def test_a_transaction_around_the_block_keeps_its_own_hooks(
        self, mode: AtomicMode
    ) -> None:
        events: list[str] = []
        failed = Mock()
        with transaction.atomic():
            transaction.on_commit(partial(events.append, "before"))
            _run(failed, _on_commit(_raise), mode=mode)
            transaction.on_commit(partial(events.append, "after"))
            assert failed.call_count == 0
        assert events == ["before", "after"]
        assert failed.call_count == 1

    def test_a_hook_set_around_the_block_still_raises(self) -> None:
        failed = Mock()

        def around() -> None:
            with transaction.atomic():
                transaction.on_commit(_raise)
                _run(failed, _write)

        with pytest.raises(LookupError):
            around()
        assert failed.call_count == 0

    def test_the_hooks_of_every_alias_are_guarded(self, monkeypatch) -> None:
        # The suite has one database, so two stand-ins hold the hooks of two aliases.
        held = [
            SimpleNamespace(alias=alias, run_on_commit=[], in_atomic_block=False)
            for alias in ("default", "second")
        ]
        monkeypatch.setattr(
            "next.transactions.hooks.connections",
            SimpleNamespace(all=lambda **_options: held),
        )
        failed = Mock()
        with HookedBlock(nullcontext(), failed):
            for connection in held:
                connection.run_on_commit.append((set(), _raise, False))
        for connection in held:
            [(_savepoints, hook, _robust)] = connection.run_on_commit
            hook()
        assert _failures(failed) == [
            (_raise, "default", LookupError),
            (_raise, "second", LookupError),
        ]

    def test_the_transaction_of_the_next_alias_commits_all_the_same(self) -> None:
        events: list[str] = []
        _run(Mock(), _on_commit(_raise), block=_before_another(events))
        assert events == ["the other alias committed"]

    def test_a_process_that_ends_in_a_hook_undoes_no_committed_work(self) -> None:
        events: list[str] = []
        failed = Mock()
        undo = partial(on_rollback, partial(events.append, "undone"))
        with pytest.raises(SystemExit):
            _run(failed, undo, _on_commit(partial(_raise, SystemExit())))
        assert events == []
        assert failed.call_count == 0


class TestRollbackHooks:
    """What a block handed to `on_rollback` runs once the block comes undone."""

    @pytest.mark.parametrize("error", [ValueError(), KeyboardInterrupt()])
    def test_they_run_last_first_and_one_that_raises_stops_none(
        self, caplog, error: BaseException
    ) -> None:
        events: list[str] = []
        failed = Mock()
        with pytest.raises(type(error)):
            _run(
                failed,
                _write,
                partial(on_rollback, partial(events.append, "first")),
                partial(on_rollback, _raise),
                partial(on_rollback, partial(events.append, "last")),
                partial(_raise, error),
            )
        assert events == ["last", "first"]
        assert not _written()
        assert _failures(failed) == [(_raise, None, LookupError)]
        assert "raised after the rollback" in caplog.text

    def test_a_hook_works_with_the_database_after_the_rollback(self) -> None:
        seen: list[bool] = []

        def look() -> None:
            seen.append(_written())
            Group.objects.create(name="undone")

        with pytest.raises(LookupError):
            _run(Mock(), _write, partial(on_rollback, look), _raise)
        assert seen == [False]
        assert Group.objects.filter(name="undone").exists()

    @pytest.mark.parametrize("mode", [True, WRITES, False])
    @pytest.mark.parametrize("around", [nullcontext, transaction.atomic])
    def test_every_mode_runs_them_as_the_block_raises(
        self, mode: AtomicMode, around: Callable[[], AbstractContextManager[object]]
    ) -> None:
        events: list[str] = []
        undo = partial(on_rollback, partial(events.append, "undone"))
        with around(), pytest.raises(LookupError):
            _run(Mock(), undo, _write, _raise, mode=mode)
        assert events == ["undone"]
        assert _written() is (mode is False)

    @pytest.mark.parametrize("mode", [True, WRITES, False])
    def test_a_rollback_around_the_block_runs_none(self, mode: AtomicMode) -> None:
        events: list[str] = []
        undo = partial(on_rollback, partial(events.append, "undone"))
        with transaction.atomic():
            _run(Mock(), undo, _write, mode=mode)
            transaction.set_rollback(True)
        assert events == []
        assert not _written()

    def test_a_commit_that_fails_runs_them(self) -> None:
        events: list[str] = []
        undo = partial(on_rollback, partial(events.append, "undone"))
        refused = patch.object(
            connections["default"], "_commit", side_effect=IntegrityError
        )
        with refused, pytest.raises(IntegrityError):
            _run(Mock(), _write, undo)
        assert events == ["undone"]
        assert not _written()

    @pytest.mark.parametrize("around", [nullcontext, transaction.atomic])
    def test_a_swallowed_database_error_runs_them(
        self, around: Callable[[], AbstractContextManager[object]]
    ) -> None:
        events: list[str] = []

        def swallowed() -> None:
            with contextlib.suppress(IntegrityError):
                _write()

        undo = partial(on_rollback, partial(events.append, "undone"))
        with around():
            _run(Mock(), _write, undo, swallowed)
        assert events == ["undone"]
        assert not _written()

    def test_a_block_that_commits_runs_none(self) -> None:
        events: list[str] = []
        _run(Mock(), partial(on_rollback, partial(events.append, "undone")))
        assert events == []

    def test_a_savepoint_inside_the_block_runs_none(self) -> None:
        events: list[str] = []

        def inner() -> None:
            with transaction.atomic():
                on_rollback(partial(events.append, "undone"))
                _raise()

        def caught() -> None:
            with pytest.raises(LookupError):
                inner()

        _run(Mock(), caught)
        assert events == []

    @pytest.mark.parametrize(
        ("ending", "ran"),
        [
            pytest.param(lambda: None, ["third", "second"], id="kept"),
            pytest.param(_raise, ["last", "third", "second", "first"], id="undone"),
        ],
    )
    def test_the_hooks_of_an_undone_part_run_whatever_the_block_does(
        self, ending: Callable[[], object], ran: list[str]
    ) -> None:
        events: list[str] = []
        inside: list[list[str]] = []

        def part() -> None:
            undo = part_hooks()
            on_rollback(partial(events.append, "second"))
            on_rollback(partial(events.append, "third"))
            undo()
            inside.append([*events])

        with contextlib.suppress(LookupError):
            _run(
                Mock(),
                partial(on_rollback, partial(events.append, "first")),
                part,
                partial(on_rollback, partial(events.append, "last")),
                ending,
            )
        assert inside == [[]]
        assert events == ran

    def test_a_part_outside_a_block_has_nothing_to_undo(self) -> None:
        assert part_hooks() is None

    def test_a_hook_outside_a_block_is_refused(self) -> None:
        with pytest.raises(TransactionManagementError, match="takes rollback hooks"):
            on_rollback(_raise)

    def test_a_context_that_outlives_the_block_takes_no_hook(self) -> None:
        copies: list[Context] = []
        _run(Mock(), lambda: copies.append(copy_context()))
        with pytest.raises(TransactionManagementError, match="takes rollback hooks"):
            copies[0].run(on_rollback, _raise)
        assert copies[0].run(part_hooks) is None

    def test_a_context_that_left_the_block_takes_no_hook(self) -> None:
        def leave() -> None:
            context = copy_context()
            context.run(leave_block)
            with pytest.raises(TransactionManagementError):
                context.run(on_rollback, _raise)

        _run(Mock(), leave)


def _nothing() -> None:
    """End the block as it is."""


def _refused_commit() -> AbstractContextManager[object]:
    return patch.object(connections["default"], "_commit", side_effect=IntegrityError)


class TestUndone:
    """The block tells once it is over whether its work was kept."""

    @pytest.mark.parametrize("mode", [True, WRITES])
    @pytest.mark.parametrize(
        ("step", "around", "undone"),
        [
            pytest.param(_nothing, nullcontext, False, id="commits"),
            pytest.param(_on_commit(_raise), nullcontext, False, id="hook-raises"),
            pytest.param(
                _on_commit(partial(_raise, SystemExit())),
                nullcontext,
                False,
                id="ends-in-a-hook",
            ),
            pytest.param(_raise, nullcontext, True, id="raises"),
            pytest.param(partial(_raise, SystemExit()), nullcontext, True, id="ends"),
            pytest.param(_nothing, _refused_commit, True, id="commit-fails"),
            pytest.param(
                partial(transaction.set_rollback, True), nullcontext, True, id="marked"
            ),
        ],
    )
    def test_it_follows_the_commit(
        self,
        mode: AtomicMode,
        step: Callable[[], object],
        around: Callable[[], AbstractContextManager[object]],
        *,
        undone: bool,
    ) -> None:
        opened = request_atomic(AtomicScope(("default",), atomic=mode))
        with (
            around(),
            contextlib.suppress(LookupError, SystemExit, IntegrityError),
            HookedBlock(opened, Mock()) as block,
        ):
            _write()
            step()
        assert block.undone is undone
        assert _written() is not undone

    def test_a_marked_block_stays_undone_when_the_process_ends_as_it_closes(
        self,
    ) -> None:
        events: list[str] = []
        connection = connections["default"]
        with (
            transaction.atomic(),
            patch.object(connection, "savepoint_rollback", side_effect=SystemExit),
            contextlib.suppress(SystemExit),
            HookedBlock(transaction.atomic(), Mock()) as block,
        ):
            on_rollback(partial(events.append, "undone"))
            transaction.set_rollback(True)
        assert block.undone
        assert events == ["undone"]

    @pytest.mark.parametrize("looks", [0, 1], ids=["entering", "leaving"])
    def test_an_exit_as_the_block_opens_or_closes_leaves_nothing_open(
        self, monkeypatch, looks: int
    ) -> None:
        connection, events = connections["default"], []
        answers = [[connection]] * looks

        def looked(**_options: object) -> list[object]:
            if not answers:
                raise SystemExit
            return answers.pop()

        monkeypatch.setattr(
            "next.transactions.hooks.connections", SimpleNamespace(all=looked)
        )
        block = HookedBlock(transaction.atomic(), Mock())
        with contextlib.suppress(SystemExit), block:
            _write()
            on_rollback(partial(events.append, "undone"))
        assert not connection.in_atomic_block
        assert not _written()
        assert part_hooks() is None
        assert events == ["undone"] * looks
        assert block.undone is bool(looks)
