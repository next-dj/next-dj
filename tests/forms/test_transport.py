import copy
import pickle
import secrets
from contextlib import suppress
from importlib import import_module
from typing import Any, ClassVar, cast
from unittest.mock import patch

import pytest
from asgiref.sync import async_to_sync
from django import forms as django_forms
from django.conf import settings
from django.contrib.auth import (
    BACKEND_SESSION_KEY,
    HASH_SESSION_KEY,
    SESSION_KEY,
    aget_user,
    alogin,
    alogout,
    get_user_model,
)
from django.contrib.auth.models import Group
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.middleware import SessionMiddleware
from django.core.signing import TimestampSigner
from django.db import connection, connections, transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBase,
    HttpResponseRedirect,
)
from django.template import Context, Template
from django.test import AsyncClient, RequestFactory, override_settings
from django.urls import ResolverMatch

from next.forms import Form, FormWizard, PermissionOutcome, SessionRotationError, action
from next.forms.backends import ActionMeta
from next.forms.checks import (
    actions as action_checks,
    check_invalid_action_transport,
    check_tunneled_cookie_messages,
)
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.forms.runs import NUMBER_FIELD_NAME, CacheFormRunBackend
from next.forms.transport import (
    DISPATCHED_SCOPE_KEY,
    MISDIRECTED,
    ROTATION,
    TRANSPORT_HEADER,
    TRANSPORT_SCOPE_KEY,
    UNGUARDED,
    DispatchMark,
    SessionPin,
    Transport,
    http_only,
    mark_dispatched,
    pin_session,
    roll_back,
    tunneled,
)
from next.forms.uid import ORIGIN_FIELD_NAME
from next.identity import SessionView
from tests.support import check_ids
from tests.support.errors import fail_call


@action("socket_vote", transport="any", public=True)
def socket_vote() -> HttpResponse:
    return HttpResponse("voted")


@action("plain_vote", public=True)
def plain_vote() -> HttpResponse:
    return HttpResponse("voted")


class SocketSignupForm(Form):
    """A form the runtime may post through an open WebSocket."""

    email = django_forms.EmailField()

    class Meta:
        """Admits the tunnel."""

        public = True

        transport = "any"


class SocketStep(Form):
    """The one step of the socket wizard."""

    name = django_forms.CharField()

    class Meta:
        """A step, never a standalone action."""

        abstract = True


class SocketWizard(FormWizard):
    """A wizard whose steps may post through an open WebSocket."""

    class Meta:
        """One step, admitting the tunnel."""

        public = True

        steps: ClassVar = [("name", SocketStep)]
        transport = "any"

    def done(
        self, request: HttpRequest, cleaned_data: dict[str, Any]
    ) -> HttpResponseRedirect:
        return HttpResponseRedirect("/done/")


def _meta(name: str) -> ActionMeta:
    meta = form_action_manager.get_action_meta(name)
    assert meta is not None
    return meta


def _post(url: str, **kwargs: object) -> HttpResponse:
    return async_to_sync(AsyncClient().post)(url, {ORIGIN_FIELD_NAME: "/"}, **kwargs)


def _render(body: str) -> str:
    request = RequestFactory().get("/")
    return Template("{% load forms %}" + body).render(Context({"request": request}))


class TestDeclaration:
    """`transport` reaches the action meta from `@action` and from `Meta`."""

    @pytest.mark.parametrize(
        "name",
        ["socket_vote", "socket_signup_form", "socket_wizard"],
        ids=["action-kwarg", "form-meta", "wizard-meta"],
    )
    def test_an_opted_in_action_records_any(self, name: str) -> None:
        assert _meta(name).transport == "any"

    def test_the_default_leaves_the_meta_without_the_key(self) -> None:
        assert _meta("plain_vote").transport == "http"

    def test_an_explicit_http_leaves_the_meta_without_the_key(self) -> None:
        @action("explicit_http_vote", transport="http", public=True)
        def explicit_http_vote() -> HttpResponse:
            return HttpResponse("ok")

        assert _meta("explicit_http_vote").transport == "http"


class TestUnknownValue:
    """An unknown value registers the action for HTTP and feeds `next.forms.E023`."""

    def test_an_action_kwarg_falls_back_to_http(self) -> None:
        @action("odd_vote", transport=cast("Transport", "ws"), public=True)
        def odd_vote() -> HttpResponse:
            return HttpResponse("ok")

        assert _meta("odd_vote").transport == "http"
        assert registration_diagnostics.invalid_transport[-1][1] == "ws"
        assert "odd_vote" in registration_diagnostics.invalid_transport[-1][0]

    def test_a_form_meta_falls_back_to_http(self) -> None:
        class OddTransportForm(Form):
            email = django_forms.EmailField()

            class Meta:
                """Open to everyone on purpose."""

                public = True
                transport = "socket"

        assert _meta("odd_transport_form").transport == "http"
        owner, value = registration_diagnostics.invalid_transport[-1]
        assert "OddTransportForm" in owner
        assert value == "socket"

    def test_the_check_reports_each_unknown_value(self) -> None:
        @action("checked_vote", transport=cast("Transport", "always"), public=True)
        def checked_vote() -> HttpResponse:
            return HttpResponse("ok")

        messages = check_invalid_action_transport()
        assert check_ids(messages) == ["next.forms.E023"]
        assert "'always'" in messages[0].msg

    def test_the_check_is_quiet_without_unknown_values(self) -> None:
        assert check_invalid_action_transport() == []


class TestFormTag:
    """`{% form %}` marks an opted-in action for the client runtime."""

    @pytest.mark.parametrize("name", ["socket_vote", "socket_signup_form"])
    def test_an_opted_in_form_carries_the_marker(self, name: str) -> None:
        html = _render(f'{{% form "{name}" %}}{{% endform %}}')
        assert 'data-next-transport="any"' in html

    def test_a_default_form_carries_no_marker(self) -> None:
        html = _render('{% form "plain_vote" %}{% endform %}')
        assert "data-next-transport" not in html

    def test_action_url_stays_a_bare_url(self) -> None:
        html = _render('{% action_url "socket_vote" %}')
        assert html == form_action_manager.get_action_url("socket_vote")


class TestTunneled:
    """A request counts as tunneled only through the scope key of its tunnel."""

    def test_a_request_without_a_scope_is_plain(self) -> None:
        assert tunneled(RequestFactory().post("/")) is False

    @pytest.mark.parametrize(
        ("scope", "expected"),
        [
            ({}, False),
            ({TRANSPORT_SCOPE_KEY: "http"}, False),
            ({TRANSPORT_SCOPE_KEY: "ws"}, True),
        ],
        ids=["unmarked", "http", "ws"],
    )
    def test_the_scope_key_decides(self, scope: dict[str, str], expected) -> None:
        request = RequestFactory().post("/")
        request.scope = scope
        assert tunneled(request) is expected

    def test_the_refusal_names_the_transport_to_retry_with(self) -> None:
        response = http_only()
        assert response.status_code == MISDIRECTED
        assert response[TRANSPORT_HEADER] == "http"


def _dispatch(name: str, transport: str | None = None) -> HttpResponseBase:
    request = RequestFactory().post("/", {ORIGIN_FIELD_NAME: "/"})
    if transport is not None:
        request.scope = {TRANSPORT_SCOPE_KEY: transport}
    return form_action_manager.default_backend.dispatch(request, _meta(name).uid)


@pytest.mark.django_db()
class TestDispatch:
    """Dispatch refuses a tunnel to an HTTP action and labels an opted-in reply."""

    def test_a_tunnel_to_an_http_action_is_refused_before_it_runs(self) -> None:
        response = _dispatch("plain_vote", "ws")
        assert response.status_code == MISDIRECTED
        assert response[TRANSPORT_HEADER] == "http"
        assert response.content == b""

    def test_a_tunnel_to_an_opted_in_action_runs_it(self) -> None:
        response = _dispatch("socket_vote", "ws")
        assert response.status_code == 200
        assert response.content == b"voted"
        assert response[TRANSPORT_HEADER] == "any"

    def test_plain_http_to_an_opted_in_action_announces_it(self) -> None:
        response = _post(form_action_manager.get_action_url("socket_vote"))
        assert response.content == b"voted"
        assert response[TRANSPORT_HEADER] == "any"

    def test_plain_http_to_an_http_action_stays_unlabelled(self) -> None:
        response = _post(form_action_manager.get_action_url("plain_vote"))
        assert response.status_code == 200
        assert TRANSPORT_HEADER not in response

    def test_a_client_header_cannot_claim_the_tunnel(self) -> None:
        url = form_action_manager.get_action_url("plain_vote")
        response = _post(
            url, headers={TRANSPORT_SCOPE_KEY: "ws", "X-Next-Transport": "ws"}
        )
        assert response.status_code == 200
        assert response.content == b"voted"


class TestCookieMessagesCheck:
    """A socket-capable action warns about messages kept in a cookie."""

    @pytest.mark.parametrize(
        "storage",
        [
            "django.contrib.messages.storage.fallback.FallbackStorage",
            "django.contrib.messages.storage.cookie.CookieStorage",
        ],
    )
    def test_cookie_storage_warns(self, storage: str) -> None:
        with override_settings(MESSAGE_STORAGE=storage):
            messages = check_tunneled_cookie_messages()
        assert check_ids(messages) == ["next.forms.W014"]
        assert "'socket_vote'" in messages[0].msg

    @pytest.mark.parametrize(
        "storage",
        ["django.contrib.messages.storage.session.SessionStorage", "missing.Storage"],
    )
    def test_other_storage_is_quiet(self, storage: str) -> None:
        with override_settings(MESSAGE_STORAGE=storage):
            assert check_tunneled_cookie_messages() == []

    def test_no_socket_action_is_quiet(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(action_checks, "iter_registered_actions", lambda: iter(()))
        assert check_tunneled_cookie_messages() == []

    def test_cookie_storage_without_the_messages_app_is_quiet(self) -> None:
        storage = "django.contrib.messages.storage.cookie.CookieStorage"
        apps = [
            app for app in settings.INSTALLED_APPS if app != "django.contrib.messages"
        ]
        with override_settings(MESSAGE_STORAGE=storage, INSTALLED_APPS=apps):
            assert check_tunneled_cookie_messages() == []


_ENGINES = [
    "django.contrib.sessions.backends.db",
    "django.contrib.sessions.backends.cache",
    "django.contrib.sessions.backends.cached_db",
    "django.contrib.sessions.backends.file",
    "django.contrib.sessions.backends.signed_cookies",
]


def _pinned_request(session: SessionBase) -> tuple[HttpRequest, SessionPin]:
    request = RequestFactory().post("/")
    request.session = session
    return request, pin_session(request)


@pytest.mark.django_db()
class TestPinnedSession:
    """A pinned session refuses every rotation before the store writes."""

    @pytest.mark.parametrize("engine", _ENGINES)
    def test_any_engine_keeps_its_key_and_data(self, engine: str) -> None:
        store = import_module(engine).SessionStore
        session = store()
        session["seed"] = "kept"
        session.save()
        key = session.session_key
        request, pin = _pinned_request(session)
        pinned = request.session
        for refused in (pinned.cycle_key, pinned.flush, pinned.create, pinned.delete):
            with pytest.raises(SessionRotationError):
                refused()
        for refused_async in (
            pinned.acycle_key,
            pinned.aflush,
            pinned.acreate,
            pinned.adelete,
        ):
            with pytest.raises(SessionRotationError):
                async_to_sync(refused_async)()
        assert type(pinned) is SessionView
        assert pinned.store_class is store
        assert pinned.session_key == key
        assert pinned["seed"] == "kept"
        assert store(key)["seed"] == "kept"
        assert pin.rotated is True

    @pytest.mark.parametrize("engine", _ENGINES)
    def test_any_engine_reads_and_writes_under_its_own_salt(self, engine: str) -> None:
        store = import_module(engine).SessionStore
        seeded = store()
        seeded["seed"] = "kept"
        seeded.save()
        session = store(seeded.session_key)
        salt = session.key_salt
        request, pin = _pinned_request(session)
        pinned = request.session
        assert pinned["seed"] == "kept"
        pinned["added"] = "new"
        pinned.save()
        assert pinned.key_salt == salt
        assert type(session) is store
        assert dict(store(pinned.session_key).items()) == {
            "seed": "kept",
            "added": "new",
        }
        assert pin.rotated is (engine == _ENGINES[-1])

    def test_a_pinned_session_pickles_and_copies_as_its_store(self) -> None:
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session["seed"] = "kept"
        request, _ = _pinned_request(session)
        assert pickle.dumps(request.session)
        rebuild, args = request.session.__reduce_ex__(pickle.HIGHEST_PROTOCOL)
        for clone in (
            rebuild(*args),
            copy.copy(request.session),
            copy.deepcopy(request.session),
        ):
            assert type(clone) is type(session)
            assert clone["seed"] == "kept"
            clone.cycle_key()
            assert clone.session_key != session.session_key

    def test_a_direct_key_change_is_refused(self) -> None:
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session.create()
        request, pin = _pinned_request(session)
        with pytest.raises(SessionRotationError):
            request.session._session_key = "a-key-the-browser-never-got"
        assert request.session.session_key == session.session_key
        assert pin.rotated is True

    def test_a_replaced_session_counts_as_rotated(self) -> None:
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session.create()
        request, pin = _pinned_request(session)
        assert pin.rotated is False
        replacement = import_module(settings.SESSION_ENGINE).SessionStore()
        replacement.create()
        request.session = replacement
        assert pin.refused is False
        assert pin.rotated is True

    def test_a_write_keeps_the_key(self) -> None:
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session.create()
        request, pin = _pinned_request(session)
        request.session["cart"] = ["sku-1"]
        request.session.modified = True
        assert request.session.modified is True
        assert session.modified is True
        assert pin.rotated is False

    def test_django_auth_paths_raise_before_writing(self) -> None:
        user = get_user_model().objects.create_user("pinned-user")
        session = import_module(settings.SESSION_ENGINE).SessionStore()
        session.create()
        key = session.session_key
        request, _ = _pinned_request(session)
        with pytest.raises(SessionRotationError):
            async_to_sync(alogin)(request, user)
        with pytest.raises(SessionRotationError):
            async_to_sync(alogout)(request)
        request.session[SESSION_KEY] = str(user.pk)
        request.session[BACKEND_SESSION_KEY] = (
            "django.contrib.auth.backends.ModelBackend"
        )
        request.session[HASH_SESSION_KEY] = "stale"
        with pytest.raises(SessionRotationError):
            async_to_sync(aget_user)(request)
        assert session.exists(key)

    def test_a_request_without_a_session_is_left_alone(self) -> None:
        request = RequestFactory().post("/")
        pin = pin_session(request)
        assert not hasattr(request, "session")
        assert pin.rotated is False


class TestDispatchMark:
    """`mark_dispatched` flips only the mark the tunnel put in the scope."""

    def test_the_tunnel_mark_is_reached(self) -> None:
        mark = DispatchMark()
        request = RequestFactory().post("/")
        request.scope = {DISPATCHED_SCOPE_KEY: mark}
        mark_dispatched(request)
        assert mark.reached is True

    @pytest.mark.parametrize("scope", [None, {}, {DISPATCHED_SCOPE_KEY: True}])
    def test_anything_else_is_left_alone(self, scope: object) -> None:
        request = RequestFactory().post("/")
        request.scope = scope
        mark_dispatched(request)
        assert request.scope == scope


@pytest.mark.django_db(transaction=True)
class TestRollBack:
    """`roll_back` marks only the request transaction `ATOMIC_REQUESTS` opened."""

    def _request(self, exempt: tuple[str, ...]) -> HttpRequest:
        def view() -> None:
            """Stand for the resolved view."""

        for alias in exempt:
            view = transaction.non_atomic_requests(using=alias)(view)
        request = RequestFactory().post("/")
        request.resolver_match = ResolverMatch(view, (), {})
        return request

    @pytest.mark.parametrize(
        ("atomic", "exempt", "expected"),
        [(True, (), True), (True, ("default",), False), (False, (), False)],
        ids=["atomic", "exempt", "plain"],
    )
    def test_the_request_block_is_marked(
        self, *, atomic: bool, exempt: tuple[str, ...], expected: bool
    ) -> None:
        with (
            patch.dict(connections.settings["default"], {"ATOMIC_REQUESTS": atomic}),
            transaction.atomic(),
        ):
            roll_back(self._request(exempt))
            assert connection.get_rollback() is expected

    def test_outside_a_block_nothing_happens(self) -> None:
        with patch.dict(connections.settings["default"], {"ATOMIC_REQUESTS": True}):
            roll_back(RequestFactory().post("/"))
        assert connection.in_atomic_block is False


@pytest.mark.django_db()
class TestPinDiscard:
    """`SessionPin.discard` leaves the request its pinned view with nothing written."""

    @pytest.mark.parametrize("engine", _ENGINES)
    def test_a_written_session_gives_way_to_its_stored_copy(self, engine: str) -> None:
        session = import_module(engine).SessionStore()
        session["seed"] = "kept"
        session.save()
        session["cart"] = ["sku-1"]
        request, pin = _pinned_request(session)
        pin.discard()
        assert type(request.session) is SessionView
        assert request.session is pin.view
        assert request.session.session_key == session.session_key
        assert request.session.modified is False
        assert dict(request.session.items()) == {"seed": "kept"}

    @pytest.mark.parametrize("engine", _ENGINES)
    @pytest.mark.parametrize("save_every_request", [False, True])
    def test_a_pinned_session_keeps_its_view_and_saves_no_tunneled_write(
        self, monkeypatch: pytest.MonkeyPatch, engine: str, *, save_every_request: bool
    ) -> None:
        stamp = TimestampSigner().timestamp()
        monkeypatch.setattr(TimestampSigner, "timestamp", lambda _signer: stamp)
        store = import_module(engine).SessionStore
        session = store()
        session["seed"] = "kept"
        session.save()
        request, pin = _pinned_request(store(session.session_key))
        request.COOKIES[settings.SESSION_COOKIE_NAME] = pin.key
        view = request.session
        request.session["cart"] = ["sku-1"]
        with pytest.raises(SessionRotationError):
            request.session.cycle_key()
        pin.discard()
        with override_settings(
            SESSION_ENGINE=engine, SESSION_SAVE_EVERY_REQUEST=save_every_request
        ):
            response = SessionMiddleware(HttpResponse).process_response(
                request, HttpResponse()
            )
        assert type(request.session) is SessionView
        assert request.session is view
        assert request.session.session_key == pin.key
        assert dict(store(pin.key).load()) == {"seed": "kept"}
        cookie = response.cookies.get(settings.SESSION_COOKIE_NAME)
        assert cookie is None or cookie.value == pin.key
        with pytest.raises(SessionRotationError):
            request.session.flush()

    def test_an_action_store_gives_way_to_the_pinned_view(self) -> None:
        store = import_module(settings.SESSION_ENGINE).SessionStore
        session = store()
        session.save()
        request, pin = _pinned_request(session)
        view = request.session
        request.session = store()
        request.session["cart"] = ["sku-1"]
        assert pin.rotated is True
        pin.discard()
        assert request.session is view
        assert request.session.modified is False
        assert request.session.session_key == session.session_key
        with pytest.raises(SessionRotationError):
            request.session.cycle_key()

    def test_a_request_without_a_session_is_left_alone(self) -> None:
        request = RequestFactory().post("/")
        pin = pin_session(request)
        pin.discard()
        assert pin.view is None
        assert not hasattr(request, "session")


class SocketSwallowingForm(Form):
    """A tunneled form whose check rotates the session, swallows it and refuses."""

    class Meta:
        """Admits the tunnel."""

        public = True

        transport = "any"

    @classmethod
    def check_permissions(cls, request: HttpRequest) -> PermissionOutcome:
        with suppress(SessionRotationError):
            request.session.cycle_key()
        return HttpResponse(status=403)


@action("socket_swallow_write", transport="any", public=True)
def socket_swallow_write(request: HttpRequest) -> HttpResponse:
    Group.objects.create(name="tunnel-write")
    with suppress(SessionRotationError):
        request.session.cycle_key()
    return HttpResponse("written")


_REPLACED: dict[str, object] = {}


@action("socket_replace_session", transport="any", public=True)
def socket_replace_session(request: HttpRequest) -> HttpResponse:
    _REPLACED["pinned"] = request.session
    _REPLACED["key"] = request.session.session_key
    request.session = import_module(settings.SESSION_ENGINE).SessionStore()
    request.session["cart"] = ["sku-1"]
    return HttpResponse("replaced")


def _tunneled_request(
    name: str, /, *, saved: bool = False, **posted: str
) -> tuple[HttpRequest, HttpResponseBase]:
    request = RequestFactory().post("/", {ORIGIN_FIELD_NAME: "/", **posted})
    request.scope = {TRANSPORT_SCOPE_KEY: "ws"}
    request.session = import_module(settings.SESSION_ENGINE).SessionStore()
    if saved:
        request.session.save()
    uid = _meta(name).uid
    return request, form_action_manager.default_backend.dispatch(request, uid)


def _tunneled(name: str) -> HttpResponseBase:
    return _tunneled_request(name)[1]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("shared", [True, False], ids=["shared", "of-one-process"])
@pytest.mark.parametrize("name", ["socket_vote", "socket_wizard"])
def test_a_store_away_refuses_a_tunneled_send_it_promised_to_guard(
    monkeypatch: pytest.MonkeyPatch, name: str, *, shared: bool
) -> None:
    monkeypatch.setattr(CacheFormRunBackend, "shared", shared)
    monkeypatch.setattr(CacheFormRunBackend, "claim", fail_call)
    number = {NUMBER_FIELD_NAME: secrets.token_hex(16)}
    response = _tunneled_request(name, name="ada", **number)[1]
    refused = (response.status_code, response[TRANSPORT_HEADER])
    assert (refused == (MISDIRECTED, UNGUARDED)) is shared
    assert refused[1] == (UNGUARDED if shared else "any")


@pytest.mark.django_db(transaction=True)
class TestSwallowedRotation:
    """A rotation the action swallows is refused and rolls its transaction back."""

    def test_one_swallowed_by_a_refusing_check_is_refused(self) -> None:
        response = _tunneled("socket_swallowing_form")
        assert response.status_code == MISDIRECTED
        assert response[TRANSPORT_HEADER] == ROTATION

    def test_one_swallowed_by_the_handler_rolls_its_write_back(self) -> None:
        response = _tunneled("socket_swallow_write")
        assert response.status_code == MISDIRECTED
        assert response[TRANSPORT_HEADER] == ROTATION
        assert not Group.objects.filter(name="tunnel-write").exists()

    def test_a_replaced_session_gives_way_to_the_pinned_view(self) -> None:
        request, response = _tunneled_request("socket_replace_session", saved=True)
        key = _REPLACED["key"]
        assert isinstance(key, str)
        assert response[TRANSPORT_HEADER] == ROTATION
        assert type(request.session) is SessionView
        assert request.session is _REPLACED["pinned"]
        assert request.session.session_key == key
        assert request.session.modified is False
        SessionMiddleware(HttpResponse).process_response(request, HttpResponse())
        assert "cart" not in import_module(settings.SESSION_ENGINE).SessionStore(key)
        with pytest.raises(SessionRotationError):
            request.session.cycle_key()
