# Forms and actions

Read this file before you handle any POST: create, edit, delete, a button that changes data, a formset or a file upload.

A form class is its own endpoint. Subclassing `next.forms.Form` or `next.forms.ModelForm` registers an action, so there is no view, no URL entry and no `{% csrf_token %}`. Fields, widgets, `clean()` and validators are plain Django. `next.forms` re-exports the fields and the widgets, and validators come from `django.core.validators`.

## Contents

- [A complete edit page](#a-complete-edit-page)
- [Where to declare a form](#where-to-declare-a-form)
- [A button without fields](#a-button-without-fields)
- [Act on one row of a list](#act-on-one-row-of-a-list)
- [Meta keys](#meta-keys)
- [Hooks and return values](#hooks-and-return-values)
- [The form tag and field components](#the-form-tag-and-field-components)
- [Formsets](#formsets)
- [File uploads](#file-uploads)
- [Gotchas](#gotchas)
- [Verify](#verify)

## A complete edit page

`notes/pages/notes/[int:note]/edit/page.py`:

```python
from django.http import HttpRequest, HttpResponseRedirect
from notes.models import Note

from next import page
from next.forms import ModelForm
from next.urls import page_reverse

page.login_required()

class EditNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ["title", "body"]
        instance_from_url = {"note": "pk"}

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        note = self.save()
        return HttpResponseRedirect(page_reverse("notes/[int:note]", note=note.pk))
```

`notes/pages/notes/[int:note]/edit/template.djx`:

```jinja
{% form "edit_note_form" %}
  {{ form.as_div }}
  <button type="submit">Save</button>
{% endform %}
```

- The action name is the class name in snake case, `EditNoteForm` becomes `edit_note_form`. Renaming the class renames the action.
- `instance_from_url` maps the URL kwarg `note` to the lookup `pk` and loads the row through `Note.objects.visible_to(scope)` on the GET and on the POST. A row outside the scope is a 404. A plain string, `instance_from_url = "slug"`, serves a kwarg and a field of the same name.
- A failed validation renders the same page again with the bound `form` and status 200, so there is no invalid branch to write.
- Without `on_valid` a `ModelForm` saves and follows `Meta.success_url`, or returns to the page that rendered the form. On an edit page that is the edit page itself, which is why this example redirects.
- A create form has no `instance_from_url`. It returns `{"instance": Note(owner=scope)}` from `get_form_kwargs`, as the core pattern in [SKILL.md](../SKILL.md) shows, so the default `on_valid` saves a row that has its owner. Create and edit are separate classes.

## Where to declare a form

| Declared in | Name is visible | Who may post by default |
| --- | --- | --- |
| `page.py` | on that page only, so two pages may each have a `NoteForm` | whoever the page admits |
| `component.py` | in that component only | whoever the page of its directory and the component admit |
| `forms.py` of an app | everywhere | nobody, every POST answers 403 until `Meta` states access |

Put a form that one page renders in its `page.py`, and a form that several pages render in `forms.py`. The second kind needs `login_required`, `permission_required` or `public = True` in its `Meta`, because the POST goes to `/_next/form/<uid>/` and the login of a page does not extend to it. When you move a form to `forms.py`, delete the class in `page.py`, because on that page the copy there wins over the shared form of the same name. See [access-and-security.md](access-and-security.md).

## A button without fields

Use `@action` for a POST that takes no input and cannot be refused for a business reason. When the service behind the button may raise `ValidationError`, use a `Form` without fields and call the service in `on_valid`, because an action without a form answers that error with a 500. The handler receives URL kwargs and dependencies like any injected callable, and `{% form "duplicate_note" %}<button type="submit">Duplicate</button>{% endform %}` renders it.

`notes/pages/notes/[int:note]/page.py`, the action beside the context callables of the page:

```python
from django.http import HttpRequest, HttpResponseRedirect
from notes.models import Note

from next import action
from next.deps import DObject
from next.urls import page_reverse

@action("duplicate_note")
def duplicate_note(request: HttpRequest, note: DObject[Note]) -> HttpResponseRedirect:
    copy = Note.objects.create(owner=request.user, title=note.title, body=note.body)
    return HttpResponseRedirect(page_reverse("notes/[int:note]", note=copy.pk))
```

`login_required`, `permission_required`, `public` and `atomic` are keywords of `@action`. Outside the page tree it needs an access keyword, as a form needs its `Meta`.

## Act on one row of a list

On a list page the URL names no row, so the row is a field with a scoped queryset. Reading `request.POST["note"]` in a handler would skip the scope.

`notes/pages/page.py`, added to a page that publishes `notes`:

```python
from django.http import HttpRequest, HttpResponseRedirect
from notes.models import Note

from next import Depends, page
from next.forms import Form, HiddenInput, ModelChoiceField, redirect_back

page.login_required(inherit=True)

class DeleteNoteForm(Form):
    note = ModelChoiceField(queryset=Note.objects.none(), widget=HiddenInput)

    def __init__(self, *args, scope, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fields["note"].queryset = Note.objects.visible_to(scope)

    @classmethod
    def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
        return {"scope": scope}

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        self.cleaned_data["note"].delete()
        return redirect_back(request)
```

`notes/pages/template.djx`:

```jinja
{% for note in notes %}
  {% form "delete_note_form" key=note.pk %}
    <input type="hidden" name="note" value="{{ note.pk }}">
    <button type="submit">Delete {{ note.title }}</button>
  {% endform %}
{% endfor %}
```

`key` tells the repeated forms apart in the browser. `redirect_back` returns to the page of the form with its query string, so filters survive. A refused submission renders the page with status 200, and this template prints no error, so add `{{ form.errors }}` inside the block when the visitor should see why.

## Meta keys

These join the `Meta` keys of Django.

| Key | Effect |
| --- | --- |
| `login_required`, `permission_required`, `public` | who may post |
| `instance_from_url` | the URL kwarg that loads the row, a name or `{"kwarg": "field"}` |
| `success_url` | redirect of the default `on_valid`, as `page_reverse_lazy("notes")` from `next.urls` |
| `success_message` | flash message such as `"Note %(title)s saved."` over `cleaned_data`, needs `django.contrib.messages` |
| `abstract` | `True` keeps a base class from registering an action, never inherited |
| `atomic` | `False` for a handler whose response needs the answer of an outside call, such as a payment, so no transaction stays open meanwhile. Mail goes to a task, see [architecture.md](architecture.md) |
| `scope` | `"page"` or `"shared"`, overrides the choice the file makes, unrelated to the `scope` dependency |
| `transport` | `"any"` lets the action travel over an open WebSocket, see [realtime.md](realtime.md) |
| `requires_runtime` | accepts that a form on a CDN-cached page posts only with JavaScript |

A subclass with its own `Meta` keeps the access keys of its base. It loses every other key, as in Django, unless it writes `class Meta(Base.Meta)`.

`success_message` shows up only where a template prints the messages. Put this above `{% template %}` in the root layout, and any `messages.success(request, ...)` appears there too:

```jinja
{% for message in messages %}<p role="status" class="{{ message.tags }}">{{ message }}</p>{% endfor %}
```

## Hooks and return values

Every hook is a plain `def` and takes any parameter the resolver can fill: `request`, a URL kwarg by name, `DObject`, `DUrl`, `Depends`.

- `get_initial`, a classmethod, returns a dict of initial values.
- `get_form_kwargs`, a classmethod, returns constructor arguments and replaces `get_initial`. Start from `{**super().get_form_kwargs(request), ...}` to keep both. `data` and `files` are passed for you.
- `on_valid` runs once the form is valid.
- `on_invalid` may answer a failed submission itself, and `None` keeps the page render.
- `check_permissions` and `has_object_permission` decide access per request, see [access-and-security.md](access-and-security.md).

`on_valid` and an `@action` handler return one of these:

| Return | Answer |
| --- | --- |
| an `HttpResponse` | sent as it is |
| `Patches(request)…response()` | an in-place update, see [partial-rendering.md](partial-rendering.md) |
| a model instance with `get_absolute_url()` | a redirect to it |
| a `str` | the response body, not a redirect target |
| `None` | the page again with a fresh form, or 204 from an `@action` without a form |

To refuse a form that validated, raise `ValidationError({"title": "Taken."})` from `on_valid`. The transaction of the action rolls back, the message lands on the field, and the page renders with the input kept. A service called from `on_valid` can raise it too.

## The form tag and field components

`{% form "name" %}` writes `action`, `method`, the CSRF field, the origin field and `enctype` for uploads, and publishes `form` in its body. HTML attributes go in as `class="stack"`. The arguments `validate`, `trigger`, `debounce`, `zone` and `key` are not HTML attributes and turn on in-place behaviour, see [partial-rendering.md](partial-rendering.md).

A component widget renders a field through a component, so the markup of an input lives in one place. Pick the class by the field, because it decides how the posted value is read:

| Field | Widget from `next.forms` | State for the component |
| --- | --- | --- |
| one text value | `ComponentWidget` | `value` as text |
| one choice | `ComponentSelect` for one control, `ComponentRadioSelect` for one input per option | `options`, `value` as text |
| several choices | `ComponentSelectMultiple`, `ComponentCheckboxSelectMultiple` | `options`, `value` as a list |
| `BooleanField` | `ComponentCheckboxInput` | `value` as `True` or `False` |
| `FileField` | `ComponentFileInput` | `value` as the stored file |

`next.forms.W003` reports a class that reads the posted value in the wrong way. It accepts a plain `ComponentWidget` on a choice field, although that component gets no `options`. A password keeps `PasswordInput` of Django, because a component would write the typed password back into the HTML after a failed validation. A `MultiValueField` keeps its Django widget too.

`notes/pages/settings/page.py`:

```python
from next.forms import (
    BooleanField,
    CharField,
    ChoiceField,
    ComponentCheckboxInput,
    ComponentRadioSelect,
    ComponentWidget,
    Form,
)

class SettingsForm(Form):
    signature = CharField(widget=ComponentWidget("input", type="search"))
    digest = ChoiceField(
        choices=[("daily", "Every day"), ("weekly", "Every week")],
        widget=ComponentRadioSelect("options"),
    )
    mail = BooleanField(required=False, widget=ComponentCheckboxInput("switch"))
```

`notes/pages/settings/template.djx`:

```jinja
{% form "settings_form" %}
  {{ form.as_div }}
  <button type="submit">Save</button>
{% endform %}
```

`notes/pages/_components/input/component.djx`:

```jinja
<input
  name="{{ name }}"
  type="{{ type|default:'text' }}"
  {% if id %}id="{{ id }}"{% endif %}
  {% if value is not None %}value="{{ value }}"{% endif %}
  {% if required %}required{% endif %}
  {% if errors %}aria-invalid="true"{% endif %}
>
```

`notes/pages/_components/options/component.djx`, for a radio group and for a group of checkboxes:

```jinja
{% for option in options %}
  <label><input type="{{ option.type }}" name="{{ name }}" value="{{ option.value }}"{{ option.attrs_html }}> {{ option.label }}</label>
{% endfor %}
```

`notes/pages/_components/switch/component.djx`:

```jinja
<input type="checkbox" role="switch" name="{{ name }}"
  {% if id %}id="{{ id }}"{% endif %}
  {% if value %}checked{% endif %}
  {% if errors %}aria-invalid="true"{% endif %}
>
```

- A `ModelForm` attaches a widget in `Meta`, as in `widgets = {"title": ComponentWidget("input")}`. Each extra keyword becomes a variable of the component.
- `option.attrs_html` already holds `id`, `checked` or `selected`, and `disabled`, so do not write them by hand as well. A `<select>` loops over the same `options`, or over `options.groups` for `<optgroup>`.
- The switch prints no `value` attribute. A ticked box with `value="False"` posts that text and is stored as unticked.
- `form.as_div` puts a radio or checkbox group into a `<fieldset>` with a `<legend>`. A template that draws the field itself does the same, with `{{ form.digest.legend_tag }}`.

## Formsets

Let a form own the formset. The form stays the action, validates the rows in `clean` and saves them in `on_valid`.

`notes/pages/notes/bulk/page.py`:

```python
from django.forms import modelformset_factory
from django.http import HttpRequest, HttpResponseRedirect
from notes.models import Note

from next import Depends
from next.forms import Form, ValidationError, redirect_back

NoteFormSet = modelformset_factory(
    Note, fields=["title", "body"], extra=0, can_delete=True, edit_only=True
)

class BulkNoteForm(Form):
    def __init__(self, *args, queryset, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        data = self.data if self.is_bound else None
        self.rows = NoteFormSet(data, queryset=queryset, prefix="rows")

    @classmethod
    def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
        return {"queryset": Note.objects.visible_to(scope)}

    def clean(self) -> dict:
        if not self.rows.is_valid():
            raise ValidationError("Fix the rows below.")
        return super().clean()

    def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
        self.rows.save()
        return redirect_back(request)
```

`notes/pages/notes/bulk/template.djx`:

```jinja
{% form "bulk_note_form" %}
  {{ form.non_field_errors }}
  {{ form.rows.management_form }}
  {{ form.rows.non_form_errors }}
  {% for row in form.rows %}
    <fieldset>{{ row.as_div }}</fieldset>
  {% endfor %}
  <button type="submit">Save all</button>
{% endform %}
```

`extra=0` only renders no empty row. `edit_only=True` is what ignores a new row that a crafted POST adds. For a file field in a row, write `enctype="multipart/form-data"` on the tag and pass `self.files` to the formset, because the tag looks at the fields of the form itself.

A parent row with its children has the same shape: a `ModelForm` that builds an `inlineformset_factory` class with `instance=self.instance` and saves both in `on_valid`.

## File uploads

Declare the file field and render it. The tag sets the multipart encoding and the dispatcher passes `request.FILES`. This form attaches a file to the note of the URL, for a model `Attachment` with a `note` foreign key and a `file` field.

`notes/pages/notes/[int:note]/attach/page.py`:

```python
from django.core.files.uploadedfile import UploadedFile
from django.core.validators import FileExtensionValidator
from notes.models import Attachment, Note

from next.deps import DObject
from next.forms import ModelForm, ValidationError

class AttachForm(ModelForm):
    class Meta:
        model = Attachment
        fields = ["file"]

    @classmethod
    def get_form_kwargs(cls, note: DObject[Note]) -> dict:
        return {"instance": Attachment(note=note)}

    def clean_file(self) -> UploadedFile:
        uploaded = self.cleaned_data["file"]
        FileExtensionValidator(["pdf", "png", "jpg"])(uploaded)
        if uploaded.size > 5 * 1024 * 1024:
            raise ValidationError("The file is larger than 5 MB.")
        return uploaded
```

next.dj adds no size limit and no content check, and the client writes `content_type`. Generate the stored name in a callable `upload_to`.

## Gotchas

- `{% form edit_note_form %}` without quotes looks up a variable and raises `FormActionNotFoundError`.
- A custom `on_valid` replaces the default. Without `self.save()` nothing is stored, and without a `return` the page renders again as if nothing happened.
- `Meta.success_url` is read by the default `on_valid` alone. A custom `on_valid`, an `@action` handler and a wizard ignore it.
- `request.GET` is empty in a handler, because the POST goes to the action URL. Send what you need as a field.
- A base class for your own forms needs `Meta.abstract = True`, or the base is a live POST endpoint.
- A formset row and a wizard step are not actions, so build them from `django.forms`. `modelformset_factory` over a `next.forms` class in a `page.py` registers an extra action that saves a single row.
- `@action` on a class registers nothing, `next.forms.E011`. `@action(form_class=EditNoteForm)` raises `TypeError` for a class that registered itself, so write `on_valid` instead. A ready-made `django.forms` class goes in through a factory that returns the class with its constructor arguments, as the login page of [access-and-security.md](access-and-security.md) does. A formset class does not go in this way, because valid data answers 500. Let a form own it, as above.
- `{% csrf_token %}` in a page or a layout renders nothing until `django.template.context_processors.csrf` stands in `OPTIONS["context_processors"]`, and a hand-written POST form then answers 403. `{% form %}` writes its own token and needs no processor.
- The client runtime drops a second click while a submission runs and marks the form and the button with `data-next-pending`. Style that attribute instead of disabling the button from a script.

## Verify

`manage.py check` reports an unknown name in `{% form %}` as `next.forms.E027`, a form outside the page trees that states no access as `next.forms.W019`, one inside a tree that no rule covers as `next.forms.W018` once the project declares access anywhere, and an `instance_from_url` without `visible_to` or `scope` as `next.forms.E026`.

`tests/test_note_forms.py`:

```python
from notes.models import Note

def test_edit_is_scoped(next_client, django_user_model) -> None:
    owner = django_user_model.objects.create_user("owner")
    note = Note.objects.create(owner=owner, title="Mine")
    origin = f"/notes/{note.pk}/edit/"
    next_client.force_login(owner)
    assert next_client.post_action("edit_note_form", {"title": ""}, origin=origin).status_code == 200
    assert next_client.post_action("edit_note_form", {"title": "New"}, origin=origin).status_code == 302
    next_client.force_login(django_user_model.objects.create_user("stranger"))
    assert next_client.post_action("edit_note_form", {"title": "Taken"}, origin=origin).status_code == 404
    note.refresh_from_db()
    assert note.title == "New"
```

## Read more

- [Actions](https://next-dj.readthedocs.io/en/stable/content/topics/forms/actions.html), form factories, idempotency and every hook
- [Use a ModelForm for CRUD](https://next-dj.readthedocs.io/en/stable/content/howto/use-modelform-for-crud.html)
- [Field components](https://next-dj.readthedocs.io/en/stable/content/topics/forms/field-components.html)
- [File upload security](https://next-dj.readthedocs.io/en/stable/content/security/file-uploads.html)
