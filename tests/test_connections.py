import sqlite3
import threading
from collections.abc import Callable

import pytest
from django.contrib.sessions.models import Session
from django.db import connection, connections, transaction

from next.connections import (
    close_connections,
    refresh_connections,
    return_connections,
    wrapping,
)
from tests.support.connections import Connection, fake_thread_connections
from tests.support.waits import WAIT


def _first(execute, sql, params, many, context):
    return execute(sql, params, many, context)


def _second(execute, sql, params, many, context):
    return execute(sql, params, many, context)


def test_a_wrapper_leaves_by_identity_when_lifetimes_cross() -> None:
    first = wrapping(connection, _first)
    second = wrapping(connection, _second)
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    assert connection.execute_wrappers == [_second]
    second.__exit__(None, None, None)
    assert connection.execute_wrappers == []


def test_a_wrapper_already_gone_leaves_the_list_alone() -> None:
    with wrapping(connection, _first):
        connection.execute_wrappers = [_second]
    assert connection.execute_wrappers == [_second]
    connection.execute_wrappers = []


def _keep(alias: str, key: str) -> None:
    Session.objects.using(alias).create(
        session_key=key, expire_date="2030-01-01T00:00:00Z"
    )


@pytest.mark.parametrize("care", [return_connections, refresh_connections])
def test_a_connection_inside_an_atomic_block_is_left_alone(
    care: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    free, held = Connection(), Connection("held")
    held.in_atomic_block = True
    fake_thread_connections(monkeypatch).hold(free, held)
    care()
    assert free.closed.is_set() or free.refreshed == 1
    assert not held.closed.is_set()
    assert held.refreshed == 0


@pytest.mark.parametrize("max_age", [0, 600, None])
def test_a_waiting_thread_returns_a_connection_of_any_age(
    file_database: Callable[..., str], max_age: int | None
) -> None:
    alias = file_database(CONN_MAX_AGE=max_age)
    with transaction.atomic(using=alias):
        _keep(alias, "kept")
        return_connections()
        assert connections[alias].connection is not None
    return_connections()
    assert connections[alias].connection is None
    assert Session.objects.using(alias).filter(session_key="kept").exists()


def test_a_thread_that_ends_inside_an_atomic_block_holds_nothing(
    file_alias: str,
) -> None:
    left: list[sqlite3.Connection] = []

    def leave_open() -> None:
        transaction.atomic(using=file_alias).__enter__()
        _keep(file_alias, "undone")
        left.append(connections[file_alias].connection)
        close_connections()

    thread = threading.Thread(target=leave_open)
    thread.start()
    thread.join(WAIT)
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        left[0].execute("SELECT 1")
    _keep(file_alias, "kept")
    keys = Session.objects.using(file_alias).values_list("session_key", flat=True)
    assert list(keys) == ["kept"]
