import json
from collections.abc import Iterator
from pathlib import Path
from typing import ClassVar
from unittest import mock

import pytest
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.http import HttpRequest
from django.test import override_settings
from django.utils import translation
from django.utils.translation import gettext_lazy

from next.consent import UNDECIDED, Consent, ConsentBackend
from next.defer.manager import DeferManager
from next.defer.markers import Capacity, Delivery
from next.defer.policy import DefaultDeliveryPolicy, DeliveryDecision, open_streams
from next.pages import page
from next.pages.layouts import SLOT
from next.pages.loaders import LayoutTemplateLoader
from next.pages.signals import page_rendered
from next.partial.headers import VARY_HEADERS
from next.ports import PortSlot
from next.requests import PrefetchDepth, Purpose, purpose_of
from next.router import (
    CutKind,
    ZoneShed,
    navigation_rendered,
    router_clear,
    router_cleared,
    zone_shed,
)
from next.testing import (
    NextClient,
    capture_signals,
    declared_layouts,
    init_payload,
    override_next_settings,
)
from tests.support import routed, unified_view
from tests.support.hosts import DOWN
from tests.support.navigation import (
    declare,
    envelope_json,
    get_page,
    layouts_of,
    navigate,
    op_targets,
    write_layout_page,
)
from tests.support.streams import streaming


@pytest.fixture()
def browser(layout_pages: dict[str, Path], tmp_path: Path) -> Iterator[NextClient]:
    with routed(tmp_path / "pages", ROUTER={"ENABLED": True}):
        yield NextClient()


class LabelledConsent(ConsentBackend):
    """A project backend whose runtime entries hold a lazy text."""

    def read(self, request: HttpRequest) -> Consent:
        return UNDECIDED

    def client_config(self) -> dict[str, object]:
        return {"label": gettext_lazy("Yes")}


class ShedEverything(ZoneShed):
    """A project policy shedding every prefetch, noting what it was asked about."""

    seen: ClassVar[list[tuple[str, Path]]] = []

    def waited(self, request: HttpRequest, page_path: Path) -> float | None:
        self.seen.append((request.path, page_path))
        return 7.2


def _ids(browser: NextClient, path: str) -> list[str]:
    declared = declared_layouts(browser.get(path).content.decode())
    return [key.split(".")[0] for key in declared.split(",")]


def _failing(seen: list[int]):
    """Return a step that notes the open streams, then raises."""

    def fail(*args: object, **kwargs: object) -> None:
        seen.append(open_streams.open)
        raise RuntimeError(DOWN)

    return fail


@pytest.mark.usefixtures("router_on")
class TestDocument:
    """A document under the router carries enclosed slots and its layout chain."""

    def test_slots_are_sealed_and_listed(self, layout_pages: dict[str, Path]) -> None:
        response = get_page(layout_pages["a"], "/sec/a/")
        html = response.content.decode()
        layouts = layouts_of(response)
        assert len(layouts) == 2
        root, section = layouts
        assert len(root[1]) == 32
        assert len(section[1]) == 16
        assert root[2] == section[2]
        assert f"<!--{SLOT} {section[0]} {section[2]}--><h1>A</h1>" in html
        assert '"$router":{"routes":' in html

    def test_ids_and_digests_hold_across_renders(
        self, layout_pages: dict[str, Path]
    ) -> None:
        first = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        second = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        assert [entry[:2] for entry in first] == [entry[:2] for entry in second]
        assert first[0][2] != second[0][2]

    def test_a_fixed_chrome_takes_the_digest_its_source_gave(
        self, layout_pages: dict[str, Path]
    ) -> None:
        root = layouts_of(get_page(layout_pages["a"], "/sec/a/"))[0][0]
        fixed = {root: ("f" * 32, "f" * 16)}
        with mock.patch("next.views.plan.fixed_digests", return_value=fixed):
            layouts = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        assert layouts[0][1] == "f" * 32
        assert layouts[1][1] != "f" * 16

    def test_a_shared_chrome_digests_alike_on_two_pages(
        self, layout_pages: dict[str, Path]
    ) -> None:
        first = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        second = layouts_of(get_page(layout_pages["b"], "/sec/b/"))
        assert [entry[:2] for entry in first] == [entry[:2] for entry in second]

    def test_the_document_names_its_purpose(
        self, layout_pages: dict[str, Path]
    ) -> None:
        with capture_signals(page_rendered) as recorder:
            get_page(layout_pages["a"], "/sec/a/")
            get_page(layout_pages["a"], "/sec/a/", **{"Sec-Purpose": "prefetch"})
        purposes = [event.kwargs["purpose"] for event in recorder.events]
        assert purposes == [Purpose.DOCUMENT, Purpose.SPECULATION]

    def test_a_page_out_of_snapshots_says_so(
        self, layout_pages: dict[str, Path]
    ) -> None:
        assert (
            get_page(layout_pages["opted"], "/sec/opted/")["X-Next-Router"]
            == "no_snapshot"
        )


class TestRouterOff:
    """With the router off nothing of it reaches composition or a document."""

    def test_composition_and_document_carry_no_marker(
        self, layout_pages: dict[str, Path]
    ) -> None:
        composed = LayoutTemplateLoader().compose_body("<h1>A</h1>", layout_pages["a"])
        html = get_page(layout_pages["a"], "/sec/a/").content.decode()
        assert "next:slot" not in composed
        assert "<!--nx:" not in html
        assert "$router" not in html
        assert "$layouts" not in html

    def test_the_document_is_the_golden_one(
        self, layout_pages: dict[str, Path]
    ) -> None:
        html = get_page(layout_pages["b"], "/sec/b/").content.decode()
        start = html.index("<body>")
        body = html[start : html.index("<script")]
        assert body == (
            '<body><header><div data-next-zone="flash"><p>none</p></div></header>'
            "<section><h2>Section same</h2><h1>B</h1></section>"
        )

    def test_a_navigation_header_is_answered_as_a_page(
        self, layout_pages: dict[str, Path], rf
    ) -> None:
        request = rf.get(
            "/sec/b/", headers={"X-Next-Request": "1", "X-Next-Navigate": "1"}
        )
        response = unified_view(page, layout_pages["b"])(request)
        assert response["Content-Type"].startswith("text/html")
        assert purpose_of(request) is Purpose.DOCUMENT


@pytest.mark.usefixtures("router_on")
class TestCut:
    """A navigation keeps the deepest layout whose id and digest match."""

    def test_the_deepest_shared_layout_is_kept(self, browser: NextClient) -> None:
        root, section = _ids(browser, "/sec/a/")
        navigation = browser.navigate("/sec/b/", origin="/sec/a/")
        assert navigation.kind is CutKind.SLOT
        assert navigation.kept == (root, section)
        assert navigation.diverged is None
        assert navigation.envelope is not None
        assert navigation.envelope.targets()[0] == {"slot": section}
        assert navigation.envelope.zone_targets() == ["flash"]
        assert navigation.envelope.ops[0]["html"] == "<h1>B</h1>"

    def test_a_partial_match_keeps_the_root(self, browser: NextClient) -> None:
        root, _section = _ids(browser, "/sec/a/")
        navigation = browser.navigate("/other/", origin="/sec/a/")
        assert navigation.kind is CutKind.SLOT
        assert navigation.kept == (root,)
        assert navigation.envelope is not None
        assert navigation.envelope.targets()[0] == {"slot": root}

    def test_a_differing_root_body_morphs_the_body(
        self, layout_pages: dict[str, Path]
    ) -> None:
        root, section = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        declared = f"{root[0]}.{root[1][:16]}{'0' * 16}"
        response = navigate(layout_pages["b"], layouts=declared)
        assert op_targets(response)[0] == ("morph", {"body": True})
        assert len(envelope_json(response)["layouts"]) == 2
        assert section[0] in json.dumps(envelope_json(response)["layouts"])

    def test_a_differing_head_loads_hard(self, layout_pages: dict[str, Path]) -> None:
        root, _section = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        response = navigate(layout_pages["b"], layouts=f"{root[0]}.{'0' * 32}")
        assert op_targets(response) == [("visit", None)]
        assert envelope_json(response)["root"] == root[0]

    @pytest.mark.parametrize(
        "layouts",
        [
            pytest.param("garbage", id="garbage"),
            pytest.param(",".join([f"{'a' * 16}.{'b' * 16}"] * 40), id="oversize"),
            pytest.param("x" * 2000, id="over-one-kilobyte"),
        ],
    )
    def test_an_unreadable_declaration_morphs_the_body(
        self, layout_pages: dict[str, Path], layouts: str
    ) -> None:
        assert op_targets(navigate(layout_pages["b"], layouts=layouts))[0] == (
            "morph",
            {"body": True},
        )

    def test_a_forged_id_loads_hard(self, layout_pages: dict[str, Path]) -> None:
        response = navigate(layout_pages["b"], layouts=f"{'1' * 16}.{'2' * 16}")
        assert op_targets(response) == [("visit", None)]

    def test_a_wrong_digest_never_keeps_the_layout(
        self, layout_pages: dict[str, Path]
    ) -> None:
        root, section = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        declared = f"{root[0]}.{root[1]},{section[0]}.{'f' * 16}"
        assert op_targets(navigate(layout_pages["b"], layouts=declared))[0] == (
            "morph",
            {"slot": root[0]},
        )

    def test_a_look_alike_comment_in_content_moves_nothing(
        self, layout_pages: dict[str, Path], tmp_path: Path
    ) -> None:
        root, section = layouts_of(get_page(layout_pages["a"], "/sec/a/"))
        forged = f"<!--{SLOT} {section[0]} deadbeef--><h1>forged</h1>"
        tricked = write_layout_page(tmp_path / "pages" / "sec" / "forged", forged)
        response = navigate(tricked, "/sec/forged/", declare([root, section]))
        envelope = envelope_json(response)
        assert envelope["ops"][0]["target"] == {"slot": section[0]}
        assert envelope["ops"][0]["html"] == forged


@pytest.mark.usefixtures("router_on")
class TestEnvelope:
    """The navigation envelope carries every field the client applies."""

    def test_the_fields(self, layout_pages: dict[str, Path]) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        response = navigate(layout_pages["b"], layouts=declared)
        envelope = envelope_json(response)
        ops = {op["op"]: op for op in envelope["ops"]}
        assert ops["url"] == {"op": "url", "action": "push", "href": "/sec/b/"}
        assert set(ops["meta"]) == {"op", "title", "description", "canonical", "robots"}
        assert ops["context"]["replace"] is True
        assert [entry[2] for entry in envelope["layouts"]] == [None, None]
        assert envelope["root"] == declared.split(".")[0]
        assert {"nonce", "scripts", "consent", "shared"} <= set(envelope)
        assert envelope["shared"] is False
        assert response["Cache-Control"] == "private, no-store"
        varied = {name.strip() for name in response["Vary"].split(",")}
        assert set(VARY_HEADERS) <= varied

    def test_the_consent_config_matches_the_one_of_a_document(
        self, browser: NextClient
    ) -> None:
        with (
            override_next_settings(CONSENT={"BACKEND": f"{__name__}.LabelledConsent"}),
            translation.override("de"),
        ):
            document = init_payload(browser.get("/sec/b/").content.decode())
            envelope = browser.navigate("/sec/b/", origin="/sec/a/").envelope
        assert document["$consent"]["label"] == "Ja"
        assert envelope.data["consent"] == document["$consent"]

    def test_the_same_url_replaces_the_entry(self, browser: NextClient) -> None:
        navigation = browser.navigate("/sec/b/", origin="/sec/b/")
        assert navigation.envelope is not None
        url = next(op for op in navigation.envelope.ops if op["op"] == "url")
        assert url["action"] == "replace"

    def test_the_navigation_is_announced(self, layout_pages: dict[str, Path]) -> None:
        with capture_signals(navigation_rendered, page_rendered) as recorder:
            navigate(layout_pages["b"], layouts="garbage")
        kinds = {event.signal: event.kwargs for event in recorder.events}
        assert kinds[navigation_rendered]["cut"] == "body"
        assert kinds[navigation_rendered]["streamed"] is False
        assert kinds[page_rendered]["purpose"] is Purpose.NAVIGATE


@pytest.mark.usefixtures("router_on")
class TestGate:
    """What a navigation is answered before any render."""

    def test_another_site_is_refused(self, layout_pages: dict[str, Path]) -> None:
        response = navigate(layout_pages["b"], **{"Sec-Fetch-Site": "cross-site"})
        assert response.status_code == 403
        assert response["Cache-Control"] == "private, no-store"

    def test_a_stale_version_conflicts(self, layout_pages: dict[str, Path]) -> None:
        assert (
            navigate(layout_pages["b"], **{"X-Next-Version": "stale"}).status_code
            == 409
        )

    @pytest.mark.parametrize("depth", ["1", "full"])
    def test_a_page_refusing_prefetch(
        self, layout_pages: dict[str, Path], depth: str
    ) -> None:
        response = navigate(
            layout_pages["opted"], "/sec/opted/", **{"X-Next-Prefetch": depth}
        )
        assert response.status_code == 204

    def test_a_lagging_pool_sheds_a_full_prefetch(
        self, layout_pages: dict[str, Path]
    ) -> None:
        lag = Capacity(4, 4, 9, 2.2)
        with mock.patch.object(DeferManager, "capacity", return_value=lag):
            response = navigate(layout_pages["b"], **{"X-Next-Prefetch": "full"})
        assert response.status_code == 429
        assert response["Retry-After"] == "3"

    def test_a_page_out_of_navigations_loads_hard(
        self, layout_pages: dict[str, Path]
    ) -> None:
        assert op_targets(navigate(layout_pages["hard"], "/sec/hard/")) == [
            ("visit", None)
        ]

    def test_a_lagging_pool_sheds_a_prefetch(
        self, layout_pages: dict[str, Path]
    ) -> None:
        lag = Capacity(4, 4, 9, 2.2)
        with (
            mock.patch.object(DeferManager, "capacity", return_value=lag),
            capture_signals(zone_shed) as recorder,
        ):
            response = navigate(layout_pages["b"], **{"X-Next-Prefetch": "1"})
        assert response.status_code == 429
        assert response["Retry-After"] == "3"
        (event,) = recorder.events
        assert event.kwargs["waited_ms"] == pytest.approx(2200)

    def test_a_shed_needs_no_listener(self, layout_pages: dict[str, Path]) -> None:
        lag = Capacity(4, 4, 9, 0.5)
        with mock.patch.object(DeferManager, "capacity", return_value=lag):
            response = navigate(layout_pages["b"], **{"X-Next-Prefetch": "1"})
        assert response["Retry-After"] == "1"

    def test_without_the_boundary_feature_a_prefetch_is_never_shed(
        self, layout_pages: dict[str, Path]
    ) -> None:
        lag = Capacity(4, 4, 9, 2.2)
        unbound: PortSlot[object] = PortSlot("server load port")
        with (
            mock.patch.object(DeferManager, "capacity", return_value=lag),
            mock.patch("next.ports.server_load_slot", unbound),
        ):
            response = navigate(
                layout_pages["b"], layouts="", **{"X-Next-Prefetch": "1"}
            )
        assert response.status_code == 200

    def test_a_project_policy_decides_the_shed(
        self, layout_pages: dict[str, Path]
    ) -> None:
        ShedEverything.seen.clear()
        policy = f"{__name__}.ShedEverything"
        with override_next_settings(ROUTER={"ENABLED": True, "SHED": policy}):
            response = navigate(layout_pages["b"], **{"X-Next-Prefetch": "1"})
        assert response.status_code == 429
        assert response["Retry-After"] == "8"
        assert ShedEverything.seen == [("/sec/b/", layout_pages["b"])]

    def test_a_quiet_pool_renders_the_prefetch(
        self, layout_pages: dict[str, Path]
    ) -> None:
        quiet = Capacity(4, 0, 0, 0.0)
        with mock.patch.object(DeferManager, "capacity", return_value=quiet):
            response = navigate(
                layout_pages["b"], layouts="", **{"X-Next-Prefetch": "1"}
            )
        assert response.status_code == 200

    def test_a_visit_drops_the_stream(self, layout_pages: dict[str, Path]) -> None:
        with streaming():
            response = navigate(
                layout_pages["slow"], "/sec/slow/", "", Accept="text/event-stream"
            )
        assert op_targets(response) == [("visit", None)]


@pytest.mark.usefixtures("router_on")
class TestDeferred:
    """A prefetch answers the shell, a navigation streams its envelope first."""

    def test_a_prefetch_answers_the_loading_content(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with capture_signals(page_rendered) as recorder:
            response = navigate(
                layout_pages["slow"], "/sec/slow/", declared, **{"X-Next-Prefetch": "1"}
            )
        assert response.status_code == 200
        assert "<p>loading</p>" in response.content.decode()
        assert "late" not in envelope_json(response)["ops"][0]["html"]
        assert "complete" not in envelope_json(response)
        (event,) = recorder.events
        assert event.kwargs["purpose"] is Purpose.PREFETCH
        assert event.kwargs["depth"] is PrefetchDepth.SHELL

    def test_a_full_prefetch_runs_the_jobs_and_is_complete(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with capture_signals(page_rendered, navigation_rendered) as recorder:
            response = navigate(
                layout_pages["slow"],
                "/sec/slow/",
                declared,
                **{"X-Next-Prefetch": "full"},
            )
        assert response.status_code == 200
        assert "<p>loading</p>" not in response.content.decode()
        assert "<h1>" in envelope_json(response)["ops"][0]["html"]
        assert envelope_json(response)["complete"] is True
        assert response["Cache-Control"] == "private, no-store"
        for signal in (page_rendered, navigation_rendered):
            (event,) = [e for e in recorder.events if e.signal is signal]
            assert event.kwargs["purpose"] is Purpose.PREFETCH
            assert event.kwargs["depth"] is PrefetchDepth.FULL

    def test_a_full_prefetch_answered_by_head_is_not_complete(
        self, layout_pages: dict[str, Path], rf
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        headers = {
            "X-Next-Request": "1",
            "X-Next-Navigate": "1",
            "X-Next-Layouts": declared,
            "X-Next-Prefetch": "full",
            "Sec-Fetch-Site": "same-origin",
        }
        response = unified_view(page, layout_pages["slow"])(
            rf.head("/sec/slow/", headers=headers)
        )
        assert "<p>loading</p>" in envelope_json(response)["ops"][0]["html"]
        assert "complete" not in envelope_json(response)

    @pytest.mark.parametrize("delivery", [Delivery.SHELL, Delivery.PREFETCH])
    def test_a_full_prefetch_a_policy_shells_is_not_complete(
        self, layout_pages: dict[str, Path], delivery: Delivery
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        shelled = DeliveryDecision(delivery, "custom")
        with mock.patch.object(DefaultDeliveryPolicy, "delivery", return_value=shelled):
            response = navigate(
                layout_pages["slow"],
                "/sec/slow/",
                declared,
                **{"X-Next-Prefetch": "full"},
            )
        assert "<p>loading</p>" in envelope_json(response)["ops"][0]["html"]
        assert "complete" not in envelope_json(response)

    def test_a_shell_prefetch_a_policy_runs_inline_is_complete(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        inline = DeliveryDecision(Delivery.INLINE, "custom")
        with mock.patch.object(DefaultDeliveryPolicy, "delivery", return_value=inline):
            response = navigate(
                layout_pages["slow"], "/sec/slow/", declared, **{"X-Next-Prefetch": "1"}
            )
        assert "<p>loading</p>" not in envelope_json(response)["ops"][0]["html"]
        assert envelope_json(response)["complete"] is True

    def test_a_full_prefetch_streams_when_the_transport_can(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with streaming():
            response = navigate(
                layout_pages["slow"],
                "/sec/slow/",
                declared,
                Accept="text/event-stream",
                **{"X-Next-Prefetch": "full"},
            )
            body = b"".join(response.streaming_content).decode()
        assert response["Content-Type"].startswith("text/event-stream")
        hello, first, *rest = body.split("\n\n")
        assert hello.startswith("event: hello")
        assert "<p>loading</p>" in first
        assert '"complete":true' in first
        assert any("event: end" in frame for frame in rest)

    def test_a_shell_prefetch_never_streams(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with streaming():
            response = navigate(
                layout_pages["slow"],
                "/sec/slow/",
                declared,
                Accept="text/event-stream",
                **{"X-Next-Prefetch": "1"},
            )
        assert not response.streaming
        assert "complete" not in envelope_json(response)

    def test_a_navigation_carries_no_depth(self, layout_pages: dict[str, Path]) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with capture_signals(page_rendered, navigation_rendered) as recorder:
            navigate(layout_pages["b"], "/sec/b/", declared)
        assert {e.kwargs["depth"] for e in recorder.events} == {None}
        assert {e.kwargs["purpose"] for e in recorder.events} == {Purpose.NAVIGATE}

    def test_a_full_prefetch_without_a_boundary_is_complete(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        response = navigate(
            layout_pages["b"], "/sec/b/", declared, **{"X-Next-Prefetch": "full"}
        )
        assert envelope_json(response)["complete"] is True

    def test_a_prefetch_that_skipped_no_job_is_complete(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        prefetched = navigate(
            layout_pages["b"], "/sec/b/", declared, **{"X-Next-Prefetch": "1"}
        )
        navigated = navigate(layout_pages["b"], "/sec/b/", declared)
        assert envelope_json(prefetched)["complete"] is True
        assert op_targets(prefetched) == op_targets(navigated)
        assert "complete" not in envelope_json(navigated)
        assert prefetched["Cache-Control"] == "private, no-store"

    def test_a_navigation_streams_after_its_envelope(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        with streaming():
            response = navigate(
                layout_pages["slow"], "/sec/slow/", declared, Accept="text/event-stream"
            )
            body = b"".join(response.streaming_content).decode()
        assert response["Content-Type"].startswith("text/event-stream")
        hello, first, *rest = body.split("\n\n")
        assert hello.startswith("event: hello")
        assert first.startswith("event: patch")
        assert '"layouts"' in first
        assert "<p>loading</p>" in first
        assert any("event: end" in frame for frame in rest)

    def test_a_navigation_stream_failing_after_its_render_frees_its_slot(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        before = open_streams.open
        seen: list[int] = []
        with (
            streaming(),
            mock.patch("next.router.navigation.announce", side_effect=_failing(seen)),
            pytest.raises(RuntimeError, match=DOWN) as raised,
        ):
            navigate(
                layout_pages["slow"], "/sec/slow/", declared, Accept="text/event-stream"
            )
        assert raised.tb is not None
        assert seen == [before + 1]
        assert open_streams.open == before

    def test_an_envelope_failing_before_the_stream_frees_its_slot(
        self, layout_pages: dict[str, Path]
    ) -> None:
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        before = open_streams.open
        seen: list[int] = []
        with (
            streaming(),
            mock.patch(
                "next.router.lifecycle.navigation_envelope", side_effect=_failing(seen)
            ),
            pytest.raises(RuntimeError, match=DOWN) as raised,
        ):
            navigate(
                layout_pages["slow"], "/sec/slow/", declared, Accept="text/event-stream"
            )
        assert raised.tb is not None
        assert seen == [before + 1]
        assert open_streams.open == before


@pytest.mark.usefixtures("router_on")
class TestRedirects:
    """A redirect a navigation meets goes to the client's own fetch."""

    def test_a_render_redirect_passes_through(self, tmp_path: Path) -> None:
        directory = tmp_path / "moved"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.shortcuts import redirect\n"
            "def render():\n"
            "    return redirect('/elsewhere/')\n"
        )
        response = navigate(page_file, "/moved/")
        assert response.status_code == 302
        assert response["Location"] == "/elsewhere/"
        assert response["Cache-Control"] == "private, no-store"
        varied = {name.strip() for name in response["Vary"].split(",")}
        assert set(VARY_HEADERS) <= varied

    @pytest.mark.parametrize(
        ("call", "router"),
        [
            pytest.param("router_clear(request, 'logout')", "clear", id="clear"),
            pytest.param("rotate_token(request)", None, id="csrf"),
        ],
    )
    def test_a_redirect_the_client_must_see_rides_a_visit(
        self, tmp_path: Path, call: str, router: str | None
    ) -> None:
        directory = tmp_path / "out"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.http import HttpRequest\n"
            "from django.middleware.csrf import rotate_token\n"
            "from django.shortcuts import redirect\n"
            "from next.router import router_clear\n"
            "def render(request: HttpRequest):\n"
            f"    {call}\n"
            "    return redirect('/elsewhere/')\n"
        )
        response = navigate(page_file, "/out/")
        assert response.status_code == 200
        assert envelope_json(response)["ops"] == [
            {"op": "visit", "href": "/elsewhere/"}
        ]
        assert response.get("X-Next-Router") == router

    def test_another_render_response_loads_hard(self, tmp_path: Path) -> None:
        directory = tmp_path / "raw"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from django.http import HttpResponse\n"
            "def render():\n"
            "    return HttpResponse('raw')\n"
        )
        assert op_targets(navigate(page_file, "/raw/")) == [("visit", None)]

    def test_a_refusal_after_a_logout_rides_a_visit(self, tmp_path: Path, rf) -> None:
        directory = tmp_path / "gone"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from next.pages import page\n"
            "page.login_required()\n"
            "template = '<p>secret</p>'\n"
        )
        request = rf.get(
            "/gone/",
            headers={
                "X-Next-Request": "1",
                "X-Next-Navigate": "1",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        router_clear(request, "logout")
        response = unified_view(page, page_file)(request)
        (visit,) = envelope_json(response)["ops"]
        assert visit["op"] == "visit"
        assert visit["href"].startswith("/accounts/login/?next=")
        assert response["X-Next-Router"] == "clear"

    def test_a_refusal_passes_through(self, tmp_path: Path) -> None:
        directory = tmp_path / "private"
        directory.mkdir()
        page_file = directory / "page.py"
        page_file.write_text(
            "from next.pages import page\n"
            "page.login_required()\n"
            "template = '<p>secret</p>'\n"
        )
        response = navigate(page_file, "/private/")
        assert response.status_code == 302
        assert response["Cache-Control"] == "private, no-store"


@pytest.mark.usefixtures("router_on")
class TestClear:
    """Login, logout and `router_clear` send `X-Next-Router: clear`."""

    def test_login_and_logout(self, layout_pages: dict[str, Path], rf) -> None:
        user = mock.Mock(last_login=None)
        with capture_signals(router_cleared) as recorder:
            request = rf.get("/sec/a/")
            user_logged_in.send(sender=type(user), request=request, user=user)
            login = unified_view(page, layout_pages["a"])(request)
            request = rf.get("/sec/a/")
            user_logged_out.send(sender=type(user), request=request, user=user)
            logout = unified_view(page, layout_pages["a"])(request)
        assert login["X-Next-Router"] == "clear"
        assert logout["X-Next-Router"] == "clear"
        assert [event.kwargs["reason"] for event in recorder.events] == [
            "login",
            "logout",
        ]

    def test_a_plain_document_sends_no_directive(
        self, layout_pages: dict[str, Path]
    ) -> None:
        assert not get_page(layout_pages["a"], "/sec/a/").has_header("X-Next-Router")


@pytest.mark.usefixtures("router_on")
class TestScripts:
    """A swap that would drop a script the page runs sends the client to load it."""

    def _scripted(self, tmp_path: Path, body: str, source: str = "") -> Path:
        directory = tmp_path / "pages" / "sec" / "scripted"
        return write_layout_page(directory, body, source)

    def _navigate(self, layout_pages: dict[str, Path], page_file: Path):
        declared = declare(layouts_of(get_page(layout_pages["a"], "/sec/a/")))
        return navigate(page_file, "/sec/scripted/", declared)

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param("<h1>s</h1><script>run()</script>", id="inline"),
            pytest.param('<script src="/static/w.js"></script>', id="src"),
            pytest.param('<script type="module">run()</script>', id="module"),
        ],
    )
    def test_a_dropped_script_loads_hard(
        self, layout_pages: dict[str, Path], tmp_path: Path, body: str
    ) -> None:
        response = self._navigate(layout_pages, self._scripted(tmp_path, body))
        assert op_targets(response) == [("visit", None)]
        assert "dropped" not in envelope_json(response)

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param('<script type="application/json">{}</script>', id="data"),
            pytest.param("<template><script>run()</script></template>", id="template"),
            pytest.param("<noscript><script>run()</script></noscript>", id="noscript"),
        ],
    )
    def test_a_script_no_load_runs_keeps_the_swap(
        self, layout_pages: dict[str, Path], tmp_path: Path, body: str
    ) -> None:
        response = self._navigate(layout_pages, self._scripted(tmp_path, body))
        assert op_targets(response)[0][0] == "morph"

    def test_debug_names_the_script_and_its_template(
        self, layout_pages: dict[str, Path], tmp_path: Path
    ) -> None:
        page_file = self._scripted(tmp_path, '<h1>s</h1><script src="/w.js"></script>')
        with override_settings(DEBUG=True):
            response = self._navigate(layout_pages, page_file)
        assert envelope_json(response)["dropped"] == {
            "script": '<script src="/w.js">',
            "template": str(page_file.parent / "template.djx"),
        }
        assert response["X-Next-Navigate"] == "visit script"

    def test_debug_names_no_template_for_a_script_none_holds(
        self, layout_pages: dict[str, Path], tmp_path: Path
    ) -> None:
        source = (
            "@context('widget')\ndef widget():\n    return '<script>w()</script>'\n"
        )
        page_file = self._scripted(tmp_path, "<h1>s</h1>{{ widget|safe }}", source)
        with override_settings(DEBUG=True):
            response = self._navigate(layout_pages, page_file)
        assert envelope_json(response)["dropped"] == {
            "script": "<script>",
            "template": None,
        }
