import re
import threading

import markdown
import nh3
from django.utils.html import format_html
from django.utils.safestring import SafeString


EMPTY_PREVIEW = format_html(
    "<p class='text-slate-400 italic'>{}</p>", "Nothing to preview yet."
)
ALLOWED_TAGS = frozenset(
    {
        "a",
        "blockquote",
        "br",
        "code",
        "del",
        "em",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "img",
        "li",
        "ol",
        "p",
        "pre",
        "strong",
        "table",
        "tbody",
        "td",
        "th",
        "thead",
        "tr",
        "ul",
    }
)
ALLOWED_ATTRIBUTES = {
    "a": {"href", "title"},
    "code": {"class"},
    "img": {"alt", "src", "title"},
    "td": {"style"},
    "th": {"style"},
}
ALLOWED_SCHEMES = frozenset({"http", "https", "mailto"})
WRITTEN_SHAPES = {
    ("code", "class"): re.compile(r"language-[\w+#.-]+"),
    ("td", "style"): re.compile(r"text-align: (?:left|center|right);"),
    ("th", "style"): re.compile(r"text-align: (?:left|center|right);"),
}
_LOCAL = threading.local()


def _renderer() -> markdown.Markdown:
    """Return this thread's renderer, since building one costs more than a render."""
    renderer = getattr(_LOCAL, "renderer", None)
    if renderer is None:
        renderer = markdown.Markdown(extensions=["fenced_code", "tables"])
        _LOCAL.renderer = renderer
    return renderer


def _keep_attribute(tag: str, name: str, value: str) -> str | None:
    """Keep `class` and `style` only in the exact shapes the renderer itself writes."""
    shape = WRITTEN_SHAPES.get((tag, name))
    if shape is not None and not shape.fullmatch(value):
        return None
    return value


def render_markdown(text: str) -> SafeString:
    """Render Markdown to HTML, then keep only allowlisted tags, attributes, links."""
    body = text or ""
    if not body.strip():
        return EMPTY_PREVIEW
    rendered = _renderer().reset().convert(body)
    return SafeString(
        nh3.clean(
            rendered,
            tags=set(ALLOWED_TAGS),
            attributes=ALLOWED_ATTRIBUTES,
            attribute_filter=_keep_attribute,
            url_schemes=set(ALLOWED_SCHEMES),
        )
    )
