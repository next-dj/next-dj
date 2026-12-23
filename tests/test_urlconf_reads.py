import ast
from collections.abc import Callable

import pytest

from tests.support.imports import module_files


_ROOT = "ROOT_URLCONF"


def _called(node: ast.AST) -> str | None:
    """Return the last name of what `node` calls, `None` for anything but a call."""
    if not isinstance(node, ast.Call):
        return None
    target = node.func
    return target.attr if isinstance(target, ast.Attribute) else ast.unparse(target)


def _reads_root(node: ast.AST) -> bool:
    """Whether `node` reads the setting, as an attribute or through `getattr`."""
    if isinstance(node, ast.Attribute):
        return node.attr == _ROOT
    return _called(node) in {"getattr", "hasattr"} and any(
        isinstance(argument, ast.Constant) and argument.value == _ROOT
        for argument in node.args
    )


def _takes_any_resolver(node: ast.AST) -> bool:
    """Whether `node` calls `get_resolver` and names no URLconf."""
    if _called(node) != "get_resolver":
        return False
    given = [*node.args, *(keyword.value for keyword in node.keywords)]
    return all(isinstance(one, ast.Constant) and one.value is None for one in given)


def _found(finds: Callable[[ast.AST], bool], source: str) -> bool:
    return any(map(finds, ast.walk(ast.parse(source))))


class TestUrlconfReads:
    """`next.urlconfs` alone decides which URLconfs the project serves."""

    @pytest.mark.parametrize(
        ("finds", "allowed"),
        [
            pytest.param(_reads_root, {"next.urlconfs"}, id="root-setting"),
            pytest.param(_takes_any_resolver, set(), id="unnamed-resolver"),
        ],
    )
    def test_the_modules_that_read_around_it(self, finds, allowed) -> None:
        reading = {
            name
            for name, file in module_files().items()
            if _found(finds, file.read_text(encoding="utf-8"))
        }

        assert reading == allowed

    @pytest.mark.parametrize(
        ("finds", "source", "found"),
        [
            pytest.param(_reads_root, "settings.ROOT_URLCONF", True, id="attribute"),
            pytest.param(
                _reads_root, "getattr(settings, 'ROOT_URLCONF', '')", True, id="getattr"
            ),
            pytest.param(
                _reads_root, "hasattr(settings, 'ROOT_URLCONF')", True, id="hasattr"
            ),
            pytest.param(_reads_root, "x = 'ROOT_URLCONF'", False, id="its-name"),
            pytest.param(_reads_root, "settings.STATIC_URL", False, id="another"),
            pytest.param(_takes_any_resolver, "get_resolver()", True, id="bare"),
            pytest.param(
                _takes_any_resolver, "urls.get_resolver(None)", True, id="none"
            ),
            pytest.param(
                _takes_any_resolver, "get_resolver(urlconf=None)", True, id="keyword"
            ),
            pytest.param(
                _takes_any_resolver, "get_resolver(urlconf)", False, id="named"
            ),
        ],
    )
    def test_what_the_scan_reads(self, finds, source, found) -> None:
        assert _found(finds, source) is found
