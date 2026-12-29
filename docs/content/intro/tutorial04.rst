.. _intro-tutorial04:

Tutorial part 4: Forms and actions
==================================

This is part 4 of the Notes tutorial, and it continues from :doc:`tutorial03`.

Goal
----

This part gives every note an owner and wires create, edit, and delete flows through the form and action subsystem.
By the end each signed-in user sees and changes only their own notes, the index has a create form, each detail page has edit and delete buttons, and every submission lands in a handler that the framework dispatches automatically.
Every page and every action carries an access rule, because an action endpoint is reachable without the page that renders its form.

The part introduces these concepts, each in its own section below.

- Django's login views mount above the file router.
- A ``visible_to`` queryset method decides which notes a user sees.
- A named dependency ``scope`` hands the user of the request to any callable that asks for it.
- ``page.login_required(inherit=True)`` closes the whole page tree.
- A form class registers itself as an action that answers a POST.
- ``Meta.login_required`` closes an action that lives outside the page tree.

Prerequisites
-------------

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

Django's default ``LOGIN_URL`` is ``/accounts/login/``, so mounting the views under ``accounts/`` makes every sign-in redirect land on this login page with no other setting.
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

.. code-block:: bash
   :caption: shell

   uv run python manage.py makemigrations notes

The two seeded notes have no owner yet, so ``makemigrations`` asks for a one-off default and takes two answers.
Type ``1`` at ``Select an option`` to provide the default now, then ``1`` again at ``>>>``, the primary key of the account ``createsuperuser`` created.

.. code-block:: text
   :caption: makemigrations prompt

   It is impossible to add a non-nullable field 'owner' to note without specifying a default. This is because the database needs something to populate existing rows.
   Please select a fix:
    1) Provide a one-off default now (will be set on all existing rows with a null value for this column)
    2) Quit and manually define a default value in models.py.
   Select an option: 1
   Please enter the default value as valid Python.
   The datetime and django.utils.timezone modules are available, so it is possible to provide e.g. timezone.now as a value.
   Type 'exit' to exit this prompt
   >>> 1

Apply the migration.

.. code-block:: bash
   :caption: shell

   uv run python manage.py migrate

Register the scope
~~~~~~~~~~~~~~~~~~

A dependency is a value the framework passes into a parameter of a page, component, or form callable.
The tutorial already uses built-in ones, such as ``request`` and the ``DUrl`` segment of the detail page.
A project adds its own by registering a function under a name, and a parameter whose default is ``Depends("<name>")`` receives what that function returns.

A :term:`scope <scope dependency>` is the answer to the question whose rows a request may see.
The framework does not decide it, because one project scopes rows by user and another by tenant or team.
The project registers it once as the named dependency ``scope`` in the ``deps.py`` of an application, which the ``next`` app imports at startup.
Notes belong to users, so the scope is the user of the request.

.. code-block:: python
   :caption: notes/deps.py

   from django.http import HttpRequest

   from next.deps import current_resolver

   @current_resolver().dependency("scope")
   def scope(request: HttpRequest):
       return request.user

Every parameter with a ``Depends("scope")`` default now receives the user that ``scope`` returns.
The names ``scope`` and ``visible_to`` are a contract, and :checkcode:`next.forms.E026` reports a form that loads its row from the URL while either name is missing.
The forms below load their row through it on their own.
:ref:`topics-di-named-dependencies` covers registration, and :ref:`topics-di-dobject` states the scope contract.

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
It has no owner page, so the dispatcher refuses every POST to it with HTTP 403 until the form states its access, which ``Meta.login_required`` does.
The dispatcher enforces that guard before it builds the form, and the origin page the client names adds its own rule on top.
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
The rendered form always uses ``method="post"``, so the template does not write the method.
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
Here the origin is the edit page itself, so a save reloads the form with the stored values rather than opening the note.
A fixed ``Meta.success_url`` or an overridden ``on_valid`` sends the visitor elsewhere, and :doc:`/content/topics/forms/modelforms` states the full contract.

Create a new page at ``notes/pages/notes/[int:id]/edit/``, with quotes around the path as in :doc:`tutorial02`.

.. code-block:: bash
   :caption: shell

   mkdir -p "notes/pages/notes/[int:id]/edit"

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

.. note::

   On Windows the untyped ``notes/[id]/`` directory produces ``next:page_notes_id`` and ``next:page_notes_id_edit``, so the names in this part change the same way.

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
``_next_form_number`` holds a random number, by which the server runs the action once when the button is pressed twice, see :ref:`topics-forms-actions-repeats`.

The dispatcher resolves the origin path against the URLconf, which recovers the captured ``id`` through the URL converter.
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
A project where a user may read rows they may not change adds an owner check in the ``has_object_permission`` hook, see :ref:`topics-forms-actions-guards`.
Read :doc:`/content/security/actions` and :ref:`howto-enforce-object-level-permissions` after the tutorial, since both assume its whole model.

Submit the delete button on a note and the detail page redirects to the index, which no longer lists that note.
Create a second account with ``createsuperuser`` and sign in with it in a private window.
The private window stands in for a sign-out, because Django's logout view accepts only a POST and the tutorial renders no sign-out form.
Under the second account the address of a note of the first account answers 404.

How re-render works
~~~~~~~~~~~~~~~~~~~

A failing validation re-renders the origin page rather than producing an error page.
The re-render runs the same context functions on a GET visit of the address the form was posted from, so the surrounding page stays consistent, see :ref:`topics-forms-validation-rerender-visit`.
The full contract is in :doc:`/content/topics/forms/validation-rerender`.

Submitting the create form with an empty title confirms this.
The page re-renders, the title field shows the error, the list of notes still appears, and the URL stays at ``/``.

Checkpoint
----------

Signed-in users create, view, edit, and delete their own notes.
Every page requires a signed-in user through the root ``page.py``, and every action declares the same requirement in its ``Meta``.
Every lookup of a note goes through ``visible_to(scope)``, so an id of a note of another user answers 404 on a page and on an action alike.

.. code-block:: text
   :caption: project tree

   notes-site/
     manage.py
     config/
       settings.py
       urls.py
     notes/
       deps.py
       forms.py
       models.py
       migrations/
         0001_initial.py
         0002_note_owner.py
       templates/
         registration/
           login.html
       pages/
         layout.djx
         page.py
         template.djx
         _components/
           note_card/
             component.css
             component.djx
             component.js
             component.py
         notes/
           layout.djx
           [int:id]/
             page.py
             template.djx
             edit/
               page.py
               template.djx

The files this part created or changed read as follows, and ``makemigrations`` wrote ``0002_note_owner.py``.

.. dropdown:: config/settings.py, one added line

   .. code-block:: python
      :caption: config/settings.py, one added line

      LOGIN_REDIRECT_URL = "/"

.. dropdown:: config/urls.py

   .. code-block:: python
      :caption: config/urls.py

      from django.urls import include, path

      urlpatterns = [
          path("accounts/", include("django.contrib.auth.urls")),
          path("", include("next.urls")),
      ]

.. dropdown:: notes/deps.py

   .. code-block:: python
      :caption: notes/deps.py

      from django.http import HttpRequest

      from next.deps import current_resolver

      @current_resolver().dependency("scope")
      def scope(request: HttpRequest):
          return request.user

.. dropdown:: notes/forms.py

   .. code-block:: python
      :caption: notes/forms.py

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

.. dropdown:: notes/models.py

   .. code-block:: python
      :caption: notes/models.py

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

.. dropdown:: notes/templates/registration/login.html

   .. code-block:: jinja
      :caption: notes/templates/registration/login.html

      <form method="post">
        {% csrf_token %}
        {{ form.as_div }}
        <button type="submit">Sign in</button>
      </form>

.. dropdown:: notes/pages/page.py

   .. code-block:: python
      :caption: notes/pages/page.py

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

.. dropdown:: notes/pages/template.djx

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

.. dropdown:: notes/pages/notes/[int:id]/page.py

   .. code-block:: python
      :caption: notes/pages/notes/[int:id]/page.py

      from django.shortcuts import get_object_or_404
      from notes.models import Note

      from next import Depends, context
      from next.urls import DUrl

      @context("note")
      def fetch_note(note_id: DUrl["id", int], scope=Depends("scope")) -> Note:
          return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

.. dropdown:: notes/pages/notes/[int:id]/template.djx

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

.. dropdown:: notes/pages/notes/[int:id]/edit/page.py

   .. code-block:: python
      :caption: notes/pages/notes/[int:id]/edit/page.py

      from django.shortcuts import get_object_or_404
      from notes.models import Note

      from next import Depends, context
      from next.urls import DUrl

      @context("note")
      def fetch_note(note_id: DUrl["id", int], scope=Depends("scope")) -> Note:
          return get_object_or_404(Note.objects.visible_to(scope), pk=note_id)

.. dropdown:: notes/pages/notes/[int:id]/edit/template.djx

   .. code-block:: jinja
      :caption: notes/pages/notes/[int:id]/edit/template.djx

      <h2>Edit {{ note.title }}</h2>
      {% form "edit_note_form" %}
        <label>Title {{ form.title }}</label>
        <label>Body {{ form.body }}</label>
        <button type="submit">Save</button>
        <a href="{% url 'next:page_notes_int_id' id=note.id %}">Cancel</a>
      {% endform %}

Common pitfalls
---------------

A custom ``on_valid`` re-renders the page with an empty form.
   An overriding ``on_valid`` that returns ``None`` makes the dispatcher render the origin page again, so it returns a response such as the ``HttpResponseRedirect`` of ``DeleteNoteForm``.
   The forms that keep the default ``on_valid`` redirect back to the origin page on their own.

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
