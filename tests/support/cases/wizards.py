from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from django.http import HttpResponseRedirect
from django.test import override_settings

from next.testing import NextClient, find_form, hidden_fields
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
    from collections.abc import Generator
    from pathlib import Path

    from django.http import HttpResponse

    from tests.support.answers import Answer


COMPLETED: Final[list[dict[str, Any]]] = []
"""The cleaned data of every `done` that ran to its end."""

_SHOWN: Final = re.compile(r'id="shown">([^<]*)<')
_PASS_FIELD: Final = "_next_form_pass"
_NUMBER_FIELD: Final = "_next_form_number"
_FOUND: Final = 302
_OK: Final = 200

_HEAD = """
from typing import ClassVar

from django import forms

from next.forms import FormWizard
from next.pages import page
from tests.support.cases.wizards import complete

page.public()
"""

_DONE = """
    def done(self, cleaned_data):
        return complete(cleaned_data)
"""

_ORDER = f"""{_HEAD}

class NameStep(forms.Form):
    name = forms.CharField(max_length=10)


class SizeStep(forms.Form):
    size = forms.CharField(max_length=10)


class ConfirmStep(forms.Form):
    note = forms.CharField(max_length=20)


class OrderWizard(FormWizard):
    class Meta:
        steps: ClassVar = [
            ("name", NameStep), ("size", SizeStep), ("confirm", ConfirmStep)
        ]
{_DONE}"""

_SOLO = f"""{_HEAD}

class OnlyStep(forms.Form):
    name = forms.CharField(max_length=10)


class SoloWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("only", OnlyStep)]
{_DONE}"""

_SAME = f"""{_HEAD}

class NoteStep(forms.Form):
    note = forms.CharField(max_length=10)


class SameWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("first", NoteStep), ("middle", NoteStep), ("last", NoteStep)]
{_DONE}"""
"""Steps with one set of fields, told apart by their place alone."""

_ONCE = f"""{_HEAD}
from next.forms import Form
from tests.support.cases.wizards import COMPLETED


class OnceStep(Form):
    name = forms.CharField(max_length=10)

    def has_object_permission(self):
        return not COMPLETED


class OnceWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("only", OnceStep)]
{_DONE}"""
"""A step its visitor may post until one pass completed."""

_STRICT = f"""{_HEAD}

class PlanStep(forms.Form):
    plan = forms.CharField(max_length=10)


class SeatsStep(forms.Form):
    seats = forms.CharField(max_length=10)


class StrictWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("plan", PlanStep), ("seats", SeatsStep)]

    def get_form_kwargs(self, step):
        if step == "seats":
            plan = self.get_cleaned_data_for_step("plan")["plan"]
            return {{"initial": {{"seats": plan}}}}
        return {{}}
{_DONE}"""

_BRANCH = f"""{_HEAD}

class DaysStep(forms.Form):
    days = forms.IntegerField()


class ReasonStep(forms.Form):
    reason = forms.CharField(max_length=10)


class ApproverStep(forms.Form):
    approver = forms.CharField(max_length=10)


class BranchWizard(FormWizard):
    class Meta:
        steps: ClassVar = [
            ("days", DaysStep), ("reason", ReasonStep), ("approver", ApproverStep)
        ]

    def get_steps(self):
        steps = self.static_steps()
        days = self.get_all_cleaned_data().get("days", 0)
        return steps if days > 7 else steps[:2]
{_DONE}"""

_KIND = f"""{_HEAD}

class KindStep(forms.Form):
    kind = forms.CharField(max_length=10)


class CityStep(forms.Form):
    city = forms.CharField(max_length=10)


class KindWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("kind", KindStep), ("city", CityStep)]

    def get_steps(self):
        steps = self.static_steps()
        simple = self.get_all_cleaned_data().get("kind") == "simple"
        return steps[:1] if simple else steps
{_DONE}"""

_GROWN = f"""{_HEAD}

class KindStep(forms.Form):
    kind = forms.CharField(max_length=10)


class ShortStep(forms.Form):
    body = forms.CharField(max_length=3)


class LongStep(forms.Form):
    body = forms.CharField(max_length=30, label="Long body")


class ExtraStep(forms.Form):
    extra = forms.CharField(max_length=10)


class LastStep(forms.Form):
    note = forms.CharField(max_length=10)


class GrownWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("kind", KindStep), ("body", ShortStep), ("last", LastStep)]

    def get_steps(self):
        steps = self.static_steps()
        if self.get_all_cleaned_data().get("kind") == "full":
            steps[1:2] = [("body", LongStep), ("extra", ExtraStep)]
        return steps
{_DONE}"""

_CHAIN = f"""{_HEAD}

class KindStep(forms.Form):
    kind = forms.CharField(max_length=10)


class ShortStep(forms.Form):
    body = forms.CharField(max_length=3)


class LongStep(forms.Form):
    body = forms.CharField(max_length=30)


class ChoiceStep(forms.Form):
    def __init__(self, *args, field, allowed, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[field] = forms.ChoiceField(choices=[(one, one) for one in allowed])


class ChainWizard(FormWizard):
    class Meta:
        steps: ClassVar = [
            ("kind", KindStep),
            ("body", ShortStep),
            ("tag", ChoiceStep),
            ("pair", ChoiceStep),
        ]

    def get_steps(self):
        steps = self.static_steps()
        if self.get_all_cleaned_data().get("kind") == "full":
            steps[1] = ("body", LongStep)
        return steps

    def get_form_kwargs(self, step):
        if step == "tag":
            body = self.get_cleaned_data_for_step("body") or {{}}
            return {{"field": "tag", "allowed": body.get("body", "").split()}}
        if step == "pair":
            tag = (self.get_cleaned_data_for_step("tag") or {{}}).get("tag", "")
            return {{"field": "pair", "allowed": [tag * 2]}}
        return {{}}
{_DONE}"""
"""A choice per step from the answer before it, the first of them a swapped step."""

_QUOTE = f"""{_HEAD}

class KindStep(forms.Form):
    kind = forms.CharField(max_length=10)


class SourceStep(forms.Form):
    source = forms.CharField(max_length=10)


class LinkStep(forms.Form):
    link = forms.CharField(max_length=10)


class ConfirmStep(forms.Form):
    comment = forms.CharField(max_length=10)


class QuoteWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("kind", KindStep), ("confirm", ConfirmStep)]

    def get_steps(self):
        answers = self.get_all_cleaned_data()
        steps = [("kind", KindStep)]
        if answers.get("kind") == "quote":
            steps.append(("source", SourceStep))
        if answers.get("source") == "web":
            steps.append(("link", LinkStep))
        return [*steps, ("confirm", ConfirmStep)]
{_DONE}"""
"""A step brought in by the answer of a step another answer brought in."""

_SHADE = f"""{_HEAD}

class WordsStep(forms.Form):
    words = forms.CharField(max_length=20)


class ChoiceStep(forms.Form):
    def __init__(self, *args, name, options, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields[name] = forms.ChoiceField(choices=[(one, one) for one in options])


class ShadeWizard(FormWizard):
    class Meta:
        steps: ClassVar = [
            ("words", WordsStep),
            ("tag", ChoiceStep),
            ("color", ChoiceStep),
            ("shade", ChoiceStep),
        ]

    def get_form_kwargs(self, step):
        if step == "words":
            return {{}}
        answers = self.get_all_cleaned_data()
        options = {{
            "tag": answers.get("words", "").split(),
            "color": [f"{{answers.get('tag')}} red", f"{{answers.get('tag')}} blue"],
            "shade": [f"light {{answers.get('color')}}"],
        }}
        return {{"name": step, "options": options[step]}}
{_DONE}"""
"""A choice per step from all the answers before it."""

_RENAME = f"""{_HEAD}
from functools import cached_property

from django.contrib.auth.models import Group


class NameStep(forms.ModelForm):
    class Meta:
        model = Group
        fields: ClassVar = ["name"]


class SureStep(forms.Form):
    sure = forms.CharField(max_length=10)


class RenameWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("name", NameStep), ("sure", SureStep)]

    @cached_property
    def group(self):
        return Group.objects.order_by("pk").first()

    def get_form_kwargs(self, step):
        return {{"instance": self.group}} if step == "name" else {{}}
{_DONE}"""
"""A step that edits a row the page prints beside it."""

_SHARED_CACHE = 'cache = {"public": True, "s_maxage": 300}'
_AGE = 'cache = {"max_age": 60}'

_SHARED = f"""{_HEAD}
{_SHARED_CACHE}


class CityStep(forms.Form):
    city = forms.CharField(max_length=30)


class SeatStep(forms.Form):
    seat = forms.CharField(max_length=30)


class SharedPageWizard(FormWizard):
    class Meta:
        steps: ClassVar = [("city", CityStep), ("seat", SeatStep)]
        scope = "shared"
{_DONE}"""


def _form(action: str, shown: str = "") -> str:
    return (
        f'{{% form "{action}" %}}<p id="shown">{shown}</p>'
        "{{ form.as_div }}{% endform %}"
    )


def _body(action: str, shown: str = "") -> str:
    return f'{MESSAGES}{{% zone "steps" %}}{_form(action, shown)}{{% endzone %}}'


_NOTED = f"{MESSAGES}{_form('kind_wizard')}"
"""A form beside its messages, both inside the zone a partial answer renders."""

_ORDER_SHOWN = (
    "{{ wizard.get_all_cleaned_data.name }}/{{ wizard.get_all_cleaned_data.size }}"
)
_GROWN_SHOWN = (
    "{{ wizard.get_all_cleaned_data.body }}/{{ wizard.get_all_cleaned_data.extra }}"
)

_PAGES: Final = (
    ("", _HEAD, "<h1>Index</h1>"),
    ("order/[step]", _ORDER, _body("order_wizard", _ORDER_SHOWN)),
    ("solo/[step]", _SOLO, _body("solo_wizard")),
    ("once/[step]", _ONCE, _body("once_wizard")),
    ("same/[step]", _SAME, _body("same_wizard")),
    ("strict/[step]", _STRICT, _body("strict_wizard")),
    ("branch/[step]", _BRANCH, _body("branch_wizard")),
    ("kind/[step]", _KIND, f'{{% zone "steps" %}}{_NOTED}{{% endzone %}}'),
    ("grown/[step]", _GROWN, _body("grown_wizard", _GROWN_SHOWN)),
    ("chain/[step]", _CHAIN, _body("chain_wizard")),
    ("quote/[step]", _QUOTE, _body("quote_wizard")),
    ("shade/[step]", _SHADE, _body("shade_wizard")),
    ("rename/[step]", _RENAME, _body("rename_wizard", "{{ wizard.group.name }}")),
    (
        "lone/[step]",
        _SOLO.replace("page.public()", f"page.public()\n{_SHARED_CACHE}").replace(
            "SoloWizard", "LoneWizard"
        ),
        _form("lone_wizard"),
    ),
    (
        "aged/[step]",
        _SOLO.replace("page.public()", f"page.public()\n{_AGE}").replace(
            "SoloWizard", "AgedWizard"
        ),
        _form("aged_wizard"),
    ),
    (
        "recent/[step]",
        _KIND.replace("page.public()", f"page.public()\n{_AGE}").replace(
            "KindWizard", "RecentWizard"
        ),
        _form("recent_wizard"),
    ),
    (
        "summed/[step]",
        _ORDER.replace("page.public()", f"page.public()\n{_AGE}").replace(
            "OrderWizard", "SummedWizard"
        ),
        _body("summed_wizard", _ORDER_SHOWN),
    ),
    (
        "open/[step]",
        _SHARED.replace("SharedPageWizard", "OpenWizard"),
        _form("open_wizard"),
    ),
    (
        "late/[step]",
        _SHARED.replace("SharedPageWizard", "LateWizard"),
        '<h1>Late</h1>{% component "late_form" defer="stream" %}',
    ),
)


def complete(cleaned_data: dict[str, Any]) -> Answer:
    """Record one completion and answer it, unless the test queued an error."""
    answer = answered(HttpResponseRedirect("/"))
    COMPLETED.append(cleaned_data)
    return answer


@contextmanager
def wizard_site(root: Path, **framework: object) -> Generator[None, None, None]:
    """Route one page per wizard, each wizard finishing through `complete`."""
    forget_queued()
    COMPLETED.clear()
    component = root / "late" / "[step]" / "_components" / "late_form"
    component.mkdir(parents=True)
    (component / "component.djx").write_text(_form("late_wizard"))
    # A wizard registers only from a file under BASE_DIR, which a temporary tree is not.
    with override_settings(BASE_DIR=root):
        for trail, source, body in _PAGES:
            loaded_page(root, source, trail)
            (root / trail / "template.djx").write_text(body)
    processors = ["django.contrib.messages.context_processors.messages"]
    entry = file_router_config_entry(
        pages_dir=root, options={"context_processors": processors}
    )
    named = {"PAGE_BACKENDS": [entry], "COMPONENT_BACKENDS": COMPONENTS, **framework}
    with routed(root, **named):
        yield


def pass_token(html: str) -> str | None:
    """Return the pass token the form in `html` carries, `None` for none."""
    return hidden_fields(find_form(html)).get(_PASS_FIELD)


@dataclass(frozen=True, slots=True)
class Tab:
    """One browser tab on a wizard, sharing its client with the other tabs."""

    action: str
    client: NextClient = field(default_factory=NextClient)

    def open(self, address: str) -> StepPage:
        """Visit `address` in this tab."""
        answer = self.client.get(address)
        assert answer.status_code == _OK, answer.status_code
        return StepPage(self, address, answer.content.decode())


@dataclass(frozen=True, slots=True)
class StepPage:
    """A step as one tab shows it, holding what its next submission sends."""

    tab: Tab
    address: str
    html: str

    @property
    def token(self) -> str | None:
        """Return the pass token the form carries, `None` for none."""
        return pass_token(self.html)

    @property
    def number(self) -> str | None:
        """Return the number the form carries in place of a token, `None` for none."""
        return hidden_fields(find_form(self.html)).get(_NUMBER_FIELD)

    @property
    def shown(self) -> str:
        """Return the earlier answers the page sums up."""
        found = _SHOWN.search(self.html)
        assert found is not None
        return found.group(1)

    @property
    def errors(self) -> list[str]:
        """Return the errors the form shows."""
        return error_texts(self.html)

    @property
    def messages(self) -> list[str]:
        """Return the flash messages the page shows."""
        return message_texts(self.html)

    def post(self, *, partial: bool | str = False, **data: str) -> HttpResponse:
        """Submit the form as the page shows it and return the raw answer."""
        token = self.token
        held = {} if token is None else {_PASS_FIELD: token}
        return self.tab.client.post_action(
            self.tab.action, {**held, **data}, origin=self.address, partial=partial
        )

    def send(self, **data: str) -> StepPage:
        """Submit the form and return the page the visitor lands on."""
        answer = self.post(**data)
        if answer.status_code == _FOUND:
            return self.tab.open(answer["Location"])
        assert answer.status_code == _OK, (answer.status_code, answer.content)
        return StepPage(self.tab, self.address, answer.content.decode())
