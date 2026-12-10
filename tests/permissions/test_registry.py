import functools
import threading
from pathlib import Path

import pytest

from next.permissions import PermissionAlreadyRegisteredError
from next.permissions.markers import OPEN, AccessRule, Predicate, Requirement, predicate
from next.permissions.registry import DeclarationRegistry, PermissionRegistry
from next.permissions.signals import permission_registered
from next.testing import capture_signals
from next.utils import exec_module_file
from tests.support import is_owner, is_staff


@pytest.fixture()
def registry() -> PermissionRegistry:
    return PermissionRegistry()


class TestAdd:
    """`add` binds a predicate to a name and hands it back as a `Predicate`."""

    def test_a_predicate_is_stored_as_given(self, registry) -> None:
        rule = predicate(is_owner)
        assert registry.add("blog.change_post", rule) is rule
        assert registry.get("blog.change_post") is rule

    def test_a_plain_callable_is_wrapped_into_a_predicate(self, registry) -> None:
        rule = registry.add("blog.change_post", is_owner)
        assert isinstance(rule, Predicate)
        assert rule.test is is_owner
        assert rule.name == "is_owner"
        assert registry.get("blog.change_post") is rule

    def test_membership_and_length(self, registry) -> None:
        registry.add("blog.change_post", is_owner)
        registry.add("blog.delete_post", is_staff)
        assert "blog.change_post" in registry
        assert "blog.publish_post" not in registry
        assert len(registry) == 2

    def test_items_follow_registration_order(self, registry) -> None:
        second = registry.add("blog.z_post", is_staff)
        first = registry.add("blog.a_post", is_owner)
        assert list(registry.items()) == [
            ("blog.z_post", second),
            ("blog.a_post", first),
        ]

    def test_get_of_an_unknown_name_is_none(self, registry) -> None:
        assert registry.get("blog.change_post") is None

    def test_a_new_name_bumps_the_version(self, registry) -> None:
        before = registry.version
        registry.add("blog.change_post", is_owner)
        assert registry.version == before + 1

    def test_a_new_name_announces_itself(self, registry) -> None:
        with capture_signals(permission_registered) as recorder:
            rule = registry.add("blog.change_post", is_owner)
        event = recorder.first_for(permission_registered)
        assert event.sender is PermissionRegistry
        assert event.kwargs == {"name": "blog.change_post", "predicate": rule}

    def test_the_same_predicate_again_announces_nothing(self, registry) -> None:
        rule = registry.add("blog.change_post", is_owner)
        with capture_signals(permission_registered) as recorder:
            registry.add("blog.change_post", rule)
        assert len(recorder) == 0


class TestMalformedNames:
    """A name Django cannot address is refused before anything is stored."""

    @pytest.mark.parametrize(
        "name",
        [
            pytest.param("change_post", id="no-dot"),
            pytest.param("blog.posts.change", id="two-dots"),
            pytest.param(".change_post", id="empty-app-label"),
            pytest.param("blog.", id="empty-codename"),
            pytest.param("", id="empty"),
        ],
    )
    def test_raises_value_error(self, registry, name: str) -> None:
        version = registry.version
        with pytest.raises(ValueError, match=r"app_label\.codename"):
            registry.add(name, is_owner)
        assert len(registry) == 0
        assert registry.version == version


class TestRepeatedAdd:
    """The same rule again changes nothing, a different one is refused."""

    def test_the_same_predicate_is_a_no_op(self, registry) -> None:
        rule = registry.add("blog.change_post", is_owner)
        version = registry.version
        assert registry.add("blog.change_post", rule) is rule
        assert registry.version == version
        assert len(registry) == 1

    def test_an_equal_predicate_over_the_same_callable_is_a_no_op(
        self, registry
    ) -> None:
        held = registry.add("blog.change_post", is_owner)
        version = registry.version
        assert registry.add("blog.change_post", predicate(is_owner)) is held
        assert registry.add("blog.change_post", is_owner) is held
        assert registry.version == version

    def test_a_different_predicate_raises(self, registry) -> None:
        held = registry.add("blog.change_post", is_owner)
        with pytest.raises(PermissionAlreadyRegisteredError) as caught:
            registry.add("blog.change_post", is_staff)
        assert caught.value.name == "blog.change_post"
        assert "'blog.change_post'" in str(caught.value)
        assert registry.get("blog.change_post") is held


_OWNER_SOURCE = "def own(user, obj):\n    return obj == {!r}\n"


def _defined(path: Path, allowed: str) -> object:
    """Run a page module defining a fresh `own`, as a reload of an edited one does."""
    path.write_text(_OWNER_SOURCE.format(allowed))
    module = exec_module_file(path, "page_module")
    assert module is not None
    return module.own


class TestRedefinedPredicate:
    """A module run again defines its predicate anew, which replaces the earlier one."""

    def test_the_same_file_and_name_replace_the_predicate(
        self, registry, tmp_path: Path
    ) -> None:
        earlier = _defined(tmp_path / "page.py", "a")
        later = _defined(tmp_path / "page.py", "b")
        registry.add("blog.change_post", earlier)
        version = registry.version

        rule = registry.add("blog.change_post", later)

        assert registry.get("blog.change_post") is rule
        assert rule.test is later
        assert list(registry.items()) == [("blog.change_post", rule)]
        assert registry.version > version

    def test_another_file_defining_the_same_name_raises(
        self, registry, tmp_path: Path
    ) -> None:
        (tmp_path / "one").mkdir()
        (tmp_path / "two").mkdir()
        registry.add("blog.change_post", _defined(tmp_path / "one" / "page.py", "a"))
        with pytest.raises(PermissionAlreadyRegisteredError):
            registry.add(
                "blog.change_post", _defined(tmp_path / "two" / "page.py", "a")
            )

    def test_a_callable_without_code_is_never_a_redefinition(self, registry) -> None:
        registry.add("blog.change_post", functools.partial(is_owner))
        with pytest.raises(PermissionAlreadyRegisteredError):
            registry.add("blog.change_post", functools.partial(is_owner))


class TestReset:
    """`reset` drops every permission and bumps the version."""

    def test_reset_empties_and_bumps(self, registry) -> None:
        registry.add("blog.change_post", is_owner)
        version = registry.version
        registry.reset()
        assert len(registry) == 0
        assert list(registry.items()) == []
        assert registry.get("blog.change_post") is None
        assert registry.version > version

    def test_a_name_registers_again_after_reset(self, registry) -> None:
        registry.add("blog.change_post", is_owner)
        registry.reset()
        rule = registry.add("blog.change_post", is_staff)
        assert registry.get("blog.change_post") is rule


_PAGE = Path("/tree/page.py")

_BELOW = Path("/tree/a/page.py")

_LOGIN = Requirement("login", _PAGE)


@pytest.fixture()
def declarations() -> DeclarationRegistry:
    return DeclarationRegistry()


class TestDeclarationRegistry:
    """Each file keeps its own declarations and a stamp of its last change."""

    def test_an_undeclared_file_reads_open(self, declarations) -> None:
        assert declarations.declared(_PAGE) is OPEN
        assert declarations.stamps([_PAGE]) == (None,)
        assert declarations.files() == ()

    def test_a_declaration_stamps_its_file_alone(self, declarations) -> None:
        start = declarations.version
        declarations.declare(_PAGE, _LOGIN)

        assert declarations.declared(_PAGE) == AccessRule((_LOGIN,), sources=(_PAGE,))
        assert declarations.stamps([_PAGE, _BELOW]) == (declarations.version, None)
        assert declarations.version != start
        assert declarations.files() == (_PAGE,)

    def test_a_repeated_declaration_changes_nothing(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        version = declarations.version
        declarations.declare(_PAGE, _LOGIN)
        declarations.declare_public(_PAGE)
        stamped = declarations.version
        declarations.declare_public(_PAGE)

        assert declarations.declared(_PAGE) == AccessRule((_LOGIN,), True, (_PAGE,))
        assert stamped != version
        assert declarations.version == stamped

    @pytest.mark.parametrize("public_first", [True, False])
    def test_a_requirement_keeps_an_inherited_public_from_the_pages_below(
        self, declarations, public_first
    ) -> None:
        if public_first:
            declarations.declare_public(_PAGE, inherit=True)
        declarations.declare(_PAGE, _LOGIN)
        declarations.declare_public(_PAGE, inherit=True)
        version = declarations.version
        declarations.declare_public(_PAGE, inherit=True)

        assert declarations.declared(_PAGE) == AccessRule((_LOGIN,), True, (_PAGE,))
        assert declarations.inherited(_PAGE) == AccessRule(sources=(_PAGE,))
        assert declarations.version == version

    def test_an_inherited_requirement_stays_beside_the_public(
        self, declarations
    ) -> None:
        declarations.declare_public(_PAGE, inherit=True)
        declarations.declare(_PAGE, _LOGIN, inherit=True)

        assert declarations.inherited(_PAGE) == AccessRule((_LOGIN,), sources=(_PAGE,))

    def test_forget_drops_the_file_and_restamps_it(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        declared = declarations.version
        declarations.forget(_PAGE)
        forgotten = declarations.version
        declarations.forget(_BELOW)

        assert declarations.declared(_PAGE) is OPEN
        assert declarations.stamps([_PAGE, _BELOW]) == (forgotten, None)
        assert forgotten != declared
        assert declarations.version == forgotten

    def test_reset_restamps_every_file_past_the_last_change(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        declarations.declare_public(_BELOW)

        declared = declarations.version
        declarations.reset()

        assert declarations.files() == ()
        assert declarations.stamps([_PAGE, _BELOW]) == (declarations.version,) * 2
        assert declarations.version != declared


_PERM = Requirement("permission", _PAGE, ("auth.view_user",))


def _fail_after_declaring(declarations: DeclarationRegistry) -> None:
    with declarations.collecting(_PAGE):
        declarations.declare(_PAGE, _LOGIN)
        raise RuntimeError


class TestCollecting:
    """An execution gathers its declarations apart and swaps them in when it ends."""

    def test_a_reader_sees_the_earlier_rule_until_the_end(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        earlier = declarations.declared(_PAGE)
        version = declarations.version

        with declarations.collecting(_PAGE):
            declarations.declare(_PAGE, _PERM)
            declarations.declare(_PAGE, _PERM)
            declarations.declare_public(_PAGE)
            assert declarations.declared(_PAGE) is earlier
            assert declarations.version == version

        assert declarations.declared(_PAGE) == AccessRule((_PERM,), True, (_PAGE,))
        assert declarations.stamps([_PAGE]) == (declarations.version,)
        assert declarations.version != version

    def test_an_execution_declaring_nothing_drops_the_rule(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        version = declarations.version

        with declarations.collecting(_PAGE):
            pass

        assert declarations.declared(_PAGE) is OPEN
        assert declarations.files() == ()
        assert declarations.version != version

    def test_the_same_declarations_change_nothing(self, declarations) -> None:
        declarations.declare(_PAGE, _LOGIN)
        version = declarations.version

        with declarations.collecting(_PAGE):
            declarations.declare(_PAGE, _LOGIN)
        with declarations.collecting(_BELOW):
            pass

        assert declarations.version == version

    def test_a_failed_execution_keeps_what_it_declared(self, declarations) -> None:
        with pytest.raises(RuntimeError):
            _fail_after_declaring(declarations)

        assert declarations.declared(_PAGE).requirements == (_LOGIN,)

    def test_another_thread_declares_outside_the_execution(self, declarations) -> None:
        entered = threading.Event()
        release = threading.Event()

        def execute() -> None:
            with declarations.collecting(_PAGE):
                declarations.declare(_PAGE, _PERM)
                entered.set()
                release.wait(timeout=5)

        worker = threading.Thread(target=execute)
        worker.start()
        try:
            assert entered.wait(timeout=5)
            declarations.declare(_PAGE, _LOGIN)
            seen = declarations.declared(_PAGE).requirements
        finally:
            release.set()
            worker.join()

        assert seen == (_LOGIN,)
        assert declarations.declared(_PAGE).requirements == (_PERM,)

    def test_another_file_declares_at_once(self, declarations) -> None:
        with declarations.collecting(_PAGE):
            declarations.declare_public(_BELOW)
            assert declarations.declared(_BELOW).public is True
