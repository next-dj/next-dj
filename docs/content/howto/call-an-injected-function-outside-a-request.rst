.. _howto-call-an-injected-function-outside-a-request:

Call an injected function outside a request
===========================================

Problem
-------

A management command or a queue worker needs a function the pages already use, and that function asks for ``scope=Depends("scope")``.
The resolver reads its values from a request, and a command has none.

Solution
--------

Build a request with :class:`~django.test.RequestFactory`, set on it what the middleware would set, and pass it to ``current_resolver().resolve_dependencies``.
The call returns the keyword arguments, and the command calls the function with them.

Walkthrough
-----------

Keep the shared function in a module of its own, so the page and the command import the same callable.

.. code-block:: python
   :caption: notes/services.py

   from notes.models import Note

   from next import Depends

   def note_count(scope=Depends("scope")) -> int:
       return Note.objects.visible_to(scope).count()

The command resolves it for the user it acts as.

.. code-block:: python
   :caption: notes/management/commands/count_notes.py

   from django.contrib.auth import get_user_model
   from django.core.management.base import BaseCommand
   from django.test import RequestFactory
   from notes.services import note_count

   from next.deps import current_resolver

   class Command(BaseCommand):
       help = "Print the number of notes a user sees."

       def add_arguments(self, parser):
           parser.add_argument("username")

       def handle(self, *args, **options):
           request = RequestFactory().get("/")
           request.user = get_user_model().objects.get_by_natural_key(options["username"])
           kwargs = current_resolver().resolve_dependencies(note_count, request=request)
           self.stdout.write(str(note_count(**kwargs)))

The ``scope`` dependency of :ref:`topics-di-named-dependencies` reads ``request.user``, so the command sets it.
A tenant scope reads ``request.tenant`` and needs that attribute set the same way.
A keyword argument other than ``request`` reaches the resolver as a URL kwarg, so ``note=5`` serves a ``DObject[Note]`` parameter, and the row still loads through ``visible_to(scope)``.
A queue worker runs the same lines inside its task body.

What does not run
-----------------

No middleware runs, so ``request.session``, the CSRF state, and every attribute a middleware of the project adds stay unset until the code sets them.
No access rule of a page runs, so ``login_required``, ``permission_required``, and the permission hooks of a form never check the user the command acts as.
``visible_to(scope)`` is the only filter the call applies.
``resolve_dependencies`` refuses an ``async def`` function with ``AsyncDependencyError``, so the shared function stays a plain ``def``.

Verification
------------

Run the command for a user who owns notes.

.. code-block:: bash
   :caption: shell

   uv run python manage.py count_notes alice

It prints the count the page shows to the same user.

See also
--------

.. seealso::

   :doc:`/content/topics/dependency-injection` for the providers and markers the call resolves.
   :ref:`intro-limitations` for the request-bound resolver this recipe works around.
