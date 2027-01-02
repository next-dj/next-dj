# Assets and JavaScript

Read this file before you add CSS or JavaScript, pass data to a script, mount a React or Vue island, or set up a Content Security Policy.

CSS and JavaScript live next to the template they serve. The framework links a file only on pages that render its owner, once per page, and needs no bundler. Links and in-place updates change parts of the page without loading a new document, so scripts attach to elements as they appear, not to the page load.

## Contents

- [Minimal example](#minimal-example)
- [Name the files](#name-the-files)
- [Attach behaviour](#attach-behaviour)
- [Pass values to a script](#pass-values-to-a-script)
- [Use a shared or vendor file](#use-a-shared-or-vendor-file)
- [Mount a React or Vue island](#mount-a-react-or-vue-island)
- [Work with the client router](#work-with-the-client-router)
- [Set up a Content Security Policy](#set-up-a-content-security-policy)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Minimal example

The outermost layout holds `{% collect_styles %}` in `<head>` and `{% collect_scripts %}` at the end of `<body>`, as in [SKILL.md](../SKILL.md). The second tag also loads the client runtime, so without it there is no `window.Next`, no partial updates and no client router.

`notes/pages/_components/note_card/component.djx`:

```jinja
<article class="note-card" data-note-id="{{ note.pk }}">{{ note.title }}</article>
```

`notes/pages/_components/note_card/component.css`:

```css
.note-card--open { background: #f5f5f5; }
```

`notes/pages/_components/note_card/component.mjs`:

```javascript
const wired = new WeakSet();

Next.partial.onMount(".note-card", (card) => {
  if (wired.has(card)) return;
  wired.add(card);
  card.addEventListener("click", () => card.classList.toggle("note-card--open"));
});
```

## Name the files

The file name decides the owner, and any other name is ignored without a warning.

| Next to | Files | Linked when |
| --- | --- | --- |
| `template.djx` | `template.css`, `template.mjs`, `template.js` | this page renders |
| `layout.djx` | `layout.css`, `layout.mjs`, `layout.js` | any page below the layout renders |
| `component.djx` or `component.py` | `component.css`, `component.mjs`, `component.js` | the component renders |

Styles load in the order layout, page, component. Class names are global, so prefix them with the component name.

Prefer `.mjs`. Classic `.js` files share one global scope, and a second file that also declares `const wired` at its top level fails to run.

## Attach behaviour

`Next.partial.onMount(selector, callback)` runs for each match in the current document and for each match that a navigation, a zone update or a modal brings later. It replaces `DOMContentLoaded`, which fires once per loaded document.

- The callback runs again for an element that an update changed in place, so guard it as in the example above.
- Use a `WeakSet` for the guard. A `data-wired` attribute survives in the copy of the page that the Back button restores, while the listeners do not.
- For clicks and input, one `document.addEventListener` with `event.target.closest("[data-copy]")` at the top level of the file covers elements that come and go, with no guard.
- Release timers, observers and widgets on `next:removed`. It fires on the root of the removed subtree, so search inside it, as the island below does.

Before you write a script, check [partial-rendering.md](partial-rendering.md). Live search, inline edit, modals, infinite lists and polling need only attributes.

## Pass values to a script

A value that belongs to one element goes into a `data-*` attribute, where the template escapes it. A value that belongs to the page is published with `serialize=True`.

`notes/pages/page.py`, added to the core pattern:

```python
from notes.models import Note

from next import Depends, context

@context("note_count", serialize=True)
def note_count(scope=Depends("scope")) -> int:
    return Note.objects.visible_to(scope).count()
```

`notes/pages/template.mjs`, for a `<span data-note-count></span>` in `template.djx`:

```javascript
const show = (el) => {
  el.textContent = Next.context.note_count ?? 0;
};

Next.partial.onMount("[data-note-count]", show);
Next.on("context-updated", () => {
  document.querySelectorAll("[data-note-count]").forEach(show);
});
```

An in-place update that leaves the `<span>` alone still changes the value, so the second listener is needed.

- The value must be JSON-encodable. Return a `dict`, a `list` or a scalar, not a model or a `QuerySet`. Dates, `Decimal`, `UUID` and lazy strings arrive as strings, and `NaN` raises `TypeError`. Send an integer id above 2**53 as a string, because JavaScript rounds it.
- A pydantic model is refused by default. Set `"JSON_SERIALIZER": "next.serializers.PydanticJsonSerializer"` in `NEXT_FRAMEWORK`, and `serialize=True` and the values of `Patches` take models without `model_dump()`.
- Read `Next.context` inside the callback. A navigation replaces its values, and a copy taken at load time goes stale. The `context-updated` callback receives `{ context, changed }`.
- Everything serialized is visible in the page source, so publish no secrets and no fields the user may not see.

## Use a shared or vendor file

A reference without a scheme or a leading slash is a staticfiles name. It follows `STATIC_URL` and gets the content hash in production, which a hardcoded `/static/...` path does not.

`notes/pages/layout.djx`, inside `<head>`:

```jinja
{% use_style "notes/app.css" %}
{% collect_styles %}
<link rel="icon" href="{% asset "notes/icon.svg" %}">
```

- A compiled bundle such as Tailwind is written to `notes/static/notes/app.css` and named like this in the root layout. Run the build before `collectstatic`.
- A vendor script goes into the template that needs it, as `{% use_script "https://cdn.example.com/chart.js" %}` or `{% use_module "notes/vendor/chart.mjs" %}`. Files named by these tags load before the co-located ones.
- `component.py` and `page.py` can list files instead, as `scripts = ["notes/vendor/chart.mjs"]` and `styles = [...]`. They load after the co-located files of that page or component.
- Analytics, chat and other third-party tags belong in `scripts.py`, see [seo-and-metadata.md](seo-and-metadata.md).

## Mount a React or Vue island

The server renders an empty host element with its props, and a bundled module mounts into it. Reach for an island only for a widget with rich client state.

`notes/pages/_components/note_stats/component.py`:

```python
import json

from notes.models import Note

from next import component

scripts = ["notes/islands/note_stats.mjs"]

@component.context("props_json")
def props_json(note: Note) -> str:
    return json.dumps({"title": note.title, "words": len(note.body.split())})
```

`notes/pages/_components/note_stats/component.djx`:

```jinja
<div data-note-stats data-next-keep data-next-key="{{ note.pk }}" data-props="{{ props_json }}"></div>
```

`frontend/note_stats.jsx`:

```javascript
import { createRoot } from "react-dom/client";
import { NoteStats } from "./NoteStats.jsx";

const roots = new WeakMap();

Next.partial.onMount("[data-note-stats]", (el) => {
  if (roots.has(el)) return;
  const root = createRoot(el);
  root.render(<NoteStats {...JSON.parse(el.dataset.props)} />);
  roots.set(el, root);
});

document.addEventListener("next:removed", ({ target }) => {
  if (!(target instanceof Element)) return;
  for (const el of [target, ...target.querySelectorAll("[data-note-stats]")]) {
    roots.get(el)?.unmount();
    roots.delete(el);
  }
});
```

```bash
npm install react react-dom esbuild
npx esbuild frontend/note_stats.jsx --bundle --format=esm --jsx=automatic --minify --outfile=notes/static/notes/islands/note_stats.mjs
```

`data-next-keep` stops an update from rewriting the DOM that the island owns, its attributes included, so new `data-props` do not reach a mounted island. Send it fresh data with an event or through `Next.context`. `data-next-key` names the record, so another note mounts an island of its own. Without it the island of the previous note stays on screen after a click on a link to the next one. Vue takes the same shape with `createApp(NoteStats, props)`, `app.mount(el)` and `app.unmount()`.

## Work with the client router

The router is on by default. A click on a link to another page keeps the shared layouts on screen and swaps the rest. A link to a page with another root layout loads a new document.

- Opt a link or a region out with `data-next-router="off"` on it or on an ancestor.
- Opt a page out with `page.router(navigate=False)` in its `page.py`, for a page whose scripts need a fresh document.
- React to a finished navigation with `document.addEventListener("router:commit", ({ detail }) => ...)`, where `detail.url` is the new address. `router:before` can be cancelled with `preventDefault()`.
- Read the address of the page an element is on with `Next.navigation.current(el).url`, not from `location`, which shows the address of an open modal. A filter that changes an address fires `next:address` on `document` with `detail.url`, and no `router:commit`.
- Navigate from code with `Next.router?.visit("/notes/")`. The router loads asynchronously, so `Next.router` is undefined at first.

## Set up a Content Security Policy

The framework puts the nonce of the request on every tag it writes. With Django 6.0 or later, add the middleware of Django and put `django.template.context_processors.csp` into the `context_processors` of `TEMPLATES`. On an older Django install django-csp, which is detected as well.

`config/settings.py`:

```python
from django.utils.csp import CSP

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    # the rest of the list
]

SECURE_CSP = {
    "default-src": [CSP.SELF],
    "script-src": [CSP.NONCE, CSP.STRICT_DYNAMIC],
    "style-src": [CSP.SELF, CSP.NONCE],
    "object-src": [CSP.NONE],
    "base-uri": [CSP.NONE],
}
```

Write an inline script as `{% #use_script %}...{% /use_script %}`, which gets the nonce, and avoid `onclick` and `style` attributes, which the policy refuses.

The client runtime connects only to the origin of the page, WebSocket included, so `default-src` covers it here. A policy with `"default-src": [CSP.NONE]` also needs `"connect-src": [CSP.SELF]`, or every partial request fails.

## Gotchas

- `component.mjs` cannot import a neighbour such as `./helpers.mjs`, because only the names in the table are published. Bundle the code, or put the shared module under `static/`.
- Each file runs once per loaded document, however many times its component appears. Code at the top level that searches the DOM misses every element that a later navigation or update brings.
- With `serialize=True` in a component that renders in a loop, only the value of the first instance reaches `Next.context`. Use `data-*` attributes for values that differ per instance.
- A `<script>` tag inside a zone, a modal or a patch is removed and never runs. A navigation that brings an inline `<script>` without a nonce loads the whole document, which `next.router.W002` reports.
- A second `{% collect_styles %}` or `{% collect_scripts %}` in an inner layout prints every file twice.
- A wrong staticfiles name renders a URL that answers 404 in development and raises an error under a manifest storage.
- With a nonce a cached page is sent as `private`, so a CDN keeps none of it, and `next.assets.W013` lists the pages. [production.md](production.md) covers static files and caching.

## Verify

```bash
uv run python manage.py findstatic next/components/notes/pages/note_card.css
uv run python manage.py check
```

The published name is `next/components/<app>/pages/<component>.css` for a component, `next/<app>/pages/index.css` for the root page and `next/<app>/pages/layout.css` for the root layout. If `findstatic` finds nothing, `next.assets.NextStaticFilesFinder` is missing from `STATICFILES_FINDERS`.

In a test, assert that the published name is in the HTML of a page that renders the component. In a browser, check that the behaviour still works after following a link to the page and after pressing Back.

## Read more

- [Co-located files](https://next-dj.readthedocs.io/en/stable/content/topics/assets/co-located-files.html)
- [Co-located JavaScript under partial updates](https://next-dj.readthedocs.io/en/stable/content/topics/partial-rendering/co-located-js.html)
- [Framework islands](https://next-dj.readthedocs.io/en/stable/content/topics/partial-rendering/framework-islands.html)
- [The router in the browser](https://next-dj.readthedocs.io/en/stable/content/topics/router/browser.html)
- [CSP and nonce](https://next-dj.readthedocs.io/en/stable/content/security/csp-and-nonce.html)
