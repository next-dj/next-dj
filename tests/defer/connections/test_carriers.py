import pytest
from django.db import connection

from next.defer import DeadlineCarrier, NoDeadline, SessionDeadline, TransactionDeadline
from next.defer.manager import DeferManager
from tests.defer.connections.shared import defer


class TestCarriers:
    """Each carrier says where the deadline reaches and what it sets there."""

    @pytest.mark.parametrize(
        ("carrier", "standalone"),
        [(SessionDeadline, True), (TransactionDeadline, False), (NoDeadline, False)],
    )
    def test_only_the_session_carrier_arms_a_bare_connection(
        self, carrier: type[DeadlineCarrier], *, standalone: bool
    ) -> None:
        assert carrier.standalone is standalone

    def test_the_none_carrier_reaches_nothing_and_sets_nothing(self) -> None:
        carrier = NoDeadline({"OPTIONS": {"KEPT": 1}})
        assert carrier.options == {"KEPT": 1}
        assert not carrier.reaches(connection)
        assert carrier.arm(connection, 50) is None
        carrier.join(connection, 50)
        carrier.disarm(connection, None)

    def test_the_transaction_carrier_arms_nothing_outside_a_transaction(self) -> None:
        carrier = TransactionDeadline()
        assert carrier.arm(connection, 50) is None
        carrier.disarm(connection, None)


class TestCarrierSetting:
    """The manager builds the carrier the settings name, the session one by default."""

    def test_the_default_is_the_session_carrier(self) -> None:
        manager = DeferManager()
        try:
            assert type(manager.carrier()) is SessionDeadline
        finally:
            manager.reset()

    def test_the_settings_name_another_carrier(self) -> None:
        manager = DeferManager()
        with defer(DEADLINE_CARRIER={"BACKEND": "next.defer.NoDeadline"}):
            try:
                assert type(manager.carrier()) is NoDeadline
            finally:
                manager.reset()
