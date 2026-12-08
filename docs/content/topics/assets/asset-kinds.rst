.. _topics-assets-asset-kinds:

Asset kinds
===========

An asset kind binds a file extension to a placeholder slot and to a backend renderer method.
The framework ships three kinds and lets projects register more.

.. contents::
   :local:
   :depth: 2

Built-in kinds
--------------

``register_defaults`` registers three kinds at startup through ``next.assets.default_kinds``.

.. list-table::
   :header-rows: 1
   :widths: 20 25 25 30

   * - Kind
     - Extension
     - Slot
     - Renderer method
   * - ``css``
     - ``.css``
     - ``styles``
     - ``render_link_tag``
   * - ``js``
     - ``.js``
     - ``scripts``
     - ``render_script_tag``
   * - ``module``
     - ``.mjs``
     - ``scripts``
     - ``render_module_tag``

The asset subsystem does not privilege CSS or JS in core code.
The three built-in kinds register through the same public API that a project uses for a new kind.

.. _topics-assets-asset-kinds-registry:

The registry
------------

The kind registry is ``next.assets.default_kinds``, an instance of ``KindRegistry``.
A kind registration carries six fields, the ``kind`` identifier that keys it and five pieces of dispatch metadata.

``kind``.
   The registry key, a non-empty Python identifier such as ``css`` or ``jsx``.

``extension``.
   The file suffix, starting with a dot, such as ``.jsx``.
   Discovery looks for files matching ``{stem}{extension}``.

.. warning::

   One extension belongs to one kind.
   Registering a second kind against an extension the registry already holds is accepted, and every co-located file with that extension is then discovered once per kind and rendered twice.
   Give a new kind a new extension.

``slot``.
   The name of the placeholder slot that buckets the asset at render time.
   The bundled slots are ``head``, ``styles``, and ``scripts``.

``renderer``.
   The method name that the active asset backend exposes for rendering this kind.
   The manager looks the method up with ``getattr`` on the backend per asset.

``inline_tag``.
   The optional HTML wrapper element for an inline body, such as ``"style"`` or ``"script"``.
   It defaults to verbatim, which wraps nothing and emits the inline body as written.

``patchable``.
   Whether assets of the kind travel in a patch envelope, ``True`` by default.
   ``False`` declares a kind that belongs to the full-page render alone, see :ref:`topics-assets-asset-kinds-full-render`.

Registering a kind
------------------

Register kinds in ``AppConfig.ready`` so the kind exists before the first request.

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig

   from next.assets import default_kinds

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           default_kinds.register(
               "jsx",
               extension=".jsx",
               slot="scripts",
               renderer="render_module_tag",
           )

The ``jsx`` kind now lands in the ``scripts`` slot and renders through ``render_module_tag``.
The ``register`` call also accepts the optional ``inline_tag`` and ``patchable`` keywords, see :ref:`topics-assets-asset-kinds-registry`.
A repeated call with identical parameters is idempotent.
A repeated call with different parameters raises ``ValueError``.

Renderer methods
----------------

The ``renderer`` value is a method name on the asset backend.
The bundled ``StaticFilesBackend`` exposes three.

- ``render_link_tag`` for stylesheets.
- ``render_script_tag`` for scripts.
- ``render_module_tag`` for module scripts.

A custom kind reuses one of these methods, or a custom backend can add a new method.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest
   from django.utils.html import escape

   from next.assets import StaticFilesBackend
   from next.assets.runtime import nonce_attr

   class BabelBackend(StaticFilesBackend):
       def render_babel_tag(
           self,
           url: str,
           *,
           request: HttpRequest | None = None,
           nonce: str | None = None,
       ) -> str:
           return f'<script type="text/babel" src="{escape(url)}"{nonce_attr(nonce)}></script>'

A renderer method builds markup the template engine never sees, so an override escapes the URL itself rather than relying on the engine to do it.
The injector always passes ``request`` and passes ``nonce`` whenever the request carries a CSP nonce.
``nonce_attr(nonce)`` writes the nonce, or nothing without one.
A renderer without ``request`` fails every page holding the asset, and one without ``nonce`` fails every page that carries a nonce.
:checkcode:`next.assets.E009` reports both before the first render.

.. code-block:: python
   :caption: notes/apps.py

   default_kinds.register(
       "jsx",
       extension=".jsx",
       slot="scripts",
       renderer="render_babel_tag",
   )

The backend is registered through ``ASSET_BACKENDS``, see :doc:`backends`.
The renderer choice also decides whether the kind loads on a partial render, see the next section.

Renderers and partial rendering
-------------------------------

A full-page render inserts an asset through its backend renderer method, which returns the HTML tag.
A partial render has no server-rendered tag to insert, so the patch envelope carries an asset manifest and the client runtime inserts the element itself.
The runtime needs to know which element to build, and the registered renderer is what tells it.

Each of the three bundled renderer methods stands for one client insertion verb.

.. list-table::
   :header-rows: 1
   :widths: 34 20 46

   * - Renderer method
     - Insertion verb
     - What the runtime inserts
   * - ``render_link_tag``
     - ``link``
     - A ``<link rel="stylesheet">`` awaited before the patch operations apply, or a ``<style>`` inserted synchronously ahead of them for an inline body.
   * - ``render_script_tag``
     - ``script``
     - A classic ``<script>``, run after the patch operations apply.
   * - ``render_module_tag``
     - ``module``
     - A ``<script type="module">``, run after the patch operations apply.

The verb travels in the ``load`` field of the manifest entry, see :doc:`/content/topics/partial-rendering/reference`.
A kind is loadable on a partial render when it registers one of those three renderers, whatever the kind is named.
The first ``jsx`` registration above, through ``render_module_tag``, therefore loads on a partial render exactly as ``module`` does.
The ``render_babel_tag`` registration names none of the three, so its asset reaches the browser on a full-page render only.

An inline body additionally needs the ``inline_tag`` that the renderer's verb builds, ``style`` for the ``link`` verb and ``script`` for the ``script`` verb, and a body without it reaches the browser on a full-page render only.
The wire format of the ``load`` field and the client fallback live in the partial rendering reference.

.. _topics-assets-asset-kinds-full-render:

Kinds that belong to the full render
------------------------------------

Some assets only work on a full page load, such as a ``text/babel`` script that Babel-standalone compiles once when the document loads.
Registering such a kind with ``patchable=False`` declares that its assets reach the browser on a full-page render only.

.. code-block:: python
   :caption: notes/apps.py

   default_kinds.register(
       "jsx",
       extension=".jsx",
       slot="scripts",
       renderer="render_babel_tag",
       patchable=False,
   )

A partial render then leaves every asset of the kind, URL form and inline body alike, out of the envelope manifest, whatever its renderer.
A full-page render under the client router prints the tag without the page-asset mark, so a navigation never disables it.
:checkcode:`next.assets.W016` stays silent for the kind, because the registration states what the warning would report.
Keep the markup that needs such an asset outside every zone, since a zone body that arrives in a patch envelope brings no tag for it.

Placeholder slots
-----------------

A slot is the location where the asset manager injects rendered tags.
The slot registry is ``next.assets.default_placeholders``.
The framework registers three slots, each with an HTML comment token.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Slot
     - Token
   * - ``head``
     - ``<!-- next:head -->``
   * - ``styles``
     - ``<!-- next:styles -->``
   * - ``scripts``
     - ``<!-- next:scripts -->``

The ``head`` slot receives the head scripts of ``scripts.py`` and no kind targets it, see :doc:`/content/topics/scripts/declaring`.

The placeholder registry
~~~~~~~~~~~~~~~~~~~~~~~~

``default_placeholders`` is an instance of ``PlaceholderRegistry``, exported from ``next.assets`` alongside the ``PlaceholderSlot`` record.
A ``PlaceholderSlot`` binds a slot ``name`` to the HTML comment ``token`` that the matching ``{% collect_* %}`` tag emits.
The ``register`` method has the signature ``register(name, *, token)``.
A repeated call with the same token is idempotent, and a repeated call with a different token raises ``ValueError``.

Register a new slot when a kind should inject somewhere other than the built-in slots.
The bundled ``render_link_tag`` writes ``rel="stylesheet"``, so a font kind names a renderer of its own.

.. code-block:: python
   :caption: notes/backends.py

   from django.http import HttpRequest
   from django.utils.html import escape

   from next.assets import StaticFilesBackend
   from next.assets.runtime import nonce_attr

   class FontPreloadBackend(StaticFilesBackend):
       def render_font_preload(
           self,
           url: str,
           *,
           request: HttpRequest | None = None,
           nonce: str | None = None,
       ) -> str:
           return (
               '<link rel="preload" as="font" type="font/woff2" crossorigin '
               f'href="{escape(url)}"{nonce_attr(nonce)}>'
           )

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig

   from next.assets import default_kinds, default_placeholders

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           default_placeholders.register("preload", token="<!-- next:preload -->")
           default_kinds.register(
               "font",
               extension=".woff2",
               slot="preload",
               renderer="render_font_preload",
           )

Register the slot before the kind that targets it.
A kind whose ``slot`` names no registered slot collects into a bucket the manager never reads, so its assets vanish with no error and no warning.
``FontPreloadBackend`` takes its place in ``ASSET_BACKENDS`` the way any backend does, see :doc:`backends`.
A custom renderer carries no client insertion verb, so a font arrives on a full-page render only and :checkcode:`next.assets.W016` reports the kind unless it is registered with ``patchable=False``.

The layout must contain the slot token, or a template tag that emits it, for the manager to find a place to inject.
A module-level list named after the slot, such as ``preload = [...]`` in ``page.py``, registers names and URLs into it, see :ref:`topics-assets-module-lists`.
From a template, ``{% use_script "<reference>" kind="font" %}`` registers the same asset, because the ``kind`` argument reaches every registered kind, see :doc:`template-tags`.

Module kind
-----------

The ``module`` kind renders ``<script type="module" src="...">`` through ``render_module_tag``.
Discovery picks it up from a co-located ``.mjs`` file, a ``scripts`` module-level list entry, or the ``{% use_module %}`` tag, which is the ``kind="module"`` shorthand for ``{% use_script %}``, see :doc:`template-tags`.
A module-level list entry is classified from the extension it was written with, before name resolution runs, see :doc:`name-resolution`.
A tag carries its kind explicitly instead of inferring one, so ``{% use_script "site/app.mjs" %}`` registers a ``js`` asset and ``{% use_module %}`` is the spelling that registers a module.
Customise the rendered output through the ``module_tag`` key in the backend ``OPTIONS`` mapping, see :doc:`backends`.

The ``module`` kind carries no ``inline_tag``, so it renders an inline body verbatim, as do custom kinds registered without an ``inline_tag``.
An inline body of such a kind carries no insertion verb, so it arrives on a full-page render only, while the URL form of the same kind still loads through a patch envelope.
The two renders agree on that split, because the client drops an inline entry that carries no verb instead of guessing one from the kind name.

System checks
-------------

``manage.py check`` validates the backend entry, the serializer setting, and the renderer signatures, see :doc:`/content/ref/system-checks`.
The :checkcode:`next.assets.E009` check reports a renderer that lacks the keywords the injector passes.

The :checkcode:`next.assets.W016` check walks the registered kinds and warns about each patchable one whose renderer carries no client insertion verb.
The :checkcode:`next.assets.W006` check walks the same kinds and warns about each one whose ``inline_tag`` is not the element its renderer's verb builds, so its URL form travels in a patch envelope while its inline bodies do not.
Both checks read the registry of the running process, so a kind that was never registered is outside their reach.
The :checkcode:`next.assets.W005` check covers the init-payload keys the framework reserves rather than the kinds, see :doc:`js-context`.
No check validates the shape of a registration, because a bad call to ``default_kinds.register`` raises ``ValueError`` during ``AppConfig.ready``.
Because Django runs ``ready`` for every management command and during ASGI or WSGI worker boot, the exception aborts whatever process is starting up, not only ``manage.py check``.

Common patterns
---------------

Custom asset kinds drive worked projects, including the ``kanban`` example with a ``.jsx`` kind and the ``live-polls`` example with a Vue single file component kind.
See :doc:`/content/misc/examples` for the runnable projects and their walkthroughs.

See also
--------

.. seealso::

   :doc:`custom-stems` for recognising new filenames.
   :doc:`backends` for the renderer methods.
   :doc:`/content/howto/add-a-new-asset-kind` for a recipe.
   :doc:`/content/ref/assets` for the public API.
