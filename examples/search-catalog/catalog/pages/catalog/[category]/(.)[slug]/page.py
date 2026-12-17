from catalog.models import Product

from next import page
from next.pages import MetadataDict


@page.metadata
def peek_meta(product: Product) -> MetadataDict:
    """Title the tab after the product while the quick view covers the listing."""
    return {"title": f"Quick view · {product.name}", "robots": "noindex"}
