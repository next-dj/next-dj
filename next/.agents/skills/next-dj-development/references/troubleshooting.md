# Troubleshooting

Read this file when a command, a page or a form fails, or when `manage.py check` prints a code.

## Diagnose in this order

1. `uv run python manage.py check --tag next` imports every page and component and compiles every page with its layouts. Fix what it prints first, because one broken `page.py` explains many symptoms. A syntax error in a component template, `loading.djx` or `error.djx` shows up only on render.
2. `uv run python manage.py routes` shows whether the page exists, its real URL and its URL name.
3. `uv run python manage.py permissions /notes/1/` shows the access rule of one address and which file each part comes from.
4. The server log holds the traceback of a contained failure together with a digest. Print `{{ error.digest }}` in `error.djx` to show the same digest on the page.

## Look up a check code

A code such as `next.forms.W019` is documented in the installed package, in the `codes.py` of the area its second part names. The text under the constant states the exact condition.

```bash
grep -rn -A 10 '"next.forms.W019"' "$(uv run python -c 'import next; print(next.__path__[0])')" --include=codes.py
```

The same text is on the [system checks page](https://next-dj.readthedocs.io/en/stable/content/ref/system-checks.html). Do not add a code to `SILENCED_SYSTEM_CHECKS` to finish a task. Fix the cause, or tell the user why the check does not apply.

## Setup

| Symptom | Cause and fix |
| --- | --- |
| `next.apps.E005`, or `Invalid block tag` on `{% form %}` or `{% component %}` | No `TEMPLATES` entry uses `next.templates.NextTemplates`. |
| `next.apps.E008`, or an `admin:` name does not reverse | `"next"` stands above `django.contrib.admin`. Move it below. |
| `next.assets.E011`, or co-located CSS and JS answer 404 | `next.assets.NextStaticFilesFinder` is missing from `STATICFILES_FINDERS`. |
| `next.pages.E009` | The `request` context processor is missing. |
| Every page answers 404, or `/` shows the welcome page of Django | `include("next.urls")` is missing from the root URLconf, or an entry above it matches everything. |

## Pages and layouts

| Symptom | Cause and fix |
| --- | --- |
| One page answers 404 | The directory has neither a `page.py` with a body nor a `template.djx`. A `layout.djx` alone routes nothing. Check that the app is in `INSTALLED_APPS`. |
| `PageModuleImportError`, `next.pages.E007` | `page.py` raises on import. The message of the check and the log name the original exception. |
| The page renders without the layout, `next.pages.W001` | The layout has no `{% template %}`. |
| A value is empty in a page below | The ancestor `@context` lacks `inherit_context=True`. |
| A value is empty although the callable returns it | A context processor owns the same key and wins. Rename the key. |
| `registers two @context callables`, `registers two @component.context callables` | One `page.py` or `component.py` gives a key twice, or has two callables without a key. Give each callable its own key. |
| `next.pages.E010` | A `@context` without a key. Give it one. |
| `NoReverseMatch` for `next:page_…` | The converter is part of the name, as in `page_notes_int_note`. Copy the name from `manage.py routes`. |
| `next.urls.E007` | Two trees serve one path. Rename a directory or mount one tree under a prefix. |

## Parameters

| Symptom | Cause and fix |
| --- | --- |
| `UnansweredParameterError`, `next.deps.E008` | Nothing fills the parameter. Look for a typo, a missing marker or a type that is imported only under `TYPE_CHECKING`. When `check` prints nothing, the call of a component omits a prop. |
| `UnknownDependencyError` | No `deps.py` of an installed app registers the name. |
| `DependencyCycleError` | Two dependencies ask for each other. The message prints the chain. |
| `PageContextCycleError`, `next.pages.E063`, `ComponentContextCycleError`, `next.components.E018` | Two context callables of one file take each other's key. Drop one of the reads. In `page.py`, write `DUrl[int]` for a parameter that means a URL segment. |
| `next.pages.W034` | An `inherit_context=True` callable takes a key that its file publishes without `inherit_context=True`. Add the argument there too. |
| A `DUrl` parameter is `None` | The segment has another name than the parameter. Write `DUrl["id", int]`. |
| `AsyncCallableError`, `next.pages.E049` in `page.py`, `next.components.E015` in `component.py` | An action handler or a form hook is `async def`. Make it synchronous. In `forms.py` the error stops every `manage.py` command. |
| `next.deps.E001` | The model under `DObject` has no `visible_to` on its default manager. |

## Forms

| Symptom | Cause and fix |
| --- | --- |
| 403 on every POST, `next.forms.W019` | The form lives outside the page tree and states no access. Add `Meta.login_required`, `Meta.permission_required` or `Meta.public`. |
| 403 on some POSTs | A stale CSRF token, a missing permission, or an object permission that refuses the row. |
| 403 on a hand-written form | `{% csrf_token %}` is missing. Add it, or use `{% form %}`. |
| 400 on POST | `_next_form_origin` is missing or does not resolve, or the page it names hides its row from this user. Render the form through `{% form %}`, and pass `origin=` in a test. |
| The handler you edited never runs | A form of the same name is declared in the `page.py` of that page and wins over the one in `forms.py`. Keep one. |
| 500 with `IntegrityError` on a valid form | A `ModelForm` skips a unique constraint that names a field outside `Meta.fields`, such as `owner`. Call `self.instance.full_clean()` before `self.save()`. |
| A valid form comes back without a reason | A repeat of a spent form or a refusal of the action reports among the non-field errors. Print `{{ form.non_field_errors }}` in a form laid out by hand. |
| The visitor lands on the success page and the row is missing | The action caught a database error around a bare save, so its transaction rolled back. Look for a warning of `next.forms.dispatch`, and catch the error outside a `transaction.atomic()` block. |
| Every press says "already been submitted" | The page keeps the hidden `_next_form_number` of the first press. Replace the whole `<form>` and not its fields alone. |
| 400 with `_next_form_number must be` | A script sends a number of its own that is not 16 to 128 characters from `[A-Za-z0-9-]`. |
| A wizard step comes back or restarts without a reason | Another tab changed the answers or finished the wizard, and the template hides why. Print `{{ form.non_field_errors }}` in the form and `messages` in the layout. |
| POST redirects to the login page | The guard works as declared and the visitor is anonymous. |
| The page renders again without errors or a redirect | The overridden `on_valid` returned `None`. Return a response or call `super().on_valid(request)`. |
| The edit form is empty | Add `Meta.instance_from_url`. A `@context("form")` value never reaches the tag. |
| `next.forms.E026` | `instance_from_url` needs `visible_to` on the model manager and a registered `scope` dependency. |
| `FormActionNotFoundError`, `next.forms.E027` | The name is misspelled, or it belongs to the `page.py` of another page. |

## Components and assets

| Symptom | Cause and fix |
| --- | --- |
| A component is missing from the page, `next.components.E016` | The name does not resolve from this template. Under `DEBUG` the HTML holds a comment that starts with `next: component`. Check the folder name and that `_components/` is inside the page tree. |
| A component raises under `DEBUG` and renders nothing without it, `next.components.E013` | `component.py` raises on import. |
| A prop prints its own expression | `title="note.title"` is text. Write `title=note.title`. |
| CSS or JS is not loaded | The layout lacks `{% collect_styles %}` or `{% collect_scripts %}`, or the file name is not one the framework collects, such as `component.css` and `component.mjs`. See [assets-and-javascript.md](assets-and-javascript.md). |
| A script works once and stops after a click on a link | It waits for `DOMContentLoaded`. Use `Next.partial.onMount`. |

## Partial rendering and boundaries

| Symptom | Cause and fix |
| --- | --- |
| Zone request answers 400 `unknown zone` | The name differs, or the zone sits inside a `{% for %}`, `{% if %}` or `{% has_perm %}` of the page. Move the condition inside the zone. |
| Zone request answers 400 `zone in dynamic body` | The page body comes from `render`. Use a `template.djx`. |
| Zone request answers 409 | The assets changed after a deploy. The client loads the page again by itself, and after a pause once more when an old process answered. |
| `next:stream-state` is `closed` while its container is on a visible page | The server refused the stream. The stream page answered a 4xx such as a 403, or its `authorize` function did not return `True`. See [realtime.md](realtime.md). |
| The whole page reloads instead of the zone | `data-next-target` names another zone, or the layout has no `{% collect_scripts %}`. |
| A zone keeps its old content and its wrapper carries `data-next-error` | A refresh or a poll met an error such as a 403, a 404 or a 500, which leaves the page in place. The network panel shows the status. |
| A script inside a patch does not run | Patches drop `<script>`. Move the code to a co-located file. |
| A modal link opens the full page, and the log shows a 400 | `data-next-layer` names a zone that neither the intercept template nor the target page declares, see [partial-rendering.md](partial-rendering.md). |
| A script is blocked because of its MIME type | The web server sends `.mjs` as `text/plain`, see [production.md](production.md). |
| The loading state never shows | The server assembles the page whole, for example a sync worker, or a proxy compresses or buffers the page. See [boundaries.md](boundaries.md). |

## Inspect one callable

`resolve_call` shows what the resolver passes to a function. It needs the `testing` extra and runs in `manage.py shell` or a test.

```python
from next.testing import resolve_call
from next.urls import DUrl

def probe(note_id: DUrl["id", int]):
    return None

print(resolve_call(probe, url_kwargs={"id": "1"}))
```

## Read more

- [Troubleshooting](https://next-dj.readthedocs.io/en/stable/content/faq/troubleshooting.html), the full catalogue
- [System checks](https://next-dj.readthedocs.io/en/stable/content/ref/system-checks.html)
- [Usage questions](https://next-dj.readthedocs.io/en/stable/content/faq/usage.html)
