from types import ModuleType

import pytest

import next.partial
import next.partial.envelope
import next.partial.errors
import next.partial.patches
from next.partial import (
    Asset,
    Envelope,
    ForeignPageNotAuthorizedError,
    FormMeta,
    Patch,
    Patches,
    PatchResponse,
    UnknownZoneError,
)


_CURATED = frozenset(
    {
        "Asset",
        "Envelope",
        "ForeignPageNotAuthorizedError",
        "FormMeta",
        "FormShaper",
        "JsonPartialProtocolBackend",
        "KeysetPager",
        "LayerHrefWithoutZoneError",
        "NumberPager",
        "OriginUnavailableError",
        "PagedRows",
        "Pager",
        "Paging",
        "Patch",
        "PartialProtocolBackend",
        "PatchEventStream",
        "PatchResponse",
        "PatchValueError",
        "Patches",
        "WindowPlan",
        "StreamMeta",
        "UndeclaredReadError",
        "UnknownZoneError",
        "Window",
        "ZoneRenderResult",
        "checks",
        "in_layer",
        "is_partial_request",
        "partial_intent",
        "register_patch_op",
        "render_zone",
        "shape_partial",
        "signals",
        "zone_requested",
    }
)


class TestCuratedSurface:
    """`next.partial.__all__` is the frozen curated surface."""

    def test_all_matches_curated_set(self) -> None:
        assert frozenset(next.partial.__all__) == _CURATED

    def test_all_has_no_duplicates(self) -> None:
        assert len(next.partial.__all__) == len(set(next.partial.__all__))

    @pytest.mark.parametrize("name", sorted(_CURATED))
    def test_every_curated_name_resolves(self, name: str) -> None:
        assert getattr(next.partial, name) is not None


class TestFacadeIsAll:
    """The facade carries exactly the names `__all__` exports, beside its submodules."""

    def test_no_public_name_sits_on_the_facade_outside_all(self) -> None:
        stray = {
            name
            for name, value in vars(next.partial).items()
            if not name.startswith("_")
            and not isinstance(value, ModuleType)
            and name not in next.partial.__all__
        }
        assert stray == set()


class TestFrozenImportPaths:
    """Value objects and public errors import from the aggregator facade.

    The facade is the frozen path, so names are pinned on `next.partial`.
    """

    def test_value_objects_import_from_facade(self) -> None:
        assert Patch is next.partial.envelope.Patch
        assert Envelope is next.partial.envelope.Envelope
        assert Asset is next.partial.envelope.Asset
        assert FormMeta is next.partial.envelope.FormMeta
        assert Patches is next.partial.patches.Patches
        assert PatchResponse is next.partial.patches.PatchResponse

    def test_public_errors_import_from_facade(self) -> None:
        assert (
            ForeignPageNotAuthorizedError
            is next.partial.errors.ForeignPageNotAuthorizedError
        )
        assert UnknownZoneError is not None
