.. _topics-assets-js-context:

JavaScript context
==================

next.dj ships a ``Next`` object to the browser that holds context values marked for serialisation.

.. contents::
   :local:
   :depth: 2

The Next object
---------------

The asset manager injects a runtime script that defines ``window.Next`` before the collected scripts run.
Context values opted into serialisation land under ``window.Next.context``.

Opting in
---------

Pass ``serialize=True`` on the ``@context`` decorator, or on ``@component.context`` in a component.
See :doc:`/content/topics/context` for both decorators.
The value appears under ``window.Next.context.<key>``.
Keys without the flag stay server-side only.
A component whose access check refuses the user publishes none of its ``serialize=True`` values, because they reach the page collector only after the grant.

A value the active serializer cannot encode raises ``TypeError`` during rendering, when the collector registers it.
The error names the offending key.
See :ref:`Serialization for the browser <topics-context-serialization>` for the accepted shapes and the common materialisation patterns.

.. note::

   The framework escapes the init payload before it enters the inline ``<script>``, so a serialised value that contains ``</script>`` cannot break out of the tag.
   Serialised values still appear in the page source, so never mark a secret ``serialize=True``.

Serializers
-----------

A serializer turns a Python value into JSON text.
It implements the ``JsContextSerializer`` protocol, which has one method, ``dumps``.

The framework ships the implementations below.

``JsonJsContextSerializer``.
   The process-wide default.
   Encodes through Django ``DjangoJSONEncoder``.

``PydanticJsContextSerializer``.
   Encodes Pydantic models through ``model_dump``.
   Falls back to ``DjangoJSONEncoder`` for plain values.
   Requires the ``pydantic`` package.
   The class raises ``ImportError`` at construction when ``pydantic`` is not installed.

Project-wide serializer
-----------------------

Set ``NEXT_FRAMEWORK["JS_CONTEXT_SERIALIZER"]`` to the dotted path of a serializer class.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "JS_CONTEXT_SERIALIZER": "next.assets.PydanticJsContextSerializer",
   }

``resolve_serializer`` reads the setting on every call and builds one instance per dotted path, which every render shares until the settings reload.
When the key is absent or set to an empty string the framework uses ``JsonJsContextSerializer``.
Outside ``DEBUG`` and ``STRICT_LOADING`` a path that does not import, a class whose constructor raises, or an instance without ``dumps`` gives way to ``JsonJsContextSerializer`` with a logged error and a degraded render, see :ref:`topics-failure-containment`.
Under ``DEBUG`` or ``STRICT_LOADING`` the same failure raises out of the render with a note naming ``JS_CONTEXT_SERIALIZER``.

System checks
~~~~~~~~~~~~~

The warnings below cover ``JS_CONTEXT_SERIALIZER`` at startup, one condition per id.

:checkcode:`next.assets.W003`.
   The value is not a dotted-path string.

:checkcode:`next.assets.W007`.
   The dotted path cannot be imported.

:checkcode:`next.assets.W008`.
   The path imports into something that is not a class.

:checkcode:`next.assets.W009`.
   The class refuses to instantiate with no arguments.
   ``PydanticJsContextSerializer`` reports here when the optional pydantic package is absent, because its constructor raises ``ImportError``.

:checkcode:`next.assets.W010`.
   The instance does not implement the ``JsContextSerializer`` protocol, a ``dumps(value) -> str`` method.

Every one of them is skipped when the key is absent or set to an empty string.

Per-key serializer
------------------

Pass ``serializer=`` on a single ``@context`` decorator to route one key through a custom serializer.
The override applies only to that key.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.serialization import load_featured_note

   from next import context
   from next.assets import PydanticJsContextSerializer

   @context("featured", serialize=True, serializer=PydanticJsContextSerializer())
   def featured() -> object:
       return load_featured_note()

``load_featured_note`` is a project helper that returns the pydantic model the serializer encodes.
The collector routes the ``featured`` key through the supplied serializer and every other key through the project default.

The ``serializer=`` parameter takes an already-instantiated object.
``JS_CONTEXT_SERIALIZER`` in settings takes a dotted import path instead.

.. note::

   ``PydanticJsContextSerializer()`` imports pydantic at instantiation time.
   Creating an instance at module level raises ``ImportError`` on startup when pydantic is not installed.
   Use the ``JS_CONTEXT_SERIALIZER`` setting for a process-wide override that keeps the import lazy.

Writing a serializer
--------------------

A serializer is any class with a ``dumps`` method.

.. code-block:: python
   :caption: notes/serializers.py

   import json

   from django.core.serializers.json import DjangoJSONEncoder

   class CompactSerializer:
       """Serialise context values with sorted keys for stable output."""

       def dumps(self, value: object) -> str:
           return json.dumps(
               value,
               cls=DjangoJSONEncoder,
               separators=(",", ":"),
               sort_keys=True,
           )

Point ``JS_CONTEXT_SERIALIZER`` at the dotted path of the class.
The framework instantiates it once through ``resolve_serializer`` and shares that instance across renders, so it must hold no per-render state.

Key conflict policy
-------------------

Two context functions can mark the same key for serialisation.
The collector resolves the conflict through a JS context policy.

The framework ships the policies below, exported from ``next.assets``.
Without ``JS_CONTEXT_POLICY`` the collector uses ``FirstWinsPolicy``.

``FirstWinsPolicy``.
   Keeps the first value, ignores later ones.

``LastWinsPolicy``.
   Keeps the last value.

``RaiseOnConflictPolicy``.
   Raises on a duplicate key.

``DeepMergePolicy``.
   Recursively merges nested dicts when both values are dicts.
   Overwrites the existing scalar with the latest value when either side is not a dict.

Configure the policy through the first asset backend ``OPTIONS``.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "ASSET_BACKENDS": [
           {
               "BACKEND": "next.assets.StaticFilesBackend",
               "OPTIONS": {
                   "JS_CONTEXT_POLICY": "next.assets.DeepMergePolicy",
               },
           }
       ]
   }

The configured policy fires anywhere the same key reaches the collector twice, including page-to-component, component-to-component, page-to-layout, and any contributor that calls ``AssetCollector.add_js_context`` directly.
Two ``@context`` decorators on the same page that register the same key resolve last-wins, because the second registration replaces the first in the page registry before ``JS_CONTEXT_POLICY`` ever sees the key.
Pick distinct keys when both registrations live in the same module.

Writing a policy
----------------

A custom policy implements the ``JsContextPolicy`` protocol exported from ``next.assets``.
The protocol has one method, ``merge(existing, key, value)``, which returns the updated context dict.

.. code-block:: python
   :caption: notes/policies.py

   from typing import Any

   class NamespacePolicy:
       """Group conflicting keys under a per-key list."""

       def merge(self, existing: dict[str, Any], key: str, value: Any) -> dict[str, Any]:
           current = existing.get(key)
           if current is None:
               existing[key] = value
           elif isinstance(current, list):
               current.append(value)
           else:
               existing[key] = [current, value]
           return existing

Point ``JS_CONTEXT_POLICY`` in the first asset backend ``OPTIONS`` at the dotted path of the class.

Reserved payload keys
---------------------

The framework owns the ``$``-prefixed keys of the init payload, ``$csrf``, ``$dev``, ``$chunks``, ``$realtime``, ``$scripts``, ``$consent``, ``$stream``, ``$version``, ``$protocol``, and ``$router``, and claims them after the conflict policy has run.
A project key of any of these names is dropped from the collected context on every automatically injected payload, whichever way the project registered it, together with the pre-encoded fragment and the per-key serializer that key recorded.
The framework then writes its own value where it has one, ``$csrf`` on a payload whose request can mint a CSRF token and ``$dev`` on a payload built while ``DEBUG`` is on.
The runtime reads ``$csrf`` at bootstrap and seeds the header it stamps on every unsafe request, so a programmatic ``Next.partial.fetch`` carries a token without a form field.
On a page whose CSRF token is deferred, ``$csrf`` names the token endpoint instead of a token, see :doc:`/content/security/csrf-and-forms`.
``$chunks`` is part of every payload and maps each lazy chunk key to its URL.

.. list-table::
   :header-rows: 1
   :widths: 15 35 50

   * - Key
     - File
     - Listed
   * - ``scripts``
     - ``next.scripts.min.js``
     - On every payload, the consent and third-party scripts chunk.
   * - ``stream``
     - ``next.stream.min.js``
     - On every payload, the stream bridge.
   * - ``ws``
     - ``next.ws.min.js``
     - While the ``ws`` transport is active, the WebSocket transport.
   * - ``csrf``
     - ``next.csrf.min.js``
     - On every payload, the deferred CSRF mint.
   * - ``poll``
     - ``next.poll.min.js``
     - On every payload, the zone poller.
   * - ``forms``
     - ``next.forms.min.js``
     - On every payload, the inline validation and filter forms.
   * - ``layers``
     - ``next.layers.min.js``
     - On every payload, the modal layers over the native ``<dialog>``.
   * - ``dev``
     - ``next.dev.min.js``
     - While ``DEBUG`` is on, the diagnostics chunk.

The runtime fetches the ``dev`` chunk only when ``$dev`` is true.
``$realtime`` appears only when the enabled transports or the protocol content type differ from the defaults, and carries the protocol version, the transports in preference order, and the content type the stream bridge expects, see :doc:`/content/topics/realtime`.
``$scripts`` and ``$consent`` carry the script manifest and the consent state, see :doc:`/content/ref/client-extras`.

A chunk the static files storage cannot serve is left out of ``$chunks`` with a warning, and the render stays shareable since its HTML is complete, while :checkcode:`next.assets.W011` reports the chunk at deploy.
A reserved key the framework has no value for is left out of the payload, so a production page carries no ``$dev`` key, and a project value registered under a reserved name never reaches an automatically injected payload.
A payload the project assembles itself under the ``MANUAL`` policy answers for its own filtering, see `Manual injection`_.

A partial render honours the same ownership.
``Patches.context()`` refuses every reserved key with ``ReservedContextKeyError``, and the js-context delta of a zone render drops them before it becomes a ``context`` patch, so no patch updates one.

Reporting a collision
~~~~~~~~~~~~~~~~~~~~~

The :checkcode:`next.assets.W005` system check reports a registration under a reserved key at ``manage.py check`` and names the ``page.py`` or ``component.py`` that declares it, so the declaring module keeps its value by renaming the key.
The check walks the keyed registrations only.
A keyless ``serialize=True`` provider spreads the keys of the dict it returns at render time, so a collision hidden inside such a dict is invisible to ``manage.py check`` and surfaces on the client as a value that never arrives.

Reading on the client
---------------------

Register the key server-side with ``serialize=True``.

.. code-block:: python
   :caption: notes/pages/page.py

   from notes.models import Note

   from next import context

   @context("note_count", serialize=True)
   def note_count() -> int:
       return Note.objects.count()

Co-located JS and inline scripts then read the value under ``window.Next.context``.

.. code-block:: javascript
   :caption: notes/pages/_components/note_card/component.js

   document.addEventListener("DOMContentLoaded", () => {
     const count = window.Next.context.note_count ?? 0;
     console.log(`There are ${count} notes.`);
   });

The runtime script defines ``window.Next`` before the collected scripts run.
The runtime script is always the first tag in the ``scripts`` slot, ahead of every co-located, module-list, ``{% use_script %}``, and ``{% use_module %}`` asset, so any of those may safely read ``window.Next``.

Client event API
~~~~~~~~~~~~~~~~

The ``Next`` object exposes an event API alongside ``window.Next.context``.
Code that needs the context the moment it lands subscribes through ``Next.on`` rather than reading ``window.Next.context`` at an arbitrary time.

``Next.on(event, listener)`` registers a listener and returns an unsubscribe function.
The function removes that listener when called.
The ``listener`` receives the event payload as its only argument.

The context events below reach the bus.
The ``"context-updated"`` event fires whenever the framework loads a new context.
Its payload is an object whose ``context`` field is the whole merged store and whose ``changed`` field lists only the keys of the delta that arrived.
The initial seed lists every seeded key in ``changed``.
A partial zone render ships a js-context delta in its patch envelope, see :doc:`/content/topics/partial-rendering/how-it-works`.
The runtime merges the delta into ``window.Next.context`` and fires ``context-updated`` again with only the delta keys in ``changed``.

The ``"ready"`` event fires once the first context is loaded, and its listener receives the context object itself.
A ``ready`` listener registered after that point receives an immediate replay with the current context.
The partial runtime fires further ``partial:*`` events on the same bus, see :doc:`/content/ref/partial-protocol`.

.. code-block:: javascript
   :caption: notes/pages/_components/note_card/component.js

   const unsubscribe = window.Next.on("ready", (context) => {
     const count = context.note_count ?? 0;
     console.log(`There are ${count} notes.`);
   });

   window.Next.on("context-updated", ({ context, changed }) => {
     if (changed.includes("note_count")) {
       render(context.note_count);
     }
   });

``Next.use(plugin)`` calls ``plugin`` with the ``Next`` object and returns whatever the plugin returns.
A plugin is any function that takes the ``Next`` object, so it can subscribe to events or read the context and expose its own helper.

.. code-block:: javascript
   :caption: notes/static/counter.js

   const counter = window.Next.use((next) => ({
     value: () => next.context.note_count ?? 0,
   }));

.. _topics-assets-js-runtime-script-options:

Runtime script options
----------------------

The setting ``NEXT_FRAMEWORK["NEXT_JS_OPTIONS"]`` is a dict that configures the runtime script builder.
The builder controls how and where the ``Next`` script is injected through a ``ScriptInjectionPolicy``.
An absent or empty ``NEXT_JS_OPTIONS`` uses the ``AUTO`` policy and the default tag templates.

.. list-table::
   :header-rows: 1
   :widths: 15 50 35

   * - Policy
     - Effect
     - When to use
   * - ``AUTO`` (default)
     - Injects the preload hint before ``</head>`` and the ``<script>`` tag plus the ``Next._init`` call into the ``scripts`` slot.
     - Pages that read ``window.Next.context`` or use co-located JS.
   * - ``DISABLED``
     - Skips injection entirely.
       ``window.Next`` is not defined.
     - Pages that serve raw data or HTML fragments and have no client-side JS that reads ``window.Next``.
   * - ``MANUAL``
     - Skips automatic injection in the asset manager, the same as ``DISABLED``.
       The script builder stays available for custom emission.
     - Pages where you control placement of the script tags in a layout template.

The runtime rides the ``scripts`` slot, so a layout without ``{% collect_scripts %}`` gets no ``next.min.js`` and no ``window.Next`` even under ``AUTO``.
The preload hint needs a ``</head>`` and the ``{% collect_scripts %}`` placeholder the runtime loads from, and a page without either carries none.
The hint is inserted before the first ``</head>`` in the document.

Set the policy through the ``NEXT_JS_OPTIONS`` dict.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "NEXT_JS_OPTIONS": {"policy": "disabled"},
   }

Accepted string values for ``policy`` are ``"auto"``, ``"disabled"``, and ``"manual"``.
The key also accepts a ``ScriptInjectionPolicy`` member directly, so a settings module may import the enum from ``next.assets`` instead of spelling the string.

A value that names no policy is reported by :checkcode:`next.assets.E007` at ``manage.py check``.
A render outside ``DEBUG`` and ``STRICT_LOADING`` logs the cause and injects the runtime as under ``auto``.
``DEBUG`` and ``STRICT_LOADING`` raise the ``ValueError`` of the builder instead.
:checkcode:`next.conf.E005` reports a ``NEXT_JS_OPTIONS`` that is not a dict, and :checkcode:`next.assets.E008` reports a tag template that ``str.format`` cannot fill.

.. warning::

   When ``policy`` is ``"disabled"``, ``window.Next`` is not defined.
   Any co-located JavaScript or inline script that reads ``window.Next.context`` will fail at runtime.
   Review every ``component.js`` and inline script before switching away from ``AUTO``.

Manual injection
~~~~~~~~~~~~~~~~

Under ``MANUAL`` the asset manager skips both the preload hint and the ``Next._init`` wrap, exactly like ``DISABLED``, and the script builder stays available for a template tag of your own.
Resolve the runtime URL with ``staticfiles_storage.url(NEXT_JS_STATIC_PATH)`` from ``next.assets.runtime``, then build one ``NextScriptBuilder`` from the same options the framework reads.

Emit ``builder.preload_link()`` and ``builder.script_tag()`` from a custom template tag or middleware.
Read the collector from the template context under the ``_asset_collector`` key.
Pass the result of ``collector.js_context_payload(reserved=RESERVED_PAYLOAD_KEYS)`` to ``builder.init_script``, so per-key serializers and the already-validated fragments are reused and every reserved name is already dropped.

.. code-block:: python
   :caption: notes/templatetags/notes_runtime.py

   from django.contrib.staticfiles.storage import staticfiles_storage
   from django.template import Context, Library
   from django.utils.safestring import SafeString, mark_safe

   from next.assets.nonce import resolve_nonce
   from next.assets.runtime import (
       CHUNK_STATIC_PATHS,
       LISTED_CHUNK_KEYS,
       NEXT_JS_STATIC_PATH,
       RESERVED_PAYLOAD_KEYS,
       NextScriptBuilder,
   )
   from next.conf import next_framework_settings

   register = Library()


   @register.simple_tag(takes_context=True)
   def next_runtime(context: Context) -> SafeString:
       url = staticfiles_storage.url(NEXT_JS_STATIC_PATH)
       builder = NextScriptBuilder.from_options(
           url, next_framework_settings.NEXT_JS_OPTIONS
       )
       collector = context["_asset_collector"]
       values, encoded, serializers = collector.js_context_payload(
           reserved=RESERVED_PAYLOAD_KEYS
       )
       chunks = {
           name: staticfiles_storage.url(CHUNK_STATIC_PATHS[name])
           for name in LISTED_CHUNK_KEYS
       }
       nonce = resolve_nonce(context.get("request"))
       return mark_safe(
           builder.preload_link(nonce=nonce)
           + builder.script_tag(nonce=nonce)
           + builder.init_script(
               {**values, "$chunks": chunks},
               key_serializers=serializers,
               encoded=encoded,
               nonce=nonce,
           )
       )

A payload built this way carries no other reserved entry, because the asset manager writes ``$csrf``, ``$dev``, ``$scripts``, and ``$consent`` only under ``AUTO``, so a page injected by hand runs no consent-gated script and no deferred CSRF.
A payload built from ``js_context()`` alone also keeps a project key of a reserved name, which is why the example reads ``js_context_payload`` instead.

The example adds ``$chunks`` for the keys of ``LISTED_CHUNK_KEYS``, since without it the runtime has no URL for any lazy chunk, so ``Next.ready("scripts")`` rejects and the stream, WebSocket, CSRF, poll, forms, layers, and diagnostics chunks never load.
``CHUNK_STATIC_PATHS`` also holds the declared needs ``boundaries``, ``reload``, ``more``, ``router``, and ``intent``, whose bundles a page loads by its own ``<script>`` tag or the router names, and which never belong in ``$chunks``.
``init_script`` writes the entries its ``shared`` argument holds after ``$chunks``, and only when the payload carries ``$chunks``.
The example passes none, so its payload lacks ``$version``, ``$protocol``, ``$realtime`` and ``$stream``, which the page script providers add to a page under ``AUTO``, see :ref:`topics-extending-page-scripts`.
Without ``$realtime`` the runtime stays on Server-Sent Events under the stock content type, even when the project enables the ``ws`` transport or a custom protocol backend.
``Next.ready`` waits for ``Next._init``, so a layout that never emits the init script leaves every ``Next.ready`` call pending.

Runtime script templates
------------------------

The ``NEXT_JS_OPTIONS`` dict also accepts ``preload_template``, ``script_tag_template``, ``init_template``, and ``chunk_template`` keys.
Each is an HTML string with its placeholders.
The ``preload_template`` and ``script_tag_template`` use the ``{url}`` placeholder.
The ``init_template`` uses the ``{payload}`` placeholder, which receives the serialized JS context.
The ``chunk_template`` is the script a streamed page pushes each chunk with, and its ``{payload}`` stays inside the text of a ``<script>`` element, since a template that places it anywhere else is replaced by the default.
Every template takes ``{nonce_attr}``, which renders a ``nonce="..."`` attribute with the CSP nonce of the request, or nothing without one.
Use them to add attributes such as ``async`` or ``crossorigin`` without writing a custom backend.

.. code-block:: python
   :caption: config/settings.py, adding a crossorigin attribute

   NEXT_FRAMEWORK = {
       "NEXT_JS_OPTIONS": {
           "script_tag_template": '<script src="{url}" crossorigin="anonymous"{nonce_attr}></script>',
       }
   }

A template carries only its own placeholders, ``{url}`` or ``{payload}`` and ``{nonce_attr}``, and no other substitution is supported.
The templates are formatted with Python ``str.format``, not Django templates.
A literal ``{`` or ``}`` inside the template body collides with the formatter and must be doubled to ``{{`` or ``}}`` to survive ``str.format``.
A template without ``{nonce_attr}`` renders a tag the Content Security Policy refuses while a nonce is active, which :checkcode:`next.assets.W012` reports, see :doc:`/content/security/csp-and-nonce`.

See also
--------

.. seealso::

   :doc:`/content/topics/context` for the ``@context`` decorator.
   :doc:`backends` for the ``JS_CONTEXT_POLICY`` option.
   :doc:`/content/howto/override-the-js-context-serializer` for a recipe.
   :doc:`/content/ref/assets` for the serializer API.
