.. _howto-adopt-in-an-existing-project:

Adopt next.dj in an existing project
====================================

Problem
-------

A running Django project wants file-routed pages without porting every view at once, and it wants a way back if a section does not work out.

Solution
--------

Make the install edits without moving anything, so every existing route keeps answering ahead of the file router.
Then move one section at a time into a page tree and delete its ``path()`` entries once the pages are ready.
Putting the entries back is the rollback.

Walkthrough
-----------

The walkthrough moves the ``/blog/`` section of a project whose ``blog`` application serves it through hand-written views.

Install without moving anything
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Apply the edits of :ref:`intro-install-project` to the existing settings.
``next`` goes into ``INSTALLED_APPS`` below ``django.contrib.admin`` and above ``django.contrib.staticfiles``, the existing ``TEMPLATES`` entry names ``next.templates.NextTemplates`` as its backend, and the next.dj finder joins ``STATICFILES_FINDERS``.
The existing ``.html`` templates keep rendering through that backend, see :ref:`intro-install-templates` for the ``loaders`` option it replaces.
An entry that sets its own ``loaders`` lists only the loaders of ``next.djx``, with ``next.djx.CachedLoader`` wrapping any other, and :checkcode:`next.apps.E006` reports one that compiles outside the dialect, see :ref:`ref-template-tags-backend`.

Append the file router as the last entry of the root URLconf.

.. code-block:: python
   :caption: config/urls.py

   from django.contrib import admin
   from django.urls import include, path

   urlpatterns = [
       path("admin/", admin.site.urls),
       path("blog/", include("blog.urls")),
       path("", include("next.urls")),
   ]

Django matches the URLconf from top to bottom, so every route above the include answers exactly as before, see :ref:`topics-pages-plain-django-views`.
Run ``uv run python manage.py check`` and the existing test suite, which both pass with no page in the project yet.

Build the section as pages
~~~~~~~~~~~~~~~~~~~~~~~~~~

Pick a section that few other pages link to and whose views mostly read, since it moves with the least risk.
Create its page tree inside the application that owns the section, beside the views it replaces.

.. code-block:: text
   :caption: blog/ layout

   blog/
     urls.py
     views.py
     pages/
       blog/
         page.py
         template.djx
         [slug]/
           page.py
           template.djx

Each ``page.py`` takes over the ``get_context_data`` of one view as ``@context`` callables, and the access decorators of the views become ``page.login_required()`` or ``page.permission_required()`` in the section root ``page.py``, see :doc:`/content/topics/access`.
A form the views handled becomes a ``Form`` subclass in ``blog/forms.py``, which states its access through ``Meta``, see :doc:`/content/topics/forms/overview`.
While the old entry stays above the include, the old views keep answering ``/blog/`` and the new pages wait behind them.

.. warning::

   A middleware or proxy rule keyed on the ``/blog/`` prefix stops covering the form posts of the section once it moves, because every action of a page posts to ``/_next/form/<uid>/``.
   Move such a rule into a page declaration or a ``Meta`` guard of the form, see :doc:`/content/security/actions`.

Switch the section over
~~~~~~~~~~~~~~~~~~~~~~~

Delete the ``path("blog/", ...)`` entry from the root URLconf, and the file router answers ``/blog/`` from the new tree.
The pages carry generated route names such as ``next:page_blog`` instead of the names ``blog/urls.py`` declared, so every ``{% url %}`` and ``reverse()`` call that named an old route moves to the new name or to ``page_reverse``, see :doc:`/content/howto/reverse-urls`.
``uv run python manage.py routes`` prints the new names.
A proxy rule or a middleware that fenced the old section by its URL prefix does not reach the actions of the new pages, so the section states its access in its ``page.py``, see :ref:`security-actions-path-controls`.

Roll back
~~~~~~~~~

Put the ``path("blog/", ...)`` entry back above the include, and the old views answer again on the next request.
The page tree can stay in place while it is fixed, since a route above the include always wins.

Verification
------------

- ``uv run python manage.py check`` reports no issue.
- ``uv run python manage.py routes`` lists the pages of the section under the expected URLs.
- ``uv run python manage.py permissions`` shows the same access rule for each page as the old view enforced.
- The project test suite passes, with the tests of the old views pointed at the new route names.

See also
--------

.. seealso::

   :doc:`/content/intro/install` for the settings each step names.
   :ref:`topics-pages-plain-django-views` for what a plain view keeps and gains next to file-routed pages.
   :doc:`/content/howto/serve-an-application-under-a-prefix` for mounting one application's tree under a prefix.
   :doc:`/content/howto/move-and-remove-pages` for redirects once an address changes.
