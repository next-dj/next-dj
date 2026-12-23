from collections.abc import Iterator

import pytest
from django.test import override_settings
from django.urls import get_urlconf, set_urlconf

from next.checks.urlconfs import (
    active_urlconf,
    in_urlconf,
    several_urlconfs,
    urlconf_name,
)


_DOWN = "the check is down"


@pytest.fixture()
def held(request: pytest.FixtureRequest) -> Iterator[str | None]:
    set_urlconf(request.param)
    yield request.param
    set_urlconf(None)


@pytest.mark.parametrize(
    "held",
    [pytest.param(None, id="none"), pytest.param("held_urls", id="another")],
    indirect=True,
)
class TestActiveUrlconf:
    """The block runs in the URLconf it names and leaves the one before it active."""

    def test_a_block_that_ends(self, held) -> None:
        with active_urlconf("inner_urls"):
            inside = get_urlconf()

        assert (inside, get_urlconf()) == ("inner_urls", held)

    def test_a_block_that_raises(self, held) -> None:
        with pytest.raises(ValueError, match=_DOWN), active_urlconf("inner_urls"):
            raise ValueError(_DOWN)

        assert get_urlconf() == held


class TestUrlconfNames:
    """A message names a URLconf only while the project serves several."""

    @pytest.mark.parametrize(
        ("listed", "several", "name", "spelled", "place"),
        [
            pytest.param(
                [], False, "ROOT_URLCONF", "ROOT_URLCONF 'main_urls'", "", id="lone"
            ),
            pytest.param(
                ["main_urls"],
                False,
                "ROOT_URLCONF",
                "ROOT_URLCONF 'main_urls'",
                "",
                id="root-listed-again",
            ),
            pytest.param(
                ["sub_urls"],
                True,
                "the URLconf 'main_urls'",
                "the URLconf 'main_urls'",
                " in the URLconf 'main_urls'",
                id="several",
            ),
        ],
    )
    def test_the_words_for_a_served_one(
        self, listed, several, name, spelled, place
    ) -> None:
        with override_settings(
            ROOT_URLCONF="main_urls", NEXT_FRAMEWORK={"URLCONFS": listed}
        ):
            words = (
                several_urlconfs(),
                urlconf_name("main_urls"),
                urlconf_name("main_urls", path=True),
                in_urlconf("main_urls"),
            )

        assert words == (several, name, spelled, place)

    @pytest.mark.parametrize("urlconf", [None, ""], ids=["none", "empty"])
    def test_a_finding_outside_every_urlconf_has_no_place(self, urlconf) -> None:
        with override_settings(
            ROOT_URLCONF="main_urls", NEXT_FRAMEWORK={"URLCONFS": ["sub_urls"]}
        ):
            assert in_urlconf(urlconf) == ""
