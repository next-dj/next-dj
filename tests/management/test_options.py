import re
from argparse import ArgumentParser

import pytest
from django.core.management import CommandError
from django.test import override_settings

from next.management.options import add_urlconf_option, chosen_urlconf


_SERVING_TWO = {
    "ROOT_URLCONF": "main_urls",
    "NEXT_FRAMEWORK": {"URLCONFS": ["sub_urls"]},
}


class TestUrlconfOption:
    """`--urlconf` picks one served URLconf, the root one by default."""

    @pytest.mark.parametrize(
        ("arguments", "named"),
        [
            pytest.param([], None, id="omitted"),
            pytest.param(["--urlconf", "sub_urls"], "sub_urls", id="given"),
        ],
    )
    def test_the_parser_reads_the_name(self, arguments, named) -> None:
        parser = ArgumentParser()

        add_urlconf_option(parser)

        assert parser.parse_args(arguments).urlconf == named

    @pytest.mark.parametrize(
        ("root", "named", "chosen"),
        [
            pytest.param("main_urls", None, "main_urls", id="default"),
            pytest.param("main_urls", "main_urls", "main_urls", id="root"),
            pytest.param("main_urls", "sub_urls", "sub_urls", id="second"),
            pytest.param("", None, None, id="no-root"),
        ],
    )
    def test_the_urlconf_a_name_chooses(self, root, named, chosen) -> None:
        with override_settings(**{**_SERVING_TWO, "ROOT_URLCONF": root}):
            assert chosen_urlconf(named) == chosen

    @pytest.mark.parametrize("named", ["absent_urls", ""], ids=["unlisted", "empty"])
    def test_a_name_the_project_does_not_serve_is_an_error(self, named) -> None:
        message = (
            f"The project serves no URLconf {named!r}. ROOT_URLCONF and "
            "NEXT_FRAMEWORK['URLCONFS'] name 'main_urls', 'sub_urls'."
        )

        with (
            override_settings(**_SERVING_TWO),
            pytest.raises(CommandError, match=re.escape(message)),
        ):
            chosen_urlconf(named)
