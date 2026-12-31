---
name: next-dj-development
description: Use for any work in a Django project that uses next.dj, the full-stack framework on top of Django. Signs of it are "next" in INSTALLED_APPS, a NEXT_FRAMEWORK setting, include("next.urls"), .djx templates, or page.py, layout.djx and component.djx files. Also use it when a user wants to install next.dj or move a Django project to it. Not for Next.js, React, or a Django project without next.dj. Official guide that covers project structure and code standards, file-based routes, layouts, components, dependency injection, forms and actions, wizards, partial rendering, loading and error states, realtime, access rules, SEO metadata, testing and deployment.
license: MIT
---

# Developing with next.dj

next.dj is Django with a file-based page layer on top. Models, the ORM, migrations, auth, admin, middleware and settings are the Django you know. What changes is delivery: a directory is a URL, a `page.py` replaces the view, and a form class is its own POST endpoint.

It is not Next.js, although the import name is `next` and the directory syntax looks similar. Pages are Python modules with Django templates rendered on the server. There is no React, JSX, `app/` directory, `"use client"`, server action or hydration, so do not carry those patterns over.

This skill ships inside the installed package and matches its version. When it disagrees with what you remember, follow the skill. When a name is missing here, read the source instead of guessing: `uv run python -c "import next; print(next.__path__[0])"` prints its location.

## Workflow

1. **Look at the project first.** In an empty folder start with [project-setup.md](references/project-setup.md). Otherwise run `uv run python manage.py routes` to list the pages with their URL names, files and access. Read the nearest `page.py`, `layout.djx`, `forms.py`, `deps.py` and `models.py`, and follow the sound conventions you find. Use the runner of the project if it is not `uv`.
2. **Read the reference for the task** from the next section before you write code. The API is small but specific, and a plausible guess is usually wrong.
3. **Build one vertical slice**: model or service, then `page.py`, then the template, then a test. Make it work without JavaScript first. Then add in-place updates and loading states on top.
4. **Verify, fix, repeat** until `check` is clean, `routes` lists the new page and the tests pass:

   ```bash
   uv run python manage.py check --fail-level WARNING
   uv run python manage.py routes
   uv run pytest
   ```

   `check` imports every page and component, compiles every page with its layouts and prints the fix with each code. It does not compile the templates of components, nor `loading.djx` and `error.djx`, so a test has to render each of them. If the instructions of the project leave running tests to the user, write the tests and hand back the command. An in-place update, a modal or a script also needs a look in a real browser. Without one, request the zone in a test and tell the user what nobody has seen yet.

## References

Most tasks need one file. A feature with a form usually needs `forms.md` and `access-and-security.md`.

| Read | When you |
| --- | --- |
| [project-setup.md](references/project-setup.md) | install next.dj or move an existing Django project to it |
| [architecture.md](references/architecture.md) | start an app, plan a feature over several files, decide where logic belongs, add a background job, refactor, or review structure |
| [pages-and-routing.md](references/pages-and-routing.md) | add or move a page, a layout, a URL parameter or a route group, reverse a URL, return a file, JSON or a redirect, customize 404 and 500, translate the site, set caching |
| [context-and-di.md](references/context-and-di.md) | pass data to a template, read the URL, search, filter or paginate a list, write a dependency, fix a parameter that is not filled, avoid N+1 |
| [components.md](references/components.md) | build or call a component, use props and slots, share a UI kit |
| [assets-and-javascript.md](references/assets-and-javascript.md) | add CSS or JavaScript, pass data to a script, mount a React or Vue island, set up CSP |
| [forms.md](references/forms.md) | handle any POST: create, edit, delete, a button, formsets, file uploads, success messages |
| [form-wizard.md](references/form-wizard.md) | split one form over several steps |
| [partial-rendering.md](references/partial-rendering.md) | update part of a page without a reload: live search, inline edit, modal, infinite list, polling |
| [boundaries.md](references/boundaries.md) | show a loading state for a slow block or contain its failure |
| [realtime.md](references/realtime.md) | push updates to open pages over SSE or WebSocket, show presence |
| [access-and-security.md](references/access-and-security.md) | require login, build login and logout, check permissions, isolate tenants, or review a change for security |
| [seo-and-metadata.md](references/seo-and-metadata.md) | set titles, canonical and social tags, sitemap, robots, analytics scripts with consent |
| [testing.md](references/testing.md) | write or fix a test |
| [production.md](references/production.md) | deploy, choose a server, tune settings, replace a framework default |
| [troubleshooting.md](references/troubleshooting.md) | see an error, a check code, a 400, 403 or 409, or a page that does not appear |

The full documentation is at https://next-dj.readthedocs.io/en/stable/.

## Quality bar

Build a modular monolith a stranger can navigate: each app owns one subject area, the domain is plain Django, and pages stay thin. [architecture.md](references/architecture.md) has the full standards and the anti-patterns.

- **One home per decision.** A question about one row is a model method, a read of many rows is a `QuerySet` method, a write that locks or spans models is a function `f(scope, *, ...)` in `services.py`. A page, the admin and a command call the same function.
- **Reuse first.** Search the project, then next.dj, then Django, before you write something new. Extract shared code on its second use with the same meaning, not earlier.
- **Thin delivery.** `page.py` and `on_valid` read as a list of calls. A business condition there belongs one layer down.
- **No workarounds.** Fix the cause where it is decided. If a task seems to need a hack, name the clean design and ask, instead of adding the hack in silence.
- **Nothing ahead of need.** Create a file when it gets its first content, and a parameter or abstraction when it has a use. A small site is one app with `pages/` and `models.py`, and that is a finished structure.
- **Clean changes.** Update every caller of a renamed thing, keep no alias, and delete what the change made dead.

## Rules that prevent the common mistakes

**Access**

- Read rows through `visible_to(scope)` or `DObject`, never by the bare id from the URL, because every part of a request is client input.
- A form that one page renders lives in its `page.py` and answers to the access rule of that page. A form that several pages render lives in `forms.py` and answers 403 to every POST until its `Meta` states `login_required`, `permission_required` or `public = True`.
- `page.login_required(inherit=True)` covers the pages below in the same `pages/` tree. Without `inherit=True` it covers one page. Another app declares its own rule.
- A `@context(..., guard=True)` step refuses by raising `Http404` or `PermissionDenied`. Returning `False` admits everyone.
- Signing out is a POST, and a link to `/accounts/logout/` answers 405. Render a button with `{% form "sign_out_form" %}` and the `SignOutForm` of [access-and-security.md](references/access-and-security.md).

**Python modules**

- Do not add `from __future__ import annotations` to `page.py`, `component.py`, `forms.py` or `deps.py`, and do not hide the type of an injected parameter under `TYPE_CHECKING`. The framework reads annotations at runtime.
- Always pass a key, `@context("notes")`, and give the decorated function a public name.
- An annotation marker reads the request, as in `note_id: DUrl["id", int]` or `page: DQuery[int] = 1`. A default marker reads a registered value, as in `scope=Depends("scope")`.
- An `@action` handler and form hooks are synchronous. An `async def` there is refused.
- An overridden `on_valid` returns a response. Returning `None` renders the page again, which looks like a form that did nothing.

**Templates**

- The next.dj tags need no `{% load %}`. Other libraries, such as `i18n`, are loaded as in Django.
- A layout holds exactly one `{% template %}`. `{% metadata %}`, `{% collect_styles %}` and `{% collect_scripts %}` stand once, in the layout that writes the document.
- `component`, `slot` and `set_slot` have a block form that opens with `#` and closes with `/`, as in `{% #component "card" %}…{% /component %}`. `form`, `zone`, `more` and `has_perm` have no `#` and close with `endform`, `endzone`, `endmore` and `endhas_perm`.
- `{% component "card" title=note.title %}` passes a value and `title="note.title"` passes text.
- A `ModelForm` needs no `key=` to keep a typed text with its record. A form in a loop takes `key=note.pk`, and so does a plain `Form` or a wizard that shows one record, or a text typed for one record can land in the form of the next. A name the context does not hold renders an empty key with no error.
- `_components/` lives inside `pages/`. A folder beside `pages/` is found only when `COMPONENT_BACKENDS` lists it.

**Browser code**

- Register page scripts with `Next.partial.onMount(selector, callback)`, not on `DOMContentLoaded`. The client router swaps pages without a new document, so a load handler misses every page after the first.
- A live filter, an inline edit, a modal and an infinite list need a `{% zone %}`, a named part of the page that the server renders alone, and `data-next-*` attributes. They need no custom JavaScript and no JSON API.

**Shell**

- Quote bracket directories: `mkdir -p "notes/pages/notes/[int:note]"`. The URL name includes the converter, `next:page_notes_int_note`, and `manage.py routes` prints it.

## Where code goes

The full set of files. Most apps have a few of them.

```text
notes/                      one Django app
  models.py                 fields, QuerySet methods, visible_to(scope)
  services.py               writes that lock or span several models
  tasks.py                  mail and other outside calls that a service enqueues
  deps.py                   named dependencies such as "scope"
  forms.py                  forms that several pages render
  permissions.py            object permission predicates
  realtime.py               handlers of client events
  signals.py                signals the app declares, or receivers of other apps' signals
  pages/                    the page root, every directory is a URL segment
    layout.djx              wraps every page below it
    page.py                 /            access, context, forms of this page
    template.djx                         the markup of the page
    _components/            components visible to this tree
      note_card/
        component.djx       markup
        component.py        optional context
        component.css       collected automatically
        component.mjs       collected automatically
    notes/
      [int:note]/
        page.py             /notes/<int:note>/
        template.djx
```

`deps.py`, `permissions.py`, `forms.py`, `realtime.py` and `signals.py` are imported at startup, so `AppConfig.ready()` does not import them. A page tree holds delivery files only. `page.py` is loaded by path and has no package, so helpers live at the app root and are imported absolutely, as in `from notes.services import archive_note`.

## The core pattern

A signed-in user lists and creates their own notes. Copy this shape for a new feature and replace every name with one of your domain, the `notes` segment of the URL included.

`notes/models.py`:

```python
from typing import Self

from django.conf import settings
from django.db import models

class NoteQuerySet(models.QuerySet):
    def visible_to(self, scope) -> Self:
        if not scope.is_authenticated:
            return self.none()
        return self.filter(owner=scope)

class Note(models.Model):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    title = models.CharField(max_length=120)
    body = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = NoteQuerySet.as_manager()

    class Meta:
        ordering = ("-created_at",)
```

`notes/deps.py`:

```python
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.http import HttpRequest

from next.deps import current_resolver

@current_resolver().dependency("scope")
def scope(request: HttpRequest) -> AbstractBaseUser | AnonymousUser:
    return request.user
```

`notes/pages/page.py`:

```python
from notes.models import Note

from next import Depends, context, page
from next.forms import ModelForm
from next.pages import MetadataDict

page.login_required(inherit=True)

metadata: MetadataDict = {
    "title": "Notes",
    "viewport": "width=device-width, initial-scale=1",
}

class CreateNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ("title", "body")

    @classmethod
    def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
        return {"instance": Note(owner=scope)}

@context("notes")
def notes(scope=Depends("scope")) -> list[Note]:
    return list(Note.objects.visible_to(scope))
```

`notes/pages/layout.djx`:

```jinja
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    {% metadata %}
    {% collect_styles %}
  </head>
  <body>
    <main>{% template %}</main>
    {% collect_scripts %}
  </body>
</html>
```

`notes/pages/template.djx`:

```jinja
{% form "create_note_form" %}
  {{ form.as_div }}
  <button type="submit">Create</button>
{% endform %}

<ul>
  {% for note in notes %}
    <li><a href="{% url 'next:page_notes_int_note' note=note.pk %}">{{ note.title }}</a></li>
  {% endfor %}
</ul>
```

`notes/pages/notes/[int:note]/page.py`:

```python
from notes.models import Note

from next import context, page
from next.deps import DObject
from next.pages import MetadataDict

@context("note")
def note(note: DObject[Note]) -> Note:
    return note

@page.metadata
def note_metadata(note: Note) -> MetadataDict:
    return {"title": note.title}
```

`notes/pages/notes/[int:note]/template.djx`:

```jinja
<article>
  <h1>{{ note.title }}</h1>
  {{ note.body|linebreaks }}
</article>
```

`tests/test_notes.py`:

```python
from notes.models import Note

def test_create_note(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    response = next_client.post_action("create_note_form", {"title": "First"}, origin="/")
    assert response.status_code == 302
    assert Note.objects.filter(owner=admin_user, title="First").exists()

def test_note_of_another_user_is_hidden(next_client, admin_user, django_user_model) -> None:
    note = Note.objects.create(owner=admin_user, title="Private")
    next_client.force_login(django_user_model.objects.create_user("other"))
    assert next_client.get(f"/notes/{note.pk}/").status_code == 404
```

`next_client` comes from the pytest plugin of next.dj, which needs the `testing` extra and two lines in `pytest.ini`, see [testing.md](references/testing.md).

How the pieces connect:

- `CreateNoteForm` registers itself as the action `create_note_form`. The tag builds the form, the POST URL, the CSRF token and the origin, a hidden field that names the page the form was posted from. There is no view and no URL entry.
- The default `on_valid` saves and redirects back to the page that rendered the form. A failed validation renders that page again with the bound `form`.
- The names `visible_to` and `scope` are fixed, because the framework looks them up. `DObject[Note]` loads the row whose primary key is in the `note` URL segment through `Note.objects.visible_to(scope)`, and answers 404 for a missing row and for a row of someone else.
- `metadata` reaches every page below, and a page replaces the title with its own `metadata`. `{% metadata %}` renders the result, so the layout has no `<title>`.

## Before you finish

- Each new page and action appears in `manage.py permissions` with the access you intended.
- A test proves that another user cannot reach a row they do not own.
- A test requests every zone and modal the feature adds and expects 200.
- A filter on the same field stands in one place, a `QuerySet` method such as `active()`, and not in each page and form.
- Each new page sets its own title in `metadata`.
- The feature works with JavaScript off, or the user agreed that it does not have to.
