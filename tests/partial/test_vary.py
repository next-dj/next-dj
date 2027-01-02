from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from django import forms as django_forms
from django.conf import settings
from django.http import HttpRequest, HttpResponseBase, HttpResponseRedirect
from django.test import override_settings

from next.forms import Form
from next.partial.headers import BOUNDARY, ORIGIN, REQUEST_FLAG, VARY_HEADERS, ZONE
from next.testing import AsyncNextClient, NextClient
from tests.support import routed, write_page
from tests.support.access import COMPONENTS
from tests.support.streams import streaming


pytestmark = pytest.mark.django_db

_LAYOUT = (
    "<!doctype html><html><head>{% collect_styles %}</head><body>"
    '{% zone "main" %}{% template %}{% endzone %}{% collect_scripts %}</body></html>'
)
_CARD = 'from next.components import component\n\ncomponent.defer("load")\n'
_LATE = (
    "from next.components import component\n\n\n"
    '@component.context("word")\ndef word() -> str:\n    return "late"\n'
)
_PUBLIC = "from next import page\n\npage.public()\n"
_EVENTS = {"Accept": "text/event-stream"}
_WIRE_ID = "b-00000000-0"

_PARTIAL = frozenset(VARY_HEADERS)
_STREAM = frozenset({"Accept-Encoding", "Accept"})
_READ = frozenset({"Accept"})
_ORIGIN = frozenset({ORIGIN})
_ROUTER = {"ENABLED": True}
_NO_LINKS = {"ENABLED": True, "ACTIVE_LINKS": False}


class VaryProbeForm(Form):
    """A form whose result the Vary table reads."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField()

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        return HttpResponseRedirect("/b/")


def _reload(client: NextClient) -> HttpResponseBase:
    token = client.boundary_token("/shop/", "card")
    sent = {REQUEST_FLAG: "1", ZONE: _WIRE_ID, BOUNDARY: token}
    return client.get("/shop/", headers=sent)


def _streamed_zone(client: NextClient) -> HttpResponseBase:
    with streaming():
        return client.get_zones("/late/", "main", headers=_EVENTS)


def _streamed_navigation(client: NextClient) -> HttpResponseBase:
    with streaming():
        return client.navigate("/late/", origin="/a/", headers=_EVENTS).response


def _prefetch(client: NextClient) -> HttpResponseBase:
    return client.navigate("/b/", origin="/a/", prefetch=True).response


def _form_result(client: NextClient) -> HttpResponseBase:
    return client.post_action("vary_probe_form", {}, origin="/a/", partial=True)


def _plain_form_result(client: NextClient) -> HttpResponseBase:
    return client.post_action("vary_probe_form", {"name": "x"}, origin="/a/")


@dataclass(frozen=True, slots=True)
class _Kind:
    """One response kind, the request that asks for it, and the headers it varies on."""

    id: str
    send: Callable[[NextClient], HttpResponseBase]
    vary: frozenset[str]
    router: dict[str, object] = field(default_factory=lambda: _ROUTER)
    content_type: str | None = None


_KINDS = (
    _Kind("document", lambda client: client.get("/a/"), _PARTIAL),
    _Kind(
        "streamed document",
        lambda client: client.get_stream("/late/").response,
        _PARTIAL | _STREAM,
    ),
    _Kind(
        "zone",
        lambda client: client.get_zones("/a/", "main"),
        _PARTIAL | _READ | _ORIGIN,
    ),
    _Kind(
        "zone without active links",
        lambda client: client.get_zones("/a/", "main"),
        _PARTIAL | _READ,
        router=_NO_LINKS,
    ),
    _Kind(
        "streamed zone",
        _streamed_zone,
        _PARTIAL | _STREAM | _ORIGIN,
        content_type="text/event-stream",
    ),
    _Kind(
        "navigation envelope",
        lambda client: client.navigate("/b/", origin="/a/").response,
        _PARTIAL,
    ),
    _Kind(
        "streamed navigation",
        _streamed_navigation,
        _PARTIAL | _STREAM,
        content_type="text/event-stream",
    ),
    _Kind("prefetch", _prefetch, _PARTIAL),
    _Kind("form result", _form_result, _PARTIAL),
    _Kind("plain form result", _plain_form_result, frozenset()),
    _Kind("boundary reload", _reload, _PARTIAL | _READ),
)


def _tree(root: Path) -> None:
    for name, module, loading in (("late", _LATE, True), ("card", _CARD, False)):
        folder = root / "_components" / name
        folder.mkdir(parents=True)
        (folder / "component.py").write_text(module)
        (folder / "component.djx").write_text("<p>{{ word }}</p>")
        if loading:
            (folder / "loading.djx").write_text("<p>loading</p>")
    (root / "layout.djx").write_text(_LAYOUT)
    write_page(root, "a", _PUBLIC, body="<h1>A</h1>")
    write_page(root, "b", _PUBLIC, body="<h1>B</h1>")
    write_page(root, "shop", _PUBLIC, body='{% component "card" %}')
    write_page(root, "late", _PUBLIC, body='{% component "late" %}')


def _varied(response: HttpResponseBase) -> frozenset[str]:
    """Return the request headers `Vary` names, the session `Cookie` aside."""
    names = {name.strip() for name in response.get("Vary", "").split(",")}
    return frozenset(names - {"", "Cookie"})


@pytest.mark.usefixtures("fresh_deferred_components")
@pytest.mark.parametrize("kind", _KINDS, ids=[kind.id for kind in _KINDS])
def test_each_response_kind_varies_on_its_request_headers(
    tmp_path: Path, kind: _Kind
) -> None:
    root = tmp_path / "pages"
    _tree(root)
    with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=kind.router):
        response = kind.send(NextClient())
    response.close()
    if kind.content_type is not None:
        assert response["Content-Type"].startswith(kind.content_type)
    assert _varied(response) == kind.vary


_ASKING = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template import engines
from django.template.response import SimpleTemplateResponse

from next import page
from next.pages import context
from next.partial import in_layer

page.public()
"""
_SHOWS = """

@context("inside")
def inside(request: HttpRequest) -> bool:
    return in_layer(request)
"""
_GUARDS = """

@context("gate", guard=True)
def gate(request: HttpRequest) -> bool:
    return in_layer(request)
"""
_REFUSES = """

@context("gate", guard=True)
def gate(request: HttpRequest) -> None:
    in_layer(request)
    raise PermissionDenied
"""
_CACHED = f'{_SHOWS}\n\ncache = {{"public": True, "max_age": 60}}\n'
_SHOWN = "{{ inside }}"


def _rendering(answer: str) -> str:
    """Return a page whose `render()` asks about the layer, then returns `answer`."""
    return (
        f"{_ASKING}\n\ndef render(request: HttpRequest) -> HttpResponse:\n"
        f"    in_layer(request)\n    return {answer}\n"
    )


_LAZY = f"""{_ASKING}

def render(request: HttpRequest) -> SimpleTemplateResponse:
    template = engines["templates"].from_string("{_SHOWN}")
    return SimpleTemplateResponse(template, {{"inside": lambda: in_layer(request)}})
"""
_ASKING_CARD = (
    "from django.http import HttpRequest\n\n"
    "from next.components import component\n"
    "from next.partial import in_layer\n\n"
    'component.defer("load")\n\n\n'
    '@component.context("word")\n'
    "def word(request: HttpRequest) -> bool:\n"
    "    return in_layer(request)\n"
)


def _asking_tree(root: Path) -> None:
    """Write one page per way an answer leaves, each asking whether a layer sent it."""
    _tree(root)
    (root / "_components" / "card" / "component.py").write_text(_ASKING_CARD)
    for trail, source, body in (
        ("shows", f"{_ASKING}{_SHOWS}", _SHOWN),
        ("cached", f"{_ASKING}{_CACHED}", _SHOWN),
        ("guarded", f"{_ASKING}{_GUARDS}", "<p>in</p>"),
        ("closed", f"{_ASKING}{_GUARDS}\n\npage.router(prefetch=False)\n", "<p>in</p>"),
        ("refuses", f"{_ASKING}{_REFUSES}", "<p>in</p>"),
        ("gradual", f"{_ASKING}{_SHOWS}", _SHOWN + '{% component "late" %}'),
        ("bare", f"{_ASKING}{_SHOWS}\n\npage.protocol(enabled=False)\n", _SHOWN),
    ):
        write_page(root, trail, source, body=body)
    for trail, source in (
        ("moves", _rendering('HttpResponseRedirect("/a/")')),
        ("fails", _rendering('HttpResponse("no", status=500)')),
        ("whole", _rendering('HttpResponse("yes")')),
        ("lazy", _LAZY),
    ):
        write_page(root, trail, source)


def _streamed_read(client: NextClient) -> HttpResponseBase:
    with streaming():
        return client.get_zones("/gradual/", "main", headers=_EVENTS)


def _reads(path: str, **headers: str) -> Callable[[NextClient], HttpResponseBase]:
    return lambda client: client.get(path, headers=headers)


def _zoned(path: str, zone: str = "main", **extra) -> Callable[..., HttpResponseBase]:
    return lambda client: client.get_zones(path, zone, **extra)


def _navigated(path: str, **extra) -> Callable[[NextClient], HttpResponseBase]:
    return lambda client: client.navigate(path, origin="/a/", **extra).response


@dataclass(frozen=True, slots=True)
class _Path:
    """One way an answer leaves, the request that takes it, and the status it has."""

    id: str
    send: Callable[[NextClient], HttpResponseBase]
    status: int = 200


_PATHS = (
    _Path("page", _reads("/shows/")),
    _Path("shared page", _reads("/cached/")),
    _Path("streamed page", lambda client: client.get_stream("/gradual/").response),
    _Path("page of a response", _reads("/whole/")),
    _Path("page rendered late", _reads("/lazy/")),
    _Path("redirect", _reads("/moves/"), 302),
    _Path("error response", _reads("/fails/"), 500),
    _Path("refusal", _reads("/refuses/"), 403),
    _Path("zone", _zoned("/shows/")),
    _Path("streamed zone", _streamed_read),
    _Path("zone of a response", _zoned("/whole/")),
    _Path("zone rendered late", _zoned("/lazy/")),
    _Path("refused zone", _zoned("/refuses/"), 403),
    _Path("stale zone", _zoned("/guarded/", version="stale"), 409),
    _Path("unknown zone", _zoned("/guarded/", "nowhere"), 400),
    _Path("navigation", _navigated("/shows/")),
    _Path("navigation to a redirect", _navigated("/moves/"), 302),
    _Path("navigation to an error", _navigated("/fails/"), 500),
    _Path("navigation to a response", _navigated("/whole/")),
    _Path("refused navigation", _navigated("/refuses/"), 403),
    _Path("refused prefetch", _navigated("/closed/", prefetch=True), 204),
    _Path(
        "stale navigation",
        _navigated("/guarded/", headers={"X-Next-Version": "stale"}),
        409,
    ),
    _Path("boundary reload", _reload),
    _Path(
        "refused boundary",
        lambda client: client.reload_boundary("/guarded/", "1.1.forged"),
        403,
    ),
)


@pytest.mark.usefixtures("fresh_deferred_components")
class TestAskedAboutTheLayer:
    """An answer whose page asked about the layer varies on `X-Next-Origin`."""

    @pytest.fixture()
    def root(self, tmp_path: Path) -> Path:
        pages = tmp_path / "pages"
        _asking_tree(pages)
        return pages

    @pytest.mark.parametrize("path", _PATHS, ids=lambda path: path.id)
    def test_every_answer_names_the_header(self, root: Path, path: _Path) -> None:
        with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS):
            response = path.send(NextClient())
        response.close()
        assert response.status_code == path.status
        assert ORIGIN in _varied(response)

    @pytest.mark.parametrize("read", ["page", "zone", "navigation", "reload"])
    async def test_an_async_answer_names_the_header(
        self, root: Path, read: str
    ) -> None:
        client = AsyncNextClient()
        with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS):
            if read == "page":
                response = await client.get("/shows/")
            elif read == "zone":
                response = await client.get_zones("/shows/", "main")
            elif read == "navigation":
                response = (await client.navigate("/shows/", origin="/a/")).response
            else:
                token = await client.boundary_token("/shop/", "card")
                response = await client.reload_boundary("/shop/", token)
        assert response.status_code == 200
        assert ORIGIN in _varied(response)

    def test_a_zone_that_read_a_cookie_names_it_too(self, root: Path) -> None:
        source = (
            "from django.http import HttpRequest\n\n"
            "from next import page\n"
            "from next.pages import context\n"
            "from next.requests import COOKIE, mark_vary\n\n"
            "page.public()\n\n\n"
            '@context("read")\n'
            "def read(request: HttpRequest) -> str:\n"
            "    mark_vary(request, COOKIE)\n"
            '    return "r"\n'
        )
        write_page(root, "reads", source, body="{{ read }}")
        with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS):
            read = NextClient().get_zones("/reads/", "main")
            other = NextClient().get_zones("/a/", "main")
        assert ("Cookie" in read["Vary"], "Cookie" in other["Vary"]) == (True, False)

    @pytest.mark.parametrize(
        ("under", "word"), [({}, b"False"), ({ORIGIN: "/a/"}, b"True")]
    )
    def test_a_boundary_reload_tells_a_layer_apart(
        self, root: Path, under: dict[str, str], word: bytes
    ) -> None:
        client = NextClient(headers=under)
        with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS):
            response = _reload(client)
        assert word in response.content

    def test_a_page_outside_the_protocol_names_nothing(self, root: Path) -> None:
        with routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS):
            response = NextClient().get("/bare/", headers={REQUEST_FLAG: "1"})
        assert _varied(response) == frozenset()

    def test_a_shared_cache_keeps_a_copy_per_page_under_the_layer(
        self, root: Path, tmp_path: Path
    ) -> None:
        cached = [
            "django.middleware.cache.UpdateCacheMiddleware",
            *settings.MIDDLEWARE,
            "django.middleware.cache.FetchFromCacheMiddleware",
        ]
        flagged = {REQUEST_FLAG: "1"}
        with (
            routed(root, COMPONENT_BACKENDS=COMPONENTS, ROUTER=_NO_LINKS),
            override_settings(
                MIDDLEWARE=cached, CACHE_MIDDLEWARE_KEY_PREFIX=tmp_path.name
            ),
        ):
            outside = NextClient().get("/cached/", headers=flagged)
            inside = NextClient().get("/cached/", headers={**flagged, ORIGIN: "/a/"})
        assert outside["Cache-Control"] == "public, max-age=60"
        assert (b"False" in outside.content, b"True" in inside.content) == (True, True)
