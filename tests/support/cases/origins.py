from __future__ import annotations

from contextlib import contextmanager
from html import unescape
from typing import TYPE_CHECKING

from django.test import override_settings

from next.partial.headers import CONTENT_TYPE
from next.testing import envelope_of
from tests.support.access import COMPONENTS
from tests.support.helpers import file_router_config_entry
from tests.support.pages import loaded_page
from tests.support.trees import routed


if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from django.http import HttpResponse


ASKED: list[str] = []
"""What the guard step and the handler of the gated page noted, in run order."""

_HEAD = """
from pathlib import Path

from django import forms
from django.contrib.auth import login
from django.contrib.auth.models import Group, User
from django.contrib.messages import get_messages, success
from django.http import HttpRequest, HttpResponse

from next import action, context
from next.deps import Depends
from next.forms import Form
from next.pages import page
from next.partial import Patches
from next.urls import DQuery
from tests.support.cases.origins import ASKED

page.public()


def shape(request: HttpRequest) -> str:
    query = request.GET.get("q", "none")
    posted = len(request.POST)
    return f"{request.method} {request.path} q={query} post={posted}"
"""

_INDEX = (
    _HEAD
    + """

@context("seen", serialize=True)
def seen(request: HttpRequest) -> str:
    return shape(request)


@context("term")
def term(q: DQuery[str] = "none") -> str:
    return q


@context("who")
def who(request: HttpRequest) -> str:
    return request.user.get_username() or "nobody"


@context("names")
def names(held: list = Depends("origin_names")) -> str:
    return ",".join(held)


@context("flashed")
def flashed(request: HttpRequest) -> list[str]:
    return [str(message) for message in get_messages(request)]


class JotForm(Form):
    text = forms.CharField()

    class Meta:
        abstract = True


@action("jot", form_class=JotForm, transport="any")
def jot(request: HttpRequest, form: JotForm) -> HttpResponse | None:
    text = form.cleaned_data["text"]
    if text == "none":
        success(request, "Saved")
        return None
    patches = Patches(request)
    if text == "zone":
        patches.morph(zone="list")
    elif text == "address":
        patches.morph(zone="shelf", page="/shelf/7/?q=far")
    elif text == "narrowed":
        patches.morph(
            zone="shelf", page="/shelf/7/?q=far", url_kwargs={"extra": "more"}
        )
    elif text == "file":
        waited = Path(__file__).parent / "waited" / "page.py"
        patches.morph(zone="room", page=waited)
    else:
        patches.morph_url("/shelf/7/?q=far", "shelf")
    return patches.response()


@action("enter")
def enter(request: HttpRequest) -> HttpResponse:
    patches = Patches(request).morph(zone="who")
    user = User.objects.get(username="ada")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    return patches.morph(zone="who").response()


@action("rename")
def rename(request: HttpRequest, held: list = Depends("origin_names")) -> HttpResponse:
    patches = Patches(request).morph(zone="names")
    Group.objects.create(name="written")
    return patches.morph(zone="names").response()
"""
)

_INDEX_BODY = (
    '{% zone "list" %}<p>[{{ seen }}] [{{ term }}]</p>'
    '<a href="{% querystring page=2 %}">2</a>{% endzone %}'
    '{% zone "box" %}{% form "jot" %}{{ form.text }}{% endform %}{% endzone %}'
    '{% zone "who" %}<b>{{ who }}</b>{% csrf_token %}'
    '{% component "badge" defer="stream" %}{% endzone %}'
    '{% zone "names" %}<b>{{ names }}</b>{% endzone %}'
    "{% for text in flashed %}<li>{{ text }}</li>{% endfor %}"
    '<a href="shelf/7/" data-next-layer="shelf">open</a>'
)

_SHELF = (
    _HEAD
    + """

@context("seen")
def seen(request: HttpRequest, pk: int, extra: str = "plain") -> str:
    return f"{shape(request)} pk={pk} {extra}"


class MarkForm(Form):
    text = forms.CharField()

    class Meta:
        abstract = True


@action("mark", form_class=MarkForm)
def mark(form: MarkForm) -> None:
    return None


class TagForm(Form):
    label = forms.CharField()

    class Meta:
        abstract = True

    @classmethod
    def get_initial(cls, pk: int) -> dict[str, str]:
        return {"label": f"shelf-{pk}"}


@action("tag", form_class=TagForm)
def tag(form: TagForm) -> None:
    return None
"""
)

_SHELF_BODY = (
    '{% zone "shelf" %}<p>[{{ seen }}]</p>'
    '{% form "mark" %}{{ form.text }}{% endform %}'
    '{% form "tag" %}{{ form.label }}{% endform %}'
    '{% component "late" defer="load" %}{% endzone %}'
)

_TITLED = """
from next.pages import page


@page.metadata(inherit=True)
def titled(seen: str) -> dict[str, object]:
    return {"title": {"template": "{title} | " + seen}}
"""

_LEAF = (
    _HEAD
    + """

@context("seen", inherit_context=True)
def seen(request: HttpRequest) -> str:
    return shape(request)


@context(serialize=True)
def spread(request: HttpRequest) -> dict[str, int]:
    return {f"term_{request.GET.get('q', 'none')}": 1}


@action("retitle")
def retitle(request: HttpRequest) -> HttpResponse:
    return Patches(request).meta("Leaf").response()


@action("publish")
def publish(request: HttpRequest) -> HttpResponse:
    return Patches(request).context(term_gro=2).response()
"""
)

_GATED = (
    _HEAD
    + """

@context("gate", guard=True)
def gate(request: HttpRequest) -> str:
    ASKED.append(shape(request))
    return shape(request)


class NoteForm(Form):
    text = forms.CharField()

    class Meta:
        abstract = True


@action("note", form_class=NoteForm)
def note(request: HttpRequest, form: NoteForm) -> HttpResponse | None:
    ASKED.append("handler")
    text = form.cleaned_data["text"]
    if text == "none":
        return None
    patches = Patches(request)
    for _ in range(int(text)):
        patches.morph(zone="room")
    return patches.response()
"""
)

_GATED_BODY = (
    '{% zone "room" %}<p>[{{ gate }}]</p>'
    '{% form "note" %}{{ form.text }}{% endform %}{% endzone %}'
)

_ASYNC = _HEAD + (
    """

@context("seen")
async def seen(request: HttpRequest) -> str:
    return shape(request)


class PingForm(Form):
    text = forms.CharField()

    class Meta:
        abstract = True


@action("ping", form_class=PingForm)
def ping(form: PingForm) -> None:
    return None
"""
)

_ASYNC_BODY = (
    '{% zone "room" %}<p>[{{ seen }}]</p>'
    '{% form "ping" %}{{ form.text }}{% endform %}{% endzone %}'
)

_STEPS = (
    _HEAD
    + """
from typing import ClassVar

from next.forms import FormWizard


@context("seen")
def seen(request: HttpRequest) -> str:
    return shape(request)


class NameStep(Form):
    name = forms.CharField()

    class Meta:
        abstract = True


class SizeStep(Form):
    size = forms.CharField()

    class Meta:
        abstract = True


class OrderWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("name", NameStep), ("size", SizeStep)]
"""
)

_STEPS_BODY = (
    '{% zone "step" %}<p>[{{ seen }}]</p>'
    '{% form "order_wizard" %}{{ form.as_p }}{{ wizard.base_path }}{% endform %}'
    "{% endzone %}"
)

_PEEK = _HEAD + (
    """

@context("seen")
def seen(request: HttpRequest, pk: int) -> str:
    return f"peek {shape(request)} pk={pk}"
"""
)


_BADGE = (
    '<u>{{ user.username|default:"nobody" }} {{ request.user.username }} '
    "{{ request.path }}</u>"
)


@contextmanager
def origin_site(root: Path) -> Generator[None, None, None]:
    """Route pages whose actions re-render them, each showing the request it reads."""
    ASKED.clear()
    for name, body in (("late", "<i>late</i>"), ("badge", _BADGE)):
        directory = root / "_components" / name
        directory.mkdir(parents=True)
        (directory / "component.djx").write_text(body)
    # A wizard registers only from a file under BASE_DIR, which a temporary tree is not.
    with override_settings(BASE_DIR=root):
        for trail, source, body in (
            ("", _INDEX, _INDEX_BODY),
            ("shelf/[int:pk]", _SHELF, _SHELF_BODY),
            ("titled", _TITLED, "<p>titled</p>"),
            ("titled/leaf", _LEAF, "<p>leaf</p>"),
            ("gated", _GATED, _GATED_BODY),
            ("waited", _ASYNC, _ASYNC_BODY),
            ("order/[step]", _STEPS, _STEPS_BODY),
            ("(.)shelf/[int:pk]", _PEEK, '{% zone "peek" %}[{{ seen }}]{% endzone %}'),
        ):
            loaded_page(root, source, trail)
            (root / trail / "template.djx").write_text(body)
    skeleton = root / "shelf" / "[int:pk]" / "loading.shelf.djx"
    skeleton.write_text('<p class="bone">{{ request.path }}</p>')
    processors = ["django.contrib.auth.context_processors.auth"]
    entry = file_router_config_entry(
        pages_dir=root, options={"context_processors": processors}
    )
    with routed(root, PAGE_BACKENDS=[entry], COMPONENT_BACKENDS=COMPONENTS):
        yield


def shown(response: HttpResponse) -> str:
    """Return the markup a response carries, that of every operation of an envelope."""
    if response["Content-Type"] != CONTENT_TYPE:
        return unescape(response.content.decode())
    ops = envelope_of(response).ops
    return unescape("".join(str(op.get("html", "")) for op in ops))
