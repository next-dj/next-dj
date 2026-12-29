.. _contributing-writing-documentation:

Writing documentation
=====================

This page describes how to write new documentation pages for next.dj and how to review pull requests that touch the docs.

.. contents::
   :local:
   :depth: 2

Where pages live
----------------

The documentation tree lives under ``docs/content/``.
The layout follows the Django convention.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Section
     - Purpose
   * - ``intro/``
     - Tutorial pages and the install guide.
   * - ``topics/``
     - In depth coverage of each subsystem.
   * - ``howto/``
     - Recipes for common tasks.
   * - ``ref/``
     - Module by module API reference.
   * - ``internals/``
     - How the framework works under the hood.
   * - ``deployment/``
     - Production deployment guidance.
   * - ``security/``
     - Threat model and best practices.
   * - ``faq/``
     - Common questions grouped by topic.
   * - ``misc/``
     - Glossary, design philosophy, and :doc:`/content/misc/examples`.
   * - ``contributing/``
     - Contribution workflow and writing guidance.

Picking the right section
-------------------------

Use this decision tree when the right place for a new page is unclear.

A step by step lesson with checkpoints.
   It belongs under ``intro/``.

An in-depth explanation of a concept.
   It belongs under ``topics/``.

An answer to a task shaped question (How do I X).
   It belongs under ``howto/``.

The reference of a module, decorator, or signal.
   It belongs under ``ref/``.

An explanation of how a subsystem works inside.
   It belongs under ``internals/``.

If still in doubt, ask in a draft pull request.

Page templates
--------------

Each section uses a consistent template.

Tutorial.
   Goal, Prerequisites, Walkthrough, Checkpoint, Next steps.

Topic.
   Overview, Concepts, Usage, Common patterns, See also.
   Starts with a leading paragraph and ``.. contents:: :local:``.

How-To.
   Problem, Solution, Walkthrough, Verification, See also.
   Aim for under 150 lines.
   Multi-part integrations (streaming, admin shell, cross-cutting security) may exceed that when splitting the flow would hurt verification steps.

Reference.
   Module summary, Public API, Configuration, Signals, See also.
   Body is generated through ``autodoc`` directives.

Internals.
   Overview, Pipeline (with a mermaid diagram), Implementation notes, Extension points, See also.

One canonical source per fact
-----------------------------

Each technical fact has one canonical home in the documentation tree.
Examples are the resolution order for context, the exact order of startup hooks, and a specific setting name.
Other pages may reference it with ``.. seealso::`` or a sentence-level link, but they never reproduce the fact independently.
When the implementation changes, updating one page is enough.

Checklist for settings and system checks.
   Before describing a ``NEXT_FRAMEWORK`` key or a system check error, search ``docs/content/`` for every existing mention of that name.
   Read the code path that implements it (start from ``next/conf/defaults.py`` for settings).
   Write or update the canonical description in ``ref/settings.rst`` or ``ref/system-checks.rst``, then make every other mention a sentence-level cross-reference or a ``.. seealso::`` pointer.
   This prevents the divergence where ``ref/`` and ``deployment/`` describe the same flag with different meanings.
   A contributor who adds, changes, or retires a ``next.*.checks`` error or warning id writes the condition as the docstring under its ``CheckCode`` constant in the ``codes.py`` of the area, which ``ref/system-checks.rst`` renders, keeps the number of a refined condition, and never reuses the number of a removed code, as :doc:`/content/ref/system-checks` states.

Version numbers and compatibility notes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Do not mention the framework's current version number in user-facing pages.
Do not include backward-compatibility notes, migration guidance, or phrases like "as of version X" or "this was changed in Y".
The documentation describes how the framework works now.
Release history belongs in the description of each pull request and in the release notes on GitHub Releases, not in the manual.
Do not use Sphinx ``.. versionadded::`` or ``.. versionchanged::`` directives in user-facing pages.
They duplicate the same problem under a different syntax.

Runtime matrices
~~~~~~~~~~~~~~~~

The *Requirements* section of :doc:`/content/intro/install` documents supported Python and Django releases in one place.
On other pages link back with a short sentence such as "Use a supported Python and Django release (see :doc:`/content/intro/install`)" instead of copying the bullet list.
Fragmented matrices drift out of sync with ``pyproject.toml`` and CI.

Examples and code blocks
~~~~~~~~~~~~~~~~~~~~~~~~

Keep filenames aligned with the Notes tutorial unless the page names another sample project.

Paste runnable snippets when practical.

Prefer adapting excerpts from ``examples/`` over speculative shortcuts.

Style rules
-----------

Read :doc:`style-guide` before writing.
The rules cover punctuation, sentence length, headings, code blocks, admonitions, and links.

Diagrams
--------

Every internals page includes a mermaid diagram.
Diagrams live inline through ``.. mermaid::`` directives.

Workflow
--------

A typical change goes through the steps below.

1. Branch from ``main``.
2. Add or update pages under ``docs/content/``.
3. Build with ``make docs``, which runs ``make docs-lint`` first and then ``uv run --isolated --python 3.13 --no-dev --group docs sphinx-build -aETW --keep-going -b html docs docs/_build``.

A green build is a hard precondition for merge.
Local builds reveal anchor and cross reference issues quickly.

System checks
-------------

Run ``uv run python examples/admin/manage.py check`` after every change that affects the API surface or the system checks, because the framework itself ships no ``manage.py``.
The output makes sure that no contributed check broke during development.
See :doc:`/content/internals/contributing-notes` for the canonical description of that invocation.

Linting the docs
----------------

The project uses ``doc8`` for RST style.

.. code-block:: bash
   :caption: shell

   uv run pre-commit run doc8 --all-files

The linter catches trailing whitespace and inconsistent indentation.
It does not police line length, because semantic newlines put one sentence on one line however long that sentence runs.

``docs/snippet_lint.py`` checks every code block instead of the surrounding prose.
It parses Python blocks with :mod:`ast`, flags a ``NEXT_FRAMEWORK`` key that ``next/conf/defaults.py`` does not define, and catches an unbalanced template tag, and :doc:`quality-gates` states where it runs.

Translation notes
-----------------

The documentation is written in English.
Translations are not part of the project.

Coverage map
------------

A change to ``next/`` code comes with a check of whether the corresponding documentation needs updating.
The agent skill under ``next/.agents/skills/`` ships in the package and teaches the same API, so a change that alters a recommended pattern updates the reference file of its area there as well.
The table below lists the public package, its primary narrative page, and its reference page.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Package
     - Narrative (topics / howto)
     - Reference
   * - ``next.pages``
     - :doc:`/content/topics/pages`, :doc:`/content/topics/layouts`, :doc:`/content/topics/context`, :doc:`/content/topics/seo/index`
     - :doc:`/content/ref/pages`
   * - ``next.components``
     - :doc:`/content/topics/components`
     - :doc:`/content/ref/components`
   * - ``next.urls``
     - :doc:`/content/topics/file-router`, :doc:`/content/topics/url-reversing`
     - :doc:`/content/ref/urls`
   * - ``next.forms``
     - :doc:`/content/topics/forms/index`
     - :doc:`/content/ref/forms`
   * - ``next.assets``
     - :doc:`/content/topics/assets/index`
     - :doc:`/content/ref/assets`
   * - ``next.partial``
     - :doc:`/content/topics/partial-rendering/index`
     - :doc:`/content/ref/partial`
   * - ``next.realtime``
     - :doc:`/content/topics/realtime`, :doc:`/content/howto/stream-live-updates-with-sse`, :doc:`/content/howto/stream-over-websockets`, :doc:`/content/howto/fan-out-across-processes-with-redis`, :doc:`/content/howto/bind-tickets-to-your-own-identity`, :doc:`/content/howto/deliver-events-durably`, :doc:`/content/howto/count-down-to-a-server-deadline`, :doc:`/content/howto/write-a-broker-backend`
     - :doc:`/content/ref/realtime`
   * - ``next.seo``
     - :doc:`/content/topics/seo/quickstart`, :doc:`/content/topics/seo/sitemaps`, :doc:`/content/topics/seo/robots`
     - :doc:`/content/ref/seo`
   * - ``next.site``
     - :doc:`/content/topics/seo/site`
     - :doc:`/content/ref/site`
   * - ``next.scripts``, ``next.consent``
     - :doc:`/content/topics/scripts/index`
     - :doc:`/content/ref/scripts`
   * - ``next.csrf``
     - :doc:`/content/security/csrf-and-forms`
     - :doc:`/content/ref/csrf`
   * - ``next.deps``
     - :doc:`/content/topics/dependency-injection`
     - :doc:`/content/ref/deps`
   * - ``next.permissions``
     - :doc:`/content/topics/permissions`
     - :doc:`/content/ref/permissions`
   * - ``next.conf``
     - :doc:`/content/topics/project-layout`
     - :doc:`/content/ref/conf`, :doc:`/content/ref/settings`
   * - ``next.server``
     - :doc:`/content/internals/autoreload`
     - :doc:`/content/ref/server`
   * - ``next.testing``
     - :doc:`/content/topics/testing`
     - :doc:`/content/ref/testing`
   * - ``next.management``
     - :doc:`/content/topics/testing`
     - :doc:`/content/ref/management`
   * - ``next.apps``
     - :doc:`/content/internals/overview`
     - :doc:`/content/ref/apps`
   * - ``next.signals``
     - :doc:`/content/topics/signals`
     - :doc:`/content/ref/signals`
   * - ``next.utils``
     - :doc:`/content/topics/file-router`
     - :doc:`/content/ref/utils`
   * - ``next.checks``
     - :doc:`/content/faq/troubleshooting`
     - :doc:`/content/ref/system-checks`
   * - ``next.templatetags``
     - :doc:`/content/topics/assets/template-tags`, :doc:`/content/topics/forms/templates`
     - :doc:`/content/ref/template-tags`
   * - ``next.ports``
     - :doc:`/content/topics/extending`
     - :doc:`/content/ref/ports`
   * - ``next.errors``
     - :doc:`/content/faq/troubleshooting`
     - :doc:`/content/ref/errors`
   * - ``next.backends``
     - :doc:`/content/topics/extending`
     - :doc:`/content/ref/backends`
   * - ``next/client``
     - :doc:`/content/topics/partial-rendering/index`, :doc:`/content/topics/partial-rendering/co-located-js`
     - :doc:`/content/ref/client`, :doc:`/content/ref/client-extras`
   * - ``next.middleware``
     - :doc:`/content/topics/caching`, :doc:`/content/deployment/checklist`
     - :doc:`/content/ref/pages`
   * - ``next.pages`` decorators and metadata
     - :doc:`/content/topics/seo/metadata`
     - :doc:`/content/ref/metadata`, :doc:`/content/ref/decorators`
   * - ``next.boundaries``
     - :doc:`/content/topics/boundaries/errors`, :doc:`/content/howto/contain-a-failure-with-an-error-boundary`
     - :doc:`/content/ref/boundaries`
   * - ``next.defer``
     - :doc:`/content/topics/boundaries/index`, :doc:`/content/topics/boundaries/loading`, :doc:`/content/topics/boundaries/streaming`, :doc:`/content/topics/boundaries/async`
     - :doc:`/content/ref/defer`
   * - ``next.router``
     - :doc:`/content/topics/router/index`
     - :doc:`/content/ref/router`
   * - ``next.compression``
     - :doc:`/content/topics/compression`, :doc:`/content/howto/enable-response-compression`
     - :doc:`/content/ref/compression`
   * - ``next.bridge``
     - :doc:`/content/topics/boundaries/async`
     - :doc:`/content/ref/bridge`
   * - ``next.transactions``
     - :doc:`/content/howto/run-a-page-in-a-transaction`
     - :doc:`/content/ref/transactions`
   * - ``next.views``
     - :doc:`/content/topics/pages`
     - :doc:`/content/ref/views`

An edit to the signal aggregator in ``next/signals.py`` updates :doc:`/content/topics/signals` and :doc:`/content/ref/signals` so every re-exported name and payload matches the module.

A new example in ``examples/`` updates ``examples/README.md`` and adds or adjusts the row in :doc:`/content/misc/examples`.

Cross references
~~~~~~~~~~~~~~~~

Prefer absolute paths from the manual root (for example ``:doc:`/content/topics/pages```) in new prose so links remain valid if a page moves between toctrees.

See also
--------

.. seealso::

   :doc:`style-guide` for the style rules.
   :doc:`/content/internals/contributing-notes` for framework code conventions.
