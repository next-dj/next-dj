# Observability dashboard

A self-hosted dashboard that watches the framework from the inside. Signals from nine framework subsystems land in twenty-one receivers, accumulate in an in-process counter store, and surface in a table, a Chart.js bar chart, or a React sparkline. Five more receivers turn the realtime signals into Prometheus series behind a `/metrics/` endpoint. Nothing here monkey-patches the framework, every hook is a documented extension point.

The page tree is `obs/pages/`. The components live next to the pages that use them. The `JSON_SERIALIZER` setting points at a custom class. Two pages declare their CDN dependencies through page-level `scripts = [...]` lists so the framework collects them, dedupes them, and emits them through `{% collect_scripts %}` ahead of every widget's co-located file. One of those lists also holds a staticfiles name beside a vendor URL, and an opt-in profile runs the project on `ManifestStaticFilesStorage` so the name picks up a content hash the hardcoded path never would. Two co-located widgets read `window.Next.context.<key>`, the sparkline through a per-decorator serializer override that wraps the payload in a versioned envelope, the bar chart flat through the global default. The entire frontend arrives from CDNs, so the dashboard runs without `npm`. The asset collector picks up `.css`, `.js`, and `.jsx` files, the last through a custom `BabelJsxBackend` that emits `<script type="text/babel">` tags.

## What you will see

| URL | Description |
| --- | --- |
| `/` | Overview with five headline counters in a polling zone, a React sparkline, a busiest-pages widget that fetches itself once the page loads, and a render-latency table that streams in behind its `loading.djx` and whose `error.djx` stands in for it alone when the counter store loses half of a pair, and a flush history read only once its button is pressed. |
| `/stats/` | Live page with the Chart.js bar chart and the window filter. `?window=1m`, `?window=5m`, and `?window=1h` each re-aggregate over real minute buckets. |
| `/stats/pages/` | Per-page render counts and mean render times, a page boundary whose table streams in under the stats tabs. |
| `/stats/components/` | Per-component render counts. |
| `/stats/forms/` | Action dispatch, validation-failure and refusal counts, a refusal being a submission turned down for a reason its form does not check, a `ValidationError` from `on_valid` or a repeat of a spent form, and the commit and rollback hooks that raised. |
| `/stats/assets/` | Asset, dedup, and HTML-injection totals. |
| `/realtime/` | Live streams per transport, publications, upstream nudges, and unsubscribes by reason, read back from the Prometheus registry. The page holds its own topic stream, so opening it moves the numbers it shows. |
| `/realtime/stream/` | The `TopicStream` of the `obs:pulse` topic the realtime page subscribes to, over a WebSocket under ASGI and over SSE otherwise. |
| `/metrics/` | The Prometheus exposition, a page outside the next.dj protocol. Open under `DEBUG`, a 404 otherwise, and a bearer token once `OBS_METRICS_TOKEN` is set. |
| `POST` to `window_filter_form` | Re-aggregates under the chosen window. A partial apply from `/stats/` moves the address bar to `?window=...`, morphs the `live-totals` zone plus the `stats-window` heading label rendered for that address, and emits the custom `metric-pulse` verb. Otherwise it redirects to the same address. |
| `POST` to `auto_refresh_form` | Picks the overview auto-refresh, `off`, `5s` or `30s`. A partial apply from `/` morphs the `overview-totals` zone under the new interval or none plus the `overview-refresh` picker, and replaces the address bar with `?refresh=<choice>`. Otherwise it redirects to that URL with a `303`. |

The filter form uses the framework `{% form "window_filter_form" %}` tag. Submitting it fires `forms.action_dispatched` so the example exercises the full form path without adding a model write. From the live page the form targets the `live-totals` zone, so the apply rides the partial protocol and ships a project-defined verb beside the built-in morph.

The overview shows a polling zone next to a component that loads later. The stat-tile grid sits in `{% zone "overview-totals" poll=refresh_interval %}`, so the client re-GETs the zone at the interval the visitor picked, every five seconds by default, and the counters refresh without a reload. Each poll tick re-renders the five tiles, so the components counter also counts the poll's own renders, which shows that the polling works. The busiest-pages widget below the sparkline is a deferred component: its `component.py` calls `component.defer("load", props=("limit",))` and the call site passes `limit=5`, so the token the wrapper carries names the component and that one prop, and the first paint ships only the `loading.djx` beside it and the browser fetches the component in one GET as soon as the page loads. The component reads its own rows through `@component.context`, which is what lets it render on that later request without the page. A request of its own can fail on the way, so an `error.djx` stands in for the widget alone and offers a `data-next-retry` button that sends the request again. A zone GET runs only the callables the template of that zone reads, and only `overview-totals` reads `totals`, so a GET of any other zone skips the five counter aggregations, while the full render still runs them, and the widget's own request never runs page callables at all.

The header of the overview carries an auto-refresh picker, `Off`, `5s` and `30s`, in the manner of a Grafana dashboard. The choice lives in the address bar as `?refresh=off`, `?refresh=5s` or `?refresh=30s`. The server writes nothing, each tab keeps its own interval, and a link to `/?refresh=30s` opens the overview at that interval. Each choice is a submit button of `{% form "auto_refresh_form" %}`, and `AutoRefreshForm.on_valid` answers with

```python
chosen = self.cleaned_data["refresh"]
origin = cast("OriginMatch", form_origin(request))
href = with_query(origin.origin, refresh=chosen)
return (
    Patches(request)
    .morph_url(href, OVERVIEW_TOTALS_ZONE, OVERVIEW_REFRESH_ZONE, history="replace")
    .response(fallback=href)
)
```

`form_origin` returns the page the form was posted from, query string included, and the dispatcher already refused a POST without one, hence the `cast`. `with_query` sets `refresh` on it and leaves the other parameters of the page, such as `window`, in place. `poll=` takes a template expression and resolves it on every render of the zone: the full page, each poll tick, and the `morph_url` of the action response. `refresh_interval` reads `request.GET` and returns `"5s"` or `"30s"`, which renders `data-next-poll="5000"` or `"30000"` on the zone wrapper, or `None` for `off`, which renders the wrapper without the attribute. A missing or unknown `?refresh=` falls back to five seconds. A poll tick GETs the URL of the address bar, path and query alike, so once `morph_url` has replaced the address every tick carries the choice and `refresh_interval` reads it again on each one. `morph_url` renders both zones for a GET visit of `href`, so the callables read the new choice from `request.GET` as they do on a page load. The client morphs the wrapper, so the response to `Off` stops the polling, a later `5s` starts it again, and `30s` re-times it at once, all without a reload or project JavaScript.

The callable is a plain `@context("refresh_interval")`. The `poll=` expression of the wrapper counts among the reads of the zone, so every tick runs it again and keeps the interval. The picker sits in its own `{% zone "overview-refresh" %}` inside the `actions` slot of `page_header`. Its buttons come from the choices of the form field, and the `refresh` callable that zone reads marks the active one with `aria-pressed="true"`. The form takes no `get_initial`, because its field is never drawn as an input and `refresh` alone shows the choice. Without the runtime the same response redirects to `href` with a `303`, and an unknown interval is refused by the form.

`TestPollZone` in [`tests/test_integration.py`](tests/test_integration.py) reads the interval off the full page and a zone GET for each `?refresh=`, an unknown one included, and checks the action response for both morphs and the `url` op that keeps `window`. [`tests/e2e/test_dashboard.py`](tests/e2e/test_dashboard.py) turns the polling off in a browser, sees `?refresh=off` in the address bar, and finds no zone request over fifteen seconds of its clock. Once `5s` is picked again, the next tick GETs `/?refresh=5s`.

## How to run

```bash
cd examples/observability
uv run python manage.py migrate
uv run python manage.py runserver        # http://127.0.0.1:8000/
uv run pytest
```

`next` sits above `django.contrib.staticfiles` in `INSTALLED_APPS`, so `runserver` is the next.dj command that serves `ASGI_APPLICATION` on uvicorn and mounts the WebSocket. Open `/realtime/` in two tabs, press **Nudge** in one, and both tabs count the upstream event. `curl http://127.0.0.1:8000/metrics/` prints the same numbers in the Prometheus text format.

Click around `/`, `/stats/`, the four sub-pages. Apply different windows. Counters move on every render, the overview tiles re-poll on their own every five seconds until the auto-refresh picker says otherwise, and the windowed view actually narrows to the chosen aggregation slice.

```bash
uv run python manage.py flush_metrics
```

Drains both the cumulative and the bucketed counters into the `obs.MetricSnapshot` table and empties the cache. The next render starts at zero.

```bash
OBS_STATIC_MANIFEST=1 uv run python manage.py collectstatic --noinput
OBS_STATIC_MANIFEST=1 uv run python manage.py runserver
```

Runs the same project on `ManifestStaticFilesStorage`, the way a deployment serves it. Every asset URL then carries a content hash, and a render that asks for a file the manifest does not hold raises `AssetNotFoundError` naming that file, so the profile is opt-in and `collectstatic` comes first. Section 4 walks what changes in the rendered HTML.

Tailwind loads from a CDN in the shared `page_head` component pulled into `instrument/layout.djx`. Chart.js is loaded through the framework asset collector. The URL is declared in the page-level `scripts` list of `obs/pages/stats/page.py` and reaches the page via `{% collect_scripts %}`. Page-level scripts land in the injection order before every widget's co-located file, so the chart widget's `component.js` always finds `window.Chart` defined. React, ReactDOM, and Babel-standalone follow the same path from the `scripts` list in `obs/pages/page.py`, which keeps them ahead of the sparkline's own `component.jsx`. There is no build step.

Browser-side Babel is a full-page technique, so the sparkline is the one widget that renders only on a full page load. It sits outside every zone and its `component.jsx` is never sent in a patch envelope. `obs/apps.py` registers the `jsx` kind with `patchable=False`, which declares exactly that, so a partial render leaves its assets out of every envelope and `next.assets.W016` stays silent. The declaration holds only while the sparkline stays outside every zone, so `TestSparklineStaysOutsideEveryZone` in the integration suite re-GETs every zone the dashboard declares and fails if the sparkline mount ever shows up in a zone body.

Both chart widgets mount through `Next.partial.onMount` with a WeakMap keyed by the host element, so a partial morph that reconciles the host in place never creates a second Chart.js instance or React root. A delegated `next:removed` listener walks the detached subtree and destroys the chart or unmounts the root when the host actually leaves the document.

## Walking the code

### 1. Co-location tree

```
instrument/
└── layout.djx                <- root html shell, shared page_head brings Tailwind from CDN
static/
└── dashboards/js/chart_theme.js   <- project asset named by stats/page.py, hashed under the manifest profile
obs/
├── apps.py                   <- registers the jsx kind and the metric-pulse verb
├── models.py                 <- MetricSnapshot persisted by flush_metrics
├── forms.py                  <- WindowFilterForm, partial apply emits metric-pulse, AutoRefreshForm puts the poll choice in ?refresh=
├── metrics.py                <- LocMemCache counter API, bucketed and cumulative, mean render times
├── backends.py               <- CountingComponentsBackend, BabelJsxBackend
├── asset_policies.py        <- InstrumentedDedup
├── serializers.py            <- ObsJsonSerializer + WrappedJsonSerializer
├── signals.py                <- twenty-one counter receivers, five Prometheus receivers
├── exporter.py               <- Prometheus series, topic families, the scrape guard
├── realtime.py               <- obs:pulse topic, its authorizer, the `nudge` upstream handler
├── management/commands/flush_metrics.py
└── pages/
    ├── page.py               <- @context totals and refresh_interval read by overview-totals, refresh read by overview-refresh
    ├── template.djx          <- auto-refresh picker zone, poll zone with the overview grid, React sparkline, deferred busiest-pages widget, streamed latency widget, flush history on demand
    ├── _components/
    │   ├── counter_list/     <- list/table widget shared by every stats subpage
    │   ├── busiest_pages/    <- component.defer("load", props=("limit",)), a skeleton loading.djx, an error.djx with a retry, its own top_by_kind lookup
    │   ├── flush_history/    <- component.defer("manual"), the button in loading.djx, a retry in error.djx, the minutes flush_metrics ran in
    │   ├── latency_widget/   <- mean render time per page, streamed behind loading.djx, error.djx contains its failures
    │   ├── stats_nav/        <- nav tabs rendered from a Python list
    │   ├── filter_window/    <- window filter form (template-only component)
    │   ├── render_chart/     <- Chart.js bar chart, chart.js cdn via stats/page.py
    │   └── sparkline/        <- React + JSX sparkline, full render only, react/babel cdn via page.py
    ├── realtime/
    │   ├── page.py           <- @context realtime, read by the realtime-totals zone
    │   ├── template.djx      <- totals zone, pulse form, Nudge button, data-next-stream
    │   ├── template.js       <- Nudge sends the upstream event, co-located
    │   └── stream/page.py    <- TopicStream on obs:pulse
    ├── metrics/page.py       <- page.protocol(enabled=False), the `exposition` dependency
    └── stats/
        ├── layout.djx        <- nested layout, tabs, filter form chrome
        ├── page.py           <- @context live_stats, live_zone, scripts=[chart.js cdn, chart_theme name]
        ├── template.djx      <- live-totals zone
        ├── template.js       <- defineOp("metric-pulse") flash handler, co-located
        ├── template.css      <- metric-pulse keyframe, co-located
        ├── pages/            <- page.defer(timeout="3s"), loading.djx and error.djx beside page.py, a page boundary
        ├── components/
        ├── forms/
        └── assets/
```

The `_components/` directory sits directly under `pages/` so the overview page and every nested page see the same set. `stat_card`, `page_header`, `app_shell`, and `nav_link` come from the shared kit in [`../_shared/_components/`](../_shared/_components/) instead, wired through `COMPONENT_BACKENDS[0]["DIRS"]`. Co-located CSS, JS, and JSX files are picked up by the asset collector automatically. The dedup policy filters duplicates so a CDN script referenced by four components still ships once.

[obs/pages/](obs/pages/) is the page tree. The nested `stats/pages/` is an ordinary segment that serves `/stats/pages/`, because only the app-level `pages/` is a page root.

### 2. The custom components backend

`CountingComponentsBackend` extends `FileComponentsBackend` and records one event per successful name resolution. The counts land in the same store as the signal-fed ones, under the `components.lookup` kind, so `flush_metrics` persists them beside everything else. A lookup is not a render, which is why `/stats/components/` keeps reading the `components.rendered` counters the `component_rendered` signal feeds.

```python
class CountingComponentsBackend(FileComponentsBackend):
    def get_component(self, name: str, template_path: Path):
        info = super().get_component(name, template_path)
        if info is not None:
            incr("components.lookup", name)
        return info
```

Wired through `COMPONENT_BACKENDS` in [config/settings.py](config/settings.py).

### 3. The custom asset backend and JSX kind

`BabelJsxBackend` extends `StaticFilesBackend`. The framework asset registry is type-agnostic, so `apps.py` registers a new `jsx` kind that points at the new renderer:

```python
default_kinds.register(
    "jsx",
    extension=".jsx",
    slot="scripts",
    renderer="render_babel_script_tag",
    patchable=False,
)
```

`render_babel_script_tag` returns a `<script type="text/babel">` tag. Babel-standalone parses the tag in the browser and executes the JSX, no npm required. The custom backend installs through the same `ASSET_BACKENDS` slot the framework's default backend uses, and pairs with `InstrumentedDedup` through the `OPTIONS` block:

```python
"ASSET_BACKENDS": [
    {
        "BACKEND": "obs.backends.BabelJsxBackend",
        "OPTIONS": {
            "DEDUP_STRATEGY": "obs.asset_policies.InstrumentedDedup",
        },
    },
],
```

[obs/backends.py](obs/backends.py) and [obs/asset_policies.py](obs/asset_policies.py).

### 4. Staticfiles names, vendor URLs, and the hashed manifest

The Chart.js page declares two scripts in one list in [`obs/pages/stats/page.py`](obs/pages/stats/page.py):

```python
scripts = [CHART_JS, "dashboards/js/chart_theme.js"]
```

`CHART_JS` is `https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.js`, one of four vendor URLs [`obs/cdn.py`](obs/cdn.py) names.

The first entry carries a scheme and a host, so it is a URL and the pipeline emits it as written. The second has no scheme, no host, no query and no leading slash, so it is a staticfiles name and Django storage answers for it. Both are declared the same way, in the same list, and the shape of the value is what decides. [`static/dashboards/js/chart_theme.js`](static/dashboards/js/chart_theme.js) copies the design tokens onto `Chart.defaults`, and it sits after the vendor URL because page-level scripts keep their declared order and it needs `window.Chart`.

A script from someone else's server runs with the rights of the page, so each vendor URL is pinned twice. [`obs/cdn.py`](obs/cdn.py) spells the exact version into the address, `react@18.3.1`, `react-dom@18.3.1`, `@babel/standalone@7.29.17` and `chart.js@4.4.4`, where a range such as `react@18` would follow whatever the CDN publishes next, and it keeps the SHA-384 digest of each file beside its URL. `BabelJsxBackend.render_script_tag` in [`obs/backends.py`](obs/backends.py) looks the URL up there and writes `integrity="sha384-…" crossorigin="anonymous"` on the tag, so a browser refuses the script the moment the bytes differ from the ones that were hashed. A digest is computed from the pinned file itself, and a version bump recomputes it:

```bash
curl -sSL https://unpkg.com/react@18.3.1/umd/react.production.min.js | openssl dgst -sha384 -binary | openssl base64 -A
```

The Chart.js address names `chart.umd.js`, a file the package ships. jsDelivr also answers `chart.umd.min.js`, but it builds that file on request, and a hash belongs to bytes a publisher released. The integrity attribute sits on the server-rendered tag, which covers these scripts because every one of them is declared on a page and arrives with the full render.

Every other example serves its assets off disk, where a name and a hardcoded `/static/...` path render the same string and the difference looks academic. This one ships the production profile that makes the difference visible:

```bash
OBS_STATIC_MANIFEST=1 uv run python manage.py collectstatic --noinput
OBS_STATIC_MANIFEST=1 uv run python manage.py runserver
```

The environment variable puts `STORAGES["staticfiles"]` on `ManifestStaticFilesStorage`, which is the shape a deployment uses and not one a dev server wants, since every URL then has to be in a manifest `collectstatic` has already written. The mapping itself lives in [`config/storages.py`](config/storages.py), so the settings branch and the test that exercises it read the same one. Under that profile the same page renders

```html
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.4/dist/chart.umd.js" integrity="sha384-G436+Z2n…" crossorigin="anonymous"></script>
<script src="/static/dashboards/js/chart_theme.<hash>.js"></script>
<script src="/static/next/components/obs/pages/render_chart.<hash>.js"></script>
```

The name picked up a content hash, the vendor URL did not, and the widget's co-located file picked one up too, because `next.assets.NextStaticFilesFinder` exposes co-located assets to `collectstatic` under the same `next/` namespace the pipeline resolves them through. Writing `/static/dashboards/js/chart_theme.js` by hand in the same list produces that exact string instead. `collectstatic` copies the unhashed file next to the hashed one, so nothing breaks loudly. It is simply a URL that stays the same while the file behind it changes, which is the failure mode a long cache header turns into a support ticket. A name is what buys the hash, and the hash is what makes an asset URL safe to cache for a year.

That manifest is also where the asset version of a partial response comes from, so this is the one example in the catalog that names no version anywhere. Under the profile the stamp follows the manifest hash and a `collectstatic` moves it, off the profile it falls back to a constant. The other examples serve their assets straight off disk with no manifest to read, so they name a release tag by hand.

`TestManifestStorage` in [`tests/test_integration.py`](tests/test_integration.py) runs `collectstatic` into a temporary root under that profile and asserts the rendered page against it, so the hashing path is exercised by `make test-examples` rather than described here and left to rot. It also asserts that the collected tree holds no Python module, which is what lets the command above run without ignore flags.

### 5. The pluggable JSON serializer at three levels

```python
NEXT_FRAMEWORK = {
    ...,
    "JSON_SERIALIZER": "obs.serializers.ObsJsonSerializer",
}
```

The global default produces flat JSON for every key reaching `window.Next.context`. Two callables override it with `WrappedJsonSerializer`, which wraps the payload in `{"v": 1, "data": ...}`. The first override sits on a page-level `@context` in `obs/pages/stats/page.py`:

```python
@context(
    "live_stats",
    inherit_context=True,
    serialize=True,
    serializer=WrappedJsonSerializer(),
)
def live_stats(window: str = "5m") -> dict[str, Any]: ...
```

The second sits on a `@component.context` in `_components/sparkline/component.py`:

```python
@component.context("totals_chart", serialize=True, serializer=WrappedJsonSerializer())
def totals_chart(totals: dict[str, int]) -> dict[str, Any]: ...
```

The framework records each override at the asset collector level. At inject time the rendered HTML carries `"live_stats":{"v":1,"data":{...}}` and `"totals_chart":{"v":1,"data":{...}}`, while the sibling `render_rates` key from `_components/render_chart/component.py` stays flat through the global default. Three demonstrations, one HTML response, no per-key code branching.

The same `Next._init(...)` payload carries the keys the framework owns outright. `$csrf` travels on every render, `$dev` only while `DEBUG` is on, and both are off limits to your own `@context` keys. A collision is reported as `next.assets.W005` and the registered value never reaches `window.Next.context`. `TestDevFlagChannel` in the e2e suite pins both halves of the `$dev` contract.

### 6. The receivers and the counter keys

[obs/signals.py](obs/signals.py) wires the framework signals of ten groups. Every receiver delegates to `metrics.incr(kind, key)`, which bumps both the cumulative counter and the current minute bucket. The handlers stay thin because the example is a map between signal names and metric keys.

A counter is addressed by a `kind` and a `key`. When the interesting part of an event is its subject, the kind names the family and the key carries the subject: a page path, a component name, or an action name. When the event is a bare occurrence, the kind is the group and the key is the signal name.

| Signal group | Receivers | Counter kind | Counter key |
| --- | --- | --- | --- |
| conf | `settings_reloaded` | `conf` | `settings_reloaded` |
| deps | `provider_registered` | `deps` | `provider_registered` |
| pages | `template_loaded`, `context_registered`, `page_rendered` | `pages.template`, `pages.context`, `pages.rendered`, `pages.duration_ms_total` | page path |
| urls | `route_registered` | `urls.route` | URL path |
| urls | `routes_reloaded` | `urls` | `routes_reloaded` |
| components | `component_registered`, `components_registered`, `component_rendered` | `components.registered`, `components.rendered` | component name |
| forms | `action_registered`, `action_dispatched`, `form_validation_failed`, `action_refused`, `action_hook_failed` | `forms.action_registered`, `forms.action_dispatched`, `forms.validation_failed`, `forms.action_refused`, `forms.action_hook_failed` | action name |
| assets | `asset_registered`, `collector_finalized`, `html_injected` | `assets` | `asset_registered`, `collector_finalized`, `html_injected`, `injected_bytes_total` |
| server | `watch_specs_ready` | `server` | `watch_specs_ready` |
| boundaries | `boundary_failed` | `boundaries.failed` | boundary name |
| backends | `component_backend_loaded`, `form_backend_loaded`, `partial_backend_loaded`, `page_backend_loaded`, `asset_backend_loaded`, `wizard_backend_loaded` | `backends` | backend class name |

The page signals carry an absolute path, so `page_key` in [obs/signals.py](obs/signals.py) rewrites it relative to `BASE_DIR` before it becomes a counter key. Without that step `/stats/pages/` would publish the machine's home directory in every row.

`components_registered` is the bulk twin of `component_registered`, so its receiver loops over the payload and reuses the same kind. The framework imports `obs/signals.py` before it discovers components, so `components.registered` already counts every shared kit component when the process starts. `/stats/components/` reads `components.rendered` instead, so a fresh process shows its empty message there until a page renders. `page_rendered` feeds two counters: one render count and one accumulated `duration_ms_total`, floored to at least 1 so a sub-millisecond render still moves the total. The same receiver labels the render by purpose in Prometheus, as section 13 shows.

`action_hook_failed` is the one signal of the forms group no visitor can report. It fires when an `on_commit` or an `on_rollback` hook of an action raises, and by then the action has its answer, so the page looks fine and `forms.action_dispatched` still moves for a failed commit hook. `/stats/forms/` lists the failures by action beside the other three counts, and the log of `next.transactions.hooks` holds the traceback.

The `backends` group is one receiver for six signals. Every settings-driven backend family (components, form actions, the form wizard, the file router, assets, and partial rendering) announces a built backend through the same `config` and `instance` payload, so `on_backend_loaded` takes the tuple of all six and keys the counter by `type(instance).__name__`. Nothing in the handler knows which family sent it, which is the point: a new backend family joins the dashboard by being added to `BACKEND_LOADED_SIGNALS`.

Every group has at least one receiver. `TestSignalGroupsCovered` proves it by walking the dashboard and asserting that every group in the table but `boundaries` increments at least once, since a healthy walk never fails a boundary and `TestLatencyWidget` provokes that one. Three signals never fire on a plain render, so the test provokes a settings reload, a provider definition, and a watch-spec resolution inside the recorder window. The settings reload is also what re-arms the `backends` group: a manager builds its backends once and caches them until the settings version moves.

### 7. The filter form, time-bucketing, and `action_dispatched`

`WindowFilterForm` carries one `ChoiceField`. Subclassing `next.forms.Form` in [obs/forms.py](obs/forms.py) auto-registers the action as `window_filter_form`. Its `on_valid` builds one address, `/stats/?window=<window>`, and asks `zone_requested(request, "live-totals")`. A POST that names no such zone gets an `HttpResponseRedirect` to that address, and one that does gets the zones of the same address through `Patches.morph_url`. The `@context("window", inherit_context=True)` callable in `obs/pages/stats/page.py` reads `request.GET` alone, so the numbers, the label and the address bar name one window whichever way the page was rendered, and a reload or a shared link shows it again. An unknown window fails validation, and the page it came from renders again under the window its own address names.

Every form in `obs/forms.py` sits outside every page tree, so each states `Meta.public = True`: the dashboard is open to every visitor and a shared action that declares nothing is refused. Each also states `Meta.repeatable = True`. The server runs the action of a rendered form once by default, which would refuse a second window picked from a page the visitor went back to, and would swallow the second press of **Publish a pulse** from such a page. The two pickers store nothing and a pulse is meant to go out on every press, so here a repeat is a press of its own.

Behind the form, `metrics.incr` writes both a cumulative counter and a minute-floor bucket key. `metrics.read_window(kind, minutes)` sums every bucket whose timestamp is inside `[now - minutes, now]`. Bucket keys expire after `BUCKET_TTL_SECONDS = 3700`, just past the widest window the dashboard offers, so an hour-long view is always complete while the store stays bounded between flushes. The read path is otherwise side-effect free: it drops index entries whose bucket already expired but never evicts a live bucket, so a `read_window(kind, 5)` call cannot starve the next `read_window(kind, 60)`. The `live_stats` page-level context calls `read_window` so the chosen window narrows the aggregation in real time. The four cumulative sub-pages (`/stats/pages/`, `/stats/components/`, `/stats/forms/`, `/stats/assets/`) keep using `read_kind` for the lifetime totals. The counters and the index of their keys live in `CacheCounters` from the shared kit ([`next_dj_examples_shared/counters.py`](../_shared/next_dj_examples_shared/counters.py)), the store the shortener and the feature flags count through as well. Every index update takes one lock and re-reads the index inside it, so a read that prunes expired buckets subtracts those keys from the current index and never writes back a copy it read earlier, which would erase a counter bumped in between.

The form component lives under [`_components/filter_window/`](obs/pages/_components/filter_window/). It uses `{% form "window_filter_form" %}` so submission goes through the framework dispatcher and `forms.action_dispatched` fires end to end, not only in tests. The template spells the block out twice behind an `{% if live_zone %}`, because the tag resolves `zone=` and writes the attribute either way, so an empty value would still stamp `data-next-target=""` on a page that declares no zone. Inside the block the template renders the bound field as `{{ form.window }}`. The field declares `ComponentSelect("select")`, so the shared [`select`](../_shared/_components/select/component.djx) component draws the control, the form module holds no class strings, and the `<label>` beside it still points at the `<select>` through `form.window.id_for_label`. `WindowFilterForm.get_initial(request)` seeds the field with the window currently on the query string, so the select always shows the active choice.

### 8. A project-defined patch verb, `metric-pulse`

The live page on `/stats/` wraps its totals in a `{% zone "live-totals" %}` and passes the index-only `live_zone` context to the filter form, so the form there carries `data-next-target="live-totals"` and applies as a partial. The layout renders the form inside its own `{% zone "stats-filter" %}`, because `live_zone` belongs to the index alone and a form outside a zone would make the layout differ between the tabs. The client router therefore keeps the layout on a tab change and re-renders the form, with the target on `/stats/` and without it elsewhere. `ObsConfig.ready` calls `register_patch_op("metric-pulse")`, which makes the verb available through the generic `op()` channel on the builder. An unregistered verb is refused at build time with `UnknownPatchOpError`. `register_patch_op` raises `BuiltinPatchOpError` for a name that shadows a built-in verb, and the system check `next.partial.E010` reports a name that is no valid verb token. A partial apply returns

```python
Patches(request).morph_url(href, "live-totals", "stats-window").op(
    "metric-pulse", window=chosen, selector="[data-metric-pulse-target]"
).response()
```

so the envelope carries the new address and the re-aggregated zone beside the custom verb with a payload the server authored. The address is pushed, so Back returns to the window the visitor came from. The `Window:` label sits in its own `{% zone "stats-window" %}` inside [`stats/layout.djx`](obs/pages/stats/layout.djx), which is what the second zone name addresses. A zone may live anywhere in the composed template, layout chain included, and morphing the label alongside the cards keeps the heading from naming a window the numbers no longer cover. The client side is supplied by a co-located [`stats/template.js`](obs/pages/stats/template.js) that calls `window.Next.partial.defineOp("metric-pulse", ...)` to flash the refreshed numbers, paired with a [`stats/template.css`](obs/pages/stats/template.css) keyframe. Both load only on the live page because they are co-located with its template. The verb is an enhancement, the no-JavaScript path still redirects with `?window=...`.

### 9. The flush command

```python
def handle(self, *args, **options):
    rows = flush()
    if not rows:
        self.stdout.write("nothing to flush")
        return
    MetricSnapshot.objects.bulk_create(
        [MetricSnapshot(kind=k, key=key, value=v) for k, key, v in rows]
    )
    self.stdout.write(self.style.SUCCESS(f"flushed {len(rows)} counters"))
```

The command drains every counter (cumulative and bucketed) and clears the index in a single pass. Calling it twice in a row is safe: the second call sees an empty store and exits immediately.

[obs/management/commands/flush_metrics.py](obs/management/commands/flush_metrics.py).

### 10. Titles and a `noindex` dashboard

[`instrument/layout.djx`](instrument/layout.djx) calls the shared `page_head` component without a title, and the builtin `{% metadata %}` tag inside it folds `NEXT_FRAMEWORK["METADATA"]["DEFAULTS"]` from [`config/settings.py`](config/settings.py) with what the page tree declares. The root [`pages/page.py`](obs/pages/page.py) declares a dict with no title in it:

```python
metadata: MetadataDict = {"robots": {"index": False}}
```

A dict is inherited by every page below it, so the whole dashboard renders `<meta name="robots" content="noindex">` from that one line. Render counts, dispatch totals and asset statistics describe one running process, and none of it belongs in a search index. The overview renders the settings `default` because the root names no title, and each stats page adds its own with a one-line dict, `Live stats` on `/stats/` and `Page renders`, `Component renders`, `Form actions` and `Asset pipeline` below it. One parametrized integration test pins all six titles and the robots tag.

### 11. Realtime streams in Prometheus

The realtime signals describe every stream from the moment it holds a broker subscription to the moment it lets go, so a metrics exporter needs nothing but receivers. [obs/exporter.py](obs/exporter.py) declares seven `prometheus_client` series in the default registry, and [obs/signals.py](obs/signals.py) moves them.

| Series | Type | Labels | Fed by |
| --- | --- | --- | --- |
| `next_realtime_streams_open` | Gauge | `transport` | `stream_subscribed` adds one, `stream_unsubscribed` takes it back |
| `next_realtime_stream_unsubscribes_total` | Counter | `transport`, `reason` | `stream_unsubscribed`, `reason` is the `UnsubscribeReason` value |
| `next_realtime_stream_duration_seconds` | Histogram | `transport` | `stream_unsubscribed`, its `duration` on the monotonic clock |
| `next_realtime_messages_published_total` | Counter | `family` | `message_published` for a numbered message |
| `next_realtime_presence_snapshots_total` | Counter | `family` | `message_published` with `ephemeral=True` |
| `next_realtime_upstream_events_total` | Counter | `name` | `upstream_received` |
| `next_realtime_upstream_rejected_total` | Counter | `reason` | `upstream_rejected`, `reason` is the `UpstreamError` value |

```python
@receiver(stream_unsubscribed)
def on_stream_unsubscribed(
    transport: str, duration: float, reason: str, **kwargs
) -> None:
    """Release the live stream, count why it ended and observe how long it lived."""
    STREAMS_OPEN.labels(transport=transport).dec()
    STREAM_UNSUBSCRIBES.labels(transport=transport, reason=str(reason)).inc()
    STREAM_DURATION.labels(transport=transport).observe(duration)
```

`transport` is `sse` or `ws`. `ObsConfig.ready` calls `seed_series`, which creates every child of the bounded labels up front, so each transport and each reason exports a zero before the first stream closes and `rate()` has a series to work on.

The stream signals go out with `send_robust`, so a receiver that raises is logged on `next.realtime.signals` and the stream stays open. `TestSseStream` connects a raising receiver beside these and asserts that the stream still delivers and the gauge still moves. `message_published`, `upstream_received` and `upstream_rejected` go out with `send_robust` too, so a receiver that raises is logged and the publication or the `ack` goes on. These receivers only touch a label and a number, nothing that can fail.

`/realtime/` is the page the numbers are shown on. Its [`stream/page.py`](obs/pages/realtime/stream/page.py) returns `TopicStream(request, "obs:pulse", authorize=can_watch)`, and the importable `can_watch` is what lets the stream negotiate a WebSocket. **Publish a pulse** posts `PulseForm`, which publishes `refresh(zone="realtime-totals", within="1s")` on the topic and redirects back. **Nudge** sends the `nudge` upstream event through `Next.partial.stream.send`, and the handler in [obs/realtime.py](obs/realtime.py) publishes the same refresh, so every open tab re-reads the totals. A press in any tab refreshes all of them, hence the window. The first message makes a tab fetch at once, and the ones that follow inside that second share one GET sent at its end. Any visitor may nudge, and `REALTIME['UPSTREAM']['RATE']` bounds how often one connection may do so, while the window bounds how often an open tab fetches for it. Over SSE there is no upstream channel and the button does nothing.

#### Cardinality

Every distinct label value is its own time series in Prometheus, kept and indexed for the whole retention period. A label set by the full topic would grow one series per poll, per board, or per user, and a busy site would take its Prometheus down with it. The `family` label is therefore the part of the topic before the first colon, and only when it is listed in `TOPIC_FAMILIES`. Every other topic counts under `other`. `obs:pulse` and `obs:item-17` both count as `obs`, `poll:17` and a colon-less `user17` count as `other`, so the label carries at most `len(TOPIC_FAMILIES) + 1` values whatever the application publishes. `TestTopicCardinality` publishes ninety topics and finds two series. Add a family to the set when it deserves its own line on a dashboard.

Presence snapshots also go through `message_published`, flagged `ephemeral=True`. They have their own `presence_snapshots` series instead of being dropped, because a crowd that joins and leaves fires one snapshot per change and would otherwise inflate the publication rate, while the snapshot rate is still worth a panel of its own.

The `name` label of the upstream counter stays bounded for a different reason. `upstream_received` fires only for an event that matched a registered `@realtime.on` handler, so the label carries at most one value per handler. An event the page invents gets a failed `ack` and no series there. `upstream_rejected` reports it instead, and its `reason` label is the closed `UpstreamError` enum, so the counter has seven series whatever a client sends. The `topic` and `name` the signal carries are what the client sent, unchecked, so the receiver never turns them into labels.

#### The `/metrics/` endpoint

[`metrics/page.py`](obs/pages/metrics/page.py) answers with `generate_latest(REGISTRY)` and `CONTENT_TYPE_LATEST`, so the output also holds the process and garbage-collector series `prometheus_client` registers by default. The check that keeps it closed outside development is not in the body of `render()`. [`obs/deps.py`](obs/deps.py) registers the named dependency `exposition`, which runs `check_scrape` and then returns `generate_latest(REGISTRY)`, and `render(exposition=Depends("exposition"))` wraps what it is given, so a refused scrape never reaches the body.

- Without `OBS_METRICS_TOKEN` the endpoint answers under `DEBUG` and is a 404 otherwise.
- With `OBS_METRICS_TOKEN` set in the environment it answers only `Authorization: Bearer <token>`, the scheme matched without regard to case as RFC 9110 asks and the token compared in constant time, and refuses anything else with 403.

```yaml
scrape_configs:
  - job_name: observability
    metrics_path: /metrics/
    authorization:
      credentials_file: /etc/prometheus/obs-token
    static_configs:
      - targets: ["obs.internal:8000"]
```

A scrape speaks plain HTTP, so the page calls `page.protocol(enabled=False)` at the top of its `page.py` and leaves the next.dj protocol. Its view answers every request as a plain view does, whatever `X-Next-*` headers or `_nb` field it carries. A zone request, a client router navigation, a prefetch and a boundary reload all get the same exposition through the same `render()`, so `check_scrape` decides each of them, and no response varies on the `X-Next-*` headers. An action POST that names `/metrics/` as its origin answers 400, as one naming an address no route matches, and its handler never runs. `CommonMiddleware` does not redirect `/metrics` to `/metrics/`, so the scrape config names the path with its slash. The route table of the client router leaves the address out, so a link from `/realtime/` loads it as a document. The page renders no zone and no form and calls no `page.router()` or `page.defer()`, so `manage.py check` reports nothing about the declaration. `TestMetricsEndpoint` pins the plain answer to each protocol request, the 400 of the action, the missing address without the slash, and the clean check run.

The exposition runs to tens of kilobytes of text, and Prometheus asks for it with `Accept-Encoding: gzip`, so `next.middleware.CompressionMiddleware`, second in `MIDDLEWARE` right after `SecurityMiddleware`, sends every scrape compressed with no code in the view, which `TestMetricsEndpoint` checks.

In production the endpoint is better kept off the public internet altogether: a reverse proxy that serves `/metrics/` only to the monitoring network, or a separate internal port, with the token as a second line. The series name no user, but they tell an outsider how many people are connected and when.

#### PromQL

```promql
# Live streams per transport, across every scraped process
sum by (transport) (next_realtime_streams_open)

# Unsubscribes per second by reason over five minutes
sum by (reason) (rate(next_realtime_stream_unsubscribes_total[5m]))

# Share of streams that ended in an error
sum(rate(next_realtime_stream_unsubscribes_total{reason="error"}[5m]))
  / sum(rate(next_realtime_stream_unsubscribes_total[5m]))

# Median stream length per transport
histogram_quantile(0.5, sum by (le, transport) (rate(next_realtime_stream_duration_seconds_bucket[1h])))

# Publications per second by topic family
sum by (family) (rate(next_realtime_messages_published_total[1m]))
```

A rising `revoked` rate means sessions or grants are failing their rechecks, a rising `error` rate points at the broker, or at a session store or a database that left an access recheck unanswered with no grant to stand on, and `server` covers protocol violations and rate limits on a WebSocket.

#### Several worker processes

The code here is deliberately single-process. Every uvicorn or gunicorn worker keeps its own registry in memory, so a scrape through a load balancer reads whichever worker answered. Two ways out exist.

- Scrape each worker on its own address, which Prometheus sums with `sum by (...)` as above.
- Run `prometheus_client` in multiprocess mode. Point `PROMETHEUS_MULTIPROC_DIR` at an empty directory before the workers start, wipe it on every deploy, build a fresh `CollectorRegistry` with `multiprocess.MultiProcessCollector` in the view instead of the default `REGISTRY`, and call `multiprocess.mark_process_dead(pid)` from the server's child-exit hook.

Multiprocess mode changes the Gauge. Each worker writes its own file, and the gauge needs a `multiprocess_mode` that says how to fold them, `livesum` for the open-streams gauge. The live modes drop a worker only when `mark_process_dead` removes its file, so a worker that dies past the exit hook keeps its last count in the sum until the directory is wiped. Process and GC metrics are not part of a multiprocess registry.

A receiver connected while a stream is open never sees that stream close, as the signals reference spells out. These receivers connect at startup, before the first stream, so the gauge never drops below zero.

### 12. A widget that fails alone

The render-latency table on the overview divides the `pages.duration_ms_total` counter of each page by its `pages.rendered` counter. The two sit under separate cache keys, and `LocMemCache` holds at most `MAX_ENTRIES` keys, 300 by default. Once the store is full the next write culls the least recently used third, and `read_all` touches the keys in the arbitrary order of the index set, so a cull can take one half of a pair and keep the other. `read_all` already skips a missing counter, which is harmless for a total and wrong for a ratio, because a duration with no render count beside it has nothing to divide by. [`metrics.latency_by_page`](obs/metrics.py) raises `CounterLostError` instead of inventing a mean.

```
_components/latency_widget/
├── component.py     <- @component.context latencies, metrics.latency_by_page(limit=5)
├── component.djx    <- the shared counter_list as a table
├── loading.djx      <- the line the shell shows while the means are computed
└── error.djx        <- the shared alert with the digest as a reference code
```

The `error.djx` beside `component.djx` is what turns the component into an error boundary. Whatever raises inside it, the context function, the template, or the nested `counter_list`, stops there. The rest of the page renders as usual, and the place of the widget shows `error.djx` inside a `<div data-next-boundary="…" data-next-state="error" data-next-error="error">` wrapper the framework adds. The template reads the call-site context plus `error`, and `error.digest` is the code the `next.boundaries` logger records beside the traceback, so the reference on screen is what an operator searches the log for. Under `DEBUG` the wrapper also shows the exception and its traceback.

```django
{% #component "alert" variant="warning" title="Render latency is unavailable" %}
  {% #slot "content" %}
    <p>The counters behind this widget are incomplete, ...</p>
    <p class="mt-2 text-xs text-muted-foreground">Reference <code class="font-mono">{{ error.digest }}</code></p>
  {% /slot %}
{% /component %}
```

The response keeps status 200 and goes out with `Cache-Control: private, no-store`, since a page missing one of its widgets must not land in a shared cache. `flush_metrics` empties the store, and from then on every render writes both counters of its pair again, so the widget recovers on its own.

`NextClient` re-raises the first contained failure by default, so no other test can pass over a broken widget unnoticed. `TestLatencyWidget` in [`tests/test_integration.py`](tests/test_integration.py) deletes a render count the way a cull would and asserts that a plain request raises `CounterLostError`. Inside `boundary_errors("render")`, or under the `rendered_boundary_errors` fixture, it asserts the error UI, the rest of the dashboard, the status, the cache header, and the failure `response.boundary_failures` lists. The e2e suite repeats the scenario in a browser.

A failure the `error.djx` contained is a handled error, so it never reaches `got_request_exception` and an access log still reads 200. `next.boundaries.signals.boundary_failed` is sent once per contained failure with the boundary `name`, its `addressing`, the `kind`, the `digest` and the `exception`. [`obs/signals.py`](obs/signals.py) hangs one receiver on it:

```python
@receiver(boundary_failed)
def on_boundary_failed(name: str, **kwargs: object) -> None:
    incr("boundaries.failed", name)
```

The overview shows the total as a fifth tile, `Boundary failures`, that polls with the other four. A receiver that sent the failure to an error tracker instead would take the same keyword arguments, and the digest it receives is the reference code the visitor sees on screen. `test_each_contained_failure_is_counted_by_its_boundary` renders the overview twice with the culled counter and reads `{"latency_widget": 2}` back, and `test_the_overview_tile_shows_the_failure_total` reads the tile through a zone GET.

### 13. A streamed widget and the press of a link

The `loading.djx` beside the latency widget makes every call of it a `stream` boundary, since its `component.py` names no other mode. The overview goes out as a shell with the loading line in the widget's place, the job reads the counters during the same response, and the table arrives as a chunk that settles the boundary as `ready`. A browser that loads the overview as a document sees the same, a crawler gets the page assembled inline, and under `DEBUG` the `X-Next-Stream` header names the delivery, with the reason when the page is assembled inline. The SQLite database keeps the job on the request thread, which still streams.

The client router asks for that page in two depths. Hovering a link sends `X-Next-Prefetch: 1`, the shell alone with no job run. Pressing a link with the mouse sends `X-Next-Prefetch: full` before the click, an answer that runs the job and streams like a navigation, and the click that follows adopts it instead of sending a request of its own. A hovered link therefore shows the prefetched shell at the click while the full answer streams the table in. A press released off the link aborts its request, a modifier click leaves the press alone, and a touch keeps the shell prefetch, which is what `ROUTER["PRESS"] = "mouse"`, the default, asks for.

A form sent while a clicked page is still on its way comes first. Applying the window filter on `/stats/` right after a click on Overview aborts the request of the overview and morphs the totals under the new window. The apply moves the address to `?window=<window>`, so it takes the place of the click and the visitor stays on `/stats/`. A filter the server rejects leaves the visitor on `/stats/` with its message.

A form on a prefetched shell works before the rest of the page is there. Picking `30s` in the auto-refresh of the overview while its shell is on screen puts `?refresh=30s` in the address bar, and the router then asks for the page of that address, so the latency table takes the place of its loading line and the choice stays. On the other tabs of the stats section the window filter redirects to `/stats/?window=<window>`, a full load of a page. A link clicked while that page is still loading replaces it, and the visitor lands on the page of the link.

Every page render also counts in the Prometheus series `next_page_renders_total`, labelled by the `purpose` and `depth` of `request.next`, which `page_rendered` passes on. `purpose` is `document`, `navigate`, `prefetch` or `speculation`, and `depth` is `shell` or `full` on a router prefetch and empty otherwise, so `on_page_rendered` adds one line and `seed_series` creates the five series up front. The series measure render load, not visits, since a prefetched answer may be shown with no request of its own. A zone poll renders no page, so the overview tiles stay out of it.

```promql
# Share of page renders the router spends on prefetches
sum(rate(next_page_renders_total{purpose="prefetch"}[5m])) / sum(rate(next_page_renders_total[5m]))
```

`TestLatencyStream` in [`tests/test_integration.py`](tests/test_integration.py) reads the overview as a stream and the two prefetch depths through `NextClient`, and `TestRenderPurpose` sends a document load, a navigation, both prefetch depths and a browser prefetch and finds each in its own series. [`tests/e2e/test_press.py`](tests/e2e/test_press.py) drives the pointer paths and the forms that meet a click in a browser that reports a desktop Chrome user agent, since the default bot pattern of the delivery policy matches `HeadlessChrome`, and holds the widget's job with `next.testing.boundary_gate` so the loading line is on screen until the test lets the job run.

### 14. A page boundary and a widget on demand

The overview streams one widget, and `/stats/pages/` streams the whole body of a page. Its directory holds a `loading.djx` and an `error.djx` beside `page.py`, which makes the page itself a boundary.

```
stats/pages/
├── page.py          <- page.defer(timeout="3s"), a guard on the window, @context rows
├── template.djx     <- the table of render counts and mean render times
├── loading.djx      <- a skeleton with an sr-only label
└── error.djx        <- the shared alert with the digest as a reference code
```

The `rows` callable walks the whole counter index twice, once for the render counts and once for the durations it divides by them, which is the slow part of the page on a store that has seen many pages. The stats layout above the directory renders in the shell, the heading, the window label and the tabs, and the skeleton sits where the layout places the body, so a tab change shows the tabs at once and the table when its job settles. `page.defer(timeout="3s")` gives that job three seconds before the boundary settles as `timeout`.

The mean of a page reads both halves of a counter pair, so the culled pair of section 12 fails this page too. The `error.djx` in the directory holds that failure where the table would be, under the same tabs. A streamed page has already sent its status, so it stays 200 with the error UI in a chunk, while a page assembled inline answers 500 with the layout around the error UI, as an error boundary of a page body does. `TestPageRendersBoundary` reads both through `get_stream` and `get`.

Only a guard can answer with a status there. A context callable under a `loading.djx` runs in the job after the shell, so a `raise Http404` in it would arrive as the error UI of a page that already said 200, and `manage.py check` warns about it as `next.pages.W033`. `known_window` is declared `@context("known_window", guard=True)`, which runs it before the first byte and lets `/stats/pages/?window=2d` answer an honest 404 under a streaming server too. The `window` it reads comes from the stats page above, and the tabs offer `1m`, `5m` and `1h`. `test_an_unknown_window_stays_a_404_when_the_page_streams` shows that `get_stream` finds no stream to read, since the answer is the 404 itself.

The flush history on the overview is the other end of the scale. `flush_metrics` adds a row per counter on every run, so the table grows without bound, and nobody needs it on every visit. Its `component.py` calls `component.defer("manual")`, and its `loading.djx` holds a `<button data-next-fetch>`, so the first paint carries the button and a token, and the browser fetches the component only when the button is pressed. `MetricSnapshot.objects.flushes(limit)` groups the rows by the minute they were written in. `TestFlushHistory` asserts the button on the first paint and reads the component through `get_boundary`, as the press does.

## Out of scope

The dashboard renders every counter without pagination, so a long-lived process with thousands of distinct page paths will eventually need a top-N filter. The cumulative counters never expire on their own either, they only go away with `flush_metrics`. Fine for an example, worth calling out before adopting the pattern in production.

## Further reading

- Aggregated signal catalogue at [docs/content/ref/signals.rst](../../docs/content/ref/signals.rst), with the stream lifecycle and `UnsubscribeReason`.
- Realtime topics, WebSockets, and upstream events at [docs/content/topics/realtime.rst](../../docs/content/topics/realtime.rst).
- JS context serialization and the per-decorator serializer override at [docs/content/topics/assets/js-context.rst](../../docs/content/topics/assets/js-context.rst).
- The metadata chain that folds the dicts of section 10 at [next/pages/metadata/](../../next/pages/metadata/).
