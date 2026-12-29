import hashlib
import json
import re
import time
from collections.abc import Callable
from contextlib import nullcontext
from unittest.mock import patch

import pytest
from django.contrib.sessions.backends.cache import SessionStore
from django.core.cache import caches
from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, override_settings

from next.errors import SettingShapeError
from next.forms.drafts import (
    SESSION_DRAFTS_KEY,
    CacheFormWizardBackend,
    SessionFormWizardBackend,
    WizardDraft,
    decode_draft,
    encode_draft,
    posted_fields,
)
from next.forms.errors import FormStoreError
from tests.support.caches import swallow_errors


def _request():
    request = RequestFactory().post("/wizard/identity/")
    request.session = SessionStore()
    return request


def _draft(*steps: str, of: str = "r") -> WizardDraft:
    draft = WizardDraft(pass_id=of)
    for step in steps:
        draft = draft.with_step(step, {"field": (step,)})
    return draft


class TestWizardDraft:
    """A draft moves one version per stored step and follows only its predecessor."""

    def test_fresh_drafts_name_distinct_runs(self) -> None:
        assert WizardDraft.fresh().pass_id != WizardDraft.fresh().pass_id
        assert WizardDraft.fresh().version == 0

    def test_with_step_moves_the_step_last(self) -> None:
        draft = _draft("a", "b").with_step("a", {"field": ("again",)})
        assert list(draft.steps) == ["b", "a"]
        assert draft.version == 3

    def test_follows(self) -> None:
        first = _draft("a")
        assert first.follows(None) is True
        assert _draft("a", "b").follows(None) is False
        assert _draft("a", "b").follows(first) is True
        assert _draft("a", "b", of="other").follows(first) is False
        assert first.follows(first) is False


class TestCodec:
    """One JSON-safe codec, refusing what it never wrote."""

    def test_round_trip(self) -> None:
        draft = _draft("a", "b")
        encoded = encode_draft(draft)
        assert json.loads(json.dumps(encoded)) == encoded
        assert decode_draft(encoded) == draft

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            {"pass_id": 1, "version": 1, "touched": 0, "steps": {}},
            {"pass_id": "r", "version": True, "touched": 0, "steps": {}},
            {"pass_id": "r", "version": 1, "touched": "0", "steps": {}},
            {"pass_id": "r", "version": 1, "touched": False, "steps": {}},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": []},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": {"a": []}},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": {1: {}}},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": {"a": {"f": "x"}}},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": {"a": {"f": [1]}}},
            {"pass_id": "r", "version": 1, "touched": 0, "steps": {"a": {2: ["x"]}}},
        ],
    )
    def test_misfit_decodes_to_none(self, raw: object) -> None:
        assert decode_draft(raw) is None

    def test_posted_fields_leave_out_framework_fields(self) -> None:
        request = RequestFactory().post(
            "/",
            {
                "name": "Ada",
                "tags": ["a", "b"],
                "csrfmiddlewaretoken": "t",
                "_next_form_origin": "/",
                "_next_form_number": "r",
            },
        )
        assert posted_fields(request) == {"name": ("Ada",), "tags": ("a", "b")}


class TestSessionFormWizardBackend:
    """Drafts in the session, one table per visitor."""

    def test_save_load_clear(self) -> None:
        backend = SessionFormWizardBackend()
        request = _request()
        draft = _draft("a")
        assert backend.save(request, "wiz", draft) is True
        assert backend.load(request, "wiz") == draft
        assert json.dumps(request.session[SESSION_DRAFTS_KEY])
        backend.clear(request, "wiz", "other-run")
        assert backend.load(request, "wiz") == draft
        backend.clear(request, "wiz", draft.pass_id)
        assert backend.load(request, "wiz") is None
        backend.clear(request, "wiz", draft.pass_id)

    def test_a_stale_version_is_refused(self) -> None:
        backend = SessionFormWizardBackend()
        request = _request()
        backend.save(request, "wiz", _draft("a"))
        assert backend.save(request, "wiz", _draft("a")) is False

    def test_a_misfit_entry_is_dropped(self) -> None:
        backend = SessionFormWizardBackend()
        request = _request()
        request.session[SESSION_DRAFTS_KEY] = {"wiz": "junk", 3: {}}
        assert backend.load(request, "wiz") is None
        assert backend.save(request, "other", _draft("b")) is True
        assert set(request.session[SESSION_DRAFTS_KEY]) == {"other"}
        request.session[SESSION_DRAFTS_KEY] = "junk"
        assert backend.load(request, "wiz") is None

    def test_drafts_are_capped_least_recent_first(self) -> None:
        backend = SessionFormWizardBackend({"OPTIONS": {"MAX_DRAFTS": 2}})
        request = _request()
        for storage_id in ("one", "two", "three"):
            backend.save(request, storage_id, _draft("a"))
        assert backend.load(request, "one") is None
        assert backend.load(request, "three") is not None

    def test_abandoned_drafts_are_pruned(self, settings) -> None:
        settings.SESSION_COOKIE_AGE = 60
        backend = SessionFormWizardBackend()
        request = _request()
        backend.save(request, "old", _draft("a"))
        with patch("next.forms.drafts.time.time", return_value=time.time() + 120):
            backend.save(request, "new", WizardDraft(pass_id="n").with_step("a", {}))
        assert backend.load(request, "old") is None

    def test_without_sessions(self) -> None:
        backend = SessionFormWizardBackend()
        request = RequestFactory().post("/")
        assert backend.load(request, "wiz") is None
        with pytest.raises(ImproperlyConfigured, match="requires Django sessions"):
            backend.save(request, "wiz", _draft("a"))

    @pytest.mark.parametrize(
        ("options", "named"),
        [
            pytest.param("garbage", "['OPTIONS'] must be a dict", id="options"),
            pytest.param({"MAX_DRAFTS": 0}, "['MAX_DRAFTS']", id="cap"),
        ],
    )
    def test_a_misfit_option_is_refused(self, options: object, named: str) -> None:
        with pytest.raises(SettingShapeError, match=re.escape(named)):
            SessionFormWizardBackend({"OPTIONS": options})


_CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "drafts-default",
    },
    "alt": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "drafts-alt",
    },
}


def _table_key(request) -> str:
    visitor = request.session.session_key.encode()
    return f"next.wizard.{hashlib.blake2b(visitor, digest_size=16).hexdigest()}"


def _slow_down(
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    seconds: float,
    meanwhile: Callable[[], object] = lambda: None,
) -> None:
    """Have the next call `name` of the cache answer `seconds` later."""
    store = caches["default"]
    real = getattr(store, name)
    clocks = {clock: getattr(time, clock) for clock in ("time", "monotonic")}

    def slow(*args: object, **kwargs: object) -> object:
        answer = real(*args, **kwargs)
        monkeypatch.setattr(store, name, real)
        for clock, now in clocks.items():
            monkeypatch.setattr(time, clock, lambda now=now: now() + seconds)
        meanwhile()
        return answer

    monkeypatch.setattr(store, name, slow)


class TestCacheFormWizardBackend:
    """Drafts in the cache, one table per session written under a held lock."""

    @pytest.fixture(autouse=True)
    def _caches(self):
        with override_settings(CACHES=_CACHES):
            yield

    def test_save_load_clear(self) -> None:
        backend = CacheFormWizardBackend({"OPTIONS": {"CACHE_ALIAS": "alt"}})
        request = _request()
        assert backend.load(request, "wiz") is None
        assert request.session.session_key is None
        draft = _draft("a")
        assert backend.save(request, "wiz", draft) is True
        key = _table_key(request)
        assert request.session.session_key not in key
        assert caches["alt"].get(key) == {"wiz": encode_draft(draft)}
        assert caches["default"].get(key) is None
        assert backend.load(request, "wiz") == draft
        backend.clear(request, "wiz", draft.pass_id)
        assert backend.load(request, "wiz") is None

    def test_a_held_table_refuses_the_write(self) -> None:
        backend = CacheFormWizardBackend()
        request = _request()
        backend.save(request, "wiz", _draft("a"))
        key = f"{_table_key(request)}:lock"
        caches["default"].add(key, value=True)
        try:
            assert backend.save(request, "wiz", _draft("a", "b")) is False
            backend.clear(request, "wiz", "r")
            assert backend.load(request, "wiz") is not None
        finally:
            caches["default"].delete(key)

    @pytest.mark.parametrize(
        ("slow", "written"), [("add", False), ("get", False), ("set", True)]
    )
    def test_a_save_past_its_lock_is_reported_lost(
        self, monkeypatch, slow: str, *, written: bool
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        request.session.create()
        with monkeypatch.context() as patched:
            _slow_down(patched, slow, 11)
            assert backend.save(request, "late", _draft("a")) is False
        assert (backend.load(request, "late") is not None) is written
        assert backend.save(request, "next", _draft("a")) is True

    def test_a_save_past_its_lock_leaves_the_lock_of_the_next(
        self, monkeypatch
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        request.session.create()
        store, lock = caches["default"], f"{_table_key(request)}:lock"
        _slow_down(monkeypatch, "set", 11, lambda: store.add(lock, "another", 10))
        assert backend.save(request, "late", _draft("a")) is False
        assert store.get(lock) == "another"
        assert backend.save(request, "next", _draft("a")) is False

    def test_a_cache_that_swallows_its_errors_raises_at_a_save(
        self, monkeypatch
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        request.session.create()
        swallow_errors(monkeypatch)
        with pytest.raises(FormStoreError, match="'default'"):
            backend.save(request, "wiz", _draft("a"))

    @pytest.mark.parametrize("method", ["GET", "POST"])
    def test_a_cache_that_swallows_its_errors_loses_no_draft_to_a_post(
        self, monkeypatch, method: str
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        request.method = method
        request.session.create()
        assert backend.load(request, "wiz") is None
        swallow_errors(monkeypatch)
        told = pytest.raises(FormStoreError) if method == "POST" else nullcontext()
        with told:
            assert backend.load(request, "wiz") is None

    def test_one_read_that_fails_unseen_loses_no_draft(self, monkeypatch) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        draft = _draft("a")
        assert backend.save(request, "one", draft) is True
        store, table = caches["default"], _table_key(request)
        lost, get = [], store.get

        def read(key: str) -> object:
            if key == table and not lost:
                lost.append(key)
                return None
            return get(key)

        monkeypatch.setattr(store, "get", read)
        assert backend.load(request, "one") == draft
        lost.clear()
        assert backend.save(request, "two", _draft("b")) is True
        assert backend.load(request, "one") == draft

    def test_a_clear_leaves_a_pass_that_started_ahead_of_its_lock(
        self, monkeypatch
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        old, newer = _draft("a"), _draft("a", of="newer")
        assert backend.save(request, "wiz", old) is True
        store, table = caches["default"], _table_key(request)
        add = store.add

        def overtaken(*args: object) -> bool:
            store.set(table, {"wiz": encode_draft(newer)}, 60)
            return add(*args)

        monkeypatch.setattr(store, "add", overtaken)
        backend.clear(request, "wiz", old.pass_id)
        assert backend.load(request, "wiz") == newer

    @pytest.mark.parametrize("holders", [1, 2], ids=["once", "twice"])
    def test_a_table_freed_while_it_is_asked_for_is_taken(
        self, monkeypatch, holders: int
    ) -> None:
        backend, request = CacheFormWizardBackend(), _request()
        request.session.create()
        store = caches["default"]
        answers, add = iter([False] * holders), store.add
        monkeypatch.setattr(
            store, "add", lambda *args: next(answers, True) and add(*args)
        )
        assert backend.save(request, "wiz", _draft("a")) is True

    def test_timeout(self, settings) -> None:
        settings.SESSION_COOKIE_AGE = 1234
        assert CacheFormWizardBackend()._max_age() == 1234
        assert CacheFormWizardBackend({"OPTIONS": {"TIMEOUT": None}})._max_age() is None
        backend = CacheFormWizardBackend({"OPTIONS": {"TIMEOUT": 321}})
        request = _request()
        with patch.object(caches["default"], "set") as cache_set:
            backend.save(request, "wiz", _draft("a"))
        assert cache_set.call_args.args[2] == 321

    def test_no_timeout_keeps_every_draft(self) -> None:
        backend = CacheFormWizardBackend({"OPTIONS": {"TIMEOUT": None}})
        request = _request()
        old = WizardDraft(pass_id="o", version=0).with_step("a", {})
        backend.save(request, "old", old)
        with patch("next.forms.drafts.time.time", return_value=time.time() + 10**9):
            backend.save(request, "new", WizardDraft(pass_id="n").with_step("a", {}))
        assert backend.load(request, "old") == old

    def test_without_sessions(self) -> None:
        backend = CacheFormWizardBackend()
        request = RequestFactory().post("/")
        assert backend.load(request, "wiz") is None
        with pytest.raises(ImproperlyConfigured, match="requires Django sessions"):
            backend.save(request, "wiz", _draft("a"))

    @pytest.mark.parametrize(
        ("options", "named"),
        [
            pytest.param({"CACHE_ALIAS": ""}, "['CACHE_ALIAS']", id="alias"),
            pytest.param({"TIMEOUT": "30"}, "['TIMEOUT']", id="timeout"),
            pytest.param({"TIMEOUT": True}, "['TIMEOUT']", id="bool-timeout"),
            pytest.param({"MAX_DRAFTS": "2"}, "['MAX_DRAFTS']", id="cap"),
        ],
    )
    def test_a_misfit_option_is_refused(self, options: object, named: str) -> None:
        with pytest.raises(SettingShapeError, match=re.escape(named)):
            CacheFormWizardBackend({"OPTIONS": options})

    def test_no_config_reads_the_defaults(self) -> None:
        backend = CacheFormWizardBackend()
        assert (backend.cache_alias, backend.max_drafts) == ("default", 8)
