from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Final

from django.conf import settings

from next.defer.tokens.carrier import CARRIERS, FIELD
from next.forms.transport import TRANSPORT_HEADER
from next.partial.headers import (
    BOUNDARY,
    LAYOUTS,
    MERGE,
    NAVIGATE,
    ORIGIN,
    PREFETCH,
    PROTOCOL,
    REQUEST_FLAG,
    SEC_FETCH_SITE,
    VARY_HEADERS,
    VERSION,
    ZONE,
)
from tests.support.sites import CLOSED_SITE


_TOKEN: Final = "1.1.forged"
_FLAG: Final = {REQUEST_FLAG: "1"}
_FOREIGN: Final = {SEC_FETCH_SITE: "cross-site"}
_NAVIGATION: Final = {
    **_FLAG,
    NAVIGATE: "1",
    ORIGIN: "/open/",
    SEC_FETCH_SITE: "same-origin",
}
_FLASH: Final = "flash"
_ZONE: Final = {**_FLAG, ZONE: _FLASH}

LAYOUT: Final = (
    "<!DOCTYPE html><html><head>{% metadata %}{% collect_styles %}</head><body>"
    f'{{% zone "{_FLASH}" %}}<p>flash</p>{{% endzone %}}'
    "{% template %}{% collect_scripts %}</body></html>"
)
"""The root layout of a probed page, declaring the zone a probe names."""
_BOUNDARY: Final = {**_FLAG, ZONE: "b-0a0b0c0d-0"}


@dataclass(frozen=True, slots=True)
class Probe:
    """What a request carries to be read as one of the protocol, beside its method.

    `query` ends the URL and `body` is sent with a method that has one.
    """

    id: str
    headers: Mapping[str, str]
    query: str = ""
    body: str = ""

    @property
    def foreign(self) -> bool:
        """Return whether the browser names another site as the sender."""
        return self.headers.get(SEC_FETCH_SITE) == "cross-site"


_BY_HEADER: Final = {
    REQUEST_FLAG: _FLAG,
    ZONE: _ZONE,
    MERGE: {**_ZONE, MERGE: "append"},
    VERSION: {**_NAVIGATION, VERSION: "stale"},
    BOUNDARY: {**_BOUNDARY, BOUNDARY: _TOKEN},
    NAVIGATE: _NAVIGATION,
    LAYOUTS: {**_NAVIGATION, LAYOUTS: "L0.deadbeef"},
    PREFETCH: {**_NAVIGATION, PREFETCH: "1"},
}
_BY_CARRIER: Final = {
    "header": Probe("carrier-header", {**_BOUNDARY, BOUNDARY: _TOKEN}),
    "query": Probe("carrier-query", _BOUNDARY, query=f"?{FIELD}={_TOKEN}"),
    "body": Probe("carrier-body", _BOUNDARY, body=f"{FIELD}={_TOKEN}"),
}

PROBES: Final = (
    *(Probe(name, _BY_HEADER[name]) for name in VARY_HEADERS),
    *(_BY_CARRIER[place] for place in CARRIERS),
    Probe("foreign-navigation", {**_NAVIGATION, **_FOREIGN}),
    Probe("foreign-zone", {**_ZONE, **_FOREIGN}),
    Probe("foreign-boundary", {**_BY_HEADER[BOUNDARY], **_FOREIGN}),
    Probe("other-protocol", {**_NAVIGATION, PROTOCOL: "0"}),
    Probe("full-prefetch", {**_NAVIGATION, PREFETCH: "full"}),
    Probe("unknown-zone", {**_ZONE, ZONE: "nowhere"}),
    Probe("transport", {**_FLAG, TRANSPORT_HEADER: "any"}),
)
"""One request per header a response varies on and per token carrier, then the rest.

A header or a carrier without a row here fails the import.
"""

_SWEPT: Final = {NAVIGATE, ZONE, "foreign-zone", *(p.id for p in _BY_CARRIER.values())}
_KINDS: Final = tuple(probe for probe in PROBES if probe.id in _SWEPT)

PROBE_REQUESTS: Final = (
    *(("GET", probe) for probe in PROBES),
    *(
        (method, probe)
        for method in ("HEAD", "OPTIONS", "POST", "PUT")
        for probe in _KINDS
    ),
)
"""Every probe under `GET`, and one of each kind under the other methods."""


@dataclass(frozen=True, slots=True)
class SiteCase:
    """The settings of one site a hidden page is compared on."""

    id: str
    framework: Mapping[str, object] = field(default_factory=dict)
    middleware: tuple[str, ...] = ()

    @property
    def stack(self) -> list[str]:
        """Return the `MIDDLEWARE` of the site, its own entries first."""
        return [*self.middleware, *settings.MIDDLEWARE]


ROUTED: Final = {"ROUTER": {"ENABLED": True}}
ROBOTS_SITE: Final = SiteCase(
    "robots-middleware",
    {**ROUTED, **CLOSED_SITE},
    ("next.site.middleware.RobotsHeaderMiddleware",),
)
SITE_CASES: Final = (
    *(
        SiteCase(
            f"carrier-{place}",
            {**ROUTED, "DEFER": {"TOKENS": {"OPTIONS": {"CARRIER": place}}}},
        )
        for place in CARRIERS
    ),
    SiteCase("closed", {**ROUTED, **CLOSED_SITE}),
    ROBOTS_SITE,
    SiteCase("no-router"),
)


__all__ = [
    "LAYOUT",
    "PROBES",
    "PROBE_REQUESTS",
    "ROBOTS_SITE",
    "ROUTED",
    "SITE_CASES",
    "Probe",
    "SiteCase",
]
