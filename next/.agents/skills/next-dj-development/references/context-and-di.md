# Context and dependency injection

Read this file to pass data to a template, to read the URL or the query string, to share a value between callables, or to fix a parameter that is not filled.

## Contents

- [A searchable, paginated list](#a-searchable-paginated-list)
- [Which marker answers which need](#which-marker-answers-which-need)
- [Load a row from the URL](#load-a-row-from-the-url)
- [Share a value down the tree](#share-a-value-down-the-tree)
- [Which value wins](#which-value-wins)
- [Register a named dependency](#register-a-named-dependency)
- [Avoid N+1 queries](#avoid-n1-queries)
- [Where `async def` works](#where-async-def-works)
- [Gotchas](#gotchas) and [Verify](#verify)

## A searchable, paginated list

A callable decorated with `@context("key")` in `page.py` publishes its return value to the template and to every layout around the page. The framework fills its parameters by annotation, by default marker or by name. The example uses the `Note` model with `visible_to(scope)` and the `scope` dependency from the core pattern in [SKILL.md](../SKILL.md).

`notes/pages/notes/page.py`:

```python
from django.core.paginator import Page, Paginator
from notes.models import Note

from next import Depends, context
from next.urls import DQuery

@context("page_obj")
def page_obj(q: DQuery[str] = "", page: DQuery[int] = 1, scope=Depends("scope")) -> Page:
    notes = Note.objects.visible_to(scope).order_by("-created_at", "-pk")
    if q:
        notes = notes.filter(title__icontains=q)
    return Paginator(notes, 20).get_page(page)

@context("q")
def search_term(q: DQuery[str] = "") -> str:
    return q
```

`notes/pages/notes/template.djx`:

```jinja
<form method="get">
  <input type="search" name="q" value="{{ q }}">
  <button type="submit">Search</button>
</form>
<ul>
  {% for note in page_obj %}
    <li><a href="{% url 'next:page_notes_int_note' note=note.pk %}">{{ note.title }}</a></li>
  {% endfor %}
</ul>
{% if page_obj.has_next %}
  <a href="?q={{ q|urlencode }}&amp;page={{ page_obj.next_page_number }}">Older notes</a>
{% endif %}
```

An empty `?page=` reads as the default, a malformed one answers 400, and `get_page` clamps a number out of range. [partial-rendering.md](partial-rendering.md) updates such a list without a reload from the same callables. When a form on this page fails validation, the page is rendered from the POST, which has no query string, so every `DQuery` holds its default there.

## Which marker answers which need

| Need | Parameter | Import | When the value is absent |
| --- | --- | --- | --- |
| the request | `request: HttpRequest` | `django.http` | always present in a page |
| the row the URL addresses | `note: DObject[Note]` | `next.deps` | 404 |
| a child row of a loaded parent | `comment: DObject[Comment, "note"]` | `next.deps` | 404 |
| a URL segment of the same name | `year: int` | none | raises `UnansweredParameterError` |
| a URL segment of another name | `note_id: DUrl["id", int]` | `next.urls` | `None`, never the default |
| a query parameter | `page: DQuery[int] = 1` | `next.urls` | the default, else `None` |
| a repeated query parameter, or a single one with commas | `tag: DQuery[list[str]] = ()` | `next.urls` | the default, else `[]` |
| a value registered in `deps.py` | `scope=Depends("scope")` | `next` | raises `UnknownDependencyError` |
| a context key an ancestor publishes | `site_name: str` | none | raises `UnansweredParameterError` |
| a context key of another name | `name=Context("site_name")` | `next.pages` | `None`, or `Context("site_name", default="")` |
| the bound form in an `@action(..., form_class=...)` | `form: NoteForm` | none | always present there |

- An annotation marker (`DObject`, `DUrl`, `DQuery`) reads what the request carries. It stands after the colon, so the default stays free for a fallback.
- A default marker (`Depends`, `Context`) names a registered or published value. It stands after `=`, so the annotation stays free for the real type, as in `filters: Filters = Depends("filters")`.
- `DUrl` and `DQuery` read `str`, `int`, `bool`, `float`, `UUID`, `Decimal`, `date`, `datetime`, an `Enum` and a `Literal`. A value that does not parse answers 400 before the callable runs, so there is no `try` around `int()`. Another type reports `next.deps.E009`.
- The type sets no limit. Clamp a page size the client chooses, `min(size, 100)`.

## Load a row from the URL

`DObject[Note]` takes the primary key from the URL segment with the name of the parameter and loads the row through `visible_to(scope)` of the default manager. A hidden row and a missing row both answer 404, and callables that ask for the same row share one query.

`notes/pages/notes/[int:note]/page.py`:

```python
from notes.models import Note

from next import context
from next.deps import DObject

@context("note", inherit_context=True)
def note(note: DObject[Note]) -> Note:
    return note
```

- A page below, `[int:note]/comments/[int:comment]/`, loads `comment: DObject[Comment, "note"]`. `"note"` names both the published key and the foreign key of `Comment`, so a comment of another note answers 404. `Comment` needs a `visible_to(scope)` of its own.
- For a lookup by slug, filter the scoped queryset: `get_object_or_404(Note.objects.visible_to(scope), slug=slug)`.
- Put `select_related` and `defer` for the row into `get_queryset` of the default manager. `visible_to` answers one question, which rows the scope may see.

## Share a value down the tree

`inherit_context=True` publishes a key to every page below the directory and to the layouts around them. Without it only the declaring page gets the value.

`notes/pages/page.py`, added to the core pattern:

```python
from next import context

@context("site_name", inherit_context=True)
def site_name() -> str:
    return "Notes"
```

## Which value wins

- **Between ancestors** the outermost one wins, and the nearer inherited callable is not called. This holds for `guard=True` too, so give every guard step a key of its own. Page metadata folds the other way, the nearest wins.
- **Between an ancestor and the page** the page wins, in its layouts too. The pages below it still get the ancestor's value.
- **Within one page** the callables without `inherit_context` run in alphabetical order of their keys, not in the order of the file.
- **A sibling key** is therefore no safe parameter. `notes(query: str)` fails with `UnansweredParameterError`, because `notes` runs before `query`, and `check` does not see it. Let both read `q: DQuery[str]`, or put the shared value into a named dependency. The keys of ancestors and the `inherit_context=True` keys of the page are there earlier.
- **A context processor** runs last and overwrites both, so avoid the keys `request`, `user`, `messages` and `perms`.
- **For a parameter** a context key of its name beats a URL segment, and a URL segment beats a query parameter. This holds for `DUrl[T]` and `DQuery[T]` too. If an ancestor publishes `page`, then `page: DQuery[int]` receives that object, so do not publish a key named like a query parameter unless it holds the same value.

## Register a named dependency

Register a function in `deps.py` when several callables need the same derived value. The file is imported at startup, with no `AppConfig.ready()` code. The function takes injected parameters itself. It runs once for all page callables of a render, and again in each component that asks for it.

`notes/deps.py`:

```python
from django.contrib.auth.models import AbstractBaseUser, AnonymousUser
from django.http import HttpRequest
from notes.models import Note

from next import Depends
from next.deps import current_resolver

@current_resolver().dependency("scope")
def scope(request: HttpRequest) -> AbstractBaseUser | AnonymousUser:
    return request.user

@current_resolver().dependency("note_total")
def note_total(scope=Depends("scope")) -> int:
    return Note.objects.visible_to(scope).count()
```

The name `scope` is a contract: `DObject` and forms that load a row from the URL pass its value to `visible_to`. A multi-tenant project returns the tenant there instead of the user.

A context callable, a form hook or a component then takes `total: int = Depends("note_total")`. For a helper used in one file pass the function itself, `Depends(load_total)`. A new source, such as a header, needs a custom marker and provider, see [Dependency injection](https://next-dj.readthedocs.io/en/stable/content/topics/dependency-injection.html).

## Avoid N+1 queries

Load rows once in `page.py` with `select_related` or `prefetch_related`, and pass each row to its component as a prop. A deferred component that loads its own rows by key uses a loader, which gathers the keys awaited together into one query.

`notes/pages/notes/_components/author_badges/component.py`:

```python
import asyncio

from django.contrib.auth import get_user_model

from next import component
from next.deps import rows

component.defer(timeout="1s")

@component.context("authors")
async def authors(author_ids: list[int]) -> list:
    load = rows(get_user_model()).load
    return await asyncio.gather(*(load(pk) for pk in author_ids))
```

- Put a `loading.djx` beside its `component.djx`. Without one the place stays empty until the rows arrive, and `next.components.W001` reports it, see [boundaries.md](boundaries.md).
- Without `component.defer()` this component sends one query per key.
- `rows(Model)` fetches by primary key and applies no scope, so give it keys from a scoped queryset. A key without a row raises `MissingKeyError`.
- `Loader(batch)` from `next.deps` wraps your own function that takes the keys and returns a mapping by key, a plain `def` when it queries the ORM.

## Where `async def` works

It is awaited, under WSGI too, in a page `render`, `@context`, `@page.metadata`, `@component.context` and a named dependency. An `@action` handler, `on_valid`, `get_initial`, the other form hooks and a wizard `done` refuse it with `AsyncCallableError`. Use it for native async I/O such as an HTTP client, where independent callables of one page overlap.

## Gotchas

- A component gets no URL segments. `DObject` there reports `next.deps.E004` and `DUrl` reads `None`, so pass the value as a prop.
- `render()` of a page gets no context keys, because it runs before the `@context` callables.
- `Context("typo")` injects `None` silently, while a plain parameter with an unknown name raises. Prefer the plain name.
- `from __future__ import annotations` together with a type imported under `TYPE_CHECKING` leaves every marker of the callable a string that no provider reads. A `DQuery` then serves its default without an error or a check. Import the types at module level.
- `@context` binds to the file that declares the function. Decorating an imported helper publishes nothing and reports `next.pages.E015`, so call it from a function in `page.py`.
- A permission check or `get_object_or_404` in a context body does not run for every form post and zone request. Declare the callable with `guard=True` when it has to, see [access-and-security.md](access-and-security.md). A `DObject` row is checked on every entry already.
- `serialize=True` sends the value to the browser and refuses a queryset or a model instance, see [assets-and-javascript.md](assets-and-javascript.md).
- Each component instance resolves dependencies apart from the page, so an expensive `Depends` runs again in each. Pass the value as a prop.

## Verify

`uv run python manage.py check` reads the annotations without a query. `next.deps.E008` names a parameter nothing fills, `next.deps.E001` a model without `visible_to`, `next.deps.E005` a missing `scope`, and `next.deps.W001` a `DObject` whose name matches no URL segment.

```python
from notes.models import Note

def test_note_of_another_user_is_404(next_client, admin_user, django_user_model) -> None:
    other = django_user_model.objects.create_user("other")
    note = Note.objects.create(owner=other, title="Private")
    next_client.force_login(admin_user)
    assert next_client.get(f"/notes/{note.pk}/").status_code == 404
    assert next_client.get("/notes/?page=abc").status_code == 400
```

## Read more

- [Context](https://next-dj.readthedocs.io/en/stable/content/topics/context.html), inheritance and what a zone render runs
- [Read query parameters](https://next-dj.readthedocs.io/en/stable/content/howto/read-query-parameters.html)
- [Batch lookups with a loader](https://next-dj.readthedocs.io/en/stable/content/howto/batch-lookups-with-a-loader.html)
- [Scope requests per tenant](https://next-dj.readthedocs.io/en/stable/content/howto/scope-requests-per-tenant.html)
