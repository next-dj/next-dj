import pytest
from django.test import override_settings

from next.seo.checks import check_seo_settings
from tests.support import check_ids, write_packaged_robots, write_robots
from tests.support.checks import written


DEFAULT = {"BACKEND": "next.seo.PageTreeSitemapBackend", "OPTIONS": {}}


def _check(scope: object) -> list:
    with override_settings(NEXT_FRAMEWORK={"SEO": scope}):
        return check_seo_settings()


class TestSeoSettings:
    """The `SEO` scope names known keys and usable sitemap backends."""

    def test_the_default_list_passes(self) -> None:
        assert _check({"SITEMAP_BACKENDS": [DEFAULT]}) == []
        assert _check({}) == []

    def test_a_tuple_passes_and_its_entries_are_checked(self) -> None:
        assert _check({"SITEMAP_BACKENDS": (DEFAULT,)}) == []
        messages = _check({"SITEMAP_BACKENDS": (DEFAULT, {"BACKEND": "nope.Nope"})})
        assert check_ids(messages) == ["next.seo.E013"]

    def test_no_scope_or_a_wrong_scope_type_is_left_to_the_settings_check(self) -> None:
        with override_settings(NEXT_FRAMEWORK={}):
            assert check_seo_settings() == []
        with written({"SEO": ["x"]}):
            assert check_seo_settings() == []
        with override_settings(NEXT_FRAMEWORK="junk"):
            assert check_seo_settings() == []

    def test_an_unknown_key_is_an_error(self) -> None:
        messages = _check({"SITEMAPS": []})
        assert check_ids(messages) == ["next.conf.E001"]
        assert "NEXT_FRAMEWORK['SEO'] has unknown keys 'SITEMAPS'" in messages[0].msg

    @pytest.mark.parametrize(
        ("value", "shown"),
        [({"BACKEND": "x"}, "a dict"), (["next.seo.PageTreeSitemapBackend"], "a list")],
        ids=["mapping", "string-entry"],
    )
    def test_a_backend_list_of_the_wrong_shape_is_an_error(self, value, shown) -> None:
        messages = _check({"SITEMAP_BACKENDS": value})
        assert check_ids(messages) == ["next.seo.E013"]
        assert messages[0].msg == (
            "NEXT_FRAMEWORK['SEO']['SITEMAP_BACKENDS'] must be a list or a tuple of "
            f"mappings, one per backend, got {shown}."
        )

    @pytest.mark.parametrize(
        ("value", "shown"),
        [(1, "1"), (["config.robots"], "a list"), ("", "''")],
        ids=["int", "list", "empty"],
    )
    def test_a_robots_value_of_the_wrong_shape_is_an_error(self, value, shown) -> None:
        messages = _check({"ROBOTS": value})
        assert check_ids(messages) == ["next.conf.E005"]
        assert messages[0].msg.startswith(
            "NEXT_FRAMEWORK['SEO']['ROBOTS'] must be a dotted module path or None, "
            f"got {shown}."
        )

    @pytest.mark.parametrize(
        "dotted", ["absent_robots_name", "absent_package.robots"], ids=repr
    )
    def test_a_robots_path_without_a_module_file_is_an_error(self, dotted) -> None:
        messages = _check({"ROBOTS": dotted})
        assert check_ids(messages) == ["next.conf.E004"]
        assert messages[0].msg == (
            f"NEXT_FRAMEWORK['SEO']['ROBOTS'] {dotted!r} names no module file the "
            "import system finds, so /robots.txt answers 503."
        )

    def test_a_robots_path_of_a_module_file_passes(self, tmp_path, monkeypatch) -> None:
        raising = write_robots(tmp_path, monkeypatch, "1/0\n")
        packaged = write_packaged_robots(tmp_path, monkeypatch, "1/0\n")
        assert _check({"ROBOTS": raising.name}) == []
        assert _check({"ROBOTS": packaged.name}) == []
        assert _check({"ROBOTS": None}) == []

    @pytest.mark.parametrize(
        ("entry", "phrase"),
        [
            ({"BACKEND": "nope.Nope"}, "names no usable sitemap backend"),
            ({"BACKEND": "next.seo.SitemapBackend"}, "names no usable sitemap backend"),
            ({"BACKEND": "next.urls.FilePageBackend"}, "names no usable"),
            ({"OPTIONS": {}}, "names no usable sitemap backend"),
            ({**DEFAULT, "OPTIONS": []}, "['OPTIONS'] is [], expected a mapping"),
        ],
        ids=["unimportable", "abstract", "wrong-family", "no-backend", "options-list"],
    )
    def test_an_unusable_entry_is_an_error(self, entry, phrase) -> None:
        messages = _check({"SITEMAP_BACKENDS": [DEFAULT, entry]})
        assert check_ids(messages) == ["next.seo.E013"]
        assert "NEXT_FRAMEWORK['SEO']['SITEMAP_BACKENDS'][1]" in messages[0].msg
        assert phrase in messages[0].msg
