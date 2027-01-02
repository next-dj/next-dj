# Search catalog

A faceted product catalog with search, brand filters, price range, in-stock toggle, sort, and pagination. The listing renders six cards per page with deduplicated co-located CSS, the category and product detail routes thread an inherited `Category` instance through the `[category]/[slug]/` chain without re-querying, every page of one search reads only its own rows, and the count of a search is held in `LocMemCache` for 60 seconds. Two recommendation rails beside a product stream in after the page and load their cards through one batched query.

The example focuses on the file-router and DI subsystems of next-dj. It dogfoods the core `DQuery[T]` provider that mirrors `DUrl[T]` for query-string parameters. A domain provider, `DFilters`, builds a typed snapshot from `request.GET`, reading the brand list through the same `get_multi_values` helper `DQuery[list[str]]` resolution uses. Every filter and sort lives on the model as `Product.objects.matching(filters)`, one `NumberPager` cuts the window of both listings, growing on scroll on the all-products one and behind page links on a category, and a `cached_count` service keyed by a stable hash of the filter set caches the count beside it. An `active_filters` context processor registered on the page backend surfaces a chip strip with a precomputed drop URL per chip. A three-layout chain (`marketplace` then `catalog` then `[category]`) wires the rest of the page tree.

Every category also has a landing page a CDN may cache, with a sign-up form that fetches its CSRF token only when it posts. The storefront runs Google Analytics and the Meta Pixel through two short adapters it writes itself, held back until a consent banner grants them.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Home page. Three featured products plus a category grid. `?show=N` widens the featured grid, clamped to 12. |
| `/catalog/` | All products with sidebar filters, chips, and a list that grows on scroll. |
| `/catalog/?brand=Acme&brand=Globex` | Plain repeated-key brand filter. |
| `/catalog/?brand[]=Acme&brand[]=Globex` | qs-style bracket-suffix filter for axios clients. |
| `/catalog/?brand=Acme,Globex` | Comma-delimited filter for compact URLs. |
| `/catalog/?q=iPhone&page=2` | Search and pagination preserved across query overrides. |
| `/catalog/electronics/` | Category-scoped listing with a pager. Inherited `Category` shows in the breadcrumb. |
| `/catalog/electronics/iphone-15/` | Product detail. The `Category` instance comes through inherited context, no extra query, and the head carries `Product` JSON-LD. Two rails below it, more in the category and at a similar price, stream in after the page. A click on a card opens the same URL as a quick view modal over the listing. |
| `/shop/electronics/` | Category landing. Cheapest offers, a sign-up form, a consent-gated video and an FAQ with `FAQPage` JSON-LD, cached publicly for five minutes. |
| `/sitemap.xml` | The home page, the listing, one landing and one listing per category and one entry per product, cached for five minutes. |

The user flow:

```
/  →  /catalog/  →  apply filters  →  paginate  →  /catalog/<category>/  →  /catalog/<category>/<slug>/
/shop/<category>/  →  accept cookies  →  leave an email  →  thanks in place
```

## How to run

```bash
cd examples/search-catalog
uv run python manage.py migrate        # schema only
uv run python manage.py seed_demo      # four categories and 25 products
uv run python manage.py runserver      # http://127.0.0.1:8000/
uv run pytest
```

`seed_demo` writes the demo catalog from [`catalog/demo.py`](catalog/demo.py), four categories with a tagline each, 24 numbered products, and one `iPhone 15` row the routing walkthrough links to. Migrations carry schema only, so the listing is empty until the command runs.

Tailwind loads via the Play CDN in [`marketplace/layout.djx`](marketplace/layout.djx). No Node, no build step. Components carry co-located CSS and JS that the asset collector picks up, deduplicates, and emits exactly once per page. Each listing publishes the set of zones its filter may re-render, so the filter panel auto-submits as you type, the results, the count, the pager, and the chip strip refresh together, and the all-products listing grows on scroll without a full reload while a category listing paginates. The `filter_panel` component ships a small `component.js` that runs live constraint validation on the search field (minimum 3 characters) through the native Constraint Validation API, rewired through `Next.partial.onMount` so it survives a morphed panel. Every behaviour degrades to a plain GET when the runtime is absent.

## Walking the code

### 1. Why search is plain HTML, not `@action`

Search is idempotent. A bookmark of `?q=iphone&brand=Acme&page=2` should reproduce the same listing. That is the natural shape of `<form method="get">` posting back to the same page, so the live filter stays plain HTML. A form action earns its place only for a discrete jump that should sit in browser history, which is exactly the preset filter in section 8. [`catalog/pages/catalog/_components/filter_panel/component.djx`](catalog/pages/catalog/_components/filter_panel/component.djx) renders a regular HTML form. The `submit_url` value comes from [`catalog/pages/catalog/_components/filter_panel/component.py`](catalog/pages/catalog/_components/filter_panel/component.py) which reverses the current category page when scoped, otherwise the all-products listing. [`catalog/pages/_components/pagination/component.djx`](catalog/pages/_components/pagination/component.djx) builds its links with Django's `{% querystring %}` tag, which keeps every other query parameter intact.

### 2. The `DQuery[T]` provider

[`next/urls/markers.py`](../../next/urls/markers.py) ships a marker that mirrors `DUrl[T]` and reads `request.GET`. Any GET listing page can declare a typed parameter and skip the `request.GET.get(...)` plumbing.

```python
from next import context
from next.urls import DQuery


@context("results")
def search(
    q: DQuery[str] = "", page: DQuery[int] = 1, brand: DQuery[list[str]] = ()
): ...
```

The list form accepts three wire formats. Plain repeated keys `?brand=a&brand=b` produced by `<form method="get">` win first. The qs-style bracket suffix `?brand[]=a&brand[]=b` emitted by axios is the second fallback. The comma-delimited form `?brand=a,b` produced by `qs.stringify` with the comma array format is the third fallback. Empty segments around commas are dropped.

### 3. Domain providers built on top of the core

[`catalog/models.py`](catalog/models.py) defines `Filters`, the frozen search criteria `Product.objects.matching` reads. [`catalog/deps.py`](catalog/deps.py) builds it from the raw query string so handlers stay declarative.

```python
@dataclass(frozen=True, slots=True)
class Filters:
    q: str = ""
    brands: tuple[str, ...] = ()
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    in_stock: bool = False
    sort: str = "newest"


class DFilters(DDependencyBase["Filters"]): ...
```

`FiltersProvider.resolve` runs `parse_filters(request)` which is also reused by the active-filter context processor. The brand list inside `parse_filters` calls `next.urls.get_multi_values`, the public helper `QueryParamProvider` reads its own list values through, so all three wire formats (plain repeated, bracket suffix, comma-delimited) reach a hand-written parser exactly as they reach `DQuery[list[str]]`. The provider answers `static_can_handle` with `False` for any annotation that is not its own marker, which drops them from the compiled plan of every unrelated parameter, and with `None` for the marker itself, because the request the value comes from is only visible to `can_handle`. The page number needs no provider of its own, both listings take their window from a pager of the framework, as section 7 shows.

The home page exercises `DQuery` directly. The `featured` callable in [`catalog/pages/page.py`](catalog/pages/page.py) accepts an optional `?show=N` parameter through `show: DQuery[int] = DEFAULT_FEATURED`, with no manual `request.GET.get` plumbing. The resolved value is clamped to `MAX_FEATURED = 12`, because a query parameter that sizes a query is user input like any other.

### 4. Three-level nested layouts

The compose chain is automatic. When a listing is rendered the body is substituted into the innermost layout that has a `{% template %}` slot, then the next ancestor, and so on. For `/catalog/electronics/iphone-15/` the chain is

```
catalog/pages/catalog/[category]/[slug]/template.djx
  └─ catalog/pages/catalog/[category]/layout.djx     # category banner + breadcrumb
      └─ catalog/pages/catalog/layout.djx            # filter sidebar + chip strip
          └─ marketplace/layout.djx                  # project-level HTML envelope
```

Each layer contributes a meaningful piece of UI. None of the layouts are decorative wrappers added "in case we need them later".

### 5. `inherit_context=True` in a real flow

[`catalog/pages/catalog/[category]/page.py`](catalog/pages/catalog/%5Bcategory%5D/page.py) registers `category` as inherit-context. Everything downstream reads that one instance: `products`, `total` and `all_brands` on the same page take it as a DI parameter, the breadcrumb in [`[category]/layout.djx`](catalog/pages/catalog/%5Bcategory%5D/layout.djx) reads it from the template context, and `submit_url` in the `filter_panel` component takes it to decide whether the filter form posts back to a category listing.

```python
@context("current_category", inherit_context=True)
def current_category(category: str) -> Category:
    return get_object_or_404(Category, slug=category)
```

The parameter is the URL slug and nothing else. An inherited callable runs once per request, for the page that declares it as for every page below, so the slug is looked up once and the row is what everyone downstream reads. Django's `get_object_or_404` turns the slug into a row or a 404, and the landing of section 13 runs the same lookup.

The product detail page in [`catalog/pages/catalog/[category]/[slug]/page.py`](catalog/pages/catalog/%5Bcategory%5D/%5Bslug%5D/page.py) declares `current_category: Category` and gets the inherited instance through [`next/pages/context.py`](../../next/pages/context.py)'s `ContextByDefaultProvider`. No re-query, no kwargs threading, no helper. The context key is `current_category` and not `category` on purpose. The URL already captures a `category` kwarg, the slug as a `str`, and one name for two types would leave every `category` parameter meaning whichever of the two its page happens to provide. With two names a parameter `category: str` is always the slug of the URL and `current_category: Category` is always the row, in a page, in a form handler and in the `filter_panel` component, which takes `current_category: Category | None` and needs no `isinstance` to tell them apart.

### 6. Co-located CSS, JS, and scoped components

`product_card` is rendered six times on the catalog listing and three more times on the home page. Its [`component.css`](catalog/pages/_components/product_card/component.css) emits `transition` and `:hover` rules. The asset collector emits exactly one `<link rel="stylesheet">` per asset URL across both pages. The [`tests/test_integration.py::TestRouting::test_product_card_css_dedup`](tests/test_integration.py) and [`test_home_page_reuses_product_card_css`](tests/test_integration.py) tests assert this directly. The component lives at [`pages/_components/`](catalog/pages/_components/) one level above the catalog tree because both the home page and the listing render it.

`pagination` reads `products`, the `Window` of the category listing, and `total` straight from the template context of its call site. Its Previous and Next links are the `previous` and `next` page numbers the window carries, and its one `@component.context` callable, `position`, turns them and the count into `Page 2 of 3`, an empty string for a page past the last one.

`filter_panel` lives at [`pages/catalog/_components/filter_panel/`](catalog/pages/catalog/_components/filter_panel/), a nested `_components/` folder inside the `catalog/` subtree. The file router's page-tree walk offers every folder named by `COMPONENTS_DIR` to the components backend, which registers it scoped to the subtree that contains it. `filter_panel` is therefore visible to `/catalog/` and `/catalog/<category>/` but invisible on the home page. The [`test_filter_panel_scoped_to_catalog`](tests/test_integration.py) test verifies that `filter_panel` CSS appears in catalog pages but not on the home page.

`filter_panel` also ships [`component.js`](catalog/pages/catalog/_components/filter_panel/component.js). It runs live validation on the query field using the native Constraint Validation API. The `<input>` declares `minlength="3"`, so the browser already enforces the rule on submit and paints the field with the `invalid:border-destructive` Tailwind variant. The script layers a contextual help message on top: it reads `data-help-default` and `data-help-tooshort` from the input, calls `setCustomValidity()` with a tailored message ("Need 2 more, at least 3 characters in total"), and updates the help paragraph with three colour states (`text-slate-500` idle, `text-rose-600` too short, `text-emerald-600` valid). The empty string is treated as "no filter" so the user can clear the field without seeing an error.

The script registers its work through `Next.partial.onMount`, not a `document.querySelectorAll` scan at load. The runtime runs the callback over the initial DOM and over every subtree it later inserts, so a panel that arrives in a morphed zone is wired the same way the first render was, with no listener orphaned by the swap. The script is injected via `{% collect_scripts %}` in [`marketplace/layout.djx`](marketplace/layout.djx).

### 7. The zone set a page publishes, auto-submit, and infinite scroll

The filter panel is rendered by [`catalog/pages/catalog/layout.djx`](catalog/pages/catalog/layout.djx), the layout every page under `/catalog/` shares, product detail included. A target hardcoded in the panel would therefore ask the detail page for zones only a listing declares, so the zone set is page state rather than component state. Each listing page publishes it as a page-local `@context` named `filter_zones`, and the panel renders its partial attributes only when that key is set.

```python
@context("filter_zones")
def filter_zones() -> str:
    return zone_target(LISTING_ZONES)
```

`inherit_context` stays off, so the value stops at the page that declares it. [`catalog/pages/catalog/page.py`](catalog/pages/catalog/page.py) publishes `catalog-results,catalog-count,catalog-results-more,catalog-results-less,catalog-chips`, [`[category]/page.py`](catalog/pages/catalog/%5Bcategory%5D/page.py) publishes `catalog-results,catalog-count,catalog-pager,catalog-chips` because that listing paginates instead of growing on scroll, and [`[category]/[slug]/page.py`](catalog/pages/catalog/%5Bcategory%5D/%5Bslug%5D/page.py) publishes nothing. On the product detail page the same panel therefore renders without `data-next-target`, `data-next-trigger`, or `data-next-debounce` and submits as a plain GET that navigates to the listing. The names live once in [`catalog/zones.py`](catalog/zones.py) so the preset form of section 8 morphs exactly the set the filter asks for.

Zone by zone, [`catalog/pages/catalog/template.djx`](catalog/pages/catalog/template.djx) wraps the product grid in `{% zone "catalog-results" tag="ul" %}`, places the "Show more" sentinel after it with `{% more zone="catalog-results" next=products %}`, which declares the sibling zone `catalog-results-more`, and wraps the header count in `{% zone "catalog-count" %}`. The `tag="ul"` keeps the results wrapper a real list element so the `<li>` rows stay valid children. A `<div>` would be dropped by the parser. The chip strip sits in `{% zone "catalog-chips" %}` inside the shared layout, and the zone wraps the whole `{% if active_filters %}` rather than its body: a zone nested inside a conditional disappears from the first render, and the filter would then target a zone the page never emitted. An unfiltered listing renders the wrapper empty, which [`catalog/layout.css`](catalog/pages/catalog/layout.css) collapses with `:not(:has(ul))`. [`[category]/template.djx`](catalog/pages/catalog/%5Bcategory%5D/template.djx) mirrors the results and count zones with the same tags and components and wraps the pagination component in `{% zone "catalog-pager" %}` in place of the sentinel, and its rows carry the same `data-next-key` so a morph re-uses the DOM nodes it can. A listing either grows on scroll or paginates, never both, since a pager beside appended rows would keep naming the first page.

As you type, the runtime debounces, issues one GET for the whole published set, morphs the list, the sentinel or the pager, the count, and the chips in place, and moves the address of the listing to the new query without a history entry. Enter and the "Apply filters" button send the same GET at once, without the wait. Narrowing to `?q=iphone` therefore leaves no stale "25 products" in the header and no "Page 1 of 5" under a single card. The catalog page never changed: the `products` callable still reads `request.GET` through `DFilters` and its pager and the chips still come from the context processor, so the same view answers both the full page and the zone request.

When the all-products listing has another page, the `{% more %}` tag renders the `catalog-results-more` zone holding a real `<a href="?page=2">` with `data-next-merge="append"` and `data-next-defer="visible"`. The tag reads the link off the `Window` the page hands it, whose `next` is the token of the following batch and `None` on the last one. The link keeps the active query string and replaces only the page number. The sentinel lives outside the results zone on purpose: an `append` patch grows a zone by adding its incoming children at the end, so a marker that must stay last cannot ride inside the appended list. The tag writes `data-next-target="catalog-results,catalog-results-more"`, not the full published set, because an append merge grafts incoming children onto a zone and appending a second count or pager would duplicate it. The runtime fires the GET when the sentinel scrolls into view, targeting those two zones with the append intent. The server answers with one `append` per zone: the `catalog-results` patch carries only the next page of rows, deduplicated by their `data-next-key`, and the `catalog-results-more` patch replaces the link in place, matched by the `data-next-key="catalog-results-more"` the tag writes on it, so its `href` advances to the following page. The rows therefore always land after the accumulated list and the sentinel always trails them. The `Vary` header always lists `X-Next-Merge`, so a shared cache never hands an append envelope to a client that asked for a morph. The full-page render declares the same set, which is what keeps a shared cache from answering the sentinel's zone GET with the unvaried HTML it stored for the first plain visit. Changing the search term re-morphs both zones and the accumulated list resets on its own. On the last page the tag renders its `{% empty %}` branch, the `<p data-catalog-end>` closing note, inside a `<div>` carrying the same `data-next-key`. An `append` merge only ever replaces a matching child or adds a new one, it never removes, so the shared key is what lets the same append swap the spent link out for the closing note, and because the marker carries no other `data-next-*` attribute nothing observes or fetches from it again.

A sentinel already in view when the page loads fetches its batch at once. In a 1280 by 800 window the first render of six rows brings two more pages without a scroll, and the address reads `?page=3&_restore=page`.

The sentinel also writes `prune=120 url="replace"`. After each appended page the runtime replaces the address with `?page=N&_restore=page`, and once the list holds more than 120 rows it drops whole pages from the top and keeps the scroll position. The window behind both comes from a pager, a stateless module-level object in [`catalog/deps.py`](catalog/deps.py) that both listings bind, here in [`catalog/pages/catalog/page.py`](catalog/pages/catalog/page.py):

```python
listing = NumberPager(per_page=6)


@context("products")
def products(filters: DFilters, page: Annotated[Paging, listing]) -> Window[Product]:
    return page.paginate(search(filters))
```

`Annotated[Paging, listing]` binds the pager to the request of the render, and `page.paginate(rows)` returns a `Window`, the rows this render shows with the tokens of the windows around them. The template loops over the window itself, prints the `total` of the search in the header, and passes the same object to both `{% more %}` tags. The pager counts nothing itself, since the count comes from the cache of section 9. A reload of `?page=3&_restore=page` renders the three pages the visitor had scrolled through, up to the `max_restore` of the pager, ten pages back by default, while a plain `?page=3` renders page 3 alone. The sentinel of a restored window also writes `data-next-backs`, the page before each restored batch after the first, so the runtime splits the rows by page and the first prune after a reload drops the oldest page alone. `manage.py check` reports `next.partial.E018` for a `prune=` or `url=` tag on a page whose callables take no `Annotated[Paging, <pager>]`, since such a reload would render one page where the address names a window. A second tag above the list, `{% more zone="catalog-results" previous=products %}`, declares the `catalog-results-less` zone. It renders a "Show earlier results" link when the window starts above page 1, and a click prepends the page before it. On page 1 the tag renders its link to the first window with the `hidden` attribute, which the runtime shows once a prune drops the first rows, pointing its `href` at the highest page it dropped. Both sentinel zones sit in the published set, so a new search resets them along with the rows. The order of the set carries no meaning. The runtime treats a request as a page of the list only when its URL equals the href of a sentinel link and its zones equal that link's target, which the live filter never matches.

The address belongs to the listing, not to whatever the address bar shows at the moment. A filter or a batch that lands while the quick view of section 15 is open is recorded on the listing under the modal, so Escape and Back return to it, and a reload renders it. Leaving the listing for another page and pressing Back puts the rows and the scroll back from the snapshot the router kept, without a request while the snapshot is younger than `ROUTER["PREFETCH_TTL"]`. A preset of section 8 is a POST, and any POST drops the snapshots, so Back after it fetches the window named by the address once and renders the same rows.

Without the runtime the form is a plain `<form method="get">` and the sentinel is an honest pagination link, so the catalog stays bookmarkable and crawlable.

[`catalog/layout.css`](catalog/pages/catalog/layout.css) is co-located with the layout, so it loads for every page in the `catalog/` subtree and for none outside it, which [`test_catalog_layout_css_absent_on_home_page`](tests/test_integration.py) pins. It holds the two rules that have no element to hang a utility class on: the results grid, keyed by `ul[data-next-zone="catalog-results"]` so it styles the list whether it renders inline or arrives as a zone patch, and the `:not(:has(ul))` collapse that hides the empty chip strip. The sticky sidebar rule sits beside them, next to the layout that renders the sidebar.

### 8. Preset filters that push history

The live filter moves the address without a history entry, the right choice for a value that changes on every keystroke. A preset filter is the opposite, a single deliberate jump to a named view, so it earns a real history entry the back button can return from. That is the one place the catalog reaches for a POST `@action`. [`catalog/forms.py`](catalog/forms.py) registers `preset_filter_form`, a `Form` whose `preset` field maps to a canonical querystring such as `?sort=price_asc`. The preset bar in [`catalog/pages/catalog/template.djx`](catalog/pages/catalog/template.djx) renders the form with `zone=filter_zones`, the same page-local key the live filter reads, so an apply refreshes the listing exactly as far as a keystroke does.

```python
patches = Patches(request).morph_url(target, *LISTING_ZONES)
return patches.meta(preset.title).response()
```

`morph_url` renders the listing zones for a GET visit of the preset URL, a request of its own whose `GET` holds the preset's query, so the cached search, the product count, the active-filter chips, and the "Show more" link all agree with that URL. The POST the handler runs in stays as it arrived, so nothing that already read its query sees another one. The catalog page admits the visit the way it admits any GET of that URL before a zone renders, and a page that refuses it answers the action with a 403. `morph_url` validates the href against the request host and puts a `url` op with `action: "push"` ahead of the zones in the same envelope, so the address bar and the listing move together, and `history="replace"` moves the address without a history entry. The chained `.meta(preset.title)` adds a `meta` op that sets `document.title` on the client, folded through the title template of the origin page, so the tab reads `Cheapest first · next.dj catalog` after the apply just as it would after a navigation. Without the runtime the apply falls back to a redirect to the same canonical URL, so the preset stays a plain link. The form lives in `catalog/forms.py`, outside every page tree, so no page rule covers it and it states its own: `Meta.public = True` declares the preset open to everyone on purpose, which is what `manage.py check` asks of such an action through `next.forms.W019`. `Meta.repeatable = True` beside it says that every press is a choice of its own. The server runs the action of a rendered form once by default, so without the key a visitor who goes back to the listing and picks another preset would read that the form was sent before.

### 9. `cached_count` and the LocMem hit path

The read lives on the model. `ProductQuerySet.matching` in [`catalog/models.py`](catalog/models.py) applies the search term, the brands, the price range, the stock toggle and the sort, so a caller asks `Product.objects.matching(filters)` and gets an ordinary chainable queryset back. The pages never ask it themselves. A product is public, there is no visitor to narrow it by, so every read of the page tree goes through a function of [`catalog/services.py`](catalog/services.py). `search` scopes that queryset to a category when one is given and hands it to the pager still lazy, so the pager slices it into one `LIMIT ... OFFSET` query for the rows of the window, one row past its end to tell whether a next page exists. Nothing materialises the rest of the result set, however large the catalog grows.

The count is the part worth caching, since it reads every matching row and is the same for every page of a search. `cached_count` is the one function that crosses the cache and the model. Its key is a stable blake2b hash of a sorted JSON encoding of the filter set without the sort and of the category PK, because an ordering changes the rows of a page but never how many there are. Every page of a scroll, a restored window, the category pager and a change of sort therefore read one entry, and two identical GETs serve the second count from memory for `CACHE_TTL = 60` seconds, which [`tests/test_integration.py::TestCacheHit`](tests/test_integration.py) verifies through the cache backend's internal map together with the single `LIMIT 7 OFFSET 6` read of a second category page.

The database carries the same filter set. `Product` declares `db_index=True` on `brand` and two composite indexes, `product_cat_stock_idx` over `(category, in_stock)` and `product_price_idx` over `price`, which is what the category listing and the price range read. Both names are spelled out rather than left to Django, because the auto-generated name is truncated to a cap that moved between Django versions and an unnamed index would drift under `makemigrations --check` on part of the support matrix. [`0003_explicit_index_names`](catalog/migrations/0003_explicit_index_names.py) renames the two indexes an older run had created.

### 10. Active filter chips

[`catalog/context_processors.py`](catalog/context_processors.py) returns an `active_filters` list where every chip carries its `label`, `key`, `value`, and a precomputed `drop_url`. It is registered on the page backend, under `PAGE_BACKENDS[0]["OPTIONS"]["context_processors"]` in [`config/settings.py`](config/settings.py), so it runs for file-routed pages and zone renders alike while Django's own `TEMPLATES` list stays untouched. The `drop_url` is the current query string with that one pair removed, so the layout renders the anchor as `href="?{{ chip.drop_url }}"` and never looks a URL up by hand. Clicking a chip drops one filter at a time without disturbing the rest. The strip lives in the `catalog-chips` zone, so a live filter grows and shrinks it in place.

The `sort` key never becomes a chip. It always carries a value, so a chip for it would be permanent noise rather than something a click can drop.

### 11. Title template across three layouts

The nested layouts of section 4 add chrome, the metadata chain adds the head. `NEXT_FRAMEWORK["SITE"]` in [`config/settings.py`](config/settings.py) names the site `next.dj catalog` and its origin `https://catalog.example`, and pins `INDEXABLE` to `True`, since the default `"auto"` follows `DEBUG` and would render the dev server `noindex`. `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` beside it declares the viewport, the site description and the title template `{title} · {site_name}` with its default, and `"CANONICAL_QUERY": ("page",)`. The shared `page_head` component renders `{% metadata %}`, so every page under [`marketplace/layout.djx`](marketplace/layout.djx) gets its head from the same fold, whichever layouts sit between.

The home page declares nothing and renders the default. [`catalog/pages/catalog/page.py`](catalog/pages/catalog/page.py) declares a dict, `{"title": "All products", "canonical": True}`, and a dict is inherited, so the category listing and the product page below it carry the self canonical too. A self canonical is the request path plus the allowlisted query, and the allowlist is the one key `CANONICAL_QUERY` names: `/catalog/electronics/?brand=Acme&page=2` publishes `/catalog/electronics/?page=2`, the brand filter is a view of the same listing rather than a page of its own, and `page=1` is dropped because it is the listing itself.

The two dynamic pages override the title with a callable. [`[category]/page.py`](catalog/pages/catalog/[category]/page.py) takes `current_category: Category`, the instance the inherited context of section 5 resolved, and answers `{"title": current_category.name}`. [`[slug]/page.py`](catalog/pages/catalog/[category]/[slug]/page.py) takes `product` the same way and adds the product description plus the structured data of section 13. Neither runs a query of its own, the callable reads a context key by parameter name exactly as a downstream `@context` would. The preset handler of section 8 is the third place the template applies, through `Patches.meta()`, so a title set by a partial and a title set by a render look the same.

### 12. Cached sitemap over categories and products

[`catalog/pages/sitemap.py`](catalog/pages/sitemap.py) at the top of the page root switches `/sitemap.xml` on and declares one callable per dynamic trail:

```python
cache = 300


@sitemap.items("catalog/[category]")
def categories() -> Iterator[SitemapEntry]:
    for slug in category_slugs():
        yield SitemapEntry(kwargs={"category": slug})


@sitemap.items("shop/[category]")
def landings() -> Iterator[SitemapEntry]:
    for slug in category_slugs():
        yield SitemapEntry(kwargs={"category": slug}, priority=0.8)


@sitemap.items("catalog/[category]/[slug]")
def products() -> Iterator[SitemapEntry]:
    for category, slug in product_addresses():
        yield SitemapEntry(kwargs={"category": category, "slug": slug})
```

The trail is the directory path of the page and the kwargs are what reverses it, so the entries go through the router and come out as `/catalog/electronics/`, `/shop/electronics/` and `/catalog/electronics/iphone-15/`. `category_slugs` and `product_addresses` in [`catalog/services.py`](catalog/services.py) fetch through `values_list` the columns a URL needs and nothing else, so the listings, the landings and the products cost three queries and no model instances. `/` and `/catalog/` are listed on their own because they carry no parameter. `SITE["URL"]` is `https://catalog.example`, so every `<loc>` is absolute on the published origin, and the self canonical of section 11 moves onto the same origin with it.

`cache = 300` wraps the sitemap views in `cache_page` for five minutes on the default cache, the same `LocMemCache` the search of section 7 already uses. The document is rebuilt from the tables on every uncached request, so a catalog of any size pays for the query once per window instead of once per crawler visit, and the integration test creates a product after the first request and reads the same document back. The catalog declares no robots source, so `/robots.txt` is not served here. The [markdown-blog](../markdown-blog/) and the [wiki](../wiki/) each declare a `robots.py`. The integration tests read the document back through `next.testing.parse_sitemap` and the heads through `next.testing.assert_metadata`.

### 13. A category landing a CDN may cache

[`catalog/pages/shop/[category]/page.py`](catalog/pages/shop/%5Bcategory%5D/page.py) is the page an ad or a search result sends a visitor to. It sells the cheapest in-stock products of one category, takes an email for a discount code, plays a video and answers three questions.

```python
cache: CacheDict = {"public": True, "max_age": 300, "stale_while_revalidate": 60}


class LaunchCodeForm(Form):
    email = forms.EmailField(
        widget=ComponentWidget("input", type="email", placeholder="you@example.com")
    )

    class Meta:
        requires_runtime = True

    def on_valid(self, request: HttpRequest, category: str) -> HttpResponse:
        lead = create_lead(
            category=get_object_or_404(Category, slug=category),
            email=self.cleaned_data["email"],
        )
        patches = Patches(request).morph(zone=LEAD_ZONE, overrides={"lead": lead})
        return patches.response()
```

`cache` is a module attribute the page response reads, a `CacheDict` of `Cache-Control` directives, here `public, max-age=300, stale-while-revalidate=60`. A shared cache may keep the page, so the framework keeps everything personal out of its HTML. The CSRF token is not embedded, the runtime fetches it from `/_next/csrf/` before a form posts, and no cookie is set. Consent is not read either, section 14 explains what that means for the tags. A response that sets a cookie anyway is sent with `Cache-Control: private` and a logged warning, so a mistake costs caching rather than leaking one visitor's page to the next. The page only offers that cache. `next.middleware.SharedCacheGuardMiddleware`, listed first in `MIDDLEWARE` of [`config/settings.py`](config/settings.py), grants it on the response that leaves the server, after every other middleware has had its say. Without the guard every shared page is sent `private` and `manage.py check` fails with `next.pages.E057`.

The cached HTML carries no CSRF token, so a browser without JavaScript that submits the form gets a 403 from the CSRF middleware, and a `<noscript>` note says so. With the runtime the submit fetches the token first and posts as usual. `Meta.requires_runtime = True` states that contract, and it keeps quiet the system check that warns about a form on a shared page posting without a token. `on_valid` stores a `Lead` row through `create_lead` in [`catalog/services.py`](catalog/services.py) and morphs the `lead-form` zone into a thank-you, and without the partial switch the same envelope falls back to a 303 back to the landing. The category comes from the same `get_object_or_404` lookup the category listing of section 5 runs. This form keeps the default of one run per send, so a lost answer sent again stores one lead. A repeat with another address is refused, and the template prints that reason from `form.non_field_errors`.

A visitor signs up without an account, so the page declares `page.public()`, the statement that the form is open to everyone on purpose. `manage.py check` reports `next.forms.W018` for an action nothing guards only in a project that declares access, and the declaration itself is that guard.

The landing answers its questions in the head too, a plain schema.org dict under `jsonld`:

```python
@page.metadata
def landing_meta(current_category: Category) -> MetadataDict:
    meta: MetadataDict = {
        "title": f"{current_category.name} deals",
        "canonical": True,
        "jsonld": [faq_node()],
    }
    if current_category.tagline:
        meta["description"] = current_category.tagline
    return meta
```

`faq_node` in [`catalog/landing.py`](catalog/landing.py) returns one `FAQPage` with a `Question` per entry and its accepted answer. The product page does the same for the product, [`[slug]/page.py`](catalog/pages/catalog/%5Bcategory%5D/%5Bslug%5D/page.py) returns a `Product` dict with its brand, a SKU and one `Offer` carrying the price, the currency and `InStock` or `OutOfStock`. Its `@id` is `Product.get_absolute_url` with `#product`, and the framework makes every `@id` absolute on `SITE["URL"]`. Every node of the page is placed in one `@graph`, beside the `BreadcrumbList` the page tree yields.

### 14. Hand-written GA4 and Meta Pixel behind a consent banner

[`catalog/pages/scripts.py`](catalog/pages/scripts.py) sits at the top of the page root beside `sitemap.py` and declares the two third-party scripts the storefront runs:

```python
scripts = (
    Script(
        "google-analytics",
        src="catalog/tags/ga4.js",
        strategy=Strategy.DEFER,
        category="analytics",
        attrs={"data-measurement-id": settings.GA_MEASUREMENT_ID},
    ),
    Script(
        "meta-pixel",
        src="catalog/tags/meta-pixel.js",
        strategy=Strategy.DEFER,
        category="marketing",
        auto=False,
        attrs={"data-pixel-id": settings.META_PIXEL_ID},
    ),
)
```

Each `src` is a staticfiles name for an adapter the example ships in [`catalog/static/catalog/tags/`](catalog/static/catalog/tags/), about thirty lines apiece. An adapter reads its id from `document.currentScript.dataset`, defines the vendor's queue stub, inserts the vendor loader with the nonce of its own tag, sends the page view of the current page, and sends one more on every `next:navigated` whose `action` is not `none`, since the partial navigation of sections 7 and 8 changes the address without a new document. It waits for `DOMContentLoaded` when `window.Next` is not there yet. `GA_MEASUREMENT_ID` and `META_PIXEL_ID` in [`config/settings.py`](config/settings.py) are placeholders. `auto=False` keeps the pixel off every page until a template asks for it with `{% script "meta-pixel" %}`, which only the landing does. `NEXT_FRAMEWORK["CONSENT"]["CATEGORIES"]` declares the three categories the storefront uses, the framework itself knows only `necessary`.

Until the visitor grants a category, its scripts do not render as tags. They travel in the page payload as inert entries, and the runtime inserts each one the moment its category is granted, without a reload. On the cached landing that is the only path, because a page a CDN holds for everyone cannot depend on one visitor's cookie. On a private page the server reads the consent cookie and renders the granted tags itself, marking the response `Vary: Cookie`.

[`marketplace/_components/consent_banner/`](marketplace/_components/consent_banner/) is the banner, rendered by [`marketplace/layout.djx`](marketplace/layout.djx) on every page. It ships `hidden`, and its `component.js` waits for the consent surface before it decides anything:

```js
async function driveBanner() {
  const { consent } = await window.Next.ready("scripts");
  banner.hidden = consent.decided();
  window.Next.on("next:consent", () => {
    banner.hidden = consent.decided();
  });
  // the three buttons call acceptAll(), update({...}) and rejectAll()
}
```

`Next.ready("scripts")` resolves once the scripts chunk has loaded and read the page payload, so `decided()` answers from the stored choice and a returning visitor never sees the banner. The runtime writes the choice to the `next_consent` cookie, so every later page, cached or not, starts decided. The video on the landing is a YouTube embed wrapped in `{% #consented "marketing" %}` with an `{% else %}` branch explaining why it is missing. On the cached landing both branches ship, the embed inert inside a `<template>`, and the runtime swaps them once marketing is granted.

The browser suite in [`tests/e2e/test_landing.py`](tests/e2e/test_landing.py) stubs the vendor hosts and drives the banner, the page views on load and after a live filter, and the runtime-only sign-up.

### 15. A quick view as an intercepting route

A product card links to the product page with `data-next-layer="product-peek"`. The click asks for the same URL as the link, `/catalog/electronics/iphone-15/`, with the zone name, and the address bar keeps that URL while a modal opens over the listing. A reload, a shared link and a visit without the attribute render the real product page, and Back closes the modal.

The modal is an intercepting route, the directory [`(.)[slug]`](catalog/pages/catalog/%5Bcategory%5D/%28.%29%5Bslug%5D/) beside the product directory. It routes nothing, adds no URL and no URL name, and `uv run python manage.py routes` lists it under its target with the zone it serves:

```
URL                                  Name  File                                                Access  Intercept
/catalog/<str:category>/<str:slug>/  -     catalog/pages/catalog/[category]/(.)[slug]/page.py  -       product-peek
```

The marker counts from the URL trail of the directory that holds the intercept, `catalog/[category]`. `(.)` appends `[slug]` to it, so the target is the product page, and the brackets spell the target exactly. The product page itself is untouched. An intercept is a view of its target, so a zone GET of the quick view runs the context of the product page. The template reads `product`, which the product page resolves from the `current_category` of the listing above it and the `slug` of the URL, so a product of another category is a `404` inside the modal too. The intercept [`page.py`](catalog/pages/catalog/%5Bcategory%5D/%28.%29%5Bslug%5D/page.py) declares no context of its own. Its `@page.metadata` reads the same `product` by parameter name, folds over the metadata of the product page and titles the tab `Quick view · iPhone 15 · next.dj catalog` while the modal is open. Its [`template.djx`](catalog/pages/catalog/%5Bcategory%5D/%28.%29%5Bslug%5D/template.djx) wraps the summary in `{% zone "product-peek" %}` with no layout around it and ends in a plain link to the full page.

The listing keeps its own address while the modal covers it, so Back closes the modal over the rows and the scroll the visitor left, and a batch or a filter that arrived meanwhile stays in the address, see section 7.

`TestProductPeek` in the integration suite pins the server side, the plain GET against the zone GET, the `meta` op, the 404 for a product of another category and the row in `manage.py routes`. [`tests/e2e/test_peek.py`](tests/e2e/test_peek.py) drives the modal in a browser, the URL and title on open and close, Back, Escape, reload and the link to the full page.

### 16. Rails that stream in and share one batch

The product page ends in two rails, more in the same category and at a similar price. Neither is part of what the visitor came for, and in a real store each would come from a recommender that answers product ids and takes its time, so neither should hold the first byte of the product. Both are calls of one component beside the page, [`_components/rail/`](catalog/pages/catalog/%5Bcategory%5D/%5Bslug%5D/_components/rail/), and the `loading.djx` beside it makes each call a `stream` boundary of its own.

```
[slug]/_components/rail/
├── component.py     <- component.defer(props=..., timeout="1s"), async @component.context picks
├── component.djx    <- the picked cards through product_card
├── loading.djx      <- a skeleton row with an sr-only label
└── error.djx        <- the rail that timed out or failed, with a retry
```

The shell carries a skeleton in place of each rail, and each rail settles in a chunk of its own as its job ends. `component.defer(props=("product", "by", "title"), timeout="1s")` keeps the default `stream` mode and gives each job one second, after which the rail settles as `timeout` and its `error.djx` says so while the rest of the page stands. That deadline is the real failure the error UI is for, a recommender that does not answer in time. `TestProductRails` holds both jobs with `next.testing.boundary_gate` until their deadline and reads the timeout chunks through `get_stream`. The declared props are what the "Try again" button works with. A failed rail carries them in a signed token, the product as its primary key, so the button fetches that one rail again and the rest of the page stays as it is.

`ProductQuerySet.picks_for` stands in for the recommender and answers keys only. The cards need the rows, and the two rails ask for them independently, which is the case a `Loader` in [`catalog/deps.py`](catalog/deps.py) is for:

```python
product_cards = Loader(Product.objects.cards)


@component.context("picks")
async def picks(product: Product, by: str) -> list[Product]:
    keys = [key async for key in Product.objects.picks_for(product, by=by)]
    return list(await asyncio.gather(*(product_cards.load(key) for key in keys)))
```

`ProductQuerySet.cards` is the batch function, one `in_bulk` query over the keys with the category joined so every card links without a query of its own. The loader closes a batch once every job of the response that runs or is handed to a free worker waits on it, so when the two jobs run side by side the keys of both rails go out in one query, a key both ask for loaded once. Where the jobs run decides how far that reaches. On SQLite every job stays on the request thread, so the two rails load one after the other and each batch holds the keys of one rail. On a database whose jobs run on the pool, PostgreSQL for instance, both rails share one query unless one rail asks for its first key more than `LOADER["WINDOW"]` after the other. `TestProductRails` pins both, the second through `next.testing.parallel_boundaries`, which puts the jobs on the pool the way such a database would, under a one-second window so a busy test machine cannot split the batch.

## Further reading

- [`next/urls/markers.py`](../../next/urls/markers.py) ships both the `DUrl` provider for URL path segments and the `DQuery` provider for query-string parameters. The narrative section lives in [`docs/content/topics/dependency-injection.rst`](../../docs/content/topics/dependency-injection.rst).
- [`next/pages/registry.py`](../../next/pages/registry.py) hosts the `_collect_inherited_context` walk used by `inherit_context=True`.
- [`next/pages/context.py`](../../next/pages/context.py) hosts the `ContextByDefaultProvider` that injects inherited values into downstream callables by parameter name.
- [`next/assets/collector.py`](../../next/assets/collector.py) hosts the asset collector that deduplicates co-located component CSS.
- [`next/partial/paging.py`](../../next/partial/paging.py) hosts `NumberPager`, `Paging` and `Window` of section 7, and [`next/partial/more.py`](../../next/partial/more.py) the `{% more %}` tag that reads them.
- [`next/pages/metadata/`](../../next/pages/metadata/) hosts the metadata chain of section 11, and `Patches.meta()` in [`next/partial/patches.py`](../../next/partial/patches.py) applies the same title template from a handler.
- [`next/seo/`](../../next/seo/) hosts `@sitemap.items` and `SitemapEntry` of section 12, with the `cache` attribute wrapping its views.
- [`next/pages/responses.py`](../../next/pages/responses.py) hosts `CacheDict` and the shared-cache rules of section 13.
- [`next/scripts/`](../../next/scripts/) and [`next/consent/`](../../next/consent/) host `scripts.py` and the consent gate of section 14.
- [`next/deps/loader.py`](../../next/deps/loader.py) hosts the `Loader` of section 16, and [`docs/content/topics/boundaries/`](../../docs/content/topics/boundaries/) the delivery modes and the lanes its jobs run on.
- [`next/intercept.py`](../../next/intercept.py) and [`next/partial/intercept.py`](../../next/partial/intercept.py): the intercept table and the zone selection of section 15.
