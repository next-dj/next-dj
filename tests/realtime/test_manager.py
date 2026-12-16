import threading
from unittest.mock import create_autospec

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from next.caches import FRAMEWORK
from next.errors import BackendImportError
from next.realtime import MemoryBroker
from next.realtime.manager import (
    broker_class,
    broker_config,
    broker_manager,
    current_broker,
)
from next.realtime.signals import broker_backend_loaded
from next.testing import SignalRecorder
from tests.support.pools import spied_runs


def test_manager_repeated_get_builds_once_and_signals_once() -> None:
    config = {
        "REALTIME": {
            "BROKER": {
                "BACKEND": "next.realtime.MemoryBroker",
                "OPTIONS": {"QUEUE_SIZE": 7},
            }
        }
    }
    with (
        override_settings(NEXT_FRAMEWORK=config),
        SignalRecorder(broker_backend_loaded) as recorder,
    ):
        broker_manager.reset()
        first = broker_manager.get()
        second = broker_manager.get()
    assert first is second
    assert isinstance(first, MemoryBroker)
    assert first.queue_size == 7
    assert len(recorder.events_for(broker_backend_loaded)) == 1


def test_a_framework_reload_closes_the_broker_and_builds_anew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = broker_manager.get()
    closed: list[object] = []
    monkeypatch.setattr(
        backend,
        "close",
        create_autospec(backend.close, side_effect=lambda: closed.append(backend)),
    )
    FRAMEWORK.move()
    assert closed == [backend]
    rebuilt = broker_manager.get()
    assert isinstance(rebuilt, MemoryBroker)
    assert rebuilt is not backend


async def test_aclose_releases_the_broker_once_from_the_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = broker_manager.get()
    closed: list[object] = []

    async def aclose() -> None:
        closed.append(backend)

    monkeypatch.setattr(backend, "aclose", aclose)
    await broker_manager.aclose()
    await broker_manager.aclose()
    assert closed == [backend]
    assert broker_manager.get() is not backend


async def test_the_current_broker_is_built_on_the_shared_pool_once_and_then_held(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads: list[str] = []
    hops = spied_runs(monkeypatch)

    def loaded(**kwargs: object) -> None:
        threads.append(threading.current_thread().name)

    broker_backend_loaded.connect(loaded, weak=False)
    try:
        first = await current_broker()
        second = await current_broker()
    finally:
        broker_backend_loaded.disconnect(loaded)
    [thread] = threads
    assert first is second is broker_manager.peek()
    assert thread.startswith("next-shared-")
    assert len(hops) == 1


def test_manager_non_mapping_broker_config_raises() -> None:
    with (
        override_settings(NEXT_FRAMEWORK={"REALTIME": {"BROKER": "invalid"}}),
        pytest.raises(ImproperlyConfigured, match="must be a mapping"),
    ):
        broker_config()


def test_manager_unimportable_backend_path_names_the_realtime_key() -> None:
    config = {"REALTIME": {"BROKER": {"BACKEND": "missing.realtime.Backend"}}}
    with (
        override_settings(NEXT_FRAMEWORK=config),
        pytest.raises(BackendImportError, match=r"NEXT_FRAMEWORK\['REALTIME'\]"),
    ):
        broker_manager.get()


def test_the_class_resolves_without_building_a_broker() -> None:
    with SignalRecorder(broker_backend_loaded) as recorder:
        assert broker_manager.backend_class() is MemoryBroker
        assert broker_class({}) is MemoryBroker
    assert broker_manager.peek() is None
    assert recorder.events_for(broker_backend_loaded) == []
