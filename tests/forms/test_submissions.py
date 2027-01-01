from collections.abc import Callable, Generator
from dataclasses import replace
from importlib import import_module
from pathlib import Path

import pytest
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import Group, User
from django.contrib.sessions.models import Session
from django.core.cache import caches
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.template import engines
from django.template.response import TemplateResponse
from django.test import AsyncClient, Client, RequestFactory, override_settings

from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.runs import FormRun, Submission
from next.forms.manager import form_action_manager
from next.forms.runs import CacheFormRunBackend, claim_run, run_slot
from next.forms.signals import action_dispatched, action_refused, form_access_denied
from next.forms.transport import TRANSPORT_SCOPE_KEY
from next.partial import FormShaper, Patches
from next.partial.headers import CONTENT_TYPE
from next.router.digest import normalise
from next.testing import capture_signals, override_next_settings
from tests.support.answers import ANSWERS, DURING, SESSION_FIRST
from tests.support.caches import movable_clocks, spied_store, store_json
from tests.support.cases.origins import shown
from tests.support.cases.repeats import (
    BLOCKED,
    COOKIE,
    IN_COOKIE,
    OFFICE,
    RUNNING,
    SAVED,
    SPARED,
    SURROUNDINGS,
    WHENS,
    Presses,
    around,
    cookies_of,
    in_the_office,
)
from tests.support.cases.submissions import (
    BUSY,
    CLOSED,
    NUMBER,
    SENT,
    Shown,
    opened,
    returning,
    submission_site,
    written,
)
from tests.support.errors import fail_call


_OUTER = "tests.support.cases.submissions.OuterAtomic"
_LIKE, _LIKE_TWIN, _UNIQUE, _NUMBERED = 1, 2, 3, 4
_LEAVE, _REMEMBER = 1, 2
_SOCKETS, _TIDY, _GREET = 1, 2, 3
_SESSIONS = "django.contrib.sessions.backends"
_BLUR = {"X-Next-Validate": "title"}
_MARKED = {"X-Next-Repeat": "1"}
_ENGINES = pytest.mark.parametrize("engine", ["db", "cache", "signed_cookies"])

pytestmark = pytest.mark.django_db(transaction=True)


class Impatient(CacheFormRunBackend):
    """A backend of a project that gives every repeat the first answer."""

    def replays(self, request, *, same) -> bool:
        return True


class Strict(CacheFormRunBackend):
    """A backend of a project that refuses every repeat, and a store that is down."""

    def replays(self, request, *, same) -> bool:
        return False

    def unavailable(self, error) -> None:
        raise PermissionError from error


class Waiting(CacheFormRunBackend):
    """A backend that calls `then` while a repeat waits for the first press."""

    then: Callable[[], object] | None = None

    def wait(self, slot) -> None:
        if type(self).then is not None:
            type(self).then()


class Swapping(FormShaper):
    """A shaper of a project whose own header asks for the form in place."""

    def shape(self, backend, request, outcome) -> HttpResponse | None:
        if not self.partial(request):
            return None
        shown = replace(outcome, replayed=True)
        return FormActionDispatch.shape_response(backend, request, shown)

    def partial(self, request) -> bool:
        return request.headers.get("X-Swap") == "true"


def _late(cookies: dict[str, str]) -> Client:
    client = Client()
    client.cookies.load(cookies)
    return client


def _reloaded(form: Shown) -> Shown:
    """Return `form` in a client that has not loaded the middleware yet."""
    return form.by(_late(cookies_of(form.client)))


def _rolled_back() -> None:
    transaction.set_rollback(True)


def _killed() -> None:
    raise SystemExit


def _served(kind: type[CacheFormRunBackend]) -> dict[str, object]:
    return {"BACKEND": f"{__name__}.{kind.__name__}", "OPTIONS": {}}


@pytest.fixture(autouse=True)
def _site(tmp_path: Path) -> Generator[None, None, None]:
    with submission_site(tmp_path):
        yield


@pytest.fixture()
def visitor() -> Client:
    return returning()


@pytest.fixture()
def order(visitor: Client) -> Shown:
    return opened(visitor).filled(title="a")


class TestRepeat:
    """A form that comes twice with the same content runs once and answers alike."""

    @pytest.mark.parametrize("partial", [False, True], ids=["document", "partial"])
    @pytest.mark.parametrize("kind", [Client, returning], ids=["new", "returning"])
    def test_a_double_press_runs_once(self, kind, *, partial: bool) -> None:
        form = opened(kind()).filled(title="a")
        with capture_signals(action_dispatched) as recorder:
            first, again = (form.press(partial=partial) for _ in range(2))
        assert written() == ["a"]
        assert len(recorder.events) == 1
        assert (first.status_code, first.content) == (again.status_code, again.content)
        assert first.headers.get("Location") == again.headers.get("Location")

    def test_the_replayed_redirect_can_be_followed(self, order: Shown) -> None:
        order.press()
        assert order.press().url == "/done/"

    def test_a_press_by_hand_repeats_in_the_runtime(self, order: Shown) -> None:
        order.press()
        [visit] = order.press(partial=True).json()["ops"]
        assert (visit["op"], visit["href"]) == ("visit", "/done/")
        assert written() == ["a"]

    @pytest.mark.parametrize("partial", [False, "box"], ids=["document", "partial"])
    def test_an_answer_of_none_shows_the_page_anew(
        self, order: Shown, *, partial: bool | str
    ) -> None:
        ANSWERS.append(None)
        order.press(partial=partial)
        again = order.press(partial=partial)
        assert (again.status_code, written()) == (200, ["a"])
        assert SENT not in again.content.decode()
        assert order.number not in again.content.decode()

    def test_the_form_of_a_page_shown_anew_runs_again(self, order: Shown) -> None:
        ANSWERS.append(None)
        order.press()
        again = order.back(order.press())
        again.filled(title="a").press()
        assert written() == ["a", "a"]

    def test_the_page_of_a_none_is_admitted_again(self, order: Shown) -> None:
        ANSWERS.append(None)
        order.press()
        CLOSED.append("gate")
        assert order.press().status_code == 403

    def test_a_redirect_needs_no_right_the_action_took_away(self, order: Shown) -> None:
        order.press()
        CLOSED.append("gate")
        assert order.press()["Location"] == "/done/"

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param("текст", id="text"),
            pytest.param(HttpResponse(bytes(range(256)), status=201), id="bytes"),
        ],
    )
    def test_any_other_answer_repeats_as_its_bytes(
        self, order: Shown, answer: HttpResponse | str
    ) -> None:
        ANSWERS.append(answer)
        first, again = order.press(), order.press()
        assert (first.status_code, first.content) == (again.status_code, again.content)
        assert again["Cache-Control"] == "private, no-store"
        assert written() == ["a"]

    def test_only_the_headers_of_the_answer_itself_are_kept(self, order: Shown) -> None:
        kept = {
            "X-Next-Note": "1",
            "Content-Type": "text/plain",
            "Content-Encoding": "gzip",
            "Content-Language": "lv",
            "Content-Security-Policy": "default-src 'none'",
        }
        dropped = {"X-Other": "2", "Content-Length": "7"}
        ANSWERS.append(HttpResponse(b"\x1f\x8b", headers={**kept, **dropped}))
        order.press()
        again = order.press()
        assert again.content == b"\x1f\x8b"
        assert {name: again.get(name) for name in kept} == kept
        assert "X-Other" not in again
        assert again.get("Content-Length") != "7"

    def test_the_address_of_a_created_row_is_kept(self, order: Shown) -> None:
        ANSWERS.append(HttpResponse(status=201, headers={"Location": "/row/1/"}))
        order.press()
        assert order.press()["Location"] == "/row/1/"

    @pytest.mark.parametrize("status", [303, 307])
    def test_a_redirect_repeats_under_its_own_status(
        self, order: Shown, status: int
    ) -> None:
        ANSWERS.append(HttpResponse(status=status, headers={"Location": "/done/"}))
        assert [order.press().status_code for _ in range(2)] == [status] * 2

    def test_an_answer_of_another_mode_is_refused(self, order: Shown) -> None:
        request = RequestFactory().post("/", headers={"X-Next-Request": "1"})
        ANSWERS.append(Patches(request).toast("Saved").response())
        assert order.press(partial=True)["Content-Type"].startswith(CONTENT_TYPE)
        assert order.press(partial=True).json()["ops"][0]["op"] == "toast"
        assert order.back(order.press()).errors[0].startswith(SENT)
        assert written() == ["a"]

    def test_a_body_of_a_document_is_not_given_to_the_runtime(
        self, order: Shown
    ) -> None:
        ANSWERS.append(HttpResponse("<h1>Saved</h1>"))
        order.press()
        told = order.press(partial=True)
        assert told["X-Next-Form"] == "invalid"
        assert SENT in told.json()["ops"][0]["html"]

    @pytest.mark.parametrize(
        "body", ["текст".encode(), bytes(range(256))], ids=["text", "bytes"]
    )
    def test_a_body_survives_a_store_that_keeps_json(
        self, order: Shown, monkeypatch, body: bytes
    ) -> None:
        store_json(monkeypatch)
        ANSWERS.append(HttpResponse(body))
        assert [order.press().content for _ in range(2)] == [body, body]
        assert written() == ["a"]

    def test_the_longest_body_a_store_keeps_repeats(self, order: Shown) -> None:
        body = b"x" * 256 * 1024
        ANSWERS.append(HttpResponse(body))
        order.press()
        assert order.press().content == body

    def test_a_body_too_long_for_a_cache_is_refused(self, order: Shown) -> None:
        ANSWERS.append(HttpResponse("x" * 300_000))
        assert len(order.press().content) == 300_000
        assert order.back(order.press()).errors[0].startswith(SENT)
        assert written() == ["a"]

    @pytest.mark.parametrize("around", [[], [_OUTER]], ids=["view", "outer"])
    def test_a_template_rendered_after_the_view_repeats(
        self, order: Shown, around: list[str]
    ) -> None:
        template = engines.all()[0].from_string("<b>{{ n }}</b>")
        request = RequestFactory().get("/")
        ANSWERS.append(TemplateResponse(request, template, {"n": 7}))
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, *around]):
            form = _reloaded(order)
            assert [form.press().content for _ in range(2)] == [b"<b>7</b>"] * 2
        assert written() == ["a"]

    async def test_the_answer_of_asgi_repeats(self, order: Shown) -> None:
        client = AsyncClient()
        client.cookies = order.client.cookies
        url = form_action_manager.get_action_url("order_form", page_path=_page())
        data = {**order.hidden, "title": "a"}
        answers = [await client.post(url, data) for _ in range(2)]
        assert [answer.status_code for answer in answers] == [302, 302]
        assert await sync_to_async(written)() == ["a"]

    def test_the_two_requests_a_press_costs_the_store(
        self, order: Shown, monkeypatch
    ) -> None:
        calls = spied_store(monkeypatch)
        counted = {}
        for label, title in (("invalid", ""), ("valid", "a"), ("repeat", "a")):
            calls.clear()
            order.filled(title=title).press()
            counted[label] = list(calls)
        assert counted == {
            "invalid": ["add", "delete"],
            "valid": ["add", "set"],
            "repeat": ["add", "get"],
        }

    def test_only_a_repeat_reads_the_session(self, order: Shown, monkeypatch) -> None:
        loads: list[object] = []
        store = import_module(f"{_SESSIONS}.db").SessionStore
        load = store.load

        def counted(held: object) -> object:
            loads.append(held)
            return load(held)

        monkeypatch.setattr(store, "load", counted)
        order.press()
        assert loads == []
        order.press()
        assert len(loads) == 1


class TestOtherContent:
    """A spent number with other content brings the form back with the reason."""

    def test_the_text_stays_and_the_next_press_runs(self, order: Shown) -> None:
        order.press()
        with capture_signals(action_refused) as recorder:
            told = order.back(order.filled(title="b").press())
        assert told.errors[0].startswith(SENT)
        assert 'value="b"' in told.html
        assert written() == ["a"]
        [event] = recorder
        assert event.kwargs["error"].code == "finished"
        assert told.filled(title="b").press().status_code == 302
        assert written() == ["a", "b"]

    def test_a_partial_answer_is_an_invalid_form(self, order: Shown) -> None:
        order.press()
        answer = order.filled(title="b").press(partial=True)
        assert (answer.status_code, answer["X-Next-Form"]) == (200, "invalid")
        assert answer.json()["form"]["valid"] is False

    def test_the_reason_is_the_only_error(self, visitor: Client) -> None:
        form = opened(visitor, nth=_UNIQUE).filled(name="red")
        form.press()
        assert form.press()["Location"] == "/done/"
        Group.objects.create(name="blue")
        told = form.back(form.filled(name="blue").press())
        assert [error.startswith(SENT) for error in told.errors] == [True]

    def test_a_file_counts_by_its_name_and_its_size(self, order: Shown) -> None:
        def press(name: str, size: int) -> int:
            doc = SimpleUploadedFile(name, b"x" * size)
            return order.filled(doc=doc).press().status_code

        sent = [("a.txt", 1), ("a.txt", 1), ("a.txt", 2), ("b.txt", 1)]
        assert [press(*file) for file in sent] == [302, 302, 200, 200]
        assert written() == ["a"]

    def test_every_file_of_one_field_counts(self, order: Shown) -> None:
        def press(*sizes: int) -> int:
            docs = [SimpleUploadedFile("a.txt", b"x" * size) for size in sizes]
            return order.filled(doc=docs).press().status_code

        sent = [(1, 1), (1, 1), (1, 2), (2, 1)]
        assert [press(*sizes) for sizes in sent] == [302, 302, 200, 200]

    def test_a_text_is_no_file_of_its_name_and_size(self, order: Shown) -> None:
        doc = SimpleUploadedFile("a.txt", b"x")
        assert order.filled(upload=doc).press().status_code == 302
        assert order.filled(upload=["a.txt", "1"]).press().status_code == 200

    def test_a_handler_that_edits_the_post_changes_no_content(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, "/open/", nth=_TIDY).filled(title="a")
        assert [form.press()["Location"] for _ in range(2)] == ["/done/"] * 2
        assert written() == ["tidied"]

    def test_an_action_without_a_form_leads_back(self, visitor: Client) -> None:
        form = opened(visitor, nth=_LIKE).filled(kind="up")
        form.press()
        answer = form.filled(kind="down").press()
        assert (answer.status_code, answer["Location"]) == (302, "/order/")
        assert form.back(visitor.get("/order/")).messages[0].startswith(SENT)
        assert written() == ["up"]

    def test_the_runtime_leads_back_too(self, visitor: Client) -> None:
        form = opened(visitor, nth=_LIKE).filled(kind="up")
        form.press()
        [visit] = form.filled(kind="down").press(partial=True).json()["ops"]
        assert (visit["op"], visit["refused"]) == ("visit", True)

    def test_a_formset_says_why_and_nothing_else(self, visitor: Client) -> None:
        form = opened(visitor, "/rows/").filled(**{"form-0-title": "a"})
        assert [form.press().status_code for _ in range(2)] == [302, 302]
        told = form.back(form.filled(**{"form-0-title": "no"}).press())
        assert [error.startswith(SENT) for error in told.errors] == [True]
        assert 'value="no"' in told.html
        assert written() == ["a"]


class TestVisitor:
    """The answer goes back only to who posted the form."""

    @pytest.mark.parametrize("kind", [Client, returning], ids=["new", "returning"])
    def test_a_stranger_with_the_number_gets_no_answer(self, kind) -> None:
        form = opened(kind()).filled(title="a")
        form.press()
        stranger = kind()
        opened(stranger)
        told = form.back(form.by(stranger).press())
        assert told.errors[0].startswith(SENT)
        assert written() == ["a"]

    def test_the_next_session_of_one_browser_gets_no_answer(self, order: Shown) -> None:
        order.press()
        another, name = returning(), settings.CSRF_COOKIE_NAME
        another.cookies[name] = order.client.cookies[name].value
        assert order.back(order.by(another).press()).errors[0].startswith(SENT)
        assert written() == ["a"]

    def test_a_session_the_first_press_started_changes_no_owner(self) -> None:
        form = opened(Client(), "/enter/", nth=_REMEMBER)
        form.press()
        assert settings.SESSION_COOKIE_NAME in form.client.cookies
        assert form.press()["Location"] == "/done/"
        assert written() == ["seen"]

    @_ENGINES
    def test_a_session_of_signed_cookies_changes_no_owner_either(
        self, engine: str
    ) -> None:
        with override_settings(SESSION_ENGINE=f"{_SESSIONS}.{engine}"):
            client = Client()
            opened(client, "/enter/", nth=_REMEMBER).press()
            form = opened(client, "/enter/", nth=_REMEMBER)
            assert [form.press()["Location"] for _ in range(2)] == ["/done/"] * 2
        assert written() == ["seen", "seen"]

    def test_no_override_of_the_backend_hands_it_over(self, order: Shown) -> None:
        with override_next_settings(FORM_RUN_BACKEND=_served(Impatient)):
            order.press()
            assert order.filled(title="b").press()["Location"] == "/done/"
            stranger = returning()
            assert order.back(order.by(stranger).press()).errors[0].startswith(SENT)

    def test_a_visitor_who_proves_nothing_gets_none(self) -> None:
        meta = form_action_manager.get_action_meta("like", page_path=_page())
        backend = form_action_manager.default_backend
        met = []
        for _ in range(2):
            data = {NUMBER: "n" * 16}
            request = RequestFactory().post("/", data)
            with FormRun.of(backend, request, meta) as run:
                ends = run.end("answer", has_form=False)
                met.append(run.refusal)
            for end in ends:
                end()
        assert met == [None, "finished"]

    def test_a_submission_that_holds_nothing_ends_nothing(self) -> None:
        with FormRun() as run:
            assert run.end("answer", has_form=True) == []
            assert run.finish("answer") == []

    def test_a_signed_in_user_without_a_session_gets_it(self) -> None:
        user = User.objects.create_user("api")
        meta = form_action_manager.get_action_meta("like", page_path=_page())
        backend = form_action_manager.default_backend
        for _ in range(2):
            request = RequestFactory().post("/", {NUMBER: "n" * 16})
            request.user = user
            run = FormRun.of(backend, request, meta)
            for end in run.end("answer", has_form=False):
                end()
        assert run.met.raw.content == b"answer"

    def test_nothing_the_visitor_typed_reaches_the_store(
        self, order: Shown, monkeypatch
    ) -> None:
        kept = []
        keep = CacheFormRunBackend.finish

        def noted(self, slot, value, record, timeout=None) -> None:
            kept.append(repr((slot, record)))
            keep(self, slot, value, record, timeout)

        monkeypatch.setattr(CacheFormRunBackend, "finish", noted)
        order.filled(title="hunter2").press()
        assert "hunter2" not in kept[0]
        assert order.client.session.session_key not in kept[0]

    def test_what_the_store_holds_is_keyed_by_the_secret(self) -> None:
        shaper = form_action_manager.default_backend.shaper
        request = RequestFactory(CSRF_COOKIE="held").post("/", {"title": "a"})
        sent = Submission.of(shaper, request)
        with override_settings(SECRET_KEY="another"):
            other = Submission.of(shaper, request)
        assert len(sent.owners) == len(other.owners) == 1
        assert sent.owners != other.owners
        assert sent.content != other.content


class TestStartedSession:
    """A session the first press started reaches the repeat when its answer was lost."""

    def _repeated(
        self, *, dead: bool = False, **typed: str
    ) -> tuple[Client, HttpResponse]:
        client = Client()
        form = opened(client, "/enter/", nth=_REMEMBER).filled(**typed)
        held = cookies_of(client)
        if dead:
            held[settings.SESSION_COOKIE_NAME] = "d" * 32
        form.by(_late(held)).press()
        late = _late(held)
        return late, form.by(late).press()

    @pytest.mark.parametrize("engine", ["db", "cache"])
    @pytest.mark.parametrize("typed", [{}, {"save": "1"}], ids=["left", "saved"])
    @pytest.mark.parametrize("dead", [False, True], ids=["none", "dead"])
    @pytest.mark.parametrize("ahead", [[], [SESSION_FIRST]], ids=["lazy", "read"])
    def test_the_repeat_gets_it(
        self, engine: str, typed: dict[str, str], ahead: list[str], *, dead: bool
    ) -> None:
        with override_settings(
            SESSION_ENGINE=f"{_SESSIONS}.{engine}",
            MIDDLEWARE=[*settings.MIDDLEWARE, *ahead],
        ):
            late, answer = self._repeated(dead=dead, **typed)
            assert answer["Location"] == "/done/"
            assert settings.SESSION_COOKIE_NAME in answer.cookies
            assert late.session["seen"] == 1
        assert written() == ["seen"]

    def test_a_dead_session_that_was_replaced_changes_no_owner(self) -> None:
        client = Client()
        form = opened(client, "/enter/", nth=_REMEMBER)
        client.cookies[settings.SESSION_COOKIE_NAME] = "d" * 32
        assert [form.press()["Location"] for _ in range(2)] == ["/done/"] * 2
        assert client.session["seen"] == 1
        assert written() == ["seen"]

    def test_a_session_that_lives_in_its_cookie_is_not_kept(self) -> None:
        engine = f"{_SESSIONS}.signed_cookies"
        with override_settings(SESSION_ENGINE=engine):
            _late_client, answer = self._repeated()
        assert answer["Location"] == "/done/"
        assert settings.SESSION_COOKIE_NAME not in answer.cookies
        assert written() == ["seen"]

    def test_the_two_presses_share_one_session(self) -> None:
        self._repeated()
        assert Session.objects.count() == 1

    def test_a_repeat_with_other_content_gets_it_too(self) -> None:
        client = Client()
        form = opened(client, "/enter/", nth=_REMEMBER)
        held = cookies_of(client)
        form.press()
        late = _late(held)
        form.by(late).filled(other="1").press()
        assert late.session["seen"] == 1

    def test_a_repeat_whose_answer_is_not_kept_gets_it_too(self) -> None:
        ANSWERS.append(HttpResponse("x" * 300_000))
        late, answer = self._repeated()
        assert answer["Location"] == "/enter/"
        assert late.session["seen"] == 1

    def test_a_session_left_empty_is_not_stored(self) -> None:
        _late_client, answer = self._repeated(drop="1")
        assert answer["Location"] == "/done/"
        assert not Session.objects.exists()

    def test_a_session_he_had_before_is_not_kept(self, visitor: Client) -> None:
        form = opened(visitor, "/enter/", nth=_REMEMBER)
        form.press()
        meta = form_action_manager.get_action_meta("remember", page_path=_page("enter"))
        assert claim_run(run_slot(meta.uid, form.number)).session == ""

    def test_a_stranger_with_the_number_does_not(self) -> None:
        form = opened(Client(), "/enter/", nth=_REMEMBER)
        form.press()
        stranger = Client()
        opened(stranger)
        answer = form.by(stranger).press()
        [message] = form.by(stranger).back(stranger.get("/order/")).messages
        assert message.startswith(SENT)
        assert "seen" not in stranger.session
        assert settings.SESSION_COOKIE_NAME not in answer.cookies

    def test_a_visitor_keeps_the_session_he_has(self) -> None:
        client = Client()
        form = opened(client, "/enter/", nth=_REMEMBER)
        held = cookies_of(client)
        form.press()
        own = returning()
        own.cookies.load(held)
        key = own.session.session_key
        assert form.by(own).press()["Location"] == "/done/"
        assert own.session.session_key == key

    def test_a_session_that_is_gone_is_not_brought_back(self) -> None:
        client = Client()
        form = opened(client, "/enter/", nth=_REMEMBER)
        held = cookies_of(client)
        form.press()
        Session.objects.all().delete()
        answer = form.by(_late(held)).press()
        assert answer["Location"] == "/done/"
        assert settings.SESSION_COOKIE_NAME not in answer.cookies

    def test_a_store_that_fails_costs_the_repeat_its_session_alone(
        self, monkeypatch, caplog
    ) -> None:
        store = import_module(f"{_SESSIONS}.db").SessionStore
        save, failing = store.save, [True]

        def flaky(self, **kwargs: object) -> None:
            if failing:
                failing.pop()
                raise ConnectionError
            save(self, **kwargs)

        monkeypatch.setattr(store, "save", flaky)
        late, answer = self._repeated()
        assert answer["Location"] == "/done/"
        assert "seen" not in late.session
        assert "was not kept for a repeat" in caplog.text
        assert written() == ["seen"]


class TestTwoAnswers:
    """The browser that gets both answers, in the order they end, keeps the first's."""

    def _held(self, cookie: str) -> tuple[Shown, dict[str, str]]:
        client = returning() if cookie == "live" else Client()
        form = opened(client, "/enter/", nth=_REMEMBER)
        dead = {COOKIE: "d" * 32} if cookie == "dead" else {}
        return form, {**cookies_of(client), **dead}

    @pytest.mark.parametrize(
        ("stack", "engine", "told", "when", "cookie"),
        [
            (*case, cookie)
            for case in SAVED
            for cookie in ("none", "live", "dead")
            if (case[1], cookie) != (IN_COOKIE, "dead")
        ],
    )
    def test_its_session_is_that_of_the_action(
        self, stack: str, engine: str, when: str, cookie: str, *, told: bool
    ) -> None:
        with around(stack, engine, stored_messages=told):
            form, held = self._held(cookie)
            presses = Presses(held)
            other = form.filled(more="1") if told else form
            answer = presses.twice(
                when,
                lambda browser: form.by(browser).press(),
                lambda browser: other.by(browser).press(),
            )
            assert answer.status_code == (200 if when in RUNNING else 302)
            assert presses.session["seen"] == (2 if cookie == "live" else 1)
            read = told and when not in RUNNING
            assert ("_messages" in presses.session) is read
        assert written() == ["seen"]

    @pytest.mark.parametrize(
        ("stack", "engine", "when"),
        [
            (*case, when)
            for case in SURROUNDINGS
            for when in WHENS
            if when != "trailing" or case in SPARED
        ],
    )
    @pytest.mark.parametrize(
        ("kind", "nth", "typed"),
        [
            pytest.param(Client, 0, {"title": "ada"}, id="signup"),
            pytest.param(returning, 0, {"title": "ada"}, id="login"),
            pytest.param(returning, _LEAVE, {}, id="logout"),
            pytest.param(returning, _LEAVE, {"basket": "1"}, id="logout-and-writes"),
        ],
    )
    def test_it_is_signed_in_or_out(
        self,
        when: str,
        stack: str,
        engine: str,
        kind: Callable[[], Client],
        nth: int,
        typed: dict[str, str],
    ) -> None:
        user, signed = User.objects.create_user("ada"), nth != _LEAVE
        with around(stack, engine):
            client = kind()
            if not signed:
                client.force_login(user)
            form = opened(client, "/enter/", nth=nth).filled(**typed)
            presses = Presses(cookies_of(client))

            def send(browser: Client) -> HttpResponse:
                return form.by(browser).press()

            presses.twice(when, send, send)
            assert (SESSION_KEY in presses.session) is signed
            assert ("basket" in presses.session) is ("basket" in typed)
        assert len(written()) == (1 if when in RUNNING else 2)

    @pytest.mark.parametrize("cookie", ["none", "live", "dead"])
    @pytest.mark.parametrize("engine", ["db", "cache", "signed_cookies"])
    @pytest.mark.parametrize("typed", ["drop", "flush"])
    def test_a_session_emptied_by_hand_is_no_logout(
        self, cookie: str, engine: str, typed: str
    ) -> None:
        with around("bare", engine):
            form, held = self._held(cookie)
            presses = Presses(held)
            for _ in range(2):
                presses.press(lambda late: form.by(late).filled(**{typed: "1"}).press())
        assert written() == ["seen"]

    def test_a_login_ahead_of_the_action_is_not_its_own(self) -> None:
        User.objects.create_user("ada")
        form = opened(Client(), nth=_LIKE)
        presses = Presses(cookies_of(form.client))
        with around("signs"):
            for _ in range(2):
                presses.press(lambda late: form.by(late).press())
            assert SESSION_KEY in presses.session
        assert written() == ["like"]

    def test_a_key_changed_ahead_of_the_action_keeps_its_cookie(self) -> None:
        form, held = self._held("live")
        presses = Presses(held)
        with around("cycles"):
            for _ in range(2):
                presses.press(lambda late: form.by(late).press())
                presses.held = dict(presses.jar)
            assert presses.session["seen"] == 2
        assert written() == ["seen"]

    def test_a_dead_cookie_tells_the_client_router(self) -> None:
        form, held = self._held("dead")
        presses = Presses(held)
        ANSWERS.append(HttpResponse("in"))
        form = opened(form.client, "/open/", nth=_GREET)
        first, again = (
            presses.press(lambda late: form.by(late).press()) for _ in range(2)
        )
        assert COOKIE not in again.cookies
        assert again.get("X-Next-Router") == "clear"
        assert first.content == again.content

    @pytest.mark.parametrize("cookie", ["none", "live", "dead"])
    @pytest.mark.parametrize("when", ["after", "during"])
    def test_a_middleware_takes_back_what_it_wrote(
        self, cookie: str, when: str
    ) -> None:
        form, held = self._held(cookie)
        presses = Presses(held)

        def send(browser: Client) -> HttpResponse:
            return form.by(browser).press()

        with around("takes"):
            presses.twice(when, send, send)
        assert "started" not in presses.session
        assert written() == ["seen"]

    @pytest.mark.parametrize("engine", ["db", "signed_cookies"])
    @pytest.mark.parametrize("typed", [{}, {"save": "1"}], ids=["by-user", "by-csrf"])
    def test_a_logout_ahead_of_a_repeat_holds(
        self, engine: str, typed: dict[str, str]
    ) -> None:
        user = User.objects.create_user("ada")
        with around("blocks", engine):
            client = Client()
            client.force_login(user)
            form = opened(client, "/enter/", nth=_REMEMBER).filled(**typed)
            presses = Presses(cookies_of(client))
            for blocked in ([], [True]):
                BLOCKED.extend(blocked)
                presses.press(lambda late: form.by(late).press())
            assert SESSION_KEY not in presses.session
        assert written() == ["seen"]

    def test_a_session_under_another_cookie_stays_apart(self) -> None:
        client = Client()
        client.force_login(User.objects.create_user("ada"))
        form = opened(client, nth=_LIKE)
        presses = Presses(cookies_of(client))
        with in_the_office():
            for _ in range(2):
                presses.press(lambda late: form.by(late).press())
        assert written() == ["like"]
        assert presses.jar[COOKIE] == presses.held[COOKIE]
        assert presses.jar[OFFICE] != presses.held[COOKIE]

    @pytest.mark.parametrize("stack", ["bare", "notes", "every"])
    def test_a_press_that_waited_and_runs_reads_what_was_written(
        self, stack: str
    ) -> None:
        form, held = self._held("live")
        presses = Presses(held)
        ANSWERS.append(HttpResponse(status=204))

        def send(browser: Client) -> HttpResponse:
            return form.by(browser).press()

        with around(stack):
            presses.twice("waiting", send, send)
        assert presses.session["seen"] == 3
        assert written() == ["seen", "seen"]


class TestUsedUp:
    """A repeat whose first press used up its right or its row is told of the run."""

    @pytest.fixture()
    def spent(self, visitor: Client) -> Shown:
        Group.objects.create(name="open")
        return opened(visitor, "/spent/").filled(title="a")

    @pytest.mark.parametrize("asked", ["right", "led", "row", "page"])
    @pytest.mark.parametrize("partial", [False, True], ids=["document", "partial"])
    def test_other_content_leads_back_with_the_reason(
        self, spent: Shown, asked: str, *, partial: bool
    ) -> None:
        form = spent.filled(asked=asked)
        assert form.press().status_code == 302
        with capture_signals(action_refused, form_access_denied) as recorder:
            answer = form.filled(title="b").press(partial=partial)
        if partial:
            [visit] = answer.json()["ops"]
            assert (visit["op"], visit["href"]) == ("visit", "/spent/")
        else:
            assert (answer.status_code, answer["Location"]) == (302, "/spent/")
        told = form.back(form.client.get("/spent/")).messages
        assert [text.startswith(SENT) for text in told] == [True]
        [event] = recorder
        assert (event.signal, event.kwargs["error"].code) == (
            action_refused,
            "finished",
        )
        assert written() == ["a"]

    def test_an_answer_that_was_not_kept_does_too(self, spent: Shown) -> None:
        ANSWERS.append(HttpResponse("x" * 300_000))
        form = spent.filled(asked="right")
        assert [form.press().status_code for _ in range(2)] == [200, 302]

    def test_a_press_under_way_is_told_so(self, spent: Shown) -> None:
        form = spent.filled(asked="right")
        told: list[HttpResponse] = []
        DURING.append(lambda: told.append(form.press()))
        form.press()
        shown = form.back(told[0])
        assert shown.messages[0].startswith(BUSY)
        assert shown.number == form.number

    @pytest.mark.parametrize(("asked", "status"), [("right", 403), ("page", 404)])
    def test_a_first_press_is_denied_as_before(
        self, spent: Shown, asked: str, status: int
    ) -> None:
        Group.objects.all().delete()
        assert spent.filled(asked=asked).press().status_code == status


class TestUndone:
    """An action that rolled back without an exception did nothing for its number."""

    def test_the_answer_goes_out_and_nothing_announces_it(
        self, order: Shown, caplog
    ) -> None:
        DURING.append(_rolled_back)
        with capture_signals(action_dispatched) as recorder:
            answer = order.press()
        assert (answer.status_code, answer["Location"]) == (302, "/done/")
        assert (written(), recorder.events) == ([], [])
        [warning] = [r for r in caplog.records if r.name == "next.forms.dispatch"]
        assert warning.levelname == "WARNING"
        assert "'order_form'" in warning.getMessage()

    @pytest.mark.parametrize("partial", [False, True], ids=["document", "partial"])
    def test_the_next_press_runs(self, order: Shown, *, partial: bool) -> None:
        DURING.append(_rolled_back)
        for _ in range(3):
            order.press(partial=partial)
        assert written() == ["a"]

    def test_the_page_of_a_none_is_shown_with_a_new_number(self, order: Shown) -> None:
        DURING.append(_rolled_back)
        ANSWERS.append(None)
        told = order.back(order.press())
        assert told.errors == []
        assert told.number not in {None, order.number}

    def test_a_template_rendered_after_the_view_ends_no_run(self, order: Shown) -> None:
        template = engines.all()[0].from_string("<b>undone</b>")
        request = RequestFactory().get("/")
        ANSWERS.append(TemplateResponse(request, template))
        DURING.append(_rolled_back)
        assert order.press().content == b"<b>undone</b>"
        assert order.press()["Location"] == "/done/"
        assert written() == ["a"]

    def test_a_process_that_ends_before_the_commit(self, order: Shown) -> None:
        DURING.append(_killed)
        with pytest.raises(SystemExit):
            order.press()
        assert order.press()["Location"] == "/done/"
        assert written() == ["a"]


class TestFreed:
    """A press that did nothing, or left its form on the screen, frees the number."""

    @pytest.mark.parametrize("partial", [False, True], ids=["document", "partial"])
    @pytest.mark.parametrize("status", [400, 409, 503])
    def test_an_answer_that_is_an_error(
        self, order: Shown, status: int, *, partial: bool
    ) -> None:
        ANSWERS.append(HttpResponse("gateway down", status=status))
        first, again = (order.press(partial=partial) for _ in range(2))
        assert (first.status_code, first.content) == (status, b"gateway down")
        assert again.status_code < 400
        assert written() == ["a", "a"]

    def test_an_invalid_form(self, order: Shown) -> None:
        wrong = order.back(order.filled(title="").press())
        assert wrong.number not in {None, order.number}
        assert order.press().status_code == 302
        assert written() == ["a"]

    def test_a_refusal_of_the_handler(self, order: Shown) -> None:
        ANSWERS.append(ValidationError("Taken."))
        assert order.back(order.press()).errors == ["Taken."]
        assert order.press().status_code == 302
        assert written() == ["a"]

    def test_a_denial(self, order: Shown) -> None:
        CLOSED.append("gate")
        assert order.press().status_code == 403
        CLOSED.clear()
        assert order.press().status_code == 302

    def test_an_origin_that_names_no_page(self, order: Shown) -> None:
        astray = order.filled(_next_form_origin="//elsewhere/")
        assert astray.press().status_code == 400
        assert order.press().status_code == 302

    def test_an_exception_before_the_commit(self, order: Shown) -> None:
        order.client.raise_request_exception = False
        ANSWERS.append(ConnectionError())
        assert [order.press().status_code for _ in range(2)] == [500, 302]
        assert written() == ["a"]

    def test_an_action_without_a_transaction_that_raises(self, visitor: Client) -> None:
        visitor.raise_request_exception = False
        form = opened(visitor, "/open/")
        ANSWERS.append(ConnectionError())
        assert [form.press().status_code for _ in range(3)] == [500, 302, 302]
        assert written() == ["unguarded", "unguarded"]

    @pytest.mark.parametrize(
        "answer",
        [
            pytest.param(lambda: StreamingHttpResponse([b"x"]), id="stream"),
            pytest.param(lambda: FileResponse(b"x"), id="file"),
            pytest.param(
                lambda: HttpResponse(
                    b"x", headers={"Content-Disposition": "Attachment; filename=a"}
                ),
                id="attachment",
            ),
            pytest.param(lambda: HttpResponse(status=204), id="no-content"),
            pytest.param(lambda: HttpResponse(status=205), id="reset-content"),
        ],
    )
    def test_an_answer_that_leaves_the_page(
        self, order: Shown, answer: Callable[[], HttpResponse]
    ) -> None:
        ANSWERS.extend([answer(), answer()])
        for _ in range(2):
            order.press()
        assert written() == ["a", "a"]

    def test_an_action_without_a_form_that_answers_nothing(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, nth=_LIKE)
        ANSWERS.extend([None, None])
        assert [form.press().status_code for _ in range(2)] == [204, 204]
        assert written() == ["like", "like"]

    def test_the_runtime_shows_that_form_anew(self, visitor: Client) -> None:
        form = opened(visitor, nth=_LIKE)
        ANSWERS.extend([None, None])
        first, again = (form.press(partial=True) for _ in range(2))
        assert [first.status_code, again.status_code] == [200, 200]
        assert form.press().status_code == 200
        assert written() == ["like"]

    def test_a_dead_session_is_no_logout(self) -> None:
        client = returning()
        form = opened(client, "/open/", nth=_GREET)
        import_module(settings.SESSION_ENGINE).SessionStore(
            client.cookies[settings.SESSION_COOKIE_NAME].value
        ).delete()
        dead = client.cookies.output()
        for _ in range(2):
            client.cookies.load(dead.replace("Set-Cookie: ", ""))
            form.press()
        assert written() == ["guest"]


class TestLanded:
    """An action that committed never runs again, whatever failed after it."""

    def test_a_render_that_raises(self, order: Shown) -> None:
        order.client.raise_request_exception = False
        ANSWERS.append(None)
        CLOSED.append("late")
        assert [order.press().status_code for _ in range(2)] == [500, 500]
        CLOSED.clear()
        assert order.press().status_code == 200
        assert written() == ["a"]

    def test_a_commit_hook_that_raises(self, order: Shown) -> None:
        DURING.append(lambda: transaction.on_commit(fail_call))
        assert [order.press().status_code for _ in range(2)] == [302, 302]
        assert written() == ["a"]

    def test_a_transaction_around_the_request(self, order: Shown) -> None:
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, _OUTER]):
            form = _reloaded(order)
            assert [form.press().status_code for _ in range(2)] == [302, 302]
        assert written() == ["a"]

    def test_a_transaction_that_is_still_open_ends_no_run(self, order: Shown) -> None:
        with transaction.atomic():
            order.press()
            assert BUSY in order.press().content.decode()
        assert order.press().status_code == 302
        assert written() == ["a"]

    def test_a_rollback_around_the_action_drops_its_commit_hooks(
        self, order: Shown
    ) -> None:
        sent: list[str] = []
        DURING.append(lambda: transaction.on_commit(lambda: sent.append("mail")))
        with transaction.atomic(), transaction.atomic():
            order.press()
            transaction.set_rollback(True)
        assert (sent, written()) == ([], [])

    @pytest.mark.parametrize("mode", [True, "writes", False])
    def test_every_mode_of_the_transaction(self, order: Shown, mode: object) -> None:
        with override_next_settings(TRANSACTIONS={"UNSAFE": mode}):
            assert [order.press().status_code for _ in range(2)] == [302, 302]
        assert written() == ["a"]


class TestUnderWay:
    """A press that meets the first one still running is told to wait."""

    def _pressed_during(self, form: Shown, **options: object) -> HttpResponse:
        told: list[HttpResponse] = []
        DURING.append(lambda: told.append(form.press(**options)))
        form.press()
        return told[0]

    def test_the_form_keeps_its_number(self, order: Shown) -> None:
        told = order.back(self._pressed_during(order))
        assert told.errors[0].startswith(BUSY)
        assert told.number == order.number
        assert told.filled(title="a").press()["Location"] == "/done/"
        assert written() == ["a"]

    @pytest.mark.parametrize("partial", [True, "box"], ids=["form", "zone"])
    def test_the_runtime_gets_a_conflict(
        self, order: Shown, *, partial: bool | str
    ) -> None:
        answer = self._pressed_during(order, partial=partial)
        assert (answer.status_code, answer["Retry-After"]) == (409, "1")
        assert answer["Content-Type"].startswith(CONTENT_TYPE)
        assert "no-store" in answer["Cache-Control"]
        assert answer["X-Next-Form"] == "running"
        envelope = answer.json()
        assert envelope.get("form") is None
        [morph] = envelope["ops"]
        assert BUSY in morph["html"]
        assert f'name="{NUMBER}" value="{order.number}"' in morph["html"]

    def test_the_hook_of_an_invalid_form_is_not_asked(self, visitor: Client) -> None:
        form = opened(visitor, "/hooked/").filled(title="a")
        assert form.filled(title="").press().status_code == 422
        assert self._pressed_during(form, partial=True).status_code == 409
        assert form.filled(title="b").press().status_code == 422
        assert written() == ["a"]

    def test_an_action_without_a_form_shows_its_page(self, visitor: Client) -> None:
        form = opened(visitor, nth=_LIKE)
        told = form.back(self._pressed_during(form))
        assert told.messages[0].startswith(BUSY)
        assert told.number == form.number
        assert written() == ["like"]

    def test_a_route_without_a_page_is_led_back_to(self, visitor: Client) -> None:
        pageless = "/_next/csrf/"
        form = opened(visitor, "/open/").filled(_next_form_origin=pageless)
        answer = self._pressed_during(form)
        assert (answer.status_code, answer["Location"]) == (302, pageless)
        assert written() == ["unguarded"]

    def test_the_runtime_is_told_of_an_action_without_a_form(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, nth=_LIKE)
        answer = self._pressed_during(form, partial=True)
        assert answer.status_code == 409
        assert "toast" in [patch["op"] for patch in answer.json()["ops"]]

    def test_a_validate_pass_takes_and_meets_nothing(self, order: Shown) -> None:
        answer = self._pressed_during(order, partial=True, headers=_BLUR)
        assert answer.status_code == 200
        assert BUSY not in answer.content.decode()
        order.press(partial=True, headers=_BLUR)
        assert written() == ["a"]

    def test_a_validate_pass_runs_no_action_without_a_form(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, nth=_LIKE)
        answer = form.press(partial=True, headers={"X-Next-Validate": "kind"})
        assert (answer.status_code, answer.json()["ops"]) == (200, [])
        assert written() == []
        assert form.press(partial=True).status_code == 200
        assert written() == ["like"]

    @pytest.mark.parametrize("partial", [True, "box"], ids=["form", "zone"])
    def test_a_message_waits_for_an_answer_the_runtime_never_drops(
        self, order: Shown, *, partial: bool | str
    ) -> None:
        like = replace(order, nth=_LIKE)
        for kind in ("like", "other"):
            assert like.filled(kind=kind).press().status_code == 302
        told = [
            [
                op["text"].startswith(SENT)
                for op in order.filled(title="")
                .press(partial=partial, headers=headers)
                .json()["ops"]
                if op["op"] == "toast"
            ]
            for headers in (_BLUR, {})
        ]
        assert told == [[], [True]]
        assert opened(order.client).messages == []

    def test_a_validate_pass_asks_no_store(self, order: Shown, monkeypatch) -> None:
        calls = spied_store(monkeypatch)
        order.press(partial=True, headers=_BLUR)
        assert calls == []

    def test_the_other_forms_of_the_page_get_numbers_of_their_own(
        self, order: Shown
    ) -> None:
        html = self._pressed_during(order).content.decode()
        numbers = [Shown(order.client, html, nth).number for nth in range(5)]
        assert numbers[0] == order.number
        assert len(set(numbers)) == 5

    def test_a_press_killed_after_its_commit_holds_the_form_for_the_lease(
        self, order: Shown, monkeypatch
    ) -> None:
        DURING.append(lambda: transaction.on_commit(_killed))
        with pytest.raises(SystemExit):
            order.press()
        assert BUSY in order.press().content.decode()
        assert written() == ["a"]
        movable_clocks(monkeypatch)(301)
        assert order.press().status_code == 302

    def test_a_press_past_its_lease_leaves_the_next_one_its_end(
        self, order: Shown, monkeypatch
    ) -> None:
        later = movable_clocks(monkeypatch)

        def overtaken() -> None:
            later(301)
            ANSWERS.append(HttpResponse("second"))
            assert order.press().content == b"second"
            ANSWERS.append(HttpResponse("first"))

        DURING.append(overtaken)
        assert order.press().content == b"first"
        assert order.press().content == b"second"
        assert written() == ["a", "a"]

    @pytest.mark.parametrize("freed", [True, False], ids=["freed", "goes-on"])
    def test_a_backend_that_waits(
        self, order: Shown, monkeypatch, *, freed: bool
    ) -> None:
        then = staticmethod(caches["default"].clear) if freed else None
        monkeypatch.setattr(Waiting, "then", then)
        with override_next_settings(FORM_RUN_BACKEND=_served(Waiting)):
            told = self._pressed_during(order)
        assert (BUSY in told.content.decode()) is not freed
        assert written() == ["a"] * (2 if freed else 1)

    def test_a_repeat_that_waited_gets_the_first_answer(
        self, order: Shown, monkeypatch
    ) -> None:
        store = caches["default"]
        meta = form_action_manager.get_action_meta("order_form", page_path=_page())
        slot = run_slot(meta.uid, order.number)
        order.press()
        ended = store.get(slot)
        store.delete(slot)
        claim_run(slot)
        monkeypatch.setattr(
            Waiting, "then", staticmethod(lambda: store.set(slot, ended))
        )
        with override_next_settings(FORM_RUN_BACKEND=_served(Waiting)):
            assert order.press()["Location"] == "/done/"
        assert written() == ["a"]


class TestOutage:
    """A store that fails leaves the decision to its backend."""

    @pytest.mark.parametrize(("call", "logged"), [("add", 1), ("set", 2)])
    def test_the_action_runs_and_the_log_says_so(
        self, order: Shown, monkeypatch, caplog, call: str, logged: int
    ) -> None:
        monkeypatch.setattr(caches["default"], call, fail_call)
        assert order.press().status_code == 302
        assert written() == ["a"]
        raised = [record.exc_info[0] for record in caplog.records]
        assert raised == [ConnectionError] * logged

    @pytest.mark.parametrize("partial", [False, True], ids=["page", "runtime"])
    def test_a_marked_repeat_runs_nothing_until_the_store_is_back(
        self, order: Shown, monkeypatch, caplog, *, partial: bool
    ) -> None:
        with monkeypatch.context() as patched:
            patched.setattr(caches["default"], "add", fail_call)
            refused = order.press(partial=partial, headers=_MARKED)
        assert (refused.status_code, written()) == (503, [])
        assert "The store of the form runs failed" in caplog.text
        assert "refused a repeat" in caplog.text
        assert "may run" not in caplog.text
        for _ in range(2):
            answer = order.press(partial=partial, headers=_MARKED)
            assert answer.status_code in {200, 302}
        assert written() == ["a"]

    @pytest.mark.parametrize("partial", [False, True], ids=["page", "runtime"])
    def test_a_marked_repeat_without_a_number_runs_nothing(
        self, order: Shown, caplog, *, partial: bool
    ) -> None:
        unnamed = order.filled(**{NUMBER: ""})
        refused = unnamed.press(partial=partial, headers=_MARKED)
        assert (refused.status_code, written()) == (503, [])
        assert "refused a repeat" in caplog.text
        assert unnamed.press(partial=partial).status_code in {200, 302}
        assert written() == ["a"]

    def test_a_marked_validate_pass_without_a_number_still_checks_the_form(
        self, order: Shown
    ) -> None:
        unnamed = order.filled(**{NUMBER: ""})
        answer = unnamed.press(partial=True, headers={**_BLUR, **_MARKED})
        assert (answer.status_code, written()) == (200, [])

    def test_a_marked_repeat_of_a_repeatable_action_runs_again(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, "/free/", nth=2)
        assert form.number is None
        for _ in range(2):
            assert form.press(headers=_MARKED).status_code == 302
        assert written() == ["free", "free"]

    def test_a_process_that_ends_while_it_asks_is_no_outage(
        self, order: Shown, monkeypatch
    ) -> None:
        monkeypatch.setattr(caches["default"], "add", lambda *_args: _killed())
        with pytest.raises(SystemExit):
            order.press()
        assert written() == []

    def test_a_number_that_could_not_be_freed(
        self, order: Shown, monkeypatch, caplog
    ) -> None:
        with monkeypatch.context() as patched:
            patched.setattr(caches["default"], "delete", fail_call)
            assert order.filled(title="").press().status_code == 200
        assert "not freed" in caplog.text
        assert BUSY in order.press().content.decode()

    def test_a_backend_that_refuses(self, order: Shown, monkeypatch) -> None:
        monkeypatch.setattr(caches["default"], "add", fail_call)
        with (
            override_next_settings(FORM_RUN_BACKEND=_served(Strict)),
            pytest.raises(PermissionError),
        ):
            order.press()
        assert written() == []

    def test_a_backend_that_repeats_nothing(self, order: Shown) -> None:
        with override_next_settings(FORM_RUN_BACKEND=_served(Strict)):
            order.press()
            assert order.back(order.press()).errors[0].startswith(SENT)


_KEY = "_next_form_key"
_KEYLESS = 9


def _listed(form: Shown, answer: HttpResponse, first: int) -> list[Shown]:
    """Return the three forms of the list whose first form is `first`."""
    html = shown(answer)
    # A zone holds the forms of one list alone, a page every list ahead of it too.
    start = 0 if html.count("<form") == 3 else first
    return [Shown(form.client, html, start + nth) for nth in range(3)]


class TestRepeatedForm:
    """Of the forms of a list only the one that was sent gets its answer back."""

    @pytest.mark.parametrize("partial", [False, True, "zone"], ids=str)
    @pytest.mark.parametrize("headers", [{}, _BLUR], ids=["send", "blur"])
    @pytest.mark.parametrize(
        ("name", "first", "fresh"),
        [("item_form", 0, None), ("named_form", 3, "given")],
        ids=["built", "of-the-page"],
    )
    def test_the_others_show_neither_its_value_nor_its_error(
        self, visitor: Client, name: str, first: int, fresh, headers, *, partial
    ) -> None:
        form = opened(visitor, "/list/", first + 1).filled(title="x")
        zone = name if partial == "zone" else partial
        answer = form.press(partial=zone, headers=headers if partial else {})
        rows = _listed(form, answer, first)
        assert [row.value("title") for row in rows] == [fresh, "x", fresh]
        assert [bool(row.errors) for row in rows] == [False, True, False]
        assert [row.hidden[_KEY] for row in rows] == ["a", "b", "c"]

    @pytest.mark.parametrize("partial", [False, True, "zone"], ids=str)
    @pytest.mark.parametrize(
        ("name", "first", "typed"),
        [("item_form", 0, {"title": "sent"}), ("poke", 6, {})],
        ids=["form", "handler"],
    )
    def test_another_row_is_sent_while_one_runs(
        self, visitor: Client, name: str, first: int, typed: dict, *, partial
    ) -> None:
        form = opened(visitor, "/list/", first + 1).filled(**typed)
        zone = name if partial == "zone" else partial
        told: list[HttpResponse] = []
        DURING.append(lambda: told.append(form.press(partial=zone)))
        form.press()
        rows = _listed(form, told[0], first)
        assert rows[1].number == form.number
        assert form.number not in {rows[0].number, rows[2].number}
        other = {"title": "other"} if typed else {}
        assert rows[2].filled(**other).press()["Location"] == "/done/"
        assert len(written()) == 2

    def test_a_form_without_a_key_is_another_form(self, visitor: Client) -> None:
        keyed = opened(visitor, "/list/", 1).filled(title="x")
        assert keyed.back(keyed.press()).errors
        assert replace(keyed.back(keyed.press()), nth=_KEYLESS).errors == []

    def test_a_send_that_names_no_key_is_shown_in_every_row(
        self, visitor: Client
    ) -> None:
        bare = opened(visitor, "/list/", _KEYLESS).filled(title="x")
        assert _KEY not in bare.hidden
        page = bare.back(bare.press())
        assert [bool(replace(page, nth=nth).errors) for nth in (0, 1, 2)] == [True] * 3


class TestNumbers:
    """Every rendered form carries a number of its own."""

    def test_the_forms_of_one_page_share_a_start(self, visitor: Client) -> None:
        html = visitor.get("/order/").content.decode()
        numbers = [Shown(visitor, html, nth).number for nth in range(5)]
        first = numbers[0]
        assert numbers == [first, *(f"{first}-{nth}" for nth in range(1, 5))]

    def test_two_pages_and_two_forms_of_one_action_run_apart(
        self, visitor: Client
    ) -> None:
        one, twin = opened(visitor, nth=_LIKE), opened(visitor, nth=_LIKE_TWIN)
        same_page = Shown(visitor, one.html, _LIKE_TWIN)
        for form in (one, twin, same_page):
            form.press()
        assert written() == ["like"] * 3

    def test_the_chrome_around_a_form_is_told_from_no_other_render(
        self, visitor: Client
    ) -> None:
        one, other = (visitor.get("/order/").content.decode() for _ in range(2))
        assert one != other
        assert normalise(one, "id") == normalise(other, "id")

    def test_the_render_asks_no_store(self, visitor: Client, monkeypatch) -> None:
        calls = spied_store(monkeypatch)
        visitor.get("/order/")
        assert calls == []

    @pytest.mark.parametrize(
        ("nth", "numbered"),
        [
            pytest.param(0, False, id="meta"),
            pytest.param(1, False, id="form-of-an-action"),
            pytest.param(2, False, id="action"),
            pytest.param(3, False, id="another-window"),
            pytest.param(4, False, id="a-frame"),
            pytest.param(5, True, id="this-window"),
            pytest.param(6, True, id="this-window-in-capitals"),
            pytest.param(7, True, id="empty-target"),
            pytest.param(8, False, id="the-window-of-a-frame"),
            pytest.param(9, False, id="the-parent-of-a-frame"),
        ],
    )
    def test_a_form_that_repeats_on_purpose_carries_none(
        self, visitor: Client, nth: int, *, numbered: bool
    ) -> None:
        form = opened(visitor, "/free/", nth=nth).filled(title="a")
        assert (form.number is not None) is numbered

    @pytest.mark.parametrize("nth", [0, 1, 2])
    def test_a_repeatable_action_reads_no_number(
        self, visitor: Client, nth: int
    ) -> None:
        form = opened(visitor, "/free/", nth=nth)
        form = form.filled(title="a", **{NUMBER: "n" * 16})
        for _ in range(2):
            form.press()
        assert len(written()) == 2

    def test_a_form_without_a_number_runs_as_often_as_it_is_sent(
        self, order: Shown
    ) -> None:
        for _ in range(2):
            order.filled(**{NUMBER: ""}).press()
        assert written() == ["a", "a"]

    @pytest.mark.parametrize("number", ["a" * 15, "a" * 129, "a b" * 8, "ü" * 20])
    def test_a_number_of_another_shape_is_a_bad_request(
        self, order: Shown, number: str
    ) -> None:
        assert order.filled(**{NUMBER: number}).press().status_code == 400
        assert written() == []

    @pytest.mark.parametrize("size", [16, 128])
    def test_a_number_at_either_bound_is_taken(self, order: Shown, size: int) -> None:
        assert order.filled(**{NUMBER: "a" * size}).press().status_code == 302
        assert written() == ["a"]

    def test_a_handler_reads_the_number(self, visitor: Client) -> None:
        form = opened(visitor, nth=_NUMBERED)
        form.press()
        form.filled(**{NUMBER: ""}).press()
        assert written() == [form.number, "none"]


class TestSharedPage:
    """A page for a shared cache is one text for every visitor."""

    def test_two_visitors_get_the_same_bytes(self) -> None:
        first, second = Client().get("/lead/"), Client().get("/lead/")
        assert "public" in first["Cache-Control"]
        assert first.content == second.content
        assert not first.cookies
        assert Shown(Client(), first.content.decode()).number == ""

    def test_a_lazy_page_reads_the_same_twice(self, visitor: Client) -> None:
        with override_next_settings(CSRF_DELIVERY="lazy"):
            first, second = visitor.get("/order/"), visitor.get("/order/")
        assert first.content == second.content

    def test_a_number_of_the_runtime_runs_once(self) -> None:
        form = opened(Client(), "/lead/")
        drawn = {NUMBER: "0f8fad5b-d9cb-469f-a165-70867728950e"}
        form = form.filled(title="a", **drawn)
        for _ in range(2):
            form.press(partial=True)
        assert written() == ["a"]


class TestAgedPage:
    """A page the browser shows again for its age names no number twice."""

    def test_the_runtime_draws_a_number_for_each_visit(self, visitor: Client) -> None:
        form = opened(visitor, "/aged/").filled(title="a")
        assert form.number == ""
        for visit in ("a" * 16, "b" * 16):
            for _ in range(2):
                form.filled(**{NUMBER: visit}).press(partial=True)
        assert written() == ["a", "a"]

    def test_a_form_an_action_shows_again_carries_one(self, visitor: Client) -> None:
        form = opened(visitor, "/aged/")
        assert form.back(form.press()).number

    def test_a_page_built_ahead_of_its_age_loses_it_to_a_number(
        self, visitor: Client
    ) -> None:
        answer = visitor.get("/eager/")
        assert Shown(visitor, answer.content.decode()).number
        assert answer["Cache-Control"] == "private"
        assert visitor.get("/aged/")["Cache-Control"] == "private, max-age=60"


class TestShaperOfAProject:
    """The shaper alone tells whether an answer patches the page or replaces it."""

    @pytest.fixture(autouse=True)
    def _swapping(self, monkeypatch) -> None:
        backend = form_action_manager.default_backend
        monkeypatch.setitem(vars(backend), "shaper", Swapping())

    def test_its_own_header_shows_a_form_of_a_none_anew(self, visitor: Client) -> None:
        form = opened(visitor, nth=_LIKE)
        for _ in range(2):
            ANSWERS[:] = [None]
            answer = form.press(headers={"X-Swap": "true"})
            assert (answer.status_code, b"<form" in answer.content) == (200, True)
        assert written() == ["like"]

    def test_the_header_of_the_runtime_means_nothing_to_it(
        self, visitor: Client
    ) -> None:
        form = opened(visitor, nth=_LIKE)
        ANSWERS.extend([None, None])
        assert [form.press(partial=True).status_code for _ in range(2)] == [204, 204]
        assert written() == ["like", "like"]


class TestTunnel:
    """An action sent over the socket claims the number of its form as over HTTP."""

    def _sent(self, client: Client, **data: str) -> Callable[..., HttpResponse]:
        form = opened(client, "/open/", nth=_SOCKETS)
        meta = form_action_manager.get_action_meta("sockets", page_path=_page("open"))
        backend = form_action_manager.default_backend
        store = import_module(settings.SESSION_ENGINE).SessionStore
        held = cookies_of(client)

        def send(scope: str = "ws") -> HttpResponse:
            secret = held[settings.CSRF_COOKIE_NAME]
            request = RequestFactory(CSRF_COOKIE=secret).post(
                "/", {**form.hidden, **data}
            )
            request.session = store(held.get(settings.SESSION_COOKIE_NAME))
            request.scope = {TRANSPORT_SCOPE_KEY: scope}
            return backend.dispatch(request, meta.uid)

        return send

    @pytest.mark.parametrize("first", ["ws", "http"])
    def test_a_session_an_action_starts_never_reaches_the_socket(
        self, first: str
    ) -> None:
        send = self._sent(Client(), seen="1")
        assert [send(first)["Location"], send()["Location"]] == ["/done/"] * 2
        assert written() == ["sockets"]
        assert Session.objects.exists() is (first == "http")

    def test_a_repeat_runs_once(self, visitor: Client) -> None:
        send = self._sent(visitor)
        assert [send().status_code for _ in range(2)] == [302, 302]
        assert written() == ["sockets"]

    def test_a_refused_rotation_leaves_the_number_to_http(
        self, visitor: Client
    ) -> None:
        User.objects.create_user("ada")
        send = self._sent(visitor, login="ada")
        sent = [send(scope).status_code for scope in ("ws", "ws", "http")]
        assert sent == [421, 421, 302]
        assert written() == ["sockets"]


def _page(trail: str = "order") -> str:
    return next(
        meta.file_path
        for meta in form_action_manager.default_backend.iter_actions()
        if f"/{trail}/page.py" in meta.file_path
    )
