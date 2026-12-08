import pkgutil
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.template import Library

import next.templatetags
from next import djx
from next.templates import NextTemplates, tag_libraries


def _modules() -> set[str]:
    return {
        info.name
        for info in pkgutil.iter_modules(
            next.templatetags.__path__, "next.templatetags."
        )
    }


class TestTagLibraries:
    def test_every_tag_module_is_a_library(self) -> None:
        assert set(tag_libraries()) == _modules()
        assert NextTemplates.libraries == tag_libraries()

    def test_a_module_without_a_library_is_left_out(self) -> None:
        def fake(name: str) -> object:
            if name.endswith(".forms"):
                return SimpleNamespace(register=None)
            return import_module(name)

        with patch("next.templates.import_module", side_effect=fake):
            found = tag_libraries()
        assert "next.templatetags.forms" not in found
        assert set(found) == _modules() - {"next.templatetags.forms"}


class TestSpanningTags:
    def test_every_tag_the_libraries_register_spans_lines(self) -> None:
        pattern = djx.pattern_of(djx.engine())
        for name in NextTemplates.libraries:
            library = import_module(name).register
            assert isinstance(library, Library)
            for tag in library.tags:
                assert pattern.fullmatch("{% " + tag + "\n  x\n%}"), tag

    def test_a_django_tag_does_not(self) -> None:
        assert not djx.pattern_of(djx.engine()).fullmatch("{% if\n x %}")
