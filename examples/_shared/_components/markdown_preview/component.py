from django.utils.safestring import SafeString
from next_dj_examples_shared.markup import render_markdown

from next import component


@component.context("label")
def label(label: str = "Preview") -> str:
    """Caption shown above the preview pane, overridable through the prop."""
    return label


@component.context("rendered_html")
def rendered_html(source: str | None = None) -> SafeString:
    """Render the Markdown source through the one sanitiser the published page uses."""
    return render_markdown(source or "")
