import re
from collections.abc import Generator
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.contrib.messages.storage.session import SessionStorage
from django.contrib.sessions.backends.db import SessionStore
from django.core.handlers.wsgi import WSGIRequest
from django.middleware.csrf import _does_token_match
from django.test import RequestFactory, override_settings
from django.urls import ResolverMatch

from next.forms import origin as origin_module
from next.forms.manager import form_action_manager
from next.forms.transport import TRANSPORT_HEADER, TRANSPORT_SCOPE_KEY
from next.forms.uid import ORIGIN_FIELD_NAME
from next.pages import PageContextCycleError
from next.partial import Patches
from next.partial.headers import VALIDATE
from next.testing import AsyncNextClient, NextClient, envelope_of
from tests.support import bound_dependency, routed, write_page
from tests.support.access import COMPONENTS
from tests.support.cases.origins import ASKED, origin_site, shown


pytestmark = pytest.mark.django_db

_SEEN = "[GET / q=gro post=0] [gro]"
_TOKEN = re.compile(r'data-next-token="([^"]+)"')
_ASKS = re.compile(r'data-next-asks="([^"]+)"')
_CSRF = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')
_GATE = "GET /gated/ q=gro post=0"


@pytest.fixture(autouse=True)
def _site(root: Path) -> Generator[None, None, None]:
    def names() -> list[str]:
        return list(Group.objects.order_by("name").values_list("name", flat=True))

    with bound_dependency("origin_names", names), origin_site(root):
        yield


def _jot(text: str, *, origin: str = "/?q=gro", partial=False, **headers: str):
    return NextClient().post_action(
        "jot", {"text": text}, origin=origin, partial=partial, headers=headers
    )


class TestTheOriginRendersOnItsOwnVisit:
    """Whatever an action renders of its origin reads a GET of the posted address."""

    @pytest.mark.parametrize(
        ("text", "partial", "headers"),
        [
            pytest.param("", False, {}, id="invalid-document"),
            pytest.param("", True, {}, id="invalid-form"),
            pytest.param("", "list", {}, id="invalid-zone"),
            pytest.param("", True, {VALIDATE: "text"}, id="validated-form"),
            pytest.param("", "list", {VALIDATE: "text"}, id="validated-zone"),
            pytest.param("none", False, {}, id="answered-document"),
            pytest.param("none", True, {}, id="answered-form"),
            pytest.param("none", "list", {}, id="answered-zone"),
            pytest.param("zone", True, {}, id="morphed-zone"),
        ],
    )
    def test_the_context_and_the_tags_read_the_posted_query(
        self, text: str, partial, headers: dict[str, str]
    ) -> None:
        html = shown(_jot(text, partial=partial, **headers))
        assert _SEEN in html
        assert 'href="?q=gro&page=2"' in html

    @pytest.mark.parametrize(
        ("origin", "stamped"),
        [
            pytest.param("/?q=gro", "/?q=gro", id="query"),
            pytest.param("/?q=я", "/?q=%D1%8F", id="unescaped"),
            pytest.param("/", "/", id="path"),
        ],
    )
    def test_the_form_goes_back_to_the_address_it_was_posted_from(
        self, origin: str, stamped: str
    ) -> None:
        html = shown(_jot("", origin=origin))
        assert f'name="{ORIGIN_FIELD_NAME}" value="{stamped}"' in html

    def test_a_relative_layer_link_resolves_from_the_page(self) -> None:
        html = shown(_jot(""))
        assert '<template data-next-layer="shelf"><p class="bone">/</p>' in html

    @pytest.mark.parametrize("partial", [False, "room"], ids=["document", "zone"])
    def test_an_async_context_reads_the_visit(self, partial) -> None:
        response = NextClient().post_action(
            "ping", {"text": ""}, origin="/waited/?q=gro", partial=partial
        )
        assert "[GET /waited/ q=gro post=0]" in shown(response)

    @pytest.mark.parametrize("text", ["", "none"], ids=["invalid", "answered"])
    def test_an_intercept_picked_by_the_post_renders_on_the_visit(
        self, text: str
    ) -> None:
        response = NextClient().post_action(
            "mark", {"text": text}, origin="/shelf/7/?q=gro", partial="peek"
        )
        assert "[peek GET /shelf/7/ q=gro post=0 pk=7]" in shown(response)

    @pytest.mark.parametrize("text", ["", "none", "zone"])
    async def test_an_asgi_post_renders_its_origin_the_same(self, text: str) -> None:
        response = await AsyncNextClient().post_action(
            "jot", {"text": text}, origin="/?q=gro", partial="list"
        )
        assert _SEEN in shown(response)


class TestTheHeadAndTheClientContext:
    """`meta()` and `context()` read the origin context of its own visit."""

    def test_an_inherited_title_reads_the_query_of_the_origin(self) -> None:
        response = NextClient().post_action(
            "retitle", {}, origin="/titled/leaf/?q=gro", partial=True
        )
        (op,) = envelope_of(response).ops
        assert op["title"] == "Leaf | GET /titled/leaf/ q=gro post=0"

    def test_a_name_spread_by_the_origin_query_is_published(self) -> None:
        response = NextClient().post_action(
            "publish", {}, origin="/titled/leaf/?q=gro", partial=True
        )
        assert envelope_of(response).ops == [{"op": "context", "data": {"term_gro": 2}}]


_HERE = """
from django.http import HttpRequest

from next import context, page

page.public()


@context("here")
def here(request: HttpRequest) -> str:
    match = request.resolver_match
    return f"{request.method} {request.get_full_path()} {match.url_name}"
"""
_HERE_BODY = '{% zone "here" %}[{{ here }}]{% endzone %}'


class TestAZoneOfAnotherPage:
    """`morph(zone=, page=)` renders on a visit of the URL that names the page."""

    @pytest.mark.parametrize(
        ("text", "seen"),
        [
            pytest.param("address", "GET /shelf/7/ q=far post=0 pk=7 plain", id="url"),
            pytest.param(
                "narrowed", "GET /shelf/7/ q=far post=0 pk=7 more", id="url-and-kwargs"
            ),
        ],
    )
    def test_the_url_gives_its_query_and_its_kwargs(self, text: str, seen: str) -> None:
        html = shown(_jot(text, partial=True))
        assert f"[{seen}]" in html
        assert 'value="shelf-7"' in html

    def test_a_file_has_no_address_so_the_posted_origin_stands_in(self) -> None:
        html = shown(_jot("file", partial=True))
        assert "[GET / q=gro post=0]" in html
        assert 'name="_next_form_origin" value="/?q=gro"' in html

    @pytest.mark.parametrize(
        ("method", "seen"),
        [
            pytest.param("GET", "GET /any/?q=live any", id="get"),
            pytest.param("POST", "GET /any/ any", id="post"),
        ],
    )
    def test_a_view_of_the_project_stands_in_for_a_file_without_an_origin(
        self, tmp_path: Path, rf: RequestFactory, method: str, seen: str
    ) -> None:
        zone = write_page(tmp_path / "apart", "", _HERE, body=_HERE_BODY)
        request = rf.generic(method, "/any/?q=live", headers={"X-Next-Request": "1"})
        request.resolver_match = ResolverMatch(shown, (), {}, "any")
        patches = Patches(request).morph(zone="here", page=zone)
        assert f"[{seen}]" in shown(patches.response())

    def test_kwargs_the_url_contradicts_are_refused(self, rf: RequestFactory) -> None:
        patches = Patches(rf.get("/any/", headers={"X-Next-Request": "1"}))
        with pytest.raises(ValueError, match=r"contradicts the URL in page= on \['pk'"):
            patches.morph(zone="shelf", page="/shelf/7/", url_kwargs={"pk": 9})

    def test_a_fragment_never_reaches_the_query(self, rf: RequestFactory) -> None:
        patches = Patches(rf.get("/any/", headers={"X-Next-Request": "1"}))
        patches.morph(zone="shelf", page="/shelf/7/?q=far#top")
        assert "[GET /shelf/7/ q=far post=0 pk=7 plain]" in shown(patches.response())


_MATCHED = """
from django.http import Http404, HttpRequest

from next import action, context, page
from next.partial import Patches

page.public()
template = '{% zone "row" %}row {{ gate }}{% endzone %}'


@context("gate", guard=True)
def gate(request: HttpRequest) -> int:
    pk = request.resolver_match.kwargs["pk"]
    if pk != 7:
        raise Http404
    return pk


@action("touch")
def touch(request: HttpRequest):
    return Patches(request).morph(zone="row").response()


@action("reach", public=True)
def reach(request: HttpRequest):
    return Patches(request).morph(zone="row", page="/kept/7/").response()
"""


@pytest.mark.parametrize(
    ("name", "pk", "status"),
    [
        pytest.param("touch", 7, 200, id="origin"),
        pytest.param("touch", 8, 400, id="hidden-origin"),
        pytest.param("reach", 7, 200, id="named-page"),
    ],
)
def test_a_guard_reads_the_match_of_the_page_before_and_after_the_handler(
    tmp_path: Path, name: str, pk: int, status: int
) -> None:
    pages = tmp_path / "matched"
    write_page(pages, "kept/[int:pk]", _MATCHED)
    with routed(pages):
        assert NextClient().get("/kept/7/").status_code == 200
        response = NextClient().post_action(
            name, {}, origin=f"/kept/{pk}/", partial=True
        )
    assert response.status_code == status


_KEPT = """
from django.http import HttpRequest

from next import action, context, page
from next.partial import Patches

page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> int:
    return request.resolver_match.kwargs["pk"]


@action("rehead")
def rehead(request: HttpRequest):
    patches = Patches(request)
    if "to" in request.POST:
        patches.push_url(request.POST["to"])
    return patches.meta("Leaf").response()
"""
_KEPT_HEAD = """
from django.http import HttpRequest

from next import page


@page.metadata(inherit=True)
def head(request: HttpRequest) -> dict[str, object]:
    match = request.resolver_match
    named = "none" if match is None else match.kwargs["pk"]
    return {"title": {"template": "{title} | " + str(named)}}
"""


@pytest.fixture()
def kept(tmp_path: Path) -> Generator[None, None, None]:
    """Route a page whose guard, metadata and boundary each read the match."""
    pages = tmp_path / "kept"
    component = pages / "_components" / "late"
    component.mkdir(parents=True)
    (component / "component.djx").write_text(
        "<i>late {{ request.resolver_match.kwargs.pk }}</i>"
    )
    write_page(pages, "", _KEPT_HEAD)
    body = '{% component "late" defer="load" %}'
    write_page(pages, "[int:pk]", _KEPT, body=body)
    with routed(pages, COMPONENT_BACKENDS=COMPONENTS):
        yield


@pytest.mark.usefixtures("kept")
class TestTheMatchOfAVisit:
    """A visit without a render of its own page carries the match of its address too."""

    def test_a_reloaded_boundary_and_its_guard_read_it(self) -> None:
        client = NextClient()
        (token,) = _TOKEN.findall(client.get("/7/").content.decode())
        response = client.reload_boundary("/7/", token)
        assert response.status_code == 200
        assert b"late 7" in response.content

    @pytest.mark.parametrize(
        ("data", "title"),
        [
            pytest.param({}, "Leaf | 7", id="origin"),
            pytest.param({"to": "/7/?q=a"}, "Leaf | 7", id="same-page"),
            pytest.param({"to": "/elsewhere/"}, "Leaf | none", id="another-address"),
        ],
    )
    def test_the_metadata_reads_that_of_the_address_it_describes(
        self, data: dict[str, str], title: str
    ) -> None:
        response = NextClient().post_action("rehead", data, origin="/7/", partial=True)
        assert envelope_of(response).ops[-1]["title"] == title


_GROW = """
from pathlib import Path

from django.contrib.auth.models import Group
from django.http import HttpRequest

from next import action, page
from next.deps import Depends
from next.partial import Patches

page.public()


@action("grow")
def grow(request: HttpRequest, held: list = Depends("origin_names")):
    Group.objects.create(name="written")
    file = Path(__file__).parent / "listed" / "page.py"
    target = file if request.POST["page"] == "file" else "/listed/"
    return Patches(request).morph(zone="names", page=target).response()
"""
_LISTED = """
from typing import ClassVar

from django import forms
from django.contrib.auth.models import Group

from next import context, page
from next.deps import Depends
from next.forms import Form, FormWizard

page.public()


@context("names", guard=True)
def names(held: list = Depends("origin_names")) -> str:
    return ",".join(held)
"""
_NAMES_BODY = '{% zone "names" %}[{{ names }}]{% endzone %}'
_GROWING_STEPS = """

class NameStep(Form):
    name = forms.CharField()

    class Meta:
        abstract = True

    def clean(self) -> None:
        Group.objects.create(name="written")


class SizeStep(Form):
    size = forms.CharField()

    class Meta:
        abstract = True


class GrowWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("name", NameStep), ("size", SizeStep)]

    @classmethod
    def check_permissions(cls, held: list = Depends("origin_names")) -> bool:
        return held == ["stored"]
"""


class TestAGuardAfterTheHandler:
    """An admission past the handler reads no value the POST worked out before it."""

    @pytest.fixture(autouse=True)
    def _stored(self) -> None:
        Group.objects.create(name="stored")

    @pytest.mark.parametrize("named", ["url", "file"])
    def test_a_zone_of_another_page_shows_what_the_handler_wrote(
        self, tmp_path: Path, named: str
    ) -> None:
        pages = tmp_path / "grown"
        write_page(pages, "", _GROW, body="<p>x</p>")
        write_page(pages, "listed", _LISTED, body=_NAMES_BODY)
        with routed(pages):
            response = NextClient().post_action(
                "grow", {"page": named}, origin="/", partial=True
            )
        assert "[stored,written]" in shown(response)

    def test_the_next_step_shows_what_the_step_before_it_wrote(
        self, tmp_path: Path
    ) -> None:
        pages = tmp_path / "steps"
        write_page(pages, "[step]", _LISTED + _GROWING_STEPS, body=_NAMES_BODY)
        with routed(pages), override_settings(BASE_DIR=pages):
            response = NextClient().post_action(
                "grow_wizard", {"name": "Ada"}, origin="/name/", partial="names"
            )
        assert "[stored,written]" in shown(response)


_CIRCULAR = """
from django.contrib.auth.models import Group
from django.http import HttpResponse

from next import action, context, page

page.public()


@context("rows")
def rows(total: int = 0) -> list[int]:
    return [total]


@context("total")
def total(rows: list = ()) -> int:
    return len(rows)


@action("fill")
def fill() -> HttpResponse:
    Group.objects.create(name="written")
    return HttpResponse("filled")
"""


def test_a_page_whose_context_reads_in_a_circle_takes_no_action(tmp_path: Path) -> None:
    pages = tmp_path / "circular"
    write_page(pages, "", _CIRCULAR, body="<p>{{ total }}</p>")
    with routed(pages), pytest.raises(PageContextCycleError, match="rows -> total"):
        NextClient().post_action("fill", {}, origin="/")
    assert not Group.objects.exists()


class TestUrlKwargsOfARenderedPage:
    """An unbound form and a boundary token read the URL kwargs of the visited page."""

    @pytest.mark.parametrize(
        ("name", "text", "origin", "partial"),
        [
            pytest.param("mark", "", "/shelf/7/?q=a", False, id="invalid-document"),
            pytest.param("mark", "", "/shelf/7/?q=a", "shelf", id="invalid-zone"),
            pytest.param("mark", "none", "/shelf/7/", "shelf", id="answered-zone"),
            pytest.param("jot", "address", "/", True, id="another-page"),
            pytest.param("jot", "jump", "/", True, id="morph-url"),
        ],
    )
    def test_the_boundary_reloads_at_the_address_of_the_page(
        self, name: str, text: str, origin: str, partial
    ) -> None:
        client = NextClient()
        html = shown(
            client.post_action(name, {"text": text}, origin=origin, partial=partial)
        )
        (token,) = _TOKEN.findall(html)
        response = client.reload_boundary("/shelf/7/", token)
        assert response.status_code == 200
        assert b"late" in response.content
        assert 'value="shelf-7"' in html

    def test_the_boundary_asks_the_same_after_a_get_a_poll_and_an_action(self) -> None:
        client = NextClient()
        origin = "/shelf/7/?q=a"
        answers = (
            client.get(origin),
            client.get_zones(origin, "shelf"),
            client.post_action("mark", {"text": ""}, origin=origin, partial="shelf"),
            client.get_zones("/shelf/7/?q=b", "shelf"),
        )
        asked = [_ASKS.findall(shown(answer)) for answer in answers]
        assert len(asked[0]) == 1
        assert asked[:3] == [asked[0]] * 3
        assert asked[3] != asked[0]


class TestAWizardStep:
    """A step advance renders on a visit of the address of the next step."""

    @pytest.mark.parametrize("partial", [True, "step"], ids=["whole-page", "zone"])
    def test_the_next_step_reads_its_own_address(self, partial) -> None:
        response = NextClient().post_action(
            "order_wizard",
            {"name": "Ada"},
            origin="/order/name/?q=gro",
            partial=partial,
        )
        html = shown(response)
        assert "[GET /order/size/ q=none post=0]" in html
        assert f'name="{ORIGIN_FIELD_NAME}" value="/order/size/"' in html
        assert 'name="size"' in html

    @pytest.mark.parametrize("partial", [False, True, "step"])
    def test_an_invalid_step_stays_on_the_posted_address(self, partial) -> None:
        response = NextClient().post_action(
            "order_wizard", {"name": ""}, origin="/order/name/?q=gro", partial=partial
        )
        html = shown(response)
        assert "[GET /order/name/ q=gro post=0]" in html
        assert f'name="{ORIGIN_FIELD_NAME}" value="/order/name/?q=gro"' in html
        assert re.search(r"/order/name/\s*</form>", html)


class TestGuardCalls:
    """A guard step answers once before the handler and once a render after it."""

    @pytest.mark.parametrize(
        ("text", "partial", "headers", "ran"),
        [
            pytest.param("", False, {}, [_GATE], id="invalid-document"),
            pytest.param("", True, {}, [_GATE], id="invalid-form"),
            pytest.param("", "room", {}, [_GATE], id="invalid-zone"),
            pytest.param("", "room", {VALIDATE: "text"}, [_GATE], id="validated-zone"),
            pytest.param("", True, {VALIDATE: "text"}, [_GATE], id="validated-form"),
            pytest.param(
                "none", False, {}, [_GATE, "handler", _GATE], id="answered-document"
            ),
            pytest.param(
                "none", "room", {}, [_GATE, "handler", _GATE], id="answered-zone"
            ),
            pytest.param("1", True, {}, [_GATE, "handler", _GATE], id="morph"),
            pytest.param(
                "2", True, {}, [_GATE, "handler", _GATE, _GATE], id="two-morphs"
            ),
        ],
    )
    def test_the_calls_of_one_action(
        self, text: str, partial, headers: dict[str, str], ran: list[str]
    ) -> None:
        response = NextClient().post_action(
            "note",
            {"text": text},
            origin="/gated/?q=gro",
            partial=partial,
            headers=headers,
        )
        assert ran == ASKED
        assert f"[{_GATE}]" in shown(response)


class TestTwoRendersOfOneHandler:
    """Each morph of a handler reads what the handler did before it."""

    def test_the_second_reads_the_row_written_between_them(self) -> None:
        Group.objects.create(name="stored")
        response = NextClient().post_action("rename", {}, origin="/", partial=True)
        htmls = [op["html"] for op in envelope_of(response).ops if op["op"] == "morph"]
        assert [re.findall("<b>(.*?)</b>", html) for html in htmls] == [
            ["stored"],
            ["stored,written"],
        ]

    def test_the_second_knows_the_user_and_the_token_of_a_login_between_them(
        self,
    ) -> None:
        User.objects.create_user("ada")
        response = NextClient().post_action("enter", {}, origin="/", partial=True)
        before, after = (
            op["html"] for op in envelope_of(response).ops if op["op"] == "morph"
        )
        assert "<b>nobody</b>" in before
        assert "<u>nobody  /</u>" in before
        assert "<b>ada</b>" in after
        assert "<u>ada ada /</u>" in after
        secret = response.cookies[settings.CSRF_COOKIE_NAME].value
        (stale,), (fresh,) = _CSRF.findall(before), _CSRF.findall(after)
        assert _does_token_match(fresh, secret)
        assert not _does_token_match(stale, secret)


class TestWhatTheVisitHandsBack:
    """The response of the action carries what the render of the visit marked."""

    @pytest.mark.parametrize("partial", [False, "box"], ids=["document", "zone"])
    def test_a_token_in_the_render_sets_the_cookie(self, partial) -> None:
        response = _jot("", partial=partial)
        (token, *_rest) = _CSRF.findall(shown(response))
        secret = response.cookies[settings.CSRF_COOKIE_NAME].value
        assert _does_token_match(token, secret)
        assert "Cookie" in response["Vary"]

    def test_a_flash_shows_in_the_render_and_never_again(self) -> None:
        client = NextClient()
        response = client.post_action("jot", {"text": "none"}, origin="/")
        assert "<li>Saved</li>" in shown(response)
        assert b"Saved" not in client.get("/").content

    @pytest.mark.parametrize("text", ["", "none", "zone"])
    def test_a_tunneled_action_keeps_its_session_and_its_answer(
        self, text: str
    ) -> None:
        meta = form_action_manager.require_action_meta("jot")
        request = RequestFactory().post(
            "/_next/form/x/", {ORIGIN_FIELD_NAME: "/?q=gro", "text": text}
        )
        request.scope = {TRANSPORT_SCOPE_KEY: "ws"}
        request.session = SessionStore()
        request.session.save()
        key = request.session.session_key
        request.user = User.objects.create_user("ada")
        request._messages = SessionStorage(request)
        response = form_action_manager.default_backend.dispatch(request, meta.uid)
        assert response[TRANSPORT_HEADER] == "any"
        assert request.session.session_key == key


class TestTheCostOfARender:
    """An origin render builds one request and resolves its address once."""

    @pytest.mark.parametrize(
        ("text", "partial"),
        [
            pytest.param("", False, id="invalid-document"),
            pytest.param("", "list", id="invalid-zone"),
            pytest.param("none", False, id="answered-document"),
            pytest.param("zone", True, id="morphed-zone"),
        ],
    )
    def test_one_request_and_one_resolve(
        self, monkeypatch: pytest.MonkeyPatch, text: str, partial
    ) -> None:
        built: list[str] = []
        resolved: list[str] = []
        original, resolve = WSGIRequest.__init__, origin_module.resolve

        def build(self, environ) -> None:
            built.append(environ["REQUEST_METHOD"])
            original(self, environ)

        def find(path: str, urlconf: object = None) -> object:
            resolved.append(path)
            return resolve(path, urlconf=urlconf)

        monkeypatch.setattr(WSGIRequest, "__init__", build)
        monkeypatch.setattr(origin_module, "resolve", find)
        response = _jot(text, partial=partial)
        assert response.status_code == 200
        assert built == ["POST", "GET"]
        assert resolved.count("/") == 1
