# Form wizard

Read this file before you split one form over several steps that save together at the end.

A `FormWizard` is one action over a list of step forms. It keeps the input of each finished step in the session or in a cache, moves the visitor from step to step, and calls `done` once with the merged data. For a single screen use an ordinary form, see [forms.md](forms.md).

## Contents

- [A complete wizard](#a-complete-wizard)
- [What happens on each step](#what-happens-on-each-step)
- [Progress and back links](#progress-and-back-links)
- [Refuse at the end](#refuse-at-the-end)
- [Conditional steps and cross-step input](#conditional-steps-and-cross-step-input)
- [Access](#access)
- [Meta keys](#meta-keys)
- [Where drafts live](#where-drafts-live)
- [Gotchas](#gotchas)
- [Verify](#verify)

## A complete wizard

The page sits on a route that captures the step. The segment name matches `Meta.url_param`, `step` by default.

`notes/pages/notes/new/[step]/page.py`:

```python
from typing import Any

from django import forms
from django.http import HttpRequest, HttpResponseRedirect
from notes.models import Note

from next import page
from next.forms import FormWizard
from next.urls import page_reverse

page.login_required()

class TitleStep(forms.ModelForm):
    class Meta:
        model = Note
        fields = ["title"]

class BodyStep(forms.ModelForm):
    class Meta:
        model = Note
        fields = ["body"]

class ConfirmStep(forms.Form):
    confirm = forms.BooleanField(label="Save this note")

class NoteWizard(FormWizard):
    class Meta:
        steps = [("title", TitleStep), ("body", BodyStep), ("confirm", ConfirmStep)]
        success_message = "Note created."

    def done(self, request: HttpRequest, cleaned_data: dict[str, Any]) -> HttpResponseRedirect:
        note = Note.objects.create(
            owner=request.user, title=cleaned_data["title"], body=cleaned_data["body"]
        )
        return HttpResponseRedirect(page_reverse("notes/[int:note]", note=note.pk))
```

`notes/pages/notes/new/[step]/template.djx`:

```jinja
{% form "note_wizard" %}
  {{ form.as_div }}
  <button type="submit">{% if wizard.is_last %}Create{% else %}Continue{% endif %}</button>
{% endform %}
```

Link to the first step by its name, since `/notes/new/` itself is not a page:

```jinja
<a href="{% url 'next:page_notes_new_step' step='title' %}">New note</a>
```

The step forms subclass `django.forms`, not `next.forms`. A `next.forms` class registers its own POST endpoint, and a `ModelForm` step would then save a partial row outside the wizard.

## What happens on each step

- A valid step is stored and the visitor is redirected to the next step URL. Only the step name in the path changes, and the query string is dropped.
- An invalid step renders again with its errors. The stored steps stay.
- A visit to an earlier step shows the stored values.
- A POST to a later step while an earlier one has no data redirects to the first gap, so `done` never sees partial data.
- The last step is never stored. Its data and its uploads exist only in the request that finishes the wizard.
- Before `done` every stored step is validated again. A step that no longer validates sends the visitor back to it and shows what they typed with the errors.
- `done` runs inside the transaction of the action. After it returns and commits, the pass of the visitor through the wizard is marked as completed and then the draft is cleared.
- `{% form %}` adds a hidden field that names the answers the page showed, so `done` never runs over answers another tab has changed since. The step comes back with a form error and the current answers, and the next press goes through. A form written by hand has no such field and no such protection.
- A second press of the last step does not run `done` again. The same content gets the answer of the first press, unless that answer is not kept, as after a login, a logout or a `FileResponse`. While `done` still runs, the step comes back with a form error. Other content after `done` finished sends the visitor to the first step without data, with the reason in a Django message. The template therefore prints `{{ form.non_field_errors }}` and the layout prints `messages`. A wizard of one step shows the reason in the form both times, and the press after a finished pass starts a new submission.
- `self.pass_id` names the pass inside `done` and stays the same when a refused `done` is sent again. Join it with the user and pass it to a payment service as its idempotency key.

`done` is injected like any handler. Beside `request` and `cleaned_data` it can take `form`, the bound form of the last step, and any dependency, for example `scope=Depends("scope")`.

## Progress and back links

`{% form %}` publishes `wizard` in its body. The template reads `wizard.current_step`, `wizard.step_names`, `wizard.completed_steps`, `wizard.is_first` and `wizard.is_last`. A method that takes an argument, such as `wizard.goto(name)`, is called from a component placed inside the block.

`notes/pages/notes/new/[step]/_components/wizard_progress/component.py`:

```python
from next import component
from next.forms import FormWizard

@component.context("steps")
def steps(wizard: FormWizard) -> list[dict[str, object]]:
    saved = wizard.completed_steps()
    return [
        {"name": name, "url": wizard.goto(name), "saved": name in saved}
        for name in wizard.step_names()
    ]
```

`notes/pages/notes/new/[step]/_components/wizard_progress/component.djx`:

```jinja
<ol>
  {% for step in steps %}
    <li>{% if step.saved %}<a href="{{ step.url }}">{{ step.name }}</a>{% else %}{{ step.name }}{% endif %}</li>
  {% endfor %}
</ol>
```

Call it as `{% component "wizard_progress" %}` between `{% form "note_wizard" %}` and `{% endform %}`. Outside the block no `wizard` exists and the render raises `UnansweredParameterError`.

## Refuse at the end

Raise `ValidationError` from `done` for a rule that needs the merged data. The transaction rolls back, the last step renders with the message, and the drafts stay so the visitor can correct an earlier step.

```python
from next.forms import ValidationError

def done(self, request: HttpRequest, cleaned_data: dict[str, Any]) -> HttpResponseRedirect:
    if Note.objects.filter(owner=request.user, title=cleaned_data["title"]).exists():
        raise ValidationError("You already have a note with this title.")
    note = Note.objects.create(
        owner=request.user, title=cleaned_data["title"], body=cleaned_data["body"]
    )
    return HttpResponseRedirect(page_reverse("notes/[int:note]", note=note.pk))
```

Any returned value ends the pass once the transaction commits, a response with status 400 included, so returning an error page loses the input of the visitor.

## Conditional steps and cross-step input

Both hooks are plain methods of the wizard. They are not injected, so read `self.request` and `self.url_kwargs`.

```python
def get_steps(self) -> list[tuple[str, type[forms.BaseForm]]]:
    steps = self.static_steps()
    if self.get_all_cleaned_data().get("title") == "Untitled":
        return [step for step in steps if step[0] != "body"]
    return steps

def get_form_kwargs(self, step: str) -> dict[str, Any]:
    if step == "body":
        title = self.get_cleaned_data_for_step("title") or {}
        return {"initial": {"body": f"About {title.get('title', '')}"}}
    return {}
```

`static_steps()` returns a copy of `Meta.steps`. `done` receives only the steps the final list names, so read a field of a conditional step with `cleaned_data.get("body", "")`. An `initial` from `get_form_kwargs` fills a step that has no stored input yet. A visitor who goes back sees their own text, a field they cleared included. Keep the `or {}`, because `get_cleaned_data_for_step` returns `None` for a step without valid data.

- `get_steps` runs several times per request, until the list settles, so it writes nothing.
- Inside `get_form_kwargs` the merged `get_all_cleaned_data()` holds the steps before the one being built.
- A `ModelForm` step may get `{"instance": note}`. Each step receives a copy, so `note` in `done` still holds the values of the database. Write `cleaned_data` to the row there, since a bare `note.save()` changes nothing.

## Access

A wizard in a `page.py` answers to the rule of its page on every step POST. A wizard in `forms.py` states `login_required`, `permission_required` or `public = True` in its `Meta`, or every step answers 403. For a decision per request override the `check_permissions` classmethod, which is injected. It refuses the POST alone, so the visit needs a page rule. See [access-and-security.md](access-and-security.md).

## Meta keys

| Key | Effect |
| --- | --- |
| `steps` | the ordered `(name, FormClass)` list, required |
| `url_param` | the URL kwarg that names the step, `"step"` by default |
| `shared_fields` | field names that several steps repeat on purpose |
| `success_message` | flashed once after `done`, over the merged data |
| `push_steps` | `True` gives each step a history entry when the wizard updates in place, so Back returns to the step before, in a modal too. Without it Back leaves the page or closes the modal from any step |
| `login_required`, `permission_required`, `public`, `abstract`, `atomic`, `scope`, `transport` | the same as on a form |

To advance without a page load, wrap the form in a zone and name it, `{% form "note_wizard" zone="wizard" %}`, see [partial-rendering.md](partial-rendering.md). A move to another step then turns every pending Django message into a toast, unless the zone prints `messages` itself.

## Where drafts live

The default backend keeps drafts in the Django session, so the signed-cookie engine puts them into the browser, readable by the visitor. A draft holds the text as it was posted. Ask for a password on the last step, which is never stored. A dedicated cache with a short lifetime fits personal data better. `wizards` is an entry you add to `CACHES`. Without it a submitted step answers 500 with `InvalidCacheBackendError`, which `manage.py check` reports as `next.forms.E031`:

`config/settings.py`:

```python
NEXT_FRAMEWORK = {
    "FORM_WIZARD_BACKEND": {
        "BACKEND": "next.forms.CacheFormWizardBackend",
        "OPTIONS": {"CACHE_ALIAS": "wizards", "TIMEOUT": 1800},
    },
}
```

`done` runs once per pass because the framework claims the pass in a cache, whichever backend keeps the drafts. The `CACHE_ALIAS` option of `NEXT_FRAMEWORK["FORM_RUN_BACKEND"]` names that cache, `default` unless set, and every other form uses it too. Under several worker processes both caches are shared ones such as Redis, because a per-process cache lets two workers finish the same pass. `check --deploy` reports one as `next.forms.W024`.

A claim lasts for the `LEASE` option of the same backend, 300 seconds by default, so that a killed worker does not block the visitor for good. Raise it above the longest `done`, or a second press can start another one.

To stop a pass from completing, `done` raises. After `transaction.set_rollback(True)`, or a database error it catches around a save, the rows are gone, the draft stays and the pass is open for the next press, but the visitor has already got the response of `done`, a redirect to the success page included.

## Gotchas

- `done` is required and returns a response. `None` renders the emptied last step, which looks like a failure.
- `Meta.success_url` does nothing on a wizard, since only the default `on_valid` reads it.
- A last step sent twice gets the answer of `done` again, but the page guard, the `Meta` guard and `check_permissions` are asked first. When `done` uses up the permission they ask for, such as "one request per user", the repeat answers 403. Check such a rule in `done`, or in `has_object_permission` of a last step form built on `next.forms.Form` with `Meta.abstract = True`.
- `Meta.repeatable` raises `TypeError` on a wizard. A visitor who wants to finish it again starts from the first step.
- `get_initial` and `on_valid` of a step form are never called. Prefill through `get_form_kwargs` of the wizard and write in `done`.
- A formset cannot be a step, `next.forms.E033`. Build it inside the form of the step.
- A `FileField` goes on the last step. Uploads of an earlier step are dropped, which `next.forms.W021` reports.
- Two steps with the same field name overwrite each other in `cleaned_data`, which `next.forms.W017` reports. Read each with `get_cleaned_data_for_step`, or name the field in `shared_fields`. In a zone the text of the focused field also moves on to the field of the same name in the next step, so wrap the fields in `<div data-next-key="{{ wizard.current_step }}">`.
- An unknown step in the URL shows the first step, not a 404.
- URL kwargs beside the step give each URL a draft of its own, so `/orders/1/edit/<step>/` and `/orders/2/edit/<step>/` do not mix. Two tabs on one URL share a draft. When a visitor has to fill two at a time, put an id into the route, `orders/new/[uuid:pass_id]/[step]`, and redirect the "New" link to a fresh one. A visitor keeps eight of them, the backend option `MAX_DRAFTS`, and one more drops the oldest.
- The cache backend keys a draft by the session key, which a login changes. A wizard that starts before the login loses its draft there, while the session backend carries it over.

## Verify

`manage.py check` reports a wizard without steps as `next.forms.E008`, a page without the `[step]` segment as `next.forms.E012`, and a step that is also an action as `next.forms.W005`.

`tests/test_note_wizard.py`:

```python
from notes.models import Note

def test_wizard_creates_one_note(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    steps = [("title", {"title": "Plan"}), ("body", {"body": "Text"}), ("confirm", {"confirm": "on"})]
    for step, data in steps:
        response = next_client.post_action("note_wizard", data, origin=f"/notes/new/{step}/")
        assert response.status_code == 302
    note = Note.objects.get(owner=admin_user)
    assert (note.title, note.body) == ("Plan", "Text")
    assert response["Location"] == f"/notes/{note.pk}/"
```

## Read more

- [Wizard](https://next-dj.readthedocs.io/en/stable/content/topics/forms/wizard.html), every hook and the object in the template
- [Wizard storage](https://next-dj.readthedocs.io/en/stable/content/topics/forms/wizard-backend.html)
- [Build a multi-step wizard](https://next-dj.readthedocs.io/en/stable/content/howto/build-a-multi-step-wizard.html)
- [Move from django-formtools](https://next-dj.readthedocs.io/en/stable/content/howto/move-from-django-formtools.html)
