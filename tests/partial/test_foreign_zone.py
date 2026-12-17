from pathlib import Path

import pytest
from django.test import override_settings

from next.forms import return_path
from next.pages.errors import PageModuleImportError
from next.partial import ForeignPageNotAuthorizedError, Patches
from next.partial.errors import DynamicForeignPageError
from tests.support import partial_request, routed, write_page
from tests.support.access import PAGE_HEAD, login_required_middleware
from tests.support.pages import loaded_page


_PAGES_ROOT = Path(__file__).resolve().parent.parent / "site_pages"
_ZONED_PAGE = _PAGES_ROOT / "zoned" / "page.py"
_GUARDED_PAGE = _PAGES_ROOT / "guarded" / "page.py"
_DYNAMIC_PAGE = _PAGES_ROOT / "dynamic" / "page.py"

_BROKEN = f"{PAGE_HEAD}raise RuntimeError('boom')\n"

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
    """A foreign page that refuses or fails to import never morphs its zone."""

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

    @pytest.mark.parametrize("debug", [False, True], ids=["production", "debug"])
    def test_a_broken_page_raises_its_import_failure(self, root: Path, debug) -> None:
        page_file = write_page(root, "broken", _BROKEN, body="x")
        with (
            routed(root),
            override_settings(DEBUG=debug),
            pytest.raises(PageModuleImportError),
        ):
            Patches(partial_request()).morph(zone="x", page=page_file)

    def test_a_broken_page_sends_an_anonymous_user_to_login_first(
        self, root: Path
    ) -> None:
        page_file = write_page(root, "broken", _BROKEN, body="x")
        with (
            login_required_middleware(),
            routed(root),
            pytest.raises(ForeignPageNotAuthorizedError) as caught,
        ):
            Patches(partial_request()).morph(zone="x", page=page_file)
        assert caught.value.status_code == 302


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


def test_a_layer_post_morphs_the_zone_of_its_return_page() -> None:
    request = partial_request(origin="/counted/", host="/zoned/")
    envelope = Patches(request).morph(zone="beta", page=return_path(request)).envelope()
    op = envelope.ops[0].as_dict()
    assert op["target"] == {"zone": "beta"}
    # The body is the host page's zone, never the step page the form posts from.
    assert op["html"] == '<section data-next-zone="beta"><p>beta hi</p></section>'
