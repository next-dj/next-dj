from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import ClassVar
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.cache.backends.dummy import DummyCache
from django.core.cache.backends.filebased import FileBasedCache
from django.core.cache.backends.locmem import LocMemCache
from django.core.checks.registry import registry
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings

from next.checks.common import CacheFault, cache_ceiling, cache_fault
from next.forms.checks import caches as cache_checks, check_form_caches
from next.forms.checks.caches import check_form_claim_room, check_form_claims
from next.forms.drafts import CacheFormWizardBackend
from next.forms.signals import wizard_backend_loaded
from next.testing import capture_signals, override_next_settings
from tests.support import check_ids


class ProjectDummy(DummyCache):
    """A cache of a project that keeps nothing."""


class ProjectMemory(LocMemCache):
    """A cache of a project that lives in one process."""


class AtomicFiles(FileBasedCache):
    """A file cache of a project whose `add` is one step."""

    def add(self, key, value, *args, **kwargs) -> bool:
        return super().add(key, value, *args, **kwargs)


class OwnAlias(CacheFormWizardBackend):
    """A wizard backend of a project that names its cache by itself."""

    own: ClassVar[str] = "default"

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Take the options of the base and the alias of the class."""
        super().__init__(config)
        self.cache_alias = self.own


class Unbuilt(CacheFormWizardBackend):
    """A wizard backend of a project whose construction fails."""

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Refuse any options."""
        raise ImproperlyConfigured(config)


class Nameless(CacheFormWizardBackend):
    """A wizard backend of a project that keeps no alias."""

    def __init__(self, config: Mapping[str, object] | None = None) -> None:
        """Take the options of the base and drop its alias."""
        super().__init__(config)
        del self.cache_alias


_DJANGO = "django.core.cache.backends"
_HERE = "tests.forms.checks.test_caches"
_REDIS = f"{_DJANGO}.redis.RedisCache"
_WIZARD = "next.forms.CacheFormWizardBackend"
_RUN = "next.forms.CacheFormRunBackend"


def _run_entry(**options: object) -> dict[str, object]:
    return {"BACKEND": _RUN, "OPTIONS": options}


@contextmanager
def _caches(backend: object) -> Iterator[None]:
    """Configure the alias `claims` with `backend` beside the ones of the suite."""
    with override_settings(CACHES={**settings.CACHES, "claims": {"BACKEND": backend}}):
        yield


@contextmanager
def _claims_in(alias: str) -> Iterator[None]:
    with override_next_settings(FORM_RUN_BACKEND=_run_entry(CACHE_ALIAS=alias)):
        yield


@contextmanager
def _drafts_in(alias: str) -> Iterator[None]:
    entry = {"BACKEND": _WIZARD, "OPTIONS": {"CACHE_ALIAS": alias}}
    with (
        override_settings(CACHES={**settings.CACHES, "shared": {"BACKEND": _REDIS}}),
        override_next_settings(
            FORM_RUN_BACKEND=_run_entry(CACHE_ALIAS="shared"), FORM_WIZARD_BACKEND=entry
        ),
    ):
        yield


class TestCacheFault:
    """`cache_fault` names what keeps a cache from claiming a key for every process."""

    @pytest.mark.parametrize(
        ("backend", "expected"),
        [
            (f"{_DJANGO}.dummy.DummyCache", CacheFault.DUMMY),
            (f"{_HERE}.ProjectDummy", CacheFault.DUMMY),
            (f"{_DJANGO}.locmem.LocMemCache", CacheFault.PROCESS_LOCAL),
            (f"{_HERE}.ProjectMemory", CacheFault.PROCESS_LOCAL),
            (f"{_DJANGO}.filebased.FileBasedCache", CacheFault.TWO_STEP_ADD),
            (f"{_HERE}.AtomicFiles", None),
            (f"{_DJANGO}.db.DatabaseCache", None),
            (_REDIS, None),
            ("no.such.Cache", None),
            (f"{_HERE}._caches", None),
            (None, None),
        ],
    )
    def test_the_backend_of_an_alias(
        self, backend: object, expected: CacheFault | None
    ) -> None:
        with _caches(backend):
            assert cache_fault("claims") is expected

    @pytest.mark.parametrize("entry", ["absent", None, "redis://"])
    def test_an_alias_without_an_entry_is_missing(self, entry: object) -> None:
        configured = {} if entry == "absent" else {"claims": entry}
        with patch.object(settings, "CACHES", configured):
            assert cache_fault("claims") is CacheFault.MISSING


class TestCheckFormCaches:
    """A cache that cannot serve at all is reported on every `check`."""

    def test_the_defaults_are_quiet(self) -> None:
        assert check_form_caches() == []

    def test_a_misfit_scope_waits_for_its_own_report(self) -> None:
        with override_next_settings(FORM_RUN_BACKEND=_run_entry(CACHE_ALIAS=5)):
            assert check_form_caches() == []

    def test_a_missing_alias_of_the_claims(self) -> None:
        with _claims_in("nowhere"):
            [error] = check_form_caches()
        assert error.id == "next.forms.E031"
        assert "FORM_RUN_BACKEND" in error.msg

    def test_a_missing_alias_of_the_drafts(self) -> None:
        with _drafts_in("nowhere"):
            [error] = check_form_caches()
        assert error.id == "next.forms.E031"
        assert "FORM_WIZARD_BACKEND" in error.msg

    def test_a_dummy_cache_behind_both(self) -> None:
        with (
            _caches(f"{_DJANGO}.dummy.DummyCache"),
            override_next_settings(
                FORM_RUN_BACKEND=_run_entry(CACHE_ALIAS="claims"),
                FORM_WIZARD_BACKEND={
                    "BACKEND": _WIZARD,
                    "OPTIONS": {"CACHE_ALIAS": "claims"},
                },
            ),
        ):
            assert check_ids(check_form_caches()) == ["next.forms.W020"] * 2

    def test_a_process_local_cache_waits_for_the_deployment(self) -> None:
        with _caches(f"{_DJANGO}.locmem.LocMemCache"), _claims_in("claims"):
            assert check_form_caches() == []

    @pytest.mark.parametrize(
        "entry",
        [
            {"BACKEND": "next.forms.SessionFormWizardBackend", "OPTIONS": {}},
            {"BACKEND": "tests.support.wizard.CountingWizardBackend", "OPTIONS": {}},
            {"BACKEND": "no.such.Backend"},
            {"BACKEND": _WIZARD, "OPTIONS": {"CACHE_ALIAS": 5}},
        ],
    )
    def test_a_backend_without_a_draft_cache_is_quiet(self, entry: object) -> None:
        with override_next_settings(FORM_WIZARD_BACKEND=entry):
            assert check_form_caches() == []

    @pytest.mark.parametrize(
        ("alias", "expected"), [("default", []), ("nowhere", ["next.forms.E031"])]
    )
    def test_a_project_backend_is_judged_by_the_cache_it_names(
        self, monkeypatch, alias: str, expected: list[str]
    ) -> None:
        monkeypatch.setattr(OwnAlias, "own", alias)
        options = {"CACHE_ALIAS": "ignored", "OWN_KEY": 1}
        entry = {"BACKEND": f"{_HERE}.OwnAlias", "OPTIONS": options}
        with override_next_settings(FORM_WIZARD_BACKEND=entry):
            assert check_ids(check_form_caches()) == expected

    @pytest.mark.parametrize(
        ("backend", "options"),
        [
            pytest.param(f"{_HERE}.Unbuilt", {}, id="does-not-build"),
            pytest.param(f"{_HERE}.Nameless", {}, id="names-no-alias"),
            pytest.param(_WIZARD, {"TIMEOUT": -1}, id="misfit-option"),
        ],
    )
    def test_a_backend_that_answers_no_alias(
        self, backend: str, options: dict[str, object]
    ) -> None:
        entry = {"BACKEND": backend, "OPTIONS": options}
        with override_next_settings(FORM_WIZARD_BACKEND=entry):
            assert check_form_caches() == []

    def test_a_check_announces_no_backend(self) -> None:
        entry = {"BACKEND": _WIZARD, "OPTIONS": {}}
        with (
            override_next_settings(FORM_WIZARD_BACKEND=entry),
            capture_signals(wizard_backend_loaded) as recorder,
        ):
            assert check_form_caches() == []
        assert recorder.events == []

    @pytest.mark.parametrize(
        ("setting", "backend"),
        [("FORM_RUN_BACKEND", _RUN), ("FORM_WIZARD_BACKEND", _WIZARD)],
        ids=["runs", "drafts"],
    )
    def test_an_unknown_key_hides_no_missing_alias(
        self, setting: str, backend: str
    ) -> None:
        options = {"CACHE_ALIAS": "nowhere", "TYPO": 1}
        entry = {"BACKEND": backend, "OPTIONS": options}
        with override_next_settings(**{setting: entry}):
            [error] = check_form_caches()
        assert error.id == "next.forms.E031"
        assert setting in error.msg


class TestCheckFormClaims:
    """A cache that claims a key twice is reported for a deployment."""

    @pytest.mark.parametrize(
        "backend", ["locmem.LocMemCache", "filebased.FileBasedCache"]
    )
    def test_the_claims(self, backend: str) -> None:
        with _caches(f"{_DJANGO}.{backend}"), _claims_in("claims"):
            [warning] = check_form_claims()
        assert warning.id == "next.forms.W024"
        assert "FORM_RUN_BACKEND" in warning.msg
        assert "run" in warning.msg.partition("so ")[2]
        assert "SILENCED_SYSTEM_CHECKS" in warning.hint

    @pytest.mark.parametrize(
        "backend", ["locmem.LocMemCache", "filebased.FileBasedCache"]
    )
    def test_the_drafts(self, backend: str) -> None:
        with _caches(f"{_DJANGO}.{backend}"), _drafts_in("claims"):
            [warning] = check_form_claims()
        assert warning.id == "next.forms.W024"
        assert "FORM_WIZARD_BACKEND" in warning.msg
        assert "a step" in warning.msg

    def test_a_shared_cache_is_quiet(self) -> None:
        with _caches(_REDIS), _claims_in("claims"):
            assert check_form_claims() == []

    def test_a_dummy_cache_is_not_named_twice(self) -> None:
        with _caches(f"{_DJANGO}.dummy.DummyCache"), _claims_in("claims"):
            assert check_form_claims() == []

    def test_a_project_without_an_action_is_quiet(self) -> None:
        with (
            _caches(f"{_DJANGO}.locmem.LocMemCache"),
            _claims_in("claims"),
            patch.object(cache_checks, "iter_registered_actions", lambda: iter(())),
        ):
            assert check_form_claims() == []

    @pytest.mark.parametrize("check", [check_form_claims, check_form_claim_room])
    def test_it_runs_on_deploy_only(self, check) -> None:
        assert check in registry.get_checks(include_deployment_checks=True)
        assert check not in registry.get_checks()
        assert check_form_caches in registry.get_checks()


class TestCheckFormClaimRoom:
    """A cache that drops live claims past a few hundred is reported for a deployment."""

    @pytest.mark.parametrize(
        ("entry", "expected"),
        [
            pytest.param({"BACKEND": f"{_DJANGO}.db.DatabaseCache"}, 300, id="table"),
            pytest.param({"BACKEND": f"{_HERE}.ProjectMemory"}, 300, id="memory"),
            pytest.param(
                {"BACKEND": f"{_HERE}.AtomicFiles", "OPTIONS": {"MAX_ENTRIES": 50}},
                50,
                id="files",
            ),
            pytest.param(
                {
                    "BACKEND": f"{_DJANGO}.db.DatabaseCache",
                    "OPTIONS": {"MAX_ENTRIES": 100_000},
                },
                100_000,
                id="raised",
            ),
            pytest.param(
                {
                    "BACKEND": f"{_DJANGO}.db.DatabaseCache",
                    "OPTIONS": {"MAX_ENTRIES": "100000"},
                },
                100_000,
                id="raised-by-a-string",
            ),
            pytest.param(
                {"BACKEND": f"{_DJANGO}.db.DatabaseCache", "max_entries": 100_000},
                100_000,
                id="raised-beside-the-options",
            ),
            pytest.param(
                {
                    "BACKEND": f"{_DJANGO}.db.DatabaseCache",
                    "OPTIONS": {"MAX_ENTRIES": "many"},
                },
                300,
                id="no-number",
            ),
            pytest.param({"BACKEND": _REDIS}, None, id="redis"),
            pytest.param({"BACKEND": "no.such.Cache"}, None, id="no-import"),
            pytest.param(None, None, id="no-entry"),
        ],
    )
    def test_the_ceiling_of_a_cache(self, entry: object, expected: int | None) -> None:
        with (
            patch.object(settings, "CACHES", {**settings.CACHES, "claims": entry}),
            _claims_in("claims"),
        ):
            assert cache_ceiling("claims") == expected
            found = check_ids(check_form_claim_room())
        few = expected is not None and expected <= 300
        assert found == (["next.forms.W025"] if few else [])

    def test_the_report_says_what_to_raise(self) -> None:
        with _caches(f"{_DJANGO}.db.DatabaseCache"), _claims_in("claims"):
            [warning] = check_form_claim_room()
        assert "no more than 300 entries" in warning.msg
        assert "MAX_ENTRIES" in warning.hint

    def test_a_backend_without_a_cache_is_quiet(self) -> None:
        entry = {"BACKEND": "tests.forms.test_runs._Plain"}
        with override_next_settings(FORM_RUN_BACKEND=entry):
            assert check_form_claim_room() == []

    def test_a_project_without_an_action_is_quiet(self) -> None:
        with (
            _caches(f"{_DJANGO}.db.DatabaseCache"),
            _claims_in("claims"),
            patch.object(cache_checks, "iter_registered_actions", lambda: iter(())),
        ):
            assert check_form_claim_room() == []
