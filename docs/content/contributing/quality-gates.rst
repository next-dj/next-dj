.. _contributing-quality-gates:

Quality gates
=============

Every pull request passes the same automated gates before a reviewer looks at it.
This page states what each gate measures, where the number comes from, and which command reproduces it locally.

.. contents::
   :local:
   :depth: 2

Where the gates run
-------------------

``make ci`` runs the core gates locally in one command.
It runs ``lint``, ``type-check``, ``build-js``, ``budget-js``, ``lint-js``, ``format-js-check``, ``type-check-js``, ``test-js-coverage``, ``test``, ``test-benchmarks``, ``test-examples``, and ``test-compat`` in that order.
``test-benchmarks`` runs every benchmark once as a plain test with no timing.
GitHub Actions runs the same work split across jobs, and adds the documentation build, the support matrix, the browser suites of the examples, the supply-chain checks, and the benchmark comparison, which ``make ci`` leaves out.

.. list-table:: Gates and where they run
   :header-rows: 1
   :widths: 34 33 33

   * - Gate
     - Local command
     - Continuous integration
   * - Python test suite and coverage
     - ``make test``
     - ``test`` job over the support matrix, and ``test-source`` on a full checkout
   * - Example projects
     - ``make test-examples``
     - ``test-examples`` job
   * - Example browser suites
     - ``make test-examples-e2e``
     - ``test-examples-e2e`` job
   * - Ecosystem compatibility
     - ``make test-compat``
     - ``test-compat`` job
   * - Lint and formatting
     - ``make lint``
     - ``lint`` job
   * - Static types
     - ``make type-check``
     - ``type-check`` job
   * - Client runtime
     - ``make lint-js``, ``make type-check-js``, ``make budget-js``, ``make test-js-coverage``
     - ``test-js`` job
   * - Documentation
     - ``make docs``
     - ``docs`` job
   * - Documentation links
     - ``make docs-linkcheck``
     - ``.github/workflows/links.yml``, on a schedule
   * - Documentation prose
     - ``make docs-lint``
     - ``docs`` job, and the ``prose-lint`` pre-commit hook
   * - Documentation code snippets
     - ``make docs-lint``
     - ``docs`` job, "Check documentation code snippets" step
   * - Benchmarks
     - ``make test-benchmarks``, ``make bench``, ``make bench-codspeed``, ``make bench-simulation``
     - ``test-benchmarks`` job, and the CodSpeed workflow on every pull request
   * - Supply chain
     - ``make pre-commit-run``
     - ``security`` and ``dependency-review`` jobs

Test order
----------

``pytest-randomly`` shuffles the suite on every run, so a test that leans on state another test left behind fails instead of passing by accident.
The seed is printed in the pytest header as ``Using --randomly-seed=<n>``, and passing that value back through ``--randomly-seed=<n>`` replays the exact order.
Benchmarks run with ``-p no:randomly``, because a paired comparison needs the same order on both sides.

Async tests
-----------

An async test is an ``async def test_`` function that pytest-asyncio runs in ``auto`` mode on a loop of its own.
After the test the plugin cancels the tasks the test left, closes its async generators and closes the loop.
A test keeps ``asyncio.run`` only when it asserts on what the loop shutdown itself does, or when its subject is sync code that runs with no loop in the thread.
Sync ORM code raises ``SynchronousOnlyOperation`` inside the loop, so database setup lives in a sync fixture, and a query in the middle of a scenario goes through ``sync_to_async`` under ``django_db(transaction=True)``.
That call runs on the one thread asgiref keeps for the process, whose connection lives as long as the run does, while ``asyncio.to_thread`` opens a connection on a thread of the test's loop that nothing closes.
The leak guard of the suite fails a test that leaves a database connection open on any thread but the main one and that asgiref thread.

Test coverage
-------------

The suite runs with ``--cov=next`` and ``--cov-fail-under=100``, so a single uncovered line or branch in ``next/`` fails the run.
The gate is identical locally and in continuous integration, which runs the suite against the installed wheel rather than the source tree.
A ``[tool.coverage.paths]`` mapping collapses ``next/`` and ``*/site-packages/next/`` so the two runs report the same numbers.
The ``test`` job starts a Redis service and sets ``REDIS_URL``, so ``tests/realtime/test_integration.py`` runs against a real server there, and a local run reaches it with ``REDIS_URL=redis://localhost:6379/0 make test``.
The service image is a copy in the GitHub container registry that ``.github/workflows/mirror.yml`` refreshes on a schedule, so the matrix does not depend on the anonymous pull limits of public registries.

Every system check module is measured like any other module, so each ``checks.py`` and ``checks/`` package of an area is held to the same gate.
Coverage runs with ``branch = true``, so a branch no configuration can reach is removed rather than covered.
The ``omit`` list in ``pyproject.toml`` names only tests, migrations, and the ``config/settings.py``, ``config/wsgi.py``, ``config/asgi.py``, and ``manage.py`` of example and test projects, so ``next/conf/settings.py`` stays inside the gate.

Each example project carries its own gate.
``make test-examples`` requires a ``tests/`` directory or a ``tests.py`` file in every example that ships a ``manage.py``, and it runs each one with ``--cov-fail-under=100``.
An example that is partly covered fails the build in the same way a partly covered core module does.

The client runtime has a matching gate.
``vitest.config.ts`` sets a threshold of 100 for lines, branches, functions, and statements over ``next/client/*.ts`` and ``next/client/entries/*.ts``, with ``next/client/adapters.ts`` excluded as the seam that wraps browser globals the test environment cannot model.

Lint and static types
---------------------

Ruff runs with ``select = ["ALL"]`` and a line length of 88, with the ignores and per-file rules declared in ``pyproject.toml``.
Private access across an object boundary fails ``SLF001``, with the Django and stdlib protocol names such as ``_meta`` and ``_default_manager`` allowed through ``flake8-self.extend-ignore-names``.
``ANN002`` and ``ANN003`` hold outside the tests, so variadics are annotated ``*args: object, **kwargs: object``.
The ``lint`` job runs ``ruff check next/`` and ``ruff format --check next/``, so a formatting drift fails the same way a rule violation does.
``make lint`` covers ``next/``, ``tests/``, and ``examples/``, which is wider than the job, and keeping those directories clean avoids a surprise in review.

Mypy runs over the ``next`` package in strict mode with the Django stubs plugin.
The configuration enables ``disallow_untyped_defs``, ``disallow_incomplete_defs``, ``warn_return_any``, ``warn_unreachable``, ``strict_equality``, and the ``explicit-override``, ``ignore-without-code``, ``redundant-self``, ``possibly-undefined``, and ``truthy-bool`` error codes.
``make type-check`` runs the same command the ``type-check`` job runs.

Benchmarks
----------

Benchmarks live in ``tests/benchmarks/`` and stay out of the default test run through ``--ignore=tests/benchmarks``.
``make bench`` runs them locally under pytest-benchmark with the ``perf`` marker, garbage collection disabled, result storage under ``.benchmarks/``, and the warmup and round counts that ``BENCH_FLAGS`` in the ``Makefile`` sets.
Local timings compare only against other timings from the same machine, so a pull request cites the CodSpeed report rather than a local delta.

The CodSpeed workflow runs on every pull request and every push to ``main`` on a single Python version, and CodSpeed posts its report on the pull request.
The CPU simulation instrument runs the whole suite and counts instructions instead of timing the runner, so the numbers do not depend on the hardware, but it leaves system calls out of the measure.
The memory instrument runs the whole suite as well and tracks every heap allocation.
The walltime instrument times only the benchmarks marked ``walltime`` on a CodSpeed bare-metal runner, the ones dominated by filesystem, socket, and Redis calls whose real cost the simulation understates.
``make bench-codspeed`` runs the suite locally under ``pytest-codspeed`` in walltime mode, since the simulation needs Valgrind on Linux.

``make bench-simulation`` runs that simulation in a Docker container on the merge base with ``origin/main`` and on the working tree, uncommitted edits included.
It fails when a benchmark loses 10% or more, the threshold of the CodSpeed check, so a regression shows before the push.
CodSpeed weighs the counts on its own runners, so a loss within a few points of the threshold can land on the other side of it there.
``BENCH_PATHS`` narrows the run to a directory or a file, and the costs of the merge base are kept under ``.benchmarks/simulation/``.
The memory and walltime instruments have no local counterpart.

Each benchmark checks its own result outside the measured body, so a call that degrades into an early exit fails the test instead of looking fast.
Groups are named ``<area>.<step>`` and mirror the area under ``tests/benchmarks/``, such as ``realtime.publish`` in ``tests/benchmarks/realtime/``.
The realtime benchmarks need no running Redis, and the Redis cases run on ``fakeredis``, which measures the client and Lua script overhead on an in-process emulator, not the latency of a Redis server.

Documentation build
-------------------

The ``docs`` job builds the manual with ``sphinx-build -T -W --keep-going -b html``.
It keeps the intersphinx inventories in the workflow cache until ``docs/conf.py`` or ``uv.lock`` changes, so an unreachable documentation host does not fail a build.
The link checker runs on a schedule in ``.github/workflows/links.yml``, because an external link breaks when its site changes rather than when a pull request does.
The ``-W`` flag turns every Sphinx warning into an error, so an unresolved cross reference, a page missing from a toctree, or an unregistered role fails the build.
``make docs`` adds ``-a`` and ``-E`` to force a full rebuild, which is what picks up a change under ``docs/_templates/``.
``uv run pre-commit run doc8 --all-files`` covers the reStructuredText style rules.

Neither the Sphinx build nor ``doc8`` sees semantic newlines, so ``docs/prose_lint.py`` covers that rule on its own.
It reports a line that holds the end of one sentence and the start of the next, and a sentence wrapped onto a second physical line, and it skips literal blocks, inline literals, roles, abbreviations, file names, and version numbers so the signal stays usable.
The ``docs`` job runs it before the build, ``make docs-lint`` runs it locally, ``make docs`` runs it before ``sphinx-build``, and the ``prose-lint`` pre-commit hook runs it over the changed files under ``docs/content/``.
The rule it enforces is stated in :doc:`style-guide`.

``docs/snippet_lint.py`` checks the code blocks themselves.
It parses every Python code block with :mod:`ast` to catch a syntax error, flags a ``NEXT_FRAMEWORK`` key that ``next/conf/defaults.py`` does not define, and reports an unbalanced DJX or Django template tag in a template block.
``make docs-lint`` runs it after ``docs/prose_lint.py``, and the ``docs`` job runs it as its own "Check documentation code snippets" step.
Both runs also cover the fenced code blocks of the agent skill under ``next/.agents/``.
``tests/test_skills.py`` checks the skill itself, its format, its links, the check codes and attributes it names, and that the project its example files describe passes ``manage.py check`` and its own test.

Support matrix
--------------

A dedicated ``build`` job produces the wheel and the source distribution once, and the matrix jobs install that wheel rather than running from the source tree.
Each matrix job then installs the latest patch of its Django series with ``uv pip install "django~=<series>.0"`` after the wheel is installed, which is deliberate and not a broken lockfile.
The matrix covers every combination the *Requirements* list in :doc:`/content/intro/install` names.
The matrix checkout leaves out ``next/client/`` and ``docs/``, so a ``test-source`` job runs the tests that compare the core with those trees on a full checkout and fails if any of them skips.

A separate ``test-compat`` job runs ``pytest tests/compat`` with the ``compat`` dependency group of ``pyproject.toml``, which declares a minimum for each ecosystem package it lists.
That job checks the framework against the ecosystem packages a project is likely to have installed already.
An ``asgiref`` job runs the suite against the lowest supported ``asgiref`` release and against the main branch of asgiref, and a failure on the main branch does not fail the run.

Client runtime
--------------

The ``test-js`` job type-checks the TypeScript sources with ``tsc --noEmit``, checks formatting with Prettier, lints with ESLint, and builds the bundles with esbuild, which :doc:`/content/internals/client-runtime` lists.

.. list-table::
   :header-rows: 1
   :widths: 30 26 44

   * - Bundle
     - Entry point
     - When a page loads it
   * - ``next.min.js``
     - ``next/client/next.ts``
     - On every page, the core runtime behind ``window.Next``.
   * - ``next.scripts.min.js``
     - ``next/client/entries/scripts.ts``
     - Only when the init payload carries ``$scripts`` or ``$consent``, or page code calls ``Next.ready("scripts")``, for consent and third-party scripts.
   * - ``next.stream.min.js``
     - ``next/client/entries/stream.ts``
     - Only once a scan finds a ``data-next-stream`` container.
   * - ``next.ws.min.js``
     - ``next/client/entries/ws.ts``
     - Only while the ``ws`` transport is active, for the WebSocket delivery of a stream.
   * - ``next.csrf.min.js``
     - ``next/client/entries/csrf.ts``
     - Only when a mutation or the first focus in an action form needs a deferred CSRF token, for the fetch that mints it.
   * - ``next.zones.min.js``
     - ``next/client/entries/zones.ts``
     - Only for a stream container, a ``data-next-poll`` zone, or a refresh, asked for by an operation, by ``Next.partial.refresh()``, by an accepted layer that names zones, or by a page Back restores, for the zone refresh and the zone poller.
   * - ``next.dev.min.js``
     - ``next/client/entries/dev.ts``
     - Only under ``DEBUG``, when the payload carries ``$dev``, for the development diagnostics.
   * - ``next.forms.min.js``
     - ``next/client/entries/forms.ts``
     - Only once a scan finds a validated form or a ``data-next-target`` outside a link and the form of an action, for inline validation and filter forms.
   * - ``next.layers.min.js``
     - ``next/client/entries/layers.ts``
     - Only once a scan finds a layer link or an envelope opens a layer, for the modal layers.
   * - ``next.more.min.js``
     - ``next/client/entries/more.ts``
     - Only once a scan finds a ``{% more %}`` link that sets ``prune=`` or ``url=``, for the pruning and the address of the list.
   * - ``next.boundaries.min.js``
     - ``next/client/entries/boundaries.ts``
     - Declared by a streamed page, by a page whose partial responses may stream, and by a page with a client-trip boundary or an error UI that offers a retry.
   * - ``next.reload.min.js``
     - ``next/client/entries/reload.ts``
     - Declared by a page with a ``reload="loading"`` zone or with a layer link whose zone has a ``loading.<zone>.djx``.
   * - ``next.router.min.js``
     - ``next/client/entries/router.ts``
     - Declared by every routed document while the client router is on, for the router with its snapshots, scroll restore, and the navigation of a ``GET`` form.
   * - ``next.intent.min.js``
     - ``next/client/entries/intent.ts``
     - Named by the router, which loads it once the page is idle, for the prefetch of links and layers and the active-link pass.

The job then enforces a gzip budget on every bundle, each set in ``next/client/budget.mjs``.
``make budget-js`` runs the same check on the bundles built last.
It compresses with the zlib of Node, because the ``gzip`` of macOS and of Linux give different sizes for one file.
The job finishes with the vitest run and its coverage thresholds.

Growth of the core file past its budget calls for a lazily loaded chunk first, and the core budget is raised only for code that a page without any chunk needs.
A chunk that is lazy already has no further code to move out, so its own budget is the one a change raises.
Either raise states its reason in the change.

``next/client/next.ts`` is the entry point that mounts ``window.Next`` and pulls in the morph, apply, wire, layer, trigger, asset, and stream modules, and each chunk entry point hands itself to it when it evaluates.
``make build-js`` runs the same single esbuild call locally, minifying each bundle into ``next/static/next/`` with a source map beside it and targeting ES2022.
The map is external and the bundle carries no ``sourceMappingURL`` comment, so browser devtools load the map only when a developer points them at it, while manifest storage finds no reference to rewrite at ``collectstatic`` time.
``build_hooks.py`` reads every bundle before packaging and raises on a missing one or one that carries the comment, and ``NEXT_DJ_SKIP_JS_BUILD=1`` skips the npm run and packages the bundle already on disk.
The compiled files are build products rather than tracked source files, and the packaging configuration lists them as build artefacts so a distribution carries them.

Supply chain
------------

The ``security`` job runs the ``typos`` and ``uv-lock`` pre-commit hooks over all files, so a lockfile that drifts from ``pyproject.toml`` fails.
On a pull request, a ``dependency-review`` job inspects dependency changes and fails on a vulnerability of moderate severity or higher.
Every third-party action is pinned by commit SHA, with its release tag in a comment.

See also
--------

.. seealso::

   :repo:`CONTRIBUTING.md <blob/main/CONTRIBUTING.md>` for environment setup, the project layout, and the pull request process.
   :doc:`/content/internals/contributing-notes` for the conventions the framework code follows.
   :doc:`/content/misc/project-status` for the supported versions and the public API surface.
