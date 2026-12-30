from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from django.test import override_settings

import next.partial.render as render_module
from next.components import ComponentInfo, components_manager
from next.djx import Template
from next.partial import UnknownZoneError, ZoneRenderResult, render_zone
from next.partial.registry import zones_of
from next.partial.signals import zone_rendered
from next.partial.zone import CLOSE_ATTR, POLL_ATTR, ZONE_ATTR
from next.testing import boundary_errors, capture_signals
from tests.support import (
    bound_dependency,
    counting_provider,
    plain_get,
    rewrite_in_tick,
    write_page,
)
from tests.support.components import component_info


PAGES_ROOT = Path(__file__).resolve().parent.parent / "site_pages"
ZONED_PAGE = PAGES_ROOT / "zoned" / "page.py"

_FAILING_RESULT = (
    "from next.pages import context\n\n\n"
    '@context("result")\n'
    "def result():\n"
    '    raise ValueError("context")\n'
)

_FAILING_BODY = (
    "from next.pages import context\n\n\n"
    "class _Row:\n"
    "    @property\n"
    "    def title(self):\n"
    '        raise ValueError("body")\n\n\n'
    '@context("result")\n'
    "def result():\n"
    "    return True\n\n\n"
    '@context("row")\n'
    "def row():\n"
    "    return _Row()\n"
)


def _request():
    """Return a plain GET request for the zoned page URL."""
    return plain_get("/zoned/")


@pytest.fixture()
def scoped_zone_page(tmp_path) -> Iterator[tuple[Path, list[str]]]:
    """Build a two-zone page whose providers record their own calls.

    The providers register on the page the renderer drives, dropped on teardown.
    """
    page_file = tmp_path / "page.py"
    page_file.write_text("x = 1\n")
    (tmp_path / "template.djx").write_text(
        '{% zone "left" %}<p>{{ left }}</p>{% endzone %}'
        '{% zone "right" %}<p>{{ right }}</p>{% endzone %}'
    )
    calls: list[str] = []
    registry = render_module.page.contexts
    for name in ("left", "right", "plain"):
        registry.register_context(page_file, name, counting_provider(calls, name))
    yield page_file, calls
    registry._context_registry.pop(page_file, None)


@pytest.fixture()
def nested_zone_page(tmp_path) -> Iterator[tuple[Path, list[str]]]:
    """Build a page whose outer zone body holds two levels of nested zones."""
    page_file = tmp_path / "page.py"
    page_file.write_text("x = 1\n")
    (tmp_path / "template.djx").write_text(
        '{% zone "outer" %}<p>{{ outer }}</p>'
        '{% zone "inner" %}<b>{{ inner }}</b>'
        '{% zone "deep" %}<i>{{ deep }}</i>{% endzone %}'
        "{% endzone %}{% endzone %}"
        '{% zone "away" %}<p>{{ away }}</p>{% endzone %}'
    )
    calls: list[str] = []
    registry = render_module.page.contexts
    for name in ("outer", "inner", "deep", "away", "plain"):
        registry.register_context(page_file, name, counting_provider(calls, name))
    yield page_file, calls
    registry._context_registry.pop(page_file, None)


@pytest.fixture()
def bounded_zone_dir(tmp_path) -> Path:
    pages = tmp_path / "pages"
    (pages / "z").mkdir(parents=True)
    (pages / "layout.djx").write_text("<html>{% template %}</html>")
    (pages / "z" / "error.djx").write_text("<p>failed</p>")
    return pages / "z"


@pytest.mark.parametrize(
    "close",
    [pytest.param("result", id="expression"), pytest.param('"done"', id="constant")],
)
def test_the_error_ui_of_a_boundary_never_closes_the_layer(
    bounded_zone_dir: Path, close: str
) -> None:
    page_file = write_page(
        bounded_zone_dir,
        source=_FAILING_RESULT,
        body='{% zone "z" close=' + close + " %}{{ result }}{% endzone %}",
    )

    result = render_zone(page_file, ("z",), _request())

    assert result.failed
    assert "<p>failed</p>" in result.html["z"]
    assert CLOSE_ATTR not in result.html["z"]


@pytest.mark.parametrize(
    "close",
    [pytest.param("result", id="expression"), pytest.param('"done"', id="constant")],
)
def test_a_body_failing_inside_a_boundary_never_closes_the_layer(
    bounded_zone_dir: Path, close: str
) -> None:
    page_file = write_page(
        bounded_zone_dir,
        source=_FAILING_BODY,
        body='{% zone "z" close=' + close + " %}{{ row.title }}{% endzone %}",
    )

    with boundary_errors("render"):
        result = render_zone(page_file, ("z",), _request())

    assert "<p>failed</p>" in result.html["z"]
    assert CLOSE_ATTR not in result.html["z"]


def test_the_error_ui_of_a_boundary_stands_in_the_links_of_a_list(
    bounded_zone_dir: Path,
) -> None:
    page_file = write_page(
        bounded_zone_dir,
        source=_FAILING_RESULT,
        body=(
            '{% zone "z" %}{{ result }}{% endzone %}'
            '{% more zone="z" next=result %}More{% endmore %}'
        ),
    )

    result = render_zone(page_file, ("z",), _request())

    assert result.failed
    assert list(result.html) == ["z", "z-more"]
    assert all("<p>failed</p>" in html for html in result.html.values())
    assert result.links == {"z-more": "z"}


def test_a_zone_outside_the_boundary_that_caught_another_raises(
    bounded_zone_dir: Path,
) -> None:
    (bounded_zone_dir.parent / "layout.djx").write_text(
        '{% zone "top" %}t{% endzone %}{% template %}'
    )
    page_file = write_page(
        bounded_zone_dir,
        source=_FAILING_RESULT,
        body='{% zone "z" %}{{ result }}{% endzone %}',
    )

    with pytest.raises(ValueError, match="context"):
        render_zone(page_file, ("z", "top"), _request())


def test_a_link_outside_the_boundary_of_its_list_stays_as_it_is(
    bounded_zone_dir: Path,
) -> None:
    (bounded_zone_dir.parent / "layout.djx").write_text(
        '{% template %}{% more zone="z" next=2 %}More{% endmore %}'
    )
    page_file = write_page(
        bounded_zone_dir,
        source=_FAILING_RESULT,
        body='{% zone "z" %}{{ result }}{% endzone %}',
    )

    result = render_zone(page_file, ("z",), _request())

    assert result.failed
    assert list(result.html) == ["z"]


def _template_card(tmp_path: Path) -> tuple[ComponentInfo, Path]:
    info = component_info(tmp_path, name="card", template="{{ title }}", is_simple=True)
    return info, info.template_path


def _module_card(
    tmp_path: Path, source: str = "def render(title):\n    return title\n"
) -> tuple[ComponentInfo, Path]:
    module = (tmp_path / "component.py").resolve()
    module.write_text(source)
    return component_info(tmp_path, name="card", module=module), module


@pytest.mark.usefixtures("framework_providers")
@pytest.mark.parametrize(
    ("debug", "key"),
    [
        pytest.param(True, "subtitle", id="watched"),
        pytest.param(False, "title", id="kept"),
    ],
)
@pytest.mark.parametrize(
    ("build", "edit"),
    [
        pytest.param(_template_card, "{{ subtitle }}", id="template"),
        pytest.param(
            _module_card, "def render(subtitle):\n    return subtitle\n", id="module"
        ),
    ],
)
def test_a_batch_reads_again_once_a_file_it_walked_moved(
    tmp_path: Path,
    *,
    debug: bool,
    key: str,
    build: Callable[[Path], tuple[ComponentInfo, Path]],
    edit: str,
) -> None:
    info, walked = build(tmp_path)
    page_file = tmp_path / "page.py"
    page_file.write_text("x = 1\n")
    template = Template('{% zone "z" %}{% component "card" %}{% endzone %}')
    zones = zones_of(template, page_file)

    with (
        override_settings(DEBUG=debug),
        patch.object(components_manager, "get_component", return_value=info),
    ):
        render_module._context_reads(template, page_file, ("z",), zones, None)
        rewrite_in_tick(walked, edit)
        found = render_module._context_reads(template, page_file, ("z",), zones, None)

    assert found.keys == {key}


@pytest.mark.usefixtures("framework_providers")
def test_a_batch_reads_again_once_a_dependency_is_rebound(tmp_path: Path) -> None:
    source = (
        "from next.deps import Depends\n\n\n"
        'def render(shelf=Depends("shelf")):\n    return shelf\n'
    )
    info, _module = _module_card(tmp_path, source)
    page_file = tmp_path / "page.py"
    page_file.write_text("x = 1\n")
    template = Template('{% zone "z" %}{% component "card" %}{% endzone %}')
    zones = zones_of(template, page_file)
    read = partial(
        render_module._context_reads, template, page_file, ("z",), zones, None
    )

    with patch.object(components_manager, "get_component", return_value=info):
        with bound_dependency("shelf", lambda first=None: first):
            before = read()
        with bound_dependency("shelf", lambda second=None: second):
            after = read()

    assert (before.keys, after.keys) == ({"first"}, {"second"})


class TestRenderZoneBatch:
    """`render_zone` renders the named zones with the full page context."""

    def test_renders_each_named_zone_standalone(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha", "beta"), _request())
        assert isinstance(result, ZoneRenderResult)
        assert result.html["alpha"] == f'<div {ZONE_ATTR}="alpha"><p>alpha hi</p></div>'
        assert (
            result.html["beta"]
            == f'<section {ZONE_ATTR}="beta"><p>beta hi</p></section>'
        )

    def test_only_requested_zones_render(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha",), _request())
        assert set(result.html) == {"alpha"}

    def test_full_page_context_reaches_zone_body(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha",), _request())
        assert "hi" in result.html["alpha"]

    def test_a_loading_reload_zone_keeps_its_reload_attributes(self) -> None:
        result = render_zone(ZONED_PAGE, ("later",), _request())
        assert result.html["later"] == (
            f'<div {ZONE_ATTR}="later" data-next-reload="loading" '
            'data-next-delay="300"><p>later hi</p></div>'
        )

    def test_a_zone_get_leaves_the_skeleton_stash_on_the_page(self) -> None:
        result = render_zone(ZONED_PAGE, ("later",), _request())
        assert "data-next-loading" not in result.html["later"]

    def test_poll_zone_delivery_keeps_the_poll_interval(self) -> None:
        result = render_zone(ZONED_PAGE, ("ticker",), _request())
        assert result.html["ticker"] == (
            f'<div {ZONE_ATTR}="ticker" {POLL_ATTR}="5000"><p>tick hi</p></div>'
        )

    def test_context_collected_once_for_the_batch(self) -> None:
        original = render_module.page.build_render_context
        with patch.object(
            render_module.page, "build_render_context", side_effect=original
        ) as spy:
            render_zone(ZONED_PAGE, ("alpha", "beta", "later"), _request())
        assert spy.call_count == 1


class TestRenderZoneOverrides:
    """`overrides` merges into the context the zone body reads."""

    def test_override_replaces_context_value(self) -> None:
        result = render_zone(
            ZONED_PAGE, ("alpha",), _request(), overrides={"greeting": "override"}
        )
        assert "override" in result.html["alpha"]


class TestRenderZoneUnknown:
    """A lone unknown zone raises, but a stale name in a batch is skipped."""

    def test_unknown_zone_raises(self) -> None:
        with pytest.raises(UnknownZoneError) as exc:
            render_zone(ZONED_PAGE, ("ghost",), _request())
        assert exc.value.zone_name == "ghost"

    def test_unknown_zone_in_batch_is_skipped(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha", "ghost"), _request())
        assert set(result.html) == {"alpha"}
        assert set(result.bodies) == {"alpha"}

    def test_empty_batch_renders_nothing(self) -> None:
        result = render_zone(ZONED_PAGE, (), _request())
        assert result.html == {}
        assert result.bodies == {}

    def test_unknown_zone_message_lists_declared_zones(self) -> None:
        with pytest.raises(UnknownZoneError) as exc:
            render_zone(ZONED_PAGE, ("ghost",), _request())
        assert "alpha" in exc.value.declared
        assert "Declared zones" in str(exc.value)

    def test_unknown_zone_without_declared_names_stays_terse(self) -> None:
        error = UnknownZoneError("ghost")
        assert error.declared == ()
        assert str(error) == 'Unknown zone "ghost".'


class TestRenderZoneCollector:
    """The collector travels outward so its assets become a manifest."""

    def test_result_carries_a_collector(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha",), _request())
        assert result.collector is not None

    def test_collector_holds_co_located_assets(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha",), _request())
        styles = result.collector.assets_in_slot("styles")
        assert [asset.url for asset in styles] == [
            "/static/next/tests/site_pages/zoned.css"
        ]


class TestZoneRenderedSignal:
    """`zone_rendered` fires for each rendered zone behind a receiver gate."""

    def test_signal_fires_per_zone(self) -> None:
        seen: list[dict[str, object]] = []

        def receiver(sender: object, **kwargs) -> None:
            seen.append({"sender": sender, **kwargs})

        zone_rendered.connect(receiver)
        try:
            render_zone(ZONED_PAGE, ("alpha", "beta"), _request())
        finally:
            zone_rendered.disconnect(receiver)

        names = sorted(str(entry["zone_name"]) for entry in seen)
        assert names == ["alpha", "beta"]
        assert seen[0]["page_path"] == ZONED_PAGE
        assert "duration_ms" in seen[0]

    def test_quiet_without_receivers(self) -> None:
        result = render_zone(ZONED_PAGE, ("alpha",), _request())
        assert result.html

    def test_each_zone_reports_its_own_render_time(self) -> None:
        clock = [10.0, 10.004, 20.0, 20.25]
        with (
            patch.object(render_module, "perf_counter", side_effect=clock),
            capture_signals(zone_rendered) as recorded,
        ):
            render_zone(ZONED_PAGE, ("alpha", "beta"), _request())
        durations = {
            event.kwargs["zone_name"]: event.kwargs["duration_ms"] for event in recorded
        }
        assert durations == {"alpha": pytest.approx(4.0), "beta": pytest.approx(250.0)}

    def test_no_clock_reads_without_receivers(self) -> None:
        with patch.object(render_module, "perf_counter") as clock:
            render_zone(ZONED_PAGE, ("alpha", "beta"), _request())
        clock.assert_not_called()


class TestRenderZoneScopedContext:
    """A zone GET runs the providers of the keys its zones read, and no other."""

    @pytest.mark.parametrize(
        ("batch", "called"),
        [
            pytest.param(("left",), ["left"], id="one"),
            pytest.param(("left", "right"), ["left", "right"], id="batch"),
        ],
    )
    def test_the_providers_of_the_read_keys_run(
        self, scoped_zone_page, batch: tuple[str, ...], called: list[str]
    ) -> None:
        page_file, calls = scoped_zone_page
        result = render_zone(page_file, batch, _request())
        assert sorted(calls) == called
        assert all(f"{name}-value" in result.html[name] for name in batch)


class TestRenderZoneNestedContext:
    """A zone GET also runs the providers the zones nested in its body read."""

    @pytest.mark.parametrize(
        ("batch", "called"),
        [
            pytest.param(("outer",), ["deep", "inner", "outer"], id="two-levels"),
            pytest.param(("inner",), ["deep", "inner"], id="sibling-out"),
            pytest.param(("away",), ["away"], id="leaf"),
        ],
    )
    def test_the_nested_providers_run(
        self, nested_zone_page, batch: tuple[str, ...], called: list[str]
    ) -> None:
        page_file, calls = nested_zone_page
        result = render_zone(page_file, batch, _request())
        assert sorted(calls) == called
        assert f"{called[0]}-value" in result.html[batch[0]]

    @pytest.mark.parametrize("batch", [("outer", "inner"), ("inner", "outer")])
    def test_a_nested_name_renders_once_inside_its_outer_zone(
        self, nested_zone_page, batch: tuple[str, ...]
    ) -> None:
        page_file, calls = nested_zone_page
        result = render_zone(page_file, batch, _request())
        assert sorted(calls) == ["deep", "inner", "outer"]
        assert list(result.html) == ["outer"]
        assert list(result.bodies) == ["outer"]
        assert result.html["outer"].count("inner-value") == 1
        assert "deep-value" in result.html["outer"]

    def test_a_sibling_keeps_its_own_render(self, nested_zone_page) -> None:
        page_file, _calls = nested_zone_page
        result = render_zone(page_file, ("deep", "away", "inner"), _request())
        assert list(result.html) == ["away", "inner"]


class TestAssembledZoneBody:
    """A zone body of a deferring project settles its jobs inside its boundaries."""

    def _settle(self, render, *, collector, request) -> str:
        return f"@{render()}@"

    def test_the_body_settles_alone(self) -> None:
        with patch.object(render_module, "render_deferred", self._settle):
            html = render_module._assembled(None, Mock(), _request(), lambda: "b")
        assert html == "@b@"

    def test_the_body_settles_inside_its_page_boundaries(self) -> None:
        def around(render) -> str:
            return f"[{render()}]"

        with patch.object(render_module, "render_deferred", self._settle):
            html = render_module._assembled(around, Mock(), _request(), lambda: "b")
        assert html == "@[b]@"

    def test_a_deferring_project_renders_every_zone_through_it(
        self, monkeypatch: pytest.MonkeyPatch, nested_zone_page
    ) -> None:
        page_file, _calls = nested_zone_page
        monkeypatch.setattr(render_module, "defers", Mock(return_value=True))
        with patch.object(render_module, "render_deferred", self._settle):
            result = render_zone(page_file, ("away",), _request())
        assert result.bodies["away"].startswith("@")
