from __future__ import annotations

import re
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from notes.models import Note, Tenant
from notes.themes import DEFAULT_ACCENT

from next.testing import assert_metadata, envelope_of, find_form, hidden_fields


pytestmark = pytest.mark.django_db

BUILD_ID = settings.ASSET_BUILD_ID


if TYPE_CHECKING:
    from next.testing import NextClient


@pytest.fixture()
def acme(demo_data) -> Tenant:
    return Tenant.objects.get(slug="acme")


@pytest.fixture()
def globex(demo_data) -> Tenant:
    return Tenant.objects.get(slug="globex")


@pytest.fixture()
def acme_note(acme: Tenant) -> Note:
    return Note.objects.get(tenant=acme, title="Welcome to Acme")


@pytest.fixture()
def locked_acme_note(acme: Tenant) -> Note:
    return Note.objects.get(tenant=acme, title="Status update")


class TestTenantContract:
    """Production contract is the X-Tenant header."""

    @override_settings(DEBUG=False)
    def test_missing_header_returns_400(self, next_client: NextClient) -> None:
        response = next_client.get("/notes/")
        assert response.status_code == 400

    @pytest.mark.parametrize(
        ("slug", "visible", "hidden"),
        [
            ("acme", "Welcome to Acme", "Globex roadmap"),
            ("globex", "Globex roadmap", "Welcome to Acme"),
        ],
        ids=["acme", "globex"],
    )
    @override_settings(DEBUG=False)
    def test_header_lists_only_that_tenants_notes(
        self, next_client: NextClient, demo_data, slug, visible, hidden
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT=slug)
        assert response.status_code == 200
        body = response.content.decode()
        assert visible in body
        assert hidden not in body

    @override_settings(DEBUG=False)
    def test_landing_page_renders_with_recent_notes(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        """`recent_notes` populates the landing card for the active tenant."""
        response = next_client.get("/", HTTP_X_TENANT="acme")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Welcome to Acme" in body


class TestRefusalsDoNotReflectInput:
    """Every refusal answers with a fixed body, never with the submitted slug."""

    @override_settings(DEBUG=False)
    def test_unknown_header_slug_is_not_echoed(self, next_client: NextClient) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="<script>alert(1)</script>")
        assert response.status_code == 404
        assert response.content == b"Unknown tenant."

    @override_settings(DEBUG=True)
    def test_unknown_query_slug_is_not_echoed(self, next_client: NextClient) -> None:
        response = next_client.get("/notes/?tenant=%3Cscript%3E")
        assert response.status_code == 404
        assert response.content == b"Unknown tenant."

    @override_settings(DEBUG=True)
    def test_unknown_cookie_slug_is_not_echoed(self, next_client: NextClient) -> None:
        next_client.cookies["next_tenant"] = "ghost"
        response = next_client.get("/notes/")
        assert response.status_code == 404
        assert response.content == b"Unknown tenant."


class TestTenantPrefixIsNotABypass:
    """The `/_t/` early return reaches static files only, never a page."""

    @override_settings(DEBUG=False)
    def test_prefix_does_not_expose_a_page(
        self, next_client: NextClient, demo_data
    ) -> None:
        response = next_client.get("/_t/acme/notes/")
        assert response.status_code == 404
        assert b"Welcome to Acme" not in response.content


class TestTenantTheme:
    """The tenant_theme context processor surfaces the primary color."""

    @pytest.mark.parametrize(
        ("slug", "accent"),
        [("acme", "#2563eb"), ("globex", "#16a34a")],
        ids=["acme", "globex"],
    )
    @override_settings(DEBUG=False)
    def test_tenant_color_present_in_html(
        self, next_client: NextClient, demo_data, slug, accent
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT=slug)
        body = response.content.decode()
        assert f"--tenant-accent:{accent}" in body


class TestTenantPrefixStatic:
    """Static asset URLs are rewritten with the per-tenant prefix."""

    @pytest.mark.parametrize("slug", ["acme", "globex"])
    @override_settings(DEBUG=False)
    def test_static_urls_carry_the_tenant_prefix(
        self, next_client: NextClient, demo_data, slug
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT=slug)
        body = response.content.decode()
        assert f"/_t/{slug}/static/next/" in body

    @override_settings(DEBUG=False)
    def test_runtime_bundle_carries_the_tenant_prefix(
        self, next_client: NextClient, demo_data
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert f'src="/_t/acme/static/next/next.min.js?v={BUILD_ID}"' in body
        assert f'href="/_t/acme/static/next/next.min.js?v={BUILD_ID}"' in body
        assert '"/static/next/next.min.js"' not in body


HOSTILE_THEME_VALUES = [
    "https://evil.test/x.css",
    "../../media/uploads/evil.css",
    "data:text/css,body{background:url('https://evil.test/beacon')}",
]


class TestTenantStylesheets:
    """A theme reference is resolved, then prefixed, then stamped with the build id."""

    @override_settings(DEBUG=False)
    def test_layout_names_the_shared_theme_for_every_tenant(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert f'href="/_t/acme/static/notes/css/theme.css?v={BUILD_ID}"' in body

    @override_settings(DEBUG=False)
    def test_tenant_name_resolves_under_its_own_prefix(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert f'href="/_t/acme/static/notes/css/acme.css?v={BUILD_ID}"' in body

    @override_settings(DEBUG=False)
    def test_the_shared_theme_key_adds_no_second_sheet(
        self, next_client: NextClient, globex: Tenant
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="globex")
        body = response.content.decode()
        assert body.count("notes/css/theme.css") == 1
        assert "notes/css/acme.css" not in body


class TestTamperedThemeColumn:
    """A stored value outside the shipped table never reaches the document."""

    @pytest.mark.parametrize("stored", HOSTILE_THEME_VALUES)
    @override_settings(DEBUG=False)
    def test_hostile_value_renders_the_shared_sheet_instead(
        self, next_client: NextClient, acme: Tenant, stored: str
    ) -> None:
        Tenant.objects.filter(pk=acme.pk).update(theme=stored)
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert response.status_code == 200
        assert stored not in body
        assert "evil.test" not in body
        assert "data:text/css" not in body
        assert "media/uploads" not in body
        assert f'href="/_t/acme/static/notes/css/theme.css?v={BUILD_ID}"' in body
        assert body.count("notes/css/theme.css") == 1

    @override_settings(DEBUG=False)
    def test_hostile_accent_never_reaches_the_style_attribute(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        stored = "red;background:url(https://evil.test/beacon)"
        Tenant.objects.filter(pk=acme.pk).update(primary_color=stored)
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert "evil.test" not in body
        assert f"--tenant-accent:{DEFAULT_ACCENT}" in body


class TestRootBlocks:
    """Header from `root_blocks/` renders the tenant name."""

    @override_settings(DEBUG=False)
    def test_header_carries_tenant_name(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert "Acme Industries" in body
        assert 'class="rounded-full' in body


class TestNoteEditForm:
    """The note_edit form updates the body and respects tenant isolation."""

    @override_settings(DEBUG=False)
    def test_acme_can_save_their_own_note(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": acme_note.title, "body": "edited body content"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="acme",
        )
        assert response.status_code == 302
        acme_note.refresh_from_db()
        assert acme_note.body == "edited body content"

    @override_settings(DEBUG=False)
    def test_globex_cannot_edit_acme_note(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": "hijack", "body": "should not save"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="globex",
        )
        assert response.status_code == 400
        acme_note.refresh_from_db()
        assert acme_note.title != "hijack"


class TestNoteEditFormPermissionHooks:
    """The dynamic view and object hooks gate the edit form beyond the tenant scope."""

    @override_settings(DEBUG=False)
    def test_active_tenant_edits_unlocked_note(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": acme_note.title, "body": "passed both hooks"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="acme",
        )
        assert response.status_code == 302
        acme_note.refresh_from_db()
        assert acme_note.body == "passed both hooks"

    @override_settings(DEBUG=False)
    def test_locked_note_is_denied_with_403(
        self, next_client: NextClient, locked_acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": locked_acme_note.title, "body": "should not persist"},
            origin=f"/notes/{locked_acme_note.pk}/edit/",
            HTTP_X_TENANT="acme",
        )
        assert response.status_code == 403
        locked_acme_note.refresh_from_db()
        assert locked_acme_note.body != "should not persist"

    @override_settings(DEBUG=False)
    def test_locked_note_editor_announces_the_denial_up_front(
        self, next_client: NextClient, locked_acme_note: Note
    ) -> None:
        response = next_client.get(
            f"/notes/{locked_acme_note.pk}/edit/", HTTP_X_TENANT="acme"
        )
        body = response.content.decode()
        assert "Locked note" in body
        assert re.search(r"<button[^>]*\sdisabled(?=[\s>])", body) is not None
        assert re.search(r"<input[^>]*name=\"title\"[^>]*\sdisabled(?=[\s/>])", body)
        assert re.search(r"<textarea[^>]*name=\"body\"[^>]*\sdisabled(?=[\s>])", body)

    @override_settings(DEBUG=False)
    def test_unlocked_note_editor_keeps_the_save_button_live(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.get(f"/notes/{acme_note.pk}/edit/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        assert "Locked note" not in body
        assert (
            re.search(r"<(button|input|textarea)[^>]*\sdisabled(?=[\s/>])", body)
            is None
        )

    @override_settings(DEBUG=False)
    def test_suspended_tenant_is_denied_with_403(
        self, next_client: NextClient, acme: Tenant, acme_note: Note
    ) -> None:
        Tenant.objects.filter(pk=acme.pk).update(is_active=False)
        response = next_client.post_action(
            "note_edit_form",
            {"title": acme_note.title, "body": "tenant is suspended"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="acme",
        )
        assert response.status_code == 403
        acme_note.refresh_from_db()
        assert acme_note.body != "tenant is suspended"

    @override_settings(DEBUG=False)
    def test_suspended_tenant_is_refused_before_the_note_lookup(
        self, next_client: NextClient, acme_note: Note, globex: Tenant
    ) -> None:
        Tenant.objects.filter(pk=globex.pk).update(is_active=False)
        response = next_client.post_action(
            "note_edit_form",
            {"title": "hijack", "body": "cross tenant"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="globex",
        )
        assert response.status_code == 403
        acme_note.refresh_from_db()
        assert acme_note.title != "hijack"

    @override_settings(DEBUG=False)
    def test_suspended_tenant_creates_no_note(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        Tenant.objects.filter(pk=acme.pk).update(is_active=False)
        response = next_client.post_action(
            "note_create_form",
            {"title": "from suspended", "body": "x"},
            origin="/notes/new/",
            HTTP_X_TENANT="acme",
        )
        assert response.status_code == 403
        assert response.content == b"This workspace is suspended and read-only."
        assert not Note.objects.filter(title="from suspended").exists()

    @override_settings(DEBUG=False)
    def test_suspended_tenant_still_reads(
        self, next_client: NextClient, acme: Tenant, acme_note: Note
    ) -> None:
        Tenant.objects.filter(pk=acme.pk).update(is_active=False)
        listing = next_client.get("/notes/", HTTP_X_TENANT="acme")
        assert listing.status_code == 200
        assert acme_note.title in listing.content.decode()


class TestNoteEditFormErrorRerender:
    """Invalid POSTs render the page with placeholders replaced and prefix applied."""

    @override_settings(DEBUG=False)
    def test_invalid_submit_keeps_static_pipeline(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": "", "body": "x"},
            origin=f"/notes/{acme_note.pk}/edit/",
            HTTP_X_TENANT="acme",
        )
        body = response.content.decode()
        assert response.status_code == 200
        assert "<!-- next:styles -->" not in body
        assert "<!-- next:scripts -->" not in body
        assert "/_t/acme/static/next/" in body


class TestNoteCreate:
    """The note_create form materialises a new tenant-scoped note."""

    @override_settings(DEBUG=False)
    def test_new_page_renders_empty_form(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/new/", HTTP_X_TENANT="acme")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Create note" in body
        assert "data-markdown-preview" in body

    @override_settings(DEBUG=False)
    def test_post_creates_note_and_redirects_to_edit(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        existing = set(Note.objects.filter(tenant=acme).values_list("pk", flat=True))
        response = next_client.post_action(
            "note_create_form",
            {"title": "Fresh idea", "body": "## body"},
            HTTP_X_TENANT="acme",
            origin="/notes/new/",
        )
        assert response.status_code == 302
        new_pk = next(
            iter(
                set(Note.objects.filter(tenant=acme).values_list("pk", flat=True))
                - existing
            )
        )
        assert response.url == f"/notes/{new_pk}/edit/"
        created = Note.objects.get(pk=new_pk)
        assert created.title == "Fresh idea"
        assert created.body == "## body"

    @override_settings(DEBUG=False)
    def test_create_is_tenant_scoped(
        self, next_client: NextClient, acme: Tenant, globex: Tenant
    ) -> None:
        next_client.post_action(
            "note_create_form",
            {"title": "Globex only", "body": ""},
            HTTP_X_TENANT="globex",
            origin="/notes/new/",
        )
        assert Note.objects.filter(tenant=acme, title="Globex only").count() == 0
        assert Note.objects.filter(tenant=globex, title="Globex only").count() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("action", "path"),
    [
        pytest.param("note_create_form", "/notes/new/", id="create"),
        pytest.param("note_edit_form", "/notes/{pk}/edit/", id="edit"),
    ],
)
@override_settings(DEBUG=False)
def test_a_refused_repeat_says_why_beside_the_form(
    next_client: NextClient, acme_note: Note, action: str, path: str
) -> None:
    origin = path.format(pk=acme_note.pk)
    page = next_client.get(origin, HTTP_X_TENANT="acme").content.decode()
    old = hidden_fields(find_form(page, contains='name="title"'))

    saved, refused = [
        next_client.post_action(
            action,
            {**old, "title": title, "body": ""},
            origin=origin,
            HTTP_X_TENANT="acme",
        )
        for title in ("First", "Second")
    ]

    assert saved.status_code == 302
    form = find_form(refused.content.decode(), contains='value="Second"')
    assert "This form has already been submitted." in form
    assert Note.objects.filter(title="First").exists()
    assert not Note.objects.filter(title="Second").exists()


class TestTenantStaticServe:
    """The `/_t/<slug>/static/...` URL forwards to Django staticfiles."""

    @override_settings(DEBUG=True)
    def test_tenant_static_url_serves_collected_asset(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/_t/acme/static/next/components/header.css")
        assert response.status_code == 200
        body = b"".join(response.streaming_content)
        assert len(body) > 0

    @override_settings(DEBUG=True)
    def test_tenant_static_url_works_without_tenant_header(
        self, next_client: NextClient, db
    ) -> None:
        """Static path bypasses TenantMiddleware so no header is required."""
        response = next_client.get("/_t/acme/static/next/components/header.css")
        assert response.status_code == 200


class TestNoteEditPage:
    """GET on the edit page seeds the form and renders the markdown preview."""

    @override_settings(DEBUG=False)
    def test_edit_page_renders_with_seeded_form(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.get(f"/notes/{acme_note.pk}/edit/", HTTP_X_TENANT="acme")
        assert response.status_code == 200
        body = response.content.decode()
        assert acme_note.title in body
        assert "data-markdown-preview" in body

    @override_settings(DEBUG=False)
    def test_edit_page_prefixes_component_stylesheet(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.get(f"/notes/{acme_note.pk}/edit/", HTTP_X_TENANT="acme")
        body = response.content.decode()
        prefixed = f"/_t/acme/static/next/components/markdown_preview.css?v={BUILD_ID}"
        assert f'href="{prefixed}"' in body
        assert 'href="/static/next/components/markdown_preview.css' not in body
        assert "markdown_preview.mjs" not in body

    @override_settings(DEBUG=False)
    def test_a_blur_probe_morphs_the_zone_with_the_server_preview(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.post_action(
            "note_edit_form",
            {"title": "", "body": "# Draft\n\n[x](java\nscript:alert(1))"},
            origin=f"/notes/{acme_note.pk}/edit/",
            partial=("note-form",),
            headers={"X-Next-Validate": "body"},
            HTTP_X_TENANT="acme",
        )
        zone = envelope_of(response).html_for_zone("note-form")
        pane = zone.split("data-markdown-preview", 1)[1]
        assert "<h1>Draft</h1>" in pane
        assert "script:" not in pane
        acme_note.refresh_from_db()
        assert "Draft" not in acme_note.body

    @override_settings(DEBUG=False)
    def test_another_tenants_note_answers_404(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        response = next_client.get(
            f"/notes/{acme_note.pk}/edit/", HTTP_X_TENANT="globex"
        )
        assert response.status_code == 404
        assert acme_note.title not in response.content.decode()

    @override_settings(DEBUG=False)
    def test_unknown_note_answers_404(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/999999/edit/", HTTP_X_TENANT="acme")
        assert response.status_code == 404

    def test_the_editor_loads_the_note_once_per_render(
        self, next_client: NextClient, acme_note: Note
    ) -> None:
        with CaptureQueriesContext(connection) as queries:
            response = next_client.get(
                f"/notes/{acme_note.pk}/edit/", HTTP_X_TENANT="acme"
            )
        assert response.status_code == 200
        note_reads = [
            query
            for query in queries.captured_queries
            if 'FROM "notes_note"' in query["sql"]
        ]
        assert len(note_reads) == 1


class TestAccess:
    """Tenants scope every note, so no page asks who the visitor is."""

    def test_the_pages_with_actions_declare_themselves_public(self) -> None:
        out = StringIO()
        call_command("permissions", stdout=out)
        _header, *lines = out.getvalue().splitlines()
        rows = {
            name.partition(" ")[0]: access
            for _kind, name, access, _sources in (
                re.split(r"\s{2,}", line.strip()) for line in lines
            )
        }
        assert rows["/notes/new/"] == "public"
        assert rows["/notes/<int:note>/edit/"] == "public"
        assert rows["note_create_form"] == "public"
        assert rows["note_edit_form"] == "public"


class TestDebugAffordance:
    """The `?tenant=<slug>` demo path sets a cookie and redirects."""

    @override_settings(DEBUG=True)
    def test_query_param_redirects_with_cookie(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/?tenant=acme")
        assert response.status_code == 302
        assert response.url == "/notes/"
        assert response.cookies["next_tenant"].value == "acme"

    @override_settings(DEBUG=True)
    def test_query_param_preserves_other_query_params(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        response = next_client.get("/notes/?tenant=acme&keep=1")
        assert response.status_code == 302
        assert response.url == "/notes/?keep=1"

    @override_settings(DEBUG=True)
    def test_debug_without_any_tenant_returns_400(
        self, next_client: NextClient, db
    ) -> None:
        response = next_client.get("/notes/")
        assert response.status_code == 400

    @override_settings(DEBUG=True)
    def test_cookie_lets_subsequent_requests_pass_without_header(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        next_client.cookies["next_tenant"] = "acme"
        response = next_client.get("/notes/")
        assert response.status_code == 200
        assert "Welcome to Acme" in response.content.decode()

    @override_settings(DEBUG=False)
    def test_cookie_ignored_in_production(
        self, next_client: NextClient, acme: Tenant
    ) -> None:
        next_client.cookies["next_tenant"] = "acme"
        response = next_client.get("/notes/")
        assert response.status_code == 400


class TestPageMetadata:
    """The root callable brands every tab with the tenant, pages add their own title."""

    @pytest.mark.parametrize(
        ("slug", "path", "title"),
        [
            ("acme", "/", "Acme Industries"),
            ("globex", "/", "Globex Corporation"),
            ("acme", "/notes/", "Notes · Acme Industries"),
            ("globex", "/notes/new/", "New note · Globex Corporation"),
            ("acme", "/notes/{pk}/edit/", "Welcome to Acme · Acme Industries"),
        ],
        ids=["acme-landing", "globex-landing", "notes", "new", "edit"],
    )
    def test_every_page_is_titled_for_its_tenant_and_kept_out_of_the_index(
        self, next_client: NextClient, acme_note: Note, slug: str, path: str, title: str
    ) -> None:
        response = next_client.get(path.format(pk=acme_note.pk), HTTP_X_TENANT=slug)
        assert_metadata(response, title=title, robots="noindex")
