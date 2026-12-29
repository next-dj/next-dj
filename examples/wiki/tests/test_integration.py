from __future__ import annotations

import re
from io import StringIO
from typing import TYPE_CHECKING

import pytest
from django.core.checks import run_checks
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.text import Truncator
from wiki.models import Article

from next.forms.codes import W_FORMS_ACTION_ACCESS_UNDECLARED
from next.testing import (
    NextClient,
    assert_metadata,
    envelope_of,
    find_anchor,
    find_form,
    hidden_fields,
    parse_sitemap,
)


if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpResponse


pytestmark = pytest.mark.django_db


def _origin_field(html: str) -> str:
    match = re.search(r'name="_next_form_origin" value="([^"]+)"', html)
    assert match, "Page did not render the hidden _next_form_origin field."
    return match.group(1)


def _preview_pane(html: str) -> str:
    match = re.search(
        r'<div data-markdown-preview.*?<div class="markdown-body[^"]*">(.*?)</div>',
        html,
        re.DOTALL,
    )
    assert match, "Page did not render a markdown preview pane."
    return match.group(1)


@pytest.fixture()
def make_article() -> Callable[..., Article]:
    """Return a factory building articles with a slug-derived title."""

    def _make(
        slug: str, *, title: str | None = None, body_md: str = "", locked: bool = False
    ) -> Article:
        return Article.objects.create(
            slug=slug,
            title=title or slug.replace("-", " ").capitalize(),
            body_md=body_md,
            locked=locked,
        )

    return _make


@pytest.fixture()
def routing_doc(make_article: Callable[..., Article]) -> Article:
    """Seed an article whose body matches the routing query for searches."""
    return make_article(
        "routing-internals",
        title="Routing internals",
        body_md="# Routing internals\n\nDeep dive on the URL pipeline.",
    )


@pytest.fixture()
def lifecycle_doc(make_article: Callable[..., Article]) -> Article:
    """Seed an unrelated article so listings have at least two rows."""
    return make_article(
        "lifecycle",
        title="Request lifecycle",
        body_md="Discusses every middleware stage.",
    )


@pytest.fixture()
def submit_from_page(next_client: NextClient) -> Callable[..., HttpResponse]:
    """Post an action carrying the origin the given page rendered."""

    def _submit(action: str, *, page: str, data: dict[str, str]) -> HttpResponse:
        rendered = next_client.get(page).content.decode()
        return next_client.post(
            next_client.get_action_url(action),
            {"_next_form_origin": _origin_field(rendered), **data},
        )

    return _submit


class TestIndex:
    """The index page lists file-backed docs alongside DB-backed articles."""

    def test_index_lists_file_docs_and_articles(
        self, next_client: NextClient, routing_doc: Article, lifecycle_doc: Article
    ) -> None:
        response = next_client.get(reverse("next:page_"))
        body = response.content.decode()
        assert response.status_code == 200
        assert find_anchor(body, href="/docs/routing/", text="Routing")
        assert find_anchor(body, href="/docs/components/", text="Components")
        assert routing_doc.title in body
        assert lifecycle_doc.title in body


class TestFileDocs:
    """Each file-backed documentation page renders through the layout."""

    @pytest.mark.parametrize(
        ("name", "needle"),
        [
            ("next:page_docs_routing", "<h1>Routing</h1>"),
            ("next:page_docs_components", "<h1>Components</h1>"),
        ],
    )
    def test_file_doc_pages_render(
        self, next_client: NextClient, name: str, needle: str
    ) -> None:
        response = next_client.get(reverse(name))
        assert response.status_code == 200
        assert needle in response.content.decode()


class TestDocFigureChildren:
    """The docs figure splices its block body and escapes the caption prop."""

    def test_children_render_as_markup_while_the_prop_escapes(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_docs_components")).content.decode()
        assert "this <em>emphasis</em> and this" in body
        assert "<strong>bold run</strong>" in body
        assert "&lt;em&gt;emphasis&lt;/em&gt;" in body
        assert "<em>emphasis</em></figcaption>" not in body

    def test_routing_page_reuses_the_figure(self, next_client: NextClient) -> None:
        body = next_client.get(reverse("next:page_docs_routing")).content.decode()
        assert "<figure" in body
        assert "<li><code>pages/page.py</code> → <code>/</code></li>" in body


class TestArticleCreation:
    """Posting the create form publishes a fresh `/wiki/<slug>/` URL."""

    def test_creating_article_publishes_url(self, next_client: NextClient) -> None:
        response = next_client.post_action(
            "article_create_form",
            {
                "slug": "freshly-baked",
                "title": "Freshly baked",
                "body_md": "## Hello\n\nA brand new article.",
            },
            origin=reverse("next:page_articles_new"),
        )
        assert response.status_code == 302
        assert response.headers["Location"] == "/wiki/freshly-baked/"
        assert Article.objects.filter(slug="freshly-baked").exists()

        article_response = next_client.get("/wiki/freshly-baked/")
        article_body = article_response.content.decode()
        assert article_response.status_code == 200
        assert "Freshly baked" in article_body
        assert "<h2>Hello</h2>" in article_body

    def test_create_duplicate_slug_shows_error(
        self, submit_from_page: Callable[..., HttpResponse], routing_doc: Article
    ) -> None:
        response = submit_from_page(
            "article_create_form",
            page=reverse("next:page_articles_new"),
            data={"slug": routing_doc.slug, "title": "Duplicate", "body_md": ""},
        )
        assert response.status_code == 200
        assert "already taken" in response.content.decode()


class TestArticleEdit:
    """Saving the edit form replaces the persisted body."""

    def test_editing_article_changes_body(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        response = next_client.post_action(
            "article_edit_form",
            {
                "slug": routing_doc.slug,
                "title": routing_doc.title,
                "body_md": "Rewritten body of the article.",
            },
            origin=reverse(
                "next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug}
            ),
        )
        assert response.status_code == 302
        assert response.headers["Location"] == routing_doc.get_absolute_url()

        routing_doc.refresh_from_db()
        assert routing_doc.body_md == "Rewritten body of the article."

        article_response = next_client.get(routing_doc.get_absolute_url())
        assert "Rewritten body of the article." in article_response.content.decode()

    def test_get_edit_page_shows_article(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        response = next_client.get(
            reverse("next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug})
        )
        assert response.status_code == 200
        body = response.content.decode()
        assert routing_doc.title in body
        assert "data-markdown-preview" in body

    @pytest.mark.parametrize(
        ("clash_slug", "bad_slug", "expected_error"),
        [
            (None, "docs", "collides with a file route"),
            ("lifecycle", "lifecycle", "already taken"),
        ],
        ids=["reserved-slug", "clash-slug"],
    )
    def test_edit_invalid_slug_shows_error(
        self,
        submit_from_page: Callable[..., HttpResponse],
        make_article: Callable[..., Article],
        routing_doc: Article,
        clash_slug: str | None,
        bad_slug: str,
        expected_error: str,
    ) -> None:
        if clash_slug is not None:
            make_article(clash_slug, title="Other article")
        response = submit_from_page(
            "article_edit_form",
            page=reverse(
                "next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug}
            ),
            data={"slug": bad_slug, "title": routing_doc.title, "body_md": ""},
        )
        assert response.status_code == 200
        assert expected_error in response.content.decode()

    def test_edit_validation_error_shows_preview(
        self, submit_from_page: Callable[..., HttpResponse], routing_doc: Article
    ) -> None:
        response = submit_from_page(
            "article_edit_form",
            page=reverse(
                "next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug}
            ),
            data={
                "slug": "docs",
                "title": routing_doc.title,
                "body_md": "**posted preview**",
            },
        )
        body = response.content.decode()
        assert response.status_code == 200
        assert "<strong>posted preview</strong>" in body


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize(
    ("action", "origin", "slugs"),
    [
        pytest.param(
            "article_create_form", "/articles/new/", ("one", "two"), id="create"
        ),
        pytest.param(
            "article_edit_form",
            "/articles/edit/routing-internals/",
            ("routing-internals", "routing-internals"),
            id="edit",
        ),
    ],
)
def test_a_refused_repeat_says_why_beside_the_form(
    next_client: NextClient,
    routing_doc: Article,
    action: str,
    origin: str,
    slugs: tuple[str, str],
) -> None:
    url = next_client.get_action_url(action)
    page = next_client.get(origin).content.decode()
    old = hidden_fields(find_form(page, action=url))

    saved, refused = [
        next_client.post_action(
            action, {**old, "slug": slug, "title": title, "body_md": ""}, origin=origin
        )
        for slug, title in zip(slugs, ("First", "Second"), strict=True)
    ]

    assert saved.status_code == 302
    form = find_form(refused.content.decode(), action=url)
    assert "This form has already been submitted." in form
    assert 'value="Second"' in form
    assert Article.objects.filter(title="First").exists()
    assert not Article.objects.filter(title="Second").exists()


class TestArticleEditOrigin:
    """The edit form binds the article its origin URL names and never creates one."""

    @pytest.mark.parametrize("origin", ["/articles/edit/ghost/", "/articles/new/", "/"])
    def test_an_origin_that_names_no_article_is_not_found(
        self, next_client: NextClient, routing_doc: Article, origin: str
    ) -> None:
        response = next_client.post_action(
            "article_edit_form",
            {"slug": "fresh", "title": "Fresh", "body_md": "x"},
            origin=origin,
        )
        assert response.status_code == 404
        assert list(Article.objects.values_list("slug", flat=True)) == [
            routing_doc.slug
        ]


class TestArticleObjectPermission:
    """The edit form denies a locked article through has_object_permission."""

    def test_locked_article_edit_denied(
        self, next_client: NextClient, make_article: Callable[..., Article]
    ) -> None:
        locked = make_article(
            "locked-page", title="Locked page", body_md="Original body.", locked=True
        )
        response = next_client.post_action(
            "article_edit_form",
            {
                "slug": locked.slug,
                "title": locked.title,
                "body_md": "Attempted overwrite.",
            },
            origin=reverse(
                "next:page_articles_edit_slug", kwargs={"slug": locked.slug}
            ),
        )
        assert response.status_code == 403
        locked.refresh_from_db()
        assert locked.body_md == "Original body."

    def test_locked_article_opens_as_a_read_only_editor(
        self, next_client: NextClient, make_article: Callable[..., Article]
    ) -> None:
        locked = make_article("locked-page", title="Locked page", locked=True)
        page = reverse("next:page_articles_edit_slug", kwargs={"slug": locked.slug})
        body = next_client.get(page).content.decode()
        assert re.search(r"<textarea[^>]*name=\"body_md\"[^>]*\sdisabled", body)
        assert len(re.findall(r"<input[^>]*\sdisabled(?=[\s/>])", body)) == 2


class TestArticleDeletion:
    """Deleting an article removes its dynamic URL within the same process."""

    def test_deleting_article_removes_url(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        first = next_client.get(routing_doc.get_absolute_url())
        assert first.status_code == 200

        slug = routing_doc.slug
        routing_doc.delete()
        gone = next_client.get(f"/wiki/{slug}/")
        assert gone.status_code == 404


class TestSearch:
    """Search returns matches from both the file catalogue and the database."""

    def test_search_returns_both_kinds(
        self, next_client: NextClient, routing_doc: Article, lifecycle_doc: Article
    ) -> None:
        response = next_client.get(reverse("next:page_search"), {"q": "routing"})
        body = response.content.decode()
        assert response.status_code == 200
        assert "/docs/routing/" in body
        assert routing_doc.title in body
        assert lifecycle_doc.title not in body

    def test_search_with_no_query_returns_empty_results(
        self, next_client: NextClient
    ) -> None:
        response = next_client.get(reverse("next:page_search"))
        assert response.status_code == 200


class TestArticlePeek:
    """`search/(..)wiki/[slug]/` serves the `article-peek` zone."""

    def test_article_results_open_the_preview_over_the_honest_url(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        body = next_client.get(reverse("next:page_search"), {"q": "routing"}).content
        anchor = find_anchor(body.decode(), href="/wiki/routing-internals/")
        assert 'data-next-layer="article-peek"' in anchor

    def test_file_results_stay_plain_links(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        body = next_client.get(reverse("next:page_search"), {"q": "routing"}).content
        assert "data-next-layer" not in find_anchor(
            body.decode(), href="/docs/routing/"
        )

    def test_a_plain_get_renders_the_real_page(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        body = next_client.get("/wiki/routing-internals/").content.decode()
        assert "data-article-peek" not in body
        assert "Edit this article" in body

    def test_the_zone_get_serves_the_intercept_with_its_title(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        response = next_client.get_zones("/wiki/routing-internals/", "article-peek")
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph", "meta"]
        html = envelope.html_for_zone("article-peek")
        assert "data-article-peek" in html
        assert "Deep dive on the URL pipeline." in html
        assert "Edit this article" not in html
        meta = next(op for op in envelope.ops if op["op"] == "meta")
        assert meta["title"] == "Preview · Routing internals · next.dj Wiki"

    def test_the_peek_links_to_the_full_article(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        response = next_client.get_zones("/wiki/routing-internals/", "article-peek")
        anchor = find_anchor(
            envelope_of(response).html_for_zone("article-peek"), text="Open the article"
        )
        assert 'href="/wiki/routing-internals/"' in anchor
        assert "data-next-layer" not in anchor

    def test_an_unknown_slug_is_a_404(self, next_client: NextClient) -> None:
        response = next_client.get_zones("/wiki/missing/", "article-peek")
        assert response.status_code == 404

    def test_the_intercept_is_listed_under_its_target(self) -> None:
        out = StringIO()
        call_command("routes", stdout=out)
        row = next(line for line in out.getvalue().splitlines() if "(..)wiki" in line)
        assert "/wiki/<str:slug>/" in row
        assert row.rstrip().endswith("article-peek")


class TestSearchAutoSubmit:
    """The search box auto-submits into a results zone with debounce."""

    def test_search_form_carries_auto_submit_attributes(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_search")).content.decode()
        assert 'data-next-target="search-results"' in body
        assert 'data-next-trigger="input"' in body
        assert 'data-next-debounce="300"' in body
        assert 'data-next-zone="search-results"' in body

    def test_zone_request_morphs_only_the_results(
        self, next_client: NextClient, routing_doc: Article, lifecycle_doc: Article
    ) -> None:
        response = next_client.get_zones(
            reverse("next:page_search") + "?q=routing", "search-results"
        )
        assert response.status_code == 200
        envelope = envelope_of(response)
        assert envelope.op_verbs() == ["morph"]
        assert envelope.zone_targets() == ["search-results"]
        html = envelope.html_for_zone("search-results")
        assert routing_doc.title in html
        assert lifecycle_doc.title not in html
        assert "Search" not in html

    def test_empty_zone_request_prompts_for_a_query(
        self, next_client: NextClient
    ) -> None:
        response = next_client.get_zones(reverse("next:page_search"), "search-results")
        html = envelope_of(response).html_for_zone("search-results")
        assert "Type a query" in html


class TestSearchReloadSkeleton:
    """The results zone reloads to its loading UI from `loading.search-results.djx`."""

    def test_the_zone_reloads_to_its_loading_ui(self, next_client: NextClient) -> None:
        body = next_client.get(reverse("next:page_search")).content.decode()
        assert (
            '<div data-next-zone="search-results" data-next-reload="loading">' in body
        )

    def test_the_skeleton_ships_once_after_the_zone(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_search")).content.decode()
        stash = '<template data-next-loading="search-results">'
        assert body.count(stash) == 1
        skeleton = body.split(stash, 1)[1].split("</template>", 1)[0]
        assert "data-search-skeleton" in skeleton
        assert "Loading results" in skeleton
        assert "Type a query" not in skeleton
        assert body.index('data-next-zone="search-results"') < body.index(stash)


class TestMarkdownPreviewZone:
    """The preview pane is server HTML that the form zone refreshes on a blur probe."""

    def test_the_form_sits_in_a_zone_and_validates_on_blur(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_articles_new")).content.decode()
        assert 'data-next-zone="article-form"' in body
        assert 'data-next-target="article-form"' in body
        assert "data-next-validate" in body
        assert "data-markdown-preview" in body

    def test_no_client_markdown_parser_is_shipped(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_articles_new")).content.decode()
        assert "markdown_preview.mjs" not in body
        assert "marked" not in body

    def test_a_blur_probe_morphs_the_zone_with_the_server_preview(
        self, next_client: NextClient
    ) -> None:
        response = next_client.post_action(
            "article_create_form",
            {"slug": "", "title": "", "body_md": "# Draft\n\nSome **bold** words."},
            origin=reverse("next:page_articles_new"),
            partial=("article-form",),
            headers={"X-Next-Validate": "body_md"},
        )
        pane = _preview_pane(envelope_of(response).html_for_zone("article-form"))
        assert "<h1>Draft</h1>" in pane
        assert "<strong>bold</strong>" in pane
        assert Article.objects.count() == 0

    def test_a_blur_probe_on_the_edit_form_previews_the_typed_body(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        origin = reverse(
            "next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug}
        )
        response = next_client.post_action(
            "article_edit_form",
            {"slug": routing_doc.slug, "title": "", "body_md": "_typed_"},
            origin=origin,
            partial=("article-form",),
            headers={"X-Next-Validate": "body_md"},
        )
        pane = _preview_pane(envelope_of(response).html_for_zone("article-form"))
        assert "<em>typed</em>" in pane
        routing_doc.refresh_from_db()
        assert "typed" not in routing_doc.body_md


UNSAFE_BODIES = {
    "plain": "[click](javascript:alert(1))",
    "newline": "[click](java\nscript:alert(document.domain))",
    "carriage-return": "[click](java\rscript:alert(1))",
    "control-prefix": "[click](\x01javascript:alert(1))",
    "image": "![click](javascript:alert(1))",
    "data-image": "![click](data:image/svg+xml,<svg onload=alert(1)>)",
    "raw-script": "<script>alert(1)</script>",
    "raw-handler": "<img src=x onerror=alert(1)>",
    "raw-frame": "<iframe src='https://evil.example'></iframe>",
}


class TestStoredMarkdownIsSanitised:
    """An article body reaches the page through the allowlist, whatever was stored."""

    @pytest.mark.parametrize("body_md", UNSAFE_BODIES.values(), ids=UNSAFE_BODIES)
    def test_a_stored_body_renders_no_script_vector(
        self, next_client: NextClient, body_md: str
    ) -> None:
        created = next_client.post_action(
            "article_create_form",
            {"slug": "stored", "title": "Stored", "body_md": body_md},
            origin=reverse("next:page_articles_new"),
        )
        assert created.status_code == 302
        body = next_client.get(created["Location"]).content.decode()
        article = body.split("<article", 1)[1].split("</article>", 1)[0]
        assert "script:" not in article
        assert "<script" not in article
        assert "data:" not in article
        assert "onerror" not in article
        assert "<iframe" not in article
        assert "\x01" not in article

    def test_safe_links_keep_their_target(self, next_client: NextClient) -> None:
        created = next_client.post_action(
            "article_create_form",
            {
                "slug": "links",
                "title": "Links",
                "body_md": "[docs](https://example.com/a) and [next](/wiki/other/)",
            },
            origin=reverse("next:page_articles_new"),
        )
        body = next_client.get(created["Location"]).content.decode()
        assert 'href="https://example.com/a"' in body
        assert 'href="/wiki/other/"' in body


class TestNestedFieldComponent:
    """The textarea widget renders the preview component and carries its assets."""

    def test_widget_output_nests_the_preview_pane(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_articles_new")).content.decode()
        assert re.search(r"</textarea>\s*<div data-markdown-preview", body)

    def test_nested_component_stylesheet_reaches_the_document(
        self, next_client: NextClient
    ) -> None:
        body = next_client.get(reverse("next:page_articles_new")).content.decode()
        assert 'href="/static/next/components/markdown_preview.css?v=v1"' in body

    def test_preview_renders_the_bound_body_on_first_paint(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        page = reverse(
            "next:page_articles_edit_slug", kwargs={"slug": routing_doc.slug}
        )
        body = next_client.get(page).content.decode()
        assert "<h1>Routing internals</h1>" in _preview_pane(body)


class TestUnits:
    """Unit tests covering the model rules."""

    def test_article_str_returns_title(self, routing_doc: Article) -> None:
        assert str(routing_doc) == routing_doc.title

    def test_article_clean_rejects_reserved_slug(self) -> None:
        article = Article(slug="docs", title="Docs")
        with pytest.raises(ValidationError):
            article.clean()


class TestValidationPreservesPreview:
    """A validation error re-renders the form with the markdown preview pane."""

    def test_form_validation_error_shows_preview(
        self, submit_from_page: Callable[..., HttpResponse]
    ) -> None:
        response = submit_from_page(
            "article_create_form",
            page=reverse("next:page_articles_new"),
            data={
                "slug": "docs",
                "title": "Reserved slug",
                "body_md": "**bold** preview",
            },
        )
        body = response.content.decode()
        assert response.status_code == 200
        assert "data-markdown-preview" in body
        assert "<strong>bold</strong> preview" in body


class TestPageMetadata:
    """Titles fold through the site template, editing pages opt out of the index."""

    def test_an_article_is_titled_and_described_by_its_row(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        assert_metadata(
            next_client.get(routing_doc.get_absolute_url()),
            title=f"{routing_doc.title} · next.dj Wiki",
            description="Deep dive on the URL pipeline.",
            robots=None,
        )

    def test_each_article_carries_a_description_of_its_own(
        self, next_client: NextClient, routing_doc: Article, lifecycle_doc: Article
    ) -> None:
        assert_metadata(
            next_client.get(lifecycle_doc.get_absolute_url()),
            description="Discusses every middleware stage.",
        )

    def test_a_long_paragraph_is_cut_to_a_snippet(
        self, next_client: NextClient, make_article: Callable[..., Article]
    ) -> None:
        article = make_article("long", body_md="**Word** " * 60)
        assert_metadata(
            next_client.get(article.get_absolute_url()),
            description=Truncator("Word " * 60).chars(160),
        )

    def test_an_article_without_a_paragraph_keeps_the_site_description(
        self, next_client: NextClient, make_article: Callable[..., Article]
    ) -> None:
        article = make_article("heading-only", body_md="# Only a heading")
        assert_metadata(
            next_client.get(article.get_absolute_url()),
            description=(
                "File-routed documentation beside database articles, one router."
            ),
        )

    def test_article_metadata_reads_the_context_row_without_a_query(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        """Only the two `DBySlug` contexts hit the table, the callable adds none."""
        next_client.get(routing_doc.get_absolute_url())
        with CaptureQueriesContext(connection) as captured:
            next_client.get(routing_doc.get_absolute_url())
        by_slug = [
            query["sql"]
            for query in captured.captured_queries
            if '"wiki_article"."slug" = ' in query["sql"]
        ]
        assert len(by_slug) == 2

    def test_index_names_itself_through_the_template(
        self, next_client: NextClient
    ) -> None:
        assert_metadata(
            next_client.get("/"),
            title="Home · next.dj Wiki",
            description=(
                "File-routed documentation beside database articles, one router."
            ),
        )

    @pytest.mark.parametrize(
        ("path", "title", "description"),
        [
            (
                "/docs/routing/",
                "Routing",
                "How file paths become URL patterns and how database rows join in.",
            ),
            (
                "/docs/components/",
                "Components",
                "Composite components with co-located assets and a children body.",
            ),
        ],
        ids=["routing", "components"],
    )
    def test_file_docs_carry_their_own_titles_and_descriptions(
        self, next_client: NextClient, path: str, title: str, description: str
    ) -> None:
        assert_metadata(
            next_client.get(path),
            title=f"{title} · next.dj Wiki",
            description=description,
            robots=None,
        )

    @pytest.mark.parametrize(
        ("path", "title"),
        [
            ("/articles/new/", "Create an article"),
            ("/articles/edit/routing-internals/", "Edit article"),
        ],
        ids=["new", "edit"],
    )
    def test_editing_pages_stay_out_of_the_index(
        self, next_client: NextClient, routing_doc: Article, path: str, title: str
    ) -> None:
        response = next_client.get(path)
        assert_metadata(response, title=f"{title} · next.dj Wiki", robots="noindex")
        assert response["X-Robots-Tag"] == "noindex"


def _sitemap(next_client: NextClient) -> dict[str, str | None]:
    return {
        url.loc: url.lastmod for url in parse_sitemap(next_client.get("/sitemap.xml"))
    }


class TestSitemap:
    """`sitemap.py` pages the articles from the table, dated by their last save."""

    def test_sitemap_lists_the_docs_and_every_article(
        self, next_client: NextClient, routing_doc: Article, lifecycle_doc: Article
    ) -> None:
        response = next_client.get("/sitemap.xml")
        assert response.status_code == 200
        assert response["Content-Type"] == "application/xml"
        assert {url.loc for url in parse_sitemap(response)} == {
            "https://wiki.example/",
            "https://wiki.example/docs/routing/",
            "https://wiki.example/docs/components/",
            f"https://wiki.example{routing_doc.get_absolute_url()}",
            f"https://wiki.example{lifecycle_doc.get_absolute_url()}",
        }

    def test_an_article_carries_its_save_date_as_lastmod(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        lastmod = _sitemap(next_client)[
            f"https://wiki.example{routing_doc.get_absolute_url()}"
        ]
        assert lastmod == routing_doc.updated_at.date().isoformat()

    def test_the_articles_page_through_the_database(
        self, next_client: NextClient, make_article: Callable[..., Article]
    ) -> None:
        for index in range(5):
            make_article(f"note-{index}")
        with CaptureQueriesContext(connection) as captured:
            next_client.get("/sitemap.xml")
        article_queries = [
            query["sql"]
            for query in captured.captured_queries
            if '"wiki_article"' in query["sql"]
        ]
        assert any("COUNT(" in sql for sql in article_queries)
        assert any("LIMIT" in sql for sql in article_queries)
        assert not any('"wiki_article"."body_md"' in sql for sql in article_queries)

    def test_the_noindex_form_pages_drop_out_by_their_own_tag(
        self, next_client: NextClient, routing_doc: Article
    ) -> None:
        """The one exclude glob names the search, never the two form pages."""
        locs = _sitemap(next_client)
        assert "https://wiki.example/articles/new/" not in locs
        assert "https://wiki.example/search/" not in locs
        assert not [loc for loc in locs if "/articles/edit/" in loc]


class TestRobots:
    """`config/robots.py` fences the search and two AI crawlers, names the sitemap."""

    def test_the_groups_render_before_the_sitemap_line(
        self, next_client: NextClient
    ) -> None:
        response = next_client.get("/robots.txt")
        assert response.status_code == 200
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        assert response.content.decode().splitlines() == [
            "User-agent: *",
            "Disallow: /search/",
            "",
            "User-agent: GPTBot",
            "User-agent: CCBot",
            "Disallow: /",
            "",
            "Sitemap: https://wiki.example/sitemap.xml",
        ]


OPEN_ACTIONS = frozenset({"article_edit_form", "article_create_form"})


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
