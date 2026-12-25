.. _topics-application-layout:

Where logic lives
=================

Inside one application every piece of domain logic has one place, chosen by what the logic touches.
The rule is Django's own, and next.dj adds no layer, container, or base class on top of it.
``services.py`` as the home of the writes and the ``f(scope, *, ...)`` shape of its functions are a next.dj recommendation rather than a Django convention.
A project that keeps its writes elsewhere loses nothing the framework does.
:doc:`project-layout` names the files, and this page decides which of them a function belongs in.

.. contents::
   :local:
   :depth: 2

The placement rule
------------------

Logic that fits a method on one model instance goes on the model.
Logic over a set of rows goes on a custom ``QuerySet``.
Logic that touches several models or needs a transaction goes into a function in ``services.py``.
Each of them is a function or a method, never a service class or a repository object, because a function is the smallest unit Python imports, tests, and finds with a text search.

When ``services.py`` outgrows one screen it becomes a ``services/`` package with one-word submodules, and its import address stays the same, see :ref:`topics-project-layout`.

Models and querysets
--------------------

A model carries its fields, the methods that act on one instance, and the invariants of a single row.
A custom ``QuerySet`` carries the reads over many rows, so a page and a service ask the same named question instead of repeating a filter.

.. code-block:: python
   :caption: notes/models.py

   from django.conf import settings
   from django.db import models

   class NoteQuerySet(models.QuerySet):
       def visible_to(self, scope):
           if scope.is_superuser:
               return self
           if not scope.is_authenticated:
               return self.none()
           return self.filter(owner=scope)

       def pinned(self):
           return self.filter(pinned=True, archived_at__isnull=True)

   class Note(models.Model):
       owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
       title = models.CharField(max_length=200)
       body = models.TextField(blank=True)
       pinned = models.BooleanField(default=False)
       archived_at = models.DateTimeField(null=True, blank=True)

       objects = NoteQuerySet.as_manager()

       class Meta:
           constraints = [
               models.UniqueConstraint(fields=["owner", "title"], name="note_title_per_owner"),
               models.CheckConstraint(
                   condition=models.Q(archived_at__isnull=True) | models.Q(pinned=False),
                   name="archived_note_not_pinned",
               ),
           ]

       @property
       def is_archived(self) -> bool:
           return self.archived_at is not None

``visible_to(scope)`` names the one question every read on behalf of someone starts with, so a page that lists notes and a service that loads one for writing filter the same way.
The scope is whatever owns the rows, a user here and a tenant in a multi-tenant project, and the ``scope`` dependency in ``deps.py`` decides it once per project.

.. code-block:: python
   :caption: notes/deps.py

   from django.http import HttpRequest

   from next.deps import current_resolver

   @current_resolver().dependency("scope")
   def scope(request: HttpRequest):
       return request.user

``DObject[Note]`` loads the row a URL addresses through the same method, so a page never reaches a note its scope cannot see, see :ref:`topics-di-dobject`.
A model never placed under ``DObject`` may skip ``visible_to``, while one that is placed there without it fails ``manage.py check`` with :checkcode:`next.deps.E001`.
See :doc:`django:topics/db/managers` for custom ``QuerySet`` classes and ``as_manager``.

Invariants
~~~~~~~~~~

An invariant goes into ``Meta.constraints`` first, so the database enforces it for every writer.
A rule a constraint cannot express goes into ``Model.clean``.
A service calls :meth:`~django.db.models.Model.full_clean` before ``save``, which runs field validation, ``clean``, and the constraint validation in one call.
A ``ModelForm``, the admin form included, validates its instance too, but Django leaves out every constraint that reads a field missing from the form.
A form without ``owner`` therefore accepts a title its owner already uses, and only the service or the database notices.
A form that writes through a service needs no check of its own, because a ``ValidationError`` raised by ``full_clean`` in the service comes back as an error of the form, see :ref:`topics-forms-actions-refusal`.

Services
--------

next.dj recommends that a function in ``services.py`` that acts on behalf of the scope takes it as its first argument and everything else as keyword-only arguments, ``f(scope, *, ...)``, the scope being the user in most projects.
The fixed shape makes every call site easy to find and keeps the access question inside the function that writes.
A public read that does not depend on who asks takes no scope, as ``search`` in ``catalog/services.py`` of the ``examples/search-catalog`` project shows.
A service receives plain values and returns model instances or plain values, and it never sees ``request`` or builds a response.

.. code-block:: python
   :caption: notes/services.py

   from django.db import transaction
   from django.utils import timezone
   from notes.models import Note
   from notes.signals import note_archived

   def archive_note(scope, *, note_id: int) -> Note:
       with transaction.atomic():
           note = Note.objects.visible_to(scope).select_for_update().get(pk=note_id)
           note.archived_at = timezone.now()
           note.pinned = False
           note.full_clean()
           note.save()
           note_archived.send(sender=Note, note=note, scope=scope)
       return note

``select_for_update`` belongs to the service that loads the row inside the lock, as ``archive_note`` does.
Locking an instance that was loaded before the transaction began guarantees nothing about the values it already holds.
See :meth:`~django.db.models.query.QuerySet.select_for_update` and :func:`~django.db.transaction.atomic` for the Django side.

Delivery calls the domain
-------------------------

A page, a form, and the admin are ways to deliver one operation, and each of them calls the same service.
A form reaches it from ``on_valid``, where the dispatcher has already applied the ``Meta`` guards and validated the input, and asks for the scope through ``Depends("scope")``.

.. code-block:: python
   :caption: notes/forms.py, the archive form

   from django.http import Http404, HttpResponseRedirect
   from django.urls import reverse
   from notes.models import Note
   from notes.services import archive_note

   from next import Depends
   from next.forms import BooleanField, Form
   from next.urls import DUrl

   class ArchiveNoteForm(Form):
       confirm = BooleanField(required=True)

       class Meta:
           login_required = True

       def on_valid(self, note_id: DUrl["id", int], scope=Depends("scope")) -> HttpResponseRedirect:
           try:
               archive_note(scope, note_id=note_id)
           except Note.DoesNotExist as exc:
               raise Http404 from exc
           return HttpResponseRedirect(reverse("next:page_"))

The admin calls the service from its actions, so an archive in the admin passes the same rules as an archive on the site.
The admin resolves no dependencies, so it passes ``request.user``, the value the ``scope`` dependency of this project returns.
Its changelist narrows to ``visible_to(request.user)``, so an action only ever receives rows the service can load for that scope.

.. code-block:: python
   :caption: notes/admin.py

   from django.contrib import admin
   from notes import services
   from notes.models import Note

   @admin.register(Note)
   class NoteAdmin(admin.ModelAdmin):
       actions = ["archive"]

       def get_queryset(self, request):
           return super().get_queryset(request).visible_to(request.user)

       @admin.action(description="Archive selected notes")
       def archive(self, request, queryset):
           for note in queryset:
               services.archive_note(request.user, note_id=note.pk)

A ``page.py`` follows the same split.
Its context functions read lists through ``QuerySet`` methods such as ``Note.objects.visible_to(scope).pinned()``, take the row a URL addresses as ``DObject[Note]``, and send writes through a form or a service.

Permissions
-----------

A rule about who may act on one row goes into ``permissions.py`` as a predicate registered under a permission name, a function of the user and the row, or of the user alone where the row does not matter.
``visible_to(scope)`` decides which rows a reader sees at all, and the predicate decides what a user may do with a row it sees, such as edit it or delete it.

.. code-block:: python
   :caption: notes/permissions.py

   from next.permissions import add_perm

   def is_owner(user, note):
       return note is not None and note.owner_id == user.pk

   add_perm("notes.edit_note", is_owner)

The ``next`` application imports the ``permissions.py`` of every installed application outside Django and next.dj at startup, after the ``deps.py`` modules and before the ``forms.py`` ones.
``ObjectPermissionBackend`` in ``AUTHENTICATION_BACKENDS`` answers ``user.has_perm("notes.edit_note", note)`` from the predicate, so the ``Meta.permission_required`` of a form and the ``{% has_perm %}`` tag of a template ask the same rule.
A predicate reads the user and the row and nothing else, and one declared as ``(user)`` reads the user alone, so a check that needs the request stays in the ``has_object_permission`` hook of the form.
See :doc:`permissions` for the backend, the tag, and the forms integration.

Signals
-------

An application talks to a neighbour by importing a function from the neighbour's ``services``, ``models``, or ``signals`` module.
A signal replaces that import only where the import would create a cycle, which happens when the neighbour already imports this application.
In the example an ``activity`` application imports ``notes`` to record what happens to notes, so ``notes`` cannot import ``activity`` back and announces the archive through ``note_archived`` instead.

.. code-block:: python
   :caption: notes/signals.py

   from django.dispatch import Signal

   note_archived = Signal()

A receiver runs synchronously inside the transaction the sender has open, as ``archive_note`` does, so a receiver whose work must not outlive a rolled-back archive schedules it with :func:`~django.db.transaction.on_commit`.
The work then runs only once the archive is committed, and a rolled-back archive leaves no trace in the neighbour.

.. code-block:: python
   :caption: activity/signals.py

   from activity.services import record_event
   from django.db import transaction
   from django.dispatch import receiver
   from notes.signals import note_archived

   @receiver(note_archived)
   def record_archive(sender, note, scope, **kwargs) -> None:
       transaction.on_commit(lambda: record_event(scope, verb="archived", target=note))

The ``next`` application imports the ``signals.py`` of every installed application outside Django and next.dj at startup, so the receiver connects with no ``AppConfig.ready`` code.
An event that must survive a crash between the commit and the receiver is no job for a signal or for ``on_commit``, and it belongs to an outbox, see :ref:`topics-signals`.
See :doc:`django:topics/signals` for the Django side and :doc:`signals` for the signals the framework itself sends.

See also
--------

.. seealso::

   :doc:`project-layout` for the files of an application and the project sizes.
   :doc:`dependency-injection` for the providers that live in ``deps.py``.
   :doc:`permissions` for the predicates that live in ``permissions.py``.
   :doc:`access` for the access of a page tree, which a predicate answers through ``obj=DObject[Model]``.
   :doc:`signals` for the signals the framework sends.
   :doc:`/content/topics/forms/actions` for the ``Meta`` guards on a form.
