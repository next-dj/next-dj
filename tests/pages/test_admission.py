from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
from django.contrib.auth.models import AnonymousUser, Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import BadRequest, PermissionDenied, SuspiciousOperation
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect

from next.deps.objects import SCOPE_DEPENDENCY
from next.forms import OriginMatch
from next.pages import Page, page
from next.pages.access import ADMITTED, PageRefusal
from next.pages.errors import PageModuleImportError
from next.pages.grants import granted
from next.pages.loaders import load_page_module
from next.pages.signals import page_access_denied
from next.pages.visits import Visit
from next.partial import ForeignPageNotAuthorizedError, Patches
from next.partial.errors import DynamicForeignPageError
from next.partial.shaping.outcomes import _step_denies
from next.testing import NextClient, capture_signals
from tests.support import bound_dependency, partial_request, routed, write_page
from tests.support.access import COMPONENTS, client_as
from tests.support.cases.admission import (
    ADMISSION_CASES,
    BODY,
    GIVES_HEAD,
    GIVES_MEMBER,
    GIVES_PARENT,
    INNER_GATE,
    OUTER_GATE,
    RAN,
    RENDERED,
    TAKEN_ROW_CASES,
    ZONE,
    AdmissionCase,
    TakenRowCase,
)
from tests.support.components import write_component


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


def _refusal(page_path: Path, request: HttpRequest, **options: object) -> PageRefusal:
    outcome = page.admits(page_path, request, {}, {}, **options)
    assert isinstance(outcome, PageRefusal)
    return outcome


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


@context("gate", guard=True)
def gate() -> bool:
    raise PermissionDenied
"""


class TestZoneGet:
    """A zone GET runs every guard step of the page, one the zone never reads too."""

    def test_a_guard_the_zone_never_reads_refuses(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        load_page(write_page(root, "z", _ZONED_GUARD, body=BODY))
        with routed(root):
            response = NextClient().get_zones("/z/", ZONE)
        assert response.status_code == 403


_GUARDED_RENDER = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse

from next.djx import Template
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
        ('Template("<p>{{ gate }}</p>")', b"<p>member</p>"),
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


_ROOM = """
from next.pages import context, page

page.public()


@context("other")
async def other() -> str:
    return "o"


@context("another")
async def another() -> str:
    return "a"
"""
_SHOWN = '{{ gate }}{% zone "list" %}{{ other }}{{ gate }}{% endzone %}'
_ASYNC_INNER_GATE = INNER_GATE.replace("def gate", "async def gate").replace(
    'not getattr(request, "user", None) or not request.user.is_authenticated',
    "not (await request.auser()).is_authenticated",
)


class TestGuardUnderATakenKey:
    """A guard step of an ancestor runs below it, its key taken by an outer page."""

    @pytest.fixture(params=[INNER_GATE, _ASYNC_INNER_GATE], ids=["sync", "async"])
    def vault(self, tmp_path: Path, request: pytest.FixtureRequest) -> Path:
        root = tmp_path / "pages"
        inner = request.param
        load_page(write_page(root, "vault", OUTER_GATE, body=_SHOWN))
        load_page(write_page(root, "vault/room", inner))
        load_page(write_page(root, "vault/room/box", _ROOM, body=_SHOWN))
        RAN.clear()
        return root

    @pytest.mark.parametrize("deferred", [False, True], ids=["whole", "deferred"])
    @pytest.mark.parametrize(
        "visit",
        [
            lambda client: client.get("/vault/room/box/"),
            lambda client: client.get_zones("/vault/room/box/", ZONE),
            lambda client: client.navigate("/vault/room/box/", layouts="").response,
        ],
        ids=["get", "zone", "navigation"],
    )
    def test_the_visitor_it_refuses_gets_403(
        self, vault: Path, visit, *, deferred: bool
    ) -> None:
        if deferred:
            (vault / "vault/room/box/loading.djx").write_text("wait")
        with routed(vault):
            assert visit(NextClient()).status_code == 403
        assert RAN == ["gate"]

    @pytest.mark.parametrize("deferred", [False, True], ids=["whole", "deferred"])
    def test_an_admitted_visitor_reads_the_outer_value(
        self, vault: Path, *, deferred: bool
    ) -> None:
        if deferred:
            (vault / "vault/room/box/loading.djx").write_text("wait")
        visitor = client_as("visitor")
        with routed(vault):
            full = visitor.get("/vault/room/box/")
            zone = visitor.get_zones("/vault/room/box/", ZONE)
        assert "inner" not in full.content.decode()
        assert "outer" in full.content.decode()
        assert "oouter" in zone.content.decode()
        assert RAN == ["gate", "gate"]

    def test_the_page_above_it_asks_nothing(self, vault: Path) -> None:
        with routed(vault):
            assert NextClient().get("/vault/").status_code == 200
        assert RAN == []


def _visit(client: NextClient, url: str, _leaf: Path) -> HttpResponse:
    return client.get(url)


def _zone(client: NextClient, url: str, _leaf: Path) -> HttpResponse:
    return client.get_zones(url, ZONE)


def _navigation(client: NextClient, url: str, _leaf: Path) -> HttpResponse:
    return client.navigate(url, layouts="").response


def _action(client: NextClient, url: str, leaf: Path) -> HttpResponse:
    return client.post_action("row_leaf", {}, origin=url, page=leaf)


def _partial(client: NextClient, url: str, leaf: Path) -> HttpResponse:
    return client.post_action("row_leaf", {}, origin=url, page=leaf, partial=ZONE)


def _boundary(client: NextClient, url: str, _leaf: Path) -> HttpResponse:
    return client.reload_boundary(url, client.boundary_token(url, "card"))


_ENTRIES = pytest.mark.parametrize(
    ("enter", "hidden"),
    [
        pytest.param(_visit, 404, id="visit"),
        pytest.param(_zone, 404, id="zone"),
        pytest.param(_navigation, 404, id="navigation"),
        pytest.param(_action, 400, id="action"),
        pytest.param(_partial, 400, id="partial"),
        pytest.param(_boundary, 404, id="boundary"),
    ],
)
_DEFERRED_CARD = """
from next.components import component

component.defer("load", props=())
"""


@pytest.mark.usefixtures("scoped_models", "fresh_deferred_components")
class TestRowUnderATakenKey:
    """The row of an ancestor is asked for below it, whatever holds its key."""

    @pytest.fixture(autouse=True)
    def _scope(self) -> Generator[None, None, None]:
        with bound_dependency(SCOPE_DEPENDENCY, lambda: "auth"):
            yield

    @staticmethod
    def _url(codename: str) -> str:
        group = Group.objects.create(name="auth:ada")
        permission = Permission.objects.get(codename=codename)
        return f"/rows/{group.pk}/{permission.pk}/leaf/"

    @contextmanager
    def _routed(self, root: Path, case: TakenRowCase) -> Generator[Path]:
        leaf = case.write(root)
        write_component(root, "card", module=_DEFERRED_CARD, loading="<i>wait</i>")
        RAN.clear()
        with routed(root, COMPONENT_BACKENDS=COMPONENTS):
            yield leaf

    @_ENTRIES
    @pytest.mark.parametrize("case", TAKEN_ROW_CASES, ids=lambda case: case.id)
    def test_a_hidden_row_refuses_every_entry(
        self, tmp_path: Path, case: TakenRowCase, enter, hidden: int
    ) -> None:
        client = NextClient(raise_request_exception=False)
        with self._routed(tmp_path, case) as leaf:
            response = enter(client, self._url("change_contenttype"), leaf)
        assert response.status_code == hidden
        assert RAN == []

    @_ENTRIES
    @pytest.mark.parametrize("case", TAKEN_ROW_CASES, ids=lambda case: case.id)
    def test_a_visible_row_admits_and_runs_no_body(
        self, tmp_path: Path, case: TakenRowCase, enter, hidden: int
    ) -> None:
        with self._routed(tmp_path, case) as leaf:
            response = enter(NextClient(), self._url("change_group"), leaf)
        assert response.status_code == 200
        assert "nearer" not in RAN


_PARENT = (
    GIVES_HEAD
    + """
from django.contrib.contenttypes.models import ContentType


@context("content_type", inherit_context=True)
def content_type(content_type: DObject[ContentType]) -> ContentType:
    RAN.append("parent")
    return content_type
"""
    + GIVES_MEMBER
)
_OUTER_PARENT = GIVES_HEAD + GIVES_PARENT.format(model="user")
_OUTER_MEMBER = """

@context("member", inherit_context=True)
def member() -> str:
    return "outer"
"""


@pytest.mark.usefixtures("scoped_models")
class TestParentUnderATakenKey:
    """A row is asked under the parent its own file gives, on each page alike."""

    @pytest.mark.parametrize(
        "outer",
        [
            GIVES_HEAD,
            _OUTER_PARENT,
            _OUTER_PARENT + _OUTER_MEMBER,
            _OUTER_PARENT + _OUTER_MEMBER.replace("inherit", "guard=True, inherit"),
        ],
        ids=["nothing", "the-parent", "both", "both-a-guard"],
    )
    @pytest.mark.parametrize("trail", ["", "leaf/"], ids=["own", "below"])
    @pytest.mark.parametrize(
        ("codename", "status"),
        [("change_group", 200), ("change_user", 404)],
        ids=["right", "foreign"],
    )
    def test_the_parent_of_the_url_decides(
        self, tmp_path: Path, outer: str, trail: str, codename: str, status: int
    ) -> None:
        root = tmp_path / "pages"
        near = "tree/[int:content_type]/[int:permission]"
        load_page(write_page(root, "tree", outer))
        load_page(write_page(root, near, _PARENT, body="own"))
        load_page(write_page(root, f"{near}/leaf", GIVES_HEAD, body="leaf"))
        RAN.clear()
        parent = ContentType.objects.get(app_label="auth", model="group")
        permission = Permission.objects.get(codename=codename)

        with bound_dependency(SCOPE_DEPENDENCY, lambda: "auth"), routed(root):
            url = f"/tree/{parent.pk}/{permission.pk}/{trail}"
            response = NextClient(raise_request_exception=False).get(url)

        assert response.status_code == status
        assert RAN == ["parent"]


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
        assert _refusal(page_path, request).reason == "guard"
        assert granted(request, page_path, {}) is None

    @pytest.mark.parametrize("factory", ["rf", "async_rf"])
    def test_an_async_guard_answers_its_redirect(
        self, tmp_path: Path, request: pytest.FixtureRequest, factory: str
    ) -> None:
        page_path = self._root(tmp_path, _ASYNC_REDIRECTING) / "r" / "page.py"
        live = _anonymous(request.getfixturevalue(factory).get("/r/"))
        assert _refusal(page_path, live).answer["Location"] == "/elsewhere/"
        assert RAN == ["gate"]


class TestActionPost:
    """An action POST asks the origin page before its handler, never its `render()`."""

    @_CASES
    def test_a_post(self, root: Path, rendered, case: AdmissionCase) -> None:
        with routed(root):
            response = NextClient().post_action(
                case.action, {}, origin=case.url, page=root / case.trail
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
        page_path = root / case.trail / "page.py"
        with routed(root):
            request = _anonymous(partial_request(origin=case.url))
            step = OriginMatch(page_path, {}, case.url)
            denied = _step_denies(request, page_path, step)
        assert denied is (case.refused is not None)
        assert rendered == []


@pytest.mark.parametrize(
    ("origin", "route"),
    [
        pytest.param("/d/", {}, id="origin"),
        pytest.param("/zoned/", {"page": "/d/"}, id="foreign"),
    ],
)
def test_a_morph_raises_the_404_of_a_probe_as_is(
    tmp_path: Path, origin: str, route: dict[str, object]
) -> None:
    root = tmp_path / "pages"
    load_page(write_page(root, "d", f"{_MISSING}\ntemplate = 'x'\n"))
    with routed(root), pytest.raises(Http404):
        Patches(_anonymous(partial_request(origin=origin))).morph(zone=ZONE, **route)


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
    """`Page.admits` answers a visit of a URL, or the request it is handed itself."""

    def test_a_broken_chain_raises_its_import_error(self, tmp_path: Path, rf) -> None:
        guard = write_page(tmp_path, "", _BROKEN_GUARD)
        page_path = write_page(tmp_path, "a")
        request = _anonymous(rf.post("/_next/form/x/"))
        with pytest.raises(PageModuleImportError) as raised:
            page.admits(page_path, request, {}, {}, visit=Visit("/a/"))
        assert raised.value.file_path == guard

    @pytest.mark.parametrize("factory", ["rf", "async_rf"])
    def test_a_guard_step_reads_the_visit_never_the_post(
        self, tmp_path: Path, request: pytest.FixtureRequest, factory: str
    ) -> None:
        page_path = load_page(write_page(tmp_path, "shape", _SHAPE))
        built = request.getfixturevalue(factory)
        live = _anonymous(built.post("/_next/form/x/?q=0", {"note": "hi"}))
        assert page.admits(page_path, live, {}, {}, visit=Visit("/s/?q=1")) is ADMITTED
        assert isinstance(_refusal(page_path, live).error, BadRequest)

    def test_the_rule_alone_is_asked_without_the_guards(
        self, tmp_path: Path, rf
    ) -> None:
        page_path = load_page(write_page(tmp_path, "shape", _SHAPE))
        request = _anonymous(rf.post("/_next/form/x/"))
        assert page.admits(page_path, request, {}, {}, guards=False) is ADMITTED
        assert page.guarded(page_path) is True

    def test_a_lifted_undeclared_page_keeps_no_grant(self, tmp_path: Path, rf) -> None:
        page_path = load_page(write_page(tmp_path, "shape", _SHAPE))
        request = _anonymous(rf.get("/s/?q=1"))
        assert page.admits(page_path, request, {}, {}, lifted=True) is ADMITTED
        assert granted(request, page_path, {}) is None

    def test_an_unguarded_page_answers_with_its_rule(self, tmp_path: Path, rf) -> None:
        page_path = load_page(write_page(tmp_path, "rule", _RULED))
        request = _anonymous(rf.get("/rule/"))
        assert page.guarded(page_path) is False
        assert isinstance(_refusal(page_path, request).answer, HttpResponseRedirect)

    @pytest.mark.parametrize(("source", "trail"), [(_SHAPE, "shape"), (_RULED, "rule")])
    def test_an_ask_reads_the_graph_once(
        self, tmp_path: Path, rf, source: str, trail: str
    ) -> None:
        page_path = load_page(write_page(tmp_path, trail, source))
        request = _anonymous(rf.get("/s/?q=1"))
        graph = page.contexts.graph
        with mock.patch.object(page.contexts, "graph", wraps=graph) as read:
            page.admits(page_path, request, {}, {})
        assert read.call_count == 1

    @_CASES
    def test_a_visit(self, root: Path, rendered, rf, case: AdmissionCase) -> None:
        page_path = root / case.trail / "page.py"
        request = _anonymous(rf.post("/_next/form/x/", {"note": "hi"}))
        with routed(root):
            visit = Visit(case.url)
            outcome = page.admits(page_path, request, {}, {}, visit=visit)
        refusal = outcome if isinstance(outcome, PageRefusal) else None
        assert (None if refusal is None else refusal.status) == case.refused
        raised = refusal is not None and isinstance(refusal.error, PermissionDenied)
        assert raised is case.raises
        assert rendered == []


_PERMITTED = """
from next.pages import page

template = "x"

page.permission_required("auth.view_user")
"""

_MISSING = """
from django.http import Http404

from next.pages import context, page

page.public()


@context("gate", guard=True)
def gate() -> bool:
    raise Http404
"""

_MALFORMED = """
from django.core.exceptions import SuspiciousOperation

from next.pages import context, page

page.public()


@context("gate", guard=True)
def gate() -> bool:
    raise SuspiciousOperation
"""


class TestDeniedSignal:
    """`page_access_denied` announces each refused admission once, with its outcome."""

    def _page(self, tmp_path: Path, source: str, trail: str = "d") -> Path:
        page_path = load_page(write_page(tmp_path / "pages", trail, source))
        RAN.clear()
        return page_path

    def test_a_login_redirect_is_announced(self, tmp_path: Path, rf) -> None:
        page_path = self._page(tmp_path, _RULED)
        request = _anonymous(rf.get("/d/"))
        with capture_signals(page_access_denied) as recorder:
            denial = page.refusal_response(request, _refusal(page_path, request))
        [event] = recorder.events
        assert event.sender is Page
        assert event.kwargs == {
            "file_path": page_path,
            "request": request,
            "status": denial.status_code,
            "reason": "login",
        }
        assert denial.status_code == 302

    def test_a_guard_response_is_announced(self, tmp_path: Path, rf) -> None:
        page_path = self._page(tmp_path, _REDIRECTING)
        request = _anonymous(rf.get("/d/?go=1"))
        with capture_signals(page_access_denied) as recorder:
            page.refusal_response(request, _refusal(page_path, request))
        [event] = recorder.events
        assert (event.kwargs["status"], event.kwargs["reason"]) == (301, "guard")

    @pytest.mark.parametrize(
        ("source", "raised", "status", "reason"),
        [
            (_GUARDED_RENDER.format(answer='""'), PermissionDenied, 403, "permission"),
            (_MISSING, Http404, 404, "not_found"),
            (_MALFORMED, SuspiciousOperation, 400, "bad_request"),
        ],
        ids=["permission", "not_found", "bad_request"],
    )
    def test_a_raised_refusal_is_announced_once_the_visit_is_back(
        self,
        tmp_path: Path,
        rf,
        source: str,
        raised: type[Exception],
        status: int,
        reason: str,
    ) -> None:
        page_path = self._page(tmp_path, source)
        request = _anonymous(rf.post("/_next/form/x/"))
        with capture_signals(page_access_denied) as recorder:
            refusal = _refusal(page_path, request, visit=Visit("/d/"))
            page.announce(request, refusal)
        [event] = recorder.events
        assert isinstance(refusal.error, raised)
        assert event.kwargs["request"] is request
        assert (event.kwargs["status"], event.kwargs["reason"]) == (status, reason)

    def test_a_page_view_announces_its_refusal_once(self, tmp_path: Path) -> None:
        page_path = self._page(tmp_path, _PERMITTED)
        with (
            routed(page_path.parent.parent),
            capture_signals(page_access_denied) as recorder,
        ):
            response = client_as("visitor").get("/d/")
        assert response.status_code == 403
        [event] = recorder.events
        assert (event.kwargs["status"], event.kwargs["reason"]) == (403, "permission")

    def test_a_request_announces_its_first_refusal_alone(
        self, tmp_path: Path, rf
    ) -> None:
        page_path = self._page(tmp_path, _RULED)
        request = _anonymous(rf.get("/d/"))
        with capture_signals(page_access_denied) as recorder:
            for _ in range(2):
                page.refusal_response(request, _refusal(page_path, request))
        assert len(recorder) == 1

    def test_a_query_announces_nothing(self, tmp_path: Path, rf) -> None:
        page_path = self._page(tmp_path, _RULED)
        request = _anonymous(rf.get("/d/"))
        with capture_signals(page_access_denied) as recorder:
            outcome = page.admits(page_path, request, {}, {})
        assert isinstance(outcome, PageRefusal)
        assert (outcome.status, outcome.reason) == (302, "login")
        assert len(recorder) == 0

    def test_an_admitted_query_is_the_one_admitted_outcome(
        self, tmp_path: Path, rf
    ) -> None:
        page_path = self._page(tmp_path, _PERMITTED)
        request = rf.get("/d/")
        request.user = mock.Mock(is_authenticated=True, has_perms=lambda _perms: True)
        assert page.admits(page_path, request, {}, {}) is ADMITTED

    def test_a_raised_refusal_answers_as_django_would(self, tmp_path: Path, rf) -> None:
        page_path = self._page(tmp_path, _MALFORMED)
        request = _anonymous(rf.get("/d/"))
        outcome = page.admits(page_path, request, {}, {})
        assert isinstance(outcome, PageRefusal)
        with capture_signals(page_access_denied) as recorder:
            response = page.refusal_response(request, outcome)
        assert response.status_code == 400
        assert len(recorder) == 1

    def test_a_failing_receiver_is_logged_not_raised(
        self, tmp_path: Path, rf, caplog: pytest.LogCaptureFixture
    ) -> None:
        page_path = self._page(tmp_path, _RULED)
        request = _anonymous(rf.get("/d/"))

        def failing(**kwargs: object) -> None:
            raise RuntimeError

        page_access_denied.connect(failing, sender=Page, weak=False)
        try:
            denial = page.refusal_response(request, _refusal(page_path, request))
        finally:
            page_access_denied.disconnect(failing, sender=Page)
        assert denial.status_code == 302
        assert "page_access_denied receiver" in caplog.text

    def test_a_granted_ask_and_its_reask_announce_nothing(
        self, tmp_path: Path, rf
    ) -> None:
        page_path = self._page(tmp_path, _REDIRECTING)
        request = _anonymous(rf.get("/d/"))
        with capture_signals(page_access_denied) as recorder:
            assert page.admits(page_path, request, {}, {}) is ADMITTED
            assert page.admits(page_path, request, {}, {}) is ADMITTED
        assert len(recorder) == 0
        assert RAN == ["first", "second"]

    def test_a_broken_chain_raises_unannounced(self, tmp_path: Path, rf) -> None:
        write_page(tmp_path, "", _BROKEN_GUARD)
        page_path = write_page(tmp_path, "a")
        request = _anonymous(rf.get("/a/"))
        with (
            capture_signals(page_access_denied) as recorder,
            pytest.raises(PageModuleImportError),
        ):
            page.admits(page_path, request, {}, {})
        assert len(recorder) == 0
