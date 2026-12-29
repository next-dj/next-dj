import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.test import RequestFactory
from obs import metrics
from obs.asset_policies import InstrumentedDedup
from obs.backends import BabelJsxBackend, CountingComponentsBackend
from obs.cdn import REACT, SHA384
from obs.forms import WINDOW_CHOICES, WindowFilterForm
from obs.metrics import INDEX_KEY, PREFIX, CounterLostError
from obs.models import MetricSnapshot
from obs.pages.page import totals
from obs.pages.stats.assets.page import assets, collector, dedup
from obs.pages.stats.components.page import counters as components_counters
from obs.pages.stats.forms.page import (
    dispatched,
    hook_failed,
    refused,
    validation_failed,
)
from obs.pages.stats.page import LIVE_TOTALS_ZONE, live_stats, live_zone, window
from obs.pages.stats.pages.page import rows as page_rows
from obs.serializers import ObsJsonSerializer, WrappedJsonSerializer
from obs.signals import (
    on_action_dispatched,
    on_action_hook_failed,
    on_action_refused,
    on_action_registered,
    on_asset_registered,
    on_backend_loaded,
    on_component_registered,
    on_component_rendered,
    on_components_registered,
    on_context_registered,
    on_form_validation_failed,
    on_html_injected,
    on_page_rendered,
    on_provider_registered,
    on_route_registered,
    on_routes_reloaded,
    on_settings_reloaded,
    on_template_loaded,
    on_watch_specs_ready,
    page_key,
)
from pydantic import BaseModel

from next.assets import CollectedAsset
from next.components import FileComponentsBackend
from next.requests import Purpose
from next.testing import resolve_call


pytestmark = pytest.mark.django_db


class TestMetrics:
    """`metrics` exposes the LocMemCache counter API the receivers depend on."""

    def test_first_incr_seeds_counter(self) -> None:
        assert metrics.incr("group", "key") == 1
        assert metrics.read_all() == {("group", "key"): 1}

    def test_repeated_incr_accumulates(self) -> None:
        metrics.incr("group", "key", by=3)
        metrics.incr("group", "key", by=2)
        assert metrics.read_kind("group") == {"key": 5}

    def test_total_for_kind_sums_values(self) -> None:
        metrics.incr("kind", "a", by=4)
        metrics.incr("kind", "b", by=1)
        metrics.incr("other", "c", by=99)
        assert metrics.total_for_kind("kind") == 5

    def test_top_by_kind_returns_descending_pairs(self) -> None:
        metrics.incr("kind", "a", by=2)
        metrics.incr("kind", "b", by=5)
        metrics.incr("kind", "c", by=1)
        assert metrics.top_by_kind("kind") == [("b", 5), ("a", 2), ("c", 1)]

    def test_top_by_kind_respects_limit(self) -> None:
        metrics.incr("kind", "a", by=2)
        metrics.incr("kind", "b", by=5)
        metrics.incr("kind", "c", by=1)
        assert metrics.top_by_kind("kind", limit=2) == [("b", 5), ("a", 2)]

    def test_read_all_skips_evicted_entries(self) -> None:
        metrics.incr("group", "alive")
        metrics.incr("group", "evicted")
        cache.delete(f"{PREFIX}group:evicted")
        assert metrics.read_all() == {("group", "alive"): 1}

    def test_read_all_skips_bucket_entries(self) -> None:
        """Cumulative reads ignore the bucketed half of the index."""
        metrics.incr("group", "x", by=4)
        only_cumulative = metrics.read_all()
        assert only_cumulative == {("group", "x"): 4}

    def test_flush_skips_evicted_entries(self) -> None:
        metrics.incr("group", "alive", by=2)
        metrics.incr("group", "evicted")
        cache.delete(f"{PREFIX}group:evicted")
        rows = metrics.flush()
        assert ("group", "alive", 2) in rows
        assert all(row[1] != "evicted" for row in rows)
        assert cache.get(INDEX_KEY) is None

    def test_flush_empty_index_returns_empty_list(self) -> None:
        assert metrics.flush() == []

    def test_flush_clears_index_and_bucket_entries(self) -> None:
        metrics.incr("group", "key")
        metrics.flush()
        assert metrics.read_all() == {}
        assert metrics.read_window("group", 60) == {}


def _rendered(page: str, *durations: int) -> None:
    for duration in durations:
        on_page_rendered(
            file_path=Path(page),
            duration_ms=duration,
            purpose=Purpose.DOCUMENT,
            depth=None,
        )


class TestLatencyByPage:
    """`latency_by_page` divides each duration total by the render count beside it."""

    def test_means_come_back_slowest_first(self) -> None:
        _rendered("fast.py", 10, 20)
        _rendered("slow.py", 90, 110, 100)
        assert metrics.latency_by_page() == [("slow.py", 100.0), ("fast.py", 15.0)]

    def test_limit_keeps_the_slowest(self) -> None:
        _rendered("fast.py", 10)
        _rendered("slow.py", 90)
        assert metrics.latency_by_page(limit=1) == [("slow.py", 90.0)]

    def test_an_empty_store_has_no_latencies(self) -> None:
        assert metrics.latency_by_page() == []

    def test_a_culled_render_count_refuses_the_mean(self) -> None:
        _rendered("culled.py", 40)
        cache.delete(f"{PREFIX}pages.rendered:culled.py")
        with pytest.raises(CounterLostError) as caught:
            metrics.latency_by_page()
        assert (caught.value.kind, caught.value.key) == ("pages.rendered", "culled.py")
        assert "culled.py" in str(caught.value)


class TestMetricSnapshotModel:
    """`MetricSnapshot.__str__` is used by the Django admin and shell."""

    def test_str_includes_kind_key_and_value(self) -> None:
        snap = MetricSnapshot(kind="pages", key="/home/", value=42)
        assert str(snap) == "pages:/home/=42"


class TestMetricSnapshotConstraints:
    """Schema-level guarantees that `flush_metrics` relies on."""

    def test_unique_together_rejects_same_triple(self, frozen_now) -> None:
        with frozen_now("2026-05-08T12:00:00+00:00"):
            MetricSnapshot.objects.create(kind="k", key="x", value=1)
            with transaction.atomic(), pytest.raises(IntegrityError):
                MetricSnapshot.objects.create(kind="k", key="x", value=2)

    def test_default_ordering_is_descending_captured_at(self, frozen_now) -> None:
        with frozen_now("2026-05-08T12:00:00+00:00") as traveller:
            first = MetricSnapshot.objects.create(kind="k", key="a", value=1)
            traveller.move_to("2026-05-08T12:01:00+00:00")
            second = MetricSnapshot.objects.create(kind="k", key="b", value=2)
            ordered = list(MetricSnapshot.objects.all())
            assert ordered[0].pk == second.pk
            assert ordered[1].pk == first.pk


class TestWindowContext:
    """`@context("window")` reads the query, then the default."""

    @pytest.mark.parametrize(
        ("query", "expected"),
        [("", "5m"), ("window=1h", "1h")],
        ids=["default", "query"],
    )
    def test_the_window_comes_from_the_address(self, query, expected) -> None:
        request = RequestFactory().get(f"/stats/?{query}")
        assert resolve_call(window, request=request) == {"request": request}
        assert window(request) == expected


class TestForm:
    """`WindowFilterForm` exposes the same choices the widget renders."""

    def test_choice_field_has_three_windows(self) -> None:
        form = WindowFilterForm()
        choices = form.fields["window"].choices
        assert list(choices) == list(WINDOW_CHOICES)

    @pytest.mark.parametrize("value", ["1m", "5m", "1h"])
    def test_known_windows_pass_validation(self, value: str) -> None:
        form = WindowFilterForm(data={"window": value})
        assert form.is_valid()

    @pytest.mark.parametrize(
        "value",
        ["1y", "", "30s", "5"],
        ids=("unknown_unit", "blank", "sub_minute_unit", "bare_number"),
    )
    def test_unknown_windows_fail_validation(self, value: str) -> None:
        form = WindowFilterForm(data={"window": value})
        assert not form.is_valid()


class TestLiveZoneContext:
    """`live_zone` names the morph target only the index carries."""

    def test_returns_the_live_totals_zone(self) -> None:
        assert live_zone() == LIVE_TOTALS_ZONE


class _PydanticPayload(BaseModel):
    name: str
    count: int


class TestSerializerOverride:
    """`WrappedJsonSerializer` proves the override is visible in HTML."""

    def test_global_pydantic_serializer_dumps_plain_dict(self) -> None:
        payload = ObsJsonSerializer().dumps({"k": [1, 2]})
        assert payload == '{"k":[1,2]}'

    def test_global_pydantic_serializer_unwraps_basemodel(self) -> None:
        encoded = ObsJsonSerializer().dumps(_PydanticPayload(name="x", count=3))
        assert json.loads(encoded) == {"name": "x", "count": 3}

    def test_wrapped_serializer_emits_envelope(self) -> None:
        encoded = WrappedJsonSerializer().dumps({"a": 1})
        assert json.loads(encoded) == {"v": 1, "data": {"a": 1}}

    def test_wrapped_serializer_supports_basemodel(self) -> None:
        encoded = WrappedJsonSerializer().dumps(_PydanticPayload(name="y", count=7))
        assert json.loads(encoded) == {"v": 1, "data": {"name": "y", "count": 7}}


class TestInstrumentedDedup:
    """`InstrumentedDedup` counts both per-asset keys and dedup hits."""

    def test_first_seen_records_asset_only(self) -> None:
        dedup_strategy = InstrumentedDedup()
        asset = CollectedAsset(kind="css", url="/static/a.css", inline=None)
        dedup_strategy.key(asset)
        assert metrics.read_kind("assets.kind") == {"css": 1}
        assert metrics.read_kind("assets.dedup") == {}

    def test_repeated_call_records_dedup(self) -> None:
        dedup_strategy = InstrumentedDedup()
        asset = CollectedAsset(kind="css", url="/static/a.css", inline=None)
        dedup_strategy.key(asset)
        dedup_strategy.key(asset)
        assert metrics.read_kind("assets.kind") == {"css": 2}
        assert metrics.read_kind("assets.dedup") == {"css": 1}


class TestCountingComponentsBackend:
    """The custom component backend wraps `get_component` to count lookups."""

    def test_resolved_lookup_records_counter(self) -> None:
        backend = CountingComponentsBackend.__new__(CountingComponentsBackend)
        fake_info = type("X", (), {"module_path": None, "name": "stat_card"})()
        with patch.object(
            FileComponentsBackend, "get_component", return_value=fake_info
        ):
            result = backend.get_component("stat_card", Path("/tmp/x.djx"))
        assert result is fake_info
        assert metrics.read_kind("components.lookup") == {"stat_card": 1}

    def test_missing_lookup_does_not_record(self) -> None:
        backend = CountingComponentsBackend.__new__(CountingComponentsBackend)
        with patch.object(FileComponentsBackend, "get_component", return_value=None):
            result = backend.get_component("missing", Path("/tmp/x.djx"))
        assert result is None
        assert metrics.read_kind("components.lookup") == {}


class TestBabelJsxBackend:
    """The `.jsx` renderer escapes the URL and carries the nonce like the parent."""

    def test_tag_carries_the_nonce_and_an_escaped_url(self) -> None:
        tag = BabelJsxBackend().render_babel_script_tag(
            '/static/a.jsx?x="1"&y', nonce='n"1'
        )
        assert tag == (
            '<script type="text/babel" data-presets="env,react" '
            'src="/static/a.jsx?x=&quot;1&quot;&amp;y" nonce="n&quot;1"></script>'
        )

    def test_tag_without_a_nonce_has_no_nonce_attribute(self) -> None:
        tag = BabelJsxBackend().render_babel_script_tag("/static/a.jsx")
        assert tag == (
            '<script type="text/babel" data-presets="env,react" '
            'src="/static/a.jsx"></script>'
        )


@dataclass(frozen=True, slots=True)
class ReceiverCase:
    """One receiver call and the counter cell it is expected to bump."""

    receiver: Callable[..., None]
    kind: str
    key: str
    kwargs: dict[str, object] = field(default_factory=dict)
    value: int = 1


PAGE_PATH = "/tmp/page.py"
PAGE_FILE = Path(PAGE_PATH)
WINDOW_ACTION = "obs:filter_window"

RECEIVER_CASES = (
    pytest.param(
        ReceiverCase(on_settings_reloaded, "conf", "settings_reloaded"),
        id="conf_settings_reloaded",
    ),
    pytest.param(
        ReceiverCase(on_provider_registered, "deps", "provider_registered"),
        id="deps_provider_registered",
    ),
    pytest.param(
        ReceiverCase(
            on_template_loaded, "pages.template", PAGE_PATH, {"file_path": PAGE_FILE}
        ),
        id="pages_template_loaded",
    ),
    pytest.param(
        ReceiverCase(
            on_context_registered, "pages.context", PAGE_PATH, {"file_path": PAGE_FILE}
        ),
        id="pages_context_registered",
    ),
    pytest.param(
        ReceiverCase(
            on_page_rendered,
            "pages.rendered",
            PAGE_PATH,
            {
                "file_path": PAGE_FILE,
                "duration_ms": 0.2,
                "purpose": Purpose.DOCUMENT,
                "depth": None,
            },
        ),
        id="pages_rendered",
    ),
    pytest.param(
        ReceiverCase(
            on_route_registered, "urls.route", "/stats/", {"url_path": "/stats/"}
        ),
        id="urls_route_registered",
    ),
    pytest.param(
        ReceiverCase(on_routes_reloaded, "urls", "routes_reloaded"),
        id="urls_routes_reloaded",
    ),
    pytest.param(
        ReceiverCase(
            on_action_registered,
            "forms.action_registered",
            WINDOW_ACTION,
            {"action_name": WINDOW_ACTION},
        ),
        id="forms_action_registered",
    ),
    pytest.param(
        ReceiverCase(
            on_action_dispatched,
            "forms.action_dispatched",
            WINDOW_ACTION,
            {"action_name": WINDOW_ACTION},
        ),
        id="forms_action_dispatched",
    ),
    pytest.param(
        ReceiverCase(
            on_form_validation_failed,
            "forms.validation_failed",
            WINDOW_ACTION,
            {"action_name": WINDOW_ACTION},
        ),
        id="forms_validation_failed",
    ),
    pytest.param(
        ReceiverCase(
            on_action_refused,
            "forms.action_refused",
            WINDOW_ACTION,
            {"action_name": WINDOW_ACTION},
        ),
        id="forms_action_refused",
    ),
    pytest.param(
        ReceiverCase(
            on_action_hook_failed,
            "forms.action_hook_failed",
            WINDOW_ACTION,
            {"action_name": WINDOW_ACTION},
        ),
        id="forms_action_hook_failed",
    ),
    pytest.param(
        ReceiverCase(on_asset_registered, "assets", "asset_registered"),
        id="assets_asset_registered",
    ),
    pytest.param(
        ReceiverCase(
            on_backend_loaded,
            "backends",
            "FileComponentsBackend",
            {"instance": FileComponentsBackend.__new__(FileComponentsBackend)},
        ),
        id="backends_backend_loaded",
    ),
    pytest.param(
        ReceiverCase(
            on_html_injected, "assets", "html_injected", {"injected_bytes": 0}
        ),
        id="assets_html_injected_without_size",
    ),
    pytest.param(
        ReceiverCase(on_watch_specs_ready, "server", "watch_specs_ready"),
        id="server_watch_specs_ready",
    ),
)


class TestReceiverDirectInvocation:
    """Exhaustive direct-call coverage for every signal-group receiver."""

    @pytest.mark.parametrize("case", RECEIVER_CASES)
    def test_receiver_increments_expected_counter(self, case: ReceiverCase) -> None:
        case.receiver(**case.kwargs)
        assert metrics.read_kind(case.kind).get(case.key) == case.value

    def test_page_rendered_with_duration_accumulates_milliseconds(self) -> None:
        _rendered(PAGE_PATH, 42)
        assert metrics.read_kind("pages.duration_ms_total") == {PAGE_PATH: 42}

    def test_a_render_under_a_millisecond_still_counts_one(self) -> None:
        _rendered(PAGE_PATH, 0)
        assert metrics.read_kind("pages.duration_ms_total") == {PAGE_PATH: 1}

    @pytest.mark.parametrize(
        ("receiver", "payload", "missing"),
        [
            (on_page_rendered, {"file_path": PAGE_FILE, "duration_ms": 1}, "purpose"),
            (on_template_loaded, {}, "file_path"),
            (on_component_rendered, {}, "info"),
            (on_action_dispatched, {}, "action_name"),
            (on_html_injected, {}, "injected_bytes"),
            (on_backend_loaded, {}, "instance"),
        ],
    )
    def test_a_payload_that_lost_an_argument_fails_loudly(
        self, receiver, payload, missing
    ) -> None:
        with pytest.raises(TypeError, match=missing):
            receiver(**payload)

    def test_html_injected_with_bytes_accumulates_total(self) -> None:
        on_html_injected(injected_bytes=1024)
        assert metrics.read_kind("assets") == {
            "html_injected": 1,
            "injected_bytes_total": 1024,
        }

    def test_component_registered_uses_info_name(self) -> None:
        info = type("X", (), {"name": "stat_card"})()
        on_component_registered(info=info)
        assert metrics.read_kind("components.registered") == {"stat_card": 1}

    def test_components_registered_counts_each_info_in_batch(self) -> None:
        a = type("X", (), {"name": "stat_card"})()
        b = type("X", (), {"name": "header"})()
        on_components_registered(infos=(a, b, a))
        assert metrics.read_kind("components.registered") == {
            "stat_card": 2,
            "header": 1,
        }

    def test_components_registered_empty_batch_is_noop(self) -> None:
        on_components_registered(infos=())
        assert metrics.read_kind("components.registered") == {}

    def test_component_rendered_uses_info_name(self) -> None:
        info = type("X", (), {"name": "stat_card"})()
        on_component_rendered(info=info)
        assert metrics.read_kind("components.rendered") == {"stat_card": 1}


class TestContexts:
    """Direct coverage of every page and component context callable."""

    def test_overview_totals_aggregates_each_kind(self) -> None:
        metrics.incr("pages.rendered", "/a")
        metrics.incr("pages.rendered", "/b", by=2)
        metrics.incr("components.rendered", "stat_card")
        metrics.incr("forms.action_dispatched", "obs:filter_window")
        metrics.incr("assets", "html_injected", by=4)
        result = totals()
        assert result == {
            "pages_rendered": 3,
            "components_rendered": 1,
            "actions_dispatched": 1,
            "html_injections": 4,
            "boundary_failures": 0,
        }

    def test_page_rows_carry_the_mean_beside_the_count_busiest_first(self) -> None:
        metrics.incr("pages.rendered", "/a")
        metrics.incr("pages.duration_ms_total", "/a", by=30)
        metrics.incr("pages.rendered", "/b", by=5)
        assert page_rows() == [("/b", 5, None), ("/a", 1, 30.0)]

    def test_components_counters_sorted_descending(self) -> None:
        metrics.incr("components.rendered", "stat_card", by=2)
        metrics.incr("components.rendered", "filter_window")
        assert components_counters() == [("stat_card", 2), ("filter_window", 1)]

    def test_forms_dispatched_failed_refused_and_hooks(self) -> None:
        metrics.incr("forms.action_dispatched", "obs:filter_window", by=3)
        metrics.incr("forms.validation_failed", "obs:filter_window")
        metrics.incr("forms.action_refused", "obs:filter_window", by=2)
        metrics.incr("forms.action_hook_failed", "obs:filter_window", by=4)
        assert dispatched() == [("obs:filter_window", 3)]
        assert validation_failed() == [("obs:filter_window", 1)]
        assert refused() == [("obs:filter_window", 2)]
        assert hook_failed() == [("obs:filter_window", 4)]

    def test_assets_dedup_and_collector(self) -> None:
        metrics.incr("assets.dedup", "css", by=2)
        metrics.incr("assets.kind", "js", by=4)
        metrics.incr("assets", "html_injected", by=7)
        metrics.incr("assets", "collector_finalized", by=2)
        metrics.incr("assets", "injected_bytes_total", by=1024)
        assert dedup() == [("css", 2)]
        assert assets() == [("js", 4)]
        assert collector() == {
            "html_injected": 7,
            "injected_bytes_total": 1024,
            "collector_finalized": 2,
        }

    def test_live_stats_returns_zero_totals_without_data(self) -> None:
        result = live_stats(window="5m")
        assert result == {
            "window": "5m",
            "minutes": 5,
            "totals": {"pages": 0, "components": 0, "actions": 0},
        }

    def test_live_stats_unknown_window_falls_back_to_default(self) -> None:
        result = live_stats(window="bogus")
        assert result["minutes"] == 5


class TestPinnedScriptTag:
    """`render_script_tag` adds the digest `obs.cdn` pins, and only for those URLs."""

    def test_a_pinned_url_carries_its_digest_and_the_nonce(self) -> None:
        tag = BabelJsxBackend().render_script_tag(REACT, nonce='n"1')
        assert tag == (
            f'<script src="{REACT}" integrity="sha384-{SHA384[REACT]}" '
            'crossorigin="anonymous" nonce="n&quot;1"></script>'
        )

    def test_a_versioned_url_is_still_recognised(self) -> None:
        tag = BabelJsxBackend().render_script_tag(f"{REACT}?v=1")
        assert f'integrity="sha384-{SHA384[REACT]}"' in tag
        assert f'src="{REACT}?v=1"' in tag

    def test_an_unpinned_url_keeps_the_stock_tag(self) -> None:
        tag = BabelJsxBackend().render_script_tag("/static/a.js")
        assert tag == '<script src="/static/a.js"></script>'


class TestPageKey:
    """Page metric labels stay relative to the project, never absolute."""

    def test_a_project_page_loses_the_absolute_prefix(self) -> None:
        absolute = Path(settings.BASE_DIR) / "obs" / "pages" / "page.py"
        assert page_key(absolute) == "obs/pages/page.py"

    def test_a_path_outside_the_project_is_kept_whole(self) -> None:
        assert page_key(Path("/somewhere/else/page.py")) == "/somewhere/else/page.py"
