from wiki.models import Article

from next import page
from next.pages import MetadataDict


@page.metadata
def peek_meta(article: Article) -> MetadataDict:
    """Title the tab after the article while the preview covers the results."""
    return {"title": f"Preview · {article.title}"}
