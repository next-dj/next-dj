import logging
from collections.abc import Generator
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest
from django import forms as django_forms
from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.sessions.backends.db import SessionStore
from django.core.exceptions import BadRequest, ValidationError
from django.core.handlers.base import BaseHandler
from django.db import connection, connections, transaction
from django.http import (
    FileResponse,
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
    QueryDict,
    StreamingHttpResponse,
)
from django.test import override_settings

from next.components import render_component
from next.components.context import component as component_ctx
from next.components.info import ComponentInfo
from next.deps import Depends, current_resolver
from next.forms import (
    ActionOutcome,
    ActionOutcomeKind,
    ActionRegistration,
    Form,
    ModelForm,
    RegistryFormActionBackend,
)
from next.forms.backends import ActionMeta
from next.forms.build import (
    construct_form,
    form_action_context_callable,
    resolve_form_class,
)
from next.forms.dispatch import FormActionDispatch
from next.forms.dispatch.responses import (
    MISSING_ORIGIN,
    NO_ORIGIN_PAGE,
    lay_error,
    normalize_handler_response,
)
from next.forms.manager import build_form_namespace_for_action, form_action_manager
from next.forms.signals import (
    action_dispatched,
    form_validation_failed,
    wizard_completed,
)
from next.forms.uid import ORIGIN_FIELD_NAME
from next.forms.wizard import FormWizard
from next.pages import page
from next.pages.loaders import load_page_module
from next.pages.registry import PageContextRegistry
from next.requests import RequestKind, next_of
from next.testing import (
    NextClient,
    capture_signals,
    override_dependency,
    override_next_settings,
)
from next.transactions import AtomicOverride, on_commit
from next.transactions.savepoints import WRITES
from tests.support import DeferringProvider, bound_dependency, routed, write_page


PAGE_MODULE_FOR_FORM_TESTS = (
    Path(__file__).resolve().parent.parent / "site_pages" / "page.py"
).resolve()

_FAKE_FILE = "/fake/myapp/forms.py"


# A routed URL whose view is not a page, so the origin resolves without a page path.
_PAGELESS_ORIGIN = "/_next/csrf/"


def _origin_post(origin: str = "/") -> QueryDict:
    post = QueryDict(mutable=True)
    post[ORIGIN_FIELD_NAME] = origin
    return post


class WizardIdentityStep(Form):
    """First step of the dispatch wizard."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=100)


class WizardScopeStep(Form):
    """Second step of the dispatch wizard."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    scope = django_forms.CharField(max_length=100)


class WizardExtraStep(Form):
    """Conditional step toggled by earlier answers."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    extra = django_forms.CharField(max_length=100)


class DispatchWizard(FormWizard):
    """Two-step wizard exercised through HTTP dispatch."""

    class Meta:
        """Two ordered steps routed through the wizard backend."""

        public = True

        steps: ClassVar = [("identity", WizardIdentityStep), ("scope", WizardScopeStep)]

    done_payloads: ClassVar[list] = []

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Record the merged cleaned data and redirect to a thank-you page."""
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/thanks/")


class ConditionalDispatchWizard(FormWizard):
    """Wizard that inserts a step based on the first step's answer."""

    class Meta:
        """Two declared steps that a get_steps override can expand."""

        public = True

        steps: ClassVar = [("identity", WizardIdentityStep), ("scope", WizardScopeStep)]

    done_payloads: ClassVar[list] = []

    def get_steps(self) -> list:
        """Insert an extra step when the name asks for it."""
        base = [("identity", WizardIdentityStep), ("scope", WizardScopeStep)]
        if self.get_all_cleaned_data().get("name") == "needs-extra":
            base.insert(1, ("extra", WizardExtraStep))
        return base

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Record the merged cleaned data and redirect."""
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/thanks/")


class KwargsDispatchWizard(FormWizard):
    """Wizard that feeds a prefix to its step form through get_form_kwargs."""

    class Meta:
        """One step routed through the wizard backend."""

        public = True

        steps: ClassVar = [("identity", WizardIdentityStep)]

    seen_kwargs: ClassVar[list] = []

    def get_form_kwargs(self, step: str | None = None) -> dict:
        """Pass a prefix and record the step it was asked about."""
        type(self).seen_kwargs.append((step, dict(self.get_all_cleaned_data())))
        return {"prefix": "wiz"}

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Redirect once the only step validates."""
        return HttpResponseRedirect("/thanks/")


def _run_component_context(tmp_path: Path, request: object) -> object:
    """Render a component whose `@component.context` reads `Depends("token")`."""
    module_path = tmp_path / "component.py"
    module_path.write_text("")
    template_path = tmp_path / "component.djx"
    template_path.write_text("{{ out }}")

    def provide(token: str = Depends("token")) -> str:
        return token

    component_ctx._registry.register(module_path, "out", provide)
    try:
        info = ComponentInfo(
            name="t",
            scope_root=tmp_path,
            scope_relative="t",
            template_path=template_path,
            module_path=module_path,
            is_simple=False,
        )
        return render_component(info, {}, request)
    finally:
        component_ctx._registry.unregister(module_path)


def _run_page_context(tmp_path: Path, request: object) -> object:
    """Register a `@context` reading `Depends("token")` and call `collect_context`."""
    page_file = tmp_path / "page.py"
    page_file.write_text("")

    def provide(token: str = Depends("token")) -> str:
        return token

    registry = PageContextRegistry()
    registry.register_context(page_file, "out", provide)
    return registry.collect_context(page_file, request).context_data["out"]


class TestFormActionDispatch:
    """FormActionDispatch.ensure_http_response coercion variants."""

    @pytest.mark.parametrize(
        ("response_val", "expected_status", "body"),
        [(None, 204, b""), ("hello", 200, b"hello")],
        ids=("none_val", "str_val"),
    )
    def test_ensure_http_response_variants(
        self, response_val, expected_status: int, body: bytes
    ) -> None:
        """Every accepted handler return shape coerces into an HttpResponse."""
        resp = FormActionDispatch.ensure_http_response(response_val)
        assert (resp.status_code, resp.content) == (expected_status, body)

    @pytest.mark.parametrize(
        "answer",
        [
            StreamingHttpResponse(iter([b"a"])),
            FileResponse(iter([b"a"])),
            HttpResponse("a"),
        ],
        ids=("streaming", "file", "plain"),
    )
    def test_any_response_passes_as_is(self, answer: object) -> None:
        assert normalize_handler_response(answer, "h") is answer
        assert FormActionDispatch.ensure_http_response(answer) is answer

    @pytest.mark.parametrize(
        ("response_val", "kwargs", "named"),
        [
            (object(), {}, "a form action handler returned object"),
            (
                type("R", (), {"url": "/target/"})(),
                {"action_name": "save"},
                "the handler of action 'save' returned R",
            ),
            (
                {"ok": True},
                {"request": HttpRequest()},
                "a form action handler returned dict",
            ),
        ],
        ids=("unknown_obj", "url_attribute", "dict"),
    )
    def test_an_unsupported_return_raises(
        self, response_val: object, kwargs: dict[str, object], named: str
    ) -> None:
        with pytest.raises(TypeError) as raised:
            FormActionDispatch.ensure_http_response(response_val, **kwargs)
        assert str(raised.value).startswith(named)
        assert "get_absolute_url()" in str(raised.value)

    def test_a_handler_without_code_is_named_alone(self) -> None:
        class Handler:
            def __call__(self) -> object:
                return {}

        with pytest.raises(TypeError, match=r"^form action handler Handler returned"):
            normalize_handler_response({}, Handler())

    @pytest.mark.parametrize(
        ("post", "message"),
        [
            pytest.param(QueryDict(), MISSING_ORIGIN, id="missing"),
            pytest.param(_origin_post(_PAGELESS_ORIGIN), NO_ORIGIN_PAGE, id="pageless"),
        ],
    )
    def test_a_none_result_without_an_origin_page_is_a_bad_request(
        self, http_request, post: QueryDict, message: str
    ) -> None:
        request = http_request(method="POST", POST=post, FILES=None)
        with pytest.raises(BadRequest, match=message):
            FormActionDispatch.ensure_http_response(
                None,
                request=request,
                action_name="a",
                backend=RegistryFormActionBackend(),
            )


_STREAMING = """
from io import BytesIO

from django import forms
from django.http import FileResponse, StreamingHttpResponse

from next.forms import Form, action
from next.pages import page

page.public()


@action("stream_rows")
def stream_rows() -> StreamingHttpResponse:
    return StreamingHttpResponse(iter([b"a,", b"b"]), content_type="text/csv")


class ExportForm(Form):
    name = forms.CharField()

    def on_valid(self) -> FileResponse:
        return FileResponse(BytesIO(b"report"), as_attachment=True, filename="r.txt")
"""


@pytest.fixture()
def streaming_page(tmp_path: Path) -> Path:
    """Write a page whose actions answer with a streamed and a file response."""
    root = tmp_path / "pages"
    page_file = write_page(root, "export", _STREAMING, body="export")
    with override_settings(BASE_DIR=tmp_path):
        load_page_module(page_file)
    return root


@pytest.mark.django_db()
class TestStreamedHandlerResponse:
    """A streamed response an action returns is sent as is, a partial POST included."""

    @pytest.mark.parametrize("partial", [False, True], ids=("plain", "partial"))
    @pytest.mark.parametrize(
        ("action", "data", "kind", "body"),
        [
            ("stream_rows", {}, "text/csv", b"a,b"),
            ("export_form", {"name": "x"}, "text/plain", b"report"),
        ],
        ids=("streaming", "file"),
    )
    def test_the_stream_reaches_the_client(
        self,
        streaming_page: Path,
        *,
        partial: bool,
        action: str,
        data: dict[str, str],
        kind: str,
        body: bytes,
    ) -> None:
        with routed(streaming_page):
            response = NextClient().post_action(
                action, data, origin="/export/", partial=partial
            )
        assert response.status_code == 200
        assert response.streaming
        assert response["Content-Type"].startswith(kind)
        assert b"".join(response.streaming_content) == body

    def test_a_file_keeps_its_disposition(self, streaming_page: Path) -> None:
        with routed(streaming_page):
            response = NextClient().post_action(
                "export_form", {"name": "x"}, origin="/export/"
            )
        assert response["Content-Disposition"] == 'attachment; filename="r.txt"'


@pytest.mark.django_db()
class TestDispatchViaClient:
    """Form action dispatch via Django test client."""

    def test_unknown_uid_returns_404(self, client_no_csrf) -> None:
        """Unknown form uid returns 404."""
        resp = client_no_csrf.get("/_next/form/unknown_uid_12345/")
        assert resp.status_code == 404

    @pytest.mark.parametrize(
        "action_name",
        ["simple_form", "test_no_form"],
        ids=("with_form_class", "without_form_class"),
    )
    def test_get_returns_405(self, client_no_csrf, action_name: str) -> None:
        """GET form action URL returns 405 Method Not Allowed."""
        url = form_action_manager.get_action_url(action_name)
        resp = client_no_csrf.get(url)
        assert resp.status_code == 405

    def test_a_mistyped_setting_answers_an_action_with_a_server_error(
        self, client_no_csrf
    ) -> None:
        url = form_action_manager.get_action_url("simple_form")
        client_no_csrf.raise_request_exception = False
        with override_next_settings(ASSET_VERSION=5):
            resp = client_no_csrf.post(url, data={"name": "x"})
        assert resp.status_code == 500

    def test_invalid_form_returns_200_with_errors(self, client_no_csrf) -> None:
        """Invalid POST returns 200 with validation errors when the origin resolves."""
        url = form_action_manager.get_action_url("simple_form")
        resp = client_no_csrf.post(
            url, data={"name": "", "_next_form_origin": "/"}, follow=False
        )
        assert resp.status_code == 200
        c = resp.content
        assert b"error" in c.lower() or b"required" in c.lower() or b"name" in c
        meta = form_action_manager.default_backend.get_meta("simple_form")
        assert resp["X-Next-Form"] == "invalid"
        assert resp["X-Next-Action"] == meta.uid

    def test_invalid_form_without_origin_returns_400(self, client_no_csrf) -> None:
        """Invalid POST without _next_form_origin returns 400."""
        url = form_action_manager.get_action_url("simple_form")
        resp = client_no_csrf.post(url, data={"name": ""}, follow=False)
        assert resp.status_code == 400

    def test_invalid_form_with_unresolvable_origin_returns_400(
        self, client_no_csrf
    ) -> None:
        """Invalid POST whose origin matches no route returns 400."""
        url = form_action_manager.get_action_url("simple_form")
        resp = client_no_csrf.post(
            url, data={"name": "", "_next_form_origin": "/no/such/route/"}, follow=False
        )
        assert resp.status_code == 400

    def test_valid_form_calls_on_valid(self, client_no_csrf) -> None:
        """Valid POST calls on_valid and returns appropriate response."""
        url = form_action_manager.get_action_url("simple_form")
        resp = client_no_csrf.post(
            url,
            data={"name": "Alice", "email": "", "_next_form_origin": "/"},
            follow=False,
        )
        # SimpleForm.on_valid returns None, so the origin page re-renders with 200.
        assert resp.status_code == 200
        assert "Location" not in resp.headers
        assert "X-Next-Form" not in resp.headers
        assert "X-Next-Action" not in resp.headers

    def test_redirect_action_returns_redirect(self, client_no_csrf) -> None:
        """A handler returning a redirect reaches the client unwrapped."""
        url = form_action_manager.get_action_url("simple_form_redirect")
        resp = client_no_csrf.post(
            url, data={"name": "Bob", ORIGIN_FIELD_NAME: "/"}, follow=False
        )
        assert resp.status_code == 302
        assert resp.url == "/done/"

    def test_no_form_action_post_returns_200(self, client_no_csrf) -> None:
        """Action without form_class POST returns 200 and body."""
        url = form_action_manager.get_action_url("test_no_form")
        resp = client_no_csrf.post(url, data={ORIGIN_FIELD_NAME: "/"})
        assert resp.status_code == 200
        assert b"ok" in resp.content


@pytest.mark.django_db()
class TestFormDispatchRenderInvalidPageBranches:
    """``RegistryFormActionBackend.render_invalid_page`` fallbacks."""

    def test_unknown_action_uses_form_fallback(self, http_request) -> None:
        """Unknown action meta falls back to the version-safe bare-form render."""
        backend = RegistryFormActionBackend()

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        def h(request: HttpRequest, form: F) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="only",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=h,
                public=True,
            )
        )
        req = http_request(method="GET")
        form = F()
        html = backend.render_invalid_page(
            req, "missing_action", form, PAGE_MODULE_FOR_FORM_TESTS
        )
        assert html == form.render(form.template_name_p)

    def test_empty_template_body_uses_form_fallback(
        self, http_request, tmp_path
    ) -> None:
        """A page.py without body and no ancestor layout falls back to a bare render."""
        backend = RegistryFormActionBackend()

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        def h(request: HttpRequest, form: F) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="frag",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=h,
                public=True,
            )
        )
        req = http_request(method="GET")
        form = F()
        blank_page = tmp_path / "page.py"
        blank_page.write_text("")

        html = backend.render_invalid_page(req, "frag", form, blank_page)
        assert html == form.render(form.template_name_p)

    def test_dispatch_with_modelform_returning_instance(self, http_request) -> None:
        """Dispatch creates form with instance when ModelForm returns instance."""
        backend = RegistryFormActionBackend()

        mock_model = MagicMock()
        mock_model._meta = MagicMock()
        mock_model._meta.get_fields.return_value = []

        class TestModelForm(ModelForm):
            name = django_forms.CharField(max_length=100)

            class Meta:
                """Open to everyone on purpose."""

                public = True
                model = mock_model
                fields: ClassVar[list[str]] = ["name"]

            @classmethod
            def get_initial(cls, request: HttpRequest) -> object:
                mock_instance = MagicMock()
                mock_instance._meta = MagicMock()
                mock_instance._meta.model = mock_model
                return mock_instance

        def handler(
            request: HttpRequest, form: TestModelForm, **kwargs
        ) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="test_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=TestModelForm,
                public=True,
            )
        )

        post = _origin_post()
        post["name"] = "test"
        request = http_request(method="POST", POST=post, FILES=None)

        meta = backend.get_meta("test_action")
        assert meta is not None

        response = FormActionDispatch.dispatch(backend, request, "test_action", meta)
        assert response.status_code == 302

    def test_render_invalid_page_defaults_url_kwargs_to_empty(
        self, http_request
    ) -> None:
        """`render_invalid_page` without explicit url_kwargs renders with none."""
        backend = RegistryFormActionBackend()

        class TestForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=100)

        def handler(request: HttpRequest, form: TestForm) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="test_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=TestForm,
                public=True,
            )
        )

        request = http_request(method="POST", POST=QueryDict())

        file_path = PAGE_MODULE_FOR_FORM_TESTS
        page._templates.composed[file_path] = "{{ form.name }}"
        try:
            form = TestForm(initial={"name": "test"})
            html = backend.render_invalid_page(
                request, "test_action", form, page_file_path=file_path
            )
            assert isinstance(html, str)
        finally:
            page._templates.composed.pop(file_path)

    def test_render_invalid_page_without_page_path_returns_empty(
        self, http_request
    ) -> None:
        """A missing page path short-circuits to an empty string."""
        backend = RegistryFormActionBackend()
        request = http_request(method="POST", POST=QueryDict())
        assert backend.render_invalid_page(request, "anything", None) == ""

    def test_dispatch_with_form_without_get_initial(self, http_request) -> None:
        """Dispatch raises TypeError when form class doesn't have get_initial."""
        backend = RegistryFormActionBackend()

        class CustomDjangoForm(django_forms.Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=100)

        def handler(
            request: HttpRequest, form: CustomDjangoForm
        ) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="test_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=CustomDjangoForm,
                public=True,
            )
        )

        post = _origin_post()
        request = http_request(method="POST", POST=post, FILES=None)

        meta = backend.get_meta("test_action")
        assert meta is not None

        with pytest.raises(
            TypeError,
            match=r"Action 'test_action': CustomDjangoForm has no get_initial",
        ):
            FormActionDispatch.dispatch(backend, request, "test_action", meta)

    def test_dispatch_with_form_returning_instance_but_not_modelform(
        self, http_request
    ) -> None:
        """Dispatch raises TypeError when Form returns instance but isn't ModelForm."""
        backend = RegistryFormActionBackend()

        class CustomForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=100)

            @classmethod
            def get_initial(cls, request: HttpRequest) -> object:
                return Group(name="editors")

        def handler(request: HttpRequest, form: CustomForm) -> HttpResponseRedirect:
            return HttpResponseRedirect("/")

        backend.register_action(
            ActionRegistration(
                name="test_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=CustomForm,
                public=True,
            )
        )

        post = _origin_post()
        request = http_request(method="POST", POST=post, FILES=None)

        meta = backend.get_meta("test_action")
        assert meta is not None

        with pytest.raises(
            TypeError, match=r"CustomForm is not a ModelForm\. Subclass next\.forms"
        ):
            FormActionDispatch.dispatch(backend, request, "test_action", meta)

    def test_dispatch_no_form_class_no_handler_returns_400(
        self, http_request, caplog
    ) -> None:
        """Dispatch with no form_class and no handler returns 400."""
        backend = RegistryFormActionBackend()
        post = _origin_post()
        request = http_request(method="POST", POST=post, FILES=None)

        meta = ActionMeta(
            name="no_op",
            uid="fake_uid",
            file_path=_FAKE_FILE,
            scope="shared",
            public=True,
        )
        with caplog.at_level(logging.WARNING, logger="next.forms.dispatch"):
            response = FormActionDispatch.dispatch(backend, request, "no_op", meta)
        assert response.status_code == 400
        body = response.content.decode()
        assert "'no_op'" in body
        assert _FAKE_FILE not in body
        assert _FAKE_FILE in caplog.text
        assert "'no_op'" in caplog.text


@pytest.mark.django_db()
class TestDispatchOnValid:
    """Dispatch calls on_valid when handler is None (class-based form)."""

    def test_on_valid_returning_redirect_gives_redirect(self, http_request) -> None:
        """on_valid returning HttpResponseRedirect is forwarded as 302."""
        backend = RegistryFormActionBackend()

        class RedirectForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=100)

            def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
                return HttpResponseRedirect("/redirected/")

        backend.register_action(
            ActionRegistration(
                name="redirect_form",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=RedirectForm,
                public=True,
            )
        )

        post = _origin_post()
        post["name"] = "Alice"
        request = http_request(method="POST", POST=post, FILES=None)

        meta = backend.get_meta("redirect_form")
        assert meta is not None

        response = FormActionDispatch.dispatch(backend, request, "redirect_form", meta)
        assert response.status_code == 302
        assert response.url == "/redirected/"

    def test_on_valid_never_runs_without_an_origin(self, http_request) -> None:
        """A post without `_next_form_origin` is refused before `on_valid` runs."""
        runs: list[str] = []

        class NoneForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=100)

            def on_valid(self, request: HttpRequest) -> None:
                runs.append("on_valid")

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="none_form",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=NoneForm,
                public=True,
            )
        )

        post = QueryDict(mutable=True)
        post["name"] = "Alice"
        request = http_request(method="POST", POST=post, FILES=None)

        meta = backend.get_meta("none_form")
        assert meta is not None

        with (
            capture_signals(action_dispatched) as recorder,
            pytest.raises(BadRequest, match=MISSING_ORIGIN),
        ):
            FormActionDispatch.dispatch(backend, request, "none_form", meta)
        assert runs == []
        assert recorder.events == []


@pytest.mark.django_db()
class TestOriginAdmission:
    """Every action post names a routed origin page before anything else runs."""

    @pytest.fixture()
    def origin_gate(self) -> tuple[RegistryFormActionBackend, ActionMeta, list[str]]:
        """Register a shared handler that records each run, with its meta."""
        runs: list[str] = []

        def handler() -> HttpResponse:
            runs.append("handler")
            return HttpResponse("ok")

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="origin_gate",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                public=True,
            )
        )
        meta = backend.get_meta("origin_gate")
        assert meta is not None
        return backend, meta, runs

    @pytest.mark.parametrize(
        "origin", [None, "/no/such/route/"], ids=("missing", "unresolvable")
    )
    def test_a_handler_never_runs_without_a_routed_origin(
        self, http_request, origin_gate, origin: str | None
    ) -> None:
        backend, meta, runs = origin_gate
        post = QueryDict(mutable=True) if origin is None else _origin_post(origin)
        request = http_request(method="POST", POST=post, FILES=None)

        with (
            capture_signals(action_dispatched) as recorder,
            pytest.raises(BadRequest, match=MISSING_ORIGIN),
        ):
            FormActionDispatch.dispatch(backend, request, "origin_gate", meta)
        assert runs == []
        assert recorder.events == []

    def test_a_routed_origin_admits_the_handler(
        self, http_request, origin_gate
    ) -> None:
        backend, meta, runs = origin_gate
        request = http_request(method="POST", POST=_origin_post(), FILES=None)

        response = FormActionDispatch.dispatch(backend, request, "origin_gate", meta)
        assert response.status_code == 200
        assert runs == ["handler"]

    @pytest.mark.parametrize(
        "answer",
        [{"ok": True}, type("Upload", (), {"url": "/media/a.txt"})()],
        ids=["dict", "url_attribute"],
    )
    def test_a_handler_returning_an_unsupported_type_raises(
        self, http_request, answer: object
    ) -> None:
        def shipped() -> object:
            return answer

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="unsupported_answer",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=shipped,
                public=True,
            )
        )
        meta = backend.get_meta("unsupported_answer")
        assert meta is not None
        request = http_request(method="POST", POST=_origin_post(), FILES=None)

        with pytest.raises(TypeError) as raised:
            FormActionDispatch.dispatch(backend, request, "unsupported_answer", meta)
        message = str(raised.value)
        assert "shipped" in message
        assert __file__ in message
        assert "an HttpResponseBase such as HttpResponse" in message

    def test_an_invalid_post_from_a_route_without_a_page_is_a_400(
        self, http_request
    ) -> None:
        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        def handler(form: F) -> HttpResponse:
            return HttpResponse("ok")

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="pageless_invalid",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=F,
                public=True,
            )
        )
        post = _origin_post(_PAGELESS_ORIGIN)
        post["name"] = ""
        request = http_request(method="POST", POST=post, FILES=None)
        meta = backend.get_meta("pageless_invalid")
        assert meta is not None

        with pytest.raises(BadRequest, match=NO_ORIGIN_PAGE):
            FormActionDispatch.dispatch(backend, request, "pageless_invalid", meta)

    def test_an_on_valid_returning_an_unsupported_type_raises(
        self, http_request
    ) -> None:
        class DictForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

            def on_valid(self, request: HttpRequest) -> object:
                return {"ok": True}

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="dict_answer",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=DictForm,
                public=True,
            )
        )
        post = _origin_post()
        post["name"] = "Alice"
        request = http_request(method="POST", POST=post, FILES=None)
        meta = backend.get_meta("dict_answer")
        assert meta is not None

        with pytest.raises(TypeError, match=r"DictForm\.on_valid \(.+\) returned dict"):
            FormActionDispatch.dispatch(backend, request, "dict_answer", meta)

    def test_a_none_result_from_a_route_without_a_page_is_a_400(
        self, http_request
    ) -> None:
        runs: list[str] = []

        class NoneForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

            def on_valid(self, request: HttpRequest) -> None:
                runs.append("on_valid")

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="pageless_none",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=NoneForm,
                public=True,
            )
        )
        post = _origin_post(_PAGELESS_ORIGIN)
        post["name"] = "Alice"
        request = http_request(method="POST", POST=post, FILES=None)
        meta = backend.get_meta("pageless_none")
        assert meta is not None

        with pytest.raises(BadRequest, match=NO_ORIGIN_PAGE):
            FormActionDispatch.dispatch(backend, request, "pageless_none", meta)
        assert runs == ["on_valid"]


@pytest.mark.django_db()
class TestShapeResponseHook:
    """Backend `shape_response` hook and the default invalid envelope."""

    def test_custom_backend_controls_invalid_envelope(self, http_request) -> None:
        """An override changes the status of the invalid response."""
        outcomes: list[ActionOutcome] = []

        class TeapotBackend(RegistryFormActionBackend):
            def shape_response(self, request, outcome) -> HttpResponse:
                if outcome.kind == ActionOutcomeKind.INVALID:
                    outcomes.append(outcome)
                    return HttpResponse("rejected", status=422)
                return super().shape_response(request, outcome)

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        def handler(form: F) -> HttpResponse:
            return HttpResponse("ok")

        backend = TeapotBackend()
        backend.register_action(
            ActionRegistration(
                name="hook_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=F,
                public=True,
            )
        )
        post = _origin_post()
        post["name"] = ""
        request = http_request(method="POST", POST=post, FILES=None)
        meta = backend.get_meta("hook_action")
        assert meta is not None

        response = FormActionDispatch.dispatch(backend, request, "hook_action", meta)
        assert response.status_code == 422
        assert response.content == b"rejected"
        assert outcomes[0].uid == meta.uid
        assert outcomes[0].form is not None

    def test_success_none_return_never_reenters_invalid_envelope(
        self, http_request
    ) -> None:
        """A valid submission whose on_valid returns None stays a 200."""
        seen_kinds: list[ActionOutcomeKind] = []

        class UnprocessableBackend(RegistryFormActionBackend):
            def shape_response(self, request, outcome) -> HttpResponse:
                seen_kinds.append(outcome.kind)
                response = super().shape_response(request, outcome)
                if outcome.kind is ActionOutcomeKind.INVALID:
                    response.status_code = 422
                return response

        class NoneReturnForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

            def on_valid(self, request: HttpRequest) -> None:
                return None

        backend = UnprocessableBackend()
        backend.register_action(
            ActionRegistration(
                name="unprocessable_action",
                file_path=_FAKE_FILE,
                scope="shared",
                form_class=NoneReturnForm,
                public=True,
            )
        )
        post = QueryDict(mutable=True)
        post["name"] = "ok"
        post["_next_form_origin"] = "/"
        request = http_request(method="POST", POST=post, FILES=None)
        meta = backend.get_meta("unprocessable_action")
        assert meta is not None

        response = FormActionDispatch.dispatch(
            backend, request, "unprocessable_action", meta
        )
        assert response.status_code == 200
        assert seen_kinds == [ActionOutcomeKind.RESULT]
        assert "X-Next-Form" not in response.headers

    def test_invalid_without_uid_omits_action_header(self, http_request) -> None:
        """The default envelope skips X-Next-Action when the outcome has no uid."""
        backend = RegistryFormActionBackend()

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        form = F(data={"name": ""})
        assert not form.is_valid()

        request = http_request(method="POST", POST=QueryDict(), FILES=None)
        response = FormActionDispatch.shape_response(
            backend,
            request,
            ActionOutcome(
                kind=ActionOutcomeKind.INVALID,
                action_name="missing_action",
                form=form,
                page_path=PAGE_MODULE_FOR_FORM_TESTS,
            ),
        )
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"
        assert "X-Next-Action" not in response.headers


class TestResolveFormClass:
    """`resolve_form_class` passes a class through, calls a factory, or raises."""

    def test_form_class_type_returned_as_is(self, http_request) -> None:
        """A `Form` subclass returns `(cls, {})` without DI resolution."""

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        request = http_request(method="POST")
        cls, init_kwargs = resolve_form_class(F, request, {})
        assert cls is F
        assert init_kwargs == {}

    def test_factory_callable_resolves_per_request(self, http_request) -> None:
        """A callable factory is invoked with DI-resolved kwargs each call."""

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        seen: dict[str, object] = {}

        def factory(request: HttpRequest, model_name: str) -> type[Form]:
            seen["request"] = request
            seen["model_name"] = model_name
            return F

        request = http_request(method="POST")
        cls, init_kwargs = resolve_form_class(factory, request, {"model_name": "tag"})
        assert cls is F
        assert init_kwargs == {}
        assert seen["model_name"] == "tag"
        assert seen["request"] is request

    def test_factory_can_return_class_and_init_kwargs(self, http_request) -> None:
        """A factory returning `(cls, init_kwargs)` propagates kwargs through."""

        class F(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10)

        def factory(request: HttpRequest) -> tuple[type[Form], dict[str, object]]:
            return F, {"prefix": "x", "use_required_attribute": False}

        request = http_request(method="POST")
        cls, init_kwargs = resolve_form_class(factory, request, {})
        assert cls is F
        assert init_kwargs == {"prefix": "x", "use_required_attribute": False}

    @pytest.mark.parametrize(
        ("action_name", "expected"),
        [
            (None, r"^form_class must be a Form subclass or a callable factory"),
            ("cfg_action", r"^Action 'cfg_action': form_class must be a Form"),
        ],
        ids=("without_action_context", "with_action_context"),
    )
    def test_non_callable_raises_typeerror(
        self, http_request, action_name, expected
    ) -> None:
        """An object that is neither a type nor callable is a configuration error."""
        request = http_request(method="POST")
        with pytest.raises(TypeError, match=expected):
            resolve_form_class("not-a-form", request, {}, action_name=action_name)

    @pytest.mark.parametrize(
        ("action_name", "expected"),
        [
            (None, r"^form_class factory must return a Form subclass"),
            ("cfg_action", r"^Action 'cfg_action': form_class factory must return"),
        ],
        ids=("without_action_context", "with_action_context"),
    )
    def test_factory_returning_non_type_raises(
        self, http_request, action_name, expected
    ) -> None:
        """A factory must return a class or `(cls, init_kwargs)`."""

        def bad_factory(request: HttpRequest) -> object:
            return "not-a-class"

        request = http_request(method="POST")
        with pytest.raises(TypeError, match=expected):
            resolve_form_class(bad_factory, request, {}, action_name=action_name)

    def test_a_pair_that_is_no_class_and_kwargs_raises(self, http_request) -> None:
        """Only `(cls, init_kwargs)` is the pair form, any other pair is the error."""

        def bad_factory(request: HttpRequest) -> object:
            return ("not-a-class", "not-a-mapping")

        request = http_request(method="POST")
        with pytest.raises(TypeError, match="factory must return a Form subclass"):
            resolve_form_class(bad_factory, request, {})


class _CustomInitForm(django_forms.Form):
    """Form whose constructor takes extra kwargs (mimicking AuthenticationForm)."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=10, required=False)

    def __init__(self, *args, label_suffix: str = "", **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.label_suffix = label_suffix


@pytest.mark.django_db()
class TestFormClassInitKwargs:
    """Factory returning `(cls, init_kwargs)` bypasses get_initial."""

    @pytest.mark.parametrize(
        ("bound", "suffix"), [(False, "?"), (True, "!")], ids=("unbound", "bound")
    )
    def test_form_built_with_init_kwargs(self, http_request, bound, suffix) -> None:
        if bound:
            mock_post = MagicMock()
            mock_post.get.return_value = "ok"
            request = http_request(method="POST", POST=mock_post, FILES=None)
            form = construct_form(
                _CustomInitForm, {"label_suffix": suffix}, request=request
            )
        else:
            form = construct_form(
                _CustomInitForm, {"label_suffix": suffix}, request=None
            )
        assert isinstance(form, _CustomInitForm)
        assert form.label_suffix == suffix

    def test_context_callable_uses_init_kwargs(self, http_request) -> None:
        def factory(request: HttpRequest) -> tuple[type[django_forms.Form], dict]:
            return _CustomInitForm, {"label_suffix": "@"}

        ctx_func = form_action_context_callable(factory)
        request = http_request(method="GET")
        ns = ctx_func(request)
        assert isinstance(ns.form, _CustomInitForm)
        assert ns.form.label_suffix == "@"

    def test_dispatch_uses_init_kwargs_and_skips_get_initial(
        self, http_request
    ) -> None:
        def factory(request: HttpRequest) -> tuple[type[django_forms.Form], dict]:
            return _CustomInitForm, {"label_suffix": "$"}

        captured: dict[str, object] = {}

        def handler(form: _CustomInitForm) -> HttpResponseRedirect:
            captured["form"] = form
            return HttpResponseRedirect("/")

        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="init_kwargs_action",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                form_class=factory,
                public=True,
            )
        )

        post = _origin_post()
        post["name"] = "x"
        request = http_request(method="POST", POST=post, FILES=QueryDict())
        meta = backend.get_meta("init_kwargs_action")
        assert meta is not None
        response = FormActionDispatch.dispatch(
            backend, request, "init_kwargs_action", meta
        )
        assert response.status_code == 302
        bound = captured["form"]
        assert isinstance(bound, _CustomInitForm)
        assert bound.label_suffix == "$"


@pytest.mark.django_db(transaction=True)
class TestDispatchSharedDepCache:
    """Dispatch threads a single dep_cache through factory, handler, and signals."""

    def test_dispatch_attaches_dep_cache_to_request(self, http_request) -> None:
        """``FormActionDispatch.dispatch`` binds a dict as the dep cache of the request."""
        backend = RegistryFormActionBackend()

        def handler() -> str:
            return "ok"

        backend.register_action(
            ActionRegistration(
                name="only_handler",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                public=True,
            )
        )

        post = _origin_post()
        request = http_request(method="POST", POST=post)

        meta = backend.get_meta("only_handler")
        assert meta is not None
        FormActionDispatch.dispatch(backend, request, "only_handler", meta)

        assert isinstance(next_of(request).dep_cache, dict)

    def test_action_dispatched_signal_carries_dep_cache(self, http_request) -> None:
        """``action_dispatched`` payload includes a ``dep_cache`` snapshot."""
        backend = RegistryFormActionBackend()

        def handler(greeting: str = Depends("greeting")) -> str:
            return greeting

        backend.register_action(
            ActionRegistration(
                name="dep_handler",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                public=True,
            )
        )

        seen: dict[str, object] = {}

        def receiver(**kwargs) -> None:
            seen.update(kwargs)

        action_dispatched.connect(receiver)
        try:
            post = _origin_post()
            request = http_request(method="POST", POST=post)
            meta = backend.get_meta("dep_handler")
            assert meta is not None
            with override_dependency("greeting", "hi"):
                FormActionDispatch.dispatch(backend, request, "dep_handler", meta)
        finally:
            action_dispatched.disconnect(receiver)

        assert "dep_cache" in seen
        assert isinstance(seen["dep_cache"], dict)
        assert seen["dep_cache"].get("greeting") == "hi"

    def test_a_sync_action_reads_an_async_named_dependency(self, http_request) -> None:
        """The action stays sync, the async binding it names runs through the bridge."""
        backend = RegistryFormActionBackend()

        async def greeting() -> str:
            return "hi"

        def handler(greeting: str = Depends("async_greeting")) -> HttpResponse:
            return HttpResponse(greeting)

        backend.register_action(
            ActionRegistration(
                name="async_dep_handler",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=handler,
                public=True,
            )
        )
        request = http_request(method="POST", POST=_origin_post())
        meta = backend.get_meta("async_dep_handler")
        assert meta is not None
        with bound_dependency("async_greeting", greeting):
            response = FormActionDispatch.dispatch(
                backend, request, "async_dep_handler", meta
            )

        assert response.content == b"hi"
        assert next_of(request).dep_cache["async_greeting"] == "hi"

    def test_depends_provider_invoked_once_across_phases(self, http_request) -> None:
        """A ``Depends("name")`` shared by factory and handler resolves once."""
        calls = {"n": 0}

        def make_widget() -> str:
            calls["n"] += 1
            return "w"

        class WForm(Form):
            class Meta:
                """Open to everyone on purpose."""

                public = True

            name = django_forms.CharField(max_length=10, required=False)

        def factory(widget: str = Depends("widget")) -> type[Form]:
            assert widget == "w"
            return WForm

        def handler_like(widget: str = Depends("widget")) -> str:
            return widget

        request = http_request(method="POST")
        dep_cache: dict[str, object] = {}
        dep_stack: list[str] = []

        with bound_dependency("widget", make_widget):
            cls, _ = resolve_form_class(factory, request, {}, (dep_cache, dep_stack))
            assert cls is WForm
            resolved = current_resolver().resolve_dependencies(
                handler_like, request=request, _cache=dep_cache, _stack=dep_stack
            )

        assert resolved["widget"] == "w"
        assert calls["n"] == 1

    @pytest.mark.parametrize(
        "run_consumer",
        [_run_component_context, _run_page_context],
        ids=["component_context", "page_context"],
    )
    def test_request_scope_cache_rejoined_by_consumer(
        self, http_request, tmp_path, run_consumer
    ) -> None:
        """Re-render consumers reuse the dep cache of the request over re-resolving."""
        calls = {"n": 0}

        def make_token() -> str:
            calls["n"] += 1
            return "fresh"

        request = http_request(method="POST")
        next_of(request).dep_cache = {"token": "preloaded"}
        with bound_dependency("token", make_token):
            value = run_consumer(tmp_path, request)

        assert value == "preloaded"
        assert calls["n"] == 0


class TestBuildFormNamespaceEdgeCases:
    """build_form_namespace_for_action edge cases."""

    def test_returns_none_when_no_backends_have_action(self, http_request) -> None:
        """Returns None when no backend has meta for the given action."""
        req = http_request(method="GET")
        result = build_form_namespace_for_action("nonexistent_xyz", req)
        assert result is None

    def test_returns_none_when_action_has_no_form_class(self, http_request) -> None:
        """Returns None for a form-less action (handler only, no form_class)."""
        req = http_request(method="GET")
        result = build_form_namespace_for_action("test_no_form", req)
        assert result is None

    def test_returns_namespace_when_action_has_form_class(self, http_request) -> None:
        """Returns a SimpleNamespace with form when action has form_class."""
        req = http_request(method="GET")
        result = build_form_namespace_for_action("simple_form", req)
        assert result is not None
        assert hasattr(result, "form")


@pytest.mark.django_db()
class TestBuildWizardNamespace:
    """build_form_namespace_for_action returns the wizard's form+wizard namespace."""

    def test_wizard_action_yields_form_and_wizard(self, http_request) -> None:
        """A wizard action produces a namespace carrying the current step form."""
        req = http_request(method="GET", resolver_match=None)
        result = build_form_namespace_for_action("dispatch_wizard", req)
        assert result is not None
        assert isinstance(result.form, WizardIdentityStep)
        assert isinstance(result.wizard, DispatchWizard)


@pytest.mark.django_db(transaction=True)
class TestWizardDispatchViaClient:
    """FormWizard step routing, finalisation, and re-render via the test client."""

    def _post_step(
        self,
        client,
        step: str,
        data: dict,
        *,
        action: str = "dispatch_wizard",
        origin: str | None = None,
    ):
        url = form_action_manager.get_action_url(action)
        payload = {
            "_next_form_origin": origin if origin is not None else f"/request/{step}/",
            **data,
        }
        return client.post(url, data=payload, follow=False)

    def test_valid_first_step_redirects_to_next(self, client_no_csrf) -> None:
        """A valid first step advances to the next step via goto."""
        resp = self._post_step(client_no_csrf, "identity", {"name": "Ada"})
        assert resp.status_code == 302
        assert resp.url == "/request/scope/"

    def test_step_url_ignores_the_origin_query_string(self, client_no_csrf) -> None:
        """A query on the origin never leaks into the derived next-step URL."""
        resp = self._post_step(
            client_no_csrf,
            "identity",
            {"name": "Ada"},
            origin="/request/identity/?back=/request/identity/",
        )
        assert resp.status_code == 302
        assert resp.url == "/request/scope/"

    def test_invalid_step_re_renders_page(self, client_no_csrf) -> None:
        """An invalid step re-renders the page and stores nothing."""
        resp = self._post_step(client_no_csrf, "identity", {"name": ""})
        assert resp.status_code == 200
        assert resp["X-Next-Form"] == "invalid"

    def test_last_step_calls_done_with_merged_data(self, client_no_csrf) -> None:
        """The final step finalises with the merged cleaned data and clears storage."""
        DispatchWizard.done_payloads.clear()
        self._post_step(client_no_csrf, "identity", {"name": "Ada"})
        resp = self._post_step(client_no_csrf, "scope", {"scope": "ops"})
        assert resp.status_code == 302
        assert resp.url == "/thanks/"
        assert DispatchWizard.done_payloads == [{"name": "Ada", "scope": "ops"}]

    def test_direct_last_step_post_never_finalises(self, client_no_csrf) -> None:
        """A fresh-session POST to the last step redirects to the first gap."""
        DispatchWizard.done_payloads.clear()
        resp = self._post_step(client_no_csrf, "scope", {"scope": "ops"})
        assert resp.status_code == 302
        assert resp.url == "/request/identity/"
        assert DispatchWizard.done_payloads == []

    def test_rerouted_wizard_finalises_after_filling_the_gap(
        self, client_no_csrf
    ) -> None:
        """A wizard bounced off the last step finalises once every step is stored."""
        DispatchWizard.done_payloads.clear()
        self._post_step(client_no_csrf, "scope", {"scope": "ops"})
        self._post_step(client_no_csrf, "identity", {"name": "Ada"})
        resp = self._post_step(client_no_csrf, "scope", {"scope": "ops"})
        assert resp.status_code == 302
        assert resp.url == "/thanks/"
        assert DispatchWizard.done_payloads == [{"name": "Ada", "scope": "ops"}]

    def test_unknown_step_returns_bad_request(self, client_no_csrf) -> None:
        """A wizard whose current step has no form class returns 400."""

        class EmptyDispatchWizard(FormWizard):
            class Meta:
                """Open to everyone on purpose."""

                public = True
                steps: ClassVar = []

            def done(self, request, cleaned_data) -> HttpResponseRedirect:
                return HttpResponseRedirect("/thanks/")

        url = form_action_manager.get_action_url("empty_dispatch_wizard")
        resp = client_no_csrf.post(
            url, data={"_next_form_origin": "/request/ghost/"}, follow=False
        )
        assert resp.status_code == 400

    def test_missing_origin_returns_bad_request(self, client_no_csrf) -> None:
        """A wizard POST without a valid _next_form_origin returns 400."""
        url = form_action_manager.get_action_url("dispatch_wizard")
        resp = client_no_csrf.post(url, data={"name": "Ada"}, follow=False)
        assert resp.status_code == 400

    @pytest.mark.parametrize(
        ("answer", "status"),
        [
            pytest.param(None, 200, id="none-rerenders"),
            pytest.param(HttpResponseBadRequest("downstream failed"), 400, id="400"),
        ],
    )
    def test_done_finishes_the_run_whatever_its_status(
        self, client_no_csrf, http_request, answer: HttpResponse | None, status: int
    ) -> None:
        class AnsweringDoneWizard(FormWizard):
            class Meta:
                """Open to everyone on purpose."""

                public = True
                steps: ClassVar = [
                    ("identity", WizardIdentityStep),
                    ("scope", WizardScopeStep),
                ]

            def done(self, request, cleaned_data) -> HttpResponse | None:
                return answer

        with capture_signals(wizard_completed) as completed:
            self._post_step(
                client_no_csrf,
                "identity",
                {"name": "Ada"},
                action="answering_done_wizard",
            )
            resp = self._post_step(
                client_no_csrf,
                "scope",
                {"scope": "ops"},
                action="answering_done_wizard",
            )
        assert resp.status_code == status
        merged = [event.kwargs["cleaned_data"] for event in completed.events]
        assert merged == [{"name": "Ada", "scope": "ops"}]
        session_key = client_no_csrf.session.session_key
        store = SessionStore(session_key=session_key)
        req = http_request(method="GET", session=store, resolver_match=None)
        namespace = build_form_namespace_for_action("answering_done_wizard", req)
        assert namespace.form.initial == {}

    def test_back_navigation_prefills_from_storage(
        self, client_no_csrf, http_request
    ) -> None:
        """A revisited step rebuilds its form prefilled from saved data."""
        self._post_step(client_no_csrf, "identity", {"name": "Ada"})
        session_key = client_no_csrf.session.session_key
        store = SessionStore(session_key=session_key)
        req = http_request(method="GET", session=store, resolver_match=None)
        namespace = build_form_namespace_for_action("dispatch_wizard", req)
        assert namespace.form.initial == {"name": "Ada"}

    def test_conditional_step_routing(self, client_no_csrf) -> None:
        """A get_steps override inserts a step the wizard then routes through."""
        ConditionalDispatchWizard.done_payloads.clear()
        first = self._post_step(
            client_no_csrf,
            "identity",
            {"name": "needs-extra"},
            action="conditional_dispatch_wizard",
        )
        assert first.status_code == 302
        assert first.url == "/request/extra/"

    def test_get_form_kwargs_feeds_step_form(self, client_no_csrf) -> None:
        """A get_form_kwargs override supplies the prefix the bound form expects."""
        KwargsDispatchWizard.seen_kwargs.clear()
        resp = self._post_step(
            client_no_csrf,
            "identity",
            {"wiz-name": "Ada"},
            action="kwargs_dispatch_wizard",
        )
        assert resp.status_code == 302
        assert resp.url == "/thanks/"
        assert KwargsDispatchWizard.seen_kwargs[0][0] == "identity"


class PlainIdentityStep(django_forms.Form):
    """First plain-Django step, never registered as an action."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    name = django_forms.CharField(max_length=100)


class PlainScopeStep(django_forms.Form):
    """Second plain-Django step, never registered as an action."""

    class Meta:
        """Open to everyone on purpose."""

        public = True

    scope = django_forms.CharField(max_length=100)


class PlainStepsWizard(FormWizard):
    """Wizard whose steps subclass django.forms.Form directly."""

    class Meta:
        """Two bare Django form steps."""

        public = True

        steps: ClassVar = [("identity", PlainIdentityStep), ("scope", PlainScopeStep)]

    done_payloads: ClassVar[list] = []

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponseRedirect:
        """Record the merged cleaned data and redirect."""
        type(self).done_payloads.append(cleaned_data)
        return HttpResponseRedirect("/thanks/")


def _post_wizard_step(client, action: str, step: str, data: dict):
    url = form_action_manager.get_action_url(action)
    payload = {"_next_form_origin": f"/request/{step}/", **data}
    return client.post(url, data=payload, follow=False)


@pytest.mark.django_db()
class TestWizardWithPlainDjangoSteps:
    """Bare django.forms classes work as wizard steps without registration."""

    def test_plain_steps_are_not_registered_as_actions(self) -> None:
        """A plain Django form step is never added to the action registry."""
        backend = form_action_manager.default_backend
        assert backend.get_meta("plain_identity_step") is None
        assert backend.get_meta("plain_scope_step") is None

    def test_plain_steps_route_and_finalise(self, client_no_csrf) -> None:
        """Plain steps validate, advance, and finalise with merged data."""
        PlainStepsWizard.done_payloads.clear()
        first = _post_wizard_step(
            client_no_csrf, "plain_steps_wizard", "identity", {"name": "Ada"}
        )
        assert first.status_code == 302
        assert first.url == "/request/scope/"
        resp = _post_wizard_step(
            client_no_csrf, "plain_steps_wizard", "scope", {"scope": "ops"}
        )
        assert resp.status_code == 302
        assert resp.url == "/thanks/"
        assert PlainStepsWizard.done_payloads == [{"name": "Ada", "scope": "ops"}]

    def test_plain_step_prefills_from_storage(
        self, client_no_csrf, http_request
    ) -> None:
        """A revisited plain step rebuilds its form prefilled from saved data."""
        _post_wizard_step(
            client_no_csrf, "plain_steps_wizard", "identity", {"name": "Ada"}
        )
        session_key = client_no_csrf.session.session_key
        store = SessionStore(session_key=session_key)
        req = http_request(method="GET", session=store, resolver_match=None)
        namespace = build_form_namespace_for_action("plain_steps_wizard", req)
        assert isinstance(namespace.form, PlainIdentityStep)
        assert namespace.form.initial == {"name": "Ada"}


class InjectedDoneWizard(FormWizard):
    """Wizard whose done pulls a named dependency through the resolver."""

    class Meta:
        """Two ordered steps routed through the wizard backend."""

        public = True

        steps: ClassVar = [("identity", WizardIdentityStep), ("scope", WizardScopeStep)]

    seen: ClassVar[list] = []

    def done(
        self, request: HttpRequest, cleaned_data: dict, token: str = Depends("token")
    ) -> HttpResponseRedirect:
        """Record the resolved arguments and redirect."""
        type(self).seen.append((request is not None, dict(cleaned_data), token))
        return HttpResponseRedirect("/thanks/")


@pytest.mark.django_db()
class TestWizardDoneInjection:
    """`done` resolves through the dependency injector like other callbacks."""

    def test_done_receives_request_and_cleaned_data_by_name(
        self, client_no_csrf
    ) -> None:
        """The classic done(request, cleaned_data) signature keeps resolving."""
        DispatchWizard.done_payloads.clear()
        _post_wizard_step(client_no_csrf, "dispatch_wizard", "identity", {"name": "A"})
        resp = _post_wizard_step(
            client_no_csrf, "dispatch_wizard", "scope", {"scope": "ops"}
        )
        assert resp.status_code == 302
        assert DispatchWizard.done_payloads == [{"name": "A", "scope": "ops"}]

    def test_done_resolves_named_dependencies(self, client_no_csrf) -> None:
        """A Depends default on done resolves through the shared dep cache."""
        InjectedDoneWizard.seen.clear()
        with override_dependency("token", "tkn"):
            _post_wizard_step(
                client_no_csrf, "injected_done_wizard", "identity", {"name": "Ada"}
            )
            resp = _post_wizard_step(
                client_no_csrf, "injected_done_wizard", "scope", {"scope": "ops"}
            )
        assert resp.status_code == 302
        assert InjectedDoneWizard.seen == [
            (True, {"name": "Ada", "scope": "ops"}, "tkn")
        ]

    def test_reserved_cleaned_data_beats_appended_provider(
        self, client_no_csrf
    ) -> None:
        """The reserved cleaned_data context key wins over a same-named provider."""
        provider = DeferringProvider("cleaned_data", {"hijacked": True})
        current_resolver().add_provider(provider)
        DispatchWizard.done_payloads.clear()
        try:
            _post_wizard_step(
                client_no_csrf, "dispatch_wizard", "identity", {"name": "Ada"}
            )
            _post_wizard_step(
                client_no_csrf, "dispatch_wizard", "scope", {"scope": "ops"}
            )
        finally:
            current_resolver().remove_provider(provider)
        assert DispatchWizard.done_payloads == [{"name": "Ada", "scope": "ops"}]

    def test_cleaned_data_is_reserved_not_a_url_kwarg(self) -> None:
        """`cleaned_data` flows through the context, never the URL kwargs."""

        def func(cleaned_data: dict, slug: str) -> None:
            del cleaned_data, slug

        resolved = current_resolver().resolve_dependencies(
            func, request=None, cleaned_data={"a": 1}, slug="x"
        )
        assert resolved == {"cleaned_data": {"a": 1}, "slug": "x"}


@pytest.mark.django_db()
class TestWizardOutcomePayload:
    """Wizard outcomes carry the live wizard instance and the action uid."""

    @staticmethod
    def _recording_backend(outcomes: list) -> RegistryFormActionBackend:
        class RecordingBackend(RegistryFormActionBackend):
            def shape_response(self, request, outcome) -> HttpResponse:
                outcomes.append(outcome)
                return super().shape_response(request, outcome)

        backend = RecordingBackend()
        backend.register_action(
            ActionRegistration(
                name="recorded_wizard",
                file_path=_FAKE_FILE,
                scope="shared",
                wizard_class=DispatchWizard,
                public=True,
            )
        )
        return backend

    @staticmethod
    def _wizard_post(http_request, name: str) -> MagicMock:
        post = QueryDict(mutable=True)
        post["name"] = name
        post["_next_form_origin"] = "/request/identity/"
        return http_request(
            method="POST", POST=post, FILES=None, session=SessionStore()
        )

    def test_wizard_advance_outcome_carries_wizard_and_uid(self, http_request) -> None:
        """A valid non-final step produces a wizard_advance outcome with payload."""
        outcomes: list[ActionOutcome] = []
        backend = self._recording_backend(outcomes)
        request = self._wizard_post(http_request, "Ada")
        meta = backend.get_meta("recorded_wizard")
        assert meta is not None

        response = FormActionDispatch.dispatch(
            backend, request, "recorded_wizard", meta
        )
        assert response.status_code == 302
        outcome = outcomes[-1]
        assert outcome.kind == ActionOutcomeKind.WIZARD_ADVANCE
        assert isinstance(outcome.wizard, DispatchWizard)
        assert outcome.uid == meta.uid
        assert outcome.redirect_to == "/request/scope/"

    def test_wizard_invalid_outcome_carries_wizard(self, http_request) -> None:
        """An invalid step produces an invalid outcome holding the wizard."""
        outcomes: list[ActionOutcome] = []
        backend = self._recording_backend(outcomes)
        request = self._wizard_post(http_request, "")
        meta = backend.get_meta("recorded_wizard")
        assert meta is not None

        response = FormActionDispatch.dispatch(
            backend, request, "recorded_wizard", meta
        )
        assert response.status_code == 200
        assert response["X-Next-Form"] == "invalid"
        assert response["X-Next-Action"] == meta.uid
        outcome = outcomes[-1]
        assert outcome.kind == ActionOutcomeKind.INVALID
        assert isinstance(outcome.wizard, DispatchWizard)


_ACTION_EVENTS: list[str] = []
_ACTION_KINDS: list[RequestKind] = []


def record_action_kind(request: HttpRequest, kind: RequestKind) -> tuple[str, ...]:
    _ACTION_KINDS.append(kind)
    return ()


def _writing_handler(*, status: int = 200, raises: Exception | None = None):
    def handler(request: HttpRequest) -> HttpResponse:
        on_commit(lambda: _ACTION_EVENTS.append("commit"))
        _ACTION_EVENTS.append(f"atomic={connection.in_atomic_block}")
        Group.objects.create(name="from-action")
        if raises is not None:
            raise raises
        return HttpResponse(status=status)

    return handler


def _atomic_meta(handler, **extra: object) -> ActionMeta:
    return ActionMeta(
        name="atomic_probe",
        uid="atomic_probe_uid",
        file_path=_FAKE_FILE,
        scope="shared",
        handler=handler,
        public=True,
        **extra,
    )


def _post(http_request):
    return http_request(method="POST", POST=_origin_post(), FILES=None)


@pytest.mark.django_db(transaction=True)
class TestActionTransaction:
    """Dispatch runs the action in one transaction it opens once access is granted."""

    @pytest.fixture(autouse=True)
    def _clear(self):
        _ACTION_EVENTS.clear()
        _ACTION_KINDS.clear()

    def test_a_post_runs_in_one_transaction_with_the_hook_after_commit(
        self, http_request
    ) -> None:
        meta = _atomic_meta(_writing_handler())
        FormActionDispatch.dispatch(
            RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
        )
        assert _ACTION_EVENTS == ["atomic=True", "commit"]
        assert Group.objects.filter(name="from-action").exists()

    @pytest.mark.parametrize(
        "raises",
        [
            pytest.param(ValueError("action failed"), id="error"),
            pytest.param(ValidationError("action failed"), id="refusal-without-form"),
        ],
    )
    def test_an_exception_rolls_back(self, http_request, raises: Exception) -> None:
        meta = _atomic_meta(_writing_handler(raises=raises))
        with pytest.raises(type(raises), match="action failed"):
            FormActionDispatch.dispatch(
                RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
            )
        assert _ACTION_EVENTS == ["atomic=True"]
        assert not Group.objects.filter(name="from-action").exists()

    @pytest.mark.parametrize("status", [400, 500])
    def test_an_error_response_commits(self, http_request, status: int) -> None:
        meta = _atomic_meta(_writing_handler(status=status))
        response = FormActionDispatch.dispatch(
            RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
        )
        assert response.status_code == status
        assert _ACTION_EVENTS == ["atomic=True", "commit"]
        assert Group.objects.filter(name="from-action").exists()

    def test_atomic_off_leaves_the_action_bare(self, http_request) -> None:
        meta = _atomic_meta(_writing_handler(), atomic=AtomicOverride(atomic=False))
        FormActionDispatch.dispatch(
            RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
        )
        assert _ACTION_EVENTS == ["commit", "atomic=False"]

    def test_the_rule_hears_the_action_kind(self, http_request) -> None:
        meta = _atomic_meta(_writing_handler())
        rule = "tests.forms.test_dispatch.record_action_kind"
        framework = {**settings.NEXT_FRAMEWORK, "TRANSACTIONS": {"RULE": rule}}
        with override_settings(NEXT_FRAMEWORK=framework):
            FormActionDispatch.dispatch(
                RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
            )
        assert _ACTION_KINDS == [RequestKind.ACTION]
        assert _ACTION_EVENTS == ["commit", "atomic=False"]

    def test_a_bad_request_leaves_no_transaction_open(self, http_request) -> None:
        meta = _atomic_meta(_writing_handler())
        request = http_request(method="POST", POST=QueryDict(), FILES=None)
        with pytest.raises(BadRequest, match=MISSING_ORIGIN):
            FormActionDispatch.dispatch(
                RegistryFormActionBackend(), request, "atomic_probe", meta
            )
        assert not connection.in_atomic_block
        assert _ACTION_EVENTS == []

    @pytest.mark.parametrize("atomic_requests", [True, False])
    def test_the_action_view_runs_in_one_transaction(
        self, http_request, *, atomic_requests: bool
    ) -> None:
        backend = RegistryFormActionBackend()
        backend.register_action(
            ActionRegistration(
                name="atomic_probe",
                file_path=_FAKE_FILE,
                scope="shared",
                handler=_writing_handler(),
                public=True,
            )
        )
        meta = backend.get_meta("atomic_probe")
        assert meta is not None
        with patch.dict(
            connections.settings["default"], {"ATOMIC_REQUESTS": atomic_requests}
        ):
            view = BaseHandler().make_view_atomic(backend._action_view)
        request = _post(http_request)
        request._dont_enforce_csrf_checks = True
        view(request, uid=meta.uid)
        assert view is backend._action_view
        assert _ACTION_EVENTS == ["atomic=True", "commit"]


class _RecordingGroupForm(ModelForm):
    """A model form whose `on_valid` records the transaction it ran in."""

    class Meta:
        abstract = True
        public = True
        model = Group
        fields = ("name",)

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        transaction.on_commit(lambda: _ACTION_EVENTS.append("commit"))
        _ACTION_EVENTS.append(f"atomic={connection.in_atomic_block}")
        self.save()
        return HttpResponseRedirect("/")


@pytest.mark.django_db(transaction=True)
class TestFormClassTransaction:
    """A form registered through its own `Meta` steers its transaction with `atomic`."""

    @pytest.fixture(autouse=True)
    def _clear(self):
        _ACTION_EVENTS.clear()

    def _submit(self, client_no_csrf, action_name: str) -> None:
        url = form_action_manager.get_action_url(action_name)
        response = client_no_csrf.post(
            url, data={"name": "from-form", ORIGIN_FIELD_NAME: "/"}
        )
        assert response.status_code == 302
        assert Group.objects.filter(name="from-form").exists()

    def test_the_default_runs_the_handler_in_one_transaction(
        self, client_no_csrf
    ) -> None:
        class DefaultTransactionForm(_RecordingGroupForm):
            class Meta(_RecordingGroupForm.Meta):
                abstract = False

        self._submit(client_no_csrf, "default_transaction_form")
        assert _ACTION_EVENTS == ["atomic=True", "commit"]

    def test_atomic_false_runs_the_handler_in_autocommit(self, client_no_csrf) -> None:
        class AutocommitForm(_RecordingGroupForm):
            class Meta(_RecordingGroupForm.Meta):
                abstract = False
                atomic = False

        self._submit(client_no_csrf, "autocommit_form")
        assert _ACTION_EVENTS == ["commit", "atomic=False"]


_LAZY_ACTION = AtomicOverride(atomic=WRITES)


async def _async_group() -> str:
    await Group.objects.acreate(name="from-dependency")
    return "written"


def _async_writing_handler(*, fail: bool = False):
    def handler(written: str = Depends("async_group")) -> HttpResponse:
        _ACTION_EVENTS.append(f"{written} atomic={connection.in_atomic_block}")
        if fail:
            msg = "action failed"
            raise ValueError(msg)
        return HttpResponse()

    return handler


@pytest.mark.django_db(transaction=True)
class TestLazyActionTransaction:
    """A `"writes"` action opens its transaction at its first write, sync or async."""

    @pytest.fixture(autouse=True)
    def _clear(self):
        _ACTION_EVENTS.clear()

    def test_a_hook_before_the_write_waits_for_the_commit(self, http_request) -> None:
        meta = _atomic_meta(_writing_handler(), atomic=_LAZY_ACTION)
        FormActionDispatch.dispatch(
            RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
        )
        assert _ACTION_EVENTS == ["atomic=True", "commit"]
        assert Group.objects.filter(name="from-action").exists()

    def test_a_failure_after_the_write_rolls_back(self, http_request) -> None:
        meta = _atomic_meta(
            _writing_handler(raises=ValueError("action failed")), atomic=_LAZY_ACTION
        )
        with pytest.raises(ValueError, match="action failed"):
            FormActionDispatch.dispatch(
                RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
            )
        assert not Group.objects.filter(name="from-action").exists()

    @pytest.mark.parametrize("fail", [False, True])
    def test_an_async_dependency_writes_inside_the_transaction(
        self, http_request, *, fail: bool
    ) -> None:
        meta = _atomic_meta(_async_writing_handler(fail=fail), atomic=_LAZY_ACTION)
        with bound_dependency("async_group", _async_group):
            try:
                FormActionDispatch.dispatch(
                    RegistryFormActionBackend(),
                    _post(http_request),
                    "atomic_probe",
                    meta,
                )
            except ValueError:
                assert fail
        assert _ACTION_EVENTS == ["written atomic=True"]
        assert Group.objects.filter(name="from-dependency").exists() is not fail
        assert connection.execute_wrappers == []


def test_a_query_free_lazy_action_needs_no_database(http_request) -> None:
    def handler() -> HttpResponse:
        return HttpResponse("done")

    meta = _atomic_meta(handler)
    framework = {**settings.NEXT_FRAMEWORK, "TRANSACTIONS": {"UNSAFE": WRITES}}
    with override_settings(NEXT_FRAMEWORK=framework):
        response = FormActionDispatch.dispatch(
            RegistryFormActionBackend(), _post(http_request), "atomic_probe", meta
        )
    assert response.content == b"done"


class TestActionTransactionWiring:
    def test_a_get_is_refused_before_the_transaction_decision(
        self, http_request, monkeypatch
    ) -> None:
        opened: list[object] = []
        monkeypatch.setattr(
            transaction, "atomic", lambda *args, **kwargs: opened.append(kwargs)
        )
        meta = _atomic_meta(_writing_handler(), atomic=AtomicOverride(atomic=True))
        with (
            override_settings(NEXT_FRAMEWORK={"TRANSACTIONS": {"SAFE": True}}),
            patch("next.forms.dispatch.atomic_scope") as decide,
        ):
            response = FormActionDispatch.dispatch(
                RegistryFormActionBackend(),
                http_request(method="GET"),
                "atomic_probe",
                meta,
            )
        assert response.status_code == 405
        assert response["Allow"] == "POST"
        decide.assert_not_called()
        assert opened == []

    def test_atomic_requests_on_two_aliases_leaves_the_action_view_unwrapped(
        self, monkeypatch
    ) -> None:
        declared = {"ATOMIC_REQUESTS": True}
        monkeypatch.setattr(
            connections, "settings", {"default": declared, "replica": declared}
        )
        view = RegistryFormActionBackend()._action_view
        assert BaseHandler().make_view_atomic(view) is view


class _NameForm(Form):
    """A form the refusal tests bind."""

    class Meta:
        """Unregistered, the tests build its action themselves."""

        abstract = True

    name = django_forms.CharField(max_length=5)


_NameRows = django_forms.formset_factory(_NameForm)


def _refusing_handler(request: HttpRequest, form: _NameForm) -> HttpResponse:
    Group.objects.create(name="from-action")
    raise ValidationError({"name": "Taken"})


def _named_post(http_request, name: str, origin: str = "/"):
    post = _origin_post(origin)
    post["name"] = name
    return http_request(method="POST", POST=post, FILES=None)


class TestRefusalErrors:
    """A refusal lands on the bound form, a key it lacks as a non-field error."""

    @pytest.mark.parametrize(
        ("error", "errors"),
        [
            pytest.param("Sold out", {"__all__": ["Sold out"]}, id="message"),
            pytest.param({"name": "Taken"}, {"name": ["Taken"]}, id="field"),
            pytest.param({"plan": "Gone"}, {"__all__": ["Gone"]}, id="other-field"),
        ],
    )
    def test_a_form_takes_the_error(self, error: object, errors: dict) -> None:
        form = _NameForm({"name": "Ada"})
        assert form.is_valid()
        lay_error(form, ValidationError(error))
        assert form.errors == errors

    def test_a_formset_takes_every_message_among_its_non_form_errors(self) -> None:
        rows = _NameRows(
            {"form-TOTAL_FORMS": "1", "form-INITIAL_FORMS": "0", "form-0-name": "Ada"}
        )
        assert rows.is_valid()
        lay_error(rows, ValidationError({"name": "Taken", "plan": "Gone"}))
        assert rows.non_form_errors() == ["Taken", "Gone"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("atomic", "kept"),
    [
        pytest.param(True, False, id="atomic"),
        pytest.param(WRITES, False, id="writes"),
        pytest.param(False, True, id="autocommit"),
    ],
)
def test_a_refusal_answers_invalid_after_its_transaction(
    http_request, atomic: object, *, kept: bool
) -> None:
    meta = _atomic_meta(
        _refusing_handler, form_class=_NameForm, atomic=AtomicOverride(atomic=atomic)
    )
    with capture_signals(form_validation_failed) as failed:
        response = FormActionDispatch.dispatch(
            RegistryFormActionBackend(),
            _named_post(http_request, "Ada"),
            "atomic_probe",
            meta,
        )
    assert response.status_code == 200
    assert response["X-Next-Form"] == "invalid"
    assert [event.kwargs["field_names"] for event in failed] == [("name",)]
    assert Group.objects.filter(name="from-action").exists() is kept


class _AnsweringForm(Form):
    """A form whose `on_invalid` answers what the test asks for."""

    class Meta:
        """Unregistered, the tests build its action themselves."""

        abstract = True

    name = django_forms.CharField(max_length=5)
    answer: ClassVar[list[object]] = [None]
    seen: ClassVar[list[tuple[str, str]]] = []

    def on_invalid(
        self, request: HttpRequest, step: str, token: str = Depends("token")
    ) -> HttpResponse | str | None:
        type(self).seen.append((step, token))
        return self.answer[0]


def _answering_handler(
    form: _AnsweringForm, token: str = Depends("token")
) -> HttpResponse:
    if form.cleaned_data["name"] == "Bo":
        msg = "Sold out"
        raise ValidationError(msg)
    return HttpResponse("saved")


class _AnsweringWizard(FormWizard):
    """One step whose form answers its own failure."""

    class Meta:
        """Unregistered, the tests build its action themselves."""

        abstract = True
        steps: ClassVar = [("identity", _AnsweringForm)]

    def done(self, request: HttpRequest, cleaned_data: dict) -> HttpResponse:
        return HttpResponse("done")


_INVALID_ORIGIN = "/request/identity/"


@pytest.mark.django_db()
class TestOnInvalidHook:
    """`on_invalid` answers every invalid outcome once the transaction closed."""

    @pytest.fixture(autouse=True)
    def token_calls(self) -> Generator[list[str], None, None]:
        _AnsweringForm.answer[0] = None
        _AnsweringForm.seen.clear()
        calls: list[str] = []

        def token() -> str:
            calls.append("token")
            return "tkn"

        with bound_dependency("token", token):
            yield calls

    def _dispatch(self, http_request, name: str, **declared: object) -> HttpResponse:
        meta = _atomic_meta(declared.pop("handler", None), **declared)
        request = _named_post(http_request, name, _INVALID_ORIGIN)
        return FormActionDispatch.dispatch(
            RegistryFormActionBackend(), request, "atomic_probe", meta
        )

    @pytest.mark.parametrize(
        ("name", "declared"),
        [
            pytest.param(
                "toolong",
                {"form_class": _AnsweringForm, "handler": _answering_handler},
                id="invalid-field",
            ),
            pytest.param(
                "Bo",
                {"form_class": _AnsweringForm, "handler": _answering_handler},
                id="refusal",
            ),
            pytest.param("toolong", {"wizard_class": _AnsweringWizard}, id="wizard"),
        ],
    )
    def test_the_hook_answers_every_invalid_outcome(
        self, http_request, token_calls: list[str], name: str, declared: dict
    ) -> None:
        _AnsweringForm.answer[0] = HttpResponse("answered", status=422)
        response = self._dispatch(http_request, name, **declared)
        assert (response.status_code, response.content) == (422, b"answered")
        assert _AnsweringForm.seen == [("identity", "tkn")]
        assert token_calls == ["token"]

    @pytest.mark.parametrize(
        ("answer", "status", "body", "invalid"),
        [
            pytest.param("plain", 200, b"plain", False, id="str"),
            pytest.param(None, 200, None, True, id="none"),
        ],
    )
    def test_a_plain_answer_is_coerced_and_none_leaves_the_shaper(
        self,
        http_request,
        answer: str | None,
        status: int,
        body: bytes | None,
        *,
        invalid: bool,
    ) -> None:
        _AnsweringForm.answer[0] = answer
        response = self._dispatch(
            http_request,
            "toolong",
            form_class=_AnsweringForm,
            handler=_answering_handler,
        )
        assert response.status_code == status
        assert (response.get("X-Next-Form") == "invalid") is invalid
        if body is not None:
            assert response.content == body

    @pytest.mark.parametrize(
        ("form_class", "declared"),
        [
            pytest.param(Form, False, id="form"),
            pytest.param(ModelForm, False, id="model-form"),
            pytest.param(_AnsweringForm, True, id="override"),
        ],
    )
    def test_the_flag_follows_the_override(
        self, form_class: type, *, declared: bool
    ) -> None:
        assert form_class._has_on_invalid is declared

    def test_the_base_hook_answers_nothing(self, http_request) -> None:
        assert Form().on_invalid(http_request()) is None
