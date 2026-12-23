"""The `--urlconf` option of the commands that resolve a URL."""

from argparse import ArgumentParser

from django.core.management.base import CommandError

from next.urlconfs import Urlconf, served_urlconfs


def add_urlconf_option(parser: ArgumentParser) -> None:
    """Let the command take the served URLconf its URL resolves in."""
    parser.add_argument(
        "--urlconf",
        help="The URLconf to resolve the URL in, one NEXT_FRAMEWORK['URLCONFS'] "
        "lists. ROOT_URLCONF by default.",
    )


def chosen_urlconf(named: str | None) -> Urlconf | None:
    """Return the URLconf `--urlconf` names, the root one for `None`.

    One the project does not serve raises `CommandError`.
    """
    served = served_urlconfs()
    if named is None:
        return next(iter(served), None)
    if named not in served:
        msg = (
            f"The project serves no URLconf {named!r}. ROOT_URLCONF and "
            f"NEXT_FRAMEWORK['URLCONFS'] name {', '.join(map(repr, served))}."
        )
        raise CommandError(msg)
    return named


__all__ = ["add_urlconf_option", "chosen_urlconf"]
