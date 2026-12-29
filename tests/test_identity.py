import asyncio
from collections.abc import Iterator
from datetime import timedelta
from unittest import mock

import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.auth.models import AnonymousUser, User
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.cache import SessionStore as CacheStore
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.backends.signed_cookies import SessionStore as SignedStore
from django.contrib.sessions.models import Session
from django.http import HttpRequest
from django.test import RequestFactory, override_settings
from django.utils import timezone

from next.identity import (
    LiveIdentity,
    SessionView,
    SubjectBinding,
    TicketBinding,
    account_parts,
    account_subject,
    bind_user,
    hand_session,
    hold_session,
    in_cookie,
    live_store,
    request_session,
    request_subject,
    session_account,
    session_alive,
    session_ended,
    session_key,
    session_store_class,
    signings,
    stored_session,
    subject_digest,
    view_session,
    visitor_proofs,
)
from next.realtime import SessionBinding, SignedCookieBinding
from next.realtime.binding import SUBJECT_SALT, opaque_subject
from next.testing import override_next_settings
from tests.support.tokens import request_for


class CookieBinding(TicketBinding):
    """A ticket binding whose credential is one cookie and whose subject echoes it."""

    def issue(self, request) -> str:
        return "issued"

    def credential(self, cookies) -> str | None:
        return cookies.get("who")

    def subject(self, credential: str) -> str | None:
        return None if credential == "nobody" else f"subject:{credential}"

    def live(self, credential: str) -> LiveIdentity | None:
        return None


class TestBindingContract:
    """Realtime tickets and boundary tokens share one binding contract."""

    def test_every_ticket_binding_is_a_subject_binding(self) -> None:
        for binding in (TicketBinding, SessionBinding, SignedCookieBinding):
            assert issubclass(binding, SubjectBinding)

    def test_a_ticket_binding_proves_what_its_handshake_would(self) -> None:
        request = request_for()
        assert CookieBinding().bound(request) is None
        request.COOKIES["who"] = "ada"
        assert CookieBinding().bound(request) == "subject:ada"
        request.COOKIES["who"] = "nobody"
        assert CookieBinding().bound(request) is None


class TestRequestSubject:
    """``request_subject`` digests what a request proves under one salt."""

    def test_no_subject_is_empty(self) -> None:
        assert request_subject(request_for(), CookieBinding(), "salt") == ""

    def test_the_digest_hides_the_subject_and_depends_on_the_salt(self) -> None:
        request = request_for()
        request.COOKIES["who"] = "ada"
        digest = request_subject(request, CookieBinding(), "salt")
        assert digest == subject_digest("subject:ada", "salt")
        assert "ada" not in digest
        assert digest != request_subject(request, CookieBinding(), "other")

    def test_it_equals_the_socket_subject_of_the_realtime_binding(self) -> None:
        request = request_for()
        request.COOKIES["sessionid"] = "k" * 32
        binding = {"TICKET_BINDING": "next.realtime.SessionBinding"}
        with override_next_settings(REALTIME=binding):
            assert request_subject(request, SessionBinding(), SUBJECT_SALT) == (
                opaque_subject("k" * 32)
            )


class TestAccounts:
    """An account credential and its subject keep one format across bindings."""

    def test_a_session_without_a_login_holds_no_account(self) -> None:
        assert session_account(SessionBase()) is None

    def test_a_signed_in_session_splits_back_into_its_parts(self) -> None:
        session = SessionBase()
        session.update(
            {
                HASH_SESSION_KEY: "hash",
                BACKEND_SESSION_KEY: "auth.Backend",
                SESSION_KEY: 7,
            }
        )
        credential = session_account(session)
        assert credential == "user:hash:auth.Backend:7"
        assert account_parts(credential) == ("hash", "auth.Backend", "7")
        assert account_subject("hash", "7") == "user:hash:7"

    @pytest.mark.parametrize("credential", [None, "", "visitor:x", "user:a:b"])
    def test_anything_else_has_no_parts(self, credential) -> None:
        assert account_parts(credential) is None


_ROTATIONS = ("cycle_key", "flush", "create", "delete")


def _stored(**data: object) -> SessionStore:
    store = SessionStore()
    store.update(data)
    store.save()
    return SessionStore(store.session_key)


@pytest.fixture()
def seen_store() -> SessionStore:
    return _stored(seen=True)


@pytest.mark.django_db()
class TestSessionView:
    """A view fronts the real store, counts its own reads and may refuse rotation."""

    def test_it_is_its_own_type_and_names_the_store_beneath(self) -> None:
        store = _stored(seen=True)
        view = SessionView(SessionView(store))
        assert type(view) is SessionView
        assert not isinstance(view, SessionBase)
        assert view.store_class is SessionStore
        assert view.key_salt == store.key_salt
        assert view.session_key == store.session_key

    def test_bookkeeping_reads_count_no_read(self) -> None:
        store = _stored(seen=True)
        view = SessionView(store)
        assert (view.session_key, view.modified, view.is_empty()) == (
            store.session_key,
            False,
            False,
        )
        assert view.store_class is SessionStore
        assert view.accessed is False

    @pytest.mark.parametrize(
        "read",
        [
            lambda view: view["seen"],
            lambda view: "seen" in view,
            lambda view: view.get("seen"),
            lambda view: view.get_expiry_age(),
            lambda view: view.keys(),
        ],
        ids=["item", "contains", "get", "forwarded", "keys"],
    )
    def test_a_data_read_counts(self, read) -> None:
        view = SessionView(_stored(seen=True))
        read(view)
        assert view.accessed is True

    def test_a_read_beneath_the_view_is_not_its_own(self) -> None:
        store = _stored(seen=True)
        view = SessionView(store, accessed=False)
        store.keys()
        assert store.accessed is True
        assert view.accessed is False
        view.accessed = True
        assert view.accessed is True

    def test_writes_reach_the_store(self) -> None:
        store = _stored(seen=True)
        view = SessionView(store)
        view["cart"] = 1
        del view["seen"]
        view.modified = False
        view.serializer = store.serializer
        assert dict(store.items()) == {"cart": 1}
        assert store.modified is False
        assert bool(view) is True

    @pytest.mark.parametrize("name", _ROTATIONS)
    def test_without_a_refusal_the_store_rotates(self, name: str) -> None:
        store = _stored(seen=True)
        key = store.session_key
        getattr(SessionView(store), name)()
        assert store.session_key != key or not store.exists(key)

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.parametrize("name", _ROTATIONS)
    async def test_without_a_refusal_the_store_rotates_async(
        self, name: str, seen_store: SessionStore
    ) -> None:
        key = seen_store.session_key
        await getattr(SessionView(seen_store), f"a{name}")()
        rotated = seen_store.session_key != key
        assert rotated or not await sync_to_async(seen_store.exists)(key)

    def test_a_refusal_stands_for_every_rotation_and_attribute_write(self) -> None:
        store = _stored(seen=True)
        key = store.session_key
        refused: list[None] = []
        view = SessionView(store, lambda: refused.append(None))
        for name in _ROTATIONS:
            getattr(view, name)()
            asyncio.run(getattr(view, f"a{name}")())
        view._session_key = "another-key-entirely"
        assert len(refused) == 2 * len(_ROTATIONS) + 1
        assert store.session_key == key
        assert SessionStore(key)["seen"] is True

    @pytest.mark.parametrize("depth", [1, 2])
    def test_a_discard_drops_every_write_and_keeps_the_key(self, depth: int) -> None:
        store = _stored(seen=True)
        refused: list[None] = []
        view = SessionView(store, lambda: refused.append(None))
        for _ in range(depth - 1):
            view = SessionView(view)
        view["cart"] = 1
        view.discard()
        assert view.modified is False
        assert view.session_key == store.session_key
        assert dict(view.items()) == {"seen": True}
        view.cycle_key()
        assert len(refused) == 1

    def test_its_own_slots_never_reach_the_store(self) -> None:
        view = SessionView.__new__(SessionView)
        with pytest.raises(AttributeError):
            view.get("seen")


@pytest.mark.django_db()
class TestViewSession:
    """A request's session gives way to a view, a held one dropping rotation."""

    def test_a_request_without_a_session_keeps_none(self) -> None:
        request = RequestFactory().get("/")
        assert request_session(request) is None
        assert view_session(request) is None
        assert hold_session(request) is None
        assert not hasattr(request, "session")

    def test_a_view_already_there_stays_beneath_the_new_one(self) -> None:
        store = _stored(seen=True)
        key = store.session_key
        request = RequestFactory().get("/")
        request.session = store
        held = hold_session(request)
        view = view_session(request, accessed=False)
        assert request_session(request) is view
        assert view is not held
        view.cycle_key()
        assert view.session_key == key
        assert view.store_class is SessionStore

    def test_a_held_session_drops_rotation_and_saves(self) -> None:
        store = _stored(seen=True)
        key = store.session_key
        request = RequestFactory().get("/")
        request.session = store
        view = hold_session(request)
        assert request.session is view
        request.session.cycle_key()
        request.session.flush()
        request.session["more"] = 1
        request.session.save()
        assert request.session.session_key == key
        assert dict(SessionStore(key).items()) == {"seen": True, "more": 1}


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        (SignedStore(), True),
        (SessionView(SessionView(SignedStore())), True),
        (SessionView(CacheStore()), False),
        (None, False),
    ],
    ids=["store", "views", "another-store", "none"],
)
def test_a_session_in_its_cookie_is_told_through_any_view(
    session: object, *, expected: bool
) -> None:
    assert in_cookie(session) is expected


class TestVisitorProofs:
    """A visitor is told by a stored session or his user, then by his browser."""

    def _request(self, *held: str) -> HttpRequest:
        request = RequestFactory().post("/")
        if "csrf" in held:
            request.META["CSRF_COOKIE"] = "secret"
        if "stored" in held:
            request.session = CacheStore("k" * 32)
        if "signed" in held:
            request.session = SignedStore("signed-data")
        if "new" in held:
            request.session = CacheStore()
        if "user" in held:
            request.user = User(pk=7)
        if "anonymous" in held:
            request.user = AnonymousUser()
        return request

    @pytest.mark.parametrize(
        ("held", "proofs"),
        [
            ((), ()),
            (("csrf",), ("csrf:secret",)),
            (("stored", "user", "csrf"), (f"session:{'k' * 32}", "csrf:secret")),
            (("signed", "user", "csrf"), ("user:7", "csrf:secret")),
            (("signed", "anonymous", "csrf"), ("csrf:secret",)),
            (("new", "user"), ("user:7",)),
        ],
        ids=lambda value: "-".join(value) or "nothing",
    )
    def test_the_strongest_comes_first(
        self, held: tuple[str, ...], proofs: tuple[str, ...]
    ) -> None:
        assert visitor_proofs(self._request(*held)) == proofs

    def test_a_signed_session_names_its_user_without_loading_him(self) -> None:
        request = self._request("csrf")
        request.session = SignedStore()
        request.session[SESSION_KEY] = "7"
        request.session.save()
        assert visitor_proofs(request) == ("user:7", "csrf:secret")
        assert not hasattr(request, "user")

    def test_a_view_over_the_session_proves_the_same(self) -> None:
        request = self._request("stored")
        view_session(request)
        assert visitor_proofs(request) == (f"session:{'k' * 32}",)

    @pytest.mark.parametrize(
        ("held", "key"), [((), None), (("new",), None), (("stored",), "k" * 32)]
    )
    def test_the_key_is_read_without_a_load(
        self, held: tuple[str, ...], key: str | None
    ) -> None:
        request = self._request(*held)
        assert session_key(request) == key
        assert not getattr(getattr(request, "session", None), "accessed", False)


@pytest.mark.django_db()
class TestHandSession:
    """A repeat without a session gets the one its first press started, no other does."""

    def _request(self, session: SessionStore, sent: str | None) -> HttpRequest:
        request = RequestFactory().post("/")
        request.session = session
        if sent is not None:
            request.COOKIES[settings.SESSION_COOKIE_NAME] = sent
        return request

    @pytest.mark.parametrize("sent", [None, "gone" * 8], ids=["no-cookie", "dead"])
    @pytest.mark.parametrize("kind", [SessionStore, CacheStore])
    def test_it_goes_over_what_the_request_wrote(
        self, sent: str | None, kind: type[SessionStore]
    ) -> None:
        first = kind()
        first.update({"order": 1, "visits": 1})
        first.save()
        request = self._request(kind(sent), sent)
        request.session.update({"visits": 5, "started": 2})
        hand_session(request, first.session_key)
        assert isinstance(request.session, kind)
        assert request.session.session_key == first.session_key
        assert request.session.modified
        held = {"order": 1, "visits": 1, "started": 2}
        assert dict(request.session.items()) == held

    @pytest.mark.parametrize("viewed", [False, True])
    def test_a_live_session_stays_as_it_is(self, *, viewed: bool) -> None:
        store = _stored(seen=True)
        request = self._request(store, store.session_key)
        session = view_session(request) if viewed else store
        session["mine"] = 1
        hand_session(request, _stored(order=1).session_key)
        assert request.session is session
        assert dict(session.items()) == {"seen": True, "mine": 1}
        assert request.COOKIES[settings.SESSION_COOKIE_NAME] == store.session_key

    def test_a_session_kept_in_its_cookie_is_left_to_django(self) -> None:
        store = SignedStore("unsigned")
        request = self._request(store, "unsigned")
        hand_session(request, _stored(order=1).session_key)
        assert request.session is store
        assert not store.accessed
        assert request.COOKIES[settings.SESSION_COOKIE_NAME] == "unsigned"

    def test_a_request_without_a_session_keeps_none(self) -> None:
        request = RequestFactory().post("/")
        hand_session(request, _stored(seen=True).session_key)
        assert not hasattr(request, "session")

    @pytest.mark.parametrize("started", ["", "lost" * 8], ids=["none", "ended"])
    @pytest.mark.parametrize("sent", [None, "gone" * 8], ids=["no-cookie", "dead"])
    def test_with_none_to_give_the_cookie_is_left_alone(
        self, sent: str | None, started: str
    ) -> None:
        request = self._request(SessionStore(sent), sent)
        hand_session(request, started)
        assert request.COOKIES == {}
        assert session_ended(request) is (sent is not None)
        assert signings(request) == 0
        assert request.session.is_empty()


def test_only_a_login_or_a_logout_counts_as_signing() -> None:
    request = RequestFactory().post("/")
    assert signings(request) == 0
    assert not hasattr(request, "next")
    for signal in (user_logged_in, user_logged_out):
        signal.send(sender=User, request=request, user=mock.Mock(last_login=None))
    assert signings(request) == 2


class TestBindUser:
    """`request.user` and `request.auser` answer one user."""

    async def test_both_answer_the_same_object(self) -> None:
        request = RequestFactory().get("/")
        user = object()
        bind_user(request, user)
        assert request.user is user
        assert await request.auser() is user


class TestLiveStore:
    """The stored session and its time left read through the public store API."""

    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.cache")
    def test_a_sliding_expiry_has_no_deadline(self) -> None:
        store = CacheStore()
        store.set_expiry(300)
        store.create()
        live = live_store(store.session_key)
        assert live is not None
        assert live[1] is None

    @override_settings(SESSION_ENGINE="django.contrib.sessions.backends.cache")
    def test_a_fixed_expiry_counts_down(self) -> None:
        store = CacheStore()
        store.set_expiry(timezone.now() + timedelta(seconds=90))
        store.create()
        live = live_store(store.session_key)
        assert live is not None
        assert live[1] is not None
        assert 0 < live[1] <= 90

    @pytest.mark.django_db()
    def test_a_stored_row_is_asked_for_its_deadline_alone(
        self, django_assert_num_queries
    ) -> None:
        store = SessionStore()
        store.create()
        with django_assert_num_queries(2):
            live = live_store(store.session_key)
        assert live is not None
        assert live[1] is not None


@pytest.mark.django_db()
@pytest.mark.parametrize("engine", ["db", "cached", "hidden"])
class TestHashedRows:
    """A store that keeps its rows under a hash of the key answers for them itself."""

    @pytest.fixture(autouse=True)
    def store(self, engine: str) -> Iterator[SessionBase]:
        with override_settings(SESSION_ENGINE=f"tests.realtime.hashed.{engine}"):
            store = session_store_class()()
            store["note"] = "kept"
            store.create()
            yield store

    def test_a_live_session_is_found_with_the_deadline_of_its_row(
        self, store: SessionBase
    ) -> None:
        Session.objects.update(expire_date=timezone.now() + timedelta(seconds=30))
        key = store.session_key
        live = live_store(key)
        assert live is not None
        assert (live[0].session_key, live[0]["note"]) == (key, "kept")
        assert 0 < live[1] <= 30
        assert session_alive(key)
        user, left = stored_session(key)
        assert isinstance(user, AnonymousUser)
        assert 0 < left <= 30

    def test_a_deleted_row_ends_the_session(self, store: SessionBase) -> None:
        Session.objects.all().delete()
        assert live_store(store.session_key) is None
        assert not session_alive(store.session_key)

    def test_a_fixed_expiry_counts_down(self, store: SessionBase) -> None:
        store.set_expiry(timezone.now() + timedelta(seconds=90))
        store.save()
        live = live_store(store.session_key)
        assert live is not None
        assert live[1] is not None
        assert 0 < live[1] <= 90

    def test_an_expired_session_is_gone(self, store: SessionBase) -> None:
        store.set_expiry(timezone.now() - timedelta(seconds=1))
        store.save()
        assert live_store(store.session_key) is None
        assert not session_alive(store.session_key)

    def test_a_flushed_session_is_gone(self, store: SessionBase) -> None:
        key = store.session_key
        store.flush()
        assert live_store(key) is None
        assert stored_session(key) is None
