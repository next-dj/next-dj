import difflib
import logging
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from django.http import HttpRequest
from django.template import Context
from django.template.base import TemplateSyntaxError
from django.template.engine import Engine
from django.test import RequestFactory, override_settings
from django.utils.safestring import SafeString

from next.assets import AssetCollector, get_asset_manager
from next.caches import ROUTES
from next.components import (
    ComponentInfo,
    component,
    components_manager,
    tags as component_tags,
)
from next.components.tags import ComponentNode
from next.deps import RegisteredParameterProvider
from next.djx import Template
from next.reads import Reading, Reads
from next.testing import override_next_settings
from tests.support import record_path_calls
from tests.support.cases.components import (
    INTERPOLATION_CASES,
    SAFE_LITERAL_CASES,
    InterpolationCase,
    PropRenderCase,
)
from tests.support.components import component_info


class TestComponentTag:
    """Tests for void ``{% component %}`` and block ``{% #component %}`` tags."""

    def test_endcomponent_is_not_a_tag(self) -> None:
        """{% endcomponent %} is not a registered tag."""
        with pytest.raises(TemplateSyntaxError, match="endcomponent"):
            Template("{% load components %}{% endcomponent %}")

    def test_component_tag_renders_empty_without_path_in_context(self) -> None:
        """When current_template_path is missing, component renders empty."""
        t = Template('{% load components %}{% component "card" title="Hi" %}')
        result = t.render(Context({}))
        assert result == ""

    def test_component_tag_renders_empty_when_path_not_str_or_path(self) -> None:
        """A current_template_path of another type renders the component empty."""
        t = Template('{% load components %}{% component "card" %}')
        result = t.render(Context({"current_template_path": 42}))
        assert result == ""

    def test_component_tag_renders_empty_when_component_not_found(self) -> None:
        """When component is not resolved, renders empty."""
        t = Template('{% load components %}{% component "nonexistent" %}')
        with patch("next.components.tags.get_component", return_value=None):
            result = t.render(
                Context({"current_template_path": "/app/pages/home/template.djx"})
            )
        assert result == ""

    def test_component_tag_renders_component_when_found(self, tmp_path: Path) -> None:
        """When component is found and path in context, renders template."""
        (tmp_path / "card.djx").write_text('<div class="card">{{ title }}</div>')
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="card",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "card.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template('{% load components %}{% component "card" title="Hello" %}')
            result = t.render(
                Context({"current_template_path": str(tmp_path / "template.djx")})
            )
        assert 'class="card"' in result
        assert "Hello" in result

    def test_component_tag_inherits_parent_template_context(
        self, tmp_path: Path
    ) -> None:
        """Parent page context keys are visible inside the component template."""
        (tmp_path / "banner.djx").write_text(
            '<span class="banner">{{ page_var }}</span>'
        )
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="banner",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "banner.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template('{% load components %}{% component "banner" %}')
            result = t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "template.djx"),
                        "page_var": "from_parent_page",
                    }
                )
            )
        assert "from_parent_page" in result

    def test_component_tag_prop_overrides_parent_context_key(
        self, tmp_path: Path
    ) -> None:
        """Explicit tag props shadow parent context keys of the same name."""
        (tmp_path / "chip.djx").write_text("<em>{{ title }}</em>")
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="chip",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "chip.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template(
                '{% load components %}{% component "chip" title="from_prop" %}'
            )
            result = t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "t.djx"),
                        "title": "from_parent",
                    }
                )
            )
        assert "from_prop" in result
        assert "from_parent" not in result

    def test_component_tag_accepts_path_object_in_context(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A `Path` under the key renders and never reaches the string memo."""
        (tmp_path / "c.djx").write_text("<i>from a Path</i>")
        info = ComponentInfo(
            name="c",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "c.djx",
            module_path=None,
            is_simple=True,
        )
        page = tmp_path / "t.djx"
        resolved: list[str] = []
        looked_up: list[Path] = []

        def counting(value: str) -> Path:
            resolved.append(value)
            return Path(value).resolve()

        def get_component(name: str, path: Path) -> ComponentInfo:
            looked_up.append(path)
            return info

        monkeypatch.setattr(component_tags, "resolve_template_path", counting)
        with patch.object(
            components_manager, "get_component", side_effect=get_component
        ):
            t = Template('{% load components %}{% component "c" %}')
            result = t.render(Context({"current_template_path": page}))

        assert result == "<i>from a Path</i>"
        assert looked_up == [page]
        assert resolved == []

    def test_component_tag_triggers_asset_discovery_for_composite(
        self, tmp_path: Path
    ) -> None:
        """A composite component render triggers asset manager discovery."""
        (tmp_path / "card.djx").write_text('<div class="card">ok</div>')
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=False,
        )
        collector = AssetCollector()
        with (
            patch.object(components_manager, "get_component", return_value=info),
            patch.object(get_asset_manager(), "discover_component_assets") as spy,
        ):
            t = Template('{% load components %}{% component "card" %}')
            t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "template.djx"),
                        "_asset_collector": collector,
                    }
                )
            )
        spy.assert_called_once()
        (called_info, called_collector) = spy.call_args.args
        assert called_info is info
        assert called_collector is collector

    @pytest.mark.parametrize(
        ("call_site", "expected_substring", "forbidden_substrings"),
        [
            # The void form passes `description` as a prop, so the default body renders.
            (
                '{% component "card" description="prop value" %}',
                "<i>fallback</i>",
                ("prop value",),
            ),
            # `description` as prop and slot body: the injected slot wins over both.
            (
                (
                    '{% #component "card" description="prop value" %}'
                    '{% #slot "description" %}<b>injected</b>{% /slot %}'
                    "{% /component %}"
                ),
                "<b>injected</b>",
                ("fallback", "prop value"),
            ),
        ],
        ids=["prop-does-not-shadow-default", "slot-wins-over-same-named-prop"],
    )
    def test_block_component_slot_namespace_isolated_from_props(
        self,
        tmp_path: Path,
        call_site: str,
        expected_substring: str,
        forbidden_substrings: tuple[str, ...],
    ) -> None:
        """A prop named like a slot never leaks into the slot lookup.

        Slot content lives under a prefixed key that a same-named prop cannot displace.
        """
        (tmp_path / "card.djx").write_text(
            "<article>"
            '{% #set_slot "description" %}<i>fallback</i>{% /set_slot %}'
            "</article>"
        )
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template("{% load components %}" + call_site)
            result = t.render(
                Context({"current_template_path": str(tmp_path / "page.djx")})
            )
        assert expected_substring in result
        for forbidden in forbidden_substrings:
            assert forbidden not in result

    @pytest.mark.parametrize("case", SAFE_LITERAL_CASES, ids=lambda c: c.id)
    def test_component_props_demote_safe_literals_for_text_display(
        self, tmp_path: Path, case: PropRenderCase
    ) -> None:
        """Plain string literals reach ``{{ prop }}`` as text, not as HTML."""
        (tmp_path / "card.djx").write_text("<article>{{ body }}</article>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        ctx = {"current_template_path": str(tmp_path / "page.djx")}
        for key, value in case.context.items():
            ctx[key] = SafeString(value)
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template("{% load components %}" + case.call_site)
            result = t.render(Context(ctx))
        for needle in case.present:
            assert needle in result
        for forbidden in case.absent:
            assert forbidden not in result

    def test_block_component_with_slots_passes_slot_content(
        self, tmp_path: Path
    ) -> None:
        """When #component body has #slot, content is passed to component."""
        (tmp_path / "box.djx").write_text(
            '<div class="box">{{ slot_image }} {{ children }}</div>'
        )
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="box",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "box.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template(
                "{% load components %}"
                '{% #component "box" %}'
                '{% #slot "image" %}<img src="x"/>{% /slot %}'
                "kids"
                "{% /component %}"
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "template.djx")})
            )
        assert "slot_image" in result or "<img" in result
        assert "kids" in result

    def _render_box(self, tmp_path: Path, source: str, body: str) -> str:
        """Render ``box`` with `source` as its template and `body` as the call site."""
        (tmp_path / "box.djx").write_text(source)
        info = ComponentInfo(
            name="box",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "box.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template("{% load components %}" + body)
            return t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "page.djx"),
                        "hostile": "<script>alert(1)</script>",
                    }
                )
            )

    def test_free_children_splice_markup_while_props_stay_escaped(
        self, tmp_path: Path
    ) -> None:
        """Children arrive as finished HTML while props of the same text do not."""
        result = self._render_box(
            tmp_path,
            "<div>{{ children }}|{{ note }}</div>",
            '{% #component "box" note=hostile %}<b>kid</b>{% /component %}',
        )
        assert result == "<div><b>kid</b>|&lt;script&gt;alert(1)&lt;/script&gt;</div>"

    def test_variables_inside_children_keep_their_escaping(
        self, tmp_path: Path
    ) -> None:
        """A hostile value interpolated inside children stays escaped."""
        result = self._render_box(
            tmp_path,
            "<div>{{ children }}</div>",
            '{% #component "box" %}<b>{{ hostile }}</b>{% /component %}',
        )
        assert result == "<div><b>&lt;script&gt;alert(1)&lt;/script&gt;</b></div>"

    @pytest.mark.parametrize(
        "call_site",
        ['{% component "box" %}', '{% #component "box" %}{% /component %}'],
        ids=["void", "empty-block"],
    )
    def test_component_without_children_renders_nothing_for_them(
        self, tmp_path: Path, call_site: str
    ) -> None:
        """The void form and an empty body both leave ``{{ children }}`` blank."""
        result = self._render_box(tmp_path, "<div>{{ children }}</div>", call_site)
        assert result == "<div></div>"

    def test_component_tag_with_props(self, tmp_path: Path) -> None:
        """Component tag parses key=val props."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="card",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "card.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template('{% load components %}{% component "card" title="My Title" %}')
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert "My Title" in result

    def test_component_tag_ignores_token_without_equals(self, tmp_path: Path) -> None:
        """Extra words without ``=`` in the opening tag are skipped for props."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="card",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "card.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template(
                '{% load components %}{% component "card" orphan title="Kept" %}'
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert "Kept" in result

    def test_component_tag_drops_a_prop_no_template_could_read(
        self, tmp_path: Path
    ) -> None:
        """A key that is no identifier is dropped, and the props after it survive."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="card",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "card.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template(
                '{% load components %}{% component "card" data-x="1" title="Kept" %}'
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert result == "<h1>Kept</h1>"

    def test_component_tag_prop_takes_a_filter_argument_with_spaces(
        self, tmp_path: Path
    ) -> None:
        """The value is a full filter expression, quoted spaces included."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        with patch.object(
            components_manager,
            "get_component",
            return_value=ComponentInfo(
                name="card",
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / "card.djx",
                module_path=None,
                is_simple=True,
            ),
        ):
            t = Template(
                "{% load components %}"
                '{% component "card" title=missing|default:"a b" %}'
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert result == "<h1>a b</h1>"

    @pytest.mark.parametrize("case", INTERPOLATION_CASES, ids=lambda c: c.id)
    def test_component_prop_interpolates_double_braces(
        self, tmp_path: Path, case: InterpolationCase
    ) -> None:
        """A string prop resolves each ``{{ expr }}`` against the calling context."""
        (tmp_path / "card.djx").write_text(case.body)
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        ctx = {"current_template_path": str(tmp_path / "page.djx"), **case.context}
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template(
                f'{{% load components %}}{{% component "card" {case.call_site} %}}'
            )
            result = t.render(Context(ctx))
        assert result == case.expected

    def test_component_prop_interpolates_in_the_block_form(
        self, tmp_path: Path
    ) -> None:
        """The block form reads the same interpolation in its props."""
        (tmp_path / "card.djx").write_text("{{ title }}|{{ children }}")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        ctx = {"current_template_path": str(tmp_path / "page.djx"), "n": 2}
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template(
                "{% load components %}"
                '{% #component "card" title="Rows ({{ n }})" %}body{% /component %}'
            )
            result = t.render(Context(ctx))
        assert result == "Rows (2)|body"

    def test_component_prop_with_an_empty_expression_raises(self) -> None:
        """An empty ``{{ }}`` in a prop is a template syntax error at compile time."""
        with pytest.raises(TemplateSyntaxError, match="Empty"):
            Template('{% load components %}{% component "card" title="a {{  }}" %}')

    def test_component_tag_resolves_variable_prop_from_context(
        self, tmp_path: Path
    ) -> None:
        """A bare identifier resolves as a context variable, not a literal."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "card" title=page_title %}')
            result = t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "t.djx"),
                        "page_title": "From Context",
                    }
                )
            )
        assert "From Context" in result
        assert "page_title" not in result

    def test_component_tag_resolves_dotted_attribute_lookup(
        self, tmp_path: Path
    ) -> None:
        """Dotted props traverse attributes, dict keys, and sequence indices."""
        (tmp_path / "card.djx").write_text("<h1>{{ title }}</h1>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "card" title=user.name %}')
            result = t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "t.djx"),
                        "user": {"name": "Ada"},
                    }
                )
            )
        assert "Ada" in result

    def test_component_tag_resolves_numeric_literal(self, tmp_path: Path) -> None:
        """Unquoted numbers resolve to ints, not strings."""
        (tmp_path / "card.djx").write_text("<span>{{ count|add:0 }}</span>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "card" count=42 %}')
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert "42" in result

    def test_component_tag_passes_object_identity_through(self, tmp_path: Path) -> None:
        """A prop bound to an object resolves to that same instance for the child."""
        (tmp_path / "card.djx").write_text("{% if data.flag %}YES{% endif %}")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        marker = {"flag": True, "id": object()}
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "card" data=payload %}')
            result = t.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "t.djx"),
                        "payload": marker,
                    }
                )
            )
        assert "YES" in result

    def test_component_tag_applies_filter_chain(self, tmp_path: Path) -> None:
        """Prop values can carry Django filters that run at render time."""
        (tmp_path / "card.djx").write_text("<em>{{ title }}</em>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "card" title=name|upper %}')
            result = t.render(
                Context(
                    {"current_template_path": str(tmp_path / "t.djx"), "name": "ada"}
                )
            )
        assert "ADA" in result

    def test_nested_components_three_levels(self, tmp_path: Path) -> None:
        """{% #component %} inside component.djx resolves nested names."""
        (tmp_path / "inner.djx").write_text("<i>inner</i>")
        (tmp_path / "mid.djx").write_text('{% #component "inner" %}{% /component %}')
        (tmp_path / "outer.djx").write_text('{% #component "mid" %}{% /component %}')

        def fake_get(name: str, _: Path) -> ComponentInfo | None:
            mapping = {
                "outer": tmp_path / "outer.djx",
                "mid": tmp_path / "mid.djx",
                "inner": tmp_path / "inner.djx",
            }
            p = mapping.get(name)
            if p is None:
                return None
            return ComponentInfo(
                name=name,
                scope_root=tmp_path,
                scope_relative="",
                template_path=p,
                module_path=None,
                is_simple=True,
            )

        with patch.object(components_manager, "get_component", side_effect=fake_get):
            t = Template(
                "{% load components %}{% #component 'outer' %}{% /component %}"
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "page.djx")})
            )
        assert "<i>inner</i>" in result

    def test_orphan_slash_component_raises(self) -> None:
        """{% /component %} without opening #component raises."""
        with pytest.raises(TemplateSyntaxError, match="/component"):
            Template("{% load components %}{% /component %}")


class TestComponentAnchorContext:
    """The component tag pins current_component_module_path for its own body."""

    def test_component_with_module_exposes_its_module_path(
        self, tmp_path: Path
    ) -> None:
        """A component backed by component.py sees its own module path."""
        (tmp_path / "widget.djx").write_text(
            "<b>{{ current_component_module_path }}</b>"
        )
        module_path = tmp_path / "widget" / "component.py"
        info = ComponentInfo(
            name="widget",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "widget.djx",
            module_path=module_path,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template('{% load components %}{% component "widget" %}')
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert str(module_path) in result

    def test_nested_component_without_module_sees_none(self, tmp_path: Path) -> None:
        """An inner component never inherits the outer component's anchor."""
        outer_module = tmp_path / "outer" / "component.py"
        (tmp_path / "outer.djx").write_text(
            'outer:{{ current_component_module_path }}|{% component "inner" %}'
        )
        (tmp_path / "inner.djx").write_text(
            "inner:[{{ current_component_module_path }}]"
        )

        def fake_get(name: str, _: Path) -> ComponentInfo | None:
            module_paths = {"outer": outer_module, "inner": None}
            return ComponentInfo(
                name=name,
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / f"{name}.djx",
                module_path=module_paths[name],
                is_simple=True,
            )

        with patch.object(components_manager, "get_component", side_effect=fake_get):
            t = Template('{% load components %}{% component "outer" %}')
            result = t.render(
                Context({"current_template_path": str(tmp_path / "page.djx")})
            )
        assert f"outer:{outer_module}" in result
        assert "inner:[None]" in result

    def test_slot_body_and_children_keep_caller_anchor(self, tmp_path: Path) -> None:
        """Slot bodies and free children render in the caller's context."""
        module_path = tmp_path / "box" / "component.py"
        (tmp_path / "box.djx").write_text(
            '<div data-anchor="{{ current_component_module_path }}">'
            "{{ slot_head }}|{{ children }}</div>"
        )
        info = ComponentInfo(
            name="box",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "box.djx",
            module_path=module_path,
            is_simple=True,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            t = Template(
                "{% load components %}"
                '{% #component "box" %}'
                '{% #slot "head" %}S[{{ current_component_module_path }}]{% /slot %}'
                "C[{{ current_component_module_path }}]"
                "{% /component %}"
            )
            result = t.render(
                Context({"current_template_path": str(tmp_path / "page.djx")})
            )
        assert f'data-anchor="{module_path}"' in result
        assert "S[]" in result
        assert "C[]" in result


class TestRequestFromTheCallerContext:
    """A request the caller context carries is the one the component resolves."""

    def test_a_context_provider_receives_the_caller_request(
        self, tmp_path: Path, rf: RequestFactory
    ) -> None:
        """The flattened context names the request, so no fallback lookup is needed."""
        comp_dir = tmp_path / "probe"
        comp_dir.mkdir()
        (comp_dir / "component.djx").write_text("<b>{{ seen }}</b>")
        module_path = comp_dir / "component.py"
        module_path.write_text("# empty\n")

        def seen(request: HttpRequest) -> str:
            return request.path

        component._registry.register(module_path, "seen", seen)
        info = ComponentInfo(
            name="probe",
            scope_root=tmp_path,
            scope_relative="",
            template_path=comp_dir / "component.djx",
            module_path=module_path,
            is_simple=False,
        )
        request = rf.get("/dashboard/")

        with patch.object(components_manager, "get_component", return_value=info):
            template = Template('{% load components %}{% component "probe" %}')
            result = template.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "page.djx"),
                        "request": request,
                    }
                )
            )

        assert result == "<b>/dashboard/</b>"


class TestComponentScope:
    """A component reads the context of its call site and writes none of it back."""

    def test_a_cycle_variable_set_inside_leaves_the_caller_value(
        self, tmp_path: Path
    ) -> None:
        """A `cycle ... as` inside the body never reaches the caller's variable."""
        html = _render_slotted(
            tmp_path,
            '{% cycle "a" "b" as row silent %}[{{ row }}]',
            '{% component "c" %}|{{ row }}',
            {"row": "caller"},
        )
        assert html == "[a]|caller"

    def test_an_as_variable_set_inside_leaves_the_caller_value(
        self, tmp_path: Path
    ) -> None:
        """A tag storing its output under a caller's name keeps it inside."""
        html = _render_slotted(
            tmp_path,
            '{% firstof "inner" as shown %}{{ shown }}',
            '{% component "c" %}|{{ shown }}',
            {"shown": "caller"},
        )
        assert html == "inner|caller"

    def test_a_cycle_inside_restarts_on_each_render(self, tmp_path: Path) -> None:
        """Each render keeps tag state of its own, apart from the caller's loop."""
        html = _render_slotted(
            tmp_path,
            '{% cycle "p" "q" %}',
            '{% for i in "12" %}{% cycle "x" "y" %}{% component "c" %}{% endfor %}',
        )
        assert html == "xpyp"

    def test_loop_values_of_the_caller_reach_the_body(self, tmp_path: Path) -> None:
        """The body reads the loop variables live at its call site."""
        html = _render_slotted(
            tmp_path,
            "{{ item }}{{ forloop.counter }}",
            '{% for item in items %}{% component "c" %}{% endfor %}',
            {"items": ["a", "b"]},
        )
        assert html == "a1b2"

    def test_a_context_function_value_stays_inside_the_component(
        self, tmp_path: Path
    ) -> None:
        """A keyed context value shadows the caller's name only inside the body."""
        comp_dir = tmp_path / "titled"
        comp_dir.mkdir()
        (comp_dir / "component.djx").write_text("<b>{{ title }}</b>")
        module_path = comp_dir / "component.py"
        module_path.write_text("# empty\n")

        def title() -> str:
            return "inner"

        component._registry.register(module_path, "title", title)
        info = ComponentInfo(
            name="titled",
            scope_root=tmp_path,
            scope_relative="",
            template_path=comp_dir / "component.djx",
            module_path=module_path,
            is_simple=False,
        )
        with patch.object(components_manager, "get_component", return_value=info):
            template = Template(
                '{% load components %}{% component "titled" %}|{{ title }}'
            )
            result = template.render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "page.djx"),
                        "title": "caller",
                    }
                )
            )
        assert result == "<b>inner</b>|caller"


def _render_slotted(
    tmp_path: Path, source: str, body: str, context: dict[str, object] | None = None
) -> str:
    """Render the `c` component with `source` as its template through `body`."""
    (tmp_path / "c.djx").write_text(source)
    info = _component_info(tmp_path)
    with patch.object(components_manager, "get_component", return_value=info):
        t = Template("{% load components %}" + body)
        return t.render(
            Context(
                {"current_template_path": str(tmp_path / "page.djx"), **(context or {})}
            )
        )


def _component_info(tmp_path: Path) -> ComponentInfo:
    """Describe the `c` component whose template sits in `tmp_path`."""
    return ComponentInfo(
        name="c",
        scope_root=tmp_path,
        scope_relative="",
        template_path=tmp_path / "c.djx",
        module_path=None,
        is_simple=True,
    )


def _component_node(source: str) -> ComponentNode:
    """Compile `source` and return the single component node it holds."""
    nodes = [
        node
        for node in Template("{% load components %}" + source).nodelist
        if isinstance(node, ComponentNode)
    ]
    return nodes[0]


class TestSlotTag:
    """Tests for ``{% #slot %}``, ``{% /slot %}``, and short ``{% slot %}``."""

    def test_block_slot_fills_the_named_slot_variable(self, tmp_path: Path) -> None:
        """A block slot inside a block component arrives as `slot_<name>`."""
        result = _render_slotted(
            tmp_path,
            "<div>[{{ slot_image }}]</div>",
            '{% #component "c" %}'
            '{% #slot "image" %}<img src="x"/>{% /slot %}'
            "{% /component %}",
        )
        assert result == '<div>[<img src="x"/>]</div>'

    def test_short_slot_fills_the_named_slot_with_nothing(self, tmp_path: Path) -> None:
        """The short `{% slot %}` form declares the name and leaves it empty."""
        result = _render_slotted(
            tmp_path,
            "<div>[{{ slot_footer }}]</div>",
            '{% #component "c" %}{% slot "footer" %}{% /component %}',
        )
        assert result == "<div>[]</div>"

    def test_orphan_slash_slot_raises(self) -> None:
        """{% /slot %} without opening #slot raises."""
        with pytest.raises(TemplateSyntaxError, match="/slot"):
            Template("{% load components %}{% /slot %}")

    def test_slot_outside_a_component_renders_its_body_in_place(self) -> None:
        """With no component to fill, the slot body renders where it stands."""
        t = Template('{% load components %}[{% #slot "x" %}body{% /slot %}]')
        assert t.render(Context({})) == "[body]"


class TestNestedSlot:
    """A slot under a block tag fills its slot instead of leaking into children."""

    def test_slot_under_a_taken_if_branch_fills_the_slot(self, tmp_path: Path) -> None:
        """A slot inside {% if %} fills the slot and adds nothing to children."""
        result = _render_slotted(
            tmp_path,
            "<div>[{{ slot_actions }}][{{ children }}]</div>",
            '{% #component "c" %}'
            '{% if is_staff %}{% #slot "actions" %}<b>edit</b>{% /slot %}{% endif %}'
            "{% /component %}",
            {"is_staff": True},
        )
        assert result == "<div>[<b>edit</b>][]</div>"

    def test_slot_under_an_untaken_if_branch_leaves_the_fallback(
        self, tmp_path: Path
    ) -> None:
        """An unreached slot never fills, so the set_slot fallback renders."""
        result = _render_slotted(
            tmp_path,
            '<div>{% #set_slot "actions" %}none{% /set_slot %}</div>',
            '{% #component "c" %}'
            '{% if is_staff %}{% #slot "actions" %}<b>edit</b>{% /slot %}{% endif %}'
            "{% /component %}",
            {"is_staff": False},
        )
        assert result == "<div>none</div>"

    def test_slot_repeated_in_a_loop_appends_every_body(self, tmp_path: Path) -> None:
        """One slot written per iteration keeps every body in render order."""
        result = _render_slotted(
            tmp_path,
            "<ul>{{ slot_row }}</ul>",
            '{% #component "c" %}'
            '{% for item in items %}{% #slot "row" %}<li>{{ item }}</li>'
            "{% /slot %}{% endfor %}"
            "{% /component %}",
            {"items": ["a", "b"]},
        )
        assert result == "<ul><li>a</li><li>b</li></ul>"

    def test_one_name_written_twice_appends_both_bodies(self, tmp_path: Path) -> None:
        """Two slots sharing a name append instead of the last one winning."""
        result = _render_slotted(
            tmp_path,
            "<div>[{{ slot_note }}]</div>",
            '{% #component "c" %}'
            '{% #slot "note" %}one{% /slot %}{% #slot "note" %}two{% /slot %}'
            "{% /component %}",
        )
        assert result == "<div>[onetwo]</div>"

    def test_slot_under_a_for_tag_is_found_at_parse_time(self) -> None:
        """The nested walk runs once at compile time, not per render."""
        node = _component_node(
            '{% #component "c" %}'
            '{% for item in items %}{% slot "row" %}{% endfor %}'
            "{% /component %}"
        )
        assert node.has_slots is True

    def test_body_without_a_slot_carries_no_slots(self) -> None:
        """A body with no slot anywhere skips the collector push."""
        node = _component_node(
            '{% #component "c" %}{% if x %}<p>free</p>{% endif %}{% /component %}'
        )
        assert node.has_slots is False

    def test_nested_component_keeps_the_slots_of_its_own_body(
        self, tmp_path: Path
    ) -> None:
        """A slot in a nested component fills that component, not the outer one."""
        result = _render_slotted(
            tmp_path,
            "<div>[{{ slot_a }}][{{ children }}]</div>",
            '{% #component "c" %}{% #slot "a" %}A{% /slot %}'
            '{% #component "c" %}{% #slot "a" %}B{% /slot %}{% /component %}'
            "{% /component %}",
        )
        assert result == "<div>[A][<div>[B][]</div>]</div>"

    def test_slot_pulled_in_by_include_fills_nothing(self, tmp_path: Path) -> None:
        """A slot compiled into another template renders in place as children."""
        (tmp_path / "inc.djx").write_text('{% #slot "a" %}included{% /slot %}')
        (tmp_path / "c.djx").write_text("<div>[{{ slot_a }}][{{ children }}]</div>")
        engine = Engine(dirs=[str(tmp_path)], builtins=["next.templatetags.components"])
        body = engine.from_string(
            '{% #component "c" %}{% #slot "a" %}own{% /slot %}'
            '{% include "inc.djx" %}{% /component %}'
        )
        with patch.object(
            components_manager, "get_component", return_value=_component_info(tmp_path)
        ):
            result = body.render(
                Context({"current_template_path": str(tmp_path / "page.djx")})
            )
        assert result == "<div>[own][included]</div>"


class TestSetSlotTag:
    """Tests for ``{% #set_slot %}``, ``{% /set_slot %}``, and short ``{% set_slot %}``."""

    def test_set_slot_renders_fallback_when_slot_empty(self) -> None:
        r"""{% #set_slot %} renders fallback when slot not in context."""
        t = Template(
            "{% load components %}"
            '{% #set_slot "avatar" %}<span>default</span>{% /set_slot %}'
        )
        result = t.render(Context({}))
        assert "<span>default</span>" in result

    def test_set_slot_renders_slot_content_when_in_context(self) -> None:
        """{% #set_slot %} renders slot_xxx from context when present."""
        t = Template(
            "{% load components %}"
            '{% #set_slot "avatar" %}<span>default</span>{% /set_slot %}'
        )
        result = t.render(Context({"slot_avatar": '<img src="x"/>'}))
        assert '<img src="x"/>' in result

    def test_orphan_slash_set_slot_raises(self) -> None:
        """{% /set_slot %} without opening #set_slot raises."""
        with pytest.raises(TemplateSyntaxError, match="/set_slot"):
            Template("{% load components %}{% /set_slot %}")

    def test_short_set_slot_renders_empty_when_slot_missing(self) -> None:
        """{% set_slot "x" %} void form has no default, renders empty when slot absent."""
        t = Template('{% load components %}{% set_slot "label" %}')
        assert t.render(Context({})) == ""

    def test_short_set_slot_renders_slot_from_context(self) -> None:
        """Short {% set_slot %} prefers injected slot HTML from context."""
        t = Template('{% load components %}{% set_slot "avatar" %}')
        result = t.render(Context({"slot_avatar": "<b>ok</b>"}))
        assert "<b>ok</b>" in result

    @pytest.mark.parametrize(
        ("context_data", "expected_substring", "forbidden_substrings"),
        [
            # With no slot key, a prop named like the slot must not shadow the default.
            ({"description": "prop value"}, "<span>default</span>", ("prop value",)),
            # With `slot_<name>` and a same-named prop, the slot wins over both.
            (
                {"slot_description": "<em>real</em>", "description": "prop"},
                "<em>real</em>",
                ("prop", "default"),
            ),
        ],
        ids=["prop-does-not-shadow-default", "slot-wins-over-same-named-prop"],
    )
    def test_set_slot_isolation_from_props(
        self,
        context_data: dict[str, str],
        expected_substring: str,
        forbidden_substrings: tuple[str, ...],
    ) -> None:
        """Slot lookup honours ``slot_<name>`` only and never falls back to props."""
        t = Template(
            "{% load components %}"
            '{% #set_slot "description" %}<span>default</span>{% /set_slot %}'
        )
        result = t.render(Context(context_data))
        assert expected_substring in result
        for forbidden in forbidden_substrings:
            assert forbidden not in result

    def test_set_slot_renders_empty_when_slot_injected_empty(self) -> None:
        """An explicitly empty slot renders nothing and skips the fallback body."""
        t = Template(
            '{% load components %}{% #set_slot "label" %}fallback{% /set_slot %}'
        )
        result = t.render(Context({"slot_label": ""}))
        assert result == ""


class TestComponentMissReporting:
    """`_on_miss` volume matrix across STRICT_LOADING, DEBUG, and prod defaults."""

    def _render(self, ctx: dict[str, object]) -> str:
        t = Template('{% load components %}{% component "nvbar" %}')
        return t.render(Context(ctx))

    def _not_found_patches(self, visible: dict[str, None]):
        # Patch the manager, not the facade, so the miss uses the real delegation.
        return (
            patch.object(components_manager, "get_component", return_value=None),
            patch.object(
                components_manager, "collect_visible_components", return_value=visible
            ),
            patch("difflib.get_close_matches", wraps=difflib.get_close_matches),
        )

    def test_strict_not_found_raises_with_suggestion(self, tmp_path: Path) -> None:
        missing, visible, spy_ctx = self._not_found_patches({"navbar": None})
        with (
            override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": True}),
            missing,
            visible,
            spy_ctx as spy,
            pytest.raises(TemplateSyntaxError) as exc_info,
        ):
            self._render({"current_template_path": str(tmp_path / "t.djx")})
        resolved = (tmp_path / "t.djx").resolve()
        assert str(exc_info.value) == (
            f"component 'nvbar' not found from {resolved}, did you mean 'navbar'?"
        )
        spy.assert_called_once()
        assert spy.call_args.args == ("nvbar", ["navbar"])

    def test_strict_not_found_without_candidates_has_no_hint(
        self, tmp_path: Path
    ) -> None:
        missing, visible, spy_ctx = self._not_found_patches({})
        with (
            override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": True}),
            missing,
            visible,
            spy_ctx,
            pytest.raises(TemplateSyntaxError) as exc_info,
        ):
            self._render({"current_template_path": str(tmp_path / "t.djx")})
        resolved = (tmp_path / "t.djx").resolve()
        assert str(exc_info.value) == f"component 'nvbar' not found from {resolved}"

    def test_strict_no_discovery_path_names_missing_context(self) -> None:
        with (
            override_settings(NEXT_FRAMEWORK={"STRICT_LOADING": True}),
            patch("difflib.get_close_matches", wraps=difflib.get_close_matches) as spy,
            pytest.raises(TemplateSyntaxError) as exc_info,
        ):
            self._render({})
        assert str(exc_info.value) == (
            "component 'nvbar' cannot be resolved because the template "
            "context has no current_template_path"
        )
        spy.assert_not_called()

    @override_settings(DEBUG=True)
    def test_debug_not_found_renders_comment_with_suggestion(
        self, tmp_path: Path
    ) -> None:
        missing, visible, spy_ctx = self._not_found_patches({"navbar": None})
        with missing, visible, spy_ctx as spy:
            result = self._render({"current_template_path": str(tmp_path / "t.djx")})
        assert result == (
            "<!-- next: component 'nvbar' not found (not-found), "
            "did you mean 'navbar'? -->"
        )
        spy.assert_called_once()

    @override_settings(DEBUG=True)
    def test_debug_not_found_without_candidates_comment_has_no_hint(
        self, tmp_path: Path
    ) -> None:
        missing, visible, spy_ctx = self._not_found_patches({})
        with missing, visible, spy_ctx:
            result = self._render({"current_template_path": str(tmp_path / "t.djx")})
        assert result == "<!-- next: component 'nvbar' not found (not-found) -->"

    @override_settings(DEBUG=True)
    def test_debug_comment_sanitizes_double_dashes(self, tmp_path: Path) -> None:
        # A name or hint holding `--` would close the HTML comment early.
        t = Template('{% load components %}{% component "nv--bar" %}')
        with (
            patch.object(components_manager, "get_component", return_value=None),
            patch.object(
                components_manager,
                "collect_visible_components",
                return_value={"nav--bar": None},
            ),
        ):
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert result == (
            "<!-- next: component 'nv- -bar' not found (not-found), "
            "did you mean 'nav- -bar'? -->"
        )

    @override_settings(DEBUG=True)
    def test_debug_comment_sanitizes_odd_dash_runs(self, tmp_path: Path) -> None:
        # Breaking whole pairs leaves a trailing dash, which still closes the comment.
        t = Template('{% load components %}{% component "nv--->x" %}')
        with (
            patch.object(components_manager, "get_component", return_value=None),
            patch.object(
                components_manager, "collect_visible_components", return_value={}
            ),
        ):
            result = t.render(
                Context({"current_template_path": str(tmp_path / "t.djx")})
            )
        assert result == "<!-- next: component 'nv- - ->x' not found (not-found) -->"

    @override_settings(DEBUG=True)
    def test_debug_no_discovery_path_renders_skip_comment(self) -> None:
        with patch("difflib.get_close_matches", wraps=difflib.get_close_matches) as spy:
            result = self._render({})
        assert result == (
            "<!-- next: component 'nvbar' skipped, no "
            "current_template_path in context (no-discovery-path) -->"
        )
        spy.assert_not_called()

    def test_prod_not_found_warns_and_renders_empty(
        self, tmp_path: Path, caplog
    ) -> None:
        missing, visible, spy_ctx = self._not_found_patches({"navbar": None})
        with (
            caplog.at_level(logging.WARNING, logger="next.components.tags"),
            missing,
            visible,
            spy_ctx as spy,
        ):
            result = self._render({"current_template_path": str(tmp_path / "t.djx")})
        assert result == ""
        spy.assert_not_called()
        resolved = (tmp_path / "t.djx").resolve()
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warnings] == [
            f"component 'nvbar' not found from {resolved}"
        ]

    def test_prod_no_discovery_path_warns_and_renders_empty(self, caplog) -> None:
        with (
            caplog.at_level(logging.WARNING, logger="next.components.tags"),
            patch("difflib.get_close_matches", wraps=difflib.get_close_matches) as spy,
        ):
            result = self._render({})
        assert result == ""
        spy.assert_not_called()
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert [r.getMessage() for r in warnings] == [
            "component 'nvbar' skipped, no current_template_path in context"
        ]


class TestComponentNodePathCache:
    """Tests for the shared page-tree memo the tag resolves its path through."""

    def _node(self) -> ComponentNode:
        t = Template('{% load components %}{% component "card" %}')
        return next(n for n in t.nodelist if isinstance(n, ComponentNode))

    def _noncanonical(self, tmp_path: Path, name: str) -> tuple[str, Path]:
        scope = tmp_path / name
        scope.mkdir()
        page = scope / "page.djx"
        return str(scope / ".." / name / "page.djx"), page.resolve()

    def test_repeated_lookup_resolves_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A second lookup with the same raw path reuses the memo."""
        node = self._node()
        raw, expected = self._noncanonical(tmp_path, "scope")
        ctx = Context({"current_template_path": raw})
        ROUTES.move()
        seen = record_path_calls(monkeypatch, "resolve")
        first = node._template_path_from_context(ctx)
        second = node._template_path_from_context(ctx)
        assert first == expected
        assert second == first
        assert len(seen) == 1

    def test_changed_path_is_resolved_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A second raw path resolves on its own instead of reusing the memo."""
        node = self._node()
        raw_a, expected_a = self._noncanonical(tmp_path, "scope_a")
        raw_b, expected_b = self._noncanonical(tmp_path, "scope_b")
        ROUTES.move()
        seen = record_path_calls(monkeypatch, "resolve")
        first = node._template_path_from_context(
            Context({"current_template_path": raw_a})
        )
        second = node._template_path_from_context(
            Context({"current_template_path": raw_b})
        )
        assert first == expected_a
        assert second == expected_b
        assert len(seen) == 2

    def test_rotating_parents_each_resolve_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Twenty rotating parent pages resolve once each, not once per render."""
        node = self._node()
        cases = [self._noncanonical(tmp_path, f"scope{i}") for i in range(20)]
        contexts = [Context({"current_template_path": raw}) for raw, _ in cases]
        ROUTES.move()
        seen = record_path_calls(monkeypatch, "resolve")
        for _ in range(3):
            for ctx, (_raw, expected) in zip(contexts, cases, strict=True):
                assert node._template_path_from_context(ctx) == expected
        assert len(seen) == len(cases)

    def test_second_node_reuses_the_shared_memo(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A path one node resolved costs a second node nothing."""
        raw, expected = self._noncanonical(tmp_path, "scope")
        ctx = Context({"current_template_path": raw})
        ROUTES.move()
        seen = record_path_calls(monkeypatch, "resolve")
        assert self._node()._template_path_from_context(ctx) == expected
        assert self._node()._template_path_from_context(ctx) == expected
        assert len(seen) == 1

    def test_the_tag_keeps_its_memo_keyed_by_the_raw_string(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The node carries a string, so the memo saves building a path per read."""
        node = self._node()
        raw, expected = self._noncanonical(tmp_path, "shared")
        ctx = Context({"current_template_path": raw})
        ROUTES.move()
        assert node._template_path_from_context(ctx) == expected
        seen = record_path_calls(monkeypatch, "resolve")

        assert node._template_path_from_context(ctx) == expected
        assert seen == []

    def test_forgetting_the_trees_makes_the_tag_resolve_again(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A reconfigure invalidates this resolution along with every other."""
        node = self._node()
        raw, expected = self._noncanonical(tmp_path, "scope")
        ctx = Context({"current_template_path": raw})
        ROUTES.move()
        seen = record_path_calls(monkeypatch, "resolve")
        assert node._template_path_from_context(ctx) == expected
        ROUTES.move()
        assert node._template_path_from_context(ctx) == expected
        assert len(seen) == 2

    def test_path_value_is_taken_as_resolved(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A ``Path`` under the key was already resolved by whoever wrote it."""
        node = self._node()
        raw = (tmp_path / "t.djx").resolve()
        seen = record_path_calls(monkeypatch, "resolve")
        result = node._template_path_from_context(
            Context({"current_template_path": raw})
        )
        assert result is raw
        assert seen == []

    def test_nested_tag_does_not_resolve_the_parent_path(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A tag inside a component template reuses the path its parent resolved."""
        (tmp_path / "outer.djx").write_text(
            '{% load components %}<b>{% component "inner" %}</b>'
        )
        (tmp_path / "inner.djx").write_text("<i>deep</i>")
        infos = {
            name: ComponentInfo(
                name=name,
                scope_root=tmp_path,
                scope_relative="",
                template_path=tmp_path / f"{name}.djx",
                module_path=None,
                is_simple=True,
            )
            for name in ("outer", "inner")
        }
        raw = str(tmp_path / "page.djx")
        resolved: list[str] = []

        def counting(value: str) -> Path:
            resolved.append(value)
            return Path(value).resolve()

        monkeypatch.setattr(component_tags, "resolve_template_path", counting)
        with patch.object(
            components_manager,
            "get_component",
            side_effect=lambda name, _p: infos[name],
        ):
            result = Template('{% load components %}{% component "outer" %}').render(
                Context({"current_template_path": raw})
            )
        assert result == "<b><i>deep</i></b>"
        assert resolved == [raw]

    def test_missing_path_resolves_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A context without ``current_template_path`` touches no filesystem."""
        node = self._node()
        seen = record_path_calls(monkeypatch, "resolve")
        assert node._template_path_from_context(Context({})) is None
        assert seen == []

    def test_unexpected_type_resolves_nothing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A raw value that is neither ``str`` nor ``Path`` touches no filesystem."""
        node = self._node()
        ctx = Context({"current_template_path": 42})
        seen = record_path_calls(monkeypatch, "resolve")
        assert node._template_path_from_context(ctx) is None
        assert node._template_path_from_context(ctx) is None
        assert seen == []

    def test_warm_render_does_not_resolve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The second render of a simple component resolves no path at all."""
        (tmp_path / "card.djx").write_text("<div>ok</div>")
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        t = Template('{% load components %}{% component "card" %}')
        ctx = Context({"current_template_path": str(tmp_path / "t.djx")})
        with patch.object(components_manager, "get_component", return_value=info):
            assert "ok" in t.render(ctx)
            seen = record_path_calls(monkeypatch, "resolve")
            assert "ok" in t.render(ctx)
        assert seen == []


_GOLDEN_COMPONENT = (
    '<article data-title="{{ title }}">'
    '{% #set_slot "header" %}<h2>default header</h2>{% /set_slot %}'
    '{% #set_slot "description" %}<i>fallback</i>{% /set_slot %}'
    "<p>{{ site }}</p>"
    "<div>{{ children }}</div>"
    "</article>"
)

_GOLDEN_PAGE = (
    "{% load components %}"
    "<main>"
    '{% #component "card" title="Card title" description="prop value" %}'
    '{% #slot "header" %}<h1>Injected</h1>{% /slot %}'
    "<span>{{ title }}</span>"
    "{% /component %}"
    "</main>"
)

_GOLDEN_HTML = (
    "<main>"
    '<article data-title="Card title">'
    "<h1>Injected</h1>"
    "<i>fallback</i>"
    "<p>next.dj</p>"
    "<div><span>Page title</span></div>"
    "</article>"
    "</main>"
)


class TestComponentRenderGolden:
    """The rendered page is pinned character for character."""

    def test_page_with_slots_and_props_renders_the_pinned_html(
        self, tmp_path: Path
    ) -> None:
        """Slots, the set_slot fallback, and prop shadowing produce one fixed string."""
        (tmp_path / "card.djx").write_text(_GOLDEN_COMPONENT)
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        context = Context(
            {
                "current_template_path": str(tmp_path / "page.djx"),
                "title": "Page title",
                "site": "next.dj",
            }
        )
        with patch.object(components_manager, "get_component", return_value=info):
            result = Template(_GOLDEN_PAGE).render(context)

        assert result == _GOLDEN_HTML


_ESCAPE_COMPONENT = '<div>{{ children }}{% #set_slot "body" %}{% /set_slot %}</div>'

_FREE_CHILD_BODY = "{{ danger }}"
_SLOT_CHILD_BODY = '{% #slot "body" %}{{ danger }}{% /slot %}'


class TestCallerControlsChildEscaping:
    """Free children and slot bodies carry whatever the caller rendered."""

    def _render(self, tmp_path: Path, body: str, *, autoescape: bool) -> str:
        (tmp_path / "card.djx").write_text(_ESCAPE_COMPONENT)
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        call = '{% #component "card" %}' + body + "{% /component %}"
        if not autoescape:
            call = "{% autoescape off %}" + call + "{% endautoescape %}"
        with patch.object(components_manager, "get_component", return_value=info):
            return Template("{% load components %}" + call).render(
                Context(
                    {
                        "current_template_path": str(tmp_path / "page.djx"),
                        "danger": "<script>alert(1)</script>",
                    }
                )
            )

    @pytest.mark.parametrize(
        "body", [_FREE_CHILD_BODY, _SLOT_CHILD_BODY], ids=("children", "slot")
    )
    def test_escaping_caller_hands_over_escaped_markup(
        self, tmp_path: Path, body: str
    ) -> None:
        """A caller with autoescaping on escapes the value before the tag sees it."""
        assert self._render(tmp_path, body, autoescape=True) == (
            "<div>&lt;script&gt;alert(1)&lt;/script&gt;</div>"
        )

    @pytest.mark.parametrize(
        "body", [_FREE_CHILD_BODY, _SLOT_CHILD_BODY], ids=("children", "slot")
    )
    def test_autoescape_off_caller_hands_over_raw_markup(
        self, tmp_path: Path, body: str
    ) -> None:
        """Under ``{% autoescape off %}`` the raw value reaches the component."""
        assert self._render(tmp_path, body, autoescape=False) == (
            "<div><script>alert(1)</script></div>"
        )


_MULTILINE_COMPONENT = (
    '<article data-title="{{ title }}">'
    '{% #set_slot "header" %}<h2>default</h2>{% /set_slot %}'
    "</article>"
)

_MULTILINE_PAGE = (
    "{% load components %}"
    '{% #component\n    "card"\n    title="Card title"\n%}'
    '{% #slot\n    "header"\n%}<h1>Injected</h1>{% /slot %}'
    "{% /component %}"
)

_MULTILINE_HTML = '<article data-title="Card title"><h1>Injected</h1></article>'

# Django lexes neither comments nor variables across lines, so this is all text.
_UNLEXED_SOURCE = "A {# note\nstill note #} B\nC {{ x\n}} D"
_COMPONENT_LABEL = "next.components.tags.ComponentNode"


class TestTagsSpanLines:
    """A block tag may wrap across lines, a comment or a variable may not."""

    def test_multiline_component_and_slot_parse(self, tmp_path: Path) -> None:
        """Tag bodies broken over several lines compile into the same nodes."""
        (tmp_path / "card.djx").write_text(_MULTILINE_COMPONENT)
        info = ComponentInfo(
            name="card",
            scope_root=tmp_path,
            scope_relative="",
            template_path=tmp_path / "card.djx",
            module_path=None,
            is_simple=True,
        )
        context = Context({"current_template_path": str(tmp_path / "page.djx")})
        with patch.object(components_manager, "get_component", return_value=info):
            result = Template(_MULTILINE_PAGE).render(context)

        assert result == _MULTILINE_HTML

    def test_multiline_comment_and_variable_render_verbatim(self) -> None:
        """Widening the block-tag branch alone leaves Django's other tokens alone."""
        assert Template(_UNLEXED_SOURCE).render(Context({"x": 1})) == _UNLEXED_SOURCE


_CARD = "<b>{{ label }} {{ owner }} {{ children }} {{ slot_head }}</b>"
_CARD_CALL = '{% #component "card" label=title %}{{ inside }}{% /component %}'
_OPAQUE_CALL = Reads(frozenset({"title", "inside"}), frozenset({_COMPONENT_LABEL}))


_PROPS = frozenset({"title", "inside"})
_COUNTED = (
    "from next.components import component\n\n"
    'component.permission_required("auth.view_user", obj="record")\n\n\n'
    '@component.context("total")\n'
    "def total(rows):\n"
    "    return len(rows)\n"
)
_RENDERED = "def render(user_name):\n    return user_name\n"
_BROKEN = 'raise RuntimeError("broken")\n'


def _card(tmp_path: Path) -> ComponentInfo:
    return component_info(tmp_path, name="card", template=_CARD, is_simple=True)


def _composite(source: str) -> Callable[[Path], ComponentInfo]:
    def build(tmp_path: Path) -> ComponentInfo:
        module = (tmp_path / "component.py").resolve()
        module.write_text(source)
        template = "<b>{{ total }} {{ label }} {{ owner }}</b>"
        return component_info(tmp_path, name="card", module=module, template=template)

    return build


def _bounded(tmp_path: Path) -> ComponentInfo:
    return component_info(
        tmp_path,
        name="card",
        template=_CARD,
        is_simple=True,
        loading="{{ wait }}",
        error="{{ error }} {{ hint }}",
    )


def _read_call(info: ComponentInfo | None, path: Path | None) -> Reads:
    with patch.object(components_manager, "get_component", return_value=info):
        return Reading(path).nodelist(Template(_CARD_CALL).nodelist)


@pytest.mark.usefixtures("framework_providers")
class TestComponentReads:
    """A component call reads its props and what its template and code read."""

    @pytest.mark.parametrize(
        ("build", "names"),
        [
            pytest.param(_card, {"owner"}, id="plain"),
            pytest.param(
                _composite(_COUNTED), {"rows", "record", "owner"}, id="context-callable"
            ),
            pytest.param(_composite(_RENDERED), {"user_name"}, id="render-function"),
            pytest.param(_composite(_BROKEN), set(), id="unloadable-module"),
            pytest.param(_bounded, {"owner", "wait", "hint"}, id="boundary-files"),
        ],
    )
    def test_a_call_reads_what_its_component_renders(
        self, tmp_path: Path, build: Callable[[Path], ComponentInfo], names: set[str]
    ) -> None:
        found = _read_call(build(tmp_path), tmp_path / "page.djx")
        assert found == Reads(_PROPS | names)

    @pytest.mark.parametrize(
        ("known", "anchored"),
        [
            pytest.param(False, True, id="unknown-component"),
            pytest.param(True, False, id="no-template-path"),
        ],
    )
    def test_a_call_no_component_answers_may_read_any_name(
        self, tmp_path: Path, *, known: bool, anchored: bool
    ) -> None:
        info = _card(tmp_path) if known else None
        found = _read_call(info, tmp_path / "page.djx" if anchored else None)
        assert found == _OPAQUE_CALL

    def test_a_callable_reading_any_key_may_read_any_name(self, tmp_path: Path) -> None:
        info = _composite(_COUNTED)(tmp_path)

        class Rows(RegisteredParameterProvider):
            def can_handle(self, param, context) -> bool:
                return param.name == "rows"

            def resolve(self, param, context) -> object:
                return []

        found = _read_call(info, tmp_path / "page.djx")

        assert found == Reads(
            _PROPS | {"record", "owner"}, frozenset({_COMPONENT_LABEL})
        )

    def test_a_second_call_reads_what_the_first_passed(self, tmp_path: Path) -> None:
        source = '{% component "card" label="X" %}{% component "card" %}'
        with patch.object(
            components_manager, "get_component", return_value=_card(tmp_path)
        ):
            found = Reading(tmp_path / "page.djx").nodelist(Template(source).nodelist)
        assert found == Reads(frozenset({"owner", "label"}))

    def test_a_boundary_file_that_fails_to_compile_may_read_any_name(
        self, tmp_path: Path
    ) -> None:
        info = component_info(
            tmp_path, name="card", template=_CARD, is_simple=True, error="{% if %}"
        )
        found = _read_call(info, tmp_path / "page.djx")
        assert found == Reads(_PROPS | {"owner"}, frozenset({_COMPONENT_LABEL}))

    def test_an_unreadable_template_leaves_the_props(self, tmp_path: Path) -> None:
        info = _card(tmp_path)
        with patch.object(
            components_manager.template_loader, "load_template", return_value=None
        ):
            found = _read_call(info, tmp_path / "page.djx")
        assert found == Reads(_PROPS)

    @pytest.mark.parametrize(
        ("name", "found"),
        [
            pytest.param(
                "spinner.html", Reads(_PROPS | {"owner", "spin"}), id="default"
            ),
            pytest.param(
                "missing.html", _OPAQUE_CALL | Reads(frozenset({"owner"})), id="missing"
            ),
        ],
    )
    def test_a_default_boundary_template_is_read(
        self, tmp_path: Path, settings, name: str, found: Reads
    ) -> None:
        (tmp_path / "spinner.html").write_text("{{ spin }}{{ error }}")
        engine = {**settings.TEMPLATES[0], "DIRS": [str(tmp_path)]}
        with (
            override_settings(TEMPLATES=[engine]),
            override_next_settings(BOUNDARIES={"LOADING_TEMPLATE": name}),
        ):
            assert _read_call(_card(tmp_path), tmp_path / "page.djx") == found

    def test_a_default_template_of_another_backend_may_read_any_name(
        self, tmp_path: Path
    ) -> None:
        with (
            override_next_settings(BOUNDARIES={"ERROR_TEMPLATE": "other.html"}),
            patch.object(component_tags, "get_template", return_value=object()),
        ):
            found = _read_call(_card(tmp_path), tmp_path / "page.djx")
        assert found == _OPAQUE_CALL | Reads(frozenset({"owner"}))

    def test_a_set_slot_reads_the_slot_and_its_fallback(self) -> None:
        source = '{% #set_slot "head" %}{{ fallback }}{% /set_slot %}'
        found = Reading().nodelist(Template(source).nodelist)
        assert found == Reads(frozenset({"slot_head", "fallback"}))
