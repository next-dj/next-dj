import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest
from django.http import HttpResponse
from django.test import override_settings
from django.urls import (
    NoReverseMatch,
    Resolver404,
    URLPattern,
    URLResolver,
    get_resolver,
    include,
    path,
    re_path,
    reverse,
)
from django.urls.converters import REGISTERED_CONVERTERS, get_converters
from django.urls.resolvers import RoutePattern
from django.utils import translation
from django.utils.functional import lazy

from next.forms.manager import form_action_manager
from next.forms.uid import URL_NAME_FORM_ACTION
from next.testing import override_form_action, override_next_settings
from next.urls import TrieURLResolver, page_reverse, route_manager
from next.urls.manager import urlpatterns
from next.urls.resolver import _RouteIndex
from tests.support import NAMESPACED_URLCONF, write_page


_RESOLVE_CASES = (
    ("", "page_", {}),
    ("home/", "page_home", {}),
    ("blog/2024/post/", "page_blog_2024_post", {}),
    ("items/9/", "page_items_int_id", {"id": 9}),
    ("tag/hello-world/", "page_tag_slug_tag", {"tag": "hello-world"}),
    (
        "u/8dbe9c25-6e30-4cc9-9898-52dc697b4bd6/",
        "page_u_uuid_uid",
        {"uid": uuid.UUID("8dbe9c25-6e30-4cc9-9898-52dc697b4bd6")},
    ),
    ("name/mia/", "page_name_username", {"username": "mia"}),
    ("num/abc/", "page_num_str_x", {"x": "abc"}),
    ("files/a/b/c.txt/", "page_files_rest", {"rest": "a/b/c.txt"}),
    ("docs/x/y/end/", "page_docs_chapter_end", {"chapter": "x/y"}),
)

_RESOLVE_CASE_IDS = (
    "root",
    "static",
    "static_nested",
    "int_param",
    "slug_param",
    "uuid_param",
    "default_str_param",
    "int_rejects_nonnumeric",
    "path_tail_with_slashes",
    "path_in_route_middle",
)

# Overlap winners depend on registration order, so assert against the linear scan.
_OVERLAP_PATHS = ("articles/latest/", "articles/other/", "num/7/")

_PARITY_FIELDS = (
    "func",
    "args",
    "kwargs",
    "url_name",
    "route",
    "namespaces",
    "app_names",
    "captured_kwargs",
    "extra_kwargs",
)


def _plain_view(_request, **kwargs) -> HttpResponse:
    return HttpResponse(b"plain")


def _other_view(_request, **kwargs) -> HttpResponse:
    return HttpResponse(b"other")


def _late_handler() -> None:
    return None


def _tried_pattern_strings(exc_info) -> set[str]:
    tried = exc_info.value.args[0]["tried"]
    return {str(pattern.pattern) for entry in tried for pattern in entry}


class _Year:
    """A converter of its own that stays inside one segment."""

    regex = "[0-9]{4}"

    def to_python(self, value: str) -> int:
        return int(value)

    def to_url(self, value: int) -> str:
        return str(value)


class _Any(_Year):
    """A converter of its own that crosses a slash."""

    regex = ".+"

    def to_python(self, value: str) -> str:
        return value


class _Maybe(_Any):
    """A converter of its own that matches an empty segment."""

    regex = "[a-z]*"


class _Digits(_Any):
    """A converter of its own whose regex the index cannot read."""

    regex = r"\d+"


@pytest.fixture()
def converters() -> Iterator[None]:
    registered = {
        "yyyy": _Year(),
        "any": _Any(),
        "maybe": _Maybe(),
        "digits": _Digits(),
    }
    get_converters.cache_clear()
    with patch.dict(REGISTERED_CONVERTERS, registered):
        yield
    get_converters.cache_clear()


def _worded() -> str:
    return "ueber/" if translation.get_language() == "de" else "about/"


def _worded_regex() -> str:
    return f"^{_worded()}$"


def _coded() -> str:
    return f"{translation.get_language()}/"


class _Everything(URLPattern):
    """A pattern of its own class, which resolves any path."""

    def resolve(self, path):
        return super().resolve("x/")


class _Loose(RoutePattern):
    """A route of its own class, which matches any path under its start."""

    def match(self, path):
        return ("", (), {}) if path.startswith("loose/") else None


def _assert_parity(resolver: URLResolver, url: str) -> None:
    fast = resolver.resolve(url)
    linear = URLResolver.resolve(resolver, url)
    for field in _PARITY_FIELDS:
        assert getattr(fast, field) == getattr(linear, field), field


class TestResolveAgainstPageTree:
    """Trie and linear resolution over a real filesystem page tree."""

    @pytest.mark.parametrize(
        "resolver_path",
        ["next.urls.TrieURLResolver", "django.urls.resolvers.URLResolver"],
        ids=["trie", "linear"],
    )
    @pytest.mark.parametrize(
        ("url", "expected_name", "expected_kwargs"),
        _RESOLVE_CASES,
        ids=_RESOLVE_CASE_IDS,
    )
    def test_resolves_expected_match_in_both_modes(
        self, page_tree, resolver_path, url, expected_name, expected_kwargs
    ) -> None:
        """Both configured resolver classes produce the expected page match."""
        with override_next_settings(URL_RESOLVER=resolver_path):
            match = urlpatterns[0].resolve(url)
        assert match.url_name == expected_name
        assert match.kwargs == expected_kwargs

    @pytest.mark.parametrize(
        "url",
        [case[0] for case in _RESOLVE_CASES] + list(_OVERLAP_PATHS),
        ids=[*_RESOLVE_CASE_IDS, "literal_vs_param", "param_sibling", "int_vs_str"],
    )
    def test_trie_match_is_identical_to_linear_scan(self, page_tree, url) -> None:
        """Every ResolverMatch field matches the inherited linear resolve."""
        _assert_parity(urlpatterns[0], url)

    @pytest.mark.parametrize(
        ("url", "tried"),
        [
            ("missing/", set()),
            ("num/wrong/extra/", set()),
            ("files/", {"files/<path:rest>/"}),
            ("num//", {"num/<int:x>/", "num/<str:x>/"}),
        ],
        ids=["unknown", "extra_segment", "empty_path_tail", "empty_param_segment"],
    )
    def test_miss_raises_resolver404_with_the_candidates_tried(
        self, page_tree, url, tried
    ) -> None:
        """A miss is the Resolver404 of Django, its tried list the candidates alone."""
        resolver = urlpatterns[0]
        with pytest.raises(Resolver404) as fast_exc:
            resolver.resolve(url)
        with pytest.raises(Resolver404) as linear_exc:
            URLResolver.resolve(resolver, url)
        assert _tried_pattern_strings(fast_exc) == tried
        assert tried < _tried_pattern_strings(linear_exc)
        assert fast_exc.value.args[0]["path"] == linear_exc.value.args[0]["path"]

    def test_linear_opt_out_installs_plain_django_resolver(self, page_tree) -> None:
        """The Django resolver dotted path swaps in a resolver with no trie index."""
        with override_next_settings(URL_RESOLVER="django.urls.resolvers.URLResolver"):
            resolver = urlpatterns[0]
            assert type(resolver) is URLResolver
            assert not hasattr(resolver, "_route_index")
            linear_match = resolver.resolve("home/")
        assert linear_match.url_name == "page_home"
        trie_match = urlpatterns[0].resolve("home/")
        assert trie_match.url_name == linear_match.url_name
        assert trie_match.kwargs == linear_match.kwargs

    def test_index_rebuilt_after_router_reload(self, page_tree) -> None:
        """A route added on disk resolves after route_manager.reload()."""
        resolver = urlpatterns[0]
        with pytest.raises(Resolver404):
            resolver.resolve("fresh/")
        write_page(page_tree, "fresh")
        route_manager.reload()
        assert resolver.resolve("fresh/").url_name == "page_fresh"

    def test_late_action_registration_resolves_without_restart(self, page_tree) -> None:
        """A form action registered after the first resolve gets its URL."""
        resolver = urlpatterns[0]
        resolver.resolve("home/")
        with override_form_action("late_trie_probe", _late_handler):
            match = resolver.resolve("_next/form/some-uid/")
        assert match.url_name == URL_NAME_FORM_ACTION
        assert match.kwargs == {"uid": "some-uid"}

    def test_index_is_reused_while_versions_are_stable(self, page_tree) -> None:
        """Two resolves without a version change share one built index."""
        resolver = urlpatterns[0]
        resolver.resolve("home/")
        held = resolver._route_index()
        resolver.resolve("items/3/")
        assert resolver._route_index() is held


class TestReverseOverTrieUrlpatterns:
    """reverse() and page_reverse() on top of the resolver-wrapped urlpatterns."""

    def test_namespaced_reverse(self, page_tree) -> None:
        """The `next` namespace reverses through the TrieURLResolver."""
        url = reverse("next:page_home", urlconf=NAMESPACED_URLCONF)
        assert url == "/home/"

    @pytest.mark.parametrize(
        ("urlconf", "prefix"), [(NAMESPACED_URLCONF, "next:"), (None, "")]
    )
    def test_reverse_follows_a_form_route_move(
        self, page_tree, urlconf, prefix
    ) -> None:
        assert reverse(f"{prefix}page_home", urlconf=urlconf) == "/home/"
        extra = path("extra/", _plain_view, name="extra")
        backend = form_action_manager.default_backend
        routes = backend.generate_urls()
        held = form_action_manager.snapshot_actions()
        with patch.object(backend, "generate_urls", return_value=[*routes, extra]):
            form_action_manager.restore_actions(held)
            assert reverse(f"{prefix}extra", urlconf=urlconf) == "/extra/"
        form_action_manager.restore_actions(held)
        with pytest.raises(NoReverseMatch):
            reverse(f"{prefix}extra", urlconf=urlconf)

    def test_a_registration_that_moves_no_route_keeps_the_resolver(
        self, page_tree
    ) -> None:
        reverse("page_home")
        held = get_resolver()
        form_action_manager.restore_actions(form_action_manager.snapshot_actions())
        assert get_resolver() is held

    def test_page_reverse_and_kwargs(self, page_tree) -> None:
        """page_reverse builds page URLs from route templates."""
        with override_settings(ROOT_URLCONF=NAMESPACED_URLCONF):
            assert page_reverse("home") == "/home/"
            assert page_reverse("items/[int:id]", id=3) == "/items/3/"


class TestTrieOverPlainPatternList:
    """TrieURLResolver over an explicit list without a version token."""

    def test_constant_token_builds_index_once(self) -> None:
        patterns = [
            path("one/", _plain_view, name="one"),
            path("p/<val>/", _plain_view, name="typed"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver._current_token() == ()
        first = resolver.resolve("one/")
        held = resolver._route_index()
        second = resolver.resolve("p/x/")
        assert resolver._route_index() is held
        assert first.url_name == "one"
        assert second.kwargs == {"val": "x"}

    def test_a_sequence_without_a_token_is_indexed_once(self) -> None:
        patterns = [path("one/", _plain_view, name="one")]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        resolver.resolve("one/")
        patterns.append(path("late/", _plain_view, name="late"))
        with pytest.raises(Resolver404):
            resolver.resolve("late/")

    def test_paths_of_the_same_candidates_share_one_resolver(self) -> None:
        patterns = [
            path("one/", _plain_view, name="one"),
            path("p/<val>/", _plain_view, name="typed"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        index = resolver._route_index()
        assert resolver.resolve("p/x/").kwargs == {"val": "x"}
        assert resolver.resolve("p/y/").kwargs == {"val": "y"}
        assert len(index.narrowed) == 1
        assert resolver.resolve("one/").url_name == "one"
        assert len(index.narrowed) == 2

    def test_unindexed_re_path_competes_at_its_original_index(self) -> None:
        patterns = [
            re_path(r"^rx/(?P<num>[0-9]+)/$", _plain_view, name="regex_first"),
            path("rx/<int:num>/", _other_view, name="path_second"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        match = resolver.resolve("rx/5/")
        assert match.url_name == "regex_first"
        assert match.kwargs == {"num": "5"}

    @pytest.mark.parametrize(
        "literal_first", [True, False], ids=["literal_first", "param_first"]
    )
    def test_literal_vs_param_sibling_first_index_wins(self, literal_first) -> None:
        literal = path("box/new/", _plain_view, name="literal")
        param = path("box/<str:item>/", _other_view, name="param")
        patterns = [literal, param] if literal_first else [param, literal]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        match = resolver.resolve("box/new/")
        assert match.url_name == ("literal" if literal_first else "param")
        assert match.url_name == URLResolver.resolve(resolver, "box/new/").url_name

    @pytest.mark.parametrize("int_first", [True, False], ids=["int_first", "str_first"])
    def test_int_vs_str_param_on_the_same_path(self, int_first) -> None:
        int_pattern = path("v/<int:x>/", _plain_view, name="int")
        str_pattern = path("v/<str:x>/", _other_view, name="str")
        patterns = (
            [int_pattern, str_pattern] if int_first else [str_pattern, int_pattern]
        )
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("v/7/").url_name == ("int" if int_first else "str")
        assert resolver.resolve("v/word/").url_name == "str"

    def test_nested_resolver_candidate_joins_route_and_namespaces(self) -> None:
        sub = [path("a/<int:n>/", _plain_view, name="sub_a")]
        patterns = [path("inc/", include((sub, "subapp"), namespace="subns"))]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        fast = resolver.resolve("inc/a/5/")
        assert fast.url_name == "sub_a"
        assert fast.route == "inc/a/<int:n>/"
        assert fast.app_names == ["subapp"]
        assert fast.namespaces == ["subns"]
        _assert_parity(resolver, "inc/a/5/")

    def test_nested_resolver_miss_reports_what_it_tried(self) -> None:
        sub = [path("a/", _plain_view, name="sub_a")]
        patterns = [path("inc/", include((sub, "subapp")))]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        with pytest.raises(Resolver404) as exc:
            resolver.resolve("inc/missing/")
        assert any(len(entry) == 2 for entry in exc.value.args[0]["tried"])

    def test_prefix_pattern_mismatch_raises_as_django_does(self) -> None:
        resolver = TrieURLResolver(
            RoutePattern("api/"), [path("x/", _plain_view, name="x")]
        )
        assert resolver.resolve("api/x/").url_name == "x"
        with pytest.raises(Resolver404) as exc:
            resolver.resolve("other/x/")
        assert exc.value.args[0] == {"path": "other/x/"}

    @pytest.mark.parametrize("url", ["v1/7/x/3/", "v1/7/inc/a/5/"])
    def test_outer_captures_and_extra_kwargs_merge_as_django_merges(self, url) -> None:
        sub = [path("a/<int:n>/", _plain_view, {"deep": True}, name="sub_a")]
        patterns = [
            path("x/<int:n>/", _plain_view, {"own": "x"}, name="x"),
            path("inc/", include((sub, "subapp"), namespace="subns")),
        ]
        resolver = TrieURLResolver(
            RoutePattern("v1/<int:tenant>/"), patterns, {"extra": 1}, "app", "ns"
        )
        _assert_parity(resolver, url)
        assert resolver.resolve(url).kwargs["tenant"] == 7
        assert resolver.resolve(url).extra_kwargs["extra"] == 1


class TestMissUnderDebug:
    """Under `DEBUG` a miss names every route, as the technical 404 page lists them."""

    _ROUTES = ("one/", "two/<int:n>/", "three/")

    def _resolver(self) -> TrieURLResolver:
        patterns = [path(route, _plain_view) for route in self._ROUTES]
        return TrieURLResolver(RoutePattern(""), patterns)

    def test_a_miss_names_every_route_only_under_debug(self) -> None:
        resolver = self._resolver()
        with pytest.raises(Resolver404) as narrowed:
            resolver.resolve("two/x/")
        with override_settings(DEBUG=True), pytest.raises(Resolver404) as full:
            resolver.resolve("two/x/")
        assert _tried_pattern_strings(narrowed) == {"two/<int:n>/"}
        assert _tried_pattern_strings(full) == set(self._ROUTES)
        assert full.value.args[0]["path"] == narrowed.value.args[0]["path"]

    def test_a_hit_is_the_same_under_debug(self) -> None:
        resolver = self._resolver()
        with override_settings(DEBUG=True):
            assert resolver.resolve("two/2/").kwargs == {"n": 2}

    def test_a_hit_the_index_dropped_raises_naming_the_path(self) -> None:
        resolver = self._resolver()
        with (
            override_settings(DEBUG=True),
            patch.object(_RouteIndex, "candidates", return_value=()),
            pytest.raises(RuntimeError, match="missed 'two/2/'") as raised,
        ):
            resolver.resolve("two/2/")
        assert "'two/<int:n>/'" in str(raised.value)
        assert isinstance(raised.value.__cause__, Resolver404)

    def test_without_debug_the_dropped_hit_stays_a_miss(self) -> None:
        resolver = self._resolver()
        with (
            patch.object(_RouteIndex, "candidates", return_value=()),
            pytest.raises(Resolver404),
        ):
            resolver.resolve("two/2/")


class TestTrieSoundness:
    """Every pattern Django would match stays among the candidates of the trie."""

    @pytest.mark.parametrize(
        ("route", "url", "deeper", "wide"),
        [
            ("y/<yyyy:year>/", "y/2024/", "y/2024/extra/", False),
            ("f/<any:rest>/", "f/a/b/c/", "f/a/b/c/d/", True),
            ("d/<digits:n>/", "d/42/", "d/4/2/", True),
            ("m/<maybe:word>/", "m//", "m//extra/", False),
            ("v<int:major>.<int:minor>/", "v1.2/", "v1.2/extra/", False),
            ("a<b/", "a<b/", "a<b/extra/", False),
        ],
        ids=["segment", "slash", "unread", "empty", "two-in-one", "bracket"],
    )
    def test_a_converter_is_read_off_its_regex(
        self, converters, route, url, deeper, wide
    ) -> None:
        resolver = TrieURLResolver(
            RoutePattern(""), [path(route, _plain_view, name="probe")]
        )
        _assert_parity(resolver, url)
        index = resolver._route_index()
        assert index.candidates(url) == (0,)
        assert index.candidates(deeper) == ((0,) if wide else ())
        assert index.candidates("else/where/far/") == ()

    def test_a_translated_route_is_indexed_per_language(self) -> None:
        patterns = [
            path(lazy(_worded, str)(), _plain_view, name="about"),
            path("<slug:any>/", _other_view, name="any"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("about/").url_name == "about"
        assert resolver.resolve("ueber/").url_name == "any"
        with translation.override("de"):
            assert resolver.resolve("ueber/").url_name == "about"
            assert resolver.resolve("about/").url_name == "any"
        assert resolver.resolve("about/").url_name == "about"

    def test_a_translated_regex_resolves_per_language_from_one_index(self) -> None:
        patterns = [
            re_path(lazy(_worded_regex, str)(), _plain_view, name="about"),
            path("<slug:any>/", _other_view, name="any"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("about/").url_name == "about"
        held = resolver._route_index()
        with translation.override("de"):
            assert resolver.resolve("ueber/").url_name == "about"
            assert resolver.resolve("about/").url_name == "any"
            assert resolver._route_index() is held
        assert held.translated is False

    def test_languages_that_read_the_routes_alike_share_one_index(self) -> None:
        resolver = TrieURLResolver(
            RoutePattern(""), [path("one/", _plain_view, name="one")]
        )
        held = resolver._route_index()
        with translation.override("de"):
            assert resolver.resolve("one/").url_name == "one"
            assert resolver._route_index() is held

    def test_routes_read_alike_in_every_language_never_ask_for_one(self) -> None:
        resolver = TrieURLResolver(
            RoutePattern(""), [path("one/", _plain_view, name="one")]
        )
        with patch("next.bridge.routes.get_language") as language:
            assert resolver.resolve("one/").url_name == "one"
            assert resolver.resolve("one/").url_name == "one"
        language.assert_not_called()
        assert resolver._route_index().translated is False

    def test_translated_routes_without_i18n_read_the_default_language(self) -> None:
        patterns = [path(lazy(_worded, str)(), _plain_view, name="about")]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        with (
            override_settings(USE_I18N=False),
            patch("next.bridge.routes.get_language") as language,
        ):
            assert resolver.resolve("about/").url_name == "about"
            assert resolver._route_index().translated is True
        language.assert_not_called()

    def test_translated_routes_ask_for_the_active_language(self) -> None:
        patterns = [path(lazy(_worded, str)(), _plain_view, name="about")]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        with patch("next.bridge.routes.get_language", return_value="de") as language:
            assert resolver.resolve("about/").url_name == "about"
        language.assert_called()

    def test_a_static_path_keeps_its_resolver_and_a_dynamic_one_does_not(self) -> None:
        patterns = [
            path("one/", _plain_view, name="one"),
            path("p/<val>/", _plain_view, name="typed"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("one/").url_name == "one"
        assert resolver.resolve("p/x/").kwargs == {"val": "x"}
        index = resolver._route_index()
        assert list(index.fixed) == ["one/"]
        assert index.fixed["one/"] is index.narrowed[(0,)]
        assert resolver.resolve("one/").url_name == "one"
        assert len(index.narrowed) == 2

    def test_a_pattern_of_another_class_is_always_a_candidate(self) -> None:
        patterns = [
            path("one/", _plain_view, name="one"),
            URLPattern(_Loose("loose/", "loose", is_endpoint=True), _plain_view),
            _Everything(RoutePattern("x/", "all", is_endpoint=True), _other_view),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("one/").url_name == "one"
        assert resolver.resolve("loose/anything/").url_name == "loose"
        assert resolver.resolve("nowhere/").url_name == "all"

    @pytest.mark.parametrize(
        ("route", "url"),
        [("pre/", "pre/tail"), ("pre/<int:n>/", "pre/3/tail")],
        ids=["static", "parameter"],
    )
    def test_a_route_that_is_no_endpoint_matches_as_a_prefix(self, route, url) -> None:
        loose = URLPattern(RoutePattern(route, "loose"), _plain_view)
        resolver = TrieURLResolver(RoutePattern(""), [loose])
        _assert_parity(resolver, url)
        assert resolver._route_index().candidates("else/") == (0,)

    def test_indexing_a_static_route_builds_no_more_than_django_s_match(self) -> None:
        static = path("one/", _plain_view, name="one")
        matched = path("one/", _plain_view, name="one")
        resolver = TrieURLResolver(RoutePattern(""), [static])
        assert resolver._route_index().candidates("one/") == (0,)
        assert matched.pattern.match("one/") is not None
        assert vars(static.pattern).keys() == vars(matched.pattern).keys()

    def test_a_route_that_opens_wide_at_the_root_is_always_a_candidate(self) -> None:
        patterns = [
            path("one/", _plain_view, name="one"),
            path("<path:rest>", _other_view, name="rest"),
        ]
        resolver = TrieURLResolver(RoutePattern(""), patterns)
        assert resolver.resolve("one/").url_name == "one"
        assert resolver.resolve("a/b/c").url_name == "rest"
        assert resolver._route_index().candidates("") == (1,)


class TestConcurrentIndexBuild:
    """Languages that build their index at once each keep the one they published."""

    _LANGUAGES = ("de", "en", "fr", "es", "it", "nl")

    def test_every_language_keeps_its_index(self) -> None:
        resolver = TrieURLResolver(
            RoutePattern(""), [path(lazy(_coded, str)(), _plain_view, name="home")]
        )
        gate = threading.Barrier(len(self._LANGUAGES))
        build = _RouteIndex.__init__

        def held(index: _RouteIndex, patterns) -> None:
            build(index, patterns)
            gate.wait(5)

        def resolve(language: str) -> str:
            with translation.override(language):
                return resolver.resolve(f"{language}/").route

        with (
            patch.object(_RouteIndex, "__init__", held),
            ThreadPoolExecutor(len(self._LANGUAGES)) as pool,
        ):
            routes = list(pool.map(resolve, self._LANGUAGES))
        assert routes == [f"{language}/" for language in self._LANGUAGES]
        indexes = resolver._indexes[2]
        assert set(indexes) == set(self._LANGUAGES)
        assert {index.routes for index in indexes.values()} == {
            (f"{language}/",) for language in self._LANGUAGES
        }
        with pytest.raises(TypeError):
            indexes["xx"] = indexes["de"]
