import pytest

from next.assets.manager import AssetManager
from next.assets.ports import AssetsImpl
from next.ports import Assets
from tests.support import call_shape, component_info, port_methods


class TestAssetsPort:
    """The static port matches the call shapes of `AssetManager`."""

    def test_the_port_declares_the_expected_methods(self) -> None:
        assert port_methods(Assets) == [
            "collect_component_assets",
            "create_collector",
            "discover_page_assets",
            "inject",
            "runtime_loads",
        ]

    @pytest.mark.parametrize(
        "name", ["create_collector", "discover_page_assets", "inject"]
    )
    def test_the_asset_manager_matches_the_port(self, name) -> None:
        assert call_shape(AssetManager, name) == call_shape(Assets, name)

    @pytest.mark.parametrize("name", port_methods(Assets))
    def test_implementation_parameters_match_the_port(self, name) -> None:
        assert call_shape(AssetsImpl, name) == call_shape(Assets, name)

    def test_create_collector_answers_a_fresh_sink_per_render(self) -> None:
        assets = AssetsImpl()
        assert assets.create_collector() is not assets.create_collector()

    def test_collect_component_assets_gathers_the_co_located_files(
        self, tmp_path
    ) -> None:
        """A composite component carries its own CSS, which the render has to reach."""
        folder = tmp_path / "_components" / "card"
        folder.mkdir(parents=True)
        (folder / "component.css").write_text(".card {}\n")
        info = component_info(folder, name="card", template="<p>c</p>\n")
        assets = AssetsImpl()
        collector = assets.create_collector()

        assets.collect_component_assets(info, collector)

        assert [asset.kind for asset in collector.assets_in_slot("styles")] == ["css"]

    def test_collect_component_assets_tolerates_no_collector(self, tmp_path) -> None:
        """A component rendered outside a page render has nowhere to collect into."""
        folder = tmp_path / "_components" / "card"
        folder.mkdir(parents=True)
        (folder / "component.css").write_text(".card {}\n")
        info = component_info(folder, name="card", template="<p>c</p>\n")

        assert AssetsImpl().collect_component_assets(info, None) is None
