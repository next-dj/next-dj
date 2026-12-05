import ast
import functools
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from types import ModuleType

import pytest

from next.apps.areas import CODE_MODULES
from next.checks import declared_codes
from next.testing import code_problems
from tests.support.imports import module_files, package_root, statements


_REPO = Path(__file__).resolve().parents[2]
_TESTS = ("tests",)
_SOURCE = ("next", "docs/content", "examples", "README.md")
_REFERENCE = _REPO / "docs/content/ref/system-checks.rst"
_NOT_CHECKED_OUT = "the documentation is not checked out"
_DIRECTIVE = re.compile(r"^\.\. check-codes:: (\S+)\s*$", re.MULTILINE)
_LEVELS = ("Error", "Warning", "Info", "Debug", "Critical", "CheckMessage")
_MESSAGES = frozenset(
    f"{source}.{name}"
    for source in ("django.core.checks", "django.core.checks.messages")
    for name in _LEVELS
)
_BUILDER = "next.checks.codes"
_CODE_CLASS = frozenset({"next.checks.CheckCode", "next.checks.codes.CheckCode"})
_FRAMEWORK_ID = re.compile(
    r"(?<![\w.])next(?:\\{1,2})?\.((?:[a-z][a-z0-9_]*(?:\\{1,2})?\.)+[CDEIW][0-9]{3})(?![0-9])"
)
_FLAT_ID = re.compile(r"(?<![\w.])next(?:\\{1,2})?\.[CDEIW][0-9]{3}(?![0-9])")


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


def _resolved(func: ast.expr, bound: dict[str, str]) -> str | None:
    """Return the full dotted name a called name or attribute chain resolves to."""
    parts = []
    while isinstance(func, ast.Attribute):
        parts.append(func.attr)
        func = func.value
    if not isinstance(func, ast.Name) or func.id not in bound:
        return None
    return ".".join([bound[func.id], *reversed(parts)])


def _calls(names: frozenset[str]) -> list[tuple[str, str, int, str]]:
    """Return module, path, line and target of each call that resolves into `names`."""
    found = []
    for module, (shown, tree) in _trees().items():
        bound = _bindings(tree, module)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                target = _resolved(node.func, bound)
                if target in names:
                    found.append((module, shown, node.lineno, target))
    return found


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
def _texts(tops: tuple[str, ...]) -> tuple[tuple[str, str], ...]:
    """Return the path and text of every tracked or new text file under `tops`."""
    found = []
    for name in _listed():
        if not any(name == top or name.startswith(f"{top}/") for top in tops):
            continue
        file = _REPO / name
        if not file.is_file():
            continue
        data = file.read_bytes()
        if b"\0" in data:
            continue
        found.append((name, data.decode("utf-8", errors="replace")))
    return tuple(found)


def _unnamed_ids(tops: tuple[str, ...]) -> list[str]:
    """Describe every id under `tops` that names no live code."""
    texts = _texts(tops)
    assert texts
    declared = {
        code.id for module in CODE_MODULES for code in declared_codes(module).values()
    }
    retired = {
        check_id
        for module in CODE_MODULES
        for check_id in getattr(module, "RETIRED", frozenset())
    }
    faults = []
    for name, text in texts:
        for match in _FRAMEWORK_ID.finditer(text):
            check_id = "next." + match[1].replace("\\", "")
            if check_id not in declared or check_id in retired:
                line = _line_of(text, match.start())
                faults.append(f"{name}:{line} names {check_id}, no live code.")
        faults.extend(
            f"{name}:{_line_of(text, match.start())} holds {match[0]}, an id of "
            "the retired flat form."
            for match in _FLAT_ID.finditer(text)
        )
    return faults


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


class TestIdPatterns:
    """The guard patterns find an id in every spelling prose gives it, and only an id."""

    @pytest.mark.parametrize(
        ("text", "found"),
        [
            ("next.pages.E001", "pages.E001"),
            ("next\\.pages\\.E001", "pages\\.E001"),
            ("next\\\\.pages\\\\.E001", "pages\\\\.E001"),
            ("(next.seo" + ".sitemaps.W002)", "seo.sitemaps.W002"),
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
        [("next" + ".E218", True), ("next" + "\\.W062", True), ("next.E2180", False)],
    )
    def test_flat_id(self, text: str, *, found: bool) -> None:
        assert bool(_FLAT_ID.search(text)) is found

    @pytest.mark.skipif(
        not all((_REPO / top).exists() for top in _SOURCE), reason=_NOT_CHECKED_OUT
    )
    def test_the_source_trees_hold_ids_to_check(self) -> None:
        assert any(_FRAMEWORK_ID.search(text) for _, text in _texts(_SOURCE))


class TestFrameworkIds:
    """Every framework check id is one `CheckCode` of its area's codes module."""

    def test_only_the_code_builds_a_check_message(self) -> None:
        built = [
            f"{shown}:{line} builds {target}, which only CheckCode.emit may build."
            for module, shown, line, target in _calls(_MESSAGES)
            if module != _BUILDER
        ]
        assert not built, "\n".join(built)

    def test_every_code_is_declared_once_in_a_sound_codes_module(self) -> None:
        catalogued = {module.__name__ for module in CODE_MODULES}
        constructions = _calls(_CODE_CLASS)
        assert constructions
        faults = [
            f"{shown}:{line} builds a CheckCode outside the codes modules of the "
            "framework."
            for module, shown, line, _ in constructions
            if module not in catalogued
        ]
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
        for module, name, _, _ in statements():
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
        faults = _unnamed_ids(_TESTS)
        assert not faults, "\n".join(faults)

    @pytest.mark.skipif(
        not all((_REPO / top).exists() for top in _SOURCE), reason=_NOT_CHECKED_OUT
    )
    def test_every_id_in_the_source_trees_names_a_declared_code(self) -> None:
        faults = _unnamed_ids(_SOURCE)
        assert not faults, "\n".join(faults)

    @pytest.mark.skipif(not _REFERENCE.is_file(), reason=_NOT_CHECKED_OUT)
    def test_the_reference_page_holds_one_directive_per_codes_module(self) -> None:
        labels = _DIRECTIVE.findall(_REFERENCE.read_text(encoding="utf-8"))
        assert sorted(labels) == sorted(_codes_of(module) for module in CODE_MODULES)
