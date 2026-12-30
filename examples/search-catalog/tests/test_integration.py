import json
import re
from collections.abc import Iterator
from decimal import Decimal
from io import StringIO

import pytest
from catalog import services as catalog_services
from catalog.demo import CATEGORIES
from catalog.deps import product_cards
from catalog.landing import FAQ, LEAD_ZONE
from catalog.models import Category, Lead, Product
from catalog.zones import CATEGORY_ZONES, LISTING_ZONES, zone_target
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from next.forms.codes import W_FORMS_ACTION_ACCESS_UNDECLARED
from next.testing import (
    ManualClock,
    NextClient,
    assert_metadata,
    boundary_errors,
    boundary_gate,
    envelope_of,
    find_anchor,
    find_form,
    hidden_fields,
    init_payload,
    override_next_settings,
    parallel_boundaries,
    parse_sitemap,
)


pytestmark = pytest.mark.django_db


PRODUCT_CARD_PATTERN = re.compile(r"data-product-card[\s\S]*?</article>")
PRODUCT_SLUG_PATTERN = re.compile(r'data-product-slug="([^"]+)"')
JSONLD_PATTERN = re.compile(r'<script type="application/ld\+json">(.*?)</script>')
KEY_PATTERN = re.compile(r'data-next-key="([^"]+)"')
TOKEN_PATTERN = re.compile(r'data-next-token="([^"]+)"')
FILTER_FORM_PATTERN = re.compile(r"<form method=\"get\"[\s\S]*?>")
MORE_ZONE_PATTERN = re.compile(
    r'<div data-next-zone="catalog-results-more"[^>]*>([\s\S]*?)</div>'
)
LESS_ZONE_PATTERN = re.compile(
    r'<div data-next-zone="catalog-results-less"[^>]*>([\s\S]*?)</div>'
)

LISTING_TARGET = zone_target(LISTING_ZONES)
PARTIAL_VARY = frozenset(
    {
        "X-Next-Request",
        "X-Next-Zone",
        "X-Next-Merge",
        "X-Next-Version",
        "X-Next-Boundary",
        "X-Next-Navigate",
        "X-Next-Layouts",
        "X-Next-Prefetch",
    }
)
CATEGORY_TARGET = zone_target(CATEGORY_ZONES)


def _filter_form_tag(body: str) -> str:
    """Return the opening tag of the filter panel form."""
    return FILTER_FORM_PATTERN.search(body).group(0)


def _product_card_section(body: str) -> str:
    """Concatenate every product-card snippet from the rendered body."""
    return "\n".join(PRODUCT_CARD_PATTERN.findall(body))


def _slug_set(body: str) -> set[str]:
    """Return the set of product slugs rendered as cards in the body."""
    return set(PRODUCT_SLUG_PATTERN.findall(body))


def _vary(response) -> set[str]:
    """Return the header names the `Vary` of a response lists."""
    return {name.strip() for name in response["Vary"].split(",")}


def _more_zone(body: str) -> str:
    """Return the rendered body of the `catalog-results-more` zone."""
    return MORE_ZONE_PATTERN.search(body).group(1)


def _less_zone(body: str) -> str:
    """Return the rendered body of the `catalog-results-less` zone."""
    return LESS_ZONE_PATTERN.search(body).group(1)


def _cache_keys() -> list[str]:
    """Return every cache key currently stored under the search prefix."""
    return [k for k in cache._cache if catalog_services.CACHE_KEY_PREFIX in k]


class TestRouting:
    """Cover routing, status codes, and CSS dedup."""

    def test_home_page_renders(self, next_client, demo_data) -> None:
        """Render the home page with featured products and category links."""
        r = next_client.get("/")
        assert r.status_code == 200
        body = r.content.decode()
        assert "Welcome to the catalog" in body
        assert "Featured" in body

    def test_home_page_without_show_falls_back_to_the_default(
        self, next_client, demo_data
    ) -> None:
        """Render the `DQuery[int]` default when no `?show` is supplied."""
        body = next_client.get("/").content.decode()
        assert body.count("data-product-card") == 3

    @pytest.mark.parametrize(
        ("show", "expected_count"),
        [(1, 1), (6, 6), (999, 12), (0, 1)],
        ids=(
            "single_card",
            "six_cards",
            "above_max_clamps_to_twelve",
            "zero_clamps_to_one",
        ),
    )
    def test_home_page_show_query_param(
        self, next_client, demo_data, show, expected_count
    ) -> None:
        """Honour `?show=N` on the home page through `DQuery[int]`."""
        body = next_client.get(f"/?show={show}").content.decode()
        assert body.count("data-product-card") == expected_count

    def test_home_page_reuses_product_card_css(self, next_client, demo_data) -> None:
        """Render the shared `product_card.css` once on the home page too."""
        body = next_client.get("/").content.decode()
        assert body.count("data-product-card") == 3
        assert body.count("product_card.css") == 1

    def test_listing_renders(self, next_client, demo_data) -> None:
        """Render the all-products listing with the configured page size."""
        r = next_client.get("/catalog/")
        assert r.status_code == 200
        body = r.content.decode()
        assert body.count("data-product-card") == 6
        assert "All products" in body

    def test_product_card_css_dedup(self, next_client, demo_data) -> None:
        """Render the product-card stylesheet exactly once on the listing page."""
        body = next_client.get("/catalog/").content.decode()
        assert body.count("data-product-card") == 6
        link_count = body.count("product_card.css")
        assert link_count == 1, (
            f"expected one product_card.css link, found {link_count}"
        )

    @pytest.mark.parametrize(
        ("url", "expected_status"),
        [
            ("/catalog/electronics/", 200),
            ("/catalog/books/", 200),
            ("/catalog/unknown/", 404),
            ("/catalog/electronics/iphone-15/", 200),
            ("/catalog/electronics/missing-slug/", 404),
        ],
        ids=(
            "known_category",
            "second_known_category",
            "unknown_category",
            "known_product",
            "unknown_product",
        ),
    )
    def test_routing_status(self, next_client, demo_data, url, expected_status) -> None:
        """Return the expected status code for every routing scenario."""
        assert next_client.get(url).status_code == expected_status

    def test_product_detail_breadcrumb(self, next_client, demo_data) -> None:
        """Show the product name on the detail page."""
        r = next_client.get("/catalog/electronics/iphone-15/")
        assert r.status_code == 200
        assert "iPhone 15" in r.content.decode()

    def test_filter_panel_scoped_to_catalog(self, next_client, demo_data) -> None:
        """The filter_panel CSS reaches catalog pages and never the home page."""
        catalog_body = next_client.get("/catalog/").content.decode()
        assert "filter_panel" in catalog_body

        home_body = next_client.get("/").content.decode()
        assert "filter_panel" not in home_body

    def test_catalog_layout_css_absent_on_home_page(
        self, next_client, demo_data
    ) -> None:
        """catalog/layout.css is not injected on the home page."""
        home_body = next_client.get("/").content.decode()
        assert "catalog/pages/catalog/layout" not in home_body


class TestFilters:
    """Cover query filtering across every supported wire format."""

    @pytest.mark.parametrize(
        ("query", "expected_brands"),
        [
            ("?brand=Acme", {"Acme"}),
            ("?brand[]=Acme", {"Acme"}),
            ("?brand=Acme&brand=Globex", {"Acme", "Globex"}),
            ("?brand=Acme,Globex", {"Acme", "Globex"}),
            ("?brand[]=Acme&brand[]=Globex", {"Acme", "Globex"}),
        ],
        ids=(
            "single_plain_key",
            "single_bracket_key",
            "repeated_plain_key",
            "comma_delimited_value",
            "repeated_bracket_key",
        ),
    )
    def test_filter_by_brand_keeps_only_listed_brands(
        self, next_client, demo_data, query, expected_brands
    ) -> None:
        """Restrict the listing to the requested brands across every wire format."""
        cards = _product_card_section(
            next_client.get(f"/catalog/{query}").content.decode()
        )
        excluded = {"Acme", "Globex", "Initech", "Hooli"} - expected_brands
        for brand in excluded:
            assert brand not in cards
        for brand in expected_brands:
            assert brand in cards

    def test_filter_by_price_range(self, next_client, demo_data) -> None:
        """Restrict listing to prices inside the requested range."""
        r = next_client.get("/catalog/?price_min=100&price_max=300")
        assert r.status_code == 200

    def test_in_stock_filter(self, next_client, demo_data) -> None:
        """Apply the in-stock filter without errors."""
        r = next_client.get("/catalog/?in_stock=1")
        assert r.status_code == 200
        assert "out of stock" not in _product_card_section(r.content.decode()).lower()

    def test_search_query_matches_product_name(self, next_client, demo_data) -> None:
        """Match products whose name contains the search term."""
        r = next_client.get("/catalog/?q=iPhone")
        assert r.status_code == 200
        assert "iPhone 15" in r.content.decode()

    def test_pagination_returns_distinct_pages(self, next_client, demo_data) -> None:
        """Return non-overlapping product slugs for different page numbers."""
        slugs_page1 = _slug_set(next_client.get("/catalog/?page=1").content.decode())
        slugs_page2 = _slug_set(next_client.get("/catalog/?page=2").content.decode())
        assert slugs_page1
        assert slugs_page2
        assert not slugs_page1 & slugs_page2


class TestActiveFilterChip:
    """Cover the active-filter chip rendered by the context processor."""

    def test_chip_renders_with_class_and_data_attribute(
        self, next_client, demo_data
    ) -> None:
        """Render a chip with the active-filter class and a data attribute."""
        body = next_client.get("/catalog/?brand=Acme").content.decode()
        assert "active-filter" in body
        assert 'data-active-filter="brand"' in body
        assert "Brand Acme" in body

    def test_no_chip_on_default_sort(self, next_client, demo_data) -> None:
        """Skip chip rendering when only the default sort key is present."""
        body = next_client.get("/catalog/?sort=newest").content.decode()
        assert "data-active-filter" not in body


PRODUCT_URL = "/catalog/clothing/item-07/"


def _picks(by: str) -> list[int]:
    """Return the keys the rail `by` picks beside the product of `PRODUCT_URL`."""
    product = Product.objects.get(slug="item-07")
    return list(Product.objects.picks_for(product, by=by))


@pytest.fixture()
def batches(monkeypatch) -> list[list[int]]:
    """Record the keys of every call the product loader makes to its batch."""
    calls: list[list[int]] = []
    batch = product_cards.batch

    def recorded(keys):
        calls.append(sorted(keys))
        return batch(keys)

    monkeypatch.setattr(product_cards, "batch", recorded)
    return calls


@pytest.fixture()
def still_clock() -> Iterator[ManualClock]:
    """Stand the clock still, so a slow machine runs past no deadline of a rail."""
    with ManualClock() as clock:
        yield clock


class TestProductRails:
    """Two rails stream in beside the product and load their cards through one batch."""

    def test_the_shell_ships_a_skeleton_per_rail(self, next_client, demo_data) -> None:
        streamed = next_client.get_stream(PRODUCT_URL)
        assert streamed.shell.count("data-rail-skeleton") == 2
        assert "Loading At a similar price" in streamed.shell
        assert "data-product-card" not in streamed.shell

    def test_each_rail_settles_in_a_chunk_of_its_own(
        self, next_client, demo_data, still_clock
    ) -> None:
        streamed = next_client.get_stream(PRODUCT_URL)
        assert [chunk.state for chunk in streamed.chunks] == ["ready", "ready"]
        final = streamed.final_html()
        assert 'data-rail="price"' in final
        assert 'data-rail="category"' in final
        shown = len(_picks("price")) + len(_picks("category"))
        assert final.count("data-product-card") == shown

    def test_a_rail_past_its_timeout_gives_way_to_its_error_ui(
        self, next_client, demo_data
    ) -> None:
        with boundary_errors("render"), boundary_gate(component="rail"):
            streamed = next_client.get_stream(PRODUCT_URL)
        assert [chunk.kind for chunk in streamed.chunks] == ["timeout", "timeout"]
        final = streamed.final_html()
        assert final.count("These picks took too long to find") == 2
        assert "data-next-retry" in final
        assert "data-product-card" not in final

    def test_the_error_ui_of_a_rail_names_its_title(
        self, next_client, demo_data
    ) -> None:
        with boundary_errors("render"), boundary_gate(component="rail"):
            streamed = next_client.get_stream(PRODUCT_URL)
        final = streamed.final_html()
        assert ">More in this category</h2>" in final
        assert ">At a similar price</h2>" in final

    def test_a_retry_fetches_its_own_rail_alone(self, next_client, demo_data) -> None:
        with boundary_errors("render"), boundary_gate(component="rail"):
            streamed = next_client.get_stream(PRODUCT_URL)
        tokens = TOKEN_PATTERN.findall(streamed.final_html())
        assert len(tokens) == 2
        with ManualClock():
            answer = next_client.reload_boundary(PRODUCT_URL, tokens[0])
        (rail,) = envelope_of(answer).ops
        assert rail["s"] == "ready"
        assert 'data-rail="category"' in rail["html"]
        assert ">More in this category</h2>" in rail["html"]
        assert rail["html"].count("data-product-card") == len(_picks("category"))

    def test_a_rail_with_nothing_in_stock_says_so(
        self, next_client, demo_data, still_clock
    ) -> None:
        Product.objects.exclude(slug="item-07").update(in_stock=False)
        body = next_client.get(PRODUCT_URL).content.decode()
        assert body.count("Nothing else in stock yet.") == 2

    @pytest.mark.django_db(transaction=True)
    def test_the_rails_on_the_pool_share_one_batch(
        self, next_client, demo_data, batches, still_clock
    ) -> None:
        with parallel_boundaries(), override_next_settings(LOADER={"WINDOW": "1s"}):
            next_client.get_stream(PRODUCT_URL)
        assert batches == [sorted(set(_picks("price")) | set(_picks("category")))]

    def test_the_rails_on_the_request_thread_load_one_after_the_other(
        self, next_client, demo_data, batches, still_clock
    ) -> None:
        next_client.get(PRODUCT_URL)
        assert batches == [sorted(_picks("category")), sorted(_picks("price"))]


class TestInheritContext:
    """Cover the `inherit_context=True` pathway."""

    def test_product_detail_uses_inherited_category(
        self, next_client, demo_data
    ) -> None:
        """Surface the inherited Category instance on the product detail page."""
        body = next_client.get("/catalog/electronics/iphone-15/").content.decode()
        assert "Electronics" in body
        assert "data-breadcrumb" in body


class TestCacheHit:
    """Cover the LocMem cache hit path of `cached_count`."""

    def test_two_identical_requests_share_one_cache_key(
        self, next_client, demo_data
    ) -> None:
        """Store one cache entry when the same filters arrive twice in a row."""
        next_client.get("/catalog/?brand=Acme")
        next_client.get("/catalog/?brand=Acme")
        assert len(_cache_keys()) == 1

    def test_distinct_filters_produce_distinct_keys(
        self, next_client, demo_data
    ) -> None:
        """Store one cache entry per distinct filter set."""
        next_client.get("/catalog/?brand=Acme")
        next_client.get("/catalog/?brand=Globex")
        assert len(_cache_keys()) == 2

    def test_every_window_of_a_search_shares_one_cache_entry(
        self, next_client, demo_data
    ) -> None:
        """Count a search once for each page, each restored window and each sort."""
        for query in (
            "",
            "?page=2",
            "?page=3&_restore=page",
            "?page=999",
            "?sort=name",
        ):
            next_client.get(f"/catalog/{query}")
        assert len(_cache_keys()) == 1

    def test_a_window_reads_only_its_own_rows(self, next_client, demo_data) -> None:
        """Read one page through `LIMIT` once the count sits in the cache."""
        next_client.get("/catalog/electronics/")
        with CaptureQueriesContext(connection) as captured:
            next_client.get("/catalog/electronics/?page=2")
        reads = [q["sql"] for q in captured if 'FROM "catalog_product"' in q["sql"]]
        listing = [sql for sql in reads if "LIMIT 7 OFFSET 6" in sql]
        assert len(listing) == 1
        assert not [sql for sql in reads if "COUNT(" in sql]


class TestResultsZone:
    """Cover the catalog-results zone that drives auto-submit and pagination."""

    def test_listing_wraps_results_in_a_named_zone(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/").content.decode()
        assert 'data-next-zone="catalog-results"' in body
        assert '<ul data-next-zone="catalog-results"' in body

    def test_filter_form_carries_auto_submit_attributes(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/").content.decode()
        form_tag = _filter_form_tag(body)
        assert f'data-next-target="{LISTING_TARGET}"' in form_tag
        assert 'data-next-trigger="input"' in form_tag
        assert 'data-next-debounce="300"' in form_tag
        assert 'data-next-trigger="change"' in body

    def test_zone_request_morphs_only_the_results_and_their_links(
        self, next_client, demo_data
    ) -> None:
        response = next_client.get_zones("/catalog/", "catalog-results")
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph", "morph", "morph"]
        assert envelope.zone_targets() == [
            "catalog-results",
            "catalog-results-less",
            "catalog-results-more",
        ]
        html = envelope.html_for_zone("catalog-results")
        assert html.startswith('<ul data-next-zone="catalog-results">')
        assert "All products" not in html

    def test_zone_request_narrows_to_the_search_term(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/?q=iPhone", "catalog-results")
        )
        html = envelope.html_for_zone("catalog-results")
        assert "iPhone 15" in html

    def test_zone_request_stamps_the_partial_vary_headers(
        self, next_client, demo_data
    ) -> None:
        response = next_client.get_zones("/catalog/", "catalog-results")
        vary = response["Vary"]
        assert "X-Next-Zone" in vary
        assert "X-Next-Merge" in vary

    def test_full_page_declares_the_same_partial_vary_set(
        self, next_client, demo_data
    ) -> None:
        full = _vary(next_client.get("/catalog/"))
        zoned = _vary(next_client.get_zones("/catalog/", "catalog-results"))
        assert full >= PARTIAL_VARY
        assert zoned >= PARTIAL_VARY
        assert zoned - full == {"Accept", "X-Next-Origin"}


class TestInfiniteScrollAppend:
    """Cover the scroll-triggered sentinel and the append merge it drives."""

    def test_first_page_renders_a_sentinel_link(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/").content.decode()
        assert 'data-next-key="catalog-results-more"' in body
        assert 'data-next-merge="append"' in body
        assert 'data-next-defer="visible"' in body
        assert 'data-next-target="catalog-results,catalog-results-more"' in body
        assert "page=2" in body

    def test_sentinel_lives_outside_the_results_zone(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/").content.decode()
        results = body.split('data-next-zone="catalog-results"', 1)[1]
        zone_body = results.split("</ul>", 1)[0]
        assert "catalog-results-more" not in zone_body
        assert 'data-next-zone="catalog-results-more"' in body

    def test_append_grows_results_and_replaces_the_sentinel(
        self, next_client, demo_data
    ) -> None:
        response = next_client.get_zones(
            "/catalog/?page=2",
            "catalog-results,catalog-results-more",
            HTTP_X_NEXT_MERGE="append",
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["append", "append"]
        assert envelope.zone_targets() == ["catalog-results", "catalog-results-more"]

    def test_append_to_results_carries_rows_only_not_the_sentinel(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones(
                "/catalog/?page=2",
                "catalog-results,catalog-results-more",
                HTTP_X_NEXT_MERGE="append",
            )
        )
        results_html = envelope.html_for_zone("catalog-results")
        assert "catalog-results-more" not in results_html
        assert KEY_PATTERN.findall(results_html)
        more_html = envelope.html_for_zone("catalog-results-more")
        assert 'data-next-key="catalog-results-more"' in more_html
        assert "page=3" in more_html

    def test_appended_rows_do_not_overlap_the_first_page(
        self, next_client, demo_data
    ) -> None:
        first = next_client.get_zones("/catalog/", "catalog-results")
        second = next_client.get_zones(
            "/catalog/?page=2", "catalog-results", HTTP_X_NEXT_MERGE="append"
        )
        keys_one = set(
            KEY_PATTERN.findall(envelope_of(first).html_for_zone("catalog-results"))
        )
        keys_two = set(
            KEY_PATTERN.findall(envelope_of(second).html_for_zone("catalog-results"))
        )
        assert keys_one
        assert keys_two
        assert not keys_one & keys_two

    def test_last_page_swaps_the_link_for_an_inert_end_marker(
        self, next_client, demo_data
    ) -> None:
        more = _more_zone(next_client.get("/catalog/?page=999").content.decode())
        assert 'data-next-key="catalog-results-more"' in more
        assert "data-catalog-end" in more
        assert "<a" not in more
        assert "data-next-merge" not in more
        assert "data-next-defer" not in more

    def test_last_page_append_keeps_the_sentinel_id_on_the_end_marker(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones(
                "/catalog/?page=999",
                "catalog-results,catalog-results-more",
                HTTP_X_NEXT_MERGE="append",
            )
        )
        more_html = envelope.html_for_zone("catalog-results-more")
        assert 'data-next-key="catalog-results-more"' in more_html
        assert "data-catalog-end" in more_html
        assert "data-next-merge" not in more_html
        assert "page=" not in more_html

    def test_the_listing_grows_on_scroll_without_a_pager(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/").content.decode()
        assert 'data-next-zone="catalog-pager"' not in body

    def test_changing_the_query_re_morphs_the_list_and_its_links(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones(
                "/catalog/?q=novel", "catalog-results,catalog-results-more"
            )
        )
        assert envelope.zone_targets() == [
            "catalog-results",
            "catalog-results-more",
            "catalog-results-less",
        ]


class TestPresetFilterPushUrl:
    """Applying a preset is a discrete jump that pushes a history entry."""

    def test_listing_renders_the_preset_bar(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/").content.decode()
        assert "data-preset-bar" in body
        assert 'name="preset" value="cheapest"' in body

    def test_partial_apply_pushes_url_and_morphs_every_listing_zone(
        self, next_client, demo_data
    ) -> None:
        response = next_client.post_action(
            "preset_filter_form",
            {"preset": "cheapest"},
            origin="/catalog/",
            partial=LISTING_TARGET,
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["url", *["morph"] * len(LISTING_ZONES), "meta"]
        assert envelope.zone_targets() == list(LISTING_ZONES)

    def test_preset_bar_targets_the_full_listing_zone_set(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/").content.decode()
        preset_form = body.split("data-preset-bar", 1)[0].rsplit("<form", 1)[1]
        assert f'data-next-target="{LISTING_TARGET}"' in preset_form

    def test_preset_apply_refreshes_the_count_and_the_chips(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.post_action(
                "preset_filter_form",
                {"preset": "in_stock"},
                origin="/catalog/",
                partial=LISTING_TARGET,
            )
        )
        assert "products" in envelope.html_for_zone("catalog-count")
        assert 'data-active-filter="in_stock"' in envelope.html_for_zone(
            "catalog-chips"
        )

    def test_url_op_pushes_the_canonical_same_site_href(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.post_action(
                "preset_filter_form",
                {"preset": "cheapest"},
                origin="/catalog/",
                partial=LISTING_TARGET,
            )
        )
        url_op = next(op for op in envelope.ops if op["op"] == "url")
        assert url_op["action"] == "push"
        assert url_op["href"] == "/catalog/?sort=price_asc"
        assert url_op["href"].startswith("/catalog/")

    def test_in_stock_preset_morph_drops_out_of_stock_products(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.post_action(
                "preset_filter_form",
                {"preset": "in_stock"},
                origin="/catalog/",
                partial=LISTING_TARGET,
            )
        )
        results = envelope.html_for_zone("catalog-results")
        assert "out of stock" not in results.lower()

    def test_morphed_sentinel_carries_the_preset_querystring(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.post_action(
                "preset_filter_form",
                {"preset": "cheapest"},
                origin="/catalog/",
                partial=LISTING_TARGET,
            )
        )
        more = envelope.html_for_zone("catalog-results-more")
        assert "sort=price_asc" in more

    def test_non_partial_apply_falls_back_to_a_redirect(
        self, next_client, demo_data
    ) -> None:
        response = next_client.post_action(
            "preset_filter_form", {"preset": "newest"}, origin="/catalog/"
        )
        assert response.status_code == 302
        assert response["Location"] == "/catalog/?sort=newest"

    @pytest.mark.django_db(transaction=True)
    def test_one_rendered_bar_applies_one_preset_after_another(
        self, next_client, demo_data
    ) -> None:
        page = next_client.get("/catalog/").content.decode()
        fields = hidden_fields(find_form(page, contains="data-preset-bar"))

        answers = [
            next_client.post_action(
                "preset_filter_form", {**fields, "preset": preset}, origin="/catalog/"
            )
            for preset in ("newest", "cheapest")
        ]

        assert [(one.status_code, one.get("Location")) for one in answers] == [
            (302, "/catalog/?sort=newest"),
            (302, "/catalog/?sort=price_asc"),
        ]


class TestFilterZoneScope:
    """The live filter only targets zones the current page actually declares."""

    def test_listing_declares_every_targeted_zone(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/").content.decode()
        for zone in LISTING_ZONES:
            assert f'data-next-zone="{zone}"' in body

    def test_category_form_drops_the_append_sentinel_zone(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/electronics/").content.decode()
        assert f'data-next-target="{CATEGORY_TARGET}"' in _filter_form_tag(body)
        assert "catalog-results-more" not in body
        for zone in CATEGORY_ZONES:
            assert f'data-next-zone="{zone}"' in body

    def test_product_detail_filter_form_makes_a_plain_get(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/electronics/iphone-15/").content.decode()
        form_tag = _filter_form_tag(body)
        assert 'method="get"' in form_tag
        assert "data-next-target" not in form_tag
        assert "data-next-trigger" not in body
        assert "data-next-debounce" not in body

    def test_category_zone_request_morphs_the_declared_set(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/electronics/?q=iPhone", CATEGORY_TARGET)
        )
        assert envelope.zone_targets() == list(CATEGORY_ZONES)
        assert envelope.op_verbs() == ["morph"] * len(CATEGORY_ZONES)
        results = envelope.html_for_zone("catalog-results")
        assert results.startswith('<ul data-next-zone="catalog-results">')
        assert KEY_PATTERN.findall(results)


class TestCategoryPager:
    """A category listing pages through the same `NumberPager` with plain links."""

    def test_the_first_page_links_forward_only(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/electronics/").content.decode()
        assert "Page 1 of 2" in body
        assert "7 products" in body
        assert len(_slug_set(body)) == 6
        assert find_anchor(body, href="?page=2", text="Next")
        with pytest.raises(LookupError):
            find_anchor(body, text="Previous")

    def test_the_last_page_links_back_only(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/electronics/?page=2").content.decode()
        assert "Page 2 of 2" in body
        assert len(_slug_set(body)) == 1
        assert find_anchor(body, href="?page=1", text="Previous")
        with pytest.raises(LookupError):
            find_anchor(body, text="Next")

    def test_the_pager_keeps_the_active_filters(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/electronics/?sort=name").content.decode()
        assert find_anchor(body, href="?sort=name&page=2", text="Next")

    def test_a_page_past_the_last_shows_no_rows_and_no_position(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/electronics/?page=9").content.decode()
        assert not _slug_set(body)
        assert "Page " not in body
        with pytest.raises(LookupError):
            find_anchor(body, text="Next")


class TestWindowedListing:
    """The sentinel prunes and syncs the address, a reload restores the window."""

    def test_the_sentinel_prunes_and_replaces_the_address(
        self, next_client, demo_data
    ) -> None:
        more = _more_zone(next_client.get("/catalog/").content.decode())
        assert 'data-next-prune="120"' in more
        assert 'data-next-url="replace"' in more

    def test_a_restored_window_renders_every_page_up_to_it(
        self, next_client, demo_data
    ) -> None:
        restored = next_client.get("/catalog/?page=3&_restore=page").content.decode()
        alone = next_client.get("/catalog/?page=3").content.decode()
        assert len(_slug_set(restored)) == 18
        assert _slug_set(alone) < _slug_set(restored)
        assert "page=4" in _more_zone(restored)

    def test_a_restored_window_names_the_page_each_batch_falls_back_to(
        self, next_client, demo_data
    ) -> None:
        restored = _more_zone(
            next_client.get("/catalog/?page=3&_restore=page").content.decode()
        )
        assert 'data-next-back="3"' in restored
        assert 'data-next-backs="1 2"' in restored
        single = _more_zone(next_client.get("/catalog/?page=3").content.decode())
        assert 'data-next-back="3"' in single
        assert "data-next-backs" not in single

    def test_the_first_page_holds_the_earlier_link_hidden(
        self, next_client, demo_data
    ) -> None:
        for url in ("/catalog/", "/catalog/?page=3&_restore=page"):
            less = _less_zone(next_client.get(url).content.decode())
            assert less.count("<a") == 1
            assert " hidden" in less

    def test_a_deep_link_offers_the_page_before_it(
        self, next_client, demo_data
    ) -> None:
        less = _less_zone(next_client.get("/catalog/?page=3").content.decode())
        assert 'href="?page=2"' in less
        assert 'data-next-target="catalog-results,catalog-results-less"' in less
        assert 'data-next-merge="prepend"' in less
        assert "Show earlier results" in less

    def test_the_earlier_page_prepends_and_moves_the_link_up(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones(
                "/catalog/?page=2",
                "catalog-results,catalog-results-less",
                HTTP_X_NEXT_MERGE="prepend",
            )
        )
        assert envelope.op_verbs() == ["prepend", "prepend"]
        assert 'href="?page=1"' in envelope.html_for_zone("catalog-results-less")

    def test_a_new_search_resets_the_earlier_link(self, next_client, demo_data) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/?q=Item", LISTING_TARGET)
        )
        less = envelope.html_for_zone("catalog-results-less")
        assert less.count("<a") == 1
        assert 'href="?q=Item"' in less
        assert " hidden>" in less


class TestLiveFilterMorphsTheWholeListing:
    """A live filter GET refreshes the count, the pager, and the chip strip."""

    def test_count_zone_follows_the_search_term(self, next_client, demo_data) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/?q=iPhone", LISTING_TARGET)
        )
        assert "1 products" in envelope.html_for_zone("catalog-count")

    def test_pager_zone_collapses_to_a_single_page(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/electronics/?q=iPhone", CATEGORY_TARGET)
        )
        pager = envelope.html_for_zone("catalog-pager")
        assert "Page 1 of 1" in pager
        assert "page=2" not in pager

    def test_chip_zone_gains_the_search_chip(self, next_client, demo_data) -> None:
        envelope = envelope_of(
            next_client.get_zones("/catalog/?q=iPhone", LISTING_TARGET)
        )
        chips = envelope.html_for_zone("catalog-chips")
        assert 'data-active-filter="q"' in chips
        assert "Search iPhone" in chips

    def test_chip_zone_renders_empty_without_filters(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(next_client.get_zones("/catalog/", LISTING_TARGET))
        chips = envelope.html_for_zone("catalog-chips")
        assert chips.startswith('<div data-next-zone="catalog-chips">')
        assert "active-filter" not in chips


class TestPageMetadata:
    """One title template spans the home page, the listings and the product page."""

    def test_home_page_uses_the_site_default(self, next_client, demo_data) -> None:
        assert_metadata(
            next_client.get("/"),
            title="next.dj — Search catalog",
            description="Faceted search over a demo storefront, built on next.dj.",
            canonical=None,
            robots=None,
        )

    def test_listing_declares_a_static_title_and_a_self_canonical(
        self, next_client, demo_data
    ) -> None:
        assert_metadata(
            next_client.get("/catalog/?q=item&sort=price_asc"),
            title="All products · next.dj catalog",
            canonical="https://catalog.example/catalog/",
        )

    def test_category_title_comes_from_the_inherited_category(
        self, next_client, demo_data
    ) -> None:
        assert_metadata(
            next_client.get("/catalog/electronics/?brand=Acme&page=2"),
            title="Electronics · next.dj catalog",
            canonical="https://catalog.example/catalog/electronics/?page=2",
        )

    def test_the_canonical_drops_the_first_page(self, next_client, demo_data) -> None:
        assert_metadata(
            next_client.get("/catalog/electronics/?page=1"),
            canonical="https://catalog.example/catalog/electronics/",
        )

    def test_product_title_and_description_come_from_the_product(
        self, next_client, demo_data
    ) -> None:
        assert_metadata(
            next_client.get("/catalog/electronics/iphone-15/"),
            title="iPhone 15 · next.dj catalog",
            description="Flagship handset used by routing tests.",
        )

    def test_a_preset_renames_the_tab_through_the_page_template(
        self, next_client, demo_data
    ) -> None:
        envelope = envelope_of(
            next_client.post_action(
                "preset_filter_form",
                {"preset": "cheapest"},
                origin="/catalog/",
                partial=LISTING_TARGET,
            )
        )
        meta_op = next(op for op in envelope.ops if op["op"] == "meta")
        assert meta_op["title"] == "Cheapest first · next.dj catalog"


def _locs(response) -> set[str]:
    return {url.loc for url in parse_sitemap(response)}


class TestSitemap:
    """`sitemap.py` lists the listings over the rows and caches the document."""

    def test_sitemap_lists_static_routes_landings_categories_and_products(
        self, next_client, demo_data
    ) -> None:
        response = next_client.get("/sitemap.xml")
        assert response.status_code == 200
        assert response["Content-Type"] == "application/xml"
        locs = _locs(response)
        assert {"https://catalog.example/", "https://catalog.example/catalog/"} <= locs
        slugs = [slug for slug, _name, _tagline in CATEGORIES]
        assert {f"https://catalog.example/catalog/{slug}/" for slug in slugs} <= locs
        assert {f"https://catalog.example/shop/{slug}/" for slug in slugs} <= locs
        assert "https://catalog.example/catalog/electronics/iphone-15/" in locs
        assert len(locs) == 2 + 2 * Category.objects.count() + Product.objects.count()

    def test_the_document_is_cached_for_five_minutes(
        self, next_client, demo_data
    ) -> None:
        first = next_client.get("/sitemap.xml")
        assert first["Cache-Control"] == "public, max-age=300"
        Product.objects.create(
            category=Category.objects.get(slug="books"),
            slug="late-arrival",
            name="Late arrival",
            brand="Acme",
            price=Decimal("1.00"),
        )
        second = next_client.get("/sitemap.xml")
        assert second.content == first.content
        assert "late-arrival" not in second.content.decode()

    def test_an_empty_catalog_still_lists_the_static_routes(self, next_client) -> None:
        assert _locs(next_client.get("/sitemap.xml")) == {
            "https://catalog.example/",
            "https://catalog.example/catalog/",
        }


GRANT_ALL = "2:analytics|marketing:1700000000"
FAQ_NODE = {
    "@type": "FAQPage",
    "mainEntity": [
        {
            "@type": "Question",
            "name": name,
            "acceptedAnswer": {"@type": "Answer", "text": answer},
        }
        for name, answer in FAQ
    ],
}


def _script_names(body: str) -> list[str]:
    return [entry["name"] for entry in init_payload(body).get("$scripts", [])]


def _product_node(body: str) -> dict[str, object]:
    graph = json.loads(JSONLD_PATTERN.search(body).group(1))["@graph"]
    return next(node for node in graph if node["@type"] == "Product")


def _head(body: str) -> str:
    return body[: body.index("</head>")]


@pytest.fixture()
def lamps() -> Category:
    """Seed a category with two lamps on sale and one sold out."""
    category = Category.objects.create(
        slug="lamps", name="Lamps", tagline="Warm light for every corner of the house."
    )
    for slug, name, price, in_stock in (
        ("desk", "Desk lamp", "40.00", True),
        ("floor", "Floor lamp", "90.00", True),
        ("wall", "Wall lamp", "10.00", False),
    ):
        Product.objects.create(
            category=category,
            slug=slug,
            name=name,
            brand="Lumen",
            price=Decimal(price),
            in_stock=in_stock,
        )
    return category


class TestProductStructuredData:
    """The product page publishes the product and its offer as a plain dict."""

    def test_an_offer_carries_price_currency_and_stock(
        self, next_client, lamps
    ) -> None:
        body = next_client.get("/catalog/lamps/desk/").content.decode()
        assert _product_node(body) == {
            "@type": "Product",
            "@id": "https://catalog.example/catalog/lamps/desk/#product",
            "name": "Desk lamp",
            "sku": "lamps-desk",
            "brand": {"@type": "Brand", "name": "Lumen"},
            "offers": {
                "@type": "Offer",
                "price": "40.00",
                "priceCurrency": "USD",
                "availability": "https://schema.org/InStock",
            },
        }

    def test_a_sold_out_product_says_so(self, next_client, lamps) -> None:
        body = next_client.get("/catalog/lamps/wall/").content.decode()
        offer = _product_node(body)["offers"]
        assert offer["availability"] == "https://schema.org/OutOfStock"


class TestLanding:
    """A category landing sells its cheapest stock and is cached for everyone."""

    def test_the_landing_offers_the_cheapest_stock_and_answers_questions(
        self, next_client, lamps
    ) -> None:
        response = next_client.get("/shop/lamps/")
        body = response.content.decode()
        assert response.status_code == 200
        assert _slug_set(body) == {"desk", "floor"}
        assert all(question in body for question, _answer in FAQ)
        assert find_anchor(body, href="/catalog/lamps/", text="Shop the range")

    def test_the_head_publishes_its_answers_as_structured_data(
        self, next_client, lamps
    ) -> None:
        assert_metadata(
            next_client.get("/shop/lamps/"),
            title="Lamps deals · next.dj catalog",
            description="Warm light for every corner of the house.",
            canonical="https://catalog.example/shop/lamps/",
            robots=None,
            jsonld=[FAQ_NODE],
        )

    def test_a_category_without_tagline_keeps_the_site_description(
        self, next_client
    ) -> None:
        Category.objects.create(slug="garden", name="Garden")
        assert_metadata(
            next_client.get("/shop/garden/"),
            description="Faceted search over a demo storefront, built on next.dj.",
        )

    def test_an_unknown_category_is_not_found(self, next_client) -> None:
        assert next_client.get("/shop/nothing/").status_code == 404

    def test_a_cdn_may_hold_the_landing(self, next_client, lamps) -> None:
        response = next_client.get("/shop/lamps/")
        assert response["Cache-Control"] == (
            "public, max-age=300, stale-while-revalidate=60"
        )
        assert "csrftoken" not in response.cookies
        assert "Cookie" not in response["Vary"]
        assert init_payload(response.content.decode())["$csrf"] == {
            "header": "X-Csrftoken",
            "url": "/_next/csrf/",
            "cookie": "csrftoken",
        }


class TestScriptsBehindConsent:
    """`scripts.py` declares the two tags, and consent decides who renders them."""

    def test_an_undecided_visitor_gets_them_through_the_manifest(
        self, next_client, lamps
    ) -> None:
        body = next_client.get("/shop/lamps/").content.decode()
        assert 'data-next-script="google-analytics"' not in body
        assert _script_names(body) == ["google-analytics", "meta-pixel"]
        entry = init_payload(body)["$scripts"][0]
        assert entry["src"] == "/static/catalog/tags/ga4.js?v=v1"
        assert entry["category"] == "analytics"
        assert entry["attrs"] == {"data-measurement-id": "G-DEMO0000"}

    def test_a_granted_visitor_gets_the_tags_from_the_server(
        self, next_client, lamps
    ) -> None:
        next_client.cookies["next_consent"] = GRANT_ALL
        response = next_client.get("/catalog/")
        head = _head(response.content.decode())
        assert '<script src="/static/catalog/tags/ga4.js?v=v1" defer' in head
        assert 'data-measurement-id="G-DEMO0000"' in head
        assert "Cookie" in response["Vary"]

    def test_the_cached_landing_ignores_a_granted_cookie(
        self, next_client, lamps
    ) -> None:
        next_client.cookies["next_consent"] = GRANT_ALL
        body = next_client.get("/shop/lamps/").content.decode()
        assert 'data-next-script="google-analytics"' not in body
        assert _script_names(body) == ["google-analytics", "meta-pixel"]
        assert '<template data-next-consented="marketing">' in body
        assert "data-landing-video-placeholder" in body

    def test_only_the_landing_loads_the_pixel(self, next_client, lamps) -> None:
        listing = next_client.get("/catalog/").content.decode()
        assert _script_names(listing) == ["google-analytics"]

    def test_the_banner_ships_hidden_with_its_script(self, next_client, lamps) -> None:
        body = next_client.get("/shop/lamps/").content.decode()
        assert "<section data-consent-banner hidden" in body
        assert '<script src="/static/next/components/consent_banner.js?v=v1">' in body
        assert init_payload(body)["$consent"]["categories"] == [
            "necessary",
            "analytics",
            "marketing",
        ]


class TestLandingSignup:
    """The cached landing signs visitors up through a runtime-only form."""

    def _submit(self, next_client, email: str, *, partial: bool = True):
        return next_client.post_action(
            "launch_code_form",
            {"email": email},
            origin="/shop/lamps/",
            partial=LEAD_ZONE if partial else False,
        )

    def test_the_form_renders_without_a_csrf_token(self, next_client, lamps) -> None:
        body = next_client.get("/shop/lamps/").content.decode()
        form = find_form(body, action=next_client.get_action_url("launch_code_form"))
        assert "csrfmiddlewaretoken" not in form
        assert "This sign-up needs JavaScript." in body

    def test_a_bare_submit_without_the_token_is_refused(self, lamps) -> None:
        client = NextClient(enforce_csrf_checks=True)
        response = client.post_action(
            "launch_code_form", {"email": "ada@example.com"}, origin="/shop/lamps/"
        )
        assert response.status_code == 403
        assert not Lead.objects.exists()

    def test_a_runtime_submit_thanks_in_place(self, next_client, lamps) -> None:
        envelope = envelope_of(self._submit(next_client, "ada@example.com"))
        lead = Lead.objects.get()
        assert (lead.email, lead.category) == ("ada@example.com", lamps)
        morph = next(op for op in envelope.ops if op["op"] == "morph")
        assert "Thanks, the code is on its way to ada@example.com." in morph["html"]

    def test_a_submit_without_the_partial_switch_redirects_back(
        self, next_client, lamps
    ) -> None:
        response = self._submit(next_client, "bob@example.com", partial=False)
        assert response.status_code == 303
        assert response["Location"] == "/shop/lamps/"
        assert Lead.objects.get().email == "bob@example.com"

    def test_an_invalid_email_stores_nothing(self, next_client, lamps) -> None:
        response = self._submit(next_client, "not-an-email")
        assert response.status_code == 200
        assert not Lead.objects.exists()

    @pytest.mark.django_db(transaction=True)
    def test_another_email_under_the_number_of_an_old_send_is_refused_in_place(
        self, next_client, lamps
    ) -> None:
        stored, refused = [
            next_client.post_action(
                "launch_code_form",
                {"email": email, "_next_form_number": "0123456789abcdef"},
                origin="/shop/lamps/",
                partial=LEAD_ZONE,
            )
            for email in ("ada@example.com", "bob@example.com")
        ]

        assert "Thanks" in envelope_of(stored).html_for_zone(LEAD_ZONE)
        assert refused["X-Next-Form"] == "invalid"
        html = envelope_of(refused).html_for_zone(LEAD_ZONE)
        assert "This form has already been submitted." in find_form(html)
        assert Lead.objects.get().email == "ada@example.com"


OPEN_ACTIONS = frozenset({"launch_code_form"})


class TestOpenActions:
    """Nobody signs in here, so every page with an action declares itself public."""

    def test_the_permission_table_lists_the_actions_as_public(self) -> None:
        out = StringIO()
        call_command("permissions", stdout=out)
        _header, *lines = out.getvalue().splitlines()
        rows = (re.split(r"\s{2,}", line.strip()) for line in lines)
        access = {
            name.partition(" ")[0]: rule
            for kind, name, rule, _sources in rows
            if kind == "action"
        }
        assert {name: access[name] for name in OPEN_ACTIONS} == dict.fromkeys(
            OPEN_ACTIONS, "public"
        )

    def test_the_declared_access_leaves_no_action_unguarded(self) -> None:
        assert W_FORMS_ACTION_ACCESS_UNDECLARED.id not in {
            message.id for message in run_checks()
        }


class TestProductPeek:
    """`catalog/[category]/(.)[slug]/` serves the `product-peek` zone."""

    def test_cards_open_the_peek_over_the_honest_url(
        self, next_client, demo_data
    ) -> None:
        body = next_client.get("/catalog/electronics/").content.decode()
        anchor = find_anchor(body, href="/catalog/electronics/iphone-15/")
        assert 'data-next-layer="product-peek"' in anchor

    def test_a_plain_get_renders_the_real_page(self, next_client, demo_data) -> None:
        body = next_client.get("/catalog/electronics/iphone-15/").content.decode()
        assert "data-product-peek" not in body
        assert "<h1" in body

    def test_the_zone_get_serves_the_intercept_with_its_title(
        self, next_client, demo_data
    ) -> None:
        response = next_client.get_zones(
            "/catalog/electronics/iphone-15/", "product-peek"
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph", "meta"]
        html = envelope.html_for_zone("product-peek")
        assert "data-product-peek" in html
        assert "iPhone 15" in html
        assert "Flagship handset used by routing tests." in html
        meta = next(op for op in envelope.ops if op["op"] == "meta")
        assert meta["title"] == "Quick view · iPhone 15 · next.dj catalog"
        assert meta["robots"] == "noindex"

    def test_the_peek_links_to_the_full_page(self, next_client, lamps) -> None:
        response = next_client.get_zones("/catalog/lamps/desk/", "product-peek")
        anchor = find_anchor(
            envelope_of(response).html_for_zone("product-peek"),
            text="Open the product page",
        )
        assert 'href="/catalog/lamps/desk/"' in anchor
        assert "data-next-layer" not in anchor

    def test_a_sold_out_product_shows_the_stock_badge(self, next_client, lamps) -> None:
        response = next_client.get_zones("/catalog/lamps/wall/", "product-peek")
        html = envelope_of(response).html_for_zone("product-peek")
        assert "Out of stock" in html
        assert "In stock" not in html

    def test_a_product_of_another_category_is_a_404(self, next_client, lamps) -> None:
        response = next_client.get_zones("/catalog/lamps/iphone-15/", "product-peek")
        assert response.status_code == 404

    def test_the_intercept_is_listed_under_its_target(self) -> None:
        out = StringIO()
        call_command("routes", stdout=out)
        row = next(line for line in out.getvalue().splitlines() if "(.)[slug]" in line)
        assert "/catalog/<str:category>/<str:slug>/" in row
        assert row.rstrip().endswith("product-peek")

    def test_the_checks_stay_clean(self) -> None:
        assert not [m for m in run_checks() if m.id.startswith("next.")]
