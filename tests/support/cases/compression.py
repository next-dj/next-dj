from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ShapeCase:
    """One compression setting value and whether its shape accepts it."""

    id: str
    key: str
    value: object
    usable: bool


@dataclass(frozen=True, slots=True)
class NegotiationCase:
    """One `Accept-Encoding` header and the codec the server must settle on."""

    id: str
    header: str
    expected: str | None
    offered: tuple[str, ...] = ("zstd", "br", "gzip")


SHAPE_CASES = (
    ShapeCase("enabled-1", "ENABLED", 1, usable=False),
    ShapeCase("backends-a-b", "BACKENDS", ["a.B"], usable=False),
    ShapeCase("backends-backend", "BACKENDS", [{"BACKEND": ""}], usable=False),
    ShapeCase("backends-backend-a-b", "BACKENDS", ({"BACKEND": "a.B"},), usable=True),
    ShapeCase(
        "backends-backend-a-b-options",
        "BACKENDS",
        [{"BACKEND": "a.B", "OPTIONS": {"LEVEL": 1, "WINDOW": 20}}],
        usable=True,
    ),
    ShapeCase(
        "backends-backend-a-b-options-2",
        "BACKENDS",
        [{"BACKEND": "a.B", "OPTIONS": {"LEVEL": True}}],
        usable=False,
    ),
    ShapeCase(
        "backends-backend-a-b-options-3",
        "BACKENDS",
        [{"BACKEND": "a.B", "OPTIONS": {"SIZE": 1}}],
        usable=False,
    ),
    ShapeCase(
        "backends-backend-a-b-options-4",
        "BACKENDS",
        [{"BACKEND": "a.B", "OPTIONS": ()}],
        usable=False,
    ),
    ShapeCase(
        "backends-backend-a-b-name-b",
        "BACKENDS",
        [{"BACKEND": "a.B", "NAME": "b"}],
        usable=False,
    ),
    ShapeCase("order-gzip", "ORDER", "gzip", usable=False),
    ShapeCase("min-size-1-5", "MIN_SIZE", 1.5, usable=False),
    ShapeCase("min-size-true", "MIN_SIZE", True, usable=False),
    ShapeCase(
        "content-types-text-html-text",
        "CONTENT_TYPES",
        ["text/html", "text/*"],
        usable=True,
    ),
    ShapeCase("content-types-text-html", "CONTENT_TYPES", ["Text/HTML"], usable=False),
    ShapeCase("content-types", "CONTENT_TYPES", ["*/*"], usable=False),
    ShapeCase(
        "content-types-application-json-image",
        "CONTENT_TYPES",
        ["application/*+json", "image/*+xml"],
        usable=True,
    ),
    ShapeCase(
        "content-types-application", "CONTENT_TYPES", ["application/*+"], usable=False
    ),
    ShapeCase(
        "content-types-application-x-json",
        "CONTENT_TYPES",
        ["application/x*+json"],
        usable=False,
    ),
    ShapeCase("content-types-text-html-2", "CONTENT_TYPES", "text/html", usable=False),
    ShapeCase("streams-proxy", "STREAMS", "proxy", usable=False),
    ShapeCase("streams-1", "STREAMS", 1, usable=False),
    ShapeCase("sse-topics-shared", "SSE_TOPICS", "shared", usable=True),
    ShapeCase("padding-0", "PADDING", 0, usable=True),
    ShapeCase("coalesce-float-inf", "COALESCE", float("inf"), usable=False),
    ShapeCase("coalesce-1", "COALESCE", -1, usable=False),
    ShapeCase("coalesce-true", "COALESCE", True, usable=False),
    ShapeCase("coalesce-2", "COALESCE", "2", usable=False),
    ShapeCase("coalesce-0-002", "COALESCE", 0.002, usable=True),
    ShapeCase("coalesce-2ms", "COALESCE", "2ms", usable=True),
    ShapeCase("respect-no-transform-none", "RESPECT_NO_TRANSFORM", None, usable=False),
    ShapeCase("exclude-none", "EXCLUDE", None, usable=True),
    ShapeCase("exclude", "EXCLUDE", "", usable=False),
)

NEGOTIATION_CASES = (
    NegotiationCase("gzip-deflate-br-zstd-zstd", "gzip, deflate, br, zstd", "zstd"),
    NegotiationCase("gzip-deflate-br-br", "gzip, deflate, br", "br"),
    NegotiationCase("gzip-gzip", "gzip", "gzip"),
    NegotiationCase("deflate-none", "deflate", None),
    NegotiationCase("none", "", None),
    NegotiationCase("identity-none", "identity", None),
    NegotiationCase("gzip-none", "gzip", None, offered=()),
    NegotiationCase("zstd-q-0-br-q-0-5-gzip-gzip", "zstd;q=0, br;q=0.5, gzip", "gzip"),
    NegotiationCase("br-q-0-5-gzip-q-0-5-br", "br;q=0.5, gzip;q=0.5", "br"),
    NegotiationCase("gzip-q-1-0-br-q-0-999-gzip", "gzip;q=1.0, br;q=0.999", "gzip"),
    NegotiationCase("zstd", "*", "zstd"),
    NegotiationCase("q-0-5-zstd-q-0-br", "*;q=0.5, zstd;q=0", "br"),
    NegotiationCase("q-0-none", "*;q=0", None),
    NegotiationCase("identity-q-0-none", "identity;q=0", None),
    NegotiationCase("gzip-q-0-8-gzip", "GZIP ; Q=0.8", "gzip"),
    NegotiationCase("br-gzip-gzip", "  br  ,  gzip  ", "gzip", offered=("gzip", "br")),
    NegotiationCase("x-gzip-gzip", "x-gzip", "gzip"),
    NegotiationCase("gzip-q-abc-none", "gzip;q=abc", None),
    NegotiationCase("gzip-q-1-5-none", "gzip;q=1.5", None),
    NegotiationCase("gzip-q-0-1234-none", "gzip;q=0.1234", None),
    NegotiationCase("gzip-q-none", "gzip;q", None),
    NegotiationCase("gzip-level-9-gzip", "gzip;level=9", "gzip"),
    NegotiationCase("gzip-q-0-gzip-q-1-none", "gzip;q=0, gzip;q=1", None),
    NegotiationCase("none-2", ",,; ;,", None),
    NegotiationCase("gz-ip-br-br", "gz ip, br", "br"),
    NegotiationCase("br-none", "br", None, offered=("gzip",)),
)
