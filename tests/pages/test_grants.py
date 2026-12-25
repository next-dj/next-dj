from pathlib import Path

import pytest
from django.contrib.auth.models import AnonymousUser, User
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from next.deps.cache import DependencyCache
from next.deps.context import ResolutionContext
from next.pages import access as pages_access, grants as pages_grants, page
from next.pages.access import ADMITTED, Admission, PageRefusal
from next.pages.grants import (
    Grant,
    GuardVisit,
    admitted_visit,
    forget_result,
    granted,
    guard_seed,
    keep_grant,
    spend_grants,
)
from next.pages.loaders import load_page_module
from next.pages.visits import Visit, visit_request
from next.requests import next_of
from tests.support import routed, write_page
from tests.support.cases.admission import RAN


_RECORDING = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from next.pages import context, page
from tests.support.cases.admission import RAN

page.login_required()
template = "{{ early }} {{ gate }} {{ late }}"


@context("early")
def early() -> str:
    RAN.append("early")
    return "early"


@context("favor")
def favor() -> str:
    RAN.append("favor")
    return "favor"


@context("gate", guard=True)
def gate(request: HttpRequest, early: str) -> list[str]:
    RAN.append(f"gate {request.method}")
    if request.GET.get("deny"):
        raise PermissionDenied
    return ["gate"]


@context("late")
def late(gate: list[str]) -> str:
    RAN.append("late")
    return "late"
"""

_ASYNC = _RECORDING.replace("def gate(", "async def gate(")
_UNDECLARED = "template = 'x'\n"


@pytest.fixture()
def ran() -> list[str]:
    """Return the record of every context callable run, empty at the start."""
    RAN.clear()
    return RAN


@pytest.fixture()
def asked(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Return the rules `enforce` was asked, in order."""
    seen: list[object] = []
    original = pages_access.enforce

    def spy(rule, *args, **kwargs):
        seen.append(rule)
        return original(rule, *args, **kwargs)

    monkeypatch.setattr(pages_access, "enforce", spy)
    return seen


@pytest.fixture()
def member(db) -> User:
    return User.objects.create_user("member", password="x")


def _page(root: Path, trail: str = "p", source: str = _RECORDING) -> Path:
    page_path = write_page(root, trail, source)
    load_page_module(page_path)
    return page_path


def _post(rf, user: object, url: str = "/_next/form/x/") -> HttpRequest:
    request = rf.post(url, {"note": "hi"})
    request.user = user
    return request


def _admit(page_path: Path, request: HttpRequest, **options: object) -> Admission:
    options.setdefault("visit", Visit("/p/"))
    return page.admits(page_path, request, {}, {}, **options)


def _status(outcome: Admission) -> int | None:
    return outcome.status if isinstance(outcome, PageRefusal) else None


class TestOneGrantARequest:
    """A page is asked its rule and its guard steps once a request, kwargs and user."""

    def test_a_second_ask_runs_nothing(self, tmp_path, rf, member, ran, asked) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        assert _admit(page_path, request) is ADMITTED
        assert _admit(page_path, request) is ADMITTED

        assert ran == ["early", "gate GET"]
        assert len(asked) == 1

    def test_another_visit_runs_the_guards_and_keeps_the_rule(
        self, tmp_path, rf, member, ran, asked
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        denied = _admit(page_path, request, visit=Visit("/p/?deny=1"))

        assert isinstance(denied, PageRefusal)
        assert isinstance(denied.error, PermissionDenied)
        assert ran == ["early", "gate GET", "early", "gate GET"]
        assert len(asked) == 1

    def test_the_rule_alone_then_the_guards(
        self, tmp_path, rf, member, ran, asked
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request, guards=False)
        _admit(page_path, request, guards=False)
        assert ran == []
        _admit(page_path, request)

        assert ran == ["early", "gate GET"]
        assert len(asked) == 1

    def test_other_kwargs_another_user_and_another_request_ask_again(
        self, tmp_path, rf, member, asked
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        other = User.objects.create_user("other", password="x")

        _admit(page_path, request)
        page.admits(page_path, request, {"pk": 3}, {}, visit=Visit("/p/"))
        request.user = other
        _admit(page_path, request)
        _admit(page_path, _post(rf, other))

        assert len(asked) == 4

    def test_a_refusal_is_never_remembered(self, tmp_path, rf, asked) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, AnonymousUser())

        refusals = [_admit(page_path, request) for _ in range(2)]

        assert [_status(refusal) for refusal in refusals] == [302, 302]
        assert len(asked) == 2
        assert next_of(request).grants is None

    def test_a_visit_starts_with_no_grant(self, tmp_path, rf, member) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)

        assert next_of(visit_request(request, "/p/")).grants is None

    @pytest.mark.parametrize(
        ("url", "carried"), [(None, True), ("/p/", False)], ids=("no_url", "url")
    )
    def test_a_rule_alone_rides_only_a_visit_without_a_url(
        self, tmp_path, rf, member, url, carried
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        _admit(page_path, request, guards=False)

        with admitted_visit(request, Visit(url)) as visit:
            assert (granted(visit, page_path, {}) is not None) is carried

    def test_a_lifted_default_login_keeps_no_grant(self, tmp_path, rf) -> None:
        page_path = _page(tmp_path, "open", _UNDECLARED)
        request = _post(rf, AnonymousUser())

        with routed(tmp_path, LOGIN_REQUIRED=True):
            lifted = _admit(page_path, request, visit=Visit("/open/"), lifted=True)
            asked = _admit(page_path, request, visit=Visit("/open/"))

        assert (_status(lifted), _status(asked)) == (None, 302)


class TestGuardResults:
    """The context render after an admission takes the guard answers it holds."""

    def test_a_render_calls_no_admitted_step_again(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        html = page.render(page_path, request, {})

        assert html == "early [&#x27;gate&#x27;] late"
        assert ran == ["early", "gate GET", "favor", "late"]

    def test_an_async_guard_answers_a_render_once(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path, source=_ASYNC)
        request = _post(rf, member)

        _admit(page_path, request)
        context = page.build_render_context(page_path, request, {})

        assert context["gate"] == ["gate"]
        assert ran == ["early", "gate GET", "favor", "late"]

    def test_a_spent_grant_keeps_the_verdict_and_no_value(
        self, tmp_path, rf, member, ran, asked
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        spend_grants(request)
        assert _admit(page_path, request) is ADMITTED
        page.build_render_context(page_path, request, {})

        assert ran == ["early", "gate GET", "early", "favor", "gate GET", "late"]
        assert len(asked) == 1

    def test_a_spent_async_guard_asks_the_visit(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path, source=_ASYNC)
        request = _post(rf, member)

        _admit(page_path, request)
        spend_grants(request)
        context = page.build_render_context(page_path, request, {})

        assert context["gate"] == ["gate"]
        assert ran == ["early", "gate GET", "early", "favor", "gate GET", "late"]

    def test_a_spent_page_view_grant_asks_the_request_it_admitted(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request, visit=None)
        spend_grants(request)
        page.build_render_context(page_path, request, {})

        assert ran == ["early", "gate POST", "early", "favor", "gate POST", "late"]

    def test_a_spent_grant_builds_no_visit_for_a_run_that_asks_no_guard(
        self, tmp_path, rf, member, monkeypatch
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        _admit(page_path, request)
        spend_grants(request)
        built: list[str | None] = []

        def visit(live: HttpRequest, url: str | None, match: None) -> HttpRequest:
            built.append(url)
            return visit_request(live, url, match)

        monkeypatch.setattr(pages_grants, "visit_request", visit)
        steps = page.contexts.graph(page_path).steps
        seed = guard_seed(request, page_path, {}, steps)
        assert built == []
        assert seed.visit is not None
        assert seed.visit.steps == frozenset({2})
        context = ResolutionContext(request, None, {}, {}, DependencyCache())
        for _ in range(2):
            with seed.visit.asking(context) as visited:
                assert visited.request.method == "GET"
        assert built == ["/p/"]

    def test_a_forgotten_guard_result_is_asked_of_the_visit(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        (grant,) = next_of(request).grants
        forget_result(request, grant.taken[2])
        page.build_render_context(page_path, request, {})

        assert ran == ["early", "gate GET", "favor", "gate GET", "late"]

    def test_a_visit_takes_the_answers_of_its_url_and_spends_them(
        self, tmp_path, rf, member, ran, asked
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        _admit(page_path, request)

        for _ in range(2):
            with admitted_visit(request, Visit("/p/")) as visit:
                page.build_render_context(page_path, visit, {})

        first = ["early", "gate GET", "favor", "late"]
        assert ran == [*first, "early", "favor", "gate GET", "late"]
        assert _admit(page_path, request) is ADMITTED
        assert len(asked) == 1

    def test_a_visit_of_another_url_takes_and_spends_nothing(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        _admit(page_path, request)

        with admitted_visit(request, Visit("/p/?q=1")) as visit:
            page.build_render_context(page_path, visit, {})
        page.build_render_context(page_path, request, {})

        again = ["early", "favor", "gate GET", "late"]
        assert ran == ["early", "gate GET", *again, "favor", "late"]

    def test_a_forgotten_answer_is_asked_on_the_visit_without_another(
        self, tmp_path, rf, member, ran, monkeypatch
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)
        _admit(page_path, request)
        (grant,) = next_of(request).grants
        forget_result(request, grant.taken[2])
        monkeypatch.setattr(GuardVisit, "asking", None)

        with admitted_visit(request, Visit("/p/")) as visit:
            page.build_render_context(page_path, visit, {})

        assert ran == ["early", "gate GET", "favor", "gate GET", "late"]

    def test_a_value_no_step_returned_forgets_nothing(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        (grant,) = next_of(request).grants
        taken = grant.taken
        forget_result(request, object())

        assert grant.taken is taken
        assert grant.asked == frozenset()

    def test_a_forgotten_plain_result_is_asked_of_the_live_request(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        (grant,) = next_of(request).grants
        forget_result(request, grant.taken[0])
        page.build_render_context(page_path, request, {})

        assert grant.asked == frozenset()
        assert ran == ["early", "gate GET", "early", "favor", "late"]

    def test_a_render_without_an_admission_calls_every_step(
        self, tmp_path, rf, member, ran
    ) -> None:
        page_path = _page(tmp_path)

        page.build_render_context(page_path, _post(rf, member), {})

        assert ran == ["early", "favor", "gate POST", "late"]

    def test_results_of_another_run_order_are_left(self, tmp_path, rf, member) -> None:
        page_path = _page(tmp_path)
        request = _post(rf, member)

        _admit(page_path, request)
        steps = page.contexts.graph(page_path).steps

        assert set(guard_seed(request, page_path, {}, steps).taken) == {0, 2}
        assert guard_seed(request, page_path, {}, (*steps,)).taken == {}
        assert guard_seed(None, page_path, {}, steps).taken == {}
        assert guard_seed(request, page_path, {"pk": 3}, steps).taken == {}
        assert guard_seed(request, tmp_path / "q" / "page.py", {}, steps).taken == {}


class TestGrantHelpers:
    """The helpers read and write the one list of grants a request keeps."""

    def test_a_request_without_grants_reads_none_and_spends_nothing(self, rf) -> None:
        request = rf.get("/")

        spend_grants(request)
        forget_result(request, object())

        assert granted(request, Path("/p/page.py"), {}) is None
        assert next_of(request).grants is None

    def test_a_kept_grant_is_read_back_by_page_kwargs_and_user(self, rf) -> None:
        request = rf.get("/")
        request.user = user = object()
        grant = Grant(Path("/p/page.py"), {"pk": 3}, user)

        keep_grant(request, grant)
        keep_grant(request, Grant(Path("/q/page.py"), {}, user))

        assert granted(request, Path("/p/page.py"), {"pk": 3}) is grant
        assert granted(request, Path("/p/page.py"), {"pk": 4}) is None
        assert len(next_of(request).grants) == 2
