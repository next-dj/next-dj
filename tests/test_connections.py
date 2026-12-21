from django.db import connection

from next.connections import wrapping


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
