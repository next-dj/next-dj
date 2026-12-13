import pkgutil
import subprocess
import sys
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import patch

from django.template import Library

import next.templatetags
from next import djx
from next.templates import NextTemplates, _framework_libraries, tag_libraries
from tests.django_setup import PROJECT_ROOT


def _modules() -> set[str]:
    return {
        info.name
        for info in pkgutil.iter_modules(
            next.templatetags.__path__, "next.templatetags."
        )
    } - {"next.templatetags.manifest"}


class TestTagLibraries:
    def test_every_tag_module_is_a_library(self) -> None:
        assert set(tag_libraries()) == _modules()
        assert NextTemplates.libraries() == tag_libraries()

    def test_a_module_without_a_library_is_left_out(self) -> None:
        def fake(name: str) -> object:
            if name.endswith(".forms"):
                return SimpleNamespace(register=None)
            return import_module(name)

        with patch("next.templates.import_module", side_effect=fake):
            found = tag_libraries()
        assert "next.templatetags.forms" not in found
        assert set(found) == _modules() - {"next.templatetags.forms"}


class TestLazyLibraries:
    """The tag modules import with the first engine, never with the backend module."""

    def test_importing_the_backend_imports_no_tag_module(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys, next.templates\n"
                    "print([m for m in sys.modules if m.startswith('next.templatetags.')])"
                ),
            ],
            capture_output=True,
            check=True,
            cwd=PROJECT_ROOT,
            text=True,
        )
        assert completed.stdout.strip() == "[]"

    def test_the_libraries_are_found_once(self) -> None:
        _framework_libraries.cache_clear()
        try:
            with patch("next.templates.tag_libraries", return_value=("x.y",)) as found:
                assert NextTemplates.libraries() == ("x.y",)
                assert NextTemplates.libraries() == ("x.y",)
        finally:
            _framework_libraries.cache_clear()
        assert found.call_count == 1


class TestSpanningTags:
    def test_every_tag_the_libraries_register_spans_lines(self) -> None:
        pattern = djx.pattern_of(djx.engine())
        for name in NextTemplates.libraries():
            library = import_module(name).register
            assert isinstance(library, Library)
            for tag in library.tags:
                assert pattern.fullmatch("{% " + tag + "\n  x\n%}"), tag

    def test_a_django_tag_does_not(self) -> None:
        assert not djx.pattern_of(djx.engine()).fullmatch("{% if\n x %}")
