import pytest

from next.router.checks import check_exclude_prefixes
from tests.support import write_urlconf
from tests.support.urlconfs import two_hosts


def _included(prefix: str) -> str:
    return f'path("{prefix}", include("next.urls"))'


@pytest.mark.parametrize(
    ("prefix", "warned"),
    [
        pytest.param("/only-main/", False, id="root"),
        pytest.param("/only-sub/", False, id="second"),
        pytest.param("/ghost/", True, id="neither"),
    ],
)
def test_a_prefix_any_served_urlconf_answers_is_silent(
    tmp_path, prefix, warned
) -> None:
    main = write_urlconf(tmp_path, "prefix_main_urls", _included("only-main/"))
    sub = write_urlconf(tmp_path, "prefix_sub_urls", _included("only-sub/"))
    router = {"ENABLED": True, "EXCLUDE": [prefix]}

    with two_hosts(tmp_path, main=main, sub=sub, framework={"ROUTER": router}):
        messages = check_exclude_prefixes()

    assert [message.id for message in messages] == ["next.router.W005"] * warned
    assert all(
        f"holds {prefix!r}, which starts no path the URLconfs 'prefix_main_urls', "
        "'prefix_sub_urls' serve, so" in message.msg
        for message in messages
    )
