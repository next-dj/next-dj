from __future__ import annotations

import itertools
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from django.test import override_settings

from tests.support.access import COMPONENTS
from tests.support.helpers import ROUTER_OFF, file_router_config_entry
from tests.support.pages import write_page
from tests.support.sites import NAMESPACED_URLCONF


if TYPE_CHECKING:
    from collections.abc import Generator, Iterable
    from pathlib import Path

    import pytest


METADATA_LAYOUT = "<html><head>{% metadata %}</head><body>{% template %}</body></html>"
NOINDEX = 'template = "x"\nmetadata = {"robots": {"index": False}}\n'
POSTS_ITEMS = """
from next.seo import sitemap


@sitemap.items("posts/[slug]")
def posts():
    yield {"slug": "a"}
"""


_ROBOTS_NAMES = itertools.count()


def write_tree(
    root: Path, *, pages: Iterable[str] = ("",), sitemap: str | None = None
) -> Path:
    """Write a page tree with the `sitemap.py` named and return its root."""
    root.mkdir(parents=True, exist_ok=True)
    for trail in pages:
        write_page(root, trail)
    if sitemap is not None:
        (root / "sitemap.py").write_text(sitemap)
    return root


@dataclass(frozen=True, slots=True)
class RobotsModule:
    """A robots module written for one test, importable under its own name."""

    name: str
    path: Path

    @property
    def seo(self) -> dict[str, object]:
        """Return the `NEXT_FRAMEWORK` keys that name the module."""
        return {"SEO": {"ROBOTS": self.name}}


def write_robots(
    directory: Path, monkeypatch: pytest.MonkeyPatch, source: str = ""
) -> RobotsModule:
    """Write a robots module into `directory` under a name no earlier test imported.

    The name is new per call, since `import_module` answers from `sys.modules`.
    """
    name = f"robots_module_{next(_ROBOTS_NAMES)}"
    path = directory / f"{name}.py"
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(source)
    monkeypatch.syspath_prepend(str(directory))
    return RobotsModule(name, path)


def write_packaged_robots(
    directory: Path, monkeypatch: pytest.MonkeyPatch, package_source: str
) -> RobotsModule:
    """Write a robots module in a new package whose `__init__.py` holds the source."""
    package = directory / f"robots_package_{next(_ROBOTS_NAMES)}"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(package_source)
    path = package / "robots.py"
    path.write_text("rules = []\n")
    monkeypatch.syspath_prepend(str(directory))
    return RobotsModule(f"{package.name}.robots", path)


def write_metadata_tree(root: Path, *pages: tuple[str, str], sitemap: str = "") -> Path:
    """Write a sitemap tree under the metadata layout, each page with its literal."""
    write_tree(root, pages=(), sitemap=sitemap)
    (root / "layout.djx").write_text(METADATA_LAYOUT)
    for trail, metadata in pages:
        write_page(root, trail, f"metadata = {metadata}\n", body="<p>x</p>")
    return root


@contextmanager
def routed(
    *roots: Path, urlconf: str = NAMESPACED_URLCONF, **framework: object
) -> Generator[None, None, None]:
    """Route `roots` through one file router, the client router off unless asked."""
    first, *rest = roots
    entry = file_router_config_entry(pages_dir=first, dirs=list(rest))
    framework = {"PAGE_BACKENDS": [entry], "ROUTER": ROUTER_OFF, **framework}
    with override_settings(ROOT_URLCONF=urlconf, NEXT_FRAMEWORK=framework):
        yield


def templated_page(directory: Path, source: str, body: str | None = "<p>x</p>") -> Path:
    """Write a `page.py` of `source` in `directory` beside a `body` template."""
    return write_page(directory, source=source, body=body)


def layout_root(tmp_path: Path) -> Path:
    """Return a `pages` root in `tmp_path` with an `<html>` layout over every page."""
    root = tmp_path / "pages"
    root.mkdir()
    (root / "layout.djx").write_text("<html>{% template %}</html>")
    return root


def framework(pages: Path) -> dict[str, object]:
    """Return a `NEXT_FRAMEWORK` routing `pages` with file components enabled."""
    return {
        "PAGE_BACKENDS": [file_router_config_entry(pages_dir=pages)],
        "COMPONENT_BACKENDS": COMPONENTS,
    }
