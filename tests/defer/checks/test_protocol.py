from pathlib import Path

import pytest

from next.defer.checks import (
    check_bundles_have_a_runtime,
    check_client_calls,
    check_defer_outside_protocol,
    check_defer_tokens,
    check_durable_jobs,
    check_idle_page_defer,
    check_prop_types,
    check_snapshot_trips,
)
from next.defer.checks.calls import mints_tokens
from next.defer.connections import ConnectionState
from tests.support import routed, write_page
from tests.support.access import COMPONENTS, PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.cases.protocol import DECLARING_CASES, LEAF, OUTSIDE, ProtocolCase
from tests.support.checks import located, run_check, write_files


_SIDES = pytest.mark.parametrize(
    ("head", "flagged"),
    [
        pytest.param(PAGE_HEAD, True, id="inside"),
        pytest.param(OUTSIDE, False, id="outside"),
    ],
)
_CARD_HEAD = "from next.components import component\n\n"
_CARD_TEMPLATE = "<b>{{ n }}</b>"


class _State(ConnectionState):
    """A connection state no test applies."""


_STATE = {"CONNECTION_STATE": [f"{__name__}.{_State.__name__}"]}


def _write_card(root: Path, head: str, body: str, module: str) -> None:
    write_files(
        root,
        {
            "home/page.py": head,
            "home/template.djx": body,
            "_components/card/component.py": f"{_CARD_HEAD}{module}",
            "_components/card/component.djx": _CARD_TEMPLATE,
        },
    )


class TestDeferOutsideProtocol:
    """next.defer.W018 names a `page.defer()` of a page outside the protocol."""

    @pytest.mark.parametrize("case", DECLARING_CASES, ids=lambda c: c.id)
    def test_the_call_follows_the_nearest_declaration(
        self, root: Path, case: ProtocolCase
    ) -> None:
        case.write(root, "<p>leaf</p>", 'page.defer(timeout="2s")\n')

        messages = run_check(check_defer_outside_protocol, root)

        assert located(messages, root) == (
            [("next.defer.W018", LEAF)] if case.outside else []
        )

    def test_a_page_without_the_call_is_silent(self, root: Path) -> None:
        write_page(root, "hidden", OUTSIDE, body="<p>x</p>")

        assert run_check(check_defer_outside_protocol, root) == []

    def test_an_intercept_is_judged_by_its_target(self, root: Path) -> None:
        write_page(root, "photo")
        write_page(root, "(.)photo", f"{OUTSIDE}page.defer()\n", body=zone_body("peek"))

        assert run_check(check_defer_outside_protocol, root) == []


class TestPageBoundaryChecks:
    """The checks of a page boundary job skip a page that renders it in place."""

    @_SIDES
    def test_an_idle_call(self, root: Path, head: str, *, flagged: bool) -> None:
        write_page(root, "home", f"{head}page.defer()\n", body="<p>x</p>")

        messages = run_check(check_idle_page_defer, root)

        assert [m.id for m in messages] == (["next.defer.W016"] if flagged else [])

    @_SIDES
    def test_a_durable_block(self, root: Path, head: str, *, flagged: bool) -> None:
        source = (
            "\nfrom django.db import transaction\n\n"
            "from next.pages import context\n\n\n"
            '@context("rows")\n'
            "def rows():\n"
            "    with transaction.atomic(durable=True):\n"
            "        return []\n"
        )
        write_files(root, {"home/loading.djx": "wait"})
        write_page(root, "home", f"{head}{source}", body="<p>{{ rows }}</p>")

        messages = run_check(check_durable_jobs, root, DEFER=_STATE)

        assert [m.id for m in messages] == (["next.defer.W010"] if flagged else [])


class TestTokenChecks:
    """The checks of a boundary token skip a page that mints none."""

    @_SIDES
    def test_a_guarded_call(self, root: Path, head: str, *, flagged: bool) -> None:
        body = '{% if a %}{% component "card" n=1 %}{% endif %}'
        _write_card(root, head, body, 'component.defer("load", props=("n",))\n')

        messages = run_check(check_client_calls, root, COMPONENT_BACKENDS=COMPONENTS)

        assert [m.id for m in messages] == (["next.defer.W004"] if flagged else [])

    @pytest.mark.parametrize("head", [PAGE_HEAD, OUTSIDE], ids=["inside", "outside"])
    def test_a_misshaped_call_is_refused_on_every_page(
        self, root: Path, head: str
    ) -> None:
        body = '{% component "card" n=1 colour="red" %}'
        _write_card(root, head, body, 'component.defer("load", props=("n",))\n')

        messages = run_check(check_client_calls, root, COMPONENT_BACKENDS=COMPONENTS)

        assert [message.id for message in messages] == ["next.defer.E004"]

    @_SIDES
    def test_a_constant_prop(self, root: Path, head: str, *, flagged: bool) -> None:
        module = (
            'component.props("n")\n\n\n'
            '@component.context("shown")\n'
            "def shown(n: int):\n"
            "    return n\n"
        )
        _write_card(root, head, '{% component "card" n="one" %}', module)

        messages = run_check(check_prop_types, root, COMPONENT_BACKENDS=COMPONENTS)

        assert [m.id for m in messages] == (["next.defer.E011"] if flagged else [])

    @_SIDES
    def test_a_snapshot_option(self, root: Path, head: str, *, flagged: bool) -> None:
        module = 'component.defer("stream", props=("n",), snapshot=False)\n'
        _write_card(root, head, '{% component "card" n=1 defer="load" %}', module)

        messages = run_check(check_snapshot_trips, root, COMPONENT_BACKENDS=COMPONENTS)

        assert [m.id for m in messages] == ([] if flagged else ["next.defer.W017"])

    @_SIDES
    def test_a_call_site_mode(self, root: Path, head: str, *, flagged: bool) -> None:
        _write_card(root, head, '{% component "card" defer="load" %}', "")

        with routed(root, COMPONENT_BACKENDS=COMPONENTS):
            assert mints_tokens() is flagged

    @_SIDES
    def test_a_shell_lifetime(self, root: Path, head: str, *, flagged: bool) -> None:
        cache = 'cache = {"public": True, "max_age": 600}\n'
        write_page(root, "home", f"{head}{cache}", body="<p>x</p>")
        tokens = {"TOKENS": {"OPTIONS": {"MAX_AGE": 60}}}

        messages = run_check(check_defer_tokens, root, DEFER=tokens)

        assert ("next.defer.W007" in [m.id for m in messages]) is flagged

    @_SIDES
    def test_a_bundle_a_zone_needs(
        self, root: Path, head: str, *, flagged: bool
    ) -> None:
        body = '{% zone "rows" reload="loading" %}<p>r</p>{% endzone %}'
        write_page(root, "home", head, body=body)

        messages = run_check(
            check_bundles_have_a_runtime,
            root,
            NEXT_JS_OPTIONS={"policy": "disabled"},
            COMPONENT_BACKENDS=COMPONENTS,
        )

        assert [m.id for m in messages] == (["next.defer.W013"] if flagged else [])
