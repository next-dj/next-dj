# Components

Read this file before you build or call a component, fill a slot, or set up a shared UI kit.

A component is a named template fragment with props, slots, its own CSS and JavaScript, and optional Python context. A fragment that needs none of these stays a plain `{% include %}`.

## Contents

- [Minimal example](#minimal-example)
- [Choose the shape](#choose-the-shape)
- [Pass props](#pass-props)
- [Fill slots](#fill-slots)
- [Compute values in component.py](#compute-values-in-componentpy)
- [Know which component a name finds](#know-which-component-a-name-finds)
- [Hide a component from some users](#hide-a-component-from-some-users)
- [Share a UI kit](#share-a-ui-kit)
- [Gotchas](#gotchas)
- [Verify](#verify)

## Minimal example

`notes/pages/_components/note_card/component.djx`:

```jinja
<article class="note-card">
  <h2><a href="{% url 'next:page_notes_int_note' note=note.pk %}">{{ note.title }}</a></h2>
  {% if preview %}<p>{{ preview }}</p>{% endif %}
  <footer>{% #set_slot "actions" %}<span>No actions</span>{% /set_slot %}</footer>
</article>
```

`notes/pages/_components/note_card/component.py`:

```python
from notes.models import Note

from next import component

@component.context("preview")
def preview(note: Note, words: int = 12) -> str:
    return " ".join(note.body.split()[:words])
```

`notes/pages/template.djx`:

```jinja
{% for note in notes %}
  {% #component "note_card" note=note words=20 %}
    {% #slot "actions" %}<button type="button">Pin</button>{% /slot %}
  {% /component %}
{% endfor %}
```

The folder name is the component name. Nothing is registered or imported, and the tags need no `{% load %}`.

## Choose the shape

```text
notes/pages/_components/
  badge.djx              simple component, one template and no Python
  note_card/             composite component
    component.djx        the markup
    component.py         optional, values the markup needs
    component.css        optional, linked only on pages that render the card
    component.mjs        optional, the same for JavaScript
    loading.djx          optional, turns every call into a deferred boundary
    error.djx            optional, renders when the component fails
```

Start with `badge.djx` and move to a folder when the component needs Python, CSS or JavaScript, because a simple component has no place for them. [assets-and-javascript.md](assets-and-javascript.md) covers the asset files and [boundaries.md](boundaries.md) covers `loading.djx` and `error.djx`.

## Pass props

A prop is always `name=value`. An unquoted value is an expression and a quoted value is text.

```jinja
{% component "badge" text="Draft" %}
{% component "badge" text=note.title %}
{% component "badge" text="All ({{ notes|length }})" %}
{% component "badge" text=note.title|upper pinned=True count=3 %}
```

`{% component "badge" text="note.title" %}` prints the words `note.title`. Braces inside quotes interpolate, and a string that holds one expression and nothing else passes the value itself, so `items="{{ notes }}"` is the list.

A quoted prop reaches the component unescaped and `{{ text }}` escapes it, so a component never applies `|safe` to a prop. Pass markup through a slot instead.

The names `defer`, `timeout`, `reload` and `delay` belong to the tag and cannot be props. A tag with many props may span several lines.

## Fill slots

The component marks a place with `{% set_slot "name" %}`, or with `{% #set_slot "name" %}fallback{% /set_slot %}`. The caller fills it with `{% #slot "name" %}`.

`notes/pages/_components/panel.djx`:

```jinja
<section class="panel">
  <h2>{{ title }}</h2>
  {{ children }}
  {% if slot_rows %}<ul>{{ slot_rows }}</ul>{% endif %}
</section>
```

`notes/pages/archive/template.djx`, on a page that publishes `notes`:

```jinja
{% #component "panel" title="Archive" %}
  <p>Markup outside a slot arrives as children.</p>
  {% for note in notes %}
    {% #slot "rows" %}<li>{{ note.title }}</li>{% /slot %}
  {% endfor %}
{% /component %}
```

- The content of a slot is also the variable `slot_<name>`, which lets the component test whether the slot has content. An empty `{% #slot %}` hides the fallback and leaves the variable empty.
- A slot written several times keeps every body in order, and a slot inside an untaken `{% if %}` stays unfilled and shows the fallback.
- Slot content and `children` are rendered in the scope of the caller, before the component runs, so they cannot read values from `component.py`.

## Compute values in component.py

`@component.context("key")` works like `@context` on a page. Parameters are filled from props and surrounding template variables by name, from `request: HttpRequest`, and from the markers in [context-and-di.md](context-and-di.md). A default makes a prop optional.

```python
from next import component

VARIANTS = {"primary": "btn btn-primary", "ghost": "btn btn-ghost"}

@component.context("classes")
def classes(variant: str = "primary") -> str:
    return VARIANTS.get(variant, VARIANTS["primary"])
```

Import `component` from `next`. The page decorator `context` in a `component.py` is an error, `next.components.E002`.

Load rows in the page and pass them in. A query inside `component.py` runs once per call, so a list of cards becomes N+1.

A module-level `render(...)` function that returns a string replaces the template and every `@component.context` of that file. Use it only when the whole body is computed, and build the string with `format_html`, because it reaches the page unescaped, unlike the string of a page `render()`.

## Know which component a name finds

- A component in `_components/` is visible to the pages of the directory that holds the folder and of every directory below.
- `_components/` sits inside `pages/`. A folder beside `pages/` is found only when `COMPONENT_BACKENDS` lists it.
- A nearer folder wins over a farther one, and a page tree wins over a shared root.
- Names are resolved from the page under way, for the tags in its layouts and in nested components too. A `badge` in `pages/notes/_components/` therefore replaces the `badge` that the root layout calls, on the pages under `notes/` only.

## Hide a component from some users

`notes/pages/_components/moderation_bar/component.py`:

```python
from next import component

component.permission_required("notes.change_note")
```

A refused user gets an empty string, and the CSS, JavaScript and serialized values of the component stay out of the page. `component.login_required()` is the other declaration, and `obj="note"` checks an object permission on the prop or context value of that name.

This hides markup and protects no endpoint. The action behind the button states its own access, see [access-and-security.md](access-and-security.md).

## Share a UI kit

List a directory in `DIRS`, and its immediate children are visible from the pages, layouts and components of every app. A template outside the page trees, such as `404.html` or one that a Django view renders, finds no component at all, and `check` does not report it.

`config/settings.py`:

```python
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

NEXT_FRAMEWORK = {
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(BASE_DIR / "ui")],
            "COMPONENTS_DIR": "_components",
        }
    ],
}
```

The kit is then `ui/button/component.djx`, `ui/badge.djx` and so on, with no `_components` level inside. To change one component for one app, put a component of the same name in the `_components/` of its page tree. A form field drawn by a kit component is covered in [forms.md](forms.md).

## Gotchas

- An argument that is not `name=value` is dropped without an error. `{% component "button" disabled %}` and `data-id=5` pass nothing, so write `disabled=True` and `note_id=5`.
- A component sees every variable of the call site. A kit component that reads an optional `title` picks up the `title` of the page when the caller omits the prop, so pass `title=""` or choose a specific name.
- An unknown name does not fail the page. With `DEBUG` on it leaves the HTML comment `next: component`, and in production it renders nothing. `manage.py check` reports it as `next.components.E016`.
- A `component.py` that raises on import makes the component render as an empty string in production, because its access rules are unknown. `next.components.E013` names the error.
- `@component.context` without a key merges the returned dict into the scope and raises `ComponentContextConflictError` when a key equals a passed prop. Always give a key.
- A slot whose name the component does not declare disappears without an error, so compare the names when content is missing.
- `{% #slot %}` inside an included template fills nothing. It renders in place as part of `children`, so write slots directly in the component body.
- A component that wraps another forwards a slot with `{% #slot "content" %}{% set_slot "content" %}{% /slot %}`. The inner fallback never shows then, because the slot counts as filled even when it is empty.

## Verify

`tests/test_note_card.py`:

```python
from notes.models import Note

from next.testing import render_component_by_name

def test_note_card_shortens_the_body() -> None:
    html = render_component_by_name(
        "note_card",
        at="notes/pages/template.djx",
        props={"note": Note(pk=1, title="First", body="one two three"), "words": 2},
    )
    assert "First" in html
    assert "one two" in html
    assert "three" not in html
```

`at` is the template the name is looked up from, relative to the directory pytest runs in, normally the project root. The helper raises `LookupError` when no component of that name is visible from there. Pass `request=` when the component reads the request.

`uv run python manage.py check` finds unknown names, duplicate names and modules that fail to import.

## Read more

- [Components](https://next-dj.readthedocs.io/en/stable/content/topics/components.html)
- [Build a composite component](https://next-dj.readthedocs.io/en/stable/content/howto/build-a-composite-component.html)
- [Share components across projects](https://next-dj.readthedocs.io/en/stable/content/howto/share-components-across-projects.html)
- [Test a component in isolation](https://next-dj.readthedocs.io/en/stable/content/howto/test-a-component-in-isolation.html)
