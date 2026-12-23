import pytest
from django.test import Client

from tests.support import write_app, write_page
from tests.support.access import PAGE_HEAD
from tests.support.urlconfs import two_languages, write_language_urlconf


_LINK = '<a href="/fr/sheet/1/" data-next-layer="sheet">open</a>'
_SHEET = '{% zone "sheet" %}<form>sheet {{ pk }}</form>{% endzone %}'
_STASH = '<template data-next-layer="sheet"><p>loading</p></template>'


@pytest.mark.django_db()
@pytest.mark.parametrize(
    "earlier",
    [pytest.param((), id="cold"), pytest.param(("en", "en"), id="after-english")],
)
def test_a_french_page_carries_the_loading_ui_of_its_layer(tmp_path, earlier) -> None:
    tree = write_app(tmp_path, "sheets", {"pages": ()}) / "pages"
    write_page(tree, "home", PAGE_HEAD, body=_LINK)
    write_page(tree, "sheet/[int:pk]", PAGE_HEAD, body=_SHEET)
    (tree / "sheet" / "[int:pk]" / "loading.sheet.djx").write_text("<p>loading</p>")
    urlconf = write_language_urlconf(tmp_path, 'path("", include("next.urls"))')
    client = Client()

    with two_languages(tmp_path, "sheets", urlconf=urlconf):
        for code in earlier:
            client.get(f"/{code}/home/")
        html = client.get("/fr/home/").content.decode()

    assert _STASH + _LINK in html
