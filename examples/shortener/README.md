# URL shortener

A bit.ly-style mini-product built on **next-dj**. Paste a long URL, get a short slug, share it. Every visit to `/s/<slug>/` is counted in `LocMemCache`, and a management command flushes the counters into SQLite.

This is the example to read first. It is the smallest complete project in the catalog and doubles as a walkthrough of the surface every other example builds on: the file router, layouts, context functions, forms, components, patch envelopes, a custom DI provider, URL reversing, active-link highlighting, and a cache-backed hot path.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Form to shorten a URL, badge with the unflushed click total, list of the latest five entries. |
| `/s/<slug>/` | 302 redirect to the original URL, bumps the click counter. |
| `/admin/` | Top ten links with a delete button per row, plus the unflushed click counters. Nested admin layout with a subnav. |
| `/admin/stats/` | Totals for links, persisted clicks, and pending clicks, plus the live per-action dispatch counters. |
| `/admin/links/<slug>/` | Link detail, resolved through a custom `DBySlug[Link]` DI provider. Edits the destination of that link and resets its cached clicks. The `View details` link on `/admin/` opens it as a quick look modal over the list, whose save returns to the list. |
| `/robots.txt` | Rendered from `config/robots.py`, keeps crawlers off the redirects of the host it answers on. |

The short links have a host of their own, `go.localhost`, with a URLconf and pages of its own (section 18).

| URL on `go.localhost` | Description                                                |
| --------------------- | ---------------------------------------------------------- |
| `/<slug>/`            | The same redirect as `/s/<slug>/`, one segment shorter.    |
| `/`                   | Form that looks up a slug.                                 |
| `/preview/<slug>/`    | The destination of a link, shown without counting a click. |

## How to run

```bash
cd examples/shortener
uv run python manage.py migrate
uv run python manage.py runserver     # http://localhost:8000/ and http://go.localhost:8000/
uv run pytest
```

Browsers resolve every name under `.localhost` to the loopback address, so the second host needs no entry in `/etc/hosts`. A client that does not, `curl` among them on some systems, sends the header by hand with `curl -H 'Host: go.localhost:8000' http://127.0.0.1:8000/`.

Tailwind loads via the Play CDN in the shared [`page_head`](../_shared/_components/page_head/component.djx) component that [`host/layout.djx`](host/layout.djx) pulls in. No Node, no build step.

## Walking the code

### 1. Two page roots and the app layout

[`config/settings.py`](config/settings.py) configures both backends under `NEXT_FRAMEWORK`:

```python
NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [str(BASE_DIR / "host")],
            "PAGES_DIR": "pages",
        }
    ],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(SHARED_DIR / "_components")],
            "COMPONENTS_DIR": "_components",
        }
    ],
}
```

The router walks two roots. `DIRS` names the project-level page root [`host/`](host/), which owns the single outermost `layout.djx`. `APP_DIRS = True` adds the `pages/` tree of every installed app, so the pages themselves live in [`shortener/pages/`](shortener/pages/) and, for the second host, in [`go/pages/`](go/pages/). Component lookup is layered the same way: the shared shadcn kit in [`../_shared/_components/`](../_shared/_components/) through `DIRS`, plus any `_components/` folder the page walk meets inside a page tree.

The app keeps the canonical next.dj layout. The page tree sits in `pages/` with its components in `pages/_components/`, and the signal receiver in [`signals.py`](shortener/signals.py), which the framework imports at startup. The DI provider of the row a URL slug names comes from the shared kit (section 10), and [`deps.py`](shortener/deps.py) registers only the `scope` the edit form of section 5 loads its row under. The two directory names stay settings, so a project that already has its own keeps them.

Every read and write of a `Link` lives in [`services.py`](shortener/services.py), `has_link`, `latest_links`, `top_links`, `link_totals`, `create_link` and `delete_link`, and the pages call them. A link has no owner to narrow it by, so the pages ask the services instead of reaching for `.objects` themselves.

### 2. Page, template, layout: how a URL is rendered

A directory under `pages/` with a `page.py` becomes a URL. The framework composes a template in three layers:

- **`layout.djx`** (any ancestor directory): the outer shell. Must contain the placeholder `{% template %}` where the child content is substituted.
- **`template.djx`** (sibling of `page.py`): the page body. Just HTML. No `{% template %}` wrapping needed because the framework handles substitution.
- **`page.py`**: the Python side, with context functions (`@context`), optional self-registering form classes (`next.forms.Form`/`ModelForm`), optional `template = "..."` module attribute, optional `render(request, ...) -> HttpResponse`.

Ancestor layouts cascade: `pages/admin/stats/` inherits `pages/admin/layout.djx`, which itself is wrapped by [`host/layout.djx`](host/layout.djx). Look at the nested toolbar in [`admin/layout.djx`](shortener/pages/admin/layout.djx):

```djx
<div class="space-y-6">
  {% #component "page_header" title="Admin panel" %}
    {% #slot "actions" %}
      {% #component "nav" %}
        {% #slot "content" %}…subnav…{% /slot %}
      {% /component %}
    {% /slot %}
  {% /component %}

  {% component "flash_messages" %}

  {% template %}
</div>
```

The placeholder is empty. The outer toolbar stays visible on every admin sub-page, and the `flash_messages` component under it shows the success message of a form saved on any of them.

### 3. Context functions: feeding data to the template

Three patterns, each useful:

**Keyed single value**, the most common:

```python
@context("recent_links")
def recent_links() -> list[Link]:
    return latest_links(5)
```

Renders as `{{ recent_links }}` in the template.

**Unkeyed dict**, to group related values and avoid duplicate DI resolution:

```python
# pages/admin/links/[slug]/page.py
@context
def link_context(link: DBySlug[Link], request: HttpRequest) -> dict[str, object]:
    return {
        "link": link,
        "cache_key": f"{CLICK_PREFIX}{link.slug}",
        "go_url": go_url(request, link.slug),
    }
```

`@context("link")` + `@context("cache_key")` would each trigger the `DBySlug` provider and hit the database twice. The unkeyed form runs the dependency once, merges the dict into the template context. A `dict` is the whole contract of the unkeyed form, so a callable that returns anything else is refused with `next.pages.PageContextShapeError` naming the callable and the page, rather than failing anonymously inside the merge.

**Reusing a shared helper**, wrapped in the page module that needs it:

```python
# pages/admin/page.py
from shortener.cache import pending_clicks


@context("pending_clicks")
def admin_pending_clicks() -> dict[str, int]:
    return pending_clicks()
```

`@context` keys the registration on the file where the decorated function is declared, so decorating `pending_clicks` in place would bind it to `shortener/cache.py` instead of to this page.

### 4. `inherit_context=True`: sharing context down the tree

```python
@context("recent_links", inherit_context=True)
def recent_links() -> list[Link]:
    return top_links(10)
```

Declared once in [`admin/page.py`](shortener/pages/admin/page.py), available in `admin/stats/` and `admin/links/<slug>/` templates. Use it for toolbar-level data. Do not mark heavy queries `inherit_context=True` unless every sub-page actually needs them.

### 5. Forms: class-bound `Form` + `{% form %}`

[`pages/page.py`](shortener/pages/page.py) declares the form class. A `next.forms.Form` subclass registers itself by file path through `__init_subclass__`, so its auto-name is `create_link_form` (snake_case of the class). The submit logic lives in `on_valid`, no separate handler. The redirect target and the flash message are declared on `Meta`:

```python
class CreateLinkForm(Form):
    url = forms.URLField(
        max_length=2000,
        assume_scheme="https",
        widget=ComponentWidget(
            "input", type="url", placeholder="https://example.com/very/long/path"
        ),
    )

    class Meta:
        success_url = page_reverse_lazy(namespace="shortener")
        success_message = "Short link created for %(url)s."
```

`on_valid` receives only the parameters it declares. The DI resolver fills what the signature asks for. Delegating to `super().on_valid(request)` follows `Meta.success_url`, which `page_reverse_lazy()` fills from the route tree instead of a path literal, and the dispatcher flashes `Meta.success_message` (interpolated over `cleaned_data` with `%` formatting) through `django.contrib.messages`. The home page calls the shared `flash_messages` component, which drains the queue and maps each level tag onto an `alert` variant, so an error flash is red rather than green. `ComponentWidget("input", type="url", ...)` makes `{{ form.url }}` render through the shared `input` component instead of Django's default widget, so a form field and a hand-written control look identical.

Creating the row is its own problem: [`create_link`](shortener/services.py) tries random six-character slugs inside `transaction.atomic()` and catches `IntegrityError` from the unique constraint, widening the slug by one character every ten collisions. The database decides uniqueness, so two concurrent submissions cannot both win a slug.

[`pages/template.djx`](shortener/pages/template.djx) renders the form by its auto-name:

```djx
{% form "create_link_form" %}
  {% #component "field" label="Long URL" for_id="id_url" %}
    {% #slot "control" %}{{ form.url }}{% /slot %}
  {% /component %}
  {% if form.url.errors %}
    {% component "alert" variant="destructive" text=form.url.errors|first %}
  {% elif form.non_field_errors %}
    {% component "alert" text=form.non_field_errors|first %}
  {% endif %}
  {% component "button" type="submit" text="Shorten" variant="default" %}
{% endform %}
```

The `{% form "name" %}` tag resolves the form to its stable UID endpoint, injects a CSRF token, and exposes the bound `form` in the block.

It also gives the rendered form a number of its own, and the server runs `on_valid` once for that number. A second press over a slow answer therefore creates one link with JavaScript off too, and gets the answer of the first. When the browser brings the old page back from memory, as Back can do, another address sent from it is not shortened at once. The page comes back with the address as typed and a note that this form was sent before, and the next press creates the second link. That note is a non-field error, which is why the template prints `form.non_field_errors` beside the errors of the field. Nothing in `page.py` asks for any of this. `TestSecondPress` walks both cases, and the browser suite presses twice on a page without scripts.

> `{% form %}`, `{% component %}`, `{% collect_styles %}`, `{% url %}` etc. are all globally loaded template tags. **Do not** write `{% load forms components next_static %}`, because the `next.templates.NextTemplates` backend in `TEMPLATES` adds them as Django builtins.

The destination of a link is edited on its detail page, `/admin/links/<slug>/`, and in the quick look of section 15 over the same URL, so the row being edited is named by the URL and nothing in the form body:

```python
class EditLinkForm(ModelForm):
    url = forms.URLField(max_length=2000, assume_scheme="https")

    class Meta:
        model = Link
        fields = ("url",)
        instance_from_url = "slug"
        success_message = "Destination updated."
```

[`EditLinkForm`](shortener/pages/admin/links/%5Bslug%5D/page.py) is a `ModelForm` over `Link`, and `Meta.instance_from_url = "slug"` binds it to the row the origin URL names. The dispatcher resolves the posted origin URL, reads the `slug` it captured and loads the link, and an origin that names no link, an unknown slug or a page without a `[slug]` segment, answers `404`. The form therefore edits and never creates. The row loads through `Link.objects.visible_to(scope)`, never unscoped, so [`models.py`](shortener/models.py) gives `Link` a `LinkQuerySet` whose `visible_to` returns every link and [`deps.py`](shortener/deps.py) registers the visitor as the `scope` with `@current_resolver().dependency("scope")`. The panel is open to every visitor on purpose, as the next paragraph explains, so the lookup is open too, and without either half `manage.py check` reports `next.forms.E026`. A deployment with accounts narrows `visible_to` to the rows the user owns. A hidden `slug` field as the row id would do the opposite: a miss would save a new row with an empty slug, and the second such POST would fail on the unique constraint with a `500`. `TestLinkEdit` pins all three origins.

The admin list keeps one form per row, the delete button. The same form renders once per row, so each carries `key=link.slug` (`data-next-key`) and a response lands on the submitted row, not the first. A looped `{% form %}` without `key=` raises `next.partial.W004`, beside a `zone=` too.

The example signs nobody in, the `/admin/` panel included, so every page that declares an action, the home page, [`pages/admin/page.py`](shortener/pages/admin/page.py), the link detail page and the lookup of the second host, calls `page.public()`, which declares the actions open on purpose, and `manage.py permissions` lists the pages and their actions as `public`. `manage.py check` reports `next.forms.W018` for an action nothing guards only in a project that declares access, and the declaration itself is that guard. A deployment with accounts swaps the `page.public()` of `pages/admin/page.py` for `page.login_required(inherit=True)`, which closes the panel and every page below it, and drops the one of the link detail page, which would lift that requirement again for its own page.

### 6. Patch envelopes: `prepend`, `remove`, and an out-of-band foreign morph

Three actions author their own patch envelopes through `Patches(request)` and fall back to a redirect when no runtime is present, so each works the same with or without JS.

- **`prepend` with dedupe.** The home create form wraps its latest-links list in a `{% zone "latest-links" tag="ul" %}`. On a partial submit [`CreateLinkForm.on_valid`](shortener/pages/page.py) renders one keyed `link_row` and prepends it: `Patches(request).prepend({"zone": "latest-links"}, row, dedupe="key").response()`. Dedupe by `data-next-key` (the slug) means a resubmission replaces its row instead of doubling it. Without the runtime the form keeps its declared `Meta.success_url` redirect. The empty-state branch lives _inside_ the zone body rather than around the tag, because a standalone zone render never evaluates an enclosing `{% if %}`. The framework rejects the other arrangement with `next.partial.E004`.
- **`remove`.** Each admin row is a `<li data-next-key="{{ link.slug }}">`. The [`delete_link`](shortener/pages/admin/page.py) action drops the row in place: `Patches(request).remove({"css": 'li[data-next-key="..."]'}).response(fallback="/admin/")`.
- **`morph_foreign_zone` (out of band).** The home page owns a `{% zone "links-badge" %}` that totals unflushed clicks. A zone render runs only the providers its template reads. The badge reads `pending_total_label` and the list reads `recent_links`, so the badge morph never lists the links and a `latest-links` render never totals the click cache, while the full page render still runs both. The [`reset_clicks`](shortener/pages/admin/links/[slug]/page.py) action on the detail page re-renders that zone of the _foreign_ home page out of band: `Patches(request).morph_foreign_zone("links-badge", "/")`. The home page's body resolution re-runs first, so the zone travels only when that page would have served the request.

The row markup ships from one place. `on_valid` renders the same [`link_row`](shortener/pages/_components/link_row/component.djx) component the page render uses, passing the page's `template.djx` path as `current_template_path` so the component resolver finds a page-scoped `_components/` name outside a page render.

A new link also belongs on `/admin/`, and the visitor may hover its nav link while the post is still on its way. The client router prefetches nothing during an action and drops what it prefetched before, so the click that follows asks for the page after the row is stored. When the visitor clicks before the post is answered and the answer comes while the list is still loading, the router asks for the list again before it shows it, so the new row is there. [`tests/e2e/test_shorten.py`](tests/e2e/test_shorten.py) holds the post back in a browser to pin both.

Every partial response carries the asset version so the client can tell a stale tab from a fresh deploy. These examples serve assets straight off disk with no hashed manifest to derive a version from, so `config/settings.py` names the release tag itself with `"ASSET_VERSION": "v1"`. The same string stamps every asset URL and every partial response, and bumping it is what asks an open tab to reload.

### 7. Components: simple, composite, and shared

A component lives in `_components/<name>/`:

- **Simple**: a `component.djx` only, a pure template.
- **Composite**: `component.py` + `component.djx`. The Python side adds context via `@component.context("key")`.

[`_components/link_card/`](shortener/pages/_components/link_card/) is a composite. The template renders a card while the Python function computes a display URL via `reverse`:

```python
@component.context("short_url")
def short_url(link: Link) -> str:
    return reverse("slug_redirect", kwargs={"slug": link.slug})
```

Usage in a loop:

```djx
{% for link in recent_links %}
  {% component "link_card" %}
{% endfor %}
```

Every `{% component %}` prop compiles as a Django `FilterExpression`, so `title="Hello"` passes a literal while `link=link` passes the loop variable. The tag also forwards the parent template's flattened context, which is why the bare call above still lands the `link` loop variable inside the component and lets `ContextByNameProvider` fill the `link: Link` parameter of `short_url`. [`link_row`](shortener/pages/_components/link_row/component.djx) takes the explicit route and writes `{% component "link_card" link=link %}`.

The card also ships a co-located [`component.css`](shortener/pages/_components/link_card/component.css). The collector emits it once per page no matter how many cards render.

### 8. Shared `nav_link`: the framework marks the current link

Root nav and admin subnav need the same rule, and neither the example nor the shared kit writes it. Every full page passes through the framework's active-link pass, which marks each anchor inside a `<nav>`, a `[role=navigation]` or a `[data-next-nav]` element. A link to the current path gains `aria-current="page" data-next-current="page"`, a link to a segment prefix of it gains `data-next-current="ancestor"`, and a link to `/` is never an ancestor. The header links fill the `nav` slot of the shared `app_shell`, which renders them inside `<nav aria-label="Main">`, and the admin subnav sits inside the shared `nav` component, itself a `<nav>`.

[`_shared/_components/nav_link/component.py`](../_shared/_components/nav_link/component.py) only resolves the `href` and picks one class string per variant. Each string styles the marks through Tailwind's attribute variants, `aria-[current=page]:` for the current page and, on the `bar` variant, `data-[next-current=ancestor]:` for a section the visitor is inside:

```djx
{# exact page: the Stats tab is marked on /admin/stats/ only #}
{% component "nav_link" url_name="shortener:page_admin_stats" label="Stats" variant="tabs" %}

{# section: the header link reads as current anywhere under /admin/ #}
{% component "nav_link" url=admin_url label="admin" variant="bar" %}
```

No `resolver_match` lookup, no substring match on view names, no context processor. The `tabs` variant leaves the ancestor mark unstyled, so the "Links" tab at `/admin/` stays dim on `/admin/stats/` while the header link stays lit. `TestActiveNav` in [`tests/test_integration.py`](tests/test_integration.py) asserts the marks on both navs.

### 9. URL names and `{% url %}`

Every anchor in the project goes through `{% url %}`. [`config/urls.py`](config/urls.py) mounts the page tree with `pages("shortener")`, so its URLs sit under the `shortener` namespace, the label of the app. A tree that no `pages()` names stays in `include("next.urls")`, under the `next` namespace. The name format is `page_<prepare_url_name(url_path)>`:

| File | URL | Name |
| --- | --- | --- |
| `pages/page.py` | `/` | `shortener:page_` |
| `pages/admin/page.py` | `/admin/` | `shortener:page_admin` |
| `pages/admin/stats/page.py` | `/admin/stats/` | `shortener:page_admin_stats` |
| `pages/admin/links/[slug]/page.py` | `/admin/links/<slug>/` | `shortener:page_admin_links_slug` |

Use them as `{% url 'shortener:page_admin' %}` or with args: `{% url 'shortener:page_admin_links_slug' slug=link.slug %}`. Python code passes the namespace to the reverse helpers, `page_reverse("admin", namespace="shortener")`. Rename files freely. Templates stay correct because they never hardcode paths.

### 10. Custom DI provider: `DBySlug[Link]`

The shared kit's [`next_dj_examples_shared/slugs.py`](../_shared/next_dj_examples_shared/slugs.py) implements a typed injection marker that fetches the row of any model from the URL `slug`, and the wiki resolves its articles through the same class:

```python
class DBySlug[T](DDependencyBase[T]):
    __slots__ = ()


def _by_url_slug(model_cls, context):
    slug = context.url_kwargs.get("slug")
    if slug is None:
        raise Http404
    try:
        return model_cls.objects.get(slug=str(slug))
    except model_cls.DoesNotExist as exc:
        raise Http404 from exc


class SlugRowProvider(RegisteredParameterProvider):
    def can_handle(self, param, _context) -> bool:
        return self.static_can_handle(param)

    def static_can_handle(self, param) -> bool:
        return get_origin(param.annotation) is DBySlug

    def resolve(self, param, context):
        (model_cls,) = get_args(param.annotation)
        return _by_url_slug(model_cls, context)

    def compile_resolve(self, param):
        (model_cls,) = get_args(param.annotation)
        return partial(_by_url_slug, model_cls)
```

Three non-obvious details:

1. **Python 3.12 generic syntax is required.** `class DBySlug[T](DDependencyBase[T])` makes `DBySlug[Link]` a parameterised generic whose origin is `DBySlug`. Writing `class DBySlug(DDependencyBase[Link])` instead gives you a non-generic class and `get_origin(DBySlug[Link])` returns `None`.
2. **The provider registers itself on import.** The `RegisteredParameterProvider.__init_subclass__` hook records the class when its module is imported, and every page that declares a `DBySlug` parameter imports the marker from that module, so the class is registered before the plan of that page compiles. A provider that lives in the app goes into its `deps.py`, which the framework imports at startup. Either way `ShortenerConfig` carries no `ready()`.
3. **The verdict is static and the lookup is compiled.** `static_can_handle` answers from the annotation alone, so the plan compiler names `SlugRowProvider` the owner of that parameter once per callable instead of polling every provider on every request, and `compile_resolve` unpacks the model out of `DBySlug[Link]` once per plan so a request pays for the query alone. Both paths call the same `_by_url_slug`, so the compiled filler can never drift from `resolve`.

Use it anywhere:

```python
@context("link")
def current_link(link: DBySlug[Link]) -> Link:
    return link
```

A URL that captures no `slug` is a `404` rather than a `KeyError`. A page route always captures it, but a form action reads the kwargs of the origin URL the client posted, and that URL may be any page of the site.

### 11. A plain Django view beside the file router: `/s/<slug>/`

`/s/<slug>/` answers with a redirect and never renders HTML. It could live under `pages/`: a module-level `render()` outranks the composed template, and returning any `HttpResponseBase` from it short-circuits the layout and asset pipelines entirely. The example keeps the redirect as a plain view in [`views.py`](shortener/views.py) instead, to show that both routing styles share one URLconf:

```python
urlpatterns = [
    path("s/<slug:slug>/", redirect_slug, name="slug_redirect"),
    path("", pages("shortener")),
    path("", include("next.urls")),
]
```

The project route comes first, so a hand-written path always wins over a page route of the same shape. Its `name="slug_redirect"` is a normal URL name, which is why the `link_card` component reverses it exactly like a file-router name.

### 12. Hot-path cache + flush command

The redirect bumps a counter in `LocMemCache` rather than SQLite:

```python
# cache.py
def increment_clicks(slug: str) -> int:
    key = _key(slug)
    cache.add(key, 0)
    return cache.incr(key)
```

The in-process counters are later persisted in one transaction:

```bash
uv run python manage.py flush_clicks
# flushed 42 clicks
```

[`flush_clicks`](shortener/management/commands/flush_clicks.py) is a standard Django management command that calls [`shortener.cache.flush_clicks()`](shortener/cache.py). The flush subtracts its snapshot with `cache.decr` once the transaction commits, instead of deleting the key, so a click that lands between the snapshot and the write survives for the next flush.

### 13. Counting dispatched actions with `action_dispatched`

[`signals.py`](shortener/signals.py) hangs one receiver off the framework's `action_dispatched` signal, bumps a per-action counter in the cache, and keeps an index of the names seen so far:

```python
@receiver(action_dispatched)
def _on_action_dispatched(action_name: str, **kwargs) -> None:
    ACTIONS.bump(action_name)
```

`ACTIONS` is a `CacheCounters("shortener:action:")` from the shared kit ([`next_dj_examples_shared/counters.py`](../_shared/next_dj_examples_shared/counters.py)). `bump` seeds the counter with `cache.add`, increments it with `cache.incr`, and records the key in an index it updates under one lock, and `action_counts()` reads every indexed counter back through `ACTIONS.read()`.

The framework imports `signals.py` at startup, so the receiver connects with no `ready()` code, and [`admin/stats/page.py`](shortener/pages/admin/stats/page.py) exposes `action_counts()` as the `form_actions` context. Submitting the create form, an edit of a destination, a delete, or a clicks reset moves a row in that card without any of those handlers knowing the counter exists.

### 14. Robots from the config

[`config/robots.py`](config/robots.py) answers one group per host, and `NEXT_FRAMEWORK["SEO"]["ROBOTS"] = "config.robots"` names the module:

```python
def rules(request: HttpRequest) -> list[RobotsRule]:
    return [RobotsRule(disallow="/" if on_go(request) else "/s/")]
```

The setting switches `/robots.txt` on, rendered as `text/plain; charset=utf-8` with `User-agent: *` and `Disallow: /s/`, or `Disallow: /` on `go.localhost`, whose redirects start at the root. `rules` may be a plain list as well, and a callable reads the request. The module sits beside the settings because the file describes the host and not a page tree. There is no `Sitemap:` line, since no sitemap is served. `/s/<slug>/` is the plain Django view of section 11, a redirect that bumps the click counter of section 12 on every hit. A crawler chasing short links would count as traffic, and there is nothing at those URLs to index. `/admin/` is left open on purpose. Its [`page.py`](shortener/pages/admin/page.py) declares `"robots": {"index": False}`, and a crawler has to fetch a page to read that tag. There is no `sitemap.py` here. The one page a host wants in an index is its `/`, and a document listing it would add nothing, so `/sitemap.xml` stays a 404. A project that adds a `sitemap.py` gets the `Sitemap:` line from the framework, as the [markdown-blog](../markdown-blog/) and the [wiki](../wiki/) show.

`NEXT_FRAMEWORK["SITE"]` in [`config/settings.py`](config/settings.py) names `config.hosts.site_url`, which answers `https://short.example` or `https://go.short.example` by the host of the request, and pins `INDEXABLE` to `True`. The default `"auto"` follows `DEBUG`, so the dev server would put `noindex` on every page and send `/robots.txt` under `X-Robots-Tag: noindex, nofollow`. The pinned value shows the pages and the headers a deploy serves.

### 15. A quick look as an intercepting route

The `View details` link of a row on `/admin/` carries `data-next-layer="link-peek"`. The click asks for `/admin/links/peeked/` with the zone name, and the address bar keeps that URL while a modal opens over the list. A reload, a shared link and a visit without the attribute render the real link page with its reset button, and Back closes the modal.

The modal is the directory [`admin/(.)links/[slug]`](shortener/pages/admin/%28.%29links/%5Bslug%5D/). The scope of an intercept is the URL trail of the directory that holds it, here `admin`, and `(.)` appends `links/[slug]` to it, so the target is the link page and the brackets spell it exactly. The intercept routes nothing and `uv run python manage.py routes` lists it under its target with the zone it serves:

```
URLconf      URL                       Name  File                                           Access  Intercept
config.urls  /admin/links/<str:slug>/  -     shortener/pages/admin/(.)links/[slug]/page.py  public  link-peek
```

An intercept is a view of its target. A zone GET of the quick look runs the context of the link page, so the template reads the `link` that `link_context` builds, and the intercept [`page.py`](shortener/pages/admin/%28.%29links/%5Bslug%5D/page.py) declares only what the modal shows beyond the page, the clicks still waiting in the cache. Both resolve the row through `DBySlug[Link]` from the `slug` of the target URL. Its metadata folds over the metadata of the link page and titles the tab `Quick look · peeked · next.dj shortener` until the modal closes. The access rule of the intercept is the rule of the link page joined with what its own path declares. The link page calls `page.public()`, so the quick look is public with no declaration of its own, and the `Access` column above shows that joined rule.

#### Editing the destination from the modal

The [`template.djx`](shortener/pages/admin/%28.%29links/%5Bslug%5D/template.djx) wraps the `link_card`, two `stat_card` tiles and the edit form of the link page in `{% zone "link-peek" %}`:

```django
{% form "edit_link_form" zone="link-peek" class="space-y-2" %}
  <input id="peek_url" name="url" type="url" value="{{ form.url.value }}">
  <button type="submit">Save</button>
{% endform %}
```

The intercept declares no form. A name in its template resolves against its own `page.py` first, then against the page of its target, then against the shared actions, so `edit_link_form` is the `EditLinkForm` of section 5 with the same endpoint and the same owner rule. The form posts the target URL as its origin, so `instance_from_url` binds the row the modal shows. The runtime sends the address of the page under the modal in `X-Next-Origin`, and the dispatcher admits the POST under the rule of the quick look before the form runs.

A valid save ends in the default `on_valid` of a `ModelForm`, which saves the row and calls `redirect_back`. The return page of a POST from a modal is the page under it, so the response is a `visit` of `/admin/`, the runtime closes the modal with a full load of the list, and the row shows the new destination under the `Destination updated.` message the admin layout renders. The same form on the full link page has no modal around it, so `redirect_back` returns to `/admin/links/<slug>/` there. An invalid URL never reaches `on_valid`, and the dispatcher morphs `link-peek` with the error inside the open modal. The quick look leaves the reset form out, so the destructive action lives on the full page only. The zone answer now carries a CSRF token beside the slug, and the `page.compress(enabled=False)` of the link page of section 16 keeps it plain as well.

`TestLinkPeek` pins the server side, the form in the zone, the `visit` of the list after a save and the error morphed into the modal. [`tests/e2e/test_peek.py`](tests/e2e/test_peek.py) drives the modal in a browser, the URL and title on open and close, Back, Escape, reload, the link to the full page, and a save that lands on the list with the new destination.

### 16. Keeping one page out of compression

`CompressionMiddleware` sits in `MIDDLEWARE` and compresses every buffered HTML page over the minimum size for a client that sends `Accept-Encoding`. The detail page of a link, [`admin/links/[slug]/page.py`](shortener/pages/admin/links/%5Bslug%5D/page.py), renders a CSRF token for its reset form beside a slug the visitor chose in the URL. Compressing a body that holds a secret next to input the visitor controls leaks the secret through the size of the result, so the page opts out with one module-level call:

```python
page.public()
page.compress(enabled=False)
```

Every response of that page goes out plain, the full page and its zone answers alike, while `/admin/` and the other pages keep their encoding. `TestCompressionOptOut` asks both for `gzip` and checks that `/admin/links/<slug>/` answers with no `Content-Encoding` header and `/admin/` answers with `gzip`.

### 17. Transactions: `page.transaction(atomic="writes")` and `skip_atomic_requests`

[`settings.py`](config/settings.py) sets `ATOMIC_REQUESTS` on the database, so next.dj wraps every page request in a transaction, a `GET` included, as Django would wrap a view. Two spots opt out of that default.

The stats page mostly reads and writes on request. [`pages/admin/stats/page.py`](shortener/pages/admin/stats/page.py) declares `page.transaction(atomic="writes")`, and its `totals` context saves the cached clicks when the URL carries `?sync=1`:

```python
page.transaction(atomic="writes")


@context("totals")
def totals(request: HttpRequest) -> dict[str, int]:
    if request.GET.get("sync"):
        apply_clicks()
    return {**link_totals(), "pending": sum(pending_clicks().values())}
```

A plain visit runs in autocommit and issues no `BEGIN`. With `?sync=1` the reads before the first `UPDATE` run in autocommit, the transaction opens right before that `UPDATE`, and everything after it commits or rolls back as one unit.

[`apply_clicks`](shortener/cache.py) registers the cache subtraction with `next.transactions.on_commit`. The hook waits for the commit, so a request that fails after the writes rolls the rows back and drops the hook. The cache keeps every click the database lost. [`flush_clicks`](shortener/cache.py) wraps the same function in `transaction.atomic()` for the management command.

The `reset_clicks` action goes the other way round. It drops the counter first, because the home badge it morphs afterwards has to show the new total, and a rollback brings no cache entry back. The action therefore registers the return of the clicks with `next.transactions.on_rollback`:

```python
dropped = reset_clicks(slug)
on_rollback(partial(increment_clicks, slug, dropped))
```

When the home page fails to render or the commit fails, the hook adds the dropped clicks to whatever was counted since. An action that lands runs no such hook. `TestResetClicksMorphsForeignBadge` breaks the render and finds the clicks in place.

The redirect view is hot and holds nothing in the database for long, so [`views.py`](shortener/views.py) decorates it with `skip_atomic_requests` from `next.transactions`. Django's own `non_atomic_requests` takes an alias, and the decorator marks every alias the project holds, the one the next.dj policy owns.

[`TestViewTransactions`](tests/test_integration.py) watches `connection.in_atomic_block` through `connection.execute_wrapper`. It proves that the stats read stays in autocommit, that the `UPDATE` of a sync runs inside a transaction, that a failure after the write restores the rows and leaves the cache counters in place, that `/s/<slug>/` opens no transaction, and that a page with no declaration follows `ATOMIC_REQUESTS`.

### 18. A second host with its own URLconf

A short link gains from a short address, so the redirect also answers at the root of a host that serves nothing else. One process serves both hosts, and [`config/hosts.py`](config/hosts.py) picks the URLconf of a request in a middleware:

```python
class GoHostMiddleware:
    def __call__(self, request):
        if on_go(request):
            request.urlconf = GO_URLCONF
        return self.get_response(request)
```

It stands above `CommonMiddleware`, which reads `request.urlconf` to add a trailing slash. Django keeps no list of the values a middleware may set, so the settings name the module, and next.dj finds the page trees, actions and assets of both:

```python
ROOT_URLCONF = "config.urls"
NEXT_FRAMEWORK = {"URLCONFS": ["config.go_urls"]}
```

[`config/go_urls.py`](config/go_urls.py) mounts the pages of the [`go`](go/) app, and the catch-all slug comes last, so it takes no address from a page:

```python
urlpatterns = [
    path("", pages("go")),
    path("", include("next.urls")),
    path("<slug:slug>/", redirect_slug, name="slug_redirect"),
]
```

Three rules hold the two hosts apart:

- **Each tree is mounted with `pages()`, the main one too.** A tree that stays in `next.urls` answers on every host that includes it, so without `pages("shortener")` the admin panel would open at `go.localhost/admin/`.
- **Each URLconf includes `next.urls`.** The endpoints of the form actions, the CSRF token and the route table live there, and `manage.py check` reports a URLconf that leaves it out as `next.urls.W001`.
- **An action of a page runs only where the page answers.** Posting `delete_link` to `go.localhost` is a `403`, although both hosts serve the endpoint.

`uv run python manage.py routes` prints a `URLconf` column once a project names several, and `/` appears in it twice, as `shortener:page_` and `go:page_`.

A reverse reads the URLconf of the request alone. The link page shows the address on the other host, so `go_url` names the URLconf and puts the origin in front:

```python
def go_url(request: HttpRequest, slug: str) -> str:
    path = reverse("slug_redirect", urlconf=GO_URLCONF, kwargs={"slug": slug})
    return f"{_origin(request, GO_HOST)}{path}"
```

Both hosts share [`host/layout.djx`](host/layout.djx). A page of the other tree has no name to reverse, and `{% url ... as %}` answers an empty string for it, by which the header picks its link:

```djx
{% url "shortener:page_admin" as admin_url %}
{% if admin_url %}
  {% component "nav_link" url=admin_url label="admin" variant="bar" %}
{% else %}
  {% component "nav_link" url_name="go:page_" label="Look up a link" variant="bar" %}
{% endif %}
```

The form at `/` only looks a slug up, so [`PreviewLinkForm`](go/pages/page.py) sets `Meta.repeatable = True`. Its form carries no number, and a visitor who goes back to it may look up another slug, or the same one again, without the note of section 5 that the form was sent before.

`TestGoHost` sends the `Host` header through `NextClient(headers={"host": "go.localhost"})` and pins what each host serves and refuses. [`tests/e2e/test_go_host.py`](tests/e2e/test_go_host.py) follows a short address and the lookup in a browser.

## Gotchas

### PEP 563 and DI annotations

The DI resolver reads the resolved type hints of a callable, so deferred annotations do not break a `DBySlug[Link]` parameter by themselves. They make the failure silent and total instead. A single name the resolver cannot evaluate drops the whole callable back to its raw annotations, where every parameter is a **string**, `typing.get_origin(string)` returns `None`, and `SlugRowProvider` never claims the parameter.

Two rules:

1. **Do not use `from __future__ import annotations` in a `page.py` or `component.py` that declares DI-injected parameters** (see [`admin/links/[slug]/page.py`](shortener/pages/admin/links/[slug]/page.py)).
2. **Types used in DI annotations must be runtime-importable**, not hidden behind `if TYPE_CHECKING`. The resolver uses `typing.get_type_hints` to evaluate strings and needs the type in module globals.

### An unresolvable `{% component %}` prop renders empty

`{% component "card" title=some_var %}` resolves `some_var` against the template context. A name that is not there resolves to Django's `string_if_invalid` instead of raising, so a typo in a prop name shows up as a blank slot rather than an error. Quoted literals are demoted from `SafeString` to plain `str` so `{{ prop }}` autoescapes. Opt back in with `prop=value|safe`.

## Further reading

- [next/urls/backends.py](../../next/urls/backends.py): file router implementation.
- [next/deps/providers.py](../../next/deps/providers.py): DI base classes used by `DBySlug`.
- [next/forms/dispatch/](../../next/forms/dispatch/): form action dispatch pipeline.
- [next/components/context.py](../../next/components/context.py): `@component.context` mechanics.
- [next/pages/loaders.py](../../next/pages/loaders.py): layout composition logic.
- [next/partial/](../../next/partial/): zones, patch envelopes, and the fallback contract used in section 6.
- [next/seo/](../../next/seo/): the robots view that renders the module of section 14.
- [next/intercept.py](../../next/intercept.py) and [next/partial/intercept.py](../../next/partial/intercept.py): the intercept table and the zone selection of section 15.
- [Serve a subdomain from its own URLconf](../../docs/content/howto/serve-a-subdomain-from-its-own-urlconf.rst): the setup of section 18 step by step.
