import pytest
from django.http import HttpRequest

from next.deps import DependencyResolver, Depends, current_resolver
from next.deps.cache import (
    _CACHE_MISS,
    _IN_PROGRESS,
    DependencyCache,
    RequestMemo,
    bind_dep_cache,
    render_dep_cache,
)
from next.deps.scope import RequestScope
from next.requests import NEXT_ATTR, next_of
from tests.support import bound_dependency, build_mock_http_request


class TestDependencyCache:
    """Direct tests for DependencyCache (get sentinel, len, contains)."""

    def test_get_returns_in_progress_when_key_marked(self) -> None:
        """Get returns _IN_PROGRESS while key is in the in-progress set."""
        cache = DependencyCache()
        cache.mark_in_progress("dep")
        assert cache.get("dep") is _IN_PROGRESS
        cache.set("dep", "done")
        assert cache.get("dep") == "done"

    def test_unmark_in_progress_returns_key_to_cache_miss(self) -> None:
        """After unmark_in_progress the key reads as a miss, not as in-progress."""
        cache = DependencyCache()
        cache.mark_in_progress("dep")
        assert cache.get("dep") is _IN_PROGRESS
        cache.unmark_in_progress("dep")
        assert cache.get("dep") is _CACHE_MISS

    def test_len_and_contains_use_backing_cache(self) -> None:
        """__len__ and __contain__ reflect stored values, not in-progress markers."""
        cache = DependencyCache()
        assert len(cache) == 0
        assert "x" not in cache
        cache.set("x", 1)
        assert len(cache) == 1
        assert "x" in cache

    def test_a_key_nothing_stored_reads_as_a_miss(self) -> None:
        assert DependencyCache().get("absent") is _CACHE_MISS

    @pytest.mark.parametrize(
        "value",
        [None, False, 0, "", []],
        ids=["none", "false", "zero", "empty", "list"],
    )
    def test_a_falsy_stored_value_reads_as_a_hit(self, value: object) -> None:
        """A `None`-valued dependency is a result, so the miss needs a sentinel."""
        cache = DependencyCache()
        cache.set("dep", value)

        assert cache.get("dep") == value
        assert cache.get("dep") is not _CACHE_MISS

    def test_an_externally_owned_dict_is_the_backing_store(self) -> None:
        """A dispatch attaches its own dict so a re-render rejoins the same cache."""
        backing: dict[str, object] = {"dep": "warm"}
        cache = DependencyCache(backing)

        assert cache.get("dep") == "warm"
        cache.set("other", 1)
        assert backing["other"] == 1

    def test_finished_is_a_read_only_view_without_in_progress_keys(self) -> None:
        cache = DependencyCache({"dep": "warm"})
        cache.mark_in_progress("pending")
        finished = cache.finished()
        assert dict(finished) == {"dep": "warm"}
        cache.set("later", 2)
        assert finished["later"] == 2
        with pytest.raises(TypeError):
            finished["dep"] = "cold"


class TestCallableDependencyCache:
    """Tests for request-scoped caching of dependency callable results."""

    def test_same_dependency_requested_twice_called_once_with_cache(
        self, mock_http_request
    ) -> None:
        """Two resolve_dependencies calls sharing _cache: dependency callable runs once."""
        call_count = 0

        def get_user(request: HttpRequest) -> str:
            nonlocal call_count
            call_count += 1
            return "alice"

        def view1(current_user: str = Depends("current_user")) -> str:
            return current_user

        def view2(current_user: str = Depends("current_user")) -> str:
            return current_user

        request = mock_http_request()
        cache: dict = {}
        stack: list[str] = []
        with bound_dependency("current_user", get_user):
            result1 = current_resolver().resolve_dependencies(
                view1, request=request, _cache=cache, _stack=stack
            )
            result2 = current_resolver().resolve_dependencies(
                view2, request=request, _cache=cache, _stack=stack
            )
        assert result1["current_user"] == "alice"
        assert result2["current_user"] == "alice"
        assert call_count == 1
        assert cache.get("current_user") == "alice"

    def test_failed_dependency_is_retried_on_the_next_resolve(self) -> None:
        """A dependency that raised is retried, not read back as a false cycle."""
        attempts = 0

        def flaky() -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                msg = "first attempt fails"
                raise RuntimeError(msg)
            return "ok"

        r = DependencyResolver()
        r.register_dependency("flaky", flaky)

        def view(value: str = Depends("flaky")) -> str:
            return value

        # One DependencyCache carries the in-progress set across both resolves.
        cache = DependencyCache()
        with pytest.raises(RuntimeError, match="first attempt fails"):
            r.resolve_dependencies(view, _cache=cache)

        assert r.resolve_dependencies(view, _cache=cache) == {"value": "ok"}
        assert attempts == 2

    def test_without_cache_dependency_called_each_resolve(
        self, mock_http_request
    ) -> None:
        """Without _cache, each resolve_dependencies call invokes the dependency."""
        call_count = 0

        def get_user(request: HttpRequest) -> str:
            nonlocal call_count
            call_count += 1
            return "alice"

        def view(current_user: str = Depends("current_user")) -> str:
            return current_user

        request = mock_http_request()
        with bound_dependency("current_user", get_user):
            current_resolver().resolve_dependencies(view, request=request)
            current_resolver().resolve_dependencies(view, request=request)
        assert call_count == 2


class TestDependencyCacheLayout:
    """The cache is slotted and allocates its in-progress set on first use."""

    def test_in_progress_set_is_allocated_on_first_mark(self) -> None:
        cache = DependencyCache()
        assert cache._in_progress is None
        cache.unmark_in_progress("dep")
        cache.set("dep", 1)
        assert cache.get("dep") == 1
        assert cache._in_progress is None
        cache.mark_in_progress("other")
        assert cache._in_progress == {"other"}
        cache.set("other", 2)
        assert cache._in_progress == set()

    def test_slots_reject_foreign_attributes(self) -> None:
        cache = DependencyCache()
        with pytest.raises(AttributeError):
            cache.extra = 1


class TestRenderDepCache:
    """The dispatch cache on a request when there is one, a private dict otherwise."""

    def test_a_request_without_one_gets_a_fresh_dict_it_never_carries(self) -> None:
        request = HttpRequest()
        cache = render_dep_cache(request)
        assert cache == {}
        assert NEXT_ATTR not in vars(request)
        assert render_dep_cache(request) is not cache

    def test_the_dict_already_on_the_request_is_returned(self) -> None:
        request = HttpRequest()
        attached: dict[str, object] = {"wallet": "w"}
        next_of(request).dep_cache = attached
        assert render_dep_cache(request) is attached

    def test_an_empty_dispatch_cache_is_shared_rather_than_replaced(self) -> None:
        request = HttpRequest()
        attached: dict[str, object] = {}
        next_of(request).dep_cache = attached
        assert render_dep_cache(request) is attached

    def test_without_a_request_every_ask_is_a_fresh_dict(self) -> None:
        first = render_dep_cache(None)
        assert first == {}
        assert render_dep_cache(None) is not first

    def test_a_spec_mock_request_gets_a_fresh_dict(self) -> None:
        request = build_mock_http_request()
        assert render_dep_cache(request) is not render_dep_cache(request)


class TestBindDepCache:
    """Binding a dispatch cache returns the one it replaces, which a caller restores."""

    def test_the_first_bind_replaces_nothing(self) -> None:
        request = HttpRequest()
        cache: dict[str, object] = {}
        assert bind_dep_cache(request, cache) is None
        assert render_dep_cache(request) is cache

    def test_binding_the_previous_cache_restores_it(self) -> None:
        request = HttpRequest()
        outer: dict[str, object] = {"wallet": "w"}
        bind_dep_cache(request, outer)
        previous = bind_dep_cache(request, {})
        assert previous is outer
        bind_dep_cache(request, previous)
        assert render_dep_cache(request) is outer

    def test_binding_none_clears_the_request(self) -> None:
        request = HttpRequest()
        bind_dep_cache(request, {"wallet": "w"})
        bind_dep_cache(request, None)
        assert next_of(request).dep_cache is None
        assert render_dep_cache(request) == {}


class TestRequestMemoInstance:
    """A component instance resolves in a layer of its render unit, never of a sibling."""

    def test_an_instance_layers_the_scope_and_keeps_the_policy(self) -> None:
        scope = RequestScope({"user": "ann"})
        memo = RequestMemo(scope, frozenset({"user"}), share_all=True)
        instance = memo.instance()
        assert instance.scope._parent is scope
        assert instance.unit is scope
        assert instance.shared == memo.shared
        assert instance.share_all
        assert instance.scope.get("user") == "ann"

    def test_a_nested_instance_layers_the_unit_and_not_its_parent(self) -> None:
        scope = RequestScope()
        outer = RequestMemo(scope).instance()
        inner = outer.instance()
        assert inner.scope._parent is scope
        assert inner.scope is not outer.scope
        assert inner.unit is scope
