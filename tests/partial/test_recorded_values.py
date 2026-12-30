import datetime as dt
import enum
import inspect
import math
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
from django.contrib.messages.storage.cookie import CookieStorage
from django.db.models import TextChoices
from django.urls import NoReverseMatch, reverse_lazy
from django.utils.functional import SimpleLazyObject, lazy
from django.utils.safestring import mark_safe
from django.utils.translation import gettext_lazy, override

from next.partial import Patches, PatchValueError
from next.partial.errors import PatchArgumentError
from next.partial.patches import MorphRoute, page_manager
from next.testing import NextClient, init_payload, override_next_settings
from tests.support import partial_request, plain_request, routed, write_page
from tests.support.serializers import WRAPPING, Wrapping, cycle


_NAME_ONE = "Pass plain data, or name a serializer of the type in JSON_SERIALIZER."


class _Size(TextChoices):
    SMALL = "s", gettext_lazy("Yes")


# Members whose `str()` is their name and not their text.
_Mixed = enum.Enum(
    "_Mixed", {"X": "x", "ID": "id", "REPLACE": "replace", "FLAG": "flag"}, type=str
)


@dataclass(frozen=True, slots=True)
class Argument:
    """One argument of a `Patches` method and what the envelope records of it.

    `label` is how the error names it where the method is a route of `morph()` or the
    argument has no keyword, and `note` tells two rows of one argument apart.
    """

    method: str
    name: str
    record: Callable[[Patches, object], object]
    read: Callable[[Patches], object]
    label: str = ""
    note: str = ""

    @property
    def id(self) -> str:
        return "-".join(filter(None, (self.method, self.name, self.note)))

    @property
    def where(self) -> str:
        return self.label or f"Patches.{self.method}({self.name}=...)"

    def recorded(self, value: object) -> object:
        """Return the wire value of the argument, given on a builder of its own."""
        patches = Patches(partial_request())
        self.record(patches, value)
        return self.read(patches)


def _extra(name: str) -> Callable[[Patches], object]:
    return lambda patches: patches.envelope().ops[-1].extras[name]


def _html(patches: Patches) -> object:
    return patches.envelope().ops[-1].html


def _target(name: str) -> Callable[[Patches], object]:
    return lambda patches: patches.envelope().ops[-1].target[name]


def _zone(patches: Patches) -> object:
    return patches.envelope().ops[0].target["zone"]


def _asset(name: str) -> Callable[[Patches], object]:
    return lambda patches: getattr(patches.envelope().assets[-1], name)


TEXTS = (
    Argument("toast", "text", lambda p, v: p.toast(v), _extra("text")),
    Argument("toast", "variant", lambda p, v: p.toast("x", v), _extra("variant")),
    Argument("title", "text", lambda p, v: p.title(v), _extra("title")),
    Argument("event", "name", lambda p, v: p.event(v), _extra("name")),
    Argument("refresh", "zone", lambda p, v: p.refresh(zone=v), _extra("zone")),
    Argument("layer_open", "zone", lambda p, v: p.layer_open(zone=v), _extra("zone")),
    Argument(
        "layer_close",
        "dismiss",
        lambda p, v: p.layer_close(dismiss=v),
        _extra("reason"),
    ),
    Argument("morph", "form", lambda p, v: p.morph(form=v, html="x"), _target("form")),
    Argument(
        "morph_form",
        "uid",
        lambda p, v: p.morph_form(v, "x"),
        _target("form"),
        label="Patches.morph(form=...)",
    ),
)
MARKUP = (
    Argument("morph", "html", lambda p, v: p.morph({"id": "a"}, v), _html),
    Argument(
        "morph", "html", lambda p, v: p.morph(form="a", html=v), _html, note="form"
    ),
    Argument(
        "morph_form",
        "html",
        lambda p, v: p.morph_form("a", v),
        _html,
        label="Patches.morph(html=...)",
    ),
    Argument("replace", "html", lambda p, v: p.replace({"id": "a"}, v), _html),
    Argument("inner", "html", lambda p, v: p.inner({"id": "a"}, v), _html),
    Argument("append", "html", lambda p, v: p.append({"id": "a"}, v), _html),
    Argument("prepend", "html", lambda p, v: p.prepend({"id": "a"}, v), _html),
    Argument(
        "add_asset",
        "inline",
        lambda p, v: p.add_asset("css", "", inline=v),
        _asset("inline"),
    ),
)
ZONES = (
    Argument("morph", "zone", lambda p, v: p.morph(zone=v), _zone),
    Argument(
        "morph_zone",
        "zone",
        lambda p, v: p.morph_zone(v),
        _zone,
        label="Patches.morph(zone=...)",
    ),
    Argument(
        "morph_foreign_zone",
        "zone",
        lambda p, v: p.morph_foreign_zone(v, "/zoned/"),
        _zone,
        label="Patches.morph(zone=...)",
    ),
    Argument(
        "morph_url",
        "zones",
        lambda p, v: p.morph_url("/zoned/", v),
        lambda patches: patches.envelope().ops[1].target["zone"],
        label="Patches.morph_url(*zones)",
    ),
)
NAMES = (
    Argument(
        "add_asset", "kind", lambda p, v: p.add_asset(v, "/a.css"), _asset("kind")
    ),
    Argument(
        "op",
        "name",
        lambda p, v: p.op(v),
        lambda patches: patches.envelope().ops[-1].op,
        label="Patches.op(name)",
    ),
)
MODES = (
    Argument(
        "append",
        "dedupe",
        lambda p, v: p.append({"id": "a"}, "x", dedupe=v),
        _extra("dedupe"),
    ),
    Argument(
        "prepend",
        "dedupe",
        lambda p, v: p.prepend({"id": "a"}, "x", dedupe=v),
        _extra("dedupe"),
    ),
    Argument(
        "morph_url",
        "history",
        lambda p, v: p.morph_url("/zoned/", "alpha", history=v),
        lambda patches: patches.envelope().ops[0].extras["action"],
    ),
)
URLS = (
    Argument("push_url", "href", lambda p, v: p.push_url(v), _extra("href")),
    Argument("replace_url", "href", lambda p, v: p.replace_url(v), _extra("href")),
    Argument("redirect", "href", lambda p, v: p.redirect(v), _extra("href")),
    Argument(
        "layer_open",
        "href",
        lambda p, v: p.layer_open(zone="z", href=v),
        _extra("href"),
    ),
    Argument("add_asset", "url", lambda p, v: p.add_asset("css", v), _asset("url")),
    Argument(
        "morph_url",
        "href",
        lambda p, v: p.morph_url(v, "alpha"),
        lambda patches: patches.envelope().ops[0].extras["href"],
    ),
)
EXTERNAL = Argument(
    "redirect",
    "href",
    lambda p, v: p.redirect(v, external=True),
    _extra("href"),
    note="external",
)
PAGES = (
    Argument("morph", "page", lambda p, v: p.morph(zone="alpha", page=v), _html),
    Argument(
        "morph_foreign_zone",
        "page",
        lambda p, v: p.morph_foreign_zone("alpha", v),
        _html,
        label="Patches.morph(page=...)",
    ),
)
FALLBACK = Argument(
    "response", "fallback", lambda p, v: p.response(fallback=v), lambda _patches: None
)
VERSIONS = (
    Argument(
        "versioned",
        "version",
        lambda _patches, v: Patches.versioned(v),
        lambda patches: patches.version,
        label="Patches(version=...)",
    ),
    Argument(
        "versioned",
        "echo_of",
        lambda _patches, v: Patches.versioned("v1", echo_of=v),
        lambda patches: patches.envelope().request_id,
        label="Patches(echo_of=...)",
    ),
)
VALUES = (
    Argument(
        "event",
        "detail",
        lambda p, v: p.event("saved", {"v": v}),
        lambda patches: patches.envelope().ops[-1].extras["detail"]["v"],
    ),
    Argument(
        "layer_close", "result", lambda p, v: p.layer_close(result=v), _extra("result")
    ),
    Argument(
        "op",
        "payload",
        lambda p, v: p.op("confetti", v=v),
        _extra("v"),
        label="Patches.op(v=...)",
    ),
    Argument(
        "context",
        "names",
        lambda p, v: p.context(flag=v),
        lambda patches: patches.envelope().ops[-1].extras["data"]["flag"],
        label="Patches.context(flag=...)",
    ),
    Argument(
        "morph",
        "context",
        lambda p, v: p.morph(zone="alpha", context={"flag": v}),
        lambda patches: patches.envelope().ops[-1].extras["data"]["flag"],
        label="Patches.morph(context={'flag': ...})",
    ),
    Argument(
        "navigation",
        "fields",
        lambda p, v: p.navigation({"consent": v}),
        lambda patches: patches.envelope().navigation["consent"],
        label="Patches.navigation(consent=...)",
        note="consent",
    ),
    Argument(
        "navigation",
        "fields",
        lambda p, v: p.navigation({"scripts": v}),
        lambda patches: patches.envelope().navigation["scripts"],
        label="Patches.navigation(scripts=...)",
        note="scripts",
    ),
)
TARGETS = (
    Argument("morph", "target", lambda p, v: p.morph({"key": v}, "x"), _target("key")),
    Argument(
        "replace", "target", lambda p, v: p.replace({"key": v}, "x"), _target("key")
    ),
    Argument("inner", "target", lambda p, v: p.inner({"key": v}, "x"), _target("key")),
    Argument(
        "append", "target", lambda p, v: p.append({"key": v}, "x"), _target("key")
    ),
    Argument(
        "prepend", "target", lambda p, v: p.prepend({"key": v}, "x"), _target("key")
    ),
    Argument("remove", "target", lambda p, v: p.remove({"key": v}), _target("key")),
)

TABLE = (
    *TEXTS,
    *MARKUP,
    *ZONES,
    *NAMES,
    *MODES,
    *URLS,
    EXTERNAL,
    *PAGES,
    FALLBACK,
    *VERSIONS,
    *VALUES,
    *TARGETS,
)
UNRECORDED = {
    ("morph", "overrides"): "a template variable of the render, which no op carries",
    ("morph", "url_kwargs"): "the arguments of the foreign page, which no op carries",
    ("morph_foreign_zone", "url_kwargs"): "the `url_kwargs` of `morph()`",
    ("morph_zone", "context"): "the `context` of `morph()`",
    ("morph_zone", "overrides"): "the `overrides` of `morph()`",
    ("redirect", "external"): "a flag that chooses the check of the URL",
    ("refresh", "within"): "a duration, recorded as whole milliseconds",
    ("versioned", "request"): "the request the builder is bound to",
}
EXEMPT = {
    "absorb_zone_result": "a zone render already wrote its context through JSON",
    "envelope": "it takes no argument",
    "head": "the metadata of a page render is resolved to text",
    "meta": "the metadata contract refuses a value that is no text",
    "morph_result": "a zone render already wrote its markup",
    "page_assets": "the collector of a render holds resolved URLs",
    "page_meta": "the metadata of a page render is resolved to text",
    "replace_context": "the collector of a render already wrote it through JSON",
    "set_csrf": "the framework alone calls it, with the text of a token",
    "set_form": "the framework alone calls it, with the error messages as text",
}

# Builders, as pytest-lazy-fixtures recurses into a parametrized value at collection.
TEXT_FORMS = [
    pytest.param(lambda: "x", "x", id="text"),
    pytest.param(lambda: gettext_lazy("Yes"), "Ja", id="lazy-text"),
    pytest.param(lambda: _Size.SMALL, "s", id="choice"),
    pytest.param(lambda: _Mixed.X, "x", id="mixed-in-enum"),
    pytest.param(lambda: SimpleLazyObject(lambda: "x"), "x", id="lazy-object"),
]
NO_TEXTS = [
    pytest.param(lambda: 5, "int", id="number"),
    pytest.param(lambda: b"x", "bytes", id="bytes"),
    pytest.param(lambda: dt.date(2026, 1, 2), "date", id="date"),
    pytest.param(lambda: {"a": 1}, "dict", id="dict"),
    pytest.param(
        lambda: SimpleLazyObject(lambda: {"a": 1}), "SimpleLazyObject", id="lazy-dict"
    ),
]
_UUID = uuid.UUID("12345678-1234-5678-1234-567812345678")
DATA = [
    pytest.param(lambda: gettext_lazy("Yes"), "Ja", id="lazy-text"),
    pytest.param(lambda: [gettext_lazy("Yes")], ["Ja"], id="lazy-text-in-a-list"),
    pytest.param(lambda: _Size.SMALL, "s", id="choice"),
    pytest.param(lambda: _Size.choices, [["s", "Ja"]], id="choices"),
    pytest.param(lambda: dt.date(2026, 1, 2), "2026-01-02", id="date"),
    pytest.param(lambda: Decimal("1.50"), "1.50", id="decimal"),
    pytest.param(lambda: _UUID, str(_UUID), id="uuid"),
    pytest.param(lambda: 5, 5, id="number"),
    pytest.param(lambda: True, True, id="flag"),
    pytest.param(lambda: "я", "я", id="non-ascii"),
]


NO_DATA = [
    pytest.param(lambda: {gettext_lazy("Yes"): 1}, id="lazy-key"),
    pytest.param(lambda: SimpleLazyObject(lambda: "x"), id="lazy-object"),
    pytest.param(lambda: SimpleLazyObject(lambda: {"a": 1}), id="lazy-dict"),
    pytest.param(lambda: {1, 2}, id="set"),
    pytest.param(lambda: math.nan, id="nan"),
    pytest.param(lambda: "a\ud800b", id="lone-surrogate"),
    pytest.param(cycle, id="cycle"),
]


def _each(*arguments: Argument) -> pytest.MarkDecorator:
    """Parametrize a test over arguments of the table."""
    return pytest.mark.parametrize(
        "argument", [pytest.param(item, id=item.id) for item in arguments]
    )


def _proxy(text: str) -> object:
    return lazy(lambda: text, str)()


pytestmark = pytest.mark.usefixtures("custom_op")


def _parameters(method: str) -> set[str]:
    """Return the arguments a method takes, a selector of `morph()` as one each."""
    names = set(inspect.signature(getattr(Patches, method)).parameters) - {"self"}
    if method == "morph":
        return names - {"route"} | MorphRoute.__optional_keys__
    return names


def test_every_argument_of_a_public_method_stands_in_the_table() -> None:
    public = {
        name
        for name, member in vars(Patches).items()
        if not name.startswith("_") and not isinstance(member, property)
    }
    assert public >= EXEMPT.keys()
    taken = {
        (method, name)
        for method in public - EXEMPT.keys()
        for name in _parameters(method)
    }
    covered = {(argument.method, argument.name) for argument in TABLE}
    assert covered.isdisjoint(UNRECORDED)
    assert covered | UNRECORDED.keys() == taken


class TestTexts:
    """A text argument is a plain string from the call on, and nothing else passes."""

    @_each(*TEXTS, *MARKUP)
    @pytest.mark.parametrize(("build", "expected"), TEXT_FORMS)
    def test_a_text_is_recorded_as_a_plain_string(
        self, argument, build, expected
    ) -> None:
        with override("de"):
            recorded = argument.recorded(build())
        assert recorded == expected
        assert type(recorded) is str

    @_each(*TEXTS, *MARKUP, *ZONES, *NAMES, *MODES)
    @pytest.mark.parametrize(("build", "kind"), NO_TEXTS)
    def test_any_other_value_is_refused_at_the_call(
        self, argument, build, kind
    ) -> None:
        patches = Patches(partial_request())
        with pytest.raises(
            PatchArgumentError, match=f"takes a string or a lazy string, not {kind}"
        ) as caught:
            argument.record(patches, build())
        assert isinstance(caught.value, PatchValueError)
        assert caught.value.where == argument.where
        assert patches.envelope().ops == ()

    @pytest.mark.parametrize(
        ("argument", "member"),
        [
            pytest.param(MODES[0], _Mixed.ID, id="append-dedupe"),
            pytest.param(MODES[1], _Mixed.ID, id="prepend-dedupe"),
            pytest.param(MODES[2], _Mixed.REPLACE, id="morph_url-history"),
        ],
    )
    def test_a_mode_of_a_mixed_in_enum_is_recorded_as_its_text(
        self, argument, member
    ) -> None:
        recorded = argument.recorded(member)
        assert recorded == member.value
        assert type(recorded) is str

    @pytest.mark.parametrize(
        "record",
        [
            pytest.param(lambda p: p.context(**{_Mixed.FLAG: 1}), id="context"),
            pytest.param(
                lambda p: p.morph(zone="alpha", context={_Mixed.FLAG: 1}), id="morph"
            ),
        ],
    )
    def test_a_context_name_of_a_mixed_in_enum_is_recorded_as_its_text(
        self, record
    ) -> None:
        data = record(Patches(partial_request())).envelope().ops[-1].extras["data"]
        assert data["flag"] == 1
        assert {type(name) for name in data} == {str}

    @pytest.mark.parametrize("method", ["toast", "title"])
    def test_none_is_no_text(self, method) -> None:
        with pytest.raises(PatchArgumentError, match=rf"Patches\.{method}\(text="):
            getattr(Patches(None), method)(None)

    @_each(*TEXTS, *MARKUP, *VERSIONS)
    def test_text_utf8_cannot_carry_is_refused(self, argument) -> None:
        with pytest.raises(PatchArgumentError, match="takes text UTF-8 can carry"):
            argument.record(Patches(partial_request()), "a\ud800b")

    @pytest.mark.parametrize("name", ["title", "description"])
    def test_a_head_text_utf8_cannot_carry_is_refused(self, name) -> None:
        with pytest.raises(PatchArgumentError, match=rf"Patches\.meta\({name}="):
            Patches(None).meta({name: "a\ud800b"})

    @_each(*TEXTS)
    def test_non_ascii_text_passes(self, argument) -> None:
        assert argument.recorded("сохранено") == "сохранено"

    @_each(*ZONES)
    def test_a_lazy_zone_name_addresses_its_zone(self, argument) -> None:
        recorded = argument.recorded(_proxy("alpha"))
        assert recorded == "alpha"
        assert type(recorded) is str

    @_each(*VERSIONS)
    def test_the_version_and_the_echo_are_texts(self, argument) -> None:
        assert argument.read(argument.record(Patches(None), _proxy("v2"))) == "v2"
        with pytest.raises(PatchArgumentError, match="not int"):
            argument.record(Patches(None), 5)

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            pytest.param("a &amp; b", "a &amp; b", id="plain"),
            pytest.param(mark_safe("a &amp; b"), "a & b", id="safe"),
        ],
    )
    def test_a_title_decodes_the_entities_of_a_safe_string(
        self, text, expected
    ) -> None:
        (op,) = Patches(None).title(text).envelope().ops
        assert op.extras == {"title": expected}


class TestUrls:
    """A URL argument takes a lazy string, read before any site or access check."""

    @_each(*URLS)
    def test_a_lazy_url_is_recorded_as_a_plain_string(self, argument) -> None:
        recorded = argument.recorded(_proxy("/zoned/"))
        assert recorded == "/zoned/"
        assert type(recorded) is str

    def test_a_lazy_external_url(self) -> None:
        recorded = EXTERNAL.recorded(_proxy("https://sso.example/x"))
        assert recorded == "https://sso.example/x"
        assert type(recorded) is str

    def test_a_lazy_fallback(self) -> None:
        response = Patches(plain_request()).response(fallback=_proxy("/after/"))
        assert response["Location"] == "/after/"

    @_each(*PAGES)
    def test_a_lazy_foreign_page_is_admitted_at_its_own_address(
        self, monkeypatch, argument
    ) -> None:
        asked: list[object] = []
        original = page_manager.admits

        def _spy(page_path, request, url_kwargs, dep_cache, *, visit):
            asked.append(visit.url)
            return original(page_path, request, url_kwargs, dep_cache, visit=visit)

        monkeypatch.setattr(page_manager, "admits", _spy)
        body = argument.recorded(_proxy("/zoned/"))
        assert body == '<div data-next-zone="alpha"><p>alpha hi</p></div>'
        assert asked == ["/zoned/"]
        assert type(asked[0]) is str

    @_each(*URLS, EXTERNAL, *PAGES, FALLBACK)
    @pytest.mark.parametrize(("build", "kind"), NO_TEXTS)
    def test_any_other_value_is_refused_before_the_request_is_read(
        self, argument, build, kind
    ) -> None:
        with pytest.raises(PatchArgumentError, match=f"not {kind}") as caught:
            argument.record(Patches(None), build())
        assert caught.value.where == argument.where

    def test_a_name_that_does_not_reverse_raises_at_the_call(self) -> None:
        patches = Patches(partial_request())
        with pytest.raises(NoReverseMatch):
            patches.push_url(reverse_lazy("nowhere"))
        assert patches.envelope().ops == ()


class TestValues:
    """A value is plain data from the call on, and what JSON cannot carry is refused."""

    @_each(*VALUES, *TARGETS)
    @pytest.mark.parametrize(("build", "expected"), DATA)
    def test_a_value_is_recorded_as_plain_data(self, argument, build, expected) -> None:
        with override("de"):
            recorded = argument.recorded(build())
        assert recorded == expected
        assert type(recorded) is type(expected)

    @_each(*VALUES, *TARGETS)
    @pytest.mark.parametrize("build", NO_DATA)
    def test_a_value_json_cannot_carry_is_refused_at_the_call(
        self, argument, build
    ) -> None:
        with pytest.raises(
            PatchValueError, match=r"^Patches\..* got a value JSON cannot carry\. "
        ) as caught:
            argument.record(Patches(partial_request()), build())
        assert caught.value.where == argument.where
        assert isinstance(caught.value.reason, TypeError | ValueError)
        assert caught.value.__cause__ is caught.value.reason

    @_each(*VALUES, *TARGETS)
    def test_a_later_change_of_the_value_never_reaches_the_envelope(
        self, argument
    ) -> None:
        patches = Patches(partial_request())
        rows = [1]
        argument.record(patches, rows)
        rows.append(2)
        assert argument.read(patches) == [1]

    def test_a_later_change_of_the_target_never_reaches_the_envelope(self) -> None:
        target = {"id": "a"}
        patches = Patches(None).remove(target)
        target["id"] = "b"
        assert patches.envelope().ops[0].target == {"id": "a"}

    @pytest.mark.parametrize(
        ("argument", "advice"),
        [
            pytest.param(VALUES[0], _NAME_ONE, id="project-serializer"),
            pytest.param(VALUES[-1], "Pass plain data.", id="navigation-field"),
            pytest.param(TARGETS[-1], "Pass plain data.", id="target"),
        ],
    )
    def test_the_error_advises_what_helps(self, argument, advice) -> None:
        with pytest.raises(PatchValueError) as caught:
            argument.record(Patches(partial_request()), {1})
        assert str(caught.value) == (
            f"{argument.where} got a value JSON cannot carry. Object of type set is "
            f"not JSON serializable. {advice}"
        )

    @_each(*TARGETS)
    def test_a_target_key_utf8_cannot_carry_is_refused(self, argument) -> None:
        call = getattr(Patches(None), argument.method)
        markup = () if argument.method == "remove" else ("x",)
        with pytest.raises(PatchValueError, match="surrogates not allowed") as caught:
            call({"\ud800": "x"}, *markup)
        assert caught.value.where == argument.where

    @_each(*TARGETS)
    @pytest.mark.parametrize("target", ["#list", 5], ids=["selector", "number"])
    def test_a_target_that_is_no_mapping_is_refused(self, argument, target) -> None:
        call = getattr(Patches(None), argument.method)
        markup = () if argument.method == "remove" else ("x",)
        kind = type(target).__name__
        with pytest.raises(
            PatchArgumentError, match=f"takes a mapping, not {kind}"
        ) as caught:
            call(target, *markup)
        assert caught.value.where == argument.where


class TestEventDetail:
    """The detail of an event settles to an object, the one shape the client takes."""

    @pytest.mark.parametrize(
        ("build", "expected"),
        [
            pytest.param(lambda: None, {}, id="none"),
            pytest.param(dict, {}, id="empty"),
            pytest.param(
                lambda: SimpleLazyObject(lambda: {"a": 1}), {"a": 1}, id="lazy-dict"
            ),
        ],
    )
    def test_a_mapping_is_an_object(self, build, expected) -> None:
        (op,) = Patches(None).event("saved", build()).envelope().ops
        assert op.extras["detail"] == expected

    @pytest.mark.parametrize("detail", [[1], "x", 5], ids=["list", "text", "number"])
    def test_any_other_shape_is_refused(self, detail) -> None:
        kind = type(detail).__name__
        with pytest.raises(PatchArgumentError, match=f"takes a mapping, not {kind}"):
            Patches(None).event("saved", detail)


class TestLanguage:
    """The language of a text is the one active at the call."""

    @_each(*TEXTS, *MARKUP, *VALUES, *TARGETS)
    def test_the_language_of_the_call_stays(self, argument) -> None:
        patches = Patches(partial_request())
        with override("de"):
            argument.record(patches, gettext_lazy("Yes"))
        with override("fr"):
            assert argument.read(patches) == "Ja"

    def test_a_flash_without_the_runtime_keeps_it_too(self) -> None:
        request = plain_request()
        storage = request._messages = CookieStorage(request)
        with override("de"):
            patches = Patches(request).toast(gettext_lazy("Yes"))
        with override("fr"):
            patches.response()
            assert [message.message for message in storage] == ["Ja"]


class TestOpPayload:
    """A custom verb carries any field but the structural ones."""

    def test_the_payload_may_name_the_parameters_of_the_method(self) -> None:
        payload = {"name": "gold", "self": 1}
        (op,) = Patches(None).op("confetti", **payload).envelope().ops
        assert op.as_dict() == {"op": "confetti", "name": "gold", "self": 1}

    def test_a_lazy_verb_is_recorded_as_a_plain_string(self) -> None:
        (op,) = Patches(None).op(_proxy("confetti")).envelope().ops
        assert type(op.op) is str


def test_a_model_the_serializer_writes_as_an_object_is_a_detail() -> None:
    pydantic = pytest.importorskip("pydantic")

    class Order(pydantic.BaseModel):
        id: int

    dotted = "next.serializers.PydanticJsonSerializer"
    with override_next_settings(JSON_SERIALIZER=dotted):
        patches = Patches(None).event("saved", Order(id=1))
        patches.layer_close(result=Order(id=2))
    event, close = patches.envelope().ops
    assert event.extras["detail"] == {"id": 1}
    assert close.extras["result"] == {"id": 2}


class TestProjectSerializer:
    """`JSON_SERIALIZER` writes the values, never the keys the framework reads."""

    @pytest.fixture(autouse=True)
    def _wrapping(self):
        with override_next_settings(JSON_SERIALIZER=WRAPPING):
            yield

    @pytest.mark.parametrize(
        ("call", "expected"),
        [
            pytest.param(
                lambda p: p.op("confetti", a=1, b=2),
                {"op": "confetti", "a": {"data": 1}, "b": {"data": 2}},
                id="op",
            ),
            pytest.param(
                lambda p: p.context(flag=1),
                {"op": "context", "data": {"flag": {"data": 1}}},
                id="context",
            ),
            pytest.param(
                lambda p: p.event("saved", {"id": 1}),
                {"op": "event", "name": "saved", "detail": {"data": {"id": 1}}},
                id="event",
            ),
            pytest.param(
                lambda p: p.remove({"key": 5}),
                {"op": "remove", "target": {"key": 5}},
                id="target",
            ),
        ],
    )
    def test_the_values_alone_pass_through_it(self, call, expected) -> None:
        patches = call(Patches(partial_request()))
        assert patches.envelope().ops[-1].as_dict() == expected

    def test_a_navigation_field_stays_out_of_its_reach(self) -> None:
        envelope = Patches(None).navigation({"consent": {"decided": True}}).envelope()
        assert envelope.navigation == {"consent": {"decided": True}}


_STATS_PAGE = f"""
from next.pages import context, page
from {Wrapping.__module__} import Wrapping

page.public()


@context({{declaration}}serialize=True, serializer=Wrapping())
def stats():
    return {{answer}}
"""


@pytest.mark.parametrize(
    ("declaration", "answer"),
    [
        pytest.param('"stats", ', "7", id="keyed"),
        pytest.param("", '{"stats": 7}', id="keyless"),
    ],
)
def test_one_context_key_has_one_shape_on_every_path(
    root: Path, declaration: str, answer: str
) -> None:
    (root / "layout.djx").write_text(
        "<html><head></head><body>{% template %}{% collect_scripts %}</body></html>"
    )
    source = _STATS_PAGE.format(declaration=declaration, answer=answer)
    write_page(root, "stats", source, body="<p>stats</p>")
    with routed(root, ROUTER={"ENABLED": True}):
        client = NextClient()
        document = init_payload(client.get("/stats/").content.decode())
        navigated = client.navigate("/stats/", origin="/stats/").envelope
        patched = Patches(partial_request(origin="/stats/")).context(stats=7)
        with pytest.raises(PatchValueError, match=r"the serializer= of the key writes"):
            Patches(partial_request(origin="/stats/")).context(stats={1})
    (sent,) = (op for op in navigated.ops if op["op"] == "context")
    assert document["stats"] == {"data": 7}
    assert sent["data"] == {"stats": {"data": 7}}
    assert patched.envelope().ops[0].extras["data"] == {"stats": {"data": 7}}
