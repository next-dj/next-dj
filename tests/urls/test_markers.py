from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum, IntEnum
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import pytest
from django.core.exceptions import BadRequest
from django.http import HttpRequest, QueryDict
from django.urls import ResolverMatch

from next.deps import RegisteredParameterProvider
from next.testing import override_next_settings
from next.urls import ParameterValueError
from next.urls.markers import (
    DQuery,
    DUrl,
    HttpRequestProvider,
    QueryParamProvider,
    UrlByAnnotationProvider,
    UrlKwargsProvider,
    kwarg_refusal,
    marker_refusal,
)
from tests.support import (
    _ctx,
    default_page_router_config,
    inspect_parameter,
    write_page,
)
from tests.support.converters import ThirdsConverter, converters_registered


_LISTED = """from next.pages import context
from next.urls import DQuery

template = "{{ page }}:{{ shown }}"


@context("page")
def page(page: DQuery[int] = 1) -> int:
    return page


@context("shown")
def shown(ids: DQuery[list[int]] = ()) -> int:
    return len(ids)
"""

_MARKED = """from next.pages import context
from next.urls import DUrl

template = "{{ doubled }}"


@context("doubled")
def doubled(key: DUrl[int]) -> int:
    return key * 2
"""

_NAMED = """from next.pages import context

template = "{{ doubled }}"


@context("doubled")
def doubled(key: int) -> int:
    return key * 2
"""

_FLAG = """from next.pages import context

template = "{{ flag }}"


@context("flag")
def flag(on: bool) -> bool:
    return on
"""

_CLOCK = """from datetime import time

from next.pages import context

template = "{{ at }}"


@context("at")
def at(slug: time) -> time:
    return slug
"""


def _query(query: str) -> HttpRequest:
    request = HttpRequest()
    request.GET = QueryDict(query)
    return request


class TestUrlProvidersNeverBlock:
    """Every URL provider reads the request or its kwargs in memory."""

    @pytest.mark.parametrize(
        ("provider", "param"),
        [
            pytest.param(
                HttpRequestProvider(),
                inspect_parameter("request", HttpRequest),
                id="request",
            ),
            pytest.param(
                UrlByAnnotationProvider(),
                inspect_parameter("pk", DUrl[int]),
                id="url-annotation",
            ),
            pytest.param(
                UrlKwargsProvider(), inspect_parameter("slug", str), id="url-kwargs"
            ),
            pytest.param(
                QueryParamProvider(), inspect_parameter("page", DQuery[int]), id="query"
            ),
        ],
    )
    def test_static_blocking_is_false(
        self, provider: RegisteredParameterProvider, param
    ) -> None:
        """The async resolver fills the parameter on the loop, never in a thread."""
        assert provider.static_blocking(param) is False


class TestMalformedValues:
    """A value its parameter cannot read is a client error naming the parameter."""

    @pytest.mark.parametrize(
        ("query", "annotation", "default"),
        [
            ("page=abc", DQuery[int], 1),
            ("page=1.5", DQuery[int], 1),
            ("page= ", DQuery[int], 1),
            ("page=abc", DQuery[int], None),
            ("page=oops", DQuery[float], 0.5),
            ("page=nope", DQuery[UUID], None),
            ("page=nope", DQuery[Decimal], None),
            ("page=nope", DQuery[date], None),
            ("page=nope", DQuery[datetime], None),
            ("page=1&page=x", DQuery[list[int]], ()),
            ("page=1,x", DQuery[list[int]], ()),
            ("page[]=x", DQuery[list[int]], ()),
            ("page=abc", DQuery[int | None], None),
            ("page=abc", DQuery[Annotated[int, "page"]], 1),
            ("page=abc", DQuery[Annotated[int | None, "page"]], None),
            ("page=1,x", DQuery[list[int] | None], None),
            ("page=1,x", DQuery[list[int | None]], ()),
            ("page=1,x", DQuery[list[Annotated[int, "page"]]], ()),
            ("page=zzz", DQuery[bool], False),
            ("page=maybe", DQuery[bool | None], None),
        ],
    )
    def test_a_query_value_is_refused_whatever_the_default(
        self, query, annotation, default
    ) -> None:
        param = inspect_parameter("page", annotation, default=default)
        with pytest.raises(ParameterValueError) as refused:
            QueryParamProvider().resolve(param, _ctx(request=_query(query)))
        assert refused.value.name == "page"
        assert "'page'" in str(refused.value)

    @pytest.mark.parametrize(
        ("query", "annotation", "expected"),
        [
            ("page=3", DQuery[int | None], 3),
            ("page=3", DQuery[Annotated[int, "page"]], 3),
            ("page=1,2", DQuery[list[int] | None], [1, 2]),
            ("page=1&page=2", DQuery[list[int | None]], [1, 2]),
            ("page=1,2", DQuery[list[Annotated[int, "page"]]], [1, 2]),
        ],
    )
    def test_a_wrapped_type_reads_as_the_type_it_wraps(
        self, query, annotation, expected
    ) -> None:
        param = inspect_parameter("page", annotation, default=None)
        ctx = _ctx(request=_query(query))
        assert QueryParamProvider().resolve(param, ctx) == expected

    @pytest.mark.parametrize(
        ("annotation", "default", "expected"),
        [
            (DQuery[int], 1, 1),
            (DQuery[int], None, None),
            (DQuery[float], 0.5, 0.5),
            (DQuery[bool], True, True),
            (DQuery[UUID], None, None),
            (DQuery[date], None, None),
            (DQuery[str], "all", ""),
            (DQuery, "all", ""),
            (DQuery[Literal["a", ""]], "a", "a"),
            (DQuery[int | None], None, None),
            (DQuery[Annotated[int, "page"]], 1, 1),
            (DQuery[str | None], "all", ""),
        ],
    )
    def test_an_empty_value_reads_as_absent_for_all_but_text(
        self, annotation, default, expected
    ) -> None:
        param = inspect_parameter("page", annotation, default=default)
        ctx = _ctx(request=_query("page="))
        assert QueryParamProvider().resolve(param, ctx) == expected

    def test_an_empty_value_without_a_default_reads_as_none(self) -> None:
        param = inspect_parameter("page", DQuery[int])
        ctx = _ctx(request=_query("page="))
        assert QueryParamProvider().resolve(param, ctx) is None

    @pytest.mark.parametrize(
        ("annotation", "name", "named"),
        [
            (DUrl[int], "pk", "pk"),
            (DUrl["id", int], "note_id", "id"),
            (DUrl[int | None], "pk", "pk"),
            (DUrl["id", int | None], "note_id", "id"),
            (DUrl[Annotated[int, "pk"]], "pk", "pk"),
        ],
        ids=["by-name", "by-key", "optional", "optional-by-key", "annotated"],
    )
    def test_a_marked_segment_is_refused_under_its_segment_name(
        self, annotation, name, named
    ) -> None:
        provider = UrlByAnnotationProvider()
        param = inspect_parameter(name, annotation)
        ctx = _ctx(url_kwargs={named: "abc"})
        fill = provider.compile_resolve(param)
        assert fill is not None
        for read in (lambda: provider.resolve(param, ctx), lambda: fill(ctx)):
            with pytest.raises(ParameterValueError) as refused:
                read()
            assert (refused.value.name, refused.value.expected) == (named, int)

    @pytest.mark.parametrize(
        "annotation",
        [int, int | None, Annotated[int, "id"], Annotated[int | None, "id"]],
        ids=["plain", "optional", "annotated", "annotated-optional"],
    )
    def test_a_segment_read_by_name_is_refused_under_that_name(
        self, annotation
    ) -> None:
        param = inspect_parameter("id", annotation)
        with pytest.raises(ParameterValueError) as refused:
            UrlKwargsProvider().resolve(param, _ctx(url_kwargs={"id": "abc"}))
        assert (refused.value.name, refused.value.expected) == ("id", int)

    @pytest.mark.parametrize(
        ("provider", "annotation"),
        [
            (UrlByAnnotationProvider(), DUrl[int | None]),
            (UrlByAnnotationProvider(), DUrl[Annotated[int, "id"]]),
            (UrlKwargsProvider(), int | None),
            (UrlKwargsProvider(), Annotated[int, "id"]),
        ],
        ids=["marked-optional", "marked-annotated", "named-optional", "annotated"],
    )
    def test_a_wrapped_segment_type_reads_as_the_type_it_wraps(
        self, provider, annotation
    ) -> None:
        param = inspect_parameter("id", annotation)
        assert provider.resolve(param, _ctx(url_kwargs={"id": "21"})) == 21

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("1", True),
            ("TRUE", True),
            ("Yes", True),
            ("on", True),
            ("0", False),
            ("false", False),
            ("NO", False),
            ("Off", False),
        ],
    )
    def test_a_bool_reads_its_words_in_any_case(self, text: str, expected) -> None:
        param = inspect_parameter("on", DQuery[bool], default=None)
        ctx = _ctx(request=_query(f"on={text}"))
        assert QueryParamProvider().resolve(param, ctx) is expected

    @pytest.mark.parametrize(
        ("provider", "annotation"),
        [(UrlByAnnotationProvider(), DUrl[bool]), (UrlKwargsProvider(), bool)],
        ids=["marked", "named"],
    )
    def test_a_segment_spelling_no_bool_is_refused(self, provider, annotation) -> None:
        param = inspect_parameter("on", annotation)
        with pytest.raises(ParameterValueError) as refused:
            provider.resolve(param, _ctx(url_kwargs={"on": "zzz"}))
        assert (refused.value.name, refused.value.expected) == ("on", bool)

    def test_the_refusal_is_a_bad_request(self) -> None:
        refused = ParameterValueError("page", int)
        assert isinstance(refused, BadRequest)
        assert str(refused) == "Parameter 'page' takes a value of type int."

    def test_a_literal_refusal_lists_its_choices(self) -> None:
        refused = ParameterValueError("sort", Literal["new", "top", 3])
        assert str(refused) == "Parameter 'sort' takes one of 'new', 'top', 3."


class Shade(Enum):
    LIGHT = "light"
    DARK = "dark"


class Level(IntEnum):
    LOW = 1
    HIGH = 2


class Spelled(Enum):
    ONE = 1
    UNO = "1"


class TestClosedSets:
    """A `Literal` or an `Enum` reads a value inside its set and refuses one outside."""

    @pytest.mark.parametrize(
        ("query", "annotation", "expected"),
        [
            ("sort=new", DQuery[Literal["new", "top"]], "new"),
            ("sort=new", DQuery[Literal["new", "top"] | None], "new"),
            ("sort=2", DQuery[Literal[1, 2]], 2),
            ("sort=yes", DQuery[Literal[True]], True),
            ("sort=no", DQuery[Literal[False, "auto"]], False),
            ("sort=auto", DQuery[Literal[False, "auto"]], "auto"),
            ("sort=dark", DQuery[Shade], Shade.DARK),
            ("sort=dark", DQuery[Shade | None], Shade.DARK),
            ("sort=2", DQuery[Level], Level.HIGH),
            ("sort=new,top", DQuery[list[Literal["new", "top"]]], ["new", "top"]),
            ("sort=light&sort=dark", DQuery[list[Shade]], [Shade.LIGHT, Shade.DARK]),
        ],
    )
    def test_a_query_value_inside_the_set_reads(
        self, query, annotation, expected
    ) -> None:
        param = inspect_parameter("sort", annotation, default=None)
        ctx = _ctx(request=_query(query))
        assert QueryParamProvider().resolve(param, ctx) == expected

    @pytest.mark.parametrize(
        ("query", "annotation"),
        [
            ("sort=old", DQuery[Literal["new", "top"]]),
            ("sort=3", DQuery[Literal[1, 2]]),
            ("sort=maybe", DQuery[Literal[True]]),
            ("sort=dim", DQuery[Shade]),
            ("sort=3", DQuery[Level]),
            ("sort=new,old", DQuery[list[Literal["new", "top"]]]),
        ],
    )
    def test_a_query_value_outside_the_set_is_a_bad_request(
        self, query, annotation
    ) -> None:
        param = inspect_parameter("sort", annotation, default=None)
        ctx = _ctx(request=_query(query))
        with pytest.raises(ParameterValueError) as refused:
            QueryParamProvider().resolve(param, ctx)
        assert isinstance(refused.value, BadRequest)
        assert refused.value.name == "sort"
        assert "type Literal" not in str(refused.value)

    @pytest.mark.parametrize(
        ("annotation", "kwargs", "expected"),
        [
            (DUrl[Literal["new", "top"]], {"sort": "top"}, "top"),
            (DUrl["order", Literal["new", "top"]], {"order": "new"}, "new"),
            (DUrl[Literal[1, 2]], {"sort": 2}, 2),
            (DUrl[Shade], {"sort": "light"}, Shade.LIGHT),
            (DUrl[Shade], {"sort": Shade.DARK}, Shade.DARK),
            (DUrl[Level | None], {"sort": 1}, Level.LOW),
            (DUrl[Level | None], {"sort": Level.HIGH}, Level.HIGH),
        ],
    )
    def test_a_segment_inside_the_set_reads(self, annotation, kwargs, expected) -> None:
        param = inspect_parameter("sort", annotation)
        ctx = _ctx(url_kwargs=kwargs)
        provider = UrlByAnnotationProvider()
        assert provider.resolve(param, ctx) == expected
        assert provider.compile_resolve(param)(ctx) == expected

    @pytest.mark.parametrize(
        "annotation",
        [DUrl[Literal["new", "top"]], DUrl[Shade]],
        ids=["literal", "enum"],
    )
    def test_a_segment_outside_the_set_is_a_bad_request(self, annotation) -> None:
        param = inspect_parameter("sort", annotation)
        filler = UrlByAnnotationProvider().compile_resolve(param)
        with pytest.raises(ParameterValueError):
            filler(_ctx(url_kwargs={"sort": "old"}))

    def test_an_enum_value_two_members_spell_alike_reads_as_the_first(self) -> None:
        param = inspect_parameter("sort", DUrl[Spelled])
        ctx = _ctx(url_kwargs={"sort": "1"})
        assert UrlByAnnotationProvider().resolve(param, ctx) is Spelled.ONE

    def test_equal_literals_in_another_order_each_read_their_own_first(self) -> None:
        text_first = Literal["1", 1]
        number_first = Literal[1, "1"]
        assert text_first == number_first
        ctx = _ctx(url_kwargs={"sort": "1"})
        provider = UrlKwargsProvider()
        read = [
            provider.resolve(inspect_parameter("sort", hint), ctx)
            for hint in (text_first, number_first)
        ]
        assert [type(value) for value in read] == [str, int]

    def test_a_literal_segment_is_no_segment_name(self) -> None:
        param = inspect_parameter("sort", DUrl[Literal["top"]])
        filler = UrlByAnnotationProvider().compile_resolve(param)
        assert filler(_ctx(url_kwargs={"sort": "top", "top": "other"})) == "top"


class TestUnreadableHints:
    """A marker whose type reads no text value is refused, a query one up front."""

    @pytest.mark.parametrize(
        ("marker", "annotation", "spelled"),
        [
            ("DQuery", DQuery[time], "time"),
            ("DQuery", DQuery[tuple[int, ...]], "tuple[int, ...]"),
            ("DQuery", DQuery[set[int]], "set[int]"),
            ("DQuery", DQuery[int | str], "int | str"),
            ("DQuery", DQuery[list[list[str]]], "list[str]"),
            ("DQuery", DQuery[Literal[1.5]], "typing.Literal[1.5]"),
            ("DQuery", DQuery["ignored"], "ForwardRef('ignored')"),
            ("DUrl", DUrl[time], "time"),
            ("DUrl", DUrl["id", int | str], "int | str"),
        ],
    )
    def test_the_refusal_names_the_parameter_and_the_supported_types(
        self, marker: str, annotation, spelled: str
    ) -> None:
        param = inspect_parameter("pick", annotation, default=None)
        refusal = marker_refusal(param)
        assert refusal is not None
        assert refusal.startswith(
            f'Parameter "pick" reads its {marker} value as {spelled}, which no text'
        )
        assert "str, int, bool, float, UUID, Decimal, date, datetime, an Enum" in (
            refusal
        )

    def test_an_unreadable_query_marker_is_refused_before_any_request(self) -> None:
        param = inspect_parameter("pick", DQuery[time], default=None)
        provider = QueryParamProvider()
        with pytest.raises(TypeError) as refused:
            provider.compile_resolve(param)
        assert str(refused.value) == marker_refusal(param)
        with pytest.raises(TypeError):
            provider.resolve(param, _ctx(request=_query("pick=x")))

    def test_an_unreadable_url_marker_is_refused_on_text(self) -> None:
        param = inspect_parameter("pick", DUrl[time])
        provider = UrlByAnnotationProvider()
        fill = provider.compile_resolve(param)
        assert fill(_ctx(url_kwargs={})) is None
        for read in (lambda ctx: provider.resolve(param, ctx), fill):
            with pytest.raises(TypeError) as refused:
                read(_ctx(url_kwargs={"pick": "x"}))
            assert str(refused.value) == marker_refusal(param)

    @pytest.mark.parametrize(
        "annotation",
        [
            DQuery[int],
            DQuery[list[Shade]],
            DUrl["id", Level],
            DUrl["id"],
            DUrl[Any],
            int,
            HttpRequest,
        ],
        ids=[
            "query",
            "query_list",
            "url",
            "url_untyped",
            "url_any",
            "plain",
            "request",
        ],
    )
    def test_a_readable_or_unmarked_parameter_has_no_refusal(self, annotation) -> None:
        assert marker_refusal(inspect_parameter("pick", annotation)) is None

    def test_a_segment_a_project_converter_builds_has_no_refusal(self) -> None:
        param = inspect_parameter("pick", DUrl["item", Fraction])
        assert marker_refusal(param, frozenset({"item"})) is None
        assert marker_refusal(param, frozenset({"pick"})) is not None
        query = inspect_parameter("pick", DQuery[time])
        assert marker_refusal(query, frozenset({"pick"})) is not None


class TestKwargReadByName:
    """A parameter named after a URL kwarg reads it as `DUrl` does, or as it came."""

    @pytest.mark.parametrize(
        ("annotation", "spelled"),
        [
            (time, "time"),
            (int | str, "int | str"),
            (set[int], "set[int]"),
            ("Missing", "'Missing'"),
        ],
        ids=["time", "union", "set", "unresolved"],
    )
    def test_an_unreadable_type_is_refused_on_text(
        self, annotation, spelled: str
    ) -> None:
        param = inspect_parameter("slug", annotation)
        refusal = kwarg_refusal(param)
        assert refusal is not None
        assert refusal.startswith(
            f'Parameter "slug" reads the URL kwarg of its name as {spelled}, which no '
        )
        with pytest.raises(TypeError) as refused:
            UrlKwargsProvider().resolve(param, _ctx(url_kwargs={"slug": "zzz"}))
        assert str(refused.value) == refusal
        assert (
            UrlKwargsProvider().resolve(param, _ctx(url_kwargs={"slug": None})) is None
        )

    @pytest.mark.parametrize(
        ("annotation", "value"),
        [(object, 7), (Any, "zzz"), (object | None, Shade.DARK)],
        ids=["object", "any", "optional-object"],
    )
    def test_a_type_any_value_fits_takes_it_as_it_came(
        self, annotation, value: object
    ) -> None:
        param = inspect_parameter("slug", annotation)
        assert kwarg_refusal(param) is None
        ctx = _ctx(url_kwargs={"slug": value})
        assert UrlKwargsProvider().resolve(param, ctx) is value

    @pytest.mark.parametrize(
        "annotation",
        [str, int, Literal["a"], Shade],
        ids=["str", "int", "literal", "enum"],
    )
    def test_a_readable_type_has_no_refusal(self, annotation) -> None:
        assert kwarg_refusal(inspect_parameter("slug", annotation)) is None

    def test_a_kwarg_a_project_converter_builds_has_no_refusal(self) -> None:
        param = inspect_parameter("slug", Fraction)
        assert kwarg_refusal(param, frozenset({"slug"})) is None
        assert kwarg_refusal(param, frozenset({"other"})) is not None

    @pytest.mark.parametrize(
        ("annotation", "expected"),
        [
            (DQuery[int], 21),
            (DQuery[list[int]], [21]),
            (Annotated[DQuery[int], "slug"], 21),
        ],
        ids=["scalar", "list", "annotated"],
    )
    def test_a_query_marker_reads_the_segment_as_its_type(
        self, annotation, expected
    ) -> None:
        param = inspect_parameter("slug", annotation, default=None)
        assert kwarg_refusal(param) is None
        ctx = _ctx(url_kwargs={"slug": "21"})
        assert UrlKwargsProvider().resolve(param, ctx) == expected

    def test_an_unreadable_query_marker_is_refused_as_a_marker(self) -> None:
        param = inspect_parameter("slug", DQuery[time], default=None)
        assert kwarg_refusal(param) is None
        with pytest.raises(TypeError, match="reads its DQuery value as time"):
            UrlKwargsProvider().resolve(param, _ctx(url_kwargs={"slug": "21"}))


class TestMalformedValuesAnswer400:
    """A page answers 400 to a value one of its parameters cannot read."""

    @pytest.fixture()
    def pages(self, tmp_path: Path):
        write_page(tmp_path, "", _LISTED)
        write_page(tmp_path, "marked/[key]", _MARKED)
        write_page(tmp_path, "named/[key]", _NAMED)
        write_page(tmp_path, "flag/[on]", _FLAG)
        write_page(tmp_path, "clock/[slug]", _CLOCK)
        config = default_page_router_config(tmp_path)
        with override_next_settings(PAGE_BACKENDS=config):
            yield

    @pytest.mark.parametrize(
        ("url", "status", "content"),
        [
            ("/", 200, b"1:0"),
            ("/?page=3&ids=1,2", 200, b"3:2"),
            ("/?page=abc", 400, None),
            ("/?page=", 200, b"1:0"),
            ("/?page=&ids=", 200, b"1:0"),
            ("/?ids=1,x", 400, None),
            ("/marked/21/", 200, b"42"),
            ("/marked/abc/", 400, None),
            ("/named/21/", 200, b"42"),
            ("/named/abc/", 400, None),
            ("/flag/Yes/", 200, b"True"),
            ("/flag/no/", 200, b"False"),
            ("/flag/zzz/", 400, None),
        ],
    )
    def test_a_page_reads_or_refuses(self, pages, url, status, content, client) -> None:
        response = client.get(url)
        assert response.status_code == status
        if content is not None:
            assert response.content == content

    def test_a_kwarg_read_by_name_as_no_text_reads_raises(self, pages, client) -> None:
        with pytest.raises(TypeError, match="URL kwarg of its name as time"):
            client.get("/clock/zzz/")


_THIRD = """from fractions import Fraction

from next.pages import context

template = "{{ third }}"


@context("third")
def third(item: Fraction) -> str:
    return str(item)
"""

_MARKED_THIRD = """from fractions import Fraction

from next.pages import context
from next.urls import DUrl

template = "{{ third }}"


@context("third")
def third(share: DUrl["item", Fraction | None]) -> str:
    return str(share)
"""

_MISFIT_THIRD = """from decimal import Decimal

from next.pages import context

template = "{{ third }}"


@context("third")
def third(item: Decimal) -> str:
    return str(item)
"""

_STOCK = """from uuid import UUID

from next.pages import context
from next.urls import DUrl

template = "{{ seen }}"


@context("seen")
def seen(key: UUID, page: DUrl[int]) -> str:
    return f"{type(key).__name__}:{type(page).__name__}"
"""

_STOCK_TEXT = """from decimal import Decimal

from next.pages import context
from next.urls import DUrl

template = "{{ seen }}"


@context("seen")
def seen(key: str, page: DUrl[Decimal]) -> str:
    return f"{type(key).__name__}:{page}"
"""

_UUID = UUID("12345678-1234-5678-1234-567812345678")


def _routed_request(route: str) -> HttpRequest:
    request = HttpRequest()
    request.resolver_match = ResolverMatch(lambda _request: None, (), {}, route=route)
    return request


class TestConvertedValues:
    """A value a path converter built passes as it is, or fails naming its source."""

    @pytest.mark.parametrize(
        ("provider", "annotation", "value"),
        [
            (UrlKwargsProvider(), Fraction, Fraction(1, 3)),
            (UrlKwargsProvider(), Fraction | None, Fraction(1, 3)),
            (UrlKwargsProvider(), int, 7),
            (UrlKwargsProvider(), UUID, _UUID),
            (UrlKwargsProvider(), int | str, 7),
            (UrlKwargsProvider(), DQuery[int], 7),
            (UrlByAnnotationProvider(), DUrl[Fraction], Fraction(1, 3)),
            (UrlByAnnotationProvider(), DUrl["item", Fraction | None], Fraction(1, 3)),
            (UrlByAnnotationProvider(), DUrl[int], 7),
            (UrlByAnnotationProvider(), DUrl[UUID], _UUID),
            (UrlByAnnotationProvider(), DUrl[Literal[1, 2]], 2),
        ],
        ids=[
            "plain",
            "plain_optional",
            "plain_int",
            "plain_uuid",
            "plain_union",
            "query_marker",
            "marked",
            "marked_named_optional",
            "marked_int",
            "marked_uuid",
            "marked_literal",
        ],
    )
    def test_a_value_of_the_annotated_type_passes_untouched(
        self, provider, annotation, value: object
    ) -> None:
        param = inspect_parameter("item", annotation)
        assert provider.resolve(param, _ctx(url_kwargs={"item": value})) is value

    def test_a_query_list_marker_takes_the_converted_value_as_its_one_item(
        self,
    ) -> None:
        param = inspect_parameter("item", DQuery[list[int]], default=())
        assert UrlKwargsProvider().resolve(param, _ctx(url_kwargs={"item": 7})) == [7]

    @pytest.mark.parametrize(
        ("provider", "annotation", "value", "expected"),
        [
            (UrlKwargsProvider(), str, 7, "7"),
            (UrlKwargsProvider(), Decimal, 7, Decimal(7)),
            (UrlKwargsProvider(), bool, 1, True),
            (UrlKwargsProvider(), str, _UUID, str(_UUID)),
            (UrlByAnnotationProvider(), DUrl[Level], 1, Level.LOW),
            (UrlByAnnotationProvider(), DUrl[Literal["1", "2"]], 2, "2"),
        ],
        ids=["text", "decimal", "bool", "uuid_text", "int_enum", "literal"],
    )
    @pytest.mark.parametrize(
        "request_",
        [None, _routed_request("shop/<int:item>/"), _routed_request("shop/")],
        ids=["no_route", "stock", "extra_kwarg"],
    )
    def test_a_stock_value_of_another_type_reads_from_its_text(
        self, provider, annotation, value: object, expected, request_
    ) -> None:
        param = inspect_parameter("item", annotation)
        ctx = _ctx(request=request_, url_kwargs={"item": value})
        assert provider.resolve(param, ctx) == expected

    @pytest.mark.parametrize(
        ("annotation", "value"),
        [(DUrl[Level], 7), (DUrl[Literal[1, 2]], 3), (DUrl[bool], 7)],
        ids=["int_enum", "literal", "bool"],
    )
    def test_a_stock_value_its_text_misspells_is_a_bad_request(
        self, annotation, value: object
    ) -> None:
        param = inspect_parameter("item", annotation)
        ctx = _ctx(request=_routed_request("<int:item>/"), url_kwargs={"item": value})
        with pytest.raises(ParameterValueError) as refused:
            UrlByAnnotationProvider().resolve(param, ctx)
        assert refused.value.name == "item"

    def test_an_unreadable_type_under_a_stock_converter_is_refused(self) -> None:
        param = inspect_parameter("item", time)
        ctx = _ctx(request=_routed_request("<int:item>/"), url_kwargs={"item": 7})
        with pytest.raises(TypeError) as refused:
            UrlKwargsProvider().resolve(param, ctx)
        assert str(refused.value) == kwarg_refusal(param)

    @pytest.mark.parametrize(
        ("provider", "annotation", "value", "spelled"),
        [
            (UrlKwargsProvider(), Decimal, Fraction(1, 3), "Decimal"),
            (UrlKwargsProvider(), str, Fraction(1, 3), "str"),
            (UrlByAnnotationProvider(), DUrl[time], Fraction(1, 3), "time"),
            (UrlByAnnotationProvider(), DUrl[list[int]], [1], "list[int]"),
        ],
        ids=["plain", "plain_text", "marked_unreadable", "marked_generic"],
    )
    def test_a_project_value_of_another_type_names_the_route_and_the_converter(
        self, provider, annotation, value: object, spelled: str
    ) -> None:
        route = "shop/<int:page>/<thirds:item>/"
        param = inspect_parameter("item", annotation)
        ctx = _ctx(request=_routed_request(route), url_kwargs={"item": value})
        with (
            pytest.raises(TypeError) as failed,
            converters_registered(thirds=ThirdsConverter()),
        ):
            provider.resolve(param, ctx)
        assert str(failed.value) == (
            f'Parameter "item" reads URL kwarg "item" as {spelled}, but the "thirds" '
            f'converter of the "{route}" route hands it a {type(value).__name__}.'
        )


class TestConvertedSegments:
    """A page reads a segment its route converter built as the value it is."""

    @pytest.fixture()
    def pages(self, tmp_path: Path):
        write_page(tmp_path, "plain/[thirds:item]", _THIRD)
        write_page(tmp_path, "marked/[thirds:item]", _MARKED_THIRD)
        write_page(tmp_path, "misfit/[thirds:item]", _MISFIT_THIRD)
        write_page(tmp_path, "stock/[uuid:key]/[int:page]", _STOCK)
        write_page(tmp_path, "text/[uuid:key]/[int:page]", _STOCK_TEXT)
        config = default_page_router_config(tmp_path)
        with (
            converters_registered(thirds=ThirdsConverter()),
            override_next_settings(PAGE_BACKENDS=config),
        ):
            yield

    @pytest.mark.parametrize(
        ("url", "content"),
        [
            ("/plain/2/", b"2/3"),
            ("/marked/2/", b"2/3"),
            (f"/stock/{_UUID}/5/", b"UUID:int"),
            (f"/text/{_UUID}/5/", b"str:5"),
        ],
        ids=["plain", "marked", "stock", "stock_read_as_text"],
    )
    def test_a_converted_segment_reaches_the_page(
        self, pages, url, content, client
    ) -> None:
        response = client.get(url)
        assert response.status_code == 200
        assert response.content == content

    def test_a_converted_segment_of_another_type_names_its_converter(
        self, pages, client
    ) -> None:
        with pytest.raises(
            TypeError,
            match=r'"thirds" converter of the "\S*misfit/<thirds:item>/" route hands '
            "it a Fraction",
        ):
            client.get("/misfit/2/")


class TestUnhashableMetadata:
    """An annotation whose `Annotated` metadata is unhashable is read on every call."""

    def test_a_marker_segment_reads_past_unhashable_metadata(self) -> None:
        param = inspect_parameter("item", Annotated[DUrl[int], ["meta"]])
        ctx = _ctx(url_kwargs={"item": "7"})
        provider = UrlByAnnotationProvider()
        assert provider.resolve(param, ctx) == 7
        assert provider.compile_resolve(param)(ctx) == 7

    def test_a_kwarg_by_name_reads_past_unhashable_metadata(self) -> None:
        param = inspect_parameter("item", Annotated[int, ["meta"]])
        ctx = _ctx(url_kwargs={"item": "7"})
        assert UrlKwargsProvider().resolve(param, ctx) == 7

    def test_an_unreadable_type_past_unhashable_metadata_is_refused(self) -> None:
        param = inspect_parameter("item", Annotated[DUrl[time], ["meta"]])
        with pytest.raises(TypeError, match="reads its DUrl value as time"):
            UrlByAnnotationProvider().resolve(param, _ctx(url_kwargs={"item": "x"}))
