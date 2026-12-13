"""The startup wiring of the tag libraries, the reads their nodes and tags declare."""

from next.manifest import Manifest
from next.reads import own_reads

from .forms import action_url
from .next_static import InlineAssetNode, asset, use_module, use_script, use_style
from .pages import RootLayoutNode, TemplatePlaceholderNode
from .scripts import script


manifest = Manifest(
    "templatetags",
    reads=tuple(
        (tag, own_reads)
        for tag in (
            action_url,
            asset,
            script,
            use_module,
            use_script,
            use_style,
            InlineAssetNode,
            RootLayoutNode,
            TemplatePlaceholderNode,
        )
    ),
)


__all__ = ["manifest"]
