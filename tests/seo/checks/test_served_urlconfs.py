from collections.abc import Mapping
from contextlib import AbstractContextManager
from pathlib import Path

import pytest
from django.test import override_settings

from next.seo.checks import (
    check_robots_disallow,
    check_seo_route_collisions,
    check_seo_routes_at_host_root,
    check_sitemap_i18n_options,
    check_sitemap_section_collisions,
    check_sitemap_section_labels,
)
from tests.support import (
    I18N,
    NOINDEX,
    check_ids,
    write_app,
    write_page,
    write_robots,
    write_urlconf,
)
from tests.support.urlconfs import two_hosts, write_language_urlconf


_NEXT_URLS = 'path("", include("next.urls"))'
_SHOP = 'path("shop/", pages("shop"))'
_PRESS = 'path("press/", pages("press"))'
_SHOP_ELSEWHERE = 'path("open/", pages("shop"))'
_TAKING_ITEMS = """
from next.seo import sitemap


@sitemap.items("about", section="taken")
def taken():
    return []
"""
_DISALLOW_SHOP = """
from next.seo import RobotsRule

rules = [RobotsRule(disallow=["/shop/"])]
"""

FAULTY = pytest.mark.parametrize(
    "faulty",
    [
        pytest.param(("main",), id="root"),
        pytest.param(("sub",), id="second"),
        pytest.param(("main", "sub"), id="both"),
        pytest.param((), id="neither"),
    ],
)
"""Which of the two served URLconfs hold what the check reports."""


def _served(
    root: Path,
    faulty: tuple[str, ...],
    broken: tuple[str, ...],
    sound: tuple[str, ...],
    **framework: object,
) -> AbstractContextManager[None]:
    """Serve two URLconfs of `sound` entries, the `faulty` ones of `broken` entries."""
    urlconfs = {
        place: write_urlconf(
            root, f"{place}_seo_urls", *(broken if place in faulty else sound)
        )
        for place in ("main", "sub")
    }
    return two_hosts(root, "shop", "press", **urlconfs, framework=framework)


def _write_shops(root: Path, sitemaps: Mapping[str, str], *trails: str) -> None:
    for app in ("shop", "press"):
        write_app(root, app, {"pages": trails})
    for app, source in sitemaps.items():
        (root / app / "pages" / "sitemap.py").write_text(source)


@FAULTY
class TestEachServedUrlconf:
    """A check judges the addresses of each URLconf and names the one at fault."""

    @pytest.mark.parametrize(
        ("check", "code", "sitemaps", "broken", "sound", "phrase"),
        [
            pytest.param(
                check_seo_route_collisions,
                "next.seo.E006",
                {"shop": ""},
                ('path("", pages("shop"))',),
                (_SHOP,),
                "routes /sitemap.xml/ in the URLconf {name!r}, beside",
                id="E006",
            ),
            pytest.param(
                check_sitemap_section_collisions,
                "next.seo.E007",
                {"shop": "section = 'taken'\n", "press": _TAKING_ITEMS},
                (_SHOP, _PRESS),
                (_SHOP,),
                "serves the sitemap section 'taken' in the URLconf {name!r}, which",
                id="E007",
            ),
            pytest.param(
                check_seo_routes_at_host_root,
                "next.seo.W005",
                {"shop": ""},
                ('path("x/", include("next.urls"))',),
                (_NEXT_URLS,),
                "/sitemap.xml does not resolve under the URLconf {name!r} although",
                id="W005",
            ),
            pytest.param(
                check_sitemap_section_labels,
                "next.seo.W010",
                {"shop": "section = 'site'\n", "press": "section = 'site'\n"},
                (_SHOP, _PRESS),
                (_SHOP,),
                "label 'site' in the URLconf {name!r}, so the trees serve",
                id="W010",
            ),
        ],
    )
    def test_the_sitemap_of_each(
        self, tmp_path, faulty, check, code, sitemaps, broken, sound, phrase
    ) -> None:
        _write_shops(tmp_path, sitemaps, "about", "sitemap.xml")

        with _served(tmp_path, faulty, broken, sound):
            messages = check()

        assert check_ids(messages) == [code] * len(faulty)
        for place, message in zip(faulty, messages, strict=True):
            assert phrase.format(name=f"{place}_seo_urls") in message.msg

    @pytest.mark.parametrize(
        ("sitemaps", "code", "reason"),
        [
            pytest.param(
                {"shop": ""}, "next.seo.W006", "URLs the sitemap lists", id="W006"
            ),
            pytest.param({}, "next.seo.W017", "pages that render noindex", id="W017"),
        ],
    )
    def test_the_robots_of_each(
        self, tmp_path, monkeypatch, faulty, sitemaps, code, reason
    ) -> None:
        _write_shops(tmp_path, sitemaps, "about")
        if not sitemaps:
            write_page(tmp_path / "shop" / "pages", "about", NOINDEX)
        robots = write_robots(tmp_path, monkeypatch, _DISALLOW_SHOP)

        with _served(
            tmp_path, faulty, (_SHOP, _PRESS), (_SHOP_ELSEWHERE, _PRESS), **robots.seo
        ):
            messages = check_robots_disallow()

        assert check_ids(messages) == [code] * len(faulty)
        for place, message in zip(faulty, messages, strict=True):
            assert (
                f"disallows '/shop/', which in the URLconf '{place}_seo_urls' covers "
                f"/shop/about/, {reason}"
            ) in message.msg

    def test_the_languages_of_each(self, tmp_path, faulty) -> None:
        _write_shops(tmp_path, {"shop": "i18n = True\n"}, "about")
        urlconfs = {
            place: write_urlconf(tmp_path, f"flat_seo_{place}_urls", _NEXT_URLS)
            if place in faulty
            else write_language_urlconf(tmp_path, _NEXT_URLS)
            for place in ("main", "sub")
        }

        with (
            two_hosts(tmp_path, "shop", "press", **urlconfs),
            override_settings(**I18N),
        ):
            messages = check_sitemap_i18n_options()

        assert check_ids(messages) == ["next.seo.W012"] * len(faulty)
        for place, message in zip(faulty, messages, strict=True):
            assert (
                f"but the URLconf 'flat_seo_{place}_urls' mounts no i18n_patterns()"
                in message.msg
            )


class TestUrlconfWithoutTrees:
    """A listed URLconf with no page tree and no SEO route is left alone."""

    @pytest.mark.parametrize(
        ("main", "sub", "judged"),
        [
            pytest.param((_NEXT_URLS,), (), None, id="empty-second"),
            pytest.param((), (_NEXT_URLS,), "main_seo_urls", id="empty-root"),
            pytest.param(
                (_NEXT_URLS,),
                ('path("api/", include("next.seo.urls"))',),
                "sub_seo_urls",
                id="misplaced-seo-routes",
            ),
            pytest.param(
                (_NEXT_URLS,),
                ('path("", include("next.seo.urls"))',),
                None,
                id="seo-routes-at-the-root",
            ),
        ],
    )
    def test_which_urlconfs_owe_a_robots_route(
        self, tmp_path, main, sub, judged
    ) -> None:
        with two_hosts(
            tmp_path,
            main=write_urlconf(tmp_path, "main_seo_urls", *main),
            sub=write_urlconf(tmp_path, "sub_seo_urls", *sub),
            framework={"SEO": {"ROBOTS": "absent_robots_name"}},
        ):
            messages = check_seo_routes_at_host_root()

        named = [] if judged is None else [judged]
        assert check_ids(messages) == ["next.seo.W005"] * len(named)
        for name, message in zip(named, messages, strict=True):
            assert message.msg.startswith(
                f"/robots.txt does not resolve under the URLconf {name!r} although"
            )

    def test_a_tree_a_urlconf_leaves_out_is_not_judged_there(self, tmp_path) -> None:
        _write_shops(tmp_path, {"shop": "i18n = True\n"}, "about")
        main = write_urlconf(tmp_path, "shop_seo_urls", _SHOP)
        sub = write_urlconf(tmp_path, "press_seo_urls", _PRESS)

        with two_hosts(tmp_path, "shop", "press", main=main, sub=sub):
            [message] = check_sitemap_i18n_options()

        assert "but the URLconf 'shop_seo_urls' mounts no" in message.msg
