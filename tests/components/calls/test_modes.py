import re
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from django.template import Context, Template
from django.template.base import NodeList
from django.test import override_settings

from next.boundaries.calls import DEFERRALS_KEY, stable_key
from next.boundaries.options import BoundaryOptions, DeferMode
from next.components import ComponentInfo
from next.components.tags import ComponentNode
from next.defer.assembly import finish
from next.defer.components import deferring
from tests.components.sites import FIRST_KEY, HEAD, ComponentSite
from tests.support.boundaries import run_sequentially
from tests.support.cases.components import MODE_CASES, ModeCase


def _state_of(html: str) -> str | None:
    """Return the `data-next-state` a render carries, `None` for a bare one."""
    found = re.search(r'data-next-state="([a-z]+)"', html)
    return None if found is None else found.group(1)


def _node(compiled: Template) -> ComponentNode:
    """Return the one component call `compiled` holds."""
    (node,) = compiled.nodelist.get_nodes_by_type(ComponentNode)
    return node


def _declaring(**modes: str):
    """Patch the declaration store so each named component declares its mode."""
    declared = {name: BoundaryOptions.parse(mode) for name, mode in modes.items()}
    store = SimpleNamespace(
        options=lambda path: None if path is None else declared.get(path.parent.name),
        version=0,
    )
    return patch("next.components.tags.defer_declarations", store)


class TestModeDecision:
    """The call site wins over the module, which wins over a `loading.djx`."""

    @pytest.mark.parametrize("case", MODE_CASES, ids=lambda c: c.id)
    def test_the_effective_mode(self, site: ComponentSite, case: ModeCase) -> None:
        site.add("card", "<c>C</c>", loading=case.loading, module=HEAD)
        modes = {} if case.declared is None else {"card": case.declared}
        with _declaring(**modes), deferring() as held:
            html = site.render(f"{{% component 'card'{case.tag} %}}")
        assert _state_of(html) == case.state
        assert ("<c>C</c>" in html) is case.inline
        count = None if held.session is None else len(held.session.jobs)
        assert count == case.jobs

    def test_a_client_trip_without_a_request_queues_a_stream_job(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "C")
        _, session = site.deferred("{% component 'card' defer='manual' timeout=2 %}")
        job = session.jobs[0]
        assert job.site.mode is DeferMode.STREAM
        assert job.options.mode is DeferMode.STREAM
        assert job.options.timeout == pytest.approx(2.0)

    def test_the_call_site_timeout_wins_over_the_module(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "C", module=HEAD)
        store = SimpleNamespace(
            options=lambda _path: BoundaryOptions.parse(timeout="5s"), version=0
        )
        with patch("next.components.tags.defer_declarations", store):
            _, session = site.deferred("{% component 'card' defer='stream' %}")
            _, timed = site.deferred(
                "{% component 'card' defer='stream' timeout='1s' %}"
            )
        assert session.jobs[0].options.timeout == pytest.approx(5.0)
        assert timed.jobs[0].options.timeout == pytest.approx(1.0)

    def test_the_options_never_reach_the_props(self, site: ComponentSite) -> None:
        site.add("card", "[{{ defer }}{{ timeout }}]")
        assert site.render("{% component 'card' defer='inline' timeout=1 %}").endswith(
            "[]</div>"
        )


class TestZeroCost:
    """A component with no boundary file and no declaration never reads a sink."""

    def test_a_plain_render_touches_no_sink(self, site: ComponentSite) -> None:
        site.add("plain", "<p>{{ x }}</p>")
        sink = Mock()
        slot = Mock()
        with patch("next.components.boundaries.deferrals_slot", slot):
            html = site.render("{% component 'plain' x=1 %}", **{DEFERRALS_KEY: sink})
        assert html == "<p>1</p>"
        assert sink.mock_calls == []
        assert slot.mock_calls == []

    def test_an_error_boundary_alone_takes_the_guarded_path(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "{{ boom }}", error="E")
        slot = Mock()
        with patch("next.components.boundaries.deferrals_slot", slot):
            html = site.render("{% component 'card' %}")
        assert html.startswith('<div id="b-')
        assert slot.mock_calls == []


class TestHeldRoute:
    """A call naming no mode reads its route off the call site until a store moves."""

    def test_a_second_call_reuses_the_route(self, site: ComponentSite) -> None:
        info = site.add("card", "<c>C</c>")
        compiled = Template("{% component 'card' %}")
        node = _node(compiled)
        compiled.render(Context(site.context()))
        held = node._known().route
        assert held is not None
        assert held.info is info
        assert compiled.render(Context(site.context())) == "<c>C</c>"
        assert node._known().route is held

    def test_a_new_component_decides_again(self, site: ComponentSite) -> None:
        info = site.add("card", "<c>C</c>")
        compiled = Template("{% component 'card' %}")
        node = _node(compiled)
        compiled.render(Context(site.context()))
        site.infos["card"] = again = replace(info)
        assert compiled.render(Context(site.context())) == "<c>C</c>"
        route = node._known().route
        assert route is not None
        assert route.info is again

    def test_a_new_declaration_decides_again(self, site: ComponentSite) -> None:
        site.add("card", "<c>C</c>", module=HEAD)
        declared: dict[str, BoundaryOptions] = {}
        store = SimpleNamespace(
            options=lambda path: declared.get(path.parent.name), version=0
        )
        compiled = Template("{% component 'card' %}")
        with patch("next.components.tags.defer_declarations", store):
            assert compiled.render(Context(site.context())) == "<c>C</c>"
            declared["card"] = BoundaryOptions.parse("stream")
            store.version = 1
            with deferring() as held:
                html = compiled.render(Context(site.context()))
        assert 'data-next-state="loading"' in html
        assert held.session is not None

    def test_a_new_access_rule_decides_again(self, site: ComponentSite) -> None:
        site.add("card", "<c>C</c>", module=HEAD)
        access = SimpleNamespace(version=0)
        rules = [False]
        compiled = Template("{% component 'card' %}")
        node = _node(compiled)
        with (
            patch("next.components.tags.declarations", access),
            patch("next.components.tags.ruled", lambda _info: rules[-1]),
        ):
            compiled.render(Context(site.context()))
            route = node._known().route
            assert route is not None
            assert not route.ruled
            rules.append(True)
            access.version = 1
            compiled.render(Context(site.context()))
        route = node._known().route
        assert route is not None
        assert route.ruled


class TestSink:
    """The context sink comes first, then the port, then a render in place."""

    def test_the_context_sink_takes_the_call(self, site: ComponentSite) -> None:
        site.add("card", "C", loading="L")
        sink = Mock()
        sink.queue.return_value = "queued"
        assert (
            site.render("{% component 'card' %}", **{DEFERRALS_KEY: sink}) == "queued"
        )

    def test_without_any_sink_the_call_renders_behind_its_boundary(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "{{ boom }}", loading="L", error="E")
        slot = Mock()
        slot.peek.return_value = None
        with patch("next.components.boundaries.deferrals_slot", slot):
            html = site.render("{% component 'card' %}")
        assert html.startswith('<div id="b-')
        assert html.endswith('data-next-error="error">E</div>')

    def test_outside_a_deferring_block_the_call_renders_in_place(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "<c>C</c>", loading="L")
        html = site.render("{% component 'card' %}")
        assert html.startswith('<div id="b-')
        assert html.endswith(
            f'data-next-boundary-key="{FIRST_KEY}" data-next-state="ready"><c>C</c></div>'
        )

    def test_failing_props_render_in_place_behind_the_boundary(
        self, site: ComponentSite
    ) -> None:
        site.add("card", "C", loading="L", error="E")
        with deferring() as held:
            html = site.render("{% component 'card' title=boom %}")
        assert held.session is None
        assert html.endswith('data-next-error="error">E</div>')


class TestDeclaredWrapperTag:
    """A declared tag overrides the markup before the call."""

    @pytest.mark.parametrize(
        ("tag", "opening"), [("section", "<section id="), (None, "<p id=")]
    )
    def test_the_declared_tag_wraps(
        self, site: ComponentSite, tag: str | None, opening: str
    ) -> None:
        site.add("card", "C", loading="<p>L</p>", module=HEAD)
        store = SimpleNamespace(
            options=lambda _path: BoundaryOptions.parse("stream", tag=tag), version=0
        )
        with patch("next.components.tags.defer_declarations", store):
            shell, _ = site.deferred("{% component 'card' %}")
        assert opening in shell


class TestDetached:
    """A node rendered outside any template still defers."""

    def test_a_bare_node_queues_and_runs(self, site: ComponentSite) -> None:
        site.add("card", "<c>{{ v }}</c>", loading="L")
        node = ComponentNode("card", {}, NodeList())
        with deferring() as held:
            shell = node.render(Context(site.context(v=1)))
        assert held.session is not None
        job = held.session.jobs[0]
        assert job.key == stable_key("", 0)
        assert job.site.origin == ""
        html = finish(shell, held.session, site.collector, run_sequentially)
        assert html.endswith('data-next-state="ready"><c>1</c></div>')

    def test_debug_names_nothing_for_a_component_without_files(
        self, site: ComponentSite
    ) -> None:
        site.infos["ghost"] = ComponentInfo(
            "ghost", site.root, "", None, None, is_simple=True
        )
        with override_settings(DEBUG=True):
            shell, _ = site.deferred("{% component 'ghost' defer='stream' %}")
        assert "data-next-boundary-source" not in shell
