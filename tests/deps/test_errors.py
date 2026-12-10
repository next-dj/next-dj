import copy

import pytest
from django.core.exceptions import ImproperlyConfigured

from next.deps import (
    UnansweredParameterError,
    UnboundObjectError,
    UnknownDependencyError,
)
from next.deps.errors import ATTRIBUTED


class TestAttributed:
    def test_both_errors_that_name_their_callable_are_listed(self) -> None:
        assert (UnknownDependencyError, UnansweredParameterError) == ATTRIBUTED
        assert all(hasattr(error, "attribute_to") for error in ATTRIBUTED)


class TestUnboundObjectError:
    """The error names the declaration that would supply the missing source."""

    @pytest.mark.parametrize(
        ("available", "captured"),
        [(("slug", "id"), "(captured: id, slug)"), ((), "(captured: none)")],
        ids=["captured", "none"],
    )
    def test_a_missing_kwarg_lists_what_the_route_captured(
        self, available: tuple[str, ...], captured: str
    ) -> None:
        error = UnboundObjectError("post", "post", available=available)
        assert str(error) == (
            f'DObject parameter "post" finds no URL kwarg "post" {captured}. It '
            "reads the kwarg named like itself, so rename it after a captured segment."
        )
        assert (error.param_name, error.key, error.parent) == ("post", "post", False)

    def test_a_missing_parent_points_at_an_inherited_context(self) -> None:
        error = UnboundObjectError("comment", "post", parent=True, available=("id",))
        assert str(error) == (
            'DObject parameter "comment" finds no "post" in the context it resolves '
            'in. Declare @context("post", inherit_context=True) in an ancestor '
            "page.py, since a form handler or hook resolves with no page context."
        )
        assert (error.param_name, error.key, error.parent) == ("comment", "post", True)

    def test_it_is_a_configuration_error(self) -> None:
        assert isinstance(UnboundObjectError("post", "post"), ImproperlyConfigured)


def _owner(title) -> None:
    return None


class TestUnansweredParameterError:
    """The error names the parameter, its owner once known, and a near-miss name."""

    def test_an_unowned_error_advises_the_three_ways_out(self) -> None:
        error = UnansweredParameterError("title")
        assert str(error) == (
            'Parameter "title" has no default, and no provider fills it here. Rename '
            "it after a context key or URL kwarg the call receives, annotate it with "
            "a marker, or give it a default."
        )

    def test_the_first_owner_named_stays(self) -> None:
        error = UnansweredParameterError("title", offered=("titles", "title"))
        error.attribute_to(_owner)
        error.attribute_to(print)
        assert error.func is _owner
        assert error.suggestion == "titles"
        assert str(error).endswith('Did you mean "titles"?')
        assert '"_owner"' in str(error)

    def test_it_rebuilds_from_its_args_and_reads_as_a_lookup(self) -> None:
        error = UnansweredParameterError("title")
        assert isinstance(error, LookupError)
        assert copy.copy(error).param_name == "title"
