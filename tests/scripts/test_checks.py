from pathlib import Path
from unittest.mock import patch

import pytest

from next.scripts.checks import (
    check_consented_categories,
    check_consented_needs_consent,
    check_gated_blocking_scripts,
    check_script_categories,
    check_script_declarations,
    check_script_deploy,
    check_script_names,
    check_scripts_need_the_runtime,
    check_scripts_sources,
)
from next.testing import reset_check_caches
from tests.scripts.trees import write_tree
from tests.support import check_ids, routed, write_page


HEADER = "from next.scripts import Script, Strategy\nscripts = (\n"
CONSENTED = '{% #consented "ads" %}<video>{% /consented %}'


def _scripts(*declarations: str) -> str:
    return HEADER + "".join(f"    {item},\n" for item in declarations) + ")\n"


def _run(tmp_path: Path, check, scripts: str, **framework: object):
    root = write_tree(tmp_path / "pages", scripts=scripts)
    with routed(root, **framework):
        return check()


class TestSources:
    """A `scripts.py` declares an iterable of `Script` (next.scripts.E001)."""

    def test_a_broken_source_is_an_error(self, tmp_path: Path) -> None:
        messages = _run(tmp_path, check_scripts_sources, "raise RuntimeError('x')\n")
        assert check_ids(messages) == ["next.scripts.E001"]
        assert "failed to import" in messages[0].msg

    def test_a_stray_value_is_an_error(self, tmp_path: Path) -> None:
        messages = _run(tmp_path, check_scripts_sources, "scripts = 3\n")
        assert check_ids(messages) == ["next.scripts.E001"]
        assert "scripts = (Script(...), ...)" in messages[0].msg

    def test_a_valid_source_is_silent(self, tmp_path: Path) -> None:
        assert (
            _run(tmp_path, check_scripts_sources, _scripts("Script('a', init='1')"))
            == []
        )


class TestNames:
    """A tree names each script once (`next.scripts.E002`)."""

    def test_a_repeated_name_is_an_error(self, tmp_path: Path) -> None:
        scripts = _scripts("Script('a', init='1')", "Script('a', init='2')")
        messages = _run(tmp_path, check_script_names, scripts)
        assert check_ids(messages) == ["next.scripts.E002"]


class TestCategories:
    """The category list holds every script category (`next.scripts.E005`)."""

    def test_an_unlisted_category_is_an_error(self, tmp_path: Path) -> None:
        scripts = _scripts("Script('a', init='1', category='ads')")
        messages = _run(tmp_path, check_script_categories, scripts)
        assert check_ids(messages) == ["next.scripts.E005"]
        assert "'ads'" in messages[0].msg
        assert "add 'ads' to the list" in messages[0].msg

    def test_a_list_reported_as_broken_draws_no_unlisted_category(
        self, tmp_path: Path
    ) -> None:
        messages = _run(
            tmp_path,
            check_script_categories,
            _scripts("Script('a', init='1', category='ads')"),
            CONSENT={"CATEGORIES": ["ads"]},
        )
        assert messages == []


class TestDeclarations:
    """A script declares something to run and parts it can carry, one id each."""

    @pytest.mark.parametrize(
        ("declaration", "check_id", "fragment"),
        [
            ("Script('a')", "next.scripts.E003", "carries neither src nor init"),
            ("Script('a', src='ftp://x.example/a.js')", "next.scripts.E006", "a URL"),
            (
                "Script('a', src='/abs/a.js')",
                "next.scripts.E006",
                "not a staticfiles name",
            ),
            (
                "Script('a', src='../a.js')",
                "next.scripts.E006",
                "outside the static root",
            ),
            (
                "Script('a', src='missing/a.js')",
                "next.scripts.E006",
                "no finder answers",
            ),
            (
                "Script('a', init='x(\"</script>\")')",
                "next.scripts.E007",
                "holds </script",
            ),
            (
                "Script('a', init='x(\"<!--\")')",
                "next.scripts.E007",
                "<!-- in its init",
            ),
            (
                "Script('a', init='1', attrs={'onload': 'x'})",
                "next.scripts.E008",
                "attributes onload",
            ),
            (
                "Script('a', init='1', strategy='soon')",
                "next.scripts.E009",
                "names the strategy 'soon'",
            ),
        ],
    )
    def test_an_unusable_declaration_names_its_problem(
        self, tmp_path: Path, declaration: str, check_id: str, fragment: str
    ) -> None:
        messages = _run(tmp_path, check_script_declarations, _scripts(declaration))
        assert check_ids(messages) == [check_id]
        assert fragment in messages[0].msg

    def test_https_and_a_found_name_are_silent(self, tmp_path: Path) -> None:
        scripts = _scripts(
            "Script('a', src='https://cdn.example/a.js')",
            "Script('b', src='http://cdn.example/b.js')",
            "Script('c', src='found/c.js')",
            "Script('d', init='for(i=0;i<scripts.length;i++);')",
        )
        with patch("next.scripts.checks.finders.find", return_value="/found/c.js"):
            assert _run(tmp_path, check_script_declarations, scripts) == []


class TestRuntime:
    """A script only the runtime loads needs it injected (next.scripts.E004)."""

    def test_a_disabled_runtime_is_an_error(self, tmp_path: Path) -> None:
        scripts = _scripts(
            "Script('a', init='1')",
            "Script('b', init='1', strategy=Strategy.IDLE)",
            "Script('c', init='1', category='marketing')",
        )
        messages = _run(
            tmp_path,
            check_scripts_need_the_runtime,
            scripts,
            NEXT_JS_OPTIONS={"policy": "disabled"},
        )
        assert check_ids(messages) == ["next.scripts.E004", "next.scripts.E004"]

    def test_an_injected_runtime_is_silent(self, tmp_path: Path) -> None:
        scripts = _scripts("Script('b', init='1', strategy=Strategy.IDLE)")
        assert _run(tmp_path, check_scripts_need_the_runtime, scripts) == []


class TestGatedBlocking:
    """A gated blocking script blocks nothing once rendered (next.scripts.W002)."""

    def test_it_warns_and_names_the_fix(self, tmp_path: Path) -> None:
        scripts = _scripts(
            "Script('a', init='1', category='marketing', strategy=Strategy.BLOCKING)"
        )
        messages = _run(tmp_path, check_gated_blocking_scripts, scripts)
        assert check_ids(messages) == ["next.scripts.W002"]
        assert "Declare it Strategy.ASYNC or Strategy.DEFER" in messages[0].msg
        assert "['SERVER_RENDER'] to True" in messages[0].msg

    def test_an_always_server_render_is_silent(self, tmp_path: Path) -> None:
        scripts = _scripts(
            "Script('a', init='1', category='marketing', strategy=Strategy.BLOCKING)"
        )
        messages = _run(
            tmp_path,
            check_gated_blocking_scripts,
            scripts,
            CONSENT={"SERVER_RENDER": True},
        )
        assert messages == []


class TestDeploy:
    """A deploy loads every script over https (next.scripts.W003)."""

    def test_plain_http_warns(self, tmp_path: Path) -> None:
        scripts = _scripts(
            "Script('a', src='http://cdn.example/a.js')",
            "Script('ok', src='https://cdn.example/b.js')",
            "Script('inline', init='1')",
        )
        messages = _run(tmp_path, check_script_deploy, scripts)
        assert check_ids(messages) == ["next.scripts.W003"]
        assert "'a'" in messages[0].msg
        assert "Load its src over https://." in messages[0].msg


@pytest.fixture()
def _fresh_run():
    reset_check_caches()
    yield
    reset_check_caches()


def _consented_run(root: Path, **framework: object):
    with routed(root, **framework):
        return check_consented_needs_consent()


@pytest.mark.usefixtures("_fresh_run")
class TestConsentedNeedsConsent:
    """`{% #consented %}` without a `CONSENT` entry warns (`next.scripts.W004`)."""

    def test_a_consented_block_without_consent_is_a_warning(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages", scripts=None)
        for index in range(4):
            write_page(root, f"p{index}", f"template = {CONSENTED!r}\n")
        [warning] = _consented_run(root)
        assert warning.id == "next.scripts.W004"
        assert "and 1 more" in warning.msg
        assert "NEXT_FRAMEWORK['CONSENT']" in warning.msg

    def test_a_consent_entry_is_silent(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages", scripts=None, page=f"template = {CONSENTED!r}\n"
        )
        assert _consented_run(root, CONSENT={}) == []

    def test_pages_without_the_block_are_silent(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages", scripts=None)
        assert _consented_run(root) == []


def _categories_run(root: Path, **framework: object):
    with routed(root, **framework):
        return check_consented_categories()


NESTED = (
    '{% #consented "marketing" %}<a>'
    '{% #consented "ads" %}<b>{% else %}{% #consented "stats" %}c{% /consented %}'
    "{% /consented %}{% /consented %}"
    '{% #consented "ads" %}<b>{% /consented %}'
    "{% #consented name %}<d>{% /consented %}"
    '{% #consented "ads"|lower %}<e>{% /consented %}'
)
MARKETING = {"CATEGORIES": ["necessary", "marketing"]}


@pytest.mark.usefixtures("_fresh_run")
class TestConsentedCategories:
    """`{% #consented %}` names a listed category (`next.scripts.W001`)."""

    def test_an_unlisted_literal_warns_once_per_name(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages", scripts=None, page=f"template = {NESTED!r}\n"
        )
        messages = _categories_run(root, CONSENT=MARKETING)
        assert check_ids(messages) == ["next.scripts.W001", "next.scripts.W001"]
        assert "{% #consented 'ads' %}" in messages[0].msg
        assert "'stats'" in messages[1].msg
        assert "page.py" in messages[0].msg
        assert "necessary, marketing" in messages[0].msg

    def test_listed_names_are_silent(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages", scripts=None, page=f"template = {CONSENTED!r}\n"
        )
        listed = {"CATEGORIES": ["necessary", "ads"]}
        assert _categories_run(root, CONSENT=listed) == []

    @pytest.mark.parametrize(
        "framework",
        [{}, {"CONSENT": {"CATEGORIES": ["marketing"]}}],
        ids=["unset", "categories_without_necessary"],
    )
    def test_another_check_owns_it(
        self, tmp_path: Path, framework: dict[str, object]
    ) -> None:
        root = write_tree(
            tmp_path / "pages", scripts=None, page=f"template = {CONSENTED!r}\n"
        )
        assert _categories_run(root, **framework) == []
