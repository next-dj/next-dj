# DB-backed wiki

A wiki served from two stores at once. Some pages live as files in `wiki/pages/`. The rest live in the database as `Article` rows. Both kinds share one router, one root layout, and one search page.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Index with a curated list of file documentation and every article in the database. |
| `/docs/routing/` | File-backed page describing how the file router works. |
| `/docs/components/` | File-backed page describing the composite component pattern and the block children channel. |
| `/articles/new/` | Create form with a Markdown preview pane the server refreshes when a field loses focus. |
| `/articles/edit/<slug>/` | Edit form for the given article with the same preview pane. |
| `/wiki/<slug>/` | Public article view rendered from the database row. |
| `/search/?q=routing` | Mixed search across the file catalogue and article titles plus bodies. A click on an article result opens a preview modal over the results. |
| `/sitemap.xml` | The three documentation routes plus one entry per article row with its save date as `lastmod`, paged by the database. |
| `/robots.txt` | Rendered from `config/robots.py`, keeps crawlers off the search and two AI training crawlers off the wiki, names the sitemap. |

Articles persist in SQLite. An article is a row behind the one `wiki/[slug]/` route, so it is reachable the moment its row commits and nothing rebuilds the URL set.

## How to run

```bash
cd examples/wiki
uv run python manage.py migrate
uv run python manage.py runserver     # http://127.0.0.1:8000/
uv run pytest
```

Tailwind loads via the Play CDN in [`shell/layout.djx`](shell/layout.djx). No Node, no build step.

Open the index, click `New article`, write some Markdown, and submit. The new article becomes available at `/wiki/<slug>/` immediately. Open the search page with `?q=...` to see both file and database matches in the same response.

## Walking the code

### 1. Two stores, one router

The stock `next.urls.FilePageBackend` serves both stores. A file page is a directory with a `page.py`. An article is a row, and rows are addressed by a route parameter: the single file route [`wiki/pages/wiki/[slug]/page.py`](wiki/pages/wiki/[slug]/page.py) answers `/wiki/<slug>/` for every article and `Article.get_absolute_url` reverses that one name with the slug.

The page never branches on where its content came from. The captured `slug` reaches DI as a URL kwarg and the provider of section 3 turns it into the row or a 404.

### 2. Why no URL pattern per row

A pattern per row would put a database query into URLconf construction, grow the pattern list with the table, and need a rebuild on every save. `route_manager.reload()` rebuilds the routes of the process that calls it and of no other, so in a deployment with several workers a row saved in one of them would stay unroutable in the rest. It also runs wherever it is called, and a `post_save` receiver runs inside the transaction of the save, before the row is visible to anyone. The reload belongs to changes of the file tree. Data is addressed by a parameter, which every worker resolves against the same table.

### 3. DI provider for the slug

The provider is shared kit code: [`next_dj_examples_shared.slugs`](../_shared/next_dj_examples_shared/slugs.py) declares the marker `DBySlug[T]` and `SlugRowProvider`, which claims any parameter annotated as `DBySlug[Article]`. It reads `context.url_kwargs["slug"]`, returns the matching row, and raises `Http404` when no row carries that slug. The article page, the search preview and the context of the edit page use it, so the slug-to-row lookup lives in one place. `static_can_handle` settles the claim from the annotation, so the plan compiler picks the provider once per callable, and `compile_resolve` unpacks the model out of `DBySlug[Article]` once per plan, leaving each request the query alone. The class registers itself when a page module imports the marker, so the app's [`deps.py`](wiki/deps.py) holds only the `scope` of the edit form below.

The edit form does not go through the provider. A `ModelForm` names the URL kwarg that identifies its row with `Meta.instance_from_url = "slug"`, and the framework loads that row onto `self.instance` when it builds the form, which is what the object-level permission hook in section 8 reads. The origin of a form post is client input and may be any page of the site, and an origin that captures no `slug` answers `404` like an unknown one, so the edit form never turns into a create form. `TestArticleEditOrigin` pins it. The row loads through `Article.objects.visible_to(scope)`, never unscoped: [`models.py`](wiki/models.py) gives `Article` an `ArticleQuerySet` whose `visible_to` returns every article, and [`deps.py`](wiki/deps.py) registers the visitor as the `scope` with `@current_resolver().dependency("scope")`. Nobody signs in to the wiki and any visitor may edit (section 8), so the lookup is open on purpose and the lock stays the rule. Without either half `manage.py check` reports `next.forms.E026`.

### 4. Form fields rendered by the shared kit

Both forms declare their widgets as `ComponentWidget("input")` and `ComponentWidget("markdown_textarea", ...)`, so `{{ form.body_md }}` renders shared kit components instead of Django's stock widget HTML. Extra keyword arguments travel as component props: `rows=12` reaches the `textarea` the composite renders. Around each control the shared `field` component supplies the label, the `for_id`, and the error slot.

### 5. A server-rendered preview nested inside the field widget

Neither page registers a preview context and neither template mentions the pane. `ComponentWidget("markdown_textarea")` is the whole wiring: the shared composite renders the plain `textarea` primitive and calls `{% component "markdown_preview" source=value %}` right under it from inside the widget render, so the pane is filled server-side from the bound field value on first paint and on every re-render of the form.

`render_markdown` is the one place Markdown becomes HTML. It renders the body and then passes the result through an allowlist sanitiser, `nh3`, that keeps a fixed set of tags and attributes and the `http`, `https` and `mailto` schemes, with relative links passing as they are. Everything else is dropped, whatever spelling it arrives in: a `<script>`, an event handler attribute, an `<iframe>`, a `javascript:` target split by a newline or prefixed with a control character, a `data:` image. A blocklist of bad schemes cannot do this, because a browser strips tabs, newlines and leading control characters from a URL before it reads the scheme, so the sanitiser parses the URL the way the browser will. The article page, the search preview and the pane all call this one function, and no second parser runs in the browser.

`markdown_preview` lives in [`examples/_shared/_components/markdown_preview/`](../_shared/_components/markdown_preview/) and `markdown_textarea`, the composite that pairs it with the control, sits beside it. Its `component.py` renders the `source` prop and its `component.css` styles code and pre blocks. A component rendered by a `ComponentWidget` gets the same render frame a page template gets, so the nested calls resolve and the framework auto-discovers their co-located assets and dedupes them into the page slots, `markdown_preview.css` included. This example never names a static path. `render_markdown` lives in [`examples/_shared/next_dj_examples_shared/markup.py`](../_shared/next_dj_examples_shared/markup.py).

The pane refreshes through the form's own round trip. Both templates wrap the form in `{% zone "article-form" %}` and declare `{% form "article_create_form" zone="article-form" validate="blur" %}`. When a field loses focus the runtime posts a validate-only request, the server binds the form to the typed values without running `on_valid`, re-renders the zone, and the morph swaps the pane for the HTML the published article will show while the typed text and the caret stay put. The same probe reports a taken or reserved slug before the submit. Without JavaScript the pane shows the first paint and a failed submit repaints it.

### 6. Slug reservations

`Article.clean()` rejects slugs that collide with file-route prefixes (`docs`, `articles`, `search`, `wiki`). Both forms enforce the same rule plus a uniqueness check against `Article.slug`. A reserved slug re-renders the form with the error message and the preview of the submitted body.

### 7. LIKE search across two stores

`wiki/pages/search/page.py` runs two scans for each query. A literal substring match against a curated catalogue surfaces matching file pages. A `Q(title__icontains) | Q(body_md__icontains)` query against `Article` surfaces matching rows. The same template renders both lists side by side inside a `search-results` zone.

The search form carries `data-next-target="search-results"`, `data-next-trigger="input"`, and `data-next-debounce="300"`, so the runtime debounces keystrokes, issues a GET for the `search-results` zone, and morphs the two result lists in place. Enter and the Search button send the same GET at once, without the wait. `page.py` does not change: the same view answers the full page and the zone request, reading `?q=` from `request.GET` either way. The zone is declared `{% zone "search-results" reload="loading" %}`, and [`loading.search-results.djx`](wiki/pages/search/loading.search-results.djx) beside the template holds three skeleton rows. The first paint renders the results whole and ships the skeleton once in a `<template>` after the zone. When a zone GET is still pending 150 ms after it left, the runtime moves the live results into a hidden box that stays in the document and shows the skeleton in their place. Before the response applies, the runtime takes the skeleton out and puts the live results back, so the morph runs over the nodes the page already had and none of them leaves unannounced. A fast answer never flashes, and a slow one never leaves stale results on screen. Without the runtime the form is a plain `<form method="get">` and the Search button reloads the page, so a bookmark of `/search/?q=routing` still reproduces the listing.

### 8. Object-level edit permission

`Article` carries a `locked` boolean. The edit form in `wiki/pages/articles/edit/[slug]/page.py` declares `has_object_permission(self)`, an object-level hook that the framework resolves like `on_valid` and runs after the form binds, so `self.instance` is the loaded target row. The override reads only what it needs from `self.instance` and returns `not self.instance.locked`. A locked article short-circuits to a bare 403 before validation runs, so there is no form re-render. The create form has no such hook and stays open. Both forms write through [`wiki/services.py`](wiki/services.py), `create_article` and `update_article`, which run `full_clean` before they save, and ask `slug_taken` for the uniqueness message. The form's `__init__` also marks every field of a locked article `disabled`, so the editor opens read-only and sends no blur probe the hook would refuse. The disabled fields announce the rule and the hook enforces it.

Nobody signs in to the wiki, so both form pages declare `page.public()`, which says anyone may post to them on purpose, and the lock stays the one rule on an edit. `manage.py check` reports `next.forms.W018` for an action nothing guards only in a project that declares access, and the declaration itself is that guard.

### 9. Free children in the documentation figure

Both file-backed doc pages wrap examples in [`wiki/pages/docs/_components/doc_figure/`](wiki/pages/docs/_components/doc_figure/). The component sits inside the page tree, so it is visible from every template under `/docs/` and from nowhere else. It has exactly one insertion point, so a named slot would be ceremony: the caller writes markup between `{% #component "doc_figure" %}` and `{% /component %}`, the framework hands it over as `children`, and the template splices it with `{{ children }}`.

The two channels differ, and `/docs/components/` shows the difference on one call. The block body is spliced as written, so the `<em>` and `<strong>` runs inside it reach the page as markup. Whether the values interpolated there were escaped is the responsibility of the calling template, exactly as with `{% include %}`. The `caption` prop carries the same snippet from `markup_sample` in `page.py` and is escaped like every prop, so the figcaption shows `<em>emphasis</em>` as text.

### 10. One layout, two page roots

The router walks two roots. `PAGE_BACKENDS["DIRS"]` lists `shell/`, a project-level page root whose only file is [`shell/layout.djx`](shell/layout.djx) with the outer HTML envelope. `APP_DIRS = True` plus `PAGES_DIR = "pages"` picks up `wiki/pages/`, which owns every page and ships no `layout.djx` of its own. One wrapper covers the whole site, so nothing here needs a nested layout. Examples that do are `examples/multi-tenant` and `examples/markdown-blog`.

### 11. Article titles and descriptions through the slug provider

The tab title of an article is the article's title, its description is its first paragraph, and the row is not fetched again for either. [`wiki/[slug]/page.py`](wiki/pages/wiki/[slug]/page.py) registers two `@context` callables that take `item: DArticle[Article]`, the provider of section 3, and a third callable under `@page.metadata` that names the `article` context key as its parameter:

```python
@page.metadata
def article_meta(article: Article) -> MetadataDict:
    meta: MetadataDict = {"title": article.title}
    if article.summary:
        meta["description"] = article.summary
    return meta
```

`Article.summary` in [`wiki/models.py`](wiki/models.py) is the first paragraph of the Markdown body that is not a heading, stripped of inline markup and cut to 160 characters, the length a search result shows. Each article therefore publishes a snippet of its own. A body with no paragraph adds no key, and the description the index declares for the site stays in place.

Context callables run before the head is rendered and share one dependency cache with the metadata callable, so a parameter named after a context key receives the value that callable produced, exactly as a downstream `@context` would. `article_meta` therefore reads the row the slug provider fetched for `article` and issues no query of its own, which the integration test pins by counting the by-slug selects of one GET. The `{% metadata %}` tag in the shared `page_head` component renders the fold of `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]`, the module dict of every ancestor `page.py`, and the callable, so the title renders as `Routing internals · next.dj Wiki` through the template the settings declare.

The rest of the tree is static. The root [`pages/page.py`](wiki/pages/page.py) titles the index `Home` and declares the site description, which a dict passes down to every page below that names none. The two documentation pages declare a title and a description of their own, the search page a title. `articles/new/` and `articles/edit/<slug>/` add `"robots": {"index": False}`, so a crawler that follows the edit links off the index gets `<meta name="robots" content="noindex">` and an `X-Robots-Tag: noindex` header on the form pages and keeps the public article as the page worth ranking. The search page is the robots file's job instead, section 12 explains why the two are split that way.

### 12. A sitemap fed by the database

Articles are rows, so the sitemap has to ask the table. [`wiki/pages/sitemap.py`](wiki/pages/sitemap.py) sits at the top of the page root and declares the one dynamic trail:

```python
exclude = ["search"]


@sitemap.items(
    "wiki/[slug]", kwargs=lambda article: {"slug": article.slug}, lastmod="updated_at"
)
def articles() -> QuerySet[Article]:
    return article_index()
```

`article_index` in [`wiki/services.py`](wiki/services.py) returns `Article.objects.only("slug", "updated_at").order_by("pk")`. The wiki has no accounts, so every read and write of its page tree goes through a function of `services.py`, the forms of section 11 included.

The trail is the directory path of the page, `[slug]` included, and the check refuses a trail no page under the root answers to. The callable returns the queryset itself rather than a list of entries, so nothing runs until the document is requested, and then the database does the paging: one `COUNT` sizes the document, one `LIMIT`/`OFFSET` slice fills the page asked for, and the newest `updated_at` for the index comes from one ordered query. The number of queries per page does not grow with the number of articles. `kwargs` maps one row onto the URL kwargs that reverse the page, so `/wiki/<slug>/` is built by the router rather than spelled by hand, and `lastmod="updated_at"` names the column each `<lastmod>` is read from. `only()` keeps the query to the two columns those read, and `order_by("pk")` gives the pages a stable order, which the framework would add on its own for an unordered queryset. The callable runs through the same resolver as a `@context`, `request` is a parameter when it is needed and a `Depends` works, this one needs nothing. The file is loaded once and re-read when it changes.

The static side of the tree needs no declaration. `/`, `/docs/routing/` and `/docs/components/` are listed because they are routes without a parameter, and `articles/new/` drops out on its own because section 11 marks it `noindex`, no glob names it. `articles/edit/[slug]` is a dynamic route without a callable, and the check that asks whether such a trail was forgotten skips it, since its static metadata already says `noindex`. `exclude` drops one trail, `search`, which the robots file below keeps crawlers off, and the check reports a listed URL that robots disallows. The aliases the `HybridPageBackend` of section 1 appends are named patterns for the same page, the sitemap walks the page tree and lists each article once. `NEXT_FRAMEWORK["SITE"]["URL"]` is `https://wiki.example`, so every `<loc>` is absolute on the published origin and the document does not depend on the host that served it. `INDEXABLE` is pinned to `True` beside it, so the dev server serves the sitemap a deploy does, where `"auto"` would close the site while `DEBUG` is on. The section route is `/sitemap-wiki.xml`, labelled after the app.

### 13. Robots from a list of rules

[`config/robots.py`](config/robots.py) sits beside the settings and the URLconf, because `/robots.txt` describes the host and not a page tree. `NEXT_FRAMEWORK["SEO"]["ROBOTS"] = "config.robots"` names it. The module declares `rules` as a list of `RobotsRule` groups, two here:

```python
rules = [
    RobotsRule(disallow="/search/"),
    RobotsRule(user_agent=("GPTBot", "CCBot"), disallow="/"),
]
```

The first group fences the search for every crawler, the second keeps two crawlers that collect training data off the whole wiki, and `/robots.txt` renders both followed by a `Sitemap:` line with the absolute sitemap URL, which the framework writes because the root declares a `sitemap.py`. A list is read at startup, so the check of section 12 compares the `Disallow` prefixes of the `*` group with the URLs the sitemap lists and with the pages marked `noindex`. The bot group stays out of that comparison, a crawler named in a group of its own follows that group alone, so the rest of the web still reads the sitemap. `rules` may also be a callable that takes `request` and builds the groups per request, the checks then never see them.

The two mechanisms split the work by what each can do. A `Disallow` stops the fetch, which is right for the search, every query is a URL of its own and none of them has content to rank. A `noindex` needs the fetch, the tag is inside the page, so the two form pages of section 11 stay crawlable and carry the tag instead. The framework never derives one from the other.

### 14. An article preview as an intercepting route

An article result on the search page links to the article with `data-next-layer="article-peek"`. The click asks for the article URL `/wiki/routing-internals/` with that zone name, and the address bar keeps that URL while a preview opens over the results. A reload, a shared link and a file result without the attribute render the real page, and Back closes the modal.

The preview is the directory [`search/(..)wiki/[slug]`](wiki/pages/search/%28..%29wiki/%5Bslug%5D/). The scope of an intercept is the URL trail of the directory that holds it, here `search`, and `(..)` drops one segment of it, so `(..)wiki` targets `wiki` at the root of the tree and the `[slug]` below it extends the target to `wiki/[slug]`. The intercept sits beside the search page and its target sits one level up, which is the case `(..)` is for, where `(.)` would reach only below `search`. It routes nothing, and `uv run python manage.py routes` lists it under its target with the zone it serves:

```
URL                 Name  File                                       Access  Intercept
/wiki/<str:slug>/   -     wiki/pages/search/(..)wiki/[slug]/page.py  -       article-peek
```

An intercept is a view of its target, so a zone GET of the preview runs the context of the article page. The template reads `article` and `rendered_html`, which the article page builds through `DBySlug[Article]`, the provider of section 3, from the `slug` of the target URL, and only the callables the template reads run. The intercept [`page.py`](wiki/pages/search/%28..%29wiki/%5Bslug%5D/page.py) declares no context of its own. Its metadata reads the same `article` by parameter name, folds over the metadata of the article page, and titles the tab `Preview · Routing internals · next.dj Wiki` and the client restores `Search · next.dj Wiki` when the modal closes. The [`template.djx`](wiki/pages/search/%28..%29wiki/%5Bslug%5D/template.djx) wraps the rendered Markdown in `{% zone "article-peek" %}` with no layout around it and ends in a plain link to the article.

`TestArticlePeek` pins the server side and [`tests/e2e/test_peek.py`](tests/e2e/test_peek.py) drives the modal in a browser, the URL and title on open and close, Back, Escape, reload, the link to the article and a file result that still navigates.

## Further reading

- [next/urls/backends.py](../../next/urls/backends.py): `FilePageBackend`, the stock file router that serves both stores.
- [next/deps/providers.py](../../next/deps/providers.py): DI provider contract used by `SlugRowProvider`.
- [next/pages/metadata/](../../next/pages/metadata/): the metadata chain behind `@page.metadata` and `{% metadata %}`.
- [next/seo/](../../next/seo/): `@sitemap.items`, `RobotsRule`, and the sitemap backend that lists the page tree.
- [next/testing/](../../next/testing/): `assert_metadata` and `parse_sitemap`, which the integration tests read the head and the sitemap back through.
- [next/components/context.py](../../next/components/context.py): `@component.context` wiring used by `markdown_preview`.
- [next/templatetags/components.py](../../next/templatetags/components.py): the `{% #component %}` tag that collects slots and free children.
- [next/intercept.py](../../next/intercept.py) and [next/partial/intercept.py](../../next/partial/intercept.py): the intercept table and the zone selection of section 14.
