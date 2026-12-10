.. _faq-general:

General questions
=================

This page answers high-level questions about the project, its scope, and its lifecycle.

.. contents::
   :local:
   :depth: 2

What is next.dj and is it a Django replacement
----------------------------------------------

next.dj is a framework built on Django, not a replacement for it.
It adds file-based routing, a layout system, reusable components, form dispatch, and partial rendering on top of a regular Django project.
See :doc:`/content/intro/overview`, especially :ref:`intro-overview-django-unchanged`, for what stays stock Django versus what the framework adds.

Does the file router add per-request overhead
---------------------------------------------

Very little, and it does not grow with the number of pages.
The filesystem walk happens once at startup, and a request then resolves through a dictionary lookup for a static route or a walk down a trie of path segments for a parameterised one, so the cost scales with the depth of the request path.
See *Resolution performance* in :doc:`/content/topics/file-router` for the algorithm and the setting that restores the plain Django linear scan.

Which Django and Python versions are supported
----------------------------------------------

See the *Requirements* list in :doc:`/content/intro/install`.

Is next.dj production ready
---------------------------

Yes for a project that pins an exact release and reads what changed before it upgrades, and no for one that expects a frozen API and a long-term support line.
The code itself is held to the gates :doc:`/content/contributing/quality-gates` records.
The public API is a contract, and while the distribution is Alpha a release may still change it in ways that require edits to application code.
:ref:`misc-project-status-stability` states what that means for an upgrade, and :ref:`faq-safe-symbols` below defines what the contract covers.
Pin the Python and Django releases the matrix tests (see :doc:`/content/intro/install`), pin an exact next.dj release, and read the breaking changes in its release notes before taking it.

How do I follow the project
---------------------------

Watch the repository on GitHub, or only its releases, whose notes on :repo:`GitHub Releases <releases>` list the changes and the breaking changes of each version.
Releases ship through PyPI under the distribution name ``next.dj``, imported as ``next`` (see :doc:`/content/intro/install`).
Questions, bug reports, and feature requests go to a :repo:`repository issue <issues>`, which offers a template for each.
An offer to sponsor the project goes there too, see :ref:`misc-project-status-sponsoring`.

How is this different from plain Django forms
---------------------------------------------

A next.dj form needs no URL entry and no view.
Subclassing ``next.forms.Form`` or ``next.forms.ModelForm`` registers it and attaches a POST endpoint, CSRF, and a re-render-on-failure pipeline (see :doc:`/content/topics/forms/overview`).
A failed submission re-renders the origin page with the entered values and field errors instead of an error page, so the project writes no re-render code (see :doc:`/content/topics/forms/validation-rerender`).
A ``next.forms.FormWizard`` persists per-step data through a configured backend rather than hand-managed session keys (see :doc:`/content/topics/forms/wizard`).

When to use FormWizard versus hand-written session logic
--------------------------------------------------------

Use ``next.forms.FormWizard`` when a flow spans several steps that share a final commit, where a project would otherwise stash partial data in the session and wire step routing, back-navigation, and conditional branching by hand.
A single form, or two independent forms with no shared finalisation, does not need a wizard.

What about plugins
------------------

next.dj keeps no separate plugin registry, because an extension is an ordinary Django application or Python package.
It plugs into the seams :doc:`/content/topics/extending` lists, the settings-driven backends, the dependency providers, the signals, and the registries each subsystem owns.
Every seam that page names is documented under :doc:`/content/ref/index` and is public in the same way as the rest of the API.

What about a CLI
----------------

The framework adds no executable of its own and works through ``manage.py``.
It ships the ``routes``, ``permissions``, ``realtime``, and ``showmetadata`` commands and a ``runserver`` that serves the project over ASGI, see :doc:`/content/ref/management`.

.. _faq-safe-symbols:

Which symbols are safe to depend on
-----------------------------------

The rules below define the public surface.
First, anything exported from a top-level ``next.*`` package is safe to import, and so is any module the :doc:`/content/ref/index` pages document with an ``automodule`` entry.
The ``next.testing`` submodules are documented that way, so :doc:`/content/intro/tutorial05` imports ``SignalRecorder`` from ``next.testing.capture`` and :doc:`/content/topics/testing` imports ``NextClient`` from ``next.testing.client`` directly.

Second, symbols whose names start with a single underscore are internal and may change without notice, even when they appear in a module ``__all__``.
The underscore rule is binding and overrides any incidental re-export.

The extension seams, such as backend base classes, ports, and dependency providers, follow the same rules, so a seam documented under :doc:`/content/ref/index` is public.
A change that breaks any public name is listed under the breaking changes of the release notes, as :ref:`misc-project-status-stability` states.
The tiers a reference page groups its names into, as :doc:`/content/ref/forms` does, say which audience a name serves, not whether it is public.

See also
--------

.. seealso::

   :doc:`usage` for build-time questions.
   :doc:`troubleshooting` for runtime questions.
   :doc:`/content/security/overview` for what the framework inherits from Django and what it adds.
