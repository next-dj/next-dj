import functools
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from asgiref.sync import async_to_sync

from next.errors import AsyncCallableError
from next.introspect import (
    ModuleLoad,
    callable_name,
    current_load,
    declared_file,
    defining_file,
    is_async_callable,
    is_coroutine_callable,
    loading,
    refuse_async,
    registering_file,
    signature_of,
)
from next.pages.loaders import _load_python_module
from tests.support import attribution, unwrapped_decorator, wraps_decorator
from tests.support.deps import deferred_module


class TestDefiningFile:
    """``defining_file`` unwraps decorators and partials to the declaring file."""

    def test_plain_function_returns_its_own_file(self) -> None:
        """A function declared here is attributed to this test module."""

        def handler() -> None:
            pass

        assert defining_file(handler) == Path(__file__)

    def test_function_wrapped_with_functools_wraps_returns_user_file(self) -> None:
        """A wrapper built with ``functools.wraps`` is unwrapped to the user file."""

        @wraps_decorator
        def handler() -> None:
            pass

        assert defining_file(handler) == Path(__file__)

    def test_function_wrapped_without_functools_wraps_returns_wrapper_file(
        self,
    ) -> None:
        """Without ``functools.wraps`` the wrapper's own file wins."""

        @unwrapped_decorator
        def handler() -> None:
            pass

        assert defining_file(handler) == Path(attribution.__file__)

    def test_class_returns_the_file_it_was_declared_in(self) -> None:
        """A class is attributed to the file declaring it."""

        class Marker:
            pass

        assert defining_file(Marker) == Path(__file__)

    def test_partial_returns_the_file_of_the_wrapped_function(self) -> None:
        """A ``functools.partial`` is attributed to the function it binds."""

        def handler(value: int) -> int:
            return value

        assert defining_file(functools.partial(handler, 1)) == Path(__file__)

    def test_nested_partial_unwraps_to_the_innermost_function(self) -> None:
        """Stacked partials resolve through to the declaring file."""

        def handler(first: int, second: int) -> int:
            return first + second

        stacked = functools.partial(functools.partial(handler, 1), 2)
        assert defining_file(stacked) == Path(__file__)

    def test_partial_of_a_builtin_raises_type_error(self) -> None:
        """A partial binding a builtin has no declaring file either."""
        with pytest.raises(TypeError, match=r"could not determine the file where"):
            defining_file(functools.partial(len))

    def test_callable_instance_returns_the_file_of_its_class(self) -> None:
        """An instance with ``__call__`` is attributed through that method."""

        class Handler:
            def __call__(self) -> None:
                pass

        assert defining_file(Handler()) == Path(__file__)

    def test_callable_without_code_object_raises_type_error(self) -> None:
        """A builtin has no ``__code__`` and raises ``TypeError``."""
        with pytest.raises(TypeError, match=r"could not determine the file where"):
            defining_file(len)

    def test_non_callable_object_raises_type_error_naming_the_object(self) -> None:
        """A non-callable value raises ``TypeError`` naming the value."""
        with pytest.raises(TypeError, match=r"'not a callable'"):
            defining_file("not a callable")

    def test_wrapper_loop_falls_back_to_the_outer_function(self, tmp_path) -> None:
        """A ``__wrapped__`` cycle answers with the file of the outer wrapper."""
        module_file = tmp_path / "page.py"
        module_file.write_text("def inner() -> None:\n    pass\n")
        module = _load_python_module(module_file)

        def outer() -> None:
            pass

        outer.__wrapped__ = module.inner
        module.inner.__wrapped__ = outer

        assert defining_file(outer) == Path(__file__)

    @pytest.mark.parametrize("member", ["__call__", "__init__"], ids=["call", "init"])
    def test_class_without_a_registered_module_reads_its_own_body(
        self, tmp_path, member
    ) -> None:
        """A class the loader execs without sys.modules answers through its body."""
        module_file = tmp_path / "page.py"
        module_file.write_text(
            f"class Declared:\n    def {member}(self) -> None:\n        pass\n"
        )
        module = _load_python_module(module_file)

        assert defining_file(module.Declared) == module_file

    def test_class_without_a_module_or_body_raises_type_error(self, tmp_path) -> None:
        """A body-less class outside sys.modules names no file at all."""
        module_file = tmp_path / "page.py"
        module_file.write_text("class Declared:\n    marker = 1\n")
        module = _load_python_module(module_file)

        with pytest.raises(TypeError, match=r"could not determine the file where"):
            defining_file(module.Declared)


class TestRegistrationSite:
    """A decorator factory learns the file calling it and the file declaring `func`."""

    def test_registering_file_skips_the_factory_frame(self, tmp_path: Path) -> None:
        factory_file = tmp_path / "factory.py"
        factory_file.write_text("def factory(read):\n    return read()\n")
        module = _load_python_module(factory_file)
        assert module is not None
        assert module.factory(registering_file) == Path(__file__)

    def test_a_callable_declared_where_it_registers_notes_nothing(self) -> None:
        notes: list[tuple[object, ...]] = []

        def handler() -> None:
            pass

        declared = declared_file(handler, Path(__file__), lambda *n: notes.append(n))
        assert declared == Path(__file__)
        assert notes == []

    def test_a_callable_declared_elsewhere_is_noted(self, tmp_path: Path) -> None:
        notes: list[tuple[object, ...]] = []
        running = tmp_path / "page.py"

        def handler() -> None:
            pass

        declared = declared_file(handler, running, lambda *n: notes.append(n))
        assert declared == Path(__file__)
        assert notes == [(running, Path(__file__), handler)]


class TestCallableName:
    """``callable_name`` names a callable through a partial or a bound instance."""

    def test_function_keeps_its_own_name(self) -> None:
        """A plain function reports ``__name__``."""

        def handler() -> None:
            pass

        assert callable_name(handler) == "handler"

    def test_partial_reports_the_wrapped_function(self) -> None:
        """A partial has no ``__name__``, so the bound function names it."""

        def handler(value: int) -> int:
            return value

        stacked = functools.partial(functools.partial(handler, 1))
        assert callable_name(stacked) == "handler"

    def test_callable_instance_reports_its_class(self) -> None:
        """An instance with ``__call__`` reports the class name."""

        class Handler:
            def __call__(self) -> None:
                pass

        assert callable_name(Handler()) == "Handler"


def _sync_view() -> str:
    return "ok"


async def _async_view() -> str:
    return "ok"


async def _async_stream():
    yield "ok"


class _AsyncCallable:
    async def __call__(self) -> str:
        return "ok"


class _AsyncStreamCall:
    async def __call__(self) -> AsyncIterator[str]:
        yield "ok"


class _SyncCallable:
    def __call__(self) -> str:
        return "ok"


class _AsyncMethods:
    async def on_valid(self) -> str:
        return "ok"


class _AsyncDescriptor:
    def __get__(self, obj: object, owner: type | None = None) -> object:
        return self

    async def __call__(self) -> str:
        return "ok"


class _StaticAsyncCall:
    __call__ = staticmethod(_async_view)


class _WrappedCycle:
    def __init__(self) -> None:
        self.__wrapped__ = self

    def __call__(self) -> str:
        return "ok"


class TestIsAsyncCallable:
    """``is_async_callable`` sees through partials, wrappers and callable instances."""

    @pytest.mark.parametrize(
        "func",
        [
            pytest.param(_async_view, id="async-function"),
            pytest.param(_async_stream, id="async-generator"),
            pytest.param(functools.partial(_async_view), id="partial"),
            pytest.param(wraps_decorator(_async_view), id="wraps-decorator"),
            pytest.param(_AsyncCallable(), id="async-call-instance"),
            pytest.param(_AsyncMethods().on_valid, id="bound-method"),
            pytest.param(_AsyncDescriptor(), id="descriptor-instance"),
            pytest.param(_StaticAsyncCall(), id="staticmethod-call"),
        ],
    )
    def test_async_callables_are_detected(self, func: object) -> None:
        assert is_async_callable(func)

    @pytest.mark.parametrize(
        "func",
        [
            pytest.param(_sync_view, id="sync-function"),
            pytest.param(_SyncCallable(), id="sync-call-instance"),
            pytest.param(_AsyncCallable, id="class"),
            pytest.param(async_to_sync(_async_view), id="async-to-sync"),
            pytest.param(_WrappedCycle(), id="wrapped-cycle"),
            pytest.param(len, id="builtin"),
        ],
    )
    def test_sync_callables_pass(self, func: object) -> None:
        assert not is_async_callable(func)
        assert not is_coroutine_callable(func)


class TestIsCoroutineCallable:
    """``is_coroutine_callable`` answers for an awaitable call, not an iterated one."""

    @pytest.mark.parametrize(
        "func",
        [
            pytest.param(_async_view, id="async-function"),
            pytest.param(functools.partial(_async_view), id="partial"),
            pytest.param(wraps_decorator(_async_view), id="wraps-decorator"),
            pytest.param(_AsyncCallable(), id="async-call-instance"),
        ],
    )
    def test_coroutine_callables_are_detected(self, func: object) -> None:
        assert is_coroutine_callable(func)

    @pytest.mark.parametrize(
        "func",
        [
            pytest.param(_async_stream, id="async-generator"),
            pytest.param(functools.partial(_async_stream), id="partial"),
            pytest.param(wraps_decorator(_async_stream), id="wraps-decorator"),
            pytest.param(_AsyncStreamCall(), id="async-generator-call-instance"),
        ],
    )
    def test_async_generators_are_async_but_no_coroutine(self, func: object) -> None:
        assert is_async_callable(func)
        assert not is_coroutine_callable(func)


class TestRefuseAsync:
    """``refuse_async`` names the role, the callable and its file."""

    def test_sync_callable_passes(self) -> None:
        refuse_async(_sync_view, "page.py render")

    def test_async_generator_raises_naming_the_kind(self) -> None:
        with pytest.raises(
            AsyncCallableError, match=r'The page\.py render "_async_stream"'
        ) as caught:
            refuse_async(_async_stream, "page.py render")
        assert caught.value.generator is True
        assert '"_async_stream"' in str(caught.value)
        assert ") is an async generator, which its call cannot take." in str(
            caught.value
        )

    def test_async_callable_raises_naming_role_and_file(self) -> None:
        with pytest.raises(AsyncCallableError) as caught:
            refuse_async(_async_view, "page.py render")

        message = str(caught.value)
        assert message.startswith('The page.py render "_async_view"')
        assert __file__ in message
        assert "may be 'async def' and return its value, but never an async" in message
        assert "An action handler, a form hook and a form factory are plain" in message
        assert caught.value.role == "page.py render"
        assert caught.value.generator is False
        assert ") is an 'async def' function, which its call cannot take." in message


class TestLoading:
    """`loading` names the file a loader executes, with the work its end settles."""

    def test_no_load_is_under_way_outside_a_block(self) -> None:
        assert current_load() is None

    def test_the_innermost_load_answers_and_the_outer_one_returns(
        self, tmp_path
    ) -> None:
        page, card = tmp_path / "page.py", tmp_path / "component.py"

        with loading(page, "page_module") as outer:
            with loading(card, "component_module") as inner:
                assert current_load() is inner
            assert current_load() is outer

        assert (outer.file, outer.module_name) == (page, "page_module")
        assert current_load() is None

    @pytest.mark.parametrize(
        ("obj", "declares"),
        [
            pytest.param(_SyncCallable, True, id="class"),
            pytest.param(_SyncCallable(), True, id="instance"),
            pytest.param(functools.partial(_SyncCallable()), True, id="partial"),
            pytest.param(wraps_decorator, False, id="imported"),
            pytest.param(functools.partial(len), False, id="partial-of-a-builtin"),
        ],
    )
    def test_a_load_declares_what_its_module_holds(
        self, tmp_path, obj: object, *, declares: bool
    ) -> None:
        assert ModuleLoad(tmp_path / "page.py", __name__).declares(obj) is declares

    def test_a_load_on_another_thread_is_not_seen(self, tmp_path) -> None:
        entered, read = threading.Event(), threading.Event()
        seen: list[object] = []

        def other() -> None:
            entered.wait()
            seen.append(current_load())
            read.set()

        thread = threading.Thread(target=other)
        thread.start()
        with loading(tmp_path / "page.py", "page_module") as load:
            entered.set()
            read.wait()
            assert current_load() is load
        thread.join()

        assert seen == [None]

    def test_deferred_work_runs_at_the_end_in_the_order_deferred(
        self, tmp_path
    ) -> None:
        ran: list[str] = []

        with loading(tmp_path / "page.py", "page_module") as load:
            load.defer("first", lambda: ran.append("first"))
            load.defer("second", lambda: ran.append("second"))
            assert ran == []

        assert ran == ["first", "second"]

    def test_work_settled_early_runs_once(self, tmp_path) -> None:
        ran: list[str] = []

        with loading(tmp_path / "page.py", "page_module") as load:
            load.defer("only", lambda: ran.append("only"))
            load.settle("only")
            load.settle("only")
            load.settle("never deferred")
            assert ran == ["only"]

        assert ran == ["only"]

    def test_the_end_runs_the_work_past_a_body_that_raises(self, tmp_path) -> None:
        ran: list[str] = []

        def body() -> None:
            with loading(tmp_path / "page.py", "page_module") as load:
                load.defer("kept", lambda: ran.append("kept"))
                msg = "boom"
                raise RuntimeError(msg)

        with pytest.raises(RuntimeError, match="boom"):
            body()

        assert ran == ["kept"]
        assert current_load() is None

    def test_the_end_runs_the_work_past_a_piece_that_raises(self, tmp_path) -> None:
        ran: list[str] = []

        def refuse() -> None:
            msg = "refused"
            raise ValueError(msg)

        def body() -> None:
            with loading(tmp_path / "page.py", "page_module") as load:
                load.defer("refused", refuse)
                load.defer("kept", lambda: ran.append("kept"))

        with pytest.raises(ValueError, match="refused"):
            body()

        assert ran == ["kept"]


UNRESOLVED_SOURCE = """
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.http import HttpRequest


def view(request: HttpRequest, count: int = 0) -> HttpRequest:
    return request
"""


class TestSignatureOf:
    """`signature_of` reads a signature whatever its annotations evaluate to."""

    def test_an_unresolved_annotation_leaves_every_annotation_as_text(
        self, tmp_path: Path
    ) -> None:
        module = deferred_module(tmp_path / "unresolved.py", UNRESOLVED_SOURCE)
        signature = signature_of(module.view)
        assert {
            name: param.annotation for name, param in signature.parameters.items()
        } == {"request": "HttpRequest", "count": "int"}
        assert signature.return_annotation == "HttpRequest"

    def test_resolved_annotations_keep_their_values(self) -> None:
        def view(count: int = 0) -> str:
            return str(count)

        signature = signature_of(view)
        assert signature.parameters["count"].annotation is int
        assert signature.return_annotation is str

    def test_a_value_without_a_signature_still_raises(self) -> None:
        with pytest.raises(TypeError, match="is not a callable object"):
            signature_of(42)  # type: ignore[arg-type]
