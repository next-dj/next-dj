.. _intro-tutorial04:

Forms and actions
=================

Goal
----

This part gives every note an owner and wires create, edit, and delete flows through the form and action subsystem.
By the end each signed-in user sees and changes only their own notes, the index has a create form, each detail page has edit and delete buttons, and every submission lands in a handler that the framework dispatches automatically.
Every page and every action carries an access rule, because an action endpoint is reachable without the page that renders its form.

Prerequisites
-------------

You have finished :doc:`tutorial03`.
The ``note_card`` component renders each note and the asset collector emits its CSS and JS.

Action handlers resolve ``request``, the form, and URL segments through the same dependency injection used by pages, covered in :doc:`/content/topics/dependency-injection`.

Walkthrough
-----------

Sign in
~~~~~~~

Notes that belong to someone need a signed-in visitor.
``django.contrib.auth`` is already installed from :doc:`install`, so its built-in views cover the login page.
Mount them above the file router and send a successful login back to the index.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   urlpatterns = [
       path("accounts/", include("django.contrib.auth.urls")),
       path("", include("next.urls")),
   ]

.. code-block:: python
   :caption: config/settings.py, one added line

   LOGIN_REDIRECT_URL = "/"

The login view renders ``registration/login.html``, which the application supplies through the ordinary Django template loader.

.. code-block:: jinja
   :caption: notes/templates/registration/login.html

   <form method="post">
     {% csrf_token %}
     {{ form.as_div }}
     <button type="submit">Sign in</button>
   </form>

Create an account.
The two seeded notes become its notes in the next step.

.. code-block:: bash
   :caption: shell

   uv run python manage.py createsuperuser

Give each note an owner
~~~~~~~~~~~~~~~~~~~~~~~

Add an ``owner`` to the model and a ``visible_to`` method to its default manager.
``visible_to`` answers one question, which rows a scope may see, and every lookup this part writes goes through it.

.. code-block:: python
   :caption: notes/models.py, complete file

   from django.conf import settings
   from django.db import models

   class NoteQuerySet(models.QuerySet):
       def visible_to(self, scope):
           if not scope.is_authenticated:
               return self.none()
           return self.filter(owner=scope)

   class Note(models.Model):
       owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
       title = models.CharField(max_length=120)
       body = models.TextField(blank=True)
       created_at = models.DateTimeField(auto_now_add=True)

       objects = NoteQuerySet.as_manager()

       class Meta:
           ordering = ("-created_at",)

       def __str__(self) -> str:
           return self.title

Create the migration.
The two seeded notes have no owner yet, so ``makemigrations`` asks for a one-off default.
Choose the option that provides one now and enter ``1``, the primary key of the account ``createsuperuser`` created.

.. code-block:: bash
   :caption: shell

   uv run python manage.py makemigrations notes
   uv run python manage.py migrate

The framework does not decide what a scope is.
The project registers it once as the named dependency ``scope``, in the ``deps.py`` of an application, which the ``next`` app imports at startup.
Notes belong to users, so the scope is the user of the request.

.. code-block:: python
   :caption: notes/deps.py

   from django.http import HttpRequest

   from next.deps import current_resolver

   @current_resolver().dependency("scope")
   def scope(request: HttpRequest):
       return request.user

A callable asks for that value with a ``Depends("scope")`` default, and the forms below load their row through it on their own.
See :ref:`topics-di-dobject` for the full contract.

Close the pages
~~~~~~~~~~~~~~~

Require a signed-in user on the index and on every page below it, and list the notes of the scope rather than every note.
The complete root ``page.py`` now looks like this.

.. code-block:: python
   :caption: notes/pages/page.py, complete file

   from notes.models import Note

   from next import Depends, context, page

   page.login_required(inherit=True)

   @context("site_name", inherit_context=True)
   def site_name() -> str:
       return "Notes"

   @context("tagline", inherit_context=True)
   def tagline() -> str:
       return "A small tutorial application."

   @context("note_count", inherit_context=True)
   def note_count(scope=Depends("scope")) -> int:
       return Note.objects.visible_to(scope).count()

   @context("notes")
   def recent_notes(scope=Depends("scope")) -> list[Note]:
       return list(Note.objects.visible_to(scope))

``page.login_required(inherit=True)`` binds the index and, through ``inherit=True``, every page under ``notes/pages/``.
An anonymous visitor is redirected to ``LOGIN_URL`` with the requested path as ``next``.
The rule also binds every action posted from these pages and every zone request of them, see :doc:`/content/topics/access`.

The detail page reads its note through the same scope, so a note of another user answers 404 exactly like a missing one.

.. code-block:: python
   :caption: notes/pages/notes/[int:id]/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends, context
   from next.urls import DUrl

   @context("note")
   def fetch_note(note_id: DUrl["id", int], scope=Depends("scope")) -> Note:
       return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

Open ``http://127.0.0.1:8000/accounts/login/``, sign in with the account, and confirm that the index still lists both notes.
In a private window the index redirects to the login page.

Declare the create form
~~~~~~~~~~~~~~~~~~~~~~~

Forms in next.dj are Django forms with one extra base class.
Create ``notes/forms.py``.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note

   from next import Depends
   from next.forms import ModelForm

   class CreateNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           login_required = True

       @classmethod
       def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
           return {"instance": Note(owner=scope)}

``next.forms.ModelForm`` and ``next.forms.Form`` are the framework form base classes.
Subclassing either one auto-registers the form as an :term:`action`.
The action name is derived from the class name in ``snake_case``, so ``CreateNoteForm`` registers as ``create_note_form``.

An action is dispatched at ``/_next/form/<uid>/``, outside the page URL space, and a form declared in ``notes/forms.py`` sits outside the page tree.
It answers to the rule of the page that posts it, and a client chooses that page, see :doc:`/content/security/actions`.
``Meta.login_required`` is the declarative guard of the action itself, and the dispatcher enforces it before it builds the form.
An anonymous POST is redirected to ``LOGIN_URL`` with ``next`` set to the posted origin, and the form never reaches the database.

``get_form_kwargs`` builds the constructor arguments of the form.
It hands the form a new note whose owner is the scope, so the default ``on_valid`` saves the row with its owner already set.
That default ``on_valid`` saves a ``ModelForm`` and redirects back to the page that rendered the form, the :term:`origin page`.
Common Django fields and widgets are re-exported from ``next.forms``, see :doc:`/content/ref/forms`.

Render the create form
~~~~~~~~~~~~~~~~~~~~~~

``CreateNoteForm`` is declared in ``notes/forms.py`` and registers automatically at startup via autodiscovery, so ``page.py`` needs no import.
See :doc:`/content/topics/forms/overview` for scope rules and autodiscovery.

Add the form to the index template.
The ``{% form %}`` tag takes the auto-derived action name as a quoted string.

.. code-block:: jinja
   :caption: notes/pages/template.djx

   <section class="note-create">
     {% form "create_note_form" %}
       <label>
         Title
         {{ form.title }}
       </label>
       <label>
         Body
         {{ form.body }}
       </label>
       {% if form.errors %}
         <ul class="errors">
           {% for field, errors in form.errors.items %}
             {% for error in errors %}<li>{{ field }} {{ error }}</li>{% endfor %}
           {% endfor %}
         </ul>
       {% endif %}
       <button type="submit">Create</button>
     {% endform %}
   </section>

   <ul class="note-list">
     {% for note in notes %}
       <li>{% component "note_card" %}</li>
     {% endfor %}
   </ul>

The tag resolves the action UID, builds a stable POST URL, and injects a CSRF token automatically.
The rendered form always uses ``method="post"``, so you do not write the method yourself.
The ``form`` variable inside the block is the unbound form on a GET and the bound form on a validation failure.
``manage.py check`` reports a ``{% form %}`` whose literal name no registered action answers as :checkcode:`next.forms.E027`.

Reload ``/``, submit the form with a title, and confirm that the index lists a new note.

Edit a note
~~~~~~~~~~~

Add an edit form to ``notes/forms.py``, below ``CreateNoteForm``.

.. code-block:: python
   :caption: notes/forms.py, the edit form

   class EditNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           instance_from_url = {"id": "pk"}
           login_required = True

``Meta.instance_from_url`` loads the row the URL addresses, here the note whose primary key the ``id`` segment carries.
The lookup reads through ``Note.objects.visible_to(scope)``, so a user who posts the id of a note of another user gets a 404 and changes nothing.
A model without ``visible_to``, or a project that registers no ``scope``, never loads the row unscoped, and ``manage.py check`` reports the form as :checkcode:`next.forms.E026`.
The default ``on_valid`` saves the bound note and redirects back to the origin page.
See :doc:`/content/topics/forms/modelforms` for the full contract.

Create a new page at ``notes/pages/notes/[int:id]/edit/``.
Its ``page.py`` publishes the note through the scope, as the detail page does.

.. code-block:: python
   :caption: notes/pages/notes/[int:id]/edit/page.py

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends, context
   from next.urls import DUrl

   @context("note")
   def fetch_note(note_id: DUrl["id", int], scope=Depends("scope")) -> Note:
       return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

.. code-block:: jinja
   :caption: notes/pages/notes/[int:id]/edit/template.djx

   <h2>Edit {{ note.title }}</h2>
   {% form "edit_note_form" %}
     <label>Title {{ form.title }}</label>
     <label>Body {{ form.body }}</label>
     <button type="submit">Save</button>
     <a href="{% url 'next:page_notes_int_id' id=note.id %}">Cancel</a>
   {% endform %}

The reverse name ``next:page_notes_int_id`` follows the ``notes/[int:id]/`` directory used in this tutorial, converter prefix included.
An untyped ``notes/[id]/`` directory produces ``page_notes_id`` instead.

The ``{% form %}`` tag builds and binds the form for the named action itself.
The ``form`` variable inside the block is pre-filled, because ``instance_from_url`` loads the note on the GET render as on the POST.
A form that needs an instance no ``Meta`` key can express returns its constructor arguments from a ``get_form_kwargs`` classmethod, as ``CreateNoteForm`` does, see :doc:`/content/topics/forms/actions`.

Add a link from the detail page.

.. code-block:: jinja
   :caption: notes/pages/notes/[int:id]/template.djx

   <article>
     <h2>{{ note.title }}</h2>
     {% if note.body %}<p>{{ note.body }}</p>{% endif %}
     <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
     <div class="note-actions">
       <a href="{% url 'next:page_notes_int_id_edit' id=note.id %}">Edit</a>
     </div>
   </article>

Delete a note
~~~~~~~~~~~~~

Delete uses the same dispatch but does not need its own page because a single button can post directly to the action from the detail template.
Extend the detail template.

.. code-block:: jinja
   :caption: notes/pages/notes/[int:id]/template.djx

   <article>
     <h2>{{ note.title }}</h2>
     {% if note.body %}<p>{{ note.body }}</p>{% endif %}
     <small>{{ note.created_at|date:"Y-m-d H:i" }}</small>
     <div class="note-actions">
       <a href="{% url 'next:page_notes_int_id_edit' id=note.id %}">Edit</a>
       {% form "delete_note_form" %}
         <input type="hidden" name="confirm" value="on">
         <button type="submit" class="button-danger">Delete</button>
       {% endform %}
     </div>
   </article>

The wrapper is a ``<div>`` rather than a ``<p>`` because the HTML parser closes an open ``p`` the moment a ``form`` start tag arrives.
A form nested in a paragraph therefore lands outside it in the browser, leaving an empty paragraph behind and a DOM that no longer matches the template.

The rendered form carries several hidden inputs from different sources.
``confirm`` is a real field on ``DeleteNoteForm``, so the template posts it explicitly.
The ``{% form %}`` tag emits the framework fields itself.
``csrfmiddlewaretoken`` carries the CSRF token and ``_next_form_origin`` records the page URL with its query string, such as ``/notes/7/`` or ``/?q=gro``.

The dispatcher resolves that path against the URLconf, which recovers the captured ``id`` through the URL converter.
``instance_from_url`` therefore finds the ``id`` without any extra argument on the tag.

.. warning::

   ``_next_form_origin`` is submitted by the client like every other field.
   The dispatcher checks only that the value is a same-site path, never that the visitor is allowed to act on the page it names.
   Every URL segment recovered from the origin is untrusted input, which is why the edit and delete forms load their note through ``visible_to(scope)`` rather than by the bare id.

Add the delete form to ``notes/forms.py``.
``DeleteNoteForm`` loads its note as ``EditNoteForm`` does, saves no field, and deletes the row in ``on_valid``.
The complete file now looks like this.

.. code-block:: python
   :caption: notes/forms.py, complete file

   from django.http import HttpRequest, HttpResponseRedirect
   from django.urls import reverse
   from notes.models import Note

   from next import Depends
   from next.forms import BooleanField, ModelForm

   class CreateNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           login_required = True

       @classmethod
       def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
           return {"instance": Note(owner=scope)}

   class EditNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           instance_from_url = {"id": "pk"}
           login_required = True

   class DeleteNoteForm(ModelForm):
       confirm = BooleanField(required=True)

       class Meta:
           model = Note
           fields = ()
           instance_from_url = {"id": "pk"}
           login_required = True

       def on_valid(self, request: HttpRequest) -> HttpResponseRedirect:
           self.instance.delete()
           return HttpResponseRedirect(reverse("next:page_"))

Each form declares ``Meta.login_required`` and each lookup goes through the scope, so the two halves of the rule hold on their own.
The login decides who may call the action at all, and ``visible_to`` decides which rows that user reaches.
Here a user sees only their own notes, so seeing a note and changing it are the same right.
A project where a user may read rows they may not change adds an owner check in the ``has_object_permission`` hook, see :ref:`topics-forms-actions-guards` and :doc:`/content/howto/enforce-object-level-permissions`.

Submit the delete button on a note and the detail page redirects to the index, which no longer lists that note.
Under a second account, created with ``createsuperuser``, the address of a note of the first account answers 404.

How re-render works
~~~~~~~~~~~~~~~~~~~

A failing validation re-renders the origin page rather than producing an error page.
The re-render runs the same context functions, so the surrounding page stays consistent, and a per-request dependency cache keeps values resolved during dispatch from being computed again, see :doc:`/content/topics/dependency-injection`.
The full contract is in :doc:`/content/topics/forms/validation-rerender`.

You can confirm this by submitting the create form with an empty title.
The page re-renders, the title field shows the error, the list of notes still appears, and the URL stays at ``/``.

Checkpoint
----------

The Notes application is functionally complete.

.. code-block:: text
   :caption: notes/ layout

   notes/
     deps.py
     forms.py
     models.py
     migrations/
     templates/
       registration/
         login.html
     pages/
       layout.djx
       page.py
       template.djx
       _components/
         note_card/
           component.djx
           component.py
           component.css
           component.js
       notes/
         layout.djx
         [int:id]/
           page.py
           template.djx
           edit/
             page.py
             template.djx

Signed-in users create, view, edit, and delete their own notes.
Every page requires a signed-in user through the root ``page.py``, and every action declares the same requirement in its ``Meta``.
Every lookup of a note goes through ``visible_to(scope)``, so an id of another user's note answers 404 on a page and on an action alike.

Common pitfalls
---------------

Action fires but the page reloads with an empty form.
   Check that the handler returns an ``HttpResponseRedirect`` on success.
   A handler that returns ``None`` renders the page again from scratch.

CSRF token missing.
   ``{% form "..." %}`` injects the token automatically.
   Plain ``<form method="post">`` markup without the tag still needs ``{% csrf_token %}``.

Edit form does not show the existing data.
   The ``{% form %}`` tag builds the form for the named action, so a plain ``@context("form")`` value never reaches it.
   Declare ``Meta.instance_from_url`` on the form so the tag loads the note from the URL.

``manage.py check`` reports ``next.forms.E026``.
   The form loads its row through ``visible_to(scope)``, and the model lacks ``visible_to`` on its default manager or no application registers the ``scope`` dependency.
   Check that ``notes/models.py`` sets ``objects = NoteQuerySet.as_manager()`` and that ``notes/deps.py`` exists.

Every page redirects to the login page.
   ``page.login_required(inherit=True)`` in the root ``page.py`` requires a signed-in user everywhere under it.
   Sign in at ``/accounts/login/`` and open the page again.

A note answers 404 although it exists.
   The note belongs to another user, and ``visible_to`` hides it from the current one.
   Notes created before the migration belong to the account whose primary key was entered at the ``makemigrations`` prompt.

See :doc:`/content/faq/troubleshooting` for the full catalog of errors and fixes.

Next steps
----------

The application works end to end.
The next part shows how to test the pages and how to use the development server effectively.

.. seealso::

   :doc:`tutorial05` writes end-to-end tests with ``NextClient`` and ``SignalRecorder``.
   :doc:`/content/topics/forms/index` covers actions, formsets, and re-render mechanics in depth.
   :doc:`/content/topics/forms/validation-rerender` explains the dispatch pipeline.
   :doc:`/content/topics/access` covers page access rules, and :doc:`/content/security/overview` covers the access model behind them.
