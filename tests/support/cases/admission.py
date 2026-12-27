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

GIVES_HEAD = """
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect

from next.deps import Depends, DObject
from next.pages import context, page
from next.urls import DQuery, DUrl
from tests.support.cases.admission import RAN

page.public()
"""
"""The imports of a page source built out of the pieces below."""

GIVES_ORG = """

@context("org", inherit_context=True)
def org() -> str:
    RAN.append("{org}")
    return "{org}"
"""
"""A plain callable giving `org`, which noted its run under the same name."""

ASKS_ORG = """

@context("member", guard=True, inherit_context=True)
def member(org: str) -> object:
    RAN.append(f"asked {{org}}")
    if org != "{admits}":
        {refuses}
    return "member"
"""
"""A guard step admitting one `org` alone, whatever file gave the value it reads."""


def coloured(source: str, colour: str) -> str:
    """Return `source` with every callable declared `async` when `colour` says so."""
    return source.replace("\ndef ", "\nasync def ") if colour == "async" else source


def own_org(admits: str, refuses: str = "raise PermissionDenied") -> tuple[str, str]:
    """Return two pages giving `org`, the lower one asking whether it is `admits`."""
    asks = ASKS_ORG.format(admits=admits, refuses=refuses)
    return (
        GIVES_HEAD + GIVES_ORG.format(org="outer"),
        GIVES_HEAD + GIVES_ORG.format(org="near") + asks,
    )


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
    AdmissionCase(
        "own_value", _ADMITTED, refused=403, raises=True, above=own_org("outer")
    ),
    AdmissionCase(
        "own_value_async",
        _ADMITTED,
        refused=403,
        raises=True,
        above=tuple(coloured(source, "async") for source in own_org("outer")),
    ),
    AdmissionCase(
        "own_value_redirect",
        _ADMITTED,
        refused=302,
        above=own_org("outer", 'return HttpResponseRedirect("/elsewhere/")'),
    ),
    AdmissionCase("own_value_admitted", _ADMITTED, above=own_org("near")),
)


GIVES_GROUP = """

@context("group", inherit_context=True)
def group(group: DObject[Group]) -> Group:
    return group
"""
"""A callable giving the row of its URL segment."""

GIVES_PARENT = """
from django.contrib.contenttypes.models import ContentType


@context("content_type", inherit_context=True)
def content_type() -> ContentType:
    return ContentType.objects.get(app_label="auth", model="{model}")
"""
"""A callable giving the content type a parented row is looked up under."""

GIVES_MEMBER = """

@context("member", inherit_context=True)
def member(permission: DObject[Permission, "content_type"]) -> Permission:
    return permission
"""
"""A callable giving the row of its URL segment under the parent its file reads."""

ROW_HEAD = GIVES_HEAD + GIVES_GROUP

ROW_NEARER = (
    GIVES_HEAD
    + """

@context("project", inherit_context=True)
def project(permission: DObject[Permission]) -> Permission:
    RAN.append("nearer")
    return permission
"""
)
"""The page whose row holds for the pages below it, its key taken above."""

_ROW_LEAF = """
from django.http import HttpResponse

from next.forms import action
from next.pages import context, page
from tests.support.cases.admission import RAN

page.public()


@action("row_leaf")
def row_leaf() -> HttpResponse:
    RAN.append("handler")
    return HttpResponse("saved")
"""


@dataclass(frozen=True, slots=True)
class TakenRowCase:
    """What holds the key of a nearer `DObject` callable, and what the leaf adds."""

    id: str
    outer: str
    leaf: str = ""

    def write(self, root: Path) -> Path:
        """Write the outer page, the nearer one with the row and the leaf under it.

        The directory of the leaf returns, which declares the action `row_leaf`.
        """
        top = "rows/[int:group]"
        near = f"{top}/[int:permission]"
        for trail, source in ((top, ROW_HEAD + self.outer), (near, ROW_NEARER)):
            write_page(root, trail, source, body=BODY)
        leaf = write_page(root, f"{near}/leaf", _ROW_LEAF + self.leaf, body=BODY)
        return leaf.parent


def _outer_project(options: str, parameters: str = "") -> str:
    """Return an inheritable callable that gives `project` above the nearer one."""
    return f"""

@context("project", inherit_context=True{options})
def project({parameters}) -> str:
    return "outer"
"""


_READS_PROJECT = """

@context("reader", guard=True{options})
def reader(project: object) -> str:
    return "read"
"""

TAKEN_ROW_CASES = (
    TakenRowCase("plain", _outer_project("")),
    TakenRowCase("guard", _outer_project(", guard=True")),
    TakenRowCase("row", _outer_project("", "group: DObject[Group]")),
    TakenRowCase(
        "read_by_a_guard",
        _outer_project("") + _READS_PROJECT.format(options=", inherit_context=True"),
    ),
    TakenRowCase(
        "keyless",
        """

@context(inherit_context=True)
def spread() -> dict[str, str]:
    return {"project": "outer"}
""",
    ),
    TakenRowCase(
        "read_by_the_leaf", _outer_project(""), _READS_PROJECT.format(options="")
    ),
)
