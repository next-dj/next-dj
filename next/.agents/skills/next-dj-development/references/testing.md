# Testing

Read this file before you write or fix a test of a page, an action, a zone, a component or a stream.

Most behaviour is testable without a browser, because zones, patches, streamed blocks and realtime events are plain HTTP responses.

## Contents

- [Set up pytest](#set-up-pytest)
- [First tests](#first-tests)
- [Pick a helper](#pick-a-helper)
- [Zones and partial submissions](#zones-and-partial-submissions)
- [Access](#access)
- [Loading and error states](#loading-and-error-states)
- [Components and forms without HTTP](#components-and-forms-without-http)
- [Replace a dependency or a setting](#replace-a-dependency-or-a-setting)
- [Effects after the commit](#effects-after-the-commit)
- [What needs a real browser](#what-needs-a-real-browser)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Set up pytest

```bash
uv add --dev pytest pytest-django "next.dj[testing]"
```

The `testing` extra installs a parser that `next.testing` imports, so the bare package is not enough.

`pytest.ini`:

```ini
[pytest]
DJANGO_SETTINGS_MODULE = config.settings
pythonpath = .
python_files = test_*.py
addopts = -p next.testing.plugin
next_pages = notes/pages
```

A project that configures pytest in `pyproject.toml` puts the same keys under `[tool.pytest.ini_options]`. The plugin provides `next_client`, a fresh `NextClient` per test. `next_pages` lists the page roots, one per line, and imports their `page.py` files once. Set `next_clear_cache = true` when pages or fragments are cached.

## First tests

These stand beside the two tests of the core pattern, a create and a row of another user.

`tests/test_notes.py`:

```python
from notes.models import Note

def test_index_lists_own_notes(next_client, admin_user) -> None:
    Note.objects.create(title="First", owner=admin_user)
    next_client.force_login(admin_user)
    response = next_client.get("/")
    assert response.status_code == 200
    assert "First" in response.content.decode()

def test_blank_title_renders_the_page_again(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    response = next_client.post_action("create_note_form", {"title": ""}, origin="/")
    assert response.status_code == 200
    assert b"This field is required" in response.content
```

`post_action` takes the action name, which is the class name in snake case, and finds the URL itself. `origin` is the URL of the page that renders the form. It is required, because the dispatcher reads the URL parameters and the access rule from it and renders that page again for an invalid form. It sends no hidden field of the page, so a test of two wizard tabs reads them with `hidden_fields` of `next.testing` from the page and adds them to `data`. For an edit form pass the real address, such as `origin=f"/notes/{note.pk}/edit/"`.

## Pick a helper

| To prove | Use |
| --- | --- |
| a page, its access and its HTML | `next_client.get(url)` |
| an action and its redirect | `next_client.post_action(name, data, origin=url)` |
| a zone request | `next_client.get_zones(url, "note-list")` with `envelope_of` |
| a page with a loading state | `next_client.get_stream(url)` |
| a block the browser loads later | `next_client.get_boundary(url, "similar_notes", note_id=note.pk)`, the component and its props |
| a link followed by the client router | `next_client.navigate(url, origin="/")` |
| a component or a page template alone | `render_component_by_name`, `render_page` |
| form validation alone | `build_form_for` |
| a published realtime message | `capture_published` |
| a framework signal | `SignalRecorder` |
| the title and meta tags | `assert_metadata(response, title="...")` |

All of them come from `next.testing`. `AsyncNextClient` has the same methods for async tests.

## Zones and partial submissions

`envelope_of` decodes a patch response and raises when the response is a page or a redirect, so a lost partial branch fails the test. The create test expects the handler of [partial-rendering.md](partial-rendering.md), which refreshes the list and empties the form.

`tests/test_notes_zones.py`:

```python
from notes.models import Note

from next.testing import envelope_of

def test_zone_request_returns_the_list(next_client, admin_user) -> None:
    Note.objects.create(title="Groceries", owner=admin_user)
    next_client.force_login(admin_user)
    envelope = envelope_of(next_client.get_zones("/", "note-list"))
    assert "Groceries" in envelope.html_for_zone("note-list")

def test_partial_create_patches_the_list(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    response = next_client.post_action(
        "create_note_form", {"title": "Live"}, origin="/", partial=True
    )
    assert envelope_of(response).zone_targets() == ["note-list", "note-create"]
```

Keep the plain `post_action` test beside the partial one. It covers the page without JavaScript. The default `on_valid` answers 302 there, and a handler that returns `Patches` answers 303.

A request from a modal names the page under it in a header, and `next.partial.in_layer` is true only for a partial request that carries it. Add `headers={"X-Next-Origin": "/"}` to a partial `post_action` whose `origin` is the page in the modal, and expect the op `layer.close`. Repeat the post without the header for the same form on its own page. `get_zones` takes `headers` too, for a page that asks `in_layer` while it renders.

## Access

Write one denial per guarded action, because a removed guard breaks no test that posts as the owner. The status tells which layer refused:

| Case | Answer |
| --- | --- |
| anonymous visitor on a page or action that requires login | 302 to `LOGIN_URL` |
| signed-in user without a declared permission | 403 |
| an action outside the page tree that states no access | 403 |
| a row outside `visible_to(scope)` on a page, or in the lookup of the form itself | 404 |
| an action posted without a usable origin, or from a page that hides its row from this user | 400 |

```python
from notes.models import Note

def test_anonymous_create_is_sent_to_login(next_client, db) -> None:
    response = next_client.post_action(
        "create_note_form", {"title": "First"}, origin="/"
    )
    assert response.status_code == 302
    assert response["Location"].startswith("/accounts/login/")
    assert not Note.objects.exists()
```

The client skips the CSRF check like the one of Django. One test with `NextClient(enforce_csrf_checks=True)` proves that a POST without a token gets 403.

## Loading and error states

`get` returns the finished page. `get_stream` returns what a browser receives over time, a `shell` with the loading UI and one chunk per block. [boundaries.md](boundaries.md) has the tests of a block that arrives late, fails and loads on demand.

- The client raises a failure that an `error.djx` contained, so a broken component cannot pass unnoticed. `with boundary_errors("render"):` renders the error UI instead, for a test about it.
- To make a component fail, patch the service it calls: `monkeypatch.setattr("notes.services.count_words", fail)`. The patch works when `component.py` calls `services.count_words(...)` through the module, not a name it imported.
- `boundary_gate(component="summary")` holds the block until its own timeout, which tests the slow path with no slow code. Give the component a short `timeout`, because the test waits that long.

## Components and forms without HTTP

```python
from notes.models import Note

from next.testing import build_form_for, render_component_by_name

def test_note_card_shows_the_title() -> None:
    html = render_component_by_name(
        "note_card",
        at="notes/pages/template.djx",
        props={"note": Note(pk=1, title="First")},
    )
    assert "First" in html

def test_title_is_required(admin_user) -> None:
    form = build_form_for("create_note_form", {"title": ""}, instance=Note(owner=admin_user))
    assert "title" in form.errors
```

`at` is the template that would call the component, relative to the directory pytest runs in, and it decides which components are visible. `props` are the arguments of the tag, and `context` holds values the component reads from the page. Pass `request=` when a context callable needs one.

`build_form_for` runs no `get_form_kwargs`, `get_initial` or `instance_from_url`, so pass `instance` yourself. `render_page("notes/pages/page.py", request)` renders a template page without routing and ignores a `render()` function.

## Replace a dependency or a setting

```python
from next.testing import override_dependency, override_next_settings

def test_index_shows_the_release(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    with override_dependency("latest_release", {"version": "7.1"}):
        response = next_client.get("/")
    assert "7.1" in response.content.decode()

def test_index_renders_under_strict_loading(next_client, admin_user) -> None:
    next_client.force_login(admin_user)
    with override_next_settings(STRICT_LOADING=True):
        assert next_client.get("/").status_code == 200
```

`latest_release` stands for a named dependency in `deps.py` that calls a remote service. The second argument is the value itself, not a function. `override_next_settings` replaces each named key whole, so pass every sub-key a test needs.

## Effects after the commit

`publish`, `action_dispatched`, the success message of an action and every `transaction.on_commit` callback wait for the commit. The `db` fixture never commits, so without `django_capture_on_commit_callbacks` the test records nothing. For `Meta.success_message` that fixture comes too late, because the response has already saved the session. Mark that test `@pytest.mark.django_db(transaction=True)` and look for the message in the next page.

```python
from next.signals import action_dispatched
from next.testing import SignalRecorder

def test_create_reports_the_action(
    next_client, admin_user, django_capture_on_commit_callbacks
) -> None:
    next_client.force_login(admin_user)
    with (
        SignalRecorder(action_dispatched) as recorder,
        django_capture_on_commit_callbacks(execute=True),
    ):
        next_client.post_action("create_note_form", {"title": "Signal"}, origin="/")
    event = recorder.first_for(action_dispatched)
    assert event.kwargs["action_name"] == "create_note_form"
```

[realtime.md](realtime.md) tests a published message with `capture_published` the same way and reads an open stream with `SseReader`.

## What needs a real browser

The test client proves what the server sends. These parts happen in the browser and need Playwright or a manual look:

- the DOM after a patch: focus, scroll position, a kept widget
- a modal: opening, closing with Escape or Back, the address bar
- code in `component.mjs` or `template.mjs`, and its behaviour after a client navigation
- triggers such as `data-next-trigger`, debounce, polling and infinite scroll
- two tabs that update each other, and the WebSocket with its fallback
- a Content Security Policy that blocks a script

The `live_server` fixture of pytest-django streams pages and SSE. A WebSocket needs an ASGI server with `next.realtime.application`. A user agent that contains `HeadlessChrome` counts as a crawler and receives the finished page without a loading state, so set a normal `user_agent` in the browser context for such a test.

## Gotchas

- An action test needs the database, even for an action that stores nothing, because a POST opens a transaction unless the action sets `atomic=False`. Without `db` the test fails with "Database access not allowed".
- A signed-in realtime stream needs `@pytest.mark.django_db(transaction=True)`. Its session is read on another thread, which does not see rows of an open test transaction.
- A query count under `db` includes the savepoint of a boundary. Count queries of a page with boundaries in a `transaction=True` test.
- `override_dependency("scope", user)` signs nobody in. The access rule reads `request.user`, so use `force_login`.
- An action name declared in several `page.py` files raises `LookupError`. Name the file with `page="notes/pages/notes/[int:note]/edit"`. A name that stands in one `page.py` and in `forms.py` raises nothing, and the test posts the shared form while the page renders its own.
- `reset_framework()` serves tests that write page files or change framework state. In an autouse fixture it only slows an ordinary suite and brings back no registration.
- `@pytest.mark.urls` fails when either URLconf mounts a tree with `pages()`, for example with `UndeclaredUrlconfError`. Use `override_settings(ROOT_URLCONF=...)`.

## Verify

```bash
uv run python manage.py check --fail-level WARNING
uv run pytest
```

Run the first command in CI too, because a warning alone does not fail `manage.py check`.

Break a guard or a template on purpose once and confirm that a test fails.

## Read more

- [Testing](https://next-dj.readthedocs.io/en/stable/content/topics/testing.html)
- [Test a page with actions](https://next-dj.readthedocs.io/en/stable/content/howto/test-a-page-with-actions.html), guards and CSRF in detail
- [Test a page with deferred boundaries](https://next-dj.readthedocs.io/en/stable/content/howto/test-a-page-with-deferred-boundaries.html)
- [Test a component in isolation](https://next-dj.readthedocs.io/en/stable/content/howto/test-a-component-in-isolation.html)
- [Testing reference](https://next-dj.readthedocs.io/en/stable/content/ref/testing.html)
