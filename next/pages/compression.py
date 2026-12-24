"""Whether next.dj compresses a page, as its `page.py` declares by `page.compress`."""

from .declarations import PageDeclaration, switch


compress_declaration = PageDeclaration[..., bool | None]("compress", switch, None)
"""The `page.compress` call, which lets next.dj compress its page or keeps it plain."""

page_compress = compress_declaration.of
"""Return the compression choice of the page at a `page.py` path, `None` for none."""


__all__ = ["compress_declaration", "page_compress"]
