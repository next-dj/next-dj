import asyncio
from datetime import timedelta

import pytest
from asgiref.sync import sync_to_async
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.backends.base import SessionBase
from django.contrib.sessions.backends.cache import SessionStore as CacheStore
from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.backends.signed_cookies import SessionStore as SignedStore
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
    hold_session,
    live_store,
    request_session,
    request_subject,
    session_account,
    store_class,
    subject_digest,
    view_session,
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


class TestStoreClass:
    """The class of a session's store reads through every view over it."""

    @pytest.mark.parametrize(
        ("session", "expected"),
        [
            (SignedStore(), SignedStore),
            (SessionView(SessionView(SignedStore())), SignedStore),
            (None, type(None)),
        ],
        ids=["store", "views", "none"],
    )
    def test_it_names_the_store(self, session: object, expected: type) -> None:
        assert store_class(session) is expected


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
