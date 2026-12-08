from pathlib import Path
from urllib.parse import quote

import pytest

from next.forms import OriginSource, resolve_origin
from next.partial import ForeignPageNotAuthorizedError, Patches
from next.partial.errors import DynamicForeignPageError
from tests.partial.urls_origin import CAFE_PAGE
from tests.support import partial_request
from tests.support.pages import loaded_page


_PAGES_ROOT = Path(__file__).resolve().parent.parent / "site_pages"
_ZONED_PAGE = _PAGES_ROOT / "zoned" / "page.py"
_GUARDED_PAGE = _PAGES_ROOT / "guarded" / "page.py"
_DYNAMIC_PAGE = _PAGES_ROOT / "dynamic" / "page.py"
_GROUP_PAGE = _PAGES_ROOT / "groups" / "[name]" / "page.py"

_ANSWERING = """
from django.http import HttpResponse, JsonResponse


def render():
    return {answer}
"""


class TestForeignZoneByPath:
    """`morph(zone=, page=)` renders the zone of a page named by its path."""

    def test_foreign_page_path_morphs_its_zone(self) -> None:
        envelope = (
            Patches(partial_request()).morph(zone="alpha", page=_ZONED_PAGE).envelope()
        )
        op = envelope.ops[0].as_dict()
        assert op["op"] == "morph"
        assert op["target"] == {"zone": "alpha"}
        assert op["html"] == '<div data-next-zone="alpha"><p>alpha hi</p></div>'

    def test_foreign_zone_assets_travel_in_the_envelope(self) -> None:
        envelope = (
            Patches(partial_request()).morph(zone="alpha", page=_ZONED_PAGE).envelope()
        )
        assert {
            "kind": "css",
            "url": "/static/next/tests/site_pages/zoned.css",
            "load": "link",
        } in [asset.as_dict() for asset in envelope.assets]


class TestForeignZoneByUrl:
    """`page=` also accepts a URL of the foreign page, resolved by URLconf."""

    def test_foreign_url_resolves_to_its_page(self) -> None:
        envelope = (
            Patches(partial_request()).morph(zone="alpha", page="/zoned/").envelope()
        )
        assert (
            envelope.ops[0].html == '<div data-next-zone="alpha"><p>alpha hi</p></div>'
        )

    def test_unresolvable_url_raises_lookup(self) -> None:
        with pytest.raises(LookupError, match="No page resolves the URL"):
            Patches(partial_request()).morph(zone="alpha", page="/no/such/url/")


class TestForeignZoneAuthorization:
    """A foreign page whose guard step refuses never morphs its zone."""

    def test_refusing_page_raises_not_authorized(self) -> None:
        with pytest.raises(ForeignPageNotAuthorizedError) as exc:
            Patches(partial_request()).morph(zone="guarded-zone", page=_GUARDED_PAGE)
        assert exc.value.page_path == _GUARDED_PAGE
        assert exc.value.status_code == 403

    def test_no_partial_zone_op_is_recorded_on_denial(self) -> None:
        patches = Patches(partial_request())
        with pytest.raises(ForeignPageNotAuthorizedError):
            patches.morph(zone="guarded-zone", page=_GUARDED_PAGE)
        assert patches.envelope().ops == ()


class TestForeignZoneDynamicBody:
    """A foreign page with a render() body has no zone to morph out of band."""

    def test_dynamic_page_by_path_raises(self) -> None:
        with pytest.raises(DynamicForeignPageError) as exc:
            Patches(partial_request()).morph(zone="ghost", page=_DYNAMIC_PAGE)
        assert exc.value.page_path == _DYNAMIC_PAGE

    def test_dynamic_page_by_url_raises(self) -> None:
        with pytest.raises(DynamicForeignPageError):
            Patches(partial_request()).morph(zone="ghost", page="/dynamic/")

    @pytest.mark.parametrize(
        "answer",
        ["JsonResponse({})", 'HttpResponse("paywall")', "HttpResponse(status=403)"],
    )
    def test_a_page_answering_by_itself_raises_unrun(self, tmp_path, answer) -> None:
        page_file = loaded_page(tmp_path, _ANSWERING.format(answer=answer))
        with pytest.raises(DynamicForeignPageError):
            Patches(partial_request()).morph(zone="ghost", page=page_file)

    def test_no_op_is_recorded_on_dynamic_refusal(self) -> None:
        patches = Patches(partial_request())
        with pytest.raises(DynamicForeignPageError):
            patches.morph(zone="ghost", page=_DYNAMIC_PAGE)
        assert patches.envelope().ops == ()


def _host(request):
    return resolve_origin(request, OriginSource.HEADER)


class TestResolveOriginSources:
    """`resolve_origin` reads only the source it is asked for, never a fallback."""

    def test_header_source_reads_the_header(self) -> None:
        origin = _host(partial_request(origin="/counted/", host="/zoned/"))
        assert origin is not None
        assert origin.page_path == _ZONED_PAGE

    def test_form_source_reads_the_posted_field(self) -> None:
        origin = resolve_origin(partial_request(origin="/zoned/", host="/counted/"))
        assert origin is not None
        assert origin.page_path == _ZONED_PAGE

    def test_header_source_without_the_header_is_none(self) -> None:
        assert _host(partial_request(origin="/zoned/")) is None

    def test_unresolvable_header_is_none(self) -> None:
        assert _host(partial_request(origin="/zoned/", host="/no/such/url/")) is None

    def test_offsite_header_is_none(self) -> None:
        request = partial_request(origin="/zoned/", host="//evil.example.com/")
        assert _host(request) is None

    def test_host_header_morphs_the_named_page(self) -> None:
        request = partial_request(origin="/zoned/", host="/zoned/")
        origin = _host(request)
        assert origin is not None
        envelope = (
            Patches(request)
            .morph(zone="beta", page=origin.page_path, url_kwargs=origin.url_kwargs)
            .envelope()
        )
        assert envelope.ops[0].target == {"zone": "beta"}


class TestEncodedOriginHeader:
    """The header path decodes the way Django decodes `request.path`."""

    def test_encoded_kwarg_resolves_decoded(self) -> None:
        origin = _host(partial_request(origin="/counted/", host="/groups/a%20b/"))
        assert origin is not None
        assert origin.page_path == _GROUP_PAGE
        assert origin.url_kwargs == {"name": "a b"}
        assert origin.origin == "/groups/a%20b/"

    def test_encoded_question_mark_stays_in_its_segment(self) -> None:
        origin = _host(partial_request(origin=None, host="/groups/a%3Fb/?q=1"))
        assert origin is not None
        assert origin.page_path == _GROUP_PAGE
        assert origin.url_kwargs == {"name": "a?b"}
        assert origin.origin == "/groups/a%3Fb/?q=1"

    def test_non_ascii_static_route_resolves(self) -> None:
        request = partial_request(origin=None, host=quote("/café/"))
        request.urlconf = "tests.partial.urls_origin"
        origin = _host(request)
        assert origin is not None
        assert origin.page_path == CAFE_PAGE
        assert origin.origin == quote("/café/")

    def test_query_stays_encoded(self) -> None:
        origin = _host(partial_request(host="/zoned/?q=a%20b"))
        assert origin is not None
        assert origin.origin == "/zoned/?q=a%20b"

    @pytest.mark.parametrize(
        "host",
        ["/%2F/evil.example.com/", "/%5C/evil.example.com/", "/%09/evil.example.com/"],
    )
    def test_encoded_offsite_trick_is_none(self, host: str) -> None:
        assert _host(partial_request(origin="/zoned/", host=host)) is None

    def test_invalid_utf8_is_none(self) -> None:
        assert _host(partial_request(origin="/zoned/", host="/%FF/")) is None


class TestNonPageHeaderOrigin:
    """A header naming a view that is not a page resolves without a page path."""

    def test_non_page_view_has_no_page_path(self) -> None:
        origin = _host(partial_request(origin="/zoned/", host="/_next/form/x/"))
        assert origin is not None
        assert origin.page_path is None


class TestLayerOriginMorphsTheHostNotTheStep:
    """A layer carries its host in `X-Next-Origin`, the OOB morph renders it."""

    def test_header_host_renders_the_host_pages_zone_body(self) -> None:
        origin = _host(partial_request(origin="/counted/", host="/zoned/"))
        assert origin is not None
        assert origin.page_path == _ZONED_PAGE

    def test_done_morphs_the_host_zone_html_over_the_step_page(self) -> None:
        request = partial_request(origin="/counted/", host="/zoned/")
        origin = _host(request)
        assert origin is not None
        envelope = (
            Patches(request)
            .morph(zone="beta", page=origin.page_path, url_kwargs=origin.url_kwargs)
            .envelope()
        )
        op = envelope.ops[0].as_dict()
        assert op["target"] == {"zone": "beta"}
        # The body is the host page's zone, never the step page the form posts from.
        assert op["html"] == '<section data-next-zone="beta"><p>beta hi</p></section>'
