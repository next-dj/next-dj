import gzip
from io import StringIO

import pytest
from django.core.management import call_command
from django.urls import NoReverseMatch, reverse
from myapp.models import Item

from next.testing import assert_metadata, find_anchor
from next.urls import page_reverse


PAGE = "/myapp/"
SIGN_IN = "/login/"

pytestmark = pytest.mark.django_db


def test_the_home_page_is_public(next_client) -> None:
    response = next_client.get("/")
    assert response.status_code == 200
    assert b"It works" in response.content


def test_a_page_leaves_compressed_for_a_client_that_accepts_it(next_client) -> None:
    response = next_client.get("/", headers={"Accept-Encoding": "gzip"})
    assert response["Content-Encoding"] == "gzip"
    assert "Accept-Encoding" in response["Vary"]
    assert b"It works" in gzip.decompress(response.content)


def test_the_main_nav_marks_the_page_on_screen(next_client, alice) -> None:
    next_client.force_login(alice)
    home = next_client.get("/").content.decode()
    items = next_client.get(PAGE).content.decode()
    assert 'aria-current="page"' in find_anchor(home, href="/", text="Home")
    assert "data-next-current" not in find_anchor(home, href=PAGE, text="My items")
    assert 'aria-current="page"' in find_anchor(items, href=PAGE, text="My items")
    assert "data-next-current" not in find_anchor(items, href="/", text="Home")


def test_the_head_folds_the_site_defaults(next_client) -> None:
    assert_metadata(
        next_client.get("/"),
        title="Next.dj example template",
        description=(
            "A next.dj starter with one page root, the shared UI kit and one test."
        ),
        viewport="width=device-width, initial-scale=1",
        robots=None,
    )


def test_static_names_resolve_to_urls(next_client) -> None:
    body = next_client.get("/").content.decode()
    assert (
        '<link data-next-asset="page" rel="stylesheet" '
        'href="/static/shared/css/tokens.css?v=v1">'
    ) in body
    assert '<script type="module" src="/static/shared/js/base.mjs?v=v1">' in body
    assert (
        '<link rel="icon" href="https://template.example/static/home/icon.svg" '
        'type="image/svg+xml">'
    ) in body


def test_the_route_map_names_each_page_and_its_access() -> None:
    out = StringIO()
    call_command("routes", stdout=out)
    _header, *lines = out.getvalue().splitlines()
    rows = {line.split()[0]: line.split()[1:] for line in lines}
    assert rows["/"] == ["next:page_", "home/pages/page.py", "public"]
    assert rows[PAGE] == ["myapp:page_", "myapp/pages/page.py", "login", "(default)"]


def test_the_app_tree_answers_under_its_prefix() -> None:
    assert page_reverse(namespace="myapp") == PAGE
    assert reverse("myapp:page_") == PAGE
    with pytest.raises(NoReverseMatch):
        reverse("next:page_myapp")


def test_an_anonymous_visitor_is_sent_to_sign_in(next_client) -> None:
    response = next_client.get(PAGE)
    assert response.status_code == 302
    assert response["Location"] == f"{SIGN_IN}?next={PAGE}"


def test_a_plain_user_signs_in_and_lands_on_the_page_asked_for(
    next_client, alice
) -> None:
    form = next_client.get(f"{SIGN_IN}?next={PAGE}").content.decode()
    assert f'<input type="hidden" name="next" value="{PAGE}">' in form
    response = next_client.post_action(
        "sign_in",
        {"username": "alice", "password": "secret", "next": PAGE},
        origin=SIGN_IN,
    )
    assert response.status_code == 302
    assert response["Location"] == PAGE
    assert next_client.get(PAGE).status_code == 200


def test_a_wrong_password_rerenders_the_form_with_its_error(next_client, alice) -> None:
    response = next_client.post_action(
        "sign_in",
        {"username": "alice", "password": "wrong", "next": PAGE},
        origin=f"{SIGN_IN}?next={PAGE}",
    )
    assert response.status_code == 200
    form = response.content.decode()
    assert 'role="alert"' in form
    assert f'<input type="hidden" name="next" value="{PAGE}">' in form
    assert next_client.get(PAGE).status_code == 302


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example/x", ""])
def test_sign_in_ignores_a_target_off_this_host(next_client, alice, target) -> None:
    form = next_client.get(SIGN_IN, {"next": target}).content.decode()
    assert '<input type="hidden" name="next" value="/">' in form
    response = next_client.post_action(
        "sign_in",
        {"username": "alice", "password": "secret", "next": target},
        origin=SIGN_IN,
    )
    assert response["Location"] == "/"


def test_the_page_lists_only_the_visitors_items(
    next_client, alice, mine, theirs
) -> None:
    next_client.force_login(alice)
    body = next_client.get(PAGE).content.decode()
    assert "Mine" in body
    assert "Theirs" not in body


def test_the_form_creates_an_item_for_the_visitor(next_client, alice) -> None:
    next_client.force_login(alice)
    response = next_client.post_action(
        "create_item_form", {"title": "Posted"}, origin=PAGE
    )
    assert response.status_code == 302
    assert response["Location"] == PAGE
    assert Item.objects.filter(owner=alice, title="Posted").exists()


def test_the_admin_adds_through_the_service(next_client, superuser) -> None:
    next_client.force_login(superuser)
    response = next_client.post("/admin/myapp/item/add/", {"title": "From admin"})
    assert response.status_code == 302
    assert Item.objects.get().owner == superuser


def test_the_admin_renames_through_the_service(next_client, superuser) -> None:
    next_client.force_login(superuser)
    next_client.post("/admin/myapp/item/add/", {"title": "Old"})
    item = Item.objects.get()
    url = f"/admin/myapp/item/{item.pk}/change/"
    assert next_client.post(url, {"title": "New"}).status_code == 302
    item.refresh_from_db()
    assert item.title == "New"


def test_the_admin_lists_the_items_the_superuser_sees(
    next_client, superuser, mine, theirs
) -> None:
    next_client.force_login(superuser)
    body = next_client.get("/admin/myapp/item/").content.decode()
    assert "Mine" in body
    assert "Theirs" in body
