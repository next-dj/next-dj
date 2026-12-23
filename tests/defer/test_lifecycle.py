from pathlib import Path

import pytest

from next.defer.tokens.carrier import CARRIERS
from tests.support import routed, write_page


pytestmark = pytest.mark.django_db()


@pytest.mark.parametrize("carrier", CARRIERS)
@pytest.mark.parametrize(
    ("query", "shown"),
    [
        pytest.param("q=1&_nb=t", "q=1&amp;_nb=t", id="beside-another"),
        pytest.param("_nb=t", "_nb=t", id="alone"),
    ],
)
def test_a_document_url_carrying_the_token_field_is_served_as_sent(
    tmp_path: Path, carrier: str, query: str, shown: str, client
) -> None:
    root = tmp_path / "pages"
    write_page(root, "docs", "", body="<p>{{ request.get_full_path }}</p>")
    with routed(root, DEFER={"TOKENS": {"OPTIONS": {"CARRIER": carrier}}}):
        response = client.get(f"/docs/?{query}")
    assert response.status_code == 200
    assert f"<p>/docs/?{shown}</p>" in response.content.decode()
