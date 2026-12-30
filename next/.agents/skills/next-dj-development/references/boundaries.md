# Loading and error boundaries

Read this file before you show a loading state for a slow block or page, load a block later, or keep a failure from breaking the whole page.

## Contents

- [Minimal example](#minimal-example)
- [Choose the delivery mode](#choose-the-delivery-mode)
- [Options of a boundary](#options-of-a-boundary)
- [Load a block later](#load-a-block-later)
- [Guard a whole page](#guard-a-whole-page)
- [Write the error UI](#write-the-error-ui)
- [Show loading content on a zone reload](#show-loading-content-on-a-zone-reload)
- [When the server does not stream](#when-the-server-does-not-stream)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Minimal example

A boundary is declared by files, not by tags. `loading.djx` beside a component sends the page at once and fills the component in the same response. `error.djx` beside it replaces the component when it fails.

```text
notes/pages/_components/summary/
  component.py
  component.djx
  loading.djx
  error.djx
```

`notes/services.py`:

```python
from notes.models import NoteQuerySet

def count_words(notes: NoteQuerySet) -> dict[str, int]:
    bodies = list(notes.values_list("body", flat=True))
    return {"notes": len(bodies), "words": sum(len(body.split()) for body in bodies)}
```

`notes/pages/_components/summary/component.py`:

```python
from notes import services
from notes.models import Note

from next import Depends, component

component.defer(timeout="3s")

@component.context("summary")
def summary(scope=Depends("scope")) -> dict[str, int]:
    return services.count_words(Note.objects.visible_to(scope))
```

`notes/pages/_components/summary/component.djx`:

```jinja
<p>{{ summary.notes }} notes, {{ summary.words }} words.</p>
```

`notes/pages/_components/summary/loading.djx`:

```jinja
<p class="skeleton">Counting the words&hellip;</p>
```

`notes/pages/_components/summary/error.djx`:

```jinja
<p>The summary is unavailable right now.</p>
{% if error.retry %}<button type="button" data-next-retry>Try again</button>{% endif %}
```

`notes/pages/template.djx`:

```jinja
{% component "summary" %}
```

The slow work has to sit in the `@component.context` callable. A value computed by a `@context` of the page and passed as a prop delays the page before the loading state can show.

The two files are independent. `error.djx` alone guards a component that renders in place, and `loading.djx` alone uses the built-in error notice with a retry button.

## Choose the delivery mode

| Mode | The block arrives | It renders from |
| --- | --- | --- |
| `stream`, the default with a `loading.djx` | In the same response, once its work ends | The context of the call site and its props |
| `load` | On a request of its own, once the page is ready | Its declared props |
| `visible` | On a request of its own, once it scrolls into view | Its declared props |
| `manual` | On a click on a `data-next-fetch` control inside `loading.djx` | Its declared props |
| `inline` | In place, and its `loading.djx` shows only on a zone reload | The context of the call site and its props |

Start with `stream`, which also delivers the content with JavaScript off. The other deferred modes do not promise that, see [Gotchas](#gotchas). Use `visible` or `manual` when the work should not run for every visitor.

## Options of a boundary

`component.defer()` stands at the top of `component.py`:

| Argument | Value |
| --- | --- |
| `mode` | First positional argument, one of the modes above, `"stream"` by default |
| `timeout` | Seconds above zero as a number, or `"2s"` or `"500ms"`, up to one day. `NEXT_FRAMEWORK["DEFER"]["DEADLINE"]`, ten seconds by default, caps it. |
| `props` | Tuple of prop names a later request renders from |
| `tag` | Wrapper element, `div` by default. `None` uses the root element of the content. |
| `parallel=False` | Keep the work on the request thread |

One call can override the mode and the timeout with literals, `{% component "summary" defer="visible" timeout="2s" %}`. A template variable there raises `TemplateSyntaxError`. `reload=` and `delay=` raise it too on a component, because they are options of `{% zone %}`.

## Load a block later

`notes/pages/_components/similar_notes/component.py`:

```python
from django.shortcuts import get_object_or_404
from notes.models import Note
from notes.services import find_similar

from next import Depends, component

component.defer("visible", props=("note_id",), timeout="3s")

@component.context("similar")
def similar(note_id: int, scope=Depends("scope")) -> list[Note]:
    visible = Note.objects.visible_to(scope)
    note = get_object_or_404(visible, pk=note_id)
    return find_similar(note, visible)
```

`notes/pages/notes/[int:note]/template.djx`:

```jinja
{% component "similar_notes" note_id=note.pk %}
```

`find_similar` stands for your slow query. Put a `component.djx` and a `loading.djx` beside this `component.py`. Without the second the place stays empty until the content arrives, `next.components.W001`. The later request never renders the page template, so these rules hold for `load`, `visible` and `manual`:

- The component receives its declared props, its own `@component.context` callables and the context processors. An undeclared prop, a slot or children raise `TemplateSyntaxError`, reported as `next.defer.E004`.
- Declare small values. `str`, `int`, `float`, `bool`, `None` and lists of them work as they are. `date`, `datetime`, `Decimal` and `UUID` need an annotation on the context parameter. A `dict` is refused.
- Props travel in a signed token that the browser can read, so never put a secret there. Pass an id and read the row through `visible_to(scope)`. A prop annotated with a model is fetched through the default manager, without the scope.
- An `{% if %}` around the call is not checked again. Put the access into `component.login_required()`, `component.permission_required()` or an access rule of the page. The page rule and its `guard=True` callables run on every such request.

## Guard a whole page

`loading.djx` and `error.djx` in a page directory stand in for everything below that directory, while the layouts above stay on screen.

```text
notes/pages/stats/
  page.py
  template.djx
  loading.djx
  error.djx
```

`page.defer(timeout="3s")` at the top of `page.py` bounds the work. It takes `timeout` and `parallel`, and no mode.

A streamed page has sent its status 200 before the deferred callables run. A callable that decides the status is a guard, which runs first:

`notes/pages/stats/page.py`:

```python
from datetime import timedelta

from django.http import Http404
from django.utils import timezone
from notes.models import Note

from next import Depends, context, page
from next.urls import DQuery

page.defer(timeout="3s")

@context("period", guard=True)
def period(days: DQuery[int] = 30) -> int:
    if days not in (7, 30, 90):
        raise Http404
    return days

@context("notes")
def notes(period: int, scope=Depends("scope")) -> list[Note]:
    since = timezone.now() - timedelta(days=period)
    return list(Note.objects.visible_to(scope).filter(created_at__gte=since))
```

`notes` takes the checked value by its key, `period`.

Access rules and `DObject` parameters are checked before the first byte and need no `guard=True`.

## Write the error UI

`error.djx` reads the context of the call site, the props of the call and `error`, never the exception. The props are missing for the kinds `not_found` and `forbidden`.

- `error.kind` is `error`, `timeout`, `overloaded`, `not_found`, `forbidden` or `bad_request`.
- `error.digest` is the reference that the server log carries next to the traceback.
- `error.retry` is true when the page loads the runtime, which a `data-next-retry` control needs.
- `error.message` and `error.traceback` are filled under `DEBUG` only.

A retry fetches the failed block alone when the block carries a token. A `load`, `visible` or `manual` component carries one by itself. A `stream` or `inline` component carries one when it declares the props it renders from, `component.defer(props=("note_id",))`. Any other block reloads the nearest zone or outer block with a token around it, or the whole page when there is neither. Declare the props, or put a zone around the block.

`BOUNDARIES["LOADING_TEMPLATE"]` and `BOUNDARIES["ERROR_TEMPLATE"]` in `NEXT_FRAMEWORK` name project defaults for deferred components without files of their own. `BOUNDARIES["REPORTER"]` sends each failure to an error tracker.

## Show loading content on a zone reload

A zone keeps its content while it reloads. `{% zone "note-list" tag="ul" reload="loading" delay="300ms" %}` shows loading content after the delay: `loading.note-list.djx` beside the page template, and the `loading.djx` of each component boundary inside. A batch that `{% more %}` adds to the zone shows none, so the rows stay. Use `defer="inline"` for a component that should render in place at first and show its loading state only on such a reload.

Every reload, a poll tick included, also fetches each `load` component of the zone again, each `visible` one in view and each `manual` one the visitor has opened. An opened `manual` component turns back into its button once its props or the query of the address change, as they do under a filter. An element with `data-next-keep` around a component keeps its content instead. A component slower than the pause between two renders of its zone never fills, so give `refresh` a `within` longer than the slowest one, or poll the zone less often.

## When the server does not stream

The page is then assembled whole. The visitor waits for the slowest block and never sees the loading state, and the content is the same. This happens for:

- a worker that serves one request at a time, such as gunicorn without threads
- a crawler, a `POST` and a page that a shared cache may store
- `GZipMiddleware` below Django 6.1, `NEXT_FRAMEWORK["NEXT_JS_OPTIONS"]["policy"]` set to `"disabled"`, and all stream slots taken

`runserver` streams. Under `DEBUG` the `X-Next-Stream` response header names the delivery and the reason, for example `inline (sync_worker)`.

A proxy that compresses the page itself, or a host that buffers responses, hides the loading state too, and the header still says `stream`. Compress in the application, or set `INCREMENTAL` to `False` where the host always buffers. [production.md](production.md) covers both and the choice of the server.

## Gotchas

- A `loading.djx` covers every page below its directory. In the page root it defers the whole site, so put it in the directory of the slow page.
- `Http404` and `PermissionDenied` pass through an `error.djx` while the response has not started, and Django answers them. In a streamed block they show the error UI under status 200. `next.pages.W033` names a callable that needs `guard=True`.
- A page error boundary answers 500 when the page is assembled whole and 200 when it streams, so do not monitor by status alone. Contained failures go to the `next.boundaries` logger, or to the `REPORTER`.
- A layout or a `loading.djx` above the deferred work cannot read its values. `next.pages.W028` reports it.
- A streamed block cannot write the session, messages or cookies, because the headers have left. The write is lost without an exception. Write them in an action.
- An error boundary rolls back the writes of the failed part only inside a transaction, as in a `POST`. On a `GET` they stay unless the code uses `transaction.atomic()`.
- On SQLite the blocks of one page run one after another, so their waits add up, and a timeout shows its error only after the slow call returns. `"DEFER": {"EXECUTOR": {"SQLITE": "parallel"}}` lifts both for a database in a file.
- Synchronous code that outlives its timeout keeps its thread until it returns, and only its result is dropped. Give a call to another service a timeout of its own.
- Inside a `<table>`, `<ul>` or `<select>` the content, the loading and the error template each need exactly one root element, such as one `<tr>`.
- Without JavaScript a streamed page sends the browser to the same address with `_nojs=1`, which is assembled whole. On a page that does not stream, a `load`, `visible` or `manual` block stays at its loading content next to a link to that address, so keep essential content out of it.

## Verify

`tests/test_notes_boundaries.py`:

```python
from notes.models import Note

from next.testing import boundary_errors, boundary_gate

def test_summary_arrives_after_the_shell(next_client, admin_user) -> None:
    Note.objects.create(title="First", body="one two three", owner=admin_user)
    next_client.force_login(admin_user)
    page = next_client.get_stream("/")
    assert "Counting the words" in page.shell
    assert page.boundary("summary").state == "ready"
    assert "1 notes, 3 words." in page.final_html()

def test_slow_summary_shows_its_error(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    with boundary_errors("render"), boundary_gate(component="summary"):
        page = next_client.get_stream("/")
    assert page.boundary("summary").state == "error"
    assert "The summary is unavailable" in page.final_html()

def test_similar_notes_load_later(next_client, admin_user) -> None:
    note = Note.objects.create(title="First", owner=admin_user)
    next_client.force_login(admin_user)
    block = next_client.get_boundary(
        f"/notes/{note.pk}/", "similar_notes", note_id=note.pk
    )
    assert block.state == "ready"
```

A plain `next_client.get("/")` returns the page assembled whole. The client raises a failure that a boundary contained, and `boundary_errors("render")` renders the error UI instead. The gate test lasts as long as the timeout of the component. In a browser, throttle the network and watch the loading state give way to the content.

## Read more

- [Loading UI and delivery modes](https://next-dj.readthedocs.io/en/stable/content/topics/boundaries/loading.html), prop types and token settings
- [Error boundaries](https://next-dj.readthedocs.io/en/stable/content/topics/boundaries/errors.html), reporting and rollback
- [Streaming](https://next-dj.readthedocs.io/en/stable/content/topics/boundaries/streaming.html)
- [Test a page with deferred boundaries](https://next-dj.readthedocs.io/en/stable/content/howto/test-a-page-with-deferred-boundaries.html)
- [Boundaries in production](https://next-dj.readthedocs.io/en/stable/content/deployment/boundaries.html)
