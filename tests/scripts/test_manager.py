import json
import logging
from pathlib import Path
from unittest.mock import patch

import pytest
from django.test import Client, RequestFactory, override_settings

from next.assets import AssetCollector, AssetManager
from next.assets.errors import AssetNotFoundError, AssetTraversalError
from next.errors import BackendImportError
from next.pages.responses import cookie_varies
from next.requests import PrefetchDepth, Purpose, mark_purpose
from next.scripts.discovery import load_scripts
from next.scripts.manager import ScriptsManager, scripts_manager
from next.scripts.markers import Script, Strategy
from next.scripts.registry import ScriptsRegistry
from next.testing import NextClient, envelope_of
from next.utils import PageRoot
from tests.scripts.trees import HEAD, NO_HEAD_TOKEN, get, names, payload, write_tree
from tests.support import routed, touch_later
from tests.support.logs import count_logged


NEW_SCRIPTS = "from next.scripts import Script\nscripts = (Script('new', init='1'),)\n"


MARKETING = "2:marketing:1700000000"
CATEGORIES = {"CATEGORIES": ["necessary", "marketing"]}
SHARED = 'template = "<p>x</p>"\ncache = 60\n'
LAZY_CHUNKS = {
    "scripts": "/static/next/next.scripts.min.js",
    "stream": "/static/next/next.stream.min.js",
    "csrf": "/static/next/next.csrf.min.js",
    "poll": "/static/next/next.poll.min.js",
    "forms": "/static/next/next.forms.min.js",
    "layers": "/static/next/next.layers.min.js",
}
PUBLISHING = """
from next.pages import context

template = "<p>x</p>"


@context("visits", serialize=True)
def visits() -> int:
    return 3
"""


class WrappingSerializer:
    """A project serializer that puts every value under a key of its own."""

    def dumps(self, value: object) -> str:
        return json.dumps({"data": value})


class TestServerRender:
    """A page no shared cache holds renders the allowed head scripts on the server."""

    def test_an_undecided_visitor_gets_the_necessary_head_scripts(
        self, tmp_path: Path
    ) -> None:
        response = get(write_tree(tmp_path / "pages"))
        html = response.content.decode()
        head = html.split("</head>")[0]
        assert head.index('data-next-script="early"') < head.index(
            'data-next-script="base"'
        )
        assert (
            '<script src="https://cdn.example/base.js" async '
            'data-next-script="base"></script>'
        ) in head
        assert "px.example" not in head
        data = payload(response)
        assert names(data["$scripts"]) == ["pixel", "chat", "ads"]
        assert all("timeout" not in entry for entry in data["$scripts"])
        assert data["$consent"]["decided"] is False
        assert data["$consent"]["granted"] == ["necessary"]
        assert set(data["$consent"]) == {"categories", "cookie", "decided", "granted"}
        assert all("order" not in entry for entry in data["$scripts"])
        assert data["$chunks"] == LAZY_CHUNKS
        assert cookie_varies(response.wsgi_request)

    def test_the_project_serializer_writes_no_framework_key(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages", page=PUBLISHING)
        shipped = payload(get(root))
        wrapped = payload(get(root, JSON_SERIALIZER=f"{__name__}.WrappingSerializer"))
        assert shipped["visits"] == 3
        assert wrapped["visits"] == {"data": 3}
        assert wrapped["$chunks"] == shipped["$chunks"] == LAZY_CHUNKS
        assert wrapped["$consent"] == shipped["$consent"]
        assert wrapped["$scripts"] == shipped["$scripts"]
        assert wrapped["$csrf"].keys() == shipped["$csrf"].keys()
        assert "data" not in wrapped["$csrf"]

    def test_a_granted_category_renders_its_head_script(self, tmp_path: Path) -> None:
        response = get(
            write_tree(tmp_path / "pages"), cookie=MARKETING, CONSENT=CATEGORIES
        )
        head = response.content.decode().split("</head>")[0]
        assert (
            '<script data-next-script="pixel">window.px=[]</script>\n'
            '<script src="https://px.example/p.js" async '
            'data-next-script="pixel"></script>'
        ) in head
        data = payload(response)
        assert names(data["$scripts"]) == ["chat"]
        assert data["$consent"]["decided"] is True
        assert data["$consent"]["granted"] == ["necessary", "marketing"]

    def test_only_necessary_scripts_never_vary(self, tmp_path: Path) -> None:
        scripts = (
            "from next.scripts import Script\nscripts = (Script('a', init='1'),)\n"
        )
        response = get(write_tree(tmp_path / "pages", scripts=scripts))
        assert not cookie_varies(response.wsgi_request)
        assert "$scripts" not in payload(response)

    def test_true_renders_on_the_server_and_takes_a_shared_page_private(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages", page=SHARED)
        response = get(
            root, cookie=MARKETING, CONSENT={**CATEGORIES, "SERVER_RENDER": True}
        )
        assert 'data-next-script="pixel"' in response.content.decode()
        assert "Cookie" in response["Vary"]
        assert response["Cache-Control"] == "private, max-age=60"

    def test_true_takes_a_shared_page_private_without_a_gated_script(
        self, tmp_path: Path
    ) -> None:
        scripts = (
            "from next.scripts import Script\nscripts = (Script('a', src='x/a.js'),)\n"
        )
        root = write_tree(tmp_path / "pages", scripts=scripts, page=SHARED)
        response = get(
            root, cookie=MARKETING, CONSENT={**CATEGORIES, "SERVER_RENDER": True}
        )
        assert payload(response)["$consent"]["decided"] is True
        assert "Cookie" in response["Vary"]
        assert response["Cache-Control"] == "private, max-age=60"


class TestClientRender:
    """A shared page, or `SERVER_RENDER=False`, never follows the consent cookie."""

    def test_a_shared_page_sends_every_gated_script_through_the_manifest(
        self, tmp_path: Path
    ) -> None:
        response = get(write_tree(tmp_path / "pages", page=SHARED), cookie=MARKETING)
        assert response["Cache-Control"] == "public, max-age=60"
        assert "Cookie" not in response["Vary"]
        head = response.content.decode().split("</head>")[0]
        assert 'data-next-script="base"' in head
        assert "px.example" not in head
        data = payload(response)
        assert names(data["$scripts"]) == ["pixel", "chat", "ads"]
        assert data["$consent"]["decided"] is False

    def test_false_renders_consent_on_the_client(self, tmp_path: Path) -> None:
        response = get(
            write_tree(tmp_path / "pages"),
            cookie=MARKETING,
            CONSENT={"SERVER_RENDER": False},
        )
        assert "px.example" not in response.content.decode().split("</head>")[0]
        assert not cookie_varies(response.wsgi_request)


class TestSelection:
    """`auto=False` scripts render only where `{% script %}` names them."""

    def test_the_tag_selects_a_manual_script(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages", page="template = '{% script \"optional\" %}<p>x</p>'\n"
        )
        html = get(root).content.decode()
        assert 'data-next-script="optional"' in html.split("</head>")[0]

    def test_without_the_tag_it_stays_out(self, tmp_path: Path) -> None:
        html = get(write_tree(tmp_path / "pages")).content.decode()
        assert "opt.example" not in html

    def test_an_unknown_name_is_logged_once(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        root = write_tree(
            tmp_path / "pages", page="template = '{% script \"nope\" %}x'\n"
        )
        with routed(root), caplog.at_level(logging.WARNING, "next.scripts.manager"):
            Client().get("/")
            Client().get("/")
        assert count_logged(caplog, "next.scripts.manager", "'nope'") == 1


class TestPlacement:
    """Head scripts go to `{% collect_head %}`, else right before `</head>`."""

    def test_without_the_token_they_close_the_head(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages", layout=NO_HEAD_TOKEN)
        html = get(root).content.decode()
        head = html.split("</head>")[0]
        assert head.index("<title>") < head.index('data-next-script="early"')
        assert head.index('data-next-script="base"') < head.index('rel="preload"')

    def test_a_tree_without_scripts_adds_nothing(self, tmp_path: Path) -> None:
        response = get(write_tree(tmp_path / "pages", scripts=None))
        html = response.content.decode()
        assert "data-next-script" not in html
        data = payload(response)
        assert not {"$scripts", "$consent"} & set(data)
        assert data["$chunks"] == LAZY_CHUNKS

    def test_a_configured_consent_reaches_a_page_without_scripts(
        self, tmp_path: Path
    ) -> None:
        response = get(write_tree(tmp_path / "pages", scripts=None), CONSENT={})
        data = payload(response)
        assert data["$consent"]["cookie"]["name"] == "next_consent"
        assert "$scripts" not in data
        assert "$chunks" in data


class TestNonce:
    """Every tag the framework writes carries the nonce of the render."""

    def test_each_tag_carries_it(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages",
            page=(
                "template = '{% #use_script %}window.x=1{% /use_script %}"
                '{% use_style "https://cdn.example/a.css" %}<p>x</p>\'\n'
            ),
        )
        with patch("next.assets.nonce.request_nonce", return_value="abc123"):
            response = get(root)
        html = response.content.decode()
        tags = [
            tag for tag in html.split("<")[1:] if tag.startswith(("script", "link"))
        ]
        assert tags
        assert all('nonce="abc123"' in tag for tag in tags)
        assert payload(response)["$scripts"]
        assert all("nonce" not in entry for entry in payload(response)["$scripts"])

    def test_a_nonce_switched_off_carries_none(self, tmp_path: Path) -> None:
        with patch("next.assets.nonce.request_nonce", return_value="abc123"):
            response = get(write_tree(tmp_path / "pages"), CSP_NONCE=False)
        assert "nonce=" not in response.content.decode()


def _trees(*roots: Path) -> list[tuple[PageRoot, frozenset[str]]]:
    return [(PageRoot(root, root.name), frozenset()) for root in roots]


class TestDiscovery:
    """Every tree holds its own scripts, read again once a watched source moves."""

    def test_each_tree_renders_its_own_scripts(self, tmp_path: Path) -> None:
        first = write_tree(tmp_path / "a" / "pages")
        second = write_tree(
            tmp_path / "b" / "pages",
            scripts="from next.scripts import Script\n"
            "scripts = (Script('other', init='1'),)\n",
            trail="other",
        )
        html = get(first, "/other/", extra_roots=(second,)).content.decode()
        assert 'data-next-script="other"' in html
        assert 'data-next-script="base"' not in html

    def test_a_watched_process_reads_an_edit(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages")
        with routed(root), override_settings(DEBUG=True):
            before = Client().get("/").content.decode()
            path = root / "scripts.py"
            touch_later(path, NEW_SCRIPTS)
            after = Client().get("/").content.decode()
            again = Client().get("/").content.decode()
        assert 'data-next-script="new"' in again
        assert 'data-next-script="base"' in before
        assert 'data-next-script="new"' in after
        assert 'data-next-script="base"' not in after

    def test_a_page_outside_every_tree_has_no_scripts(self, tmp_path: Path) -> None:
        registry = ScriptsRegistry()
        manager = ScriptsManager(registry)
        with patch(
            "next.scripts.manager.routed_page_trees",
            return_value=_trees(tmp_path / "pages"),
        ):
            assert manager.tree(tmp_path / "elsewhere" / "page.py") == ()
            assert manager.tree(tmp_path / "elsewhere" / "page.py") == ()
            assert manager.tree(None) == ()
        assert registry.roots() == (tmp_path / "pages",)

    def test_a_watched_listing_reads_an_edit_of_every_tree(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages")
        manager = ScriptsManager(ScriptsRegistry())
        with (
            patch("next.scripts.manager.routed_page_trees", return_value=_trees(root)),
            override_settings(DEBUG=True),
        ):
            before = manager.sources()
            path = root / "scripts.py"
            touch_later(path, NEW_SCRIPTS)
            after = manager.sources()
        assert "new" not in [script.name for script in before[0].scripts]
        assert [script.name for script in after[0].scripts] == ["new"]

    def test_no_page_path_reads_no_tree(self, tmp_path: Path) -> None:
        registry = ScriptsRegistry()
        manager = ScriptsManager(registry)
        with patch(
            "next.scripts.manager.routed_page_trees",
            return_value=_trees(tmp_path / "pages"),
        ):
            assert manager.tree(None) == ()
        assert registry.roots() == ()

    def test_a_watched_process_stats_only_the_rendered_tree(
        self, tmp_path: Path
    ) -> None:
        first, second = tmp_path / "a", tmp_path / "b"
        manager = ScriptsManager(ScriptsRegistry())
        with (
            patch(
                "next.scripts.manager.routed_page_trees",
                return_value=_trees(first, second),
            ),
            patch("next.scripts.manager.source_stale", return_value=False) as stale,
            override_settings(DEBUG=True),
        ):
            manager.tree(second / "page.py")
        assert [call.args[1] for call in stale.call_args_list] == [second]

    def test_the_innermost_tree_owns_a_nested_page(self, tmp_path: Path) -> None:
        outer = write_tree(tmp_path / "pages")
        inner = write_tree(outer / "nested", scripts=NEW_SCRIPTS)
        manager = ScriptsManager(ScriptsRegistry())
        with patch(
            "next.scripts.manager.routed_page_trees", return_value=_trees(outer, inner)
        ):
            first = manager.tree(inner / "page.py")
            again = manager.tree(inner / "page.py")
        assert [script.name for script in first] == ["new"]
        assert again is first

    def test_a_manager_keeps_a_registry_of_its_own(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages")
        with patch("next.scripts.manager.routed_page_trees", return_value=_trees(root)):
            assert ScriptsManager().sources()
        with patch("next.scripts.manager.routed_page_trees", return_value=[]):
            assert ScriptsManager().sources() == ()


class TestReset:
    """A reset executes again only the `scripts.py` files that moved."""

    def test_an_unchanged_source_is_not_executed_again(self, tmp_path: Path) -> None:
        first = write_tree(tmp_path / "a" / "pages")
        second = write_tree(tmp_path / "b" / "pages", scripts=None)
        manager = ScriptsManager(ScriptsRegistry())
        with (
            patch(
                "next.scripts.manager.routed_page_trees",
                return_value=_trees(first, second),
            ),
            patch(
                "next.scripts.manager.load_scripts", side_effect=load_scripts
            ) as loads,
        ):
            before = manager.sources()
            manager.reset()
            manager.reset()
            kept = manager.sources()
            assert manager.sources() == kept
            touch_later(first / "scripts.py", NEW_SCRIPTS)
            manager.reset()
            moved = manager.sources()
        assert kept == before
        assert [call.args[0] for call in loads.call_args_list] == [first, second, first]
        assert [script.name for script in moved[0].scripts] == ["new"]


class TestConcurrentReset:
    """A reset between the steps of a lookup never leaves an empty tree behind."""

    def test_a_reset_before_the_root_lookup_keeps_the_tree(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages", scripts=NEW_SCRIPTS)
        manager = ScriptsManager(ScriptsRegistry())
        ensure = manager._ensure_loaded

        def loaded_then_reset() -> None:
            ensure()
            manager.reset()

        with patch("next.scripts.manager.routed_page_trees", return_value=_trees(root)):
            with patch.object(manager, "_ensure_loaded", side_effect=loaded_then_reset):
                first = manager.tree(root / "page.py")
            again = manager.tree(root / "page.py")
        assert [script.name for script in first] == ["new"]
        assert again == first

    def test_a_reset_before_the_tree_fill_keeps_the_tree(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages", scripts=NEW_SCRIPTS)
        manager = ScriptsManager(ScriptsRegistry())
        root_of = manager._root_of

        def found_then_reset(page_path: Path) -> Path | None:
            found = root_of(page_path)
            manager.reset()
            return found

        with patch("next.scripts.manager.routed_page_trees", return_value=_trees(root)):
            with patch.object(manager, "_root_of", side_effect=found_then_reset):
                first = manager.tree(root / "page.py")
            again = manager.tree(root / "page.py")
        assert [script.name for script in first] == ["new"]
        assert again == first


class TestSources:
    """A script whose file the storage cannot answer costs its tag, not the page."""

    @pytest.mark.parametrize(
        "error",
        [AssetNotFoundError("x"), AssetTraversalError("x")],
        ids=["missing", "traversal"],
    )
    def test_an_unusable_file_drops_the_src_logged_once(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, error: Exception, client
    ) -> None:
        scripts = (
            "from next.scripts import Script\n"
            "scripts = (Script('a', src='x/a.js'), Script('b', src='x/b.js', "
            "init='window.b=1'))\n"
        )
        root = write_tree(tmp_path / "pages", scripts=scripts)
        with (
            routed(root),
            patch(
                "next.assets.backends.StaticFilesBackend.resolve_url", side_effect=error
            ),
            caplog.at_level(logging.WARNING, "next.scripts.manager"),
        ):
            responses = [client.get("/"), client.get("/")]
        assert [response.status_code for response in responses] == [200, 200]
        html = responses[0].content.decode()
        assert 'data-next-script="a"' not in html
        assert '<script data-next-script="b">window.b=1</script>' in html
        assert count_logged(caplog, "next.scripts.manager", "'a' names a missing") == 1

    def test_a_staticfiles_name_resolves_through_the_storage(
        self, tmp_path: Path
    ) -> None:
        scripts = (
            "from next.scripts import Script\nscripts = (Script('a', src='x/a.js'),)\n"
        )
        html = get(write_tree(tmp_path / "pages", scripts=scripts)).content.decode()
        assert '<script src="/static/x/a.js" async data-next-script="a">' in html

    def test_a_src_resolves_once_per_storage(self, tmp_path: Path, client) -> None:
        scripts = (
            "from next.scripts import Script\nscripts = (Script('a', src='x/a.js'),)\n"
        )
        root = write_tree(tmp_path / "pages", scripts=scripts)
        with (
            routed(root),
            patch.object(
                AssetManager,
                "resolve_url",
                autospec=True,
                side_effect=AssetManager.resolve_url,
            ) as resolves,
        ):
            first = client.get("/").content.decode()
            client.get("/")
            with override_settings(STATIC_URL="/assets/"):
                moved = client.get("/").content.decode()
        assert [call.args[1] for call in resolves.call_args_list] == ["x/a.js"] * 2
        assert '<script src="/static/x/a.js"' in first
        assert '<script src="/assets/x/a.js"' in moved

    def test_a_vendor_url_keeps_no_project_version(self, tmp_path: Path) -> None:
        scripts = (
            "from next.scripts import Script\n"
            "scripts = (Script('v', src='https://vendor.example/s.js'),"
            " Script('own', src='x/a.js'))\n"
        )
        root = write_tree(tmp_path / "pages", scripts=scripts)
        html = get(root, ASSET_VERSION="7").content.decode()
        assert '<script src="https://vendor.example/s.js" async' in html
        assert '<script src="/static/x/a.js?v=7" async' in html


CONSENTED_ZONE = (
    'template = \'{% zone "media" %}'
    '{% #consented "marketing" %}<video>{% /consented %}'
    "{% endzone %}'\n"
)


class TestConsentedRuntime:
    """Markup the runtime reveals always reaches a page able to load the chunk."""

    @pytest.mark.parametrize(
        ("cache", "framework"),
        [("cache = 60\n", {}), ("", {"CONSENT": {"SERVER_RENDER": False}})],
        ids=["shared", "client-mode"],
    )
    def test_a_client_rendered_block_carries_consent_and_the_chunk(
        self, tmp_path: Path, cache: str, framework: dict[str, object]
    ) -> None:
        page = CONSENTED_ZONE + cache
        root = write_tree(tmp_path / "pages", scripts=None, page=page)
        response = get(root, **framework)
        assert "<!--/next-consented-->" in response.content.decode()
        data = payload(response)
        assert data["$consent"]["decided"] is False
        assert data["$chunks"]["scripts"].endswith("next.scripts.min.js")

    def test_a_zone_of_a_shared_page_reads_the_visitor_consent(
        self, tmp_path: Path
    ) -> None:
        page = CONSENTED_ZONE + "cache = 60\n"
        root = write_tree(tmp_path / "pages", scripts=None, page=page)
        client = NextClient()
        client.cookies["next_consent"] = MARKETING
        with routed(root, CONSENT=CATEGORIES):
            response = client.get_zones("/", "media")
        (morph,) = envelope_of(response).ops
        assert "<video>" in morph["html"]
        assert "<template" not in morph["html"]
        assert response["Cache-Control"] == "private, no-store"


class TestRenderWithoutPage:
    """A render with no page holds only what its template noted."""

    def test_nothing_noted_adds_nothing(self) -> None:
        assert scripts_manager.render(
            AssetCollector(), page_path=None, request=None, nonce=None
        ) == ("", {})


class TestEnvelopedRender:
    """A navigation applies no head, so its head scripts travel as manifest entries."""

    SCRIPTS = (
        Script("early", src="https://cdn.example/e.js", strategy=Strategy.BLOCKING),
        Script("late", src="https://cdn.example/l.js", strategy=Strategy.IDLE),
    )

    def _render(
        self, purpose: Purpose, depth: PrefetchDepth | None = None
    ) -> tuple[str, dict[str, object]]:
        request = RequestFactory().get("/")
        mark_purpose(request, purpose, depth)
        manager = ScriptsManager()
        with patch.object(manager, "tree", return_value=self.SCRIPTS):
            head, data = manager.render(
                AssetCollector(),
                page_path=Path("page.py"),
                request=request,
                nonce=lambda: None,
            )
        return head, dict(data)

    @pytest.mark.parametrize(
        ("purpose", "depth"),
        [
            (Purpose.NAVIGATE, None),
            (Purpose.PREFETCH, PrefetchDepth.SHELL),
            (Purpose.PREFETCH, PrefetchDepth.FULL),
        ],
    )
    def test_an_envelope_lists_every_script(
        self, purpose: Purpose, depth: PrefetchDepth | None
    ) -> None:
        head, data = self._render(purpose, depth)
        assert head == ""
        assert names(data["$scripts"]) == ["early", "late"]
        assert data["$scripts"][0]["strategy"] == "blocking"

    @pytest.mark.parametrize("purpose", [Purpose.DOCUMENT, Purpose.SPECULATION])
    def test_a_document_writes_its_head_scripts(self, purpose: Purpose) -> None:
        head, data = self._render(purpose)
        assert 'data-next-script="early"' in head
        assert names(data["$scripts"]) == ["late"]


HELD_PAGE = (
    'template = \'{% #consented "marketing" %}<video>'
    '{% script "optional" %}{% script "chat" %}'
    '{% use_script "https://cdn.example/x.js" %}'
    '{% use_module "https://cdn.example/m.mjs" %}'
    '{% use_script "https://cdn.example/both.js" %}'
    "{% #use_script %}window.y=1{% /use_script %}"
    '{% use_style "https://cdn.example/a.css" %}'
    "{% /consented %}"
    '{% use_script "https://cdn.example/both.js" %}'
    '{% #consented "marketing" %}'
    '{% use_script "https://cdn.example/x.js" %}{% /consented %}'
    '{% #consented "stats" %}{% script "nope" %}{% /consented %}\'\n'
)


class TestHeldScripts:
    """A client-rendered gated body hands its scripts to the runtime, in its category."""

    def test_they_wait_in_the_manifest(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        root = write_tree(
            tmp_path / "pages",
            page=HELD_PAGE + "cache = 60\n",
            layout=HEAD.replace("<title>", "{% collect_styles %}<title>"),
        )
        with caplog.at_level(logging.WARNING, "next.scripts.manager"):
            response = get(root, cookie=MARKETING, CONSENT=CATEGORIES)
        html = response.content.decode()
        assert 'src="https://cdn.example/x.js"' not in html
        assert 'src="https://cdn.example/m.mjs"' not in html
        assert ">window.y=1<" not in html
        assert 'data-next-script="optional"' not in html
        assert '<script src="https://cdn.example/both.js"' in html
        assert 'href="https://cdn.example/a.css"' in html
        entries = {entry["name"]: entry for entry in payload(response)["$scripts"]}
        assert entries["optional"]["category"] == "marketing"
        assert entries["chat"]["category"] == "necessary"
        assert entries["https://cdn.example/x.js"] == {
            "name": "https://cdn.example/x.js",
            "src": "https://cdn.example/x.js",
            "strategy": "defer",
            "category": "marketing",
            "attrs": {},
        }
        assert entries["https://cdn.example/m.mjs"]["attrs"] == {"type": "module"}
        [inline] = [name for name in entries if name.startswith("inline:")]
        assert entries[inline]["init"] == "window.y=1"
        assert "src" not in entries[inline]
        assert "https://cdn.example/both.js" not in entries
        assert "'nope'" in caplog.text

    def test_a_held_script_waits_for_its_own_category_and_the_block(
        self, tmp_path: Path
    ) -> None:
        # A marketing pixel inside an analytics block waits for both grants.
        root = write_tree(
            tmp_path / "pages",
            scripts=(
                "from next.scripts import Script\n"
                "scripts = (Script('tracker', src='https://px.example/t.js', "
                "category='marketing', auto=False),)\n"
            ),
            page=(
                'template = \'{% #consented "analytics" %}'
                '{% script "tracker" %}{% /consented %}\'\ncache = 60\n'
            ),
        )
        response = get(
            root, CONSENT={"CATEGORIES": ["necessary", "analytics", "marketing"]}
        )
        entries = {entry["name"]: entry for entry in payload(response)["$scripts"]}
        assert entries["tracker"]["category"] == "analytics marketing"

    def test_a_script_two_blocks_hold_waits_for_both(self, tmp_path: Path) -> None:
        root = write_tree(
            tmp_path / "pages",
            scripts=(
                "from next.scripts import Script\n"
                "scripts = (Script('tracker', src='https://px.example/t.js', "
                "auto=False),)\n"
            ),
            page=(
                'template = \'{% #consented "analytics" %}{% script "tracker" %}'
                '{% /consented %}{% #consented "marketing" %}{% script "tracker" %}'
                "{% /consented %}'\ncache = 60\n"
            ),
        )
        response = get(
            root, CONSENT={"CATEGORIES": ["necessary", "analytics", "marketing"]}
        )
        entries = {entry["name"]: entry for entry in payload(response)["$scripts"]}
        assert entries["tracker"]["category"] == "analytics marketing"

    def test_a_server_render_writes_a_granted_body_in_place(
        self, tmp_path: Path
    ) -> None:
        root = write_tree(tmp_path / "pages", page=HELD_PAGE)
        response = get(root, cookie=MARKETING, CONSENT=CATEGORIES)
        html = response.content.decode()
        assert '<script src="https://cdn.example/x.js"' in html
        assert 'data-next-script="optional"' in html
        assert all(
            not entry["name"].startswith("https://")
            for entry in payload(response)["$scripts"]
        )


BROKEN_BACKEND = {
    "BACKEND": "no.such.Backend",
    "CATEGORIES": ["necessary", "marketing"],
}


class TestBrokenConsentBackend:
    """A consent backend that fails costs the gated scripts, never the page."""

    def test_the_page_renders_with_every_category_denied(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture, client
    ) -> None:
        root = write_tree(tmp_path / "pages")
        client.cookies["next_consent"] = MARKETING
        with (
            routed(root, CONSENT=BROKEN_BACKEND),
            caplog.at_level(logging.ERROR, "next.consent.manager"),
        ):
            responses = [client.get("/"), client.get("/")]
        assert [response.status_code for response in responses] == [200, 200]
        html = responses[0].content.decode()
        assert "px.example" not in html.split("</head>")[0]
        data = payload(responses[0])
        assert data["$consent"]["decided"] is False
        assert "cookie" not in data["$consent"]
        assert count_logged(caplog, "next.consent.manager", "failed to load") == 1

    def test_debug_raises_naming_the_setting(self, tmp_path: Path) -> None:
        root = write_tree(tmp_path / "pages")
        client = Client(raise_request_exception=True)
        with (
            routed(root, CONSENT=BROKEN_BACKEND),
            override_settings(DEBUG=True),
            pytest.raises(BackendImportError) as caught,
        ):
            client.get("/")
        assert "NEXT_FRAMEWORK['CONSENT']['BACKEND']" in "".join(
            getattr(caught.value, "__notes__", [])
        )
