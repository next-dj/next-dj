from django.utils.safestring import SafeString
from next_dj_examples_shared.markup import render_markdown
from next_dj_examples_shared.slugs import DBySlug
from wiki.models import Article

from next import context, page
from next.pages import MetadataDict


@context("article")
def article(item: DBySlug[Article]) -> Article:
    """Inject the article addressed by the URL slug into the template."""
    return item


@context("rendered_html")
def rendered_html(item: DBySlug[Article]) -> SafeString:
    """Markdown body of the article rendered to safe HTML."""
    return render_markdown(item.body_md)


@page.metadata
def article_meta(article: Article) -> MetadataDict:
    """Title and describe the tab from the row the `article` context already fetched.

    A body without a paragraph keeps the description the index declares for the site.
    """
    meta: MetadataDict = {"title": article.title}
    if article.summary:
        meta["description"] = article.summary
    return meta
