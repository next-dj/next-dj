.. _internals-contributing:

Contributor notes
=================

This page collects the conventions that the framework code itself follows.
It covers module layout, naming rules, and the invariants each subsystem must preserve.
Read it before sending a patch that touches the core packages.

.. note::

   This page targets **framework contributors** editing ``next/``.
   Documentation authoring rules live under :doc:`/content/contributing/index`.
   Contribution workflow (tooling, CI, benchmarks, PR checklist) lives in :repo:`CONTRIBUTING.md <blob/main/CONTRIBUTING.md>`.

.. contents::
   :local:
   :depth: 2

A patch passes through a fixed set of gates before it merges.

.. mermaid::

   flowchart LR
       lint[Lint] --> types[Types]
       types --> tests[Tests]
       tests --> checks[System checks]
       checks --> pr[Pull request]

Conventions
-----------

Module layout
~~~~~~~~~~~~~

Each subsystem keeps a shallow layout, while the size and number of its submodules vary from area to area.
:doc:`adding-an-area` states the backbone contract a new area follows.
A new submodule joins ``__init__.py`` only when its public surface needs a shorter import path.
A submodule grows into a package of its own only when one concern splits across several bodies, and its façade keeps the import path the callers already use.

Module names are one word.
A compound name such as ``dispatch_build.py`` is not used, so a split turns the module into a package of one-word submodules instead.
``next/forms/dispatch/`` is the worked example, with ``effects``, ``permissions``, ``responses``, and ``wizard`` behind the façade in ``__init__.py``, and the import path stays ``next.forms.dispatch``.
The single exception is ``next/templatetags/next_static.py``, whose name Django dictates.

The recurring per-area module names are fixed, so a reader finds the same concern under the same name in every area.
``registry.py`` holds the ordered registrations, ``manager.py`` the façade over the backends, ``backends.py`` the settings-driven contract, ``markers.py`` the frozen dataclasses, ``providers.py`` the dependency providers, ``signals.py`` the area signals, ``checks.py`` the system checks, ``codes.py`` the check codes, ``manifest.py`` the startup wiring, ``lifecycle.py`` the participants of the page request, ``dispatch.py`` the action pipeline, ``ports.py`` the area's implementation of the cross-area protocols, and ``errors.py`` the area's public exceptions.

Machinery shared across areas lives in a flat module at the root of ``next/`` rather than in a package, and never in a package whose name starts with an underscore.
``backends.py``, ``caches.py``, ``connections.py``, ``csrf.py``, ``diagnostics.py``, ``discovery.py``, ``djx.py``, ``errors.py``, ``grammar.py``, ``html.py``, ``identity.py``, ``intercept.py``, ``interpolation.py``, ``introspect.py``, ``lifecycle.py``, ``manifest.py``, ``marks.py``, ``middleware.py``, ``paths.py``, ``ports.py``, ``reads.py``, ``requests.py``, ``seeding.py``, ``signals.py``, ``stamps.py``, ``streams.py``, ``templates.py``, ``utils.py``, and ``wire.py`` are those modules, and :ref:`internals-subsystem-dependencies` places each one in its layer.
``next/ports.py`` holds the narrow Protocol ports that let one area call another without importing it, each one reached through a slot that ``AppConfig.ready()`` binds once at startup.
The protocol and the slot live there, the implementation lives in the ``ports.py`` of the area that owns it, so ``next/urls/ports.py`` supplies the route access and ``next/assets/ports.py`` the assets.

Annotations
~~~~~~~~~~~

Modules that participate in dependency resolution never use ``from __future__ import annotations``.
This applies to ``page.py``, ``component.py``, every action handler, every ``get_initial`` and ``get_form_kwargs`` callable, and every ``deps.py`` that registers a named dependency.
It also applies to every ``sitemap.py`` and to the module ``SEO["ROBOTS"]`` names, where :checkcode:`next.seo.E016` reports the import.
The DI resolver resolves the hints of a callable once through ``typing.get_type_hints``, and a stringified generic it cannot evaluate stays a string that ``typing.get_origin`` reads as ``None``.
The provider contracts in ``next/deps/providers.py`` are exempt, because the resolver never introspects their annotations, so that module keeps the future import to defer its ``TYPE_CHECKING`` imports.

Public callables
~~~~~~~~~~~~~~~~

Names exposed through ``@page.context``, ``@component.context``, ``@action``, and through provider classes never start with an underscore.
``@context`` imported from ``next`` is the documented alias for ``@page.context`` used in page modules.
Names prefixed with ``_`` stay module internal.

System checks
~~~~~~~~~~~~~

Every check lives next to the subsystem it validates.
An id reads ``next.<area>.<level letter><number>``, such as :checkcode:`next.assets.W016`.
Each area numbers its errors and its warnings from ``001``, a refined condition keeps its number, and the id of a removed check is never reused.
A new check function lands in the area's checks and registers with ``@register`` when that module is imported.
A new area's checks module is named by the ``checks`` field of the area manifest, and ``tests/checks/test_catalog.py`` fails until it is.
The area's checks are one module while one file holds them, and a package of one-word submodules once it does not, as in ``next/forms/checks/``, ``next/partial/checks/``, ``next/seo/checks/``, and ``next/pages/checks/``, the largest of them.
A check builds its message through a ``CheckCode`` constant declared in the ``codes.py`` of its area, which the ``codes`` field of the manifest names, see :ref:`internals-adding-an-area-codes`.
Every checks module is held to the coverage gate like any other module, and a branch no configuration reaches is removed.

The catalogue binds a core check alone.
A third-party package registers its checks the ordinary Django way, by decorating them with ``django.core.checks.register`` from a module its ``AppConfig.ready`` imports, and the framework neither knows nor needs to know about them.
Decorating with ``@register(NEXT)`` from ``next.checks`` puts a third-party check under the ``next`` tag, so ``manage.py check --tag next`` reaches it beside the framework ones, which is the only coupling on offer.
The difference is a place in the area manifests, which a package outside ``next/`` neither gets nor needs.
A package of your own declares its codes the same way, under its own label, see :doc:`/content/howto/declare-your-own-check-codes`.

Signals
~~~~~~~

Every signal lives in a ``signals`` submodule of its subsystem.
The aggregator ``next.signals`` re-exports each name.
A new signal adds an entry to the aggregator, to the topic catalog in ``docs/content/topics/signals.rst``, and to the reference page ``docs/content/ref/signals.rst``.
See :doc:`/content/contributing/writing-documentation` for the canonical coverage map.

Module docstrings
~~~~~~~~~~~~~~~~~

Test modules carry no module-level docstring.
Every production module opens with a one-line summary at the top.

Imports
~~~~~~~

Every ``import`` lives at the top of the module.
Imports inside functions or methods are not used, including inside tests.

Docstrings
~~~~~~~~~~

A docstring is one summary line, or at most a short paragraph.
Examples, enumerations, and historical notes belong in the guide documentation, not in docstrings.

Prose punctuation
~~~~~~~~~~~~~~~~~

The same punctuation rules that bind the documentation also bind every docstring, comment, and log message in ``next/``.
No semicolon joins two clauses.
No em or en dash separates one statement from the next.
The full rule set lives in :doc:`/content/contributing/style-guide`.

Decorative separators
~~~~~~~~~~~~~~~~~~~~~

CSS, JavaScript, and Jinja files in ``docs/_static`` and ``docs/_templates`` carry no decorative ``/* ---- section ---- */`` banners.
A comment explains a non-obvious choice and nothing else.

Testing the framework
---------------------

The repository ships its own pytest suite plus a per example suite under ``examples/``.

.. code-block:: bash
   :caption: shell

   uv run pytest
   uv run pytest examples/admin
   uv run python examples/admin/manage.py check

The system checks run through an example project because the framework itself ships no ``manage.py``.
Always run the framework suite and the system checks before opening a pull request.

Public API tests
----------------

When introducing or removing a public API, update the import-presence coverage in ``tests/test_public_api.py`` or the matching area suite so an accidental removal fails CI.

Code style
----------

The project uses ``ruff`` for linting and ``mypy`` for static type checks.
Run both before submitting.

.. code-block:: bash
   :caption: shell

   uv run ruff check
   uv run mypy next/

See also
--------

.. seealso::

   :repo:`CONTRIBUTING.md <blob/main/CONTRIBUTING.md>` for the full contribution workflow (setup, testing, benchmarks, PRs).
   :doc:`/content/contributing/writing-documentation` for the documentation rules.
