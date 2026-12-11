from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import patch


if TYPE_CHECKING:
    from collections.abc import Generator


@contextmanager
def route_watch_layer_patches(
    *, get_pages_directories_for_watch, scan_pages_tree
) -> Generator[None, None, None]:
    """Patch the route discovery of ``next.server.autoreload`` for observer passes."""
    with (
        patch(
            "next.server.autoreload.get_pages_directories_for_watch",
            get_pages_directories_for_watch,
        ),
        patch("next.server.autoreload.scan_pages_tree", scan_pages_tree),
    ):
        yield


@contextmanager
def tick_scenario_route_set_grows() -> Generator[Path | None, None, None]:
    """Watch dirs appear on the second pass, and the scan then returns a page."""
    fake_path = Path("/fake/pages/home/page.py")
    call_count = [0]

    def watch_side_effect():
        call_count[0] += 1
        return [] if call_count[0] == 1 else [Path("/fake/pages")]

    def scan_side_effect(pages_path, **_options):
        if call_count[0] < 2:
            return iter([])
        return iter([("home", pages_path / "home" / "page.py")])

    with route_watch_layer_patches(
        get_pages_directories_for_watch=watch_side_effect,
        scan_pages_tree=scan_side_effect,
    ):
        yield fake_path.resolve()


@contextmanager
def tick_scenario_no_notify_first_tick() -> Generator[Path | None, None, None]:
    """Watch and scan stay stable. The first pass names no page."""
    fake_dir = Path("/fake")
    fake_page = fake_dir / "page.py"
    with route_watch_layer_patches(
        get_pages_directories_for_watch=lambda: [fake_dir],
        scan_pages_tree=lambda _p, **_o: iter([("home", fake_page)]),
    ):
        yield None


@contextmanager
def tick_scenario_route_set_unchanged() -> Generator[Path | None, None, None]:
    """Keep the same routes on every pass, so none names a page."""
    fake_dir = Path("/fake")
    fake_page = fake_dir / "page.py"
    with route_watch_layer_patches(
        get_pages_directories_for_watch=lambda: [fake_dir],
        scan_pages_tree=lambda _path, **_options: iter([("home", fake_page)]),
    ):
        yield None


@contextmanager
def tick_scenario_watch_raises() -> Generator[Path | None, None, None]:
    """Raise from ``get_pages_directories_for_watch``, which costs the pass its diff."""
    with patch(
        "next.server.autoreload.get_pages_directories_for_watch",
        side_effect=ValueError("bad"),
    ):
        yield None


TICK_SCENARIOS: dict[str, object] = {
    "route_set_grows": tick_scenario_route_set_grows,
    "no_notify_first_tick": tick_scenario_no_notify_first_tick,
    "route_set_unchanged": tick_scenario_route_set_unchanged,
    "watch_raises": tick_scenario_watch_raises,
}


@contextmanager
def tick_scenario(name: str) -> Generator[Path | None, None, None]:
    """Enter the named observer pass scenario and yield the page it should name."""
    fn = TICK_SCENARIOS[name]
    with fn() as expected:
        yield expected
