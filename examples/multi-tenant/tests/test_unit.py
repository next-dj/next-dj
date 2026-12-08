import logging
from collections.abc import Callable
from unittest.mock import Mock

import pytest
from django.core.management import call_command
from django.http import HttpRequest, QueryDict
from django.test import override_settings
from next_dj_examples_shared.markup import render_markdown
from notes.backends import TenantPrefixAssetBackend
from notes.context_processors import tenant_theme
from notes.demo import DEMO_TENANTS, seed_demo
from notes.deps import scope
from notes.middleware import TenantMiddleware, attach_tenant, get_active_tenant
from notes.models import Note, Tenant
from notes.signals import _on_form_access_denied
from notes.themes import (
    DEFAULT_ACCENT,
    THEME_STYLESHEETS,
    TenantTheme,
    accent_color,
    theme_stylesheet,
)


pytestmark = pytest.mark.django_db


def _tenant_request(**overrides) -> HttpRequest:
    request = HttpRequest()
    tenant = Tenant(**{"slug": "acme", "name": "Acme", **overrides})
    attach_tenant(request, tenant)
    return request


def _capturing_next() -> tuple[dict[str, object], Callable[[HttpRequest], object]]:
    captured: dict[str, object] = {}

    def _next(request: HttpRequest) -> object:
        captured["tenant"] = get_active_tenant(request)
        return Mock(status_code=200)

    return captured, _next


@pytest.fixture()
def tenant_request() -> Callable[..., HttpRequest]:
    return _tenant_request


@pytest.fixture()
def payer_tenant() -> Tenant:
    return Tenant.objects.create(slug="payer", name="Payer")


class TestTenantModelStr:
    """Model `__str__` surfaces friendly identifiers."""

    def test_tenant_str_carries_name_and_slug(self) -> None:
        tenant = Tenant(slug="acme", name="Acme Industries")
        rendered = str(tenant)
        assert "Acme Industries" in rendered
        assert "acme" in rendered

    @pytest.mark.django_db()
    def test_note_str_carries_tenant_and_title(self) -> None:
        tenant = Tenant.objects.create(slug="zeta", name="Zeta")
        note = Note.objects.create(tenant=tenant, title="hello")
        assert str(note) == "zeta/hello"


class TestTenantMiddleware:
    """`TenantMiddleware` enforces the X-Tenant contract with a DEBUG affordance."""

    def _request(
        self,
        *,
        path: str = "/notes/",
        meta: dict[str, str] | None = None,
        get: QueryDict | None = None,
        cookies: dict[str, str] | None = None,
    ) -> HttpRequest:
        request = HttpRequest()
        request.method = "GET"
        request.path = path
        request.META.update(meta or {})
        if get is not None:
            request.GET = get
        request.COOKIES.update(cookies or {})
        return request

    @override_settings(DEBUG=False)
    def test_missing_header_returns_400(self) -> None:
        middleware = TenantMiddleware(Mock())
        response = middleware(self._request())
        assert response.status_code == 400

    @pytest.mark.django_db()
    @override_settings(DEBUG=False)
    def test_unknown_tenant_returns_404(self) -> None:
        middleware = TenantMiddleware(Mock())
        response = middleware(self._request(meta={"HTTP_X_TENANT": "nope"}))
        assert response.status_code == 404

    @pytest.mark.django_db()
    @override_settings(DEBUG=False)
    def test_unknown_slug_body_never_repeats_the_slug(self) -> None:
        """Echoing the slug would enumerate tenants and inject HTML into the body."""
        middleware = TenantMiddleware(Mock())
        forged = "<script>alert(1)</script>"
        response = middleware(self._request(meta={"HTTP_X_TENANT": forged}))
        assert response.status_code == 404
        assert response.content == b"Unknown tenant."

    @override_settings(DEBUG=False)
    def test_missing_tenant_body_is_fixed_in_production(self) -> None:
        middleware = TenantMiddleware(Mock())
        response = middleware(self._request())
        assert response.content == b"Missing X-Tenant header."

    @override_settings(DEBUG=True)
    def test_missing_tenant_body_names_the_affordance_only_in_debug(self) -> None:
        middleware = TenantMiddleware(Mock())
        response = middleware(self._request())
        assert response.content.startswith(b"Missing X-Tenant header.")
        assert b"?tenant=<slug>" in response.content

    @pytest.mark.django_db()
    @override_settings(DEBUG=True)
    def test_debug_redirect_cannot_leave_the_site(self, payer_tenant: Tenant) -> None:
        """A `//host/...` path would otherwise redirect off-site protocol-relatively."""
        request = self._request(
            path="//evil.example.com/", get=QueryDict(f"tenant={payer_tenant.slug}")
        )
        middleware = TenantMiddleware(Mock())
        response = middleware(request)
        assert response.status_code == 302
        assert response.url == "/"

    @pytest.mark.django_db()
    @override_settings(DEBUG=False)
    def test_header_attaches_tenant_and_calls_next(self, payer_tenant: Tenant) -> None:
        captured, _next = _capturing_next()
        middleware = TenantMiddleware(_next)
        middleware(self._request(meta={"HTTP_X_TENANT": payer_tenant.slug}))
        assert isinstance(captured["tenant"], Tenant)
        assert captured["tenant"] == payer_tenant

    @pytest.mark.django_db()
    @override_settings(DEBUG=False)
    def test_query_fallback_disabled_in_production(self, payer_tenant: Tenant) -> None:
        request = self._request(get=QueryDict(f"tenant={payer_tenant.slug}"))
        middleware = TenantMiddleware(Mock())
        response = middleware(request)
        assert response.status_code == 400

    @pytest.mark.django_db()
    @override_settings(DEBUG=True)
    def test_debug_query_redirects_with_cookie(self, payer_tenant: Tenant) -> None:
        request = self._request(get=QueryDict(f"tenant={payer_tenant.slug}"))
        middleware = TenantMiddleware(Mock())
        response = middleware(request)
        assert response.status_code == 302
        assert response.url == "/notes/"
        assert response.cookies["next_tenant"].value == payer_tenant.slug

    @pytest.mark.django_db()
    @override_settings(DEBUG=True)
    def test_debug_cookie_used_when_header_missing(self, payer_tenant: Tenant) -> None:
        captured, _next = _capturing_next()
        middleware = TenantMiddleware(_next)
        middleware(self._request(cookies={"next_tenant": payer_tenant.slug}))
        assert captured["tenant"] == payer_tenant

    @pytest.mark.django_db()
    @override_settings(DEBUG=True)
    def test_unknown_cookie_clears_itself(self) -> None:
        """Stale `next_tenant` cookie is cleared so the user is not stuck on 404."""
        middleware = TenantMiddleware(Mock())
        response = middleware(self._request(cookies={"next_tenant": "ghost"}))
        assert response.status_code == 404
        cookie = response.cookies["next_tenant"]
        assert cookie.value == ""
        assert cookie["max-age"] == 0


class TestScopeDependency:
    """The `scope` dependency hands `visible_to` the tenant of the request."""

    def test_scope_is_the_request_tenant(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        request = tenant_request()
        assert scope(request) is request.tenant

    def test_scope_is_none_without_a_tenant(self) -> None:
        assert scope(HttpRequest()) is None


class TestNoteVisibility:
    """`Note.objects.visible_to` narrows every note read to one tenant."""

    def test_tenant_sees_only_its_own_notes(self, payer_tenant: Tenant) -> None:
        other = Tenant.objects.create(slug="other", name="Other")
        own = Note.objects.create(tenant=payer_tenant, title="own")
        Note.objects.create(tenant=other, title="foreign")
        assert list(Note.objects.visible_to(payer_tenant)) == [own]

    def test_no_tenant_sees_no_note(self, payer_tenant: Tenant) -> None:
        Note.objects.create(tenant=payer_tenant, title="own")
        assert not Note.objects.visible_to(None).exists()


class TestShippedThemes:
    """The theme table is the only source of a stylesheet reference."""

    @pytest.mark.parametrize(
        ("key", "expected"),
        [(TenantTheme.ACME, "notes/css/acme.css"), (TenantTheme.SHARED, "")],
        ids=["acme", "shared"],
    )
    def test_known_key_maps_to_a_shipped_reference(self, key, expected) -> None:
        assert theme_stylesheet(key) == expected

    @pytest.mark.parametrize(
        "stored",
        [
            "",
            "midnight",
            "https://evil.test/x.css",
            "../../media/uploads/evil.css",
            "data:text/css,body{background:url('https://evil.test/beacon')}",
        ],
        ids=["empty", "unknown_key", "absolute_url", "traversal", "data_uri"],
    )
    def test_unknown_key_falls_back_to_the_shared_default(self, stored: str) -> None:
        assert theme_stylesheet(stored) == THEME_STYLESHEETS[TenantTheme.SHARED]

    def test_hex_accent_passes_through(self) -> None:
        assert accent_color("#2563eb") == "#2563eb"

    @pytest.mark.parametrize(
        "stored",
        ["", "red", "#2563eb;background:url(https://evil.test/beacon)"],
        ids=["empty", "keyword", "extra_declaration"],
    )
    def test_other_accent_shapes_fall_back(self, stored: str) -> None:
        assert accent_color(stored) == DEFAULT_ACCENT


class TestTenantTheme:
    """`tenant_theme` maps the active tenant to CSS variables."""

    def test_returns_empty_dict_when_request_has_no_tenant(self) -> None:
        request = HttpRequest()
        assert tenant_theme(request) == {
            "tenant_theme": {},
            "tenant_theme_css": "",
            "tenant_stylesheet": "",
        }

    def test_returns_css_variables_for_known_tenant(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        request = tenant_request(primary_color="#2563eb")
        result = tenant_theme(request)
        assert result["tenant_theme"] == {"--tenant-accent": "#2563eb"}
        assert "#2563eb" in result["tenant_theme_css"]

    def test_maps_the_stored_key_to_a_shipped_stylesheet(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        request = tenant_request(theme=TenantTheme.ACME)
        assert tenant_theme(request)["tenant_stylesheet"] == "notes/css/acme.css"

    def test_tampered_key_yields_the_shared_default(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        request = tenant_request(theme="https://evil.test/x.css")
        result = tenant_theme(request)
        assert result["tenant_stylesheet"] == THEME_STYLESHEETS[TenantTheme.SHARED]

    def test_tampered_accent_yields_the_default_colour(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        request = tenant_request(primary_color="red;background:url(https://evil.test)")
        result = tenant_theme(request)
        assert result["tenant_theme_css"] == f"--tenant-accent:{DEFAULT_ACCENT}"


class TestTenantPrefixAssetBackend:
    """The custom backend rewrites URLs only when a tenant is in scope."""

    def test_no_request_returns_url_unchanged(self) -> None:
        backend = TenantPrefixAssetBackend()
        assert backend.asset_url("/static/next/a.css", request=None) == (
            "/static/next/a.css"
        )

    def test_request_without_tenant_returns_url_unchanged(self) -> None:
        backend = TenantPrefixAssetBackend()
        assert backend.asset_url("/static/next/a.css", request=HttpRequest()) == (
            "/static/next/a.css"
        )

    def test_request_with_tenant_prepends_prefix(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        backend = TenantPrefixAssetBackend()
        url = backend.asset_url("/static/next/a.js", request=tenant_request())
        assert url == "/_t/acme/static/next/a.js"

    def test_absolute_external_url_passes_through(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        backend = TenantPrefixAssetBackend()
        url = backend.asset_url(
            "https://cdn.example.com/x.css", request=tenant_request()
        )
        assert url == "https://cdn.example.com/x.css"

    def test_rendered_tags_still_use_the_default_markup(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        """Markup stays the default, the prefix is applied by the pipeline."""
        backend = TenantPrefixAssetBackend()
        request = tenant_request()
        assert backend.render_link_tag("/x.css", request=request) == (
            '<link rel="stylesheet" href="/x.css">'
        )

    def test_rendered_tag_escapes_the_url(
        self, tenant_request: Callable[..., HttpRequest]
    ) -> None:
        """A rewritten URL is escaped into the tag the pipeline splices in."""
        backend = TenantPrefixAssetBackend()
        tag = backend.render_script_tag('/x.js?a=1&b="2"', request=tenant_request())
        assert tag == '<script src="/x.js?a=1&amp;b=&quot;2&quot;"></script>'


class TestNoteCardComponent:
    """`note_card` derives an excerpt for the listing."""

    def test_excerpt_truncates_long_body(self, next_client, payer_tenant) -> None:
        Note.objects.create(tenant=payer_tenant, title="long", body="x" * 200)
        body = next_client.get("/notes/", HTTP_X_TENANT="payer").content.decode()
        assert "x" * 139 + "…" in body
        assert "x" * 140 not in body

    def test_excerpt_returns_short_body_unchanged(
        self, next_client, payer_tenant
    ) -> None:
        Note.objects.create(tenant=payer_tenant, title="short", body="hello body")
        body = next_client.get("/notes/", HTTP_X_TENANT="payer").content.decode()
        assert "hello body" in body
        assert "…" not in body


class TestFormAccessDeniedReceiver:
    """`_on_form_access_denied` logs the denied action, layer, reason, and tenant."""

    def test_receiver_logs_tenant_slug_from_request(
        self,
        caplog: pytest.LogCaptureFixture,
        tenant_request: Callable[..., HttpRequest],
    ) -> None:
        request = tenant_request()
        with caplog.at_level(logging.WARNING, logger="notes.access"):
            _on_form_access_denied(
                action_name="note_edit_form",
                layer="object",
                reason="raised",
                request=request,
            )
        record = caplog.records[0]
        assert record.levelno == logging.WARNING
        message = record.getMessage()
        assert "action=note_edit_form" in message
        assert "layer=object" in message
        assert "reason=raised" in message
        assert "tenant=acme" in message

    def test_receiver_falls_back_when_request_has_no_tenant(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="notes.access"):
            _on_form_access_denied(
                action_name="note_edit_form",
                layer="view",
                reason="denied",
                request=HttpRequest(),
            )
        assert "tenant=unknown" in caplog.records[0].getMessage()


UNSAFE_MARKDOWN = {
    "plain": "[click](javascript:alert(1))",
    "newline": "[click](java\nscript:alert(1))",
    "carriage-return": "[click](java\rscript:alert(1))",
    "control-prefix": "[click](\x01javascript:alert(1))",
    "image": "![click](javascript:alert(1))",
    "data-image": "![click](data:image/svg+xml,<svg onload=alert(1)>)",
    "raw-script": "<script>alert(1)</script>",
    "raw-handler": "<img src=x onerror=alert(1)>",
    "raw-style": "<p style='position:fixed'>x</p>",
    "raw-class": "<code class='fixed inset-0'>x</code>",
}


class TestMarkdownRender:
    """`render_markdown` produces allowlisted preview HTML for the note form pane."""

    def test_empty_body_returns_placeholder(self) -> None:
        rendered = render_markdown("")
        assert "Nothing to preview yet" in str(rendered)

    def test_body_renders_to_html(self) -> None:
        rendered = str(render_markdown("# Heading\n\nbody"))
        assert "<h1>Heading</h1>" in rendered
        assert "<p>body</p>" in rendered

    @pytest.mark.parametrize("source", UNSAFE_MARKDOWN.values(), ids=UNSAFE_MARKDOWN)
    def test_no_script_vector_survives(self, source: str) -> None:
        rendered = str(render_markdown(source))
        assert "script" not in rendered
        assert "data:" not in rendered
        assert "onerror" not in rendered
        assert "style=" not in rendered
        assert "class=" not in rendered
        assert "\x01" not in rendered

    def test_a_dropped_link_keeps_its_text(self) -> None:
        rendered = str(render_markdown("[click](java\nscript:alert(1))"))
        assert rendered == '<p><a rel="noopener noreferrer">click</a></p>'

    def test_safe_markdown_features_still_work(self) -> None:
        """Headings, fenced code, tables and ordinary links keep working."""
        rendered = str(
            render_markdown(
                "# Heading\n\n```py\nprint(1)\n```\n\n"
                "[ok](https://example.com) [rel](/notes/) [mail](mailto:a@example.com)"
                "\n\n| a |\n|:-:|\n| 1 |"
            )
        )
        assert "<h1>Heading</h1>" in rendered
        assert '<pre><code class="language-py">' in rendered
        assert 'href="https://example.com"' in rendered
        assert 'href="/notes/"' in rendered
        assert 'href="mailto:a@example.com"' in rendered
        assert '<th style="text-align: center;">a</th>' in rendered


class TestDemoSeed:
    """The demo dataset lives in a seed module rather than a data migration."""

    def test_command_creates_tenants_notes_and_the_lock(self) -> None:
        call_command("seed_demo")
        assert set(Tenant.objects.values_list("slug", flat=True)) == {"acme", "globex"}
        assert Note.objects.count() == 3
        locked = Note.objects.get(tenant__slug="acme", title="Status update")
        assert locked.locked is True

    def test_seeding_twice_keeps_one_copy(self, demo_data) -> None:
        seed_demo()
        assert Tenant.objects.count() == len(DEMO_TENANTS)
        assert Note.objects.count() == 3

    def test_seeded_themes_name_shipped_keys(self, demo_data) -> None:
        stored = set(Tenant.objects.values_list("theme", flat=True))
        assert stored <= set(THEME_STYLESHEETS)
