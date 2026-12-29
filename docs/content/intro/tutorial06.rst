.. _intro-tutorial06:

Tutorial part 6: Live updates with partial rendering
====================================================

This is part 6 of the Notes tutorial, and it continues from :doc:`tutorial05`.

Goal
----

This part makes the Notes index update in place.
The list of notes becomes a zone, a search box filters it as the visitor types with no handler at all, and creating a note refreshes the list without a full reload.
Every behaviour falls back to the page cycle from :doc:`tutorial04` when JavaScript is off, so the same code serves both paths.

Prerequisites
-------------

The Notes application creates, edits, and deletes the notes of a signed-in user through registered actions.

The layout from :doc:`tutorial03` already pulls ``{% collect_scripts %}`` into the bottom of ``<body>``, and the asset pipeline injects the client runtime through that tag.
There is nothing new to install.

Partial rendering layers on top of the ``POST``, redirect, ``GET`` flow the framework already serves, covered in depth in :doc:`/content/topics/partial-rendering/index`.

Walkthrough
-----------

Wrap the note list in a zone
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A ``{% zone %}`` block marks a :term:`zone`, a slice of a template the server can re-render on its own.
The page renders the same without a zone, and the name lets a response carry only that slice.

Wrap the list in ``notes/pages/template.djx`` and give each row a stable key.

.. code-block:: jinja
   :caption: notes/pages/template.djx, the list zone

   {% zone "note-list" tag="ul" %}
     {% for note in notes %}
       <li data-next-key="{{ note.id }}">{% component "note_card" %}</li>
     {% endfor %}
   {% endzone %}

The ``tag="ul"`` argument makes the zone the ``<ul>`` element itself, see :ref:`topics-partial-rendering-zones`.
Each ``data-next-key`` keeps a row stable when the list re-renders, so the :term:`morph` reuses the node a row already owns instead of rebuilding it.

Reload ``/`` and confirm the list looks unchanged.
The zone is invisible until something targets it.

Filter the list while typing
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Add a search box above the list.
It is a plain ``GET`` form that names the zone it updates.

.. code-block:: jinja
   :caption: notes/pages/template.djx, the search box above the list

   <form method="get" action="{% url 'next:page_' %}"
         data-next-target="note-list"
         data-next-trigger="input" data-next-debounce="300">
     <input type="search" name="q" value="{{ query }}" placeholder="Filter notes">
   </form>

``data-next-target`` names the zone to update.
``data-next-trigger="input"`` auto-submits the form as the visitor types.
``data-next-debounce="300"`` waits 300 ms after the last keystroke before sending one request.
The action of the form is the page the form is on, so Enter in the field sends that request at once, see :ref:`topics-partial-rendering-filter`.

The page reads the query and filters the list.
Update ``notes/pages/page.py`` so the ``notes`` context honours ``q``, and publish the current query for the input value.

.. code-block:: python
   :caption: notes/pages/page.py

   from django.http import HttpRequest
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

   @context("query")
   def query(request: HttpRequest) -> str:
       return request.GET.get("q", "").strip()

   @context("notes")
   def recent_notes(request: HttpRequest, scope=Depends("scope")) -> list[Note]:
       q = request.GET.get("q", "").strip()
       qs = Note.objects.visible_to(scope)
       if q:
           qs = qs.filter(title__icontains=q)
       return list(qs)

Both callables read ``request.GET`` the same way, so the zone fetch and the full page agree on the filter.
The filter narrows the notes of the scope, so a search never reaches a note of another user, and the login rule of :doc:`tutorial04` binds the zone request as it binds the page.
The ``query`` context only feeds the input value, and the ``notes`` context drives the list.
The ``DQuery`` marker reads the same parameter declaratively, see :doc:`/content/topics/context`.
The zone ``GET`` runs the context callables the ``note-list`` zone reads and leaves out the ones it does not need, see :ref:`topics-context-zone-render`.

There is no handler and no JavaScript.
Typing ``gro`` debounces, then sends one zone ``GET``.
The server re-renders only the ``note-list`` zone and answers with a single morph operation.

.. dropdown:: What travels on the wire

   .. code-block:: http
      :caption: request

      GET /?q=gro HTTP/1.1
      X-Next-Request: 1
      X-Next-Zone: note-list

   .. code-block:: json
      :caption: response body

      {
        "version": "0",
        "ops": [
          {"op": "morph", "target": {"zone": "note-list"},
           "html": "<ul data-next-zone=\"note-list\">…matching notes…</ul>"}
        ],
        "assets": [
          {"kind": "css", "url": "/static/next/components/notes/pages/note_card.css", "load": "link"},
          {"kind": "js", "url": "/static/next/components/notes/pages/note_card.js", "load": "script"}
        ],
        "form": null
      }

   The ``version`` field is the asset version the client compares against its own, ``"0"`` in this project, and :doc:`/content/ref/settings` names what changes it.
   The envelope also ships the co-located assets of the zone body, here the ``note_card`` styles and script.
   A page that publishes values to ``window.Next.context`` gets a ``context`` op alongside the morph, see :doc:`/content/topics/assets/js-context`.

   :doc:`/content/topics/partial-rendering/how-it-works` walks through the whole protocol.

The runtime syncs the address bar with ``history.replaceState``, so ``/?q=gro`` stays shareable.
A new keystroke aborts an in-flight request, and a stale response that arrives after a fresher one is discarded.

Without the runtime the same form is a plain ``GET`` that reloads the whole page with the filtered list.

Create a note in place
~~~~~~~~~~~~~~~~~~~~~~

The create form from :doc:`tutorial04` already posts through a registered action.
Teach its handler to answer a :term:`partial request` with a patch instead of a redirect.
``CreateNoteForm`` gains an ``on_valid``, the module gains the ``HttpResponse`` and ``next.partial`` imports that branch needs, and ``EditNoteForm`` and ``DeleteNoteForm`` are unchanged from :doc:`tutorial04`.

.. code-block:: python
   :caption: notes/forms.py, complete file

   from django.http import HttpRequest, HttpResponseRedirect
   from django.urls import reverse
   from notes.models import Note

   from next import Depends
   from next.forms import ActionAnswer, BooleanField, ModelForm
   from next.partial import Patches, is_partial_request

   class CreateNoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           login_required = True

       @classmethod
       def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
           return {"instance": Note(owner=scope)}

       def on_valid(self, request: HttpRequest) -> ActionAnswer:
           if is_partial_request(request):
               self.save()
               return Patches(request).morph(zone="note-list").response()
           return super().on_valid(request)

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

``is_partial_request`` is ``True`` only when the runtime made the submission.
On that path the handler saves the note and returns a morph of the ``note-list`` zone, which re-renders the list from the ``notes`` context with the new note included.
The zone renders on a GET visit of the address the form was posted from, so a filtered list keeps its filter.
On the no-JavaScript path ``super().on_valid`` keeps the inherited behaviour.
It saves and answers with a 302 ``HttpResponseRedirect`` to the origin, and the reload shows the new note.
``ActionAnswer`` is the return type of ``on_valid``, everything the framework turns into an answer.

.. note::

   ``Patches(...).response()`` alone also answers a plain submission, with a 303 to the origin, and the explicit branch keeps the inherited ``Meta.success_url`` handling and the 302 that :doc:`tutorial05` asserts.

The ``{% form "create_note_form" %}`` block in ``notes/pages/template.djx`` does not change at all, and the checkpoint below prints the template it sits in.

The form carries no ``zone=`` argument, so a validation failure still re-renders the form in place with its errors, the default re-render from :doc:`tutorial04`.
The handler drives the list update explicitly, only on success and only for a partial request.
The create form is outside the zone, so the morph leaves it untouched and the submitted title stays in the input.
When the form should be cleared, wrap it in a zone of its own and add ``.morph(zone="note-create")`` after the list morph, since a zone morph re-renders the form unbound, see :doc:`/content/topics/partial-rendering/zones`.

Submit a note with a title and watch it appear at the top of the list with no reload.
Submit with an empty title and the form re-renders its error in place, the list untouched.

Test the zone
~~~~~~~~~~~~~

Both partial paths are reachable from the test client of :doc:`tutorial05`.
``get_zones`` sends the zone ``GET`` the search box makes, and ``post_action`` sends the partial submission the create form makes.

.. code-block:: python
   :caption: tests/test_notes_partial.py

   from notes.models import Note

   from next.testing.client import envelope_of

   def test_zone_get_returns_one_morph(next_client, admin_user) -> None:
       Note.objects.create(title="Groceries", body="milk", owner=admin_user)
       next_client.force_login(admin_user)
       response = next_client.get_zones("/?q=gro", "note-list")
       envelope = envelope_of(response)
       assert envelope.op_verbs() == ["morph"]
       assert "Groceries" in envelope.html_for_zone("note-list")

   def test_partial_create_patches_the_list(next_client, admin_user) -> None:
       next_client.force_login(admin_user)
       response = next_client.post_action(
           "create_note_form",
           {"title": "From test", "body": "body"},
           origin="/",
           partial=True,
       )
       envelope = envelope_of(response)
       assert envelope.zone_targets() == ["note-list"]
       assert Note.objects.filter(title="From test").exists()

   def test_partial_create_keeps_the_filter(next_client, admin_user) -> None:
       Note.objects.create(title="Groceries", body="milk", owner=admin_user)
       Note.objects.create(title="Taxes", body="april", owner=admin_user)
       next_client.force_login(admin_user)
       response = next_client.post_action(
           "create_note_form",
           {"title": "From test", "body": "body"},
           origin="/?q=gro",
           partial=True,
       )
       html = envelope_of(response).html_for_zone("note-list")
       assert "Groceries" in html
       assert "Taxes" not in html

``envelope_of`` refuses a response that is not a patch envelope, so a test that loses the partial switch fails on the decode rather than on a weaker assertion.
Drop ``partial`` from the second call and the same submission takes the ``super().on_valid`` branch, which answers with a 302 to the origin, the status :doc:`tutorial05` asserts for the same form.

Checkpoint
----------

The Notes index is live.
Filtering re-renders one zone as the visitor types, creating a note refreshes the list in place, and both paths still work with JavaScript off.
A directory the tree shows without its files keeps them as an earlier part left them.

.. code-block:: text
   :caption: project tree

   notes-site/
     manage.py
     pytest.ini
     config/
       settings.py
       urls.py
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
         about/
         notes/
     tests/
       test_notes_actions.py
       test_notes_e2e.py
       test_notes_partial.py
       test_notes_signals.py

The files this part created or changed read as follows.

.. dropdown:: notes/forms.py

   .. code-block:: python
      :caption: notes/forms.py

      from django.http import HttpRequest, HttpResponseRedirect
      from django.urls import reverse
      from notes.models import Note

      from next import Depends
      from next.forms import ActionAnswer, BooleanField, ModelForm
      from next.partial import Patches, is_partial_request

      class CreateNoteForm(ModelForm):
          class Meta:
              model = Note
              fields = ("title", "body")
              login_required = True

          @classmethod
          def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
              return {"instance": Note(owner=scope)}

          def on_valid(self, request: HttpRequest) -> ActionAnswer:
              if is_partial_request(request):
                  self.save()
                  return Patches(request).morph(zone="note-list").response()
              return super().on_valid(request)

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

.. dropdown:: notes/pages/page.py

   .. code-block:: python
      :caption: notes/pages/page.py

      from django.http import HttpRequest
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

      @context("query")
      def query(request: HttpRequest) -> str:
          return request.GET.get("q", "").strip()

      @context("notes")
      def recent_notes(request: HttpRequest, scope=Depends("scope")) -> list[Note]:
          q = request.GET.get("q", "").strip()
          qs = Note.objects.visible_to(scope)
          if q:
              qs = qs.filter(title__icontains=q)
          return list(qs)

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

      <form method="get" action="{% url 'next:page_' %}"
            data-next-target="note-list"
            data-next-trigger="input" data-next-debounce="300">
        <input type="search" name="q" value="{{ query }}" placeholder="Filter notes">
      </form>

      {% zone "note-list" tag="ul" %}
        {% for note in notes %}
          <li data-next-key="{{ note.id }}">{% component "note_card" %}</li>
        {% endfor %}
      {% endzone %}

.. dropdown:: tests/test_notes_partial.py

   .. code-block:: python
      :caption: tests/test_notes_partial.py

      from notes.models import Note

      from next.testing.client import envelope_of

      def test_zone_get_returns_one_morph(next_client, admin_user) -> None:
          Note.objects.create(title="Groceries", body="milk", owner=admin_user)
          next_client.force_login(admin_user)
          response = next_client.get_zones("/?q=gro", "note-list")
          envelope = envelope_of(response)
          assert envelope.op_verbs() == ["morph"]
          assert "Groceries" in envelope.html_for_zone("note-list")

      def test_partial_create_patches_the_list(next_client, admin_user) -> None:
          next_client.force_login(admin_user)
          response = next_client.post_action(
              "create_note_form",
              {"title": "From test", "body": "body"},
              origin="/",
              partial=True,
          )
          envelope = envelope_of(response)
          assert envelope.zone_targets() == ["note-list"]
          assert Note.objects.filter(title="From test").exists()

      def test_partial_create_keeps_the_filter(next_client, admin_user) -> None:
          Note.objects.create(title="Groceries", body="milk", owner=admin_user)
          Note.objects.create(title="Taxes", body="april", owner=admin_user)
          next_client.force_login(admin_user)
          response = next_client.post_action(
              "create_note_form",
              {"title": "From test", "body": "body"},
              origin="/?q=gro",
              partial=True,
          )
          html = envelope_of(response).html_for_zone("note-list")
          assert "Groceries" in html
          assert "Taxes" not in html

Common pitfalls
---------------

The filter reloads the whole page instead of swapping the list.
   Check that ``data-next-target`` names the same string as the ``{% zone %}`` tag, and that ``{% collect_scripts %}`` sits at the bottom of the layout ``<body>`` so the runtime loads.

Creating a note redirects instead of updating in place.
   The handler only returns a patch inside the ``is_partial_request`` branch.
   A submission from a page without the runtime takes the ``super().on_valid`` redirect by design.

The new note appears twice for a moment.
   Confirm each ``<li>`` carries ``data-next-key="{{ note.id }}"``.
   The key lets the morph match a row to the node it already owns instead of duplicating it.

See :doc:`/content/faq/troubleshooting` for the full catalog of errors and fixes.

Next steps
----------

The Notes application is live.
The last part adds a slow block that shows a loading UI and contains its own failure.

.. seealso::

   :doc:`tutorial07` adds a block that loads after the shell, with a loading UI and an error UI.
   :doc:`whatsnext` lists where to go next, by topic.
   :doc:`why` sets the same index beside Django with htmx and beside an API with a client framework.
   :doc:`/content/topics/partial-rendering/index` covers zones, patches, modals, components that load later, and the SSE bridge.
   :doc:`/content/topics/partial-rendering/scenarios` walks partial-rendering tasks from markup to handler.
