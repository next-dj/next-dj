.. _ref-serializers:

Serializers reference
=====================

Module summary
--------------

``next.serializers`` writes the values a project sends to client code as strict JSON.
``JSON_SERIALIZER`` names the class that writes them, see :doc:`settings`.
The class satisfies the ``JsonSerializer`` protocol, whose one method is ``dumps(value) -> str``.

``DjangoJsonSerializer`` is the default and writes through :class:`~django.core.serializers.json.DjangoJSONEncoder`.
``PydanticJsonSerializer`` also writes each pydantic model as its ``model_dump(mode="json")`` gives it.
Its constructor raises ``ImportError`` when the optional ``pydantic`` package is not installed.

The configured serializer writes these values.

- The value of a ``@context`` or ``@component.context`` callable registered with ``serialize=True``, unless the decorator names a ``serializer=`` of its own.
- The values of ``Patches.context()`` and ``morph(zone=, context=)``, each through the ``serializer=`` of its key when the key has one.
- The ``detail`` of ``Patches.event()``, the ``result`` of ``Patches.layer_close()``, and each payload field of ``Patches.op()``.
- The result ``close=`` of a ``{% zone %}`` resolves to.

The keys the framework owns never pass through it.
``BUILTIN`` writes ``$csrf``, ``$chunks``, ``$scripts``, ``$consent``, ``$dev``, and the ``entries`` of every page script provider, so a serializer that wraps its output leaves them readable for the runtime.

.. _ref-serializers-values:

Accepted values
---------------

The default serializer accepts the values below, alone or nested in one another.

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Python value
     - JSON
   * - ``str`` and a lazy string
     - A string, a lazy one in the language active when it is written.
   * - ``int``, ``float``, ``bool``, and ``None``
     - A number, ``true`` or ``false``, and ``null``.
   * - ``list`` and ``tuple``
     - An array.
   * - ``dict``
     - An object.
       A key is a string, a number, a bool, or ``None``, and every key becomes a string.
   * - ``date``, ``datetime``, and a ``time`` without a time zone
     - An ISO 8601 string, cut to milliseconds.
   * - ``timedelta``
     - An ISO 8601 duration.
   * - ``Decimal`` and ``UUID``
     - A string.
   * - A member of ``TextChoices`` or ``IntegerChoices``
     - The value of the member.

JavaScript rounds an integer past ``2**53`` without an error, so such an id travels as a string.

The framework refuses the text of any serializer that holds one of these.

- A ``float`` that is ``NaN`` or infinite is no JSON.
- A string with a lone surrogate has no UTF-8 form.
- A value nests more lists and dicts than ``MAX_DEPTH`` allows.

The default serializer also refuses every type outside the table.
That covers a ``set``, ``bytes``, a plain ``Enum`` member, a ``time`` with a time zone, a queryset, a model instance, and a ``SimpleLazyObject`` around a type JSON has of its own, such as a string or a dict.
A dict key of another type, a lazy string included, and a value that contains itself are refused as well.
A class of the project named in ``JSON_SERIALIZER`` adds a type, see :doc:`/content/howto/override-the-json-serializer`.

.. _ref-serializers-refusals:

Where a refusal surfaces
------------------------

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Value
     - Refusal
   * - A ``serialize=True`` context value
     - ``TypeError`` during the render, naming the key.
   * - An argument of a ``Patches`` method
     - ``PatchValueError`` at the call, naming the method and the argument, see :ref:`ref-partial-values`.
   * - ``close=`` of a ``{% zone %}``
     - ``TemplateSyntaxError`` under ``DEBUG`` or ``STRICT_LOADING``, and otherwise a logged warning and a zone without the attribute.
   * - An ``Envelope`` built by hand and passed to ``publish()``
     - ``TopicPayloadError`` with the cause, see :doc:`realtime`.

A path the setting cannot build raises :exc:`~django.core.exceptions.ImproperlyConfigured` on every read, see :ref:`ref-settings-json-serializer`.

Helpers
-------

``resolve_serializer()`` returns the configured serializer, built once per settings reload.
``encode(value, serializer)`` returns the text a serializer writes and refuses a text that is no strict JSON.
``plain(value, serializer=None)`` returns a copy of a value as plain data, in which a lazy string is already text.
``detach(data)`` returns a copy of data that is already plain and refuses what ``dumps`` or ``loads`` refuses.
``dumps(data)`` writes data that is already plain as compact JSON, and ``loads(text)`` reads strict JSON back.
``loads`` reads nesting up to twice ``MAX_DEPTH``, since a message wraps the values it carries.
A custom serializer or a page script provider that writes plain data of its own calls ``dumps``.

Public API
----------

.. automodule:: next.serializers
   :members:
   :exclude-members: BUILTIN

.. autodata:: next.serializers.BUILTIN
   :no-value:

See also
--------

.. seealso::

   :doc:`/content/topics/assets/js-context` for the values under ``window.Next.context``.
   :doc:`/content/howto/override-the-json-serializer` for a serializer of your own.
   :doc:`partial` for the ``Patches`` builder.
   :doc:`settings` for ``JSON_SERIALIZER``.
