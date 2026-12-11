import pytest
from django.core.exceptions import ImproperlyConfigured

from next.conf.bridge import SHAPE, bridge_settings, read_settings
from next.conf.defaults import DEFAULTS
from next.conf.shapes import Shape
from next.testing import override_next_settings


class TestReadSettings:
    """`read_settings` answers the deadline, the default for an omitted one."""

    def test_the_default(self) -> None:
        assert read_settings({}).deadline == 30.0

    def test_the_shape_covers_every_default_key(self) -> None:
        assert set(SHAPE.keys) == set(DEFAULTS["BRIDGE"])

    def test_a_written_duration_is_read(self) -> None:
        assert read_settings({"DEADLINE": "500ms"}).deadline == 0.5

    def test_none_lifts_the_bound(self) -> None:
        assert read_settings({"DEADLINE": None}).deadline is None

    def test_a_misfit_raises_naming_the_value(self) -> None:
        with pytest.raises(ImproperlyConfigured) as raised:
            read_settings({"DEADLINE": 0})
        assert "NEXT_FRAMEWORK['BRIDGE']['DEADLINE'] must be" in str(raised.value)


@pytest.mark.parametrize(
    ("value", "usable"),
    [(None, True), (1, True), ("2s", True), (0, False), (-1, False), ("soon", False)],
)
def test_the_deadline_shape(value: object, usable) -> None:
    shape = SHAPE.keys["DEADLINE"]
    assert isinstance(shape, Shape)
    assert shape.usable(value) is usable


def test_the_read_is_held_until_the_mapping_moves() -> None:
    first = bridge_settings()
    assert bridge_settings() is first
    with override_next_settings(BRIDGE={"DEADLINE": 3}):
        assert bridge_settings().deadline == 3.0
    assert bridge_settings().deadline == 30.0
