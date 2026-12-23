from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from next.pages.loaders import load_page_module
from next.pages.protocol import page_protocol
from tests.support import write_page_chain


_PAGE = "from next.pages import page\n\n"
_OUT = f"{_PAGE}page.protocol(enabled=False)\n"
_BACK = f"{_PAGE}page.protocol(enabled=True)\n"


@pytest.mark.usefixtures("fresh_declarations")
class TestPageProtocol:
    """The closest call at or above a page decides, and a page of none is in."""

    @pytest.mark.parametrize(
        ("sources", "spoken"),
        [
            pytest.param([_PAGE], [True], id="undeclared"),
            pytest.param([_OUT, _PAGE], [False, False], id="below"),
            pytest.param([_PAGE, _OUT], [True, False], id="never-above"),
            pytest.param([_OUT, _BACK, _PAGE], [False, True, True], id="brought-back"),
        ],
    )
    def test_each_page_of_a_chain(
        self, tmp_path: Path, sources: list[str], spoken: list[bool]
    ) -> None:
        named = [(f"level{depth}", source) for depth, source in enumerate(sources)]
        chain = write_page_chain(tmp_path, named)
        assert [page_protocol(page_file) for page_file in chain] == spoken

    @pytest.mark.parametrize("value", ["0", "None", "'no'"])
    def test_a_value_that_is_no_bool_raises_on_load(
        self, tmp_path: Path, value: str
    ) -> None:
        (page_file,) = write_page_chain(
            tmp_path, [("level", f"{_PAGE}page.protocol(enabled={value})\n")]
        )
        module, error = load_page_module(page_file)
        assert module is None
        assert isinstance(error.__cause__, ImproperlyConfigured)
        assert str(error.__cause__) == (
            f"page.protocol() in {page_file} declares nothing, since enabled must be True or False, got {value}."
        )
        assert page_protocol(page_file) is True
