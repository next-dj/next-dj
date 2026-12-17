from io import StringIO
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings

from tests.support import (
    I18N,
    I18N_PREFIXED_URLCONF,
    USER_URLCONF,
    routed,
    write_page,
    write_tree,
)
from tests.support.cases.intercepts import zone_body


def _show(path: str, **options: str) -> str:
    out = StringIO()
    call_command("showmetadata", path, stdout=out, **options)
    return out.getvalue()


def _intercepted_tree(root: Path) -> dict[str, Path]:
    write_tree(root, pages=())
    return {
        "root": write_page(
            root,
            "",
            "metadata = {'title': 'Home', 'description': 'Site'}\n",
            body="<p>x</p>",
        ),
        "target": write_page(
            root, "photo/[int:pk]", "metadata = {'title': 'Photo'}\n", body="<p>x</p>"
        ),
        "host": write_page(root, "admin", "metadata = {'description': 'Admin'}\n"),
        "intercept": write_page(
            root,
            "admin/(...)photo/[int:pk]",
            "metadata = {'title': 'Peek'}\n",
            body=zone_body("peek"),
        ),
    }


class TestShowMetadataOfAnIntercept:
    """`--zone` shows the intercept serving it, its chain folded over its target."""

    @pytest.mark.parametrize(
        ("options", "shown"),
        [
            pytest.param({}, "target", id="the-target"),
            pytest.param({"zone": "peek"}, "intercept", id="the-intercept"),
        ],
    )
    def test_the_line_of_the_page_shown(
        self, tmp_path, options: dict[str, str], shown: str
    ) -> None:
        files = _intercepted_tree(tmp_path / "pages")

        with routed(tmp_path / "pages"):
            printed = _show("/photo/1/", **options)

        assert printed == (
            f"{files[shown]}\n  description: {files['root']}\n  title: {files[shown]}\n"
        )

    def test_a_zone_no_intercept_serves_is_an_error(self, tmp_path) -> None:
        _intercepted_tree(tmp_path / "pages")

        with (
            routed(tmp_path / "pages"),
            pytest.raises(CommandError, match="No intercept serves the zone 'ghost'"),
        ):
            _show("/photo/1/", zone="ghost")


class TestShowMetadata:
    """`showmetadata` names the source of every key the chain of a page sets."""

    def test_every_key_names_its_segment(self, tmp_path) -> None:
        root = write_tree(tmp_path / "pages", pages=())
        write_page(
            root,
            "",
            "metadata = {'title': 'Home', 'description': 'Site'}\n",
            body="<p>x</p>",
        )
        leaf = write_page(
            root,
            "about",
            "from next.pages import page\n\n"
            "@page.metadata\n"
            "def about_metadata():\n"
            "    return {'title': 'About'}\n",
            body="<p>x</p>",
        )
        with routed(root):
            printed = _show("/about/")
        assert printed == (
            f"{leaf}\n"
            f"  description: {root / 'page.py'}\n"
            f"  title: {root / 'page.py'}\n"
            f"  *: about_metadata in {leaf}\n"
        )

    @pytest.mark.parametrize(
        ("metadata", "source"),
        [
            ({}, "NEXT_FRAMEWORK['SITE']['NAME']"),
            (
                {"DEFAULTS": {"site_name": "Own"}},
                "NEXT_FRAMEWORK['METADATA']['DEFAULTS']",
            ),
        ],
        ids=["site_scope", "defaults"],
    )
    def test_the_site_name_names_the_setting_it_came_from(
        self, tmp_path, metadata, source
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=())
        write_page(root, "", "metadata = {}\n", body="<p>x</p>")
        with routed(root, SITE={"NAME": "Acme"}, METADATA=metadata):
            printed = _show("/")
        assert f"  site_name: {source}\n" in printed

    @pytest.mark.parametrize("prefix", ["en", "de"])
    def test_a_language_prefix_resolves_under_its_language(
        self, tmp_path, prefix
    ) -> None:
        root = write_tree(tmp_path / "pages", pages=())
        home = write_page(root, "", "metadata = {'title': 'Home'}\n", body="<p>x</p>")
        with routed(root, urlconf=I18N_PREFIXED_URLCONF), override_settings(**I18N):
            printed = _show(f"/{prefix}/")
        assert printed.startswith(f"{home}\n")

    def test_an_unrouted_path_is_an_error(self, tmp_path) -> None:
        with (
            routed(write_tree(tmp_path / "pages")),
            pytest.raises(CommandError, match="resolves to no URL"),
        ):
            _show("/nowhere/")

    def test_a_path_of_another_view_is_an_error(self, tmp_path) -> None:
        with (
            routed(write_tree(tmp_path / "pages"), urlconf=USER_URLCONF),
            pytest.raises(CommandError, match="which is no page"),
        ):
            _show("/sitemap.xml")

    @pytest.mark.parametrize(
        ("source", "match"),
        [
            ("metadata = {'title': 1}\n", "metadata key 'title'"),
            (
                (
                    "from next.pages import page\n\n"
                    "metadata = {'title': 'Home'}\n\n"
                    "@page.metadata\n"
                    "def home_metadata():\n"
                    "    return {}\n"
                ),
                "declares both a metadata dict",
            ),
        ],
        ids=["shape", "conflict"],
    )
    def test_a_refused_chain_is_an_error(self, tmp_path, source, match) -> None:
        root = write_tree(tmp_path / "pages", pages=())
        write_page(root, "", source, body="<p>x</p>")
        with routed(root), pytest.raises(CommandError, match=match):
            _show("/")
