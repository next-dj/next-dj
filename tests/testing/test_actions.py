from pathlib import Path

import pytest
from django.http import HttpResponse
from django.test import override_settings

from next.forms import (
    ActionRegistration,
    FormActionNotFoundError,
    RegistryFormActionBackend,
)
from next.testing import (
    NextClient,
    build_form_for,
    override_form_action,
    resolve_action_url,
)
from tests.forms.actions import SimpleForm
from tests.support import (
    isolated_form_registries,
    routed,
    write_app,
    write_page,
    write_urlconf,
)
from tests.support.forms import serve_form_backends
from tests.support.urlconfs import two_hosts, write_ask_page


class TestResolveActionUrl:
    """resolve_action_url delegates to the global manager."""

    def test_returns_url_for_registered_action(self) -> None:
        url = resolve_action_url("simple_form")
        assert "_next/form/" in url

    def test_raises_for_unknown_action(self) -> None:
        with pytest.raises(FormActionNotFoundError, match="Unknown form action"):
            resolve_action_url("nonexistent_zz")

    def test_an_action_of_a_page_no_request_imported(self, tmp_path: Path) -> None:
        root = tmp_path / "pages"
        write_page(
            root,
            "unvisited",
            "from next.forms import action\n\n\n"
            '@action("unvisited_ping")\n'
            "def unvisited_ping():\n"
            "    return None\n",
        )
        with isolated_form_registries(), routed(root):
            assert "_next/form/" in resolve_action_url("unvisited_ping")

    @pytest.mark.parametrize("paged", [False, True], ids=["bare-name", "by-page"])
    def test_the_urlconf_the_address_reverses_in(self, tmp_path: Path, paged) -> None:
        write_app(tmp_path, "home", {"pages": ()})
        page = write_ask_page(tmp_path / "home" / "pages", "ask")
        main = write_urlconf(tmp_path, "act_urls", 'path("", include("next.urls"))')
        sub = write_urlconf(
            tmp_path, "deep_act_urls", 'path("deep/", include("next.urls"))'
        )
        picked = {"page": page} if paged else {}

        with (
            isolated_form_registries(),
            two_hosts(tmp_path, "home", main=main, sub=sub),
        ):
            address = resolve_action_url("ask_name", **picked)
            deep = NextClient().get_action_url("ask_name", **picked, urlconf=sub)

        assert address.startswith("/_next/form/")
        assert deep == f"/deep{address}"


class TestResolveActionUrlByPage:
    """`page` picks one of the same-named actions that pages scope to themselves."""

    def test_a_bare_name_several_pages_declare_is_refused(self, twins: Path) -> None:
        with pytest.raises(LookupError, match="several files") as caught:
            resolve_action_url("twin")
        message = str(caught.value)
        assert str(twins / "create" / "page.py") in message
        assert str(twins / "edit" / "page.py") in message
        assert "page=" in message

    def test_the_directory_and_the_file_name_one_page(self, twins: Path) -> None:
        by_directory = resolve_action_url("twin", page=twins / "create")
        by_file = resolve_action_url("twin", page=str(twins / "create" / "page.py"))
        assert by_directory == by_file
        assert by_directory != resolve_action_url("twin", page=twins / "edit")

    def test_a_relative_page_reads_from_the_base_dir(self, twins: Path) -> None:
        expected = resolve_action_url("twin", page=twins / "edit")
        with override_settings(BASE_DIR=twins.parent):
            assert resolve_action_url("twin", page="pages/edit") == expected
        with override_settings(BASE_DIR=str(twins.parent)):
            assert resolve_action_url("twin", page=Path("pages/edit")) == expected

    def test_without_a_base_dir_a_relative_page_reads_from_the_cwd(
        self, twins: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        expected = resolve_action_url("twin", page=twins / "edit")
        monkeypatch.chdir(twins.parent)
        with override_settings(BASE_DIR=None):
            assert resolve_action_url("twin", page="pages/edit") == expected

    def test_a_page_already_imported_answers_at_once(self, twins: Path) -> None:
        first = resolve_action_url("twin", page=twins / "edit")
        assert resolve_action_url("twin", page=twins / "edit") == first

    def test_a_page_without_the_action_raises(self, twins: Path) -> None:
        with pytest.raises(FormActionNotFoundError) as caught:
            resolve_action_url("twin", page=twins)
        assert caught.value.page_path == str(twins / "page.py")
        assert caught.value.suggestions == ()
        assert caught.value.declared_in == (
            str(twins / "create" / "page.py"),
            str(twins / "edit" / "page.py"),
        )

    def test_an_override_owns_the_bare_name(self, twins: Path) -> None:
        resolve_action_url("twin", page=twins / "edit")
        with override_form_action("twin", lambda: HttpResponse("stub")):
            assert "_next/form/" in resolve_action_url("twin")


class TestBuildFormFor:
    """build_form_for instantiates the form class stored for an action."""

    def test_returns_form_with_data(self) -> None:
        form = build_form_for("simple_form", {"name": "Bob", "email": ""})
        assert isinstance(form, SimpleForm)
        assert form.is_bound
        assert form.is_valid()

    def test_raises_for_unknown_action(self) -> None:
        with pytest.raises(
            FormActionNotFoundError, match="Unknown form action"
        ) as excinfo:
            build_form_for("nonexistent_zz")
        assert excinfo.value.suggestions == ()
        assert "Closest matches" not in str(excinfo.value)

    def test_unknown_action_carries_close_match_suggestions(self) -> None:
        with pytest.raises(FormActionNotFoundError) as excinfo:
            build_form_for("simple_frm")
        assert "simple_form" in excinfo.value.suggestions
        assert "Closest matches" in str(excinfo.value)

    def test_raises_when_action_has_no_form_class(self) -> None:
        with pytest.raises(LookupError, match="without a form_class") as excinfo:
            build_form_for("test_no_form")  # form-less action
        message = str(excinfo.value)
        assert "handler-only" in message
        assert "resolve_action_url" in message
        assert "test client" in message

    def test_raises_for_wizard_action(self, monkeypatch) -> None:
        registry = RegistryFormActionBackend()
        registry.register_action(
            ActionRegistration(
                name="signup_wizard",
                file_path="/fake/myapp/page.py",
                scope="page",
                wizard_class=type("SignupWizardStub", (), {}),
                public=True,
            )
        )
        serve_form_backends(monkeypatch, registry)
        with pytest.raises(LookupError, match="without a form_class"):
            build_form_for("signup_wizard")
