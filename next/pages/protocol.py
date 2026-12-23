"""Whether a page speaks the next.dj protocol, as `page.protocol` declares."""

from .declarations import Inherit, PageDeclaration, switch


protocol_declaration = PageDeclaration(
    "protocol", switch, default=True, inherit=Inherit.NEAREST
)
"""The `page.protocol` call, which takes its page and all below out of the protocol."""

page_protocol = protocol_declaration.of
"""Return whether the page at a `page.py` path is in the protocol, `True` for none."""


__all__ = ["page_protocol", "protocol_declaration"]
