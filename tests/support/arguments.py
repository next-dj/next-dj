import ast
from collections.abc import Callable, Iterator
from pathlib import Path

from tests.django_setup import PROJECT_ROOT
from tests.support.imports import module_files, package_root


type _Function = ast.FunctionDef | ast.AsyncFunctionDef

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*_FUNCTIONS, ast.ClassDef)
_TREES = ("tests", "examples")
_BOUND = frozenset({"self", "cls"})


def _parameters(function: _Function) -> set[str]:
    spec = function.args
    every = (*spec.posonlyargs, *spec.args, *spec.kwonlyargs, spec.vararg, spec.kwarg)
    return {argument.arg for argument in every if argument is not None}


def _unread(function: _Function) -> set[str]:
    read = {
        node.id
        for node in ast.walk(function)
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
    }
    return _parameters(function) - read


def _own(node: ast.AST) -> Iterator[ast.AST]:
    """Yield the nodes of a function body, leaving out the scopes nested in it."""
    for child in ast.iter_child_nodes(node):
        if not isinstance(child, _SCOPES):
            yield child
            yield from _own(child)


def _functions(tree: ast.AST) -> Iterator[_Function]:
    return (node for node in ast.walk(tree) if isinstance(node, _FUNCTIONS))


def _passed_on(tree: ast.AST) -> set[str]:
    """Return the names the module hands over as a value, whose caller set their shape."""
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    return {
        node.id if isinstance(node, ast.Name) else node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.Attribute) and id(node) not in called
    }


def _overrides(function: _Function) -> bool:
    return any(
        isinstance(one, ast.Name) and one.id == "override"
        for one in function.decorator_list
    )


def _is_empty(function: _Function) -> bool:
    """Whether the body is a docstring alone, which declares a contract."""
    return len(function.body) == (ast.get_docstring(function) is not None)


def deleted(file: str, source: str) -> list[str]:
    """Name every `del` of a parameter that its function never reads."""
    return [
        f"{file}:{node.lineno} del {node.id}"
        for function in _functions(ast.parse(source))
        for node in _own(function)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Del)
        and node.id in _unread(function)
    ]


def dead(file: str, source: str) -> list[str]:
    """Name every parameter a private function neither reads nor owes to a contract.

    A method overridden beside it shares its arguments with the one that overrides it.
    """
    tree = ast.parse(source)
    overridden = {one.name for one in _functions(tree) if _overrides(one)}
    shaped = _passed_on(tree) | overridden
    return [
        f"{file}:{function.lineno} {function.name}({name})"
        for function in _functions(tree)
        if function.name.startswith("_")
        and not function.name.endswith("__")
        and function.name not in shaped
        and not _is_empty(function)
        for name in sorted(_unread(function) - _BOUND)
    ]


def _framework() -> Iterator[tuple[str, Path]]:
    installed = package_root().parent
    for file in module_files().values():
        yield file.relative_to(installed).as_posix(), file


def _around() -> Iterator[tuple[str, Path]]:
    """Yield every Python file of the tests and the examples."""
    for tree in _TREES:
        for file in sorted((PROJECT_ROOT / tree).rglob("*.py")):
            shown = file.relative_to(PROJECT_ROOT)
            if "node_modules" not in shown.parts:
                yield shown.as_posix(), file


def _scanned(
    scan: Callable[[str, str], list[str]], sources: Iterator[tuple[str, Path]]
) -> list[str]:
    return [
        line
        for shown, file in sources
        for line in scan(shown, file.read_text(encoding="utf-8"))
    ]


def deleted_arguments() -> list[str]:
    """Scan every source for an argument deleted to mark it unused."""
    return [*_scanned(deleted, _framework()), *_scanned(deleted, _around())]


def dead_arguments() -> list[str]:
    """Scan the framework for an argument of a private function nothing reads."""
    return _scanned(dead, _framework())
