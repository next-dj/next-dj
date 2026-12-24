# Multi-tenant notes

A workspace for two independent tenants (Acme and Globex) that share the same Django project, the same page tree, and the same asset pipeline. Each request is scoped to one tenant, the page tree resolves notes through that tenant, the asset pipeline rewrites every asset URL with a per-tenant prefix, and the chrome reads its accent color from a request-derived CSS variable.

> **Trust boundary.** The `X-Tenant` header is attacker-controlled. Anybody can send `X-Tenant: globex` with `curl`, so this shape isolates tenants only behind a reverse proxy that owns the header. That proxy must be the single route to the application, the application must bind to an address the public network cannot reach, the proxy must derive the slug from something it owns (a host mapping, a client certificate, its own session) rather than from anything the client sent, and it must set the header on every request it forwards so an inbound copy is overwritten instead of passed along. A proxy that fills the header in only when it is absent keeps the client's forged value, and that single misconfiguration removes the isolation entirely. Run this example with nothing in front of it and every visitor picks their own tenant.
>
> Two shapes need no proxy at all: read the tenant out of the signed-in user's membership rows, or out of `request.get_host()`, which `ALLOWED_HOSTS` narrows to the names the project publishes. [`docs/content/howto/scope-requests-per-tenant.rst`](../../docs/content/howto/scope-requests-per-tenant.rst) puts all three side by side in trust order. This example reads the header because that is the shape which shows a request-scoped `scope` dependency and a request-aware asset backend with the fewest moving parts, not because it is the shape to reach for first.

> **What a tenant row may put in the document.** `Tenant.primary_color` lands in an inline `style` attribute on `<body>`, where a value like `red;background:url(https://evil.test/beacon)` appends declarations of its own, so `accent_color` in [`notes/themes.py`](notes/themes.py) passes the column through only when it is a bare hex colour and substitutes the project default otherwise. `Tenant.theme` is held at arm's length the same way one layer up: the column stores a key the project maps to a stylesheet it ships, never a reference a row wrote, which section 2 walks through.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Workspace landing for the active tenant. Welcome card plus the five most recent notes. |
| `/notes/` | All notes that belong to the active tenant, rendered as `note_card` composites. |
| `/notes/new/` | Create a note. The handler stamps the active tenant on the row and redirects to its editor. |
| `/notes/<id>/edit/` | Note editor whose body field renders a `markdown_textarea` with its preview pane. Another tenant's note id answers `404`. |
| `/_t/<slug>/static/<path>` | The per-tenant asset prefix every `<link>` and `<script>` URL carries, the `next.min.js` runtime included, forwarded to Django staticfiles by [`config/urls.py`](config/urls.py). |

Two tenants ship with the example in [`notes/demo.py`](notes/demo.py):

| slug | name | accent | theme key |
| --- | --- | --- | --- |
| `acme` | Acme Industries | `#2563eb` (blue) | `acme`, mapped to the staticfiles name `notes/css/acme.css` |
| `globex` | Globex Corporation | `#16a34a` (green) | `shared`, which adds no sheet beyond the one the layout registers |

The header pill carries the tenant name, the accent strip and accent text use the CSS variable surfaced by the `tenant_theme` context processor, and every `<link>` and `<script>` URL, the `next.min.js` runtime bundle included, is prefixed with `/_t/acme/` or `/_t/globex/`.

## How to run

```bash
cd examples/multi-tenant
uv run python manage.py migrate
uv run python manage.py seed_demo
uv run python manage.py runserver     # http://127.0.0.1:8000/
uv run pytest
```

`seed_demo` writes two tenants and three demo notes from [`notes/demo.py`](notes/demo.py). The Acme `Status update` note is seeded locked, so the editor's object-level guard has something to refuse. Migrations carry schema only, so a database without that command has no tenant row at all: a request that carries no tenant answers `400` and one that names a slug answers `404`.

There are two ways to drive the app:

- **Browser (DEBUG only).** Open `http://127.0.0.1:8000/notes/?tenant=acme`. The middleware sets a `next_tenant` cookie and redirects to a clean URL. Subsequent navigation reuses the cookie. Switch tenants with `?tenant=globex`. The query parameter and cookie path are guarded by `settings.DEBUG=True` and exist only to make the demo viewable without a header-injecting browser extension. A cookie naming a tenant that no longer exists answers `404` and deletes the cookie, so a renamed slug does not wedge the browser on an unreachable workspace.
- **Header.** Send `X-Tenant` explicitly, which is what the reverse proxy of a deployment does on every request it forwards:

  ```bash
  curl -H 'X-Tenant: acme' http://127.0.0.1:8000/notes/
  curl -H 'X-Tenant: globex' http://127.0.0.1:8000/notes/
  ```

  Choosing the tenant by hand like this is precisely the forgery the trust boundary above describes, and against a bare development server it works. That is why the boundary is stated rather than implied. The query and cookie fallbacks are disabled outside `DEBUG`. A request with no tenant at all returns `400 Missing X-Tenant header.`, and in `DEBUG` the body appends a one-line pointer at the query affordance. A slug that matches no row returns `404 Unknown tenant.`. Neither body repeats what the client sent: a body quoting the submitted slug is an oracle for enumerating tenant names, and in an HTML response it is a reflected-XSS sink.

Tailwind loads via the Play CDN in the shared [`page_head`](../_shared/_components/page_head/component.djx) component. No Node, no build step. [`root_pages/layout.djx`](root_pages/layout.djx) calls it in block form and fills its `extra` slot with `{% use_style %}` registrations. The unconditional one names [`static/notes/css/theme.css`](static/notes/css/theme.css), which holds the `.accent-bar` / `.accent-text` / `.accent-border` rules and reads `var(--tenant-accent)` with the shared primary colour as the fallback. A tenant whose `Tenant.theme` key names a sheet of its own registers that one after it, and section 2 walks both hops. The variable itself is set once as an inline `style` on `<body>` from `tenant_theme_css`, so a page rendered without a tenant still has a usable palette.

## Walking the code

### 1. The tenant resolution chain

The chain has three links:

1. [`notes/middleware.py`](notes/middleware.py) parses `X-Tenant` and looks up the matching `Tenant` row. Missing slug → `400`. Unknown slug → `404`. Match → `attach_tenant` binds it as `request.tenant` through the typed `TenantRequest`, which the module's `get_active_tenant` reads back for every Python consumer. Both refusals answer with a fixed body built from a module constant, never from the submitted slug, and the middleware docstring carries the proxy obligations the header shape rests on. Paths under `/_t/` return early without resolving anything, because the per-tenant asset URLs of section 2 already carry the slug in the path and a browser never puts the header on an asset request. That early return is safe only because nothing tenant-owned lives under the prefix: [`config/urls.py`](config/urls.py) discards the slug and serves the same shared file whichever tenant a URL names, so the prefix is a cache key rather than an isolation boundary, and no page route can be reached through it.
2. [`notes/deps.py`](notes/deps.py) registers the named dependency `scope`, which returns the tenant of the request through `get_active_tenant`. The framework imports the `deps.py` and `signals.py` of every installed app at startup, so `NotesConfig` has no `ready()` at all.

   ```python
   @current_resolver().dependency("scope")
   def scope(request: HttpRequest) -> Tenant | None:
       return get_active_tenant(request)
   ```

3. Every read of a tenant-owned row goes through one `QuerySet` method in [`notes/models.py`](notes/models.py), and pages and form actions ask for the tenant by its dependency name:

   ```python
   class NoteQuerySet(models.QuerySet):
       def visible_to(self, tenant: Tenant | None) -> Self:
           return self.filter(tenant=tenant)


   @context("notes")
   def notes(tenant: Tenant = Depends("scope")) -> list[Note]:
       return list(Note.objects.visible_to(tenant))
   ```

   The framework fixes the name `scope`. `DObject` from `next.deps` passes that dependency to the `visible_to` of the default manager whenever it loads a row by URL kwarg, which is how the editor of section 6 reaches its note. So the two note listings, the `note` context of the editor, its metadata and the `get_initial` of its form all narrow by the same method, and only `create_note` in [`notes/services.py`](notes/services.py), which the create form calls, names the tenant itself. Middleware that attaches a tenant repairs nothing if one queryset forgets to use it, which is why the filter lives in the one method every reader calls. A project that declares a `DObject` without registering `scope` fails `manage.py check` with `next.deps.E005`, and a model whose default manager has no `visible_to` fails it with `next.deps.E001`.

   A request without a tenant never reaches a page, because the middleware answers it first. Should one slip through, `visible_to(None)` filters on `tenant IS NULL`, which the non-nullable foreign key never matches, so the read comes back empty instead of unscoped. Page modules never start with `from __future__ import annotations` and import `Tenant`, `Note` and `DObject` at runtime. The resolver does evaluate string hints through `get_type_hints`, but a single name it cannot evaluate, such as a marker or a model imported only under `if TYPE_CHECKING`, drops the whole callable back to its raw annotations, where `get_origin` sees a string and the marker's provider never claims the parameter. A provider that claims it by name, such as a URL kwarg of the same name, then fills it, and with none the call raises `UnansweredParameterError`, which `manage.py check` reports ahead as `next.deps.E008` wherever it knows every name the callable can receive. A `DObject` parameter on such a callable is reported as `next.deps.E006` in either case.

### 2. Per-tenant asset URLs

The custom backend lives in [`notes/backends.py`](notes/backends.py). It overrides only `asset_url`, the request-aware URL hook of `AssetBackend`. The `request` keyword argument is the hook that core threads through `AssetManager.inject(...)`. For absolute URLs (CDN strings) the method falls back to the unmodified URL.

```python
class TenantPrefixAssetBackend(StaticFilesBackend):
    def asset_url(self, url, *, request=None):
        tenant = get_active_tenant(request) if request is not None else None
        if tenant is None or not url.startswith("/"):
            return url
        return PREFIX_FORMAT.format(slug=tenant.slug) + url
```

One override is enough because every URL the pipeline renders goes through `asset_url`: the co-located `<link>` and `<script>` tags, the `next.min.js` runtime tag, and its `<link rel="preload">` hint. Rewriting inside `render_*_tag` instead would leave the runtime bundle on the unprefixed URL, because core builds that tag from `NEXT_JS_OPTIONS` rather than from a renderer method.

The settings entry is one backend:

```python
"ASSET_BACKENDS": [
    {"BACKEND": "notes.backends.TenantPrefixAssetBackend"},
],
```

The `next.assets` collector caches deduplicated URLs once. The `asset_url` hook lets you decorate URLs at injection time without forking that cache. Whatever the hook returns is HTML-escaped into the `<link>` or `<script>` tag, so a rewrite that folds request-derived text into a URL cannot break out of the attribute. The finished tag is inserted after the template engine runs, so its autoescape never applies.

Overriding `asset_url` alone leaves `resolve_url` inherited, and the two hooks run at different moments. `resolve_url` turns an authored reference into a public URL while the asset is registered, and `asset_url` decorates that URL for the request being rendered. The root layout registers the shared sheet by name, and a sheet the active tenant's theme key names after it:

```django
{% use_style "notes/css/theme.css" %}
{% if tenant_stylesheet %}{% use_style tenant_stylesheet %}{% endif %}
```

Acme reads `/_t/acme/static/notes/css/acme.css?v=2026.09.1` out of that second line. Three layers wrote the string and none of them knows about the others. Django staticfiles turned the name `notes/css/acme.css` into `/static/notes/css/acme.css`, the tenant backend prepended `/_t/acme`, and the `ASSET_VERSION` of section 3 stamped the build id. A backend that rewrites URLs composes on top of name resolution for free, which is the whole point of overriding one hook rather than the tag renderers.

`Tenant.theme` holds a key, never a reference. The column is a `choices` field over `TenantTheme`, and [`notes/themes.py`](notes/themes.py) maps each key to a stylesheet the project ships, with the `shared` key mapping to nothing at all because the layout already registered the shared sheet for every tenant. The `tenant_theme` context processor looks the stored key up in that table, so the template receives a reference the project wrote and a key outside the table adds no sheet.

That indirection is the whole safety story. `{% use_style %}` renders whatever reference it is handed, and a reference that is no staticfiles name passes through byte for byte, so a column piped straight into the tag loads whatever origin it names. A stored `https://evil.test/x.css` or a `data:text/css,...` would render as written, and a `../../media/uploads/evil.css` would fail the request outright rather than load, which is the sink [`docs/content/security/assets.rst`](../../docs/content/security/assets.rst) tells projects to close.

The prefix has to resolve to a file for the demo to render, so [`config/urls.py`](config/urls.py) maps `^_t/(?P<slug>[^/]+)/static/(?P<path>.*)$` to a view that drops the slug and forwards to `django.contrib.staticfiles.views.serve`. A real deployment points a CDN at `STATIC_URL` and lets the prefix decorate cache keys instead of routing.

### 3. One build id stamped on every URL

```python
"ASSET_VERSION": ASSET_BUILD_ID,
```

`ASSET_VERSION` reads `ASSET_BUILD_ID` from [`config/settings.py`](config/settings.py), which takes `NOTES_BUILD_ID` out of the environment and falls back to a literal for a checkout nobody deployed. A build id has to arrive from the deploy rather than be computed at import time, otherwise every process in a fleet stamps a different one and a shared cache never settles. The stamp lands on every URL the pipeline emits, so the co-located stylesheet of the shared markdown preview renders as `/_t/<slug>/static/next/components/markdown_preview.css?v=2026.09.1` too. This example serves its assets straight off disk, so the query parameter is the only thing that changes when a file changes. A project on `ManifestStaticFilesStorage` gets that from the filename instead and wants no such setting, which is what [`observability`](../observability/) shows.

### 4. Shared root layout via `DIRS`

The `notes` Django app does not own its HTML shell. The root template lives under [`root_pages/layout.djx`](root_pages/layout.djx) and the global components live under [`root_blocks/header/`](root_blocks/header/) and [`root_blocks/footer/`](root_blocks/footer/). The page and component backends pick them up through the `DIRS` setting:

```python
"PAGE_BACKENDS": [
    {
        "BACKEND": "next.urls.FilePageBackend",
        "APP_DIRS": True,
        "DIRS": [BASE_DIR / "root_pages"],
        "PAGES_DIR": "pages",
        ...
    },
],
"COMPONENT_BACKENDS": [
    {
        "BACKEND": "next.components.FileComponentsBackend",
        "DIRS": [BASE_DIR / "root_blocks", SHARED_DIR / "_components"],
        "COMPONENTS_DIR": "_components",
    },
],
```

This is the canonical way to share chrome across multiple Django apps. See [`docs/content/topics/project-layout.rst`](../../docs/content/topics/project-layout.rst) for the broader pattern.

The `<main>` element in that layout delegates its width to the shared [`container`](../_shared/_components/container.djx) component. A wrapper with a single insertion point needs no named slot, so the layout calls it in block form. Everything between the opening and closing tag arrives as free children, which the component splices with `{{ children }}`. The `{% template %}` of the page renders inside that call, so every page in the example lands in the same centred column.

### 5. Inherit context for the active tenant

[`notes/pages/page.py`](notes/pages/page.py) registers two `@context` callables, and only the first one is inherited:

```python
@context("tenant", inherit_context=True)
def tenant(active_tenant: Tenant = Depends("scope")) -> Tenant:
    return active_tenant


@context("recent_notes")
def recent_notes(tenant: Tenant = Depends("scope")) -> list[Note]:
    return list(Note.objects.visible_to(tenant)[:5])
```

`inherit_context=True` lifts `tenant` to every descendant page, so [`notes/layout.djx`](notes/pages/notes/layout.djx) and both form templates print `tenant.slug` without re-resolving anything. `recent_notes` carries no flag, so it stays on the landing page that renders it and the `/notes/` list does not pay for a query it never shows.

### 6. The two note forms and the shared preview

[`notes/pages/notes/new/page.py`](notes/pages/notes/new/page.py) defines `NoteCreateForm`, a plain `next.forms.Form` with no model behind it. The template reaches it as `{% form "note_create_form" %}`, the snake_case name the framework derives from the class. Its `on_valid` takes `tenant: Tenant = Depends("scope")` and passes it straight to `create_note`, so the tenant is stamped on the row by the same dependency the pages read and the browser never sees a tenant field it could tamper with. The redirect goes to the new note's editor, not back to the list, so the author keeps typing where they left off.

Both forms declare their widgets with `next.forms.ComponentWidget`, naming the shared kit's `input` component and its `markdown_textarea` composite and passing `rows` and `placeholder` through as component props, so `{{ form.title }}` renders through the shared kit's `input` and `textarea` components instead of Django's default HTML. A `ComponentWidget` naming a component that does not resolve is reported as `next.forms.W002` at `manage.py check` time.

[`notes/pages/notes/[int:note]/edit/page.py`](notes/pages/notes/%5Bint%3Anote%5D/edit/page.py) defines `NoteEditForm`, a `ModelForm` whose `Meta.fields` lists only `title` and `body`. There is no extra id field. The form binds to an instance through `get_initial`, which declares the note it edits and returns it:

```python
@classmethod
def get_initial(cls, note: DObject[Note]) -> Note:
    return note
```

`DObject[Note]` reads the pk out of the URL kwarg named like the parameter, which is why the directory is `[int:note]`, and loads the row through `Note.objects.visible_to(scope)`. A pk the active tenant does not own is a row that query never returns, so another tenant's note id answers `404` on the editor page, and no helper repeats the lookup. The form post that names such an editor as its origin answers `400`, as one naming an address no route matches, so a submission never tells a foreign note from a missing one and writes nothing. The editor's [`page.py`](notes/pages/notes/%5Bint%3Anote%5D/edit/page.py) declares `@context("note")` over the same `note: DObject[Note]` and returns the row, which the template reads for the locked banner and the disabled save button. The context sits on the one page that renders the note, so `[int:note]/` itself holds nothing but the `edit/` directory. The `note_meta` callable of section 8 declares the parameter too, and every `DObject` read of one request shares a cache entry, so the editor GET reads `notes_note` once. `manage.py check` reports a `DObject` whose route captures no kwarg of its name as `next.deps.W001`. On a valid submission `on_valid` takes the tenant as `Depends("scope")` and hands the cleaned title and body to `update_note`, which loads the row again through `visible_to(tenant).select_for_update()` inside a transaction, saves it and returns it, and the form redirects back to the editor. A page tree writes through a form or a service, so both writes of the example live in `services.py`.

The body field names the shared `markdown_textarea` composite, which renders the plain `textarea` control and nests the `markdown_preview` pane ([`examples/_shared/_components/markdown_preview/`](../_shared/_components/markdown_preview/)) right under it. No page template names the pane and no page context prepares its HTML. The pane renders its `source` prop through `render_markdown` from the shared [`examples/_shared/next_dj_examples_shared/markup.py`](../_shared/next_dj_examples_shared/markup.py), which renders the body with the `markdown` package and then passes the HTML through the `nh3` allowlist sanitiser, so only a fixed set of tags, attributes and the `http`, `https` and `mailto` schemes reach the page. The create page has no body yet and renders the empty string, which `render_markdown` answers with its placeholder paragraph, so the pane is never a blank box on first paint. A `ComponentWidget` render carries the full render frame, so the nested call resolves and the shell's co-located `component.css` is auto-discovered, and `TenantPrefixAssetBackend` rewrites its URL to `/_t/<slug>/static/...` like every other asset.

No Markdown parser runs in the browser. Both templates wrap the form in `{% zone "note-form" %}` and declare `{% form ... zone="note-form" validate="blur" %}`, so when a field loses focus the runtime posts a validate-only request, the server binds the form without running `on_valid`, and the zone morph repaints the pane with the HTML that one sanitiser produced. The shell and the server-side render are shared with the wiki form.

### 7. Two rules that are not about ownership

The `DObject` in `get_initial` keeps one tenant from loading another tenant's note id. Two more rules are not about ownership, and each lives at the layer that owns its subject.

A suspended tenant (`is_active=False`) is a rule about the tenant, so it sits where the tenant is resolved. `TenantMiddleware` attaches a suspended tenant like an active one for `GET`, `HEAD` and `OPTIONS`, and answers every other method with `403` before a view runs:

```python
if not tenant.is_active and request.method not in SAFE_METHODS:
    return HttpResponseForbidden(SUSPENDED_TENANT_BODY)
```

One check covers the create form, the edit form and any action added later. A per-form hook would have to be repeated on each of them, and the one that forgot it would keep writing.

A locked note is a rule about one row, so it is the form's object-level hook:

```python
class NoteEditForm(ModelForm):
    def has_object_permission(self) -> PermissionOutcome:
        return not self.instance.locked
```

`has_object_permission` runs after binding, so `self.instance` is the loaded note. A `locked` note belongs to its tenant and loads without a `404`, yet must stay read-only, so the hook returns `False` to deny with a bare `403` and no re-render. Returning `True` allows the edit through to `is_valid`.

A bare `403` carries no body to re-render, so the editor says up front what the guard will refuse. The template reads the same `locked` flag off the `note` context, shows a warning alert and disables the save button, and the form's `__init__` marks every field of a locked note `disabled`, so the editor opens read-only and no blur probe is sent for it. The disabled controls only announce the rule. The hook is what enforces it.

### 8. Every tab names its workspace

[`root_pages/layout.djx`](root_pages/layout.djx) calls the shared `page_head` component without a title, and the builtin `{% metadata %}` tag inside it folds `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` from [`config/settings.py`](config/settings.py) with what the page tree declares. The settings tier cannot know the tenant, so the workspace root overrides part of it per request in [`notes/pages/page.py`](notes/pages/page.py):

```python
@page.metadata(inherit=True)
def workspace_meta(tenant: Tenant = Depends("scope")) -> MetadataDict:
    return {
        "site_name": tenant.name,
        "title": {"default": tenant.name},
        "robots": {"index": False},
    }
```

`inherit=True` runs the callable for every page below the root, the way `inherit_context=True` shares the `tenant` context of section 5. `site_name` feeds the `{title} · {site_name}` template of the settings tier, so `/notes/` reads `Notes · Acme Industries` under `X-Tenant: acme` and `Notes · Globex Corporation` under `globex`. `title.default` is what a page without a title of its own renders, which makes the landing tab the bare tenant name. The settings tier keeps its own `default`, which `manage.py check` requires beside a template, but no workspace page renders it any more. The pages below add titles in the two usual forms, a one-line dict on `/notes/` and `/notes/new/`, and on the editor a `@page.metadata` callable that declares `note: DObject[Note]` and gets the row the `note` context of the same page already loaded through `visible_to`. A workspace is private to its tenant, so the root callable says `noindex` once for all of them. One parametrized integration test walks both tenants through the landing, the list, the create form and the editor.

## Gotchas

### The asset-version guard reads the same build id

`ASSET_VERSION` stamps the asset URLs, and the asset version of a partial response derives from it, so one deploy value also drives the guard that tells an open tab its JavaScript is stale. Assets here are served straight off disk, so the build id is the only thing that moves the stamp between deploys. The shared convention is explained in the [examples README](../README.md#conventions-every-example-follows).

## Further reading

- [`next/assets/backends.py`](../../next/assets/backends.py): the `AssetBackend` ABC with the `asset_url` hook and its `request=` kwarg, plus the `resolve_url` hook this example inherits.
- [`next/assets/manager.py`](../../next/assets/manager.py): the `AssetManager.inject` call site that threads `request`.
- [`next/urls/backends.py`](../../next/urls/backends.py): the `FilePageBackend.DIRS` handling that makes `root_pages/` work.
- [`next/components/backends.py`](../../next/components/backends.py): the matching `FileComponentsBackend.DIRS` handling for `root_blocks/`.
- [`next/deps/objects.py`](../../next/deps/objects.py): `DObject` and the provider that loads its row through `visible_to(scope)`.
- [`next/pages/registry.py`](../../next/pages/registry.py): the `inherit_context` walk that lifts `tenant` to every descendant page.
- [`next/pages/metadata/`](../../next/pages/metadata/): the metadata chain that runs the inherited tenant callable of section 8.
- [`docs/content/topics/assets/backends.rst`](../../docs/content/topics/assets/backends.rst): the request-aware output section that this example anchors.
- [`docs/content/security/assets.rst`](../../docs/content/security/assets.rst): the rule behind the theme key table in section 2.
- [`docs/content/topics/dependency-injection.rst`](../../docs/content/topics/dependency-injection.rst): named dependencies and `Depends`.
- [`docs/content/howto/enforce-object-level-permissions.rst`](../../docs/content/howto/enforce-object-level-permissions.rst): the `has_object_permission` hook used in section 7.
- [`docs/content/topics/forms/signals.rst`](../../docs/content/topics/forms/signals.rst): the `form_access_denied` payload contract.
- [`docs/content/ref/system-checks.rst`](../../docs/content/ref/system-checks.rst): `next.forms.W002` for `ComponentWidget`, `next.deps.E001` to `next.deps.E007` and `next.deps.W001` for `DObject` and `scope`.
