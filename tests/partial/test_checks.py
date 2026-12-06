import inspect
from collections.abc import Generator
from contextlib import contextmanager
from functools import partialmethod
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.core.checks.registry import registry as check_registry
from django.template import TemplateDoesNotExist
from django.test import override_settings

from next import forms as next_forms
from next.components import ComponentInfo, FileComponentsBackend
from next.forms.backends import FormActionBackend, RegistryFormActionBackend
from next.pages.manager import page
from next.partial import (
    Envelope,
    JsonPartialProtocolBackend,
    PartialProtocolBackend,
    checks,
)
from next.partial.registry import register_patch_op
from next.testing import reset_check_caches
from tests.support import (
    PARTIAL_ROUTER_MANAGER_TARGETS,
    RootPagesRouter,
    patch_checks_route_manager_with_routers,
    patched_route_manager,
)
from tests.support.checks import written
from tests.support.components import write_component
from tests.support.guards import (
    CHILDREN_BODY,
    GUARDED_CHILDREN,
    GUARDED_SET_SLOT,
    GUARDED_SLOT_VARIABLE,
    NESTED_COMPONENT_BODY,
    PERM,
    PLAIN_COMPONENT,
    SECRET_ZONE,
    fill_slot,
    wrap,
)
from tests.support.trees import framework, layout_root, templated_page


@contextmanager
def _scanned_root(root: Path) -> Generator[None]:
    """Point the page-scanning checks at one on-disk page tree."""
    manager = MagicMock()
    manager.backends = (MagicMock(),)
    with (
        patched_route_manager(*PARTIAL_ROUTER_MANAGER_TARGETS, manager=manager),
        patch("next.discovery.get_pages_directories", return_value=[root]),
    ):
        yield


@contextmanager
def _context_pages(*pages: tuple[Path, str, str]) -> Generator[None]:
    """Point the page-scanning checks at real on-disk page directories.

    Real imports and compiles record zone tags and `@context` as a live process does.
    """
    root = pages[0][0].parent.parent
    for page_file, source, body in pages:
        page_file.write_text(source)
        (page_file.parent / "template.djx").write_text(body)

    with _scanned_root(root):
        yield


@contextmanager
def _composed_pages(*pages: tuple[Path, str]) -> Generator[None]:
    """Point the checks at pages whose `page.py` registers nothing."""
    with _context_pages(*((page_file, "x = 1", body) for page_file, body in pages)):
        yield


def _page_dir(tmp_path: Path, name: str) -> Path:
    directory = tmp_path / name
    directory.mkdir()
    return directory / "page.py"


class TestDuplicateZoneCheck:
    """`next.partial.E001` fires when two zones in one page share a name."""

    def test_duplicate_name_in_one_page(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "dup")
        body = (
            '{% zone "side" %}<p>{{ a }}</p>{% endzone %}'
            '{% zone "side" %}<p>{{ b }}</p>{% endzone %}'
        )
        with _composed_pages((page_file, body)):
            ids = [m.id for m in checks.check_duplicate_zone_names()]
        assert ids == ["next.partial.E001"]

    def test_distinct_names_are_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "ok")
        body = (
            '{% zone "left" %}<p>{{ a }}</p>{% endzone %}'
            '{% zone "right" %}<p>{{ b }}</p>{% endzone %}'
        )
        with _composed_pages((page_file, body)):
            assert checks.check_duplicate_zone_names() == []


class TestZoneSlugCheck:
    """`next.partial.E002` fires when a zone name is not an ASCII slug."""

    def test_non_ascii_name(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "slug")
        with _composed_pages(
            (page_file, '{% zone "зона" %}<p>{{ a }}</p>{% endzone %}')
        ):
            ids = [m.id for m in checks.check_zone_name_is_slug()]
        assert ids == ["next.partial.E002"]

    def test_ascii_slug_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "slug_ok")
        with _composed_pages(
            (page_file, '{% zone "side-bar_2" %}<p>{{ a }}</p>{% endzone %}')
        ):
            assert checks.check_zone_name_is_slug() == []


class TestZoneInLoopCheck:
    """`next.partial.E003` fires when a zone sits inside a `{% for %}`."""

    def test_zone_in_for(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "loop")
        body = (
            "{% for item in items %}"
            '{% zone "row" %}<p>{{ item }}</p>{% endzone %}'
            "{% endfor %}"
        )
        with _composed_pages((page_file, body)):
            ids = [m.id for m in checks.check_zone_not_in_loop()]
        assert ids == ["next.partial.E003"]

    def test_a_zone_nested_in_a_zone_under_for(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "loop_nested")
        body = (
            "{% for item in items %}"
            '{% zone "outer" %}{% zone "inner" %}<p>{{ item }}</p>{% endzone %}'
            "{% endzone %}{% endfor %}"
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_zone_not_in_loop()
        assert [m.id for m in messages] == ["next.partial.E003"] * 2
        assert [m.msg.split('"')[1] for m in messages] == ["outer", "inner"]

    def test_a_loop_inside_a_zone_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "loop_inside")
        body = (
            '{% zone "outer" %}{% for item in items %}{{ item }}{% endfor %}'
            '{% zone "inner" %}x{% endzone %}{% endzone %}'
        )
        with _composed_pages((page_file, body)):
            assert checks.check_zone_not_in_loop() == []

    def test_zone_outside_loop_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "no_loop")
        body = '{% zone "row" %}<p>{{ a }}</p>{% endzone %}'
        with _composed_pages((page_file, body)):
            assert checks.check_zone_not_in_loop() == []


class TestZoneInIfCheck:
    """`next.partial.E004` fires when a zone sits in an `{% if %}`, either branch."""

    def test_zone_in_if_branch(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "if_then")
        body = '{% if cond %}{% zone "guard" %}<p>{{ a }}</p>{% endzone %}{% endif %}'
        with _composed_pages((page_file, body)):
            ids = [m.id for m in checks.check_zone_not_in_if()]
        assert ids == ["next.partial.E004"]

    def test_zone_in_else_branch(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "if_else")
        body = (
            "{% if cond %}plain"
            '{% else %}{% zone "guard" %}<p>{{ a }}</p>{% endzone %}'
            "{% endif %}"
        )
        with _composed_pages((page_file, body)):
            ids = [m.id for m in checks.check_zone_not_in_if()]
        assert ids == ["next.partial.E004"]

    def test_a_zone_nested_in_a_zone_under_if(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "if_nested")
        body = (
            '{% zone "outer" %}{% if cond %}{% zone "inner" %}<p>{{ a }}</p>'
            "{% endzone %}{% endif %}{% endzone %}"
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_zone_not_in_if()
        assert [m.id for m in messages] == ["next.partial.E004"]
        assert '"inner"' in messages[0].msg

    def test_two_zones_deep_under_if(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "if_deep")
        body = (
            '{% if cond %}{% zone "outer" %}{% zone "inner" %}x{% endzone %}'
            "{% endzone %}{% endif %}"
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_zone_not_in_if()
        assert [m.msg.split('"')[1] for m in messages] == ["outer", "inner"]

    def test_zone_outside_if_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "no_if")
        body = '{% zone "guard" %}{% if cond %}<p>{{ a }}</p>{% endif %}{% endzone %}'
        with _composed_pages((page_file, body)):
            assert checks.check_zone_not_in_if() == []

    @pytest.mark.usefixtures("guard_tags")
    def test_a_tag_the_check_cannot_read(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "staffonly")
        body = (
            '{% load guard_tags %}{% staffonly %}{% zone "outer" %}'
            '{% zone "inner" %}x{% endzone %}{% endzone %}{% endstaffonly %}'
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_zone_not_in_if()
        assert [m.id for m in messages] == ["next.partial.E004"] * 2
        assert all("inside a {% staffonly %} block" in m.msg for m in messages)

    def test_a_django_block_tag_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "spaceless")
        body = '{% spaceless %}{% zone "guard" %}x{% endzone %}{% endspaceless %}'
        with _composed_pages((page_file, body)):
            assert checks.check_zone_not_in_if() == []


class TestZoneInHasPermCheck:
    """`next.partial.E011` fires for a zone a `{% has_perm %}` holds, either branch."""

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(
                "{% has_perm 'blog.change_post' %}"
                '{% zone "guard" %}<p>{{ a }}</p>{% endzone %}'
                "{% endhas_perm %}",
                id="granted-branch",
            ),
            pytest.param(
                "{% has_perm 'blog.change_post' post %}plain{% else %}"
                '{% zone "guard" %}<p>{{ a }}</p>{% endzone %}'
                "{% endhas_perm %}",
                id="else-branch",
            ),
        ],
    )
    def test_zone_in_has_perm(self, tmp_path: Path, body: str) -> None:
        page_file = _page_dir(tmp_path, "perm")
        with _composed_pages((page_file, body)):
            (message,) = checks.check_zone_not_in_has_perm()
        assert message.id == "next.partial.E011"
        assert message.obj == str(page_file)
        assert message.msg == (
            f'Zone "guard" in {page_file} is nested inside a {{% has_perm %}} block. '
            "A standalone zone render does not ask the permission, so a partial "
            "request for the zone is refused with a 400. Ask the permission inside "
            "the zone body instead."
        )

    def test_zone_outside_has_perm_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "no_perm")
        body = (
            '{% zone "guard" %}'
            "{% has_perm 'blog.change_post' %}<p>{{ a }}</p>{% endhas_perm %}"
            "{% endzone %}"
        )
        with _composed_pages((page_file, body)):
            assert checks.check_zone_not_in_has_perm() == []

    def test_a_zone_nested_in_a_zone_under_has_perm(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "perm_nested")
        body = (
            '{% zone "outer" %}{% has_perm "blog.change_post" %}'
            '{% zone "inner" %}<p>{{ a }}</p>{% endzone %}'
            "{% endhas_perm %}{% endzone %}"
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_zone_not_in_has_perm()
        assert [m.id for m in messages] == ["next.partial.E011"]
        assert messages[0].msg.split('"')[1] == "inner"


class TestZoneInGuardedComponentPart:
    """`next.partial.E011` fires for a zone in a component body that guards it."""

    @pytest.fixture()
    def pages(self, tmp_path: Path) -> Path:
        return layout_root(tmp_path)

    def _messages(self, pages: Path, component: str | None, body: str) -> list:
        if component is not None:
            write_component(pages, "guarded", body=component, loading=None)
        write_component(pages, "plain", body=PLAIN_COMPONENT, loading=None)
        templated_page(pages / "hello", "x = 1\n", body)
        with override_settings(NEXT_FRAMEWORK=framework(pages)):
            return checks.check_zone_not_in_has_perm()

    @pytest.mark.parametrize(
        ("component", "body"),
        [
            pytest.param(GUARDED_SET_SLOT, fill_slot("content"), id="guarded-slot"),
            pytest.param(GUARDED_SET_SLOT, fill_slot("aside"), id="any-slot"),
            pytest.param(
                GUARDED_SLOT_VARIABLE, fill_slot("content"), id="slot-variable"
            ),
            pytest.param(GUARDED_CHILDREN, CHILDREN_BODY, id="children"),
            pytest.param(
                GUARDED_SET_SLOT, CHILDREN_BODY, id="children-of-a-slot-guard"
            ),
            pytest.param(
                GUARDED_SET_SLOT, NESTED_COMPONENT_BODY, id="nested-component"
            ),
            pytest.param(None, fill_slot("content"), id="unresolved-component"),
            pytest.param("{% has_perm %}", fill_slot("content"), id="uncompilable"),
        ],
    )
    def test_a_zone_in_a_guarding_component_errors(
        self, pages: Path, component: str | None, body: str
    ) -> None:
        messages = self._messages(pages, component, body)
        page_file = pages / "hello" / "page.py"
        assert [m.id for m in messages] == ["next.partial.E011"]
        assert messages[0].msg.startswith(
            f'Zone "cz" in {page_file} sits in the body of the component "guarded", '
            "which has a component.py, or whose template reaches a {% has_perm %} "
            "block, a condition around its body or a reference the check cannot "
            "follow."
        )
        assert messages[0].obj == str(page_file)

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param(wrap("plain"), id="plain-children"),
            pytest.param(fill_slot("aside", component="plain"), id="plain-slot"),
            pytest.param(SECRET_ZONE + wrap("guarded", "x"), id="beside-the-component"),
        ],
    )
    def test_a_zone_outside_a_guarding_component_is_silent(
        self, pages: Path, body: str
    ) -> None:
        assert self._messages(pages, GUARDED_CHILDREN, body) == []

    @pytest.mark.usefixtures("guard_tags")
    @pytest.mark.parametrize(
        ("component", "codes"),
        [
            pytest.param(
                '{% use_style "card.css" %}<div>{{ children }}</div>', [], id="next"
            ),
            pytest.param(
                "{% load guard_tags %}{% peek %}<div>{{ children }}</div>",
                ["next.partial.E011"],
                id="third-party",
            ),
        ],
    )
    def test_a_context_tag_in_the_component(
        self, pages: Path, component: str, codes: list[str]
    ) -> None:
        messages = self._messages(pages, component, CHILDREN_BODY)
        assert [m.id for m in messages] == codes

    def test_a_component_with_a_module_guards(self, pages: Path) -> None:
        folder = pages / "_components" / "guarded"
        folder.mkdir(parents=True)
        (folder / "component.py").write_text("x = 1\n")
        messages = self._messages(pages, None, CHILDREN_BODY)
        assert [m.id for m in messages] == ["next.partial.E011"]

    def test_a_repeated_zone_is_named_once(self, pages: Path) -> None:
        body = fill_slot("content") + fill_slot("content")
        messages = self._messages(pages, GUARDED_SET_SLOT, body)
        assert [m.id for m in messages] == ["next.partial.E011"]

    def test_a_page_block_beside_the_component_is_named_first(
        self, pages: Path
    ) -> None:
        body = f'{{% has_perm "{PERM}" %}}{SECRET_ZONE}{{% endhas_perm %}}' + (
            CHILDREN_BODY
        )
        messages = self._messages(pages, GUARDED_CHILDREN, body)
        assert [m.id for m in messages] == ["next.partial.E011"] * 2
        assert "inside a {% has_perm %} block" in messages[0].msg
        assert 'the component "guarded"' in messages[1].msg


class TestComposedTemplateCompileCheck:
    """`next.partial.E007` fires when a composed page template fails to compile."""

    def test_a_placeholder_branch_is_an_unknown_tag(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "broken")
        body = '{% zone "z" %}<p>{{ a }}</p>{% placeholder %}<p>p</p>{% endzone %}'
        with _composed_pages((page_file, body)):
            messages = checks.check_composed_templates_compile()
        assert [m.id for m in messages] == ["next.partial.E007"]
        assert str(page_file) in messages[0].msg
        assert "Invalid block tag on line 1: 'placeholder'" in messages[0].msg

    def test_a_lazy_option_is_unknown(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "lazy")
        body = '{% zone "z" lazy="load" %}<p>{{ a }}</p>{% endzone %}'
        with _composed_pages((page_file, body)):
            messages = checks.check_composed_templates_compile()
        assert [m.id for m in messages] == ["next.partial.E007"]
        assert "got an unknown option 'lazy'" in messages[0].msg

    def test_healthy_page_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "compiles")
        body = '{% zone "z" %}<p>{{ a }}</p>{% endzone %}'
        with _composed_pages((page_file, body)):
            assert checks.check_composed_templates_compile() == []

    def test_only_the_broken_page_is_reported(self, tmp_path: Path) -> None:
        healthy = _page_dir(tmp_path, "fine")
        broken = _page_dir(tmp_path, "torn")
        with _composed_pages(
            (healthy, '{% zone "ok" %}<p>{{ a }}</p>{% endzone %}'),
            (broken, '{% zone "z" %}b{% placeholder %}p{% endzone %}'),
        ):
            messages = checks.check_composed_templates_compile()
        assert [m.id for m in messages] == ["next.partial.E007"]
        assert messages[0].obj == str(broken)

    def test_a_template_attribute_without_a_layout_is_compiled(
        self, tmp_path: Path
    ) -> None:
        page_file = _page_dir(tmp_path, "inline")
        page_file.write_text('template = "{% if %}"\n')
        with _scanned_root(tmp_path):
            messages = checks.check_composed_templates_compile()
        assert [m.obj for m in messages] == [str(page_file)]

    @pytest.mark.parametrize(
        "error",
        [TemplateDoesNotExist("gone"), OSError("denied"), ValueError("bad")],
        ids=["missing", "unreadable", "malformed"],
    )
    def test_a_template_that_cannot_be_read_is_left_to_the_render(
        self, tmp_path: Path, error: Exception
    ) -> None:
        page_file = _page_dir(tmp_path, "unread")
        with (
            _composed_pages((page_file, "<p>x</p>")),
            patch.object(page, "composed_template_for", side_effect=error),
        ):
            assert checks.check_composed_templates_compile() == []


class TestComposedTemplateCompileRunsOnCheck:
    """`next.partial.E007` runs on a plain `check`, as other checks compile the tree."""

    def test_present_in_the_default_registry(self) -> None:
        assert checks.check_composed_templates_compile in check_registry.get_checks()


class TestWithOverZoneCheck:
    """`next.partial.W001` warns when a `{% with %}` wraps a zone directly."""

    def test_with_directly_over_zone(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "with_bad")
        body = (
            '{% with greeting="hi" %}'
            '{% zone "z" %}<p>{{ greeting }}</p>{% endzone %}'
            "{% endwith %}"
        )
        with _composed_pages((page_file, body)):
            messages = checks.check_with_directly_over_zone()
        assert [m.id for m in messages] == ["next.partial.W001"]

    def test_whitespace_around_the_zone_still_counts(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "with_spaced")
        body = '{% with a="1" %}\n  {% zone "z" %}{{ a }}{% endzone %}\n{% endwith %}'
        with _composed_pages((page_file, body)):
            messages = checks.check_with_directly_over_zone()
        assert [m.id for m in messages] == ["next.partial.W001"]

    def test_zone_without_with_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "with_ok")
        body = '{% zone "z" %}{% with greeting="hi" %}{{ greeting }}{% endwith %}{% endzone %}'
        with _composed_pages((page_file, body)):
            assert checks.check_with_directly_over_zone() == []


class TestContextZoneNameCheck:
    """`next.partial.E009` fires when a `@context(zone=)` names an undeclared zone."""

    def test_undeclared_zone_name(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "zone_unknown")
        source = (
            "from next.pages import page\n\n"
            "@page.context('rows', zone='ledger')\n"
            "def rows():\n"
            "    return []\n"
        )
        body = '{% zone "table" %}<p>{{ rows }}</p>{% endzone %}'
        with _context_pages((page_file, source, body)):
            messages = checks.check_context_zone_names_exist()
        assert [m.id for m in messages] == ["next.partial.E009"]
        assert 'rows (key "rows")' in messages[0].msg
        assert '"ledger"' in messages[0].msg
        assert "Declared zones: 'table'." in messages[0].msg
        assert messages[0].obj == str(page_file)

    @pytest.mark.parametrize(
        ("decorator", "body"),
        [
            pytest.param(
                "'rows', zone='table'",
                '{% zone "table" %}<p>{{ rows }}</p>{% endzone %}',
                id="declared",
            ),
            pytest.param(
                "'rows', zone='inner'",
                '{% zone "outer" %}<p>{{ rows }}</p>'
                '{% zone "inner" %}<b>{{ rows }}</b>{% endzone %}'
                "{% endzone %}",
                id="nested",
            ),
            pytest.param(
                "'rows'",
                '{% zone "table" %}<p>{{ rows }}</p>{% endzone %}',
                id="no-zone",
            ),
        ],
    )
    def test_declared_zone_is_silent(
        self, tmp_path: Path, decorator: str, body: str
    ) -> None:
        page_file = _page_dir(tmp_path, "zone_ok")
        source = (
            "from next.pages import page\n\n"
            f"@page.context({decorator})\n"
            "def rows():\n"
            "    return []\n"
        )
        with _context_pages((page_file, source, body)):
            assert checks.check_context_zone_names_exist() == []

    def test_an_unbound_context_beside_a_bound_one_is_skipped(
        self, tmp_path: Path
    ) -> None:
        page_file = _page_dir(tmp_path, "zone_mixed")
        source = (
            "from next.pages import page\n\n"
            "@page.context('rows', zone='table')\n"
            "def rows():\n"
            "    return []\n\n"
            "@page.context('title')\n"
            "def title():\n"
            "    return 'x'\n"
        )
        body = '{% zone "table" %}<p>{{ rows }}</p>{% endzone %}'
        with _context_pages((page_file, source, body)):
            assert checks.check_context_zone_names_exist() == []

    def test_keyless_context_on_a_page_without_zones(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "zone_none")
        source = (
            "from next.pages import page\n\n"
            "@page.context(zone='table')\n"
            "def merged() -> dict:\n"
            "    return {}\n"
        )
        with _context_pages((page_file, source, "<p>{{ a }}</p>")):
            messages = checks.check_context_zone_names_exist()
        assert [m.id for m in messages] == ["next.partial.E009"]
        assert "The @context merged in" in messages[0].msg
        assert "The page declares no zones." in messages[0].msg


class TestRepeatedFormKeyCheck:
    """`next.partial.W004` warns when a looped `{% form %}` has no key or zone."""

    def test_form_in_for_without_key_or_zone(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows_bad")
        body = (
            "{% for item in items %}"
            '{% form "rename_item" %}<input name="title">{% endform %}'
            "{% endfor %}"
        )
        with _composed_pages((page_file, body)):
            ids = [m.id for m in checks.check_repeated_form_has_key()]
        assert ids == ["next.partial.W004"]

    def test_form_in_for_with_key_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows_key")
        body = (
            "{% for item in items %}"
            '{% form "rename_item" key=item.pk %}<input name="title">{% endform %}'
            "{% endfor %}"
        )
        with _composed_pages((page_file, body)):
            assert checks.check_repeated_form_has_key() == []

    def test_form_in_for_with_zone_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows_zone")
        body = (
            "{% for item in items %}"
            '{% form "rename_item" zone="rows" %}<input name="title">{% endform %}'
            "{% endfor %}"
        )
        with _composed_pages((page_file, body)):
            assert checks.check_repeated_form_has_key() == []

    def test_form_outside_loop_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows_single")
        body = '{% form "rename_item" %}<input name="title">{% endform %}'
        with _composed_pages((page_file, body)):
            assert checks.check_repeated_form_has_key() == []


@contextmanager
def _component(*template_paths: Path | None) -> Generator[None, None, None]:
    """Point `next.partial.E005` at a fake components manager, a component per path."""
    backend = FileComponentsBackend({"DIRS": [], "COMPONENTS_DIR": "_components"})
    for index, template_path in enumerate(template_paths):
        backend._registry.register(
            ComponentInfo(
                name=f"card{index}",
                scope_root=Path(),
                scope_relative="",
                template_path=template_path,
                module_path=None,
                is_simple=True,
            )
        )
    backend._loaded = True
    manager = MagicMock()
    manager.backends = (backend,)

    settings_ns = MagicMock()
    settings_ns.COMPONENT_BACKENDS = [
        {"BACKEND": "next.components.FileComponentsBackend"}
    ]
    with (
        patch("next.partial.checks.zones.next_framework_settings", settings_ns),
        patch("next.partial.checks.zones.get_components_manager", return_value=manager),
    ):
        yield


class TestZoneInComponentCheck:
    """`next.partial.E005` fires when a component template declares a zone."""

    def test_zone_in_component_template(self, tmp_path: Path) -> None:
        component = tmp_path / "card.djx"
        component.write_text('<div>{% zone "inner" %}x{% endzone %}</div>')
        with _component(component):
            ids = [m.id for m in checks.check_no_zone_in_component()]
        assert ids == ["next.partial.E005"]

    @pytest.mark.parametrize(
        ("source", "tag"),
        [
            ('{%zone "inner" %}x{% endzone %}', "zone"),
            ('{% more zone="rows" next=n %}x{% endmore %}', "more"),
            ('{%more zone="rows" previous=n%}x{% endmore %}', "more"),
        ],
    )
    def test_every_tag_declaring_a_zone_is_reported(
        self, tmp_path: Path, source: str, tag: str
    ) -> None:
        component = tmp_path / "card.djx"
        component.write_text(f"<div>{source}</div>")
        with _component(component):
            [message] = checks.check_no_zone_in_component()
        assert message.id == "next.partial.E005"
        assert f"declares a zone through a {{% {tag} %}} tag" in message.msg

    @pytest.mark.parametrize(
        "source",
        ["<div>plain card</div>", "{% zones %}", "{% more_items %}", "{% moreover %}"],
    )
    def test_component_without_zone_is_silent(self, tmp_path: Path, source) -> None:
        component = tmp_path / "card.djx"
        component.write_text(source)
        with _component(component):
            assert checks.check_no_zone_in_component() == []

    def test_a_template_reached_twice_is_reported_once(self, tmp_path: Path) -> None:
        component = tmp_path / "card.djx"
        component.write_text('<div>{% zone "inner" %}x{% endzone %}</div>')
        with _component(component, component):
            ids = [m.id for m in checks.check_no_zone_in_component()]
        assert ids == ["next.partial.E005"]

    def test_components_without_a_readable_template_are_skipped(
        self, tmp_path: Path
    ) -> None:
        undecodable = tmp_path / "broken.djx"
        undecodable.write_bytes(b"\xff\xfe\x00{% zone ")
        with _component(None, tmp_path / "missing.djx", undecodable):
            assert checks.check_no_zone_in_component() == []

    def test_no_component_backends_is_silent(self) -> None:
        settings_ns = MagicMock()
        settings_ns.COMPONENT_BACKENDS = []
        with patch("next.partial.checks.zones.next_framework_settings", settings_ns):
            assert checks.check_no_zone_in_component() == []

    def test_the_message_points_at_component_boundaries(self, tmp_path: Path) -> None:
        component = tmp_path / "card.djx"
        component.write_text('{% zone "inner" %}x{% endzone %}')
        with _component(component):
            [message] = checks.check_no_zone_in_component()
        assert "around the component call" in message.msg
        assert "a loading.djx beside it" in message.msg


def _skeleton_errors(root: Path) -> list[tuple[str, str]]:
    """Return the `next.partial.E017` errors under `root` as (id, file name) pairs."""
    return [
        (m.id, Path(str(m.obj)).name)
        for m in checks.check_zone_skeletons_have_zones()
        if str(m.obj).startswith(str(root))
    ]


class TestZoneSkeletonCheck:
    """`next.partial.E017` fires on a `loading.<zone>.djx` whose page lacks the zone."""

    def test_a_skeleton_of_a_declared_zone_is_silent(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows")
        (page_file.parent / "loading.rows.djx").write_text("S")
        with _composed_pages((page_file, '{% zone "rows" %}x{% endzone %}')):
            assert _skeleton_errors(tmp_path) == []

    def test_a_skeleton_of_an_undeclared_zone_errors(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "rows")
        (page_file.parent / "loading.rowz.djx").write_text("S")
        (page_file.parent / "loading.djx").write_text("L")
        with _composed_pages((page_file, '{% zone "rows" %}x{% endzone %}')):
            messages = [
                m
                for m in checks.check_zone_skeletons_have_zones()
                if str(m.obj).startswith(str(tmp_path))
            ]
        assert [m.id for m in messages] == ["next.partial.E017"]
        assert 'zone "rowz"' in messages[0].msg
        assert messages[0].obj == str(page_file.parent / "loading.rowz.djx")

    def test_a_layout_holds_the_skeletons_of_its_own_zones(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "layout.djx").write_text(
            '{% zone "nav" %}n{% endzone %}{% template %}'
        )
        (tmp_path / "loading.nav.djx").write_text("S")
        (tmp_path / "loading.rows.djx").write_text("S")
        page_file = _page_dir(tmp_path, "rows")
        with _composed_pages((page_file, '{% zone "rows" %}x{% endzone %}')):
            errors = _skeleton_errors(tmp_path)
        assert errors == [("next.partial.E017", "loading.rows.djx")]

    def test_an_inline_page_template_declares_its_zones(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "inline")
        (page_file.parent / "loading.pz.djx").write_text("S")
        source = "template = '{% zone \"pz\" %}x{% endzone %}'\n"
        with _context_pages((page_file, source, "")):
            assert _skeleton_errors(tmp_path) == []

    def test_a_component_skeleton_needs_the_zone_in_its_template(
        self, tmp_path: Path
    ) -> None:
        component = tmp_path / "card.djx"
        component.write_text("<div>card</div>")
        (tmp_path / "loading.card.djx").write_text("S")
        with _component(component):
            errors = _skeleton_errors(tmp_path)
        assert errors == [("next.partial.E017", "loading.card.djx")]


def _unshown(root: Path) -> list[str]:
    """Return the file names `next.partial.W007` reports under `root`."""
    return [
        Path(str(m.obj)).name
        for m in checks.check_zone_skeletons_shown()
        if str(m.obj).startswith(str(root))
    ]


class TestZoneSkeletonShownCheck:
    """`next.partial.W007` fires on a `loading.<zone>.djx` no layer or reload shows."""

    @pytest.mark.parametrize(
        "body",
        [
            pytest.param('{% zone "rows" %}x{% endzone %}', id="layer"),
            pytest.param(
                '{% if flag %}{% zone "rows" reload="loading" %}x{% endzone %}'
                "{% endif %}",
                id="reload",
            ),
        ],
    )
    def test_a_skeleton_a_layer_or_a_reload_shows_is_silent(
        self, tmp_path: Path, body: str
    ) -> None:
        page_file = _page_dir(tmp_path, "rows")
        (page_file.parent / "loading.rows.djx").write_text("S")
        with _composed_pages((page_file, body)):
            assert _unshown(tmp_path) == []

    def test_a_skeleton_of_a_zone_no_request_renders_alone_warns(
        self, tmp_path: Path
    ) -> None:
        page_file = _page_dir(tmp_path, "rows")
        skeleton = page_file.parent / "loading.rows.djx"
        skeleton.write_text("S")
        (page_file.parent / "loading.ghost.djx").write_text("S")
        body = '{% if flag %}{% zone "rows" %}x{% endzone %}{% endif %}'
        with _composed_pages((page_file, body)):
            messages = [
                m
                for m in checks.check_zone_skeletons_shown()
                if str(m.obj).startswith(str(tmp_path))
            ]
        assert [m.id for m in messages] == ["next.partial.W007"]
        assert messages[0].obj == str(skeleton)
        assert 'reload="loading"' in messages[0].msg

    def test_a_layout_skeleton_shown_by_one_page_is_silent(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "layout.djx").write_text(
            '{% zone "nav" %}n{% endzone %}{% template %}'
        )
        (tmp_path / "loading.nav.djx").write_text("S")
        first = _page_dir(tmp_path, "one")
        second = _page_dir(tmp_path, "two")
        with _composed_pages((first, "<p>1</p>"), (second, "<p>2</p>")):
            assert _unshown(tmp_path) == []


@pytest.mark.usefixtures("restored_op_registry")
class TestCustomPatchOpCheck:
    """A custom verb that is not a valid verb token is reported."""

    def test_default_registry_is_silent(self) -> None:
        assert checks.check_custom_patch_ops_well_formed() == []

    def test_well_formed_custom_verb_is_silent(self) -> None:
        register_patch_op("confetti")
        assert checks.check_custom_patch_ops_well_formed() == []

    def test_malformed_verb_token_errors(self) -> None:
        register_patch_op("not a token")
        messages = checks.check_custom_patch_ops_well_formed()
        assert [m.id for m in messages] == ["next.partial.E010"]
        assert "is not a valid verb token" in messages[0].msg


class _PartialUnawareBackend(RegistryFormActionBackend):
    """Backend whose shape_response override never routes partial requests."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Serve a full page regardless of the partial switch."""
        del request, outcome
        return object()


class _ShaperConsultingBackend(RegistryFormActionBackend):
    """Backend whose override asks its shaper before its own envelope."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Return what the shaper builds, an empty page when it declines."""
        shaped = self.shaper.shape(self, request, outcome)
        return shaped if shaped is not None else object()


class _DeferringBackend(RegistryFormActionBackend):
    """Backend whose override restamps the response the base hook built."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Stamp an audit header on the base response."""
        response = super().shape_response(request, outcome)
        response["X-Audited"] = "1"
        return response


class _DeferringToUnawareBackend(_PartialUnawareBackend):
    """Backend deferring to a parent whose override never consults the shaper."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Hand the outcome to the parent override."""
        return super().shape_response(request, outcome)


class _NamedBaseBackend(RegistryFormActionBackend):
    """Backend whose override calls the base hook by its class name."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Hand the outcome to the base hook named outright."""
        return FormActionBackend.shape_response(self, request, outcome)


class _ModuleNamedBaseBackend(RegistryFormActionBackend):
    """Backend whose override names the base hook through its module."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Hand the outcome to the base hook named through `next.forms`."""
        return next_forms.FormActionBackend.shape_response(self, request, outcome)


class _NamedUnawareBaseBackend(_PartialUnawareBackend):
    """Backend naming a parent whose override never consults the shaper."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Hand the outcome to the parent override named outright."""
        return _PartialUnawareBackend.shape_response(self, request, outcome)


class _AuditMixin:
    """Mixin restamping whatever the next class in the MRO answers."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Stamp an audit header on the response the next class builds."""
        response = super().shape_response(request, outcome)
        response["X-Audited"] = "1"
        return response


class _NamedMixinBackend(_AuditMixin, RegistryFormActionBackend):
    """Backend naming a mixin that defers to the base hook."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Hand the outcome to the mixin named outright."""
        return _AuditMixin.shape_response(self, request, outcome)


def _shaping_hook(backend, request: object, outcome: object) -> object:
    """Return what the shaper builds, an empty page when it declines."""
    shaped = backend.shaper.shape(backend, request, outcome)
    return shaped if shaped is not None else object()


class _RenamedReceiverBackend(RegistryFormActionBackend):
    """Backend whose hook calls its instance by another name than self."""

    shape_response = _shaping_hook


class _GetattrShaperBackend(RegistryFormActionBackend):
    """Backend whose override reads the shaper through `getattr`."""

    def shape_response(self, request: object, outcome: object) -> object:
        """Return what the shaper builds, an empty page when it has none."""
        shaper = getattr(self, "shaper", None)
        shaped = shaper.shape(self, request, outcome) if shaper is not None else None
        return shaped if shaped is not None else object()


def _full_page(backend: object, request: object, outcome: object) -> object:
    """Serve a full page regardless of the partial switch."""
    del backend, request, outcome
    return object()


class _SourcelessHookBackend(RegistryFormActionBackend):
    """Backend whose hook is no function, so its source is not inspected."""

    shape_response = partialmethod(_full_page)


class _StaticHookBackend(RegistryFormActionBackend):
    """Backend whose hook is a static method, which sees no instance shaper."""

    @staticmethod
    def shape_response(request: object, outcome: object) -> object:
        """Serve a full page regardless of the partial switch."""
        del request, outcome
        return object()


class _ClassHookBackend(RegistryFormActionBackend):
    """Backend whose hook is a class method, which reads no instance shaper."""

    @classmethod
    def shape_response(cls, request: object, outcome: object) -> object:
        """Ask the class attribute, which is no shaper instance."""
        return cls.shaper.shape(cls, request, outcome)


@contextmanager
def _form_backends(*backends, partial_active: bool) -> Generator[None]:
    """Point the next.partial.W002 check at form backends and a partial config."""
    manager = MagicMock()
    manager.backends = tuple(backends)
    settings_ns = MagicMock()
    settings_ns.PARTIAL_BACKENDS = (
        [{"BACKEND": "next.partial.JsonPartialProtocolBackend"}]
        if partial_active
        else []
    )
    with (
        patch("next.partial.checks.forms.form_action_manager", manager),
        patch("next.partial.checks.backends.next_framework_settings", settings_ns),
    ):
        yield


class TestFormBackendPartialAwareCheck:
    """`next.partial.W002` fires on a partial-unaware custom form backend."""

    def test_default_backend_is_silent(self) -> None:
        with _form_backends(RegistryFormActionBackend(), partial_active=True):
            assert checks.check_form_backend_partial_aware() == []

    def test_unaware_override_warns(self) -> None:
        with _form_backends(_PartialUnawareBackend(), partial_active=True):
            ids = [m.id for m in checks.check_form_backend_partial_aware()]
        assert ids == ["next.partial.W002"]

    def test_one_backend_class_warns_once(self) -> None:
        backends = (_PartialUnawareBackend(), _PartialUnawareBackend())
        with _form_backends(*backends, partial_active=True):
            ids = [m.id for m in checks.check_form_backend_partial_aware()]
        assert ids == ["next.partial.W002"]

    def test_silent_when_partial_backends_inactive(self) -> None:
        with _form_backends(_PartialUnawareBackend(), partial_active=False):
            assert checks.check_form_backend_partial_aware() == []

    def test_the_warning_names_the_shaper(self) -> None:
        with _form_backends(_PartialUnawareBackend(), partial_active=True):
            (message,) = checks.check_form_backend_partial_aware()
        assert "without consulting self.shaper" in message.msg

    @pytest.mark.parametrize(
        "backend_class",
        [
            pytest.param(_ShaperConsultingBackend, id="reads-the-shaper"),
            pytest.param(_DeferringBackend, id="defers-to-the-base"),
            pytest.param(_NamedBaseBackend, id="names-the-base"),
            pytest.param(_ModuleNamedBaseBackend, id="names-the-base-by-module"),
            pytest.param(_NamedMixinBackend, id="names-a-deferring-mixin"),
            pytest.param(_RenamedReceiverBackend, id="renamed-receiver"),
            pytest.param(_GetattrShaperBackend, id="getattr-shaper"),
            pytest.param(_SourcelessHookBackend, id="no-function-source"),
        ],
    )
    def test_an_override_reaching_the_shaper_is_silent(self, backend_class) -> None:
        with _form_backends(backend_class(), partial_active=True):
            assert checks.check_form_backend_partial_aware() == []

    @pytest.mark.parametrize(
        "backend_class",
        [
            pytest.param(_DeferringToUnawareBackend, id="defers-to-an-unaware-parent"),
            pytest.param(_NamedUnawareBaseBackend, id="names-an-unaware-parent"),
            pytest.param(_StaticHookBackend, id="static-method"),
            pytest.param(_ClassHookBackend, id="class-method"),
        ],
    )
    def test_an_override_missing_the_shaper_warns(self, backend_class) -> None:
        with _form_backends(backend_class(), partial_active=True):
            ids = [m.id for m in checks.check_form_backend_partial_aware()]
        assert ids == ["next.partial.W002"]

    def test_an_override_without_readable_source_is_silent(self) -> None:
        """A check that cannot read the override does not guess at a warning."""
        with (
            _form_backends(_PartialUnawareBackend(), partial_active=True),
            patch.object(inspect, "getsource", side_effect=OSError("no source")),
        ):
            assert checks.check_form_backend_partial_aware() == []

    def test_inherited_shape_response_is_silent(self) -> None:
        """A subclass without its own shape_response inherits the base hook."""
        assert _PartialUnawareBackend.shape_response is not (
            FormActionBackend.shape_response
        )
        assert RegistryFormActionBackend.shape_response is (
            FormActionBackend.shape_response
        )


_MANIFEST_STORAGE = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
_PLAIN_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"


@contextmanager
def _partial_options(
    options: object, *, storage: str = _PLAIN_STORAGE
) -> Generator[None]:
    """Run the next.partial.W003 check on one backend entry and a static storage."""
    config = {"BACKEND": "next.partial.JsonPartialProtocolBackend", "OPTIONS": options}
    with override_settings(
        NEXT_FRAMEWORK={"PARTIAL_BACKENDS": [config]},
        STORAGES={"staticfiles": {"BACKEND": storage}},
    ):
        yield


class TestManifestVersionStorageCheck:
    """`next.partial.W003` fires when manifest versioning has no manifest storage."""

    def test_sentinel_without_manifest_storage_warns(self) -> None:
        with _partial_options({"VERSION": "manifest"}):
            ids = [m.id for m in checks.check_manifest_version_has_manifest_storage()]
        assert ids == ["next.partial.W003"]

    def test_manifest_storage_is_silent(self) -> None:
        with _partial_options({"VERSION": "manifest"}, storage=_MANIFEST_STORAGE):
            assert checks.check_manifest_version_has_manifest_storage() == []

    def test_stock_project_is_silent(self) -> None:
        # a project on the framework defaults never asked for the manifest storage
        with override_settings(
            NEXT_FRAMEWORK={}, STORAGES={"staticfiles": {"BACKEND": _PLAIN_STORAGE}}
        ):
            assert checks.check_manifest_version_has_manifest_storage() == []

    @pytest.mark.parametrize(
        "options",
        [{}, {"VERSION": None}, {"VERSION": "release-7"}, "not-a-mapping"],
        ids=["no_version_key", "derived_version", "pinned_version", "bad_options"],
    )
    def test_without_the_sentinel_is_silent(self, options: object) -> None:
        with _partial_options(options):
            assert checks.check_manifest_version_has_manifest_storage() == []

    @pytest.mark.parametrize(
        "configs", [[], ["not-a-mapping"]], ids=["no_entries", "non_dict_entry"]
    )
    def test_silent_without_a_usable_backend_entry(self, configs: object) -> None:
        with override_settings(
            NEXT_FRAMEWORK={"PARTIAL_BACKENDS": configs},
            STORAGES={"staticfiles": {"BACKEND": _PLAIN_STORAGE}},
        ):
            assert checks.check_manifest_version_has_manifest_storage() == []

    @pytest.mark.parametrize(
        "storages",
        [
            None,
            {"default": {"BACKEND": _PLAIN_STORAGE}},
            {"staticfiles": "not-a-mapping"},
            {"staticfiles": {"BACKEND": 5}},
            {"staticfiles": {"BACKEND": "tests.nonexistent.Storage"}},
        ],
        ids=[
            "not_a_mapping",
            "no_staticfiles_alias",
            "entry_not_a_mapping",
            "backend_not_a_path",
            "unimportable",
        ],
    )
    def test_an_unreadable_storage_counts_as_no_manifest(
        self, storages: object
    ) -> None:
        config = {
            "BACKEND": "next.partial.JsonPartialProtocolBackend",
            "OPTIONS": {"VERSION": "manifest"},
        }
        stand_in = SimpleNamespace(STORAGES=storages)
        with (
            override_settings(NEXT_FRAMEWORK={"PARTIAL_BACKENDS": [config]}),
            patch("next.partial.checks.backends.settings", stand_in),
        ):
            ids = [m.id for m in checks.check_manifest_version_has_manifest_storage()]
        assert ids == ["next.partial.W003"]


class TestAssetVersionMovesBetweenDeploysCheck:
    """`next.partial.W006` fires when nothing can move the derived asset version."""

    def test_derived_version_without_a_source_warns(self) -> None:
        with _partial_options({"VERSION": None}):
            ids = [m.id for m in checks.check_asset_version_moves_between_deploys()]
        assert ids == ["next.partial.W006"]

    def test_stock_defaults_warn(self) -> None:
        with override_settings(
            NEXT_FRAMEWORK={}, STORAGES={"staticfiles": {"BACKEND": _PLAIN_STORAGE}}
        ):
            ids = [m.id for m in checks.check_asset_version_moves_between_deploys()]
        assert ids == ["next.partial.W006"]

    def test_project_static_version_is_silent(self) -> None:
        with override_settings(
            NEXT_FRAMEWORK={"STATIC_VERSION": "build-42"},
            STORAGES={"staticfiles": {"BACKEND": _PLAIN_STORAGE}},
        ):
            assert checks.check_asset_version_moves_between_deploys() == []

    def test_manifest_storage_is_silent(self) -> None:
        with _partial_options({"VERSION": None}, storage=_MANIFEST_STORAGE):
            assert checks.check_asset_version_moves_between_deploys() == []

    @pytest.mark.parametrize(
        "options",
        [{"VERSION": "release-7"}, {"VERSION": "manifest"}],
        ids=["pinned_tag", "manifest_sentinel"],
    )
    def test_a_named_version_is_silent(self, options: dict[str, object]) -> None:
        # A pinned tag is moved by hand, the sentinel is reported as next.partial.W003.
        with _partial_options(options):
            assert checks.check_asset_version_moves_between_deploys() == []

    @pytest.mark.parametrize(
        "configs", [[], ["not-a-mapping"]], ids=["no_entries", "non_dict_entry"]
    )
    def test_silent_without_a_usable_backend_entry(self, configs: object) -> None:
        with override_settings(
            NEXT_FRAMEWORK={"PARTIAL_BACKENDS": configs},
            STORAGES={"staticfiles": {"BACKEND": _PLAIN_STORAGE}},
        ):
            assert checks.check_asset_version_moves_between_deploys() == []


class TestAssetVersionCheckIsDeployOnly:
    """`next.partial.W006` describes a dev checkout, so only `--deploy` runs it."""

    def test_absent_from_the_default_registry(self) -> None:
        registered = check_registry.get_checks()
        assert checks.check_asset_version_moves_between_deploys not in registered

    def test_present_once_deployment_checks_are_asked_for(self) -> None:
        registered = check_registry.get_checks(include_deployment_checks=True)
        assert checks.check_asset_version_moves_between_deploys in registered


@contextmanager
def _partial_backends(configs: object) -> Generator[None]:
    """Point the next.partial.W005 check at the given PARTIAL_BACKENDS config value."""
    settings_ns = MagicMock()
    settings_ns.PARTIAL_BACKENDS = configs
    with patch("next.partial.checks.backends.next_framework_settings", settings_ns):
        yield


_BACKEND_DICT = {"BACKEND": "next.partial.JsonPartialProtocolBackend"}


class TestSinglePartialBackendCheck:
    """`next.partial.W005` warns on more than one valid PARTIAL_BACKENDS entry."""

    def test_two_valid_dicts_warn(self) -> None:
        with _partial_backends([_BACKEND_DICT, dict(_BACKEND_DICT)]):
            ids = [m.id for m in checks.check_single_partial_backend()]
        assert ids == ["next.partial.W005"]

    def test_one_dict_is_silent(self) -> None:
        with _partial_backends([_BACKEND_DICT]):
            assert checks.check_single_partial_backend() == []

    def test_no_backends_is_silent(self) -> None:
        with _partial_backends([]):
            assert checks.check_single_partial_backend() == []

    def test_only_invalid_entries_are_silent(self) -> None:
        with _partial_backends([1, "x"]):
            assert checks.check_single_partial_backend() == []

    def test_one_dict_one_non_dict_is_silent(self) -> None:
        with _partial_backends([_BACKEND_DICT, "x"]):
            assert checks.check_single_partial_backend() == []

    def test_non_list_config_is_silent(self) -> None:
        with _partial_backends("not-a-list"):
            assert checks.check_single_partial_backend() == []


class TestBackendNamesPathCheck:
    """`next.partial.E008` fires when a PARTIAL_BACKENDS entry names no BACKEND path."""

    @pytest.mark.parametrize(
        "config",
        [[{}], ["x", {}], ({},)],
        ids=["bare_entry", "non_dict_skipped", "tuple_config"],
    )
    def test_entry_without_backend_key_errors(self, config: object) -> None:
        with _partial_backends(config):
            ids = [m.id for m in checks.check_partial_backend_names_a_path()]
        assert ids == ["next.partial.E008"]

    @pytest.mark.parametrize("backend", [5, None, ""], ids=["int", "none", "empty"])
    def test_backend_that_is_no_dotted_path_errors(self, backend: object) -> None:
        with _partial_backends([{"BACKEND": backend}]):
            messages = checks.check_partial_backend_names_a_path()
        assert [m.id for m in messages] == ["next.partial.E008"]
        assert f"has the BACKEND {backend!r}" in messages[0].msg

    @pytest.mark.parametrize(
        "config", [[_BACKEND_DICT], "not-a-list"], ids=["valid_entry", "non_sequence"]
    )
    def test_valid_or_non_sequence_config_is_silent(self, config: object) -> None:
        with _partial_backends(config):
            assert checks.check_partial_backend_names_a_path() == []


class TestBackendPathCheck:
    """`next.conf.E004` fires when a PARTIAL_BACKENDS entry names no usable backend."""

    @pytest.mark.parametrize(
        ("dotted", "problem"),
        [
            ("no.such.Backend", "does not import"),
            ("pathlib.Path", "is no subclass of PartialProtocolBackend"),
            ("next.partial.PartialProtocolBackend", "is an abstract class"),
        ],
        ids=["unimportable", "wrong_kind", "abstract"],
    )
    def test_an_unusable_path_errors(self, dotted: str, problem: str) -> None:
        with _partial_backends([{"BACKEND": dotted}]):
            (message,) = checks.check_partial_backend_paths()
        assert message.id == "next.conf.E004"
        assert f"NEXT_FRAMEWORK['PARTIAL_BACKENDS'][0]['BACKEND'] {dotted!r}" in (
            message.msg
        )
        assert problem in message.msg

    @pytest.mark.parametrize(
        "config",
        [[_BACKEND_DICT], [{}], ["x"], [{"BACKEND": 5}], "not-a-list"],
        ids=["usable", "no_path", "non_dict", "non_string", "non_sequence"],
    )
    def test_a_usable_or_unnamed_backend_is_silent(self, config: object) -> None:
        with _partial_backends(config):
            assert checks.check_partial_backend_paths() == []


class TestBackendsShapeCheck:
    """`next.partial.E006` fires when PARTIAL_BACKENDS holds anything but a list."""

    @pytest.mark.parametrize(
        "configs",
        [(_BACKEND_DICT,), _BACKEND_DICT, "next.partial.JsonPartialProtocolBackend"],
        ids=["tuple", "bare_dict", "dotted_path"],
    )
    def test_non_list_value_errors(self, configs: object) -> None:
        with written({"PARTIAL_BACKENDS": configs}):
            ids = [m.id for m in checks.check_partial_backends_is_a_list()]
        assert ids == ["next.partial.E006"]

    @pytest.mark.parametrize(
        "framework",
        [{"PARTIAL_BACKENDS": [_BACKEND_DICT]}, {"PARTIAL_BACKENDS": []}, {}, "broken"],
        ids=["list_entry", "empty_list", "key_absent", "settings_not_a_dict"],
    )
    def test_list_or_absent_value_is_silent(self, framework: object) -> None:
        with override_settings(NEXT_FRAMEWORK=framework):
            assert checks.check_partial_backends_is_a_list() == []


class TestThirdPartyBackendPagesReachTheZoneChecks:
    """A backend that only reports its trees has its zones checked too."""

    def test_duplicate_zone_names_in_a_reported_tree(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "dup")
        page_file.write_text("x = 1")
        (page_file.parent / "template.djx").write_text(
            '{% zone "side" %}<p>{{ a }}</p>{% endzone %}'
            '{% zone "side" %}<p>{{ b }}</p>{% endzone %}'
        )

        with patch_checks_route_manager_with_routers(
            routers=[RootPagesRouter([tmp_path])]
        ):
            ids = [m.id for m in checks.check_duplicate_zone_names()]

        assert ids == ["next.partial.E001"]


class TestChecksSilentOnValidComposite:
    """A page with well-formed zones triggers none of the zone checks."""

    def test_all_page_checks_clear(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "valid")
        body = (
            '{% zone "header" %}<h1>{{ title }}</h1>{% endzone %}'
            '{% zone "feed" reload="loading" %}<ul>{{ items }}</ul>{% endzone %}'
        )
        with _composed_pages((page_file, body)):
            assert checks.check_duplicate_zone_names() == []
            assert checks.check_zone_name_is_slug() == []
            assert checks.check_zone_not_in_loop() == []
            assert checks.check_zone_not_in_if() == []
            assert checks.check_zone_not_in_has_perm() == []
            assert checks.check_with_directly_over_zone() == []
            assert checks.check_zone_skeletons_have_zones() == []
            assert checks.check_zone_skeletons_shown() == []


_ZONE_CHECKS = (
    checks.check_duplicate_zone_names,
    checks.check_zone_name_is_slug,
    checks.check_zone_not_in_loop,
    checks.check_zone_not_in_if,
    checks.check_repeated_form_has_key,
    checks.check_with_directly_over_zone,
    checks.check_zone_skeletons_have_zones,
    checks.check_zone_skeletons_shown,
)


@contextmanager
def _counting_collect() -> Generator[MagicMock]:
    """Count the composed templates the walk builds, one per page and walk."""
    with patch.object(
        page, "composed_template_for", wraps=page.composed_template_for
    ) as compose:
        yield compose


class TestComposedPagesMemo:
    """The seven zone checks share one walk of the composed-page tree."""

    def test_seven_checks_collect_pages_once(self, tmp_path: Path) -> None:
        page_file = _page_dir(tmp_path, "shared")
        body = '{% zone "z" %}<p>{{ a }}</p>{% endzone %}'
        with _composed_pages((page_file, body)), _counting_collect() as compose:
            for check in _ZONE_CHECKS:
                check()
        assert compose.call_count == 1

    def test_new_manager_invalidates_memo(self, tmp_path: Path) -> None:
        first_page = _page_dir(tmp_path, "one")
        with _composed_pages(
            (first_page, '{% zone "solo" %}<p>{{ a }}</p>{% endzone %}')
        ):
            assert checks.check_duplicate_zone_names() == []
        second_page = _page_dir(tmp_path, "two")
        dup = '{% zone "x" %}a{% endzone %}{% zone "x" %}b{% endzone %}'
        with _composed_pages((second_page, dup)):
            ids = [m.id for m in checks.check_duplicate_zone_names()]
        assert ids == ["next.partial.E001"]

    def test_a_check_cache_reset_recollects_on_a_live_manager(
        self, tmp_path: Path
    ) -> None:
        page_file = _page_dir(tmp_path, "live")
        body = '{% zone "z" %}<p>{{ a }}</p>{% endzone %}'
        with _composed_pages((page_file, body)), _counting_collect() as compose:
            checks.check_duplicate_zone_names()
            checks.check_zone_name_is_slug()
            assert compose.call_count == 1
            reset_check_caches()
            checks.check_zone_not_in_loop()
            assert compose.call_count == 2

    def test_memo_does_not_hide_the_error(self, tmp_path: Path) -> None:
        broken = _page_dir(tmp_path, "torn")
        body = '{% zone "z" %}b{% placeholder %}p{% endzone %}'
        with _composed_pages((broken, body)):
            checks.check_duplicate_zone_names()
            messages = checks.check_composed_templates_compile()
        assert [m.id for m in messages] == ["next.partial.E007"]


def _sse_entry(sse: object) -> dict[str, object]:
    return {**_BACKEND_DICT, "OPTIONS": {"SSE": sse}}


class TestSseOptionsCheck:
    """`next.partial.E014` fires on an SSE option the stream replaces by default."""

    @pytest.mark.parametrize(
        "sse",
        [
            {"RETRY_MS": 0, "HEARTBEAT_SECONDS": 0.5},
            {"RETRY_MS": 3000, "HEARTBEAT_SECONDS": 25},
            {"RETRY_MS": None},
            {},
        ],
        ids=["zero_retry", "defaults", "unset", "empty"],
    )
    def test_usable_options_are_silent(self, sse: object) -> None:
        with _partial_backends([_sse_entry(sse)]):
            assert checks.check_partial_backend_sse_options() == []

    @pytest.mark.parametrize(
        "configs",
        [["x"], [_BACKEND_DICT], [{**_BACKEND_DICT, "OPTIONS": "x"}]],
        ids=["non_dict_entry", "no_options", "options_not_a_dict"],
    )
    def test_entries_without_sse_options_are_silent(self, configs: object) -> None:
        with _partial_backends(configs):
            assert checks.check_partial_backend_sse_options() == []

    @pytest.mark.parametrize(
        ("sse", "count"),
        [
            ({"RETRY_MS": 0.5}, 1),
            ({"RETRY_MS": True}, 1),
            ({"RETRY_MS": -1}, 1),
            ({"HEARTBEAT_SECONDS": 0}, 1),
            ({"HEARTBEAT_SECONDS": "25"}, 1),
            ({"RETRY_MS": "3000", "HEARTBEAT_SECONDS": float("inf")}, 2),
            ("fast", 1),
        ],
        ids=[
            "fraction",
            "bool",
            "negative",
            "zero_heartbeat",
            "text_heartbeat",
            "both",
            "not_a_dict",
        ],
    )
    def test_unusable_options_error(self, sse: object, count: int) -> None:
        with _partial_backends([_sse_entry(sse)]):
            messages = checks.check_partial_backend_sse_options()
        assert [m.id for m in messages] == ["next.partial.E014"] * count
        assert all(m.hint for m in messages)


class _RetiredHookBackend(JsonPartialProtocolBackend):
    """A JSON backend overriding the hook no stream calls any more."""

    def sse_event(self, envelope: Envelope) -> str:
        return ""


class _MissingStreamBackend(PartialProtocolBackend):
    """A backend on the retired contract, abstract for want of `stream_data`."""

    content_type = "text/plain"

    def serialize_envelope(self, envelope: Envelope) -> bytes:
        return b""

    def deserialize_envelope(self, body: bytes) -> Envelope:
        return Envelope(version=body.decode())


class TestStreamDataContractCheck:
    """`next.partial.E015` fires on a backend written to the `sse_event` contract."""

    @pytest.mark.parametrize("name", ["_RetiredHookBackend", "_MissingStreamBackend"])
    def test_retired_contract_errors_with_a_hint(self, name: str) -> None:
        entry = {"BACKEND": f"tests.partial.test_checks.{name}"}
        with _partial_backends([entry]):
            (message,) = checks.check_partial_backend_implements_stream_data()
        assert message.id == "next.partial.E015"
        assert "stream_data(envelope, meta)" in message.hint

    @pytest.mark.parametrize(
        "configs",
        [
            [_BACKEND_DICT],
            ["x", {}],
            [{"BACKEND": "tests.partial.missing.Backend"}],
            [{"BACKEND": "next.partial.Envelope"}],
        ],
        ids=["stock", "no_backend", "unimportable", "not_a_backend"],
    )
    def test_current_or_unresolvable_entries_are_silent(self, configs: object) -> None:
        with _partial_backends(configs):
            assert checks.check_partial_backend_implements_stream_data() == []
