import reprlib
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from django.http import Http404
from django.test import override_settings
from django.utils.functional import Promise, lazy

import next.pages
import next.partial
import next.partial.errors
import next.partial.patches
from next.assets import CollectedAsset, KindRegistry
from next.assets.collector import AssetCollector
from next.assets.manager import get_asset_manager
from next.assets.runtime import html_finish
from next.deps import ContextReads
from next.diagnostics import degraded, watch_degraded
from next.errors import DurationError
from next.pages import ld
from next.pages.errors import PageMetadataShapeError
from next.pages.metadata import Metadata, resolve_metadata
from next.partial import Asset, FormMeta, Patches, PatchResponse
from next.partial.errors import (
    BuiltinPatchOpError,
    ForeignPageNotAuthorizedError,
    ReservedPatchKeyError,
)
from next.partial.headers import CONTENT_TYPE
from next.partial.patches import finished_zone
from next.partial.render import ZoneRenderResult, render_zone
from next.testing import override_next_settings
from tests.support import (
    BUILD_MANIFEST,
    MANIFEST_BACKENDS,
    BuildManifestBackend,
    file_router_config_entry,
    partial_request,
    write_page_chain,
)
from tests.support.logs import logged


INHERITING_ROOT = """
from next.pages import page


@page.context("board", inherit_context=True)
def board():
    return "Kanban"


@page.metadata(inherit=True)
def root_meta(board):
    return {"title": {"template": "{title} | " + board}}
"""
DENYING_LEAF = """
from django.core.exceptions import PermissionDenied

from next.pages import context

metadata = {"title": "Leaf"}
template = "leaf"


@context("gate", guard=True)
def gate():
    raise PermissionDenied
"""
ASYNC_ROOT = """
from next.pages import page


@page.metadata(inherit=True)
async def root_meta():
    return {"title": {"template": "{title} | Async"}}
"""
RAISING_ROOT = """
from next.pages import page


@page.metadata(inherit=True)
def root_meta():
    raise LookupError("board")
"""
GONE_ROOT = """
from django.http import Http404

from next.pages import page


@page.metadata(inherit=True)
def root_meta():
    raise Http404
"""
VISIT_ROOT = """
from django.http import HttpRequest

from next.pages import page


@page.metadata(inherit=True)
def root_meta(request: HttpRequest):
    tab = request.GET.get("tab", "-")
    return {"title": {"template": f"{{title}} | {request.method} {request.path} {tab}"}}
"""
LEAF_TITLE = 'template = "<p>Leaf</p>"\nmetadata = {"title": "Leaf"}\n'
STATIC_ROOT = 'metadata = {"title": {"template": "{title} | Static"}}\n'
ZONED_LEAF = """
from next.pages import page


@page.context("user")
def user():
    return "Ann"


@page.metadata
def leaf_meta(user):
    return {"title": user}
"""

SCOPED_LEAF = """
from next.pages import page


@page.context("shared", serialize=True)
def shared():
    return "all"


@page.context("own", serialize=True)
def own():
    return "mine"


@page.context("deep", serialize=True)
def deep():
    return "nested"


@page.context("other")
def other():
    return "theirs"
"""
SCOPED_BODY = (
    '{% zone "main" %}{{ shared }} {{ own }}'
    '{% zone "inner" %}{{ deep }}{% endzone %}{% endzone %}'
    '{% zone "side" %}{{ other }}{% endzone %}'
)

COUNTED_ROOT = """
from next.pages import page


@page.metadata(inherit=True)
def root_meta(shared):
    return {"title": {"template": "{title} | " + shared}}
"""
COUNTED_LEAF = """
from django.http import HttpRequest

from next.pages import page


@page.context("shared", serialize=True)
def shared(request: HttpRequest):
    request.calls.append("shared")
    return "all"


@page.context("own", serialize=True)
def own(request: HttpRequest):
    request.calls.append("own")
    return "mine"


@page.context("other")
def other(request: HttpRequest):
    request.calls.append("other")
    return "theirs"
"""
SPREAD_LEAF = (
    COUNTED_LEAF
    + """

@page.context(serialize=True)
def spread(request: HttpRequest):
    request.calls.append("spread")
    return {"spread": True}
"""
)
COUNTED_BODY = (
    '{% zone "main" %}{{ shared }} {{ own }}{% endzone %}'
    '{% zone "side" %}{{ other }}{% endzone %}'
)


def _routed(root: Path) -> override_settings:
    """Route the page tree under `root` as the only page backend."""
    entry = file_router_config_entry(pages_dir=root)
    return override_settings(NEXT_FRAMEWORK={"PAGE_BACKENDS": [entry]})


def _builder_for(root: Path, page_path: Path) -> Patches:
    """Return a builder whose posted origin is the URL routing `page_path`."""
    return Patches(
        partial_request(f"/{page_path.parent.relative_to(root).as_posix()}/")
    )


class TestAddAssetResolvesLoad:
    """`add_asset` stamps the insertion verb the kind registry knows."""

    @pytest.mark.parametrize(
        ("kind", "expected"), [("css", "link"), ("js", "script"), ("module", "module")]
    )
    def test_builtin_kind_carries_its_verb(self, kind: str, expected: str) -> None:
        envelope = Patches.versioned("v1").add_asset(kind, f"/a.{kind}").envelope()
        assert envelope.assets[0].as_dict()["load"] == expected

    def test_unregistered_kind_travels_without_a_verb(self) -> None:
        envelope = Patches.versioned("v1").add_asset("whatever", "/a.bin").envelope()
        assert envelope.assets[0].load is None
        assert envelope.assets[0].as_dict() == {"kind": "whatever", "url": "/a.bin"}

    def test_custom_renderer_kind_travels_without_a_verb(self, monkeypatch) -> None:
        registry = KindRegistry()
        registry.register(
            "jsx", extension=".jsx", slot="scripts", renderer="render_babel_tag"
        )
        monkeypatch.setattr(next.partial.patches, "default_kinds", registry)
        envelope = Patches.versioned("v1").add_asset("jsx", "/a.jsx").envelope()
        assert "load" not in envelope.assets[0].as_dict()

    def test_inline_asset_carries_its_verb(self) -> None:
        envelope = (
            Patches.versioned("v1").add_asset("css", "", inline=".x {}").envelope()
        )
        assert envelope.assets[0].as_dict()["load"] == "link"

    def test_a_stylesheet_is_page_scoped_under_the_router(self) -> None:
        with override_next_settings(ROUTER={"ENABLED": True}):
            envelope = (
                Patches.versioned("v1")
                .add_asset("css", "/a.css")
                .add_asset("css", "", inline=".x {}")
                .add_asset("js", "/a.js")
                .envelope()
            )
        assert [asset.scope for asset in envelope.assets] == ["page", "page", None]

    def test_a_stylesheet_has_no_scope_with_the_router_off(self) -> None:
        envelope = Patches.versioned("v1").add_asset("css", "/a.css").envelope()
        assert "scope" not in envelope.assets[0].as_dict()

    def test_inline_module_body_travels_without_a_verb(self) -> None:
        envelope = (
            Patches.versioned("v1")
            .add_asset("module", "", inline="export const a = 1;")
            .envelope()
        )
        assert envelope.assets[0].load is None
        assert "load" not in envelope.assets[0].as_dict()

    def test_inline_body_of_a_kind_without_a_wrapper_has_no_verb(
        self, monkeypatch
    ) -> None:
        registry = KindRegistry()
        registry.register(
            "snippet", extension=".snip", slot="scripts", renderer="render_script_tag"
        )
        monkeypatch.setattr(next.partial.patches, "default_kinds", registry)
        envelope = (
            Patches.versioned("v1").add_asset("snippet", "", inline="x()").envelope()
        )
        assert envelope.assets[0].load is None
        assert envelope.assets[0].as_dict()["inline"] == "x()"

    @pytest.mark.parametrize("renderer", ["render_babel_tag", "render_script_tag"])
    def test_an_unpatchable_kind_stays_out_of_the_envelope(
        self, monkeypatch, renderer: str
    ) -> None:
        registry = KindRegistry()
        registry.register(
            "jsx", extension=".jsx", slot="scripts", renderer=renderer, patchable=False
        )
        monkeypatch.setattr(next.partial.patches, "default_kinds", registry)
        envelope = (
            Patches.versioned("v1")
            .add_asset("jsx", "/a.jsx")
            .add_asset("jsx", "", inline="x()")
            .add_asset("js", "/a.js")
            .envelope()
        )
        assert [asset.kind for asset in envelope.assets] == ["js"]


class TestAddAssetFollowsTheBackendRewrite:
    """A hand-written asset reaches the client through the same hook a page does.

    The client inserts bare URLs itself, so a manifest skipping the hook breaks them.
    """

    def test_a_url_passes_through_the_backend_hook(self, monkeypatch) -> None:
        def prefix(url: str, *, request=None) -> str:
            assert request is not None
            return f"/pfx{url}"

        monkeypatch.setattr(get_asset_manager(), "asset_url", prefix)
        envelope = (
            Patches(partial_request("/"))
            .add_asset("css", "/static/app/x.css")
            .envelope()
        )
        assert envelope.assets[0].url == "/pfx/static/app/x.css"

    def test_an_inline_body_never_reaches_the_hook(self, monkeypatch) -> None:
        asked = []

        def record(url: str, *, request=None) -> str:
            asked.append(url)
            return url

        monkeypatch.setattr(get_asset_manager(), "asset_url", record)
        envelope = (
            Patches(partial_request("/"))
            .add_asset("css", "", inline=".x {}")
            .envelope()
        )
        assert envelope.assets[0].url == ""
        assert asked == []


class TestAddAssetResolvesTheReference:
    """A patch envelope and a full render put a value through the same resolution."""

    def test_a_name_reaches_the_envelope_as_a_public_url(self) -> None:
        envelope = (
            Patches(partial_request("/")).add_asset("css", "css/app.css").envelope()
        )
        assert envelope.assets[0].url == "/static/css/app.css"

    def test_a_ready_url_reaches_the_envelope_unchanged(self) -> None:
        envelope = (
            Patches(partial_request("/"))
            .add_asset("css", "https://cdn/app.css")
            .envelope()
        )
        assert envelope.assets[0].url == "https://cdn/app.css"

    def test_an_inline_body_never_reaches_the_resolver(self, monkeypatch) -> None:
        asked = []

        def record(reference: str) -> str:
            asked.append(reference)
            return reference

        monkeypatch.setattr(get_asset_manager(), "resolve_url", record)
        envelope = (
            Patches(partial_request("/"))
            .add_asset("css", "", inline=".x {}")
            .envelope()
        )
        assert envelope.assets[0].url == ""
        assert asked == []


class TestManifestBackendAnswersTheSameOnBothPaths:
    """A backend mapping names to build outputs agrees across page and patch.

    The build URL is no staticfiles name, so a second manifest pass would change it.
    """

    def test_a_patch_asset_carries_the_build_url_the_page_carries(self) -> None:
        with override_next_settings(**MANIFEST_BACKENDS):
            page_url = get_asset_manager().resolve_url("css/app.css")
            envelope = (
                Patches(partial_request("/")).add_asset("css", "css/app.css").envelope()
            )

        assert page_url == BUILD_MANIFEST["css/app.css"]
        assert envelope.assets[0].url == page_url

    def test_a_zone_asset_is_recorded_rather_than_resolved_again(self) -> None:
        with override_next_settings(**MANIFEST_BACKENDS):
            collector = get_asset_manager().create_collector()
            page_url = get_asset_manager().resolve_url("css/app.css")
            collector.add(CollectedAsset(url=page_url, kind="css"))
            backend = get_asset_manager().default_backend
            asked = list(backend.resolved)
            envelope = (
                Patches.versioned("v1")
                .absorb_zone_result(
                    ZoneRenderResult(html={}, bodies={}, collector=collector)
                )
                .envelope()
            )

        assert isinstance(backend, BuildManifestBackend)
        assert envelope.assets[0].url == page_url
        assert backend.resolved == asked


class TestPatchesBuilder:
    """The minimal builder emits HTML and HTML-less verbs in order."""

    def test_morph_is_the_default_verb(self) -> None:
        envelope = (
            Patches.versioned("v1").morph({"zone": "list"}, "<div></div>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "morph",
            "target": {"zone": "list"},
            "html": "<div></div>",
        }

    def test_morph_form_extract_marks_payload(self) -> None:
        envelope = (
            Patches.versioned("v1").morph_form("ab12", "<html></html>").envelope()
        )
        assert envelope.ops[0].as_dict()["extract"] is True

    def test_morph_form_extract_morphs_by_uid(self) -> None:
        envelope = (
            Patches.versioned("v1").morph_form("ab12", "<form></form>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "morph",
            "target": {"form": "ab12"},
            "html": "<form></form>",
            "extract": True,
        }

    def test_morph_facade_form_delegates_to_morph_form(self) -> None:
        facade = (
            Patches.versioned("v1").morph(form="ab12", html="<form></form>").envelope()
        )
        direct = Patches.versioned("v1").morph_form("ab12", "<form></form>").envelope()
        assert facade.ops[0].as_dict() == direct.ops[0].as_dict()

    def test_morph_rejects_an_unknown_selector(self) -> None:
        with pytest.raises(TypeError, match="unexpected keyword argument"):
            Patches.versioned("v1").morph(widget="ab12")

    def test_morph_rejects_conflicting_selectors(self) -> None:
        with pytest.raises(TypeError, match=r"\['form'\]"):
            Patches.versioned("v1").morph(zone="list", form="ab12")

    def test_morph_rejects_a_none_valued_selector(self) -> None:
        with pytest.raises(TypeError, match="needs a target mapping"):
            Patches.versioned("v1").morph(zone=None)

    def test_replace(self) -> None:
        envelope = (
            Patches.versioned("v1").replace({"zone": "list"}, "<div></div>").envelope()
        )
        assert envelope.ops[0].as_dict() == {
            "op": "replace",
            "target": {"zone": "list"},
            "html": "<div></div>",
        }

    def test_inner(self) -> None:
        envelope = Patches.versioned("v1").inner({"zone": "list"}, "<p></p>").envelope()
        assert envelope.ops[0].op == "inner"
        assert envelope.ops[0].html == "<p></p>"

    def test_remove(self) -> None:
        envelope = Patches.versioned("v1").remove({"css": "#row-1"}).envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "remove",
            "target": {"css": "#row-1"},
        }

    def test_event_default_detail(self) -> None:
        envelope = Patches.versioned("v1").event("saved").envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "event",
            "name": "saved",
            "detail": {},
        }

    def test_event_with_detail(self) -> None:
        envelope = Patches.versioned("v1").event("saved", {"id": 7}).envelope()
        assert envelope.ops[0].as_dict()["detail"] == {"id": 7}

    def test_chaining_preserves_order(self) -> None:
        envelope = (
            Patches.versioned("v1")
            .replace({"zone": "a"}, "<a></a>")
            .remove({"zone": "b"})
            .event("done")
            .envelope()
        )
        assert [op.op for op in envelope.ops] == ["replace", "remove", "event"]

    def test_assets_and_form(self) -> None:
        form = FormMeta(uid="ab12", valid=True)
        envelope = (
            Patches.versioned("v1").add_asset("css", "/x.css").set_form(form).envelope()
        )
        assert envelope.assets[0] == Asset(kind="css", url="/x.css", load="link")
        assert envelope.form is form

    def test_add_asset_records_an_inline_body(self) -> None:
        envelope = (
            Patches.versioned("v1").add_asset("css", "", inline=".x {}").envelope()
        )
        assert envelope.assets[0] == Asset(
            kind="css", url="", inline=".x {}", load="link"
        )

    def test_add_context_records_a_context_op(self) -> None:
        envelope = Patches.versioned("v1")._add_context({"unread": 3}).envelope()
        assert envelope.ops[0].as_dict() == {"op": "context", "data": {"unread": 3}}

    def test_version_carried(self) -> None:
        assert Patches.versioned("9f3c").envelope().version == "9f3c"

    def test_versioned_echo_of_rides_as_request_id(self) -> None:
        envelope = Patches.versioned("v1", echo_of="r1").envelope()
        assert envelope.request_id == "r1"

    def test_versioned_carries_no_request_id_by_default(self) -> None:
        assert Patches.versioned("v1").envelope().request_id is None

    def test_the_constructor_pins_a_version_like_versioned(self) -> None:
        request = partial_request()
        pinned = Patches(request, version="9f3c", echo_of="r1").envelope()
        assert pinned.version == "9f3c"
        assert pinned.request_id == "r1"

    def test_a_request_free_builder_needs_no_versioned_sugar(self) -> None:
        assert Patches(None, version="9f3c").envelope().version == "9f3c"


class TestRefreshWindow:
    """`refresh` takes its window as text with a unit and sends whole milliseconds."""

    @pytest.mark.parametrize("asked", [{}, {"within": None}], ids=["bare", "none"])
    def test_a_refresh_without_a_window_carries_the_zone_alone(self, asked) -> None:
        envelope = Patches(None).refresh(zone="feed", **asked).envelope()
        assert envelope.ops[0].as_dict() == {"op": "refresh", "zone": "feed"}

    @pytest.mark.parametrize(
        ("within", "ms"),
        [
            pytest.param("1s", 1000, id="seconds"),
            pytest.param("1.5s", 1500, id="decimal-seconds"),
            pytest.param("500ms", 500, id="milliseconds"),
            pytest.param("01s", 1000, id="leading-zero"),
            pytest.param("1ms", 1, id="one-millisecond"),
            pytest.param("0.001s", 1, id="one-millisecond-in-seconds"),
            pytest.param("1.4ms", 1, id="rounded-down-to-one"),
            pytest.param("1.0004s", 1000, id="rounded-down"),
            pytest.param("1.0006s", 1001, id="rounded-up"),
            pytest.param("86400s", 86_400_000, id="one-day"),
            pytest.param("86400000ms", 86_400_000, id="one-day-in-milliseconds"),
        ],
    )
    def test_a_window_travels_in_whole_milliseconds(self, within: str, ms: int) -> None:
        envelope = Patches(None).refresh(zone="feed", within=within).envelope()
        wire = envelope.ops[0].as_dict()
        assert wire == {"op": "refresh", "zone": "feed", "within": ms}
        assert type(wire["within"]) is int

    @pytest.mark.parametrize(
        "within",
        [
            pytest.param(1, id="integer"),
            pytest.param(0.25, id="float"),
            pytest.param(0, id="zero-integer"),
            pytest.param(True, id="boolean"),
            pytest.param(["1s"], id="list"),
            pytest.param("", id="empty"),
            pytest.param("1", id="no-unit"),
            pytest.param("s", id="no-amount"),
            pytest.param("soon", id="word"),
            pytest.param("0s", id="zero-seconds"),
            pytest.param("0ms", id="zero-milliseconds"),
            pytest.param("0.0s", id="zero-decimal"),
            pytest.param("0.4ms", id="rounded-down-to-zero"),
            pytest.param("0.9ms", id="short-of-a-millisecond"),
            pytest.param("-1s", id="negative"),
            pytest.param("+1s", id="signed"),
            pytest.param("1 s", id="inner-space"),
            pytest.param(" 1s", id="leading-space"),
            pytest.param("1s ", id="trailing-space"),
            pytest.param("1s\n", id="trailing-newline"),
            pytest.param("1S", id="upper-case-seconds"),
            pytest.param("500MS", id="upper-case-milliseconds"),
            pytest.param(".5s", id="no-leading-digit"),
            pytest.param("1.s", id="no-trailing-digit"),
            pytest.param("1,5s", id="decimal-comma"),
            pytest.param("1e3ms", id="exponent"),
            pytest.param("1_000ms", id="digit-separator"),
            pytest.param("\u0663s", id="non-ascii-digit"),
            pytest.param("1m", id="minutes"),
            pytest.param("1h", id="hours"),
            pytest.param("1s500ms", id="two-units"),
            pytest.param("86401s", id="above-a-day"),
            pytest.param("86400.0004s", id="above-a-day-by-a-fraction"),
            pytest.param("9" * 400 + "s", id="infinite"),
        ],
    )
    def test_any_other_window_is_refused_at_the_call(self, within) -> None:
        patches = Patches(None)
        with pytest.raises(DurationError) as caught:
            patches.refresh(zone="feed", within=within)
        assert str(caught.value) == (
            "Patches.refresh(within=...) takes text with a unit, like '1s' or '500ms', "
            f"from 1ms up to one day, got {reprlib.repr(within)}."
        )
        assert patches.envelope().ops == ()


def _meta(title: str | None, **rest: str | None) -> dict[str, object]:
    return {
        "title": title,
        "description": rest.get("description"),
        "canonical": rest.get("canonical"),
        "robots": rest.get("robots"),
    }


class TestMeta:
    """`meta` sends the four head tags the origin page would render, each or null."""

    def test_the_ancestor_template_wraps_the_title_of_the_verb(self) -> None:
        envelope = Patches(partial_request("/titled/leaf/")).meta("Wallets").envelope()
        assert envelope.ops[0].as_dict() == {"op": "meta", **_meta("Wallets · Site")}

    def test_the_verb_stands_in_the_place_of_the_own_title(self) -> None:
        envelope = Patches(partial_request("/titled/")).meta("Wallets").envelope()
        assert envelope.ops[0].extras == _meta("Wallets")

    def test_an_absolute_title_bypasses_the_template(self) -> None:
        envelope = (
            Patches(partial_request("/titled/leaf/"))
            .meta({"title": {"absolute": "Wallets"}})
            .envelope()
        )
        assert envelope.ops[0].extras == _meta("Wallets")

    def test_a_mapping_syncs_description_canonical_and_robots(self) -> None:
        with override_next_settings(SITE={"URL": "https://acme.example"}):
            envelope = (
                Patches(partial_request("/titled/leaf/"))
                .meta(
                    {
                        "title": "Wallets",
                        "description": "All of them",
                        "canonical": True,
                        "robots": {"index": False},
                    }
                )
                .envelope()
            )
        assert envelope.ops[0].extras == _meta(
            "Wallets · Site",
            description="All of them",
            canonical="https://acme.example/titled/leaf/",
            robots="noindex",
        )

    def test_the_title_travels_as_plain_text(self) -> None:
        envelope = (
            Patches(partial_request("/titled/leaf/")).meta("Tom & Jerry").envelope()
        )
        assert envelope.ops[0].extras["title"] == "Tom & Jerry · Site"

    def test_braces_in_the_title_stay_literal_under_the_template(self) -> None:
        builder = Patches(partial_request("/titled/leaf/"))
        envelope = builder.meta("Set {title} {0} {{x}}").envelope()
        assert envelope.ops[0].extras["title"] == "Set {title} {0} {{x}} · Site"

    def test_a_closed_site_ships_its_robots(self) -> None:
        with override_next_settings(SITE={"INDEXABLE": False}):
            envelope = Patches(partial_request("/titled/leaf/")).meta("W").envelope()
        assert envelope.ops[0].extras["robots"] == "noindex, nofollow"

    @pytest.mark.parametrize(
        "builder",
        [
            lambda: Patches.versioned("v1"),
            lambda: Patches(partial_request(origin=None)),
            lambda: Patches(partial_request("/_next/form/x/")),
        ],
        ids=["no_request", "no_origin", "foreign_origin"],
    )
    def test_a_builder_without_an_origin_page_folds_the_defaults_alone(
        self, builder: Callable[[], Patches]
    ) -> None:
        defaults = {"title": {"template": "{title} | Acme", "default": "Acme"}}
        with override_next_settings(METADATA={"DEFAULTS": defaults}):
            envelope = builder().meta("Wallets").envelope()
        assert envelope.ops[0].as_dict() == {"op": "meta", "title": "Wallets | Acme"}

    @pytest.mark.parametrize(
        "builder",
        [
            lambda: Patches.versioned("v1"),
            lambda: Patches(partial_request(origin=None)),
            lambda: Patches(partial_request("/_next/form/x/")),
        ],
        ids=["no_request", "no_origin", "foreign_origin"],
    )
    def test_a_builder_without_an_origin_page_leaves_a_self_canonical_alone(
        self, builder: Callable[[], Patches]
    ) -> None:
        defaults = {
            "canonical": True,
            "alternates": {"languages": True},
            "og": {"images": [{"url": "/og.png"}]},
            "twitter": {"images": ["/tw.png"]},
            "icons": {"icon": "/icon.svg"},
            "manifest": "/app.webmanifest",
            "links": [{"rel": "preload", "href": "/f.woff2", "as": "font"}],
            "jsonld": [ld.Node(id="#org", type="Organization", extra={"url": "/"})],
        }
        with override_next_settings(METADATA={"DEFAULTS": defaults}):
            extras = builder().meta("Wallets").envelope().ops[0].extras
        assert extras == {"title": "Wallets"}

    @pytest.mark.parametrize(
        "builder",
        [
            lambda: Patches.versioned("v1"),
            lambda: Patches(partial_request(origin=None)),
        ],
        ids=["no_request", "no_origin"],
    )
    def test_a_builder_without_an_origin_page_omits_the_unset_tags(
        self, builder: Callable[[], Patches]
    ) -> None:
        # A null would remove the tag, and the server does not know the origin's tags.
        extras = builder().meta({"description": "All"}).envelope().ops[0].extras
        assert extras == {"description": "All"}

    def test_a_builder_without_an_origin_page_degrades_under_refused_defaults(
        self,
    ) -> None:
        defaults = {"canonical": "javascript:x"}
        with override_next_settings(METADATA={"DEFAULTS": defaults}):
            watch_degraded()
            extras = Patches.versioned("v1").meta("Wallets").envelope().ops[0].extras
            assert degraded() is True
        assert extras == {"title": "Wallets", "robots": "noindex"}

    def test_a_builder_without_an_origin_page_sends_a_set_robots(self) -> None:
        with override_next_settings(SITE={"INDEXABLE": False}):
            extras = Patches.versioned("v1").meta("W").envelope().ops[0].extras
        assert extras == {"title": "W", "robots": "noindex, nofollow"}

    def test_the_blocks_the_op_omits_are_never_resolved(self) -> None:
        defaults = {
            "alternates": {"languages": True},
            "og": {"images": [{"url": "/og.png"}]},
            "jsonld": [ld.Node(id="#org", type="Organization", extra={"url": "/"})],
        }
        with (
            override_next_settings(METADATA={"DEFAULTS": defaults}),
            patch(
                "next.partial.patches.resolve_metadata", wraps=resolve_metadata
            ) as resolve,
        ):
            Patches(partial_request("/titled/leaf/")).meta("Wallets")
        folded = resolve.call_args.args[0]
        assert (folded.alternates, folded.og, folded.jsonld) == (None, None, ())

    def test_a_builder_without_a_request_ships_a_declared_canonical(self) -> None:
        with override_next_settings(
            SITE={"URL": "https://acme.example"},
            METADATA={"DEFAULTS": {"canonical": "/home/"}},
        ):
            extras = Patches.versioned("v1").meta("Wallets").envelope().ops[0].extras
        assert extras["canonical"] == "https://acme.example/home/"

    def test_a_lazy_title_is_evaluated_when_the_op_is_recorded(self) -> None:
        language = ["en"]
        title = lazy(lambda: f"Wallets ({language[0]})", str)()
        builder = Patches(partial_request("/titled/leaf/")).meta(title)
        language[0] = "de"
        payload = builder.envelope().ops[0].as_dict()
        assert payload == {"op": "meta", **_meta("Wallets (en) · Site")}
        assert isinstance(payload["title"], str)
        assert not isinstance(payload["title"], Promise)

    def test_a_refused_mapping_names_the_verb(self) -> None:
        with pytest.raises(PageMetadataShapeError) as caught:
            Patches.versioned("v1").meta({"canonical": "javascript:x"})
        assert caught.value.source == "Patches.meta"

    def test_op_refuses_the_builtin_verb(self) -> None:
        with pytest.raises(BuiltinPatchOpError):
            Patches.versioned("v1").op("meta", title="Wallets")

    def test_an_inherited_callable_template_wraps_the_title(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", INHERITING_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path):
            envelope = _builder_for(tmp_path, leaf).meta("Post").envelope()
        assert envelope.ops[0].extras == _meta("Post | Kanban")

    def test_an_async_inherited_callable_folds_into_the_head(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", ASYNC_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path):
            envelope = _builder_for(tmp_path, leaf).meta("Post").envelope()
        assert envelope.ops[0].extras == _meta("Post | Async")

    def test_an_inherited_callable_reads_a_get_visit_of_the_origin(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", VISIT_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path):
            envelope = _builder_for(tmp_path, leaf).meta("Post").envelope()
        assert envelope.ops[0].extras["title"] == "Post | GET /root/leaf/ -"

    def test_an_inherited_callable_reads_the_queued_url(self, tmp_path: Path) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", VISIT_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path):
            builder = _builder_for(tmp_path, leaf).replace_url("/root/leaf/?tab=2")
            envelope = builder.meta("Post").envelope()
        assert envelope.ops[1].extras["title"] == "Post | GET /root/leaf/ 2"

    def test_an_inherited_callable_runs_behind_the_origin_guard(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", INHERITING_ROOT), ("leaf", DENYING_LEAF)]
        )
        with _routed(tmp_path), pytest.raises(ForeignPageNotAuthorizedError):
            _builder_for(tmp_path, leaf).meta("Post")

    def test_a_raising_inherited_callable_skips_only_the_meta_op(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        next.partial.patches._failures.clear()
        _root, leaf = write_page_chain(
            tmp_path, [("root", RAISING_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path), caplog.at_level("ERROR", logger="next.partial.patches"):
            first = _builder_for(tmp_path, leaf).meta("Post").event("saved")
            second = _builder_for(tmp_path, leaf).meta("Post")
        assert [op.op for op in first.envelope().ops] == ["event"]
        assert second.envelope().ops == ()
        (record,) = logged(caplog, "next.partial.patches")
        assert "raised LookupError" in record.getMessage()

    def test_a_raising_inherited_callable_is_loud_under_debug(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", RAISING_ROOT), ("leaf", LEAF_TITLE)]
        )
        with (
            _routed(tmp_path),
            override_settings(DEBUG=True),
            pytest.raises(LookupError) as caught,
        ):
            _builder_for(tmp_path, leaf).meta("Post")
        assert "Patches.meta()" in caught.value.__notes__[0]

    def test_an_intended_404_of_an_inherited_callable_propagates(
        self, tmp_path: Path
    ) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", GONE_ROOT), ("leaf", LEAF_TITLE)]
        )
        with _routed(tmp_path), pytest.raises(Http404):
            _builder_for(tmp_path, leaf).meta("Post")

    def test_a_static_chain_runs_no_guard(self, tmp_path: Path) -> None:
        _root, leaf = write_page_chain(
            tmp_path, [("root", STATIC_ROOT), ("leaf", DENYING_LEAF)]
        )
        with _routed(tmp_path):
            envelope = _builder_for(tmp_path, leaf).meta("Post").envelope()
        assert envelope.ops[0].extras == _meta("Post | Static")

    @pytest.mark.parametrize(
        ("push", "canonical"),
        [
            ("/titled/leaf/?sort=x&page=2", "/titled/leaf/?page=2"),
            ("?page=4", "/titled/leaf/?page=4"),
            ("/titled/leaf/", "/titled/leaf/"),
            ("/titled/leaf/?page=5#rows", "/titled/leaf/?page=5"),
        ],
        ids=["path", "relative_query", "no_query", "fragment"],
    )
    def test_a_queued_url_names_the_address_of_the_canonical(
        self, push: str, canonical: str
    ) -> None:
        with override_next_settings(
            SITE={"URL": "https://acme.example"},
            METADATA={"DEFAULTS": {"canonical": True}, "CANONICAL_QUERY": ["page"]},
        ):
            envelope = (
                Patches(partial_request("/titled/leaf/?page=3"))
                .push_url(push)
                .toast("Saved")
                .meta("W")
                .envelope()
            )
        assert envelope.ops[2].extras["canonical"] == f"https://acme.example{canonical}"

    def test_meta_chains_in_order(self) -> None:
        envelope = (
            Patches(partial_request("/titled/leaf/"))
            .push_url("/titled/leaf/")
            .meta("Wallets")
            .envelope()
        )
        assert [op.op for op in envelope.ops] == ["url", "meta"]


class TestPatchResponse:
    """`PatchResponse` is an HttpResponse carrying serialized bytes."""

    def test_default_content_type_and_body(self) -> None:
        response = PatchResponse(b'{"version":"v1"}')
        assert response["Content-Type"] == CONTENT_TYPE
        assert response.content == b'{"version":"v1"}'

    def test_version_header_set(self) -> None:
        response = PatchResponse(b"{}", version="9f3c")
        assert response["X-Next-Version"] == "9f3c"

    def test_vary_headers_stamped(self) -> None:
        response = PatchResponse(b"{}")
        assert "X-Next-Merge" in response["Vary"]

    def test_the_vary_names_can_be_given(self) -> None:
        response = PatchResponse(b"{}", vary=("X-Next-Request", "Accept"))
        assert response["Vary"] == "X-Next-Request, Accept"

    def test_custom_status(self) -> None:
        response = PatchResponse(b"{}", status=409)
        assert response.status_code == 409

    def test_no_cache_ever_keeps_it(self) -> None:
        assert PatchResponse(b"{}")["Cache-Control"] == "private, no-store"


class TestBuilderExceptionSurface:
    """The one builder exception a caller catches is exported on the facade."""

    def test_foreign_page_error_stays_on_facade(self) -> None:
        assert "ForeignPageNotAuthorizedError" in next.partial.__all__
        assert (
            next.partial.ForeignPageNotAuthorizedError
            is next.partial.errors.ForeignPageNotAuthorizedError
        )


class TestReservedPatchKey:
    """A reserved structural key in a payload is refused at build time."""

    def test_op_frame_refuses_reserved_payload_key(self, custom_op: str) -> None:
        with pytest.raises(ReservedPatchKeyError) as exc:
            Patches.versioned("v1").op(custom_op, op="boom")
        assert exc.value.keys == frozenset({"op"})


class TestBuilderZoneManifest:
    """`morph_zone` ships the same inline and URL manifest as the view path."""

    def test_inline_and_url_assets_travel_together(self) -> None:
        envelope = (
            Patches(partial_request(origin="/zoned_inline/"))
            .morph(zone="styled")
            .envelope()
        )
        wire = [asset.as_dict() for asset in envelope.assets]
        assert {
            "kind": "css",
            "url": "",
            "inline": ".zone-styled { color: crimson; }",
            "load": "link",
        } in wire
        assert {
            "kind": "css",
            "url": "/static/next/tests/site_pages/zoned_inline.css",
            "load": "link",
        } in wire

    def test_inline_script_asset_travels(self) -> None:
        envelope = (
            Patches(partial_request(origin="/zoned_inline/"))
            .morph(zone="scripted")
            .envelope()
        )
        inline = [a.as_dict() for a in envelope.assets if a.url == ""]
        assert inline == [
            {
                "kind": "js",
                "url": "",
                "inline": 'console.log("zone scripted");',
                "load": "script",
            }
        ]

    def test_builder_path_carries_the_zone_context_op(self) -> None:
        envelope = (
            Patches(partial_request(origin="/zoned_inline/"))
            .morph(zone="styled")
            .envelope()
        )
        assert [op.as_dict() for op in envelope.ops][1:] == [
            {"op": "context", "data": {"seen": 7}}
        ]

    def test_explicit_context_still_rides_on_the_builder_path(self) -> None:
        envelope = (
            Patches(partial_request(origin="/zoned_inline/"))
            .morph(zone="styled", context=False)
            .context(seen=7)
            .envelope()
        )
        assert [op.op for op in envelope.ops] == ["morph", "context"]
        assert envelope.ops[1].as_dict() == {"op": "context", "data": {"seen": 7}}


class TestFinishedZone:
    """Zone HTML a builder morphs runs the active-link pass the response binds."""

    def test_unbound_keeps_the_html(self) -> None:
        html = "<nav></nav>"
        assert finished_zone(html) is html

    def test_bound_runs_the_pass(self) -> None:
        token = html_finish.set(str.upper)
        try:
            assert finished_zone("<nav></nav>") == "<NAV></NAV>"
        finally:
            html_finish.reset(token)

    def test_a_zone_morph_is_marked(self) -> None:
        token = html_finish.set(lambda html: f"{html}<!--marked-->")
        try:
            envelope = (
                Patches(partial_request(origin="/zoned_inline/"))
                .morph(zone="styled", context=False)
                .envelope()
            )
        finally:
            html_finish.reset(token)
        assert envelope.ops[0].html.endswith("<!--marked-->")


class TestZoneOverridesReachTheMetadataTag:
    """A `{% metadata %}` in a zone body reads the overrides of the morph."""

    def test_the_override_replaces_the_context_value(self, tmp_path: Path) -> None:
        (leaf,) = write_page_chain(tmp_path, [("leaf", ZONED_LEAF)])
        (leaf.parent / "template.djx").write_text(
            '{% zone "head" %}{% metadata %}{% endzone %}'
        )
        with _routed(tmp_path):
            builder = _builder_for(tmp_path, leaf)
            bob = builder.morph(zone="head", overrides={"user": "Bob"}).envelope()
            assert "<title>Bob</title>" in bob.ops[0].html
            ann = builder.morph(zone="head").envelope()
        assert "<title>Ann</title>" in ann.ops[1].html


@pytest.mark.usefixtures("framework_providers")
class TestZoneMorphRunsTheZoneGetContext:
    """`morph(zone=...)` runs only the context callables a zone GET of it runs."""

    @staticmethod
    def _morph_and_get(tmp_path: Path, zone: str) -> tuple[Patches, ZoneRenderResult]:
        (leaf,) = write_page_chain(tmp_path, [("leaf", SCOPED_LEAF)])
        (leaf.parent / "template.djx").write_text(SCOPED_BODY)
        with _routed(tmp_path):
            builder = _builder_for(tmp_path, leaf).morph(zone=zone)
            got = render_zone(leaf, (zone,), builder.request)
        return builder, got

    def test_an_unread_callable_stays_out(self, tmp_path: Path) -> None:
        builder, _got = self._morph_and_get(tmp_path, "main")
        ops = [op.as_dict() for op in builder.envelope().ops]
        assert ops[1] == {
            "op": "context",
            "data": {"shared": "all", "own": "mine", "deep": "nested"},
        }
        assert ops[0]["html"] == (
            '<div data-next-zone="main">all mine'
            '<div data-next-zone="inner">nested</div></div>'
        )

    @pytest.mark.parametrize("zone", ["main", "inner", "side"])
    def test_the_morph_matches_the_zone_get(self, tmp_path: Path, zone: str) -> None:
        builder, got = self._morph_and_get(tmp_path, zone)
        morph, context = builder.envelope().ops
        (absorbed,) = Patches.versioned("v1").absorb_zone_result(got).envelope().ops
        assert morph.html == got.html[zone]
        assert context.as_dict() == absorbed.as_dict()


class TestZoneDeltaReservedKeys:
    """A zone js-context delta never patches a reserved init-payload key."""

    @staticmethod
    def _result(js_context: dict[str, object]) -> ZoneRenderResult:
        """Build a zone result whose collector carries the given js-context."""
        collector = get_asset_manager().create_collector()
        for key, value in js_context.items():
            collector.add_js_context(key, value)
        return ZoneRenderResult(html={}, bodies={}, collector=collector)

    def test_reserved_key_is_dropped_from_the_delta(self) -> None:
        result = self._result({"$csrf": {"token": "forged"}, "unread": 3})
        envelope = Patches.versioned("v1").absorb_zone_result(result).envelope()
        assert envelope.ops[0].as_dict() == {"op": "context", "data": {"unread": 3}}

    def test_dev_key_is_dropped_too(self) -> None:
        result = self._result({"$dev": False, "unread": 3})
        envelope = Patches.versioned("v1").absorb_zone_result(result).envelope()
        assert envelope.ops[0].as_dict()["data"] == {"unread": 3}

    def test_only_reserved_keys_emit_no_context_op(self) -> None:
        result = self._result({"$csrf": {"token": "forged"}, "$dev": True})
        envelope = Patches.versioned("v1").absorb_zone_result(result).envelope()
        assert envelope.ops == ()

    def test_plain_delta_still_rides_out(self) -> None:
        result = self._result({"unread": 3})
        envelope = Patches.versioned("v1").absorb_zone_result(result).envelope()
        assert envelope.ops[0].as_dict() == {"op": "context", "data": {"unread": 3}}


class TestOriginRenderContextMemoised:
    """A builder reads the serialized names of a keyed page without a full build."""

    @staticmethod
    def _requested(
        monkeypatch: pytest.MonkeyPatch, build: Callable[[Patches], Patches]
    ) -> list[ContextReads | None]:
        requested: list[ContextReads | None] = []
        original = next.pages.page.build_render_context

        def _recording(*args, **kwargs) -> object:
            requested.append(kwargs.get("reads"))
            return original(*args, **kwargs)

        monkeypatch.setattr(next.pages.page, "build_render_context", _recording)
        build(Patches(partial_request())).envelope()
        return requested

    def test_a_zone_morph_builds_only_its_zone_context(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        requested = self._requested(
            monkeypatch,
            lambda b: b.context(flag=True).morph(zone="alpha").context(flag=False),
        )
        assert requested == [ContextReads(keys=frozenset({"greeting"}))]

    def test_context_alone_builds_no_render_context(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert self._requested(monkeypatch, lambda b: b.context(flag=True)) == []


@pytest.mark.usefixtures("framework_providers")
class TestBuilderRunsEachContextCallableOnce:
    """A builder runs each context callable of the origin page once a build."""

    @staticmethod
    def _run(
        tmp_path: Path, build: Callable[[Patches], Patches], leaf_source: str
    ) -> tuple[list[str], list[dict[str, object]]]:
        _root, leaf = write_page_chain(
            tmp_path, [("root", COUNTED_ROOT), ("leaf", leaf_source)]
        )
        (leaf.parent / "template.djx").write_text(COUNTED_BODY)
        with _routed(tmp_path):
            builder = _builder_for(tmp_path, leaf)
            request = builder.request
            request.calls = []
            ops = [op.as_dict() for op in build(builder).envelope().ops]
        return sorted(request.calls), ops

    def test_a_morph_runs_no_unread_callable(self, tmp_path: Path) -> None:
        calls, _ops = self._run(tmp_path, lambda b: b.morph(zone="main"), COUNTED_LEAF)
        assert calls == ["own", "shared"]

    def test_context_around_a_morph_runs_each_callable_once(
        self, tmp_path: Path
    ) -> None:
        calls, ops = self._run(
            tmp_path,
            lambda b: b.context(shared="x").morph(zone="main").context(own="y"),
            COUNTED_LEAF,
        )
        assert calls == ["own", "shared"]
        assert [op["data"] for op in ops if op["op"] == "context"] == [
            {"shared": "x"},
            {"shared": "all", "own": "y"},
        ]

    def test_context_alone_runs_no_callable(self, tmp_path: Path) -> None:
        calls, _ops = self._run(tmp_path, lambda b: b.context(own="z"), COUNTED_LEAF)
        assert calls == []

    def test_the_names_take_one_build_and_a_head_update_one_of_its_own(
        self, tmp_path: Path
    ) -> None:
        calls, ops = self._run(
            tmp_path,
            lambda b: b.context(spread=False).meta("Post").context(spread=True),
            SPREAD_LEAF,
        )
        names = ["other", "own", "shared", "spread"]
        assert calls == sorted(names * 2)
        assert ops[1]["title"] == "Post | all"

    def test_a_keyless_spread_reads_its_names_from_the_full_build(
        self, tmp_path: Path
    ) -> None:
        _calls, ops = self._run(
            tmp_path, lambda b: b.context(spread=False), SPREAD_LEAF
        )
        assert ops == [{"op": "context", "data": {"spread": False}}]


class TestNavigationBuilder:
    """The builder methods a navigation envelope is assembled with."""

    def test_replace_context_and_navigation_fields(self) -> None:
        patches = Patches(None, version="v")
        patches.replace_context({"user": 1}).navigation({"root": None})
        envelope = patches.envelope()
        assert envelope.ops[0].as_dict() == {
            "op": "context",
            "data": {"user": 1},
            "replace": True,
        }
        assert envelope.navigation == {"root": None}

    def test_an_unknown_navigation_field_raises(self) -> None:
        with pytest.raises(TypeError, match="unknown fields \\['nope'\\]"):
            Patches(None, version="v").navigation({"nope": 1})

    def test_head_writes_the_four_tags(self) -> None:
        resolved = resolve_metadata(Metadata(title="T"), request=None)
        (op,) = Patches(None, version="v").head(resolved).envelope().ops
        assert op.op == "meta"
        assert op.extras["title"] == "T"

    def test_page_assets_take_the_resolved_urls(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="/static/a.css", kind="css"))
        collector.add(CollectedAsset(url="", kind="js", inline="go()"))
        assets = Patches(None, version="v").page_assets(collector).envelope().assets
        assert {(asset.kind, asset.url, asset.inline) for asset in assets} == {
            ("css", "/static/a.css", None),
            ("js", "", "go()"),
        }

    def test_page_assets_skip_an_asset_a_backend_left_without_a_url(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="", kind="css"))
        collector.add(CollectedAsset(url="/static/b.js", kind="js"))
        assets = Patches(None, version="v").page_assets(collector).envelope().assets
        assert [(asset.kind, asset.url) for asset in assets] == [("js", "/static/b.js")]
