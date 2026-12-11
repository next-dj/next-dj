from operator import attrgetter

import pytest

from next.compression.negotiation import MAX_HEADER, negotiate, parse_accept_encoding
from tests.support.cases.compression import NEGOTIATION_CASES, NegotiationCase


@pytest.mark.parametrize("case", NEGOTIATION_CASES, ids=attrgetter("id"))
def test_negotiate(case: NegotiationCase) -> None:
    assert negotiate(case.header, case.offered) == case.expected


class TestParse:
    """`parse_accept_encoding` reads codings and weights and never raises."""

    def test_weights_in_header_order(self) -> None:
        assert parse_accept_encoding("gzip;q=0.5, br, *;q=0") == (
            ("gzip", 0.5),
            ("br", 1.0),
            ("*", 0.0),
        )

    @pytest.mark.parametrize("header", ["\x00\xff", ";;;", "q=1", "=", "a;b;c=d"])
    def test_malformed_input_never_raises(self, header: str) -> None:
        assert isinstance(parse_accept_encoding(header), tuple)

    def test_a_long_header_drops_the_element_the_cut_splits(self) -> None:
        header = "a" * (MAX_HEADER - 6) + ", br;q=0, gzip"
        assert parse_accept_encoding(header) == (("a" * (MAX_HEADER - 6), 1.0),)
        assert negotiate(header, ("br", "gzip")) is None

    def test_a_short_header_is_read_whole(self) -> None:
        assert len(parse_accept_encoding("gzip, br")) == 2
