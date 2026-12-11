from __future__ import annotations

import zlib
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from next.caches import FRAMEWORK, ROUTES, SETTINGS
from next.components.registry import ComponentRegistry
from next.forms.backends import ActionRegistration, RegistryFormActionBackend
from tests.benchmarks.factories import (
    build_component_info_list,
    noop_form_handler,
    stand_in_rows as rows_standing_in,
    stand_in_scope as scope_standing_in,
)


if TYPE_CHECKING:
    from collections.abc import Iterator


_BENCH_ROOT = Path(__file__).parent


def pytest_addoption(parser):
    parser.addoption(
        "--bench-shard",
        default=None,
        help="Run shard K/N of the bench files, each placed by a hash of its path.",
    )


def _shard(config) -> tuple[int, int] | None:
    """Return the shard `--bench-shard` asks for as (index, count), None for all."""
    raw = config.getoption("--bench-shard")
    if raw is None:
        return None
    index, _, count = raw.partition("/")
    if not (index.isdigit() and count.isdigit() and 1 <= int(index) <= int(count)):
        msg = f"--bench-shard takes K/N with 1 <= K <= N, got {raw!r}"
        raise pytest.UsageError(msg)
    return int(index) - 1, int(count)


def _placed(path: Path, count: int) -> int:
    """Return the shard of a bench file, the same whatever other files exist."""
    return zlib.crc32(path.relative_to(_BENCH_ROOT).as_posix().encode()) % count


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.path.is_relative_to(_BENCH_ROOT):
            item.add_marker(pytest.mark.perf)
    shard = _shard(config)
    if shard is None:
        return
    index, count = shard
    kept = []
    dropped = []
    for item in items:
        inside = item.path.is_relative_to(_BENCH_ROOT)
        ours = inside and _placed(item.path, count) == index
        (kept if ours else dropped).append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = kept


@pytest.fixture(scope="module", autouse=True)
def _cold_framework_state() -> None:
    """Start every bench module on cold framework caches, whatever ran before it."""
    for source in (SETTINGS, FRAMEWORK, ROUTES):
        source.move()


@pytest.fixture()
def populated_form_backend() -> RegistryFormActionBackend:
    """``RegistryFormActionBackend`` pre-loaded with 100 registered actions."""
    backend = RegistryFormActionBackend()
    for i in range(100):
        backend.register_action(
            ActionRegistration(
                name=f"act_{i}",
                file_path=__file__,
                scope="shared",
                handler=noop_form_handler,
                public=True,
            )
        )
    return backend


@pytest.fixture()
def populated_component_registry(tmp_path: Path) -> tuple[ComponentRegistry, Path]:
    """``ComponentRegistry`` with 500 components rooted at ``tmp_path``."""
    registry = ComponentRegistry()
    registry.mark_as_root(tmp_path)
    registry.register_many(build_component_info_list(tmp_path, 500))
    return registry, tmp_path


@pytest.fixture()
def stand_in_rows() -> Iterator[None]:
    """Answer every `Group` lookup from memory, never reaching the database."""
    with rows_standing_in():
        yield


@pytest.fixture()
def stand_in_scope() -> Iterator[None]:
    """Answer every `Group` lookup from memory and bind the `scope` dependency."""
    with scope_standing_in():
        yield
