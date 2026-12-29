# Feature flags admin

A small feature-flag console built on **next-dj**. Toggle flags in an admin panel and watch them gate content on a demo page. Values live in `LocMemCache` with a `post_save` receiver invalidating each entry once the write commits, and every page render bumps a counter so you can see the `page_rendered` signal firing in real time.

The example focuses on the signal / receiver / cache layer of the framework: a composite component with a Python `render()` that returns empty to hide gated content, a custom DI provider that resolves a `Flag` by name, a bulk-toggle form whose view-level `check_permissions` hook is gated by a feature flag and whose success redirect and flash use the declarative `success_url` / `success_message` contract, a nested admin layout, and four kinds of receiver (`post_save` / `post_delete` for cache invalidation, `page_rendered` and `component_rendered` for metrics, `form_access_denied` for the gated action).

## What you will see

| URL | Description |
| --- | --- |
| `/` | Two columns: enabled flags on the left, disabled on the right. |
| `/admin/` | Bulk-toggle form, gated by the `admin_writes` flag. Each row shows a live "on/off" preview component, and a success banner confirms each save. |
| `/admin/metrics/` | Three counters: per-page renders from `page_rendered`, `feature_guard` renders from `component_rendered`, and permission denials from `form_access_denied`. |
| `/demo/` | `feature_guard` components for three demo flags. Out of the box only `beta_checkout` is on, so it is the only block that renders. |

## How to run

```bash
cd examples/feature-flags
uv run python manage.py migrate        # schema only
uv run python manage.py seed_demo      # the four demo flags
uv run python manage.py runserver      # http://127.0.0.1:8000/
uv run pytest
```

Tailwind loads via the Play CDN in [`frame/layout.djx`](frame/layout.djx). No Node, no build step.

`seed_demo` writes four flags from [`flags/demo.py`](flags/demo.py), so no page is empty on the first request:

| name             | label          | start state |
| ---------------- | -------------- | ----------- |
| `beta_checkout`  | Beta checkout  | on          |
| `dark_sidebar`   | Dark sidebar   | off         |
| `ai_suggestions` | AI suggestions | off         |
| `admin_writes`   | Admin writes   | on          |

`admin_writes` gates the bulk-toggle action and ships **on**, so the one interactive button of the example works straight after `seed_demo`. Switching it off is what the guard demonstrates. Uncheck `admin_writes` on `/admin/`, save, and the next submit comes back as `403` because the form just closed its own gate. See section 7 for the `check_permissions` hook. To reopen the gate, edit the row outside the form and restart the server so the per-process `LocMemCache` starts cold:

```bash
uv run python manage.py shell -c "
from flags.models import Flag
gate = Flag.objects.get(name='admin_writes')
gate.enabled = True
gate.save(update_fields=['enabled', 'updated_at'])
"
```

## Walking the code

### 1. Two page roots and the app layout

[`config/settings.py`](config/settings.py) wires both backends through `NEXT_FRAMEWORK`:

```python
NEXT_FRAMEWORK = {
    "PAGE_BACKENDS": [
        {
            "BACKEND": "next.urls.FilePageBackend",
            "APP_DIRS": True,
            "DIRS": [str(BASE_DIR / "frame")],
            "PAGES_DIR": "pages",
        }
    ],
    "COMPONENT_BACKENDS": [
        {
            "BACKEND": "next.components.FileComponentsBackend",
            "DIRS": [str(SHARED_DIR / "_components")],
            "COMPONENTS_DIR": "_components",
        }
    ],
}
```

The router walks the project-level root [`frame/`](frame/), whose `layout.djx` is the outer envelope, and the `pages/` tree of every installed app, so the pages themselves live in [`flags/pages/`](flags/pages/). Components resolve from the `_components/` folders inside that tree and from the shared kit. The rest of the app keeps the canonical layout as well, with the DI provider and the named dependency in [`flags/deps.py`](flags/deps.py) and every receiver in [`flags/signals.py`](flags/signals.py), both imported by the framework at startup, so [`FlagsConfig`](flags/apps.py) has no `ready()`. The two directory names stay settings, so a project that already has its own keeps them.

### 2. `Flag` model and cache-through lookup

[`flags/models.py`](flags/models.py) holds a tiny `Flag(name, label, description, enabled, updated_at)` table, filled by `seed_demo` with the four rows listed above. [`flags/cache.py`](flags/cache.py) wraps the model with a read-through `LocMemCache` layer:

```python
def get_cached_flag(name: str) -> Flag | None:
    key = _key(name)
    cached = cache.get(key)
    if cached == MISSING_SENTINEL:
        return None
    if cached is not None:
        return cached
    try:
        flag = Flag.objects.get(name=name)
    except Flag.DoesNotExist:
        cache.set(key, MISSING_SENTINEL, FLAG_CACHE_TTL)
        return None
    cache.set(key, flag, FLAG_CACHE_TTL)
    return flag
```

The sentinel for "flag does not exist" (`"__missing__"`) is stored the same way as a hit. That way a repeated lookup for a typo-ed flag name never re-queries the database until the cache invalidates.

### 3. DI provider: `DFlag[Flag]`

[`flags/deps.py`](flags/deps.py) registers a generic marker and a resolver that reads the flag name from two places:

```python
class DFlag[T](DDependencyBase[T]):
    __slots__ = ()


def _fetch_flag(model_cls, context):
    name = context.url_kwargs.get("name") or context.context_data.get("flag_name")
    if not name:
        raise LookupError(...)
    return get_cached_flag(str(name)) or model_cls(name=str(name), enabled=False)


class FlagProvider(RegisteredParameterProvider):
    def can_handle(self, param, _context):
        return self.static_can_handle(param)

    def static_can_handle(self, param):
        return get_origin(param.annotation) is DFlag

    def resolve(self, param, context):
        (model_cls,) = get_args(param.annotation)
        return _fetch_flag(model_cls, context)

    def compile_resolve(self, param):
        (model_cls,) = get_args(param.annotation)
        return partial(_fetch_flag, model_cls)
```

`static_can_handle` answers from the annotation alone, so the resolver claims the parameter while it compiles the injection plan for a callable and `can_handle` never runs again per request. `compile_resolve` is the hook the compiler then asks for exactly that parameter: it reads the model out of the annotation once per plan and hands back the call the plan replays with the resolution context alone. Both paths go through `_fetch_flag`, so the compiled filler and a direct `resolve` can never drift apart.

Two call sites drive the same provider:

- **Pages / URL kwargs**: not used here, but the pattern `pages/admin/flags/[name]/` would resolve `flag: DFlag[Flag]` from `context.url_kwargs["name"]`. Mirrors the `DLink[Link]` pattern from the URL shortener example.
- **Components / template props**: the `feature_guard` component is called as `{% component "feature_guard" flag_name="beta_checkout" %}`, and the literal string flows into the component's template context. The provider reads `context.context_data["flag_name"]`.

When the flag does not exist, the provider returns a **disabled placeholder** (`Flag(name=..., enabled=False)`) instead of `None`. Guard components can then blindly check `flag.enabled` without three-way `None` logic at every usage site. It is a deliberate choice. A `None` would force every call site to handle a ternary (on / off / unknown), and "unknown" is always treated as off here.

The component modules never start with `from __future__ import annotations`, the rule every DI-inspected module in this repository follows, and they import `Flag` and `DFlag` at runtime. The resolver does evaluate string hints through `get_type_hints`, but a single name it cannot evaluate, such as a marker or a model imported only under `if TYPE_CHECKING`, drops the whole callable back to its raw annotations, where `get_origin` sees a string and the marker's provider never claims the parameter. A provider that claims it by name, such as a URL kwarg of the same name, then fills it, and with none the call raises `UnansweredParameterError`, which `manage.py check` reports ahead as `next.deps.E008` wherever it knows every name the callable can receive.

### 4. Composite `feature_guard`: Python `render()` returns empty to hide

[`flags/pages/_components/feature_guard/component.py`](flags/pages/_components/feature_guard/component.py) has no `component.djx`. It is a pure-Python composite:

```python
def render(flag: DFlag[Flag]) -> str:
    if not flag.enabled:
        return ""
    return _BANNER.render(Context({"flag": flag, "label": ..., "description": ...}))
```

`CompositeComponentRenderer` detects the `render` attribute on `component.py`, resolves `flag` through the DI chain above, and replaces the `{% component ... %}` tag with whatever `render()` returns. An empty string means the component is invisible, with no wrapper `<div>`, no comments, and no whitespace in the output. This is the cleanest way to gate content server side.

The HTML is a pre-parsed `django.template.Template`. Django's auto-escape handles `flag.name`, `flag.label`, and `flag.description`, so the same values could come from user input with no extra `escape()` calls. Never register a loader or component that returns user-supplied HTML without this guarantee.

### 5. Composite `toggle_preview`: template + `@component.context`

The admin form uses a second composite to show an "on / off" badge next to every row. It takes the template path instead of the Python-render path because the badge has no conditional logic around whether to render at all:

```python
# _components/toggle_preview/component.py
@component.context("state")
def state(flag: DFlag[Flag]) -> dict[str, str]:
    if flag.enabled:
        return {"label": "on", "classes": "bg-emerald-100 text-emerald-800"}
    return {"label": "off", "classes": "bg-slate-100 text-slate-600"}
```

```djx
{# _components/toggle_preview/component.djx #}
<span class="inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium {{ state.classes }}">
  {{ state.label }}
</span>
```

Two composites, two render strategies. `CompositeComponentRenderer` prefers `render()` when present, otherwise it loads the sibling `component.djx` and evaluates `@component.context` callables before rendering. Both paths share the DI chain, so `flag: DFlag[Flag]` works identically in each.

The [`flag_toggles`](flags/pages/_components/flag_toggles/component.djx) component of the next section loops over the options of the form field and calls `{% component "toggle_preview" flag_name=option.value %}` per row. The value of an option is the name of its flag, so `DFlag[Flag]` resolves through the `flag_name` prop.

### 6. Bulk-toggle form

[`flags/pages/admin/page.py`](flags/pages/admin/page.py) declares a single self-registering `BulkToggleForm` (auto-name `bulk_toggle_form`, rendered with `{% form "bulk_toggle_form" %}`) handling a group of checkboxes. `on_valid` hands the submitted names to `set_enabled_flags` in [`flags/services.py`](flags/services.py):

```python
class BulkToggleForm(Form):
    enabled_names = forms.ModelMultipleChoiceField(
        queryset=services.all_flags(),
        to_field_name="name",
        required=False,
        widget=FlagCheckboxes("flag_toggles"),
    )

    class Meta:
        success_url = page_reverse_lazy("admin")
        success_message = "Flag toggles saved."

    @classmethod
    def get_initial(cls) -> dict[str, list[Flag]]:
        return {"enabled_names": services.flags_in_state(enabled=True)}

    def on_valid(self, request: HttpRequest) -> ActionAnswer:
        chosen = self.cleaned_data["enabled_names"]
        services.set_enabled_flags(enabled_names=[flag.name for flag in chosen])
        return super().on_valid(request)
```

Details worth noting:

- `services.all_flags()` returns a queryset, and Django copies it for every form, so the field reflects the current set of flags on every request. `to_field_name="name"` keeps flag names on the wire instead of primary keys.
- `get_initial` ticks the flags that are on, so no template compares a row with the stored state.
- The write and every read of the pages live in `flags/services.py`, since a page tree reads through `visible_to(...)` or a function of `services.py` and writes through a form or a service. Flags have no owner to narrow them by, so the pages ask the service functions.
- Only **changed** flags are saved. Untouched rows do not fire `post_save`, so the cache-invalidation receiver invalidates nothing unless there is a real state transition.
- The redirect and the flash come from the declarative success contract. `Meta.success_url` and `Meta.success_message` let the overridden `on_valid` end with `super().on_valid(request)` instead of a hand-built `HttpResponseRedirect`. The base method redirects to the URL `page_reverse_lazy("admin")` resolves once the URLconf is ready, and flashes "Flag toggles saved." through Django's messages framework. The admin template calls the shared `flash_messages` component, which drains the queue and maps each level tag onto an `alert` variant.
- One rendered form saves once. Boxes ticked on a page the visitor went back to are refused, and the template prints that reason from `form.non_field_errors` above the checkboxes. The page comes back with those boxes and a new number, so the next press saves them.

The rows are drawn by the widget. `FlagCheckboxes` is a `ComponentCheckboxSelectMultiple` that overrides one Django method, `create_option`, where the choice still carries its row as `value.instance`:

```python
class FlagCheckboxes(ComponentCheckboxSelectMultiple):
    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        flag = value.instance
        option["label"] = flag.label
        if flag.description:
            option["attrs"]["title"] = flag.description
        return option
```

`flag_toggles` receives the result as `options` and walks it. `{{ option.attrs_html }}` prints every attribute of a checkbox escaped, the `id`, the `checked` mark and the `title` among them, and `{{ option.attrs.title }}` prints the same description under the label. The `<label>` wraps the checkbox and its text, so a click anywhere on it toggles the flag. The page template hands the field to the shared `field` component with `use_fieldset=form.enabled_names.use_fieldset`, which draws a `<fieldset>` and a `<legend>`, so the group has an accessible name. A forged name fails the field, and the same `field` component prints the error.

### 7. Flag-gated `check_permissions`: a feature flag guards the action

A second flag controls whether the bulk-toggle action may run at all. The form declares a view-level `check_permissions` classmethod that the dispatcher resolves with dependency injection, exactly like `get_initial`. It runs after the static guard and before binding, and injects the flag service through `Depends`:

```python
class BulkToggleForm(Form):
    @classmethod
    def check_permissions(cls, flags: FlagService = Depends("flag_service")) -> None:
        if not flags.is_enabled(WRITE_GATE_FLAG):
            raise PermissionDenied
```

`WRITE_GATE_FLAG` is `"admin_writes"`. The seed ships it enabled, so the first POST passes the hook, saves, and redirects. Turn the row off (or delete it) and the hook raises `PermissionDenied`, the action returns `403`, and no flag is touched. The gate uses the example's own flag mechanism, the same `Flag` rows and the same read-through cache, so toggling the gate is itself an ordinary flag edit.

[`flags/deps.py`](flags/deps.py) registers the injected service as a named dependency:

```python
@current_resolver().dependency("flag_service")
def flag_service() -> FlagService:
    return FlagService()
```

`FlagService.is_enabled(name)` reads through `get_cached_flag`, so the gate check shares the same LocMemCache layer as everything else. The hook declares only what it reads, here a single `Depends("flag_service")` parameter. It could equally take `request` or a captured URL kwarg.

The return contract mirrors a Django permission check. `None` or `True` allows. `False` or a raised `PermissionDenied` denies with `403`. Returning an `HttpResponse` ends the dispatch before the handler runs, which is the seam for redirecting to an upgrade page instead of a bare `403`. A form the runtime sent gets such a redirect as a `visit` operation marked `refused`, so the page leaves for the target and the outcome of the submit still reads `error`. Without the runtime the redirect stays a redirect, and a response that redirects nowhere goes out as the hook built it. Any other return type raises `TypeError`.

A denial emits `next.signals.form_access_denied` with `action_name`, `uid`, `request`, `layer` (`"view"` here), and `reason` (`"raised"` for the `PermissionDenied` path). The `_count_access_denied` receiver in [`flags/signals.py`](flags/signals.py) bumps a counter, and the `/admin/metrics/` page surfaces it as a stat card next to the render counters.

The flag is the one rule on the action. The example signs nobody in, so [`flags/pages/admin/page.py`](flags/pages/admin/page.py) declares `page.public()`, the statement that the action is open to every visitor on purpose, and `manage.py permissions` lists it as `public`. `manage.py check` reports `next.forms.W018` for an action nothing guards only in a project that declares access, and the declaration itself is that guard.

### 8. Receivers: `post_save`, `post_delete`, `page_rendered`, `component_rendered`

[`flags/signals.py`](flags/signals.py) wires its database and render receivers at app ready time:

```python
@receiver(post_save, sender=Flag)
def _invalidate_on_save(instance: Flag, **kwargs) -> None:
    transaction.on_commit(partial(invalidate_flag, instance.name))


@receiver(post_delete, sender=Flag)
def _invalidate_on_delete(instance: Flag, **kwargs) -> None:
    transaction.on_commit(partial(invalidate_flag, instance.name))


@receiver(page_rendered)
def _count_page_render(file_path: Path, **kwargs) -> None:
    record_render(_page_key(file_path))


@receiver(component_rendered)
def _count_feature_guard(info: ComponentInfo, **kwargs) -> None:
    if info.name != "feature_guard":
        return
    record_event(GUARD_EVENT)
```

`record_render` and `record_event` in [`flags/metrics.py`](flags/metrics.py) count through `CacheCounters` from the shared kit ([`next_dj_examples_shared/counters.py`](../_shared/next_dj_examples_shared/counters.py)), one store for the per-page render counters and one for the two event counters. The store seeds a counter with `cache.add`, increments it with `cache.incr`, and keeps the index of its keys under one lock.

Django sends `sender` as a keyword like every other argument, so a receiver that does not use it simply lets `**kwargs` absorb it and declares only the fields it reads.

The two database receivers keep the cache behind the database, never ahead of it. Each hands the invalidation to `transaction.on_commit`, so the entry is dropped once the write is visible to other connections. Dropping it inside the transaction would open a window: a concurrent request misses the cache, reads the row as it was before the commit, and caches that stale value for the whole TTL, which for the `admin_writes` gate means a gate switched off stays open for five minutes. A save that rolls back drops nothing. Outside a transaction `on_commit` runs at once. The integration suite runs under `django_db(transaction=True)`, so each request commits as it does under `runserver`, and `TestInvalidationWaitsForTheCommit` pins all three cases. Every receiver declares the arguments it reads with their real types, `Flag`, `Path`, `ComponentInfo`, so a signal payload that changes shape fails at the first send instead of counting nothing.

`page_rendered` is a `next.pages.signals` signal, not a Django one. It fires at the end of every page render and carries the full `file_path` of the `page.py` that produced it. Because every page file is named `page.py`, the receiver derives the key from the directory segments _under_ `PAGES_ROOT`, the app's own `pages/` directory. The root page becomes `"/"`, `admin/page.py` becomes `"admin"`, and `admin/metrics/page.py` becomes `"admin/metrics"`. The `/admin/metrics/` page reads the counters through `render_counts()`, and because the signal fires _after_ rendering, the metrics page's own entry only appears on the next visit.

`component_rendered` is the components-area counterpart, sent from `next.components` once per component render with the `ComponentInfo` in `info`. `_count_feature_guard` filters on `info.name` and bumps a second counter. The signal fires after the render regardless of what came back, so a `feature_guard` whose `render()` returned an empty string still counts. The number answers how often the gate was consulted, not how often it let something through. `/admin/metrics/` shows it as a stat card beside the per-page table.

### 9. Shared `nav_link` component: active state from the framework's marks

Same pattern as the other examples, with no duplication and no manual "current page" flags. The header links fill the `nav` slot of the shared `app_shell`, which renders `<nav aria-label="Main">`, and the subnav sits inside the shared `nav` component. The framework marks each anchor inside a navigation container on every full page: `aria-current="page" data-next-current="page"` on a link to the current path and `data-next-current="ancestor"` on a link to a segment prefix of it.

The shared [`nav_link`](../_shared/_components/nav_link/component.py) styles those marks through `aria-[current=page]:` and, on the `bar` variant, `data-[next-current=ancestor]:`. The header "Admin" link therefore reads as current on `/admin/` and on `/admin/metrics/` with no extra argument, while "Active" points at `/`, which is never an ancestor. The subnav uses the `tabs` variant, which styles the current page alone, so "Flags" stays dim on `/admin/metrics/`.

### 10. URL names from the file router

| File                          | URL               | Name                      |
| ----------------------------- | ----------------- | ------------------------- |
| `pages/page.py`               | `/`               | `next:page_`              |
| `pages/admin/page.py`         | `/admin/`         | `next:page_admin`         |
| `pages/admin/metrics/page.py` | `/admin/metrics/` | `next:page_admin_metrics` |
| `pages/demo/page.py`          | `/demo/`          | `next:page_demo`          |

The bulk-toggle action is mounted at the framework's action URL. Tests use `NextClient.post_action("bulk_toggle_form", {...}, origin="/admin/")` instead of a hardcoded path, and `origin` names the page whose form a browser submits.

### 11. Tab titles and a `noindex` admin

[`frame/layout.djx`](frame/layout.djx) calls the shared `page_head` component without a title, and the component renders the builtin `{% metadata %}` tag. `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` in [`config/settings.py`](config/settings.py) supplies the template `{title} · {site_name}` and the `default` that the flag board at `/` renders as-is, and `NEXT_FRAMEWORK["SITE"]["NAME"]` fills `{site_name}`. Every other panel names itself with a one-line dict in its `page.py`, and [`pages/admin/page.py`](flags/pages/admin/page.py) adds a robots directive to it:

```python
metadata: MetadataDict = {"title": "Flag admin", "robots": {"index": False}}
```

A dict is inherited by every page below it, so [`admin/metrics/page.py`](flags/pages/admin/metrics/page.py) declares only `{"title": "Metrics"}` and still renders `<meta name="robots" content="noindex">`. The toggle form and the render counters are operator screens with nothing a search engine should rank. `/demo/` is titled `Guard demo` and stays indexable like the board. One parametrized integration test pins all four titles and where the robots tag appears.

## Gotchas

### `DFlag` needs the annotation at runtime

`FlagProvider.static_can_handle` decides from the annotation, so a module that declares `flag: DFlag[Flag]` must not start with `from __future__ import annotations` and must import both names at runtime. The resolver does evaluate string hints through `get_type_hints`, but a single name it cannot evaluate, such as a marker or a model imported only under `if TYPE_CHECKING`, drops the whole callable back to its raw annotations, where `get_origin` sees a string and the marker's provider never claims the parameter. A provider that claims it by name, such as a URL kwarg of the same name, then fills it, and with none the call raises `UnansweredParameterError`, which `manage.py check` reports ahead as `next.deps.E008` wherever it knows every name the callable can receive.

### `{% component %}` props resolve against the template context

`{% component "feature_guard" flag_name="beta_checkout" %}` passes the literal `"beta_checkout"`. Inside a loop, use the parent variable binding instead: `flag_name=option.value` resolves to the loop-iteration value because Django evaluates the expression during template rendering. The `flag_toggles` component uses this pattern.

### `manage.py check` enforces the "one body source" rule

A page with both `render()` and `template.djx` emits `next.pages.W003`. If a page has none of (render / template attribute / registered loader that matches), `next.pages.E005` fails. Every page in this example declares exactly one body source. The `page.py` modules all ship `template.djx` siblings and no `template` attribute.

### `deps` and `signals` load once the app registry is ready

The framework imports `flags.deps` and `flags.signals` from its own `ready()`, after every app has loaded, so `FlagsConfig` declares none. Importing them from `flags/__init__.py` instead would run before the app registry is populated, and `@receiver(post_save, sender=Flag)` would crash looking up `Flag`.

## Further reading

- [next/components/renderers.py](../../next/components/renderers.py): `CompositeComponentRenderer` and the render-function branch used by `feature_guard`.
- [next/deps/resolver.py](../../next/deps/resolver.py): how DI providers are instantiated lazily and iterated per parameter.
- [next/deps/providers.py](../../next/deps/providers.py): `RegisteredParameterProvider` base and auto-registration.
- [next/pages/signals.py](../../next/pages/signals.py): `page_rendered` payload documentation.
- [next/forms/manager.py](../../next/forms/manager.py): form-action registration, dispatch, and the CSRF + form-class contract.
- [next/forms/dispatch/permissions.py](../../next/forms/dispatch/permissions.py): where `check_permissions` runs in the dispatch sequence and how its return is normalised into an allow, a `403` or the response of the hook.
- [next/pages/metadata/](../../next/pages/metadata/): the metadata chain that folds the panel dicts of section 11.
- [next/signals.py](../../next/signals.py): aggregate re-export covering every signal the framework emits, including `page_rendered` and `form_access_denied`.
