import pytest
from django.test import Client

from next.testing import find_form, form_action, hidden_fields
from tests.support import write_app, write_urlconf
from tests.support.urlconfs import SUB_HOST, run_cold, two_hosts, write_ask_page


_POST = """
from django.test import Client

url, data, host = sent
answer = Client(raise_request_exception=False).post(url, data, HTTP_HOST=host)
print(answer.status_code, answer.get("Location"))
"""


@pytest.mark.django_db()
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        pytest.param("z", ["302", "/done/"], id="valid"),
        pytest.param("", ["200", "None"], id="invalid"),
    ],
)
def test_a_form_of_another_urlconf_reaches_its_handler_in_a_fresh_process(
    tmp_path, name, expected
) -> None:
    write_app(tmp_path, "home", {"pages": ("",)})
    write_app(tmp_path, "subs", {"link": ()})
    write_ask_page(tmp_path / "subs" / "link", "form")
    main = write_urlconf(tmp_path, "cold_home_urls", 'path("", include("next.urls"))')
    sub = write_urlconf(
        tmp_path,
        "cold_subs_urls",
        'path("link/", pages("subs", "link", namespace="link"))',
        'path("", include("next.urls"))',
    )

    with two_hosts(tmp_path, "home", "subs", main=main, sub=sub):
        page = Client().get("/link/form/", HTTP_HOST=SUB_HOST)
        form = find_form(page.content.decode())
        data = {**hidden_fields(form), "name": name}
        completed = run_cold(tmp_path, _POST, [form_action(form), data, SUB_HOST])

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split() == expected
