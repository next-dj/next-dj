import pytest
from django.test import RequestFactory

from next.assets.manager import get_asset_manager
from next.assets.runtime import html_finish
from next.partial import ZoneRenderResult
from next.partial.headers import CONTENT_TYPE, VARY_HEADERS, MergeMode, PartialIntent
from next.partial.manager import asset_version
from next.partial.stream import PROTOCOL
from next.partial.view import _build_envelope
from next.testing import NextClient, envelope_of, override_next_settings


WRAPPED = '<div data-next-zone="nav"><nav></nav></div>'
BARE = "<nav></nav>"


class TestZoneGetEnvelope:
    """A zone GET returns one envelope morphing every named zone."""

    def test_batch_returns_morphs_for_both_zones(self) -> None:
        response = NextClient().get_zones("/zoned/", ("alpha", "beta"))
        assert response.status_code == 200
        assert response["Content-Type"] == CONTENT_TYPE
        envelope = envelope_of(response)
        # The zoned page has a serialize=True provider, so a context op ends the batch.
        assert envelope.op_verbs() == ["morph", "morph", "context"]
        assert envelope.zone_targets() == ["alpha", "beta"]

    def test_zone_html_is_wrapped_body(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        envelope = envelope_of(response)
        assert envelope.html_for_zone("alpha") == (
            '<div data-next-zone="alpha"><p>alpha hi</p></div>'
        )

    def test_poll_zone_html_keeps_the_poll_interval(self) -> None:
        response = NextClient().get_zones("/zoned/", "ticker")
        envelope = envelope_of(response)
        assert envelope.html_for_zone("ticker") == (
            '<div data-next-zone="ticker" data-next-poll="5000"><p>tick hi</p></div>'
        )

    @pytest.mark.parametrize(
        ("url", "html"),
        [
            pytest.param(
                "/zoned/?every=2s",
                '<div data-next-zone="pulse" data-next-poll="2000">'
                "<p>pulse hi</p></div>",
                id="polled",
            ),
            pytest.param(
                "/zoned/",
                '<div data-next-zone="pulse"><p>pulse hi</p></div>',
                id="unpolled",
            ),
        ],
    )
    def test_a_poll_from_the_request_reaches_the_zone_html(
        self, url: str, html: str
    ) -> None:
        response = NextClient().get_zones(url, "pulse")
        assert envelope_of(response).html_for_zone("pulse") == html

    def test_envelope_stamps_version(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        assert response["X-Next-Version"] == envelope_of(response).version

    def test_assets_manifest_present(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        assert isinstance(envelope_of(response).assets, list)

    def test_partial_vary_headers_set(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        vary = response.get("Vary", "")
        assert "X-Next-Request" in vary
        assert "X-Next-Zone" in vary

    def test_a_marked_zone_varies_once_on_each_name(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha")
        varied = [name.strip() for name in response["Vary"].split(",")]
        assert varied == [*VARY_HEADERS, "Accept", "X-Next-Origin"]

    def test_an_unmarked_zone_does_not_vary_on_the_origin(self) -> None:
        with override_next_settings(ROUTER={"ACTIVE_LINKS": {"ENABLED": False}}):
            response = NextClient().get_zones("/zoned/", "alpha")
        varied = [name.strip() for name in response["Vary"].split(",")]
        assert varied == [*VARY_HEADERS, "Accept"]


class TestZoneGetBadRequests:
    """An unknown zone or a zone in a dynamic body is a 400 before render."""

    def test_unknown_zone_is_bad_request(self) -> None:
        response = NextClient().get_zones("/zoned/", "ghost")
        assert response.status_code == 400
        assert response.content == b"unknown zone"

    def test_unknown_zone_body_hides_declared_zones(self) -> None:
        response = NextClient().get_zones("/zoned/", "ghost")
        assert b"ghost" not in response.content
        assert b"alpha" not in response.content

    def test_zone_in_dynamic_body_is_bad_request(self) -> None:
        response = NextClient().get_zones("/dynamic/", "ghost")
        assert response.status_code == 400
        assert response.content == b"zone in dynamic body"


class TestZoneGetRefusalsAreNeverStored:
    """A 400 or a 409 depends on the zone header, so no cache may keep it."""

    @pytest.mark.parametrize(
        ("url", "zone", "version"),
        [
            ("/zoned/", "ghost", None),
            ("/dynamic/", "ghost", None),
            ("/zoned/", "alpha", "stale"),
        ],
        ids=["unknown_zone", "dynamic_body", "stale_version"],
    )
    def test_the_refusal_is_private_and_varies_on_the_zone(
        self, url: str, zone: str, version: str | None
    ) -> None:
        response = NextClient().get_zones(url, zone, version=version)
        assert response.status_code in {400, 409}
        assert response["Cache-Control"] == "private, no-store"
        assert "X-Next-Zone" in response["Vary"]


class TestZoneGetVersionConflict:
    """A stale version is a 409 on safe methods and is executed on unsafe ones."""

    def test_stale_version_on_get_is_conflict(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha", version="stale")
        assert response.status_code == 409
        assert response.content == b""

    def test_empty_version_is_not_a_conflict(self) -> None:
        # An empty X-Next-Version from a browser with no version asserts nothing.
        response = NextClient().get(
            "/zoned/",
            HTTP_X_NEXT_REQUEST="1",
            HTTP_X_NEXT_ZONE="alpha",
            HTTP_X_NEXT_VERSION="",
        )
        assert response.status_code == 200
        assert envelope_of(response).zone_targets() == ["alpha"]

    def test_a_foreign_protocol_is_a_conflict(self) -> None:
        response = NextClient().get(
            "/zoned/",
            HTTP_X_NEXT_REQUEST="1",
            HTTP_X_NEXT_ZONE="alpha",
            HTTP_X_NEXT_PROTOCOL=str(PROTOCOL + 1),
        )
        assert response.status_code == 409
        assert response["Cache-Control"] == "private, no-store"

    @pytest.mark.parametrize(
        "asserted",
        [{"HTTP_X_NEXT_VERSION": "stale"}, {"HTTP_X_NEXT_PROTOCOL": str(PROTOCOL + 1)}],
        ids=["stale_version", "foreign_protocol"],
    )
    def test_the_conflict_names_the_version_of_the_server(
        self, asserted: dict[str, str]
    ) -> None:
        response = NextClient().get(
            "/zoned/", HTTP_X_NEXT_REQUEST="1", HTTP_X_NEXT_ZONE="alpha", **asserted
        )
        assert response.status_code == 409
        assert response["X-Next-Version"] == asset_version()
        assert "X-Next-Version" in response["Vary"]

    def test_the_server_protocol_renders(self) -> None:
        response = NextClient().get(
            "/zoned/",
            HTTP_X_NEXT_REQUEST="1",
            HTTP_X_NEXT_ZONE="alpha",
            HTTP_X_NEXT_PROTOCOL=str(PROTOCOL),
        )
        assert response.status_code == 200
        assert envelope_of(response).zone_targets() == ["alpha"]

    def test_matching_version_renders(self) -> None:
        client = NextClient()
        version = envelope_of(client.get_zones("/zoned/", "alpha")).version
        response = client.get_zones("/zoned/", "alpha", version=version)
        assert response.status_code == 200

    @pytest.mark.django_db()
    def test_stale_version_on_post_is_executed(self) -> None:
        client = NextClient(enforce_csrf_checks=False)
        response = client.post(
            "/zoned/",
            data={},
            HTTP_X_NEXT_REQUEST="1",
            HTTP_X_NEXT_ZONE="alpha",
            HTTP_X_NEXT_VERSION="stale",
        )
        assert response.status_code == 200
        assert envelope_of(response).zone_targets() == ["alpha"]


class TestZoneGetMergeIntent:
    """A merge header turns a zone GET into a server-authored merge patch."""

    def test_append_intent_yields_an_append_patch(self) -> None:
        response = NextClient().get_zones(
            "/zoned/", "alpha", HTTP_X_NEXT_MERGE="append"
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["append", "context"]
        assert envelope.zone_targets() == ["alpha"]

    @pytest.mark.parametrize(
        ("headers", "op", "html"),
        [
            pytest.param(
                {},
                "morph",
                '<div data-next-zone="closer" data-next-close="&quot;1&quot;">'
                "<p>closer hi</p></div>",
                id="morph",
            ),
            pytest.param(
                {"HTTP_X_NEXT_MERGE": "append"},
                "append",
                "<p>closer hi</p>",
                id="append",
            ),
            pytest.param(
                {"HTTP_X_NEXT_MERGE": "prepend"},
                "prepend",
                "<p>closer hi</p>",
                id="prepend",
            ),
        ],
    )
    def test_a_close_rides_the_wrapper_only_a_morph_carries(
        self, headers: dict[str, str], op: str, html: str
    ) -> None:
        response = NextClient().get_zones("/zoned/?done=1", "closer", **headers)
        [patch] = [patch for patch in envelope_of(response).ops if patch["op"] == op]
        assert patch["html"] == html

    def test_append_patch_carries_key_dedupe(self) -> None:
        response = NextClient().get_zones(
            "/zoned/", "alpha", HTTP_X_NEXT_MERGE="append"
        )
        assert envelope_of(response).ops[0]["dedupe"] == "key"

    def test_prepend_intent_yields_a_prepend_patch(self) -> None:
        response = NextClient().get_zones(
            "/zoned/", "alpha", HTTP_X_NEXT_MERGE="prepend"
        )
        assert envelope_of(response).op_verbs() == ["prepend", "context"]

    def test_unknown_merge_value_falls_back_to_morph(self) -> None:
        response = NextClient().get_zones("/zoned/", "alpha", HTTP_X_NEXT_MERGE="bogus")
        assert envelope_of(response).op_verbs() == ["morph", "context"]

    def test_merge_response_varies_on_merge_header(self) -> None:
        response = NextClient().get_zones(
            "/zoned/", "alpha", HTTP_X_NEXT_MERGE="append"
        )
        assert "X-Next-Merge" in response.get("Vary", "")


class TestFullRenderUnchanged:
    """Without the partial switch the page render stays byte-for-byte."""

    def test_full_render_keeps_zones_inline(self, client) -> None:
        response = client.get("/zoned/")
        assert response.status_code == 200
        assert response["Content-Type"] == "text/html; charset=utf-8"
        body = response.content
        assert b'data-next-zone="alpha"' in body
        assert b'data-next-zone="beta"' in body

    def test_full_render_paints_every_zone_and_stashes_the_skeleton(
        self, client
    ) -> None:
        body = client.get("/zoned/").content.decode()
        assert (
            '<div data-next-zone="later" data-next-reload="loading" '
            'data-next-delay="300"><p>later hi</p></div>'
            '<template data-next-loading="later"><p>loading hi</p>\n</template>'
        ) in body
        assert body.count("<template data-next-loading=") == 1

    def test_full_render_has_no_partial_headers(self, client) -> None:
        response = client.get("/zoned/")
        assert "X-Next-Version" not in response
        assert response["Content-Type"] != CONTENT_TYPE

    def test_partial_switch_without_zone_falls_through(self, client) -> None:
        response = client.get("/zoned/", HTTP_X_NEXT_REQUEST="1")
        assert response.status_code == 200
        assert response["Content-Type"] == "text/html; charset=utf-8"


class TestZonePatchMarks:
    """The active-link pass runs over the HTML each zone patch carries."""

    @pytest.mark.parametrize(
        ("merge", "failed", "op", "html"),
        [
            pytest.param(None, False, "morph", WRAPPED, id="morph"),
            pytest.param(MergeMode.APPEND, False, "append", BARE, id="append"),
            pytest.param(MergeMode.PREPEND, False, "prepend", BARE, id="prepend"),
            pytest.param(MergeMode.APPEND, True, "morph", WRAPPED, id="failed"),
        ],
    )
    def test_the_patched_html_is_marked(
        self, merge: MergeMode | None, *, failed: bool, op: str, html: str
    ) -> None:
        result = ZoneRenderResult(
            html={"nav": WRAPPED},
            bodies={"nav": BARE},
            collector=get_asset_manager().create_collector(),
            failed=failed,
        )
        token = html_finish.set(lambda text: f"[{text}]")
        try:
            envelope = _build_envelope(
                result,
                PartialIntent(merge=merge),
                "v1",
                RequestFactory().get("/"),
                served=None,
                url_kwargs={},
            )
        finally:
            html_finish.reset(token)
        [patch] = envelope.ops
        assert (patch.op, patch.html) == (op, f"[{html}]")
