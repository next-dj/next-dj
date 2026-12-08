from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HrefCase:
    """One external href and whether a visit takes it."""

    id: str
    href: str
    safe: bool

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
    HrefCase("local", "/local", safe=True),
    HrefCase("malformed-host", "https://[::1", safe=False),
)
UNSAFE_HREFS = tuple(case for case in HREF_CASES if not case.safe)
SAFE_HREFS = tuple(case for case in HREF_CASES if case.safe)
