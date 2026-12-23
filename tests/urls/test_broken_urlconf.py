from contextlib import AbstractContextManager, suppress
from pathlib import Path

import pytest
from django.test import Client

from next.assets import NextStaticFilesFinder
from tests.support import write_app, write_urlconf
from tests.support.urlconfs import run_cold, two_hosts


_DOWN = "the URLconf is down"


def _broken_project(root: Path, error: type[Exception]) -> AbstractContextManager[None]:
    """Declare a URLconf that mounts a tree and then raises `error` on import."""
    write_app(root, "subs", {"pages": ("panel",)})
    main = write_urlconf(root, "sound_urls", 'path("", include("next.urls"))')
    sub = write_urlconf(root, "broken_urls", 'path("app/", pages("subs"))')
    module = root / f"{sub}.py"
    module.write_text(f"{module.read_text()}\nraise {error.__name__}({_DOWN!r})\n")
    return two_hosts(root, "subs", main=main, sub=sub)


@pytest.mark.parametrize("error", [ImportError, ValueError])
class TestBrokenUrlconf:
    """A declared URLconf that fails to import never passes for one without trees."""

    def test_its_tree_stays_off_the_root_of_the_main_host(
        self, tmp_path, error
    ) -> None:
        statuses: list[int] = []

        with _broken_project(tmp_path, error), suppress(error):
            statuses.append(Client().get("/panel/").status_code)

        assert 200 not in statuses

    def test_the_finder_lists_no_partial_set(self, tmp_path, error) -> None:
        with _broken_project(tmp_path, error), pytest.raises(error, match=_DOWN):
            list(NextStaticFilesFinder().list(None))

    def test_a_process_starts(self, tmp_path, error) -> None:
        with _broken_project(tmp_path, error):
            completed = run_cold(tmp_path, "print('started')\n")

        assert completed.returncode == 0, completed.stderr
        assert completed.stdout.split() == ["started"]
