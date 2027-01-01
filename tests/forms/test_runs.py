import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from functools import partial
from importlib import import_module
from io import BytesIO
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth import SESSION_KEY, login, logout, update_session_auth_hash
from django.contrib.auth.models import Group, User
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import InvalidCacheBackendError, caches
from django.core.cache.backends.base import BaseCache
from django.core.cache.backends.db import DatabaseCache
from django.core.cache.backends.locmem import LocMemCache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import connection, transaction
from django.forms import BaseForm
from django.http import (
    FileResponse,
    Http404,
    HttpRequest,
    HttpResponse,
    HttpResponseRedirect,
)
from django.test import Client, RequestFactory, override_settings

from next.errors import SettingShapeError
from next.forms import FormWizard
from next.forms.dispatch import wizard as wizard_dispatch
from next.forms.drafts import (
    SESSION_DRAFTS_KEY,
    WizardDraft,
    _DraftTable,
    posted_digest,
)
from next.forms.manager import form_action_manager
from next.forms.passes import seal
from next.forms.runs import (
    CacheFormRunBackend,
    FormRefusal,
    FormRunBackend,
    RunClaim,
    RunRecord,
    claim_run,
    read_run,
    run_backend_manager,
    run_slot,
    wait_run,
)
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    form_access_denied,
    form_validation_failed,
    wizard_completed,
    wizard_step_submitted,
)
from next.partial.headers import VALIDATE
from next.testing import NextClient, capture_signals, override_next_settings
from next.transactions import on_rollback
from tests.support.answers import ANSWERS, DURING, EARLY, SESSION_FIRST
from tests.support.caches import movable_clocks, spied_store, store_json, swallow_errors
from tests.support.cases.origins import shown
from tests.support.cases.repeats import (
    IN_COOKIE,
    RUNNING,
    SAVED,
    SPARED,
    WHENS,
    Presses,
    around,
    cookies_of,
)
from tests.support.cases.wizards import (
    COMPLETED,
    StepPage,
    Tab,
    complete,
    pass_token,
    wizard_site,
)
from tests.support.errors import fail_call


_OUTCOMES = (
    action_dispatched,
    action_refused,
    form_access_denied,
    form_validation_failed,
)
_MESSAGES = "django.contrib.messages.middleware.MessageMiddleware"
_SLOTS = "next.form.run."
_CACHES = "django.core.cache.backends"


class HouseDatabase(DatabaseCache):
    """A project subclass of a cache every process shares."""


class HouseMemory(LocMemCache):
    """A project subclass of a cache one process keeps."""


class Foreign(BaseCache):
    """A cache of another package, which nothing is known of."""


def _told(state: FormRefusal) -> list[str]:
    return [state.error().message]


@pytest.fixture(
    params=["SessionFormWizardBackend", "CacheFormWizardBackend"],
    ids=["session", "cache"],
)
def site(request: pytest.FixtureRequest, tmp_path: Path) -> Generator[Path, None, None]:
    entry = {"BACKEND": f"next.forms.{request.param}", "OPTIONS": {}}
    with wizard_site(tmp_path, FORM_WIZARD_BACKEND=entry):
        yield tmp_path


@pytest.fixture()
def tabs(site: Path) -> tuple[Tab, Tab]:
    client = NextClient()
    return Tab("order_wizard", client), Tab("order_wizard", client)


def _confirm(tab: Tab, name: str = "a", size: str = "b") -> StepPage:
    return tab.open("/order/name/").send(name=name).send(size=size)


def _wizard_of(page: StepPage) -> FormWizard:
    """Return the wizard of `page` over the drafts its browser holds."""
    request = RequestFactory().get(page.address)
    request.session = page.tab.client.session
    meta = next(
        meta
        for meta in form_action_manager.default_backend.iter_actions()
        if meta.name == page.tab.action
    )
    return meta.wizard_class(request, {"step": page.address.split("/")[-2]})


def _wizard(site: Path, name: str) -> type[FormWizard]:
    page = site / name / "[step]" / "page.py"
    meta = form_action_manager.get_action_meta(f"{name}_wizard", page_path=str(page))
    return meta.wizard_class


@pytest.mark.django_db(transaction=True)
class TestTwoTabs:
    """`done` reads the answers the page showed, whatever another tab stored since."""

    def test_an_answer_changed_since_is_shown_before_it_completes(self, tabs) -> None:
        one, two = tabs
        last = _confirm(one, "tab1", "one")
        assert last.shown == "tab1/one"
        two.open("/order/name/").send(name="tab2")
        back = last.send(note="typed")
        assert (back.address, back.shown) == ("/order/confirm/", "tab2/one")
        assert back.errors == _told(FormRefusal.CHANGED)
        assert 'value="typed"' in back.html
        assert COMPLETED == []
        assert back.send(note="typed").address == "/"
        assert COMPLETED == [{"name": "tab2", "size": "one", "note": "typed"}]

    def test_two_passes_side_by_side_complete_the_one_shown(self, tabs) -> None:
        one, two = tabs
        first, second = one.open("/order/name/"), two.open("/order/name/")
        first = first.send(name="tab1")
        second = second.send(name="tab2").send(size="two")
        first = first.send(size="one")
        assert first.address == "/order/size/"
        assert first.errors == _told(FormRefusal.CHANGED)
        assert second.send(note="n").address == "/"
        assert COMPLETED == [{"name": "tab2", "size": "two", "note": "n"}]
        late = first.send(size="one")
        assert late.address == "/order/name/"
        assert late.messages == _told(FormRefusal.FINISHED)

    def test_equal_answers_of_a_later_run_are_not_the_run_shown(self, tabs) -> None:
        one, two = tabs
        last = _confirm(one)
        assert last.send(note="first").address == "/"
        fresh = _confirm(two)
        assert last.send(note="first").address == "/"
        again = last.send(note="other")
        assert again.errors == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1
        assert fresh.send(note="second").address == "/"
        assert [run["note"] for run in COMPLETED] == ["first", "second"]

    def test_equal_answers_of_another_open_pass_are_not_the_pass_shown(
        self, tabs
    ) -> None:
        one, two = tabs
        last = _confirm(one)
        wizard = _wizard_of(last)
        wizard.clear_storage()
        wizard.request.session.save()
        fresh = _confirm(two)
        assert fresh.token.partition(".")[2] == last.token.partition(".")[2]
        turned = last.send(note="n")
        assert turned.errors == _told(FormRefusal.CHANGED)
        assert COMPLETED == []
        assert turned.send(note="n").address == "/"

    def test_other_earlier_answers_make_no_repeat_of_the_last_step(self, tabs) -> None:
        one, two = tabs
        old = _confirm(one)
        two.open("/order/name/").send(name="other")
        assert two.open("/order/confirm/").send(note="n").address == "/"
        late = old.send(note="n")
        assert late.messages == _told(FormRefusal.FINISHED)
        assert COMPLETED == [{"name": "other", "size": "b", "note": "n"}]

    def test_back_and_a_new_answer_pass_in_one_tab(self, tabs) -> None:
        one, _two = tabs
        name = one.open("/order/name/")
        kept = name.send(name="first").send(size="one")
        assert name.send(name="second").address == "/order/size/"
        turned = kept.send(note="n")
        assert turned.errors == _told(FormRefusal.CHANGED)
        assert turned.shown == "second/one"
        assert name.send(name="second").address == "/order/size/"
        assert turned.send(note="n").address == "/"

    def test_done_gets_the_draft_the_page_was_checked_against(
        self, tabs, monkeypatch
    ) -> None:
        one, two = tabs
        other = two.open("/order/name/")
        last = _confirm(one, "tab1")

        def raced(_wizard: FormWizard, step: str) -> dict[str, object]:
            if step == "confirm":
                other.send(name="tab2")
            return {}

        monkeypatch.setattr(FormWizard, "get_form_kwargs", raced)
        assert last.send(note="n").address == "/"
        assert COMPLETED == [{"name": "tab1", "size": "b", "note": "n"}]

    @pytest.mark.usefixtures("site")
    def test_a_step_another_tab_removed_leads_to_the_first_step(self) -> None:
        tab = Tab("branch_wizard")
        days = tab.open("/branch/days/")
        last = days.send(days="30").send(reason="r")
        assert last.address == "/branch/approver/"
        days.send(days="3")
        with capture_signals(*_OUTCOMES) as recorder:
            gone = last.send(approver="x")
        assert gone.address == "/branch/days/"
        assert gone.messages == _told(FormRefusal.CHANGED)
        assert 'value="3"' in gone.html
        [event] = recorder
        assert event.signal is action_refused
        assert event.kwargs["error"].code == "changed"
        assert event.kwargs["form"] is None

    def test_the_first_step_is_never_out_of_date(self, tabs) -> None:
        one, two = tabs
        _confirm(one)
        first = one.open("/order/name/")
        two.open("/order/size/").send(size="z")
        after = first.send(name="c")
        assert (after.address, after.errors) == ("/order/size/", [])

    def test_an_object_denial_comes_before_the_refusal(self, tabs, monkeypatch) -> None:
        one, two = tabs
        name = two.open("/order/name/")
        last = _confirm(one)
        name.send(name="tab2")

        def denied(*_args: object) -> None:
            raise PermissionDenied

        monkeypatch.setattr(wizard_dispatch, "enforce_object_permissions", denied)
        with capture_signals(*_OUTCOMES) as recorder:
            answer = last.post(note="n")
        assert answer.status_code == 403
        assert recorder.events == []

    def test_a_step_that_could_not_be_saved_says_so(self, tabs, monkeypatch) -> None:
        page = tabs[0].open("/order/name/")
        with monkeypatch.context() as patched:
            patched.setattr(_DraftTable, "save", lambda *_args: False)
            back = page.send(name="kept")
        assert (back.address, back.errors) == (
            "/order/name/",
            _told(FormRefusal.UNSAVED),
        )
        assert 'value="kept"' in back.html
        assert back.token == page.token
        assert back.send(name="kept").address == "/order/size/"

    def test_a_save_lost_to_a_changed_answer_names_the_change(
        self, tabs, monkeypatch
    ) -> None:
        one, _two = tabs
        size = one.open("/order/name/").send(name="a")
        save = _DraftTable.save

        def raced(
            self: _DraftTable, request: HttpRequest, storage_id: str, draft: WizardDraft
        ) -> bool:
            if "size" in draft.steps:
                stored = self.load(request, storage_id)
                moved = stored.with_step("name", {"name": (f"z{stored.version}",)})
                assert save(self, request, storage_id, moved)
            return save(self, request, storage_id, draft)

        with monkeypatch.context() as patched:
            patched.setattr(_DraftTable, "save", raced)
            back = size.send(size="b")
        assert (back.address, back.errors) == (
            "/order/size/",
            _told(FormRefusal.CHANGED),
        )
        assert back.token != size.token
        assert back.send(size="b").address == "/order/confirm/"

    @pytest.mark.parametrize(
        "site", ["CacheFormWizardBackend"], ids=["cache"], indirect=True
    )
    @pytest.mark.parametrize("replays", [False, True], ids=["bundled", "impatient"])
    def test_a_save_lost_to_a_completion_is_a_repeat_of_it(
        self, tabs, monkeypatch, *, replays: bool
    ) -> None:
        size = tabs[0].open("/order/name/").send(name="a")
        last = size.send(size="b")
        landed: list[HttpResponse] = []

        def raced(*_args: object) -> bool:
            if not landed:
                landed.append(last.post(note="n"))
            return False

        monkeypatch.setattr(CacheFormRunBackend, "replays", lambda *_, **__: replays)
        monkeypatch.setattr(_DraftTable, "save", raced)
        # The other press commits on its own, though it shares the connection here.
        with override_next_settings(TRANSACTIONS={"UNSAFE": False}):
            late = size.send(size="c")
        assert late.address == ("/" if replays else "/order/name/")
        assert late.messages == ([] if replays else _told(FormRefusal.FINISHED))
        assert len(COMPLETED) == 1


@pytest.mark.django_db(transaction=True)
class TestOneCompletion:
    """One run completes once, and the page that comes second says why."""

    def test_a_press_during_done_is_told_and_completes_nothing(self, tabs) -> None:
        one, two = tabs
        first = two.open("/order/name/")
        last = _confirm(one, "tab1")
        told: list[StepPage] = []
        DURING.append(lambda: told.append(last.send(note="again")))
        DURING.append(
            lambda: told.append(
                first.send(name="tab2").send(size="two").send(note="other")
            )
        )
        assert last.send(note="n").address == "/"
        assert [page.errors for page in told] == [_told(FormRefusal.RUNNING)] * 2
        assert told[0].token == last.token
        assert COMPLETED == [{"name": "tab1", "size": "b", "note": "n"}]
        late = told[0].send(note="again")
        assert late.address == "/order/name/"
        assert late.messages == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    @pytest.mark.usefixtures("site")
    def test_a_second_press_of_one_step_stays_refused_during_done(self) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        told: list[StepPage] = []
        DURING.append(lambda: told.append(page.send(name="again")))
        DURING.append(lambda: told.append(told[0].send(name="third")))
        assert page.send(name="x").address == "/"
        assert [answer.errors for answer in told] == [_told(FormRefusal.RUNNING)] * 2
        assert COMPLETED == [{"name": "x"}]

    def test_changed_answers_during_done_read_as_under_way(self, tabs) -> None:
        one, two = tabs
        other = two.open("/order/name/")
        last = _confirm(one)
        told: list[StepPage] = []
        DURING.append(lambda: other.send(name="tab2"))
        DURING.append(lambda: told.append(last.send(note="again")))
        assert last.send(note="n").address == "/"
        assert told[0].errors == _told(FormRefusal.RUNNING)
        assert told[0].token == last.token

    @pytest.mark.usefixtures("site")
    def test_a_repeat_of_a_completed_pass_leaves_another_draft_alone(self) -> None:
        client = NextClient()
        one, two = Tab("kind_wizard", client), Tab("kind_wizard", client)
        simple = one.open("/kind/kind/")
        assert simple.send(kind="simple").address == "/"
        full = two.open("/kind/kind/").send(kind="full")
        assert full.address == "/kind/city/"
        assert simple.send(kind="simple").address == "/"
        assert full.send(city="Riga").address == "/"
        assert COMPLETED == [{"kind": "simple"}, {"kind": "full", "city": "Riga"}]

    @pytest.mark.usefixtures("site")
    def test_a_step_only_its_answer_makes_the_last_is_refused_too(self) -> None:
        page = Tab("kind_wizard").open("/kind/kind/")
        told: list[StepPage] = []
        DURING.append(lambda: told.append(page.send(kind="simple")))
        assert page.send(kind="simple").address == "/"
        assert (told[0].errors, told[0].token) == (
            _told(FormRefusal.RUNNING),
            page.token,
        )
        spent = page.send(kind="simple", other="1")
        assert spent.errors == _told(FormRefusal.FINISHED)
        assert spent.token not in {None, page.token}
        assert COMPLETED == [{"kind": "simple"}]

    @pytest.mark.usefixtures("site")
    def test_a_pass_of_one_step_leaves_another_draft_alone(self) -> None:
        client = NextClient()
        one, two = Tab("kind_wizard", client), Tab("kind_wizard", client)
        simple = one.open("/kind/kind/")
        full = two.open("/kind/kind/").send(kind="full")
        assert simple.send(kind="simple").address == "/"
        assert full.send(city="Riga").address == "/"
        assert COMPLETED == [{"kind": "simple"}, {"kind": "full", "city": "Riga"}]

    def test_a_completion_costs_the_claims_two_round_trips(
        self, tabs, monkeypatch
    ) -> None:
        calls = spied_store(monkeypatch, _SLOTS)
        last = _confirm(tabs[0])
        assert calls == []
        assert last.send(note="n").address == "/"
        assert calls == ["add", "set"]

    @pytest.mark.parametrize("partial", [False, True], ids=["document", "partial"])
    def test_the_last_step_sent_twice_gets_the_answer_of_done(
        self, tabs, *, partial: bool
    ) -> None:
        last = _confirm(tabs[0])
        with capture_signals(wizard_completed, *_OUTCOMES) as recorder:
            first, again = (last.post(note="n", partial=partial) for _ in range(2))
        assert (first.status_code, first.content) == (again.status_code, again.content)
        assert first.headers.get("Location") == again.headers.get("Location")
        assert [event.signal for event in recorder] == [
            wizard_completed,
            action_dispatched,
        ]
        assert COMPLETED == [{"name": "a", "size": "b", "note": "n"}]

    @pytest.mark.usefixtures("site")
    def test_a_done_that_answers_with_a_file_ends_the_pass(self) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        ANSWERS.append(FileResponse(BytesIO(b"report")))
        assert page.post(name="x").getvalue() == b"report"
        assert page.send(name="x").errors == _told(FormRefusal.FINISHED)
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    def test_the_page_of_a_none_names_a_new_pass_for_a_step_its_answer_ended(
        self,
    ) -> None:
        page = Tab("kind_wizard").open("/kind/kind/")
        ANSWERS.append(None)
        page.send(kind="simple")
        again = page.send(kind="simple")
        assert again.errors == []
        assert again.token not in {None, page.token}

    @pytest.mark.usefixtures("site")
    def test_the_page_of_a_done_that_shows_it_again_comes_twice(self) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        ANSWERS.append(None)
        page.send(name="x")
        again = page.send(name="x")
        assert again.errors == []
        assert again.token not in {None, page.token}
        assert COMPLETED == [{"name": "x"}]

    def test_an_earlier_step_of_a_completed_pass_gets_no_answer_of_done(
        self, tabs
    ) -> None:
        name = tabs[0].open("/order/name/")
        size = name.send(name="a")
        assert size.send(size="b").send(note="n").address == "/"
        late = size.send(size="b")
        assert late.address == "/order/name/"
        assert late.messages == _told(FormRefusal.FINISHED)

    @pytest.mark.usefixtures("site")
    def test_a_step_with_the_fields_of_the_last_gets_no_answer_of_done(self) -> None:
        middle = Tab("same_wizard").open("/same/first/").send(note="a")
        assert middle.send(note="b").send(note="b").address == "/"
        late = middle.send(note="b")
        assert late.address == "/same/first/"
        assert late.messages == _told(FormRefusal.FINISHED)

    @pytest.mark.usefixtures("site")
    def test_a_step_of_a_completed_pass_never_fills_the_next(self) -> None:
        client = NextClient()
        one, two = Tab("same_wizard", client), Tab("same_wizard", client)
        middle = one.open("/same/first/").send(note="a")
        assert middle.send(note="b").send(note="c").address == "/"
        fresh = two.open("/same/first/").send(note="a")
        assert middle.send(note="old").errors == _told(FormRefusal.FINISHED)
        assert fresh.send(note="new").send(note="end").address == "/"
        assert len(COMPLETED) == 2

    def test_a_done_that_signs_in_is_not_repeated(self, site, monkeypatch) -> None:
        user = User.objects.create_user("ada")

        def done(
            _wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
        ) -> HttpResponseRedirect:
            COMPLETED.append(cleaned_data)
            login(request, user)
            return HttpResponseRedirect("/")

        monkeypatch.setattr(_wizard(site, "solo"), "done", done)
        client = NextClient()
        page = Tab("solo_wizard", client).open("/solo/only/")
        held = {name: morsel.value for name, morsel in client.cookies.items()}
        assert page.post(name="x").status_code == 302
        client.cookies.clear()
        client.cookies.load(held)
        assert page.send(name="x").errors == _told(FormRefusal.FINISHED)
        assert SESSION_KEY not in client.session
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    def test_the_end_of_a_pass_is_kept_as_long_as_a_session(self, later) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        assert page.send(name="x").address == "/"
        later(settings.SESSION_COOKIE_AGE - 5)
        assert page.send(name="y").errors == _told(FormRefusal.FINISHED)
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    def test_a_body_of_done_is_kept_no_longer_than_that_of_a_form(self, later) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        ANSWERS.append(HttpResponse("paid"))
        assert page.post(name="x").content == b"paid"
        later(run_backend_manager.get().timeout - 5)
        assert page.post(name="x").content == b"paid"
        later(run_backend_manager.get().timeout + 5)
        assert page.send(name="x").errors == _told(FormRefusal.FINISHED)
        later(settings.SESSION_COOKIE_AGE - 5)
        assert page.send(name="x").errors == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    @pytest.mark.usefixtures("site")
    @pytest.mark.parametrize("answer", [None, HttpResponse("paid")], ids=["to", "body"])
    def test_a_shorter_session_age_ends_no_pass_early(self, later, answer) -> None:
        with override_settings(SESSION_COOKIE_AGE=1800):
            page = Tab("solo_wizard").open("/solo/only/")
            ANSWERS.extend([] if answer is None else [answer])
            told = page.post(name="x").content
            later(run_backend_manager.get().timeout - 5)
            assert page.post(name="x").content == told
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    def test_a_body_of_done_costs_one_more_request_to_the_store(
        self, monkeypatch
    ) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        calls = spied_store(monkeypatch, _SLOTS)
        ANSWERS.append(HttpResponse("paid"))
        page.post(name="x")
        assert calls == ["add", "set", "set"]
        calls.clear()
        assert page.post(name="x").content == b"paid"
        assert calls == ["add", "get", "get"]

    @pytest.mark.parametrize("note", ["n", ""], ids=["valid", "empty"])
    def test_a_blur_on_a_completed_pass_leads_to_the_first_step(
        self, tabs, note: str
    ) -> None:
        last = _confirm(tabs[0])
        assert last.send(note="n").address == "/"
        answer = last.tab.client.post_action(
            "order_wizard",
            {"_next_form_pass": last.token, "note": note},
            origin="/order/confirm/",
            partial="steps",
            headers={VALIDATE: "note"},
        )
        [step, told] = answer.json()["ops"]
        assert (step["op"], step["target"]) == ("morph", {"zone": "steps"})
        assert 'name="name"' in step["html"]
        assert [told["text"]] == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    def test_the_runtime_gets_a_conflict_while_done_runs(self, tabs) -> None:
        last = _confirm(tabs[0])
        told: list[HttpResponse] = []
        DURING.append(lambda: told.append(last.post(note="n", partial=True)))
        assert last.send(note="n").address == "/"
        assert (told[0].status_code, told[0]["Retry-After"]) == (409, "1")
        assert told[0]["X-Next-Form"] == "running"
        assert pass_token(shown(told[0])) == last.token

    def test_the_runtime_gets_a_conflict_for_a_step_that_cannot_show(
        self, tabs
    ) -> None:
        name = tabs[0].open("/order/name/")
        size = name.send(name="a")
        last = size.send(size="b")
        told: list[HttpResponse] = []

        def meanwhile() -> None:
            last.tab.client.cookies.clear()
            told.append(size.post(size="b", partial=True))

        DURING.append(meanwhile)
        last.post(note="n")
        assert (told[0].status_code, told[0]["X-Next-Form"]) == (409, "running")
        assert [patch["op"] for patch in told[0].json()["ops"]] == ["toast"]

    @pytest.mark.parametrize("freed", [True, False])
    def test_a_backend_that_waits_sleeps_ahead_of_the_transaction(
        self, tabs, monkeypatch, *, freed: bool
    ) -> None:
        last = _confirm(tabs[0])
        opened: list[bool] = []
        told: list[StepPage] = []

        def sleep(_seconds: float) -> None:
            opened.append(transaction.get_connection().in_atomic_block)
            if freed:
                caches["default"].clear()

        with override_next_settings(
            FORM_RUN_BACKEND=_entry(WAIT=0.05), TRANSACTIONS={"UNSAFE": False}
        ):
            monkeypatch.setattr(time, "sleep", sleep)
            DURING.append(lambda: told.append(last.send(note="n")))
            last.post(note="n")
        assert opened == [False]
        assert (told[0].errors == _told(FormRefusal.RUNNING)) is not freed

    @pytest.mark.usefixtures("site")
    def test_a_repeat_that_waited_gets_the_answer_of_done(self, monkeypatch) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        store, kept = caches["default"], {}
        with monkeypatch.context() as patched:
            patched.setattr(store, "set", lambda key, *args: kept.update({key: args}))
            page.post(name="x")
        [(slot, ended)] = [item for item in kept.items() if item[0].startswith(_SLOTS)]
        monkeypatch.setattr(time, "sleep", lambda _seconds: store.set(slot, *ended))
        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=1)):
            assert page.send(name="x").address == "/"
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    def test_a_blur_waits_for_no_completion(self, monkeypatch) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        slept: list[float] = []
        monkeypatch.setattr(time, "sleep", slept.append)
        blurred = partial(
            page.tab.client.post_action,
            "solo_wizard",
            {"_next_form_pass": page.token, "name": "y"},
            origin="/solo/only/",
            partial=True,
            headers={VALIDATE: "name"},
        )
        DURING.append(blurred)
        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=1)):
            page.post(name="x")
        assert slept == []

    def test_done_reads_one_name_of_its_pass_across_a_refusal(
        self, tabs, monkeypatch
    ) -> None:
        last = _confirm(tabs[0])
        names: list[str] = []
        done = FormWizard.get_success_message

        def named(wizard: FormWizard, cleaned_data: dict[str, object]) -> str:
            names.append(wizard.pass_id)
            return done(wizard, cleaned_data)

        monkeypatch.setattr(FormWizard, "get_success_message", named)
        ANSWERS.append(ValidationError("Taken."))
        last.send(note="n").send(note="ok")
        assert names == [last.token.partition(".")[0]]

    def test_a_pass_without_a_token_keeps_its_name_past_its_draft(
        self, site: Path, tabs, monkeypatch
    ) -> None:
        names: list[str] = []

        def done(wizard: FormWizard, cleaned_data: dict[str, object]) -> object:
            names.append(wizard.pass_id)
            return complete(cleaned_data)

        def worded(wizard: FormWizard, _cleaned_data: dict[str, object]) -> str:
            names.append(wizard.pass_id)
            return ""

        monkeypatch.setattr(_wizard(site, "order"), "done", done)
        monkeypatch.setattr(_wizard(site, "order"), "get_success_message", worded)
        last = _confirm(tabs[0])
        last.tab.client.post_action(
            "order_wizard", {"note": "n"}, origin="/order/confirm/"
        )
        assert names == [last.token.partition(".")[0]] * 2

    def test_the_hooks_of_a_step_read_the_name_its_page_posted(
        self, tabs, monkeypatch
    ) -> None:
        one, two = tabs
        last = _confirm(one)
        assert _confirm(two, "b").send(note="n").address == "/"
        names: list[str] = []

        def hook(wizard: FormWizard, step: str) -> dict[str, object]:
            names.append(wizard.pass_id)
            return {}

        monkeypatch.setattr(FormWizard, "get_form_kwargs", hook)
        one.open("/order/name/").send(name="z").send(size="z")
        names.clear()
        assert last.send(note="late").errors == _told(FormRefusal.FINISHED)
        assert names[0] == last.token.partition(".")[0]

    @pytest.mark.usefixtures("site")
    def test_a_wizard_of_one_step_asks_before_it_completes_again(self) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        assert page.send(name="x").address == "/"
        assert page.send(name="x").address == "/"
        again = page.send(name="z")
        assert again.errors == _told(FormRefusal.FINISHED)
        assert 'value="z"' in again.html
        assert again.token not in {None, page.token}
        assert COMPLETED == [{"name": "x"}]
        assert again.send(name="y").address == "/"
        assert COMPLETED == [{"name": "x"}, {"name": "y"}]

    @pytest.mark.usefixtures("site")
    def test_a_done_that_shows_its_page_again_opens_a_new_run(self) -> None:
        page = Tab("solo_wizard").open("/solo/only/")
        ANSWERS.append(None)
        kept = page.send(name="x")
        assert kept.errors == []
        assert kept.token not in {None, page.token}
        assert kept.send(name="y").address == "/"
        assert COMPLETED == [{"name": "x"}, {"name": "y"}]

    @pytest.mark.usefixtures("site")
    def test_a_repeated_last_step_never_builds_its_form(self) -> None:
        last = Tab("strict_wizard").open("/strict/plan/").send(plan="pro")
        assert last.send(seats="2").address == "/"
        assert last.send(seats="2").address == "/"
        with capture_signals(*_OUTCOMES) as recorder:
            again = last.send(seats="3")
        assert again.address == "/strict/plan/"
        assert again.messages == _told(FormRefusal.FINISHED)
        [event] = recorder
        assert event.signal is action_refused
        assert (event.kwargs["step"], event.kwargs["form"]) == ("seats", None)
        assert event.kwargs["error"].code == "finished"
        assert len(COMPLETED) == 1

    def test_a_refusal_of_done_leaves_the_run_open(self, tabs) -> None:
        last = _confirm(tabs[0])
        ANSWERS.append(ValidationError({"note": "Taken."}, code="taken"))
        refused = last.send(note="n")
        assert refused.errors == ["Taken."]
        assert refused.token == last.token
        assert refused.send(note="ok").address == "/"
        assert [run["note"] for run in COMPLETED] == ["ok"]


@pytest.mark.django_db(transaction=True)
def test_a_claim_in_the_database_rolls_back_with_its_action(
    tmp_path: Path, monkeypatch
) -> None:
    backend = "django.core.cache.backends.db.DatabaseCache"
    entry = {"default": {"BACKEND": backend, "LOCATION": "form_runs"}}
    with override_settings(CACHES=entry), wizard_site(tmp_path):
        call_command("createcachetable", verbosity=0)
        try:
            page = Tab("solo_wizard").open("/solo/only/")
            page.tab.client.raise_request_exception = False
            ANSWERS.append(ConnectionError())
            with monkeypatch.context() as patched:
                patched.setattr(RunClaim, "release", lambda _claim: None)
                assert page.post(name="x").status_code == 500
            assert page.send(name="x").address == "/"
        finally:
            with connection.cursor() as cursor:
                cursor.execute("DROP TABLE form_runs")
    assert COMPLETED == [{"name": "x"}]


_RULE = "That name is taken."


@pytest.mark.django_db(transaction=True)
class TestBrokenRule:
    """A last step its own first press made invalid still gets the answer of `done`."""

    @pytest.fixture()
    def solo(self, site: Path, monkeypatch) -> StepPage:
        [(_name, form_class)] = _wizard(site, "solo").static_steps()

        def clean(form: BaseForm) -> dict[str, object]:
            if form.cleaned_data in COMPLETED:
                raise ValidationError(_RULE)
            return form.cleaned_data

        monkeypatch.setattr(form_class, "clean", clean)
        return Tab("solo_wizard").open("/solo/only/")

    def test_the_repeat_gets_the_answer(self, solo: StepPage) -> None:
        assert solo.send(name="x").address == "/"
        with capture_signals(*_OUTCOMES) as recorder:
            assert solo.send(name="x").address == "/"
        assert recorder.events == []
        assert COMPLETED == [{"name": "x"}]

    def test_the_page_of_a_none_comes_with_a_new_pass(self, solo: StepPage) -> None:
        ANSWERS.append(None)
        solo.send(name="x")
        again = solo.send(name="x")
        assert again.errors == []
        assert again.token not in {None, solo.token}

    @pytest.mark.parametrize("name", ["x", "z"], ids=["stranger", "other-content"])
    def test_a_spent_pass_says_so_and_nothing_else(
        self, solo: StepPage, name: str
    ) -> None:
        COMPLETED.append({"name": "z"})
        assert solo.send(name="x").address == "/"
        tab = Tab("solo_wizard") if name == "x" else solo.tab
        told = StepPage(tab, solo.address, solo.html).send(name=name)
        assert told.errors == _told(FormRefusal.FINISHED)
        assert f'value="{name}"' in told.html

    def test_a_press_under_way_says_so_and_nothing_else(self, solo: StepPage) -> None:
        told: list[StepPage] = []
        DURING.append(lambda: COMPLETED.append({"name": "x"}))
        DURING.append(lambda: told.append(solo.send(name="x")))
        solo.send(name="x")
        assert told[0].errors == _told(FormRefusal.RUNNING)
        assert told[0].token == solo.token

    def test_a_pass_that_never_completed_reads_the_rule(self, solo: StepPage) -> None:
        COMPLETED.append({"name": "x"})
        assert solo.send(name="x").errors == [_RULE]
        COMPLETED.clear()
        assert solo.send(name="x").address == "/"

    @pytest.mark.usefixtures("site")
    def test_a_right_the_first_press_used_up_is_not_asked_for(self) -> None:
        page = Tab("once_wizard").open("/once/only/")
        assert [page.post(name="x").status_code for _ in range(2)] == [302, 302]
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.usefixtures("site")
    @pytest.mark.parametrize(
        ("answer", "name"),
        [
            pytest.param(None, "z", id="other-content"),
            pytest.param(HttpResponse("x" * 300_000), "x", id="answer-not-kept"),
        ],
    )
    def test_a_right_it_used_up_leads_back_with_the_reason(
        self, answer: HttpResponse | None, name: str
    ) -> None:
        page = Tab("once_wizard").open("/once/only/")
        ANSWERS.append(answer or HttpResponseRedirect("/"))
        page.post(name="x")
        with capture_signals(*_OUTCOMES) as recorder:
            back = page.send(name=name)
        assert (back.address, back.messages) == (
            "/once/only/",
            _told(FormRefusal.FINISHED),
        )
        assert [event.signal for event in recorder] == [action_refused]
        assert COMPLETED == [{"name": "x"}]

    @pytest.mark.parametrize("error", [PermissionDenied, Http404, Group.DoesNotExist])
    def test_a_row_its_form_asks_for_does_too(
        self, site, monkeypatch, error: type[Exception]
    ) -> None:
        def asked(_wizard: FormWizard, _step: str) -> dict[str, object]:
            if COMPLETED:
                raise error
            return {}

        monkeypatch.setattr(_wizard(site, "solo"), "get_form_kwargs", asked)
        page = Tab("solo_wizard").open("/solo/only/")
        assert page.post(name="x")["Location"] == "/"
        assert page.post(name="z")["Location"] == "/solo/only/"
        COMPLETED.clear()
        told = page.tab.open("/solo/only/").messages
        assert told == _told(FormRefusal.FINISHED)

    @pytest.mark.usefixtures("site")
    def test_a_right_it_uses_up_as_it_runs_reads_as_under_way(self) -> None:
        page = Tab("once_wizard").open("/once/only/")
        told: list[StepPage] = []
        DURING.append(lambda: COMPLETED.append({}))
        DURING.append(lambda: told.append(page.send(name="x")))
        page.post(name="x")
        assert told[0].messages == _told(FormRefusal.RUNNING)
        assert told[0].token == page.token

    def test_an_earlier_step_it_made_invalid_is_not_asked_for(
        self, site: Path, monkeypatch
    ) -> None:
        steps = dict(_wizard(site, "order").static_steps())
        monkeypatch.setattr(steps["name"], "clean", _once)
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, SESSION_FIRST]):
            last = _confirm(Tab("order_wizard"))
            EARLY.append(lambda: last.post(note="n"))
            assert last.send(note="n").address == "/"
        assert len(COMPLETED) == 1


def _once(form: BaseForm) -> dict[str, object]:
    """Refuse every answer once a pass completed."""
    if COMPLETED:
        raise ValidationError(_RULE)
    return form.cleaned_data


@pytest.mark.django_db(transaction=True)
class TestClaimAhead:
    """The last step takes its pass before its form and gives it back unfinished."""

    @pytest.mark.parametrize(
        ("step", "asked"),
        [("name", []), ("confirm", ["add", "delete"])],
        ids=["first", "last"],
    )
    def test_an_invalid_form(
        self, tabs, monkeypatch, step: str, asked: list[str]
    ) -> None:
        last = _confirm(tabs[0])
        wrong = {"name": tabs[0].open("/order/name/"), "confirm": last}[step]
        calls = spied_store(monkeypatch, _SLOTS)
        assert wrong.post().status_code == 200
        assert calls == asked
        assert last.send(note="n").address == "/"

    def test_a_denied_object(self, site) -> None:
        page = Tab("once_wizard").open("/once/only/")
        COMPLETED.append({})
        assert page.post(name="x").status_code == 403
        COMPLETED.clear()
        assert page.send(name="x").address == "/"

    def test_a_page_that_is_out_of_date(self, tabs, monkeypatch) -> None:
        one, two = tabs
        last = _confirm(one)
        two.open("/order/name/").send(name="z")
        calls = spied_store(monkeypatch, _SLOTS)
        assert last.send(note="n").errors == _told(FormRefusal.CHANGED)
        assert calls == ["add", "delete"]

    def test_a_gap_before_it(self, tabs, monkeypatch) -> None:
        calls = spied_store(monkeypatch, _SLOTS)
        answer = tabs[0].client.post_action(
            "order_wizard", {"note": "n"}, origin="/order/confirm/"
        )
        assert answer["Location"] == "/order/name/"
        assert calls == ["add", "delete"]

    def test_an_earlier_step_that_fails_now(self, site: Path, monkeypatch) -> None:
        last = _confirm(Tab("order_wizard"))
        steps = dict(_wizard(site, "order").static_steps())
        with monkeypatch.context() as patched:
            patched.setattr(steps["name"], "clean", _once)
            COMPLETED.append({})
            assert last.send(note="n").address == "/order/name/"
        COMPLETED.clear()
        assert last.send(note="n").address == "/"

    def test_a_validate_pass_takes_none(self, tabs, monkeypatch) -> None:
        last = _confirm(tabs[0])
        calls = spied_store(monkeypatch, _SLOTS)
        last.tab.client.post_action(
            "order_wizard",
            {"_next_form_pass": last.token, "note": "n"},
            origin="/order/confirm/",
            partial=True,
            headers={VALIDATE: "note"},
        )
        assert calls == []


@pytest.mark.django_db(transaction=True)
class TestOvertaken:
    """A press that read the session ahead of the first one writes none of it back."""

    @pytest.fixture(autouse=True)
    def _session_first(self) -> Generator[None, None, None]:
        with override_settings(MIDDLEWARE=[*settings.MIDDLEWARE, SESSION_FIRST]):
            yield

    def _ordered(self, last: StepPage) -> None:
        session = last.tab.client.session
        session["order"] = 1
        session.save()

    @pytest.mark.parametrize("note", ["n", "other"], ids=["repeat", "other-content"])
    def test_a_repeat_writes_nothing(self, tabs, note: str) -> None:
        last = _confirm(tabs[0])

        def overtake() -> None:
            last.post(note="n")
            self._ordered(last)

        EARLY.append(overtake)
        told = last.send(note=note)
        assert last.tab.client.session["order"] == 1
        assert len(COMPLETED) == 1
        if note == "n":
            assert told.address == "/"
        else:
            assert told.address == "/order/name/"
            assert told.messages == _told(FormRefusal.FINISHED)

    @pytest.mark.parametrize("seconds", [0, 1])
    def test_a_step_reads_its_session_once(
        self, tabs, monkeypatch, seconds: float
    ) -> None:
        size = tabs[0].open("/order/name/").send(name="a")
        loads: list[object] = []
        load = SessionStore.load

        def counted(store: SessionStore) -> dict[str, object]:
            loads.append(store)
            return load(store)

        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=seconds)):
            monkeypatch.setattr(SessionStore, "load", counted)
            assert size.post(size="b")["Location"] == "/order/confirm/"
        assert len(loads) == 1


def _ordered(
    _wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
) -> HttpResponse:
    request.session["order"] = 1
    return complete(cleaned_data)


def _signed_in(
    wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
) -> HttpResponse:
    login(request, User.objects.get())
    return _ordered(wizard, request, cleaned_data)


def _signed_out(
    _wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
) -> HttpResponse:
    logout(request)
    return complete(cleaned_data)


def _signed_out_with_a_basket(
    wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
) -> HttpResponse:
    logout(request)
    return _ordered(wizard, request, cleaned_data)


def _password_changed(
    wizard: FormWizard, request: HttpRequest, cleaned_data: dict[str, object]
) -> HttpResponse:
    request.user.set_password("changed")
    request.user.save()
    update_session_auth_hash(request, request.user)
    return _ordered(wizard, request, cleaned_data)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    "site", ["SessionFormWizardBackend"], ids=["session"], indirect=True
)
class TestTwoAnswers:
    """The browser that gets both answers, in the order they end, keeps that of `done`."""

    def _pressed(
        self, last: StepPage, when: str, note: str = "n"
    ) -> tuple[Presses, HttpResponse]:
        presses = Presses(cookies_of(last.tab.client), kind=NextClient)

        def send(client: Client, note: str) -> HttpResponse:
            return replace(last, tab=replace(last.tab, client=client)).post(note=note)

        answer = presses.twice(when, partial(send, note="n"), partial(send, note=note))
        assert len(COMPLETED) == 1
        return presses, answer

    @pytest.mark.parametrize(("stack", "engine", "told", "when"), SAVED)
    def test_its_session_is_that_of_done(
        self, site: Path, monkeypatch, stack: str, engine: str, when: str, *, told: bool
    ) -> None:
        monkeypatch.setattr(_wizard(site, "order"), "done", _ordered)
        with around(stack, engine, stored_messages=told):
            last = _confirm(Tab("order_wizard"))
            presses, answer = self._pressed(last, when, "other" if told else "n")
            session = presses.session
        assert session["order"] == 1
        assert not session.get(SESSION_DRAFTS_KEY)
        if when in RUNNING:
            assert answer.status_code == 200
        else:
            assert answer["Location"] == ("/order/name/" if told else "/")
            assert ("_messages" in session) is told

    @pytest.mark.parametrize("when", WHENS)
    @pytest.mark.parametrize(
        ("done", "signed", "stack", "engine"),
        [
            (done, signed, *case)
            for done, signed in (
                (_signed_in, True),
                (_password_changed, True),
                (_signed_out, False),
                (_signed_out_with_a_basket, False),
            )
            for case in SPARED
            if (done, case[1]) != (_password_changed, IN_COOKIE)
        ],
    )
    def test_it_is_signed_in_or_out(
        self,
        site: Path,
        monkeypatch,
        when: str,
        stack: str,
        engine: str,
        done: Callable[..., HttpResponse],
        *,
        signed: bool,
    ) -> None:
        user = User.objects.create_user("ada")
        monkeypatch.setattr(_wizard(site, "order"), "done", done)
        with around(stack, engine):
            tab = Tab("order_wizard")
            if done is not _signed_in:
                tab.client.force_login(user)
            presses, _answer = self._pressed(_confirm(tab), when)
            session = presses.session
        assert (SESSION_KEY in session) is signed
        assert ("order" in session) is (done is not _signed_out)


@pytest.mark.django_db(transaction=True)
class TestAnswersOnAPage:
    """A page that shows stored answers, or names a pass, never comes from a cache."""

    def _cache(self, tab: Tab, step: str) -> str:
        return tab.client.get(f"/summed/{step}/")["Cache-Control"]

    @pytest.mark.usefixtures("site")
    def test_its_browser_asks_for_it_again(self) -> None:
        tab = Tab("summed_wizard")
        assert self._cache(tab, "name") == "private, max-age=60"
        assert self._cache(tab, "size") == "private"
        tab.open("/summed/name/").send(name="a")
        assert self._cache(tab, "size") == "private"
        assert self._cache(tab, "name") == "private"


@pytest.mark.django_db(transaction=True)
class TestBuiltOnce:
    """One POST builds one wizard and asks once which steps it has."""

    @pytest.mark.parametrize("token", [True, False], ids=["token", "no-token"])
    def test_a_step_costs_one_wizard(self, site, monkeypatch, *, token: bool) -> None:
        wizard_class, calls = _wizard(site, "order"), []
        built, listed = wizard_class.__init__, wizard_class.get_steps

        def init(wizard: FormWizard, *args: object, **kwargs: object) -> None:
            calls.append("init")
            built(wizard, *args, **kwargs)

        def steps(wizard: FormWizard) -> object:
            calls.append("steps")
            return listed(wizard)

        last = _confirm(Tab("order_wizard"))
        monkeypatch.setattr(wizard_class, "__init__", init)
        monkeypatch.setattr(wizard_class, "get_steps", steps)
        named = {"_next_form_pass": last.token} if token else {}
        answer = last.tab.client.post_action(
            "order_wizard", {"note": "n", **named}, origin="/order/confirm/"
        )
        assert answer["Location"] == "/"
        assert calls.count("init") == 1
        assert calls.count("steps") == 2


@pytest.mark.django_db(transaction=True)
class TestUndone:
    """A `done` that rolled back without an exception completed nothing."""

    def _undone(self, last: StepPage) -> StepPage:
        DURING.append(lambda: transaction.set_rollback(True))
        return last.send(note="n")

    def test_its_answer_goes_out_and_the_pass_stays_open(self, tabs, caplog) -> None:
        last = _confirm(tabs[0])
        with capture_signals(
            wizard_completed, wizard_step_submitted, *_OUTCOMES
        ) as recorder:
            assert self._undone(last).address == "/"
        assert recorder.events == []
        [warning] = [r for r in caplog.records if r.name == "next.forms.dispatch"]
        assert "'order_wizard'" in warning.getMessage()
        assert last.tab.open("/order/confirm/").token == last.token
        assert last.send(note="n").address == "/"
        assert len(COMPLETED) == 2

    def test_the_store_is_freed_and_never_told_of_an_end(
        self, tabs, monkeypatch
    ) -> None:
        last = _confirm(tabs[0])
        calls = spied_store(monkeypatch, _SLOTS)
        self._undone(last)
        assert calls == ["add", "delete"]

    def test_a_process_that_ends_before_the_commit_frees_the_pass(self, tabs) -> None:
        def killed() -> None:
            raise SystemExit

        last = _confirm(tabs[0])
        DURING.append(killed)
        with pytest.raises(SystemExit):
            last.post(note="n")
        assert last.send(note="n").address == "/"
        assert len(COMPLETED) == 1


_NUMBER = {"_next_form_number": "0f8fad5b-d9cb-469f-a165"}


@pytest.mark.django_db(transaction=True)
class TestNumberedPass:
    """A page a cache keeps shows no token, so the number of its form names the pass."""

    @pytest.fixture(autouse=True)
    def _drafts_in_the_cache(self, tmp_path: Path) -> Generator[None, None, None]:
        entry = {"BACKEND": "next.forms.CacheFormWizardBackend", "OPTIONS": {}}
        with wizard_site(tmp_path, FORM_WIZARD_BACKEND=entry):
            yield

    def _opened(self, name: str) -> StepPage:
        client = NextClient()
        client.session.save()
        page = Tab(f"{name}_wizard", client).open(f"/{name}/only/")
        assert (page.token, page.number) == (None, "")
        return page

    @pytest.mark.parametrize("name", ["lone", "aged"], ids=["shared", "aged"])
    def test_each_number_completes_once(self, name: str) -> None:
        page = self._opened(name)
        for number in ("a" * 16, "b" * 16):
            for _ in range(2):
                sent = page.send(name="x", _next_form_number=number)
                assert sent.address == "/"
        assert COMPLETED == [{"name": "x"}] * 2

    def test_a_backend_that_waits_waits_for_it(self, monkeypatch) -> None:
        page = self._opened("lone")
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            caches["default"].clear()

        monkeypatch.setattr(time, "sleep", sleep)
        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=1)):
            DURING.append(lambda: page.post(name="x", **_NUMBER))
            page.post(name="x", **_NUMBER)
        assert slept == [0.05]

    def test_only_a_first_step_without_answers_shows_no_token(self) -> None:
        tab = Tab("recent_wizard")
        first = tab.open("/recent/kind/")
        assert (first.token, first.number) == (None, "")
        assert tab.open("/recent/city/").token is not None
        first.send(kind="full", **_NUMBER)
        assert tab.open("/recent/kind/").token is not None

    def test_a_copy_of_the_first_step_completes_the_stored_pass(self) -> None:
        tab = Tab("recent_wizard")
        first = tab.open("/recent/kind/")
        assert first.send(kind="full", **_NUMBER).address == "/recent/city/"
        assert first.send(kind="simple", _next_form_number="b" * 16).address == "/"
        assert tab.open("/recent/kind/").token is None
        assert COMPLETED == [{"kind": "simple"}]

    def test_a_copy_of_the_first_step_sent_twice_completes_once(self) -> None:
        first = Tab("recent_wizard").open("/recent/kind/")
        first.send(kind="full", **_NUMBER)
        for _ in range(2):
            assert first.send(kind="simple", _next_form_number="b" * 16).address == "/"
        assert COMPLETED == [{"kind": "simple"}]

    def test_a_copy_sent_again_over_a_newer_draft_leaves_the_draft_open(self) -> None:
        first = Tab("recent_wizard").open("/recent/kind/")
        first.send(kind="full", **_NUMBER)
        assert first.send(kind="simple", _next_form_number="b" * 16).address == "/"
        city = first.send(kind="full", _next_form_number="c" * 16)
        assert first.send(kind="simple", _next_form_number="b" * 16).address == "/"
        assert city.send(city="Riga").address == "/"
        assert COMPLETED == [{"kind": "simple"}, {"kind": "full", "city": "Riga"}]

    def test_a_step_before_the_last_waits_for_no_completion(self, monkeypatch) -> None:
        tab = Tab("order_wizard")
        last = _confirm(tab)
        slept: list[float] = []
        monkeypatch.setattr(time, "sleep", slept.append)
        DURING.append(
            lambda: tab.client.post_action(
                "order_wizard", {"name": "z"}, origin="/order/name/"
            )
        )
        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=1)):
            last.post(note="n")
        assert slept == []


@pytest.mark.django_db(transaction=True)
class TestDraftLeftBehind:
    """A draft its completed run left in storage never costs a visitor a new pass."""

    def test_a_new_pass_completes_after_a_server_error(self, tabs) -> None:
        one, _two = tabs
        last = _confirm(one)
        ANSWERS.append(HttpResponse(status=502))
        assert last.post(note="first").status_code == 502
        page = _confirm(one, "new", "big")
        assert page.shown == "new/big"
        assert page.send(note="second").address == "/"
        assert [run["note"] for run in COMPLETED] == ["first", "second"]
        assert COMPLETED[1] == {"name": "new", "size": "big", "note": "second"}

    def test_a_new_pass_completes_after_a_clear_that_dropped_nothing(
        self, tabs, monkeypatch
    ) -> None:
        one, _two = tabs
        clear = _DraftTable.clear
        lost = ["finish", "first save"]

        def flaky(self: _DraftTable, *args: object) -> None:
            if lost:
                lost.pop()
                return
            clear(self, *args)

        monkeypatch.setattr(_DraftTable, "clear", flaky)
        assert _confirm(one).send(note="first").address == "/"
        page = _confirm(one, "new", "big")
        assert page.shown == "new/big"
        assert page.send(note="second").address == "/"
        assert COMPLETED[1] == {"name": "new", "size": "big", "note": "second"}
        assert lost == []

    def test_a_repeat_over_it_goes_to_the_first_step(self, tabs, monkeypatch) -> None:
        last = _confirm(tabs[0])
        with monkeypatch.context() as patched:
            patched.setattr(_DraftTable, "clear", lambda *_args: None)
            assert last.send(note="n").address == "/"
        again = last.send(note="other")
        assert again.address == "/order/name/"
        assert again.messages == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    def test_a_draft_that_could_not_be_dropped_completes_nothing_again(
        self, tabs, monkeypatch, caplog
    ) -> None:
        last = _confirm(tabs[0])
        with monkeypatch.context() as patched:
            patched.setattr(_DraftTable, "clear", fail_call)
            with capture_signals(wizard_completed, action_dispatched) as recorder:
                assert last.send(note="n").address == "/"
        assert [event.signal for event in recorder] == [
            wizard_completed,
            action_dispatched,
        ]
        assert "OrderWizard kept its draft" in caplog.text
        assert last.send(note="n").address == "/"
        again = last.send(note="other")
        assert again.address == "/order/name/"
        assert again.messages == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    def test_only_the_next_pass_drops_it(self, tabs, monkeypatch) -> None:
        last = _confirm(tabs[0])
        with monkeypatch.context() as patched:
            patched.setattr(_DraftTable, "clear", fail_call)
            assert last.send(note="n").address == "/"
            gone = last.send(note="other")
            assert gone.address == "/order/name/"
            assert gone.messages == _told(FormRefusal.FINISHED)
        assert 'value="a"' in gone.html
        assert gone.send(name="new").token.partition(".")[0] != last.token[:32]
        assert len(COMPLETED) == 1

    @pytest.mark.parametrize("answered", [[], [None]], ids=["redirect", "none"])
    def test_a_success_message_that_raises_leaves_the_run_completed(
        self, tabs, monkeypatch, answered: list[None]
    ) -> None:
        ANSWERS.extend(answered)
        last = _confirm(tabs[0])
        monkeypatch.setattr(FormWizard, "get_success_message", fail_call)
        with (
            capture_signals(wizard_completed, action_dispatched) as recorder,
            pytest.raises(ConnectionError),
        ):
            last.post(note="n")
        assert [event.signal for event in recorder] == [
            wizard_completed,
            action_dispatched,
        ]
        assert recorder.events[1].kwargs["response_status"] == 500
        again = last.send(note="other")
        assert again.address == "/order/name/"
        assert again.messages == _told(FormRefusal.FINISHED)
        assert len(COMPLETED) == 1

    @pytest.mark.parametrize("around", [nullcontext, transaction.atomic])
    @pytest.mark.parametrize("mode", [True, "writes"], ids=["entry", "writes"])
    def test_a_commit_hook_of_done_that_raises_changes_no_answer(
        self, tabs, mode: object, around: Callable[[], AbstractContextManager[object]]
    ) -> None:
        def write() -> None:
            Group.objects.create(name="written")
            transaction.on_commit(fail_call)

        with override_next_settings(TRANSACTIONS={"UNSAFE": mode}):
            last = _confirm(tabs[0])
            DURING.append(write)
            with (
                capture_signals(
                    action_hook_failed, wizard_completed, action_dispatched
                ) as recorder,
                around(),
            ):
                assert last.post(note="n").status_code == 302
            assert last.send(note="other").messages == _told(FormRefusal.FINISHED)
        failed, _completed, dispatched = recorder.events
        assert (failed.signal, failed.kwargs["hook"]) == (action_hook_failed, fail_call)
        assert (failed.kwargs["event"], failed.kwargs["using"]) == ("commit", "default")
        assert isinstance(failed.kwargs["error"], ConnectionError)
        assert dispatched.kwargs["response_status"] == 302
        assert Group.objects.filter(name="written").exists()
        assert len(COMPLETED) == 1

    @pytest.mark.parametrize(
        ("answer", "undone"),
        [
            pytest.param(ValidationError("Taken."), ["refund"], id="refuses"),
            pytest.param(ConnectionError(), ["refund"], id="raises"),
            pytest.param(None, [], id="completes"),
        ],
    )
    def test_a_done_that_comes_undone_runs_its_rollback_hooks(
        self, tabs, answer: Exception | None, undone: list[str]
    ) -> None:
        events: list[str] = []
        last = _confirm(tabs[0])
        last.tab.client.raise_request_exception = False
        DURING.append(lambda: on_rollback(lambda: events.append("refund")))
        ANSWERS.append(answer)
        last.post(note="n")
        assert events == undone

    def test_a_rollback_hook_that_raises_gives_the_run_back(self, tabs) -> None:
        last = _confirm(tabs[0])
        DURING.append(lambda: on_rollback(fail_call))
        ANSWERS.append(ValidationError("Taken."))
        with capture_signals(action_hook_failed) as recorder:
            assert last.send(note="n").errors == ["Taken."]
        [failed] = recorder.events
        assert (failed.kwargs["event"], failed.kwargs["using"]) == ("rollback", None)
        assert last.send(note="n").address == "/"

    @pytest.mark.parametrize("mode", [True, "writes", False])
    @pytest.mark.parametrize(
        "error",
        [ValidationError("Taken."), ConnectionError()],
        ids=["refuses", "raises"],
    )
    def test_a_transaction_around_the_request_completes_no_refused_run(
        self, tabs, mode: object, error: Exception
    ) -> None:
        with override_next_settings(TRANSACTIONS={"UNSAFE": mode}):
            last = _confirm(tabs[0])
            last.tab.client.raise_request_exception = False
            ANSWERS.append(error)
            with transaction.atomic():
                last.post(note="n")
            assert last.send(note="n").address == "/"
        assert len(COMPLETED) == 1

    def test_the_message_of_a_done_that_shows_its_page_reads_the_answers(
        self, tabs, monkeypatch
    ) -> None:
        def worded(wizard: FormWizard, _cleaned_data: dict[str, object]) -> str:
            return f"Thanks, {wizard.get_all_cleaned_data().get('name')}"

        monkeypatch.setattr(FormWizard, "get_success_message", worded)
        ANSWERS.append(None)
        assert _confirm(tabs[0]).send(note="n").messages == ["Thanks, a"]

    @pytest.mark.parametrize(
        "site", ["SessionFormWizardBackend"], ids=["session"], indirect=True
    )
    def test_a_store_that_is_down_completes_the_pass_unguarded(
        self, tabs, monkeypatch, caplog
    ) -> None:
        last = _confirm(tabs[0])
        monkeypatch.setattr(caches["default"], "add", fail_call)
        assert last.send(note="n").address == "/"
        assert "The store of the form runs failed" in caplog.text
        assert len(COMPLETED) == 1

    @pytest.mark.parametrize(
        "site", ["SessionFormWizardBackend"], ids=["session"], indirect=True
    )
    def test_a_marked_repeat_completes_nothing_while_the_store_is_down(
        self, tabs, monkeypatch
    ) -> None:
        last = _confirm(tabs[0])
        tabs[0].client.defaults["HTTP_X_NEXT_REPEAT"] = "1"
        with monkeypatch.context() as patched:
            patched.setattr(caches["default"], "add", fail_call)
            assert last.post(note="n").status_code == 503
        assert COMPLETED == []
        assert last.send(note="n").address == "/"
        assert len(COMPLETED) == 1

    def test_a_marked_repeat_that_names_no_pass_completes_nothing(self, tabs) -> None:
        last = _confirm(tabs[0])
        tabs[0].client.defaults["HTTP_X_NEXT_REPEAT"] = "1"
        assert last.post(note="n", _next_form_pass="").status_code == 503
        assert COMPLETED == []
        assert last.post(note="n").status_code == 302
        assert len(COMPLETED) == 1

    def test_a_run_that_could_not_be_marked_still_drops_its_draft(
        self, tabs, monkeypatch, caplog
    ) -> None:
        last = _confirm(tabs[0])
        monkeypatch.setattr(CacheFormRunBackend, "finish", fail_call)
        assert last.send(note="n").address == "/"
        assert "The end of a form run was not kept" in caplog.text
        assert last.send(note="n").address == "/order/name/"
        assert len(COMPLETED) == 1

    @pytest.mark.parametrize(
        "site", ["SessionFormWizardBackend"], ids=["session"], indirect=True
    )
    def test_a_later_step_never_drops_it(self, tabs) -> None:
        one, _two = tabs
        last = _confirm(one)
        ANSWERS.append(HttpResponse(status=502))
        assert last.post(note="first").status_code == 502
        after = one.open("/order/size/").send(size="big")
        assert (after.address, after.shown) == ("/order/confirm/", "a/big")
        end = after.send(note="second")
        assert end.address == "/order/name/"
        assert end.messages == _told(FormRefusal.FINISHED)

    @pytest.mark.parametrize(
        "site", ["SessionFormWizardBackend"], ids=["session"], indirect=True
    )
    def test_a_new_pass_completes_after_an_older_session_was_saved(self, tabs) -> None:
        one, _two = tabs
        last = _confirm(one)
        store = import_module(settings.SESSION_ENGINE).SessionStore
        parallel = store(one.client.cookies[settings.SESSION_COOKIE_NAME].value)
        parallel["cart"] = 1
        assert last.send(note="first").address == "/"
        parallel.save()
        assert _confirm(one, "new").send(note="second").address == "/"
        assert [run["name"] for run in COMPLETED] == ["a", "new"]


@pytest.mark.django_db(transaction=True)
class TestLostDraft:
    """A page whose answers are gone leads to the first step and says so."""

    def test_a_lost_draft_is_named(self, tabs) -> None:
        last = _confirm(tabs[0])
        last.tab.client.cookies.clear()
        gone = last.send(note="n")
        assert gone.address == "/order/name/"
        assert gone.messages == _told(FormRefusal.EXPIRED)
        assert COMPLETED == []

    def test_a_later_step_opened_first_is_checked_too(self, tabs) -> None:
        one, two = tabs
        direct = one.open("/order/confirm/")
        assert direct.send(note="n").messages == _told(FormRefusal.EXPIRED)
        _confirm(two, "q", "r")
        unseen = direct.send(note="n")
        assert unseen.errors == _told(FormRefusal.CHANGED)
        assert unseen.shown == "q/r"

    def test_a_project_without_messages_still_redirects(self, tabs) -> None:
        token = tabs[0].open("/order/confirm/").token
        middleware = [name for name in settings.MIDDLEWARE if name != _MESSAGES]
        with override_settings(MIDDLEWARE=middleware):
            answer = NextClient().post_action(
                "order_wizard",
                {"note": "n", "_next_form_pass": token},
                origin="/order/confirm/",
            )
        assert (answer.status_code, answer.url) == (302, "/order/name/")

    @pytest.mark.parametrize(
        "token",
        [
            pytest.param({}, id="none"),
            pytest.param({"_next_form_pass": "junk"}, id="junk"),
            pytest.param({"_next_form_pass": f"{'a' * 32}.short"}, id="short-seal"),
        ],
    )
    def test_a_page_without_a_token_is_not_checked(
        self, tabs, token: dict[str, str]
    ) -> None:
        last = _confirm(tabs[0])
        answer = last.tab.client.post_action(
            "order_wizard", {"note": "n", **token}, origin="/order/confirm/"
        )
        assert answer.url == "/"
        assert len(COMPLETED) == 1


@pytest.mark.django_db(transaction=True)
class TestShownToken:
    """Only an answer that shows the stored answers anew carries a new token."""

    @pytest.mark.parametrize(
        ("name", "note", "headers"),
        [
            pytest.param("tab2", "typed", {VALIDATE: "note"}, id="blur-over-a-change"),
            pytest.param("a", "", {}, id="invalid"),
        ],
    )
    def test_an_answer_that_names_no_change_keeps_the_token(
        self, tabs, name: str, note: str, headers: dict[str, str]
    ) -> None:
        one, two = tabs
        last = _confirm(one)
        two.open("/order/name/").send(name=name)
        answer = last.tab.client.post_action(
            "order_wizard",
            {"_next_form_pass": last.token, "note": note},
            origin="/order/confirm/",
            partial=True,
            headers=headers,
        )
        assert answer.status_code == 200
        assert pass_token(shown(answer)) == last.token

    def test_a_partial_refusal_carries_a_new_token(self, tabs) -> None:
        one, two = tabs
        name = two.open("/order/name/")
        last = _confirm(one)
        name.send(name="tab2")
        answer = last.post(note="n", partial=True)
        assert answer["X-Next-Form"] == "invalid"
        html = shown(answer)
        assert _told(FormRefusal.CHANGED)[0] in html
        assert pass_token(html) not in {None, last.token}


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("site")
class TestStepsOfAnswers:
    """A step `get_steps` adds or swaps is read and shown by the form it lists."""

    @pytest.fixture()
    def last(self) -> StepPage:
        page = Tab("grown_wizard").open("/grown/kind/").send(kind="full")
        page = page.send(body="a long text").send(extra="typed")
        assert page.address == "/grown/last/"
        return page

    def test_the_last_step_reads_them(self, last: StepPage) -> None:
        assert last.shown == "a long text/typed"
        assert last.send(note="n").address == "/"
        answers = {"kind": "full", "body": "a long text", "extra": "typed", "note": "n"}
        assert [answers] == COMPLETED

    @pytest.mark.parametrize(
        ("step", "drawn"),
        [("body", "Long body"), ("extra", 'name="extra" value="typed"')],
    )
    def test_a_visit_shows_them_again(
        self, last: StepPage, step: str, drawn: str
    ) -> None:
        page = last.tab.open(f"/grown/{step}/")
        assert drawn in page.html
        assert page.errors == []

    def test_a_partial_advance_shows_them_again(self, last: StepPage) -> None:
        kind = last.tab.open("/grown/kind/")
        assert "Long body" in shown(kind.post(kind="full", partial="steps"))

    def test_a_choice_of_a_swapped_step_reaches_every_later_step(self) -> None:
        page = Tab("chain_wizard").open("/chain/kind/").send(kind="full")
        page = page.send(body="alpha beta").send(tag="alpha")
        assert page.address == "/chain/pair/"
        assert page.tab.open("/chain/tag/").errors == []
        assert page.send(pair="alphaalpha").address == "/"
        [answers] = COMPLETED
        assert (answers["tag"], answers["pair"]) == ("alpha", "alphaalpha")

    def test_a_step_an_added_step_brings_in_is_asked_for(self) -> None:
        page = Tab("quote_wizard").open("/quote/kind/").send(kind="quote")
        page = page.send(source="web")
        assert page.address == "/quote/link/"
        assert 'name="link"' in page.html
        page = page.tab.open("/quote/confirm/").send(comment="skipped")
        assert (page.address, COMPLETED) == ("/quote/link/", [])
        page.send(link="here").send(comment="done")
        [answers] = COMPLETED
        assert answers == {
            "kind": "quote",
            "source": "web",
            "link": "here",
            "comment": "done",
        }

    def test_a_step_no_answer_brings_in_any_more_is_left_out(self) -> None:
        page = Tab("quote_wizard").open("/quote/kind/").send(kind="quote")
        page.send(source="web").send(link="here")
        page = page.tab.open("/quote/kind/").send(kind="note")
        assert page.address == "/quote/confirm/"
        page.send(comment="done")
        assert COMPLETED == [{"kind": "note", "comment": "done"}]

    def test_a_choice_of_every_answer_before_it_can_be_made(self) -> None:
        page = Tab("shade_wizard").open("/shade/words/").send(words="one two")
        page = page.send(tag="one").send(color="one red")
        assert page.address == "/shade/shade/"
        assert "light one red" in page.html
        assert page.send(shade="light one red").address == "/"
        [answers] = COMPLETED
        assert (answers["color"], answers["shade"]) == ("one red", "light one red")

    @pytest.mark.parametrize("partial", [False, "steps"], ids=["page", "zone"])
    def test_a_row_shows_what_is_saved_beside_the_answer(
        self, *, partial: bool | str
    ) -> None:
        for name in ("Saved", "Taken"):
            Group.objects.create(name=name)
        page = Tab("rename_wizard").open("/rename/name/")
        refused = shown(page.post(name="Taken", partial=partial))
        assert 'value="Taken"' in refused
        assert 'id="shown">Saved<' in refused
        page.send(name="Typed")
        again = page.tab.open("/rename/name/")
        assert 'value="Typed"' in again.html
        assert again.shown == "Saved"

    def test_the_first_read_lists_the_steps_of_the_answers(
        self, last: StepPage, monkeypatch
    ) -> None:
        listed = []
        render = FormWizard.template_namespace

        def reading(wizard: FormWizard) -> object:
            fresh = type(wizard)(wizard.request, wizard.url_kwargs)
            fresh.get_cleaned_data_for_step("kind")
            listed.append(fresh.step_names())
            return render(wizard)

        monkeypatch.setattr(FormWizard, "template_namespace", reading)
        last.tab.open(last.address)
        assert listed == [["kind", "body", "extra", "last"]]

    def test_a_hook_that_lists_the_steps_reads_none_of_its_own(
        self, last: StepPage, monkeypatch
    ) -> None:
        listed = []

        def hook(wizard: FormWizard, step: str | None = None) -> dict[str, object]:
            listed.append((step, wizard.get_cleaned_data_for_step(step)))
            wizard.step_names()
            return {}

        monkeypatch.setattr(FormWizard, "get_form_kwargs", hook)
        assert last.tab.open(last.address).shown == "a long text/typed"
        assert {read for _step, read in listed} == {None}


_LEASE = 300
_END = RunRecord(
    finished=True, owner="o", content="c", outcome={"kind": "page"}, session="key"
)


def _claimed(name: str) -> RunClaim:
    claim = claim_run(run_slot("wiz", name))
    assert isinstance(claim, RunClaim)
    return claim


@pytest.fixture()
def later(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    return movable_clocks(monkeypatch)


@pytest.fixture()
def _empty_store() -> Generator[None, None, None]:
    caches["default"].clear()
    yield
    caches["default"].clear()


@pytest.mark.usefixtures("_empty_store")
class TestRunClaim:
    """One request holds a run, and only its holder ends it or frees it."""

    def test_a_claim_is_taken_once_until_released(self) -> None:
        claim = _claimed("once")
        assert claim_run(claim.slot) == RunRecord()
        assert read_run(claim.slot).refusal is FormRefusal.RUNNING
        assert read_run(run_slot("other", "once")) is None
        claim.release()
        assert read_run(claim.slot) is None

    def test_a_finished_run_is_never_claimed_again(self) -> None:
        claim = _claimed("done")
        claim.finish(_END)
        assert claim_run(claim.slot) == _END
        assert read_run(claim.slot).refusal is FormRefusal.FINISHED

    def test_the_end_of_a_run_survives_a_store_that_keeps_json(
        self, monkeypatch
    ) -> None:
        claim = _claimed("json")
        store_json(monkeypatch)
        claim.finish(_END)
        assert read_run(claim.slot) == _END

    def test_an_end_without_an_answer_reads_as_one(self) -> None:
        claim = _claimed("mute")
        claim.finish(RunRecord(finished=True))
        assert read_run(claim.slot) == RunRecord(finished=True)

    def test_a_claim_freed_before_it_is_read_is_taken(self, monkeypatch) -> None:
        store, claim = caches["default"], _claimed("freed")

        def freed(key: str) -> None:
            store.delete(key)

        with monkeypatch.context() as patched:
            patched.setattr(store, "get", freed)
            taken = claim_run(claim.slot)
        assert isinstance(taken, RunClaim)
        assert store.get(claim.slot) == taken.value

    def test_a_claim_whose_reply_was_lost_is_held(self, monkeypatch) -> None:
        store = caches["default"]
        add = store.add

        def unanswered(*args: object) -> bool:
            add(*args)
            return False

        monkeypatch.setattr(store, "add", unanswered)
        assert isinstance(claim_run("slot"), RunClaim)

    def test_a_claim_a_replica_shows_late_is_still_met(self, monkeypatch) -> None:
        assert isinstance(claim_run("slot"), RunClaim)
        store, slept = caches["default"], []
        get = store.get
        monkeypatch.setattr(time, "sleep", slept.append)
        monkeypatch.setattr(store, "get", lambda key: get(key) if slept else None)
        assert claim_run("slot") == RunRecord()

    def test_a_store_that_swallows_its_errors_guards_nothing(
        self, monkeypatch, caplog
    ) -> None:
        swallow_errors(monkeypatch)
        assert claim_run("slot") is None
        [record] = caplog.records
        assert "'default'" in str(record.exc_info[1])

    @pytest.mark.parametrize(
        ("at_least", "kept"),
        [(0, 86_400), (60, 86_400), (90_000, 90_000)],
        ids=["own", "shorter", "longer"],
    )
    def test_the_end_of_a_run_outlives_its_lease(
        self, later, at_least: int, kept: int
    ) -> None:
        claim = _claimed("kept")
        claim.finish(_END, at_least)
        later(kept - 5)
        assert read_run(claim.slot) == _END
        later(kept + 5)
        assert read_run(claim.slot) is None

    def test_a_claim_past_its_lease_leaves_the_next_one_alone(self, later) -> None:
        late = _claimed("late")
        later(_LEASE + 1)
        current = _claimed("late")
        late.release()
        late.finish(_END)
        assert read_run(late.slot) == RunRecord()
        current.release()
        assert read_run(late.slot) is None

    @pytest.mark.parametrize("clock", ["time", "monotonic"])
    def test_a_clock_set_back_or_stopped_renews_no_lease(
        self, later, clock: str
    ) -> None:
        late = _claimed("late")
        later(_LEASE + 1)
        _claimed("late")
        later(0, clock)
        late.finish(_END)
        late.release()
        assert read_run(late.slot) == RunRecord()

    def test_an_answer_the_store_refuses_still_ends_the_run(
        self, monkeypatch, caplog
    ) -> None:
        claim, store = _claimed("refused"), caches["default"]
        put = store.set

        def refusing(key: str, value: dict[str, object], timeout: int) -> None:
            if value["outcome"] is not None:
                raise ConnectionError
            put(key, value, timeout)

        monkeypatch.setattr(store, "set", refusing)
        claim.finish(_END)
        assert read_run(claim.slot) == replace(_END, outcome=None)
        assert [record.exc_info[0] for record in caplog.records] == [ConnectionError]

    def test_a_run_past_its_lease_still_ends_when_nobody_took_it(self, later) -> None:
        late = _claimed("alone")
        later(_LEASE + 1)
        late.finish(_END)
        assert read_run(late.slot) == _END

    def test_a_late_end_leaves_a_claim_taken_as_it_looked(
        self, later, monkeypatch
    ) -> None:
        store, late = caches["default"], _claimed("raced")
        later(_LEASE + 1)

        def taken(key: str) -> None:
            assert store.add(key, "another", _LEASE)

        with monkeypatch.context() as patched:
            patched.setattr(store, "get", taken)
            late.finish(_END)
        assert store.get(late.slot) == "another"

    def test_the_cache_and_the_lease_come_from_the_settings(self, monkeypatch) -> None:
        locmem = "django.core.cache.backends.locmem.LocMemCache"
        stores = {
            "default": {"BACKEND": locmem, "LOCATION": "runs-default"},
            "claims": {"BACKEND": locmem, "LOCATION": "runs-claims"},
        }
        entry = _entry(CACHE_ALIAS="claims", LEASE=7)
        kept: list[int] = []
        with (
            override_settings(CACHES=stores),
            override_next_settings(FORM_RUN_BACKEND=entry),
        ):
            add = caches["claims"].add

            def recorded(key: str, value: str, timeout: int) -> bool:
                kept.append(timeout)
                return add(key, value, timeout)

            monkeypatch.setattr(caches["claims"], "add", recorded)
            claim = _claimed("alias")
            assert caches["claims"].get(claim.slot) == claim.value
            assert caches["default"].get(claim.slot) is None
        assert kept == [7]

    def test_a_cache_no_setting_names_raises(self) -> None:
        with (
            override_next_settings(FORM_RUN_BACKEND=_entry(CACHE_ALIAS="nowhere")),
            pytest.raises(InvalidCacheBackendError),
        ):
            claim_run("slot")

    def test_a_store_that_fails_guards_nothing(self, monkeypatch, caplog) -> None:
        for name in ("add", "get"):
            monkeypatch.setattr(caches["default"], name, fail_call)
        assert claim_run("slot") is None
        assert read_run("slot") is None
        assert [record.exc_info[0] for record in caplog.records] == [
            ConnectionError
        ] * 2


def _entry(**options: object) -> dict[str, object]:
    return {"BACKEND": "next.forms.CacheFormRunBackend", "OPTIONS": options}


class _Plain(FormRunBackend):
    """A backend of a project that names nothing but its store."""

    def claim(self, slot) -> str:
        return "held"

    def read(self, slot) -> None:
        return None

    def finish(self, slot, value, record, at_least=0) -> None:
        return None

    def release(self, slot, value) -> None:
        return None


class TestRunBackend:
    """A backend decides what a repeat meets, and the bundled one reads its options."""

    def test_the_defaults_of_the_bundled_backend(self) -> None:
        backend = run_backend_manager.get()
        assert isinstance(backend, CacheFormRunBackend)
        assert (backend.cache_alias, backend.timeout) == ("default", 86_400)
        assert (backend.lease, backend.wait_seconds) == (300, 0)

    @pytest.mark.parametrize(
        "options",
        [{"TIMEOUT": 0}, {"LEASE": "1"}, {"WAIT": -1}, {"CACHE_ALIAS": ""}, "none"],
        ids=str,
    )
    def test_an_option_of_another_shape_raises(self, options: object) -> None:
        with pytest.raises(SettingShapeError):
            CacheFormRunBackend({"OPTIONS": options})

    def test_a_backend_of_a_project_inherits_the_safe_answers(self) -> None:
        backend = _Plain({"OPTIONS": {}})
        request = HttpRequest()
        assert backend.wait("slot") is None
        assert backend.replays(request, same=True)
        assert not backend.replays(request, same=False)
        assert not backend.shared

    @pytest.mark.parametrize(
        ("cache", "shared"),
        [
            pytest.param(f"{_CACHES}.db.DatabaseCache", True, id="database"),
            pytest.param(f"{_CACHES}.redis.RedisCache", True, id="redis"),
            pytest.param(f"{_CACHES}.memcached.PyMemcacheCache", True, id="memcached"),
            pytest.param(f"{_CACHES}.filebased.FileBasedCache", False, id="files"),
            pytest.param(f"{__name__}.HouseDatabase", True, id="subclass-of-shared"),
            pytest.param(f"{_CACHES}.locmem.LocMemCache", False, id="local"),
            pytest.param(f"{_CACHES}.dummy.DummyCache", False, id="dummy"),
            pytest.param(f"{__name__}.HouseMemory", False, id="subclass-of-local"),
            pytest.param(f"{__name__}.Foreign", False, id="foreign"),
            pytest.param("nowhere.Cache", False, id="missing-class"),
        ],
    )
    def test_the_bundled_backend_is_shared_as_its_cache_is(
        self, cache: str, *, shared: bool
    ) -> None:
        held = {"BACKEND": cache, "LOCATION": "held"}
        with override_settings(CACHES={**settings.CACHES, "held": held}):
            backend = CacheFormRunBackend({"OPTIONS": {"CACHE_ALIAS": "held"}})
            assert backend.shared is shared
            unnamed = CacheFormRunBackend({"OPTIONS": {"CACHE_ALIAS": "gone"}})
            assert not unnamed.shared

    def test_a_backend_is_given_the_value_of_its_own_claim(self, monkeypatch) -> None:
        backend, freed = _Plain(), []
        monkeypatch.setattr(run_backend_manager, "get", lambda: backend)
        monkeypatch.setattr(_Plain, "release", lambda _self, *args: freed.append(args))
        _claimed("own").release()
        assert freed == [(run_slot("wiz", "own"), "held")]

    def test_every_slot_is_as_long_as_the_contract_says(self) -> None:
        slots = [run_slot("a", "b"), run_slot("ü" * 300, "n" * 128)]
        assert [(len(slot), slot.isascii()) for slot in slots] == [(78, True)] * 2


@pytest.mark.usefixtures("_empty_store")
class TestWait:
    """The bundled backend looks at a run under way until it ends or time is up."""

    @pytest.fixture()
    def slept(self, monkeypatch) -> list[float]:
        slept: list[float] = []
        monkeypatch.setattr(time, "sleep", slept.append)
        return slept

    def _wait(self, slot: str, seconds: float) -> None:
        with override_next_settings(FORM_RUN_BACKEND=_entry(WAIT=seconds)):
            wait_run(slot)

    def test_it_ends_with_the_run(self, monkeypatch) -> None:
        slept: list[float] = []
        claim = _claimed("waited")

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            claim.finish(_END)

        monkeypatch.setattr(time, "sleep", sleep)
        self._wait(claim.slot, 10)
        assert slept == [0.05]

    def test_its_pauses_grow_and_add_up_to_its_seconds(self, slept) -> None:
        self._wait(_claimed("endless").slot, 2)
        assert slept[:3] == [0.05, 0.1, 0.2]
        assert max(slept) == 0.5
        assert sum(slept) == pytest.approx(2)

    def test_a_run_that_is_over_costs_no_pause(self, slept) -> None:
        self._wait(run_slot("wiz", "free"), 2)
        assert slept == []

    def test_no_seconds_ask_no_store(self, slept, monkeypatch, caplog) -> None:
        monkeypatch.setattr(caches["default"], "get", fail_call)
        self._wait("slot", 0)
        assert (slept, caplog.records) == ([], [])

    def test_a_store_that_fails_ends_it(self, slept, monkeypatch, caplog) -> None:
        monkeypatch.setattr(caches["default"], "get", fail_call)
        self._wait("slot", 2)
        assert slept == []
        assert [record.exc_info[0] for record in caplog.records] == [ConnectionError]


def test_a_wizard_refuses_to_be_repeatable() -> None:
    with pytest.raises(TypeError, match=r"Again sets Meta\.repeatable"):
        type("Again", (FormWizard,), {"Meta": type("Meta", (), {"repeatable": True})})


def test_a_seal_follows_every_answer_and_never_shows_one() -> None:
    sealed = seal([("name", {"name": ("Ada",)})])
    assert "Ada" not in sealed
    assert sealed == seal([("name", {"name": ("Ada",)})])
    assert sealed != seal([("name", {"name": ("Bo",)})])
    assert sealed != seal([("other", {"name": ("Ada",)})])


def test_a_seal_needs_the_secret_key() -> None:
    answers = [("name", {"name": ("Ada",)})]
    sealed = seal(answers)
    with override_settings(SECRET_KEY="another"):
        assert seal(answers) != sealed


@pytest.mark.parametrize(
    ("one", "other"),
    [
        pytest.param([("a", "1"), ("b", "2")], [("a", "1b2")], id="joined"),
        pytest.param([("a", "1", "2")], [("a", "1"), ("2",)], id="values"),
        pytest.param([("a",), ("b",)], [("a", "b")], id="rows"),
        pytest.param([("a", "")], [("a",)], id="empty-value"),
        pytest.param([("a",), ()], [("a",)], id="empty-row"),
        pytest.param([("1:a",)], [("1", "a")], id="length-in-a-value"),
        pytest.param([("жук",)], [("жyк",)], id="another-alphabet"),
        pytest.param([("\ud800",)], [("\ud801",)], id="lone-surrogates"),
    ],
)
def test_no_two_sets_of_rows_share_a_digest(one, other) -> None:
    assert posted_digest("salt", one) == posted_digest("salt", list(one))
    assert posted_digest("salt", one) != posted_digest("salt", other)
    assert posted_digest("salt", one) != posted_digest("pepper", one)


def test_a_seal_tells_a_step_from_a_field() -> None:
    assert seal([("a", {"b": ()})]) != seal([("a", {}), ("b", {})])


def test_a_seal_ignores_the_order_of_the_fields() -> None:
    one = seal([("name", {"a": ("1",), "b": ("2",)})])
    assert one == seal([("name", {"b": ("2",), "a": ("1",)})])
