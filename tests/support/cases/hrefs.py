from dataclasses import dataclass

from next.paths import ANCESTOR_MARK, PAGE_MARK


ORIGIN = "https://example.com"
HERE = "/docs/intro/"
NONE = ""
PAGE = PAGE_MARK
ANCESTOR = ANCESTOR_MARK


@dataclass(frozen=True, slots=True)
class HrefCase:
    """One href, whether a visit takes it and whether it names a host."""

    id: str
    href: str
    safe: bool
    hosted: bool = True

    @property
    def header_safe(self) -> bool:
        """Whether the href can ride a response header at all."""
        return "\n" not in self.href and "\r" not in self.href


HREF_CASES = (
    HrefCase("script", "javascript:alert(1)", safe=False),
    HrefCase("leading-space", " javascript:x", safe=False),
    HrefCase("mixed-case", "JaVaScRiPt:x", safe=False),
    HrefCase("inner-tab", "java\tscript:x", safe=False),
    HrefCase("inner-newline", "java\nscript:x", safe=False),
    HrefCase("leading-cr", "\rjavascript:x", safe=False),
    HrefCase("leading-nul", "\x00javascript:x", safe=False),
    HrefCase("leading-unit-separator", "\x1fjavascript:x", safe=False),
    HrefCase("data", "data:text/html,x", safe=False),
    HrefCase("vbscript", "vbscript:x", safe=False),
    HrefCase("https", "https://example.com/", safe=True),
    HrefCase("http-path", "http://example.com/x", safe=True),
    HrefCase("scheme-relative", "//example.com/x", safe=True),
    HrefCase("local", "/local", safe=True, hosted=False),
    HrefCase("malformed-host", "https://[::1", safe=False),
)
UNSAFE_HREFS = tuple(case for case in HREF_CASES if not case.safe)
SAFE_HREFS = tuple(case for case in HREF_CASES if case.safe)
HOSTED_HREFS = tuple(case for case in SAFE_HREFS if case.hosted)
HOSTLESS_HREFS = (
    *(case for case in SAFE_HREFS if not case.hosted),
    HrefCase("relative", "next/", safe=True, hosted=False),
    HrefCase("query", "?page=2", safe=True, hosted=False),
)

SINK_ORIGIN = "/items/1/"


@dataclass(frozen=True, slots=True)
class LocalHrefCase:
    """One same-site href and the local URL a sink sends from `SINK_ORIGIN`."""

    id: str
    href: str
    local: str


LOCAL_HREF_CASES = (
    LocalHrefCase("child", "ssh/", "/items/1/ssh/"),
    LocalHrefCase("parent", "../x/", "/items/x/"),
    LocalHrefCase("past-root", "../../../x/", "/x/"),
    LocalHrefCase("query", "?q=1", "/items/1/?q=1"),
    LocalHrefCase("fragment-kept", "ssh/#top", "/items/1/ssh/#top"),
    LocalHrefCase("fragment-only", "#top", "/items/1/#top"),
    LocalHrefCase("backslash-rooted", "\\x/", "/x/"),
    LocalHrefCase("path", "/x/?q=1#top", "/x/?q=1#top"),
    LocalHrefCase("same-site-url", "http://testserver/x/?q=1", "/x/?q=1"),
    LocalHrefCase("same-site-network-path", "//testserver/items/", "/items/"),
    LocalHrefCase(
        "dot-segment-slashes", "/.//evil.example.com/x", "/evil.example.com/x"
    ),
    LocalHrefCase(
        "dot-segment-backslash", "/./\\evil.example.com/x", "/evil.example.com/x"
    ),
    LocalHrefCase(
        "same-site-url-slashes",
        "http://testserver//evil.example.com/x",
        "/evil.example.com/x",
    ),
)


@dataclass(frozen=True, slots=True)
class LinkMarkCase:
    """One link target, the page it is read on and the mark it must earn."""

    id: str
    href: str
    expected: str
    path: str = HERE
    origin: str = ORIGIN


LINK_MARK_CASES = (
    LinkMarkCase("docs-intro-page", "/docs/intro/", PAGE),
    LinkMarkCase("docs-intro-page-2", "/docs/intro", PAGE),
    LinkMarkCase("docs-ancestor", "/docs", ANCESTOR),
    LinkMarkCase("docs-ancestor-2", "/docs/", ANCESTOR),
    LinkMarkCase("root-none", "/", NONE),
    LinkMarkCase("blog-none", "/blog", NONE),
    LinkMarkCase("docs-intro-more-none", "/docs/intro/more", NONE),
    LinkMarkCase("doc-none", "/doc", NONE),
    LinkMarkCase("docs-intr-none", "/docs/intr", NONE),
    LinkMarkCase("intro-none", "intro", NONE),
    LinkMarkCase("page", "./", PAGE),
    LinkMarkCase("ancestor", "../", ANCESTOR),
    LinkMarkCase("none", "../../", NONE),
    LinkMarkCase("none-2", "../../../..", NONE),
    LinkMarkCase("more-page", "./more/../", PAGE),
    LinkMarkCase("page-2", "?", PAGE),
    LinkMarkCase("top-none", "#top", NONE),
    LinkMarkCase("blank-none", "", NONE),
    LinkMarkCase("docs-intro-page-3", "  /docs/intro  ", PAGE),
    LinkMarkCase("do-cs-intro-page", "/do\ncs/intro", PAGE),
    LinkMarkCase("docs-69ntro-page", "/docs/%69ntro", PAGE),
    LinkMarkCase("docs-2e-intro-page", "/docs/%2e/intro", PAGE),
    LinkMarkCase("docs-2e-2e-docs-intro-page", "/docs/%2E%2E/docs/intro", PAGE),
    LinkMarkCase("docs-intro-none", "/Docs/intro", NONE),
    LinkMarkCase("docs-intro-tab-a-f-page", "/docs/intro?tab=a#f", PAGE),
    LinkMarkCase("docs-intro-f-page", "/docs/intro#f", PAGE),
    LinkMarkCase(
        "https-example-com-docs-intro-page", "https://example.com/docs/intro", PAGE
    ),
    LinkMarkCase(
        "https-example-com-docs-ancestor", "HTTPS://Example.COM/docs", ANCESTOR
    ),
    LinkMarkCase("https-example-com-none", "https://example.com", NONE),
    LinkMarkCase(
        "https-other-com-docs-intro-none", "https://other.com/docs/intro", NONE
    ),
    LinkMarkCase(
        "http-example-com-docs-intro-none", "http://example.com/docs/intro", NONE
    ),
    LinkMarkCase("example-com-docs-ancestor", "//example.com/docs/", ANCESTOR),
    LinkMarkCase("other-com-docs-intro-none", "//other.com/docs/intro", NONE),
    LinkMarkCase("example-com-docs-ancestor-2", "\\\\example.com\\docs", ANCESTOR),
    LinkMarkCase("https-docs-intro-none", "https:/docs/intro", NONE),
    LinkMarkCase("mailto-someone-example-com-none", "mailto:someone@example.com", NONE),
    LinkMarkCase("javascript-void-0-none", "javascript:void(0)", NONE),
    LinkMarkCase(
        "https-example-com-docs-intro-none",
        "https://example.com/docs/intro",
        NONE,
        origin="",
    ),
    LinkMarkCase("example-com-docs-none", "//example.com/docs", NONE, origin=""),
    LinkMarkCase("intro-docs-intro-page", "intro", PAGE, path="/docs/intro"),
    LinkMarkCase("docs-intro-ancestor", "./", ANCESTOR, path="/docs/intro"),
    LinkMarkCase("other-docs-intro-none", "other", NONE, path="/docs/intro"),
    LinkMarkCase("root-page", "/", PAGE, path="/"),
    LinkMarkCase("blank-none-2", "", NONE, path="/"),
    LinkMarkCase("docs-none", "/docs", NONE, path="/"),
    LinkMarkCase("page-3", "?", PAGE, path="/"),
    LinkMarkCase("docs-docs-intro-ancestor", "/docs", ANCESTOR, path="docs/intro"),
    LinkMarkCase("docs-none-2", "/docs", NONE, path=""),
    LinkMarkCase("root-page-2", "/", PAGE, path=""),
    LinkMarkCase(
        "d0-bf-d1-80-d0-b8-d0-b2-d0-b5-d1-82-ance",
        "/%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82",
        ANCESTOR,
        path="/привет/мир/",
    ),
    LinkMarkCase(
        "d0-bf-d1-80-d0-b8-d0-b2-d0-b5-d1-82-d0-b",
        "/%d0%bf%d1%80%d0%b8%d0%b2%d0%b5%d1%82/%D0%BC%D0%B8%D1%80",
        PAGE,
        path="/привет/мир/",
    ),
    LinkMarkCase("a-b-a-20b-page", "/a b", PAGE, path="/a%20b/"),
    LinkMarkCase("files-ff-files-ff-page", "/files/%ff", PAGE, path="/files/%FF/"),
)
