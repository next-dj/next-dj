import pytest
from django.test import override_settings

from next.pages.checks import check_metadata_settings_scope
from next.pages.metadata import RESET, Replace
from next.pages.metadata.scope import METADATA_KEYS, SITE_SOURCE
from tests.pages.checks.metadata.trees import DESCRIPTION, scope
from tests.support import check_ids
from tests.support.checks import written


class TestSettingsScope:
    """`check_metadata_settings_scope` reads the raw `METADATA` scope."""

    @pytest.mark.parametrize(
        "framework",
        [
            scope(
                DEFAULTS={
                    "site_name": "Acme",
                    "title": {"template": "{title} · Acme", "default": "Acme"},
                    "description": DESCRIPTION,
                }
            ),
            {},
            {"METADATA": "x"},
            scope(CANONICAL_QUERY=["page"], RENDERER="next.pages.HtmlMetadataRenderer"),
        ],
        ids=["valid_defaults", "absent", "non_dict_left_to_conf", "every_option"],
    )
    def test_a_scope_with_nothing_to_report_is_silent(
        self, framework: dict[str, object]
    ) -> None:
        with written(framework):
            assert check_metadata_settings_scope() == []

    def test_an_unknown_option_is_an_error(self) -> None:
        with override_settings(NEXT_FRAMEWORK=scope(BOGUS=1)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.conf.E001"]
        assert "NEXT_FRAMEWORK['METADATA']" in messages[0].msg
        assert "'BOGUS'" in messages[0].msg
        assert ", ".join(sorted(METADATA_KEYS)) in messages[0].msg

    @pytest.mark.parametrize(
        ("dotted", "fragment"),
        [
            ("nope.Renderer", "could not be imported"),
            (
                "next.pages.metadata.Metadata",
                "is not a subclass of next.pages.MetadataRenderer",
            ),
            ("next.pages.MetadataRenderer", "is abstract"),
        ],
        ids=["import", "family", "abstract"],
    )
    def test_a_renderer_that_cannot_render_is_an_error(
        self, dotted: str, fragment: str
    ) -> None:
        with override_settings(NEXT_FRAMEWORK=scope(RENDERER=dotted)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.E056"]
        assert fragment in messages[0].msg
        assert "Every page render raises" in messages[0].msg

    @pytest.mark.parametrize(
        ("defaults", "fragment"),
        [
            ("x", "must be a mapping"),
            ({"title": "Acme"}, "declares metadata key 'title' as 'str'"),
            ({"title": {"absolute": "Acme"}}, "'title.absolute'"),
            ({"foo": 1}, "declares metadata key 'foo'"),
            ({"og": {"images": [1]}}, "'og.images[0]'"),
        ],
        ids=["non_dict", "bare_title", "absolute", "unknown_key", "nested_type"],
    )
    def test_a_refused_defaults_tier_is_an_error(self, defaults, fragment) -> None:
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.E055"]
        assert fragment in messages[0].msg
        assert SITE_SOURCE in messages[0].msg

    @pytest.mark.parametrize("query", ["page", ["page", 1], ("",)])
    def test_a_misfit_canonical_query_is_an_error(self, query: object) -> None:
        with override_settings(NEXT_FRAMEWORK=scope(CANONICAL_QUERY=query)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.E051"]
        assert "a list of query parameter names" in messages[0].msg

    def test_a_template_without_default_is_an_error(self) -> None:
        defaults = {"title": {"template": "{title} · Acme"}}
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.E021"]
        assert SITE_SOURCE in messages[0].msg

    @pytest.mark.parametrize(
        "defaults",
        [{"description": RESET}, {"og": {"images": Replace(["/a.png"])}}],
        ids=["reset", "nested_replace"],
    )
    def test_a_replace_in_the_defaults_is_a_warning(
        self, defaults: dict[str, object]
    ) -> None:
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.W011"]

    def test_two_jsonld_objects_with_one_id_is_a_warning(self) -> None:
        defaults = {"jsonld": [{"@id": "#org"}, {"@id": "#org"}, {"@id": "#site"}]}
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.W010"]
        assert "'/#org'" in messages[0].msg
        assert "'#site'" not in messages[0].msg

    def test_an_empty_default_title_is_an_error(self) -> None:
        defaults = {"title": {"default": ""}}
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.pages.E026"]

    def test_every_settings_finding_is_reported_together(self) -> None:
        defaults = {"title": {"template": "{title}"}}
        with override_settings(NEXT_FRAMEWORK=scope(DEFAULTS=defaults, NOPE=1)):
            messages = check_metadata_settings_scope()
        assert check_ids(messages) == ["next.conf.E001", "next.pages.E021"]
