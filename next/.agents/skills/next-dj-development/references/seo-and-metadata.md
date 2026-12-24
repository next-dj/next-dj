# SEO, metadata and third-party scripts

Read this file to set titles, descriptions, canonical and social tags, to publish a sitemap or `robots.txt`, or to add analytics with consent.

Metadata is declared in Python, in the settings and in each `page.py`, and one `{% metadata %}` tag in the root layout renders the whole head.

## Contents

- [Minimal example](#minimal-example)
- [Metadata from a database row](#metadata-from-a-database-row)
- [How the layers merge](#how-the-layers-merge)
- [Canonical, social and robots tags](#canonical-social-and-robots-tags)
- [Sitemap](#sitemap)
- [robots.txt and closed hosts](#robotstxt-and-closed-hosts)
- [Third-party scripts and consent](#third-party-scripts-and-consent)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Minimal example

`config/settings.py`:

```python
NEXT_FRAMEWORK = {
    "SITE": {"URL": "https://notes.example", "NAME": "Notes"},
    "METADATA": {
        "DEFAULTS": {
            "title": {"template": "{title} · {site_name}", "default": "Notes"},
            "description": "A notebook that lives in the browser.",
            "viewport": "width=device-width, initial-scale=1",
            "canonical": True,
            "og": {"type": "website", "images": ["/static/notes/card.png"]},
        },
    },
}
```

`notes/pages/layout.djx`, the head:

```jinja
<head>
  <meta charset="utf-8">
  {% metadata %}
  {% collect_styles %}
</head>
```

`notes/pages/about/page.py`, beside its `template.djx`:

```python
from next import page
from next.pages import MetadataDict

page.public()

metadata: MetadataDict = {
    "title": "About",
    "description": "Who writes these notes and how to reach the author.",
}
```

`/about/` renders `<title>About · Notes</title>`, the description, the viewport, a canonical link and the Open Graph tags.

- Remove a hand-written `<title>`, description or viewport from the layout, or the page carries two.
- Delete the `metadata` dict from the root `page.py` of the core pattern. `DEFAULTS` replaces it, and its title would turn `/` and every page without a title into `Notes · Notes`.
- `page.public()` lifts a login rule inherited from above, because a crawler has no session.

## Metadata from a database row

`notes/pages/notes/[int:note]/page.py`:

```python
from notes.models import Note

from next import context, page
from next.deps import DObject
from next.pages import MetadataDict

page.public()

@context("note")
def note(note: DObject[Note]) -> Note:
    return note

@page.metadata
def note_metadata(note: Note) -> MetadataDict:
    return {
        "title": note.title,
        "description": note.body[:160] or None,
        "og": {"type": "article", "article": {"published_time": note.created_at}},
    }
```

The callable takes injected parameters like a `@context` callable, and `note: Note` reads the context value of that name, so the row is loaded once. Returning `None` for a key keeps the inherited value. A `page.py` has either a `metadata` dict or one `@page.metadata` callable, not both.

`page.public()` leaves the row rule in place. `DObject` still loads the note through `visible_to(scope)` and answers 404 for a hidden one. To show some notes to everyone, add a field `is_public = models.BooleanField(default=False)` and let `visible_to` honour it:

```python
def visible_to(self, scope) -> Self:
    public = models.Q(is_public=True)
    if not scope.is_authenticated:
        return self.filter(public)
    return self.filter(public | models.Q(owner=scope))
```

## How the layers merge

The layers are `DEFAULTS`, then every `page.py` from the page root down to the page. The nearest layer wins, the opposite of an inherited `@context`.

- A `metadata` dict applies to the pages below its directory too. A callable applies to its own page only, unless it is registered with `@page.metadata(inherit=True)`.
- `og`, `twitter` and `robots` merge by field, so a page that sets `og.title` keeps the inherited `og.images`. Lists such as `images` are replaced whole.
- A title `template` applies to the pages below the one that declares it, and the template of `DEFAULTS` applies to all. `"title": {"absolute": "Notes"}` skips every template.
- `RESET` from `next.pages` removes an inherited value, as in `"canonical": RESET`.

## Canonical, social and robots tags

- `"canonical": True` names the page itself without its query string. Parameters that select different content are listed in `METADATA["CANONICAL_QUERY"]`, for example `["page"]`.
- Open Graph tags render only when some layer has an `og` block, even an empty one. The title, description and URL are then filled from the other keys. A Twitter card needs only `"twitter": {"card": "summary_large_image"}`, because readers fall back to `og:*`.
- `"robots": {"index": False}` renders the meta tag and sends the `X-Robots-Tag` header.
- Relative URLs become absolute on `SITE["URL"]`.

Icons, hreflang, feeds, verification tokens, JSON-LD and breadcrumbs have keys of their own, see [the metadata reference](https://next-dj.readthedocs.io/en/stable/content/ref/metadata.html).

## Sitemap

Add `"django.contrib.sitemaps"` to `INSTALLED_APPS` and create `sitemap.py` at the top of the page root. An empty file publishes the pages of its own tree at `/sitemap.xml`: those without a URL parameter, without a login or permission rule and without `noindex` in a `metadata` dict. Each app tree needs a `sitemap.py` of its own, and `/sitemap.xml` is then an index of sections. A page with a parameter lists its rows through `@sitemap.items` or stands in `exclude`, and `next.seo.W003` reports one that does neither.

`notes/pages/sitemap.py`:

```python
from django.contrib.auth.models import AnonymousUser
from django.db.models import QuerySet
from notes.models import Note

from next.seo import sitemap

cache = 900
exclude = ["search"]

@sitemap.items("notes/[int:note]", kwargs=lambda note: {"note": note.pk}, lastmod="created_at")
def public_notes() -> QuerySet[Note]:
    return Note.objects.visible_to(AnonymousUser()).order_by("pk")
```

The first argument is the directory path below the page root. The access rule of the page does not filter these rows, so select the ones an anonymous visitor may open. `exclude` takes paths and globs such as `drafts/*`. Three kinds of page belong there, because the sitemap cannot tell: one that sets `noindex` in a callable, one that a guard step closes, and one whose `render()` returns no HTML.

## robots.txt and closed hosts

Name a module in `NEXT_FRAMEWORK` with `"SEO": {"ROBOTS": "config.robots"}`. Without the key `/robots.txt` answers 404.

`config/robots.py`:

```python
from next.seo import RobotsRule

rules = [RobotsRule(disallow="/export/")]
```

The `Sitemap:` line is added for you. Keep a page out of the index with `"robots": {"index": False}` and not with `disallow`, because a crawler that may not fetch the page never sees the `noindex`.

Both routes come with `include("next.urls")`. When that include sits under a prefix or in `i18n_patterns`, also add `path("", include("next.seo.urls"))` at the root of the URLconf.

`SITE["INDEXABLE"]` defaults to `"auto"`, which closes the site to search while `DEBUG` is on. A staging host runs with `DEBUG` off, so set `"INDEXABLE": False` there. Every page then renders `noindex, nofollow` and `/sitemap.xml` answers 404. Add `next.site.middleware.RobotsHeaderMiddleware` to `MIDDLEWARE` to cover the admin and other plain views.

## Third-party scripts and consent

Declare analytics, chat and pixels in `scripts.py` at the top of the page root, not as tags in a template. The file covers the pages of that tree only, so every app tree with tracked pages has its own. The runtime then holds each one back until the visitor grants its category. List the categories in the settings with `"CONSENT": {"CATEGORIES": ["necessary", "analytics"]}`.

`notes/pages/scripts.py`:

```python
from next.scripts import Script, Strategy

scripts = (
    Script(
        "analytics",
        src="https://analytics.example/tag.js",
        category="analytics",
        strategy=Strategy.DEFER,
        attrs={"data-site": "notes"},
    ),
)
```

The banner is a component of your own, called once in the root layout. When several apps share a project layout, the banner lives in the shared kit of [components.md](components.md#share-a-ui-kit).

`notes/pages/_components/consent_banner/component.djx`:

```jinja
<section data-consent-banner hidden aria-label="Cookie choices">
  <button type="button" data-consent="reject">Reject</button>
  <button type="button" data-consent="accept">Accept</button>
</section>
```

`notes/pages/_components/consent_banner/component.mjs`:

```javascript
Next.partial.onMount("[data-consent-banner]", async (banner) => {
  const { consent } = await Next.ready("scripts");
  banner.hidden = consent.decided();
});

document.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-consent]");
  if (!button) return;
  const { consent } = await Next.ready("scripts");
  if (button.dataset.consent === "accept") consent.acceptAll();
  else consent.rejectAll();
  button.closest("[data-consent-banner]").hidden = true;
});
```

- Gate markup such as a video embed with `{% #consented "analytics" %}...{% else %}...{% /consented %}`.
- Server code that tracks a visitor takes a parameter `consent: Consent` from `next.consent` and checks `consent.allows("analytics")`. The gate covers the browser only.
- A tag that counts page loads misses the pages the client router opens. Send a page view on each `next:navigated` event, as [the vendor adapter guide](https://next-dj.readthedocs.io/en/stable/content/howto/write-a-vendor-adapter.html) shows for Plausible and GA4.

## Gotchas

- Every page is `noindex, nofollow` while `DEBUG` is on, whatever it declares. Tests run with `DEBUG` off and see the declared value.
- Without `SITE["URL"]` canonical and sitemap URLs follow the `Host` header of the request. `manage.py check --deploy` reports it.
- Metadata without the `{% metadata %}` tag renders nothing, and `next.pages.W007` reports it. The title template takes `{title}` and `{site_name}`, not `%s`.
- `metadata`, `cache` and `headers` are reserved names in a `page.py`. Do not import a module or name the callable `metadata`.
- Without `STRICT_LOADING` a failing `@page.metadata` callable drops its keys, `robots` included, so a `noindex` page becomes indexable. With it the page answers 500. Cover the callable with a test.
- A `Script` without `category` counts as `necessary` and loads before any consent. No check can tell that it tracks.
- `sitemap.py` and `scripts.py` are read only at the top of a page root, not in a subdirectory.

## Verify

`tests/test_seo.py`:

```python
from notes.models import Note

from next.testing import assert_metadata, parse_sitemap

def test_public_note_is_indexed(next_client, admin_user) -> None:
    note = Note.objects.create(owner=admin_user, title="Hello", is_public=True)
    hidden = Note.objects.create(owner=admin_user, title="Draft")

    url = f"https://notes.example/notes/{note.pk}/"
    response = next_client.get(f"/notes/{note.pk}/")
    assert_metadata(response, title="Hello · Notes", canonical=url, robots=None, og={"type": "article"})

    listed = {entry.loc for entry in parse_sitemap(next_client.get("/sitemap.xml"))}
    assert url in listed
    assert f"https://notes.example/notes/{hidden.pk}/" not in listed
```

`parse_sitemap` needs the `next.dj[testing]` extra. `uv run python manage.py showmetadata /about/` prints the file or setting each key comes from, and `uv run python manage.py check --deploy --tag seo` checks the static metadata, the sitemap and the robots module. Neither runs a callable, so a callable needs a test.

## Read more

- [SEO quickstart](https://next-dj.readthedocs.io/en/stable/content/topics/seo/quickstart.html)
- [Merging along the tree](https://next-dj.readthedocs.io/en/stable/content/topics/seo/merge.html)
- [Sitemaps](https://next-dj.readthedocs.io/en/stable/content/topics/seo/sitemaps.html)
- [Consent](https://next-dj.readthedocs.io/en/stable/content/topics/scripts/consent.html)
