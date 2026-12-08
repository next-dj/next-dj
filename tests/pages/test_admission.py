from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import BadRequest, PermissionDenied
from django.http import HttpRequest, HttpResponseRedirect

from next.pages import page
from next.pages.errors import PageModuleImportError
from next.pages.grants import granted
from next.pages.loaders import load_page_module
from next.partial import ForeignPageNotAuthorizedError, Patches
from next.partial.errors import DynamicForeignPageError
from next.partial.intercept import refuse_intercept
from next.partial.shaping.outcomes import _step_denies
from next.testing import NextClient
from tests.support import partial_request, routed, write_page
from tests.support.access import client_as
from tests.support.cases.admission import (
    ADMISSION_CASES,
    BODY,
    RAN,
    RENDERED,
    ZONE,
    AdmissionCase,
)


pytestmark = pytest.mark.django_db

_CASES = pytest.mark.parametrize("case", ADMISSION_CASES, ids=lambda case: case.id)


@pytest.fixture()
def rendered() -> list[str]:
    """Return the record of every `render()` run, empty at the start of a test."""
    RENDERED.clear()
    return RENDERED


@pytest.fixture()
def root(tmp_path: Path, rendered: list[str]) -> Path:
    """Write the page of every case under one routed tree."""
    pages = tmp_path / "pages"
    for case in ADMISSION_CASES:
        case.write(pages)
    return pages


def load_page(page_path: Path) -> Path:
    """Run the `page.py` at `page_path`, so its context callables are registered."""
    load_page_module(page_path)
    return page_path


def _anonymous(request: HttpRequest) -> HttpRequest:
    request.user = AnonymousUser()
    return request


def _morphed(patches: Patches, **route: object) -> int | None:
    """Return the status a morph was refused with, `None` once it recorded its op."""
    try:
        patches.morph(zone=ZONE, **route)
    except ForeignPageNotAuthorizedError as refusal:
        assert patches.envelope().ops == ()
        return refusal.status_code
    assert [op.target for op in patches.envelope().ops[:1]] == [{"zone": ZONE}]
    return None


class TestPageView:
    """The view of a page asks its rule and runs its guard steps, then renders."""

    @_CASES
    def test_a_get(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            response = NextClient().get(case.url)
        expected = 302 if case.renders else case.refused or 200
        assert response.status_code == expected
        assert rendered == ([case.url] if case.renders else [])

    @_CASES
    def test_a_zone_get(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            response = NextClient().get_zones(case.url, ZONE)
        expected = 302 if case.renders else case.refused or 200
        assert response.status_code == expected
        assert rendered == ([case.url] if case.renders else [])


_ZONED_GUARD = """
from django.core.exceptions import PermissionDenied

from next.pages import context, page

page.public()


@context("gate", guard=True, zone="aside")
def gate() -> bool:
    raise PermissionDenied
"""


class TestZoneGet:
    """A zone GET runs every guard step of the page, one bound to another zone too."""

    def test_a_guard_of_another_zone_refuses(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        load_page(write_page(root, "z", _ZONED_GUARD, body=BODY))
        with routed(root):
            response = NextClient().get_zones("/z/", ZONE)
        assert response.status_code == 403


_GUARDED_RENDER = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.pages import context, page
from tests.support.cases.admission import RAN, RENDERED

page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> str:
    RAN.append("gate")
    if not request.user.is_authenticated:
        raise PermissionDenied
    return "member"


def render(request: HttpRequest) -> object:
    RENDERED.append(request.path)
    return {answer}
"""

_DOWNLOAD = 'HttpResponse("rows", content_type="text/plain")'
_ANSWERS = pytest.mark.parametrize(
    ("answer", "body"),
    [
        ('HttpResponse("built")', b"built"),
        (_DOWNLOAD, b"rows"),
        ('"<p>{{ gate }}</p>"', b"<p>member</p>"),
    ],
    ids=["response", "download", "body"],
)


class TestGuardStepsBeforeRender:
    """The view of a page runs its guard steps before `render()`, once a request."""

    def _root(self, tmp_path: Path, answer: str) -> Path:
        root = tmp_path / "pages"
        load_page(write_page(root, "g", _GUARDED_RENDER.format(answer=answer)))
        RAN.clear()
        return root

    @_ANSWERS
    def test_a_refused_visitor_never_reaches_render(
        self, tmp_path: Path, rendered, answer: str, body: bytes
    ) -> None:
        with routed(self._root(tmp_path, answer)):
            response = NextClient().get("/g/")
        assert response.status_code == 403
        assert (RAN, rendered) == (["gate"], [])

    @_ANSWERS
    def test_an_admitted_visitor_meets_each_guard_once(
        self, tmp_path: Path, rendered, answer: str, body: bytes
    ) -> None:
        with routed(self._root(tmp_path, answer)):
            response = client_as("visitor").get("/g/")
        assert (response.status_code, response.content) == (200, body)
        assert (RAN, rendered) == (["gate"], ["/g/"])


_REDIRECTING = """
from django.http import HttpRequest, HttpResponsePermanentRedirect

from next.pages import context, page
from tests.support.cases.admission import RAN

page.public()


@context("first", guard=True)
def first(request: HttpRequest) -> object:
    RAN.append("first")
    if request.GET.get("go") == "1":
        return HttpResponsePermanentRedirect("../elsewhere/")
    return "kept"


@context("second", guard=True)
def second(request: HttpRequest) -> str:
    RAN.append("second")
    return "kept"
"""

_ASYNC_REDIRECTING = """
from django.http import HttpRequest, HttpResponseRedirect

from next.pages import context, page
from tests.support.cases.admission import RAN

page.public()


@context("gate", guard=True)
async def gate(request: HttpRequest) -> object:
    RAN.append("gate")
    return HttpResponseRedirect("/elsewhere/")
"""


class TestRedirectingGuard:
    """A guard step that returns a redirect answers the request with it, as a rule."""

    def _root(self, tmp_path: Path, source: str) -> Path:
        root = tmp_path / "pages"
        load_page(write_page(root, "r", source, body="<p>{{ first }}</p>"))
        RAN.clear()
        return root

    def test_a_get_answers_the_location_the_guard_returned(
        self, tmp_path: Path
    ) -> None:
        with routed(self._root(tmp_path, _REDIRECTING)):
            response = NextClient().get("/r/?go=1")
        assert (response.status_code, response["Location"]) == (301, "../elsewhere/")

    def test_the_first_redirect_stops_the_guard_steps(self, tmp_path: Path) -> None:
        with routed(self._root(tmp_path, _REDIRECTING)):
            NextClient().get("/r/?go=1")
        assert RAN == ["first"]

    def test_an_admitted_render_runs_each_guard_once(self, tmp_path: Path) -> None:
        with routed(self._root(tmp_path, _REDIRECTING)):
            response = NextClient().get("/r/")
        assert response.content.decode().endswith("<p>kept</p>")
        assert RAN == ["first", "second"]

    def test_a_redirect_leaves_no_grant(self, tmp_path: Path, rf) -> None:
        page_path = self._root(tmp_path, _REDIRECTING) / "r" / "page.py"
        request = _anonymous(rf.get("/r/?go=1"))
        denial = page.admission(page_path, request, {}, {})
        assert denial is not None
        assert granted(request, page_path, {}) is None

    @pytest.mark.parametrize("factory", ["rf", "async_rf"])
    def test_an_async_guard_answers_its_redirect(
        self, tmp_path: Path, request: pytest.FixtureRequest, factory: str
    ) -> None:
        page_path = self._root(tmp_path, _ASYNC_REDIRECTING) / "r" / "page.py"
        live = _anonymous(request.getfixturevalue(factory).get("/r/"))
        denial = page.admission(page_path, live, {}, {})
        assert denial is not None
        assert denial["Location"] == "/elsewhere/"
        assert RAN == ["gate"]


class TestActionPost:
    """An action POST asks the origin page before its handler, never its `render()`."""

    @_CASES
    def test_a_post(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            response = NextClient().post_action(
                case.action, {}, origin=case.url, page=root / case.id
            )
        assert response.status_code == (case.refused or 200)
        assert (response.content == b"saved") is (case.refused is None)
        assert rendered == []


class TestOriginMorph:
    """A morph of an origin zone asks the origin page, never its `render()`."""

    @_CASES
    def test_a_morph(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            request = _anonymous(partial_request(origin=case.url))
            assert _morphed(Patches(request)) == case.refused
        assert rendered == []


class TestForeignMorph:
    """A morph of a zone of another page asks that page, never its `render()`."""

    @_CASES
    def test_a_morph(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            patches = Patches(_anonymous(partial_request()))
            if case.renders:
                with pytest.raises(DynamicForeignPageError):
                    patches.morph(zone=ZONE, page=case.url)
            else:
                assert _morphed(patches, page=case.url) == case.refused
        assert rendered == []


class TestWizardStep:
    """A wizard advance asks the page of the next step, never its `render()`."""

    @_CASES
    def test_a_step(self, root: Path, rendered, case: AdmissionCase) -> None:
        page_path = root / case.id / "page.py"
        with routed(root):
            request = _anonymous(partial_request(origin=case.url))
            denied = _step_denies(request, page_path, {}, case.url)
        assert denied is (case.refused is not None)
        assert rendered == []


class TestIntercept:
    """An intercept asks the page that intercepts, never its `render()`."""

    @_CASES
    def test_an_intercept(self, root: Path, rendered, rf, case: AdmissionCase) -> None:
        page_path = root / case.id / "page.py"
        request = _anonymous(rf.get(case.url))
        with routed(root):
            try:
                refuse_intercept(page_path, request, {})
            except ForeignPageNotAuthorizedError as refusal:
                status = refusal.status_code
            else:
                status = None
        assert status == case.refused
        assert rendered == []


_BROKEN_GUARD = "raise RuntimeError\n"

_SHAPE = """
from django.core.exceptions import BadRequest
from django.http import HttpRequest, HttpResponseRedirect

from next.pages import context

template = "shape"


@context("shape", guard=True)
def shape(request: HttpRequest) -> str:
    if request.method != "GET" or request.POST or request.GET.get("q") != "1":
        raise BadRequest
    return "ok"
"""


_RULED = """
from next.pages import page

page.login_required()
"""


class TestAdmission:
    """`Page.admission` answers a visit of a URL, or the request it is handed itself."""

    def test_a_broken_chain_raises_its_import_error(self, tmp_path: Path, rf) -> None:
        guard = write_page(tmp_path, "", _BROKEN_GUARD)
        page_path = write_page(tmp_path, "a")
        request = _anonymous(rf.post("/_next/form/x/"))
        with pytest.raises(PageModuleImportError) as raised:
            page.admission(page_path, request, {}, {}, visit_url="/a/")
        assert raised.value.file_path == guard

    @pytest.mark.parametrize("factory", ["rf", "async_rf"])
    def test_a_guard_step_reads_the_visit_never_the_post(
        self, tmp_path: Path, request: pytest.FixtureRequest, factory: str
    ) -> None:
        page_path = load_page(write_page(tmp_path, "shape", _SHAPE))
        built = request.getfixturevalue(factory)
        live = _anonymous(built.post("/_next/form/x/?q=0", {"note": "hi"}))
        assert page.admission(page_path, live, {}, {}, visit_url="/s/?q=1") is None
        with pytest.raises(BadRequest):
            page.admission(page_path, live, {}, {})

    def test_the_rule_alone_is_asked_without_the_guards(
        self, tmp_path: Path, rf
    ) -> None:
        page_path = load_page(write_page(tmp_path, "shape", _SHAPE))
        request = _anonymous(rf.post("/_next/form/x/"))
        assert page.admission(page_path, request, {}, {}, guards=False) is None
        assert page.guarded(page_path) is True

    def test_an_unguarded_page_answers_with_its_rule(self, tmp_path: Path, rf) -> None:
        page_path = load_page(write_page(tmp_path, "rule", _RULED))
        request = _anonymous(rf.get("/rule/"))
        assert page.guarded(page_path) is False
        assert isinstance(
            page.admission(page_path, request, {}, {}), HttpResponseRedirect
        )

    @pytest.mark.parametrize(("source", "trail"), [(_SHAPE, "shape"), (_RULED, "rule")])
    def test_an_ask_reads_the_graph_once(
        self, tmp_path: Path, rf, source: str, trail: str
    ) -> None:
        page_path = load_page(write_page(tmp_path, trail, source))
        request = _anonymous(rf.get("/s/?q=1"))
        graph = page.contexts.graph
        with mock.patch.object(page.contexts, "graph", wraps=graph) as read:
            page.admission(page_path, request, {}, {})
        assert read.call_count == 1

    @_CASES
    def test_a_visit(self, root: Path, rendered, rf, case: AdmissionCase) -> None:
        page_path = root / case.id / "page.py"
        request = _anonymous(rf.post("/_next/form/x/", {"note": "hi"}))
        with routed(root):
            if case.raises:
                with pytest.raises(PermissionDenied):
                    page.admission(page_path, request, {}, {}, visit_url=case.url)
                return
            denial = page.admission(page_path, request, {}, {}, visit_url=case.url)
        assert (None if denial is None else denial.status_code) == case.refused
        assert rendered == []
