import re
from io import StringIO

import pytest
from config.storages import MANIFEST_STORAGES
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import transaction
from django.http import HttpResponseRedirect
from django.test import override_settings
from obs import metrics
from obs.cdn import BABEL, CHART_JS, REACT, REACT_DOM, SHA384
from obs.exporter import RENDER_REASONS, RENDERS_BY_PURPOSE, render_labels, seed_series
from obs.forms import AutoRefreshForm
from obs.metrics import PREFIX, CounterLostError
from obs.models import MetricSnapshot
from prometheus_client import REGISTRY

from next.assets import default_kinds, get_asset_manager
from next.assets.signals import (
    asset_backend_loaded,
    asset_registered,
    collector_finalized,
    html_injected,
)
from next.boundaries import ErrorKind
from next.components.signals import (
    component_backend_loaded,
    component_registered,
    component_rendered,
    components_registered,
)
from next.conf import next_framework_settings
from next.conf.signals import settings_reloaded
from next.deps import RegisteredParameterProvider
from next.deps.signals import provider_registered
from next.forms.signals import (
    action_dispatched,
    action_hook_failed,
    action_refused,
    action_registered,
    form_backend_loaded,
    form_validation_failed,
    wizard_backend_loaded,
)
from next.pages.signals import context_registered, page_rendered, template_loaded
from next.partial.signals import partial_backend_loaded
from next.requests import PrefetchDepth, Purpose
from next.router import CutKind
from next.server import iter_all_autoreload_watch_specs
from next.server.signals import watch_specs_ready
from next.testing import (
    SignalRecorder,
    assert_metadata,
    boundary_errors,
    envelope_of,
    find_anchor,
    find_form,
    hidden_fields,
    init_payload,
)
from next.urls.signals import page_backend_loaded, route_registered, routes_reloaded


GROUP_SAMPLES: dict[str, list] = {
    "conf": [settings_reloaded],
    "deps": [provider_registered],
    "pages": [template_loaded, context_registered, page_rendered],
    "urls": [route_registered, routes_reloaded],
    "components": [component_registered, components_registered, component_rendered],
    "forms": [
        action_registered,
        action_dispatched,
        form_validation_failed,
        action_refused,
        action_hook_failed,
    ],
    "assets": [asset_registered, collector_finalized, html_injected],
    "server": [watch_specs_ready],
    "backends": [
        component_backend_loaded,
        form_backend_loaded,
        partial_backend_loaded,
        page_backend_loaded,
        asset_backend_loaded,
        wizard_backend_loaded,
    ],
}


pytestmark = pytest.mark.django_db


CHART_JS_TAG = (
    f'<script src="{CHART_JS}" integrity="sha384-{SHA384[CHART_JS]}" '
    'crossorigin="anonymous"></script>'
)

HASHED_CHART_THEME = re.compile(r"/static/dashboards/js/chart_theme\.[0-9a-f]+\.js")
HASHED_RENDER_CHART = re.compile(
    r"/static/next/components/obs/pages/render_chart\.[0-9a-f]+\.js"
)


@pytest.fixture()
def manifest_storage(tmp_path):
    with override_settings(
        STATIC_ROOT=tmp_path / "collected", STORAGES=MANIFEST_STORAGES
    ):
        call_command("collectstatic", interactive=False, verbosity=0)
        yield tmp_path / "collected"


DASHBOARD_PATHS: tuple[str, ...] = (
    "/",
    "/stats/",
    "/stats/?window=1m",
    "/stats/pages/",
    "/stats/components/",
    "/stats/forms/",
    "/stats/assets/",
)


_ZONE_ATTR = re.compile(r'data-next-zone="([^"]+)"')
_POLL = re.compile(r'data-next-poll="([^"]*)"')
_PRESSED = re.compile(r'value="([^"]+)"\s+aria-pressed="true"')
TOTALS_ZONE = "overview-totals"
REFRESH_ZONE = "overview-refresh"
REFRESH_ORIGIN = "/?refresh=30s&window=1h"


def _walk_dashboard(next_client) -> None:
    """Hit every observability page so receivers accumulate counters."""
    for url in DASHBOARD_PATHS:
        response = next_client.get(url)
        assert response.status_code == 200


@pytest.fixture()
def apply_window(next_client):
    """Submit the window filter as a partial aimed at the live totals zone."""

    def apply(window: str):
        return next_client.post_action(
            "window_filter_form",
            {"window": window},
            origin="/stats/",
            partial="live-totals",
        )

    return apply


@pytest.fixture()
def choose_refresh(next_client):
    def choose(refresh: str, *, partial: bool = True):
        return next_client.post_action(
            "auto_refresh_form",
            {"refresh": refresh},
            origin=REFRESH_ORIGIN,
            partial=partial,
        )

    return choose


def _zone_html(next_client, url: str, zone: str) -> str:
    return envelope_of(next_client.get_zones(url, zone)).html_for_zone(zone)


class TestOverview:
    """Overview page exposes headline counters that match metric reads."""

    def test_overview_renders_with_zero_counters(self, next_client) -> None:
        response = next_client.get("/")
        assert response.status_code == 200
        assert b"Pages rendered" in response.content
        assert b"Components rendered" in response.content
        assert b"Actions dispatched" in response.content

    def test_overview_counters_advance_after_warmup(self, next_client) -> None:
        next_client.get("/stats/")
        next_client.get("/stats/pages/")
        response = next_client.get("/")
        body = response.content.decode()
        assert "Pages rendered" in body
        assert metrics.total_for_kind("pages.rendered") >= 2


class TestStatsTreeRendersEachSubpage:
    """Every nested stats sub-page renders 200 and shows its title."""

    @pytest.mark.parametrize(
        ("url", "needle"),
        [
            ("/stats/", "Render distribution"),
            ("/stats/pages/", "Per-page render counts"),
            ("/stats/components/", "Per-component render counts"),
            ("/stats/forms/", "Form actions"),
            ("/stats/assets/", "Asset pipeline"),
        ],
        ids=(
            "live_distribution",
            "per_page_counts",
            "per_component_counts",
            "form_actions",
            "asset_pipeline",
        ),
    )
    def test_subpage(self, next_client, url, needle) -> None:
        response = next_client.get(url)
        assert response.status_code == 200
        assert needle.encode() in response.content


class TestNavMarks:
    """The header nav and the stats tabs are marked for the page on screen."""

    def test_the_visited_tab_is_the_current_page(self, next_client) -> None:
        body = next_client.get("/stats/pages/").content.decode()
        assert 'aria-current="page"' in find_anchor(
            body, href="/stats/pages/", text="Pages"
        )
        assert 'data-next-current="ancestor"' in find_anchor(
            body, href="/stats/", text="Live"
        )
        assert "data-next-current" not in find_anchor(
            body, href="/stats/forms/", text="Forms"
        )

    def test_the_header_marks_the_section_and_spares_home(self, next_client) -> None:
        body = next_client.get("/stats/pages/").content.decode()
        assert 'data-next-current="ancestor"' in find_anchor(
            body, href="/stats/", text="Stats"
        )
        assert "data-next-current" not in find_anchor(body, href="/", text="Overview")


class TestLiveStatsSerializerOverride:
    """The override on `live_stats` wraps the payload in a versioned envelope.

    Sibling keys `render_rates` and `totals_chart` stay flat, proving per-key control.
    """

    def test_live_stats_carries_envelope(self, next_client) -> None:
        response = next_client.get("/stats/")
        body = response.content.decode()
        assert '"live_stats":{"v":1,"data":{' in body

    def test_render_rates_stays_flat_through_global_serializer(
        self, next_client
    ) -> None:
        """`render_chart` declares no `serializer=`, so its key lands flat."""
        response = next_client.get("/stats/")
        body = response.content.decode()
        assert '"render_rates":{' in body
        assert '"render_rates":{"v":1' not in body

    def test_overview_totals_chart_carries_envelope(self, next_client) -> None:
        response = next_client.get("/")
        body = response.content.decode()
        assert '"totals_chart":{"v":1,"data":{' in body

    @pytest.mark.parametrize(
        "path",
        ["/stats/", "/stats/pages/", "/stats/assets/"],
        ids=["declaring-page", "pages-tab", "assets-tab"],
    )
    def test_window_querystring_propagates_to_inherit_context(
        self, next_client, path: str
    ) -> None:
        body = next_client.get(f"{path}?window=1h").content.decode()
        assert "Window: 1h" in body


class TestWindowFilters:
    """`?window=...` actually narrows the aggregation through bucket reads."""

    BASE = "2026-05-08T12:00:00+00:00"

    def test_only_recent_buckets_count_under_one_minute_window(
        self, next_client, frozen_now
    ) -> None:
        """A bucket 30 minutes old falls outside the one-minute read window."""
        with frozen_now(self.BASE) as traveller:
            metrics.incr("pages.rendered", "/old", by=99)
            traveller.move_to("2026-05-08T12:30:00+00:00")
            metrics.incr("pages.rendered", "/recent", by=2)
            response = next_client.get("/stats/?window=1m")
            body = response.content.decode()
            payload = init_payload(body)
            assert payload["live_stats"]["data"]["window"] == "1m"
            assert payload["render_rates"]["window"] == "1m"
            recent = metrics.read_window("pages.rendered", minutes=1)
            assert "/old" not in recent
            assert recent.get("/recent", 0) >= 2

    def test_wider_window_reaches_older_buckets(self, next_client, frozen_now) -> None:
        with frozen_now(self.BASE) as traveller:
            metrics.incr("pages.rendered", "/old", by=99)
            traveller.move_to("2026-05-08T12:30:00+00:00")
            next_client.get("/stats/?window=1h")
            wide = metrics.read_window("pages.rendered", minutes=60)
            assert wide["/old"] == 99


class TestJsxAssetPipeline:
    """`.jsx` files are emitted as `<script type="text/babel">` tags."""

    def test_overview_emits_babel_script_tag(self, next_client) -> None:
        response = next_client.get("/")
        body = response.content.decode()
        assert '<script type="text/babel"' in body
        assert "sparkline" in body

    def test_overview_loads_react_and_babel_cdn_scripts(self, next_client) -> None:
        response = next_client.get("/")
        body = response.content.decode()
        for url in (REACT, REACT_DOM, BABEL):
            pinned = f'<script src="{url}" integrity="sha384-{SHA384[url]}" '
            assert f'{pinned}crossorigin="anonymous"></script>' in body
        assert "@18.3.1/" in REACT
        assert "@18.3.1/" in REACT_DOM
        assert "@7.29.17/" in BABEL

    def test_every_vendor_script_is_pinned_to_a_version_and_a_hash(self) -> None:
        assert set(SHA384) == {REACT, REACT_DOM, BABEL, CHART_JS}
        for url, digest in SHA384.items():
            assert re.search(r"@\d+\.\d+\.\d+/", url)
            assert re.fullmatch(r"[A-Za-z0-9+/]{64}", digest)

    def test_stats_keeps_chart_js_on_regular_script_path(self, next_client) -> None:
        response = next_client.get("/stats/")
        body = response.content.decode()
        assert CHART_JS_TAG in body
        assert body.index(CHART_JS) < body.index(
            "/static/next/components/obs/pages/render_chart.js"
        )


class TestStaticNameResolution:
    """A page `scripts` list mixes staticfiles names with ready vendor URLs."""

    def test_name_resolves_through_staticfiles(self, next_client) -> None:
        body = next_client.get("/stats/").content.decode()
        assert '<script src="/static/dashboards/js/chart_theme.js">' in body

    def test_vendor_url_is_left_alone(self, next_client) -> None:
        body = next_client.get("/stats/").content.decode()
        assert CHART_JS_TAG in body

    def test_theme_lands_between_the_vendor_url_and_the_widget_file(
        self, next_client
    ) -> None:
        body = next_client.get("/stats/").content.decode()
        assert (
            body.index(CHART_JS)
            < body.index("/static/dashboards/js/chart_theme.js")
            < body.index("/static/next/components/obs/pages/render_chart.js")
        )


class TestManifestStorage:
    """The `OBS_STATIC_MANIFEST=1` profile hashes every name through the manifest."""

    def test_page_script_name_carries_a_content_hash(
        self, next_client, manifest_storage
    ) -> None:
        body = next_client.get("/stats/").content.decode()
        assert HASHED_CHART_THEME.search(body) is not None
        assert '"/static/dashboards/js/chart_theme.js"' not in body

    def test_vendor_url_in_the_same_list_stays_unhashed(
        self, next_client, manifest_storage
    ) -> None:
        body = next_client.get("/stats/").content.decode()
        assert CHART_JS_TAG in body

    def test_colocated_widget_file_is_hashed_too(
        self, next_client, manifest_storage
    ) -> None:
        body = next_client.get("/stats/").content.decode()
        assert HASHED_RENDER_CHART.search(body) is not None

    def test_hardcoded_path_misses_the_manifest(self, manifest_storage) -> None:
        manager = get_asset_manager()
        literal = "/static/dashboards/js/chart_theme.js"
        assert manager.resolve_url(literal) == literal
        resolved = manager.resolve_url("dashboards/js/chart_theme.js")
        assert HASHED_CHART_THEME.fullmatch(resolved) is not None

    def test_collectstatic_leaves_every_python_module_behind(
        self, manifest_storage
    ) -> None:
        leaked = [
            entry.name
            for entry in manifest_storage.rglob("*")
            if entry.suffix in {".py", ".pyc"} or entry.name == "__pycache__"
        ]
        assert leaked == []


class TestDevFlagChannel:
    """The framework owns `$dev` in the init payload and gates it on DEBUG."""

    @override_settings(DEBUG=True)
    def test_debug_render_announces_the_dev_flag(self, next_client) -> None:
        payload = init_payload(next_client.get("/").content.decode())
        assert payload["$dev"] is True

    @override_settings(DEBUG=False)
    def test_production_render_omits_the_dev_flag(self, next_client) -> None:
        payload = init_payload(next_client.get("/").content.decode())
        assert "$dev" not in payload
        assert "$csrf" in payload

    @override_settings(DEBUG=True)
    def test_dashboard_context_keys_travel_beside_the_reserved_ones(
        self, next_client
    ) -> None:
        payload = init_payload(next_client.get("/stats/").content.decode())
        assert "live_stats" in payload
        assert payload["$dev"] is True


class TestSparklineStaysOutsideEveryZone:
    """No zone on the dashboard renders the sparkline mount.

    The `patchable=False` declaration of the `jsx` kind holds only while that stays true.
    """

    def test_full_render_owns_the_sparkline(self, next_client) -> None:
        assert "sparkline-mount" in next_client.get("/").content.decode()

    def test_the_jsx_kind_declares_it_and_no_check_fires(self) -> None:
        assert default_kinds.patchable("jsx") is False
        assert "next.assets.W016" not in {message.id for message in run_checks()}

    def test_no_zone_body_carries_the_sparkline_mount(self, next_client) -> None:
        checked: list[str] = []
        for url in DASHBOARD_PATHS:
            body = next_client.get(url).content.decode()
            for zone in sorted(set(_ZONE_ATTR.findall(body))):
                html = envelope_of(next_client.get_zones(url, zone)).html_for_zone(zone)
                assert "sparkline-mount" not in html
                checked.append(zone)
        assert set(checked) >= {"overview-totals", "live-totals"}


class TestFilterFormDispatch:
    """Submitting the filter form fires `action_dispatched` and redirects."""

    @pytest.mark.parametrize(
        ("query", "chosen"),
        [("", ["5m"]), ("?window=1h", ["1h"]), ("?window=2d", [])],
        ids=["default", "from_the_url", "unknown"],
    )
    def test_the_select_opens_on_the_window_of_the_page(
        self, next_client, query, chosen
    ) -> None:
        body = next_client.get(f"/stats/{query}").content.decode()
        select = re.search(r'<select\s+name="window".*?</select>', body, re.DOTALL)
        assert select is not None
        assert re.findall(r'value="([^"]+)" selected', select.group(0)) == chosen

    def test_post_redirects_with_window_querystring(
        self, next_client, django_capture_on_commit_callbacks
    ) -> None:
        with (
            SignalRecorder(action_dispatched) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            response = next_client.post_action(
                "window_filter_form", {"window": "1m"}, origin="/stats/"
            )
        assert response.status_code == 302
        assert "window=1m" in response["Location"]
        events = recorder.events_for(action_dispatched)
        assert len(events) == 1
        assert events[0].kwargs["response_status"] == 302

    def test_partial_post_without_the_zone_visits_the_live_page(
        self, next_client
    ) -> None:
        """A stats sub-page renders the filter zoneless, so its apply navigates."""
        response = next_client.post_action(
            "window_filter_form", {"window": "1h"}, origin="/stats/pages/", partial=True
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["visit"]
        assert envelope.ops[0]["href"] == "/stats/?window=1h"

    @pytest.mark.django_db(transaction=True)
    @pytest.mark.parametrize(
        ("action", "origin", "field", "picks"),
        [
            pytest.param(
                "window_filter_form", "/stats/", "window", ("1m", "1h"), id="window"
            ),
            pytest.param(
                "auto_refresh_form", "/", "refresh", ("off", "30s"), id="refresh"
            ),
        ],
    )
    def test_one_rendered_form_takes_one_pick_after_another(
        self, next_client, action: str, origin: str, field: str, picks: tuple[str, str]
    ) -> None:
        page = next_client.get(origin).content.decode()
        url = next_client.get_action_url(action)
        fields = hidden_fields(find_form(page, action=url))

        for pick in picks:
            response = next_client.post_action(
                action, {**fields, field: pick}, origin=origin
            )
            assert response["Location"] == f"{origin}?{field}={pick}"


class TestPollZone:
    """The overview totals zone polls at the interval `?refresh=` names."""

    @pytest.mark.parametrize(
        ("url", "intervals", "pressed"),
        [
            pytest.param("/", ["5000"], "5s", id="default"),
            pytest.param("/?refresh=off", [], "off", id="off"),
            pytest.param("/?refresh=5s", ["5000"], "5s", id="five-seconds"),
            pytest.param("/?refresh=30s", ["30000"], "30s", id="thirty-seconds"),
            pytest.param("/?refresh=bogus", ["5000"], "5s", id="unknown"),
        ],
    )
    def test_the_page_and_its_zone_gets_poll_at_the_interval_of_the_query(
        self, next_client, url: str, intervals: list[str], pressed: str
    ) -> None:
        body = next_client.get(url).content.decode()
        assert _POLL.findall(body) == intervals
        assert _PRESSED.findall(body) == [pressed]
        assert _POLL.findall(_zone_html(next_client, url, TOTALS_ZONE)) == intervals
        assert _PRESSED.findall(_zone_html(next_client, url, REFRESH_ZONE)) == [pressed]

    def test_overview_zone_get_still_morphs(self, next_client) -> None:
        response = next_client.get_zones("/", TOTALS_ZONE)
        envelope = envelope_of(response)
        assert envelope.zone_targets() == [TOTALS_ZONE]
        assert "Pages rendered" in envelope.html_for_zone(TOTALS_ZONE)

    @pytest.mark.parametrize(
        ("refresh", "intervals"),
        [
            pytest.param("off", [], id="off"),
            pytest.param("5s", ["5000"], id="five-seconds"),
            pytest.param("30s", ["30000"], id="thirty-seconds"),
        ],
    )
    def test_the_choice_morphs_both_zones_and_replaces_the_url(
        self, choose_refresh, refresh: str, intervals: list[str]
    ) -> None:
        response = choose_refresh(refresh)
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.zone_targets() == [TOTALS_ZONE, REFRESH_ZONE]
        assert _POLL.findall(envelope.html_for_zone(TOTALS_ZONE)) == intervals
        assert _PRESSED.findall(envelope.html_for_zone(REFRESH_ZONE)) == [refresh]
        assert [op for op in envelope.ops if op["op"] == "url"] == [
            {"op": "url", "action": "replace", "href": f"/?window=1h&refresh={refresh}"}
        ]

    def test_without_the_runtime_the_choice_redirects_to_its_url(
        self, choose_refresh
    ) -> None:
        response = choose_refresh("off", partial=False)
        assert response.status_code == 303
        assert response["Location"] == "/?window=1h&refresh=off"

    def test_a_refusal_counts_apart_from_the_invalid_forms(
        self, choose_refresh, monkeypatch
    ) -> None:
        def refuse(form) -> None:
            msg = "Polling is paused."
            raise ValidationError(msg)

        monkeypatch.setattr(AutoRefreshForm, "on_valid", refuse)
        response = choose_refresh("off", partial=False)

        assert response["X-Next-Form"] == "invalid"
        assert metrics.read_kind("forms.action_refused") == {"auto_refresh_form": 1}
        assert metrics.read_kind("forms.validation_failed") == {}

    def test_a_hook_that_raises_is_counted_behind_an_answer_that_looks_fine(
        self,
        next_client,
        choose_refresh,
        monkeypatch,
        django_capture_on_commit_callbacks,
    ) -> None:
        def explode() -> None:
            raise ConnectionError

        def announce(form) -> HttpResponseRedirect:
            transaction.on_commit(explode)
            return HttpResponseRedirect("/")

        monkeypatch.setattr(AutoRefreshForm, "on_valid", announce)
        with django_capture_on_commit_callbacks(execute=True):
            response = choose_refresh("off", partial=False)

        assert response.status_code == 302
        assert metrics.read_kind("forms.action_hook_failed") == {"auto_refresh_form": 1}
        assert metrics.read_kind("forms.action_refused") == {}
        body = next_client.get("/stats/forms/").content.decode()
        assert "Hook failed" in body
        assert "No commit or rollback hook has raised." not in body

    def test_an_unknown_interval_is_refused_by_the_form(self, choose_refresh) -> None:
        with SignalRecorder(form_validation_failed) as recorder:
            response = choose_refresh("10s", partial=False)
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"
        assert len(recorder.events_for(form_validation_failed)) == 1


class TestBusiestPagesOnLoad:
    """The busiest-pages widget ships its loading UI and fetches itself on load."""

    def test_first_paint_ships_the_loading_ui(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        assert 'data-next-defer="load"' in body
        assert "Busiest pages" in body
        assert "Loading the busiest pages" in body
        assert "No pages have been rendered yet." not in body

    def test_the_boundary_request_delivers_the_list(self, next_client) -> None:
        next_client.get("/stats/pages/")
        busiest = next_client.get_boundary("/", "busiest_pages")
        assert busiest.state == "ready"
        assert "stats/pages/page.py" in busiest.html
        assert "Loading the busiest pages" not in busiest.html

    def test_the_limit_prop_rides_in_the_token_and_caps_the_list(
        self, next_client
    ) -> None:
        for number in range(8):
            metrics.incr("pages.rendered", f"obs/pages/extra{number}/page.py", by=2)
        body = next_client.get("/").content.decode()
        assert 'data-next-defer="load"' in body
        busiest = next_client.get_boundary("/", "busiest_pages")
        assert busiest.html.count("obs/pages/extra") == 5

    def test_a_failed_request_offers_a_retry(self, next_client, monkeypatch) -> None:
        def _lost(kind: str, *, limit: int | None = None) -> list[tuple[str, int]]:
            raise CounterLostError(kind, "obs/pages/page.py")

        monkeypatch.setattr(metrics, "top_by_kind", _lost)
        with boundary_errors("render"):
            busiest = next_client.get_boundary("/", "busiest_pages")
        assert busiest.state == "error"
        assert "The busiest pages are unavailable" in busiest.html
        assert "data-next-retry" in busiest.html

    def test_the_boundary_request_skips_the_totals_provider(
        self, next_client, monkeypatch
    ) -> None:
        calls: list[str] = []

        def _record(kind: str) -> int:
            calls.append(kind)
            return 0

        monkeypatch.setattr(metrics, "total_for_kind", _record)
        next_client.get_boundary("/", "busiest_pages")
        assert calls == []


CULLED_PAGE = "obs/pages/stats/page.py"


@pytest.fixture()
def culled_render_count():
    """Leave a duration total whose render count the cache already culled."""
    metrics.incr("pages.rendered", CULLED_PAGE)
    metrics.incr("pages.duration_ms_total", CULLED_PAGE, by=40)
    cache.delete(f"{PREFIX}pages.rendered:{CULLED_PAGE}")
    return CULLED_PAGE


class TestLatencyWidget:
    """The latency widget fails alone, its `error.djx` standing in for it."""

    def test_widget_starts_with_its_empty_message(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        assert "Render latency" in body
        assert "No render times have been recorded yet." in body

    def test_widget_lists_the_mean_render_time_per_page(self, next_client) -> None:
        next_client.get("/stats/")
        response = next_client.get("/")
        body = response.content.decode()
        assert "Mean ms" in body
        assert CULLED_PAGE in body
        assert response.boundary_failures == ()

    @pytest.mark.usefixtures("culled_render_count")
    def test_a_culled_counter_replaces_the_widget_alone(self, next_client) -> None:
        with boundary_errors("render"):
            response = next_client.get("/")
        body = response.content.decode()
        assert response.status_code == 200
        assert 'data-next-state="error" data-next-error="error"' in body
        assert "Render latency is unavailable" in body
        assert "Mean ms" not in body
        assert "Pages rendered" in body
        assert "sparkline-mount" in body
        assert "Loading the busiest pages" in body

    @pytest.mark.usefixtures("culled_render_count")
    def test_the_failure_is_recorded_with_its_digest(self, next_client) -> None:
        with boundary_errors("render"):
            response = next_client.get("/")
        [failure] = response.boundary_failures
        assert (failure.name, failure.addressing, failure.kind) == (
            "latency_widget",
            "component",
            "error",
        )
        assert isinstance(failure.exception, CounterLostError)
        reference = f'Reference <code class="font-mono">{failure.digest}</code>'
        assert reference in response.content.decode()

    @pytest.mark.usefixtures("culled_render_count")
    def test_each_contained_failure_is_counted_by_its_boundary(
        self, next_client
    ) -> None:
        with boundary_errors("render"):
            next_client.get("/")
            next_client.get("/")
        assert metrics.read_kind("boundaries.failed") == {"latency_widget": 2}

    @pytest.mark.usefixtures("culled_render_count")
    def test_the_overview_tile_shows_the_failure_total(self, next_client) -> None:
        with boundary_errors("render"):
            next_client.get("/")
        response = next_client.get_zones("/", "overview-totals")
        html = envelope_of(response).html_for_zone("overview-totals")
        assert re.search(r"Boundary failures</p>\s*<p[^>]*>\s*1\s*</p>", html)

    @pytest.mark.usefixtures("culled_render_count", "rendered_boundary_errors")
    def test_the_degraded_page_stays_out_of_every_cache(self, next_client) -> None:
        response = next_client.get("/")
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"

    @pytest.mark.usefixtures("culled_render_count")
    def test_without_the_opt_in_the_client_reraises(self, next_client) -> None:
        with pytest.raises(CounterLostError):
            next_client.get("/")


LATENCY_LOADING = "Averaging the render times"


def navigation_html(navigation) -> str:
    return "".join(op.get("html") or "" for op in navigation.envelope.ops)


class TestLatencyStream:
    """The latency widget streams behind its `loading.djx` and settles in a chunk."""

    def test_the_shell_ships_the_loading_ui_and_a_chunk_settles_it(
        self, next_client
    ) -> None:
        next_client.get("/stats/")
        streamed = next_client.get_stream("/")
        assert LATENCY_LOADING in streamed.shell
        assert "Mean ms" not in streamed.shell
        chunk = streamed.boundary("latency_widget")
        assert chunk.state == "ready"
        assert CULLED_PAGE in chunk.html

    @pytest.mark.parametrize(
        ("sent", "shown", "hidden"),
        [
            ({"prefetch": True}, LATENCY_LOADING, "Mean ms"),
            ({"headers": {"X-Next-Prefetch": "full"}}, "Mean ms", LATENCY_LOADING),
        ],
        ids=("shell", "full"),
    )
    def test_a_prefetch_depth_decides_whether_the_job_runs(
        self, next_client, sent, shown, hidden
    ) -> None:
        next_client.get("/")
        navigation = next_client.navigate("/", origin="/stats/", **sent)
        html = navigation_html(navigation)
        assert shown in html
        assert hidden not in html


RENDERED_PAGE = "/stats/assets/"


def render_counts() -> dict[tuple[Purpose, PrefetchDepth | None], float | None]:
    return {
        (purpose, depth): REGISTRY.get_sample_value(
            "next_page_renders_total", render_labels(purpose, depth)
        )
        for purpose, depth in RENDER_REASONS
    }


class TestRenderPurpose:
    """Every page render counts under the purpose and depth of its `request.next`."""

    @pytest.fixture(autouse=True)
    def fresh_renders(self) -> None:
        RENDERS_BY_PURPOSE.clear()
        seed_series()

    def test_every_reason_exports_zero_before_any_render(self) -> None:
        assert set(render_counts().values()) == {0}

    @pytest.mark.parametrize(
        ("send", "reason"),
        [
            (lambda client: client.get(RENDERED_PAGE), (Purpose.DOCUMENT, None)),
            (lambda client: client.navigate(RENDERED_PAGE), (Purpose.NAVIGATE, None)),
            (
                lambda client: client.navigate(RENDERED_PAGE, prefetch=True),
                (Purpose.PREFETCH, PrefetchDepth.SHELL),
            ),
            (
                lambda client: client.navigate(
                    RENDERED_PAGE, headers={"X-Next-Prefetch": "full"}
                ),
                (Purpose.PREFETCH, PrefetchDepth.FULL),
            ),
            (
                lambda client: client.get(
                    RENDERED_PAGE, headers={"Sec-Purpose": "prefetch"}
                ),
                (Purpose.SPECULATION, None),
            ),
        ],
        ids=("document", "navigate", "shell", "full", "speculation"),
    )
    def test_a_render_counts_under_its_own_reason_alone(
        self, next_client, send, reason
    ) -> None:
        send(next_client)
        counts = render_counts()
        assert counts.pop(reason) == 1
        assert set(counts.values()) == {0}

    def test_a_zone_poll_renders_no_page(self, next_client) -> None:
        next_client.get_zones("/", "overview-totals")
        assert set(render_counts().values()) == {0}

    @override_settings(DEBUG=True)
    def test_the_exposition_labels_a_shell_prefetch(self, next_client) -> None:
        next_client.navigate(RENDERED_PAGE, prefetch=True)
        body = next_client.get("/metrics/").content.decode()
        assert 'next_page_renders_total{depth="shell",purpose="prefetch"} 1.0' in body


PAGE_RENDERS = "/stats/pages/"
PAGE_RENDERS_DIR = "obs/pages/stats/pages"


class TestPageRendersBoundary:
    """The page renders table is a page boundary, streamed behind its `loading.djx`."""

    def test_the_shell_keeps_the_layout_and_shows_the_skeleton(
        self, next_client
    ) -> None:
        streamed = next_client.get_stream(PAGE_RENDERS)
        assert "data-page-renders-skeleton" in streamed.shell
        assert find_anchor(streamed.shell, href="/stats/pages/", text="Pages")
        assert "Per-page render counts" not in streamed.shell

    def test_a_chunk_fills_in_the_counts_and_the_means(self, next_client) -> None:
        next_client.get("/stats/")
        streamed = next_client.get_stream(PAGE_RENDERS)
        chunk = streamed.boundary(page=PAGE_RENDERS_DIR)
        assert chunk.state == "ready"
        assert "Mean ms" in chunk.html
        assert CULLED_PAGE in chunk.html

    def test_a_render_count_without_a_duration_shows_no_mean(self, next_client) -> None:
        metrics.incr("pages.rendered", CULLED_PAGE)
        body = next_client.get(PAGE_RENDERS).content.decode()
        assert CULLED_PAGE in body
        assert "&mdash;" in body

    def test_an_unknown_window_stays_a_404(self, next_client) -> None:
        assert next_client.get(f"{PAGE_RENDERS}?window=2d").status_code == 404

    def test_an_unknown_window_stays_a_404_when_the_page_streams(
        self, next_client
    ) -> None:
        with pytest.raises(AssertionError, match="answered 404 without a stream"):
            next_client.get_stream(f"{PAGE_RENDERS}?window=2d")

    def test_a_known_window_streams_the_table(self, next_client) -> None:
        streamed = next_client.get_stream(f"{PAGE_RENDERS}?window=1h")
        assert streamed.response.status_code == 200
        assert streamed.boundary(page=PAGE_RENDERS_DIR).state == "ready"

    @pytest.mark.usefixtures("culled_render_count")
    def test_a_culled_counter_streams_the_error_ui_in_place(self, next_client) -> None:
        with boundary_errors("render"):
            streamed = next_client.get_stream(PAGE_RENDERS)
        chunk = streamed.boundary(page=PAGE_RENDERS_DIR)
        assert (chunk.state, chunk.kind) == ("error", ErrorKind.ERROR)
        assert "Page renders are unavailable" in chunk.html
        assert streamed.response.status_code == 200

    @pytest.mark.usefixtures("culled_render_count")
    def test_an_inline_page_keeps_its_layout_and_answers_500(self, next_client) -> None:
        with boundary_errors("render"):
            response = next_client.get(PAGE_RENDERS)
        body = response.content.decode()
        assert response.status_code == 500
        assert "Page renders are unavailable" in body
        assert find_anchor(body, href="/stats/", text="Live")
        [failure] = response.boundary_failures
        assert (failure.name, failure.addressing) == (
            "obs/pages/stats/pages/loading.djx",
            "page",
        )
        assert isinstance(failure.exception, CounterLostError)


class TestFlushHistory:
    """The flush history waits behind a button until the visitor asks for it."""

    def test_the_first_paint_ships_the_button_alone(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        assert 'data-next-defer="manual"' in body
        assert "Show the flush history" in body
        assert "data-flush-history" not in body

    def test_the_fetch_says_when_nothing_was_flushed(self, next_client) -> None:
        history = next_client.get_boundary("/", "flush_history")
        assert history.state == "ready"
        assert "Nothing has been flushed yet." in history.html

    def test_the_fetch_lists_each_minute_a_flush_ran_in(self, next_client) -> None:
        next_client.get("/stats/")
        call_command("flush_metrics", stdout=StringIO())
        rows = MetricSnapshot.objects.count()
        history = next_client.get_boundary("/", "flush_history")
        assert "data-flush-history" in history.html
        assert (
            f'<td class="py-2 pl-4 text-right tabular-nums">{rows}</td>' in history.html
        )


class TestMetricPulseVerb:
    """A partial apply morphs the totals zone and emits the custom verb."""

    def test_partial_apply_moves_the_address_and_emits_metric_pulse(
        self, apply_window
    ) -> None:
        response = apply_window("1h")
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == [
            "url",
            "morph",
            "morph",
            "context",
            "metric-pulse",
        ]
        assert envelope.ops[0]["href"] == "/stats/?window=1h"
        assert envelope.ops[0]["action"] == "push"
        assert envelope.zone_targets() == ["live-totals", "stats-window"]

    def test_the_window_of_the_origin_gives_way_to_the_chosen_one(
        self, next_client
    ) -> None:
        response = next_client.post_action(
            "window_filter_form",
            {"window": "1m"},
            origin="/stats/?window=1h",
            partial="live-totals",
        )
        envelope = envelope_of(response)
        assert envelope.ops[0]["href"] == "/stats/?window=1m"
        assert "Window: 1m" in envelope.html_for_zone("stats-window")

    def test_a_rejected_window_keeps_the_window_of_the_page(self, next_client) -> None:
        response = next_client.post_action(
            "window_filter_form", {"window": "2d"}, origin="/stats/?window=1h"
        )
        assert response["X-Next-Form"] == "invalid"
        assert "Window: 1h" in response.content.decode()

    def test_partial_apply_morphs_the_window_label_beside_the_totals(
        self, apply_window
    ) -> None:
        envelope = envelope_of(apply_window("1h"))
        assert "Window: 1h" in envelope.html_for_zone("stats-window")

    def test_metric_pulse_op_carries_window_and_selector(self, apply_window) -> None:
        envelope = envelope_of(apply_window("1h"))
        pulse = next(op for op in envelope.ops if op["op"] == "metric-pulse")
        assert pulse["window"] == "1h"
        assert pulse["selector"] == "[data-metric-pulse-target]"

    def test_partial_apply_reaggregates_under_the_chosen_window(
        self, apply_window, frozen_now
    ) -> None:
        with frozen_now("2026-05-08T12:00:00+00:00") as traveller:
            metrics.incr("pages.rendered", "/old", by=40)
            traveller.move_to("2026-05-08T12:30:00+00:00")
            narrow = envelope_of(apply_window("1m")).html_for_zone("live-totals")
            wide = envelope_of(apply_window("1h")).html_for_zone("live-totals")
        assert "40" not in narrow
        assert "40" in wide

    def test_live_page_carries_the_pulse_target_and_handler(self, next_client) -> None:
        body = next_client.get("/stats/").content.decode()
        assert "data-metric-pulse-target" in body
        assert 'data-next-zone="live-totals"' in body
        assert "/static/next/obs/pages/stats.js" in body

    def test_pulse_handler_is_scoped_to_the_live_page(self, next_client) -> None:
        body = next_client.get("/stats/pages/").content.decode()
        assert "/static/next/obs/pages/stats.js" not in body
        assert "data-next-target" not in body

    def test_leaving_the_live_page_keeps_the_layout_and_drops_the_target(
        self, next_client
    ) -> None:
        step = next_client.navigate("/stats/pages/", origin="/stats/")
        assert step.kind is CutKind.SLOT
        assert step.envelope is not None
        form = step.envelope.html_for_zone("stats-filter")
        assert 'name="window"' in form
        assert "data-next-target" not in form


class TestSignalGroupsCovered:
    """A walk through the dashboard increments every signal group at least once."""

    def test_each_group_increments(
        self, next_client, django_capture_on_commit_callbacks
    ) -> None:
        """Lifecycle-only signals are provoked inside the recorder window."""
        recorder_signals = [
            sig for signals in GROUP_SAMPLES.values() for sig in signals
        ]
        with (
            SignalRecorder(*recorder_signals) as recorder,
            django_capture_on_commit_callbacks(execute=True),
        ):
            next_framework_settings.reload()

            class _TestProbeProvider(RegisteredParameterProvider):
                """Throwaway provider just to fire `provider_registered`."""

                def can_handle(self, _param: object, _context: object) -> bool:
                    return False

                def resolve(self, _param: object, _context: object) -> None:
                    return None

            iter_all_autoreload_watch_specs()

            _walk_dashboard(next_client)
            next_client.post_action(
                "window_filter_form", {"window": "5m"}, origin="/stats/"
            )

        for group, signals in GROUP_SAMPLES.items():
            hits = sum(len(recorder.events_for(sig)) for sig in signals)
            assert hits >= 1, (
                f"signal group {group!r} did not increment after walk: {signals}"
            )


class TestFlushMetricsCommand:
    """`flush_metrics` drains the cache and writes one row per counter."""

    def test_flush_persists_counters_and_clears_cache(self, next_client) -> None:
        _walk_dashboard(next_client)
        before = len(metrics.read_all())
        assert before > 0

        call_command("flush_metrics")

        after = len(metrics.read_all())
        assert after == 0
        assert MetricSnapshot.objects.count() >= before

    def test_flush_command_is_idempotent_when_empty(self, capsys) -> None:
        assert metrics.read_all() == {}
        call_command("flush_metrics")
        captured = capsys.readouterr()
        assert "nothing to flush" in captured.out
        assert MetricSnapshot.objects.count() == 0

    def test_flush_command_announces_count(self, next_client, capsys) -> None:
        _walk_dashboard(next_client)
        before = len(metrics.read_all())
        call_command("flush_metrics")
        captured = capsys.readouterr()
        assert f"flushed {before} counters" in captured.out


class TestPageMetadata:
    """The root dict keeps the dashboard out of the index, each stats page names itself."""

    @pytest.mark.parametrize(
        ("url", "title"),
        [
            ("/", "next.dj — Observability dashboard"),
            ("/stats/", "Live stats · next.dj observability"),
            ("/stats/pages/", "Page renders · next.dj observability"),
            ("/stats/components/", "Component renders · next.dj observability"),
            ("/stats/forms/", "Form actions · next.dj observability"),
            ("/stats/assets/", "Asset pipeline · next.dj observability"),
        ],
        ids=["overview", "live", "pages", "components", "forms", "assets"],
    )
    def test_each_page_carries_its_title_and_noindex(
        self, next_client, url: str, title: str
    ) -> None:
        assert_metadata(next_client.get(url), title=title, robots="noindex")
