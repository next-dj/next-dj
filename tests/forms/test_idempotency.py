from collections.abc import Iterator
from importlib import import_module
from types import SimpleNamespace
from unittest import mock

import pytest
from asgiref.sync import async_to_sync
from django.conf import settings
from django.core.cache import caches
from django.core.exceptions import BadRequest
from django.http import HttpRequest, HttpResponse
from django.test import AsyncClient, Client, RequestFactory, override_settings

from next.errors import SettingShapeError
from next.forms import action
from next.forms.checks import (
    check_form_idempotency_cache,
    check_form_idempotency_settings,
)
from next.forms.idempotency import (
    HEADER,
    PENDING,
    idempotency_settings,
    read_settings,
    run_once,
    submission_key,
)
from next.forms.manager import form_action_manager
from next.forms.signals import action_dispatched
from next.forms.transport import MISDIRECTED, TRANSPORT_SCOPE_KEY
from next.forms.uid import ORIGIN_FIELD_NAME
from next.partial.headers import CONTENT_TYPE
from next.realtime.tunnel import DjangoTunnel
from next.testing import capture_signals, override_next_settings
from tests.support import check_ids


_RUNS: list[str] = []


@action("idempotent_tally", public=True)
def idempotent_tally() -> HttpResponse:
    _RUNS.append("run")
    response = HttpResponse("tallied", status=201)
    response["X-Next-Note"] = "kept"
    response["X-Other"] = "dropped"
    return response


@action("idempotent_plain", public=True)
def idempotent_plain() -> HttpResponse:
    _RUNS.append("plain")
    return HttpResponse("plain")


@pytest.fixture(autouse=True)
def _fresh() -> Iterator[None]:
    _RUNS.clear()
    caches["default"].clear()
    yield
    caches["default"].clear()


def _keyed(key: str = "key-1", *, owner: str | None = "abc") -> HttpRequest:
    request = RequestFactory().post("/", headers={HEADER: key})
    request.session = SimpleNamespace(session_key=owner)
    return request


def _answer(status: int = 200) -> HttpResponse:
    _RUNS.append("run")
    return HttpResponse("done", status=status)


class _Evicting:
    """A cache whose claims fail and whose reads miss, as under eviction."""

    def __init__(self, claims: list[bool]) -> None:
        self.claims = claims

    def add(self, *_args: object) -> bool:
        return self.claims.pop(0)

    def get(self, _slot: str) -> None:
        return None

    def set(self, *_args: object) -> None:
        pass

    def delete(self, _slot: str) -> None:
        pass


class TestKey:
    """A key is optional, and a malformed one is a 400."""

    def test_no_header_is_no_key(self) -> None:
        assert submission_key(RequestFactory().post("/")) is None

    @pytest.mark.parametrize("key", ["", "a" * 129, "has space", "ünï"])
    def test_a_malformed_key_is_a_bad_request(self, key: str) -> None:
        with pytest.raises(BadRequest):
            submission_key(RequestFactory().post("/", headers={HEADER: key}))

    def test_the_header_passes_the_tunnel(self) -> None:
        assert HEADER.lower().startswith(DjangoTunnel.request_prefixes)


class TestRunOnce:
    """One run per key and owner, each resend answered by its outcome."""

    def test_without_a_key_every_post_runs(self) -> None:
        request = RequestFactory().post("/")
        run_once(request, "u", _answer)
        run_once(request, "u", _answer)
        assert _RUNS == ["run", "run"]

    def test_without_an_owner_every_post_runs(self) -> None:
        request = _keyed(owner=None)
        run_once(request, "u", _answer)
        run_once(request, "u", _answer)
        assert _RUNS == ["run", "run"]

    def test_a_signed_in_user_owns_the_key(self) -> None:
        request = RequestFactory().post("/", headers={HEADER: "k"})
        request.user = SimpleNamespace(is_authenticated=True, pk=7)
        run_once(request, "u", _answer)
        run_once(request, "u", _answer)
        assert _RUNS == ["run"]

    def test_a_resend_replays_the_outcome(self) -> None:
        first = run_once(_keyed(), "u", lambda: _answer(201))
        again = run_once(_keyed(), "u", _answer)
        assert _RUNS == ["run"]
        assert (again.status_code, again.content) == (201, first.content)
        assert again["Cache-Control"] == "private, no-store"

    def test_another_action_or_owner_runs_again(self) -> None:
        run_once(_keyed(), "u", _answer)
        run_once(_keyed(), "v", _answer)
        run_once(_keyed(owner="other"), "u", _answer)
        assert _RUNS == ["run", "run", "run"]

    def test_a_resend_while_the_first_runs_is_a_409(self) -> None:
        held: list[HttpResponse] = []

        def first() -> HttpResponse:
            held.append(run_once(_keyed(), "u", _answer))
            return HttpResponse("first")

        run_once(_keyed(), "u", first)
        (pending,) = held
        assert pending.status_code == 409
        assert pending["Retry-After"] == "1"
        assert pending["Cache-Control"] == "private, no-store"
        assert pending["Content-Type"].startswith(CONTENT_TYPE)
        assert _RUNS == []

    @pytest.mark.parametrize("status", [500, MISDIRECTED])
    def test_an_unfinished_outcome_frees_the_key(self, status: int) -> None:
        run_once(_keyed(), "u", lambda: _answer(status))
        run_once(_keyed(), "u", _answer)
        assert _RUNS == ["run", "run"]

    def test_a_raising_run_frees_the_key(self) -> None:
        def boom() -> HttpResponse:
            raise RuntimeError

        with pytest.raises(RuntimeError):
            run_once(_keyed(), "u", boom)
        run_once(_keyed(), "u", _answer)
        assert _RUNS == ["run"]

    def test_an_evicted_slot_is_claimed_again(self) -> None:
        store = _Evicting([False, True])
        with mock.patch("next.forms.idempotency.caches", {"default": store}):
            run_once(_keyed(), "u", _answer)
        assert _RUNS == ["run"]

    def test_a_slot_lost_twice_is_a_409(self) -> None:
        store = _Evicting([False, False])
        with mock.patch("next.forms.idempotency.caches", {"default": store}):
            response = run_once(_keyed(), "u", _answer)
        assert response.status_code == 409
        assert _RUNS == []

    def test_anything_else_held_reads_as_pending(self) -> None:
        store = mock.Mock(add=mock.Mock(return_value=False), get=lambda _slot: PENDING)
        with mock.patch("next.forms.idempotency.caches", {"default": store}):
            assert run_once(_keyed(), "u", _answer).status_code == 409


def _signed_in(client: Client | AsyncClient) -> None:
    client.session.save()


def _post(client: Client, name: str, key: str | None = "key-1") -> HttpResponse:
    headers = {} if key is None else {HEADER: key}
    url = form_action_manager.get_action_url(name)
    return client.post(url, {ORIGIN_FIELD_NAME: "/"}, headers=headers)


@pytest.mark.django_db()
class TestServed:
    """A keyed action runs once over WSGI, ASGI and a tunnel resent over HTTP."""

    def test_wsgi(self, django_capture_on_commit_callbacks, client) -> None:
        _signed_in(client)
        with (
            capture_signals(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            first = _post(client, "idempotent_tally")
            again = _post(client, "idempotent_tally")
        assert _RUNS == ["run"]
        assert len(recorder.events) == 1
        assert (again.status_code, again.content) == (201, first.content)
        assert again["X-Next-Note"] == "kept"
        assert "X-Other" not in again

    def test_asgi(self) -> None:
        client = AsyncClient()
        _signed_in(client)
        url = form_action_manager.get_action_url("idempotent_tally")
        post = async_to_sync(client.post)
        for _ in range(2):
            response = post(url, {ORIGIN_FIELD_NAME: "/"}, headers={HEADER: "a-1"})
        assert _RUNS == ["run"]
        assert response.status_code == 201

    def test_a_misdirected_tunnel_send_runs_over_http(self) -> None:
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session.save()
        meta = form_action_manager.get_action_meta("idempotent_plain")
        assert meta is not None
        backend = form_action_manager.default_backend
        sent: list[int] = []
        for scope in ({TRANSPORT_SCOPE_KEY: "ws"}, None):
            request = RequestFactory().post(
                "/", {ORIGIN_FIELD_NAME: "/"}, headers={HEADER: "t-1"}
            )
            request.session = session
            if scope is not None:
                request.scope = scope
            sent.append(backend.dispatch(request, meta.uid).status_code)
        assert sent == [MISDIRECTED, 200]
        assert _RUNS == ["plain"]


class TestSettings:
    """`FORM_IDEMPOTENCY` reads with its defaults and refuses a misfit."""

    def test_the_defaults(self) -> None:
        current = idempotency_settings()
        assert (current.cache_alias, current.timeout, current.retry_after) == (
            "default",
            86400,
            1,
        )

    def test_a_value_is_read(self) -> None:
        assert read_settings({"TIMEOUT": 60}).timeout == 60

    def test_a_misfit_raises(self) -> None:
        with pytest.raises(SettingShapeError):
            read_settings({"TIMEOUT": 0})


class TestChecks:
    """The checks name a misfit, a missing cache and a cache that keeps nothing."""

    def test_a_misfit_is_reported_and_the_cache_check_waits(self) -> None:
        with override_next_settings(FORM_IDEMPOTENCY={"TIMEOUT": "x"}):
            assert check_ids(check_form_idempotency_settings()) == ["next.conf.E005"]
            assert check_form_idempotency_cache() == []

    def test_no_scope_is_quiet(self) -> None:
        assert check_form_idempotency_settings() == []
        assert check_form_idempotency_cache() == []

    def test_a_missing_alias(self) -> None:
        with override_next_settings(FORM_IDEMPOTENCY={"CACHE_ALIAS": "nowhere"}):
            assert check_ids(check_form_idempotency_cache()) == ["next.forms.E031"]

    @pytest.mark.parametrize(
        ("backend", "expected"),
        [
            ("django.core.cache.backends.dummy.DummyCache", ["next.forms.W020"]),
            ("django.core.cache.backends.locmem.LocMemCache", []),
            ("no.such.Cache", []),
            (None, []),
        ],
    )
    def test_the_backend_of_the_alias(
        self, backend: str | None, expected: list[str]
    ) -> None:
        caches_setting = {**settings.CACHES, "idem": {"BACKEND": backend}}
        with (
            override_settings(CACHES=caches_setting),
            override_next_settings(FORM_IDEMPOTENCY={"CACHE_ALIAS": "idem"}),
        ):
            assert check_ids(check_form_idempotency_cache()) == expected
