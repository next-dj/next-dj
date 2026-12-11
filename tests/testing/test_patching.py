import pytest
from django.conf import settings as django_settings

from next.assets.collector import AssetCollector
from next.assets.manager import collector_factory, get_asset_manager
from next.components.manager import components_manager
from next.deps import Depends, UnknownDependencyError, current_resolver
from next.forms import ActionRegistration, FormActionNotFoundError
from next.forms.manager import form_action_manager
from next.forms.registration import registration_diagnostics
from next.testing.patching import (
    AssetCollectorProxy,
    override_component_backends,
    override_dependency,
    override_form_action,
    override_next_settings,
    override_provider,
    patch_asset_collector,
)
from tests.support import DeferringProvider, bound_dependency


_BOOM = RuntimeError("boom")


class TestOverrideNextSettings:
    """`override_next_settings` merges into NEXT_FRAMEWORK and restores on exit."""

    def test_merges_without_dropping_untouched_keys(self) -> None:
        with (
            override_next_settings(URL_NAME_TEMPLATE="{module_path}:{name}"),
            override_next_settings(LAZY_COMPONENT_MODULES=True),
        ):
            merged = django_settings.NEXT_FRAMEWORK
            assert merged["URL_NAME_TEMPLATE"] == "{module_path}:{name}"
            assert merged["LAZY_COMPONENT_MODULES"] is True

    def test_restores_on_exit(self) -> None:
        original = getattr(django_settings, "NEXT_FRAMEWORK", None)
        with override_next_settings(URL_NAME_TEMPLATE="{name}"):
            pass
        assert getattr(django_settings, "NEXT_FRAMEWORK", None) == original

    def test_restores_on_exception(self) -> None:
        original = getattr(django_settings, "NEXT_FRAMEWORK", None)
        with pytest.raises(RuntimeError), override_next_settings(URL_NAME_TEMPLATE="x"):
            raise _BOOM
        assert getattr(django_settings, "NEXT_FRAMEWORK", None) == original


class TestOverrideDependency:
    """`override_dependency` binds `Depends(name)` for the block."""

    def test_sets_and_restores(self) -> None:
        current_resolver().unregister_dependency("x_value")
        with override_dependency("x_value", 42):
            bound = current_resolver().get_dependency("x_value")
            assert bound is not None
            assert bound() == 42
        assert current_resolver().get_dependency("x_value") is None

    def test_preserves_existing_binding(self) -> None:
        with bound_dependency("y_value", lambda: "orig"):
            with override_dependency("y_value", "temp"):
                inside = current_resolver().get_dependency("y_value")
                assert inside is not None
                assert inside() == "temp"
            after = current_resolver().get_dependency("y_value")
            assert after is not None
            assert after() == "orig"

    def test_restores_on_exception(self) -> None:
        current_resolver().unregister_dependency("z")
        with pytest.raises(RuntimeError), override_dependency("z", 1):
            raise _BOOM
        assert current_resolver().get_dependency("z") is None

    def test_resolves_inside_the_block_and_raises_outside(self) -> None:
        current_resolver().unregister_dependency("w_value")

        def view(w_value: int = Depends("w_value")) -> int:
            return w_value

        with override_dependency("w_value", 7):
            assert current_resolver().resolve_dependencies(view) == {"w_value": 7}
        with pytest.raises(UnknownDependencyError):
            current_resolver().resolve_dependencies(view)


def _takes_flag(flag: str = "") -> None:
    return None


class TestOverrideProvider:
    """`override_provider` prepends a provider for the block."""

    def test_wins_over_default(self) -> None:
        stub = DeferringProvider()
        with override_provider(stub):
            assert current_resolver().resolve_dependencies(_takes_flag) == {
                "flag": "STUB"
            }
        assert current_resolver().resolve_dependencies(_takes_flag) == {"flag": ""}

    def test_restores_on_exception(self) -> None:
        stub = DeferringProvider()
        with pytest.raises(RuntimeError), override_provider(stub):
            raise _BOOM
        assert current_resolver().resolve_dependencies(_takes_flag) == {"flag": ""}

    def test_bumps_the_providers_version_on_enter_and_exit(self) -> None:
        current_resolver()._sync_providers()
        version = current_resolver()._providers_version
        with override_provider(DeferringProvider()):
            assert current_resolver()._providers_version == version + 1
        assert current_resolver()._providers_version == version + 2


class TestOverrideFormAction:
    """`override_form_action` registers a handler for the block and restores."""

    def test_registers_and_restores(self) -> None:
        backend = form_action_manager.default_backend
        assert backend.get_meta("_pt_override") is None

        def handler() -> str:
            return "ok"

        with override_form_action("_pt_override", handler):
            assert backend.get_meta("_pt_override") is not None
        assert backend.get_meta("_pt_override") is None

    def test_restores_after_exception(self) -> None:
        backend = form_action_manager.default_backend

        def handler() -> str:
            return ""

        with pytest.raises(RuntimeError), override_form_action("_pt_err", handler):
            raise _BOOM
        assert backend.get_meta("_pt_err") is None

    def test_overrides_existing_action_and_restores_index(self, tmp_path) -> None:
        backend = form_action_manager.default_backend
        saved = backend.snapshot()

        def original() -> str:
            return "original"

        def replacement() -> str:
            return "replacement"

        app_dir = tmp_path / "someapp"
        app_dir.mkdir()
        (app_dir / "__init__.py").write_text("")
        forms_file = app_dir / "forms.py"
        forms_file.write_text("")
        try:
            form_action_manager.register_action(
                ActionRegistration(
                    name="_pt_existing",
                    file_path=str(forms_file),
                    scope="shared",
                    handler=original,
                    public=True,
                )
            )
            with override_form_action("_pt_existing", replacement):
                inside = backend.get_meta("_pt_existing")
                assert inside is not None
                assert inside.handler is replacement
            after = backend.get_meta("_pt_existing")
            assert after is not None
            assert after.handler is original
            assert after.file_path == str(forms_file)
            assert "_pt_existing" not in registration_diagnostics.shared_name_collisions
        finally:
            backend.restore(saved)

    def test_no_stale_index_entry_after_exit(self) -> None:
        backend = form_action_manager.default_backend

        def handler() -> str:
            return "ok"

        with override_form_action("_pt_index_probe", handler):
            assert form_action_manager.get_action_url("_pt_index_probe")
        assert backend.get_meta("_pt_index_probe") is None
        with pytest.raises(FormActionNotFoundError):
            form_action_manager.get_action_url("_pt_index_probe")


class TestOverrideComponentBackends:
    """`override_component_backends` swaps the backend list for the block."""

    def test_swaps_backends_during_block(self, tmp_path) -> None:
        root = tmp_path / "c"
        root.mkdir()
        config = {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(root)],
            "COMPONENTS_DIR": "_components",
        }
        with override_component_backends(config):
            assert len(components_manager.backends) == 1
        # After exit, settings_reloaded rebuilds from restored settings.
        assert components_manager.backends


class TestPatchAssetCollector:
    """`patch_asset_collector` swaps the collector factory port and restores it."""

    def test_replaces_factory_and_captures_collector(self) -> None:
        manager = get_asset_manager()
        with patch_asset_collector() as proxy:
            assert isinstance(proxy, AssetCollectorProxy)
            collector = manager.create_collector()
            assert proxy.collector is collector
        assert collector_factory.peek() is None

    def test_a_nested_settings_override_keeps_the_swap(self) -> None:
        sentinel = AssetCollector()
        with patch_asset_collector(lambda: sentinel) as proxy:
            with override_next_settings(ASSET_DISCOVERY_CACHE=False):
                assert get_asset_manager().create_collector() is sentinel
            assert proxy.collector is sentinel

    def test_nested_patches_restore_the_outer_one(self) -> None:
        outer, inner = AssetCollector(), AssetCollector()
        with patch_asset_collector(lambda: outer):
            with patch_asset_collector(lambda: inner):
                assert get_asset_manager().create_collector() is inner
            assert get_asset_manager().create_collector() is outer

    def test_custom_factory(self) -> None:
        sentinel = AssetCollector()
        manager = get_asset_manager()
        with patch_asset_collector(lambda: sentinel) as proxy:
            out = manager.create_collector()
            assert out is sentinel
            assert proxy.collector is sentinel

    def test_a_block_that_builds_nothing_leaves_the_proxy_empty(self) -> None:
        with patch_asset_collector() as proxy:
            assert proxy.collector is None

    def test_restores_after_exception(self) -> None:
        manager = get_asset_manager()
        with pytest.raises(RuntimeError), patch_asset_collector():
            raise _BOOM
        assert collector_factory.peek() is None
        assert isinstance(manager.create_collector(), AssetCollector)
