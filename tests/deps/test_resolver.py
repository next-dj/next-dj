import copy
import inspect
import logging
import sys
import threading
from dataclasses import dataclass
from typing import NamedTuple
from unittest.mock import ANY

import pytest
from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpRequest
from django.test import RequestFactory

from next.caches import BoundedCache
from next.deps import (
    RESERVED_KEYS,
    DependencyCycleError,
    DependencyResolver,
    Depends,
    RegisteredParameterProvider,
    ResolutionContext,
    UnansweredParameterError,
    UnknownDependencyError,
    current_resolver,
    introspect as _introspect_module,
    provider_registry,
)
from next.deps.cache import _IN_PROGRESS, DependencyCache
from next.deps.introspect import (
    _signature_cache,
    _type_hints_cache,
    _var_keyword_cache,
    cached_accepts_var_keyword,
    cached_signature,
    cached_type_hints,
    introspect_key,
)
from next.deps.markers import DependsProvider
from next.deps.resolver import _CLAIMED_RESERVED, _UNCLAIMED_RESERVED, forget_dep_caches
from next.errors import AsyncCallableError
from next.testing import make_resolution_context
from next.urls import HttpRequestProvider, UrlKwargsProvider
from tests.support import (
    AForm,
    DeferringProvider,
    _ctx,
    _minimal_resolver,
    _resolver_with_form,
    bound_dependency,
    inspect_parameter,
)
from tests.support.deps import UnhashableHandler, deferred_module


_IN_PROGRESS_SENTINEL = _IN_PROGRESS


def _takes_probe_key(probe_key: str = "unset") -> str:
    return probe_key


_RESERVED_TEMPLATE_CONTEXT: dict[str, object] = {
    "request": "ctx-request",
    "form": "ctx-form",
    "cleaned_data": {"a": 1},
    "_cache": {},
    "_stack": [],
    "_context_data": {"probe_key": "nested"},
    "probe_key": "hi",
}


class TestDependencyResolver:
    """Tests for DependencyResolver.resolve_dependencies."""

    def test_resolve_dependencies_injects_request_only(self, mock_http_request) -> None:
        """Only request is injected when function has single request param."""

        def fn(request: HttpRequest) -> str:
            return getattr(request, "path", "")

        r = _minimal_resolver()
        request = mock_http_request()
        result = r.resolve_dependencies(fn, request=request)
        assert result == {"request": request}

    def test_resolve_dependencies_injects_request_and_id(
        self, mock_http_request
    ) -> None:
        """Request and url_kwargs (id) are injected."""

        def fn(request: HttpRequest, obj_id: int) -> None:
            pass

        r = _minimal_resolver()
        request = mock_http_request()
        result = r.resolve_dependencies(fn, request=request, obj_id=42)
        assert result == {"request": request, "obj_id": 42}

    def test_resolve_dependencies_injects_form(self, mock_http_request) -> None:
        """Request and form are injected when both in context."""

        def fn(request: HttpRequest, form: AForm) -> None:
            pass

        r = _resolver_with_form()
        request = mock_http_request()
        form = AForm()
        result = r.resolve_dependencies(fn, request=request, form=form)
        assert result == {"request": request, "form": form}

    def test_resolve_dependencies_empty_signature_returns_empty(self) -> None:
        """Empty dict when function has no parameters."""

        def fn() -> None:
            pass

        r = _minimal_resolver()
        result = r.resolve_dependencies(fn)
        assert result == {}

    def test_resolve_dependencies_skips_self(self, mock_http_request) -> None:
        """'self' is not included in resolved dict for bound methods."""

        class C:
            def method(self, request: HttpRequest) -> None:
                pass

        r = _minimal_resolver()
        request = mock_http_request()
        result = r.resolve_dependencies(C.method, request=request)
        assert "self" not in result
        assert result == {"request": request}

    def test_resolve_dependencies_skips_cls(self, mock_http_request) -> None:
        """'cls' is not included in resolved dict for classmethods."""

        class C:
            @classmethod
            def get_initial(cls, request: HttpRequest, obj_id: int) -> dict:
                return {}

        r = _minimal_resolver()
        request = mock_http_request()
        result = r.resolve_dependencies(C.get_initial, request=request, obj_id=1)
        assert "cls" not in result
        assert result == {"request": request, "obj_id": 1}

    def test_resolve_dependencies_unknown_param_without_default_raises(self) -> None:
        """A param with no provider, no context value and no default is refused."""

        def fn(unknown: str) -> None:
            pass

        r = _minimal_resolver()
        with pytest.raises(UnansweredParameterError, match='"unknown"') as caught:
            r.resolve_dependencies(fn, unknowns="typo")
        assert caught.value.func is fn
        assert caught.value.suggestion == "unknowns"
        assert 'Did you mean "unknowns"?' in str(caught.value)

    def test_resolve_dependencies_skips_var_positional_and_var_keyword(
        self, mock_http_request
    ) -> None:
        """*args and **kwargs are not included in resolved dict."""

        def fn(request: HttpRequest, *args, **kwargs) -> None:
            pass

        r = _minimal_resolver()
        request = mock_http_request()
        result = r.resolve_dependencies(fn, request=request)
        assert result == {"request": request}
        assert "args" not in result
        assert "kwargs" not in result

    def test_resolve_dependencies_custom_providers(self) -> None:
        """Custom providers can supply values for arbitrary param names."""

        def fn(x: int) -> None:
            pass

        class CustomProvider(RegisteredParameterProvider):
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return param.name == "x"

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return 100

        r = DependencyResolver(CustomProvider())
        result = r.resolve_dependencies(fn)
        assert result == {"x": 100}

    def test_resolve_dependencies_reuses_passed_dependency_cache(self) -> None:
        """A pre-built `DependencyCache` passed as `_cache` is reused as-is."""
        r = DependencyResolver()
        cache = DependencyCache()

        @r.dependency("token")
        def token() -> str:
            return "abc"

        def fn(token: str = Depends("token")) -> str:
            return token

        result = r.resolve_dependencies(fn, _cache=cache)
        assert result == {"token": "abc"}
        assert "token" in cache

    def test_resolve_dependencies_invalid_signature_returns_empty(self) -> None:
        """Non-callable or invalid signature yields empty dict."""
        r = _minimal_resolver()
        result = r.resolve_dependencies("not a callable")
        assert result == {}


class TestDependencyResolverConstruction:
    """Tests for DependencyResolver(*providers) and lazy provider loading."""

    def test_resolver_with_providers_stores_same_order(self) -> None:
        """DependencyResolver(p1, p2) stores providers in same order."""
        p1 = HttpRequestProvider()
        p2 = UrlKwargsProvider()
        instance = DependencyResolver(p1, p2)
        assert len(instance._providers) == 2
        assert instance._providers[0] is p1
        assert instance._providers[1] is p2

    def test_resolver_empty_uses_lazy_registry(self) -> None:
        """A bare DependencyResolver() loads registry providers on first resolve."""
        instance = DependencyResolver()

        def fn(request) -> None:
            pass

        result = instance.resolve_dependencies(fn, request="incoming")
        assert result == {"request": "incoming"}


class TestDependencyResolverAddProvider:
    """Tests for add_provider on DependencyResolver."""

    def test_add_provider_appends_and_resolves(self) -> None:
        """After add_provider, custom param is resolved by added provider."""
        r = _minimal_resolver()

        class CustomProvider(RegisteredParameterProvider):
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return param.name == "x"

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return 99

        r.add_provider(CustomProvider())

        def fn(x: int) -> None:
            pass

        result = r.resolve_dependencies(fn)
        assert result == {"x": 99}


class TestDependencyResolverProviderOrder:
    """`prepend_provider` and `remove_provider` bracket a temporary provider."""

    def test_prepended_provider_wins_over_an_added_one(self) -> None:
        """The provider placed in front answers before the one appended earlier."""
        r = _minimal_resolver()

        class FirstProvider(RegisteredParameterProvider):
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return param.name == "x"

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return "appended"

        class SecondProvider(FirstProvider):
            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return "prepended"

        r.add_provider(FirstProvider())
        winner = SecondProvider()
        r.prepend_provider(winner)

        def fn(x: str) -> None:
            pass

        assert r.resolve_dependencies(fn) == {"x": "prepended"}
        r.remove_provider(winner)
        assert r.resolve_dependencies(fn) == {"x": "appended"}

    def test_the_providers_read_in_claim_order(self) -> None:
        r = _minimal_resolver()
        first = HttpRequestProvider()
        last = UrlKwargsProvider()
        r.add_provider(last)
        r.prepend_provider(first)

        providers = r.providers

        assert providers[0] is first
        assert providers[-1] is last
        assert isinstance(providers, tuple)

    def test_removing_a_provider_that_was_never_added_is_silent(self) -> None:
        """A double removal leaves the list alone instead of raising."""
        r = _minimal_resolver()

        class Stray(RegisteredParameterProvider):
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return False

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return None

        r.remove_provider(Stray())


class TestResolverDependencyBindings:
    """`get_dependency` and `unregister_dependency` read and drop a binding."""

    def test_get_returns_the_registered_callable(self) -> None:
        r = _minimal_resolver()

        def provide() -> str:
            return "value"

        r.register_dependency("thing", provide)
        assert r.get_dependency("thing") is provide

    def test_get_returns_none_for_an_unbound_name(self) -> None:
        assert _minimal_resolver().get_dependency("nothing") is None

    def test_unregister_drops_the_binding_and_tolerates_a_missing_one(self) -> None:
        r = _minimal_resolver()
        r.register_dependency("thing", lambda: "value")
        r.unregister_dependency("thing")
        r.unregister_dependency("thing")
        assert r.get_dependency("thing") is None


class TestResolverErrorOwner:
    """A missing dependency is attributed to the callable whose plan raised."""

    def test_names_the_callable_being_resolved(self) -> None:
        def handler(theme: str = Depends("theme")) -> str:
            return theme

        with pytest.raises(UnknownDependencyError) as exc_info:
            DependencyResolver().resolve_dependencies(handler)
        assert exc_info.value.func is handler

    def test_a_nested_resolve_names_the_inner_callable(self) -> None:
        r = DependencyResolver()

        def provide_theme(missing: str = Depends("missing")) -> str:
            return missing

        def handler(theme: str = Depends("theme")) -> str:
            return theme

        r.register_dependency("theme", provide_theme)
        with pytest.raises(UnknownDependencyError) as exc_info:
            r.resolve_dependencies(handler)
        assert exc_info.value.func is provide_theme
        assert "provide_theme" in str(exc_info.value)


class TestResolverRegister:
    """Tests for current_resolver().register decorator and method."""

    def test_register_decorator_adds_provider_class(self) -> None:
        """``@register`` on a class registers an instance. The next resolve uses it."""
        r = _minimal_resolver()
        initial_count = len(r._providers)

        @r.register
        class InjectedProvider:
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return param.name == "injected"

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return "from_register"

            def static_can_handle(self, param: inspect.Parameter) -> bool | None:
                return None

        assert len(r._providers) == initial_count + 1
        assert isinstance(r._providers[-1], InjectedProvider)

        def fn(injected: str) -> None:
            pass

        assert r.resolve_dependencies(fn) == {"injected": "from_register"}

    def test_register_instance_adds_provider(self) -> None:
        """current_resolver().register(MyProvider()) adds the instance."""
        r = _minimal_resolver()

        class MyProvider(RegisteredParameterProvider):
            def can_handle(self, param: inspect.Parameter, context: object) -> bool:
                return param.name == "x"

            def resolve(self, param: inspect.Parameter, context: object) -> object:
                return 42

        r.register(MyProvider())

        def fn(x: int) -> None:
            pass

        result = r.resolve_dependencies(fn)
        assert result == {"x": 42}


class TestResolverResolveDependencies:
    """Tests for current_resolver().resolve_dependencies (global resolver)."""

    def test_resolve_dependencies_returns_resolved_dict(
        self, mock_http_request
    ) -> None:
        """current_resolver().resolve_dependencies returns request when only request declared."""

        def fn(request: HttpRequest) -> None:
            pass

        request = mock_http_request()
        result = current_resolver().resolve_dependencies(fn, request=request)
        assert result == {"request": request}

    def test_resolve_dependencies_with_url_kwargs(self) -> None:
        """Resolver passes url_kwargs as keyword args."""

        def fn(pk: int) -> None:
            pass

        result = current_resolver().resolve_dependencies(fn, pk=5)
        assert result == {"pk": 5}

    def test_a_url_kwarg_named_func_is_not_the_callable(self) -> None:
        def fn(func: str) -> None:
            pass

        assert current_resolver().resolve_dependencies(fn, func="deploy") == {
            "func": "deploy"
        }

    def test_resolve_dependencies_with_form(self) -> None:
        """Resolver passes form in context."""

        def fn(form: AForm) -> None:
            pass

        form = AForm()
        result = current_resolver().resolve_dependencies(fn, form=form)
        assert result == {"form": form}

    def test_no_reserved_name_reaches_the_url_kwargs(self) -> None:
        """Every reserved name is taken out of the mapping the providers read."""
        seen: list[dict[str, object]] = []

        def fn(plain=None) -> None:
            return None

        class _Recording(DeferringProvider):
            def can_handle(self, param, context) -> bool:
                seen.append(dict(context.url_kwargs))
                return False

        instance = DependencyResolver()
        instance.prepend_provider(_Recording(None))
        reserved = dict.fromkeys(RESERVED_KEYS, "taken")
        instance.resolve_dependencies(fn, kept="url", **reserved)
        assert seen == [{"kept": "url"}]

    def test_a_reserved_name_outside_the_fixed_pops_is_stripped(
        self, monkeypatch
    ) -> None:
        """A reserved name the code does not pop by hand is taken out all the same."""
        seen: list[dict[str, object]] = []

        def fn(plain=None) -> None:
            return None

        class _Recording(DeferringProvider):
            def can_handle(self, param, context) -> bool:
                seen.append(dict(context.url_kwargs))
                return False

        module = sys.modules["next.deps.resolver"]
        monkeypatch.setattr(module, "_UNCLAIMED_RESERVED", ("extra",))
        instance = DependencyResolver()
        instance.prepend_provider(_Recording(None))
        instance.resolve_dependencies(fn, kept="url", extra="taken")
        assert seen == [{"kept": "url"}]

    def test_the_hand_written_pops_stay_in_step_with_the_reserved_names(self) -> None:
        """The spelled-out pops and the loop together cover `RESERVED_KEYS` exactly."""
        assert _CLAIMED_RESERVED | frozenset(_UNCLAIMED_RESERVED) == RESERVED_KEYS

    def test_a_cache_of_another_type_starts_a_private_one(self) -> None:
        """A `_cache` that is neither a dict nor a cache leaves the resolve untouched."""

        def fn(theme: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        instance.register_dependency("theme", lambda: "dark")
        assert instance.resolve_dependencies(fn, _cache="stray") == {"theme": "dark"}

    @pytest.mark.parametrize("shared", [dict, DependencyCache], ids=["dict", "cache"])
    def test_a_shared_cache_is_read_and_written(self, shared) -> None:
        """Both cache shapes a caller may hand over carry values across resolves."""

        def fn(theme: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        calls: list[int] = []

        def theme() -> str:
            calls.append(1)
            return "dark"

        instance.register_dependency("theme", theme)
        cache = shared()
        assert instance.resolve_dependencies(fn, _cache=cache) == {"theme": "dark"}
        assert instance.resolve_dependencies(fn, _cache=cache) == {"theme": "dark"}
        assert calls == [1]


class TestResolveWithTemplateContext:
    """DependencyResolver.resolve_with_template_context."""

    def test_explicit_request_wins_over_template_context(
        self, mock_http_request
    ) -> None:
        """Explicit request= wins over template_context['request']."""
        req_real = mock_http_request()
        req_wrong = mock_http_request()

        def fn(request: HttpRequest) -> None:
            pass

        r = DependencyResolver()
        result = r.resolve_with_template_context(
            fn,
            request=req_real,
            template_context={"request": req_wrong},
            _cache={},
            _stack=[],
        )
        assert result["request"] is req_real

    def test_form_taken_from_template_context(self) -> None:
        """Form instance is taken from template_context['form']."""
        form = AForm()

        def fn(form: AForm) -> None:
            pass

        r = DependencyResolver()
        result = r.resolve_with_template_context(
            fn, request=None, template_context={"form": form}, _cache={}, _stack=[]
        )
        assert result["form"] is form

    def test_uses_dependency_cache_instance_when_passed(self) -> None:
        """A DependencyCache passed as _cache is used and stores into its backing."""
        r = DependencyResolver()

        def provide() -> str:
            return "cached"

        r.register_dependency("d", provide)

        def fn(x: str = Depends("d")) -> None:
            pass

        backing: dict[str, object] = {}
        dc = DependencyCache(backing_dict=backing)
        r.resolve_with_template_context(
            fn, request=None, template_context={}, _cache=dc
        )
        assert backing["d"] == "cached"

    def test_creates_new_cache_when_cache_arg_none(self) -> None:
        """When _cache is None, a fresh DependencyCache is created."""

        def fn(x: str) -> None:
            pass

        r = DependencyResolver()
        result = r.resolve_with_template_context(
            fn, request=None, template_context={"x": "hi"}, _cache=None
        )
        assert result == {"x": "hi"}

    def test_uses_dict_cache_as_backing_store(self) -> None:
        r = DependencyResolver()
        r.register_dependency("d", lambda: "cached")

        def fn(x: str = Depends("d")) -> None:
            pass

        backing: dict[str, object] = {}
        assert r.resolve_with_template_context(fn, _cache=backing) == {"x": "cached"}
        assert backing == {"d": "cached"}

    @pytest.mark.parametrize(
        ("template_context", "expected_form", "expected_value"),
        [
            (None, None, "unset"),
            ({}, None, "unset"),
            ({"probe_key": "hi"}, None, "hi"),
            ({"form": "f", "probe_key": 1}, "f", 1),
            (dict(_RESERVED_TEMPLATE_CONTEXT), "ctx-form", "hi"),
        ],
        ids=["none", "empty", "one_key", "form", "reserved_keys"],
    )
    def test_context_data_matrix(
        self, template_context, expected_form, expected_value
    ) -> None:
        """The template context travels uncopied and the form is lifted out of it."""
        probe = DeferringProvider(None)
        r = DependencyResolver()
        r.prepend_provider(probe)

        result = r.resolve_with_template_context(
            _takes_probe_key, template_context=template_context
        )

        assert result == {"probe_key": expected_value}
        (context,) = probe.contexts
        assert context.context_data == (template_context or {})
        assert context.form == expected_form
        assert context.request is None
        assert context.url_kwargs == {}
        if template_context:
            assert context.context_data is template_context

    def test_a_reserved_key_stays_invisible_to_the_name_provider(self) -> None:
        def takes_reserved(cleaned_data: object = "unset") -> object:
            return cleaned_data

        result = DependencyResolver().resolve_with_template_context(
            takes_reserved, template_context={"cleaned_data": {"a": 1}}
        )
        assert result == {"cleaned_data": "unset"}


class TestDependencyCycleError:
    """Tests for circular dependency detection."""

    def test_self_cycle_raises(self) -> None:
        """When a dependency needs itself (a -> a), DependencyCycleError is raised."""

        def get_a(a: str = Depends("a")) -> str:
            return f"a-{a}"

        def top(a: str = Depends("a")) -> str:
            return a

        r = DependencyResolver()
        r.register_dependency("a", get_a)
        cache: dict = {}
        stack: list[str] = []
        with pytest.raises(DependencyCycleError) as exc_info:
            r.resolve_dependencies(top, request=None, _cache=cache, _stack=stack)
        cycle = exc_info.value.cycle
        assert "a" in cycle
        assert "Circular dependency" in str(exc_info.value)

    def test_resolve_callable_dependency_raises_when_name_not_registered(self) -> None:
        """Outside a resolve the message names the dependency alone."""
        ctx = _ctx()
        with pytest.raises(UnknownDependencyError) as exc_info:
            DependencyResolver().resolve_callable_dependency("nonexistent", ctx)
        assert exc_info.value.param_name is None
        assert str(exc_info.value) == (
            'Depends("nonexistent") names a dependency nothing registered. '
            'Register it with current_resolver().dependency("nonexistent") or fix the name.'
        )

    def test_resolve_callable_dependency_raises_when_cache_has_in_progress(
        self,
    ) -> None:
        """A name _IN_PROGRESS in the cache but off the stack is a cycle."""
        r = DependencyResolver()
        r.register_dependency("a", lambda: None)
        cache = {"a": _IN_PROGRESS_SENTINEL}
        stack = []
        ctx = _ctx(cache=cache, stack=stack)
        with pytest.raises(DependencyCycleError) as exc_info:
            r.resolve_callable_dependency("a", ctx)
        assert exc_info.value.cycle == ["a"]

    def test_cycle_a_depends_on_b_b_depends_on_a_raises(self) -> None:
        """When A needs B and B needs A, DependencyCycleError is raised."""

        def get_a(b: str = Depends("b")) -> str:
            return f"a-{b}"

        def get_b(a: str = Depends("a")) -> str:
            return f"b-{a}"

        def top(a: str = Depends("a")) -> str:
            return a

        r = DependencyResolver()
        r.register_dependency("a", get_a)
        r.register_dependency("b", get_b)
        cache: dict = {}
        stack: list = []
        with pytest.raises(DependencyCycleError) as exc_info:
            r.resolve_dependencies(top, request=None, _cache=cache, _stack=stack)
        cycle = exc_info.value.cycle
        assert "a" in cycle
        assert "b" in cycle
        assert "Circular dependency" in str(exc_info.value)

    def test_seeded_empty_stack_reports_the_full_path(self) -> None:
        """A nested resolve sharing the dispatcher's empty stack sees every name."""
        r = DependencyResolver()
        cache = DependencyCache()
        stack: list[str] = []

        def hook(b: str = Depends("b")) -> str:
            return b

        def get_a() -> str:
            return str(r.resolve_dependencies(hook, _cache=cache, _stack=stack))

        def get_b(a: str = Depends("a")) -> str:
            return a

        def top(a: str = Depends("a")) -> str:
            return a

        r.register_dependency("a", get_a)
        r.register_dependency("b", get_b)
        with pytest.raises(DependencyCycleError) as exc_info:
            r.resolve_dependencies(top, _cache=cache, _stack=stack)
        assert exc_info.value.cycle == ["a", "b", "a"]

    def test_template_resolve_keeps_the_seeded_empty_stack(self) -> None:
        """The component path pushes onto the stack it was handed, even an empty one."""
        r = DependencyResolver()
        stack: list[str] = []
        seen: list[list[str]] = []

        def get_a() -> str:
            seen.append(list(stack))
            return "a"

        def top(a: str = Depends("a")) -> str:
            return a

        r.register_dependency("a", get_a)
        r.resolve_with_template_context(top, _stack=stack)
        assert seen == [["a"]]


class TestCachedAcceptsVarKeyword:
    """`cached_accepts_var_keyword` memoises the `**kwargs` answer per callable."""

    def test_true_for_var_keyword(self) -> None:
        def fn(**kwargs) -> None:
            return None

        assert cached_accepts_var_keyword(fn) is True

    def test_false_without_var_keyword(self) -> None:
        def fn(a: int, *args) -> int:
            return a

        assert cached_accepts_var_keyword(fn) is False

    def test_second_call_reuses_the_memo(self) -> None:
        def fn(**kwargs) -> None:
            return None

        key = introspect_key(fn)
        try:
            assert cached_accepts_var_keyword(fn) is True
            # A poisoned memo entry proves the second call never re-inspects.
            _var_keyword_cache[key] = False
            assert cached_accepts_var_keyword(fn) is False
        finally:
            _var_keyword_cache.pop(key)

    def test_bound_method_keys_by_function(self) -> None:
        class Holder:
            def method(self, **kwargs) -> None:
                return None

        holder = Holder()
        key = introspect_key(holder.method)
        try:
            assert cached_accepts_var_keyword(holder.method) is True
            assert key in _var_keyword_cache
        finally:
            _var_keyword_cache.pop(key)


class TestDependencyResolverProvides:
    """`provides` answers from the same plan `resolve` replays."""

    def test_terminal_answers_true_without_a_context_check(self) -> None:
        def fn(theme: str = Depends("theme")) -> None:
            return None

        param = inspect.signature(fn).parameters["theme"]
        assert DependencyResolver().provides(fn, param, make_resolution_context())

    def test_candidates_answer_from_the_context(self) -> None:
        def fn(theme: WSGIRequest | None = None) -> None:
            return None

        instance = DependencyResolver()
        param = inspect.signature(fn).parameters["theme"]
        assert instance.provides(fn, param, make_resolution_context()) is False
        with_request = make_resolution_context(request=RequestFactory().get("/"))
        assert instance.provides(fn, param, with_request) is True

    def test_unclaimed_parameter_answers_false(self) -> None:
        def fn(entries) -> None:
            return None

        param = inspect.signature(fn).parameters["entries"]
        context = make_resolution_context()
        assert DependencyResolver().provides(fn, param, context) is False

    def test_parameter_outside_the_plan_answers_false(self) -> None:
        def fn(self, *args, value: int = 1) -> None:
            return None

        instance = DependencyResolver()
        skipped = inspect.signature(fn).parameters["args"]
        assert instance.provides(fn, skipped, make_resolution_context()) is False
        foreign = inspect_parameter("nowhere")
        assert instance.provides(fn, foreign, make_resolution_context()) is False

    def test_candidates_are_asked_about_the_parameter(self) -> None:
        def fn(plain) -> None:
            return None

        instance = DependencyResolver()
        stub = DeferringProvider("plain")
        instance.prepend_provider(stub)
        param = inspect.signature(fn).parameters["plain"]
        assert instance.provides(fn, param, make_resolution_context()) is True
        assert stub.seen == ["plain"]

    def test_candidates_see_the_resolved_annotation(self, mock_http_request) -> None:
        def by_stub(user_id: "int") -> None:
            return None

        def by_request(request: "HttpRequest") -> None:
            return None

        instance = DependencyResolver()
        stub = DeferringProvider("user_id")
        instance.prepend_provider(stub)
        seen: list[object] = []

        def can_handle(param, context, original=stub.can_handle) -> bool:
            seen.append(param.annotation)
            return original(param, context)

        stub.can_handle = can_handle
        param = inspect.signature(by_stub).parameters["user_id"]
        assert instance.provides(by_stub, param, make_resolution_context()) is True
        assert seen == [int]
        param = inspect.signature(by_request).parameters["request"]
        assert param.annotation == "HttpRequest"
        context = make_resolution_context(request=mock_http_request())
        assert instance.provides(by_request, param, context) is True


class TestBoundedCaches:
    """Every per-callable memo evicts its oldest entry past the bound."""

    @pytest.fixture()
    def _tiny_memos(self, monkeypatch) -> None:
        for name in ("_signature_cache", "_type_hints_cache", "_var_keyword_cache"):
            monkeypatch.setattr(_introspect_module, name, BoundedCache(1))

    @pytest.mark.usefixtures("_tiny_memos")
    def test_introspection_memos_drop_the_oldest_entry(self) -> None:
        def first(a: int = 0) -> None:
            return None

        def second(b: int = 0) -> None:
            return None

        cached_signature(first)
        cached_type_hints(first)
        cached_accepts_var_keyword(first)
        cached_signature(second)
        cached_type_hints(second)
        cached_accepts_var_keyword(second)
        for name in ("_signature_cache", "_type_hints_cache", "_var_keyword_cache"):
            memo = getattr(_introspect_module, name)
            assert introspect_key(first) not in memo
            assert introspect_key(second) in memo

    def test_plan_cache_drops_the_oldest_entry(self) -> None:
        def first(a: int = 0) -> None:
            return None

        def second(b: int = 0) -> None:
            return None

        instance = _minimal_resolver()
        instance._plan_cache = BoundedCache(1)
        instance.resolve_dependencies(first)
        instance.resolve_dependencies(second)
        assert list(instance._plan_cache) == [introspect_key(second)]
        assert instance.resolve_dependencies(first) == {"a": 0}
        assert list(instance._plan_cache) == [introspect_key(first)]


class _HooklessProvider:
    """Provider that implements the two resolve-time methods and no static hook."""

    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        return False

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        return None


class _Point(NamedTuple):
    """Class whose parameters live on the generated `__new__`, not on `__init__`."""

    x: int


class _ClashingCallable:
    """Callable object whose class body annotates a name its `__call__` takes."""

    request: str = ""

    def __call__(self, request: HttpRequest) -> object:
        return request


@dataclass
class _UnhashableValue:
    """Unhashable object that is no callable either, so it has no signature."""

    tag: str = "x"


class _CatchUpLock:
    """Lock that lets the registry catch up in the moment before it is granted.

    Stands in for the resync another thread finished while this one waited.
    """

    def __init__(self, owner: DependencyResolver) -> None:
        self._owner = owner
        self._inner = threading.RLock()

    def __enter__(self) -> None:
        self._inner.acquire()
        self._owner._registry_seen = provider_registry.version

    def __exit__(self, *exc_info: object) -> None:
        self._inner.release()


class _MutatingProvider:
    """Provider that adds another one the first time the compiler asks it."""

    def __init__(self, owner: DependencyResolver) -> None:
        self._owner = owner
        self._fired = False

    def static_can_handle(self, param: inspect.Parameter) -> bool:
        if not self._fired:
            self._fired = True
            self._owner.add_provider(DeferringProvider("nothing"))
        return False

    def can_handle(self, param: inspect.Parameter, context: ResolutionContext) -> bool:
        return False

    def resolve(self, param: inspect.Parameter, context: ResolutionContext) -> object:
        return None


def _deferred_request(incoming=None) -> object:
    return incoming


# A name nothing defines yet, so `get_type_hints` raises until it exists.
_deferred_request.__annotations__["incoming"] = "_LateRequest"


def _broken_annotation(value=1) -> object:
    return value


# A forward reference the parser refuses, which `get_type_hints` raises on.
_broken_annotation.__annotations__["value"] = "int |"


class TestProviderContract:
    """A provider joins a resolver only with the hooks the compiler calls."""

    def test_the_constructor_refuses_a_provider_without_the_hook(self) -> None:
        with pytest.raises(TypeError, match="_HooklessProvider") as exc_info:
            DependencyResolver(_HooklessProvider())
        assert "static_can_handle" in str(exc_info.value)

    @pytest.mark.parametrize("entry", ["add_provider", "prepend_provider"])
    def test_every_other_door_refuses_it_too(self, entry) -> None:
        instance = DependencyResolver()
        with pytest.raises(TypeError, match="_HooklessProvider"):
            getattr(instance, entry)(_HooklessProvider())

    def test_register_refuses_a_class_without_the_hook(self) -> None:
        instance = DependencyResolver()
        with pytest.raises(TypeError, match="_HooklessProvider"):
            instance.register(_HooklessProvider)

    def test_an_auto_registered_provider_is_refused_at_the_resync(self) -> None:
        class Hookless(RegisteredParameterProvider):
            static_can_handle = None

            def can_handle(self, param, context) -> bool:
                return False

            def resolve(self, param, context) -> object:
                return None

        def fn(a: int = 1) -> None:
            return None

        with pytest.raises(TypeError, match="Hookless"):
            DependencyResolver().resolve_dependencies(fn)

    def test_a_compile_resolve_that_is_no_method_is_refused(self) -> None:
        provider = DeferringProvider(None)
        provider.compile_resolve = "not a call"
        with pytest.raises(TypeError, match="DeferringProvider") as exc_info:
            DependencyResolver(provider)
        assert "compile_resolve" in str(exc_info.value)

    def test_a_provider_leaving_the_optional_hook_out_is_adopted(self) -> None:
        instance = DependencyResolver(DeferringProvider(None))
        assert not hasattr(DeferringProvider, "compile_resolve")
        assert instance._tail == [ANY]


class TestUnhashableCallable:
    """A callable no mapping can key still resolves, only without a memo."""

    def test_resolve_compiles_a_plan_without_caching_it(self) -> None:
        instance = DependencyResolver()
        handler = UnhashableHandler()
        assert instance.resolve_dependencies(handler) == {"plain": 3}
        assert not instance._plan_cache

    def test_provides_answers_from_a_fresh_plan(self) -> None:
        instance = DependencyResolver()
        handler = UnhashableHandler()
        param = inspect.signature(handler).parameters["plain"]
        empty = make_resolution_context()
        filled = make_resolution_context(url_kwargs={"plain": 5})
        assert instance.provides(handler, param, empty) is False
        assert instance.provides(handler, param, filled) is True

    def test_an_unreadable_signature_falls_back_to_nothing(self) -> None:
        assert DependencyResolver().resolve_dependencies(_UnhashableValue()) == {}

    def test_the_memo_helpers_inspect_it_afresh(self) -> None:
        handler = UnhashableHandler()
        assert list(cached_signature(handler).parameters) == ["plain"]
        assert cached_type_hints(handler)["plain"] is int
        assert cached_accepts_var_keyword(handler) is False


class TestCallableObjectHints:
    """A callable object is described by its `__call__`, not by its class body."""

    def test_a_class_attribute_does_not_shadow_the_parameter(
        self, mock_http_request
    ) -> None:
        handler = _ClashingCallable()
        request = mock_http_request()
        assert cached_type_hints(handler)["request"] is HttpRequest
        assert DependencyResolver().resolve_dependencies(handler, request=request) == {
            "request": request
        }

    def test_a_class_without_an_init_is_described_by_its_new(self) -> None:
        """A NamedTuple carries its parameters on `__new__`, which signature reads."""
        assert cached_type_hints(_Point)["x"] is int
        assert DependencyResolver().resolve_dependencies(_Point, x="7") == {"x": 7}


class TestUnknownDependencyErrorCopying:
    """The error carries every argument its own `__init__` requires."""

    def test_a_copy_round_trips(self) -> None:
        error = UnknownDependencyError("theme", "value", registered=("them",))
        clone = copy.copy(error)
        assert clone.args == ("theme", "value")
        assert (clone.name, clone.param_name) == ("theme", "value")


class TestMemoOrder:
    """Every memo evicts in insertion order, so a hit writes nothing."""

    def test_a_hit_leaves_the_introspection_entries_in_place(self) -> None:
        def first(a: int = 0) -> None:
            return None

        def second(b: int = 0) -> None:
            return None

        for memo, read in (
            (_signature_cache, cached_signature),
            (_type_hints_cache, cached_type_hints),
            (_var_keyword_cache, cached_accepts_var_keyword),
        ):
            memo.clear()
            read(first)
            read(second)
            read(first)
            assert list(memo) == [introspect_key(first), introspect_key(second)]

    def test_a_hit_leaves_the_plans_in_place(self) -> None:
        def first(a: int = 0) -> None:
            return None

        def second(b: int = 0) -> None:
            return None

        instance = _minimal_resolver()
        instance.resolve_dependencies(first)
        instance.resolve_dependencies(second)
        instance.resolve_dependencies(first)
        assert list(instance._plan_cache) == [
            introspect_key(first),
            introspect_key(second),
        ]


DEFERRED_REQUEST_SOURCE = """
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.http import HttpRequest


def view(request: HttpRequest, count: int = 0) -> int:
    return count
"""


class TestProvisionalPlan:
    """Hints that do not resolve leave the plan out of the cache."""

    def test_a_deferred_hint_never_defined_resolves_on_the_raw_annotations(
        self, resolver_class, tmp_path, mock_http_request
    ) -> None:
        module = deferred_module(tmp_path / "deferred.py", DEFERRED_REQUEST_SOURCE)
        request = mock_http_request()
        assert resolver_class().resolve_dependencies(module.view, request=request) == {
            "request": request,
            "count": 0,
        }

    def test_a_deferred_hint_never_defined_leaves_the_async_plan_provisional(
        self, tmp_path
    ) -> None:
        module = deferred_module(tmp_path / "deferred.py", DEFERRED_REQUEST_SOURCE)
        instance = DependencyResolver()
        instance._aplan_for(module.view)
        assert introspect_key(module.view) not in instance._aplan_cache

    def test_a_plan_built_on_raw_annotations_is_recompiled(
        self, caplog, mock_http_request
    ) -> None:
        instance = DependencyResolver()
        request = mock_http_request()
        with caplog.at_level(logging.DEBUG, logger="next.deps.resolver"):
            assert instance.resolve_dependencies(
                _deferred_request, request=request
            ) == {"incoming": None}
        assert introspect_key(_deferred_request) not in instance._plan_cache
        assert "did not resolve" in caplog.text

        globals()["_LateRequest"] = HttpRequest
        try:
            resolved = instance.resolve_dependencies(_deferred_request, request=request)
        finally:
            del globals()["_LateRequest"]
        assert resolved == {"incoming": request}
        assert introspect_key(_deferred_request) in instance._plan_cache

    def test_an_annotation_the_parser_refuses_is_survived(self) -> None:
        instance = DependencyResolver()
        assert instance.resolve_dependencies(_broken_annotation) == {"value": 1}
        assert introspect_key(_broken_annotation) not in instance._plan_cache


class TestPlanVersionStamp:
    """A plan carries the providers version the compile started from."""

    def test_a_change_during_the_compile_stamps_the_plan_stale(self) -> None:
        def fn(a: int = 1) -> None:
            return None

        instance = DependencyResolver()
        instance.prepend_provider(_MutatingProvider(instance))
        instance.resolve_dependencies(fn)
        stamped, _plan = instance._plan_cache[introspect_key(fn)]
        assert stamped < instance._providers_version


class TestResolverVersion:
    """The version moves on any change of the providers or a binding, never else."""

    def test_two_resolvers_never_share_a_version(self) -> None:
        assert _minimal_resolver().version != _minimal_resolver().version

    def test_a_read_leaves_the_version(self) -> None:
        r = _minimal_resolver()
        held = r.version
        r.register_dependency("thing", lambda: 1)
        moved = r.version
        r.resolve_dependencies(lambda thing=Depends("thing"): thing)
        r.remove_provider(HttpRequestProvider())
        r.unregister_dependency("thing")
        r.get_dependency("thing")
        assert held != moved
        assert r.version not in {held, moved}
        assert r.version == r.version

    @pytest.mark.parametrize(
        "change",
        [
            lambda r: r.add_provider(HttpRequestProvider()),
            lambda r: r.prepend_provider(HttpRequestProvider()),
            lambda r: r.remove_provider(r.providers[0]),
            lambda r: r.register_dependency("thing", lambda: 1),
            lambda r: r.unregister_dependency("thing"),
        ],
        ids=["add", "prepend", "remove", "bind", "unbind"],
    )
    def test_a_change_moves_the_version(self, change) -> None:
        r = _minimal_resolver()
        held = r.version
        change(r)
        assert r.version != held

    def test_a_registry_move_moves_the_version_of_an_auto_resolver(self) -> None:
        r = DependencyResolver()
        held = r.version
        provider_registry.replace(list(provider_registry))
        assert r.version != held


class TestSyncLocking:
    """The resync holds a lock, so two threads never build the auto list twice."""

    def test_a_resync_finished_while_waiting_for_the_lock_is_not_repeated(self) -> None:
        instance = DependencyResolver()
        instance._lock = _CatchUpLock(instance)
        instance._sync_providers()
        assert instance._auto == []
        assert instance._providers_version == 0

    def test_two_threads_leave_one_auto_list(self) -> None:
        instance = DependencyResolver()
        barrier = threading.Barrier(2)

        def sync() -> None:
            barrier.wait()
            instance._sync_providers()

        threads = [threading.Thread(target=sync) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(instance._auto) == len(list(provider_registry))
        assert len(instance._providers) == len(instance._auto)


class TestForgetDepCaches:
    """A router reload drops every memo keyed by a callable."""

    def test_every_memo_is_emptied(self) -> None:
        def fn(a: int = 1) -> None:
            return None

        current_resolver().resolve_dependencies(fn)
        cached_accepts_var_keyword(fn)
        assert _signature_cache
        assert _type_hints_cache
        assert _var_keyword_cache
        assert current_resolver()._plan_cache

        forget_dep_caches()

        assert not _signature_cache
        assert not _type_hints_cache
        assert not _var_keyword_cache
        assert not current_resolver()._plan_cache

    def test_the_leaf_dependencies_are_emptied(self) -> None:
        def fn(theme: str = Depends("theme")) -> None:
            return None

        with bound_dependency("theme", lambda: "dark"):
            current_resolver().resolve_dependencies(fn)
            assert current_resolver()._leaf_dependencies == {"theme": ANY}
            forget_dep_caches()
            assert not current_resolver()._leaf_dependencies


class TestLeafDependencies:
    """A dependency with nothing to inject is called without a nested replay."""

    def test_a_leaf_is_noted_once_and_called_straight_after(self) -> None:
        calls: list[int] = []

        def theme() -> str:
            calls.append(1)
            return "dark"

        def fn(theme: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        instance.register_dependency("theme", theme)
        assert instance.resolve_dependencies(fn) == {"theme": "dark"}
        assert instance._leaf_dependencies == {"theme": theme}
        assert instance.resolve_dependencies(fn) == {"theme": "dark"}
        assert calls == [1, 1]

    def test_a_leaf_is_memoised_within_one_resolution(self) -> None:
        calls: list[int] = []

        def theme() -> str:
            calls.append(1)
            return "dark"

        def fn(one: str = Depends("theme"), two: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        instance.register_dependency("theme", theme)
        instance.resolve_dependencies(fn)
        assert instance.resolve_dependencies(fn) == {"one": "dark", "two": "dark"}
        assert calls == [1, 1]

    def test_a_dependency_with_parameters_keeps_the_nested_replay(self) -> None:
        def theme(pk: int = 0) -> str:
            return f"dark-{pk}"

        def fn(theme: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        instance.register_dependency("theme", theme)
        assert instance.resolve_dependencies(fn, pk=7) == {"theme": "dark-7"}
        assert instance._leaf_dependencies == {}
        assert instance.resolve_dependencies(fn, pk=8) == {"theme": "dark-8"}

    def test_a_rebound_name_is_looked_at_afresh(self) -> None:
        def fn(theme: str = Depends("theme")) -> None:
            return None

        instance = DependencyResolver()
        instance.register_dependency("theme", lambda: "dark")
        assert instance.resolve_dependencies(fn) == {"theme": "dark"}

        def themed(pk: int = 0) -> str:
            return f"light-{pk}"

        instance.register_dependency("theme", themed)
        assert instance.resolve_dependencies(fn, pk=3) == {"theme": "light-3"}
        assert instance._leaf_dependencies == {}


async def _async_render(request: HttpRequest) -> str:
    return "ok"


def _sync_render(request: HttpRequest) -> str:
    return "ok"


class TestAsyncRefusal:
    """An async callable is refused once per compiled plan, never per call."""

    def test_resolving_an_async_callable_raises(self) -> None:
        instance = _minimal_resolver()
        with pytest.raises(AsyncCallableError, match="_async_render"):
            instance.resolve_dependencies(_async_render)
        assert introspect_key(_async_render) not in instance._plan_cache

    def test_a_second_resolve_reuses_the_cached_plan(self) -> None:
        instance = _minimal_resolver()
        key = introspect_key(_sync_render)
        instance.resolve_dependencies(_sync_render)
        cached = instance._plan_cache.get(key)
        assert cached is not None
        instance.resolve_dependencies(_sync_render)
        assert instance._plan_cache.get(key) is cached

    def test_an_async_dependency_is_bridged_rather_than_refused(self) -> None:
        instance = _minimal_resolver()
        instance.register_dependency("feed", _async_render)
        assert instance.get_dependency("feed") is _async_render
        assert "feed" not in instance._dependency_callables

        def reader(feed: str = Depends("feed")) -> str:
            return feed

        instance.add_provider(DependsProvider(instance))
        assert instance.resolve_dependencies(reader) == {"feed": "ok"}
