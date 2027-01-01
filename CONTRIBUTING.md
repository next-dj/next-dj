# Contributing to next.dj

Guidelines for code, tests, and pull requests. Read this before opening a PR.

## Prerequisites

- Python 3.12+. See `requires-python` in `pyproject.toml`. CI runs Python 3.12–3.15 against Django 5.2, 6.0, and 6.1 on the latest patch of each series (`django~=X.Y.0`), and 3.15 runs only against 6.1 as Django's support table allows.
- [uv](https://docs.astral.sh/uv/) for Python dependencies.
- Node.js + npm for the TypeScript bundle. The client runtime sources live in [next/client/](next/client/) and esbuild emits the bundle to `next/static/next/next.min.js`. [.nvmrc](.nvmrc) names the version CI and your version manager use, and the unit tests may differ on another one.
- Git.

Use project commands via `make` / `uv run` / `npm run` rather than a bare system `python` or globally installed tools.

## Project layout

Skim this map before changing code. Each `next/<area>/` module owns one framework concern and typically has a mirror under `tests/<area>/`.

Recurring module names repeat across areas. An area that wires anything at startup declares it in its `manifest.py`, one `next.manifest.Manifest` listed in `next.apps.areas`, and an area that takes part in the page view keeps its participants in its `lifecycle.py`, which its manifest names.

| Path | What lives there |
| --- | --- |
| [next/apps/](next/apps/) | Django `AppConfig`s that wire components, templates, assets, and autoreload into Django startup. |
| [next/assets/](next/assets/) | Asset discovery, collector, the co-located assets finder, backends, template-tag scripts. |
| [next/boundaries/](next/boundaries/) | The boundary unit, its options, error UI and wire ids, and the inline error boundary. |
| [next/bridge/](next/bridge/) | The async runtime that runs coroutines to their result from sync code, and the context snapshots of deferred work. |
| [next/checks/](next/checks/) + per-module `checks.py` | Django system checks. Registered via `next/checks/common.py` and per-area files (`next/<area>/checks.py`). |
| [next/components/](next/components/) | Reusable template components: registry, loader, scanner, backends, watcher. |
| [next/compression/](next/compression/) | Response compression with zstd, brotli and gzip, negotiated per request. |
| [next/conf/](next/conf/) | `NEXT_FRAMEWORK` settings object, defaults, signals, and settings checks. |
| [next/consent/](next/consent/) | The consent a visitor gives per category, read on the server and sent to the runtime. |
| [next/defer/](next/defer/) | Deferred execution of boundaries, streamed or assembled into one response, and the boundary tokens. |
| [next/deps/](next/deps/) | Dependency injection: providers, resolver, markers, cache. |
| [next/forms/](next/forms/) | Forms pipeline: action registry, dispatch, rendering, uid generation. |
| [next/management/](next/management/) | The management commands the next app adds to `manage.py`. |
| [next/pages/](next/pages/) | `Page`, template loaders (`DjxTemplateLoader`, `PythonTemplateLoader`), layouts, page registry, and the page metadata chain under `metadata/`. |
| [next/partial/](next/partial/) | Partial rendering: zones, patch envelope, wire headers, SSE. |
| [next/permissions/](next/permissions/) | Object permission predicates per `app_label.codename` and the authentication backend that answers them. |
| [next/realtime/](next/realtime/) | Realtime topics over SSE and WebSocket with brokers, presence, and upstream events. |
| [next/router/](next/router/) | The server side of the client router, keeping shared layouts across navigations. |
| [next/scripts/](next/scripts/) | Third-party scripts a page tree declares in `scripts.py`, gated by consent. |
| [next/seo/](next/seo/) | Sitemap and robots built from the page trees and the sitemap backends. |
| [next/server/](next/server/) | Dev-server autoreload (`watch_next_filesystem`, `RouteObserver`) and filesystem watcher. |
| [next/site/](next/site/) | The site identity, its origin, name and indexability, shared by every head and route. |
| [next/client/](next/client/) | TypeScript client runtime sources and their co-located vitest tests, bundled by esbuild to `next/static/next/next.min.js`. |
| [next/templatetags/](next/templatetags/) | Django template tag libraries for components, forms, assets, page heads and breadcrumbs, zones, and consent-gated scripts. |
| [next/testing/](next/testing/) | Public test toolkit: client, isolation, signal capture, rendering, patching. |
| [next/transactions/](next/transactions/) | Transaction policy of next.dj views and lazy savepoints around rendered subtrees. |
| [next/urls/](next/urls/) | File-page backends, URL-pattern parser, dispatcher, markers (`DUrl`). |
| [next/views/](next/views/) | The composed page view the URL router mounts, above the areas it renders through. |
| [next/backends.py](next/backends.py) | Shared backend-loading machinery used by every area. |
| [next/caches.py](next/caches.py) | Bounded caches the layers of the framework key their own way. |
| [next/csrf.py](next/csrf.py) | How a page hands the CSRF token to its runtime and forms, and the token endpoint. |
| [next/diagnostics.py](next/diagnostics.py) | Failures of user and third-party code, raised under `DEBUG` and otherwise logged once. |
| [next/discovery.py](next/discovery.py) | Discovery of the configured routers and of the page trees they route. |
| [next/djx.py](next/djx.py) | The `.djx` template dialect, whose framework block tags may span lines. |
| [next/errors.py](next/errors.py) | Exceptions a misconfigured project raises across every area. |
| [next/grammar.py](next/grammar.py) | The grammar of page-tree directory names and of the URL trails they route under. |
| [next/html.py](next/html.py) | The lexical scan of HTML elements every area reads markup structure with. |
| [next/identity.py](next/identity.py) | The subject a request proves, and the one seam over its session and its user. |
| [next/intercept.py](next/intercept.py) | The table of intercepting routes, which page serves a zone over a routed target. |
| [next/interpolation.py](next/interpolation.py) | Interpolation of `{{ expr }}` inside the string a template tag argument holds. |
| [next/introspect.py](next/introspect.py) | Name a callable and the file it was declared in, for decorator registration. |
| [next/lifecycle.py](next/lifecycle.py) | The participant registry and the points a feature takes part in while a page answers one request. |
| [next/manifest.py](next/manifest.py) | The `Manifest` an area declares its startup wiring with, walked by the app config. |
| [next/marks.py](next/marks.py) | The active-link pass one rendered fragment runs, bound per request by the router. |
| [next/middleware.py](next/middleware.py) | The middleware that keeps a response carrying a cookie out of every shared cache. |
| [next/paths.py](next/paths.py) | The path rule the active-link pass and the breadcrumb trail mark links by. |
| [next/ports.py](next/ports.py) | Narrow Protocol ports and their slots, composed in `AppConfig.ready()`. |
| [next/requests.py](next/requests.py) | The request vocabulary every layer shares, and the `request.next` namespace that carries it. |
| [next/seeding.py](next/seeding.py) | The render-context keys every area shares and the ambient frame a render inherits. |
| [next/signals.py](next/signals.py) | Aggregate re-export of every framework signal. |
| [next/stamps.py](next/stamps.py) | Freshness stamps of files, which never trust an mtime of the current clock tick. |
| [next/templates.py](next/templates.py) | The template backend a project names in `TEMPLATES` to compile next.dj templates. |
| [next/utils.py](next/utils.py) | Small shared utilities. |
| [next/wire.py](next/wire.py) | Wire names the areas below the partial protocol share, declared once for them all. |

Tests mirror this layout:

| Path | Purpose |
| --- | --- |
| [tests/conftest.py](tests/conftest.py) | Calls `tests.django_setup.setup()` at import time and loads `tests.fixtures` as a plugin. |
| [tests/django_setup.py](tests/django_setup.py) | Idempotent Django settings configuration for the whole suite. |
| [tests/fixtures.py](tests/fixtures.py) | Shared fixtures: `client`, `mock_http_request`, `page_instance`, `dependency_resolver`, `reloader_tick_scenario`, etc. Registered as a pytest plugin, so tests do not import it. |
| [tests/support/](tests/support/) | Helpers, dataclass-based parametrize cases, scenarios, and `unittest.mock` patch utilities. Prefer reusing these before writing ad-hoc helpers. |
| [tests/site_pages/](tests/site_pages/) | Sample pages directory registered as `DIRS` in the test `NEXT_FRAMEWORK` config. |
| [tests/benchmarks/](tests/benchmarks/) | Micro-benchmarks covering every `next/<area>/` module. **Opt-in** via the `perf` marker. Excluded from the default run with `--ignore=tests/benchmarks`. See [Benchmarks](#benchmarks). |
| tests/`<area>`/ | Per-module tests matching `next/<area>/`. Add new tests here. |

## Commands

### Install and setup

| Command | Purpose |
| --- | --- |
| `make install` | Sync runtime deps from `uv.lock` (`uv sync --locked --no-dev`). Editable, no dev group. |
| `make dev-setup` | Full dev environment: `uv sync --locked --dev`, build the JS bundle (`make build-js`), install pre-commit hooks. Use this for day-to-day work. |
| `make install-js` | `npm ci` only. Installs the Node toolchain without a rebuild. |

### Tests

| Command | Purpose |
| --- | --- |
| `make test` | Runs `tests/` with coverage. Fails if `next/` coverage is below 100%. Parallel (`pytest -n auto`). HTML report in `htmlcov/`. Benchmarks are skipped by default. |
| `make test-examples` | Each example must have `tests/` or `tests.py`. Runs pytest with coverage per example. |
| `make test-js` | Vitest unit tests for `next/client/next.ts`. |
| `uv run pytest tests/ -n auto` | Fast iteration without coverage flags. |
| `make bench` | Opt-in local micro-benchmarks under pytest-benchmark (warmup, max-time, min-rounds, gc-disabled, storage under `.benchmarks/`). Override via `BENCH_FLAGS`. See [Benchmarks](#benchmarks). |

### Lint, types, format

| Command | Purpose |
| --- | --- |
| `make lint` | Ruff check (with fix) and format check on `next/`, `tests/`, `examples/`. |
| `make format` | Apply Ruff fixes and format the same paths. |
| `make type-check` | Mypy on `next/`. Strict config (`disallow_untyped_defs`, Django plugin). |
| `make lint-js` | ESLint on TypeScript. |
| `make format-js` | Prettier write. |
| `make format-js-check` | Prettier check (CI). |

### Build

| Command | Purpose |
| --- | --- |
| `make build-js` | Bundle `next/client/next.ts` → `next/static/next/next.min.js` via esbuild. |
| `make budget-js` | Check the gzip size of every built bundle against [next/client/budget.mjs](next/client/budget.mjs). |
| `make build` | `uv build`, wheel and sdist. Invokes [build_hooks.py](build_hooks.py), which shells out to `npm ci && npm run build:next` so the packaged artifact contains a fresh `next.min.js`. Set `NEXT_DJ_SKIP_JS_BUILD=1` to skip npm when the bundles are already built, as CI does; the build still fails when any bundle is missing. |

### Docs and hooks

| Command | Purpose |
| --- | --- |
| `make pre-commit-run` | All pre-commit hooks on all files: typos, `uv-lock`, doc8, prettier, eslint. |
| `make docs` | Build Sphinx docs. |
| `make docs-linkcheck` | Link check only. |

### Before a PR

Run **`make ci`**. It runs, in order: `lint`, `type-check`, `build-js`, `budget-js`, `lint-js`, `format-js-check`, `type-check-js`, `test-js-coverage`, `test`, `test-examples`, `test-compat`.

### CI vs local `make ci`

GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)) additionally:

- Builds the wheel in a dedicated `build` job, then runs the test matrix against the installed wheel (not `uv run`). See [.github/workflows/test-matrix.yml](.github/workflows/test-matrix.yml). Python 3.12–3.15 × Django 5.2–6.1 with matrix exclusions.
- Builds docs with warnings as errors (`sphinx-build -W --keep-going`). The link check runs weekly in [.github/workflows/links.yml](.github/workflows/links.yml), not on a pull request.
- Runs `test-source` on a full checkout: the tests that compare the core with `next/client/` and `docs/` skip in the sparse matrix checkout, and this job fails if any of them skips.
- Runs the `security` job: typos and `uv-lock` via pre-commit.
- On pull requests: dependency review (`dependency-review` job).
- In CI, `lint` runs on **`next/` only**. Locally, `make lint` also covers `tests/` and `examples/`. Keep those directories clean so you do not surprise reviewers.
- The test matrix installs the latest patch of a Django series with `uv pip install "django~=X.Y.0"` **after** installing the wheel. That override is intentional, not a broken lockfile.
- A dedicated **CodSpeed** workflow ([.github/workflows/codspeed.yml](.github/workflows/codspeed.yml)) runs the benchmarks on every PR and every push to `main`, and CodSpeed posts a performance report on the PR. See [Benchmarks](#benchmarks).

Ruff uses `select = ["ALL"]` with ignores and per-file rules in [pyproject.toml](pyproject.toml) (line length 88, isort with `known-first-party = ["next"]`, relaxed rules for `examples/`, `tests/`, and `conftest.py`).

## Code style

### Imports

- Prefer imports at the top of the module. Order: stdlib, third-party, first-party (`next`), blank line between groups. Ruff isort matches `pyproject.toml`.
- Defer imports only for circular imports or optional dependencies.

```python
import os
from pathlib import Path

import pytest
from django.conf import settings

from next.pages import Page
```

### Comments and docstrings

- Write comments in English, normal sentence casing.
- The module docstring should state what the file is for.
- Function and class docstrings describe behavior and usage. **Do not** repeat parameter documentation that type hints already express.

### Exceptions

- Keep `try`/`except` scopes small. Catch specific types, never bare `Exception` or `except:`.
- Do not swallow errors without logging or re-raising.

```python
try:
    return path.read_text(encoding="utf-8")
except OSError as exc:
    logger.warning("read failed: %s", exc)
    raise
```

### Loops and builtins

Prefer builtins, comprehensions, or `itertools` when they read clearly. Avoid manual loops that duplicate `sum`, `max`, filtering, or dict/set building.

### Type hints

Use annotations throughout `next/`. Mypy is strict (see `[tool.mypy]` in `pyproject.toml`).

## Extensibility

Major pieces (template loaders, page backends, factories) should stay **replaceable**. Use clear protocols or ABCs, registration or settings-driven selection, and dependency injection where practical. Follow patterns in existing `next/` modules when adding extension points.

## Testing

- Pytest discovers `test_*.py`, `*_test.py`, and `tests.py` (see `python_files` in `pyproject.toml`). In the main tree, prefer `tests/<area>/test_<thing>.py`.
- Classes named `Test…` with `test_*` methods are common but not required.
- Prefer `@pytest.mark.parametrize` for matrix-style cases over copy-pasted tests. `tests/support/cases.py` holds dataclass-based parametrize rows. Reuse and extend them.
- Use **`django.test.Client`** (the `client` fixture) for HTTP-level checks. Do not use the DRF API client unless the example explicitly adds DRF.
- For deps/forms/urls internals, reuse `dependency_resolver`, `csrf_request`, `form_engine`, and the helpers in `tests/support/`.
- The suite expects a pre-configured Django. Do not call `django.setup()` yourself. `tests/django_setup.py` handles it.

### Coverage

- **`next/`**: CI and `make test` enforce 100% line coverage via `--cov-fail-under=100`.
- Files under `next/**/checks.py` and [next/checks/](next/checks/) are **excluded** from coverage (see `[tool.coverage.run] omit` in `pyproject.toml`). Do not chase coverage there.
- [tool.coverage.paths] collapses `next/` and `*/site-packages/next/` so coverage works identically for editable and wheel-installed runs.
- **Examples**: Each example must ship tests in `tests/` or `tests.py` and reach 100% coverage. `make test-examples` enforces `--cov-fail-under=100` per example, so a partially-covered example fails the build.

### Benchmarks

Micro-benchmarks in [tests/benchmarks/](tests/benchmarks/) guard the hot paths in every `next/<area>/` module against silent regressions. After each significant core change we expect a bench pass to keep the baseline honest. Framework work pays a compounding cost, so even sub-microsecond regressions matter at scale.

**Running locally**

- `make bench` runs all benchmarks with the `perf` marker under pytest-benchmark (warmup=1000, max-time=0.2s, min-rounds=10, gc disabled, results stored in `.benchmarks/`). For a before/after comparison: `make bench BENCH_EXTRA="--benchmark-save=before"`, apply your change, then `make bench BENCH_EXTRA="--benchmark-save=after --benchmark-compare='*_before'"`. JSON files land under `.benchmarks/`.
- Benchmarks are **excluded from `make test`** (ignored via `addopts`) and auto-marked `perf` by [tests/benchmarks/conftest.py](tests/benchmarks/conftest.py), so tests need no decorator of their own.
- Numbers are **only comparable on the same machine**. Do not cite local deltas in the PR. CodSpeed does the machine-stable comparison.
- `make bench-simulation` counts instructions under Valgrind in Docker, on the merge base with `origin/main` and on your working tree. It fails when a benchmark loses 10% or more, the threshold of the CodSpeed check. CodSpeed weighs the counts on its own runners, so a loss within a few points of the threshold can land on the other side of it there. Narrow it with `BENCH_PATHS=tests/benchmarks/pages`.

**CI integration**

The [CodSpeed workflow](.github/workflows/codspeed.yml) runs on every PR and every push to `main` that touches `next/`, `tests/benchmarks/`, the dependency files or the workflow itself. It uses a single Python version (3.13) and three CodSpeed instruments:

- **CPU simulation** runs the whole suite. It counts instructions in a simulated CPU instead of timing the runner, so results do not depend on the hardware and small regressions show up in the PR report. System calls are left out of the measure.
- **Memory** runs the whole suite and tracks every heap allocation, so a change that allocates more shows up even when it costs no CPU.
- **Walltime** times only the benchmarks marked `walltime` on a CodSpeed bare-metal macro runner. These are the benchmarks dominated by system calls (filesystem walks, module loads, sockets, Redis), whose real cost the simulation understates.

The simulation and memory runs are split into four shards each, and CodSpeed merges them into one report per commit. The walltime run spends macro runner minutes, so mark a benchmark `walltime` only when system calls dominate it. `make bench-codspeed` runs the suite locally under the same plugin, in walltime mode since the simulation needs Valgrind on Linux.

A benchmark must run under both plugins, so pass the arguments of a `pedantic` call through its `setup` return value, not through `args=` alongside `setup`, and do not pass a `name=` keyword to `benchmark(...)`.

**Adding a benchmark**

1. Mirror the `next/<area>/` layout: put the file at `tests/benchmarks/<area>/test_bench_<topic>.py`.
2. Set the group via `@pytest.mark.benchmark(group="<area>.<aspect>")`. Add `@pytest.mark.walltime` when system calls dominate the benchmark.
3. Reuse scaffolding: tree builders in [tests/benchmarks/factories.py](tests/benchmarks/factories.py), shared fixtures from [tests/fixtures.py](tests/fixtures.py) (loaded automatically).
4. Cover **both cold and warm** cases when the code has a cache (e.g. `mtime_hit`, `resolve_cached`). Deltas on hit paths are where regressions hide.
5. Keep each round cheap. A single bench should complete well under a second so the whole suite stays near a minute.

**Interpreting the numbers**

- Trust **Min** and **Median** for comparisons. `Max` is almost always a GC pause, not a signal.
- If `StdDev > Median`, the measurement is inherently noisy (GC, lazy rebuild). Cite **Min** only for those cases.
- `Rounds × Iterations` tells you how much the harness amortised the measurement. Higher is more stable.
- Units (`ns` / `μs` / `ms`) are per-group and auto-scaled. Only rows within the same group table are directly comparable.

**When to run**

Always run `make bench` locally when your change touches any `next/<area>/` file that has a mirror under `tests/benchmarks/<area>/`. That currently covers:

- **Hot-path modules** (run locally, results matter): `next/server/autoreload.py`, `next/components/{registry,backends}.py`, `next/assets/discovery.py`, `next/pages/{loaders,manager}.py`, `next/urls/{parser,backends,manager}.py`, `next/conf/settings.py`, `next/forms/{dispatch,manager,backends}.py`, `next/deps/resolver.py`, `next/partial/headers.py`, `next/ports.py`.
- Any caching or invalidation logic, regardless of area.
- Any code in a hot render, autoreload, or URL-generation path.

Non-hot paths (checks, one-shot app startup code, templatetag glue) need no `make bench` pass. `make bench-simulation` covers them.

## Examples

Each example under `examples/` should be self-contained, with a `README.md`, Django app(s) demonstrating the feature, and tests.

```text
examples/
└── feature-name/
    ├── README.md
    ├── config/
    ├── myapp/
    └── tests/
        ├── conftest.py
        └── test_*.py   # or tests/tests.py
```

Use [examples/file-routing/tests/conftest.py](examples/file-routing/tests/conftest.py) as the template for Django settings, `INSTALLED_APPS`, and the `client` fixture.

**New user-facing behavior** should normally include an example and tests. Small fixes or internal refactors may omit an example if maintainers agree in the PR.

## Documentation

Conventions for prose and Sphinx structure live under `docs/content/contributing/` (start with `writing-documentation.rst`).
Build locally using `make docs`. CI enables Sphinx warnings as errors.

## Pull requests

### Checklist

- [ ] `make ci` passes locally
- [ ] New or changed `next/` code is covered by tests (100% for non-`checks.py` files)
- [ ] TS changes: `next.min.js` rebuilt (`make build-js`) and vitest tests updated
- [ ] Example + tests when adding public API or behavior users copy from `examples/`
- [ ] Docs updated when behavior or usage changes
- [ ] `make bench-simulation` passes when the PR touches `next/` (see [Benchmarks](#benchmarks)). Confirm the CodSpeed report before requesting review
- [ ] Link issues with `Fixes #123` / `Closes #123` when applicable

### Branches

Use prefixes such as `feat/…`, `fix/…`, `docs/…`, `refactor/…`, `test/…`.

### Commits

Conventional commits:

```text
type(scope): short description
```

Examples: `feat(urls): add custom backend hook`, `fix(pages): handle missing template`, `docs: sync contributing guide`.

Use **draft** PRs for work in progress.

### Review

Maintainers check style with Ruff and mypy, review tests, and assess how the change fits `next/`. Response time depends on maintainer availability. This document does not define a fixed SLA.

## First contributions

Issues labeled [good first issue](https://github.com/next-dj/next-dj/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22) are the entry point for newcomers: small, atomic tasks that touch one area and carry enough context to start without deep framework knowledge. Discuss questions and the intended approach in the issue thread before opening a PR.

## Help

- Search [issues](https://github.com/next-dj/next-dj/issues) and prior PRs.
- Areas share a backbone (`registry.py`, `manager.py`, `backends.py` where they apply), but each area picks its own module set. Copy the closest existing area, not a fixed template.
- For failing coverage after `make test`, inspect terminal output and `htmlcov/index.html`.
- For quick test loops, run `uv run pytest tests/ -n auto` without coverage flags.
- If `uv build` fails on the JS step with a clear `npm` error, ensure the Node version of [.nvmrc](.nvmrc) is on `PATH` or set `NEXT_DJ_SKIP_JS_BUILD=1` when a valid bundle already exists.
