import base64
import copy
import inspect
import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from django.conf import settings
from django.contrib.auth.models import AnonymousUser, User
from django.core.management import call_command
from django.http import Http404, HttpRequest, QueryDict
from django.test import override_settings
from kanban.demo import DEMO_PASSWORD, seed_demo
from kanban.deps import CardProvider, DCard, scope
from kanban.forms import WIP_LIMIT_REACHED, CreateCardForm, MoveCardForm
from kanban.models import Board, BoardQuerySet, Card, Column
from kanban.signals import inject_vite_dev_assets
from next_dj_examples_shared.vite import ViteBuildError, ViteManifestBackend

from next.assets import AssetCollector, CollectedAsset
from next.testing import loaded_module, make_resolution_context


pytestmark = pytest.mark.django_db

_COMPONENTS = (
    Path(__file__).parent.parent
    / "kanban"
    / "pages"
    / "board"
    / "[int:board]"
    / "_components"
)


def _param(annotation: object) -> inspect.Parameter:
    return inspect.Parameter(
        "value", inspect.Parameter.POSITIONAL_OR_KEYWORD, annotation=annotation
    )


def _post_request(**post) -> HttpRequest:
    request = HttpRequest()
    request.method = "POST"
    posted = QueryDict(mutable=True)
    posted.update(post)
    request.POST = posted
    return request


@pytest.fixture()
def board() -> Board:
    return Board.objects.create(title="Test", slug="test")


@pytest.fixture()
def two_columns(board: Board) -> tuple[Column, Column]:
    a = Column.objects.create(board=board, title="A", position=0)
    b = Column.objects.create(board=board, title="B", position=1)
    return a, b


@pytest.fixture()
def column(two_columns: tuple[Column, Column]) -> Column:
    return two_columns[0]


@pytest.fixture()
def make_card(column: Column) -> Callable[..., Card]:
    def _make(**fields) -> Card:
        return Card.objects.create(
            **{"column": column, "title": "Card", "body": "", "position": 0, **fields}
        )

    return _make


class TestModelStrings:
    def test_board_str(self, board: Board) -> None:
        assert str(board) == "Test"

    def test_column_str(self, column: Column) -> None:
        assert str(column) == "A"

    def test_card_str(self, make_card: Callable[..., Card]) -> None:
        assert str(make_card(title="Hello")) == "Hello"


class TestCardExcerptProperty:
    @pytest.mark.parametrize(
        ("body", "expected"),
        [("Short", "Short"), ("", "")],
        ids=["short_body", "empty_body"],
    )
    def test_body_under_the_limit_is_returned_verbatim(
        self, make_card: Callable[..., Card], body, expected
    ) -> None:
        assert make_card(body=body).excerpt == expected

    def test_long_body_truncated_with_ellipsis(
        self, make_card: Callable[..., Card]
    ) -> None:
        result = make_card(body="x" * 200).excerpt
        assert result.endswith("…")
        assert len(result) <= 100


class TestScopeDependency:
    def test_scope_is_the_visitor(self) -> None:
        request = HttpRequest()
        request.user = AnonymousUser()
        assert scope(request) is request.user


class TestBoardVisibility:
    def test_every_board_is_visible_to_an_anonymous_visitor(self, board: Board) -> None:
        archived = Board.objects.create(title="Old", slug="old", archived=True)
        visible = set(Board.objects.visible_to(AnonymousUser()))
        assert visible == {board, archived}


class TestCardProvider:
    @pytest.mark.parametrize(
        ("annotation", "http_request", "expected"),
        [
            (DCard[Card], _post_request(card_id="7"), True),
            (DCard[Card], _post_request(), False),
            (DCard[Card], None, False),
            (int, None, False),
        ],
        ids=[
            "post_carries_card_id",
            "post_without_card_id",
            "no_request",
            "non_dcard_annotation",
        ],
    )
    def test_can_handle(self, annotation, http_request, expected) -> None:
        provider = CardProvider()
        ctx = make_resolution_context(request=http_request)
        assert provider.can_handle(_param(annotation), ctx) is expected

    def test_resolve_returns_card_for_post_id(
        self, make_card: Callable[..., Card]
    ) -> None:
        card = make_card(title="Move me")
        provider = CardProvider()
        ctx = make_resolution_context(request=_post_request(card_id=str(card.pk)))
        assert provider.can_handle(_param(DCard[Card]), ctx)
        assert provider.resolve(_param(DCard[Card]), ctx) == card

    def test_resolve_raises_404_when_missing(self) -> None:
        provider = CardProvider()
        ctx = make_resolution_context(request=_post_request(card_id="99999"))
        with pytest.raises(Http404):
            provider.resolve(_param(DCard[Card]), ctx)

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [(DCard[Card], None), (int, False)],
        ids=["dcard_subscript", "plain_int"],
    )
    def test_static_can_handle(self, annotation, expected) -> None:
        provider = CardProvider()
        assert provider.static_can_handle(_param(annotation)) is expected

    def test_no_filler_is_compiled(self) -> None:
        provider = CardProvider()
        assert provider.compile_resolve(_param(DCard[Card])) is None


def _hide_secret_boards(self: BoardQuerySet, user: object) -> BoardQuerySet:
    return self.exclude(slug="secret")


def _create_form(**post) -> CreateCardForm:
    kwargs = CreateCardForm.get_form_kwargs(_post_request(**post), user=AnonymousUser())
    return CreateCardForm(data=post, **kwargs)


def _move_form(**post) -> MoveCardForm:
    kwargs = MoveCardForm.get_form_kwargs(_post_request(**post), user=AnonymousUser())
    return MoveCardForm(data=post, **kwargs)


class TestMoveCardFormTargets:
    def test_form_kwargs_offer_the_columns_of_the_card_board(
        self, two_columns: tuple[Column, Column], make_card: Callable[..., Card]
    ) -> None:
        Column.objects.create(
            board=Board.objects.create(title="Other", slug="other"),
            title="X",
            position=0,
        )
        card = make_card(title="Move me")
        request = _post_request(card_id=str(card.pk))
        kwargs = MoveCardForm.get_form_kwargs(request, user=AnonymousUser())
        assert set(kwargs["targets"]) == set(two_columns)
        assert kwargs["initial"] == {}

    def test_cross_board_target_is_not_a_valid_choice(
        self, make_card: Callable[..., Card]
    ) -> None:
        other_board = Board.objects.create(title="Other", slug="other")
        other_col = Column.objects.create(board=other_board, title="X", position=0)
        card = make_card(title="Stay")
        form = _move_form(
            card_id=str(card.pk), target_column=str(other_col.pk), target_position="0"
        )
        assert not form.is_valid()
        assert "target_column" in form.errors

    def test_same_board_target_validates(
        self, column: Column, make_card: Callable[..., Card]
    ) -> None:
        card = make_card(title="Move me")
        form = _move_form(
            card_id=str(card.pk), target_column=str(column.pk), target_position="0"
        )
        assert form.is_valid()
        assert form.cleaned_data["target_column"] == column

    def test_unknown_card_leaves_no_valid_target(self) -> None:
        form = _move_form(card_id="99999", target_column="99999", target_position="0")
        assert not form.is_valid()
        assert "target_column" in form.errors

    def test_non_numeric_card_offers_no_target(self, column: Column) -> None:
        form = _move_form(
            card_id="abc", target_column=str(column.pk), target_position="0"
        )
        assert not form.is_valid()
        assert "target_column" in form.errors

    def test_missing_card_offers_no_target(self, column: Column) -> None:
        form = _move_form(card_id="", target_column=str(column.pk))
        assert not form.is_valid()
        assert "target_column" in form.errors

    def test_form_built_without_targets_offers_none(self, column: Column) -> None:
        form = MoveCardForm(
            data={"target_column": str(column.pk), "target_position": "0"}
        )
        assert not form.is_valid()
        assert "target_column" in form.errors


class TestCreateCardFormClean:
    def test_wip_limit_blocks_creation(
        self, column: Column, make_card: Callable[..., Card]
    ) -> None:
        column.wip_limit = 1
        column.save()
        make_card(title="One")

        form = _create_form(column=str(column.pk), title="Two")
        assert not form.is_valid()
        assert "WIP limit" in str(form.errors)

    def test_unknown_column_rejected(self) -> None:
        form = _create_form(column="99999", title="Lost")
        assert not form.is_valid()
        assert "column" in form.errors

    def test_blank_form_short_circuits_clean(self) -> None:
        form = _create_form(column="", title="")
        assert not form.is_valid()
        assert "column" in form.errors

    def test_column_of_a_board_outside_the_scope_is_rejected(
        self, column: Column
    ) -> None:
        secret = Board.objects.create(title="Secret", slug="secret")
        hidden = Column.objects.create(board=secret, title="Hidden", position=0)
        with patch.object(BoardQuerySet, "visible_to", _hide_secret_boards):
            assert _create_form(column=str(column.pk), title="Own").is_valid()
            form = _create_form(column=str(hidden.pk), title="Injected")
        assert not form.is_valid()
        assert "column" in form.errors

    def test_form_built_without_columns_offers_none(self, column: Column) -> None:
        form = CreateCardForm(data={"column": str(column.pk), "title": "Lost"})
        assert not form.is_valid()
        assert "column" in form.errors


def _vite_backend(**options: str) -> ViteManifestBackend:
    return ViteManifestBackend(
        {"OPTIONS": {"KIND": "jsx", "DIST": "kanban/dist", **options}}
    )


class TestViteBackendForJsx:
    """The shared Vite backend serves `.jsx` from the dev server or the manifest."""

    def test_another_kind_goes_to_staticfiles(self) -> None:
        backend = _vite_backend(DEV_ORIGIN="http://localhost:5173")
        url = backend.register_file(Path("/tmp/style.css"), "kanban/style.css", "css")
        assert "kanban/style.css" in url

    @pytest.mark.parametrize(
        ("vite_root", "source_path", "expected"),
        [
            ("/vite", "/vite/kanban/page.jsx", "http://localhost:5173/kanban/page.jsx"),
            (
                "/other",
                "/different/component.jsx",
                "http://localhost:5173/component.jsx",
            ),
            ("", "/any/path/page.jsx", "http://localhost:5173/page.jsx"),
        ],
        ids=["inside_vite_root", "outside_vite_root", "no_vite_root"],
    )
    def test_a_dev_origin_serves_the_source(
        self, vite_root, source_path, expected
    ) -> None:
        backend = _vite_backend(DEV_ORIGIN="http://localhost:5173", VITE_ROOT=vite_root)
        assert backend.register_file(Path(source_path), "page", "jsx") == expected

    def test_the_manifest_serves_the_built_file(self, tmp_path: Path) -> None:
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps({"page.jsx": {"file": "assets/page-abc.js"}}))
        backend = _vite_backend(MANIFEST_PATH=str(manifest), VITE_ROOT=str(tmp_path))
        url = backend.register_file(tmp_path / "page.jsx", "page", "jsx")
        assert url.endswith("kanban/dist/assets/page-abc.js")
        manifest.unlink()
        assert backend.register_file(tmp_path / "page.jsx", "page", "jsx") == url

    @pytest.mark.parametrize(
        ("manifest", "message"),
        [("{}", "does not contain page.jsx"), (None, "manifest is missing")],
        ids=["stale_build", "no_build"],
    )
    def test_a_build_without_the_file_is_an_error(
        self, tmp_path: Path, manifest, message
    ) -> None:
        path = tmp_path / "manifest.json"
        if manifest is not None:
            path.write_text(manifest)
        backend = _vite_backend(MANIFEST_PATH=str(path), VITE_ROOT=str(tmp_path))
        with pytest.raises(ViteBuildError, match=message):
            backend.register_file(tmp_path / "page.jsx", "page", "jsx")


def _decode_preamble_data_url(url: str) -> str:
    prefix = "data:text/javascript;base64,"
    assert url.startswith(prefix)
    return base64.b64decode(url[len(prefix) :]).decode()


def _asset_backend_origin(origin: str):
    config = copy.deepcopy(settings.NEXT_FRAMEWORK)
    for backend in config["ASSET_BACKENDS"]:
        backend.setdefault("OPTIONS", {})["DEV_ORIGIN"] = origin
    return override_settings(NEXT_FRAMEWORK=config)


class TestInjectViteDevAssetsGuard:
    def test_skips_when_no_jsx_assets(self) -> None:
        collector = AssetCollector()
        inject_vite_dev_assets(collector=collector)
        assert collector.assets_in_slot("scripts") == ()

    def test_injects_when_jsx_present(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="/static/page.jsx", kind="jsx"))
        inject_vite_dev_assets(collector=collector)
        urls = [a.url for a in collector.assets_in_slot("scripts")]
        preamble_idx = next(i for i, u in enumerate(urls) if u.startswith("data:"))
        vite_idx = next(i for i, u in enumerate(urls) if "@vite/client" in u)
        jsx_idx = next(i for i, u in enumerate(urls) if "page.jsx" in u)
        assert preamble_idx < vite_idx < jsx_idx
        assert "RefreshRuntime" in _decode_preamble_data_url(urls[preamble_idx])

    def test_uses_backend_origin(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="/static/page.jsx", kind="jsx"))
        with _asset_backend_origin("http://example.test:4242"):
            inject_vite_dev_assets(collector=collector)
        urls = [a.url for a in collector.assets_in_slot("scripts")]
        assert "http://example.test:4242/@vite/client" in urls
        preamble = next(u for u in urls if u.startswith("data:"))
        decoded = _decode_preamble_data_url(preamble)
        assert 'from "http://example.test:4242/@react-refresh"' in decoded

    def test_skips_when_no_dev_origin_configured(self) -> None:
        collector = AssetCollector()
        collector.add(CollectedAsset(url="/static/page.jsx", kind="jsx"))
        with _asset_backend_origin(""):
            inject_vite_dev_assets(collector=collector)
        urls = [a.url for a in collector.assets_in_slot("scripts")]
        assert urls == ["/static/page.jsx"]


class TestColumnCardsContext:
    def test_returns_only_the_column_own_cards(
        self, two_columns: tuple[Column, Column], make_card: Callable[..., Card]
    ) -> None:
        col_a, col_b = two_columns
        mine = make_card(title="A")
        theirs = make_card(column=col_b, title="B")
        mod = loaded_module(_COMPONENTS / "column" / "component.py")
        qs = mod.cards(col_a)
        assert mine in qs
        assert theirs not in qs


class TestCardExcerptComponent:
    def test_delegates_to_model_property(self, make_card: Callable[..., Card]) -> None:
        card = make_card(body="Hi")
        mod = loaded_module(_COMPONENTS / "card" / "component.py")
        assert mod.excerpt(card) == "Hi"


class TestCreateCardHandlerRace:
    """Authoritative WIP check inside the handler rejects a racing post."""

    def test_handler_returns_400_when_limit_filled_after_clean(
        self, column: Column, make_card: Callable[..., Card]
    ) -> None:
        column.wip_limit = 2
        column.save()
        form = _create_form(column=str(column.pk), title="Late")
        make_card(title="One")
        assert form.is_valid()
        make_card(title="Two", position=1)

        request = HttpRequest()
        response = form.on_valid(request)
        assert response.status_code == 400
        assert response["Content-Type"] == "text/plain; charset=utf-8"
        assert response.content.decode() == WIP_LIMIT_REACHED


class TestDemoSeed:
    """The demo dataset lives in a seed module rather than a data migration."""

    def test_command_creates_the_demo_boards(self) -> None:
        call_command("seed_demo")
        assert set(Board.objects.values_list("slug", flat=True)) == {
            "engineering-roadmap",
            "marketing-launch",
            "old-experiments",
        }
        cards = Card.objects.filter(column__board__slug="engineering-roadmap")
        assert cards.count() == 4

    def test_seeding_twice_keeps_one_copy(self, demo_data: None) -> None:
        seed_demo()
        assert Board.objects.count() == 3

    def test_seeding_creates_each_demo_member_once(self, demo_data: None) -> None:
        seed_demo()
        members = User.objects.order_by("username")
        assert [(m.username, m.get_full_name()) for m in members] == [
            ("ada", "Ada Lovelace"),
            ("grace", "Grace Hopper"),
        ]
        assert members[0].check_password(DEMO_PASSWORD)
