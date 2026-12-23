import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from django import forms
from django.contrib.auth.models import Group
from django.db import connection
from django.template.base import VariableNode
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import resolve

from next.assets.runtime import CSRF_PAYLOAD_KEY
from next.deps import RegisteredParameterProvider
from next.deps.objects import SCOPE_DEPENDENCY
from next.forms.dispatch.responses import ActionOutcome, ActionOutcomeKind
from next.forms.manager import form_action_manager
from next.forms.uid import ORIGIN_FIELD_NAME
from next.marks import ContainerNode
from next.pages.manager import page
from next.partial import Patches, UndeclaredReadError, shape_partial
from next.partial.errors import ReservedContextKeyError, UnknownContextNameError
from next.partial.headers import partial_intent
from next.partial.registry import zones_of
from next.partial.shaping import ActionRef, shape_validate
from next.reads import NOTHING, Reads, node_reads, register_node_reads
from next.testing import NextClient, boundary_errors, envelope_of
from tests.support import bound_dependency, partial_request, routed, write_page
from tests.support.access import CONTEXT_CALLS, PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.partial_requests import partial_meta
from tests.support.statements import group_reads


ZONED_PAGE = Path(__file__).resolve().parent.parent / "site_pages" / "zoned" / "page.py"
FLAG_CONTEXT = {"op": "context", "data": {"flag": True}}


class _NameForm(forms.Form):
    name = forms.CharField()


def _zoned_action(zone: str = "alpha"):
    """Return a partial action POST from the zoned page naming one of its zones."""
    return RequestFactory().post(
        "/_next/form/x/",
        data={ORIGIN_FIELD_NAME: "/zoned/"},
        **partial_meta(zones=zone),
    )


def _ops(response) -> list[dict[str, object]]:
    return json.loads(response.content)["ops"]


class TestZoneMorphContext:
    """`morph(zone=...)` carries the zone's client context as a zone GET does."""

    def test_the_context_op_matches_the_zone_get(self) -> None:
        envelope = Patches(partial_request()).morph(zone="alpha").envelope()
        get = envelope_of(NextClient().get_zones("/zoned/", "alpha"))
        built = [op.as_dict() for op in envelope.ops]
        assert built[1:] == [op for op in get.ops if op["op"] == "context"]
        assert built[1:] == [FLAG_CONTEXT]

    def test_the_context_follows_the_morph(self) -> None:
        envelope = Patches(partial_request()).morph(zone="alpha").envelope()
        assert [op.op for op in envelope.ops] == ["morph", "context"]

    def test_context_false_sends_none(self) -> None:
        envelope = (
            Patches(partial_request()).morph(zone="alpha", context=False).envelope()
        )
        assert [op.op for op in envelope.ops] == ["morph"]

    def test_a_mapping_merges_over_the_zone_context_in_one_op(self) -> None:
        envelope = (
            Patches(partial_request())
            .morph(zone="alpha", context={"flag": False})
            .envelope()
        )
        assert [op.as_dict() for op in envelope.ops][1:] == [
            {"op": "context", "data": {"flag": False}}
        ]

    def test_an_explicit_context_right_after_merges_into_the_zone_op(self) -> None:
        envelope = (
            Patches(partial_request())
            .morph(zone="alpha")
            .context(flag=False)
            .envelope()
        )
        assert [op.as_dict() for op in envelope.ops][1:] == [
            {"op": "context", "data": {"flag": False}}
        ]

    def test_an_explicit_context_after_another_op_stays_separate(self) -> None:
        envelope = (
            Patches(partial_request())
            .morph(zone="alpha")
            .toast("saved")
            .context(flag=False)
            .envelope()
        )
        assert [op.op for op in envelope.ops] == [
            "morph",
            "context",
            "toast",
            "context",
        ]

    def test_a_merged_context_still_validates_its_names(self) -> None:
        patches = Patches(partial_request()).morph(zone="alpha")
        with pytest.raises(UnknownContextNameError):
            patches.context(nope=1)

    def test_a_mapping_naming_no_serialize_provider_raises(self) -> None:
        with pytest.raises(UnknownContextNameError):
            Patches(partial_request()).morph(zone="alpha", context={"greeting": "x"})

    def test_a_mapping_naming_a_reserved_key_raises(self) -> None:
        with pytest.raises(ReservedContextKeyError):
            Patches(partial_request()).morph(
                zone="alpha", context={CSRF_PAYLOAD_KEY: "x"}
            )

    def test_a_page_without_serialize_providers_sends_no_context(self) -> None:
        envelope = (
            Patches(partial_request(origin="/formzone/"))
            .morph(zone="editor")
            .envelope()
        )
        assert [op.op for op in envelope.ops] == ["morph"]

    def test_the_foreign_route_keeps_its_morph_alone(self) -> None:
        envelope = (
            Patches(partial_request()).morph(zone="alpha", page=ZONED_PAGE).envelope()
        )
        assert [op.op for op in envelope.ops] == ["morph"]


class TestContextKeywordRefusals:
    """`context=` belongs to the zone route and any other route refuses it."""

    @pytest.mark.parametrize("value", [False, {"flag": False}], ids=["off", "map"])
    def test_the_target_route_refuses_it(self, value: object) -> None:
        with pytest.raises(TypeError, match=r"\['context'\]"):
            Patches.versioned("v1").morph({"id": "x"}, "<p></p>", context=value)

    def test_the_form_route_refuses_it(self) -> None:
        with pytest.raises(TypeError, match=r"\['context'\]"):
            Patches.versioned("v1").morph(
                form="u1", html="<form></form>", context=False
            )

    def test_the_foreign_route_refuses_it(self) -> None:
        with pytest.raises(TypeError, match=r"\['context'\]"):
            Patches(partial_request()).morph(
                zone="alpha", page=ZONED_PAGE, context=False
            )

    def test_the_default_value_is_accepted_anywhere(self) -> None:
        envelope = (
            Patches.versioned("v1").morph({"id": "x"}, "<p></p>", context=True)
        ).envelope()
        assert [op.op for op in envelope.ops] == ["morph"]


class TestActionResponseContext:
    """An action answering with a zone morph carries the zone's client context."""

    def test_an_invalid_submission_carries_it(self) -> None:
        form = _NameForm(data={})
        form.is_valid()
        outcome = ActionOutcome(
            kind=ActionOutcomeKind.INVALID,
            action_name="x",
            uid="u1",
            form=form,
            page_path=ZONED_PAGE,
        )
        backend = form_action_manager.default_backend
        ops = _ops(shape_partial(backend, _zoned_action(), outcome))
        assert [op["op"] for op in ops] == ["morph", "context"]
        assert ops[1] == FLAG_CONTEXT

    def test_the_success_funnel_carries_it(self) -> None:
        outcome = ActionOutcome(kind=ActionOutcomeKind.RESULT, action_name="x")
        backend = form_action_manager.default_backend
        ops = _ops(shape_partial(backend, _zoned_action(), outcome))
        assert [op["op"] for op in ops] == ["morph", "context"]
        assert ops[1] == FLAG_CONTEXT

    def test_a_validate_pass_leaves_the_client_context_alone(self) -> None:
        request = _zoned_action()
        response = shape_validate(
            form_action_manager.default_backend,
            request,
            _NameForm(data={}),
            partial_intent(request),
            ActionRef(action_name="x", uid="u1"),
        )
        assert [op["op"] for op in _ops(response)] == ["morph"]


_INHERITED = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("inherited_read", inherit_context=True)\n'
    "def inherited_read():\n"
    '    return note_call("inherited_read")\n\n\n'
    '@context("inherited_unread", inherit_context=True)\n'
    "def inherited_unread():\n"
    '    return note_call("inherited_unread")\n'
)
_BOARD = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("gate", guard=True)\n'
    "def gate():\n"
    '    return note_call("gate")\n\n\n'
    '@context("flag", serialize=True)\n'
    "def flag():\n"
    '    return note_call("flag")\n\n\n'
    '@context("heading")\n'
    "def heading():\n"
    '    return note_call("heading")\n\n\n'
    '@context("base")\n'
    "def base():\n"
    '    return note_call("base")\n\n\n'
    '@context("label")\n'
    "def label(base):\n"
    '    return note_call("label") + " " + base\n\n\n'
    '@context("inner_note")\n'
    "def inner_note():\n"
    '    return note_call("inner_note")\n\n\n'
    '@context("note")\n'
    "def note():\n"
    '    return note_call("note")\n\n\n'
    "@context\n"
    "def spread():\n"
    '    return {"spread_a": note_call("spread")}\n'
)
_BOARD_BODY = (
    "<h1>{{ heading }}</h1>"
    '{% zone "main" %}<p>{{ label }} {{ inherited_read }} {{ spread_a }}</p>'
    '{% zone "inner" %}<i>{{ inner_note }}</i>{% endzone %}{% endzone %}'
    '{% zone "aside" %}<b>{{ note }}</b>{% endzone %}'
)
_BOARD_HTML = {
    "main": (
        '<div data-next-zone="main"><p>label base inherited_read spread</p>'
        '<div data-next-zone="inner"><i>inner_note</i></div></div>'
    ),
    "inner": '<div data-next-zone="inner"><i>inner_note</i></div>',
    "aside": '<div data-next-zone="aside"><b>note</b></div>',
}
_BOARD_STEPS = frozenset(
    {
        "gate",
        "flag",
        "heading",
        "base",
        "label",
        "inner_note",
        "note",
        "spread",
        "inherited_read",
        "inherited_unread",
    }
)
_BOARD_CONTEXT = {"op": "context", "data": {"flag": "flag"}}
_MAIN_READS = frozenset({"base", "label", "inherited_read", "spread", "inner_note"})

_SHELL = "<!DOCTYPE html><html><head></head><body>{% template %}</body></html>"
_SERVED = frozenset({"gate", "flag"})
_MAIN_RUN = _SERVED | _MAIN_READS
_INNER_RUN = _SERVED | {"inner_note"}
_ASIDE_RUN = _SERVED | {"note"}

_ITEM = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("title")\n'
    "def title():\n"
    '    return note_call("title")\n\n\n'
    "@context\n"
    "def extra():\n"
    '    return {"extra": note_call("extra")}\n'
)
_JOB = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("interval")\n'
    "def interval():\n"
    '    note_call("interval")\n'
    '    return "2s"\n\n\n'
    '@context("finished")\n'
    "def finished():\n"
    '    note_call("finished")\n'
    "    return True\n\n\n"
    '@context("other")\n'
    "def other():\n"
    '    return note_call("other")\n'
)
_FRAGILE = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("broken")\n'
    "def broken():\n"
    '    note_call("broken")\n'
    '    raise ValueError("broken")\n\n\n'
    '@context("fine")\n'
    "def fine():\n"
    '    return note_call("fine")\n'
)
_LABELLED = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("label")\n'
    "def label():\n"
    '    return note_call("label")\n'
)

_PEEK = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("base")\n'
    "def base() -> str:\n"
    '    return note_call("base")\n\n\n'
    '@context("label")\n'
    "def label(base: str) -> str:\n"
    '    return note_call("label") + " " + base\n\n\n'
    "@page.metadata\n"
    "def head(label: str) -> dict[str, str]:\n"
    '    return {"title": label}\n'
)

# A sync page answers through `render_plain_zones`, an async one through `render_zone`.
_SHAPES = pytest.mark.parametrize("shape", ["sync", "async"])


@pytest.fixture()
def ran() -> Iterator[list[str]]:
    CONTEXT_CALLS.clear()
    yield CONTEXT_CALLS
    CONTEXT_CALLS.clear()


def _shaped(source: str, shape: str) -> str:
    return source if shape == "sync" else source.replace("def ", "async def ")


def _board(root: Path, shape: str) -> None:
    write_page(root, "", _INHERITED)
    write_page(root, "board", _shaped(_BOARD, shape), body=_BOARD_BODY)


def _beside(root: Path, trail: str, name: str, text: str) -> None:
    (root / trail / name).write_text(text)


def _zone_get(root: Path, url: str, zones: tuple[str, ...]):
    with routed(root):
        return envelope_of(NextClient().get_zones(url, zones))


def _full_get(root: Path, url: str) -> str:
    with routed(root):
        return NextClient().get(url).content.decode()


def _morph_main(root: Path):
    with routed(root):
        resolve("/board/")
        patches = Patches(partial_request(origin="/board/"))
        return patches.morph(zone="main", overrides={"label": "over"}).envelope()


class TestKeptZoneSelection:
    """Steps a zone render runs whether it picks them by binding or by what it reads."""

    @_SHAPES
    @pytest.mark.parametrize(
        ("zones", "read"),
        [
            pytest.param(("main",), _MAIN_READS, id="main"),
            pytest.param(("inner",), frozenset({"inner_note"}), id="nested"),
            pytest.param(("aside",), frozenset({"note"}), id="aside"),
            pytest.param(("main", "aside"), _MAIN_READS | {"note"}, id="batch"),
        ],
    )
    def test_the_steps_a_zone_reads_run_with_their_closure(
        self,
        root: Path,
        ran: list[str],
        shape: str,
        zones: tuple[str, ...],
        read: frozenset[str],
    ) -> None:
        _board(root, shape)

        envelope = _zone_get(root, "/board/", zones)

        assert read <= set(ran)
        assert [envelope.html_for_zone(zone) for zone in zones] == [
            _BOARD_HTML[zone] for zone in zones
        ]

    @_SHAPES
    @pytest.mark.parametrize("zone", ["main", "inner", "aside"])
    def test_guard_and_serialize_steps_run_on_every_zone_get(
        self, root: Path, ran: list[str], shape: str, zone: str
    ) -> None:
        _board(root, shape)

        envelope = _zone_get(root, "/board/", (zone,))

        assert {"gate", "flag"} <= set(ran)
        assert [op for op in envelope.ops if op["op"] == "context"] == [_BOARD_CONTEXT]

    @_SHAPES
    def test_a_full_render_runs_every_step(
        self, root: Path, ran: list[str], shape: str
    ) -> None:
        _board(root, shape)

        content = _full_get(root, "/board/")

        assert set(ran) == _BOARD_STEPS
        assert f"<h1>heading</h1>{_BOARD_HTML['main']}{_BOARD_HTML['aside']}" in content

    @_SHAPES
    def test_a_morph_override_wins_over_its_step(
        self, root: Path, ran: list[str], shape: str
    ) -> None:
        _board(root, shape)

        envelope = _morph_main(root)

        assert {"gate", "flag", "inherited_read", "spread", "inner_note"} <= set(ran)
        assert envelope.ops[0].html == _BOARD_HTML["main"].replace("label base", "over")
        assert [op.as_dict() for op in envelope.ops[1:]] == [_BOARD_CONTEXT]

    @pytest.mark.django_db()
    def test_an_intercept_runs_the_steps_its_metadata_reads(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "photo/[int:pk]", PAGE_HEAD, body="<p>photo</p>")
        write_page(root, "(.)photo/[int:pk]", PAGE_HEAD + _PEEK, body=zone_body("peek"))

        envelope = _zone_get(root, "/photo/3/", ("peek",))

        (head,) = [op for op in envelope.ops if op["op"] == "meta"]
        assert {"base", "label"} <= set(ran)
        assert head["title"] == "label base"
        assert envelope.html_for_zone("peek") == '<div data-next-zone="peek">peek</div>'


@pytest.mark.usefixtures("framework_providers")
class TestReadZoneSelection:
    """A zone render runs the steps its zones read, its guards and published values."""

    @_SHAPES
    @pytest.mark.parametrize(
        ("zones", "steps"),
        [
            pytest.param(("main",), _MAIN_RUN, id="main"),
            pytest.param(("inner",), _INNER_RUN, id="nested"),
            pytest.param(("aside",), _ASIDE_RUN, id="aside"),
            pytest.param(("main", "aside"), _MAIN_RUN | _ASIDE_RUN, id="batch"),
        ],
    )
    def test_a_zone_get_runs_only_what_its_zones_read(
        self,
        root: Path,
        ran: list[str],
        shape: str,
        zones: tuple[str, ...],
        steps: frozenset[str],
    ) -> None:
        _board(root, shape)

        _zone_get(root, "/board/", zones)

        assert set(ran) == steps

    @_SHAPES
    def test_a_morph_leaves_out_the_step_of_an_overridden_key(
        self, root: Path, ran: list[str], shape: str
    ) -> None:
        _board(root, shape)

        _morph_main(root)

        assert set(ran) == _SERVED | {"inherited_read", "spread", "inner_note"}

    @pytest.mark.parametrize(
        ("body", "steps"),
        [
            pytest.param("{{ title }}", {"title"}, id="keyed"),
            pytest.param("{{ pk }}", {"extra"}, id="url-kwarg"),
            pytest.param("{{ title }} {{ extra }}", {"title", "extra"}, id="uncovered"),
            pytest.param("{{ request.path }}", set(), id="given"),
            pytest.param("{{ block.super }}", {"title", "extra"}, id="opaque-node"),
        ],
    )
    def test_a_keyless_step_runs_for_a_name_no_key_covers(
        self, root: Path, ran: list[str], body: str, steps: set[str]
    ) -> None:
        zone = '{% zone "row" %}' + body + "{% endzone %}"
        write_page(root, "item/[int:pk]", _ITEM, body=zone)

        _zone_get(root, "/item/3/", ("row",))

        assert set(ran) == steps

    def test_the_wrapper_expressions_pick_their_steps(
        self, root: Path, ran: list[str]
    ) -> None:
        zone = '{% zone "job" poll=interval close=finished %}<p>job</p>{% endzone %}'
        write_page(root, "job", _JOB, body=zone)

        envelope = _zone_get(root, "/job/", ("job",))

        assert set(ran) == {"interval", "finished"}
        assert envelope.html_for_zone("job") == (
            '<div data-next-zone="job" data-next-poll="2000" data-next-close="true">'
            "<p>job</p></div>"
        )

    def test_a_zone_holding_an_active_link_container_selects_by_reads(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "", _INHERITED)
        zone = '{% zone "board" %}<nav><a href="/x/">{{ label }}</a></nav>{% endzone %}'
        page_file = write_page(root, "labelled", _LABELLED, body=zone)

        with routed(root):
            envelope = envelope_of(NextClient().get_zones("/labelled/", "board"))
            template = page.composed_template_for(page_file)
            body = zones_of(template, page_file)["board"].partial.nodelist

        assert body.get_nodes_by_type(ContainerNode)
        assert set(ran) == {"label"}
        assert "label</a></nav>" in envelope.html_for_zone("board")

    @pytest.mark.django_db()
    def test_an_intercept_whose_metadata_reads_any_key_runs_every_step(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "photo/[int:pk]", PAGE_HEAD, body="<p>photo</p>")
        source = PAGE_HEAD + _PEEK + _LABELLED.replace("label", "other")
        write_page(root, "(.)photo/[int:pk]", source, body=zone_body("peek"))

        class Label(RegisteredParameterProvider):
            def can_handle(self, param, context) -> bool:
                return param.name == "label"

            def resolve(self, param, context) -> object:
                return "provided"

        _zone_get(root, "/photo/3/", ("peek",))

        assert set(ran) == {"base", "label", "other"}

    @pytest.mark.django_db()
    def test_a_repeated_request_runs_the_same_steps(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "photo/[int:pk]", PAGE_HEAD, body="<p>photo</p>")
        write_page(root, "(.)photo/[int:pk]", PAGE_HEAD + _PEEK, body=zone_body("peek"))

        with routed(root):
            client = NextClient()
            first = envelope_of(client.get_zones("/photo/3/", "peek"))
            second = envelope_of(client.get_zones("/photo/3/", "peek"))

        assert ran == ["base", "label", "base", "label"]
        assert first.ops == second.ops

    @pytest.mark.parametrize(
        ("trail", "source", "read", "url"),
        [
            pytest.param(
                "item/[int:pk]", _ITEM, "title", "/item/3/", id="keyless-left-out"
            ),
            pytest.param("labelled", _LABELLED, "label", "/labelled/", id="every-step"),
        ],
    )
    def test_a_loud_render_of_declared_reads_renders(
        self, root: Path, ran: list[str], trail: str, source: str, read: str, url: str
    ) -> None:
        write_page(
            root, trail, source, body='{% zone "z" %}{{ ' + read + " }}{% endzone %}"
        )

        with routed(root, STRICT_LOADING=True):
            envelope = envelope_of(NextClient().get_zones(url, "z"))

        assert ran == [read]
        assert envelope.html_for_zone("z") == f'<div data-next-zone="z">{read}</div>'


def _reads_nothing(_node: object, _reading: object) -> Reads:
    return NOTHING


@pytest.fixture()
def blind_variables() -> Iterator[None]:
    held = dict(node_reads._readers)
    register_node_reads(VariableNode, _reads_nothing)
    yield
    node_reads._readers = held
    node_reads.changed()


_BLIND_BODY = (
    '{% zone "main" %}<p>{{ request.method }}{{ missing }}{{ label }}</p>{% endzone %}'
)


@pytest.mark.usefixtures("framework_providers", "blind_variables")
class TestReadGuard:
    """A render failing loudly refuses a read the nodes of its zone left undeclared."""

    def test_a_loud_render_names_the_key_the_zone_left_out(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "labelled", _LABELLED, body=_BLIND_BODY)

        with (
            routed(root, STRICT_LOADING=True),
            pytest.raises(UndeclaredReadError) as caught,
        ):
            NextClient().get_zones("/labelled/", "main")

        assert (caught.value.key, caught.value.zones, caught.value.step) == (
            "label",
            ("main",),
            "label",
        )
        assert ran == []

    def test_a_quiet_render_leaves_the_value_out(
        self, root: Path, ran: list[str]
    ) -> None:
        write_page(root, "labelled", _LABELLED, body=_BLIND_BODY)

        envelope = _zone_get(root, "/labelled/", ("main",))

        assert (
            envelope.html_for_zone("main")
            == '<div data-next-zone="main"><p>GET</p></div>'
        )
        assert ran == []


def _bounded_board(root: Path, shape: str, boundary: str) -> None:
    (root / "layout.djx").write_text(_SHELL)
    _board(root, shape)
    _beside(root, "board", boundary, "<p>boundary</p>")


@pytest.mark.usefixtures("framework_providers")
class TestBoundaryZoneSelection:
    """A zone render inside a `loading.djx` or an `error.djx` runs what it reads."""

    @_SHAPES
    @pytest.mark.parametrize("boundary", ["loading.djx", "error.djx"])
    @pytest.mark.parametrize(
        ("zone", "steps"),
        [
            pytest.param("inner", _INNER_RUN, id="nested"),
            pytest.param("aside", _ASIDE_RUN, id="aside"),
        ],
    )
    def test_a_zone_get_runs_only_what_it_reads(
        self,
        root: Path,
        ran: list[str],
        shape: str,
        boundary: str,
        zone: str,
        steps: frozenset[str],
    ) -> None:
        _bounded_board(root, shape, boundary)

        _zone_get(root, "/board/", (zone,))

        assert set(ran) == steps

    @_SHAPES
    def test_a_full_render_of_a_deferred_page_runs_every_step(
        self, root: Path, ran: list[str], shape: str
    ) -> None:
        _bounded_board(root, shape, "loading.djx")

        with routed(root):
            NextClient().get_stream("/board/")

        assert set(ran) == _BOARD_STEPS

    def test_the_error_ui_around_a_zone_runs_what_it_reads(
        self, root: Path, ran: list[str]
    ) -> None:
        _bounded_board(root, "sync", "error.djx")
        _beside(root, "board", "error.djx", "<p>{{ heading }} {{ error }}</p>")

        _zone_get(root, "/board/", ("inner",))

        assert set(ran) == _INNER_RUN | {"heading"}

    @_SHAPES
    @pytest.mark.parametrize(
        ("zone", "steps", "shown"),
        [
            pytest.param("ok", {"fine"}, "fine", id="unread"),
            pytest.param("bad", {"broken"}, "<p>boundary</p>", id="read"),
        ],
    )
    def test_a_failing_step_fails_only_the_zone_reading_it(
        self,
        root: Path,
        ran: list[str],
        shape: str,
        zone: str,
        steps: set[str],
        shown: str,
    ) -> None:
        (root / "layout.djx").write_text(_SHELL)
        body = '{% zone "ok" %}{{ fine }}{% endzone %}{% zone "bad" %}{{ broken }}{% endzone %}'
        write_page(root, "fragile", _shaped(_FRAGILE, shape), body=body)
        _beside(root, "fragile", "error.djx", "<p>boundary</p>")

        with boundary_errors("render"):
            envelope = _zone_get(root, "/fragile/", (zone,))

        assert set(ran) == steps
        assert shown in envelope.html_for_zone(zone)


_LINE_TOP = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("site", inherit_context=True)\n'
    "def site():\n"
    '    return note_call("site")\n'
)
_LINE_HOST = _LINE_TOP.replace("site", "menu")
_LINE_TARGET = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("gate", guard=True)\n'
    "def gate():\n"
    '    return note_call("gate")\n\n\n'
    '@context("title")\n'
    "def title():\n"
    '    return note_call("title")\n\n\n'
    '@context("payload", serialize=True)\n'
    "def payload():\n"
    '    return note_call("payload")\n\n\n'
    '@context("unread")\n'
    "def unread():\n"
    '    return note_call("unread")\n\n\n'
    "@page.metadata\n"
    "def head(title):\n"
    '    return {"title": title}\n'
)
_LINE_MODAL = (
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("flag", serialize=True)\n'
    "def flag():\n"
    '    return note_call("flag")\n\n\n'
    '@context("lanes")\n'
    "def lanes():\n"
    '    return note_call("lanes")\n'
)
_LINE_BODY = (
    '{% zone "peek" %}{{ title }}|{{ site }}|{{ menu }}|{{ lanes }}{% endzone %}'
)


@pytest.mark.django_db()
@pytest.mark.usefixtures("framework_providers")
class TestInterceptLine:
    """A zone of an intercept reads the target line and runs what it reads of it."""

    @_SHAPES
    @pytest.mark.parametrize(
        ("own_meta", "title"),
        [
            pytest.param("", "title", id="target-head"),
            pytest.param('metadata = {"title": "Peek"}\n', "Peek", id="own-head"),
        ],
    )
    def test_the_zone_reads_the_target_and_publishes_its_own(
        self, root: Path, ran: list[str], shape: str, own_meta: str, title: str
    ) -> None:
        write_page(root, "", _shaped(_LINE_TOP, shape))
        write_page(root, "shop", _shaped(_LINE_HOST, shape))
        target_source = PAGE_HEAD + _shaped(_LINE_TARGET, shape)
        write_page(root, "photo/[int:pk]", target_source, body="<p>photo</p>")
        modal_source = PAGE_HEAD + own_meta + _shaped(_LINE_MODAL, shape)
        write_page(root, "shop/(...)photo/[int:pk]", modal_source, body=_LINE_BODY)

        envelope = _zone_get(root, "/photo/3/", ("peek",))

        assert set(ran) == {"gate", "title", "site", "lanes", "flag"}
        assert envelope.html_for_zone("peek") == (
            '<div data-next-zone="peek">title|site||lanes</div>'
        )
        assert [op for op in envelope.ops if op["op"] == "context"] == [
            {"op": "context", "data": {"flag": "flag"}}
        ]
        (head,) = [op for op in envelope.ops if op["op"] == "meta"]
        assert head["title"] == title


_ROWS = (
    "from django.contrib.auth.models import Group\n"
    "from next.deps import DObject\n"
    "from next.pages import context\n"
    "from tests.support.access import note_call\n\n\n"
    '@context("checked"{guard})\n'
    "def checked(group: DObject[Group]) -> str:\n"
    '    return note_call("checked")\n\n\n'
    '@context("shown")\n'
    "def shown(group: DObject[Group]) -> str:\n"
    '    note_call("shown")\n'
    "    return group.name\n"
)
_ROWS_BODY = (
    '{% zone "named" %}<b>{{ shown }}</b>{% endzone %}'
    '{% zone "plain" %}<i>plain</i>{% endzone %}'
)
_GUARDED = ", guard=True"


def _visit(url: str, zones: tuple[str, ...] | None):
    client = NextClient()
    return client.get(url) if zones is None else client.get_zones(url, zones)


@pytest.mark.django_db()
@pytest.mark.usefixtures("framework_providers", "scoped_models", "group_scope")
class TestRowSteps:
    """A `DObject` row loads at the admission, and a body runs only for its read."""

    @pytest.fixture()
    def group_scope(self) -> Iterator[None]:
        with bound_dependency(SCOPE_DEPENDENCY, lambda: "t"):
            yield

    @pytest.mark.parametrize(
        "name", [pytest.param("other:ada", id="hidden"), pytest.param(None, id="gone")]
    )
    @pytest.mark.parametrize(
        "zones",
        [
            pytest.param(None, id="page"),
            pytest.param(("named",), id="read-zone"),
            pytest.param(("plain",), id="unread-zone"),
        ],
    )
    def test_a_row_the_scope_does_not_see_answers_404_before_any_body(
        self, root: Path, ran: list[str], name: str | None, zones: tuple[str, ...]
    ) -> None:
        write_page(root, "[int:group]", _ROWS.format(guard=""), body=_ROWS_BODY)
        pk = 999 if name is None else Group.objects.create(name=name).pk

        with routed(root):
            response = _visit(f"/{pk}/", zones)

        assert (response.status_code, ran) == (404, [])

    @pytest.mark.parametrize(
        ("shape", "guard", "zones", "bodies"),
        [
            pytest.param("sync", "", None, ["checked", "shown"], id="page"),
            pytest.param("sync", "", ("named",), ["shown"], id="read-zone"),
            pytest.param("sync", "", ("plain",), [], id="unread-zone"),
            pytest.param("sync", _GUARDED, None, ["checked", "shown"], id="guard-page"),
            pytest.param(
                "sync", _GUARDED, ("named",), ["checked", "shown"], id="guard-read-zone"
            ),
            pytest.param(
                "sync", _GUARDED, ("plain",), ["checked"], id="guard-unread-zone"
            ),
            pytest.param("async", "", None, ["checked", "shown"], id="async-page"),
            pytest.param("async", "", ("named",), ["shown"], id="async-read-zone"),
            pytest.param("async", "", ("plain",), [], id="async-unread-zone"),
        ],
    )
    def test_a_body_runs_once_for_a_read_over_the_row_loaded_once(
        self,
        root: Path,
        ran: list[str],
        shape: str,
        guard: str,
        zones: tuple[str, ...] | None,
        bodies: list[str],
    ) -> None:
        source = _shaped(_ROWS.format(guard=guard), shape)
        write_page(root, "[int:group]", source, body=_ROWS_BODY)
        group = Group.objects.create(name="t:ada")

        with routed(root), CaptureQueriesContext(connection) as queries:
            response = _visit(f"/{group.pk}/", zones)

        assert response.status_code == 200
        assert sorted(ran) == bodies
        assert len(group_reads(queries)) == 1

    @pytest.mark.parametrize(
        ("name", "status", "reads"),
        [
            pytest.param("t:ada", 200, 1, id="visible"),
            pytest.param("other:ada", 404, 2, id="hidden-asks-the-target-too"),
        ],
    )
    def test_an_intercept_zone_loads_the_target_row_and_runs_no_body(
        self, root: Path, ran: list[str], name: str, status: int, reads: int
    ) -> None:
        write_page(root, "grp/[int:group]", _ROWS.format(guard=""), body=_ROWS_BODY)
        write_page(
            root,
            "(.)grp/[int:group]",
            PAGE_HEAD,
            body='{% zone "peek" %}<b>peek</b>{% endzone %}',
        )
        group = Group.objects.create(name=name)

        with routed(root), CaptureQueriesContext(connection) as queries:
            response = NextClient().get_zones(f"/grp/{group.pk}/", "peek")

        assert (response.status_code, ran) == (status, [])
        assert len(group_reads(queries)) == reads
