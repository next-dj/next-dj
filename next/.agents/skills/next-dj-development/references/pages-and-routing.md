# Pages and routing

Read this file to add, move or group a page, to wrap pages in a layout, to reverse a URL, to answer with a file, JSON or a redirect, to translate the site, or to set response headers and caching.

## Contents

- [The page tree](#the-page-tree)
- [Directory names](#directory-names) and [what a page consists of](#what-a-page-consists-of)
- [Layouts](#layouts) and [groups](#group-pages-without-changing-urls)
- [Reverse URLs](#reverse-urls)
- [Respond without a template](#respond-without-a-template)
- [Caching and headers](#caching-and-headers)
- [Mount an app under a prefix](#mount-an-app-under-a-prefix), [Django views and error pages](#django-views-and-error-pages)
- [Translate the site](#translate-the-site)
- [Gotchas](#gotchas) and [Verify](#verify)

## The page tree

A directory under `pages/` is a URL segment. It answers a URL when it holds a `template.djx`, or a `page.py` with a body. There is no URL entry and no view to write. The site in this file is larger than the core pattern: `/` is a landing page and the list of notes stands at `/notes/`.

```text
notes/pages/
  layout.djx                      wraps every page below
  page.py  template.djx           /                          next:page_
  (site)/                         a group, absent from the URL
    page.py                       access of the group, no body
    about/
      page.py  template.djx       /about/                    next:page_about
  notes/
    layout.djx                    wraps /notes/ and below
    page.py  template.djx         /notes/                    next:page_notes
    [int:note]/
      page.py  template.djx       /notes/<int:note>/         next:page_notes_int_note
  help/
    [[topic]]/
      page.py  template.djx       /help/<path:topic>/        next:page_help_topic
  _components/                    components, never routed
  _drafts/                        private, never routed
```

A new page is a directory with two files, `page.py` and `template.djx`, as the note page of the core pattern shows. [context-and-di.md](context-and-di.md) covers how `page.py` gets its data.

## Directory names

| Directory | URL part | Matches |
| --- | --- | --- |
| `archive/` | `archive/` | the literal text |
| `[slug]/` | `<str:slug>/` | one segment of any text |
| `[int:note]/` | `<int:note>/` | digits, any other text falls through to the next route, else 404 |
| `[slug:name]/`, `[uuid:key]/` | `<slug:name>/`, `<uuid:key>/` | what that Django converter matches, a converter you register included |
| `[[topic]]/` | `<path:topic>/` | one or more segments, at most one wildcard per route |
| `(site)/` | nothing | a route group |
| `_drafts/` | not routed | the router never enters it |
| `(.)note/`, `(..)note/`, `(...)note/` | not routed | opens a page as a modal, see [partial-rendering.md](partial-rendering.md) |

- Name the segment after the model, `[int:note]` for `Note`, because `DObject[Note]` in a page access rule looks up that name.
- Within one page tree a static directory routes before a parameter sibling, so `notes/new/` wins over `notes/[slug]/` without any ordering work. Between apps the order of `INSTALLED_APPS` decides, so a `[slug]/` at the root of an earlier app hides the static pages of a later one, and no check reports it.
- Renaming a directory changes the URL and the URL name. Search for the old name and redirect the old address, see [Move and remove pages](https://next-dj.readthedocs.io/en/stable/content/howto/move-and-remove-pages.html).

## What a page consists of

| Files | Use them for |
| --- | --- |
| `template.djx` alone | static markup, no `page.py` needed |
| `page.py` and `template.djx` | the normal page, context in Python and markup in the template |
| `page.py` with `render()` | a response other than this page as HTML: JSON, a file, a redirect |
| `page.py` without a body | access or context shared with the pages below, routes no URL |

A page has one body source, `render()` first, then a module-level `template` string, then `template.djx`. A second one is ignored and reports `next.pages.W003`.

A page answers every HTTP method with the same render and sends no 405, although every method except GET, HEAD and OPTIONS needs a valid CSRF token. A write belongs in a form or an `@action`, which posts to its own endpoint, so do not branch on `request.method`. See [forms.md](forms.md).

## Layouts

Every `layout.djx` from the page root down to the page wraps the page, the nearest one innermost. The layout of a project page root, a directory in `DIRS` of `PAGE_BACKENDS`, wraps the pages of every app. Each layout holds exactly one `{% template %}`, where the wrapped content lands. There is no `{% extends %}` and no block.

`notes/pages/notes/layout.djx`:

```jinja
<section>
  <nav><a href="{% url 'next:page_notes' %}">All notes</a></nav>
  {% template %}
</section>
```

- The outermost layout alone writes the document, with `{% collect_styles %}` in the head and `{% collect_scripts %}` at the end of the body, as in the core pattern of [SKILL.md](../SKILL.md). `{% metadata %}` in its head renders the title and tags the pages declare, see [seo-and-metadata.md](seo-and-metadata.md).
- A layout has no Python file of its own. The `page.py` of the same directory feeds it with `@context(..., inherit_context=True)` and closes the section with `page.login_required(inherit=True)`, see [access-and-security.md](access-and-security.md). The `page.py` of a project page root feeds no app page, so its layout reads context processors and shared components only.
- A section with its own document, such as an embed or a print view, opens its layout with `{% layout root %}` and repeats the whole document. Outer layouts no longer wrap it, while inherited access, context and metadata still apply.

## Group pages without changing URLs

A directory in parentheses shares a layout, access, context and `_components/` between pages and adds nothing to the URL or its name. A `notes/pages/(site)/page.py` that calls `page.public(inherit=True)` opens every page of the group under a root that requires login. A group `page.py` with a body serves the URL of its parent, and two pages at one URL report `next.urls.E007`.

## Reverse URLs

Templates use `{% url %}` with the generated name and the segment as a keyword, `{% url 'next:page_notes_int_note' note=note.pk %}`. Python uses `page_reverse` with the directory path spelled as on disk, without groups.

```python
from next.urls import page_reverse, with_query

page_reverse()                                      # "/"
page_reverse("notes/[int:note]", note=7)            # "/notes/7/"
with_query(page_reverse("notes"), q="tea", page=2)  # "/notes/?q=tea&page=2"
```

`with_query` replaces a key, repeats it for a list and drops it for `None`. A class attribute such as `Meta.success_url` takes `page_reverse_lazy`, because it is read before the URLconf is ready.

## Respond without a template

`render()` takes injected parameters. An `HttpResponse` it returns goes out as is, without layouts and assets. Use it for one export or redirect that belongs to a section of the site. An API with several endpoints stays in Django views above the include.

`notes/pages/notes/export/page.py`:

```python
from django.http import JsonResponse
from notes.models import Note

from next import Depends

def render(scope=Depends("scope")) -> JsonResponse:
    notes = Note.objects.visible_to(scope).values("id", "title")
    return JsonResponse({"notes": list(notes)})
```

A page that only redirects returns `HttpResponseRedirect(page_reverse("notes"))` the same way. A refusal that depends on the visitor goes into an access rule or a `@context(..., guard=True)` step, because `render()` does not run for a form post or a zone request of the page.

## Caching and headers

`notes/pages/(site)/about/page.py`, beside its `template.djx` and below the public group page of [this section](#group-pages-without-changing-urls):

```python
from next.pages import CacheDict, HeadersDict

cache: CacheDict = {"public": True, "max_age": 300}
headers: HeadersDict = {"Permissions-Policy": "camera=()"}
```

- `cache` sets `Cache-Control` for this page alone. A page is sent as `private` unless a successful GET or HEAD of an open page names `public` or `s_maxage`. An int is an age alone, so `cache = 60` means `private, max-age=60`. `False` means `private, no-store`, and a callable with injected parameters decides per request.
- `headers` flows down to the pages below, the nearest value wins and `None` removes an inherited one. Caching, CSP and `X-Frame-Options` headers are refused in `headers` with `next.pages.E053`. A page other sites may frame lists them in `frame_ancestors`.
- A public `cache` needs `next.middleware.SharedCacheGuardMiddleware` first in `MIDDLEWARE`. Without it the page goes out as `private` and `next.pages.E057` reports it.
- A `cache` never sends a page behind login, with a guard step or with a `DObject` row as `public`, and a public `cache` there reports `next.pages.E059`. Such a page goes out as `private` with or without a `cache`.
- An age alone, `{"max_age": 60}` like `cache = 60`, lets no CDN keep the page. Name `public` or `s_maxage` for a page that a CDN may keep.
- A response that `render()` returns with a `Cache-Control` of its own keeps it, so name `private` in it on a page that shows the data of one visitor. A contained render failure makes it `private, no-store`, and the guard makes a shared one `private` when it sets a cookie.
- A layout that reads `request.user` makes every page under it private, and no check reports that.

## Mount an app under a prefix

Every installed app contributes its `pages/` tree at the site root. `pages()` moves one tree under a route.

`config/urls.py`:

```python
from django.urls import include, path

from next.urls import pages

urlpatterns = [
    path("workspace/", pages("notes")),
    path("", include("next.urls")),
]
```

The tree now answers under `/workspace/` only, and its names move to the namespace of the app label: `{% url 'notes:page_notes' %}` and `page_reverse("notes", namespace="notes")`. Change every `next:` name and every `page_reverse` of that tree, because the old ones raise `NoReverseMatch` and no check finds them. Keep `include("next.urls")`, which serves the form endpoints of every tree, and the other entries of the URLconf such as `accounts/`.

## Django views and error pages

A `path()` above `include("next.urls")` wins over a page at the same URL, and a URL no page claims falls through to the entries below. Leave admin, APIs and webhooks as Django views. A Django view that renders a template gets no layout, no `@context` value, no components and no collected assets.

`404.html`, `403.html` and `500.html` work as in Django. No layout wraps them and `{% component %}` renders nothing in them, see [Customize error pages](https://next-dj.readthedocs.io/en/stable/content/howto/customize-error-pages.html). The error UI of a block inside a page is `error.djx`, see [boundaries.md](boundaries.md).

## Translate the site

Translation is the one of Django. A `.djx` template starts with `{% load i18n %}` and uses `{% translate %}`, and strings at module level, `metadata` included, use `gettext_lazy`. For a language prefix put `include("next.urls")` inside `i18n_patterns(...)` and add `LocaleMiddleware`, so the form endpoints get the prefix as well. Replace the fixed `lang="en"` of the root layout with `{% get_current_language as LANGUAGE_CODE %}` and `lang="{{ LANGUAGE_CODE }}"`. The steps are in [Internationalize routes](https://next-dj.readthedocs.io/en/stable/content/howto/internationalize-routes.html).

## Gotchas

- `[[topic]]` does not match an empty rest, so `/help/` needs its own page in `help/`. The `[...name]` spelling of Next.js is refused with `next.pages.E001`.
- The converter label is part of the name. `page_reverse("notes/[note]", note=7)` raises `NoReverseMatch` for a directory named `[int:note]`, and so does any spelling with a group in it.
- A hyphen stays in the URL and turns into an underscore in the name, so `bulk-edit/` is `/bulk-edit/` and `next:page_bulk_edit`.
- A layout without `{% template %}` drops out of the page with no exception, and `next.pages.W001` reports it.
- A `str` returned from `render()` is escaped as text inside the layouts, so markup belongs in `template.djx`. A module-level `template` string is compiled as template code, so never format user data into it.
- `render()` runs before the `@context` callables and cannot take a value they publish. A plain parameter raises `UnansweredParameterError`, and `Context("key")` injects `None`.
- A `page.py` that fails to import answers 500 for its page and every page below it, because the access it would declare is unknown.
- Layouts, context and access of one app tree reach no other app tree, at the site root or below its URL. Declare access in the root `page.py` of each tree.

## Verify

`uv run python manage.py routes` lists each URL with its name, file and access. A missing row means the directory has no body (a `layout.djx` is none), starts with `_`, or was refused with a code that `uv run python manage.py check` prints.

```python
from next.urls import page_reverse

def test_about_is_public(next_client, db) -> None:
    assert next_client.get(page_reverse("about")).status_code == 200
```

## Read more

- [File router](https://next-dj.readthedocs.io/en/stable/content/topics/file-router.html), page roots, route order and several URLconfs
- [Give a section its own document shell](https://next-dj.readthedocs.io/en/stable/content/howto/give-a-section-its-own-document-shell.html)
- [Caching and response headers](https://next-dj.readthedocs.io/en/stable/content/topics/caching.html)
- [Hide a page](https://next-dj.readthedocs.io/en/stable/content/howto/hide-a-page.html), for a page that answers like a missing address