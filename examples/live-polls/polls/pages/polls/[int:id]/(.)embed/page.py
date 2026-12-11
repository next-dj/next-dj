from polls.models import Poll

from next import context, page
from next.pages import MetadataDict
from next.pages.metadata import absolute_url
from next.urls import page_reverse


@context("embed_code")
def embed_code(poll: Poll) -> str:
    """Return the iframe snippet that puts the live widget on another site."""
    url = absolute_url(page_reverse("polls/[int:id]/embed", id=poll.pk))
    return f'<iframe src="{url}" width="480" height="360" loading="lazy"></iframe>'


@page.metadata
def embed_code_meta(poll: Poll) -> MetadataDict:
    """Title the tab after the poll while the snippet covers the vote page."""
    return {"title": f"Embed · {poll.question}"}
