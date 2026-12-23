import pytest
from django.core.checks import WARNING

from next.urls.checks import (
    check_framework_routes_reachable,
    check_mounts_beside_next_urls,
    check_next_urls_in_a_plain_list,
    check_reverse_name_collisions,
    check_url_patterns,
)
from tests.support import check_ids, write_app, write_urlconf
from tests.support.urlconfs import two_hosts, write_lazy_urlconf


_NEXT_URLS = 'path("", include("next.urls"))'
_TAKEN_ENDPOINT = """
from django.http import HttpResponse
from django.urls import include, path


def mine(request):
    return HttpResponse("mine")


urlpatterns = [path("_next/csrf/", mine), path("", include("next.urls"))]
"""

SERVED = pytest.mark.parametrize(
    "lone", [pytest.param(True, id="lone"), pytest.param(False, id="second-of-two")]
)
"""The URLconf under test is the only one served, or the one `URLCONFS` lists."""


@SERVED
class TestMountsBesideNextUrls:
    """`next.urls.W001` names a `pages()` tree in a URLconf without `next.urls`."""

    def test_a_tree_without_next_urls_warns(self, tmp_path, lone) -> None:
        write_app(tmp_path, "blog", {"pages": ("",), "extra": ("",)})
        main = write_urlconf(tmp_path, "complete_urls", _NEXT_URLS)
        bare = write_urlconf(
            tmp_path,
            "bare_mount_urls",
            'path("blog/", pages("blog"))',
            'path("again/", pages("blog", namespace="again"))',
            'path("extra/", pages("blog", "extra", namespace="extra"))',
        )

        with two_hosts(tmp_path, "blog", main=bare if lone else main, sub=bare):
            [warning] = check_mounts_beside_next_urls()

        where = "ROOT_URLCONF" if lone else "the URLconf 'bare_mount_urls'"
        assert (warning.id, warning.level) == ("next.urls.W001", WARNING)
        assert warning.msg.startswith(
            f"pages('blog', 'pages'), pages('blog', 'extra') routes pages in {where}, "
        )
        assert warning.hint == f"Add path('', include('next.urls')) to {where}."

    def test_a_tree_beside_next_urls_is_silent(self, tmp_path, lone) -> None:
        write_app(tmp_path, "blog")
        main = write_urlconf(tmp_path, "treeless_urls", _NEXT_URLS)
        beside = write_urlconf(
            tmp_path, "beside_urls", 'path("blog/", pages("blog"))', _NEXT_URLS
        )

        with two_hosts(tmp_path, "blog", main=beside if lone else main, sub=beside):
            assert check_mounts_beside_next_urls() == []


@SERVED
class TestNextUrlsInAPlainList:
    """`next.urls.W002` names a URLconf that hides `next.urls` in a lazy sequence."""

    def test_a_lazy_include_warns(self, tmp_path, lone) -> None:
        main = write_urlconf(tmp_path, "listed_urls", _NEXT_URLS)
        lazy = write_lazy_urlconf(tmp_path, "hidden_urls", _NEXT_URLS)

        with two_hosts(tmp_path, main=lazy if lone else main, sub=lazy):
            [warning] = check_next_urls_in_a_plain_list()

        where = "ROOT_URLCONF" if lone else "the URLconf 'hidden_urls'"
        assert (warning.id, warning.level) == ("next.urls.W002", WARNING)
        assert warning.msg.startswith(f"{where} includes next.urls through a lazy ")
        assert warning.hint == f"List include('next.urls') in a plain list in {where}."

    def test_it_stands_in_for_the_missing_include(self, tmp_path, lone) -> None:
        write_app(tmp_path, "blog")
        main = write_urlconf(tmp_path, "listed_too_urls", _NEXT_URLS)
        mounted = write_urlconf(
            tmp_path,
            "mounted_hidden_urls",
            'path("blog/", pages("blog"))',
            f'path("", include(LazyPatterns({_NEXT_URLS})))',
            imports=["from tests.support.urlconfs import LazyPatterns"],
        )

        with two_hosts(tmp_path, "blog", main=mounted if lone else main, sub=mounted):
            messages = check_mounts_beside_next_urls()
            messages += check_next_urls_in_a_plain_list()

        assert check_ids(messages) == ["next.urls.W002"]

    @pytest.mark.parametrize(
        "entry",
        [
            pytest.param(_NEXT_URLS, id="plain-list"),
            pytest.param('path("x/", include(LazyPatterns()))', id="another-sequence"),
            pytest.param('path("csrf/", csrf_view)', id="one-endpoint-by-hand"),
        ],
    )
    def test_any_other_urlconf_is_silent(self, tmp_path, lone, entry) -> None:
        main = write_urlconf(tmp_path, "sound_list_urls", _NEXT_URLS)
        other = write_urlconf(
            tmp_path,
            "other_list_urls",
            entry,
            imports=[
                "from next.csrf import csrf_view",
                "from tests.support.urlconfs import LazyPatterns",
            ],
        )

        with two_hosts(tmp_path, main=other if lone else main, sub=other):
            assert check_next_urls_in_a_plain_list() == []


@SERVED
class TestNamedUrlconf:
    """An error names the URLconf it sits in once the project serves several."""

    def test_a_taken_framework_endpoint(self, tmp_path, lone) -> None:
        (tmp_path / "taken_urls.py").write_text(_TAKEN_ENDPOINT)
        main = write_urlconf(tmp_path, "untaken_urls", _NEXT_URLS)

        with two_hosts(tmp_path, main="taken_urls" if lone else main, sub="taken_urls"):
            [error] = check_framework_routes_reachable()

        where = "ROOT_URLCONF" if lone else "the URLconf 'taken_urls'"
        assert error.id == "next.urls.E020"
        assert error.msg == (
            f"The CSRF token endpoint reverses to /_next/csrf/, but {where} resolves "
            "that address to taken_urls.mine (route '_next/csrf/'), so the runtime "
            "never reaches the endpoint."
        )
        assert f"above that pattern in {where}, or move" in error.hint

    def test_two_routes_of_one_reverse_name(self, tmp_path, lone) -> None:
        write_app(tmp_path, "blog", {"pages": ("a-b", "a_b")})
        main = write_urlconf(tmp_path, "distinct_names_urls", _NEXT_URLS)
        shared = write_urlconf(
            tmp_path, "shared_name_urls", 'path("blog/", pages("blog"))', _NEXT_URLS
        )

        with two_hosts(tmp_path, "blog", main=shared if lone else main, sub=shared):
            messages = check_reverse_name_collisions()

        where = "" if lone else " in the URLconf 'shared_name_urls'"
        assert check_ids(messages) == ["next.urls.E014"]
        assert messages[0].msg.startswith(
            f'Reverse URL name collision{where}: "page_a_b" is produced by multiple '
        )

    def test_a_kwarg_the_include_passes_already(self, tmp_path, lone) -> None:
        write_app(tmp_path, "blog", {"pages": ("[int:pk]",)})
        main = write_urlconf(tmp_path, "passing_none_urls", _NEXT_URLS)
        clashing = write_urlconf(
            tmp_path, "passing_pk_urls", 'path("<int:pk>/", pages("blog"))', _NEXT_URLS
        )

        with two_hosts(tmp_path, "blog", main=clashing if lone else main, sub=clashing):
            messages = check_url_patterns()

        where = "" if lone else " in the URLconf 'passing_pk_urls'"
        assert check_ids(messages) == ["next.urls.E021"]
        assert f"include '<int:pk>/' of its tree{where} passes" in messages[0].msg
