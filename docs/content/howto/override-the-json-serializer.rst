.. _howto-json-serializer:

Override the JSON serializer
============================

Problem
-------

The default JSON serializer does not know how to encode Pydantic models or other custom types that a project sends to client code.
A ``@context(serialize=True)`` callable that returns one raises ``TypeError``, and ``Patches.event()`` raises ``PatchValueError``.

Solution
--------

Set ``NEXT_FRAMEWORK["JSON_SERIALIZER"]`` to the dotted path of a serializer class, or pass ``serializer=`` on a single ``@context`` decorator.

Walkthrough
-----------

Use the bundled pydantic serializer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The framework ships ``PydanticJsonSerializer``.
Point the setting at it.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "JSON_SERIALIZER": "next.serializers.PydanticJsonSerializer",
   }

Context functions can now return Pydantic models directly.

.. code-block:: python
   :caption: notes/pages/page.py

   from pydantic import BaseModel

   from next import context

   class NoteOut(BaseModel):
       id: int
       title: str

   @context("featured", serialize=True)
   def featured() -> NoteOut:
       return NoteOut(id=1, title="Hello")

The same models travel in the values of ``Patches`` operations and in ``close=`` of a ``{% zone %}``.

Write a custom serializer
~~~~~~~~~~~~~~~~~~~~~~~~~

A serializer is any class with a ``dumps`` method that returns a JSON string.
See :doc:`/content/topics/assets/js-context` for the protocol and a minimal ``CompactSerializer`` example, then set ``JSON_SERIALIZER`` to its dotted path.

The framework reads the text of a custom serializer back and refuses one that is not a single strict JSON value.
The error is the one a value of an unsupported type raises, see :ref:`ref-serializers-refusals`.

The framework instantiates the class with no arguments, so a serializer that needs configuration reads it from settings or from class attributes rather than from constructor parameters.
``PydanticJsonSerializer`` shows the shape, its own constructor takes nothing and raises ``ImportError`` when the optional pydantic package is absent.

What the setting accepts
~~~~~~~~~~~~~~~~~~~~~~~~

The value is a dotted path string, not a class object.
A class object or ``None`` is reported as :checkcode:`next.conf.E005`, and every page view and form action view raises ``SettingShapeError`` until it is fixed.
A path that names no usable class is reported as :checkcode:`next.conf.E004`, and a page that loads the runtime raises :exc:`~django.core.exceptions.ImproperlyConfigured`.

Run ``uv run python manage.py check`` before deploying.

Per-key override
~~~~~~~~~~~~~~~~

Pass ``serializer=`` on a single ``@context`` so only that key uses a different encoder.
That argument takes a serializer instance rather than a dotted path, because the decorator runs in Python where the object is already available.
Everything else keeps the project default.
See the Per-key serializer section in :doc:`/content/topics/assets/js-context` for a concrete snippet.

Verification
------------

Reload a page and inspect ``window.Next.context`` in the browser console.
The models appear as plain JSON objects.

See also
--------

.. seealso::

   :doc:`/content/ref/serializers` for the values the default serializer accepts.
   :doc:`/content/topics/assets/js-context` for the topic guide.
   :doc:`/content/topics/context` for the ``serialize`` flag.
