from pathlib import Path

import pytest

from next.forms.checks import check_unknown_form_actions
from tests.support.access import COMPONENTS
from tests.support.checks import located, run_check, write_files


_PAGE = """
from next.forms import action

template = {body!r}


@action("save_note")
def save_note():
    return None
"""

_BOX = """
from next.forms import action


@action("box_ping")
def box_ping():
    return None
"""


def _tree(root: Path, body: str, box: str = "<p>box</p>") -> None:
    write_files(
        root,
        {
            "home/page.py": _PAGE.format(body=body),
            "_components/box/component.py": _BOX,
            "_components/box/component.djx": box,
        },
    )


def _check(root: Path) -> list:
    return run_check(check_unknown_form_actions, root, COMPONENT_BACKENDS=COMPONENTS)


class TestUnknownFormActions:
    """next.forms.E027 names a literal `{% form %}` action nothing registers."""

    def test_a_page_naming_an_unknown_action_is_an_error(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        _tree(root, '{% form "save_nte" %}{% endform %}')

        messages = _check(root)

        assert located(messages, root) == [("next.forms.E027", "home/page.py")]
        assert "'save_nte'" in messages[0].msg
        assert "'save_note'" in messages[0].msg

    def test_a_component_template_naming_an_unknown_action_is_an_error(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        _tree(
            root,
            "{% component 'box' %}",
            box='{% form "box_ping" %}{% endform %}{% form "box_pnig" %}{% endform %}',
        )

        messages = _check(root)

        assert located(messages, root) == [
            ("next.forms.E027", "_components/box/component.djx")
        ]
        assert "'box_pnig'" in messages[0].msg

    def test_known_variable_and_slotted_names_are_quiet(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        _tree(
            root,
            '{% form "save_note" %}{% endform %}{% form chosen %}{% endform %}'
            '{% #component "box" %}{% form "box_ping" %}{% endform %}{% /component %}',
        )

        assert _check(root) == []

    def test_a_page_scoped_action_of_another_page_is_an_error_on_a_page(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        _tree(root, '{% form "box_ping" %}{% endform %}')

        messages = _check(root)

        assert located(messages, root) == [("next.forms.E027", "home/page.py")]

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            pytest.param("save_note", [], id="target-action"),
            pytest.param(
                "save_nte", [("next.forms.E027", "(.)home/page.py")], id="unknown"
            ),
        ],
    )
    def test_an_intercept_reaches_the_actions_of_its_target(
        self, tmp_path: Path, name: str, expected: list[tuple[str, str]]
    ) -> None:
        root = tmp_path / "pages"
        _tree(root, "<p>home</p>")
        body = f'{{% zone "peek" %}}{{% form "{name}" %}}{{% endform %}}{{% endzone %}}'
        write_files(root, {"(.)home/page.py": f"template = {body!r}\n"})

        assert located(_check(root), root) == expected
