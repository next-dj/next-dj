from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

import pytest
from django import forms
from django.core.cache import caches
from django.db import connection
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect, QueryDict
from django.test import RequestFactory

from next.conf.sentinels import UNSET
from next.forms import Form
from next.forms.backends import ActionRegistration, RegistryFormActionBackend
from next.forms.build import form_action_context_callable
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.permissions import _owners
from next.forms.dispatch.responses import normalize_handler_response
from next.forms.origin import OriginMatch, filter_reserved_url_kwargs, form_origin
from next.forms.runs import NUMBER_FIELD_NAME, read_run, run_slot
from next.forms.uid import ORIGIN_FIELD_NAME, validated_origin_path
from next.pages.access import forget_page_access
from next.requests import next_of
from next.transactions import AtomicOverride
from next.transactions.savepoints import WRITES
from tests.benchmarks.factories import STAND_IN_PK
from tests.support import PermissionHolder, QuietHolder, routed
from tests.support.access import write_guard
from tests.support.helpers import build_http_request


if TYPE_CHECKING:
    from pathlib import Path

    from next.forms.backends import ActionMeta


_HANDLER = "a form action handler"


class TestBenchDispatchHelpers:
    @pytest.mark.benchmark(group="forms.dispatch")
    def test_normalize_none(self, benchmark) -> None:
        benchmark(normalize_handler_response, None, _HANDLER)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_normalize_httpresponse(self, benchmark) -> None:
        response = HttpResponse("ok")
        benchmark(normalize_handler_response, response, _HANDLER)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_normalize_str(self, benchmark) -> None:
        benchmark(normalize_handler_response, "hello world", _HANDLER)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_filter_reserved_url_kwargs(self, benchmark) -> None:
        payload = {f"k_{i}": i for i in range(30)}
        payload.update({"request": 1, "form": 2})
        benchmark(filter_reserved_url_kwargs, payload)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_form_origin_cold(self, benchmark) -> None:
        # A fixed urlconf measures the resolver, not the live test site page count.
        request = build_http_request(
            method="POST",
            POST=QueryDict("_next_form_origin=/items/42/"),
            urlconf="tests.benchmarks.forms.urls_bench",
        )

        def run() -> object:
            next_of(request).origin_match = UNSET
            return form_origin(request)

        match = benchmark(run)
        assert match is not None
        assert match.url_kwargs == {"id": 42}

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_form_origin_memoised(self, benchmark) -> None:
        request = build_http_request(
            method="POST",
            POST=QueryDict("_next_form_origin=/items/42/"),
            urlconf="tests.benchmarks.forms.urls_bench",
        )
        first = form_origin(request)
        match = benchmark(form_origin, request)
        assert match is first


class TestBenchOriginValidation:
    @pytest.mark.benchmark(group="forms.origin")
    def test_validated_origin_path(self, benchmark) -> None:
        assert benchmark(validated_origin_path, "/items/42/?q=x") == "/items/42/?q=x"

    @pytest.mark.benchmark(group="forms.origin")
    def test_oversize_protocol_relative_value_refuses(self, benchmark) -> None:
        """Refused on its length alone, so a megabyte value costs no scan."""
        assert benchmark(validated_origin_path, "//" + "a" * 2_400_000) is None


class _BenchForm(Form):
    """Minimal form used by the end-to-end dispatch benches."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = forms.CharField(max_length=32)


def _ok_handler(**kwargs) -> HttpResponseRedirect:
    return HttpResponseRedirect("/")


def _action_request(origin: str, **fields: str) -> HttpRequest:
    """Return an action POST from `origin`, resolved against the fixed bench urlconf."""
    post = QueryDict(mutable=True)
    post.update({**fields, ORIGIN_FIELD_NAME: origin})
    return build_http_request(
        method="POST", POST=post, urlconf="tests.benchmarks.forms.urls_bench"
    )


def _declared_action(
    atomic: AtomicOverride | None,
) -> tuple[RegistryFormActionBackend, ActionMeta]:
    """Return a backend holding the bench action as a `Meta.atomic` registers it."""
    backend = RegistryFormActionBackend()
    backend.register_action(
        ActionRegistration(
            name="bench_action",
            file_path=__file__,
            scope="shared",
            handler=_ok_handler,
            form_class=_BenchForm,
            atomic=atomic,
            public=True,
        )
    )
    meta = backend.get_meta("bench_action")
    assert meta is not None
    return backend, meta


def _records_the_block(**kwargs) -> HttpResponseRedirect:
    """Redirect, naming in the URL whether the handler ran inside a transaction."""
    return HttpResponseRedirect(f"/?atomic={int(connection.in_atomic_block)}")


@pytest.mark.django_db(transaction=True)
class TestBenchDispatchTransaction:
    """The transaction a POST opens around its action, against the same POST without.

    `Meta.atomic` reaches the registration as the override passed here.
    """

    @pytest.mark.parametrize(
        "atomic",
        [
            pytest.param(None, id="default"),
            pytest.param(AtomicOverride(atomic=True), id="atomic"),
            pytest.param(AtomicOverride(atomic=False), id="non-atomic"),
            pytest.param(AtomicOverride(atomic=WRITES), id="writes"),
        ],
    )
    @pytest.mark.benchmark(group="forms.dispatch.atomic")
    def test_dispatch_valid_form_by_meta_atomic(
        self, atomic: AtomicOverride | None, benchmark
    ) -> None:
        inside = atomic is None or atomic.atomic is True
        backend, meta = _declared_action(atomic)
        request = _action_request("/items/42/", name="bench")
        probe = ActionRegistration(
            name="probe_action",
            file_path=__file__,
            scope="shared",
            handler=_records_the_block,
            form_class=_BenchForm,
            atomic=atomic,
            public=True,
        )
        backend.register_action(probe)
        probed = backend.get_meta("probe_action")
        assert probed is not None
        seen = FormActionDispatch.dispatch(backend, request, "probe_action", probed)
        assert seen.url == f"/?atomic={int(inside)}"
        response = benchmark(
            FormActionDispatch.dispatch, backend, request, "bench_action", meta
        )
        assert isinstance(response, HttpResponseRedirect)


@pytest.mark.django_db(transaction=True)
class TestBenchDispatchEndToEnd:
    @pytest.mark.benchmark(group="forms.dispatch")
    def test_dispatch_valid_form(self, benchmark) -> None:
        """Valid submission, so the handler runs and a redirect is emitted."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="bench_action",
                file_path=__file__,
                scope="shared",
                handler=_ok_handler,
                form_class=_BenchForm,
                public=True,
            )
        )
        meta = backend.get_meta("bench_action")
        assert meta is not None
        request = _action_request("/items/42/", name="bench")
        response = benchmark(
            FormActionDispatch.dispatch, backend, request, "bench_action", meta
        )
        assert isinstance(response, HttpResponseRedirect)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_dispatch_invalid_form_rerenders_origin(
        self, tmp_path: Path, benchmark
    ) -> None:
        """Invalid submission, so validation_failed fires and the origin re-renders."""
        page_file = tmp_path / "page.py"
        page_file.write_text("")
        (tmp_path / "template.djx").write_text("<main>{{ form.errors }}</main>")
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="bench_action",
                file_path=__file__,
                scope="shared",
                handler=_ok_handler,
                form_class=_BenchForm,
                public=True,
            )
        )
        meta = backend.get_meta("bench_action")
        assert meta is not None
        # The required name is missing, so the dispatch re-renders the origin page.
        request = _action_request("/items/42/")
        origin = OriginMatch(page_path=page_file, url_kwargs={}, origin="/items/42/")
        next_of(request).origin_match = origin
        response = benchmark(
            FormActionDispatch.dispatch, backend, request, "bench_action", meta
        )
        assert not isinstance(response, HttpResponseRedirect)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_dispatch_unguarded_form_no_hook_overhead(self, benchmark) -> None:
        """A no-hook form pays no permission-hook resolve on the dispatch path.

        Undeclared hooks cost two ClassVar reads, never a resolver call.
        """
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="bench_action",
                file_path=__file__,
                scope="shared",
                handler=_ok_handler,
                form_class=_BenchForm,
                public=True,
            )
        )
        meta = backend.get_meta("bench_action")
        assert meta is not None
        assert _BenchForm._has_check_permissions is False
        assert _BenchForm._has_object_permission is False
        request = _action_request("/items/42/", name="bench")
        response = benchmark(
            FormActionDispatch.dispatch, backend, request, "bench_action", meta
        )
        assert isinstance(response, HttpResponseRedirect)

    @pytest.mark.benchmark(group="forms.dispatch")
    def test_dispatch_through_subclassed_backend(self, benchmark) -> None:
        """Dispatch through a thin `RegistryFormActionBackend` subclass.

        Pins the wrapper overhead for projects that inherit from the registry backend.
        """

        class _SubclassedBackend(RegistryFormActionBackend):
            def dispatch(self, request, uid):  # type: ignore[override]
                return super().dispatch(request, uid)

        backend = _SubclassedBackend()
        backend.register_action(
            ActionRegistration(
                name="bench_action",
                file_path=__file__,
                scope="shared",
                handler=_ok_handler,
                form_class=_BenchForm,
                public=True,
            )
        )
        meta = backend.get_meta("bench_action")
        assert meta is not None
        request = _action_request("/items/42/", name="bench")
        response = benchmark(
            FormActionDispatch.dispatch, backend, request, "bench_action", meta
        )
        assert isinstance(response, HttpResponseRedirect)


class _TextBenchForm(Form):
    """A form of one field that takes a text of any length."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    text = forms.CharField()


@pytest.mark.django_db(transaction=True)
class TestBenchNumberedDispatch:
    """A form whose number is claimed, its content read and its answer kept."""

    @pytest.mark.parametrize(
        "text",
        [pytest.param("bench", id="short"), pytest.param("a b" * 33_334, id="100-kb")],
    )
    @pytest.mark.benchmark(group="forms.dispatch.numbered")
    def test_dispatch_valid_form(self, benchmark, text: str) -> None:
        """Each round posts a number of its own, or it would repeat the first."""
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="bench_action",
                file_path=__file__,
                scope="shared",
                handler=_ok_handler,
                form_class=_TextBenchForm,
                public=True,
            )
        )
        meta = backend.get_meta("bench_action")
        assert meta is not None
        serial = itertools.count()

        def numbered() -> tuple[tuple[object, ...], dict[str, object]]:
            number = {NUMBER_FIELD_NAME: f"{next(serial):032d}"}
            request = _action_request("/items/42/", text=text, **number)
            request.META["CSRF_COOKIE"] = "bench"
            return (backend, request, "bench_action", meta), {}

        response = benchmark.pedantic(
            FormActionDispatch.dispatch, setup=numbered, rounds=200, iterations=1
        )
        assert isinstance(response, HttpResponseRedirect)
        last = read_run(run_slot(meta.uid, f"{next(serial) - 1:032d}"))
        assert last is not None
        assert last.finished
        caches["default"].clear()


_BUILD_KWARGS: dict[str, object] = {"prefix": "bench", "initial": {"name": "bench"}}


class _KwargsHookBenchForm(Form):
    """The bench form again, its constructor kwargs coming from the hook."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = forms.CharField(max_length=32)

    @classmethod
    def get_form_kwargs(cls, request: HttpRequest) -> dict[str, object]:
        return dict(_BUILD_KWARGS)


def _bench_form_factory() -> tuple[type[Form], dict[str, object]]:
    return _BenchForm, dict(_BUILD_KWARGS)


class TestBenchFormBuild:
    """One render-time form build per round, through each constructor kwargs source.

    Both builds yield the same prefixed form, so the two numbers compare evenly.
    """

    @pytest.mark.benchmark(group="forms.build")
    def test_build_through_get_form_kwargs(self, benchmark) -> None:
        build = form_action_context_callable(_KwargsHookBenchForm)
        request = build_http_request(method="GET")
        namespace = benchmark(build, request)
        assert namespace.form.prefix == "bench"
        assert namespace.form.initial == {"name": "bench"}

    @pytest.mark.benchmark(group="forms.build")
    def test_build_through_factory_function(self, benchmark) -> None:
        build = form_action_context_callable(_bench_form_factory)
        request = build_http_request(method="GET")
        namespace = benchmark(build, request)
        assert namespace.form.prefix == "bench"
        assert namespace.form.initial == {"name": "bench"}

    @pytest.mark.benchmark(group="forms.build")
    def test_build_through_get_initial(self, benchmark) -> None:
        """The form without the hook override keeps the plain `get_initial` path."""
        build = form_action_context_callable(_BenchForm)
        request = build_http_request(method="GET")
        assert _BenchForm._has_get_form_kwargs is False
        namespace = benchmark(build, request)
        assert namespace.form.initial == {}


_TREE_GUARD = "page.login_required(inherit=True)\n"
_TREE_PAGES = {
    "open": "x = 1\n",
    "guarded": (
        'from next.pages import page\n\npage.permission_required("auth.change_user")\n'
    ),
    "guarded-object": (
        "from django.contrib.auth.models import Group\n\n"
        "from next.deps import DObject\n"
        "from next.pages import page\n\n"
        'page.permission_required("auth.change_user", obj=DObject[Group])\n'
    ),
}


def _tree_action(
    root: Path, shape: str
) -> tuple[RegistryFormActionBackend, ActionMeta]:
    """Register the bench action as declared by a `page.py` of a routed tree.

    Every shape but `open` adds a `page.py` requiring a login above the page.
    """
    directory = root / "guarded" / "[int:group]"
    directory.mkdir(parents=True)
    if shape != "open":
        write_guard(root, _TREE_GUARD)
    page_file = directory / "page.py"
    page_file.write_text(_TREE_PAGES[shape])
    (directory / "template.djx").write_text("<p>bench</p>\n")
    backend = RegistryFormActionBackend()
    backend.register_action(
        ActionRegistration(
            name="bench_action",
            file_path=str(page_file),
            scope="shared",
            handler=_ok_handler,
            form_class=_BenchForm,
            public=True,
        )
    )
    meta = backend.get_meta("bench_action")
    assert meta is not None
    return backend, meta


def _tree_post(origin: str) -> HttpRequest:
    """Return the bench POST of a valid form submitted from `origin`."""
    return RequestFactory().post(
        "/_next/form/bench/", {"name": "bench", ORIGIN_FIELD_NAME: origin}
    )


def _first_dispatch(
    backend: object, request: HttpRequest, name: str, meta: object
) -> object:
    """Dispatch with no grant an earlier round kept, as a request of its own does."""
    next_of(request).grants = None
    return FormActionDispatch.dispatch(backend, request, name, meta)


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("stand_in_scope")
class TestBenchDispatchUnderTreeAccess:
    """A valid dispatch of an action whose `page.py` sits under a page tree rule."""

    @pytest.mark.parametrize("shape", list(_TREE_PAGES))
    @pytest.mark.benchmark(group="forms.dispatch.access")
    def test_dispatch_under_the_owner_rule(
        self, tmp_path: Path, shape: str, benchmark
    ) -> None:
        root = tmp_path / "pages"
        backend, meta = _tree_action(root, shape)
        request = _tree_post(f"/guarded/{STAND_IN_PK}/")
        request.user = PermissionHolder("auth.change_user")
        with routed(root):
            response = FormActionDispatch.dispatch(
                backend, request, "bench_action", meta
            )
            assert form_origin(request) is not None
            assert isinstance(response, HttpResponseRedirect)
            assert response.url == "/"
            assert bool(request.user.asked) is (shape != "open")
            request.user = QuietHolder("auth.change_user")
            benchmark(_first_dispatch, backend, request, "bench_action", meta)

    @pytest.mark.benchmark(group="forms.dispatch.access")
    def test_dispatch_after_the_rules_drop(self, tmp_path: Path, benchmark) -> None:
        """The first dispatch after a reload, which reads the owner and its rules again."""
        root = tmp_path / "pages"
        backend, meta = _tree_action(root, "guarded-object")
        request = _tree_post(f"/guarded/{STAND_IN_PK}/")
        request.user = QuietHolder("auth.change_user")

        def forget() -> tuple[tuple[object, ...], dict[str, object]]:
            forget_page_access()
            _owners.clear()
            return (backend, request, "bench_action", meta), {}

        with routed(root):
            response = FormActionDispatch.dispatch(
                backend, request, "bench_action", meta
            )
            assert isinstance(response, HttpResponseRedirect)
            benchmark.pedantic(_first_dispatch, setup=forget, rounds=200, iterations=1)
