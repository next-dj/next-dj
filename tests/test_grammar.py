import pytest
from django.utils.regex_helper import normalize

from next.grammar import (
    INTERCEPT_PATTERN,
    ROUTE_GROUP_PATTERN,
    is_dynamic_trail,
    is_intercept_name,
    is_route_group,
    join_trail,
    parse_intercept,
    prefix_trail,
    regex_trail,
    resolve_intercept,
    strip_route_groups,
)
from tests.support.cases.grammar import (
    INTERCEPT_NAME_CASES,
    INTERCEPT_RESOLVE_CASES,
    InterceptNameCase,
    InterceptResolveCase,
)


class TestIsDynamicTrail:
    @pytest.mark.parametrize(
        ("trail", "expected"),
        [
            ("", False),
            ("about", False),
            ("posts/[slug]", True),
            ("posts/[int:id]/edit", True),
            ("docs/[[path]]", True),
            ("odd[", False),
        ],
        ids=["root", "static", "param", "typed", "wildcard", "unclosed"],
    )
    def test_a_bracket_segment_makes_a_trail_dynamic(
        self, trail: str, *, expected: bool
    ) -> None:
        assert is_dynamic_trail(trail) is expected


class TestPrefixTrail:
    """A Django `path()` prefix reads as the bracket trail of the page directories."""

    @pytest.mark.parametrize(
        ("prefix", "trail"),
        [
            ("", ""),
            ("/", ""),
            ("shop/", "shop"),
            ("/shop", "shop"),
            ("w/<int:wallet>/ops/", "w/[int:wallet]/ops"),
            ("<slug>/", "[slug]"),
            ("a/<int:x>/<str:y>/", "a/[int:x]/[str:y]"),
        ],
        ids=["empty", "slash", "static", "leading", "typed", "untyped", "two"],
    )
    def test_a_prefix_becomes_a_trail(self, prefix: str, trail: str) -> None:
        assert prefix_trail(prefix) == trail


class TestJoinTrail:
    """Two trails join with one slash, and an empty side adds nothing."""

    @pytest.mark.parametrize(
        ("head", "tail", "joined"),
        [
            ("", "", ""),
            ("", "ops", "ops"),
            ("w/[int:wallet]", "", "w/[int:wallet]"),
            ("w/[int:wallet]", "ops/[int:pk]", "w/[int:wallet]/ops/[int:pk]"),
        ],
        ids=["both_empty", "no_head", "no_tail", "both"],
    )
    def test_the_join(self, head: str, tail: str, joined: str) -> None:
        assert join_trail(head, tail) == joined


class TestRegexTrail:
    """A `re_path()` route reads as a trail the way Django reverses it."""

    @pytest.mark.parametrize(
        ("regex", "trail"),
        [
            ("^shop/", "shop"),
            (r"^blog/(?P<year>[0-9]{4})/", "blog/[year]"),
            (r"^v1\.0/", "v1.0"),
            (r"^x/(\d+)/", "x/[_0]"),
            ("^", ""),
            ("^(?:en|de)/", "[[route]]"),
            ("^(?i)shop/", "[[route]]"),
        ],
        ids=["static", "named", "escaped", "positional", "empty", "either", "flags"],
    )
    def test_a_regex_becomes_a_trail(self, regex: str, trail: str) -> None:
        assert regex_trail(regex) == trail

    def test_django_builds_the_reversal_form_the_trail_reads(self) -> None:
        """The helper is undocumented, so its shape is pinned for every Django."""
        assert normalize(r"^blog/(?P<year>[0-9]{4})/") == [("blog/%(year)s/", ["year"])]
        with pytest.raises(ValueError, match="Non-reversible"):
            normalize("^(?i)shop/")


class TestRouteGroupNames:
    """A directory named as an identifier in parentheses is a route group."""

    @pytest.mark.parametrize(
        "name", ["(app)", "(a-b)", "(a_b)", "(x1)", "(_x)"], ids=str
    )
    def test_a_group_name(self, name: str) -> None:
        assert is_route_group(name) is True

    @pytest.mark.parametrize(
        "name",
        [
            "()",
            "(a b)",
            "((x))",
            "(x",
            "x)",
            "([id])",
            "(1x)",
            "(.)x",
            "(..)x",
            "(...)x",
            "(x)y",
            "x",
            "[id]",
            "",
        ],
        ids=repr,
    )
    def test_not_a_group_name(self, name: str) -> None:
        assert is_route_group(name) is False

    @pytest.mark.parametrize(
        ("name", "expected"),
        [
            ("(.)photo", True),
            ("(.x", True),
            ("(app)", False),
            ("photo", False),
            ("", False),
        ],
    )
    def test_a_name_opening_with_the_marker_prefix_is_read_as_an_intercept(
        self, name: str, *, expected: bool
    ) -> None:
        assert is_intercept_name(name) is expected

    def test_the_pattern_matches_a_whole_name_only(self) -> None:
        assert ROUTE_GROUP_PATTERN.fullmatch("(app)") is not None
        assert ROUTE_GROUP_PATTERN.fullmatch("(app)x") is None
        assert ROUTE_GROUP_PATTERN.fullmatch("x(app)") is None

    @pytest.mark.parametrize(
        ("raw", "stripped"),
        [
            ("", ""),
            ("dash/stats", "dash/stats"),
            ("(app)", ""),
            ("(app)/dash/(x)/y", "dash/y"),
            ("[id]/(g)/k", "[id]/k"),
            ("(1x)/y", "(1x)/y"),
        ],
    )
    def test_stripping_a_trail(self, raw: str, stripped: str) -> None:
        assert strip_route_groups(raw) == stripped

    def test_a_trail_without_parentheses_comes_back_as_is(self) -> None:
        raw = "dash/stats"

        assert strip_route_groups(raw) is raw


class TestInterceptNames:
    """An intercept name is one marker kind followed by the segment it targets."""

    @pytest.mark.parametrize("case", INTERCEPT_NAME_CASES, ids=lambda c: repr(c.name))
    def test_parsing_a_name(self, case: InterceptNameCase) -> None:
        assert parse_intercept(case.name) == case.parsed

    def test_the_pattern_matches_a_whole_name_only(self) -> None:
        assert INTERCEPT_PATTERN.fullmatch("(.)photo") is not None
        assert INTERCEPT_PATTERN.fullmatch("x(.)photo") is None
        assert INTERCEPT_PATTERN.fullmatch("(.)photo)") is None

    @pytest.mark.parametrize(
        "case", INTERCEPT_RESOLVE_CASES, ids=lambda c: f"{c.scope}|{c.marker}{c.rest}"
    )
    def test_resolving_a_target(self, case: InterceptResolveCase) -> None:
        assert resolve_intercept(case.scope, case.marker, case.rest) == case.target
