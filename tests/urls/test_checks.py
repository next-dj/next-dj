import sys
from collections.abc import Iterator
from operator import attrgetter
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.test import override_settings
from django.urls import NoReverseMatch, include, path, re_path
from django.views import View

from next.deps import RESERVED_KEYS
from next.deps.context import RECEIVER_NAMES
from next.forms import RegistryFormActionBackend
from next.forms.manager import form_action_manager
from next.forms.uid import reverse_form_action
from next.testing import override_next_settings, reset_framework
from next.urls import PageBackend, PageRoot, PageRuleVisibility
from next.urls.checks import (
    _collect_url_patterns,
    check_framework_routes_reachable,
    check_next_pages_configuration,
    check_reserved_url_parameters,
    check_reverse_name_collisions,
    check_route_manager,
    check_route_visibility,
    check_url_patterns,
)
from next.urls.urlconf import NOWHERE
from tests.support import (
    check_ids,
    file_router,
    file_router_config_entry,
    importable_dir,
    installed_apps,
    isolated_form_registries,
    patch_checks_route_manager_with_routers,
    routed,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.access import PAGE_HEAD, page_source
from tests.support.cases.groupnames import CLASH_CASES, ClashCase
from tests.support.cases.routers import PAGE_BACKEND_CASES, PageBackendCase


if TYPE_CHECKING:
    from django.core.checks import Error


def _write_virtual_page(tree: Path, route: str) -> Path:
    directory = tree / route
    directory.mkdir(parents=True, exist_ok=True)
    template_file = directory / "template.djx"
    template_file.write_text("<h1>ok</h1>\n")
    return template_file


class _TreeRouter(PageBackend):
    """Minimal router stub exposing the multi-tree traversal surface."""

    def __init__(
        self,
        app_trees: dict[str, Path] | None = None,
        root_trees: list[Path] | None = None,
        components_folder: str | None = None,
        skip_names: frozenset[str] | None = None,
    ) -> None:
        """Store app and root pages trees plus the names this backend refuses."""
        self._app_trees = dict(app_trees or {})
        self._root_trees = list(root_trees or [])
        self._components_folder = components_folder
        self._skip_names = skip_names or frozenset()

    def generate_urls(self) -> list:
        """Contribute no patterns, the checks read the reported trees instead."""
        return []

    def components_folder_name(self) -> str | None:
        """Name the folder the walk refuses to enter, or none at all."""
        return self._components_folder

    def skip_dir_names(self) -> frozenset[str]:
        """Name every other directory the walk refuses to enter."""
        return self._skip_names

    def page_roots(self) -> list[PageRoot]:
        roots = [
            PageRoot(path=tree, label=f"App '{name}'")
            for name, tree in self._app_trees.items()
        ]
        roots.extend(
            PageRoot(path=tree, label="Root" if index == 0 else f"Root ({tree})")
            for index, tree in enumerate(self._root_trees)
        )
        return roots


class _BrokenRouter(PageBackend):
    """Router stub whose tree listing fails with OSError."""

    def generate_urls(self) -> list:
        """Contribute no patterns."""
        return []

    def page_roots(self) -> list[PageRoot]:
        msg = "pages roots unavailable"
        raise OSError(msg)


class TestDoublyMountedTree:
    """A tree mounted as an app and through `DIRS` really is routed twice."""

    def test_app_tree_also_in_dirs_reports_an_error(self, tmp_path, settings) -> None:
        """The duplicate route is named, because the router does register it twice."""
        app = tmp_path / "shop"
        (app / "__init__.py").parent.mkdir(parents=True)
        (app / "__init__.py").write_text("")
        write_page(app / "pages", "hello")
        router = file_router(app_dirs=True, dirs=[app / "pages"])

        with importable_dir(tmp_path):
            settings.INSTALLED_APPS = [*settings.INSTALLED_APPS, "shop"]
            with patch_checks_route_manager_with_routers(routers=[router]):
                messages = check_url_patterns(None)
            routes = [str(pattern.pattern) for pattern in router.generate_urls()]

        assert routes == ["hello/", "hello/"]
        conflicts = [m for m in messages if m.id == "next.urls.E007"]
        assert len(conflicts) == 1
        assert "App 'shop'" in conflicts[0].msg
        assert "Root" in conflicts[0].msg


class TestUrlConflictHint:
    """next.urls.E007 carries a hint only where a clash passes through a route group."""

    @pytest.mark.parametrize("case", CLASH_CASES, ids=lambda case: case.id)
    def test_the_hint_follows_the_route_groups(self, tmp_path, case: ClashCase) -> None:
        trees = []
        for index, trails in enumerate(case.trees):
            tree = tmp_path / f"tree_{index}"
            tree.mkdir()
            for trail in trails:
                write_page(tree, trail)
            trees.append(tree)
        router = _TreeRouter(root_trees=trees)

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        [error] = [m for m in messages if m.id == "next.urls.E007"]
        if case.hinted:
            assert "A route group leaves the URL" in error.hint
        else:
            assert error.hint is None


class TestCheckUrlPatterns:
    """`check_url_patterns` compares Django path strings across all trees."""

    def test_route_conflict_for_equivalent_brackets_across_trees(
        self, tmp_path
    ) -> None:
        """`[id]` and `[str:id]` from an app tree and a root tree conflict."""
        app_tree = tmp_path / "app_pages"
        root_tree = tmp_path / "root_pages"
        write_page(app_tree, "things/[id]")
        write_page(root_tree, "things/[str:id]")
        router = _TreeRouter(app_trees={"shop": app_tree}, root_trees=[root_tree])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        conflicts = [m for m in messages if m.id == "next.urls.E007"]
        assert len(conflicts) == 1
        assert '"things/<str:id>/"' in conflicts[0].msg
        assert "App 'shop'" in conflicts[0].msg
        assert "Root" in conflicts[0].msg

    def test_virtual_template_page_joins_route_conflict(self, tmp_path) -> None:
        """A `template.djx`-only page collides with a real page from another tree."""
        app_tree = tmp_path / "app_pages"
        root_tree = tmp_path / "root_pages"
        _write_virtual_page(app_tree, "about")
        write_page(root_tree, "about")
        router = _TreeRouter(app_trees={"shop": app_tree}, root_trees=[root_tree])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        conflicts = [m for m in messages if m.id == "next.urls.E007"]
        assert len(conflicts) == 1
        assert '"about/"' in conflicts[0].msg

    def test_identical_route_from_two_trees_is_a_route_conflict_not_a_name_clash(
        self, tmp_path
    ) -> None:
        """The same route trail in two trees is a path conflict, not a name one."""
        tree_a = tmp_path / "tree_a"
        tree_b = tmp_path / "tree_b"
        write_page(tree_a, "blog")
        write_page(tree_b, "blog")
        router = _TreeRouter(root_trees=[tree_a, tree_b])

        with patch_checks_route_manager_with_routers(routers=[router]):
            path_messages = check_url_patterns(None)
            name_messages = check_reverse_name_collisions(None)

        assert [m.id for m in path_messages] == ["next.urls.E007"]
        assert name_messages == []

    def test_repeated_param_for_normalised_duplicate_in_one_route(
        self, tmp_path
    ) -> None:
        """`[a-b]/[a_b]` collapses to one parameter name and reports the page file."""
        page_file = write_page(tmp_path, "[a-b]/[a_b]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        duplicated = [m for m in messages if m.id == "next.urls.E013"]
        assert len(duplicated) == 1
        assert "duplicate parameter" in duplicated[0].msg
        assert "'a_b'" in duplicated[0].msg
        assert duplicated[0].obj == str(page_file)

    def test_no_repeated_param_for_distinct_parameter_names(self, tmp_path) -> None:
        """Unique parameter names in one route pass the check."""
        write_page(tmp_path, "user/[id]/post/[slug]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        assert [m.id for m in messages] == []

    def test_repeated_param_reports_page_file(self, tmp_path) -> None:
        """A repeated bracket name yields one next.urls.E013 naming the page file."""
        page_file = write_page(tmp_path, "user/[id]/[id]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        duplicated = [m for m in messages if m.id == "next.urls.E013"]
        assert len(duplicated) == 1
        assert "duplicate parameter" in duplicated[0].msg
        assert "'id'" in duplicated[0].msg
        assert duplicated[0].obj == str(page_file)

    def test_repeated_param_message_lists_every_duplicate_name(self, tmp_path) -> None:
        """Two independent duplicates in one route both appear in the message."""
        page_file = write_page(tmp_path, "a/[id]/[int:id]/[slug]/[slug]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        duplicated = [m for m in messages if m.id == "next.urls.E013"]
        assert len(duplicated) == 1
        assert "['id', 'slug']" in duplicated[0].msg
        assert duplicated[0].obj == str(page_file)

    def test_repeated_param_falls_back_to_parser_name_for_distinct_wildcards(
        self, tmp_path
    ) -> None:
        """Two wildcards with distinct names still fail and name the second one."""
        page_file = write_page(tmp_path, "[[a]]/[[b]]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        duplicated = [m for m in messages if m.id == "next.urls.E013"]
        assert len(duplicated) == 1
        assert "['b']" in duplicated[0].msg
        assert duplicated[0].obj == str(page_file)

    def test_repeated_param_reported_once_across_both_url_checks(
        self, tmp_path
    ) -> None:
        """A duplicate route yields exactly one next.urls.E013 over the whole run."""
        write_page(tmp_path, "user/[id]/[id]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = [*check_url_patterns(None), *check_reverse_name_collisions(None)]

        assert [m.id for m in messages] == ["next.urls.E013"]

    def test_the_components_folder_a_backend_names_is_skipped(self, tmp_path) -> None:
        """The folder a backend names through the contract leaves the collection."""
        tree_a = tmp_path / "tree_a"
        tree_b = tmp_path / "tree_b"
        write_page(tree_a, "widgets/card")
        write_page(tree_b, "widgets/card")

        unskipped = _TreeRouter(root_trees=[tree_a, tree_b])
        with patch_checks_route_manager_with_routers(routers=[unskipped]):
            assert any(m.id == "next.urls.E007" for m in check_url_patterns(None))

        reset_framework()
        skipped = _TreeRouter(root_trees=[tree_a, tree_b], components_folder="widgets")
        with patch_checks_route_manager_with_routers(routers=[skipped]):
            assert check_url_patterns(None) == []

    def test_a_skip_name_the_router_declares_leaves_the_collection(
        self, tmp_path
    ) -> None:
        """A directory the router itself refuses keeps its pages out of the routes."""
        tree_a = tmp_path / "tree_a"
        tree_b = tmp_path / "tree_b"
        write_page(tree_a, "drafts/wip")
        write_page(tree_b, "drafts/wip")
        router = _TreeRouter(root_trees=[tree_a, tree_b])

        with patch_checks_route_manager_with_routers(routers=[router]):
            assert any(m.id == "next.urls.E007" for m in check_url_patterns(None))

        reset_framework()
        skipping = _TreeRouter(
            root_trees=[tree_a, tree_b], skip_names=frozenset({"drafts"})
        )
        with patch_checks_route_manager_with_routers(routers=[skipping]):
            assert check_url_patterns(None) == []


class TestCheckReverseNameCollisions:
    """`check_reverse_name_collisions` flags routes sharing one reverse name."""

    def test_name_clash_lists_both_paths_once(self, tmp_path) -> None:
        """`foo-bar` and `foo_bar` collapse to one name and yield a single error."""
        write_page(tmp_path, "foo-bar")
        write_page(tmp_path, "foo_bar")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_reverse_name_collisions(None)

        assert len(messages) == 1
        assert messages[0].id == "next.urls.E014"
        assert '"page_foo_bar"' in messages[0].msg
        assert "foo-bar/page.py" in messages[0].msg
        assert "foo_bar/page.py" in messages[0].msg

    def test_name_clash_ignores_routes_with_distinct_signatures(self, tmp_path) -> None:
        """`[year]/[month]` and literal `year/month` share a name, not a signature."""
        write_page(tmp_path, "[year]/[month]")
        write_page(tmp_path, "year/month")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_reverse_name_collisions(None)

        assert messages == []

    def test_name_clash_flags_routes_sharing_name_and_signature(self, tmp_path) -> None:
        """`a/[x]` and `a-[x]` share both the reverse name and the `x` parameter."""
        write_page(tmp_path, "a/[x]")
        write_page(tmp_path, "a-[x]")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_reverse_name_collisions(None)

        assert len(messages) == 1
        assert messages[0].id == "next.urls.E014"
        assert '"page_a_x"' in messages[0].msg

    def test_name_clash_name_uses_custom_url_name_template(self, tmp_path) -> None:
        """The reported name honours `URL_NAME_TEMPLATE` instead of `page_`."""
        write_page(tmp_path, "foo-bar")
        write_page(tmp_path, "foo_bar")
        router = _TreeRouter(root_trees=[tmp_path])

        with (
            override_next_settings(URL_NAME_TEMPLATE="next-{name}"),
            patch_checks_route_manager_with_routers(routers=[router]),
        ):
            messages = check_reverse_name_collisions(None)

        assert [m.id for m in messages] == ["next.urls.E014"]
        assert '"next-foo_bar"' in messages[0].msg
        assert "page_foo_bar" not in messages[0].msg

    def test_init_errors_are_left_to_the_router_check(self) -> None:
        """A failed manager initialisation skips quietly, next.urls.E006 reports it."""
        failure = "route manager unavailable"

        with patch(
            "next.urls.checks.get_route_manager", return_value=(None, [failure])
        ):
            messages = check_reverse_name_collisions(None)
            owned = check_route_manager(None)

        assert messages == []
        [error] = owned
        assert error.id == "next.urls.E006"
        assert error.msg == (
            "The routers NEXT_FRAMEWORK['PAGE_BACKENDS'] lists failed to "
            "initialise: route manager unavailable"
        )
        assert "Fix the BACKEND path or OPTIONS" in error.hint
        assert error.obj is settings

    def test_a_failing_tree_listing_leaves_the_url_checks_silent(self) -> None:
        """A router that cannot list its trees contributes none, and raises nothing.

        `next.pages.E011` from the pages structure check names it, so it reports once.
        """
        with patch_checks_route_manager_with_routers(routers=[_BrokenRouter()]):
            path_messages = check_url_patterns(None)
            name_messages = check_reverse_name_collisions(None)

        assert path_messages == []
        assert name_messages == []


class TestReservedUrlParameters:
    """A segment named after an injected argument is reported and left unrouted."""

    @pytest.mark.parametrize("name", sorted(RESERVED_KEYS | RECEIVER_NAMES))
    def test_the_check_reports_the_route_and_the_router_skips_it(
        self, tmp_path, name
    ) -> None:
        write_page(tmp_path, f"items/[{name}]")
        write_page(tmp_path, "ok")
        router = file_router(app_dirs=False, dirs=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            reserved = check_reserved_url_parameters(None)
            patterns = check_url_patterns(None)
        routes = [str(pattern.pattern) for pattern in router.generate_urls()]

        [error] = reserved
        assert error.id == "next.urls.E022"
        assert f"'{name}'" in error.msg
        assert "Rename the bracket directory" in error.hint
        assert "file_path" not in error.hint
        assert "dep_cache" not in error.hint
        assert [m.id for m in patterns] == []
        assert routes == ["ok/"]

    def test_no_route_manager_reports_nothing(self) -> None:
        with patch("next.urls.checks.get_route_manager", return_value=(None, [])):
            assert check_reserved_url_parameters(None) == []


class TestCollectUrlPatterns:
    """`_collect_url_patterns` reports each parser refusal under its own code."""

    def test_a_plain_value_error_is_no_refusal_and_reaches_the_caller(
        self, tmp_path
    ) -> None:
        """Only the refusals the parser declares are caught, never every ValueError."""
        write_page(tmp_path, "broken")

        with (
            patch(
                "next.urls.checks.default_url_parser.parse_url_pattern",
                side_effect=ValueError("unparsable"),
            ),
            pytest.raises(ValueError, match="unparsable"),
        ):
            _collect_url_patterns(tmp_path, "Root", [], mounts=[NOWHERE], reserved=[])

    def test_a_refused_parameter_name_is_reported(self, tmp_path) -> None:
        """A bracket name Django refuses leaves the map under a code of its own."""
        write_page(tmp_path, "[2fa]")
        errors: list[Error] = []

        patterns = _collect_url_patterns(
            tmp_path, "Root", errors, mounts=[NOWHERE], reserved=[]
        )

        assert patterns == []
        assert [error.id for error in errors] == ["next.urls.E015"]
        assert "no valid Python identifier" in errors[0].msg

    def test_a_group_is_read_from_the_page_path_whatever_the_tree_label(
        self, tmp_path
    ) -> None:
        """A label holding `": "` cannot hide the group the page path passes through."""
        write_page(tmp_path, "(g)/x")
        write_page(tmp_path, "y")

        patterns = _collect_url_patterns(
            tmp_path, "App 'a: b'", [], mounts=[NOWHERE], reserved=[]
        )

        assert [(p.url_path, p.grouped) for p in patterns] == [
            ("x", True),
            ("y", False),
        ]

    def test_a_missing_tree_yields_no_pattern(self, tmp_path) -> None:
        patterns = _collect_url_patterns(
            tmp_path / "missing", "Root", [], mounts=[NOWHERE], reserved=[]
        )

        assert patterns == []


class TestCollectionFailures:
    """A tree walk that raises is reported instead of crashing the run."""

    def test_a_tree_that_fails_to_walk_is_an_error(self, tmp_path) -> None:
        write_page(tmp_path, "about")
        with (
            patch_checks_route_manager_with_routers(
                routers=[_TreeRouter(root_trees=[tmp_path])]
            ),
            patch("next.urls.checks.scan_pages_tree", side_effect=OSError("denied")),
        ):
            messages = check_url_patterns(None)
        assert check_ids(messages) == ["next.urls.E008"]
        assert "denied" in messages[0].msg


class TestPagesConfigurationCodes:
    """Each `PAGE_BACKENDS` mistake carries a code of its own."""

    def test_non_dict_next_framework_is_left_to_the_conf_check(self) -> None:
        """The type of the whole mapping is reported once, as next.conf.E006."""
        with override_settings(NEXT_FRAMEWORK=["not a dict"]):
            errors = check_next_pages_configuration()
        assert errors == []

    def test_non_dict_page_backend_entry_is_an_error(self) -> None:
        with override_settings(
            NEXT_FRAMEWORK={"PAGE_BACKENDS": ["next.urls.FilePageBackend"]}
        ):
            errors = check_next_pages_configuration()
        assert [e.id for e in errors] == ["next.urls.E001"]

    @pytest.mark.parametrize(
        ("dirs", "fragment"),
        [
            ("pages", "must be a list or a tuple"),
            ([5], "neither a path nor a segment name"),
            (["/nonexistent/next-dj/pages"], "'/nonexistent/next-dj/pages'"),
        ],
        ids=["not_a_list", "item_of_another_type", "path_naming_no_directory"],
    )
    def test_a_dirs_value_the_router_cannot_read_is_an_error(
        self, dirs, fragment
    ) -> None:
        entry = {**file_router_config_entry(), "DIRS": dirs}
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry]}):
            errors = check_next_pages_configuration()
        assert [e.id for e in errors] == ["next.urls.E024"]
        assert fragment in errors[0].msg

    @pytest.mark.parametrize("sequence", [list, tuple])
    def test_paths_strings_and_none_in_dirs_pass(self, tmp_path, sequence) -> None:
        dirs = sequence([tmp_path, "shell", None])
        entry = {**file_router_config_entry(), "DIRS": dirs}
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry]}):
            assert check_next_pages_configuration() == []

    def test_an_entry_without_options_passes(self) -> None:
        entry = file_router_config_entry()
        del entry["OPTIONS"]
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry]}):
            assert check_next_pages_configuration() == []

    @pytest.mark.parametrize("case", PAGE_BACKEND_CASES, ids=attrgetter("id"))
    def test_each_entry_mistake_carries_its_code(self, case: PageBackendCase) -> None:
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [case.entry]}):
            assert tuple(check_ids(check_next_pages_configuration())) == case.expected

    def test_an_empty_page_backends_list_is_an_error(self) -> None:
        with override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": []}):
            assert check_ids(check_next_pages_configuration()) == ["next.urls.E009"]

    def test_non_string_pages_dir_is_an_error(self) -> None:
        with override_settings(
            NEXT_FRAMEWORK={
                "PAGE_BACKENDS": [
                    {
                        "BACKEND": "next.urls.FilePageBackend",
                        "PAGES_DIR": 1,
                        "APP_DIRS": True,
                        "DIRS": [],
                        "OPTIONS": {},
                    }
                ]
            }
        ):
            errors = check_next_pages_configuration()
        assert [e.id for e in errors] == ["next.urls.E012"]


def _urlconf(name: str, *patterns: object) -> str:
    module = ModuleType(f"{__name__}.{name}")
    module.urlpatterns = list(patterns)
    sys.modules[module.__name__] = module
    return module.__name__


def _mine(request: HttpRequest) -> HttpResponse:
    return HttpResponse("mine")


def _page_view(request: HttpRequest) -> HttpResponse:
    return HttpResponse("page")


_page_view.next_page_path = Path("/srv/pages/[[rest]]/page.py")


class _Nested:
    """Holds a view class whose qualified name differs from its name."""

    class Inner(View):
        """Answer every method with a plain response."""

        def get(self, request: HttpRequest) -> HttpResponse:
            """Return a plain response."""
            return HttpResponse("inner")


class _CallableView:
    """A view instance that defines no `__qualname__` of its own."""

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Return a plain response."""
        return HttpResponse("instance")


_TENANT_PAGE = """
from django.http import HttpResponse
from next.forms import action

template = '{% form "tenant_ping" %}<button>go</button>{% endform %}'


@action("tenant_ping")
def tenant_ping():
    return HttpResponse("pong")
"""


class TenantFormActionBackend(RegistryFormActionBackend):
    """A project backend whose actions exist only once its page modules run."""


_TENANT_BACKENDS = [{"BACKEND": f"{__name__}.TenantFormActionBackend"}]


@pytest.fixture()
def tenant_backend(tmp_path) -> Iterator[TenantFormActionBackend]:
    """Serve the form actions through a fresh project backend nothing has filled."""
    root = tmp_path / "pages"
    write_page(root, "", _TENANT_PAGE)
    with isolated_form_registries():
        form_action_manager.clear_registries()
        with routed(root, FORM_ACTION_BACKENDS=_TENANT_BACKENDS):
            backend = form_action_manager.default_backend
            assert isinstance(backend, TenantFormActionBackend)
            yield backend


class TestFrameworkRoutesBeforeDiscovery:
    """`next.urls.E020` run first discovers the pages that register the form actions."""

    def test_a_custom_backend_dispatch_is_recognised(
        self, tenant_backend: TenantFormActionBackend
    ) -> None:
        assert list(tenant_backend.iter_actions()) == []
        assert check_framework_routes_reachable() == []
        assert [meta.name for meta in tenant_backend.iter_actions()] == ["tenant_ping"]

    def test_a_pattern_above_the_include_is_still_an_error(
        self, tenant_backend: TenantFormActionBackend
    ) -> None:
        urlconf = _urlconf(
            "tenant_catch_all", re_path(r"^.*$", _mine), path("", include("next.urls"))
        )
        with override_settings(ROOT_URLCONF=urlconf):
            errors = check_framework_routes_reachable()
        assert [error.id for error in errors] == ["next.urls.E020", "next.urls.E020"]
        assert "form action endpoint" in errors[1].msg


class TestFrameworkRoutesReachable:
    """`next.urls.E020` names the pattern answering a framework endpoint first."""

    def test_framework_routes_lead_a_root_catch_all_page(self, tmp_path) -> None:
        root = tmp_path / "pages"
        write_page(root, "[[rest]]", "template = 'x'\n")
        with routed(root):
            assert check_framework_routes_reachable() == []

    def test_a_pattern_above_the_include_is_an_error(self) -> None:
        urlconf = _urlconf(
            "catch_all", re_path(r"^.*$", _mine), path("", include("next.urls"))
        )
        with override_settings(ROOT_URLCONF=urlconf):
            errors = check_framework_routes_reachable()
        assert [error.id for error in errors] == ["next.urls.E020", "next.urls.E020"]
        assert "CSRF token endpoint reverses to /_next/csrf/" in errors[0].msg
        assert f"{__name__}._mine (route '^.*$')" in errors[0].msg
        assert "form action endpoint" in errors[1].msg
        assert "include('next.urls')" in errors[0].hint

    def test_a_page_answering_first_is_named(self) -> None:
        urlconf = _urlconf(
            "page_first",
            path("_next/csrf/", _page_view),
            path("", include("next.urls")),
        )
        with override_settings(ROOT_URLCONF=urlconf):
            [error] = check_framework_routes_reachable()
        assert "the page /srv/pages/[[rest]]/page.py (route '_next/csrf/')" in (
            error.msg
        )

    def test_an_address_nothing_answers_is_an_error(self) -> None:
        with (
            override_settings(ROOT_URLCONF=_urlconf("bare", path("", _mine))),
            patch("next.urls.checks.csrf_url", return_value="/elsewhere/"),
            patch("next.urls.checks.reverse_form_action", side_effect=NoReverseMatch),
        ):
            [error] = check_framework_routes_reachable()
        assert "resolves that address to nothing" in error.msg

    def test_the_routed_form_action_view_passes(self) -> None:
        urlconf = _urlconf("included", path("", include("next.urls")))
        with override_settings(ROOT_URLCONF=urlconf):
            assert reverse_form_action("probe") == "/_next/form/probe/"
            assert check_framework_routes_reachable() == []

    def test_a_project_view_reusing_the_csrf_name_is_an_error(self) -> None:
        urlconf = _urlconf(
            "named_csrf",
            path("_next/csrf/", _mine, name="csrf"),
            path("", include("next.urls")),
        )
        with override_settings(ROOT_URLCONF=urlconf):
            errors = check_framework_routes_reachable()
        assert [error.id for error in errors] == ["next.urls.E020"]
        assert f"{__name__}._mine (route '_next/csrf/')" in errors[0].msg

    def test_a_project_view_reusing_the_form_action_name_is_an_error(self) -> None:
        urlconf = _urlconf(
            "named_action",
            path("_next/form/<str:uid>/", _mine, name="form_action"),
            path("", include("next.urls")),
        )
        with override_settings(ROOT_URLCONF=urlconf):
            [error] = check_framework_routes_reachable()
        assert "form action endpoint" in error.msg

    def test_a_class_based_view_is_named_by_its_qualified_class(self) -> None:
        urlconf = _urlconf(
            "class_view",
            path("_next/csrf/", _Nested.Inner.as_view()),
            path("", include("next.urls")),
        )
        with override_settings(ROOT_URLCONF=urlconf):
            [error] = check_framework_routes_reachable()
        assert f"{__name__}._Nested.Inner (route '_next/csrf/')" in error.msg

    def test_a_callable_instance_view_is_named_by_its_class(self) -> None:
        urlconf = _urlconf(
            "instance_view",
            path("_next/csrf/", _CallableView()),
            path("", include("next.urls")),
        )
        with override_settings(ROOT_URLCONF=urlconf):
            [error] = check_framework_routes_reachable()
        assert f"{__name__}._CallableView (route '_next/csrf/')" in error.msg

    def test_an_unrouted_endpoint_is_left_to_its_own_check(self) -> None:
        with override_settings(ROOT_URLCONF=_urlconf("none", path("", _mine))):
            assert check_framework_routes_reachable() == []


def _url_messages(root: Path, *names: str, urlconf: str | None = None) -> list:
    with installed_apps(root, *names, urlconf=urlconf):
        reset_framework()
        return [*check_url_patterns(None), *check_reverse_name_collisions(None)]


class TestPagesTreeUrlChecks:
    """The URL checks key each route from the URLconf root, prefix and all."""

    @pytest.mark.parametrize(
        ("entry", "head", "trail"),
        [
            (
                'path("w/<int:wallet>/", pages("wallets"))',
                "w/<int:wallet>/",
                "ops/[int:wallet]",
            ),
            ('path("<slug:wallet>/", pages("wallets"))', "<slug:wallet>/", "[wallet]"),
            ('path("w/", pages("wallets"), {"wallet": 1})', "w/", "[wallet]"),
            (
                r're_path(r"^w/(?P<wallet>\d+)/", pages("wallets"))',
                r"^w/(?P<wallet>\d+)/",
                "[wallet]",
            ),
            (
                'path("o/<int:wallet>/", include([path("w/", pages("wallets"))]))',
                "o/<int:wallet>/w/",
                "[wallet]",
            ),
        ],
        ids=["deep", "top", "extra-kwargs", "regex", "nested"],
    )
    def test_prefix_kwarg_clash_for_a_segment_repeating_an_include_kwarg(
        self, tmp_path, entry, head, trail
    ) -> None:
        write_app(tmp_path, "wallets", {"pages": ("", trail)})
        urlconf = write_urlconf(tmp_path, "prefix_kwarg_urls", entry)

        messages = _url_messages(tmp_path, "wallets", urlconf=urlconf)

        page_file = tmp_path / "wallets" / "pages" / trail / "page.py"
        assert check_ids(messages) == ["next.urls.E021"]
        assert messages[0].obj == str(page_file)
        assert messages[0].msg == (
            f"The page {page_file} captures ['wallet'], which the include {head!r} "
            "of its tree passes already, as a captured or an extra kwarg, so one "
            "value would overwrite the other."
        )

    def test_prefix_kwarg_clash_for_a_segment_repeating_a_kwarg_of_the_next_urls_include(
        self, tmp_path
    ) -> None:
        write_app(tmp_path, "wallets", {"pages": ("", "[wallet]")})
        urlconf = write_urlconf(
            tmp_path,
            "prefix_kwarg_auto_urls",
            'path("<int:wallet>/", include("next.urls"))',
        )

        messages = _url_messages(tmp_path, "wallets", urlconf=urlconf)

        assert check_ids(messages) == ["next.urls.E021"]
        assert "the include '<int:wallet>/' of its tree" in messages[0].msg

    def test_repeated_param_inside_a_prefixed_tree(self, tmp_path) -> None:
        write_app(tmp_path, "shop", {"pages": ("", "item/[id]/[id]")})
        urlconf = write_urlconf(
            tmp_path, "repeated_param_urls", 'path("s/", pages("shop"))'
        )

        messages = _url_messages(tmp_path, "shop", urlconf=urlconf)

        assert check_ids(messages) == ["next.urls.E013"]

    def test_route_conflict_for_a_pages_include_onto_a_routed_url(
        self, tmp_path
    ) -> None:
        write_app(tmp_path, "audit", {"pages": ("log",)})
        write_app(tmp_path, "blog", {"pages": ("audit/log",)})
        urlconf = write_urlconf(
            tmp_path,
            "route_conflict_urls",
            'path("audit/", pages("audit"))',
            'path("", include("next.urls"))',
        )

        messages = _url_messages(tmp_path, "audit", "blog", urlconf=urlconf)

        assert check_ids(messages) == ["next.urls.E007"]
        assert '"audit/log/"' in messages[0].msg

    def test_a_tree_two_routers_report_is_no_conflict(self, tmp_path) -> None:
        write_app(tmp_path, "audit", {"pages": ("log",)})
        urlconf = write_urlconf(
            tmp_path, "two_routers_urls", 'path("a/", pages("audit"))'
        )
        routers = [
            file_router_config_entry(app_dirs=True),
            file_router_config_entry(app_dirs=True, pages_dir_name="staff_pages"),
        ]

        with installed_apps(
            tmp_path, "audit", urlconf=urlconf, framework={"PAGE_BACKENDS": routers}
        ):
            reset_framework()
            messages = check_url_patterns(None)

        assert check_ids(messages) == []

    def test_one_page_under_two_prefixes_is_no_conflict(self, tmp_path) -> None:
        write_app(tmp_path, "shop", {"pages": ("cart",)})
        write_app(tmp_path, "store", {"pages": ("cart",)})
        urlconf = write_urlconf(
            tmp_path,
            "two_urls",
            'path("a/", pages("shop"))',
            'path("b/", pages("store"))',
        )

        assert _url_messages(tmp_path, "shop", "store", urlconf=urlconf) == []

    def test_a_tree_a_pages_include_mounts_draws_nothing(self, tmp_path) -> None:
        write_app(tmp_path, "audit", {"pages": ("log",)})
        urlconf = write_urlconf(tmp_path, "quiet_urls", 'path("a/", pages("audit"))')

        assert _url_messages(tmp_path, "audit", urlconf=urlconf) == []

    def test_name_clash_compares_names_within_one_namespace(self, tmp_path) -> None:
        write_app(tmp_path, "audit", {"pages": ("foo-bar",)})
        write_app(tmp_path, "blog", {"pages": ("foo_bar", "foo-bar")})
        urlconf = write_urlconf(
            tmp_path,
            "name_clash_urls",
            'path("audit/", pages("audit"))',
            'path("", include("next.urls"))',
        )

        messages = _url_messages(tmp_path, "audit", "blog", urlconf=urlconf)

        assert check_ids(messages) == ["next.urls.E014"]
        assert "blog" in messages[0].msg
        assert "audit" not in messages[0].msg

    def test_a_pages_tree_two_routers_report_is_collected_once(self, tmp_path):
        write_app(tmp_path, "audit", {"pages": ("log",)})
        urlconf = write_urlconf(tmp_path, "twice_urls", 'path("a/", pages("audit"))')
        routers = [file_router(app_dirs=True), file_router(app_dirs=False)]

        with installed_apps(tmp_path, "audit", urlconf=urlconf):
            with patch_checks_route_manager_with_routers(routers=routers):
                messages = check_url_patterns(None)
            roots = [
                at.route
                for router in routers
                for root in router.page_roots()
                for at in root.mounts
            ]

        assert roots == ["a/", "a/"]
        assert messages == []


_SUBTREE_RULE = "page.login_required(inherit=True)\n"


class TestDeclarativePageUrlChecks:
    """A `page.py` that only declares access for the pages below routes no URL."""

    @pytest.mark.parametrize(
        ("source", "expected"),
        [
            (f"{PAGE_HEAD}{_SUBTREE_RULE}", []),
            (page_source(_SUBTREE_RULE), ["next.urls.E007"]),
        ],
        ids=["declarative", "page"],
    )
    def test_a_url_another_tree_routes(self, tmp_path, source, expected) -> None:
        write_app(tmp_path, "shop")
        write_app(tmp_path, "audit", {"pages": ("activity",)})
        write_page(tmp_path / "audit" / "pages", source=source)
        urlconf = write_urlconf(
            tmp_path, "declarative_urls", 'path("", include("next.urls"))'
        )

        messages = _url_messages(tmp_path, "shop", "audit", urlconf=urlconf)

        assert check_ids(messages) == expected


class TestRouteGroupConflict:
    """Two groups serving one URL are the same path conflict as two trees."""

    def test_pages_from_two_groups_on_one_url_report_an_error(self, tmp_path) -> None:
        write_page(tmp_path, "(auth)/login")
        write_page(tmp_path, "(public)/login")
        router = _TreeRouter(root_trees=[tmp_path])

        with patch_checks_route_manager_with_routers(routers=[router]):
            messages = check_url_patterns(None)

        conflicts = [m for m in messages if m.id == "next.urls.E007"]
        assert len(conflicts) == 1
        assert '"login/"' in conflicts[0].msg
        assert "(auth)/login/page.py" in conflicts[0].msg
        assert "(public)/login/page.py" in conflicts[0].msg


class _UnbuildableVisibility(PageRuleVisibility):
    """A concrete visibility the framework cannot build, as it takes an argument."""

    def __init__(self, role: str) -> None:
        self.role = role


class TestRouteVisibility:
    """`ROUTE_VISIBILITY` names a concrete `RouteVisibility`, or `next.urls.E023`."""

    @pytest.mark.parametrize(
        "dotted", [None, "next.urls.PageRuleVisibility", 5, ""], ids=repr
    )
    def test_a_usable_or_misshapen_value_is_left_alone(self, dotted) -> None:
        written = {} if dotted is None else {"ROUTE_VISIBILITY": dotted}
        with override_next_settings(**written):
            assert check_route_visibility() == []

    @pytest.mark.parametrize(
        "dotted",
        [
            "nowhere.Missing",
            "next.urls.RouteVisibility",
            "next.urls.PageBackend",
            f"{__name__}._UnbuildableVisibility",
        ],
    )
    def test_an_unusable_class_is_reported(self, dotted: str) -> None:
        with override_next_settings(ROUTE_VISIBILITY=dotted):
            messages = check_route_visibility()
        assert check_ids(messages) == ["next.urls.E023"]
        assert repr(dotted) in messages[0].msg
