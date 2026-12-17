.. _topics-seo-quickstart:

SEO quickstart
==============

This page wires a site up step by step, and every step links the topic that covers it in depth.
The steps name the site, render the head, title a page, build metadata from data, publish a sitemap, and add a robots file.

The snippets describe a public notebook site named Notes.
It is a new project, separate from the private notebook the :doc:`tutorial </content/intro/index>` builds.
A caption that names a part of a file, such as ``config/settings.py, the added keys``, shows only what changes, and the rest of the file stays as it is.

.. code-block:: python
   :caption: notes/models.py

   from django.db import models

   class Note(models.Model):
       title = models.CharField(max_length=120)
       summary = models.CharField(max_length=300, blank=True, null=True)
       published = models.BooleanField(default=False)
       updated_at = models.DateTimeField(auto_now=True)

A project that starts from the tutorial model adds ``summary``, ``published``, and ``updated_at`` to it and runs ``manage.py makemigrations`` and ``manage.py migrate``.
The tutorial closes its whole tree with ``page.login_required(inherit=True)``, see :doc:`/content/topics/access`.
A sitemap lists only the routes an anonymous visitor reaches, so on that tree it stays empty until a page declares ``page.public()``, see :ref:`topics-seo-sitemaps-static`.

.. contents::
   :local:
   :depth: 1

Name the site
-------------

Add ``"django.contrib.sitemaps"`` to the existing ``INSTALLED_APPS``, since it ships the XML templates the sitemap renders through.
The keys below give every page an origin, a site name, and a title template.
A project from the tutorial has no ``NEXT_FRAMEWORK`` yet and pastes the block as it stands, while a project that already sets it adds the keys to its mapping.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "SITE": {"URL": "https://notes.example", "NAME": "Notes"},
       "METADATA": {
           "DEFAULTS": {
               "title": {"template": "{title} · {site_name}", "default": "Notes"},
               "description": "A notebook that lives in the browser.",
               "canonical": True,
               "og": {"type": "website"},
           },
       },
   }

``SITE["URL"]`` is the origin every absolute URL is built on, the canonical link, the social tags, and the sitemap alike.
``DEFAULTS`` is the outermost layer of every page's metadata, so a page names only what differs.
See :doc:`site` for the ``SITE`` scope.

.. note::

   Open Graph tags render only when some layer declares an ``og`` block, even an empty one, which is why ``DEFAULTS`` carries it here, see :doc:`social-and-canonical`.

Render the head
---------------

One ``{% metadata %}`` tag in the ``<head>`` of the root layout writes the whole head, the ``<title>`` included.
It takes the place of a hand-written ``<title>``, and the rest of the layout stays as it is.
The tag writes no charset, so ``<meta charset="utf-8">`` stays first in the head, where HTML expects it.
The tag is a builtin, so no ``{% load %}`` is needed.

.. code-block:: jinja
   :caption: notes/pages/layout.djx, the head block

   <head>
     <meta charset="utf-8">
     {% metadata %}
     {% collect_styles %}
   </head>

Title a page
------------

A module-level ``metadata`` dict in ``page.py`` is the static form.
It reaches every page below its directory too, and a nearer ``page.py`` overrides a key by naming it again.
The nearest layer wins, the opposite of an ``inherit_context=True`` value, where the outermost ancestor wins, see :doc:`merge`.

.. code-block:: python
   :caption: notes/pages/about/page.py

   from next.pages import MetadataDict

   metadata: MetadataDict = {
       "title": "About",
       "description": "Who writes these notes and how to reach the author.",
   }

``/about/`` renders ``<title>About · Notes</title>``, its description, a canonical link to ``https://notes.example/about/``, and the Open Graph tags derived from both.

Build metadata from data
------------------------

``@page.metadata`` registers a callable that builds the metadata per request.
It takes dependency-injected parameters like a ``@context`` callable, so it reads the row the page already fetched by the name of its context key.

.. code-block:: python
   :caption: notes/pages/notes/[int:note_id]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import context, page
   from next.pages import MetadataDict
   from next.urls import DUrl

   @context("note")
   def note(note_id: DUrl[int]) -> Note:
       return get_object_or_404(Note, pk=note_id)

   @page.metadata
   def note_metadata(note: Note) -> MetadataDict:
       return {"title": note.title, "description": note.summary, "og": {"type": "article"}}

The row is fetched once, a missing row answers 404, and a summary of ``None`` keeps the site description, because ``None`` means unset.
See :doc:`metadata` for both forms and :doc:`merge` for how the layers combine.

Publish a sitemap
-----------------

A ``sitemap.py`` at the top of the page root switches ``/sitemap.xml`` on, and an empty file is enough.

.. code-block:: text
   :caption: notes/pages

   notes/pages/
       layout.djx
       sitemap.py
       about/
       notes/
           [int:note_id]/

Every route without a bracket segment is listed on its own, and a page whose metadata is ``noindex`` stays out.
A route with a parameter lists the rows an ``@sitemap.items`` callable answers.

.. code-block:: python
   :caption: notes/pages/sitemap.py

   from django.db.models import QuerySet
   from notes.models import Note

   from next.seo import sitemap

   @sitemap.items("notes/[int:note_id]", kwargs=lambda note: {"note_id": note.pk}, lastmod="updated_at")
   def notes() -> QuerySet[Note]:
       return Note.objects.filter(published=True).order_by("pk")

The first argument is the route as the directories spell it, and a ``QuerySet`` stays lazy, so each sitemap page reads only its own rows.
See :doc:`sitemaps` for the module attributes and :doc:`sitemap-sections` for sections, caching, and backends.

Add a robots file
-----------------

A module named by ``SEO["ROBOTS"]`` serves ``/robots.txt``.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "SITE": {"URL": "https://notes.example"},
       "SEO": {"ROBOTS": "config.robots"},
   }

.. code-block:: python
   :caption: config/robots.py

   from next.seo import RobotsRule

   rules = [RobotsRule(disallow="/search/")]

The module answers the group and a ``Sitemap:`` line naming ``https://notes.example/sitemap.xml``.
An empty module answers ``User-agent: *`` with an empty ``Disallow:``, which allows everything.
Keep a page out of the index with ``"robots": {"index": False}`` in its metadata rather than a ``Disallow``, see :doc:`robots`.

Both routes join ``include("next.urls")`` on their own.
A router mounted under a prefix or inside :func:`~django.conf.urls.i18n.i18n_patterns` needs ``include("next.seo.urls")`` at the root of the URLconf, see :ref:`topics-seo-host-root`.

Check the result
----------------

.. code-block:: bash
   :caption: shell

   uv run python manage.py runserver
   uv run python manage.py showmetadata /notes/42/
   uv run python manage.py check

While ``DEBUG`` is on the site is closed to search and every page renders ``noindex, nofollow``, see :doc:`site`.
``showmetadata`` prints which layer sets each key of a page, and :doc:`auditing` covers the checks and the test helpers.

See also
--------

.. seealso::

   :doc:`social-and-canonical` and :doc:`head-tags` for every other key.
   :doc:`/content/topics/caching` for ``cache`` and ``headers`` in ``page.py``.
   :doc:`/content/ref/metadata` for the value objects and :doc:`/content/ref/seo` for the sitemap and robots API.
