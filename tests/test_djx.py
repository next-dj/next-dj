import re
from pathlib import Path
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import SystemCheckError
from django.template import (
    Context,
    Origin,
    Template as StockTemplate,
    TemplateDoesNotExist,
    TemplateSyntaxError,
    base as template_base,
    engines,
)
from django.template.backends.django import DjangoTemplates
from django.template.base import NodeList, TokenType
from django.template.engine import Engine
from django.test import override_settings

from next import djx
from next.apps.codes import E_APPS_TEMPLATES_BACKEND_MISSING
from next.components.tags import ComponentNode
from next.errors import SettingError
from next.ports import PortSlot
from next.templates import NextTemplates


_NEXT = "next.templates.NextTemplates"
_CLASHING = "tests.apps.clashing"
_STOCK = "django.template.backends.django.DjangoTemplates"
_DJANGO_PATTERN = r"({%.*?%}|{{.*?}}|{#.*?#})"
_MULTILINE_TAG = '{% component\n    "card"\n%}'
_UNLEXED = "A {# note\nstill note #} B\nC {{ x\n}} D"
_STRAY_BRACE = "<script>\nconst a = {%\nconst b = 1 %};\n</script>"
_MULTILINE_STOCK_TAG = "{% if x\n%}yes{% endif %}"


def _types(lexer: djx.Lexer) -> list[TokenType]:
    return [token.token_type for token in lexer.tokenize()]


def _stock_types(source: str) -> list[TokenType]:
    return [token.token_type for token in template_base.Lexer(source).tokenize()]


class TestTagPattern:
    def test_no_names_spell_django_s_own_pattern(self) -> None:
        assert djx.tag_pattern(()).pattern == _DJANGO_PATTERN

    def test_a_name_with_a_hash_or_a_colon_is_escaped(self) -> None:
        pattern = djx.tag_pattern(["#slot", "next:slot"])
        assert pattern.fullmatch("{% #slot\n 'a' %}")
        assert pattern.fullmatch("{% next:slot\n x %}")

    def test_a_longer_name_sharing_a_prefix_spans_too(self) -> None:
        pattern = djx.tag_pattern(["use", "use_style"])
        assert pattern.fullmatch("{% use_style\n 'a.css' %}")

    def test_a_name_continued_by_other_word_characters_does_not_span(self) -> None:
        pattern = djx.tag_pattern(["slot"])
        assert not pattern.fullmatch("{% slotted\n %}")

    def test_a_tag_closed_right_after_its_name_spans(self) -> None:
        assert djx.tag_pattern(["slot"]).fullmatch("{%slot%}")


class TestLexers:
    """Framework block tags span lines, everything else lexes as Django lexes it."""

    @pytest.mark.parametrize(
        "lexer", [djx.Lexer, djx.DebugLexer], ids=("plain", "debug")
    )
    def test_a_multiline_framework_tag_is_one_block(
        self, lexer: type[djx.Lexer]
    ) -> None:
        assert _types(lexer(_MULTILINE_TAG)) == [TokenType.BLOCK]

    @pytest.mark.parametrize(
        "lexer", [djx.Lexer, djx.DebugLexer], ids=("plain", "debug")
    )
    @pytest.mark.parametrize(
        "source",
        [
            pytest.param(_MULTILINE_STOCK_TAG, id="stock-block-tag"),
            pytest.param(_STRAY_BRACE, id="stray-brace-in-script"),
            pytest.param(_UNLEXED, id="comment-and-variable"),
        ],
    )
    def test_a_source_outside_the_framework_tags_lexes_as_django_does(
        self, lexer: type[djx.Lexer], source: str
    ) -> None:
        assert _types(lexer(source)) == _stock_types(source)

    def test_django_s_own_lexer_is_left_alone(self) -> None:
        assert template_base.tag_re.pattern == _DJANGO_PATTERN
        assert _stock_types(_MULTILINE_TAG) == [TokenType.TEXT]

    def test_the_debug_lexer_records_the_bounds_of_each_token(self) -> None:
        source = "a{% component\n 'c' %}b{{ x }}"
        tokens = djx.DebugLexer(source).tokenize()
        assert [source[slice(*token.position)] for token in tokens] == [
            "a",
            "{% component\n 'c' %}",
            "b",
            "{{ x }}",
        ]
        assert [token.lineno for token in tokens] == [1, 1, 2, 2]

    def test_the_plain_lexer_counts_lines_without_bounds(self) -> None:
        tokens = djx.Lexer("a\n{% component\n 'c' %}\nb").tokenize()
        assert [token.lineno for token in tokens] == [1, 2, 3]
        assert {token.position for token in tokens} == {None}

    def test_an_omitted_pattern_is_the_framework_backend_s(self) -> None:
        assert djx.Lexer("").pattern is djx.pattern_of(djx.engine())

    def test_a_given_pattern_is_kept(self) -> None:
        pattern = re.compile(_DJANGO_PATTERN)
        assert djx.Lexer("", pattern).pattern is pattern


class TestParser:
    def test_a_call_inside_cache_is_captured(self) -> None:
        template = djx.Template(
            "{% load cache %}{% cache 60 k %}{% component 'c' %}{% endcache %}"
            "{% component 'd' %}"
        )
        inside, outside = template.nodelist.get_nodes_by_type(ComponentNode)
        assert inside.captured
        assert not outside.captured

    def test_a_call_inside_cache_django_s_parser_compiles_is_captured(self) -> None:
        template = StockTemplate(
            "{% load cache %}{% cache 60 k %}{% component 'c' %}{% endcache %}"
            "{% component 'd' %}"
        )
        inside, outside = template.nodelist.get_nodes_by_type(ComponentNode)
        assert inside.captured
        assert not outside.captured


class TestBackend:
    def test_the_project_builtins_follow_the_framework_s(self) -> None:
        backend = NextTemplates(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"builtins": ["django.templatetags.static"]},
            }
        )
        builtins = backend.engine.builtins
        assert builtins[3:-1] == list(NextTemplates.libraries())
        assert builtins[-1] == "django.templatetags.static"

    def test_a_listed_framework_library_is_not_added_twice(self) -> None:
        listed = NextTemplates.libraries()[0]
        backend = NextTemplates(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"builtins": [listed]},
            }
        )
        assert backend.engine.builtins.count(listed) == 1

    def test_the_project_options_pass_through_untouched(self) -> None:
        options = {"context_processors": ["x.y"], "string_if_invalid": "?"}
        backend = NextTemplates(
            {"NAME": "n", "DIRS": [], "APP_DIRS": False, "OPTIONS": options}
        )
        assert backend.engine.context_processors == ["x.y"]
        assert backend.engine.string_if_invalid == "?"
        assert options == {"context_processors": ["x.y"], "string_if_invalid": "?"}

    def test_a_missing_options_entry_reads_as_empty(self) -> None:
        backend = NextTemplates({"NAME": "n", "DIRS": [], "APP_DIRS": False})
        assert backend.engine.builtins[3:] == list(NextTemplates.libraries())

    def test_a_backend_without_libraries_spans_no_tag(self) -> None:
        backend = djx.Backend({"NAME": "n", "DIRS": [], "APP_DIRS": False})
        assert djx.pattern_of(backend.engine).pattern == _DJANGO_PATTERN

    @pytest.mark.parametrize("backend_class", [djx.Backend, NextTemplates])
    def test_a_builtin_the_project_lists_lexes_as_django_does(
        self, backend_class: type[djx.Backend]
    ) -> None:
        backend = backend_class(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"builtins": ["django.templatetags.static"]},
            }
        )
        source = "{% static\n 'a.css' %}"
        lexer = djx.Lexer(source, djx.pattern_of(backend.engine))
        assert _types(lexer) == _stock_types(source) == [TokenType.TEXT]

    def test_a_framework_tag_spans_beside_a_project_builtin(self) -> None:
        backend = NextTemplates(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"builtins": ["django.templatetags.static"]},
            }
        )
        assert djx.pattern_of(backend.engine).fullmatch(_MULTILINE_TAG)

    def test_a_project_tag_of_a_framework_name_wins_and_lexes_as_django_does(
        self,
    ) -> None:
        backend = NextTemplates(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"builtins": [_CLASHING]},
            }
        )
        pattern = djx.pattern_of(backend.engine)
        assert not pattern.fullmatch(_MULTILINE_TAG)
        assert pattern.fullmatch('{% slot\n    "body"\n%}')
        assert backend.from_string('{% component "card" %}').render() == "CARD"

    @pytest.mark.parametrize(
        ("params", "found"),
        [
            pytest.param(
                {"APP_DIRS": True},
                [djx.FILESYSTEM_LOADER, djx.APP_DIRECTORIES_LOADER],
                id="app-dirs",
            ),
            pytest.param({}, [djx.FILESYSTEM_LOADER], id="dirs-only"),
        ],
    )
    def test_it_loads_through_the_dialect_loaders_by_default(
        self, params: dict[str, object], found: list[str]
    ) -> None:
        backend = NextTemplates({"NAME": "n", "DIRS": [], **params})
        assert backend.engine.loaders == [(djx.CACHED_LOADER, found)]
        assert not backend.engine.app_dirs
        (loader,) = backend.engine.template_loaders
        assert isinstance(loader, djx.CachedLoader)
        assert all(isinstance(child, djx.DialectLoader) for child in loader.loaders)

    def test_loaders_the_project_lists_are_kept(self) -> None:
        loaders = ["django.template.loaders.filesystem.Loader"]
        backend = NextTemplates(
            {
                "NAME": "n",
                "DIRS": [],
                "APP_DIRS": False,
                "OPTIONS": {"loaders": loaders},
            }
        )
        assert backend.engine.loaders == loaders

    def test_from_string_compiles_the_dialect(self) -> None:
        template = djx.backend().from_string("{% template\n%}x")
        assert template.render() == "x"
        assert isinstance(template.template, djx.Template)


class TestFrameworkBackend:
    def test_the_first_framework_backend_is_picked(self) -> None:
        with override_settings(
            TEMPLATES=[
                {"BACKEND": _STOCK, "NAME": "stock"},
                {"BACKEND": _NEXT, "NAME": "first"},
                {"BACKEND": _NEXT, "NAME": "second"},
            ]
        ):
            assert djx.backend() is engines["first"]
            assert djx.engine() is engines["first"].engine

    def test_no_framework_backend_refuses_naming_the_entry(self) -> None:
        with (
            override_settings(TEMPLATES=[{"BACKEND": _STOCK}]),
            pytest.raises(SettingError, match=re.escape(_NEXT)) as raised,
        ):
            djx.backend()
        assert "Replace the BACKEND of the DjangoTemplates entry" in str(raised.value)

    def test_the_check_command_reports_the_missing_backend(self) -> None:
        with (
            override_settings(TEMPLATES=[{"BACKEND": _STOCK, "APP_DIRS": True}]),
            pytest.raises(SystemCheckError) as raised,
        ):
            call_command("check")
        assert str(raised.value).count(E_APPS_TEMPLATES_BACKEND_MISSING.id) == 1

    def test_a_templates_change_picks_again(self) -> None:
        before = djx.backend()
        with override_settings(TEMPLATES=[{"BACKEND": _NEXT, "NAME": "other"}]):
            assert djx.backend() is engines["other"]
        assert djx.backend() is not before
        assert isinstance(djx.backend(), DjangoTemplates)


class TestTemplate:
    def test_it_compiles_on_the_framework_engine(self) -> None:
        template = djx.Template("{% component\n 'c'\n%}")
        assert template.engine is djx.engine()
        assert template.nodelist.get_nodes_by_type(ComponentNode)

    def test_a_given_backend_is_used(self) -> None:
        backend = djx.Backend({"NAME": "n", "DIRS": [], "APP_DIRS": False})
        assert djx.Template("x", engine=backend.engine).engine is backend.engine

    def test_the_parser_data_reaches_the_template(self) -> None:
        template = djx.Template("x")
        assert template.extra_data == {}

    def test_the_bound_pass_runs_only_when_asked(self) -> None:
        seen: list[NodeList] = []
        slot = PortSlot[object]("test pass")
        slot.set(lambda nodelist, _parser: seen.append(nodelist))
        with patch("next.djx.template_pass_slot", slot):
            plain = djx.Template("a")
            held = djx.Template("b", passes=True)
        assert seen == [held.nodelist]
        assert plain.nodelist not in seen

    def test_an_unbound_pass_is_skipped(self) -> None:
        with patch("next.djx.template_pass_slot", PortSlot[object]("unbound")):
            assert djx.Template("b", passes=True).render(Context()) == "b"

    def test_a_syntax_error_reads_as_the_running_django_s(self) -> None:
        origin = Origin("/p/page.djx")
        with pytest.raises(TemplateSyntaxError) as stock:
            StockTemplate("{% nope %}", origin=origin)
        with pytest.raises(TemplateSyntaxError) as raised:
            djx.Template("{% nope %}", origin=origin)
        assert str(raised.value) == str(stock.value)
        assert vars(raised.value).keys() == vars(stock.value).keys()

    def test_a_syntax_error_names_the_origin_where_django_does(self) -> None:
        with (
            patch("next.djx._NAMES_ORIGIN", new=True),
            pytest.raises(TemplateSyntaxError) as raised,
        ):
            djx.Template("{% nope %}", origin=Origin("/p/page.djx"))
        assert str(raised.value).startswith("Template: /p/page.djx, Invalid block tag")
        assert vars(raised.value)["raw_error_message"].startswith("Invalid block tag")

    def test_a_syntax_error_keeps_its_message_where_django_does(self) -> None:
        with (
            patch("next.djx._NAMES_ORIGIN", new=False),
            pytest.raises(TemplateSyntaxError, match=r"^Invalid block tag") as raised,
        ):
            djx.Template("{% nope %}", origin=Origin("/p/page.djx"))
        assert "raw_error_message" not in vars(raised.value)

    def test_a_syntax_error_of_an_unknown_origin_keeps_its_message(self) -> None:
        with pytest.raises(TemplateSyntaxError, match=r"^Invalid block tag"):
            djx.Template("{% nope %}")

    def test_a_syntax_error_without_arguments_keeps_them(self) -> None:
        error = TemplateSyntaxError()
        with (
            patch("next.djx._NAMES_ORIGIN", new=True),
            patch.object(template_base.Parser, "parse", side_effect=error),
            pytest.raises(TemplateSyntaxError) as raised,
        ):
            djx.Template("x", origin=Origin("/p/page.djx"))
        assert raised.value.args == ()

    def test_another_error_passes_unchanged(self) -> None:
        error = ValueError("boom")
        error.token = template_base.Token(TokenType.TEXT, "x", (0, 1), 1)
        with (
            patch.object(template_base.Parser, "parse", side_effect=error),
            pytest.raises(ValueError, match=r"^boom$"),
        ):
            djx.Template("x", origin=Origin("/p/page.djx"))

    def test_debug_annotates_the_failing_token(self) -> None:
        with (
            patch.object(djx.engine(), "debug", new=True),
            pytest.raises(TemplateSyntaxError) as raised,
        ):
            djx.Template("a\n{% component %}", origin=Origin("/p/page.djx"))
        info = vars(raised.value)["template_debug"]
        assert info["during"] == "{% component %}"
        assert info["line"] == 2


class TestLoaders:
    """Every template a dialect loader reads compiles in the dialect."""

    def _engine(self, templates: dict[str, str]) -> Engine:
        return Engine(
            loaders=[
                (
                    djx.CACHED_LOADER,
                    [("django.template.loaders.locmem.Loader", templates)],
                )
            ],
            builtins=["next.templatetags.pages"],
        )

    def test_a_loaded_template_lexes_its_framework_tags_across_lines(self) -> None:
        engine = self._engine({"a.html": "x{% template\n%}y"})
        template = engine.get_template("a.html")
        assert isinstance(template, djx.Template)
        assert template.name == "a.html"
        assert template.render(Context()) == "xy"

    def test_the_cached_loader_compiles_once(self) -> None:
        engine = self._engine({"a.html": "x"})
        assert engine.get_template("a.html") is engine.get_template("a.html")

    def test_a_missing_template_names_where_it_looked(self) -> None:
        with pytest.raises(TemplateDoesNotExist) as raised:
            self._engine({}).get_template("gone.html")
        assert [reason for _, reason in raised.value.tried] == ["Source does not exist"]

    def test_an_extends_of_its_own_name_skips_itself(self, tmp_path: Path) -> None:
        first, second = tmp_path / "one", tmp_path / "two"
        for folder, text in ((first, "{% extends 'a.html' %}"), (second, "base")):
            folder.mkdir()
            (folder / "a.html").write_text(text)
        engine = Engine(
            dirs=[first, second], loaders=[djx.FILESYSTEM_LOADER], builtins=[]
        )
        assert engine.get_template("a.html").render(Context()) == "base"

    def test_the_app_directories_loader_reads_the_apps(self) -> None:
        engine = Engine(loaders=[djx.APP_DIRECTORIES_LOADER])
        (loader,) = engine.template_loaders
        assert isinstance(loader, djx.AppDirectoriesLoader)
        assert isinstance(loader, djx.DialectLoader)

    def test_the_base_loader_reads_no_source(self) -> None:
        with pytest.raises(NotImplementedError):
            djx.DialectLoader(Engine()).get_contents(Origin("x"))
