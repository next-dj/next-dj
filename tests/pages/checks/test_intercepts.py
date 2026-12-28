from pathlib import Path
from unittest.mock import patch

import pytest

from next.pages.checks.intercepts import (
    check_intercept_inert_declarations,
    check_intercept_layouts,
    check_intercept_render,
    check_intercept_scope,
    check_intercept_targets,
    check_intercept_url_kwargs,
    check_nested_intercepts,
    routed_trails,
)
from tests.support import installed_apps, routed, write_app, write_page, write_urlconf
from tests.support.access import PAGE_HEAD
from tests.support.cases.intercepts import TARGET_HINT_CASES, TargetHintCase, zone_body
from tests.support.checks import located, run_check, write_files
from tests.support.urlconfs import two_hosts


_OPEN = 'template = "ok"\n'

_PASSING_ID = 'path("<int:id>/", pages("blog"))'
_BARE = 'path("bare/", pages("blog", namespace="bare"))'
_AGAIN = 'path("again/", pages("blog", namespace="again"))'

_OBJECT = (
    "from django.contrib.auth.models import Group\n\n"
    "from next.deps import DObject\n"
    "from next.pages import page\n\n"
    'page.permission_required("auth.view_group", obj=DObject[Group])\n'
)


def _intercept(root: Path, trail: str, source: str = PAGE_HEAD) -> Path:
    return write_page(root, trail, source, body=zone_body("peek"))


class TestRoutedTrails:
    """`routed_trails` reads nothing when the routers fail to build."""

    def test_no_route_manager_routes_no_trail(self) -> None:
        with patch(
            "next.pages.checks.intercepts.get_route_manager", return_value=(None, [])
        ):
            assert routed_trails() == {}


class TestInterceptTargets:
    """next.pages.E044 flags an intercept whose tree routes no page at its target."""

    @pytest.mark.parametrize("case", TARGET_HINT_CASES, ids=lambda c: c.id)
    def test_an_unrouted_target_is_flagged_with_its_hint(
        self, root: Path, case: TargetHintCase
    ) -> None:
        write_files(root, dict(case.files))

        [message] = run_check(check_intercept_targets, root)

        assert message.id == "next.pages.E044"
        assert case.hint in message.hint

    def test_the_message_names_the_trail_and_the_tree(self, root: Path) -> None:
        _intercept(root, "feed/(.)photo")

        [message] = run_check(check_intercept_targets, root)

        assert "targets the trail 'feed/photo'" in message.msg
        assert str(root) in message.msg
        assert Path(message.obj) == root.resolve() / "feed/(.)photo/page.py"

    def test_a_page_of_another_tree_is_named_in_the_hint(self, tmp_path: Path) -> None:
        first, second = tmp_path / "first", tmp_path / "second"
        write_page(second, "feed/photo")
        _intercept(first, "feed/(.)photo")

        with routed(first, second):
            [message] = check_intercept_targets(None)

        assert "an intercept serves only over a page of its own tree" in message.hint
        assert str(second) in message.hint

    @pytest.mark.parametrize(
        ("target", "intercept"),
        [
            ("feed/photo", "feed/(.)photo"),
            ("feed/photo/[int:id]", "feed/photo/(.)[int:id]"),
            ("photo", "feed/(..)photo"),
            ("photo", "feed/deep/(..)(..)photo"),
            ("photo", "feed/deep/(...)photo"),
            ("feed/(g)/photo", "feed/(.)photo"),
        ],
    )
    def test_a_routed_target_is_silent(
        self, root: Path, target: str, intercept: str
    ) -> None:
        write_page(root, target)
        _intercept(root, intercept)

        assert run_check(check_intercept_targets, root) == []

    def test_a_body_less_page_above_the_target_is_silent(self, root: Path) -> None:
        write_page(root, "feed/photo/[int:id]")
        write_page(
            root,
            "feed/(.)photo",
            "from next.pages import page\n\npage.public(inherit=True)\n",
        )
        _intercept(root, "feed/(.)photo/[int:id]", _OPEN)

        assert run_check(check_intercept_targets, root) == []

    def test_a_virtual_intercept_page_is_checked_too(self, root: Path) -> None:
        write_page(root, "feed")
        directory = root / "feed" / "(.)photo"
        directory.mkdir(parents=True)
        (directory / "template.djx").write_text(zone_body("peek"))

        [message] = run_check(check_intercept_targets, root)

        assert Path(message.obj) == root.resolve() / "feed/(.)photo/page.py"


class TestInterceptScope:
    """next.pages.E045 flags a (..) intercept that climbs above its tree root."""

    @pytest.mark.parametrize(
        "trail", ["(..)x", "(g)/(..)x", "feed/(..)(..)x", "(g)/feed/(..)(..)x"]
    )
    def test_a_climb_past_the_root_is_flagged(self, root: Path, trail: str) -> None:
        write_page(root, "x")
        _intercept(root, trail)

        messages = run_check(check_intercept_scope, root)

        assert located(messages, root) == [("next.pages.E045", trail)]

    @pytest.mark.parametrize(
        "trail", ["feed/(..)x", "(.)x", "(...)x", "feed/deep/(..)(..)x", "(g)/(.)x"]
    )
    def test_a_climb_within_the_tree_is_silent(self, root: Path, trail: str) -> None:
        write_page(root, "x")
        _intercept(root, trail)

        assert run_check(check_intercept_scope, root) == []

    def test_a_malformed_name_is_left_to_the_name_check(self, root: Path) -> None:
        write_page(root, "(..)")

        assert run_check(check_intercept_scope, root) == []

    def test_the_message_counts_the_levels(self, root: Path) -> None:
        _intercept(root, "feed/(..)(..)x")

        [message] = run_check(check_intercept_scope, root)

        assert "URL trail 'feed' of its parent" in message.msg


class TestNestedIntercepts:
    """next.pages.E046 flags an intercept directory inside another intercept."""

    def test_an_inner_intercept_is_flagged(self, root: Path) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo")
        _intercept(root, "feed/(.)photo/(.)deep")

        messages = run_check(check_nested_intercepts, root)

        assert located(messages, root) == [("next.pages.E046", "feed/(.)photo/(.)deep")]
        assert "feed/(.)photo" in messages[0].msg

    def test_an_inner_intercept_below_a_plain_directory_is_flagged(
        self, root: Path
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo/sub/(..)deep")

        messages = run_check(check_nested_intercepts, root)

        assert located(messages, root) == [
            ("next.pages.E046", "feed/(.)photo/sub/(..)deep")
        ]

    def test_sibling_intercepts_are_silent(self, root: Path) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo")
        _intercept(root, "feed/(..)photo")

        assert run_check(check_nested_intercepts, root) == []

    def test_a_malformed_inner_name_is_left_to_the_name_check(self, root: Path) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo")
        write_page(root, "feed/(.)photo/(.)")

        assert run_check(check_nested_intercepts, root) == []


class TestInterceptRender:
    """next.pages.E047 flags an intercept page that defines render()."""

    def test_a_render_function_is_flagged(self, root: Path) -> None:
        write_page(root, "feed/photo")
        _intercept(
            root, "feed/(.)photo", f"{PAGE_HEAD}def render(request):\n    return None\n"
        )

        messages = run_check(check_intercept_render, root)

        assert located(messages, root) == [("next.pages.E047", "feed/(.)photo/page.py")]

    def test_an_intercept_without_render_is_silent(self, root: Path) -> None:
        write_page(root, "feed/photo", f"{PAGE_HEAD}def render(request):\n    pass\n")
        _intercept(root, "feed/(.)photo")

        assert run_check(check_intercept_render, root) == []

    def test_an_unrouted_target_is_left_to_the_target_check(self, root: Path) -> None:
        _intercept(
            root, "feed/(.)photo", f"{PAGE_HEAD}def render(request):\n    pass\n"
        )

        assert run_check(check_intercept_render, root) == []

    def test_a_broken_intercept_module_is_left_to_the_import_check(
        self, root: Path
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo", "raise RuntimeError('boom')\n")

        assert run_check(check_intercept_render, root) == []


class TestInterceptUrlKwargsMounted:
    """next.pages.E048 reads the kwargs of a mount prefix as the target captures."""

    def test_a_kwarg_the_mount_captures_is_not_named_as_missing(self, tmp_path) -> None:
        write_app(tmp_path, "blog", {"pages": ()})
        pages = tmp_path / "blog" / "pages"
        write_page(pages, "feed/photo")
        _intercept(pages, "feed/[int:id]/(..)photo")
        urlconf = write_urlconf(
            tmp_path, "mount_urls", 'path("<int:group>/", pages("blog"))'
        )

        with installed_apps(tmp_path, "blog", urlconf=urlconf, BASE_DIR=tmp_path):
            [message] = check_intercept_url_kwargs(None)

        assert "bracket directories 'id'" in message.msg

    @pytest.mark.parametrize(
        ("main", "sub", "place"),
        [
            pytest.param(
                (_PASSING_ID, _BARE), None, " at /bare/feed/photo/", id="one-urlconf"
            ),
            pytest.param(
                (_PASSING_ID,),
                (_BARE,),
                " at /bare/feed/photo/ in the URLconf 'second_mount_urls'",
                id="two-urlconfs",
            ),
            pytest.param((_BARE, _AGAIN), None, "", id="equal-kwargs"),
        ],
    )
    def test_a_tree_included_twice_is_judged_at_each_address(
        self, tmp_path, main, sub, place
    ) -> None:
        write_app(tmp_path, "blog", {"pages": ()})
        pages = tmp_path / "blog" / "pages"
        write_page(pages, "feed/photo")
        _intercept(pages, "feed/[int:id]/(..)photo")
        first = write_urlconf(tmp_path, "first_mount_urls", *main)
        second = (
            first if sub is None else write_urlconf(tmp_path, "second_mount_urls", *sub)
        )

        with two_hosts(tmp_path, "blog", main=first, sub=second):
            [message] = check_intercept_url_kwargs(None)

        assert message.id == "next.pages.E048"
        assert f"'feed/photo' does not capture{place}, so a zone" in message.msg


class TestInterceptUrlKwargs:
    """next.pages.E048 flags a URL kwarg an intercept reads and its target lacks."""

    def test_a_bracket_directory_the_target_lacks_is_flagged(self, root: Path) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/[int:id]/(..)photo")

        messages = run_check(check_intercept_url_kwargs, root)

        assert located(messages, root) == [
            ("next.pages.E048", "feed/[int:id]/(..)photo/page.py")
        ]
        assert "bracket directories 'id'" in messages[0].msg
        assert "'feed/photo' does not capture" in messages[0].msg

    @pytest.mark.parametrize(
        ("target", "intercept", "named"),
        [
            pytest.param(
                "photo", "[slug]/[int:id]/(..)(..)photo", "'id', 'slug'", id="in-order"
            ),
            pytest.param(
                "photo/[int:pk]",
                "[slug:org]/album/[int:pk]/(...)photo/[int:pk]",
                "'org'",
                id="beside-a-name-the-target-repeats",
            ),
        ],
    )
    def test_every_missing_kwarg_is_named_once(
        self, root: Path, target: str, intercept: str, named: str
    ) -> None:
        write_page(root, target)
        _intercept(root, intercept)

        [message] = run_check(check_intercept_url_kwargs, root)

        assert f"bracket directories {named}, which" in message.msg

    @pytest.mark.parametrize(
        ("target", "intercept"),
        [
            ("photo-[group]", "(.)photo-[group]"),
            ("[group]/photo", "[group]/(.)photo"),
            ("p-[int:a]-[b]", "(.)p-[int:a]-[b]"),
        ],
    )
    def test_a_mixed_segment_the_target_captures_is_silent(
        self, root: Path, target: str, intercept: str
    ) -> None:
        write_page(root, target)
        _intercept(root, intercept)

        assert run_check(check_intercept_url_kwargs, root) == []

    def test_a_mixed_directory_the_target_lacks_is_flagged(self, root: Path) -> None:
        write_page(root, "photo")
        _intercept(root, "x-[slug]/(..)photo")

        [message] = run_check(check_intercept_url_kwargs, root)

        assert "bracket directories 'slug'" in message.msg

    def test_a_group_around_the_directories_is_not_read_as_a_kwarg(
        self, root: Path
    ) -> None:
        write_page(root, "photo")
        _intercept(root, "(shop)/(.)photo")

        assert run_check(check_intercept_url_kwargs, root) == []

    def test_a_target_the_parser_refuses_is_left_alone(self, root: Path) -> None:
        write_page(root, "[id]/[id]")
        _intercept(root, "[id]/(.)[id]")

        assert run_check(check_intercept_url_kwargs, root) == []

    def test_an_intercept_the_parser_refuses_reads_no_kwargs(self, root: Path) -> None:
        write_page(root, "photo")
        _intercept(root, "[id]/[id]/(..)(..)photo")

        assert run_check(check_intercept_url_kwargs, root) == []

    @pytest.mark.parametrize(
        ("target", "intercept", "source"),
        [
            ("photo/[int:group]", "photo/(.)[int:group]", _OBJECT),
            ("photo/[int:group]", "photo/(.)[int:group]", PAGE_HEAD),
            ("[int:id]/photo", "[int:id]/(.)photo", PAGE_HEAD),
            ("[int:id]/photo", "[id]/(...)[int:id]/photo", PAGE_HEAD),
            ("photo", "(.)photo", PAGE_HEAD),
            ("[int:group]/photo", "[int:group]/(.)photo", _OBJECT),
        ],
    )
    def test_a_target_capturing_the_kwargs_is_silent(
        self, root: Path, target: str, intercept: str, source: str
    ) -> None:
        write_page(root, target)
        _intercept(root, intercept, source)

        assert run_check(check_intercept_url_kwargs, root) == []


class TestInterceptInertDeclarations:
    """next.pages.W032 warns of what an intercept declares that its zone drops."""

    @pytest.mark.parametrize(
        ("source", "named"),
        [
            ('metadata = {"breadcrumb": "Photo"}\n', "a breadcrumb"),
            ('headers = {"X-A": "1"}\n', "headers"),
            ("cache = 60\n", "cache"),
            ('headers = {"X-A": "1"}\ncache = 60\n', "headers and cache"),
            (
                (
                    'metadata = {"breadcrumb": "Photo"}\n'
                    'headers = {"X-A": "1"}\ncache = 60\n'
                ),
                "a breadcrumb, headers and cache",
            ),
            (
                'metadata = {"breadcrumb": "Photo"}\ncache = 60\n',
                "a breadcrumb and cache",
            ),
        ],
        ids=["breadcrumb", "headers", "cache", "two", "three", "breadcrumb_cache"],
    )
    def test_what_is_declared_is_named_in_one_message(
        self, root: Path, source: str, named: str
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo", f"{PAGE_HEAD}{source}")

        messages = run_check(check_intercept_inert_declarations, root)

        assert located(messages, root) == [("next.pages.W032", "feed/(.)photo/page.py")]
        assert f"declares {named}, which never take effect" in messages[0].msg

    @pytest.mark.parametrize(
        "source",
        [
            "",
            'metadata = {"title": "Photo"}\n',
            'metadata = {"title": "Photo", "breadcrumb": False}\n',
            'metadata = {"title": "Photo", "description": "d"}\n',
        ],
        ids=["nothing", "title", "no_breadcrumb", "metadata_only"],
    )
    def test_a_title_or_metadata_only_intercept_is_silent(
        self, root: Path, source: str
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo", f"{PAGE_HEAD}{source}")

        assert run_check(check_intercept_inert_declarations, root) == []

    def test_the_declarations_of_the_target_are_silent(self, root: Path) -> None:
        write_page(
            root,
            "feed/photo",
            f'{PAGE_HEAD}cache = 60\nheaders = {{"X-A": "1"}}\n'
            'metadata = {"breadcrumb": "Photo"}\ntemplate = "ok"\n',
        )
        _intercept(root, "feed/(.)photo")

        assert run_check(check_intercept_inert_declarations, root) == []

    def test_a_malformed_metadata_shape_is_left_to_the_metadata_checks(
        self, root: Path
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(
            root, "feed/(.)photo", f'{PAGE_HEAD}metadata = {{"breadcrumb": 1}}\n'
        )

        assert run_check(check_intercept_inert_declarations, root) == []


class TestInterceptLayouts:
    """next.pages.W026 warns about a layout.djx inside an intercept directory."""

    @pytest.mark.parametrize(
        "layout", ["feed/(.)photo/layout.djx", "feed/(.)photo/sub/layout.djx"]
    )
    def test_a_layout_in_or_below_the_intercept_is_flagged(
        self, root: Path, layout: str
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo")
        write_files(root, {layout: "<div>{% template %}</div>"})

        messages = run_check(check_intercept_layouts, root)

        assert located(messages, root) == [("next.pages.W026", layout)]
        assert "feed/(.)photo" in messages[0].msg

    def test_a_layout_beside_and_above_the_intercept_is_silent(
        self, root: Path
    ) -> None:
        write_page(root, "feed/photo")
        _intercept(root, "feed/(.)photo")
        write_files(
            root,
            {
                "layout.djx": "<div>{% template %}</div>",
                "feed/layout.djx": "<div>{% template %}</div>",
                "feed/photo/layout.djx": "<div>{% template %}</div>",
            },
        )

        assert run_check(check_intercept_layouts, root) == []

    def test_a_layout_in_a_malformed_intercept_is_silent(self, root: Path) -> None:
        write_files(root, {"(.)/layout.djx": "<div>{% template %}</div>"})

        assert run_check(check_intercept_layouts, root) == []
