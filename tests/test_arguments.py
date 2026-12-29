import pytest

from tests.support.arguments import dead, dead_arguments, deleted, deleted_arguments


_KEEP = "Remove the `del`. An argument stays in the signature, read or not."
_DROP = "Drop the argument and what its callers pass, as no contract asks for it."


def test_no_function_deletes_an_argument_to_mark_it_unused() -> None:
    lines = deleted_arguments()
    assert not lines, "\n".join([*lines, _KEEP])


def test_no_private_function_takes_an_argument_it_never_reads() -> None:
    lines = dead_arguments()
    assert not lines, "\n".join([*lines, _DROP])


@pytest.mark.parametrize(
    ("source", "named"),
    [
        pytest.param(
            "def view(request):\n    del request\n",
            ["x.py:2 del request"],
            id="unread-parameter",
        ),
        pytest.param(
            "def view():\n    held = object()\n    del held\n", [], id="local"
        ),
        pytest.param("def forget(table, key):\n    del table[key]\n", [], id="item"),
        pytest.param(
            "def release(held):\n    held.close()\n    del held\n",
            [],
            id="read-parameter",
        ),
    ],
)
def test_the_scan_names_a_parameter_deleted_unread(source, named) -> None:
    assert deleted("x.py", source) == named


@pytest.mark.parametrize(
    ("source", "named"),
    [
        pytest.param(
            "def _sum(a, b):\n    return a\n", ["x.py:1 _sum(b)"], id="unread"
        ),
        pytest.param("def sum(a, b):\n    return a\n", [], id="public"),
        pytest.param(
            "def _view(request):\n    return 1\nwrap(_view)\n", [], id="callback"
        ),
        pytest.param(
            "class A:\n    def _get(self, key):\n        return 1\n"
            "class B(A):\n    @override\n    def _get(self, key):\n        return key\n",
            [],
            id="overridden",
        ),
        pytest.param(
            'class A:\n    def _get(self, key):\n        """Return it."""\n',
            [],
            id="declared-only",
        ),
        pytest.param("def _get(key):\n    return lambda: key\n", [], id="closure"),
    ],
)
def test_the_scan_names_a_dead_argument_of_a_private_function(source, named) -> None:
    assert dead("x.py", source) == named
