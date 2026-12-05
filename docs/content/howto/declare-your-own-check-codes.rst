.. _howto-declare-your-own-check-codes:

Declare your own check codes
============================

Problem
-------

An application of yours validates its settings with Django system checks, and a reader of the report, or a project that silences one condition, needs a stable id for each condition.
Ids written as string literals scattered over the checks drift, repeat, and leave gaps nobody notices.

Solution
--------

Declare each id once as a ``CheckCode`` constant in a ``codes.py`` of the application, under the label of the application, as ``shop.E001``.
Build every message of a check with ``CODE.emit(...)`` and register the check with Django.
Hold the module to the numbering rules with ``next.testing.code_problems`` in the test suite of the application.

Walkthrough
-----------

Declare the codes
~~~~~~~~~~~~~~~~~

An id reads ``<label>.<level letter><number>``.
The label is lowercase and may be dotted, the letter is ``C``, ``D``, ``E``, ``I``, or ``W`` for the Django classes ``Critical``, ``Debug``, ``Error``, ``Info``, and ``Warning``, and the number has three digits.
Construction raises ``ValueError`` for any other shape.
Name each constant after its level and its condition, with the level letter and ``_`` first, as ``E_`` or ``W_``, so the level reads at the call site, which ``code_problems`` holds the module to.
Put errors first and warnings after, each block in the order of its numbers, and start each level at ``001``.

.. code-block:: python
   :caption: shop/codes.py

   from typing import Final

   from next.checks import CheckCode

   E_CURRENCY_UNKNOWN: Final = CheckCode("shop.E001")
   """`SHOP["CURRENCY"]` names a currency the shop has no price list for."""

   W_TAX_RATE_ZERO: Final = CheckCode("shop.W001")
   """`SHOP["TAX_RATE"]` is zero, so no order carries tax."""

   __all__ = ["E_CURRENCY_UNKNOWN", "W_TAX_RATE_ZERO"]

A string under a constant documents the condition for the next reader of the module.
The ``code.level`` of a code is the message class its letter names, and ``str(code)`` is its id.

Emit through the codes
~~~~~~~~~~~~~~~~~~~~~~

``emit(msg, *, hint=None, obj=None)`` builds the Django message of the level the code names, with the id attached.
A check builds its messages only this way, so the id of a message and the declaration of the id cannot disagree.

.. code-block:: python
   :caption: shop/checks.py

   from django.conf import settings
   from django.core.checks import CheckMessage, register

   from .codes import E_CURRENCY_UNKNOWN, W_TAX_RATE_ZERO

   CURRENCIES = frozenset({"EUR", "USD"})


   @register("shop")
   def check_shop_settings(
       app_configs: object, **kwargs: object
   ) -> list[CheckMessage]:
       options = getattr(settings, "SHOP", {})
       found: list[CheckMessage] = []
       currency = options.get("CURRENCY", "EUR")
       if currency not in CURRENCIES:
           found.append(
               E_CURRENCY_UNKNOWN.emit(
                   f"SHOP['CURRENCY'] is {currency!r}, which has no price list.",
                   hint="Use one of EUR or USD.",
               )
           )
       if options.get("TAX_RATE") == 0:
           found.append(
               W_TAX_RATE_ZERO.emit("SHOP['TAX_RATE'] is zero.", obj=settings)
           )
       return found

Register with Django's own ``register``, which is all a check of an application needs.
``next.checks.register`` takes the same tags and ``deploy`` flag, and wraps the check so that it returns no message when it meets a ``SettingError`` of ``next.errors``, a mistyped value of a ``NEXT_FRAMEWORK`` setting that the framework check of that value already names.
It matters for a check that reads ``NEXT_FRAMEWORK``, and adds nothing for one that reads settings of its own.
Giving a check the ``next`` tag through ``@register(NEXT)`` from ``next.checks`` lets ``manage.py check --tag next`` run it beside the framework checks.

Django does not import a ``checks`` module on its own.
Import it from ``AppConfig.ready``, which runs only for an application listed in ``INSTALLED_APPS``.

.. code-block:: python
   :caption: shop/apps.py

   from importlib import import_module

   from django.apps import AppConfig

   class ShopConfig(AppConfig):
       name = "shop"

       def ready(self) -> None:
           import_module(f"{self.name}.checks")

Guard the numbering
~~~~~~~~~~~~~~~~~~~

``next.testing`` needs the ``testing`` extra, ``next.dj[testing]``.
``code_problems(module, label)`` returns one readable line per fault of the codes a module declares, and an empty list when there is none.
It reports a constant whose name does not start with the level letter and ``_``, an id outside the label, an id declared twice, an id numbered ``000``, a gap in the numbering of a level, a retired id declared again, and a malformed ``RETIRED``.

.. code-block:: python
   :caption: tests/test_codes.py

   from shop import codes

   from next.testing import code_problems

   def test_codes_are_sound() -> None:
       assert code_problems(codes, "shop") == []

A failure prints the faults, such as ``shop.codes skips shop.E002.``.

Retire a code
~~~~~~~~~~~~~

A number is never issued twice, so a condition that stops being checked leaves a hole in the numbering that the next code must not fill.
Remove the constant and name its id in ``RETIRED``, a ``frozenset`` of ids in the module.
The gap test counts a retired id as taken, and ``code_problems`` reports a constant that declares one again.

.. code-block:: python
   :caption: shop/codes.py

   RETIRED: Final = frozenset({"shop.E002"})

A project that silenced the retired id keeps an entry that matches nothing, and the id never names another condition.

Silence a code
~~~~~~~~~~~~~~

A project lists the exact id in ``SILENCED_SYSTEM_CHECKS``.
Django compares the entry with the id of each message by string equality and ignores an entry it does not know.
next.dj reports an unknown entry only when it starts with ``next.``, as :checkcode:`next.apps.W003`, so a mistyped ``shop.`` entry stays silent.
An entry is the id as a string, ``E_CURRENCY_UNKNOWN.id`` or ``"shop.E001"``, since Django never matches the constant itself to a message, and :checkcode:`next.apps.W003` names a constant listed there.

Verification
------------

Run ``uv run python manage.py check --tag shop`` with ``SHOP = {"CURRENCY": "GBP"}`` and the report carries ``shop.E001`` with its hint.
In a test, set the settings the check reads through the ``settings`` fixture of ``pytest-django``, call the check function, and compare the ids with the codes.

.. code-block:: python
   :caption: tests/test_checks.py

   from shop.checks import check_shop_settings
   from shop.codes import E_CURRENCY_UNKNOWN

   def test_unknown_currency(settings) -> None:
       settings.SHOP = {"CURRENCY": "GBP"}
       found = check_shop_settings(None)
       assert [message.id for message in found] == [E_CURRENCY_UNKNOWN.id]

See also
--------

.. seealso::

   :doc:`/content/ref/system-checks` for the framework codes and the ``CheckCode`` reference.
   :doc:`/content/ref/testing` for ``code_problems``.
   :doc:`/content/internals/adding-an-area` for the codes module of a framework area.
