from collections.abc import Callable
from dataclasses import dataclass

import pytest
import time_machine
from django.contrib import messages
from django.contrib.messages.storage.cookie import CookieStorage
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from next.assets.runtime import CSRF_PAYLOAD_KEY, DEV_PAYLOAD_KEY
from next.forms.uid import MAX_ORIGIN_LENGTH
from next.partial import Patches, PatchResponse, UnknownZoneError
from next.partial.errors import (
    BuiltinPatchOpError,
    CrossSiteHrefError,
    LayerHrefWithoutZoneError,
    OriginUnavailableError,
    RelativeHrefError,
    ReservedContextKeyError,
    ReservedEventNameError,
    ReservedPatchKeyError,
    UnknownContextNameError,
    UnknownDedupeError,
    UnknownPatchOpError,
    UnsafeHrefError,
)
from next.partial.headers import CONTENT_TYPE
from next.partial.patches import redirected
from next.partial.render import render_zone
from tests.support import partial_request, plain_request
from tests.support.cases.hrefs import (
    HOSTED_HREFS,
    HOSTLESS_HREFS,
    LOCAL_HREF_CASES,
    SINK_ORIGIN,
    UNSAFE_HREFS,
    HrefCase,
    LocalHrefCase,
)


_OVERSIZE_GROUP_ORIGIN = "/groups/" + "\u044f" * 3000 + "/"


class TestMorphZone:
    """`morph(zone=)` renders the named zone and lists its assets."""

    def test_zone_body_morphs_in_place(self) -> None:
        envelope = Patches(partial_request()).morph(zone="alpha").envelope()
        op = envelope.ops[0].as_dict()
        assert op["op"] == "morph"
        assert op["target"] == {"zone": "alpha"}
        assert op["html"] == '<div data-next-zone="alpha"><p>alpha hi</p></div>'

    def test_zone_asset_manifest_travels_in_the_envelope(self) -> None:
        envelope = Patches(partial_request()).morph(zone="alpha").envelope()
        assert {
            "kind": "css",
            "url": "/static/next/tests/site_pages/zoned.css",
            "load": "link",
        } in [asset.as_dict() for asset in envelope.assets]

    def test_overrides_reach_the_zone_body(self) -> None:
        envelope = (
            Patches(partial_request())
            .morph(zone="alpha", overrides={"greeting": "swapped"})
            .envelope()
        )
        assert "swapped" in envelope.ops[0].html

    def test_unknown_zone_names_the_declared_zones(self) -> None:
        with pytest.raises(UnknownZoneError) as exc:
            Patches(partial_request()).morph(zone="opechatka")
        assert exc.value.zone_name == "opechatka"
        assert "alpha" in exc.value.declared


class TestMorphFormAndHtml:
    """`morph(form=)` extract-morphs and `morph(html=)` morphs ready HTML."""

    def test_form_target_extract_morphs(self) -> None:
        envelope = (
            Patches.versioned("v1").morph(form="ab12", html="<form></form>").envelope()
        )
        op = envelope.ops[0].as_dict()
        assert op["target"] == {"form": "ab12"}
        assert op["extract"] is True

    def test_ready_html_morphs_the_passed_target(self) -> None:
        envelope = (
            Patches.versioned("v1").morph({"zone": "list"}, "<ul></ul>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "morph",
            "target": {"zone": "list"},
            "html": "<ul></ul>",
        }


@dataclass(frozen=True, slots=True)
class MorphRefusalCase:
    """One morph() call carrying a keyword the route it selected does not own."""

    label: str
    call: Callable[[], Patches]
    named: list[str]


_MORPH_REFUSALS = (
    MorphRefusalCase(
        label="zone_route_html",
        call=lambda: Patches(partial_request()).morph(zone="alpha", html="<p>x</p>"),
        named=["html"],
    ),
    MorphRefusalCase(
        label="zone_route_target_mapping",
        call=lambda: Patches(partial_request()).morph({"zone": "alpha"}, zone="alpha"),
        named=["target"],
    ),
    MorphRefusalCase(
        label="zone_route_url_kwargs",
        call=lambda: Patches(partial_request()).morph(
            zone="alpha", url_kwargs={"pk": 1}
        ),
        named=["url_kwargs"],
    ),
    MorphRefusalCase(
        label="zone_route_form",
        call=lambda: Patches.versioned("v1").morph(zone="alpha", form="ab12"),
        named=["form"],
    ),
    MorphRefusalCase(
        label="foreign_zone_route_form",
        call=lambda: Patches.versioned("v1").morph(
            zone="alpha", page="/zoned/", form="ab12"
        ),
        named=["form"],
    ),
    MorphRefusalCase(
        label="foreign_zone_route_overrides",
        call=lambda: Patches(partial_request()).morph(
            zone="alpha", page="/zoned/", overrides={"x": 1}
        ),
        named=["overrides"],
    ),
    MorphRefusalCase(
        label="form_route_overrides",
        call=lambda: Patches.versioned("v1").morph(
            form="ab12", html="<form></form>", overrides={"x": 1}
        ),
        named=["overrides"],
    ),
    MorphRefusalCase(
        label="form_route_url_kwargs",
        call=lambda: Patches.versioned("v1").morph(
            form="ab12", html="<form></form>", url_kwargs={"pk": 1}
        ),
        named=["url_kwargs"],
    ),
    MorphRefusalCase(
        label="target_route_page",
        call=lambda: Patches.versioned("v1").morph(
            {"zone": "list"}, "<ul></ul>", page="/zoned/"
        ),
        named=["page"],
    ),
    MorphRefusalCase(
        label="target_route_two_keywords",
        call=lambda: Patches.versioned("v1").morph(
            {"zone": "list"}, "<ul></ul>", page="/zoned/", overrides={"x": 1}
        ),
        named=["overrides", "page"],
    ),
)


class TestMorphFacadeRefusals:
    """The morph() facade refuses a keyword the selected route does not own."""

    @pytest.mark.parametrize("case", _MORPH_REFUSALS, ids=lambda case: case.label)
    def test_the_refused_keyword_is_named_in_the_message(
        self, case: MorphRefusalCase
    ) -> None:
        # the message is the only place the caller learns which keyword was wrong
        with pytest.raises(TypeError) as exc:
            case.call()
        assert str(exc.value) == (
            f"morph() got {case.named}, which the selected route does not accept."
        )

    def test_a_misspelled_keyword_is_refused_as_unexpected(self) -> None:
        with pytest.raises(TypeError, match="unexpected keyword argument"):
            Patches(partial_request()).morph(zone="alpha", overide={"x": 1})

    def test_a_call_naming_nothing_is_refused(self) -> None:
        with pytest.raises(TypeError, match="needs a target mapping"):
            Patches.versioned("v1").morph()

    def test_a_route_carrying_only_its_own_keywords_is_accepted(self) -> None:
        # the refusal returns before naming anything, and a false positive breaks morphs
        envelope = Patches(partial_request()).morph(zone="alpha").envelope()
        assert envelope.ops[0].as_dict()["target"] == {"zone": "alpha"}


class TestStandaloneVerbs:
    """Each builder verb records its own patch in order."""

    def test_append_carries_dedupe(self) -> None:
        envelope = (
            Patches.versioned("v1").append({"zone": "feed"}, "<li></li>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "append",
            "target": {"zone": "feed"},
            "html": "<li></li>",
            "dedupe": "key",
        }

    def test_append_accepts_a_custom_dedupe(self) -> None:
        envelope = (
            Patches.versioned("v1")
            .append({"zone": "feed"}, "<li></li>", dedupe="id")
            .envelope()
        )
        assert envelope.ops[0].as_dict()["dedupe"] == "id"

    def test_prepend_carries_dedupe(self) -> None:
        envelope = (
            Patches.versioned("v1").prepend({"zone": "feed"}, "<li></li>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "prepend",
            "target": {"zone": "feed"},
            "html": "<li></li>",
            "dedupe": "key",
        }

    def test_prepend_accepts_a_custom_dedupe(self) -> None:
        envelope = (
            Patches.versioned("v1")
            .prepend({"zone": "feed"}, "<li></li>", dedupe="id")
            .envelope()
        )
        assert envelope.ops[0].as_dict()["dedupe"] == "id"

    def test_append_rejects_an_unknown_dedupe(self) -> None:
        with pytest.raises(UnknownDedupeError, match='"key" or "id"') as exc:
            Patches.versioned("v1").append({"zone": "feed"}, "<li></li>", dedupe="kee")
        assert exc.value.dedupe == "kee"

    def test_prepend_rejects_an_unknown_dedupe(self) -> None:
        with pytest.raises(UnknownDedupeError):
            Patches.versioned("v1").prepend(
                {"zone": "feed"}, "<li></li>", dedupe="bogus"
            )

    def test_refresh_names_the_zone(self) -> None:
        envelope = Patches.versioned("v1").refresh(zone="results").envelope()
        assert envelope.ops[0].as_dict() == {"op": "refresh", "zone": "results"}

    def test_layer_close_with_result(self) -> None:
        envelope = Patches.versioned("v1").layer_close(result={"id": 7}).envelope()
        assert envelope.ops[0].as_dict() == {"op": "layer.close", "result": {"id": 7}}

    def test_layer_close_with_dismiss(self) -> None:
        envelope = Patches.versioned("v1").layer_close(dismiss="cancel").envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "layer.close",
            "dismiss": True,
            "reason": "cancel",
        }

    def test_layer_open_is_empty_without_seeds(self) -> None:
        envelope = Patches.versioned("v1").layer_open().envelope()
        assert envelope.ops[0].as_dict() == {"op": "layer.open"}

    def test_layer_open_seeds_a_zone(self) -> None:
        envelope = Patches.versioned("v1").layer_open(zone="cart").envelope()
        assert envelope.ops[0].as_dict() == {"op": "layer.open", "zone": "cart"}

    def test_layer_open_raises_on_an_href_without_a_zone(self) -> None:
        with pytest.raises(LayerHrefWithoutZoneError) as exc:
            Patches(partial_request()).layer_open(href="/detail/7/")
        assert exc.value.href == "/detail/7/"

    def test_layer_open_seeds_an_href_with_a_zone(self) -> None:
        envelope = (
            Patches(partial_request())
            .layer_open(href="/detail/7/", zone="record")
            .envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "layer.open",
            "zone": "record",
            "href": "/detail/7/",
        }

    def test_layer_open_raises_on_a_cross_site_href(self) -> None:
        with pytest.raises(CrossSiteHrefError) as exc:
            Patches(partial_request()).layer_open(
                href="https://evil.example.com/x", zone="record"
            )
        assert exc.value.href == "https://evil.example.com/x"

    @pytest.mark.parametrize(
        "href",
        [
            "javascript:alert(1)",
            "//evil.example.com/x",
            "/\\evil.example.com/x",
            "https://other.example.com/x",
            "/\r\n/evil.example.com/x",
            "\r\n//evil.example.com/x",
        ],
        ids=[
            "scheme",
            "network_path",
            "backslash",
            "other_host",
            "crlf_inside",
            "crlf",
        ],
    )
    def test_layer_open_refuses_an_href_that_leaves_the_site(self, href: str) -> None:
        with pytest.raises(CrossSiteHrefError) as exc:
            Patches(partial_request()).layer_open(href=href, zone="peek")
        assert exc.value.href == href

    def test_toast_default_variant(self) -> None:
        envelope = Patches.versioned("v1").toast("Saved").envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "toast",
            "text": "Saved",
            "variant": "info",
        }

    def test_event_carries_detail(self) -> None:
        envelope = Patches.versioned("v1").event("ping", {"x": 1}).envelope()
        assert envelope.ops[0].as_dict()["detail"] == {"x": 1}

    def test_push_url_validates_same_site(self) -> None:
        envelope = Patches(partial_request()).push_url("/next/").envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "url",
            "action": "push",
            "href": "/next/",
        }

    def test_push_url_admits_a_path_past_the_url_length_cap(self) -> None:
        href = "/items/" + "a" * 2100 + "/"
        envelope = Patches(partial_request()).push_url(href).envelope()
        assert envelope.ops[0].as_dict()["href"] == href

    def test_push_url_refuses_a_path_past_the_origin_cap(self) -> None:
        with pytest.raises(CrossSiteHrefError):
            Patches(partial_request()).push_url("/" + "a" * MAX_ORIGIN_LENGTH)

    def test_push_url_raises_on_a_cross_site_host(self) -> None:
        with pytest.raises(CrossSiteHrefError) as exc:
            Patches(partial_request()).push_url("https://evil.example.com/x")
        assert "redirect(external=True)" in str(exc.value)

    def test_replace_url_validates_same_site(self) -> None:
        envelope = Patches(partial_request()).replace_url("/list/?q=a").envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "url",
            "action": "replace",
            "href": "/list/?q=a",
        }

    def test_replace_url_raises_on_a_cross_site_host(self) -> None:
        with pytest.raises(CrossSiteHrefError):
            Patches(partial_request()).replace_url("https://evil.example.com/x")

    def test_redirect_internal_is_validated(self) -> None:
        envelope = Patches(partial_request()).redirect("/safe/").envelope()
        assert envelope.ops[0].as_dict() == {"op": "visit", "href": "/safe/"}

    def test_redirect_internal_raises_on_a_cross_site_href(self) -> None:
        with pytest.raises(CrossSiteHrefError):
            Patches(partial_request()).redirect("https://evil.example.com/x")

    def test_redirect_external_carries_marker(self) -> None:
        envelope = (
            Patches(partial_request())
            .redirect("https://oauth.example.com/x", external=True)
            .envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "visit",
            "href": "https://oauth.example.com/x",
            "external": True,
        }

    @pytest.mark.parametrize(
        "case", [*UNSAFE_HREFS, *HOSTLESS_HREFS], ids=lambda case: case.id
    )
    def test_redirect_external_refuses_an_unsafe_href(self, case: HrefCase) -> None:
        with pytest.raises(UnsafeHrefError) as exc:
            Patches(partial_request()).redirect(case.href, external=True)
        assert exc.value.href == case.href

    @pytest.mark.parametrize("case", HOSTED_HREFS, ids=lambda case: case.id)
    def test_redirect_external_admits_a_hosted_url(self, case: HrefCase) -> None:
        envelope = (
            Patches(partial_request()).redirect(case.href, external=True).envelope()
        )
        assert envelope.ops[0].as_dict()["href"] == case.href

    def test_redirect_internal_refuses_a_script_scheme(self) -> None:
        with pytest.raises(CrossSiteHrefError):
            Patches(partial_request()).redirect("javascript:alert(1)")


_HREF_SINKS = (
    pytest.param(
        lambda patches, href: patches.layer_open(href=href, zone="record"),
        id="layer_open",
    ),
    pytest.param(lambda patches, href: patches.push_url(href), id="push_url"),
    pytest.param(lambda patches, href: patches.replace_url(href), id="replace_url"),
    pytest.param(lambda patches, href: patches.redirect(href), id="redirect"),
)


class TestHrefSinksResolveAgainstThePage:
    """A navigation sink sends the local URL its href names from the page answered."""

    @pytest.mark.parametrize("sink", _HREF_SINKS)
    @pytest.mark.parametrize("case", LOCAL_HREF_CASES, ids=lambda case: case.id)
    def test_the_op_carries_the_resolved_local_url(
        self, sink: Callable[[Patches, str], Patches], case: LocalHrefCase
    ) -> None:
        envelope = sink(Patches(partial_request(SINK_ORIGIN)), case.href).envelope()
        assert envelope.ops[0].as_dict()["href"] == case.local

    @pytest.mark.parametrize("sink", _HREF_SINKS)
    @pytest.mark.parametrize(
        ("make", "href", "local"),
        [
            pytest.param(
                lambda: partial_request("/nowhere/deep/"),
                "ssh/",
                "/nowhere/deep/ssh/",
                id="unrouted-origin",
            ),
            pytest.param(
                lambda: RequestFactory().get("/shop/list/?page=1"),
                "?page=2",
                "/shop/list/?page=2",
                id="get-query",
            ),
            pytest.param(
                lambda: RequestFactory().get("/shop/list/?page=1"),
                "ssh/",
                "/shop/list/ssh/",
                id="get-path",
            ),
            pytest.param(
                lambda: RequestFactory().head("/shop/list/"),
                "ssh/",
                "/shop/list/ssh/",
                id="head",
            ),
        ],
    )
    def test_a_relative_href_resolves_against_the_page_answered(
        self,
        sink: Callable[[Patches, str], Patches],
        make: Callable[[], HttpRequest],
        href: str,
        local: str,
    ) -> None:
        envelope = sink(Patches(make()), href).envelope()
        assert envelope.ops[0].as_dict()["href"] == local

    @pytest.mark.parametrize("sink", _HREF_SINKS)
    @pytest.mark.parametrize(
        ("scheme", "href", "sent"),
        [
            pytest.param(
                "http", "https://testserver/x/", "https://testserver/x/", id="upgrade"
            ),
            pytest.param("https", "https://testserver/x/?q=1", "/x/?q=1", id="same"),
        ],
    )
    def test_an_absolute_url_keeps_a_scheme_the_request_lacks(
        self, sink: Callable[[Patches, str], Patches], scheme: str, href: str, sent: str
    ) -> None:
        request = RequestFactory().get("/items/1/", secure=scheme == "https")
        envelope = sink(Patches(request), href).envelope()
        assert envelope.ops[0].as_dict()["href"] == sent

    @pytest.mark.parametrize("sink", _HREF_SINKS)
    def test_a_relative_href_on_a_post_without_an_origin_raises(
        self, sink: Callable[[Patches, str], Patches]
    ) -> None:
        with pytest.raises(RelativeHrefError, match="pass an absolute path") as exc:
            sink(Patches(partial_request(None)), "ssh/")
        assert exc.value.href == "ssh/"
        assert isinstance(exc.value, OriginUnavailableError)

    @pytest.mark.parametrize("sink", _HREF_SINKS)
    def test_a_path_without_an_origin_is_sent_as_is(
        self, sink: Callable[[Patches, str], Patches]
    ) -> None:
        envelope = sink(Patches(partial_request(None)), "/x/?q=1").envelope()
        assert envelope.ops[0].as_dict()["href"] == "/x/?q=1"


@pytest.mark.parametrize(
    ("make", "base", "href"),
    [
        pytest.param(
            lambda: partial_request(None), "", "/_next/form/x/done/", id="request-url"
        ),
        pytest.param(
            lambda: partial_request(SINK_ORIGIN), "", "/items/1/done/", id="origin"
        ),
        pytest.param(
            lambda: partial_request(SINK_ORIGIN), "/x/", "/x/done/", id="base"
        ),
    ],
)
def test_redirected_resolves_a_relative_location_once(
    make: Callable[[], HttpRequest], base: str, href: str
) -> None:
    envelope = redirected(make(), "done/", base=base).envelope()
    assert envelope.ops[0].as_dict() == {"op": "visit", "href": href}


class TestReservedEventNames:
    """`event()` refuses framework-owned client-bus event names."""

    def test_ready_is_reserved(self) -> None:
        with pytest.raises(ReservedEventNameError, match="reserved") as exc:
            Patches.versioned("v1").event("ready")
        assert exc.value.name == "ready"

    def test_context_updated_is_reserved(self) -> None:
        with pytest.raises(ReservedEventNameError):
            Patches.versioned("v1").event("context-updated")

    def test_partial_prefix_is_reserved(self) -> None:
        with pytest.raises(ReservedEventNameError):
            Patches.versioned("v1").event("partial:before-apply")

    def test_next_prefix_is_reserved(self) -> None:
        with pytest.raises(ReservedEventNameError):
            Patches.versioned("v1").event("next:mounted")

    def test_an_application_name_is_accepted(self) -> None:
        envelope = Patches.versioned("v1").event("cart:updated").envelope()
        assert envelope.ops[0].as_dict()["name"] == "cart:updated"


class TestCustomOp:
    """`op()` emits a registered custom verb and rejects unknown ones."""

    def test_registered_verb_emits_a_patch(self, custom_op: str) -> None:
        envelope = Patches.versioned("v1").op(custom_op, origin="button").envelope()
        assert envelope.ops[0].as_dict() == {"op": "confetti", "origin": "button"}

    def test_unregistered_verb_raises_unknown_op(self) -> None:
        with pytest.raises(UnknownPatchOpError) as exc:
            Patches.versioned("v1").op("nope")
        assert exc.value.name == "nope"

    def test_built_in_verb_is_refused_on_the_generic_channel(self) -> None:
        with pytest.raises(BuiltinPatchOpError) as exc:
            Patches.versioned("v1").op("morph")
        assert exc.value.name == "morph"

    def test_payload_naming_a_reserved_wire_key_raises(self, custom_op: str) -> None:
        with pytest.raises(ReservedPatchKeyError) as exc:
            Patches.versioned("v1").op(custom_op, target="spoof")
        assert exc.value.keys == frozenset({"target"})


class TestContextPatch:
    """`context()` accepts only registered serialize providers."""

    def test_registered_serialize_name_serialises(self) -> None:
        envelope = Patches(partial_request()).context(flag=True).envelope()
        assert envelope.ops[0].as_dict() == {"op": "context", "data": {"flag": True}}

    def test_unregistered_name_raises_unknown_context(self) -> None:
        with pytest.raises(UnknownContextNameError) as exc:
            Patches(partial_request()).context(secret="leak")
        assert exc.value.name == "secret"

    def test_unknown_context_lists_the_available_providers(self) -> None:
        with pytest.raises(UnknownContextNameError) as exc:
            Patches(partial_request()).context(secret="leak")
        assert "flag" in exc.value.available
        assert "flag" in str(exc.value)

    def test_an_origin_with_no_providers_lists_none(self) -> None:
        with pytest.raises(UnknownContextNameError) as exc:
            Patches(partial_request(origin="/formzone/")).context(secret="leak")
        assert exc.value.available == ()
        assert "Available serialize providers" not in str(exc.value)


class TestReservedContextKeys:
    """`context()` refuses the init-payload keys the framework owns."""

    @pytest.mark.parametrize("name", ["$csrf", "$dev"])
    def test_reserved_key_raises(self, name: str) -> None:
        with pytest.raises(ReservedContextKeyError, match="reserved") as exc:
            Patches(partial_request()).context(**{name: "forged"})
        assert exc.value.keys == frozenset({name})

    def test_reserved_key_refused_without_a_request(self) -> None:
        with pytest.raises(ReservedContextKeyError):
            Patches.versioned("v1").context(**{CSRF_PAYLOAD_KEY: "forged"})

    def test_message_sorts_several_reserved_keys(self) -> None:
        with pytest.raises(ReservedContextKeyError) as exc:
            Patches(partial_request()).context(**{DEV_PAYLOAD_KEY: 1, "$csrf": 2})
        assert exc.value.keys == frozenset({"$csrf", "$dev"})
        assert "$csrf, $dev" in str(exc.value)

    def test_reserved_key_wins_over_the_unknown_name_error(self) -> None:
        with pytest.raises(ReservedContextKeyError):
            Patches(partial_request()).context(**{"$csrf": 1, "secret": 2})

    def test_no_op_is_recorded_when_the_call_is_refused(self) -> None:
        patches = Patches(partial_request())
        with pytest.raises(ReservedContextKeyError):
            patches.context(**{CSRF_PAYLOAD_KEY: "forged"})
        assert patches.envelope().ops == ()


class TestResponse:
    """`response()` returns an envelope on partial requests, else a 303."""

    def test_partial_request_returns_an_envelope(self) -> None:
        response = Patches(partial_request()).toast("hi").response()
        assert isinstance(response, PatchResponse)
        assert response["Content-Type"] == CONTENT_TYPE

    @pytest.mark.parametrize(
        ("origin", "host", "location"),
        [
            pytest.param("/zoned/", None, "/zoned/", id="form-page"),
            pytest.param("/nowhere/", None, "/nowhere/", id="unrouted-form-page"),
            pytest.param("/zoned/", "/counted/?t=a", "/counted/?t=a", id="layer-host"),
            pytest.param("/zoned/", "//evil.test/", "/zoned/", id="offsite-host"),
        ],
    )
    def test_no_runtime_default_redirects_to_the_return_page(
        self, origin: str, host: str | None, location: str
    ) -> None:
        response = Patches(plain_request(origin, host)).response()
        assert response.status_code == 303
        assert response["Location"] == location

    def test_no_runtime_with_fallback_redirects_to_it(self) -> None:
        response = Patches(plain_request()).response(fallback="/after/")
        assert response.status_code == 303
        assert response["Location"] == "/after/"

    @pytest.mark.parametrize(
        ("build", "location"),
        [
            pytest.param(
                lambda patches: patches.redirect("ssh/#top").response(),
                "/items/1/ssh/#top",
                id="internal",
            ),
            pytest.param(
                lambda patches: patches.redirect(
                    "https://oauth.example.com/x", external=True
                ).response(),
                "https://oauth.example.com/x",
                id="external",
            ),
            pytest.param(
                lambda patches: patches.redirect("ssh/").response(fallback="/after/"),
                "/after/",
                id="fallback_first",
            ),
        ],
    )
    def test_no_runtime_follows_a_queued_visit(
        self, build: Callable[[Patches], HttpResponse], location: str
    ) -> None:
        response = build(Patches(plain_request(SINK_ORIGIN)))
        assert response.status_code == 303
        assert response["Location"] == location

    def test_offsite_fallback_falls_back_to_the_origin(self) -> None:
        response = Patches(plain_request()).response(fallback="//evil.example.com/")
        assert response.status_code == 303
        assert response["Location"] == "/zoned/"

    def test_origin_falls_back_to_request_path_without_match(self) -> None:
        request = RequestFactory().post("/loose/", data={})
        response = Patches(request).response()
        assert response["Location"] == "/loose/"

    @pytest.mark.usefixtures("cap_redirects")
    def test_origin_past_the_redirect_cap_falls_back_to_root(self) -> None:
        response = Patches(plain_request(_OVERSIZE_GROUP_ORIGIN)).response()
        assert response.status_code == 303
        assert response["Location"] == "/"

    @pytest.mark.usefixtures("cap_redirects")
    def test_refused_origin_skips_an_offsite_fallback_for_root(self) -> None:
        request = plain_request(_OVERSIZE_GROUP_ORIGIN)
        response = Patches(request).response(fallback="//evil.example.com/")
        assert response["Location"] == "/"

    @pytest.mark.usefixtures("cap_redirects")
    def test_fallback_past_the_redirect_cap_falls_back_to_root(self) -> None:
        response = Patches(plain_request()).response(fallback=_OVERSIZE_GROUP_ORIGIN)
        assert response.status_code == 303
        assert response["Location"] == "/"


class TestToastFlash:
    """A toast on a request without the runtime survives the 303 as a message."""

    def test_toasts_become_messages_in_order(self) -> None:
        request = plain_request()
        storage = CookieStorage(request)
        request._messages = storage
        Patches(request).toast("Saved", "success").toast("Heads up").response()
        assert [(m.level, m.message) for m in storage] == [
            (messages.SUCCESS, "Saved"),
            (messages.INFO, "Heads up"),
        ]

    @pytest.mark.parametrize(
        ("variant", "level"),
        [
            ("info", messages.INFO),
            ("success", messages.SUCCESS),
            ("warning", messages.WARNING),
            ("error", messages.ERROR),
            ("sparkle", messages.INFO),
        ],
    )
    def test_the_variant_maps_to_a_level(self, variant: str, level: int) -> None:
        request = plain_request()
        storage = CookieStorage(request)
        request._messages = storage
        Patches(request).toast("Done", variant).response()
        assert [m.level for m in storage] == [level]

    def test_without_the_messages_middleware_the_redirect_stands(self) -> None:
        request = plain_request()
        response = Patches(request).toast("Saved", "success").response()
        assert response.status_code == 303
        assert not hasattr(request, "_messages")

    def test_a_partial_request_keeps_the_toast_in_the_envelope(self) -> None:
        request = partial_request()
        storage = CookieStorage(request)
        request._messages = storage
        response = Patches(request).toast("Saved", "success").response()
        assert isinstance(response, PatchResponse)
        assert b'"toast"' in response.content
        assert list(storage) == []

    def test_other_ops_add_no_message(self) -> None:
        request = plain_request()
        storage = CookieStorage(request)
        request._messages = storage
        Patches(request).layer_close().response()
        assert list(storage) == []


def _slow_render(clock: time_machine.Traveller) -> Callable[..., object]:
    """Return a zone render that takes five seconds of `clock`."""

    def render(*args: object, **kwargs: object) -> object:
        clock.shift(5)
        return render_zone(*args, **kwargs)

    return render


class TestRendered:
    """The reply of an action says when it began to read what it shows."""

    @pytest.mark.parametrize(
        "write",
        [
            lambda patches: patches.morph({"css": "#x"}, "<i></i>"),
            lambda patches: patches.morph(form="ab12", html="<form></form>"),
            lambda patches: patches.replace({"css": "#x"}, "<i></i>"),
            lambda patches: patches.inner({"css": "#x"}, "1"),
            lambda patches: patches.append({"css": "#x"}, "<i></i>"),
            lambda patches: patches.prepend({"css": "#x"}, "<i></i>"),
            lambda patches: patches.remove({"css": "#x"}),
        ],
        ids=["morph", "form", "replace", "inner", "append", "prepend", "remove"],
    )
    def test_the_first_write_sets_the_time(
        self, write: Callable[[Patches], Patches]
    ) -> None:
        with time_machine.travel(1000, tick=False) as clock:
            patches = Patches(partial_request()).toast("early")
            clock.shift(1)
            write(patches)
            clock.shift(1)
            assert write(patches).envelope().rendered == 1_001_000

    def test_a_custom_op_sets_the_time(self, custom_op: str) -> None:
        with time_machine.travel(1000, tick=False):
            patches = Patches(partial_request()).op(custom_op, origin="button")
        assert patches.envelope().rendered == 1_000_000

    @pytest.mark.parametrize(
        "write",
        [
            lambda patches: patches.morph(zone="alpha"),
            lambda patches: patches.morph(zone="alpha", page="/zoned/"),
            lambda patches: patches.morph_url("/zoned/", "alpha"),
        ],
        ids=["zone", "foreign", "url"],
    )
    def test_a_zone_render_counts_from_its_start(
        self, write: Callable[[Patches], Patches], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        with time_machine.travel(1000, tick=False) as clock:
            monkeypatch.setattr("next.partial.patches.render_zone", _slow_render(clock))
            patches = write(Patches(partial_request()))
        assert patches.envelope().rendered == 1_000_000

    @pytest.mark.parametrize(
        "patches",
        [
            Patches(RequestFactory().get("/")).inner({"css": "#x"}, "1"),
            Patches.versioned("9f3c").inner({"css": "#x"}, "1"),
            Patches(RequestFactory().post("/"), version="9f3c").toast("saved"),
        ],
        ids=["get", "no-request", "no-write"],
    )
    def test_any_other_envelope_has_no_time(self, patches: Patches) -> None:
        assert patches.envelope().rendered is None


class TestVersionBuilder:
    """The bare-version builder is a low-level assembler."""

    def test_version_builder_takes_positional_morph(self) -> None:
        envelope = (
            Patches.versioned("9f3c").morph({"zone": "x"}, "<div></div>").envelope()
        )
        assert envelope.version == "9f3c"
        assert envelope.ops[0].html == "<div></div>"

    def test_version_builder_response_redirects_to_root(self) -> None:
        response = Patches.versioned("9f3c").response()
        assert response.status_code == 303
        assert response["Location"] == "/"

    def test_version_builder_fallback_passes_through_unvalidated(self) -> None:
        response = Patches.versioned("9f3c").response(fallback="/after/")
        assert response.status_code == 303
        assert response["Location"] == "/after/"

    def test_version_builder_render_helpers_require_a_request(self) -> None:
        with pytest.raises(RuntimeError, match="needs a request-bound"):
            Patches.versioned("9f3c").morph(zone="x")
