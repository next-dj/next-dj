from next.bridge.checks import check_bridge_settings
from tests.support.checks import written


class TestBridgeSettings:
    """`check_bridge_settings` reports `BRIDGE` misfits."""

    def test_silent_without_the_scope(self) -> None:
        with written({}):
            assert check_bridge_settings() == []

    def test_unknown_keys_and_misfits_are_named(self) -> None:
        with written({"BRIDGE": {"WAIT": 1, "DEADLINE": 0}}):
            unknown, misfit = check_bridge_settings()
        assert unknown.id == "next.conf.E001"
        assert unknown.msg.startswith("NEXT_FRAMEWORK['BRIDGE'] has unknown keys")
        assert misfit.id == "next.conf.E005"
        assert misfit.msg.startswith("NEXT_FRAMEWORK['BRIDGE']['DEADLINE'] must be")
