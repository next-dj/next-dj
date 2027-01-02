# Partial rendering

Read this file before you update part of a page without a reload: a live filter, an action that refreshes a list, a modal, an infinite list or polling.

## Contents

- [Choose the mechanism](#choose-the-mechanism)
- [Minimal example: a live filter](#minimal-example-a-live-filter)
- [Declare a zone](#declare-a-zone)
- [Update zones from an action](#update-zones-from-an-action)
- [Patches operations](#patches-operations)
- [Open a page in a modal](#open-a-page-in-a-modal)
- [Load more rows on scroll](#load-more-rows-on-scroll)
- [Poll a zone](#poll-a-zone)
- [Attributes you write by hand](#attributes-you-write-by-hand)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Choose the mechanism

| Need | Use |
| --- | --- |
| Another page, a tab with its own URL | A plain `<a href>`. The client router already swaps the page without a document load. |
| A region that a filter, an action, a timer or a modal re-renders | A `{% zone %}` |
| A slow block that should not delay the first paint | A component with a `loading.djx`, see [boundaries.md](boundaries.md) |
| A change made by someone else shown at once | A stream, see [realtime.md](realtime.md) |

The server renders HTML and names what to replace, and the bundled client runtime applies it. `{% collect_scripts %}` in the root layout loads the runtime.

## Minimal example: a live filter

`notes/pages/page.py`:

```python
from notes.models import Note

from next import Depends, context, page
from next.urls import DQuery

page.login_required(inherit=True)

@context("query")
def query(q: DQuery[str] = "") -> str:
    return q

@context("notes")
def notes(q: DQuery[str] = "", scope=Depends("scope")) -> list[Note]:
    return list(Note.objects.visible_to(scope).filter(title__icontains=q.strip()))
```

`notes/pages/template.djx`:

```jinja
<form method="get" action="{% url 'next:page_' %}"
      data-next-target="note-list" data-next-trigger="input" data-next-debounce="300">
  <input type="search" name="q" value="{{ query }}" aria-label="Filter notes">
</form>

{% zone "note-list" tag="ul" %}
  {% for note in notes %}
    <li data-next-key="{{ note.pk }}">{{ note.title }}</li>
  {% empty %}
    <li>No notes found.</li>
  {% endfor %}
{% endzone %}
```

Typing sends a GET of the page URL that names the zone. The page access rule runs, then only the context callables the zone reads, and the answer replaces the zone. The query goes into the address of the page without a new history entry, so a reload and a shared link show the same list. Without JavaScript the form is an ordinary GET form, so the filter belongs in the context callable and nowhere else. Enter in the field and a submit button of the form send the same zone GET at once, as long as the `action` is the page the form stands on. They need `data-next-target` alone, so a form without `data-next-trigger` does the same on submit. With another `action` they open that page, so a search field in the site header needs no script.

## Declare a zone

`{% zone "name" %}…{% endzone %}` goes into a page or a layout template. The name is a quoted slug, unique across the page and its layouts. The page renders the same with or without it.

| Argument | Value |
| --- | --- |
| `tag="ul"` | The wrapper element, `div` by default. Use `ul` or `ol` for list items, where a `div` is invalid, and `tbody` for table rows, because the HTML parser moves a `div` out of the table and leaves the zone empty. |
| `poll="5s"` | Reload interval from one second to one day, a quoted duration in `s` or `ms`, a number of seconds, or a variable. `None` stops the polling. |
| `reload="loading"` | Show loading content while the zone reloads. The default `"keep"` leaves the current content on screen. A batch that `{% more %}` adds shows none, so the rows stay. |
| `delay="300ms"` | Wait before that loading content shows, 150 ms by default. Only with `reload="loading"`. |
| `close=job.summary` | Close the modal that holds the zone once the value stops being `None`, `""` or `False`. |
| `class`, `id`, `aria-*`, `data-*` | Written on the wrapper as quoted literals. |

The loading content of a zone is `loading.<zone>.djx` beside the template that declares it, for example `loading.note-list.djx`. Give every dynamic row a `data-next-key` with a stable value, because without it rows match by position, and an insert at the top shifts focus and widget state to the wrong row.

## Update zones from an action

An action works with no partial code: under the runtime a redirect loads its target as a new document, and an invalid form is re-rendered in place with its errors. Return `Patches` when the page should stay as it is.

`notes/pages/page.py`, the form of the page:

```python
from django.http import HttpRequest, HttpResponse
from notes.models import Note

from next import Depends
from next.forms import ModelForm
from next.partial import Patches

class CreateNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ("title", "body")

    @classmethod
    def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
        return {"instance": Note(owner=scope)}

    def on_valid(self, request: HttpRequest) -> HttpResponse:
        self.save()
        return (
            Patches(request)
            .refresh(zone="note-list")
            .morph(zone="note-create")
            .toast("Note created", variant="success")
            .response()
        )
```

`notes/pages/template.djx`, above the list:

```jinja
{% zone "note-create" %}
  {% form "create_note_form" zone="note-create" %}
    {{ form.as_div }}
    <button type="submit">Create</button>
  {% endform %}
{% endzone %}
```

- One handler serves both browsers. Without JavaScript `response()` answers 303 back to the page of the form and turns the toast into a Django message. Branch on `is_partial_request(request)` only when the two answers have to differ, for example a redirect to the new row.
- `morph(zone=...)` renders a zone of the page that holds the form, in this response. Here it empties the form.
- `refresh(zone=...)` tells the browser to fetch the zone again under its current URL. Use it when the new state is easier to fetch than to render in the handler. Both keep a filter of the query string, one typed into a live filter included, because a morph renders as a GET of the current address of the page that holds the form. A misspelled name sends no request and raises no error, and with `DEBUG` the browser console says that the refresh waits for such a zone.
- `zone=` on `{% form %}` makes an invalid submission re-render that zone instead of the whole page on the server. It is an optimisation.
- `validate="blur"` on `{% form %}` checks a field when focus leaves it, with no server code.
## Patches operations

Import from `next.partial`. Every method except `response` returns the builder, and operations apply in order.

| Method | Effect |
| --- | --- |
| `morph(zone="x", overrides=None)` | Render a zone of the current page and merge it into the DOM. `overrides` adds values to its template context. |
| `morph(zone="x", page="/notes/7/?tab=log")` | Do the same for a zone of another page, as a GET of that URL would render it, after that page admits the user. A zone of an intercept is unknown here. |
| `morph_url(href, "x", "y", history="push")` | Render zones as a GET of `href` would and move the page the request came from there, a modal included. `"push"` adds a history entry and `"replace"` adds none. |
| `refresh(zone="x", within=None)` | Let the browser fetch the zone with its own URL and cookies. `within="1s"` makes a burst of them share requests. `Next.partial.refresh("x")` asks for the same from a script. |
| `append(target, html, dedupe="key")`, `prepend(...)` | Add children. A row whose `data-next-key` exists replaces the old one. |
| `replace(target, html)`, `inner(target, html)`, `remove(target)` | Swap a node, swap its contents, remove it. |
| `toast(text, variant="info")` | Show a message in the `data-next-toasts` element, or a Django message without the runtime. |
| `event(name, detail=None)` | Dispatch a `CustomEvent` on `document`. |
| `context(**values)` | Update `Next.context` values of `serialize=True` providers. |
| `layer_open(zone="x", href="/notes/7/")` | Open a modal with a zone of that page. |
| `layer_close(result=None, dismiss=None)` | Close the modal the request came from. |
| `push_url(href)`, `replace_url(href)`, `title(text)` | Change the address or the title of the page the request came from, a modal included. |
| `redirect(href, external=False)` | Load another page as a new document. A foreign host needs `external=True`. |
| `response(fallback=None)` | Finish. Without the runtime it answers 303 to `fallback`, else to the page of the form. |

`target` is a mapping such as `{"zone": "note-list"}` or `{"css": "#note-7"}`. Prefer a zone over handwritten `html`, because the builder inserts `html` without escaping.

Text and URLs take a string or a lazy string, so `gettext_lazy` and `page_reverse_lazy` need no `str()`. The `detail` of `event` is a mapping. It, `result` and the values of `context` hold plain data, dates, `Decimal` and `UUID`, not a model or a `QuerySet`. Anything else in these arguments or in `target` raises `PatchValueError` at the call.

## Open a page in a modal

The link keeps the real URL of the page, so a reload or a shared link shows the full page. An intercept directory gives the modal its own markup for the same URL.

```text
notes/pages/
  template.djx                    /
  notes/[int:note]/               /notes/7/, the full page
    page.py
    template.djx
  (.)notes/[int:note]/            the modal over /notes/7/, adds no URL
    template.djx
```

`(.)` counts from the directory that holds the intercept, `(..)` from one level up and `(...)` from the page root. The brackets repeat the target exactly.

`data-next-layer` names the zone that becomes the modal. The intercept template declares it, or the target page does when there is no intercept. A name that neither declares answers 400, and the click then loads the full page, which looks like a link without a modal.

`notes/pages/template.djx`, inside a row of the list:

```jinja
<a href="{% url 'next:page_notes_int_note' note=note.pk %}"
   data-next-layer="note-modal" data-next-accepted="note-list">{{ note.title }}</a>
```

`notes/pages/(.)notes/[int:note]/template.djx`:

```jinja
{% zone "note-modal" %}
  <h2>{{ note.title }}</h2>
  {% form "edit_note_form" zone="note-modal" %}
    {{ form.as_div }}
    <button type="submit">Save</button>
  {% endform %}
  <button type="button" data-next-dismiss>Close</button>
{% endzone %}
```

The modal and the edit page render the same form, so it lives in `forms.py` and states its access. Delete a class of the same name from the `page.py` of the edit page, because a form of the page wins over a shared one there.

`notes/forms.py`:

```python
from django.http import HttpRequest
from notes.models import Note

from next.forms import ActionAnswer, ModelForm
from next.partial import Patches, in_layer

class EditNoteForm(ModelForm):
    class Meta:
        model = Note
        fields = ("title", "body")
        instance_from_url = {"note": "pk"}
        login_required = True

    def on_valid(self, request: HttpRequest) -> ActionAnswer:
        if not in_layer(request):
            return super().on_valid(request)
        self.save()
        return Patches(request).layer_close(result={"id": self.instance.pk}).response()
```

The modal reads the context and the access rule of the target page, so it needs no `page.py`. `in_layer` is true for a request sent from inside a modal and false for the edit page, so this branch belongs to a form that both render. It reads a header the client sends, so it chooses the shape of an answer and never decides access. `layer_close` makes the link refetch the zones in `data-next-accepted`, a comma-separated list, and a dismissed modal refetches nothing. The modal can also use a form of the `page.py` of its target page. Without this `on_valid` the default redirect reloads the page under the modal and closes it.

The modal and the page under it each keep an address, and the address bar shows the one on top. A filter and `replace_url` inside the modal change the address of the modal alone. `push_url`, `morph_url` and a wizard with `push_steps` add a step to it. Back then asks for the zone of the modal again at the address of the step before, and closes the modal on the first step. Every address pushed there has to answer with that zone, or a Back to it closes the modal.

When the modal and the page share markup, skip the intercept and wrap that markup of the target page in the zone. A `loading.note-modal.djx` beside the intercept template shows while the modal loads. next.dj ships no CSS, so style `dialog[data-next-dialog]` yourself.

## Load more rows on scroll

`notes/pages/page.py`, replacing the `notes` callable:

```python
from typing import Annotated

from notes.models import Note

from next import Depends, context
from next.partial import KeysetPager, Paging, Window
from next.urls import DQuery

latest = KeysetPager(("-created_at", "-pk"), per_page=20)

@context("notes")
def notes(
    paging: Annotated[Paging, latest], q: DQuery[str] = "", scope=Depends("scope")
) -> Window[Note]:
    rows = Note.objects.visible_to(scope).filter(title__icontains=q.strip())
    return paging.paginate(rows)
```

`notes/pages/template.djx`, right after `{% endzone %}` of the list:

```jinja
{% more zone="note-list" next=notes %}Show more{% empty %}No more notes.{% endmore %}
```

The tag renders a real link in a zone of its own named `note-list-more`, so paging works without JavaScript. Every render of the list brings the link along, so a filter form, a `refresh`, a poll, `data-next-accepted` and a `morph` of an action name `note-list` alone. A `refresh`, a poll and a `morph` render the window that the address of the page names, the first one unless `url="replace"` or `url="push"` on the tag records the loaded rows there.

The last column of the ordering is unique and no column is nullable. The pager orders the rows itself and ignores `order_by()`. Use `NumberPager(per_page=20)` for `?page=N` links, at the price of repeated or skipped rows when the list changes while it is read. `mode="manual"` loads on a click only.

## Poll a zone

```jinja
{% zone "export-progress" poll=export.poll_interval %}
  {% if export %}{{ export.percent }}%{% endif %}
{% endzone %}
```

`export.poll_interval` is a model property that returns `"5s"` while the job runs and `None` once it ends, which stops the timer. Use `poll="30s"` for a constant interval. A hidden tab does not poll, and a page without JavaScript shows the first value only.

## Attributes you write by hand

- On a GET form: `data-next-target`, and to send it before the submit `data-next-trigger` with `input` or `change` and `data-next-debounce` in milliseconds. `{% form trigger=... %}` raises `TemplateSyntaxError`, because the tag posts an action, so write a filter as a plain `<form method="get">`.
- On a list row: `data-next-key`.
- On a link: `data-next-layer` and `data-next-accepted`. `data-next-history="off"` beside them keeps a modal that picks a value for a form out of the address bar and the history. Back then leaves the page instead of closing the modal. In a modal: `data-next-dismiss` on a close control.
- `data-next-confirm="Delete this note?"` on a link or a submit button asks before the request leaves.
- `data-next-toasts` on one element of the layout receives the toasts.

`{% form %}` refuses a `data-next-*` attribute. Use its arguments `zone=`, `key=`, `validate=` and `debounce=`.

## Gotchas

- A zone inside `{% for %}`, `{% if %}` or `{% has_perm %}` answers 400 `unknown zone`, because it cannot render alone. Put the condition inside the zone. The same holds for a zone in the slot of a component that has a `component.py`, and a `{% zone %}` in a component template is `next.partial.E005`. A zone inside `{% with %}` renders alone with that variable empty, `next.partial.W001`.
- `data-next-target` on a plain link does nothing. A link navigates, and a filter is a GET form.
- A `{% form %}` in a loop needs `key=note.pk`, beside `zone=` too. Without it the answer to a refused submission or to `validate="blur"` updates the first form of the list, and with `zone=` alone every row shows the values and errors of the submitted one, `next.partial.W004`.
- A script inside a modal passes the element it acts for, `Next.partial.submit({ action, data, from: button })`, and `Next.partial.fetch` takes `from` too. Without it `in_layer` is false, and the answer may fill a zone of the same name in another open page.
- A form in a modal with `zone="note-list"` updates `note-list` of that modal only. Once the visitor has closed the modal, the answer changes no `note-list` at all. To update a zone of the same name on the page under the modal, call `layer_close()` before `morph`.
- `validate="off"` turns validation on, since only the presence of the argument counts. Leave it out.
- A `<script>` in patched HTML never runs. Co-located component scripts load, and code binds with `Next.partial.onMount`, see [assets-and-javascript.md](assets-and-javascript.md).
- A page whose body comes from `render()` has no zones and answers 400. Give it a `template.djx`.
- A zone update restores the markup of the server, so a class that a script added to an element is gone.
- htmx on a `{% form %}` works beside the runtime, which leaves alone a submit that htmx has taken. Add `hx-replace-url=request.get_full_path` to a form with `hx-boost`, or a refused submit leaves the dispatch URL in the address bar. Give the form itself the `id` that `hx-target` and `hx-select` name, with `hx-swap="outerHTML"`, or the hidden number of the first send stays and the server turns every later one away as a repeat. Elements that the router or a patch brings need `Next.partial.onMount("[hx-boost],[hx-post]", (el) => htmx.process(el))`. Prefer zones.

## Verify

`tests/test_notes_partial.py`:

```python
from notes.models import Note

from next.testing import envelope_of

def test_create_updates_in_place(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    response = next_client.post_action(
        "create_note_form", {"title": "New"}, origin="/", partial="note-create"
    )
    assert envelope_of(response).op_verbs() == ["refresh", "morph", "toast"]

def test_modal_opens(next_client, admin_user) -> None:
    note = Note.objects.create(title="Mine", owner=admin_user)
    next_client.force_login(admin_user)
    response = next_client.get_zones(f"/notes/{note.pk}/", "note-modal")
    assert "Mine" in envelope_of(response).html_for_zone("note-modal")

def test_modal_closes_after_a_save(next_client, admin_user) -> None:
    note = Note.objects.create(title="Old", owner=admin_user)
    next_client.force_login(admin_user)
    response = next_client.post_action(
        "edit_note_form",
        {"title": "New"},
        origin=f"/notes/{note.pk}/",
        partial="note-modal",
        headers={"X-Next-Origin": "/"},
    )
    assert envelope_of(response).op_verbs() == ["layer.close"]

def test_modal_hides_a_foreign_note(next_client, admin_user, django_user_model) -> None:
    other = django_user_model.objects.create_user("other")
    note = Note.objects.create(title="Private", owner=other)
    next_client.force_login(admin_user)
    response = next_client.get_zones(f"/notes/{note.pk}/", "note-modal")
    assert response.status_code == 404
```

Write the test that opens the modal and not only the 404, which passes without any modal as well. A page with a `serialize=True` value adds a `context` operation to the list of the first test. Repeat the action test without `partial=` and expect a 303, the path of a browser without JavaScript. [testing.md](testing.md) has the test of a zone request. `manage.py check` reports a misplaced zone, and `manage.py routes` lists the modal with its zone in the `Intercept` column. Try the page in a real browser as well, since tests do not run the runtime.

## Read more

- [Scenarios from markup to handler](https://next-dj.readthedocs.io/en/stable/content/topics/partial-rendering/scenarios.html)
- [Zones](https://next-dj.readthedocs.io/en/stable/content/topics/partial-rendering/zones.html)
- [Layers and modals](https://next-dj.readthedocs.io/en/stable/content/topics/partial-rendering/layers.html)
- [Page a list by cursor](https://next-dj.readthedocs.io/en/stable/content/howto/page-a-list-by-cursor.html)
- [Protocol, attributes and `{% more %}` options](https://next-dj.readthedocs.io/en/stable/content/ref/partial-protocol.html)
