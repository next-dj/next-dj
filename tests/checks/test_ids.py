import ast
import copy
import dataclasses
import functools
import re
import subprocess
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
from django.core.checks import (
    CheckMessage,
    Critical,
    Debug,
    Error,
    Info,
    Warning as DjangoWarning,
)

from next.apps.areas import CODE_MODULES
from next.checks import CheckCode, declared_codes
from next.testing import code_problems
from tests.support.imports import Kind, module_files, package_root, statements


_REPO = Path(__file__).resolve().parents[2]
_TESTS = "tests"
_CHECKED_OUT = ("next", "docs/content", "examples", "README.md")
_REFERENCE = _REPO / "docs/content/ref/system-checks.rst"
_NOT_CHECKED_OUT = "the documentation is not checked out"
_DIRECTIVE = re.compile(r"^\.\. check-codes:: (\S+)\s*$", re.MULTILINE)
_MESSAGE_CLASSES = frozenset({Critical, Debug, Error, Info, DjangoWarning})
_LEVEL_NAMES = frozenset(
    {*(level.__name__ for level in _MESSAGE_CLASSES), "CheckMessage"}
)
_REPLACERS = frozenset(
    replace
    for replace in (dataclasses.replace, getattr(copy, "replace", None))
    if replace is not None
)
_BUILDER = "next.checks.codes"
_GUARD = "tests/checks/test_ids.py"
_MISSING = object()
_HOLE = "\0"
_FIXTURE_IDS = frozenset(
    {"next.apps.W999", "next.W999", "next.E218", "next.W062", "next.seo.sitemaps.W002"}
)
_FRAMEWORK_ID = re.compile(
    r"(?<![\w.])next(?:\\{1,2})?\.((?:[a-z][a-z0-9_]*(?:\\{1,2})?\.)+[CDEIW][0-9]{3})(?![0-9])"
)
_FLAT_ID = re.compile(r"(?<![\w.])next(?:\\{1,2})?\.[CDEIW][0-9]{3}(?![0-9])")
_BUILT_ID = re.compile(
    r"(?<![\w.])next\.(?:(?:[a-z][a-z0-9_]*|\0)\.)*(?:[CDEIW][0-9]{0,2}\0|\0[0-9]{3})"
)


@functools.cache
def _trees() -> dict[str, tuple[str, ast.Module]]:
    """Parse every framework module once, keyed by dotted name, with its shown path."""
    root = package_root().parent
    return {
        module: (
            file.relative_to(root).as_posix(),
            ast.parse(file.read_text(encoding="utf-8")),
        )
        for module, file in module_files().items()
    }


def _source(node: ast.ImportFrom, module: str) -> str:
    """Spell the module an `ImportFrom` names in full, resolving its dots."""
    if not node.level:
        return node.module or ""
    package = module_files()[module].name == "__init__.py"
    base = module.split(".")
    keep = len(base) - node.level + (1 if package else 0)
    return ".".join([*base[:keep], *([node.module] if node.module else [])])


def _bindings(tree: ast.Module, module: str) -> dict[str, str]:
    """Map every name an import statement of `module` binds to what it names."""
    bound = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                head = alias.name.partition(".")[0]
                bound[alias.asname or head] = alias.name if alias.asname else head
        elif isinstance(node, ast.ImportFrom):
            source = _source(node, module)
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{source}.{alias.name}"
    return bound


@functools.cache
def _bound(module: str) -> dict[str, str]:
    """Return the import bindings of one framework module, read once."""
    _, tree = _trees()[module]
    return _bindings(tree, module)


def _resolved(func: ast.expr, bound: dict[str, str]) -> str | None:
    """Return the full dotted name a called name or attribute chain resolves to."""
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in bound:
        return None
    return ".".join([bound[func.id], *reversed(parts)])


@functools.cache
def _object(dotted: str) -> object:
    """Return the object a full dotted name names, from the modules already loaded.

    Every message class and code lives in a module the framework loads at startup.
    """
    parts = dotted.split(".")
    for cut in range(len(parts), 0, -1):
        found: object = sys.modules.get(".".join(parts[:cut]), _MISSING)
        if found is _MISSING:
            continue
        for attr in parts[cut:]:
            found = getattr(found, attr, _MISSING)
        return found
    return _MISSING


def _named(node: ast.expr, bound: dict[str, str]) -> object:
    """Return the object a name or attribute chain of a module stands for."""
    dotted = _resolved(node, bound)
    return _MISSING if dotted is None else _object(dotted)


def _references(
    tree: ast.Module, bound: dict[str, str]
) -> Iterator[tuple[ast.expr, ast.AST | None, object]]:
    """Yield every whole name or attribute chain of a module, its parent and object."""
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    for node in ast.walk(tree):
        parent = parents.get(node)
        if isinstance(node, ast.Name | ast.Attribute) and not isinstance(
            parent, ast.Attribute
        ):
            yield node, parent, _named(node, bound)


def _builds(node: ast.expr, parent: ast.AST | None) -> bool:
    """Whether a reference is called or subclassed where it stands."""
    if isinstance(parent, ast.Call):
        return parent.func is node
    return isinstance(parent, ast.ClassDef) and node in parent.bases


def _builds_a_code(node: ast.Call, bound: dict[str, str]) -> bool:
    """Whether a call makes a `CheckCode`, directly, by replacement, or by its type."""
    target = _named(node.func, bound)
    if target is CheckCode:
        return True
    if target in _REPLACERS:
        return bool(node.args) and isinstance(_named(node.args[0], bound), CheckCode)
    inner = node.func
    return (
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Name)
        and inner.func.id == "type"
        and len(inner.args) == 1
        and isinstance(_named(inner.args[0], bound), CheckCode)
    )


def _folded(node: ast.AST) -> str | None:
    """Spell a string expression, with a hole for each part only the runtime knows."""
    match node:
        case ast.Constant(value=str() as text):
            return text
        case ast.JoinedStr(values=values):
            return "".join(
                part.value if isinstance(part, ast.Constant) else _HOLE
                for part in values
            )
        case ast.BinOp(op=ast.Add(), left=left, right=right):
            parts = (_folded(left), _folded(right))
            if parts == (None, None):
                return None
            return "".join(_HOLE if part is None else part for part in parts)
        case ast.BinOp(op=ast.Mod(), left=ast.Constant(value=str() as text)):
            return re.sub(r"%[sdr]", _HOLE, text)
    return None


def _strings(text: str) -> Iterator[tuple[int, str]]:
    """Yield the line and folded spelling of every string expression of a source."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        folded = _folded(node)
        if folded is not None:
            yield getattr(node, "lineno", 1), folded


def _lines(module: ModuleType) -> dict[str, int]:
    """Map every top-level name a module assigns to the line assigning it."""
    _, tree = _trees()[module.__name__]
    lines = {}
    for node in tree.body:
        targets = node.targets if isinstance(node, ast.Assign) else []
        if isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                lines[target.id] = node.lineno
    return lines


def _where(module: ModuleType, name: str | None = None) -> str:
    """Spell the path of a codes module and the line of one of its names."""
    shown, _ = _trees()[module.__name__]
    return f"{shown}:{_lines(module).get(name or '', 1)}"


def _codes_of(module: ModuleType) -> str:
    """Return the label of a framework codes module, `transactions` for its area."""
    return module.__name__.removeprefix("next.").removesuffix(".codes")


def _listed() -> list[str]:
    """List the tracked and new files of the repository, or skip when git cannot."""
    try:
        listing = subprocess.run(
            [
                "/usr/bin/env",
                "git",
                "ls-files",
                "--cached",
                "--others",
                "--exclude-standard",
                "-z",
            ],
            cwd=_REPO,
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        pytest.skip(f"git cannot list the files of the tree: {error}")
    return sorted(filter(None, listing.split("\0")))


@functools.cache
def _texts(*, tests: bool) -> tuple[tuple[str, str], ...]:
    """Return the path and text of every tracked or new text file in or out of tests."""
    found = []
    for name in _listed():
        if name.startswith(f"{_TESTS}/") is not tests:
            continue
        file = _REPO / name
        if not file.is_file():
            continue
        data = file.read_bytes()
        if b"\0" in data:
            continue
        found.append((name, data.decode("utf-8", errors="replace")))
    return tuple(found)


@functools.cache
def _live() -> frozenset[str]:
    """Return every declared id that no codes module has retired."""
    retired = {
        check_id
        for module in CODE_MODULES
        for check_id in getattr(module, "RETIRED", frozenset())
    }
    return frozenset(
        code.id
        for module in CODE_MODULES
        for code in declared_codes(module).values()
        if code.id not in retired
    )


def _judged(text: str, allowed: frozenset[str]) -> Iterator[tuple[int, str, str]]:
    """Yield the offset, id and fault of each id in a text that names no live code."""
    for match in _FRAMEWORK_ID.finditer(text):
        check_id = "next." + match[1].replace("\\", "")
        if check_id not in allowed and check_id not in _live():
            yield match.start(), check_id, f"names {check_id}, no live code."
    for match in _FLAT_ID.finditer(text):
        check_id = match[0].replace("\\", "")
        if check_id not in allowed:
            yield (
                match.start(),
                check_id,
                f"holds {match[0]}, an id of the retired flat form.",
            )


def _unnamed_ids(*, tests: bool) -> list[str]:
    """Describe every id in or out of tests that names no live code or is built."""
    texts = _texts(tests=tests)
    assert texts
    allowed = _FIXTURE_IDS if tests else frozenset()
    faults: dict[tuple[str, str], str] = {}
    for name, text in texts:
        for offset, check_id, fault in _judged(text, allowed):
            line = text.count("\n", 0, offset) + 1
            faults.setdefault((name, check_id), f"{name}:{line} {fault}")
        if not name.endswith(".py"):
            continue
        for line, folded in _strings(text):
            for _, check_id, fault in _judged(folded, allowed):
                faults.setdefault((name, check_id), f"{name}:{line} {fault}")
            if name != _GUARD and _BUILT_ID.search(folded):
                faults.setdefault(
                    (name, folded),
                    f"{name}:{line} builds a check id at runtime, which no guard reads.",
                )
    return list(faults.values())


class TestIdPatterns:
    """The guard patterns find an id in every spelling prose gives it, and only an id."""

    @pytest.mark.parametrize(
        ("text", "found"),
        [
            ("next.pages.E001", "pages.E001"),
            ("next\\.pages\\.E001", "pages\\.E001"),
            ("next\\\\.pages\\\\.E001", "pages\\\\.E001"),
            ("(next.seo.sitemaps.W002)", "seo.sitemaps.W002"),
            ("xnext.pages.E001", None),
            ("a.next.pages.E001", None),
            ("next.pages.E0011", None),
            ("next.Pages.E001", None),
        ],
    )
    def test_framework_id(self, text: str, found: str | None) -> None:
        match = _FRAMEWORK_ID.search(text)
        assert (match and match[1]) == found

    @pytest.mark.parametrize(
        ("text", "found"),
        [("next.E218", True), ("next\\.W062", True), ("next.E2180", False)],
    )
    def test_flat_id(self, text: str, *, found: bool) -> None:
        assert bool(_FLAT_ID.search(text)) is found

    @pytest.mark.parametrize(
        ("source", "folded"),
        [
            ('"next.apps.W" + "999"', "next.apps.W999"),
            ('"next.apps." "W999"', "next.apps.W999"),
            ('f"next.apps.W{n:03d}"', "next.apps.W\0"),
            ('"next.%s" % level', "next.\0"),
            ("name + suffix", None),
            ("1 + 2", None),
        ],
    )
    def test_folded(self, source: str, folded: str | None) -> None:
        assert _folded(ast.parse(source, mode="eval").body) == folded

    @pytest.mark.parametrize(
        ("text", "built"),
        [
            ("next.apps.W\0", True),
            ("next.\0.E\0", True),
            ("next.pages.\x00001", True),
            ("next.\0.codes", False),
            ("next.\0", False),
            ("\0", False),
        ],
    )
    def test_built_id(self, text: str, *, built: bool) -> None:
        assert bool(_BUILT_ID.search(text)) is built

    def test_a_syntax_error_yields_no_strings(self) -> None:
        assert list(_strings("def (")) == []

    @pytest.mark.skipif(
        not all((_REPO / top).exists() for top in _CHECKED_OUT), reason=_NOT_CHECKED_OUT
    )
    def test_the_source_trees_hold_ids_to_check(self) -> None:
        assert any(_FRAMEWORK_ID.search(text) for _, text in _texts(tests=False))


class TestFrameworkIds:
    """Every framework check id is one `CheckCode` of its area's codes module."""

    def test_only_the_code_builds_a_check_message(self) -> None:
        built = []
        for module, (shown, tree) in _trees().items():
            if module == _BUILDER:
                continue
            bound = _bound(module)
            built.extend(
                f"{shown}:{node.lineno} reaches {found.__name__}, a message class "
                "only CheckCode.emit may build."
                for node, parent, found in _references(tree, bound)
                if isinstance(found, type)
                and (
                    found in _MESSAGE_CLASSES
                    or (found is CheckMessage and _builds(node, parent))
                )
            )
            built.extend(
                f"{shown}:{node.lineno} looks up {node.args[1].value} by name, a "
                "message class only CheckCode.emit may build."
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and len(node.args) > 1
                and isinstance(node.args[1], ast.Constant)
                and node.args[1].value in _LEVEL_NAMES
            )
            built.extend(
                f"{shown}:{node.lineno} builds a CheckCode outside the codes modules "
                "of the framework."
                for node in ast.walk(tree)
                if isinstance(node, ast.Call)
                and _builds_a_code(node, bound)
                and module not in {m.__name__ for m in CODE_MODULES}
            )
        assert not built, "\n".join(built)

    def test_a_message_names_its_own_id_only_through_its_code(self) -> None:
        faults = []
        for module, (shown, tree) in _trees().items():
            bound = _bound(module)
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "emit"
                ):
                    continue
                code = _named(node.func.value, bound)
                if not isinstance(code, CheckCode):
                    continue
                faults.extend(
                    f"{shown}:{inner.lineno} spells {code.id}, the id of its own "
                    "message, rather than taking it from the code."
                    for inner in ast.walk(node)
                    if code.id in (_folded(inner) or "")
                    and isinstance(inner, ast.Constant)
                )
        assert not faults, "\n".join(faults)

    def test_every_code_is_declared_once_in_a_sound_codes_module(self) -> None:
        built = [
            module
            for module, (_, tree) in _trees().items()
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and _builds_a_code(node, _bound(module))
        ]
        assert set(built) >= {module.__name__ for module in CODE_MODULES}
        faults = []
        holders: dict[str, list[str]] = defaultdict(list)
        for module in CODE_MODULES:
            label = _codes_of(module)
            if "." in label or module.__name__ != f"next.{label}.codes":
                faults.append(f"{_where(module)} is no next.<area>.codes module.")
            pattern = re.compile(rf"{re.escape(module.__name__)}\.(\w+)")
            for problem in code_problems(module, f"next.{label}"):
                named = pattern.search(problem)
                faults.append(f"{_where(module, named and named[1])} {problem}")
            codes = declared_codes(module)
            for name, code in codes.items():
                holders[code.id].append(_where(module, name))
            listed = list(getattr(module, "__all__", []))
            if sorted(listed) != sorted(codes):
                faults.append(
                    f"{_where(module, '__all__')} lists {sorted(listed)}, not the "
                    f"constants {sorted(codes)}."
                )
        faults.extend(
            f"{check_id} is declared at {' and '.join(held)}."
            for check_id, held in holders.items()
            if len(held) > 1
        )
        assert not faults, "\n".join(faults)

    def test_every_code_is_imported_by_exactly_one_other_module(self) -> None:
        importers: dict[str, set[str]] = defaultdict(set)
        for module, name, _, kind in statements():
            if kind is Kind.RUNTIME:
                importers[name].add(module)
        faults = []
        for module in CODE_MODULES:
            for name, code in declared_codes(module).items():
                held = sorted(
                    importers[f"{module.__name__}.{name}"] - {module.__name__}
                )
                if len(held) != 1:
                    faults.append(
                        f"{_where(module, name)} declares {code.id} as {name}, which "
                        f"{' and '.join(held) or 'no module'} imports, not one module."
                    )
        assert not faults, "\n".join(faults)

    def test_every_id_in_the_tests_names_a_declared_code(self) -> None:
        faults = _unnamed_ids(tests=True)
        assert not faults, "\n".join(faults)

    @pytest.mark.skipif(
        not all((_REPO / top).exists() for top in _CHECKED_OUT), reason=_NOT_CHECKED_OUT
    )
    def test_every_id_in_the_source_trees_names_a_declared_code(self) -> None:
        faults = _unnamed_ids(tests=False)
        assert not faults, "\n".join(faults)

    @pytest.mark.skipif(not _REFERENCE.is_file(), reason=_NOT_CHECKED_OUT)
    def test_the_reference_page_holds_one_directive_per_codes_module(self) -> None:
        labels = _DIRECTIVE.findall(_REFERENCE.read_text(encoding="utf-8"))
        assert sorted(labels) == sorted(_codes_of(module) for module in CODE_MODULES)
