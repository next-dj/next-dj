from pathlib import Path

import pytest

from next.forms.checks import check_forms_outside_protocol
from tests.support import write_page
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import zone_body
from tests.support.cases.protocol import LEAF, OUTSIDE, PROTOCOL_CASES, ProtocolCase
from tests.support.checks import located, run_check, write_files


_ACTION = (
    "\nfrom next.forms import action\n\n\n"
    '@action("save_note"{scope})\n'
    "def save_note():\n"
    "    return None\n"
)
_PAGE_ACTION = _ACTION.format(scope="")
_SHARED_ACTION = _ACTION.format(scope=', scope="shared"')
_FORM = '{% form "save_note" %}{% endform %}'
_RENDER = "\n\ndef render(request):\n    return 'ok'\n"


class TestFormsOutsideProtocol:
    """next.forms.E032 names an action or a form of a page outside the protocol."""

    @pytest.mark.parametrize("case", PROTOCOL_CASES, ids=lambda c: c.id)
    def test_a_form_follows_the_nearest_declaration(
        self, root: Path, case: ProtocolCase
    ) -> None:
        case.write(root, _FORM)

        messages = run_check(check_forms_outside_protocol, root)

        assert located(messages, root) == (
            [("next.forms.E032", LEAF)] if case.outside else []
        )

    @pytest.mark.parametrize(
        ("source", "body", "found"),
        [
            pytest.param("", "<p>x</p>", None, id="neither"),
            pytest.param(
                _PAGE_ACTION, "<p>x</p>", "owns the actions 'save_note'", id="action"
            ),
            pytest.param(
                "", _FORM, "renders a {% form %} in its composed template", id="form"
            ),
            pytest.param(
                _PAGE_ACTION,
                _FORM,
                "owns the actions 'save_note' and renders a {% form %} in its composed "
                "template",
                id="both",
            ),
            pytest.param(_SHARED_ACTION, "<p>x</p>", None, id="shared-action"),
            pytest.param(_RENDER, _FORM, None, id="render-form"),
            pytest.param(
                f"{_PAGE_ACTION}{_RENDER}",
                _FORM,
                "owns the actions 'save_note'",
                id="render-action",
            ),
        ],
    )
    def test_the_message_names_what_posts(
        self, root: Path, source: str, body: str, found: str | None
    ) -> None:
        write_page(root, "hidden", f"{OUTSIDE}{source}", body=body)

        messages = run_check(check_forms_outside_protocol, root)

        assert [message.id for message in messages] == (
            [] if found is None else ["next.forms.E032"]
        )
        assert all(f"the protocol and {found}. " in m.msg for m in messages)

    @pytest.mark.parametrize(
        ("cut", "flagged"),
        [
            pytest.param({}, [("next.forms.E032", "hidden/page.py")], id="wrapped"),
            pytest.param(
                {"hidden/layout.djx": "{% layout root %}<p>{% template %}</p>"},
                [],
                id="cut-away",
            ),
        ],
    )
    def test_a_form_of_a_layout(
        self, root: Path, cut: dict[str, str], flagged: list[tuple[str, str]]
    ) -> None:
        write_files(root, {"layout.djx": f"{_FORM}{{% template %}}", **cut})
        write_page(root, "open")
        write_page(root, "hidden", OUTSIDE, body="<p>x</p>")

        messages = run_check(check_forms_outside_protocol, root)

        assert located(messages, root) == flagged

    def test_an_intercept_is_judged_by_its_target(self, root: Path) -> None:
        write_page(root, "photo", f'{PAGE_HEAD}{_PAGE_ACTION}\n\ntemplate = "photo"\n')
        write_page(root, "(.)photo", OUTSIDE, body=f"{zone_body('peek')}{_FORM}")

        assert run_check(check_forms_outside_protocol, root) == []
