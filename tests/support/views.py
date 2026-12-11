from pathlib import Path


ZONED_BODY = 'a {% zone "z" %}<p>zoned</p>{% endzone %} b'
ZONE_HTML = '<div data-next-zone="z"><p>zoned</p></div>'


def write_dynamic_page(directory: Path, *, body: str = "<p>dynamic</p>") -> Path:
    """Write a ``page.py`` whose ``render()`` returns `body` compiled once."""
    directory.mkdir(parents=True, exist_ok=True)
    page_file = directory / "page.py"
    page_file.write_text(
        "from next.djx import Template\n\n"
        f"BODY = Template({body!r})\n\n\n"
        "def render(request):\n    return BODY\n"
    )
    return page_file
