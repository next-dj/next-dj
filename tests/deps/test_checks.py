from collections.abc import Callable, Generator
from pathlib import Path
from unittest.mock import patch

import pytest
from django import forms as django_forms
from django.contrib.auth.models import Group, Permission
from django.core.checks import CheckMessage
from django.urls import resolve

from next.components.context import component
from next.deps import DObject, current_resolver
from next.deps.checks import (
    check_loader_settings,
    check_marker_types,
    check_object_component_contexts,
    check_object_declarations,
    check_object_form_parents,
    check_object_hints,
    check_object_managers,
    check_object_page_bindings,
    check_object_scope,
    check_unanswered_parameters,
    object_sites,
)
from next.forms import ActionRegistration, Form, FormWizard
from next.forms.manager import form_action_manager
from next.introspect import describe_callable
from tests.support import (
    DeferringProvider,
    bound_dependency,
    check_ids,
    installed_apps,
    isolated_form_registries,
    next_framework_settings_stand_in,
    routed,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.access import write_guard
from tests.support.checks import written
from tests.support.converters import ThirdsConverter, converters_registered
from tests.support.deps import DEFERRED_ANNOTATIONS
from tests.support.urlconfs import two_hosts


HEADER = """
from django.contrib.auth.models import Group, Permission

from next.deps import DObject
from next.pages import context


template = "x"
"""

PARENT = "permissions"
GROUP_ROUTE = "[int:group]"
CHAIN_ROUTE = "[int:permission]/[int:group]"

GROUP_CONTEXT = """
@context("roster")
def roster(group: DObject[Group]) -> Group:
    return group
"""

PERMISSION_ANCESTOR = """
@context("permissions", inherit_context=True)
def permissions(permission: DObject[Permission]) -> Permission:
    return permission
"""

PERMISSION_LOCAL = """
@context("permissions")
def permissions(permission: DObject[Permission]) -> Permission:
    return permission
"""

ROSTER_CHILD = """
@context("roster")
def roster(group: DObject[Group, "permissions"]) -> Group:
    return group
"""

TARGET_CONTEXT = """
@context("photo")
def photo(photo: DObject[Group]) -> Group:
    return photo


@context("caption")
def caption() -> str:
    return "caption"
"""

READS_TARGET_ROW = """
@context("more")
def more(photo: Group) -> list[Group]:
    return [photo]
"""

READS_TARGET_KEY = """
@context("more")
def more(caption: str) -> str:
    return caption
"""

COMPONENT_SOURCE = """
from django.contrib.auth.models import Group

from next import component
from next.deps import DObject


@component.context("card")
def card(group: DObject[Group]) -> str:
    return group.name
"""

COMPONENT_BACKEND = {
    "BACKEND": "next.components.FileComponentsBackend",
    "DIRS": [],
    "COMPONENTS_DIR": "_components",
}

CheckFunction = Callable[[], list[CheckMessage]]

MOUNTED_WALLETS = pytest.mark.parametrize(
    ("entry", "route"),
    [
        ('path("w/<int:wallet>/", pages("wallets"))', "/w/<int:wallet>/ops/"),
        ('path("t/<int:wallet>/", include("next.urls"))', "/t/<int:wallet>/ops/"),
    ],
    ids=["pages_include", "framework_include"],
)


def _run(
    root: Path, check: CheckFunction, *pages: tuple[str, str], **framework: object
) -> list:
    for trail, body in pages:
        write_page(root, trail, HEADER + body)
    with routed(root, **framework):
        return check()


def _run_mounted(root: Path, param: str, entry: str) -> list:
    write_app(root, "wallets", {"pages": ()})
    write_page(
        root / "wallets" / "pages",
        "ops",
        HEADER
        + f'\n@context("row")\ndef row({param}: DObject[Group]) -> Group:\n'
        + f"    return {param}\n",
    )
    urlconf = write_urlconf(root, "wallet_urls", entry)
    with installed_apps(root, "wallets", urlconf=urlconf):
        return check_object_page_bindings()


def _rows(group: DObject[Group]) -> Group:
    return group


def _member(group: DObject[Group, PARENT]) -> Group:
    return group


def _unresolved(group) -> None:
    return None


_unresolved.__annotations__ = {"group": "DObject[Missing]"}


def _opaque(group) -> None:
    return None


def _misnamed_request(request: int) -> None:
    return None


_opaque.__annotations__ = {"group": "DObject[Missing]"}
_opaque.__signature__ = "no signature"


def _registered(
    *,
    handler: Callable[..., object] | None = None,
    form_class: object = None,
    name: str = "object_check_action",
) -> None:
    form_action_manager.register_action(
        ActionRegistration(
            name=name,
            file_path=__file__,
            scope="shared",
            handler=handler,
            form_class=form_class,
        )
    )


@pytest.fixture()
def forms_isolated() -> Generator[None, None, None]:
    with isolated_form_registries():
        yield


@pytest.fixture()
def component_registrations() -> Generator[None, None, None]:
    before = set(component._registry._registry)
    yield
    for path in set(component._registry._registry) - before:
        component._registry.unregister(path)


class TestFailedRouters:
    """Every `DObject` check stays silent while the routers fail to load."""

    @pytest.mark.parametrize(
        "check",
        [
            check_object_component_contexts,
            check_object_form_parents,
            check_object_hints,
            check_object_managers,
            check_object_page_bindings,
            check_object_scope,
            check_unanswered_parameters,
        ],
    )
    def test_no_route_manager_draws_no_message(self, check: CheckFunction) -> None:
        failure = "broken"
        with patch(
            "next.deps.checks.get_route_manager", return_value=(None, [failure])
        ):
            assert object_sites() is None
            assert check() == []


class TestManagers:
    """A `DObject` model needs `visible_to` on its manager (`next.deps.E001`)."""

    def test_a_missing_hook_is_reported_once_per_model(self, tmp_path: Path) -> None:
        twice = GROUP_CONTEXT + (
            '\n@context("again")\ndef again(group: DObject[Group]) -> Group:\n'
            "    return group\n"
        )
        messages = _run(tmp_path / "pages", check_object_managers, (GROUP_ROUTE, twice))
        assert check_ids(messages) == ["next.deps.E001"]
        assert messages[0].obj is Group
        assert 'DObject[auth.Group] on parameter "group" of ' in messages[0].msg
        assert "auth.Group._default_manager.visible_to(scope)" in messages[0].msg

    def test_a_parent_marker_names_its_parent(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_managers,
            ("[int:permission]", PERMISSION_ANCESTOR),
            (CHAIN_ROUTE, ROSTER_CHILD),
        )
        assert check_ids(messages) == ["next.deps.E001", "next.deps.E001"]
        assert 'DObject[auth.Group, "permissions"]' in messages[1].msg

    def test_a_hooked_manager_is_silent(self, tmp_path: Path, scoped_models) -> None:
        assert (
            _run(
                tmp_path / "pages", check_object_managers, (GROUP_ROUTE, GROUP_CONTEXT)
            )
            == []
        )

    def test_an_uncallable_hook_counts_as_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Group._default_manager, "visible_to", "rows", raising=False)
        messages = _run(
            tmp_path / "pages", check_object_managers, (GROUP_ROUTE, GROUP_CONTEXT)
        )
        assert check_ids(messages) == ["next.deps.E001"]

    def test_a_named_dependency_is_read_too(self, tmp_path: Path) -> None:
        def owner(permission: DObject[Permission]) -> Permission:
            return permission

        with bound_dependency("owner", owner):
            messages = _run(tmp_path / "pages", check_object_managers)
        assert check_ids(messages) == ["next.deps.E001"]
        assert messages[0].obj is Permission

    def test_a_returned_marker_and_a_broken_hint_are_skipped(
        self, tmp_path: Path
    ) -> None:
        body = (
            '\n@context("made")\ndef made() -> DObject[Group]:\n    return None\n'
            '\n@context("broken")\ndef broken(group: "Missing") -> str:\n'
            '    return ""\n'
        )
        assert _run(tmp_path / "pages", check_object_managers, ("", body)) == []


class TestRouteKwargs:
    """A page `DObject` names a kwarg its route captures (`next.deps.W001`)."""

    def test_a_captured_kwarg_is_silent(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages", check_object_page_bindings, (GROUP_ROUTE, GROUP_CONTEXT)
        )
        assert messages == []

    @pytest.mark.parametrize(
        ("trail", "captured"),
        [("", "captures none"), ("[int:team]", "captures team")],
        ids=["root", "other_kwarg"],
    )
    def test_an_uncaptured_kwarg_warns(
        self, tmp_path: Path, trail: str, captured: str
    ) -> None:
        messages = _run(
            tmp_path / "pages", check_object_page_bindings, (trail, GROUP_CONTEXT)
        )
        assert check_ids(messages) == ["next.deps.W001"]
        assert captured in messages[0].msg
        assert 'by the URL kwarg "group"' in messages[0].msg
        assert messages[0].obj == str(tmp_path / "pages" / trail / "page.py")

    def test_a_refused_route_draws_no_warning(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            ("[int:team]/[int:team]", GROUP_CONTEXT),
        )
        assert messages == []

    @MOUNTED_WALLETS
    def test_a_kwarg_the_include_captures_is_silent(
        self, tmp_path: Path, entry: str, route: str
    ) -> None:
        assert _run_mounted(tmp_path, "wallet", entry) == []

    @MOUNTED_WALLETS
    def test_a_kwarg_no_part_of_the_route_captures_warns(
        self, tmp_path: Path, entry: str, route: str
    ) -> None:
        messages = _run_mounted(tmp_path, "account", entry)
        assert check_ids(messages) == ["next.deps.W001"]
        assert f'the route "{route}" of ' in messages[0].msg
        assert "captures wallet." in messages[0].msg

    def test_a_callable_under_two_keys_warns_once(self, tmp_path: Path) -> None:
        body = (
            '\n@context("first")\n@context("second")\n'
            "def both(group: DObject[Group]) -> Group:\n    return group\n"
        )
        messages = _run(tmp_path / "pages", check_object_page_bindings, ("", body))
        assert check_ids(messages) == ["next.deps.W001"]


class TestParents:
    """A page parent comes from a context running before it (`next.deps.E002`)."""

    def test_an_inherited_ancestor_value_binds_the_parent(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            ("[int:permission]", PERMISSION_ANCESTOR),
            (CHAIN_ROUTE, ROSTER_CHILD),
        )
        assert messages == []

    def test_an_uninherited_ancestor_value_misses(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            ("[int:permission]", PERMISSION_LOCAL),
            (CHAIN_ROUTE, ROSTER_CHILD),
        )
        assert check_ids(messages) == ["next.deps.E002"]
        assert '"permissions"' in messages[0].msg
        assert '"/<int:permission>/<int:group>/" route' in messages[0].msg
        assert '@context("permissions", inherit_context=True)' in messages[0].msg
        assert messages[0].obj == str(tmp_path / "pages" / CHAIN_ROUTE / "page.py")

    @pytest.mark.parametrize(
        ("body", "expected"),
        [
            (PERMISSION_LOCAL + ROSTER_CHILD, []),
            (ROSTER_CHILD + PERMISSION_LOCAL, []),
            (
                ROSTER_CHILD.replace('"roster"', '"roster", inherit_context=True')
                + PERMISSION_LOCAL,
                ["next.deps.E002"],
            ),
        ],
        ids=["parent_above", "parent_below", "child_inheritable"],
    )
    def test_the_run_order_of_the_page_decides(
        self, tmp_path: Path, body: str, expected: list[str]
    ) -> None:
        messages = _run(
            tmp_path / "pages", check_object_page_bindings, (CHAIN_ROUTE, body)
        )
        assert check_ids(messages) == expected

    @pytest.mark.parametrize(
        ("decoration", "expected"),
        [('"roster"', []), ('"roster", inherit_context=True', ["next.deps.E002"])],
        ids=["keyed_after_keyless", "inherited_before_keyless"],
    )
    def test_a_keyless_context_leaves_later_parents_unjudged(
        self, tmp_path: Path, decoration: str, expected: list[str]
    ) -> None:
        child = ROSTER_CHILD.replace('"roster"', decoration)
        keyless = "\n@context\ndef extra() -> dict:\n    return {}\n"
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            (CHAIN_ROUTE, keyless + child),
        )
        assert check_ids(messages) == expected


class TestFormParents:
    """A form handler or hook declares no parent `DObject` (`next.deps.E003`)."""

    def test_a_handler_parent_is_reported(self, tmp_path: Path, forms_isolated) -> None:
        _registered(handler=_member)
        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]
        assert messages[0].obj == describe_callable(_member)
        assert "a form handler or hook resolves with no page context" in (
            messages[0].msg
        )

    def test_a_handler_under_two_actions_is_reported_once(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        _registered(handler=_member, name="first_member_action")
        _registered(handler=_member, name="second_member_action")
        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]

    def test_a_parentless_handler_is_silent(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        _registered(handler=_rows)
        assert _run(tmp_path / "pages", check_object_form_parents) == []

    def test_a_form_hook_parent_is_reported(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        class MemberForm(Form):
            @classmethod
            def get_initial(cls, group: DObject[Group, PARENT]) -> dict:
                return {}

        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]
        assert messages[0].obj == describe_callable(MemberForm.get_initial)

    def test_an_object_permission_parent_is_reported(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        class GuardedForm(Form):
            def has_object_permission(self, group: DObject[Group, PARENT]) -> bool:
                return True

        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]
        assert messages[0].obj == describe_callable(GuardedForm.has_object_permission)

    @pytest.mark.parametrize("site", ["check_permissions", "done", "step"])
    def test_a_wizard_parent_is_reported(
        self, tmp_path: Path, forms_isolated, site: str
    ) -> None:
        class StepForm(django_forms.Form):
            def has_object_permission(self, group: DObject[Group, PARENT]) -> bool:
                return True

        class PlainStep(django_forms.Form):
            pass

        def check_permissions(cls, group: DObject[Group, PARENT]) -> bool:
            return True

        def done(self, group: DObject[Group, PARENT]) -> None:
            return None

        hooks = {
            "check_permissions": {"check_permissions": classmethod(check_permissions)},
            "done": {"done": done},
            "step": {},
        }[site]
        step = StepForm if site == "step" else PlainStep
        meta = type("Meta", (), {"steps": [("only", step)]})
        wizard = type("MemberWizard", (FormWizard,), {"Meta": meta, **hooks})
        expected = {
            "check_permissions": wizard.check_permissions,
            "done": wizard.done,
            "step": StepForm.has_object_permission,
        }[site]
        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]
        assert messages[0].obj == describe_callable(expected)

    def test_a_form_factory_parent_is_reported(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        def factory(group: DObject[Group, PARENT]) -> type:
            return Form

        _registered(handler=_rows, form_class=factory)
        messages = _run(tmp_path / "pages", check_object_form_parents)
        assert check_ids(messages) == ["next.deps.E003"]
        assert messages[0].obj == describe_callable(factory)

    def test_a_plain_form_without_hooks_is_silent(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        class PlainForm(django_forms.Form):
            pass

        _registered(form_class=PlainForm)
        assert _run(tmp_path / "pages", check_object_form_parents) == []


class TestComponentContexts:
    """A `@component.context` callable declares no `DObject` (`next.deps.E004`)."""

    @pytest.mark.parametrize("location", ["page_tree", "project_root"])
    def test_a_component_marker_is_reported(
        self, tmp_path: Path, component_registrations, location: str
    ) -> None:
        roots = tmp_path / "components"
        backend = {**COMPONENT_BACKEND, "DIRS": [str(roots)]}
        folder = (
            tmp_path / "pages" / "_components" / "card"
            if location == "page_tree"
            else roots / "card"
        )
        folder.mkdir(parents=True)
        (folder / "component.py").write_text(COMPONENT_SOURCE)
        (folder / "component.djx").write_text("{{ card }}")
        messages = _run(
            tmp_path / "pages",
            check_object_component_contexts,
            ("", ""),
            COMPONENT_BACKENDS=[backend],
        )
        assert check_ids(messages) == ["next.deps.E004"]
        assert "a component context never receives" in messages[0].msg

    def test_a_callable_under_two_keys_is_reported_once(
        self, tmp_path: Path, component_registrations
    ) -> None:
        source = tmp_path / "components" / "card" / "component.py"
        component._registry.register(source, "first", _rows)
        component._registry.register(source, "second", _rows)
        backend = {**COMPONENT_BACKEND, "DIRS": [str(tmp_path / "components")]}
        messages = _run(
            tmp_path / "pages",
            check_object_component_contexts,
            ("", ""),
            COMPONENT_BACKENDS=[backend],
        )
        assert check_ids(messages) == ["next.deps.E004"]

    def test_no_component_backend_reads_no_component(
        self, tmp_path: Path, component_registrations
    ) -> None:
        component._registry.register(tmp_path / "component.py", "card", _rows)
        stand_in = next_framework_settings_stand_in(COMPONENT_BACKENDS=[])
        with patch("next.components.sources.next_framework_settings", stand_in):
            assert _run(tmp_path / "pages", check_object_component_contexts) == []


class TestHints:
    """A `DObject` sits on a callable whose hints resolve (`next.deps.E006`)."""

    def test_an_unresolved_page_hint_is_reported(self, tmp_path: Path) -> None:
        body = (
            '\n@context("roster")\ndef roster(group: "DObject[Missing]") -> str:\n'
            '    return ""\n'
        )
        messages = _run(tmp_path / "pages", check_object_hints, ("", body))
        assert check_ids(messages) == ["next.deps.E006"]
        assert 'Parameter "group" of "roster"' in messages[0].msg

    def test_an_unquoted_hint_never_defined_is_reported(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(
            root,
            "",
            DEFERRED_ANNOTATIONS
            + HEADER
            + '\n@context("roster")\ndef roster(group: DObject[Missing]) -> str:\n'
            + '    return ""\n',
        )
        with routed(root):
            messages = check_object_hints()
        assert check_ids(messages) == ["next.deps.E006"]
        assert 'Parameter "group" of "roster"' in messages[0].msg

    def test_an_unresolved_dependency_hint_is_reported(self, tmp_path: Path) -> None:
        with bound_dependency("later", _unresolved):
            messages = _run(tmp_path / "pages", check_object_hints)
        assert check_ids(messages) == ["next.deps.E006"]
        assert messages[0].obj == describe_callable(_unresolved)

    @pytest.mark.parametrize(
        "annotation",
        ['"Missing"', '"MyDObjectish[Missing]"', "DObject[Group]"],
        ids=["other_name", "longer_name", "resolved"],
    )
    def test_any_other_hint_is_silent(self, tmp_path: Path, annotation: str) -> None:
        body = (
            f'\n@context("roster")\ndef roster(group: {annotation}) -> str:\n'
            '    return ""\n'
        )
        assert _run(tmp_path / "pages", check_object_hints, ("", body)) == []

    def test_an_uninspectable_callable_is_skipped(self, tmp_path: Path) -> None:
        with bound_dependency("opaque", _opaque):
            assert _run(tmp_path / "pages", check_object_hints) == []


class TestScope:
    """A project with a `DObject` registers `scope` (`next.deps.E005`)."""

    def test_a_marker_without_scope_is_reported(self, tmp_path: Path) -> None:
        messages = _run(
            tmp_path / "pages", check_object_scope, (GROUP_ROUTE, GROUP_CONTEXT)
        )
        assert check_ids(messages) == ["next.deps.E005"]
        assert 'DObject[auth.Group] on parameter "group"' in messages[0].msg
        assert '@current_resolver().dependency("scope")' in messages[0].msg

    def test_a_registered_scope_is_silent(self, tmp_path: Path) -> None:
        with bound_dependency("scope", lambda: None):
            messages = _run(
                tmp_path / "pages", check_object_scope, (GROUP_ROUTE, GROUP_CONTEXT)
            )
        assert messages == []

    def test_a_project_without_markers_needs_no_scope(self, tmp_path: Path) -> None:
        assert _run(tmp_path / "pages", check_object_scope, ("", "")) == []


METADATA_GROUP = """
from next.pages import page


@page.metadata
def meta(group: DObject[Group]) -> dict:
    return {"title": group.name}
"""

METADATA_MEMBER = """
from next.pages import page


@page.metadata
def meta(group: DObject[Group, "permissions"]) -> dict:
    return {"title": group.name}
"""

INHERITED_METADATA = """
from next.pages import page


@page.metadata(inherit=True)
def meta(group: DObject[Group]) -> dict:
    return {"title": group.name}
"""


class TestMetadataCallables:
    """A `DObject` on `@page.metadata` answers the same checks a context does."""

    @pytest.mark.parametrize(
        ("trail", "expected"),
        [(GROUP_ROUTE, []), ("", ["next.deps.W001"])],
        ids=["captured", "uncaptured"],
    )
    def test_route_kwargs(self, tmp_path: Path, trail: str, expected) -> None:
        messages = _run(
            tmp_path / "pages", check_object_page_bindings, (trail, METADATA_GROUP)
        )
        assert check_ids(messages) == expected

    @pytest.mark.parametrize(
        ("before", "expected"),
        [
            pytest.param("", ["next.deps.E002"], id="no-parent"),
            pytest.param(PERMISSION_LOCAL, [], id="parent-context"),
            pytest.param(
                "\n@context\ndef extra() -> dict:\n    return {}\n",
                [],
                id="after-keyless",
            ),
        ],
    )
    def test_parents(self, tmp_path: Path, before: str, expected) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            (CHAIN_ROUTE, before + METADATA_MEMBER),
        )
        assert check_ids(messages) == expected

    def test_an_inherited_ancestor_context_binds_the_parent(
        self, tmp_path: Path
    ) -> None:
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            ("[int:permission]", PERMISSION_ANCESTOR),
            (CHAIN_ROUTE, METADATA_MEMBER),
        )
        assert messages == []

    def test_an_inherited_callable_is_judged_on_every_route(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        messages = _run(
            root,
            check_object_page_bindings,
            ("[int:permission]", INHERITED_METADATA),
            (CHAIN_ROUTE, ""),
        )
        assert check_ids(messages) == ["next.deps.W001"]
        assert messages[0].obj == str(root / "[int:permission]" / "page.py")

    def test_a_refused_chain_is_not_judged(self, tmp_path: Path) -> None:
        body = METADATA_GROUP + '\nmetadata = {"title": "x"}\n'
        messages = _run(tmp_path / "pages", check_object_page_bindings, ("", body))
        assert messages == []

    @pytest.mark.parametrize(
        ("check", "expected"),
        [
            pytest.param(check_object_managers, ["next.deps.E001"], id="managers"),
            pytest.param(check_object_scope, ["next.deps.E005"], id="scope"),
        ],
    )
    def test_the_project_checks(self, tmp_path: Path, check, expected) -> None:
        messages = _run(tmp_path / "pages", check, (GROUP_ROUTE, METADATA_GROUP))
        assert check_ids(messages) == expected

    def test_an_unresolved_hint(self, tmp_path: Path) -> None:
        body = (
            "\nfrom next.pages import page\n\n\n@page.metadata\n"
            'def meta(group: "DObject[Missing]") -> dict:\n    return {}\n'
        )
        messages = _run(tmp_path / "pages", check_object_hints, ("", body))
        assert check_ids(messages) == ["next.deps.E006"]

    def test_a_page_that_failed_to_load_is_not_judged(self, tmp_path: Path) -> None:
        broken = METADATA_GROUP + '\nraise RuntimeError("broken page")\n'
        messages = _run(
            tmp_path / "pages",
            check_object_page_bindings,
            ("", broken),
            ("[int:team]", METADATA_GROUP),
        )
        assert check_ids(messages) == ["next.deps.W001"]
        assert messages[0].obj == str(tmp_path / "pages" / "[int:team]" / "page.py")


DECLARES_GROUP = """
from next.pages import page

page.permission_required("auth.view_group", obj=DObject[Group])
"""


class TestObjectDeclarations:
    """An `obj=DObject[...]` reads the kwarg named for its model (`next.deps.E007`)."""

    @pytest.mark.parametrize(
        ("trail", "expected"),
        [(GROUP_ROUTE, []), ("[int:team]", ["next.deps.E007"])],
        ids=["captured", "uncaptured"],
    )
    def test_the_page_route(self, tmp_path: Path, trail: str, expected) -> None:
        messages = _run(
            tmp_path / "pages", check_object_declarations, (trail, DECLARES_GROUP)
        )
        assert check_ids(messages) == expected

    def test_an_inherited_one_is_judged_on_every_page_below_it(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        declaring = write_guard(
            root,
            "from django.contrib.auth.models import Group\n\n"
            "from next.deps import DObject\n\n"
            "page.permission_required(\n"
            '    "auth.view_group", obj=DObject[Group], inherit=True\n'
            ")\n",
        )
        messages = _run(
            root, check_object_declarations, (GROUP_ROUTE, ""), ("[int:team]", "")
        )
        assert check_ids(messages) == ["next.deps.E007"]
        assert messages[0].obj == str(declaring)
        assert (
            "permission_required('auth.view_group', obj=DObject[auth.Group]) in "
            f'{declaring} loads its row by the URL kwarg "group"'
        ) in messages[0].msg
        assert 'route "/<int:team>/"' in messages[0].msg
        assert "[int:group]" in messages[0].hint

    def test_a_lifted_page_is_not_judged(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_guard(
            root,
            "from django.contrib.auth.models import Group\n\n"
            "from next.deps import DObject\n\n"
            "page.permission_required(\n"
            '    "auth.view_group", obj=DObject[Group], inherit=True\n'
            ")\n",
        )
        messages = _run(
            root,
            check_object_declarations,
            ("[int:team]", "\nfrom next.pages import page\n\npage.public()\n"),
        )
        assert messages == []

    @pytest.mark.parametrize(
        ("check", "expected"),
        [
            pytest.param(check_object_managers, ["next.deps.E001"], id="managers"),
            pytest.param(check_object_scope, ["next.deps.E005"], id="scope"),
        ],
    )
    def test_the_project_checks(self, tmp_path: Path, check, expected) -> None:
        messages = _run(tmp_path / "pages", check, (GROUP_ROUTE, DECLARES_GROUP))
        assert check_ids(messages) == expected
        assert (
            "permission_required('auth.view_group', obj=DObject[auth.Group]) in "
        ) in messages[0].msg

    def test_a_declaration_on_two_pages_is_judged_once(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_guard(
            root,
            "from django.contrib.auth.models import Group\n\n"
            "from next.deps import DObject\n\n"
            "page.permission_required(\n"
            '    "auth.view_group", obj=DObject[Group], inherit=True\n'
            ")\n",
        )
        messages = _run(
            root, check_object_managers, (GROUP_ROUTE, ""), (f"{GROUP_ROUTE}/more", "")
        )
        assert check_ids(messages) == ["next.deps.E001"]


class TestInterceptPages:
    """An intercept page is judged over the URL kwargs of the page it serves over."""

    def _site(self, root: Path, source: str) -> None:
        write_page(root, "photo/[int:pk]", HEADER)
        write_page(root, "photo/(.)[int:pk]", HEADER + source)

    def test_a_kwarg_the_target_captures_is_silent(self, tmp_path: Path) -> None:
        source = (
            '\n@context("row")\ndef row(pk: DObject[Group]) -> Group:\n    return pk\n'
        )
        self._site(tmp_path / "pages", source)
        with routed(tmp_path / "pages"):
            assert check_object_page_bindings() == []

    def test_a_kwarg_the_target_lacks_warns(self, tmp_path: Path) -> None:
        self._site(tmp_path / "pages", GROUP_CONTEXT)
        with routed(tmp_path / "pages"):
            messages = check_object_page_bindings()
        assert check_ids(messages) == ["next.deps.W001"]
        assert "captures pk." in messages[0].msg

    def test_an_object_permission_the_target_lacks_is_unbound(
        self, tmp_path: Path
    ) -> None:
        self._site(tmp_path / "pages", DECLARES_GROUP)
        with routed(tmp_path / "pages"):
            messages = check_object_declarations()
        assert check_ids(messages) == ["next.deps.E007"]
        assert 'route "/photo/<int:pk>/"' in messages[0].msg

    def test_a_kwarg_the_include_captures_is_silent(self, tmp_path: Path) -> None:
        write_app(tmp_path, "wallets", {"pages": ()})
        pages = tmp_path / "wallets" / "pages"
        write_page(pages, "photo", HEADER)
        write_page(pages, "(.)photo", HEADER + GROUP_CONTEXT)
        urlconf = write_urlconf(
            tmp_path, "wallet_urls", 'path("w/<int:group>/", pages("wallets"))'
        )
        with installed_apps(tmp_path, "wallets", urlconf=urlconf):
            assert check_object_page_bindings() == []

    @pytest.mark.parametrize("resolved", [False, True], ids=["fresh", "resolved"])
    @pytest.mark.parametrize(
        ("check", "source"),
        [
            pytest.param(check_marker_types, READS_TARGET_ROW, id="key-named-as-kwarg"),
            pytest.param(check_unanswered_parameters, READS_TARGET_KEY, id="key"),
        ],
    )
    def test_a_target_key_read_by_name_is_answered(
        self, tmp_path: Path, check: CheckFunction, source: str, *, resolved: bool
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "photo/[int:photo]", HEADER + TARGET_CONTEXT)
        write_page(root, "photo/(.)[int:photo]", HEADER + source)

        with routed(root):
            if resolved:
                resolve("/photo/3/")
            messages = check()

        assert messages == []


class TestLoaderSettings:
    """`check_loader_settings` reports `LOADER` misfits."""

    def test_silent_without_the_scope(self) -> None:
        with written({}):
            assert check_loader_settings() == []

    def test_unknown_keys_and_misfits_are_named(self) -> None:
        with written({"LOADER": {"BATCH": 1, "WINDOW": -1}}):
            unknown, misfit = check_loader_settings()
        assert unknown.id == "next.conf.E001"
        assert unknown.msg.startswith("NEXT_FRAMEWORK['LOADER'] has unknown keys")
        assert misfit.id == "next.conf.E005"
        assert misfit.msg.startswith("NEXT_FRAMEWORK['LOADER']['WINDOW'] must be")


ITEMS_CONTEXT = """
@context("items")
def items() -> list:
    return []
"""


def _keyed(key: str, signature: str = "", *, inherit: bool = False) -> str:
    flag = ", inherit_context=True" if inherit else ""
    return f'\n@context("{key}"{flag})\ndef {key}({signature}) -> int:\n    return 0\n'


class TestUnansweredParameters:
    """A parameter with no default is one something fills (`next.deps.E008`)."""

    def test_a_context_typo_is_reported_with_its_route(self, tmp_path: Path) -> None:
        body = ITEMS_CONTEXT + (
            '\n@context("total")\ndef total(itemz) -> int:\n    return 0\n'
        )
        messages = _run(
            tmp_path / "pages", check_unanswered_parameters, ("[int:group]", body)
        )
        assert check_ids(messages) == ["next.deps.E008"]
        assert 'Parameter "itemz" of "total"' in messages[0].msg
        assert 'on the "/<int:group>/" route of ' in messages[0].msg
        assert "Fix the name" in messages[0].msg

    @pytest.mark.parametrize(
        "signature",
        ["items", "group", "request", "itemz=None", "page: DQuery[int]"],
        ids=["context_key", "route_kwarg", "request", "default", "marker"],
    )
    def test_a_supplied_parameter_is_silent(
        self, tmp_path: Path, signature: str
    ) -> None:
        body = ITEMS_CONTEXT + (
            "\nfrom next.urls import DQuery\n\n"
            f'@context("total")\ndef total({signature}) -> int:\n    return 0\n'
        )
        messages = _run(
            tmp_path / "pages", check_unanswered_parameters, ("[int:group]", body)
        )
        assert messages == []

    @pytest.mark.parametrize(
        ("pages", "named"),
        [
            pytest.param([("", _keyed("rows", "rows"))], ["rows"], id="own-key"),
            pytest.param(
                [("", _keyed("rows")), ("a", _keyed("rows", "rows"))],
                ["rows"],
                id="own-key-the-page-above-keeps",
            ),
            pytest.param(
                [("", _keyed("rows", inherit=True)), ("a", _keyed("rows", "rows"))],
                [],
                id="own-key-inherited",
            ),
            pytest.param(
                [("", _keyed("total", "rows", inherit=True) + _keyed("rows"))],
                ["rows"],
                id="inheritable-reading-a-page-key",
            ),
            pytest.param(
                [("", _keyed("total", "rows=()", inherit=True)), ("a", _keyed("rows"))],
                [],
                id="descendant-key-with-a-default",
            ),
            pytest.param(
                [("a", _keyed("total", "rows", inherit=True)), ("a/b", _keyed("rows"))],
                ["rows", "rows"],
                id="ancestor-reading-a-descendant-key",
            ),
            pytest.param(
                [("", _keyed("total", "rows") + _keyed("rows"))], [], id="read-below"
            ),
            pytest.param(
                [("", _keyed("total", "rows") + _keyed("rows", "total"))],
                [],
                id="circle-left-to-its-own-check",
            ),
        ],
    )
    def test_a_key_counts_from_where_it_ran(
        self, tmp_path: Path, pages: list[tuple[str, str]], named: list[str]
    ) -> None:
        messages = _run(tmp_path / "pages", check_unanswered_parameters, *pages)

        assert check_ids(messages) == ["next.deps.E008"] * len(named)
        assert all(
            f'Parameter "{name}"' in message.msg
            for name, message in zip(named, messages, strict=True)
        )

    def test_a_keyless_context_leaves_every_key_open(self, tmp_path: Path) -> None:
        body = (
            "\n@context\ndef everything() -> dict:\n    return {}\n"
            '\n@context("total")\ndef total(itemz) -> int:\n    return 0\n'
        )
        messages = _run(tmp_path / "pages", check_unanswered_parameters, ("", body))
        assert messages == []

    @pytest.mark.parametrize(
        ("signature", "expected"),
        [("request, group", []), ("items", ["next.deps.E008"])],
        ids=["request_and_kwarg", "context_key"],
    )
    def test_a_render_receives_no_page_context(
        self, tmp_path: Path, signature: str, expected: list[str]
    ) -> None:
        body = ITEMS_CONTEXT + f'\ndef render({signature}) -> str:\n    return ""\n'
        messages = _run(
            tmp_path / "pages", check_unanswered_parameters, ("[int:group]", body)
        )
        assert check_ids(messages) == expected

    def test_a_metadata_callable_reads_an_open_context(self, tmp_path: Path) -> None:
        body = (
            "\nfrom next.pages import page\n\n"
            "@page.metadata\ndef meta(anything, request: int) -> dict:\n"
            "    return {}\n"
        )
        messages = _run(tmp_path / "pages", check_unanswered_parameters, ("", body))
        assert check_ids(messages) == ["next.deps.E008"]
        assert 'Parameter "request" of "meta"' in messages[0].msg

    def test_an_unresolved_hint_adds_its_advice(self, tmp_path: Path) -> None:
        body = '\ndef render(slug: "DUrl[int]") -> str:\n    return ""\n'
        messages = _run(tmp_path / "pages", check_unanswered_parameters, ("", body))
        assert check_ids(messages) == ["next.deps.E008"]
        assert "keep `from __future__ import annotations` out" in messages[0].msg

    def test_a_form_handler_is_judged_where_it_runs(
        self, tmp_path: Path, forms_isolated
    ) -> None:
        _registered(handler=_misnamed_request)
        messages = _run(tmp_path / "pages", check_unanswered_parameters)
        assert check_ids(messages) == ["next.deps.E008"]
        assert "fills it where it runs" in messages[0].msg
        assert messages[0].obj == describe_callable(_misnamed_request)

    def test_a_component_and_a_dependency_are_judged_once(
        self, tmp_path: Path, component_registrations
    ) -> None:
        source = tmp_path / "components" / "card" / "component.py"
        component._registry.register(source, "card", _misnamed_request)
        backend = {**COMPONENT_BACKEND, "DIRS": [str(tmp_path / "components")]}
        with bound_dependency("misnamed", _misnamed_request):
            messages = _run(
                tmp_path / "pages",
                check_unanswered_parameters,
                ("", ""),
                COMPONENT_BACKENDS=[backend],
            )
        assert check_ids(messages) == ["next.deps.E008"]

    def test_a_deferring_third_party_provider_may_answer(self, tmp_path: Path) -> None:
        body = '\n@context("total")\ndef total(itemz) -> int:\n    return 0\n'
        provider = DeferringProvider("itemz")
        current_resolver().prepend_provider(provider)
        try:
            messages = _run(tmp_path / "pages", check_unanswered_parameters, ("", body))
        finally:
            current_resolver().remove_provider(provider)
        assert messages == []

    def test_an_uninspectable_callable_is_skipped(self, tmp_path: Path) -> None:
        with bound_dependency("opaque", _opaque):
            assert _run(tmp_path / "pages", check_unanswered_parameters) == []


_MARKER_HEAD = """from datetime import time
from typing import Literal

from next.pages import context
from next.urls import DQuery, DUrl

template = "x"
"""

_QUERY_TIME = """
@context("at")
def at(at: DQuery[time] = None) -> object:
    return at
"""

_RENDER_UNION = """
def render(slot: DUrl["slot", int | str]) -> str:
    return ""
"""

_QUERY_LITERAL = """
@context("sort")
def sort(sort: DQuery[Literal["a", "b"]] = "a") -> str:
    return sort
"""

_QUERY_UNRESOLVED = """
@context("late")
def late(late: "DQuery[Missing]" = None) -> object:
    return late
"""


class TestMarkerTypes:
    """A `DUrl` or `DQuery` reads its value as a type text reads as (`next.deps.E009`)."""

    def _run(self, root: Path, body: str) -> list:
        write_page(root, "", _MARKER_HEAD + body)
        with routed(root):
            return check_marker_types()

    @pytest.mark.parametrize(
        ("body", "spelled"),
        [
            (_QUERY_TIME, 'Parameter "at" reads its DQuery value as time'),
            (_RENDER_UNION, 'Parameter "slot" reads its DUrl value as int | str'),
        ],
        ids=["context_query", "render_url"],
    )
    def test_an_unreadable_type_is_reported(
        self, tmp_path: Path, body: str, spelled: str
    ) -> None:
        messages = self._run(tmp_path / "pages", body)
        assert check_ids(messages) == ["next.deps.E009"]
        assert messages[0].msg.startswith(spelled)
        assert "whose first call raises TypeError." in messages[0].msg

    @pytest.mark.parametrize(
        "body", [_QUERY_LITERAL, _QUERY_UNRESOLVED], ids=["readable", "unresolved_hint"]
    )
    def test_a_readable_or_unresolved_marker_is_silent(
        self, tmp_path: Path, body: str
    ) -> None:
        assert self._run(tmp_path / "pages", body) == []

    def test_no_route_manager_draws_no_message(self) -> None:
        with patch("next.deps.checks.get_route_manager", return_value=(None, ["x"])):
            assert check_marker_types() == []

    def test_a_segment_a_project_converter_builds_is_silent(
        self, tmp_path: Path
    ) -> None:
        root = tmp_path / "pages"
        write_page(root, "[thirds:slot]", _MARKER_HEAD + _RENDER_UNION)
        with converters_registered(thirds=ThirdsConverter()), routed(root):
            assert check_marker_types() == []


def _named(signature: str, *, key: str = "v", inherit: bool = False) -> str:
    flag = ", inherit_context=True" if inherit else ""
    return f'\n@context("{key}"{flag})\ndef v({signature}) -> object:\n    return 0\n'


class TestKwargTypes:
    """A parameter read by the name of a URL kwarg reads a type text reads as (E009)."""

    def _run(self, root: Path, *pages: tuple[str, str]) -> list:
        for trail, body in pages:
            write_page(root, trail, _MARKER_HEAD + body)
        with routed(root):
            return check_marker_types()

    @pytest.mark.parametrize(
        ("body", "spelled"),
        [
            (_named("slug: time"), "time"),
            (_named("slug: int | str"), "int | str"),
            (_named("slug: set[int] = None"), "set[int]"),
            ('\ndef render(slug: time) -> str:\n    return ""\n', "time"),
        ],
        ids=["context", "union", "default", "render"],
    )
    def test_an_unreadable_type_is_reported(
        self, tmp_path: Path, body: str, spelled: str
    ) -> None:
        messages = self._run(tmp_path / "pages", ("[slug]", body))
        assert check_ids(messages) == ["next.deps.E009"]
        assert messages[0].msg.startswith(
            f'Parameter "slug" reads the URL kwarg of its name as {spelled}, which '
        )
        assert 'whose first call on the "/<str:slug>/" route of ' in messages[0].msg

    @pytest.mark.parametrize(
        "signature",
        [
            "slug",
            "slug: int",
            "slug: Literal['a', 'b']",
            "slug: object",
            "slug: DQuery[time] = None",
            "other: time = None",
            "*slug: time",
            "slug: 'Missing'",
        ],
        ids=[
            "bare",
            "readable",
            "literal",
            "object",
            "query_marker",
            "no_kwarg",
            "variadic",
            "unresolved_hint",
        ],
    )
    def test_a_parameter_the_provider_reads_or_never_fills_is_silent(
        self, tmp_path: Path, signature: str
    ) -> None:
        messages = self._run(tmp_path / "pages", ("[slug]", _named(signature)))
        assert not [m for m in messages if "URL kwarg of its name" in m.msg]

    def test_a_kwarg_a_project_converter_builds_is_silent(self, tmp_path: Path) -> None:
        with converters_registered(thirds=ThirdsConverter()):
            messages = self._run(
                tmp_path / "pages", ("[thirds:slug]", _named("slug: time"))
            )
        assert messages == []

    @pytest.mark.parametrize("converter", ["int", "slug", "uuid", "path"])
    def test_a_kwarg_a_stock_converter_builds_is_judged(
        self, tmp_path: Path, converter: str
    ) -> None:
        messages = self._run(
            tmp_path / "pages", (f"[{converter}:slug]", _named("slug: time"))
        )
        assert check_ids(messages) == ["next.deps.E009"]
        assert f'"/<{converter}:slug>/" route' in messages[0].msg

    def test_a_context_key_of_the_kwarg_name_fills_it_first(
        self, tmp_path: Path
    ) -> None:
        body = _named("", key="slug").replace("def v", "def own") + _named("slug: time")
        assert self._run(tmp_path / "pages", ("[slug]", body)) == []

    def test_a_key_running_later_leaves_the_kwarg_judged(self, tmp_path: Path) -> None:
        body = _named("slug: time", inherit=True) + _named("", key="slug").replace(
            "def v", "def own"
        )
        messages = self._run(tmp_path / "pages", ("[slug]", body))
        assert check_ids(messages) == ["next.deps.E009"]

    def test_a_callable_many_routes_run_is_reported_once(self, tmp_path: Path) -> None:
        messages = self._run(
            tmp_path / "pages",
            ("[slug]", _named("slug: time", inherit=True)),
            ("[slug]/edit", ""),
        )
        assert check_ids(messages) == ["next.deps.E009"]
        assert '"/<str:slug>/" route' in messages[0].msg


_PASSING = 'path("w/<str:group>/", pages("wallets"))'
_BARE = 'path("bare/", pages("wallets", namespace="bare"))'
_AGAIN = 'path("again/", pages("wallets", namespace="again"))'
_TEAM = 'path("t/<int:team>/", pages("wallets", namespace="team"))'
_RENDER_GROUP = '\ndef render(group) -> str:\n    return ""\n'
_RENDER_TIME = (
    '\nfrom datetime import time\n\n\ndef render(group: time) -> str:\n    return ""\n'
)


class TestTreeUnderSeveralAddresses:
    """A page is judged at each address that passes kwargs of its own."""

    def _messages(
        self,
        root: Path,
        check: CheckFunction,
        body: str,
        main: tuple[str, ...],
        sub: tuple[str, ...] = (),
    ) -> tuple[Path, list[CheckMessage]]:
        write_app(root, "wallets", {"pages": ()})
        page_file = write_page(root / "wallets" / "pages", "ops", HEADER + body)
        first = write_urlconf(root, "wallet_main_urls", *main)
        second = write_urlconf(root, "wallet_sub_urls", *sub) if sub else first
        with two_hosts(root, "wallets", main=first, sub=second):
            return page_file, check()

    @pytest.mark.parametrize(
        "several",
        [pytest.param(False, id="one-urlconf"), pytest.param(True, id="two-urlconfs")],
    )
    @pytest.mark.parametrize(
        ("check", "body", "code", "holder", "named"),
        [
            pytest.param(
                check_object_page_bindings,
                GROUP_CONTEXT,
                "next.deps.W001",
                "sub",
                'but the route "/bare/ops/" of {page}{place} captures none.',
                id="W001",
            ),
            pytest.param(
                check_object_page_bindings,
                ROSTER_CHILD,
                "next.deps.E002",
                "main",
                'on the "/w/<str:group>/ops/" route{place} provides.',
                id="E002",
            ),
            pytest.param(
                check_object_declarations,
                DECLARES_GROUP,
                "next.deps.E007",
                "sub",
                'but the route "/bare/ops/" of {page} under it{place} captures none,',
                id="E007",
            ),
            pytest.param(
                check_unanswered_parameters,
                _RENDER_GROUP,
                "next.deps.E008",
                "sub",
                'on the "/bare/ops/" route of {page}{place}, as no',
                id="E008",
            ),
            pytest.param(
                check_marker_types,
                _RENDER_TIME,
                "next.deps.E009",
                "main",
                'on the "/w/<str:group>/ops/" route of {page}{place} raises TypeError.',
                id="E009",
            ),
        ],
    )
    def test_the_address_at_fault_is_named_once(
        self,
        tmp_path: Path,
        check: CheckFunction,
        body: str,
        code: str,
        holder: str,
        named: str,
        *,
        several: bool,
    ) -> None:
        entries = ((_PASSING,), (_BARE, _AGAIN))
        if not several:
            entries = ((_PASSING, _BARE, _AGAIN),)

        page_file, messages = self._messages(tmp_path, check, body, *entries)

        [message] = [found for found in messages if found.id == code]
        place = f" in the URLconf 'wallet_{holder}_urls'" if several else ""
        assert named.format(page=page_file, place=place) in message.msg

    @pytest.mark.parametrize(
        ("check", "body", "expected"),
        [
            pytest.param(
                check_object_page_bindings,
                GROUP_CONTEXT,
                ["next.deps.W001"] * 2,
                id="W001",
            ),
            pytest.param(
                check_object_declarations,
                DECLARES_GROUP,
                ["next.deps.E007"] * 2,
                id="E007",
            ),
            pytest.param(
                check_unanswered_parameters,
                _RENDER_GROUP,
                ["next.deps.E008"],
                id="E008",
            ),
        ],
    )
    def test_two_addresses_at_fault(
        self, tmp_path: Path, check: CheckFunction, body: str, expected: list[str]
    ) -> None:
        _page, messages = self._messages(tmp_path, check, body, (_BARE, _TEAM))

        assert check_ids(messages) == expected
        assert '"/bare/ops/"' in messages[0].msg
        assert all('"/t/<int:team>/ops/"' in found.msg for found in messages[1:])
