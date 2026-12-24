# `examples/_shared`: UI kit for next.dj examples

A shadcn-inspired component palette that every next.dj example pulls in through the regular component subsystem. **Not** part of the `next-dj` package. It is a worked example of how to set up a shared component root with the [components](../../docs/content/topics/components.rst) and [assets](../../docs/content/topics/assets/) systems. Copy it into your own project the same way the examples here do, or use it as a reference for building your own kit.

## Why a shared kit

Without one, every page tree copypastes utility classes for buttons, cards, badges, tables, and form fields, and each layout drifts into its own `max-w-*`, its own flavour of "muted text", and its own way to render an outline button. The shared kit collapses that into one Python-friendly `{% component %}` call per primitive and one set of CSS variables for the palette.

## Layout

```
examples/_shared/
├── _components/
│   ├── page_head/{component.djx}                # <head>, Tailwind CDN + inline config, tokens
│   ├── app_shell/{component.djx}
│   ├── button/{component.djx,component.py}
│   ├── card/{component.djx}
│   ├── badge/{component.djx,component.py}
│   ├── input/    textarea/    label/    field/
│   ├── select/    segmented/    switch/          # widget targets for choice and boolean fields
│   ├── alert/{component.djx,component.py}
│   ├── flash_messages/{component.djx,component.py}
│   ├── table/    nav/    nav_link/{component.djx,component.py}
│   ├── page_header/    container.djx    section/    separator.djx
│   ├── empty_state/    skeleton/    avatar/    stat_card/
│   ├── dropdown/{component.djx,component.mjs}
│   ├── dialog/{component.djx,component.mjs}
│   ├── markdown_preview/{component.djx,component.py,component.css}
│   └── markdown_textarea/{component.djx}                # textarea + preview pane, one widget target
├── next_dj_examples_shared/
│   ├── __init__.py
│   ├── fragments.py   # render one component by name into a patch payload
│   ├── markup.py      # Markdown to sanitised HTML, used by Markdown-enabled examples
│   ├── slugs.py       # DBySlug[Model], the row the URL slug names, as a DI provider
│   ├── counters.py    # CacheCounters, counters in the cache with the index of their keys
│   └── vite.py        # ViteManifestBackend and the dev client helper for Vite-built assets
├── e2e_support/
│   ├── browser.py     # the page probe failing a browser test on console errors and failed requests
│   ├── server.py      # a live ASGI server for the realtime browser suites
│   ├── settings.py    # browser context arguments, free of playwright imports
│   └── suite.py       # the shared browser suite fixtures and its skip without the e2e group
└── static/shared/
    ├── css/
    │   ├── tokens.css     # CSS custom properties (--background, --primary, --radius, …)
    │   └── base.css       # body backdrop, focus rings, font stack
    └── js/
        └── base.mjs       # the "/" shortcut focusing the first search input
```

## Wiring it into a project

Three changes inside `config/settings.py`:

```python
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
SHARED_DIR = BASE_DIR.parent / "_shared"
sys.path.insert(0, str(SHARED_DIR))

STATICFILES_DIRS = [SHARED_DIR / "static"]

NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [...],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(SHARED_DIR / "_components")],
            "COMPONENTS_DIR": "_components",
        }
    ],
}
```

The `DIRS` entry registers `_shared/_components` as a **global** root. Components inside resolve at the empty route scope and become callable from every template (see the [components topic](../../docs/content/topics/components.rst), "Component Scope" section).

`STATICFILES_DIRS` adds the shared static tree, so `page_head` asks for `shared/css/tokens.css`, `shared/css/base.css` and `shared/js/base.mjs` by staticfiles name instead of by URL. A name follows `STATIC_URL` and picks up the digest under `ManifestStaticFilesStorage`, which a hardcoded `/static/shared/...` path never does.

The kit ships namespaced Python helpers in `next_dj_examples_shared`, so imports do not shadow common top-level modules such as `markup` or `fragments`. Every example adds `sys.path.insert(0, str(SHARED_DIR))` next to `SHARED_DIR` in `config/settings.py`, `_template` included, which mirrors the `pythonpath = . ../_shared` line their `pytest.ini` carries. The preview component imports `markdown` and `nh3` with its module, so a project that registers the shared kit installs both packages. A project that forgets the import path does not fail silently: the import failure of a `component.py` is reported as `next.components.E013`. Importing every user module costs a full tree walk, so that one is a deployment check and runs under `manage.py check --deploy` rather than on every command. `next_dj_examples_shared.markup` holds `render_markdown`, the one place Markdown becomes HTML: it renders the body and passes the result through the `nh3` allowlist sanitiser, which keeps a fixed set of tags and attributes and the `http`, `https` and `mailto` schemes and drops everything else. `next_dj_examples_shared.slugs` holds the marker `DBySlug[Model]` and `SlugRowProvider`, which injects the row named by the URL `slug` or raises `Http404`, used by the shortener and the wiki. `next_dj_examples_shared.counters` holds `CacheCounters(prefix)`, counters in the default cache with the index of their keys: `bump` seeds or increments one, `read` returns the indexed ones still cached, `forget` drops expired names and `drain` empties the store. Every index update re-reads the index under one lock, so no update writes back a stale copy. The lock is per process, which is also the reach of `LocMemCache`, and a deployment on a shared cache keeps the index in a structure the cache updates atomically, such as a Redis set. `next_dj_examples_shared.vite` holds `ViteManifestBackend`, the asset backend the kanban board and the live polls serve their one bundled kind through. Its options name the kind (`KIND`), the staticfiles directory of the build (`DIST`), the dev server (`DEV_ORIGIN`), the Vite root and the manifest path. With a dev origin the kind loads from the dev server, without one from the manifest, and a missing manifest or a manifest without the file raises `ViteBuildError`, since a source file served unbuilt is a page that loads and does nothing. `dev_origin()` reads the origin back from the configured backend and `prepend_dev_client(collector, origin, kind, *before)` puts the `@vite/client` module ahead of the scripts of a page that carries the kind, which is what the `collector_finalized` receivers of both examples call. `next_dj_examples_shared.fragments` holds `render_fragment(name, template_path, request, **props)`, which resolves one component through `next.components.get_component` and renders it through `render_component`, the pair a patch builder needs when it wants a component's markup without a wrapper template.

## Shared client behaviour

The `markdown_preview` component draws the Markdown preview pane. Its `component.djx` draws a labelled pane and its `component.py` turns the `source` prop into sanitised HTML through the shared [`next_dj_examples_shared.markup`](next_dj_examples_shared/markup.py) helper. No page template calls it directly. The `markdown_textarea` composite does: it renders the plain `textarea` primitive and the pane right under it, so `ComponentWidget("markdown_textarea", rows=12)` is a whole Markdown editor while `textarea` stays a control that knows nothing about Markdown. The framework auto-discovers the co-located `component.css` from inside that widget render and dedupes it into the page slots, so no manual static path is needed. The component ships no client script and no second Markdown parser. A page that wants the pane to follow the typing wraps its form in a zone and declares `validate="blur"` on the `{% form %}` tag, and the validate round trip re-renders the zone with the pane the server produced, which is what the wiki and multi-tenant forms do.

Each example houses the shared HTML envelope in a project-level page root listed under `PAGE_BACKENDS["DIRS"]`: `chrome/`, `host/`, `site/`, `frame/`, `shell/`, `portal/`, `instrument/`, `marketplace/`, `cockpit/`, `studio/`, or `root_pages/` depending on the project. The dir contains a single `layout.djx` (and optionally a `_components/` folder for project-shared components) that wraps every page rendered by the per-app `pages/` trees:

```django
<!DOCTYPE html>
<html lang="en">
{% component "page_head" %}
<body class="min-h-screen flex flex-col">
  {% #component "app_shell" brand="🔗 My app" brand_href="/" %}
    {% #slot "content" %}
      {% template %}
    {% /slot %}
  {% /component %}
  {% collect_scripts %}
</body>
</html>
```

`page_head` owns the entire `<head>`. It writes `{% metadata %}` where a hand-rolled head would write `<title>`, so the tab title, the description, the robots directive, the canonical link, the hreflang alternates and the Open Graph tags all come from the metadata chain of the page being rendered: `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` in the consuming project's settings, then the `metadata` dict or `@page.metadata` callable of every `page.py` from the root down. The component takes no `title` prop, a page that wants a different tab title declares it in its own `page.py`, and the tag works inside the component because a component render flattens the page context. It pulls in the Tailwind Play CDN, inlines a `tailwind.config` that maps the design tokens to short colour names (`bg-primary`, `text-muted-foreground`, `border-border`, …), and registers `tokens.css`, `base.css` plus `base.mjs` by staticfiles name. Pass `tailwind_plugins="typography"` to add the matching CDN plugin parameter, or use the `extra` slot to inject extra `<link>`/`<meta>`/`<style>` tags. The tab icon and the viewport are not props either. The icon comes from `"icons"` under `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]`, and every example points it at an `icon.svg` among its app static files. The viewport comes from `"viewport"` under `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]`. The component writes no `{% collect_head %}`, so the head scripts a `scripts.py` declares are written right before `</head>`, where the tag places them when a layout names no slot of its own.

To register the project-level root, list it in both backends' `DIRS` when you also want components to live there:

```python
NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [str(BASE_DIR / "site")],   # owns layout.djx
            "PAGES_DIR": "pages",
            ...
        },
    ],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [
                str(SHARED_DIR / "_components"),
                str(BASE_DIR / "site" / "_components"),  # project-shared components
            ],
            "COMPONENTS_DIR": "_components",
        },
    ],
}
```

The page backend entry makes the file router walk `site/` and treat its `layout.djx` as the outermost wrapper. The matching component backend entry registers `site/_components/` as a root-scope component source so a `site_footer` (or any other one-off component shared across the whole project) resolves from every template. The [`markdown-blog`](../markdown-blog/) example wires both, and [`multi-tenant`](../multi-tenant/) uses the same pattern with its `root_pages/` and `root_blocks/` directories.

## Design tokens and Tailwind config

`tokens.css` defines shadcn-style colour and radius variables on `:root`:

```css
:root {
  --background: 0 0% 100%;
  --foreground: 240 10% 3.9%;
  --primary: 240 5.9% 10%;
  --primary-foreground: 0 0% 98%;
  --secondary: 240 4.8% 95.9%;
  --muted: 240 4.8% 95.9%;
  --muted-foreground: 240 3.8% 46.1%;
  --accent: 240 4.8% 95.9%;
  --destructive: 0 84.2% 60.2%;
  --border: 240 5.9% 90%;
  --input: 240 5.9% 90%;
  --ring: 240 5.9% 10%;
  --radius: 0.5rem;
  --container: 72rem;
}
```

`page_head` ships an inline `tailwind.config` that maps each token to a short colour name with an `<alpha-value>` placeholder. Templates write the regular short form:

```django
<p class="bg-card text-card-foreground border-border">…</p>
<button class="bg-primary text-primary-foreground hover:bg-primary/90">Save</button>
<div class="bg-muted/40 text-muted-foreground">muted backdrop</div>
```

Per-tenant or per-app overrides drop a smaller block of CSS variables on `body` (the [`multi-tenant`](../multi-tenant/) example does this with `--tenant-accent` to recolour the brand without touching the global palette).

The same inline config also exposes `rounded-lg`/`md`/`sm` mapped to `var(--radius)` and `max-w-container` mapped to `var(--container)`.

## Component catalogue

Every entry below is a void call (`{% component "name" prop=value %}`) or a block call (`{% #component "name" %}{% #slot "content" %}…{% /slot %}{% /component %}`) depending on whether you need slots.

| Component | Props | Slots |
| --- | --- | --- |
| `page_head` | `tailwind_plugins`. The `<title>`, the icon, the viewport and the other head tags come from `{% metadata %}`, not from a prop | `extra` (extra `<link>`/`<meta>`/`<style>` injected before `</head>`) |
| `button` | `variant` (default/secondary/outline/ghost/destructive/link), `size` (sm/md/lg/icon), `type`, `href`, `target`, `name`/`value`, `disabled`, `text`, `extra` | `content` (falls back to `{{ text }}`) |
| `card` | `title`, `description`, `extra` | `content`, `footer` |
| `badge` | `variant` (default/secondary/outline/destructive/success/warning/info/muted), `text`, `extra` | `content` (falls back to `{{ text }}`) |
| `input` / `textarea` | `type`, `name`, `id`, `value`, `placeholder`, `autocomplete`, `required`, `disabled`, `autofocus`, `rows` (textarea), `errors` (truthy list flips the border to destructive), `aria_invalid`, `aria_describedby`, `extra` | None |
| `select` | `options` (filled by the widget), `name`, `id`, `multiple`, `required`, `disabled`, `autofocus`, `errors`, `aria_invalid`, `aria_describedby`, `extra` | None |
| `segmented` | `options` (filled by the widget), `name`, `errors`, `extra`. A radio group or a checkbox group drawn as one row of buttons | None |
| `switch` | `value` (a boolean), `name`, `id`, `required`, `disabled`, `autofocus`, `errors`, `aria_invalid`, `aria_describedby`, `extra` | None |
| `label` | `for_id`, `text`, `extra` | `content` (falls back to `{{ text }}`) |
| `field` | `label`, `for_id`, `use_fieldset` (a `<fieldset>` with a `<legend>` instead of a `<label>`), `required`, `help`, `error`, `extra` | `control` |
| `alert` | `variant` (default/info/success/warning/destructive), `title`, `text`, `extra` | `content` (falls back to `{{ text }}`) |
| `flash_messages` | None (drains `django.contrib.messages` off the request and maps each level tag onto an `alert` variant) | None |
| `table` | `extra`, `wrapper_extra` | `content` (write raw `<thead>`/`<tbody>`/`<tr>` inside) |
| `nav` | `extra` | `content` |
| `nav_link` | `url_name` (Django named route) **or** `url` (literal), `url_kwargs`, `url_args`, `label`, `variant` (tabs/pills/bar), `extra` | `content` (falls back to `{{ label }}`) |
| `page_header` | `eyebrow`, `title`, `description`, `extra` | `description` (falls back to `<p>{{ description }}</p>`), `actions` |
| `stat_card` | `label`, `value`, `hint`, `extra` | `value` (falls back to `{{ value }}`) |
| `empty_state` | `icon`, `title`, `description`, `extra` | `actions` |
| `app_shell` | `brand`, `brand_href`, `brand_icon`, `main_extra` | `brand` (falls back to brand text + icon + href chrome), `nav` (rendered inside `<nav aria-label="Main">` when filled), `actions`, `content`, `page_footer` |
| `dropdown` | `label`, `extra` | `trigger`, `items` |
| `dialog` | `id`, `title`, `description`, `extra` | `content`, `footer` |
| `markdown_preview` | `source` (raw Markdown rendered and sanitised server-side), `label` (defaults to `Preview`) | None |
| `markdown_textarea` | every `textarea` prop, passed through to the control it renders above the preview pane | None |

The `input` and `textarea` primitives double as `ComponentWidget` targets: `next.forms.ComponentWidget("input")` renders the bound field through the component, filling `name`, `id`, `value`, `errors`, `aria_invalid`, and `aria_describedby` from the field's state on every render and re-render. The forms examples (shortener, wiki, multi-tenant, kanban, audit-forms) all bind their fields this way. A widget render is a full render frame of its own, so a widget target may compose: `markdown_textarea` calls both `{% component "textarea" %}` and `{% component "markdown_preview" %}` from inside the widget render, and the nested components' co-located CSS and JS land in the same document as the page's own assets. The contract is documented in [`docs/content/topics/forms/field-components.rst`](../../docs/content/topics/forms/field-components.rst).

`select`, `segmented` and `switch` are targets for the widgets of choice and boolean fields. The class of the widget names the element the component draws, which is how Django learns where a `<label>` points and when a group needs a `<legend>`:

| Component | Widget class | Used by |
| --- | --- | --- |
| `select` | `ComponentSelect`, `ComponentSelectMultiple` | the window filter of [`observability`](../observability/) |
| `segmented` | `ComponentRadioSelect`, `ComponentCheckboxSelectMultiple` | the expiry of [`audit-forms`](../audit-forms/) |
| `switch` | `ComponentCheckboxInput` | the archive switch of [`kanban`](../kanban/), the acknowledgement of [`audit-forms`](../audit-forms/) |

`select` and `segmented` read `options`, and `{{ option.attrs_html }}` prints the attributes Django puts on each option, `selected` in a `select`, and `id`, `checked`, `required` and `disabled` in a `segmented`. `select` walks `options.groups`, so grouped choices become `<optgroup>`. `segmented` keeps a real input under every button, hidden from sight and not from the keyboard, so the arrow keys move the choice and the button shows the focus ring. `switch` is a native checkbox with `role="switch"`, toggled with Space and ringed on focus by `base.css`. It prints no `value` attribute on purpose, since `value="False"` on a ticked box would post as unticked.

## Quick recipes

A button with an explicit slot for an icon:

```django
{% #component "button" variant="default" %}
  {% #slot "content" %}
    <svg viewBox="0 0 20 20" class="h-4 w-4">…</svg>
    Save
  {% /slot %}
{% /component %}
```

A card with header, body, and an action bar in the footer:

```django
{% #component "card" title="Plan" description="Free for ever" %}
  {% #slot "content" %}<ul>…</ul>{% /slot %}
  {% #slot "footer" %}
    {% component "button" text="Choose plan" variant="default" %}
  {% /slot %}
{% /component %}
```

A form field with a server-side error and a Django widget passed in as the control:

```django
{% #component "field" label="Slug" for_id="id_slug" error=form.slug.errors|join:" " %}
  {% #slot "control" %}{{ form.slug }}{% /slot %}
{% /component %}
```

A group of radios or checkboxes, which a `<label>` cannot name. `use_fieldset` of the bound field answers for its widget, so the same call fits every field of a form:

```django
{% #component "field" label="Expiry" for_id=form.expiry.id_for_label use_fieldset=form.expiry.use_fieldset error=form.expiry.errors.0 %}
  {% #slot "control" %}{{ form.expiry }}{% /slot %}
{% /component %}
```

Active-state navigation. The framework marks every link inside a `<nav>`, a `[role=navigation]` or a `[data-next-nav]` element on each full page, `aria-current="page" data-next-current="page"` for the current path and `data-next-current="ancestor"` for a segment prefix of it. `nav_link` computes no state, each variant is one class string that styles those marks through Tailwind's `aria-[current=page]:` variant, and the `bar` variant styles the ancestor mark through `data-[next-current=ancestor]:` as well, so a section link stays lit on every page below it. The link must sit in a navigation container, which the `nav` slot of `app_shell` and the `nav` component both provide:

```django
{% #component "app_shell" brand="My app" brand_href="/" %}
  {% #slot "nav" %}
    {% component "nav_link" url_name="next:page_admin" label="Admin" variant="bar" %}
  {% /slot %}
  {% #slot "content" %}{% template %}{% /slot %}
{% /component %}
```

Inject an extra tag into the page head:

```django
{% #component "page_head" %}
  {% #slot "extra" %}
    <meta name="theme-color" content="#0f172a">
  {% /slot %}
{% /component %}
```

The kit ships `shared/css` and `shared/js` and no icon. The icon belongs to the consuming project, an `icon.svg` among its app static files declared under `icons` in the metadata defaults, which [`examples/_template`](../_template/) ships and every example grown from the scaffold keeps.

## Prop / slot naming

Slot and prop names live in separate namespaces. Caller slot content reaches the component scope under the `slot_<name>` key, separate from props (see the [components topic](../../docs/content/topics/components.rst), "Slots" section). The kit takes advantage of this and ships several composites where a slot intentionally shares a name with a prop so the prop drives the default while a slot still overrides it:

- `app_shell` exposes a `brand` slot that defaults to the standard brand chrome driven by `brand`, `brand_href`, and `brand_icon` props. Override the slot to drop in a custom SVG logo while keeping the same surrounding layout.
- `page_header` exposes a `description` slot whose default body is `<p>{{ description }}</p>`. Override it when the description needs richer markup than a plain paragraph allows.
- `stat_card` exposes a `value` slot that defaults to `{{ value }}`. Override it when the value needs additional decoration such as a trend arrow or a unit suffix.

The default-body path keeps the void call site short (`{% component "page_header" title="…" description="…" %}`) while the slot path stays available for the cases that need it.

## React and Vue alongside the kit

[`examples/kanban`](../kanban/) and [`examples/live-polls`](../live-polls/) keep their respective Vite-built React and Vue components for interactive surfaces (board drag-drop, SSE-driven chart). The surrounding chrome (header, page title, buttons, forms) comes from the shared `.djx` palette, so the visual language stays unified across template-only and SPA-style example apps. React and Vue files freely reuse the same Tailwind utilities and CSS custom properties, which is how the colour scheme stays consistent inside the mounted React tree.

## Cleanup checklist when adopting the kit

When you move an existing project onto the shared kit:

- Wire `SHARED_DIR`, the `sys.path` entry, `STATICFILES_DIRS`, and `COMPONENT_BACKENDS["DIRS"]` once in `settings.py`.
- Remove any per-app `nav_link` / `stat_card` / `card` that now duplicates a shared component, otherwise `manage.py check` raises `next.components.E006` (root namespace collision).
- Replace the `<head>` boilerplate (CDN script, two `{% use_style %}` lines, the `{% use_module %}` line, `{% collect_styles %}`) with `{% component "page_head" %}`, move the hand-written `<title>` into `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` as the `title` default, which `{% metadata %}` renders on every page that declares no title of its own, and move the favicon into an app static directory, declared under `icons` in the same defaults.
- Spell every project-local asset as a staticfiles name rather than a `/static/...` literal. `{% use_style %}`, `{% use_script %}`, `{% use_module %}` and the module-level `styles` and `scripts` lists hand a name to storage, and `{% asset %}` does the same for a bare `href` or `src`. A ready URL such as a CDN `https://` link passes through untouched.
- Replace bespoke colour classes (`bg-slate-50`, `text-slate-900`, `bg-indigo-600`, …) with the short token aliases (`bg-background`, `text-foreground`, `bg-primary`, …) so per-tenant overrides cascade correctly.
