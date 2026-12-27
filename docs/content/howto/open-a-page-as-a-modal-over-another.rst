.. _howto-intercepting-modal:

Open a page as a modal over another
===================================

Problem
-------

A photo feed links to a page for each photo.
Clicking a photo should open it in a modal over the feed, while a reload of the photo URL or a shared link should render the full photo page.
The modal needs its own markup, the data, the access rule, and the forms of the photo page, and the photo page must stay unchanged.

Solution
--------

Add an intercepting directory beside the feed.
A directory named ``(..)photo`` targets the ``photo`` page one level above the feed, and the page below it serves a zone of that target.
A link with ``data-next-layer`` names the zone, and the framework answers the zone request with the intercept page instead of the target.
The intercept page is a view of the target, so it reads the context of the target, answers to its access rule, and renders its forms, and it declares only what the modal adds.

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

The target page
~~~~~~~~~~~~~~~

The photo page declares the row, the access rule, the title, and a form that edits the caption.

.. code-block:: python
   :caption: gallery/pages/photo/[int:photo]/page.py

   from gallery.models import Photo

   from next import context, page
   from next.deps import DObject
   from next.forms import ModelForm
   from next.pages import MetadataDict

   page.permission_required("gallery.view_photo", obj=DObject[Photo])

   @context("photo")
   def photo(photo: DObject[Photo]) -> Photo:
       return photo

   @page.metadata
   def photo_meta(photo: DObject[Photo]) -> MetadataDict:
       return {"title": photo.title}

   class CaptionForm(ModelForm):
       class Meta:
           model = Photo
           fields = ["caption"]
           instance_from_url = {"photo": "pk"}
           permission_required = "gallery.change_photo"

``CaptionForm`` registers under the name ``caption_form`` and loads the photo the URL names as its instance.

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
     {% form "caption_form" zone="photo-modal" %}
       <input name="caption" value="{{ form.caption.value|default:'' }}">
       <button type="submit">Save caption</button>
     {% endform %}
     {% for other in more_by_owner %}
       <a href="/photo/{{ other.pk }}/" data-next-layer="photo-modal">{{ other.title }}</a>
     {% endfor %}
   </article>
   {% endzone %}

``photo`` comes from the target, and so do ``caption_form`` and its row.
The page module declares only ``more_by_owner``, the one value the modal shows and the photo page does not.

.. code-block:: python
   :caption: gallery/pages/feed/(..)photo/[int:photo]/page.py

   from gallery.models import Photo

   from next import Depends, context

   @context("more_by_owner")
   def more_by_owner(photo: Photo, scope=Depends("scope")) -> list[Photo]:
       others = Photo.objects.visible_to(scope).filter(owner=photo.owner)
       return list(others.exclude(pk=photo.pk)[:4])

``more_by_owner`` reads ``photo`` by its parameter name from the context the target publishes.
The context of the modal runs the line of the target first, then each ``page.py`` from ``(..)photo/`` down, then this module, and a key this module declares wins over the same key of the target, see :ref:`topics-context-intercepts`.
The ``page.py`` files above the marked directory, ``feed/page.py`` among them, give the modal no context, since they expect the URL of the feed, and their inherited checks still hold for it, see `Access`_.
A zone request carries the URL kwargs of the target URL, so ``photo`` is the captured segment of ``/photo/7/``.
A page module the modal needs nothing in may be left out, and a ``template.djx`` alone serves the zone.

The modal title comes from the target, since the metadata of the target folds under that of the intercept page.
A ``metadata`` dict or a ``@page.metadata`` callable in the intercept page overrides the keys it sets, and the client restores the title of the feed when the modal closes.

Access
~~~~~~

The intercept page declares no access and still requires ``gallery.view_photo`` on the photo.
It answers to one rule, the rule of the target joined with the chain of its own file, see :ref:`topics-access-intercepts`.
That chain climbs the directories on disk, so a ``page.login_required(inherit=True)`` in ``feed/page.py`` binds the modal as it binds the feed.
A ``@context`` check of ``feed/page.py`` declared with ``guard=True`` and ``inherit_context=True`` binds it too.
The target decides the default login, so an intercept over a public photo page that declares nothing stays public under ``LOGIN_REQUIRED``.
A refusal is the response of the zone request, and the request never falls back to the target.

Post a form of the target from the modal
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``{% form "caption_form" %}`` in the intercept template resolves the name in the intercept page first, then in the target page, so it renders the form of the photo page under its own UID.
The form posts with the origin ``/photo/7/`` and the zone ``photo-modal``, and the dispatcher admits the request through the joined rule of the intercept page before the handler runs.
The ``Meta`` guard of the form adds ``gallery.change_photo``, so a visitor who may view the photo and not edit it gets a 403, and nothing is written.

An invalid caption re-renders the ``photo-modal`` zone with the errors.
A valid one runs the default ``on_valid``, which saves the photo and returns ``redirect_back(request)``.
The runtime sends the page under the modal in ``X-Next-Origin``, so ``redirect_back`` returns the user to ``/feed/``, and the ``visit`` reloads the feed and closes the modal.
A handler that answers the modal and the full photo page differently compares ``return_path(request)``, the page under the modal, with ``form_origin(request).origin``, the photo URL, see :ref:`partial-layer-submissions`.

An action declared in the intercept page is posted from the modal the same way and answers to the joined rule.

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

Under ``ROUTER["INTERCEPT"] = "links"`` a plain link opens the modal too.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "ROUTER": {
           "INTERCEPT": "links",
       },
   }

The intercept opens only from a page below its host, the directory that holds ``(..)photo``, here ``feed/``.
A plain link to ``/photo/7/`` from ``/feed/`` opens the modal, while the same link from any page outside ``feed/`` navigates to the photo page.
Another intercept of the photo under another section opens from the pages of that section, and of two hosts that hold the page the nearest one wins, see :ref:`topics-router-intercept`.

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
Save a caption and the feed reloads with the modal closed.
Reload the address and the full photo page renders with its own layout and head.

List the routes.

.. code-block:: bash
   :caption: shell

   uv run python manage.py routes

The row of the intercept follows the row of its target, with the same URL, the ``page.py`` of the intercept, and the zone in the ``Intercept`` column.
Its ``Access`` column shows the joined rule, the permission of the photo page included.

Show the metadata the modal folds.

.. code-block:: bash
   :caption: shell

   uv run python manage.py showmetadata /photo/7/ --zone photo-modal

The command picks the intercept page a zone request of ``photo-modal`` on ``/photo/7/`` would serve and prints the source of each key over the chain of the target and the intercept, with ``photo_meta`` of the photo page listed as a callable, see :doc:`/content/ref/management`.

Run the checks.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

The checks name a mistake that would leave the intercept silent.
:checkcode:`next.pages.E044` reports a target no page of the tree routes, :checkcode:`next.pages.E045` a ``(..)`` that climbs above the tree root, and :checkcode:`next.pages.E046` an intercept nested in another.
:checkcode:`next.pages.E047` reports a ``render()`` in the intercept page, which never runs, and :checkcode:`next.pages.E048` a kwarg the target URL cannot supply.
:checkcode:`next.partial.E012` reports a zone a sibling intercept of the target serves too, and :checkcode:`next.partial.E013` an intercept without a standalone zone.
:checkcode:`next.deps.E007` reports an ``obj=DObject[Model]`` whose kwarg the target route does not capture.
:checkcode:`next.pages.W032` reports a breadcrumb, ``headers``, ``cache``, or ``frame_ancestors`` that a zone response never carries, and :checkcode:`next.pages.W026` a ``layout.djx`` inside the intercept directory.
:checkcode:`next.partial.W007` reports a ``loading.photo-modal.djx`` whose zone no layer can open.
:checkcode:`next.forms.E027` reports a ``{% form %}`` name that neither the intercept page nor its target declares.

See also
--------

.. seealso::

   :doc:`/content/topics/access` for the joined access rule of an intercept.
   :doc:`/content/topics/context` for the context line of an intercept.
   :doc:`/content/topics/partial-rendering/layers` for the layer runtime, its titles, its forms, and its loading state.
   :doc:`/content/topics/router/index` for ``ROUTER["INTERCEPT"]``.
   :doc:`/content/topics/router/prefetch` for the prefetch of layer links.
   :doc:`/content/topics/partial-rendering/zones` for the ``{% zone %}`` tag.
   :doc:`/content/security/sessions-and-auth` for the security notes.
   :doc:`/content/ref/system-checks` for the intercept checks.
