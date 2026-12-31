from functools import partial
from pathlib import Path

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import resolve

from next.forms.uid import ORIGIN_FIELD_NAME
from next.intercept import Intercept, intercepts
from next.pages import page as page_manager
from next.pages.signals import page_access_denied
from next.partial import Patches
from next.partial.manager import asset_version
from next.partial.shaping.targets import served_target
from next.partial.signals import intercept_access_denied
from next.testing import NextClient, capture_signals, envelope_of
from tests.support import partial_meta, routed, write_page
from tests.support.access import CONTEXT_CALLS, PAGE_HEAD, sign_in
from tests.support.cases.intercepts import zone_body
from tests.support.errors import fail_call


pytestmark = pytest.mark.django_db

_PROBE = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("probe")\n'
    "def probe() -> str:\n"
    '    return note_call("probe")\n\n\n'
    '@context("side_probe")\n'
    "def side_probe() -> str:\n"
    '    return note_call("side_probe")\n\n\n'
    "@page.metadata\n"
    "def head(probe: str) -> dict[str, str]:\n"
    '    return {"title": f"title {probe}"}\n'
)
_REDIRECTING_GUARD = (
    "from django.http import HttpResponseRedirect\n"
    "from next.pages import context\n\n\n"
    '@context("gate", guard=True)\n'
    "def gate() -> HttpResponseRedirect:\n"
    '    return HttpResponseRedirect("/photo/3/")\n'
)
_ANSWERING_GUARD = (
    "from django.http import HttpResponse\n"
    "from next.pages import context\n\n\n"
    '@context("gate", guard=True)\n'
    "def gate() -> HttpResponse:\n"
    "    return HttpResponse(status={status})\n"
)
_PEEK_AND_SIDE = zone_body("peek") + '{% zone "side" %}{{ side_probe }}{% endzone %}'
_FINISHED = (
    "from next.pages import context\n\n\n"
    '@context("finished")\n'
    "def finished() -> dict[str, int]:\n"
    '    return {"id": 3}\n\n\n'
    "@page.metadata\n"
    "def head() -> dict[str, str]:\n"
    '    return {"title": "peek done"}\n'
)


def _site(root: Path, *, intercept_source: str = "", peek: str | None = None) -> None:
    write_page(root, "photo/[int:pk]", PAGE_HEAD, body="<p>photo</p>")
    write_page(
        root,
        "(.)photo/[int:pk]",
        PAGE_HEAD + intercept_source,
        body=zone_body("peek") if peek is None else peek,
    )


def test_a_zone_get_of_an_intercept_carries_the_close_and_the_head(root: Path) -> None:
    _site(
        root,
        intercept_source=_FINISHED,
        peek='{% zone "peek" close=finished %}<p>p</p>{% endzone %}',
    )

    with routed(root):
        response = NextClient().get_zones("/photo/3/", "peek")

    ops = envelope_of(response).ops
    [morph] = [op for op in ops if op["op"] == "morph"]
    [head] = [op for op in ops if op["op"] == "meta"]
    assert morph["html"] == (
        '<div data-next-zone="peek" data-next-close="{&quot;id&quot;:3}"><p>p</p></div>'
    )
    assert head["title"] == "peek done"


class TestOneContextPerZoneGet:
    """A zone GET served by an intercept builds the context of the page once."""

    def test_a_metadata_callable_reuses_the_zone_context(self, root: Path) -> None:
        _site(root, intercept_source=_PROBE, peek=_PEEK_AND_SIDE)
        CONTEXT_CALLS.clear()

        with routed(root):
            response = NextClient().get_zones("/photo/3/", "peek")

        assert CONTEXT_CALLS == ["probe"]
        (head,) = [op for op in envelope_of(response).ops if op["op"] == "meta"]
        assert head["title"] == "title probe"

    def test_the_context_of_an_unrequested_zone_never_runs(self, root: Path) -> None:
        _site(root, intercept_source=_PROBE, peek=_PEEK_AND_SIDE)
        CONTEXT_CALLS.clear()

        with routed(root):
            NextClient().get_zones("/photo/3/", "peek")

        assert "side_probe" not in CONTEXT_CALLS


_PHOTO = (
    "from next.pages import context\n\n\n"
    '@context("photo"{inherits})\n'
    "{color}def photo() -> str:\n"
    "    {body}\n"
)


@pytest.mark.parametrize("color", ["", "async "], ids=["sync", "async"])
class TestCarriedPageUnderBoundaries:
    """A page between the marker and an intercept runs after the target everywhere."""

    def _get(self, root: Path, color: str, carried: str, atomic: object) -> str:
        source = partial(_PHOTO.format, color=color)
        write_page(
            root, "photo/[int:pk]", source(inherits="", body='return "target"'), body=""
        )
        write_page(
            root,
            "(.)photo",
            source(inherits=", inherit_context=True", body=carried),
            body="",
        )
        write_page(
            root,
            "(.)photo/[int:pk]",
            PAGE_HEAD,
            body='{% zone "peek" %}{{ photo }}{% endzone %}',
        )
        (root / "error.djx").write_text("<p>root</p>")
        (root / "(.)photo" / "[int:pk]" / "error.djx").write_text("<p>own</p>")
        with routed(root, TRANSACTIONS={"SAFE": atomic}):
            response = NextClient().get_zones("/photo/3/", "peek")
        return envelope_of(response).html_for_zone("peek")

    @pytest.mark.parametrize("atomic", [False, True], ids=["bare", "transaction"])
    def test_the_target_keeps_the_key_it_shares(
        self, root: Path, color: str, *, atomic: bool
    ) -> None:
        html = self._get(root, color, 'return "carried"', atomic)

        assert html == '<div data-next-zone="peek">target</div>'


class TestDenialAnnounced:
    """An intercept refusal on a zone GET sends `intercept_access_denied`."""

    @pytest.mark.parametrize(
        ("rule", "user", "status", "reason"),
        [
            ("page.permission_required('auth.add_user')\n", "visitor", 403, "raised"),
            ("page.login_required()\n", None, 302, "response"),
            (_REDIRECTING_GUARD, None, 302, "response"),
            (_ANSWERING_GUARD.format(status=403), None, 403, "response"),
            (_ANSWERING_GUARD.format(status=401), None, 401, "response"),
        ],
        ids=["denied", "login", "guard", "forbidden", "unauthorized"],
    )
    def test_the_signal_names_the_pages_and_the_answer(
        self, root: Path, rule: str, user: str | None, status: int, reason: str
    ) -> None:
        _site(root, intercept_source=rule)
        client = NextClient()
        if user is not None:
            sign_in(client, user)

        with routed(root), capture_signals(intercept_access_denied) as recorded:
            response = client.get_zones("/photo/3/", "peek")

        assert response.status_code == status
        [event] = recorded.events
        assert event.sender is Intercept
        assert event.kwargs["file_path"].parent.name == "[int:pk]"
        assert event.kwargs["file_path"].parent.parent.name == "(.)photo"
        assert event.kwargs["target_file"].parent.parent.name == "photo"
        assert event.kwargs["request"].path == "/photo/3/"
        assert (event.kwargs["status"], event.kwargs["reason"]) == (status, reason)

    def test_a_receiver_that_raises_changes_no_refusal(self, root: Path) -> None:
        _site(root, intercept_source=_ANSWERING_GUARD.format(status=403))
        intercept_access_denied.connect(fail_call)
        try:
            with routed(root):
                response = NextClient().get_zones("/photo/3/", "peek")
        finally:
            intercept_access_denied.disconnect(fail_call)
        assert response.status_code == 403

    @pytest.mark.parametrize(
        ("target", "intercept"),
        [("page.login_required()\n", ""), ("", "page.login_required()\n")],
        ids=["target", "intercept"],
    )
    def test_a_refusal_of_either_rule_is_the_intercept_refusal(
        self, root: Path, target: str, intercept: str
    ) -> None:
        write_page(root, "photo/[int:pk]", PAGE_HEAD + target, body="<p>photo</p>")
        served = write_page(
            root, "(.)photo/[int:pk]", PAGE_HEAD + intercept, body=zone_body("peek")
        )

        with (
            routed(root),
            capture_signals(page_access_denied, intercept_access_denied) as recorded,
        ):
            response = NextClient().get_zones("/photo/3/", "peek")

        assert response.status_code == 302
        assert [
            (event.signal, event.kwargs["file_path"]) for event in recorded.events
        ] == [(page_access_denied, served), (intercept_access_denied, served)]

    def test_an_admitted_request_sends_nothing(self, root: Path) -> None:
        _site(root)

        with routed(root), capture_signals(intercept_access_denied) as recorded:
            response = NextClient().get_zones("/photo/3/", "peek")

        assert response.status_code == 200
        assert recorded.events == []


def _origin_post(zones: str | None):
    request = RequestFactory().post(
        "/_next/form/x/",
        data={ORIGIN_FIELD_NAME: "/photo/3/"},
        **partial_meta(zones=zones),
    )
    request.user = AnonymousUser()
    return request


class TestMorphPicksOverTheRequestZones:
    """A morph serves from the page the whole zone set of the request picked."""

    def test_a_morph_uses_the_intercept_the_zone_set_picked(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        built: list[Path] = []
        build = page_manager.build_render_context

        def recorded(file_path: Path, *args: object, **kwargs: object) -> object:
            built.append(file_path)
            return build(file_path, *args, **kwargs)

        monkeypatch.setattr(page_manager, "build_render_context", recorded)
        target = write_page(root, "photo/[int:pk]", PAGE_HEAD, body="<p>photo</p>")
        narrow = write_page(root, "narrow", PAGE_HEAD, body=zone_body("peek"))
        wide = write_page(root, "wide", PAGE_HEAD, body=zone_body("peek", "extra"))

        with routed(root):
            resolve("/photo/3/")
            intercepts.publish(
                root, [Intercept(target, narrow, "(.)"), Intercept(target, wide, "(.)")]
            )
            patches = Patches(_origin_post("peek,extra"))
            served = patches._served_page("peek")
            envelope = patches.morph_zone("peek").envelope()

        assert served == wide
        assert envelope.ops[0].html == '<div data-next-zone="peek">peek</div>'
        assert built == [wide]

    def test_a_zone_the_intercept_lacks_renders_from_the_origin(
        self, root: Path
    ) -> None:
        target = write_page(root, "photo/[int:pk]", PAGE_HEAD, body=zone_body("count"))
        modal = write_page(root, "modal", PAGE_HEAD, body=zone_body("peek"))

        with routed(root):
            resolve("/photo/3/")
            intercepts.publish(root, [Intercept(target, modal, "(.)")])
            patches = Patches(_origin_post("peek"))
            envelope = patches.morph_zone("count").envelope()

        assert envelope.ops[0].html == '<div data-next-zone="count">count</div>'

    def test_a_request_naming_no_zone_picks_nothing(self, root: Path) -> None:
        _site(root)

        with routed(root):
            resolve("/photo/3/")
            assert Patches(_origin_post(None))._served_page("peek") is None


@pytest.mark.parametrize(
    ("zones", "origin", "served"),
    [
        pytest.param("peek", "photo/[int:pk]", "(.)photo/[int:pk]", id="intercept"),
        pytest.param(None, "photo/[int:pk]", "photo/[int:pk]", id="no-zone"),
        pytest.param("peek", None, None, id="no-page"),
    ],
)
def test_the_shaper_picks_the_serving_page_without_its_rule(
    root: Path, zones: str | None, origin: str | None, served: str | None
) -> None:
    _site(root, intercept_source="page.login_required()\n")
    request = RequestFactory().post("/x/", **partial_meta(zones=zones))
    request.user = AnonymousUser()
    page_path = None if origin is None else root / origin / "page.py"

    with routed(root):
        resolve("/photo/3/")
        picked = served_target(request, page_path)

    assert picked == (None if served is None else root / served / "page.py")


def test_a_stale_zone_get_of_an_intercept_names_the_version_of_the_server(
    root: Path,
) -> None:
    _site(root)
    with routed(root):
        response = NextClient().get_zones("/photo/3/", "peek", version="stale")
    assert response.status_code == 409
    assert response["X-Next-Version"] == asset_version()


class TestInterceptSkeleton:
    """A zone an intercept serves carries its skeleton, which the document lacks."""

    def test_the_morph_holds_the_stash_inside_the_zone(self, root: Path) -> None:
        _site(root, peek='{% zone "peek" reload="loading" %}<p>p</p>{% endzone %}')
        (root / "(.)photo" / "[int:pk]" / "loading.peek.djx").write_text("<i>s</i>")

        with routed(root):
            response = NextClient().get_zones("/photo/3/", "peek")

        envelope = envelope_of(response)
        [morph] = [op for op in envelope.ops if op["op"] == "morph"]
        assert morph["html"] == (
            '<div data-next-zone="peek" data-next-reload="loading"><p>p</p>'
            '<template data-next-loading="peek"><i>s</i></template></div>'
        )
        assert "/static/next/next.reload.min.js" in [
            asset["url"] for asset in envelope.assets
        ]
