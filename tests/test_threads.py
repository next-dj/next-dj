import ast

import pytest

from tests.support.imports import module_files, package_root


# Each module that starts a thread, and how that thread treats its database links.
THREADS: dict[str, str] = {
    "next/bridge/workers.py": "the worker pools, checking connections around a call",
    "next/bridge/loop.py": "the background event loop, which runs no sync call",
    "next/bridge/hops.py": "the asgiref probe of the system check, no database",
    "next/defer/executors/pool.py": "the defer lanes, checking connections per task",
    "next/realtime/roster.py": "the presence schedule, checking them per publish",
    "next/server/autoreload.py": "the file watcher, which opens no connection",
}

_BORROWING = frozenset({"to_thread", "run_in_executor", "sync_to_async", "SyncToAsync"})

_ADVICE = (
    "The framework runs blocking work on threads of its own, which close the database "
    "links their calls open. Use next.bridge.workers.shared_pool or a WorkerPool."
)


def _aliases(tree: ast.Module) -> dict[str, str]:
    """Map each local name of a guarded callable or of `Thread` to its own name."""
    names = {name: name for name in (*_BORROWING, "Thread", "partial")}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(
                (item.asname or item.name, item.name)
                for item in node.names
                if item.name in names
            )
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Attribute):
            if node.value.attr in _BORROWING:
                names.update(
                    (target.id, node.value.attr)
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
        elif isinstance(node, ast.ClassDef):
            bases = {_name(base, names) for base in node.bases}
            if "SyncToAsync" in bases:
                names[node.name] = "SyncToAsync"
    return names


def _name(node: ast.expr, names: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _argument(call: ast.Call, name: str, position: int | None) -> ast.expr | None:
    found = next((item.value for item in call.keywords if item.arg == name), None)
    if found is None and position is not None and len(call.args) > position:
        return call.args[position]
    return found


def _is_none(node: ast.expr | None) -> bool:
    return node is None or (isinstance(node, ast.Constant) and node.value is None)


def _unpinned(call: ast.Call, *, positional: bool) -> bool:
    """Tell whether an asgiref hop leaves the thread sensitivity and the executor open."""
    sensitive = _argument(call, "thread_sensitive", 1 if positional else None)
    if sensitive is None:
        return False
    pinned = isinstance(sensitive, ast.Constant) and sensitive.value is True
    executor = _argument(call, "executor", 2 if positional else None)
    return not pinned and _is_none(executor)


def _borrows(call: ast.Call, names: dict[str, str]) -> bool:
    """Tell whether `call` hands work to the default executor of the running loop."""
    called = _name(call.func, names)
    if called == "partial" and call.args:
        inner = ast.Call(func=call.args[0], args=call.args[1:], keywords=call.keywords)
        return _borrows(inner, names)
    if called == "to_thread":
        return True
    if called == "run_in_executor":
        return _is_none(_argument(call, "executor", 0))
    if called in {"sync_to_async", "SyncToAsync"}:
        return _unpinned(call, positional=called == "SyncToAsync")
    return False


def scan(file: str, source: str) -> list[str]:
    """Name every call of one module that runs on a default executor."""
    tree = ast.parse(source)
    names = _aliases(tree)
    return [
        f"{file}:{node.lineno} {ast.unparse(node.func)}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _borrows(node, names)
    ]


def starts_threads(source: str) -> bool:
    """Tell whether a module builds a `threading.Thread` of its own."""
    tree = ast.parse(source)
    names = _aliases(tree)
    return any(
        isinstance(node, ast.Call) and _name(node.func, names) == "Thread"
        for node in ast.walk(tree)
    )


def _framework_sources() -> dict[str, str]:
    root = package_root().parent
    return {
        file.relative_to(root).as_posix(): file.read_text(encoding="utf-8")
        for file in module_files().values()
    }


def test_no_framework_call_runs_on_a_default_executor() -> None:
    found = [
        line
        for file, source in _framework_sources().items()
        for line in scan(file, source)
    ]
    assert not found, "\n".join([*found, _ADVICE])


def test_only_the_listed_modules_start_a_thread() -> None:
    starting = {
        file for file, source in _framework_sources().items() if starts_threads(source)
    }
    unlisted = sorted(starting - THREADS.keys())
    gone = sorted(THREADS.keys() - starting)
    assert (unlisted, gone) == ([], []), (
        "List a new thread in THREADS with how it treats database connections, and "
        "delete an entry whose module no longer starts one."
    )


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("await asyncio.to_thread(work)\n", id="to-thread"),
        pytest.param("from asyncio import to_thread\nto_thread(work)\n", id="imported"),
        pytest.param("from asyncio import to_thread as off\noff(work)\n", id="alias"),
        pytest.param("loop.run_in_executor(None, work)\n", id="run-in-executor"),
        pytest.param("loop.run_in_executor(executor=None, func=w)\n", id="keyword"),
        pytest.param("run = loop.run_in_executor\nrun(None, work)\n", id="bound"),
        pytest.param("sync_to_async(work, thread_sensitive=False)\n", id="unpinned"),
        pytest.param(
            "sync_to_async(work, thread_sensitive=False, executor=None)\n",
            id="executor-none",
        ),
        pytest.param("sync_to_async(work, thread_sensitive=flag)\n", id="variable"),
        pytest.param("SyncToAsync(work, thread_sensitive=False)\n", id="class"),
        pytest.param("SyncToAsync(work, False)\n", id="positional"),
        pytest.param(
            "partial(sync_to_async, thread_sensitive=False)(work)\n", id="partial"
        ),
        pytest.param(
            "class Hop(SyncToAsync):\n    pass\nHop(work, thread_sensitive=False)\n",
            id="subclass",
        ),
        pytest.param(
            "@sync_to_async(thread_sensitive=False)\ndef work(): pass\n", id="decorator"
        ),
    ],
)
def test_a_call_on_a_default_executor_is_named(source: str) -> None:
    assert len(scan("next/x.py", source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("loop.run_in_executor(pool, work)\n", id="own-executor"),
        pytest.param("sync_to_async(work)\n", id="thread-sensitive"),
        pytest.param("sync_to_async(work, thread_sensitive=True)\n", id="sensitive"),
        pytest.param(
            "SyncToAsync(work, thread_sensitive=False, executor=pool)\n", id="pinned"
        ),
        pytest.param("SyncToAsync(work, False, pool)\n", id="positional-pinned"),
        pytest.param("await shared_pool.offload(work)\n", id="shared-pool"),
    ],
)
def test_a_call_on_an_owned_thread_passes(source: str) -> None:
    assert scan("next/x.py", source) == []


@pytest.mark.parametrize(
    ("source", "starts"),
    [
        pytest.param("threading.Thread(target=run)\n", True, id="attribute"),
        pytest.param("from threading import Thread\nThread()\n", True, id="imported"),
        pytest.param("from threading import Thread as T\nT()\n", True, id="alias"),
        pytest.param("threading.Event()\n", False, id="other"),
    ],
)
def test_a_thread_of_its_own_is_seen(source: str, *, starts: bool) -> None:
    assert starts_threads(source) is starts
