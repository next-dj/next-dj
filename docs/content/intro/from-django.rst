.. _intro-from-django:

Coming from Django
==================

next.dj keeps Django underneath and replaces the wiring layer above it.
This page maps the Django concepts a reader already knows onto their next.dj counterparts.
Each row links to the page that owns the detail, so this page stays a lookup table rather than a second explanation.

What next.dj replaces
---------------------

The left column names the Django idiom, the middle column names the shape that takes its place, and the right column links to the page that documents the mechanism in full.

.. list-table::
   :header-rows: 1
   :widths: 28 42 30

   * - Django
     - next.dj
     - Detail
   * - A ``path()`` entry in ``urls.py`` for every view
     - A directory under a page root, with one ``include("next.urls")`` in the root URLconf
     - :doc:`/content/topics/file-router`
   * - A view function or a class-based view
     - A ``page.py`` module beside a ``template.djx``
     - :doc:`/content/topics/pages`
   * - ``TemplateView`` with no logic of its own
     - A directory holding only a ``template.djx``, which the router serves as a virtual route
     - :doc:`/content/topics/file-router`
   * - ``get_context_data``
     - ``@context("name")`` callables declared in ``page.py``
     - :doc:`/content/topics/context`
   * - ``self.kwargs["note_id"]``
     - A ``[int:note_id]`` directory segment read through ``DUrl[int]``
     - :doc:`/content/topics/file-router`
   * - ``request.GET.get("page")``
     - A parameter annotated ``DQuery[int]``
     - :doc:`/content/topics/dependency-injection`
   * - ``FormView`` with its URL entry, its template, and its redirect
     - A ``Form`` or ``ModelForm`` subclass that registers itself and gains a POST endpoint
     - :doc:`/content/topics/forms/overview`
   * - ``form_valid``
     - ``on_valid``
     - :doc:`/content/topics/forms/actions`
   * - ``success_url``
     - ``Meta.success_url``
     - :doc:`/content/topics/forms/actions`
   * - ``LoginRequiredMixin`` and ``PermissionRequiredMixin``
     - ``Meta.login_required`` and ``Meta.permission_required``
     - :ref:`topics-forms-actions-guards`
   * - ``{% extends "base.html" %}``
     - An ancestor ``layout.djx`` that wraps every page below its directory
     - :doc:`/content/topics/layouts`
   * - ``{% block title %}`` in every child template
     - A ``metadata`` dict or a ``@page.metadata`` callable in ``page.py``, rendered by one ``{% metadata %}`` tag in the root layout
     - :doc:`/content/topics/seo/metadata`
   * - ``{% include "_card.html" %}``
     - ``{% component "card" %}``, a folder carrying its own template, Python, CSS, and JS
     - :doc:`/content/topics/components`
   * - ``reverse("notes:detail", args=[note.id])``
     - ``page_reverse("notes/[int:id]", id=note.id)``
     - :doc:`/content/topics/url-reversing`
   * - ``django.test.Client``
     - ``NextClient``, a subclass that adds action and zone helpers
     - :doc:`/content/topics/testing`
   * - A second view and URL with ``hx-get`` and ``hx-trigger="load"`` for a slow widget
     - A ``loading.djx`` beside the component, with no view and no URL
     - :doc:`/content/topics/boundaries/index`
   * - ``try`` and ``except`` in the view around a widget that can fail
     - An ``error.djx`` beside the component
     - :doc:`/content/topics/boundaries/errors`
   * - ``hx-boost`` or Turbo Drive for navigation without a full reload
     - The client router, on by default
     - :doc:`/content/topics/router/index`
   * - A full page reload after every POST
     - A ``{% zone %}`` block the server re-renders on its own
     - :doc:`/content/topics/partial-rendering/index`

The table maps shapes, not a mechanical rewrite.
A ``FormView`` carries a URL, a view class, and a redirect target, and the next.dj replacement folds all three into one class declaration.
:doc:`/content/topics/forms/overview` has a class-based-view mapping of its own that covers the remaining hooks.

Every file-routed page also gets a generated ``next:page_...`` name that plain ``reverse`` and ``{% url %}`` accept, which is what the tutorial uses throughout.
``page_reverse`` names the directory shape instead of the generated name, so a caller never spells the normalisation rule out by hand.

What next.dj extends
--------------------

Two Django subsystems keep working exactly as in a stock Django project and gain an extra source.

Template context processors.
   The processors listed in the ``TEMPLATES`` entry that names ``next.templates.NextTemplates`` run for file-routed pages as well.
   Each page backend may add more under its ``OPTIONS.context_processors`` key, and the framework merges both lists with duplicates dropped.
   See :doc:`/content/topics/context` for the merge order.

Static files.
   ``django.contrib.staticfiles``, ``STATICFILES_DIRS``, ``{% static %}``, and ``collectstatic`` behave as in any Django project.
   The project lists ``next.assets.NextStaticFilesFinder`` in ``STATICFILES_FINDERS`` beside Django's own finders, and it serves the CSS and JS files sitting next to a page or a component, whose tags the framework injects into the ``{% collect_styles %}`` and ``{% collect_scripts %}`` slots.
   The framework adds no finder itself, and ``manage.py check`` reports a missing one as :checkcode:`next.assets.E011`.
   See :doc:`/content/topics/assets/overview`.

.. _intro-from-django-unchanged:

What stays the same
-------------------

next.dj adds no middleware to ``MIDDLEWARE`` on its own and no model layer, so the following stay Django's.

- Models, the ORM, and migrations are untouched.
- ``django.contrib.admin`` is included as usual, see :doc:`/content/howto/integrate-django-admin`.
- Authentication, permissions, and sessions come from ``django.contrib.auth``.
- The ``MIDDLEWARE`` list is yours, and the framework contributes no entry to it.
- Management commands, caching, signals, and internationalisation follow Django's documentation.
- Ordinary ``.html`` templates rendered by hand-written views keep rendering.
- Plain Django views coexist with file-routed pages, see *Coexisting with plain Django views* in :doc:`/content/topics/pages`.
- A link to a plain Django view loads as a document, since the client router takes over only the links to pages, see :ref:`topics-router-scope`.

.. warning::

   ``request.next`` is reserved for next.dj.
   A middleware or view that assigns it, ``None`` included, makes the framework raise ``ImproperlyConfigured`` on its next read, so keep project state under another attribute, see :ref:`ref-request-next`.

Where to start
--------------

Install the package first, then build the Notes application to see each replacement in a running project.
:doc:`install` covers the settings block and the single ``include`` line.
:doc:`tutorial01` starts the seven-part walkthrough.

.. seealso::

   :doc:`overview` for the mental model behind the file router, layouts, and actions.
   :doc:`/content/faq/usage` for short answers to the questions that follow a port.
   :doc:`/content/misc/glossary` for the nouns this documentation uses.
