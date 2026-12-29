from __future__ import annotations

import io
import re
from dataclasses import dataclass
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from config.hosts import GO_HOST
from django.core.cache import cache
from django.core.checks import run_checks
from django.core.management import call_command
from django.db import OperationalError, connection
from shortener.cache import CLICK_PREFIX, increment_clicks, pending_clicks
from shortener.models import Link, LinkQuerySet

from next.forms.codes import W_FORMS_ACTION_ACCESS_UNDECLARED
from next.partial import Patches
from next.testing import (
    NextClient,
    assert_metadata,
    envelope_of,
    find_anchor,
    find_form,
    hidden_fields,
)


if TYPE_CHECKING:
    from django.http import HttpResponse


pytestmark = pytest.mark.django_db


@dataclass(frozen=True, slots=True)
class SubnavCase:
    """One admin subnav row (visited page, highlighted anchor, dim anchor)."""

    id: str
    path: str
    active_href: str
    active_text: str
    inactive_href: str
    inactive_text: str


CURRENT_PAGE = 'aria-current="page"'
ANCESTOR = 'data-next-current="ancestor"'

SUBNAV_CASES: tuple[SubnavCase, ...] = (
    SubnavCase("on-index", "/admin/", "/admin/", "Links", "/admin/stats/", "Stats"),
    SubnavCase(
        "on-stats", "/admin/stats/", "/admin/stats/", "Stats", "/admin/", "Links"
    ),
)


PEEK_HOST = {"X-Next-Origin": "/admin/"}

FINISHED = "This form has already been submitted."

STAT_VALUE_RE = r"{label}</p>\s*<p[^>]*>\s*([^<\s]+)\s*</p>"


def _stat_value(html: str, label: str) -> str:
    """Return the number a stat tile shows under `label`."""
    match = re.search(STAT_VALUE_RE.format(label=re.escape(label)), html)
    assert match is not None, f"no stat tile labelled {label!r}"
    return match.group(1)


class TestShorten:
    """Submitting the form creates a Link and redirects home."""

    def test_post_creates_link_and_redirects(self, next_client) -> None:
        response = next_client.post_action(
            "create_link_form", {"url": "https://example.com/a"}, origin="/"
        )
        assert response.status_code == 302
        assert response["Location"] == "/"
        assert Link.objects.count() == 1

    @pytest.mark.django_db(transaction=True)
    def test_success_message_flashes_on_home(self, next_client) -> None:
        response = next_client.post_action(
            "create_link_form",
            {"url": "https://example.com/a"},
            follow=True,
            origin="/",
        )
        body = response.content.decode()
        assert "Short link created for https://example.com/a." in body

    def test_invalid_url_renders_form_with_errors(self, next_client) -> None:
        response = next_client.post_action(
            "create_link_form", {"url": "not-a-url"}, origin="/"
        )
        assert response.status_code == 200
        assert b"Enter a valid URL" in response.content
        assert Link.objects.count() == 0


@pytest.mark.django_db(transaction=True)
class TestSecondPress:
    """One rendered page shortens once, whatever the visitor presses again."""

    @staticmethod
    def _press(next_client, page: str, url: str) -> HttpResponse:
        data = {**hidden_fields(find_form(page)), "url": url}
        return next_client.post_action("create_link_form", data, origin="/")

    def test_the_same_link_is_created_once(self, next_client) -> None:
        page = next_client.get("/").content.decode()
        answers = [
            self._press(next_client, page, "https://example.com/a") for _ in range(2)
        ]
        assert [(one.status_code, one["Location"]) for one in answers] == [
            (302, "/"),
            (302, "/"),
        ]
        assert Link.objects.count() == 1

    def test_another_address_from_an_old_page_is_asked_for_again(
        self, next_client
    ) -> None:
        old = next_client.get("/").content.decode()
        self._press(next_client, old, "https://example.com/a")

        refused = self._press(next_client, old, "https://example.com/b")
        shown = refused.content.decode()
        assert refused.status_code == 200
        assert FINISHED in shown
        assert 'value="https://example.com/b"' in shown
        assert Link.objects.count() == 1

        accepted = self._press(next_client, shown, "https://example.com/b")
        assert (accepted.status_code, accepted["Location"]) == (302, "/")
        assert Link.objects.count() == 2


class TestSlugRedirect:
    """Visiting /s/<slug>/ redirects to the original URL and bumps the counter."""

    def test_slug_redirects_and_counts_click(self, next_client, make_link) -> None:
        make_link("abc123", url="https://example.com/real")
        response = next_client.get("/s/abc123/")
        assert response.status_code == 302
        assert response["Location"] == "https://example.com/real"
        assert cache.get(f"{CLICK_PREFIX}abc123") == 1

    def test_missing_slug_returns_404(self, next_client) -> None:
        response = next_client.get("/s/missing/")
        assert response.status_code == 404


@pytest.fixture()
def go_client() -> NextClient:
    return NextClient(headers={"host": GO_HOST})


class TestGoHost:
    """The host of the short links answers from its own URLconf and pages."""

    def test_the_root_slug_redirects_and_counts_a_click(
        self, go_client, make_link
    ) -> None:
        make_link("abc123", url="https://example.com/real")
        response = go_client.get("/abc123/")
        assert response.status_code == 302
        assert response["Location"] == "https://example.com/real"
        assert pending_clicks() == {"abc123": 1}

    @pytest.mark.parametrize(
        "path", ["/admin/", "/admin/stats/", "/admin/links/abc123/", "/s/abc123/"]
    )
    def test_the_pages_of_the_shortener_stay_on_their_host(
        self, go_client, make_link, path
    ) -> None:
        make_link("abc123")
        assert go_client.get(path).status_code == 404

    @pytest.mark.parametrize("path", ["/abc123/", "/preview/abc123/"])
    def test_its_pages_stay_off_the_shortener(
        self, next_client, make_link, path
    ) -> None:
        make_link("abc123")
        assert next_client.get(path).status_code == 404

    def test_the_shared_layout_links_the_pages_of_this_host(self) -> None:
        client = NextClient(headers={"host": f"{GO_HOST}:8000"})
        body = client.get("/").content.decode()
        nav = body.split('<nav aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        assert CURRENT_PAGE in find_anchor(nav, href="/", text="Look up a link")
        assert "/admin/" not in nav
        assert find_anchor(body, href="http://localhost:8000/", text="Shorten a URL")

    def test_the_form_opens_the_preview(self, go_client, make_link) -> None:
        make_link("abc123")
        response = go_client.post_action(
            "preview_link_form", {"slug": "abc123"}, origin="/"
        )
        assert response.status_code == 302
        assert response["Location"] == "/preview/abc123/"

    def test_an_unknown_slug_stays_on_the_form(self, go_client) -> None:
        response = go_client.post_action(
            "preview_link_form", {"slug": "ghost"}, origin="/"
        )
        assert response.status_code == 200
        assert b"No short link has this slug." in response.content

    @pytest.mark.django_db(transaction=True)
    def test_one_rendered_form_looks_up_as_many_slugs_as_asked(
        self, go_client, make_link
    ) -> None:
        slugs = ["abc123", "def456", "abc123"]
        for slug in sorted(set(slugs)):
            make_link(slug)
        fields = hidden_fields(find_form(go_client.get("/").content.decode()))

        answers = [
            go_client.post_action(
                "preview_link_form", {**fields, "slug": slug}, origin="/"
            )
            for slug in slugs
        ]

        assert [(one.status_code, one.get("Location")) for one in answers] == [
            (302, f"/preview/{slug}/") for slug in slugs
        ]

    def test_the_preview_shows_the_destination_and_counts_nothing(
        self, go_client, make_link
    ) -> None:
        make_link("abc123", url="https://example.com/real")
        response = go_client.get("/preview/abc123/")
        body = response.content.decode()
        assert "https://example.com/real" in body
        assert 'href="/abc123/"' in find_anchor(body, text="Continue to the site")
        assert pending_clicks() == {}
        assert_metadata(
            response, title="Preview · abc123 · next.dj shortener", robots="noindex"
        )

    @pytest.mark.parametrize(
        ("host", "action", "origin"),
        [
            pytest.param("testserver", "preview_link_form", "/", id="go-on-shortener"),
            pytest.param(GO_HOST, "delete_link", "/", id="shortener-on-go"),
        ],
    )
    def test_an_action_of_the_other_host_is_refused(
        self, make_link, host, action, origin
    ) -> None:
        make_link("abc123")
        client = NextClient(headers={"host": host})
        response = client.post_action(action, {"slug": "abc123"}, origin=origin)
        assert response.status_code == 403
        assert Link.objects.filter(slug="abc123").exists()

    def test_the_link_page_names_the_short_address(
        self, next_client, make_link
    ) -> None:
        make_link("abc123")
        body = next_client.get("/admin/links/abc123/").content.decode()
        assert 'href="http://go.localhost/abc123/"' in body

    @pytest.mark.parametrize(
        ("host", "origin"),
        [
            pytest.param("testserver", "https://short.example/", id="shortener"),
            pytest.param(GO_HOST, "https://go.short.example/", id="go"),
        ],
    )
    def test_the_canonical_link_names_the_host(self, host, origin) -> None:
        response = NextClient(headers={"host": host}).get("/")
        assert_metadata(response, canonical=origin)

    def test_the_route_table_names_the_urlconf_of_each_page(self) -> None:
        out = StringIO()
        call_command("routes", stdout=out)
        rows = [line.split() for line in out.getvalue().splitlines()]
        homes = {row[0]: row[2] for row in rows if row[1] == "/"}
        assert homes == {"config.urls": "shortener:page_", "config.go_urls": "go:page_"}

    def test_the_checks_are_silent(self) -> None:
        assert [
            message.id for message in run_checks() if "URLconf" in message.msg
        ] == []


class TestAdminLinkDetail:
    """The admin link detail page uses DLink to resolve by slug."""

    def test_detail_renders_link_via_dlink_provider(
        self, next_client, make_link
    ) -> None:
        make_link("detailed", url="https://example.com/d", clicks=12)
        response = next_client.get("/admin/links/detailed/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "detailed" in body
        assert "https://example.com/d" in body
        assert f"{CLICK_PREFIX}detailed" in body
        assert "12 clicks" in body

    def test_detail_unknown_slug_returns_404(self, next_client) -> None:
        response = next_client.get("/admin/links/ghost/")
        assert response.status_code == 404


class TestFlushClicks:
    """The management command persists cached counters."""

    def test_flush_transfers_pending_clicks_to_db(
        self, make_link, django_capture_on_commit_callbacks
    ) -> None:
        make_link("abc123")
        make_link("def456")
        increment_clicks("abc123")
        increment_clicks("abc123")
        increment_clicks("def456")

        buf = io.StringIO()
        with django_capture_on_commit_callbacks(execute=True):
            call_command("flush_clicks", stdout=buf)

        assert "flushed 3 clicks" in buf.getvalue()
        assert Link.objects.get(slug="abc123").clicks == 2
        assert Link.objects.get(slug="def456").clicks == 1
        assert pending_clicks() == {}


class TestActiveNav:
    """The router marks the links of each nav, which `nav_link` styles from the marks."""

    @pytest.mark.parametrize("case", SUBNAV_CASES, ids=lambda case: case.id)
    def test_admin_subnav_marks_the_visited_section(
        self, next_client, case: SubnavCase
    ) -> None:
        body = next_client.get(case.path).content.decode()
        active = find_anchor(body, href=case.active_href, text=case.active_text)
        inactive = find_anchor(body, href=case.inactive_href, text=case.inactive_text)
        assert CURRENT_PAGE in active
        assert CURRENT_PAGE not in inactive

    def test_root_admin_link_marks_an_ancestor_on_the_detail_page(
        self, next_client, make_link
    ) -> None:
        make_link("deep")
        body = next_client.get("/admin/links/deep/").content.decode()
        anchor = find_anchor(body, href="/admin/", text="admin")
        assert ANCESTOR in anchor
        assert CURRENT_PAGE not in anchor

    def test_root_admin_link_is_unmarked_on_home(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        anchor = find_anchor(body, href="/admin/", text="admin")
        assert "data-next-current" not in anchor

    def test_the_header_links_sit_in_the_main_nav(self, next_client) -> None:
        body = next_client.get("/").content.decode()
        nav = body.split('<nav aria-label="Main"', 1)[1].split("</nav>", 1)[0]
        assert 'href="/admin/"' in nav


class TestAdminSurface:
    """The nested admin layout renders the subnav and the link_card component."""

    def test_admin_shows_recent_links_and_nested_toolbar(
        self, next_client, make_link
    ) -> None:
        make_link("xyz789", clicks=7)
        response = next_client.get("/admin/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Admin panel" in body
        assert "data-next-link-card" in body
        assert "/s/xyz789/" in body
        assert "7 clicks" in body

    def test_admin_stats_shows_totals(self, next_client, make_link) -> None:
        make_link("one", clicks=3)
        make_link("two", clicks=4)
        response = next_client.get("/admin/stats/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Admin panel" in body
        assert _stat_value(body, "Total clicks") == "7"

    def test_admin_link_detail_inherits_nested_layout(
        self, next_client, make_link
    ) -> None:
        make_link("nested", clicks=2)
        response = next_client.get("/admin/links/nested/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "Admin panel" in body
        assert "Back to links" in body
        assert "Persisted clicks" in body

    def test_home_renders_root_layout_and_link_card(
        self, next_client, make_link
    ) -> None:
        make_link("home1")
        response = next_client.get("/")
        assert response.status_code == 200
        body = response.content.decode()
        assert "next.dj shortener" in body
        assert "data-next-link-card" in body
        assert "/s/home1/" in body


class TestLinkEdit:
    """The edit form lives on the link page and its quick look, bound by the URL."""

    def test_the_list_carries_no_edit_form(self, next_client, make_link) -> None:
        make_link("alpha")
        body = next_client.get("/admin/").content.decode()
        assert 'data-next-key="alpha"' in body
        assert next_client.get_action_url("edit_link_form") not in body

    def test_the_detail_page_renders_the_bound_destination(
        self, next_client, make_link
    ) -> None:
        alpha = make_link("alpha")
        body = next_client.get("/admin/links/alpha/").content.decode()
        form = find_form(body, action=next_client.get_action_url("edit_link_form"))
        assert f'value="{alpha.url}"' in form

    def test_edit_saves_the_link_the_url_names(self, next_client, make_link) -> None:
        alpha = make_link("alpha")
        make_link("bravo")
        response = next_client.post_action(
            "edit_link_form",
            {"url": "https://example.com/updated"},
            origin="/admin/links/bravo/",
        )
        assert response.status_code == 302
        assert response["Location"] == "/admin/links/bravo/"
        assert Link.objects.get(slug="bravo").url == "https://example.com/updated"
        assert Link.objects.get(slug="alpha").url == alpha.url

    def test_an_invalid_edit_keeps_the_link(self, next_client, make_link) -> None:
        alpha = make_link("alpha")
        response = next_client.post_action(
            "edit_link_form", {"url": "not-a-url"}, origin="/admin/links/alpha/"
        )
        assert response.status_code == 200
        assert b"Enter a valid URL" in response.content
        assert Link.objects.get(slug="alpha").url == alpha.url

    @pytest.mark.django_db(transaction=True)
    def test_a_refused_repeat_says_why_beside_the_form(
        self, next_client, make_link
    ) -> None:
        make_link("alpha")
        origin = "/admin/links/alpha/"
        action = next_client.get_action_url("edit_link_form")
        old = find_form(next_client.get(origin).content.decode(), action=action)

        saved, refused = [
            next_client.post_action(
                "edit_link_form",
                {**hidden_fields(old), "url": f"https://example.com/{name}"},
                origin=origin,
            )
            for name in ("first", "second")
        ]

        assert saved.status_code == 302
        assert refused.status_code == 200
        shown = find_form(refused.content.decode(), action=action)
        assert FINISHED in shown
        assert 'value="https://example.com/second"' in shown
        assert Link.objects.get(slug="alpha").url == "https://example.com/first"

    @pytest.mark.parametrize(
        "origin",
        ["/admin/links/nope/", "/admin/", "/"],
        ids=["unknown", "list", "home"],
    )
    def test_an_origin_that_names_no_link_creates_nothing(
        self, next_client, make_link, origin
    ) -> None:
        make_link("alpha")
        for _ in range(2):
            response = next_client.post_action(
                "edit_link_form",
                {"slug": "nope", "url": "https://example.com/x"},
                origin=origin,
            )
            assert response.status_code == 404
        assert list(Link.objects.values_list("slug", flat=True)) == ["alpha"]


class TestDeleteRemovesRow:
    """Deleting an admin link patches its keyed row out of the list."""

    def test_partial_delete_removes_the_addressed_row(
        self, next_client, make_link
    ) -> None:
        make_link("alpha")
        make_link("bravo")
        response = next_client.post_action(
            "delete_link", {"slug": "bravo"}, origin="/admin/", partial=True
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["remove"]
        assert envelope.targets() == [{"css": 'li[data-next-key="bravo"]'}]
        assert not Link.objects.filter(slug="bravo").exists()
        assert Link.objects.filter(slug="alpha").exists()

    def test_no_runtime_delete_redirects_to_admin(self, next_client, make_link) -> None:
        make_link("alpha")
        response = next_client.post_action(
            "delete_link", {"slug": "alpha"}, origin="/admin/"
        )
        assert response.status_code == 303
        assert response["Location"] == "/admin/"
        assert not Link.objects.filter(slug="alpha").exists()

    def test_delete_unknown_slug_returns_404(self, next_client) -> None:
        response = next_client.post_action(
            "delete_link", {"slug": "ghost"}, origin="/admin/", partial=True
        )
        assert response.status_code == 404


class TestLatestLinksZoneOwnsItsCondition:
    """The zone body picks the list or the empty state on a standalone render."""

    def test_zone_render_shows_the_empty_state_without_links(self, next_client) -> None:
        envelope = envelope_of(next_client.get_zones("/", "latest-links"))
        assert envelope.zone_targets() == ["latest-links"]
        assert "No links yet" in envelope.html_for_zone("latest-links")

    def test_zone_render_lists_rows_once_links_exist(
        self, next_client, make_link
    ) -> None:
        make_link("alpha")
        envelope = envelope_of(next_client.get_zones("/", "latest-links"))
        html = envelope.html_for_zone("latest-links")
        assert 'data-next-key="alpha"' in html
        assert "No links yet" not in html


class TestCreatePrependsRow:
    """Creating a link prepends its keyed row to the latest-links list."""

    def test_partial_create_prepends_a_keyed_row(self, next_client) -> None:
        response = next_client.post_action(
            "create_link_form",
            {"url": "https://example.com/new"},
            origin="/",
            partial=True,
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["prepend"]
        op = envelope.ops[0]
        assert op["target"] == {"zone": "latest-links"}
        assert op["dedupe"] == "key"
        link = Link.objects.get(url="https://example.com/new")
        assert f'data-next-key="{link.slug}"' in op["html"]
        assert "data-next-link-card" in op["html"]

    def test_no_runtime_create_redirects_home(self, next_client) -> None:
        response = next_client.post_action(
            "create_link_form", {"url": "https://example.com/a"}, origin="/"
        )
        assert response.status_code == 302
        assert response["Location"] == "/"
        assert Link.objects.filter(url="https://example.com/a").exists()


class TestResetClicksMorphsForeignBadge:
    """Resetting clicks from the detail page morphs the home badge zone OOB."""

    def test_partial_reset_morphs_the_home_links_badge_zone(
        self, next_client, make_link
    ) -> None:
        link = make_link("hot")
        make_link("cold")
        increment_clicks("hot")
        increment_clicks("cold")
        response = next_client.post_action(
            "reset_clicks", {}, origin=f"/admin/links/{link.slug}/", partial=True
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.zone_targets() == ["links-badge"]
        assert cache.get(f"{CLICK_PREFIX}hot") is None
        assert "1 pending clicks" in envelope.html_for_zone("links-badge")

    def test_no_runtime_reset_redirects_to_detail(self, next_client, make_link) -> None:
        link = make_link("hot")
        increment_clicks("hot")
        response = next_client.post_action(
            "reset_clicks", {}, origin=f"/admin/links/{link.slug}/"
        )
        assert response.status_code == 303
        assert response["Location"] == f"/admin/links/{link.slug}/"
        assert cache.get(f"{CLICK_PREFIX}hot") is None

    def test_a_reset_that_fails_keeps_the_clicks(
        self, next_client, make_link, monkeypatch
    ) -> None:
        def explode(self, zone, page):
            raise OperationalError

        link = make_link("hot")
        increment_clicks("hot", by=2)
        monkeypatch.setattr(Patches, "morph_foreign_zone", explode)
        with pytest.raises(OperationalError):
            next_client.post_action(
                "reset_clicks", {}, origin=f"/admin/links/{link.slug}/"
            )
        assert pending_clicks() == {"hot": 2}


class TestCompressionOptOut:
    """The link page keeps its CSRF token beside a slug the visitor picks."""

    def test_the_link_page_is_sent_plain(self, next_client, make_link) -> None:
        make_link("peeked")
        response = next_client.get(
            "/admin/links/peeked/", headers={"Accept-Encoding": "gzip"}
        )
        assert response.status_code == 200
        assert "Content-Encoding" not in response.headers

    def test_the_quick_look_with_its_form_is_sent_plain(
        self, next_client, make_link
    ) -> None:
        make_link("peeked")
        response = next_client.get_zones(
            "/admin/links/peeked/", "link-peek", headers={"Accept-Encoding": "gzip"}
        )
        assert response.status_code == 200
        assert "csrfmiddlewaretoken" in envelope_of(response).html_for_zone("link-peek")
        assert "Content-Encoding" not in response.headers

    def test_a_page_without_the_declaration_is_compressed(self, next_client) -> None:
        response = next_client.get("/admin/", headers={"Accept-Encoding": "gzip"})
        assert response.headers["Content-Encoding"] == "gzip"


class TestLinkPeek:
    """`admin/(.)links/[slug]/` serves the `link-peek` zone."""

    def test_the_admin_list_opens_the_peek_over_the_honest_url(
        self, next_client, make_link
    ) -> None:
        make_link("peeked")
        body = next_client.get("/admin/").content.decode()
        anchor = find_anchor(body, href="/admin/links/peeked/")
        assert 'data-next-layer="link-peek"' in anchor

    def test_a_plain_get_renders_the_real_page(self, next_client, make_link) -> None:
        make_link("peeked")
        body = next_client.get("/admin/links/peeked/").content.decode()
        assert "data-link-peek" not in body
        assert "Reset cached clicks" in body

    def test_the_zone_get_serves_the_intercept_with_its_title(
        self, next_client, make_link
    ) -> None:
        make_link("peeked", url="https://example.com/p", clicks=7)
        increment_clicks("peeked")
        increment_clicks("peeked")
        response = next_client.get_zones("/admin/links/peeked/", "link-peek")
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph", "meta"]
        html = envelope.html_for_zone("link-peek")
        assert "data-link-peek" in html
        assert "https://example.com/p" in html
        assert _stat_value(html, "Persisted clicks") == "7"
        assert _stat_value(html, "Pending clicks") == "2"
        assert "Reset cached clicks" not in html
        meta = next(op for op in envelope.ops if op["op"] == "meta")
        assert meta["title"] == "Quick look · peeked · next.dj shortener"

    def test_the_peek_links_to_the_full_page(self, next_client, make_link) -> None:
        make_link("peeked")
        response = next_client.get_zones("/admin/links/peeked/", "link-peek")
        anchor = find_anchor(
            envelope_of(response).html_for_zone("link-peek"), text="Open the link page"
        )
        assert 'href="/admin/links/peeked/"' in anchor
        assert "data-next-layer" not in anchor

    def test_an_unknown_slug_is_a_404(self, next_client) -> None:
        response = next_client.get_zones("/admin/links/ghost/", "link-peek")
        assert response.status_code == 404

    def test_the_peek_renders_the_edit_form_of_its_target(
        self, next_client, make_link
    ) -> None:
        make_link("peeked", url="https://example.com/p")
        response = next_client.get_zones("/admin/links/peeked/", "link-peek")
        html = envelope_of(response).html_for_zone("link-peek")
        form = find_form(html, action=next_client.get_action_url("edit_link_form"))
        assert 'data-next-target="link-peek"' in form
        assert 'value="https://example.com/p"' in form

    @pytest.mark.django_db(transaction=True)
    def test_a_save_from_the_peek_returns_to_the_list_under_it(
        self, next_client, make_link
    ) -> None:
        make_link("peeked", url="https://example.com/p")
        make_link("other", url="https://example.com/o")
        response = next_client.post_action(
            "edit_link_form",
            {"url": "https://example.com/moved"},
            origin="/admin/links/peeked/",
            partial="link-peek",
            headers=PEEK_HOST,
        )
        assert response.status_code == 200
        assert [(op["op"], op["href"]) for op in envelope_of(response).ops] == [
            ("visit", "/admin/")
        ]
        assert Link.objects.get(slug="peeked").url == "https://example.com/moved"
        assert Link.objects.get(slug="other").url == "https://example.com/o"
        body = next_client.get("/admin/").content.decode()
        assert "Destination updated." in body
        assert "https://example.com/moved" in body

    def test_an_invalid_save_morphs_the_error_into_the_peek(
        self, next_client, make_link
    ) -> None:
        make_link("peeked", url="https://example.com/p")
        response = next_client.post_action(
            "edit_link_form",
            {"url": "not-a-url"},
            origin="/admin/links/peeked/",
            partial="link-peek",
            headers=PEEK_HOST,
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.zone_targets() == ["link-peek"]
        html = envelope.html_for_zone("link-peek")
        assert "data-link-peek" in html
        assert "Enter a valid URL" in html
        assert Link.objects.get(slug="peeked").url == "https://example.com/p"

    @pytest.mark.django_db(transaction=True)
    def test_a_refused_repeat_says_why_inside_the_peek(
        self, next_client, make_link
    ) -> None:
        make_link("peeked")
        origin = "/admin/links/peeked/"
        action = next_client.get_action_url("edit_link_form")
        peek = envelope_of(next_client.get_zones(origin, "link-peek"))
        old = find_form(peek.html_for_zone("link-peek"), action=action)

        _saved, refused = [
            next_client.post_action(
                "edit_link_form",
                {**hidden_fields(old), "url": f"https://example.com/{name}"},
                origin=origin,
                partial="link-peek",
                headers=PEEK_HOST,
            )
            for name in ("first", "second")
        ]

        assert refused["X-Next-Form"] == "invalid"
        html = envelope_of(refused).html_for_zone("link-peek")
        assert FINISHED in find_form(html, action=action)
        assert Link.objects.get(slug="peeked").url == "https://example.com/first"

    def test_the_intercept_is_listed_as_public_under_its_target(self) -> None:
        out = StringIO()
        call_command("routes", stdout=out)
        row = next(line for line in out.getvalue().splitlines() if "(.)links" in line)
        assert "/admin/links/<str:slug>/" in row
        assert "public" in row
        assert row.rstrip().endswith("link-peek")


class TestPageMetadata:
    """The admin subtree inherits `noindex` from its root `page.py`."""

    def test_home_uses_the_site_default_and_stays_indexable(self, next_client) -> None:
        assert_metadata(
            next_client.get("/"), title="next.dj — URL shortener", robots=None
        )

    @pytest.mark.parametrize(
        ("path", "title"),
        [("/admin/", "Admin panel"), ("/admin/stats/", "Stats")],
        ids=["index", "stats"],
    )
    def test_admin_pages_carry_their_title_and_noindex(
        self, next_client, path: str, title: str
    ) -> None:
        assert_metadata(
            next_client.get(path),
            title=f"{title} · next.dj shortener",
            robots="noindex",
        )

    def test_link_detail_is_titled_after_the_slug(self, next_client, make_link) -> None:
        make_link("titled", url="https://example.com/t")
        assert_metadata(
            next_client.get("/admin/links/titled/"),
            title="titled · next.dj shortener",
            robots="noindex",
        )


class TestRobots:
    """`config/robots.py` fences the redirects, no sitemap."""

    @pytest.mark.parametrize(
        ("host", "fenced"),
        [("testserver", "/s/"), (GO_HOST, "/")],
        ids=["shortener", "go"],
    )
    def test_robots_fences_the_redirects_of_its_host(self, host, fenced) -> None:
        response = NextClient(headers={"host": host}).get("/robots.txt")
        assert response.status_code == 200
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        assert response.content.decode().splitlines() == [
            "User-agent: *",
            f"Disallow: {fenced}",
        ]

    def test_without_a_sitemap_module_the_route_does_not_exist(
        self, next_client
    ) -> None:
        assert next_client.get("/sitemap.xml").status_code == 404


OPEN_ACTIONS = frozenset(
    {
        "create_link_form",
        "edit_link_form",
        "delete_link",
        "preview_link_form",
        "reset_clicks",
    }
)


class TestOpenActions:
    """Nobody signs in here, so every page with an action declares itself public."""

    def test_the_permission_table_lists_the_actions_as_public(self) -> None:
        out = StringIO()
        call_command("permissions", stdout=out)
        _header, *lines = out.getvalue().splitlines()
        rows = (re.split(r"\s{2,}", line.strip()) for line in lines)
        access = {
            name.partition(" ")[0]: rule
            for _urlconf, kind, name, rule, _sources in rows
            if kind == "action"
        }
        assert {name: access[name] for name in OPEN_ACTIONS} == dict.fromkeys(
            OPEN_ACTIONS, "public"
        )

    def test_the_declared_access_leaves_no_action_unguarded(self) -> None:
        assert W_FORMS_ACTION_ACCESS_UNDECLARED.id not in {
            message.id for message in run_checks()
        }


def _statements_in_transaction(run) -> list[tuple[str, bool]]:
    seen: list[tuple[str, bool]] = []

    def probe(execute, sql, params, many, context):
        result = execute(sql, params, many, context)
        seen.append((sql, connection.in_atomic_block))
        return result

    with connection.execute_wrapper(probe):
        run()
    return seen


@pytest.mark.django_db(transaction=True)
class TestViewTransactions:
    """The stats page opens its transaction at the first write, the redirect opens none."""

    def test_stats_read_runs_in_autocommit(self, next_client, make_link) -> None:
        make_link(clicks=3)

        seen = _statements_in_transaction(lambda: next_client.get("/admin/stats/"))

        assert seen
        assert not any(in_atomic for _, in_atomic in seen)

    def test_stats_sync_opens_the_transaction_before_the_first_write(
        self, next_client, make_link
    ) -> None:
        make_link(slug="hot")
        increment_clicks("hot")

        seen = _statements_in_transaction(
            lambda: next_client.get("/admin/stats/?sync=1")
        )

        assert not seen[0][1]
        updates = [in_atomic for sql, in_atomic in seen if sql.startswith("UPDATE")]
        assert updates
        assert all(updates)
        assert Link.objects.get(slug="hot").clicks == 1

    def test_failure_after_the_first_write_rolls_it_back(
        self, next_client, make_link, monkeypatch
    ) -> None:
        make_link(slug="hot")
        increment_clicks("hot")

        def explode(*args: object, **kwargs: object) -> None:
            raise RuntimeError

        monkeypatch.setattr(LinkQuerySet, "aggregate", explode)
        next_client.raise_request_exception = False

        response = next_client.get("/admin/stats/?sync=1")

        assert response.status_code == 500
        assert Link.objects.get(slug="hot").clicks == 0
        assert pending_clicks() == {"hot": 1}

    def test_redirect_view_skips_the_request_transaction(
        self, next_client, make_link
    ) -> None:
        make_link(slug="go")

        seen = _statements_in_transaction(lambda: next_client.get("/s/go/"))

        assert seen
        assert not any(in_atomic for _, in_atomic in seen)

    def test_pages_without_a_declaration_follow_atomic_requests(
        self, next_client, make_link
    ) -> None:
        make_link()

        seen = _statements_in_transaction(lambda: next_client.get("/admin/"))

        assert seen
        assert all(in_atomic for sql, in_atomic in seen if sql != "BEGIN")
