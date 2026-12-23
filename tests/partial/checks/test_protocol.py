from collections.abc import Callable
from pathlib import Path

import pytest
from django.core.checks import CheckMessage

from next.partial.checks import (
    check_duplicate_zone_names,
    check_intercept_bodies,
    check_intercept_forms_name_a_zone,
    check_intercept_zones_unique,
    check_more_has_page_window,
    check_more_zone_exists,
    check_repeated_form_has_key,
    check_with_directly_over_zone,
    check_zone_not_in_has_perm,
    check_zone_not_in_if,
    check_zone_not_in_loop,
    check_zone_outside_protocol,
    check_zone_reads_declared,
    check_zone_skeletons_shown,
)
from tests.support import write_page
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import guarded_zone_body, zone_body
from tests.support.cases.protocol import LEAF, OUTSIDE, PROTOCOL_CASES, ProtocolCase
from tests.support.checks import located, run_check, write_files


_ZONE = zone_body("rows")
_MORE = '{% more zone="rows" next=n prune=10 %}More{% endmore %}'
_ACTING = (
    "\nfrom next.forms import action\n\n\n"
    '@action("save_note")\n'
    "def save_note():\n"
    "    return None\n"
)
_GUARDED_ACTION = (
    "\nfrom next.forms import action\n"
    "from next.pages import context\n\n\n"
    '@context("allowed", guard=True)\n'
    "def allowed():\n"
    "    return True\n\n\n"
    '@action("save_note")\n'
    "def save_note():\n"
    "    return None\n"
)
_FORM = '{% form "save_note" %}{% endform %}'


class TestZoneOutsideProtocol:
    """next.partial.E024 names a page outside the protocol whose template has a zone."""

    @pytest.mark.parametrize("case", PROTOCOL_CASES, ids=lambda c: c.id)
    def test_a_zone_follows_the_nearest_declaration(
        self, root: Path, case: ProtocolCase
    ) -> None:
        case.write(root, _ZONE)

        messages = run_check(check_zone_outside_protocol, root)

        assert located(messages, root) == (
            [("next.partial.E024", LEAF)] if case.outside else []
        )

    @pytest.mark.parametrize(
        ("body", "names", "polled"),
        [
            pytest.param("<p>x</p>", None, False, id="no-zone"),
            pytest.param(zone_body("a", "b"), "'a', 'b'", False, id="two-zones"),
            pytest.param(
                '{% zone "a" poll="5s" %}a{% endzone %}', "'a'", True, id="polled"
            ),
            pytest.param(f"{_ZONE}{_MORE}", "'rows', 'rows-more'", False, id="more"),
        ],
    )
    def test_the_message_names_the_zones(
        self, root: Path, body: str, names: str | None, *, polled: bool
    ) -> None:
        write_page(root, "hidden", OUTSIDE, body=body)

        messages = run_check(check_zone_outside_protocol, root)

        assert [message.id for message in messages] == (
            [] if names is None else ["next.partial.E024"]
        )
        assert all(f"declares the zones {names}. " in m.msg for m in messages)
        assert all(("poll=" in m.msg) is polled for m in messages)

    @pytest.mark.parametrize(
        ("source", "files", "flagged"),
        [
            pytest.param('template = "x"\n', {}, True, id="wrapped"),
            pytest.param(
                'template = "x"\n',
                {"hidden/layout.djx": "{% layout root %}<p>{% template %}</p>"},
                False,
                id="cut-away",
            ),
            pytest.param(
                "\n\ndef render(request):\n    return 'x'\n", {}, False, id="render"
            ),
        ],
    )
    def test_a_zone_of_a_layout(
        self, root: Path, source: str, files: dict[str, str], *, flagged: bool
    ) -> None:
        write_files(root, {"layout.djx": f"{_ZONE}{{% template %}}", **files})
        write_page(root, "open")
        write_page(root, "hidden", f"{OUTSIDE}{source}")

        messages = run_check(check_zone_outside_protocol, root)

        assert located(messages, root) == (
            [("next.partial.E024", "hidden/page.py")] if flagged else []
        )

    @pytest.mark.parametrize(
        "target", [PAGE_HEAD, OUTSIDE], ids=["target-inside", "target-outside"]
    )
    def test_an_intercept_is_left_to_its_own_check(
        self, root: Path, target: str
    ) -> None:
        write_page(root, "photo", target, body="<p>photo</p>")
        write_page(root, "(.)photo", OUTSIDE, body=_ZONE)

        assert run_check(check_zone_outside_protocol, root) == []


class TestPartialRenderChecks:
    """The checks of a partial render skip a page outside the protocol."""

    @pytest.mark.parametrize(
        ("check", "body", "files"),
        [
            pytest.param(check_duplicate_zone_names, _ZONE * 2, {}, id="duplicate"),
            pytest.param(
                check_zone_not_in_loop,
                f"{{% for n in rows %}}{_ZONE}{{% endfor %}}",
                {},
                id="loop",
            ),
            pytest.param(check_zone_not_in_if, guarded_zone_body("rows"), {}, id="if"),
            pytest.param(
                check_zone_not_in_has_perm,
                f'{{% has_perm "auth.view_user" %}}{_ZONE}{{% endhas_perm %}}',
                {},
                id="has-perm",
            ),
            pytest.param(
                check_with_directly_over_zone,
                f"{{% with a=1 %}}{_ZONE}{{% endwith %}}",
                {},
                id="with",
            ),
            pytest.param(
                check_zone_skeletons_shown,
                guarded_zone_body("rows"),
                {"hidden/loading.rows.djx": "wait"},
                id="skeleton",
            ),
            pytest.param(check_more_zone_exists, _MORE, {}, id="more-zone"),
            pytest.param(
                check_more_has_page_window, f"{_ZONE}{_MORE}", {}, id="more-window"
            ),
            pytest.param(
                check_repeated_form_has_key,
                f"{{% for n in rows %}}{_FORM}{{% endfor %}}",
                {},
                id="looped-form",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("head", "flagged"),
        [
            pytest.param(PAGE_HEAD, True, id="inside"),
            pytest.param(OUTSIDE, False, id="outside"),
        ],
    )
    def test_only_a_page_in_the_protocol_is_judged(
        self,
        root: Path,
        check: Callable[..., list[CheckMessage]],
        body: str,
        files: dict[str, str],
        head: str,
        *,
        flagged: bool,
    ) -> None:
        write_files(root, files)
        write_page(root, "hidden", f"{head}{_ACTING}", body=body)

        assert bool(run_check(check, root)) is flagged

    @pytest.mark.parametrize(
        ("head", "flagged"),
        [
            pytest.param(PAGE_HEAD, ["next.partial.W008"], id="inside"),
            pytest.param(OUTSIDE, [], id="outside"),
        ],
    )
    def test_undeclared_reads(self, root: Path, head: str, flagged: list[str]) -> None:
        context = (
            "\nfrom next.pages import context\n\n\n"
            '@context("n")\n'
            "def n():\n"
            "    return 1\n"
        )
        write_page(
            root,
            "hidden",
            f"{head}{context}",
            body='{% zone "rows" %}{% debug %}{% endzone %}',
        )

        messages = run_check(check_zone_reads_declared, root)

        assert [message.id for message in messages] == flagged


class TestInterceptChecks:
    """An intercept is judged by the protocol of its target, whatever it declares."""

    @pytest.mark.parametrize(
        ("check", "source", "body"),
        [
            pytest.param(check_intercept_bodies, "", "<p>no zone</p>", id="no-zone"),
            pytest.param(
                check_intercept_zones_unique, "", zone_body("shared"), id="shared-zone"
            ),
            pytest.param(
                check_intercept_forms_name_a_zone,
                _GUARDED_ACTION,
                f'{{% zone "peek" %}}{_FORM}{{% endzone %}}',
                id="zoneless-form",
            ),
        ],
    )
    @pytest.mark.parametrize(
        ("target", "own", "flagged"),
        [
            pytest.param(PAGE_HEAD, PAGE_HEAD, True, id="both-inside"),
            pytest.param(PAGE_HEAD, OUTSIDE, True, id="intercept-outside"),
            pytest.param(OUTSIDE, PAGE_HEAD, False, id="target-outside"),
        ],
    )
    def test_the_target_decides(
        self,
        root: Path,
        check: Callable[..., list[CheckMessage]],
        source: str,
        body: str,
        target: str,
        own: str,
        *,
        flagged: bool,
    ) -> None:
        write_page(root, "photo", target, body=zone_body("shared"))
        write_page(root, "(.)photo", f"{own}{source}", body=body)

        assert bool(run_check(check, root)) is flagged
