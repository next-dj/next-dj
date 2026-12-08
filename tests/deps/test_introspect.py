from typing import Annotated, Literal

import pytest

from next.deps.introspect import union_arms


class TestUnionArms:
    """Both spellings of a union read as their arms, on every supported Python."""

    @pytest.mark.parametrize(
        ("annotation", "arms"),
        [
            (int | None, (int, type(None))),
            (Literal["a"] | None, (Literal["a"], type(None))),
            (Annotated[int, "x"] | str, (Annotated[int, "x"], str)),
        ],
        ids=["types_union", "literal_union", "annotated_union"],
    )
    def test_a_union_gives_its_arms(self, annotation: object, arms: tuple) -> None:
        assert union_arms(annotation) == arms

    @pytest.mark.parametrize(
        "annotation", [int, Literal["a"], list[int], None], ids=str
    )
    def test_any_other_annotation_gives_none(self, annotation: object) -> None:
        assert union_arms(annotation) is None
