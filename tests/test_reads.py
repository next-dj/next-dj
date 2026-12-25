import importlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.template import Template
from django.template.base import FilterExpression, Node, NodeList
from django.template.library import InclusionNode, SimpleBlockNode, SimpleNode
from django.test import override_settings

from next.reads import (
    Reading,
    Reads,
    node_label,
    node_reads,
    opaque,
    own_reads,
    read_names,
    reads,
    register_node_reads,
)
from tests.support.imports import module_names


class _Probe(Node):
    """A node of a tag no area declared reads for."""

    def __init__(self, value: FilterExpression) -> None:
        self.value = value


class _Derived(_Probe):
    """A node whose class inherits the reads its base declares."""


_PROBE = "tests.test_reads._Probe"
_INCLUDE = "django.template.loader_tags.IncludeNode"
_OPAQUE_NODES: dict[str, str] = {
    "next.pages.nodes.BodyNode": (
        "it renders the template a page render() returns, known only at request time"
    )
}
"""The framework nodes that may read any name, each with the reason."""


def _subclasses(kind: type[Node]) -> Iterator[type[Node]]:
    for child in kind.__subclasses__():
        yield child
        yield from _subclasses(child)


def _tag() -> str:
    return ""


def _expression(source: str) -> FilterExpression:
    return Template(f"{{{{ {source} }}}}").nodelist[0].filter_expression


def _read(source: str) -> Reads:
    return Reading().nodelist(Template(source).nodelist)


@pytest.fixture()
def declared() -> Iterator[None]:
    held = dict(node_reads._readers)
    yield
    node_reads._readers = held
    node_reads.changed()


@pytest.fixture()
def included(tmp_path: Path, settings) -> Iterator[Path]:
    engine = {**settings.TEMPLATES[0], "DIRS": [str(tmp_path)]}
    with override_settings(TEMPLATES=[engine]):
        yield tmp_path


class TestReads:
    """The scan finds the top-level variables a template reads unbound."""

    @pytest.mark.parametrize(
        ("source", "read", "assigned"),
        [
            pytest.param(
                "{{ a.b }}{{ c|default:d }}{{ 'x'|default:e.f }}",
                {"a", "c", "d", "e"},
                set(),
                id="variables-and-filter-arguments",
            ),
            pytest.param(
                "{% if a and not b or c == 1 %}{{ d }}{% endif %}",
                {"a", "b", "c", "d"},
                set(),
                id="conditions",
            ),
            pytest.param(
                "{% for x, y in rows %}{{ x }}{{ y }}{{ forloop.counter }}{{ z }}"
                "{% endfor %}{{ x }}",
                {"rows", "z", "x"},
                set(),
                id="loop-variables",
            ),
            pytest.param(
                "{% for x in rows %}{{ x }}{% endfor %}",
                {"rows"},
                set(),
                id="single-loop-variable",
            ),
            pytest.param(
                "{% with a=b %}{{ a }}{% endwith %}{{ a }}",
                {"b", "a"},
                set(),
                id="with-names",
            ),
            pytest.param(
                "{% firstof a b as picked %}{{ picked }}",
                {"a", "b", "picked"},
                {"picked"},
                id="assigned-names",
            ),
            pytest.param(
                '{% component "card" sku=item.sku label="n {{ count }}" %}',
                {"item", "count"},
                set(),
                id="component-props",
            ),
        ],
    )
    def test_the_names_a_template_reads_and_assigns(
        self, source: str, read: set[str], assigned: set[str]
    ) -> None:
        assert reads(Template(source).nodelist) == (read, assigned)

    def test_read_names_takes_a_bare_expression(self) -> None:
        assert read_names(_expression("a.b|default:c")) == {"a", "c"}


class TestReading:
    """A read walks the node list through the reads each node class declares."""

    @pytest.mark.parametrize(
        ("source", "names"),
        [
            pytest.param("<p>{{ a.b }}</p>", {"a"}, id="variable"),
            pytest.param("{{ c|default:d }}", {"c", "d"}, id="filter-argument"),
            pytest.param(
                "{% for x in rows %}{{ x }}{{ forloop.counter }}{{ z }}"
                "{% empty %}{{ x }}{% endfor %}",
                {"rows", "z", "x"},
                id="for-scope",
            ),
            pytest.param("{% with a=b %}{{ a }}{% endwith %}", {"b"}, id="with-scope"),
            pytest.param("{% if True %}{{ None }}{% endif %}", set(), id="builtins"),
            pytest.param("{% csrf_token %}", {"csrf_token"}, id="csrf-token"),
            pytest.param(
                "{# a #}{% comment %}{{ b }}{% endcomment %}", set(), id="comment"
            ),
            pytest.param(
                "{% load i18n %}{% blocktranslate with n=count %}{{ n }} of "
                "{{ total }}{% endblocktranslate %}",
                {"count", "total"},
                id="blocktranslate",
            ),
            pytest.param(
                "{% load i18n %}{% blocktranslate count n=rows|length %}{{ n }} "
                "{{ unit }}{% plural %}{{ n }} {{ units }}{% endblocktranslate %}",
                {"rows", "unit", "units"},
                id="blocktranslate-plural",
            ),
            pytest.param('{% url "home" pk=key as link %}', {"key"}, id="url"),
            pytest.param('{% include "x.html" only %}', set(), id="include-only"),
            pytest.param(
                '{% url "a" as link %}{{ link }}{% firstof a b as c %}{{ c }}',
                {"a", "b"},
                id="bound-with-as",
            ),
            pytest.param(
                '{% load i18n %}{% translate "x" as t %}{{ t }}'
                '{% now "Y" as y %}{{ y }}{% get_current_language as lang %}{{ lang }}',
                set(),
                id="bound-by-i18n-and-now",
            ),
            pytest.param(
                "{{ c }}{% firstof a as c %}", {"a", "c"}, id="read-before-bound"
            ),
            pytest.param(
                "{% if on %}{% firstof a as c %}{% endif %}{{ c }}",
                {"on", "a", "c"},
                id="bound-in-a-branch",
            ),
            pytest.param(
                "{% if on %}{% firstof a as c %}{% else %}{{ c }}{% endif %}",
                {"on", "a", "c"},
                id="bound-in-another-branch",
            ),
            pytest.param("{% lorem count w %}", {"count"}, id="lorem-count"),
            pytest.param(
                "{% filter lower %}{{ q }}{% endfilter %}", {"q"}, id="filter-body"
            ),
        ],
    )
    def test_the_names_a_template_reads(self, source: str, names: set[str]) -> None:
        assert _read(source) == Reads(frozenset(names))

    @pytest.mark.parametrize(
        ("source", "label"),
        [
            pytest.param(
                "{{ block.super }}",
                "django.template.base.VariableNode",
                id="block-super",
            ),
            pytest.param("{% include name %}", _INCLUDE, id="include-variable"),
            pytest.param(
                '{% include "missing.html" %}', _INCLUDE, id="include-missing"
            ),
            pytest.param(
                "{% debug %}", "django.template.defaulttags.DebugNode", id="undeclared"
            ),
        ],
    )
    def test_a_node_that_may_read_any_name(self, source: str, label: str) -> None:
        found = _read(source)
        assert found.every
        assert found.opaque == {label}

    def test_a_simple_tag_taking_the_context_may_read_any_name(self) -> None:
        node = SimpleNode(len, takes_context=True, args=[], kwargs={}, target_var=None)
        found = Reading().nodelist(NodeList([node]))
        assert found.opaque == {"django.template.library.SimpleNode"}

    @pytest.mark.parametrize(
        ("source", "names"),
        [
            pytest.param("{% querystring %}", set(), id="bare"),
            pytest.param(
                "{% querystring filters page=pager.next as href %}",
                {"filters", "pager"},
                id="arguments",
            ),
        ],
    )
    def test_the_query_string_tag_reads_its_arguments_alone(
        self, source: str, names: set[str]
    ) -> None:
        assert _read(source) == Reads(frozenset(names))

    def test_a_literal_include_reads_its_template(self, included: Path) -> None:
        (included / "row.html").write_text(
            "{{ title }}{{ shown }}{% include 'row.html' %}"
        )
        found = _read('{% include "row.html" with shown=flag %}')
        assert found == Reads(frozenset({"title", "flag"}))

    @pytest.mark.parametrize(
        ("source", "names"),
        [
            pytest.param(
                '{% include "row.html" with title=book.title %}{% include "row.html" %}',
                {"book", "title"},
                id="passed-then-plain",
            ),
            pytest.param(
                '{% if y %}{% include "row.html" %}{% endif %}'
                '{% with title=x %}{% include "row.html" %}{% endwith %}',
                {"y", "x", "title"},
                id="plain-then-scoped",
            ),
            pytest.param(
                '{% include "a.html" %}{% with a=z %}{% include "b.html" %}{% endwith %}',
                {"a", "b", "z"},
                id="mutual-include",
            ),
        ],
    )
    def test_each_call_site_scopes_a_template_read_before(
        self, included: Path, source: str, names: set[str]
    ) -> None:
        (included / "row.html").write_text("{{ title }}")
        (included / "a.html").write_text("{{ a }}{% include 'b.html' %}")
        (included / "b.html").write_text("{{ b }}{% include 'a.html' %}")
        assert _read(source) == Reads(frozenset(names))

    def test_an_included_template_that_fails_to_compile(self, included: Path) -> None:
        (included / "broken.html").write_text("{% if %}")
        assert _read('{% include "broken.html" %}').opaque == {_INCLUDE}

    @pytest.mark.parametrize(
        ("node", "found"),
        [
            pytest.param(
                SimpleNode(
                    _tag, False, [_expression("a")], {"k": _expression("b")}, None
                ),
                Reads(frozenset({"a", "b"})),
                id="simple",
            ),
            pytest.param(
                SimpleBlockNode(
                    Template("{{ inner }}").nodelist,
                    _tag,
                    False,
                    [_expression("a")],
                    {},
                    None,
                ),
                Reads(frozenset({"a", "inner"})),
                id="simple-block",
            ),
            pytest.param(
                InclusionNode(_tag, False, [_expression("a")], {}, "x.html"),
                Reads(frozenset({"a", "csrf_token"})),
                id="inclusion",
            ),
            pytest.param(
                InclusionNode(_tag, True, [], {}, "x.html"),
                Reads(opaque=frozenset({"django.template.library.InclusionNode"})),
                id="inclusion-taking-context",
            ),
        ],
    )
    def test_a_library_tag(self, node: Node, found: Reads) -> None:
        assert Reading().nodelist(NodeList([node])) == found

    def test_a_template_reached_twice_is_walked_once(self) -> None:
        template = Template("{{ a }}")
        reading = Reading()
        first = reading.template(template)
        assert first == Reads(frozenset({"a"}))
        assert reading.at(None).template(template) is first
        assert reading.at(Path("/other.djx")).template(template) is not first


class TestDeclaredReads:
    """An area declares the reads of a node class or of a tag function."""

    def test_an_undeclared_node_reads_any_name(self) -> None:
        node = _Probe(_expression("a"))
        assert Reading().nodelist(NodeList([node])) == opaque(node)
        assert node_label(node) == _PROBE

    @pytest.mark.usefixtures("declared")
    @pytest.mark.parametrize("kind", [_Probe, _Derived], ids=["class", "subclass"])
    def test_a_declared_class_answers_for_its_subclasses(
        self, kind: type[_Probe]
    ) -> None:
        register_node_reads(_Probe, own_reads)
        node = kind(_expression("a|default:b"))
        assert Reading().nodelist(NodeList([node])) == Reads(frozenset({"a", "b"}))

    @pytest.mark.usefixtures("declared")
    def test_a_declared_tag_function_wins_over_its_node_class(self) -> None:
        register_node_reads(_tag, own_reads)
        node = SimpleNode(_tag, True, [_expression("a")], {}, None)
        assert Reading().nodelist(NodeList([node])) == Reads(frozenset({"a"}))

    @pytest.mark.usefixtures("declared")
    def test_a_registration_draws_a_version(self) -> None:
        version = node_reads.version
        register_node_reads(_Probe, own_reads)
        assert node_reads.version != version

    @pytest.mark.usefixtures("declared")
    def test_a_clear_keeps_the_django_nodes(self) -> None:
        register_node_reads(_Probe, own_reads)
        node_reads.clear()
        assert node_reads.reader(_Probe(_expression("a"))) is None
        assert _read("{{ a }}") == Reads(frozenset({"a"}))

    def test_every_framework_node_declares_its_reads(self) -> None:
        for name in module_names():
            importlib.import_module(name)
        kinds = {
            f"{kind.__module__}.{kind.__qualname__}": kind
            for kind in _subclasses(Node)
            if kind.__module__.startswith("next.")
        }
        undeclared = {
            name
            for name, kind in kinds.items()
            if not any(base in node_reads._readers for base in kind.__mro__)
        }
        assert kinds
        assert undeclared == set(_OPAQUE_NODES)

    def test_reads_join(self) -> None:
        joined = Reads(frozenset({"a"})) | Reads(frozenset({"b"}), frozenset({_PROBE}))
        assert joined == Reads(frozenset({"a", "b"}), frozenset({_PROBE}))
        assert joined.every
