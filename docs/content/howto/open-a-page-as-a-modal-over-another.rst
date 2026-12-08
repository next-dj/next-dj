.. _howto-intercepting-modal:

Open a page as a modal over another
===================================

Problem
-------

A photo feed links to a page for each photo.
Clicking a photo should open it in a modal over the feed, while a reload of the photo URL or a shared link should render the full photo page.
The modal needs its own template, its own access rule, and its own title, and the photo page must stay unchanged.

Solution
--------

Add an intercepting directory beside the feed.
A directory named ``(..)photo`` targets the ``photo`` page one level above the feed, and the page below it serves a zone of that target.
A link with ``data-next-layer`` names the zone, and the framework answers the zone request with the intercept page instead of the target.

Walkthrough
-----------

Lay out the tree
~~~~~~~~~~~~~~~~

The scope of an intercept is the URL trail of the directory that holds it, here ``feed``.
``(..)`` drops one segment of that trail, so ``(..)photo`` targets ``photo`` and the directories below it extend the target to ``photo/[int:photo]``.
The brackets must spell the target exactly, so ``[int:photo]`` on both sides.

.. code-block:: text
   :caption: gallery/pages/

   feed/
     page.py
     template.djx
     (..)photo/
       [int:photo]/
         page.py
         template.djx
   photo/
     [int:photo]/
       page.py
       template.djx

``(.)`` targets a page below the directory that holds the intercept, and ``(...)`` targets a trail from the root of the page tree.
An intercept is never routed, so it adds no URL, no URL name, and no sitemap entry.

Write the intercept page
~~~~~~~~~~~~~~~~~~~~~~~~

The template wraps its content in a zone and carries no layout.
A zone response is the zone alone, so a ``layout.djx`` in the intercept directory never renders.

.. code-block:: jinja
   :caption: gallery/pages/feed/(..)photo/[int:photo]/template.djx

   {% zone "photo-modal" %}
   <article class="modal">
     <h1>{{ photo.title }}</h1>
     <img src="{{ photo.image.url }}" alt="{{ photo.title }}">
   </article>
   {% endzone %}

The page module reads the row the way the target does.
The URL kwargs of a zone request are the ones of the target URL, so ``photo`` is the captured segment.

.. code-block:: python
   :caption: gallery/pages/feed/(..)photo/[int:photo]/page.py

   from gallery.models import Photo

   from next import context, page
   from next.deps import DObject
   from next.pages import MetadataDict

   page.login_required()
   page.permission_required("gallery.view_photo", obj=DObject[Photo])

   metadata: MetadataDict = {"title": "Photo"}

   @context("photo")
   def photo(photo: DObject[Photo]) -> Photo:
       return photo

The intercept answers to its own access chain and to the chain of the target.
The stricter wins, and a refusal of the intercept is the response, with no fallback to the target.
``metadata`` titles the modal, and the client restores the title of the feed when the modal closes.

Link to the photo
~~~~~~~~~~~~~~~~~

The link keeps the honest URL of the photo and names the zone.

.. code-block:: jinja
   :caption: gallery/pages/feed/template.djx

   {% for photo in photos %}
     <a href="/photo/{{ photo.pk }}/" data-next-layer="photo-modal">
       <img src="{{ photo.thumb.url }}" alt="{{ photo.title }}">
     </a>
   {% endfor %}

The runtime sends a zone request for ``/photo/7/`` with the name ``photo-modal``.
The photo page declares no such zone, so the intercept that declares it serves the request.
A link without ``data-next-layer``, a reload, and a shared link all render the photo page.

Show a loading state
~~~~~~~~~~~~~~~~~~~~

The modal opens at the click, before its answer arrives.
A ``loading.photo-modal.djx`` beside the intercept template is what the modal shows until then.

.. code-block:: jinja
   :caption: gallery/pages/feed/(..)photo/[int:photo]/loading.photo-modal.djx

   <article class="modal" aria-hidden="true">
     <div class="skeleton skeleton-title"></div>
     <div class="skeleton skeleton-image"></div>
   </article>

The feed carries the file in a ``<template>`` before its first link to a photo, so the modal shows it with no request of its own.
It appears once 150 milliseconds pass without an answer, and ``data-next-delay="300ms"`` on the link waits longer.
The file renders over the request alone, since the photo is not loaded yet.

Under the client router the feed also prefetches the modal of a photo the pointer rests on or presses, and the modal opens filled.
A modal whose page acts on a visit declares ``page.router(prefetch=False)`` in the ``page.py`` of the intercept, and the modal then waits for its own request.

Verification
------------

Click a photo in the feed.
The modal shows the intercept template, the address bar reads ``/photo/7/``, and Back closes the modal.
On a throttled connection the modal shows the loading state first and the photo replaces it.
Reload the address and the full photo page renders with its own layout and head.

List the routes.

.. code-block:: bash
   :caption: shell

   uv run python manage.py routes

The row of the intercept follows the row of its target, with the same URL, the ``page.py`` of the intercept, and the zone in the ``Intercept`` column.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

The checks name a mistake that would leave the intercept silent.
:checkcode:`next.pages.E044` reports a target no page of the tree routes, and :checkcode:`next.partial.E012` a zone a sibling intercept of the target serves too.
:checkcode:`next.partial.E013` reports an intercept without a standalone zone, and :checkcode:`next.pages.E048` a kwarg the target URL cannot supply.
:checkcode:`next.deps.E007` reports an ``obj=DObject[Model]`` whose kwarg the target route does not capture.
:checkcode:`next.pages.W032` reports a breadcrumb, ``headers``, ``cache``, or ``frame_ancestors`` that a zone response never carries, and :checkcode:`next.pages.W026` a ``layout.djx`` inside the intercept directory.
:checkcode:`next.pages.W027` reports an intercept that falls under the default login while its target is public.
:checkcode:`next.partial.W007` reports a ``loading.photo-modal.djx`` whose zone no layer can open.

See also
--------

.. seealso::

   :doc:`/content/topics/access` for the access chains of an intercept.
   :doc:`/content/topics/partial-rendering/layers` for the layer runtime, its titles, and its loading state.
   :doc:`/content/topics/router/prefetch` for the prefetch of layer links.
   :doc:`/content/topics/partial-rendering/zones` for the ``{% zone %}`` tag.
   :doc:`/content/security/sessions-and-auth` for the security notes.
   :doc:`/content/ref/system-checks` for the intercept checks.
