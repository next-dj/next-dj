from dataclasses import dataclass
from pathlib import Path

from next.pages.loaders import load_page_module
from tests.support.pages import write_page


RENDERED: list[str] = []
"""The path of each visit a `render()` of a case page ran for."""

RAN: list[str] = []
"""The name of each context callable of a recording page that ran, in run order."""

ZONE = "list"
BODY = '<h1>case</h1>{% zone "list" %}<p>listed</p>{% endzone %}'

_SOURCE = """
from django.core.exceptions import PermissionDenied
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseForbidden,
    HttpResponseRedirect,
)

from next.forms import action
from next.pages import context, page
from tests.support.cases.admission import RENDERED

{declares}


@action("{action}")
def {action}() -> HttpResponse:
    return HttpResponse("saved")
"""

_RULE = "page.login_required()"
_GUARD = """
page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> bool:
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        raise PermissionDenied
    return True
"""
_REDIRECT = """
page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> HttpResponseRedirect | bool:
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return HttpResponseRedirect("/elsewhere/")
    return True
"""
_ANSWERS = """
page.public()


@context("gate", guard=True)
def gate(request: HttpRequest) -> HttpResponse | bool:
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {response}
    return True
"""
_ADMITTED = "page.public()"
_RENDER = """
page.public()


def render(request: HttpRequest) -> HttpResponseRedirect:
    RENDERED.append(request.path)
    return HttpResponseRedirect("/away/")
"""

OUTER_GATE = """
from next.pages import context, page

page.public()


@context("gate", inherit_context=True)
def gate() -> str:
    return "outer"
"""
"""The page that takes the key a guard step below it is declared under."""

INNER_GATE = """
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest

from next.pages import context, page
from tests.support.cases.admission import RAN

page.public()


@context("gate", inherit_context=True, guard=True)
def gate(request: HttpRequest) -> str:
    RAN.append("gate")
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        raise PermissionDenied
    return "inner"
"""
"""The page whose guard step holds for the pages below it, its key taken above."""


@dataclass(frozen=True, slots=True)
class AdmissionCase:
    """One page an entry is tried against and what an anonymous visit of it meets.

    `refused` is the status of its refusal, `None` to admit, and `raises` a raised one.
    """

    id: str
    declares: str
    refused: int | None = None
    renders: bool = False
    raises: bool = False
    above: tuple[str, ...] = ()
    """The sources of the pages above it, outermost first, each one directory up."""

    @property
    def trail(self) -> str:
        """Return the directory of the page of the case under the routed root."""
        return "/".join((self.id, *("in" for _source in self.above)))

    @property
    def url(self) -> str:
        """Return the URL the page of the case routes at."""
        return f"/{self.trail}/"

    @property
    def action(self) -> str:
        """Return the name of the action the page of the case hosts."""
        return f"admission_{self.id}"

    def write(self, root: Path) -> Path:
        """Write and load the page of the case under `root`, a zone in its body."""
        directory = root / self.id
        for source in self.above:
            load_page_module(write_page(directory, "", source, body=BODY))
            directory /= "in"
        source = _SOURCE.format(declares=self.declares, action=self.action)
        page_path = write_page(root, self.trail, source, body=BODY)
        load_page_module(page_path)
        return page_path


ADMISSION_CASES = (
    AdmissionCase("rule", _RULE, refused=302),
    AdmissionCase("guard", _GUARD, refused=403, raises=True),
    AdmissionCase("redirect", _REDIRECT, refused=302),
    AdmissionCase(
        "forbidden", _ANSWERS.format(response="HttpResponseForbidden()"), refused=403
    ),
    AdmissionCase(
        "unauthorized",
        _ANSWERS.format(response="HttpResponse(status=401)"),
        refused=401,
    ),
    AdmissionCase("admitted", _ADMITTED),
    AdmissionCase("render", _RENDER, renders=True),
    AdmissionCase(
        "shadowed", _ADMITTED, refused=403, raises=True, above=(OUTER_GATE, INNER_GATE)
    ),
    AdmissionCase(
        "shadowed_async",
        _ADMITTED,
        refused=403,
        raises=True,
        above=(OUTER_GATE, INNER_GATE.replace("def gate", "async def gate")),
    ),
)
