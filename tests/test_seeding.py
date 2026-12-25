import copy
from collections.abc import Callable, Iterator
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from django.http import HttpRequest
from django.template import Context, Template
from django.test import RequestFactory

from next.assets import AssetCollector
from next.csrf import token_minted
from next.seeding import (
    ACTION_ANCHOR_KEY,
    COLLECTOR_KEY,
    EMPTY_FRAME,
    JS_CONTEXT_KEY,
    JS_SERIALIZERS_KEY,
    PAGE_MODULE_PATH_KEY,
    REQUEST_KEY,
    TEMPLATE_PATH_KEY,
    CsrfToken,
    RenderContext,
    RenderFrame,
    ambient_frame,
    base_layer,
    current_ambient_frame,
    seed_collector,
)
from next.serializers import DjangoJsonSerializer


class _LoudSerializer(DjangoJsonSerializer):
    """Serializer that marks the values it encoded, so an override is visible."""

    def dumps(self, value: object) -> str:
        """Encode `value` behind a marker naming this serializer."""
        return super().dumps({"loud": value})


class TestSeedCollector:
    """The one seed both a page render and a zone render hand their bodies."""

    def test_the_collector_is_bound_into_the_context(self, tmp_path: Path) -> None:
        context_data: dict[str, object] = {}

        collector = seed_collector(tmp_path / "page.py", context_data)

        assert context_data[COLLECTOR_KEY] is collector

    def test_the_js_context_keys_are_taken_out_of_the_context(
        self, tmp_path: Path
    ) -> None:
        context_data: dict[str, object] = {
            JS_CONTEXT_KEY: {"user": "ada"},
            JS_SERIALIZERS_KEY: {},
        }

        collector = seed_collector(tmp_path / "page.py", context_data)

        assert JS_CONTEXT_KEY not in context_data
        assert JS_SERIALIZERS_KEY not in context_data
        assert collector.js_context_wire() == {"user": "ada"}

    def test_a_keyed_serializer_encodes_its_own_value(self, tmp_path: Path) -> None:
        context_data: dict[str, object] = {
            JS_CONTEXT_KEY: {"loud": 1, "plain": 2},
            JS_SERIALIZERS_KEY: {"loud": _LoudSerializer()},
        }

        collector = seed_collector(tmp_path / "page.py", context_data)

        assert collector.js_context_wire() == {"loud": {"loud": 1}, "plain": 2}

    def test_a_context_carrying_no_js_context_seeds_an_empty_one(
        self, tmp_path: Path
    ) -> None:
        collector = seed_collector(tmp_path / "page.py", {})

        assert collector.js_context_wire() == {}

    def test_a_js_context_of_the_wrong_type_is_dropped(self, tmp_path: Path) -> None:
        """A zone render is handed whatever context its caller kept."""
        context_data: dict[str, object] = {JS_CONTEXT_KEY: "not a mapping"}

        collector = seed_collector(tmp_path / "page.py", context_data)

        assert collector.js_context_wire() == {}

    def test_serializers_of_the_wrong_type_leave_the_values_standing(
        self, tmp_path: Path
    ) -> None:
        context_data: dict[str, object] = {
            JS_CONTEXT_KEY: {"user": "ada"},
            JS_SERIALIZERS_KEY: "not a mapping",
        }

        collector = seed_collector(tmp_path / "page.py", context_data)

        assert collector.js_context_wire() == {"user": "ada"}

    def test_the_assets_port_is_the_one_door(self, tmp_path: Path) -> None:
        """A rebound port serves the zone render exactly as it serves the page."""
        page_path = tmp_path / "page.py"
        assets = MagicMock()
        assets.create_collector.return_value = AssetCollector()
        slot = MagicMock()
        slot.get.return_value = assets

        with patch("next.seeding.assets_slot", slot):
            collector = seed_collector(page_path, {})

        assets.discover_page_assets.assert_called_once_with(page_path, collector)


class TestCsrfToken:
    """A token reads as its text and mints a secret for nothing but that text."""

    def test_it_reads_as_the_text_it_shows(self, rf: RequestFactory) -> None:
        token = CsrfToken(rf.get("/"))
        text = str(token)
        assert token == text
        assert hash(token) == hash(text)
        assert token != CsrfToken(rf.get("/"))

    def test_code_joins_and_measures_it_as_text(self, rf: RequestFactory) -> None:
        token = CsrfToken(rf.get("/"))
        text = str(token)
        assert "Token " + token == f"Token {text}"
        assert token + "!" == f"{text}!"
        assert len(token) == len(text)
        assert token.upper() == text.upper()

    @pytest.mark.parametrize(
        "read",
        [
            pytest.param(lambda token: hasattr(token, "resolve"), id="missing-name"),
            pytest.param(bool, id="truth"),
            pytest.param(copy.copy, id="copy"),
            pytest.param(lambda token: isinstance(token, Iterator), id="isinstance"),
            pytest.param(lambda token: token == 1, id="compare"),
        ],
    )
    def test_a_read_of_no_text_mints_nothing(
        self, rf: RequestFactory, read: Callable[[CsrfToken], object]
    ) -> None:
        request = rf.get("/")
        read(CsrfToken(request))
        assert not token_minted(request)


class TestRenderContext:
    """The context of every render carries its request and the token under its data."""

    def test_the_base_layer_is_the_one_django_builds(self) -> None:
        assert base_layer(None) == Context().dicts[0]

    @pytest.mark.parametrize(
        "derive",
        [
            pytest.param(lambda context: context.new({}), id="new"),
            pytest.param(copy.copy, id="copy"),
        ],
    )
    def test_a_context_made_of_it_keeps_the_request_and_the_token(
        self, rf: RequestFactory, derive: Callable[[RenderContext], RenderContext]
    ) -> None:
        request = rf.get("/")
        context = RenderContext({"row": 1}, request, autoescape=False, use_tz=True)
        made = derive(context)
        assert made.request is request
        assert made["csrf_token"] is context["csrf_token"]
        assert (made.autoescape, made.use_tz) == (False, True)

    def test_a_new_context_drops_the_data(self, rf: RequestFactory) -> None:
        made = RenderContext({"row": 1}, rf.get("/")).new({"cell": 2})
        assert ("row" in made, made["cell"], made["True"]) == (False, 2, True)

    def test_a_name_set_on_a_new_context_stays_there(self, rf: RequestFactory) -> None:
        context = RenderContext({"row": 1}, rf.get("/"))
        context.new()["cell"] = 2
        assert "cell" not in context

    def test_data_of_the_name_shadows_the_token(self, rf: RequestFactory) -> None:
        context = RenderContext({"csrf_token": "own"}, rf.get("/"))
        assert context["csrf_token"] == context.flatten()["csrf_token"] == "own"

    @pytest.mark.urls("tests.support.instances")
    def test_a_render_without_a_request_answers_as_django_does(self) -> None:
        context = RenderContext()
        assert "csrf_token" not in context
        assert Template("{% url 'polls:index' %}").render(context) == "/second/"


class TestRenderFrame:
    """The ambient keys a caller building its own context has to carry."""

    def test_the_anchor_lands_under_the_template_path_key(self, tmp_path: Path) -> None:
        context_data: dict[str, object] = {}
        anchor = tmp_path / "page.djx"

        RenderFrame(template_path=anchor).seed(context_data)

        assert context_data[TEMPLATE_PATH_KEY] is anchor

    def test_the_page_anchor_and_the_collector_ride_along(self, tmp_path: Path) -> None:
        context_data: dict[str, object] = {}
        collector = AssetCollector()
        frame = RenderFrame(page_module_path=tmp_path / "page.py", collector=collector)

        frame.seed(context_data)

        assert context_data[PAGE_MODULE_PATH_KEY] == tmp_path / "page.py"
        assert context_data[COLLECTOR_KEY] is collector

    def test_an_empty_frame_seeds_every_key_empty(self) -> None:
        """The frame is plain data, so an unbound one names no path of its own."""
        context_data: dict[str, object] = {}

        EMPTY_FRAME.seed(context_data)

        assert context_data[TEMPLATE_PATH_KEY] is None
        assert context_data[PAGE_MODULE_PATH_KEY] is None
        assert context_data[ACTION_ANCHOR_KEY] is None
        assert context_data[COLLECTOR_KEY] is None

    def test_the_request_is_left_to_the_render(self) -> None:
        """The render strategies stamp the request, so the seed keeps off it."""
        context_data: dict[str, object] = {}

        request = MagicMock(spec=HttpRequest)

        RenderFrame(request=request).seed(context_data)

        assert REQUEST_KEY not in context_data

    def test_the_frame_is_frozen(self, tmp_path: Path) -> None:
        frame = RenderFrame(template_path=tmp_path)

        with pytest.raises(FrozenInstanceError):
            frame.template_path = tmp_path / "other.djx"  # type: ignore[misc]

    def test_the_action_anchor_of_the_enclosing_form_is_kept(
        self, tmp_path: Path
    ) -> None:
        context_data: dict[str, object] = {}
        anchor = tmp_path / "component.py"

        RenderFrame(action_anchor=anchor).seed(context_data)

        assert context_data[ACTION_ANCHOR_KEY] is anchor


class TestAmbientFrame:
    """The frame a render publishes for the widgets a bind had no instance to reach."""

    def test_nothing_is_published_by_default(self) -> None:
        assert current_ambient_frame() is EMPTY_FRAME

    def test_the_frame_stands_for_the_block(self, tmp_path: Path) -> None:
        frame = RenderFrame(template_path=tmp_path / "page.djx")

        with ambient_frame(frame):
            assert current_ambient_frame() is frame

    def test_the_frame_around_it_comes_back(self, tmp_path: Path) -> None:
        """A nested form publishes its own frame and leaves the outer one standing."""
        outer = RenderFrame(template_path=tmp_path / "outer.djx")
        inner = RenderFrame(template_path=tmp_path / "inner.djx")

        with ambient_frame(outer):
            with ambient_frame(inner):
                assert current_ambient_frame() is inner
            assert current_ambient_frame() is outer

        assert current_ambient_frame() is EMPTY_FRAME
