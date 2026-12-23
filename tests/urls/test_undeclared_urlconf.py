import sys
import uuid
from pathlib import Path
from types import ModuleType

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.test import Client
from django.urls import include, path

from next.urls import pages
from next.urls.errors import UndeclaredUrlconfError
from tests.support import write_app, write_urlconf
from tests.support.urlconfs import SUB_HOST, submitted, two_hosts, write_ask_page


pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("form_registries")]

_NEXT_URLS = 'path("", include("next.urls"))'
_LINK_TREE = 'path("link/", pages("subs", "link", namespace="link"))'


def _link_app(root: Path) -> None:
    write_app(root, "subs", {"link": ()})
    write_ask_page(root / "subs" / "link", "form")


class TestUndeclaredUrlconf:
    """A tree answers only while some declared URLconf mounts it."""

    @pytest.mark.parametrize(
        "declared",
        [
            pytest.param((), id="none-declared"),
            pytest.param(("undeclared_main_urls",), id="another-declared"),
        ],
    )
    def test_a_tree_no_declared_urlconf_mounts_raises(self, tmp_path, declared) -> None:
        _link_app(tmp_path)
        main = write_urlconf(tmp_path, "undeclared_main_urls", _NEXT_URLS)
        sub = write_urlconf(tmp_path, "undeclared_sub_urls", _LINK_TREE, _NEXT_URLS)
        client = Client()

        with (
            two_hosts(tmp_path, "subs", main=main, sub=sub, declared=declared),
            pytest.raises(UndeclaredUrlconfError, match="URLCONFS") as caught,
        ):
            client.get("/link/form/", HTTP_HOST=SUB_HOST)

        assert isinstance(caught.value, ImproperlyConfigured)

    @pytest.mark.parametrize(
        "prefix",
        [
            pytest.param("link/", id="same-prefix"),
            pytest.param("tenant/", id="another-prefix"),
        ],
    )
    def test_a_dynamic_urlconf_over_a_declared_tree_dispatches(
        self, tmp_path, monkeypatch, prefix
    ) -> None:
        _link_app(tmp_path)
        main = write_urlconf(tmp_path, "dynamic_main_urls", _NEXT_URLS)
        declared = write_urlconf(
            tmp_path, "dynamic_declared_urls", _LINK_TREE, _NEXT_URLS
        )
        dynamic = ModuleType(f"dynamic_urls_{uuid.uuid4().hex}")
        monkeypatch.setitem(sys.modules, dynamic.__name__, dynamic)

        with two_hosts(
            tmp_path, "subs", main=main, sub=dynamic.__name__, declared=[declared]
        ):
            dynamic.urlpatterns = [
                path(prefix, pages("subs", "link", namespace="link")),
                path("", include("next.urls")),
            ]
            response = submitted(Client(), f"/{prefix}form/", host=SUB_HOST)

        assert response.status_code == 302
        assert response["Location"] == "/done/"
