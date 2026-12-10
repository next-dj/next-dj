from pathlib import Path
from unittest import mock

from next.components import ComponentInfo
from next.components.watch import get_component_infos_for_watch


def _info(root: Path, scope: str, name: str) -> ComponentInfo:
    return ComponentInfo(
        name=name,
        scope_root=root,
        scope_relative=scope,
        template_path=root / scope / "_components" / name / "component.djx",
        module_path=None,
        is_simple=False,
    )


class TestComponentInfosForWatch:
    """Every scan answers its components in one order, whatever the disk yields."""

    def test_the_order_is_root_scope_and_name(self, tmp_path: Path) -> None:
        first = tmp_path / "a"
        second = tmp_path / "b"
        unordered = [
            _info(second, "", "card"),
            _info(first, "shop", "card"),
            _info(first, "", "zeta"),
            _info(first, "", "alpha"),
        ]
        with (
            mock.patch(
                "next.components.watch._infos_under_page_trees",
                return_value=unordered[:2],
            ),
            mock.patch(
                "next.components.watch._infos_from_backend_dirs",
                return_value=unordered[2:],
            ),
        ):
            found = get_component_infos_for_watch()

        assert [
            (info.scope_root, info.scope_relative, info.name) for info in found
        ] == [
            (first, "", "alpha"),
            (first, "", "zeta"),
            (first, "shop", "card"),
            (second, "", "card"),
        ]
