from django.urls import reverse
from next_dj_examples_shared.slugs import DBySlug
from shortener.models import Link

from next import context, page
from next.pages import MetadataDict


page.public()


@page.metadata
def preview_meta(link: DBySlug[Link]) -> MetadataDict:
    """Title the tab after the slug and keep the preview out of an index."""
    return {"title": f"Preview · {link.slug}", "robots": {"index": False}}


@context
def preview(link: DBySlug[Link]) -> dict[str, object]:
    """Return the link and the short address that opens it on this host."""
    return {
        "link": link,
        "short_path": reverse("slug_redirect", kwargs={"slug": link.slug}),
    }
