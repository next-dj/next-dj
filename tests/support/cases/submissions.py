from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final

from django.conf import settings
from django.contrib.auth.models import Group
from django.core.cache import caches
from django.db import transaction
from django.http import HttpResponseRedirect
from django.test import Client, override_settings

from next.testing import find_form, hidden_fields
from tests.support.access import COMPONENTS
from tests.support.answers import (
    MESSAGES,
    answered,
    error_texts,
    forget_queued,
    message_texts,
)
from tests.support.helpers import file_router_config_entry
from tests.support.pages import loaded_page
from tests.support.trees import routed


if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from pathlib import Path

    from django.http import HttpRequest, HttpResponse

    from tests.support.answers import Answer


NUMBER: Final = "_next_form_number"
"""The hidden field that carries the number of a rendered form."""

SENT: Final = "This form has already been submitted"
BUSY: Final = "This form is being submitted already"

CLOSED: Final[list[str]] = []
"""The pages that refuse every visitor, or raise as they render."""

_FORMS: Final = re.compile(r"<form.*?</form>", re.DOTALL)
_ACTION: Final = re.compile(r'<form action="([^"]+)"')

_HEAD = """
from django import forms
from django.contrib.auth import login, logout
from django.contrib.auth.models import Group, User
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect

from next.forms import Form, ModelForm, action, form_number
from next.pages import context, page
from tests.support.cases.submissions import CLOSED, placed

page.public()
"""

_ORDER = f"""{_HEAD}

@context("gate", guard=True)
def gate():
    if "gate" in CLOSED:
        raise PermissionDenied
    return "open"


@context("late")
def late():
    if "late" in CLOSED:
        raise ConnectionError
    return ""


class OrderForm(Form):
    title = forms.CharField(max_length=20)
    doc = forms.FileField(required=False)

    def on_valid(self):
        return placed(self.cleaned_data["title"])


class UniqueForm(ModelForm):
    class Meta:
        model = Group
        fields = ("name",)

    def on_valid(self):
        self.save()
        return HttpResponseRedirect("/done/")


@action("like")
def like(request):
    return placed(request.POST.get("kind", "like"))


@action("numbered")
def numbered(request):
    return placed(form_number(request) or "none")
"""

_ROWS = f"""{_HEAD}

class RowForm(forms.Form):
    title = forms.CharField(max_length=20)


class Rows(forms.BaseFormSet):
    def clean(self):
        if any(form.cleaned_data.get("title") == "no" for form in self.forms):
            raise forms.ValidationError("No.")


@action("rows", form_class=forms.formset_factory(RowForm, formset=Rows, extra=1))
def rows(form):
    return placed(form.cleaned_data[0]["title"])
"""

_LEAD = f"""{_HEAD}
cache = {{"public": True, "s_maxage": 300}}


class LeadForm(Form):
    title = forms.CharField(max_length=20)

    class Meta:
        requires_runtime = True

    def on_valid(self):
        return placed(self.cleaned_data["title"])
"""

_AGED = _LEAD.replace('"public": True, "s_maxage": 300', '"max_age": 60').replace(
    "LeadForm", "AgedForm"
)
"""A page a browser shows again from its own cache for a minute."""

_EAGER = f"""{_HEAD}
from django.http import HttpResponse
from django.template import engines

cache = {{"max_age": 60}}


@action("eager", scope="shared")
def eager(request):
    return placed("eager")


def render(request):
    form = engines.all()[0].from_string('{{% form "eager" %}}{{% endform %}}')
    return HttpResponse(form.render({{}}, request))
"""
"""A page with an age that builds its answer before the framework reads that age."""

_ENTER = f"""{_HEAD}

class EnterForm(Form):
    title = forms.CharField(max_length=20)

    def on_valid(self, request):
        login(request, User.objects.get(username=self.cleaned_data["title"]))
        return placed("in")


@action("leave")
def leave(request):
    logout(request)
    if "basket" in request.POST:
        request.session["basket"] = 1
    return placed("out")


@action("remember")
def remember(request):
    if "flush" in request.POST:
        request.session.flush()
    request.session["seen"] = request.session.get("seen", 0) + 1
    if "save" in request.POST:
        request.session.save()
    if "drop" in request.POST:
        request.session.pop("seen")
    return placed("seen")
"""

_SPENT = f"""{_HEAD}
from django.http import Http404


class SpentForm(Form):
    title = forms.CharField(max_length=20)

    @classmethod
    def get_initial(cls, request):
        asked = request.POST.get("asked")
        if asked == "row":
            Group.objects.get(name="open")
        if asked == "page" and not Group.objects.filter(name="open").exists():
            raise Http404
        return {{}}

    def has_object_permission(self, request):
        if Group.objects.filter(name="open").exists():
            return True
        return HttpResponseRedirect("/") if request.POST["asked"] == "led" else False

    def on_valid(self):
        Group.objects.filter(name="open").delete()
        return placed(self.cleaned_data["title"])
"""
"""A form its visitor may post while a row is open, which its first press closes."""

_FREE = f"""{_HEAD}

class FreeForm(Form):
    title = forms.CharField(max_length=20)

    class Meta:
        repeatable = True

    def on_valid(self):
        return placed(self.cleaned_data["title"])


class LooseForm(Form):
    title = forms.CharField(max_length=20)

    class Meta:
        abstract = True
        repeatable = True


@action("loose", form_class=LooseForm)
def loose(form):
    return placed(form.cleaned_data["title"])


@action("free", repeatable=True)
def free():
    return placed("free")


@action("away")
def away():
    return placed("away")
"""

_OPEN = f"""{_HEAD}

@action("unguarded", atomic=False)
def unguarded():
    return placed("unguarded")


@action("sockets", transport="any")
def sockets(request):
    if "login" in request.POST:
        login(request, User.objects.get(username=request.POST["login"]))
    if "seen" in request.POST:
        request.session["seen"] = 1
    return placed("sockets")


@action("tidy")
def tidy(request):
    request.POST = request.POST.copy()
    request.POST["title"] = "tidied"
    return placed(request.POST["title"])


@action("greet")
def greet(request):
    return placed("in" if request.user.is_authenticated else "guest")
"""

_HOOKED = f"""{_HEAD}
from django.http import HttpResponse


class HookedForm(Form):
    title = forms.CharField(max_length=20)

    def on_valid(self):
        return placed(self.cleaned_data["title"])

    def on_invalid(self):
        return HttpResponse("hooked", status=422)
"""


_LIST = f"""{_HEAD}
from types import SimpleNamespace


@context("items")
def items():
    return ["a", "b", "c"]


class ItemForm(Form):
    title = forms.CharField(min_length=2, max_length=20)

    def on_valid(self):
        return placed(self.cleaned_data["title"])


class NamedForm(Form):
    title = forms.CharField(min_length=2, max_length=20)

    def on_valid(self):
        return placed(self.cleaned_data["title"])


@context("named_form")
def named_form():
    return SimpleNamespace(form=NamedForm(initial={{"title": "given"}}))


@action("poke")
def poke():
    return placed("poke")
"""
"""One form per row of a list, told apart by the key of its row."""


def _form(action: str, body: str = "{{ form.as_div }}", attrs: str = "") -> str:
    return f'{{% form "{action}" {attrs}%}}{body}{{% endform %}}'


_ORDER_BODY = (
    f'{MESSAGES}{{{{ late }}}}{{% zone "box" %}}{_form("order_form")}{{% endzone %}}'
    f"{_form('like')}{_form('like')}{_form('unique_form')}{_form('numbered')}"
)


def _per_row(action: str) -> str:
    return (
        f'{{% zone "{action}" %}}{{% for item in items %}}'
        f"{_form(action, attrs='key=item ')}{{% endfor %}}{{% endzone %}}"
    )


_LIST_BODY = f"{_per_row('item_form')}{_per_row('named_form')}{_per_row('poke')}" + (
    _form("item_form")
)

_PAGES: Final = (
    ("", _HEAD, "<h1>Index</h1>"),
    ("list", _LIST, _LIST_BODY),
    ("done", _HEAD, f"<h1>Done</h1>{MESSAGES}"),
    ("order", _ORDER, _ORDER_BODY),
    ("rows", _ROWS, _form("rows", "{{ form.non_form_errors }}{{ form }}")),
    ("lead", _LEAD, _form("lead_form")),
    ("aged", _AGED, _form("aged_form")),
    ("eager", _EAGER, ""),
    ("hooked", _HOOKED, _form("hooked_form")),
    ("enter", _ENTER, _form("enter_form") + _form("leave") + _form("remember")),
    ("spent", _SPENT, f"{MESSAGES}{_form('spent_form')}"),
    (
        "free",
        _FREE,
        _form("free_form")
        + _form("loose")
        + _form("free")
        + _form("away", attrs='target="_blank" ')
        + _form("away", attrs='target="frame" ')
        + _form("away", attrs='target="_self" ')
        + _form("away", attrs='target="_SELF" ')
        + _form("away", attrs='target="" ')
        + _form("away", attrs='target="_top" ')
        + _form("away", attrs='target="_parent" '),
    ),
    (
        "open",
        _OPEN,
        _form("unguarded") + _form("sockets") + _form("tidy") + _form("greet"),
    ),
)


def placed(title: str) -> Answer:
    """Write one row, then answer or raise what the test queued."""
    Group.objects.create(name=f"{title}#{Group.objects.count()}")
    return answered(HttpResponseRedirect("/done/"))


def written() -> list[str]:
    """Return the title of every row an action wrote, in order."""
    names = Group.objects.order_by("pk").values_list("name", flat=True)
    return [name.partition("#")[0] for name in names]


@contextmanager
def submission_site(root: Path, **framework: object) -> Generator[None, None, None]:
    """Route the pages whose actions write a row and answer through `placed`."""
    forget_queued()
    CLOSED.clear()
    caches["default"].clear()
    # A form registers only from a file under BASE_DIR, which a temporary tree is not.
    with override_settings(BASE_DIR=root):
        for trail, source, body in _PAGES:
            loaded_page(root, source, trail)
            (root / trail / "template.djx").write_text(body)
    processors = [
        "django.contrib.messages.context_processors.messages",
        "django.template.context_processors.request",
    ]
    entry = file_router_config_entry(
        pages_dir=root, options={"context_processors": processors}
    )
    named = {"PAGE_BACKENDS": [entry], "COMPONENT_BACKENDS": COMPONENTS, **framework}
    with routed(root, **named):
        yield
    caches["default"].clear()


class OuterAtomic:
    """A middleware of a project that runs each request in a transaction."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        """Take the rest of the stack."""
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        """Answer inside the transaction."""
        with transaction.atomic():
            return self.get_response(request)


@dataclass(frozen=True, slots=True)
class Shown:
    """One form as a page shows it to one browser, `partial` posting by the runtime."""

    client: Client
    html: str
    nth: int = 0
    typed: dict[str, Any] = field(default_factory=dict)

    @property
    def block(self) -> str:
        """Return the markup of the form."""
        return _FORMS.findall(self.html)[self.nth]

    @property
    def hidden(self) -> dict[str, str]:
        """Return the hidden fields the form carries."""
        return hidden_fields(find_form(self.block))

    @property
    def number(self) -> str | None:
        """Return the number of the form, `None` for no field."""
        return self.hidden.get(NUMBER)

    def value(self, name: str) -> str | None:
        """Return what the field `name` shows, `None` for an empty one."""
        found = re.search(rf'<input[^>]*name="{name}"[^>]*>', self.block)
        assert found is not None
        value = re.search(r'\svalue="([^"]*)"', found[0])
        return None if value is None else value[1]

    @property
    def errors(self) -> list[str]:
        """Return the errors the form shows."""
        return error_texts(self.block)

    @property
    def messages(self) -> list[str]:
        """Return the flash messages the page shows."""
        return message_texts(self.html)

    def filled(self, **typed: object) -> Shown:
        """Return the form with `typed` in its fields."""
        return replace(self, typed={**self.typed, **typed})

    def by(self, client: Client) -> Shown:
        """Return the form in the hands of another browser."""
        return replace(self, client=client)

    def press(
        self, *, partial: bool | str = False, headers: dict[str, str] | None = None
    ) -> HttpResponse:
        """Submit the form as a browser does and return the raw answer."""
        sent = dict(headers or {})
        if partial:
            sent["X-Next-Request"] = "1"
        if isinstance(partial, str):
            sent["X-Next-Zone"] = partial
        found = _ACTION.search(self.block)
        assert found is not None
        data = {**self.hidden, **self.typed}
        return self.client.post(found[1], data, headers=sent)

    def back(self, answer: HttpResponse) -> Shown:
        """Return the same form of the page `answer` shows."""
        assert answer.status_code == 200, (answer.status_code, answer.content)
        return replace(self, html=answer.content.decode(), typed={})


def opened(client: Client, address: str = "/order/", nth: int = 0) -> Shown:
    """Return one form of the page at `address`."""
    answer = client.get(address)
    assert answer.status_code == 200, answer.status_code
    return Shown(client, answer.content.decode(), nth)


def returning(**options: object) -> Client:
    """Return a browser with a stored session, as a visitor who came before has."""
    client = Client(**options)
    held = client.session
    held["seen"] = 1
    held.save()
    client.cookies[settings.SESSION_COOKIE_NAME] = held.session_key
    return client
