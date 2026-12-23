import pytest
from django.core.signals import setting_changed

from next.realtime.pool import handler_pool
from tests.support.leaks import leaked, snapshot
from tests.support.state import Rule, Unit, framework_state, scan


# Process state on an older idiom, each with why it may stay. The list only shrinks.
KNOWN: dict[tuple[str, str], str] = {
    ("next/caches.py", "_SOURCES"): "the registry of sources itself",
    ("next/caches.py", "PageCache._instances"): "the caches a page count rebounds",
    ("next/pages/graph/variables.py", "_registry"): "accessors registered at import",
    ("next/pages/loaders.py", "_FAILED_PATHS"): "page loads, stamped by mtime",
    ("next/pages/loaders.py", "_stamps"): "page loads, stamped by mtime",
    ("next/pages/loaders.py", "_generation"): "the counter page memos compare",
    ("next/server/watcher.py", "_registered_extra_watch_specs"): "watch registry",
    ("next/assets/inject.py", "_NO_PARTS"): "a shared empty value nothing writes",
}

_ADVICE = (
    "New process state builds on next.caches and names its sources, so a move drops "
    "it. See docs/content/internals/overview.rst."
)


def report(units: list[Unit], known: dict[tuple[str, str], str]) -> list[str]:
    """Name every new unit and every known exception that no longer occurs."""
    seen = {unit.key for unit in units}
    new = [unit.describe() for unit in units if unit.key not in known]
    gone = [
        f"{key} no longer occurs, so delete it from KNOWN in tests/test_state.py."
        for key in sorted(known.keys() - seen)
    ]
    return [*new, *([_ADVICE] if new else []), *gone]


class TestFrameworkState:
    """Every unit of process state in `next/` is a primitive or a known exception."""

    def test_no_state_escapes_the_primitives(self) -> None:
        lines = report(framework_state(), KNOWN)
        assert not lines, "\n".join(lines)


def _rules(source: str) -> list[tuple[str, Rule]]:
    return [(unit.name, unit.rule) for unit in scan("next/x.py", source)]


class TestScan:
    """The scan sees each idiom of process state and passes each primitive."""

    @pytest.mark.parametrize(
        "decorator", ["@functools.cache", "@lru_cache(maxsize=8)", "@cache"]
    )
    def test_a_bare_functools_cache_is_named(self, decorator) -> None:
        source = f"{decorator}\ndef build():\n    return 1\n"
        assert _rules(source) == [("build", Rule.FUNCTOOLS)]

    @pytest.mark.parametrize(
        "decorator", ["@memo(SETTINGS)", "@pure_cache()", "@pure_cache(64)"]
    )
    def test_a_primitive_decorator_passes(self, decorator) -> None:
        assert _rules(f"{decorator}\ndef build():\n    return 1\n") == []

    def test_a_cache_names_its_sources(self) -> None:
        source = "a = BoundedCache()\nb = PageCache(depends=())\nc = LruCache(8)\n"
        assert _rules(source) == [("a", Rule.UNDECLARED), ("c", Rule.UNDECLARED)]

    @pytest.mark.parametrize(
        "call", ["Memo()", "KeyedMemo()", "Lazy(build)", "PerThread(build)"]
    )
    def test_a_memo_names_its_sources(self, call) -> None:
        assert _rules(f"held = {call}\n") == [("held", Rule.UNDECLARED)]

    @pytest.mark.parametrize(
        "call",
        [
            "Memo(depends=(SETTINGS,))",
            "KeyedMemo(depends=())",
            "Lazy(b, depends=())",
            "PerThread(b, depends=(FORK,))",
        ],
    )
    def test_a_memo_that_names_its_sources_passes(self, call) -> None:
        assert _rules(f"held = {call}\n") == []

    @pytest.mark.parametrize(
        "source",
        [
            "import itertools\n_draws = itertools.count(1)\n",
            "from itertools import count\n_draws = count(-1, -1)\n",
            "from itertools import count as tick\n_draws = tick()\n",
        ],
    )
    def test_a_module_level_counter_is_named(self, source) -> None:
        assert _rules(source) == [("_draws", Rule.COUNTER)]

    @pytest.mark.parametrize(
        "source",
        [
            "from itertools import count\ndef serial():\n    draws = count()\n",
            "from next.conf.validators import count\n_SIZE = count(0)\n",
            "_SIZE = rules.count(0)\n",
        ],
    )
    def test_a_count_that_holds_no_process_state_passes(self, source) -> None:
        assert _rules(source) == []

    def test_a_container_counts_once_the_module_writes_it(self) -> None:
        source = (
            "TABLE = {'a': 1}\nseen = set()\nheld: dict[str, int] = {}\n"
            "class Owner:\n    items = []\n"
            "def note(key):\n    seen.add(key)\n    held[key] = 1\n"
            "    Owner.items.append(key)\n"
        )
        assert _rules(source) == [
            ("seen", Rule.CONTAINER),
            ("held", Rule.CONTAINER),
            ("Owner.items", Rule.CONTAINER),
        ]

    def test_a_weak_keyed_container_the_module_writes_is_named(self) -> None:
        source = "held = WeakKeyDictionary()\ndef note(key):\n    held[key] = 1\n"
        assert _rules(source) == [("held", Rule.CONTAINER)]

    def test_a_weak_cache_names_its_sources(self) -> None:
        assert _rules("a = WeakCache()\nb = WeakCache(depends=())\n") == [
            ("a", Rule.UNDECLARED)
        ]

    @pytest.mark.parametrize(
        ("source", "name"),
        [
            ("_held = functools.lru_cache(maxsize=8)(build)\n", "build"),
            ("from functools import cache\n_held = cache()(build)\n", "build"),
            ("_held = lru_cache(8)()\n", "lru_cache(8)()"),
        ],
    )
    def test_a_functools_cache_wrapped_by_a_call_is_named(self, source, name) -> None:
        assert _rules(source) == [(name, Rule.FUNCTOOLS)]

    def test_a_primitive_wrapped_by_a_call_passes(self) -> None:
        assert _rules("_held = pure_cache(8)(build)\n") == []

    @pytest.mark.parametrize(
        "source",
        [
            "import threading\n_lock = threading.Lock()\n",
            (
                "import threading\nclass Held:\n    def __init__(self):\n"
                "        self._lock = threading.RLock()\n"
            ),
            "from threading import Lock\n_lock = Lock()\n",
            "from threading import RLock as Reentrant\n_lock = Reentrant()\n",
        ],
    )
    def test_a_raw_lock_is_named(self, source) -> None:
        assert [rule for _name, rule in _rules(source)] == [Rule.LOCK]

    @pytest.mark.parametrize(
        "source",
        [
            "_lock = lock()\n_reentrant = rlock()\n",
            "_lock = rules.Lock()\n",
            "from next.x import Lock\n_lock = Lock()\n",
            "class Held:\n    def __init__(self):\n        self._lock = brief_lock()\n",
        ],
    )
    def test_a_lock_that_suits_its_owner_passes(self, source) -> None:
        assert _rules(source) == []

    @pytest.mark.parametrize(
        ("source", "name"),
        [
            ("_lock = brief_lock()\n", "_lock"),
            ("_lock = caches.brief_rlock()\n", "_lock"),
            ("class Held:\n    lock = brief_lock()\n", "Held.lock"),
        ],
    )
    def test_a_brief_lock_the_process_keeps_is_named(self, source, name) -> None:
        assert _rules(source) == [(name, Rule.BRIEF)]

    def test_the_primitives_build_on_raw_parts(self) -> None:
        source = (
            "import threading\n_lock = threading.Lock()\n"
            "_held = functools.lru_cache(maxsize=8)(build)\n"
        )
        assert scan("next/caches.py", source) == []

    def test_a_reset_attached_to_a_source_declares_what_it_reaches(self) -> None:
        source = (
            "held = {}\nlater = []\n"
            "def note(key):\n    held[key] = 1\n    later.append(key)\n"
            "def _drop():\n    held.clear()\n"
            "def forget():\n    _drop()\n"
            "SETTINGS.attach(forget)\n"
        )
        assert _rules(source) == [("later", Rule.CONTAINER)]

    def test_an_attached_method_declares_its_object(self) -> None:
        source = (
            "class _Held:\n    def __init__(self):\n        self.value = None\n"
            "    def forget(self):\n        self.value = None\n"
            "_held = _Held()\nFORK.attach(_held.forget)\n"
        )
        assert _rules(source) == []

    def test_a_private_holder_the_module_writes_is_named(self) -> None:
        source = (
            "class _Held:\n    def __init__(self):\n        self.value = None\n"
            "@dataclass(frozen=True)\nclass _Fixed:\n    value: int = 0\n"
            "class Public:\n    def set(self):\n        self.value = 1\n"
            "_held = _Held()\n_fixed = _Fixed()\nshared = Public()\n"
            "def put():\n    _held.value = 1\n"
        )
        assert _rules(source) == [("_held", Rule.HOLDER)]

    def test_a_holder_that_writes_itself_is_named(self) -> None:
        source = (
            "class _Held:\n    def set(self, value):\n        self.value = value\n"
            "_held = _Held()\n"
        )
        assert _rules(source) == [("_held", Rule.HOLDER)]

    @pytest.mark.parametrize(
        "source",
        [
            "import threading\n_local = threading.local()\n",
            "from threading import local\n_local = local()\n",
            "from threading import local as per_thread\n_local = per_thread()\n",
            (
                "import threading\nclass _Base(threading.local):\n    pass\n"
                "class _Held(_Base):\n    pass\n_local = _Held()\n"
            ),
            "from threading import local\nclass Own(local):\n    pass\n_local = Own()\n",
        ],
    )
    def test_a_module_level_thread_local_is_named(self, source) -> None:
        assert _rules(source) == [("_local", Rule.LOCAL)]

    @pytest.mark.parametrize(
        "source",
        [
            "import threading\ndef held():\n    return threading.local()\n",
            "_local = rules.local()\n",
            "from next.x import local\n_local = local()\n",
            "class _Held(Base):\n    pass\n_local = _Held()\n",
        ],
    )
    def test_a_local_that_holds_no_thread_state_passes(self, source) -> None:
        assert _rules(source) == []

    def test_a_bare_vars_view_and_a_global_are_named(self) -> None:
        source = "_view = vars(owner)\ndef bump():\n    global count\n    count = 1\n"
        assert _rules(source) == [("_view", Rule.VARS), ("count", Rule.GLOBAL)]

    def test_state_inside_if_and_try_counts(self) -> None:
        source = (
            "if flag:\n    a = []\nelse:\n    b = []\n"
            "try:\n    c = []\nexcept ImportError:\n    d = []\nelse:\n    e = []\n"
            "finally:\n    f = []\n"
            "def fill():\n    for item in (a, b, c, d, e, f):\n        item.append(1)\n"
            "    a.append(1)\n    b.append(1)\n    c.append(1)\n    d.append(1)\n"
            "    e.append(1)\n    f.append(1)\n"
        )
        assert [name for name, _rule in _rules(source)] == list("abcdef")


class TestReport:
    """A failure names the file, the line and what to do, and stale exceptions."""

    def test_a_new_unit_names_file_line_and_advice(self) -> None:
        unit = Unit("next/x.py", 3, "_held", Rule.CONTAINER)
        lines = report([unit], {})
        assert lines[0].startswith("next/x.py:3 `_held` is a module-level container")
        assert lines[1] == _ADVICE

    def test_a_vanished_exception_is_reported(self) -> None:
        key = ("next/x.py", "_held")
        assert report([], {key: "why"}) == [
            f"{key} no longer occurs, so delete it from KNOWN in tests/test_state.py."
        ]


class TestLeakGuard:
    """The leak guard names a test that unwires a source or holds a pool thread."""

    def test_a_disconnected_settings_receiver_is_named(self) -> None:
        uid = "next.conf.settings.reload_on_setting_changed"
        before = snapshot()
        # Restored as a list, since connecting again would move it behind the others.
        held = list(setting_changed.receivers)
        setting_changed.disconnect(dispatch_uid=uid)
        try:
            found = leaked(before, snapshot())
        finally:
            setting_changed.receivers = held
            setting_changed.sender_receivers_cache.clear()
        assert found == [f"the {uid} receiver of setting_changed"]
        assert leaked(before, snapshot()) == []

    async def test_a_held_handler_thread_is_named(self) -> None:
        before = snapshot()
        thread = await handler_pool.claim()
        try:
            found = leaked(before, snapshot())
        finally:
            thread.give()
        assert found == ["next.realtime.pool.handler_pool.busy"]
        assert leaked(before, snapshot()) == []
