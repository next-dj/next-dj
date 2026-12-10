.. _howto-asset-kind:

Add a new asset kind
====================

Problem
-------

You want discovery to recognise files with a new extension such as ``.jsx`` and emit a matching script tag.

Solution
--------

Register the kind through ``next.assets.default_kinds`` in ``AppConfig.ready`` and point it at a backend renderer method.

Walkthrough
-----------

Register the kind.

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

See :doc:`/content/topics/assets/asset-kinds` for the ``register`` signature.
The ``module`` style ``render_module_tag`` is reused here because precompiled JSX ships as ES modules.

Ship the file.

.. code-block:: text
   :caption: notes/pages/_components/note_card/component.jsx

   export const NoteCard = ({ title }) => title;

Discovery picks up ``component.jsx`` because ``component`` is a registered stem and ``.jsx`` is now a registered extension.

Emit the asset
~~~~~~~~~~~~~~

The kind sits in the ``scripts`` slot, so ``{% collect_scripts %}`` in the layout emits the tag.
No template change is needed.

Custom renderer
~~~~~~~~~~~~~~~

When the new kind needs a tag shape that the bundled methods do not produce, add a renderer method on a custom backend.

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
The injector always passes ``request`` and passes ``nonce`` whenever the request carries a CSP nonce, and ``nonce_attr(nonce)`` writes the nonce, or nothing without one.
A renderer without ``request`` fails every page holding the asset, and one without ``nonce`` fails every page that carries a nonce.
:checkcode:`next.assets.E009` reports both before the first render.

Register the kind against the new method and register the backend.
Replace the ``ready`` registration from the walkthrough with this one, keeping a single registration per kind.
A repeated ``register`` call with the same parameters is idempotent, but registering the same kind again with different parameters raises ``ValueError``.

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
               renderer="render_babel_tag",
           )

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "ASSET_BACKENDS": [
           {"BACKEND": "notes.backends.BabelBackend", "OPTIONS": {}}
       ]
   }

A custom renderer costs the kind its client insertion verb, so its assets render on a full page render and are skipped on a partial render.
``manage.py check`` reports the kind as :checkcode:`next.assets.W016` for that reason.
Register the kind with ``patchable=False`` when its assets belong to the full-page render alone, which declares the split and silences the warning, see :ref:`topics-assets-asset-kinds-full-render`.
Keep ``render_module_tag`` from the walkthrough when the assets must also arrive through a patch envelope.

Verification
------------

Reload the page and inspect the HTML source.
A script tag points at the JSX file.

Run ``uv run python manage.py check``.
The walkthrough registration reports no warnings, and the custom-renderer variant reports :checkcode:`next.assets.W016` for the ``jsx`` kind unless it is registered with ``patchable=False``.

See also
--------

.. seealso::

   :doc:`/content/topics/assets/asset-kinds` for the registration mechanics.
   :doc:`/content/topics/assets/backends` for the backend renderer methods.
