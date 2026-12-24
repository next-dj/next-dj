# Architecture and code standards

Read this file before you start an app, add a feature that spans several files, split or refactor code, or review a change for structure.

The target is a modular monolith: one Django project and one database, where each app owns a subject area, the domain is plain Django code, and pages are a thin delivery layer. Size the structure to the project. A small site is one app with `pages/`, plus `models.py` once it stores something, and that is a finished structure.

## Contents

- [Layers](#layers)
- [One operation, one service](#one-operation-one-service)
- [Work outside the request](#work-outside-the-request)
- [Borders between apps](#borders-between-apps)
- [Reuse before you write](#reuse-before-you-write)
- [Code standards](#code-standards)
- [Anti-patterns](#anti-patterns)
- [Change existing code](#change-existing-code)
- [Review checklist](#review-checklist)

## Layers

Dependencies point down. A lower row never imports or mentions a higher one. Create a file when it gets its first content.

| Layer | Files | Holds | Keeps out |
| --- | --- | --- | --- |
| Delivery | `pages/`, `_components/`, `admin.py`, commands | markup, `@context`, access of the page | rules, writes, filters repeated elsewhere |
| Input | a form in `page.py`, or in `forms.py` when several pages render it, `realtime.py` | validation, `Meta` guards, a call into the service | the rule itself, multi-model writes |
| Request to value | `deps.py` | `scope` and other named dependencies | rules and writes |
| Reactions | receivers in `signals.py` | a receiver that calls one service | the logic itself |
| Operations | `services.py` | functions that lock, write several models or have an outside effect | `request`, responses, markup |
| Outside calls | `tasks.py` | mail, HTTP and long work that a service enqueues | rules, calls back into a service |
| Rules | `permissions.py`, `models.py`, signals the app declares | predicates, constraints, `QuerySet` methods, methods of one row | requests, internals of other apps |

`signals.py` serves an app that only declares signals or only listens. An app that does both keeps its receivers in `receivers.py` and imports that module in `AppConfig.ready()`, because a service imports the declared signal and a receiver imports the service, which is a circle within one file.

An operation that runs on a schedule is delivery too, a management command that calls the service.

Pick the lowest file that can hold the logic:

- A question about one row, or a change of its fields without saving, is a model method.
- A read of many rows is a `QuerySet` method.
- A write is a service when it needs a lock, touches a second model, has an outside effect or has a second caller. A create or an edit of one model needs none, because the default `on_valid` of a `ModelForm` saves it.
- Shaping data for one template is a `@context` callable.

## One operation, one service

A page, the admin and a command deliver the same operation, so it lives in one function and each of them calls it. The example assumes `archived_at = models.DateTimeField(null=True, blank=True)` on `Note` and an `Activity` model.

`notes/services.py`:

```python
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.utils import timezone
from notes.models import Activity, Note

def archive_note(scope: AbstractBaseUser, *, note_id: int) -> Note:
    with transaction.atomic():
        note = Note.objects.visible_to(scope).select_for_update().get(pk=note_id)
        if note.archived_at is None:
            note.archived_at = timezone.now()
            note.save(update_fields=["archived_at"])
            Activity.objects.create(note=note, verb="archived")
    return note
```

`notes/pages/notes/[int:note]/page.py`, added to the page of the note:

```python
from django.http import HttpResponseRedirect
from notes.models import Note
from notes.services import archive_note

from next import Depends, action
from next.deps import DObject
from next.urls import page_reverse

@action("archive_note")
def archive(note: DObject[Note], scope=Depends("scope")) -> HttpResponseRedirect:
    archive_note(scope, note_id=note.pk)
    return HttpResponseRedirect(page_reverse())
```

- The signature is `f(scope, *, ...)`: who acts comes first, everything else is keyword-only. A public read that does not depend on the caller takes no scope.
- A service takes and returns plain values or model instances, never `request`, so a test and a command can call it.
- It loads the row inside the transaction with `select_for_update()`, because an instance loaded before holds stale values. When the manager adds `select_related`, chain `.select_related(None)` first, since PostgreSQL refuses to lock a nullable join. SQLite takes no row lock, so test locking on the production database.
- It repeats safely. The second call finds the work done and changes nothing.
- It raises on refusal. A `ValidationError` from `on_valid` or from an action with a form lands on the form and rolls back. An `@action` without a form answers it with a 500, so use a `Form` without fields when the service may refuse.
- The admin passes `request.user` when staff work on their own rows, and the owner of the row when they work for others. Do not widen `visible_to` for staff, because the ordinary pages would then show them the rows of others as well. A command passes the user or tenant it acts for. A job over all rows is a function of its own without a scope, and no page calls it.

## Work outside the request

Mail, HTTP calls and long work go to a background task that is enqueued after the commit, because a rollback cannot take them back and the visitor should not wait.

The last line inside the `if` of `archive_note`, so that a repeated call sends nothing. `partial` comes from `functools`, and `send_archive_mail` stands for a task in `tasks.py`:

```python
transaction.on_commit(partial(send_archive_mail.enqueue, note_id=note.pk))
```

- `on_commit` alone still runs in the request. The task needs a queue with a worker. Django from 6.0 defines tasks with `django.tasks`, and its default backend runs them inline, so configure a real backend. On an older Django use the queue the project has.
- Pass primary keys and load the row again in the task. Write the task so that a second run changes nothing, because a queue may deliver twice.
- An event that must not be lost is written to an outbox table in the same transaction and sent by a worker.
- `next.realtime.publish` waits for the commit by itself.
- When the response needs the answer of the call, such as a payment, set `atomic = False` on the action, see [forms.md](forms.md).

## Borders between apps

**When to split.** Start with one app. Split when two areas use different words and have different owners of rows. Do not split when most operations write both sides in one transaction. Before a split, turn a long `services.py` or `models.py` into a package of the same name with one-word modules, which keeps the import paths. A split moves tables and migrations and is hard to undo.

**What crosses a border.**

- An app offers its `services`, its models with their `QuerySet` methods, and the signals it declares. Its forms, `deps.py`, `admin.py` and pages are private.
- Only the owner app writes its tables. A neighbour reads through `QuerySet` methods and changes rows through a service.
- Dependencies between apps have one direction. An operation over two apps lives in the app that already imports the other, and one `atomic` block there covers both.
- A page that shows data of several apps belongs to the app that depends on them and calls one `QuerySet` method per app. Add a read table only when a measured query is too slow.
- Use a signal only when the direct import would close a cycle. The sender declares it in its `signals.py`, and the listener connects a receiver in a module of its own app. The receiver runs inside the transaction of the sender, and an exception in it rolls the sender back.
- Settle the `label` of an app, by default the last part of its `name`, before the first migration, because tables and migration records carry it.

**Names the whole project shares.**

- `scope` is registered once, in one `deps.py`. A second registration replaces the first without an error.
- One app owns `/`. The pages of another app stand under `pages/<app>/` or behind `pages("<app>")` with a prefix, see [pages-and-routing.md](pages-and-routing.md).
- With a second app, move the document shell to a project page root, see [project-setup.md](project-setup.md). A layout and an `inherit=True` rule stop at their own tree, so each tree declares its access.
- A form in `forms.py` has a name that is unique in the project.
- A UI kit lives in one project folder listed in `COMPONENT_BACKENDS` `DIRS`, see [components.md](components.md).
- One app keeps `tests/` at the project root. Several apps keep a `tests/` package each, with an `__init__.py`, or two files of the same name stop pytest at collection. List every page tree in `next_pages` of `pytest.ini`.

`import-linter` can enforce the borders between app modules in CI. It does not read `pages/`, which is no package, so search the page trees for imports of another app's `forms`, `deps` and `admin`.

## Reuse before you write

Search in this order and stop at the first hit.

1. The project: a `QuerySet` method, a service, a dependency, a component or a layout that already answers the question.
2. next.dj: a marker, a `Meta` key, a tag or a `data-next-*` attribute from the reference of the area.
3. Django: a field, a constraint, a validator, a generic feature.
4. New code, in the file that the table under [Layers](#layers) names.

Extract shared code on the second use with the same meaning. Two pieces that look alike and change for different reasons stay apart, because a shared function with a flag for each caller is harder to change than two short ones.

## Code standards

**Python**

- Type the parameters and the result of every function. The framework reads the annotations of the callables it fills, so they are behaviour. A `scope`, a `user` and a parameter with a `Depends` default may stay bare, as in the examples here, unless the linter of the project asks for more.
- Name a `QuerySet` method by its result, `active()` or `with_totals()`, and a service by its action, `archive_note`. `process`, `handle`, `manager` and `helper` say nothing.
- The linter of the project decides import order and layout, not the examples of this skill. With ruff's `B` rules, list `next.Depends` and `next.pages.Context` in `lint.flake8-bugbear.extend-immutable-calls`, because both are meant to stand as defaults.
- Write a comment only for a reason the code cannot show.
- Raise a specific exception and catch only what you can answer. A broad `except` hides the failure an error boundary would contain and log.

**Data**

- Put an invariant into `Meta.constraints`, so every writer obeys it, and use `clean` for what a constraint cannot express. A service that stores values it was given calls `full_clean()` before `save()`. One that only sets a flag of its own does not, or an old row that fails a newer validator blocks it.
- A `ModelForm` skips a constraint that names a field outside `Meta.fields`, such as a unique title per `owner`, and the save then fails with an `IntegrityError`. Call `self.instance.full_clean()` before `self.save()` in `on_valid`, and the error lands on the form.
- Load relations where the list is built. A template or a component never starts a query per row, see [context-and-di.md](context-and-di.md).

**Templates and components**

- A template prints values. A condition over more than one attribute is a model property or a context key with a name.
- A second boolean prop that changes the markup means two components, or a slot.
- CSS and JavaScript live in the co-located file. Inline `<script>` and `<style>` repeat per page and break a strict CSP.

**Tests**

- Test a rule on the model or the service, and the wiring on the page: status, access, one row of another user. Do not repeat every rule through HTTP.
- A test of one app builds rows of another app through its service, so it breaks when the contract does and not before.

## Anti-patterns

| Instead of | Do | Because |
| --- | --- | --- |
| a rule or a multi-model write in `on_valid`, `@context` or `save_model` | a service or a model method | the admin and a command skip the rule |
| `Note.objects.get(pk=...)` in a page or a form | `DObject[Note]` or `visible_to(scope)` | any signed-in user reaches any row |
| the same `.filter(...)` in several pages | a named `QuerySet` method | one copy misses the next change |
| a view, a URL and a JSON endpoint for a small update | an action and a zone | two sources of markup and access drift apart |
| a copied page with small differences | a shared component, a layout or a route group | every fix is made twice |
| a pass-through service around one `save()` or `filter()` | the `ModelForm` or the `QuerySet` method | a name without behaviour |
| service classes, repositories, a base class over the ORM | functions and `QuerySet` methods | the layer adds names and no behaviour |
| `utils.py`, `helpers.py`, a `common` app of mixed code | the file that names the role, and for abstract base models one small app that imports no other app | nobody finds or owns the code |
| a helper module beside `page.py` | a module at the app root | a page tree has no import path |
| `.update()`, `bulk_create()` or `queryset.delete()` around a service | the service, or a bulk service of the owner app | `save()`, `full_clean()` and the rule are skipped |
| writing a model of another app | its service | two apps decide one rule |
| a service that returns `None` or `False` on refusal | an exception | the caller forgets to check, and the transaction commits |
| `request` or a model instance passed to a service or a task that needs one value | that value, a primary key for a task | the function runs only inside a request, or the row is stale |
| a signal between parts of one app | a function call | the flow is invisible to a reader and to search |
| a second `scope`, base layout or button per app | the one of the project | copies drift apart |
| a middleware for one section | a page declaration with `inherit=True` | actions post to `/_next/form/` and miss a path rule |
| mail or an API call inside the transaction | a task enqueued in `transaction.on_commit` | a rollback cannot take it back |

## Change existing code

- Fix the cause where it is decided. A check for a bad value at each caller is a sign that the producer is wrong.
- When a change needs a workaround, stop and name the design that makes it unnecessary. If the user chooses the workaround, keep it in one place with a `TODO` that states when it goes away.
- Rename or move in one step and update every caller. Leave no alias, re-export or old branch behind.
- Delete what the change made dead: templates, context keys, CSS, tests of removed behaviour.
- Do not silence a check, a type error or a failing test to finish. Each one reports a defect.
- Follow the pattern of the project when it is sound. When a neighbour contradicts this file, do not copy it. Write the new code well and tell the user about the difference.

## Review checklist

- [ ] Each rule and each filter exists once, in the lowest file that can hold it.
- [ ] `page.py` and `on_valid` read as a list of calls, with no business condition.
- [ ] No service or model mentions `request` or a response.
- [ ] No app writes the tables of another app or imports its forms, dependencies or pages.
- [ ] Every row read for a user goes through `visible_to(scope)`.
- [ ] Every multi-model write is atomic, and outside effects wait for the commit.
- [ ] A list page runs the same number of queries for one row and for fifty.
- [ ] Nothing dead, silenced or speculative is left in the diff, and no file is empty.

## Read more

- [Where logic lives](https://next-dj.readthedocs.io/en/stable/content/topics/application-layout.html)
- [Project layout](https://next-dj.readthedocs.io/en/stable/content/topics/project-layout.html)
- [Serve an application under a prefix](https://next-dj.readthedocs.io/en/stable/content/howto/serve-an-application-under-a-prefix.html)
- [Deliver events durably](https://next-dj.readthedocs.io/en/stable/content/howto/deliver-events-durably.html), the outbox recipe
