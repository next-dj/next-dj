.. _howto-replace-a-react-screen-with-pages-and-zones:

Replace a React screen with pages and zones
===========================================

Problem
-------

A Django project serves a React or Vue client that reads its data from Django REST framework endpoints.
One screen of that client, a filtered task list with a create form, should move back to Django without a rewrite of the whole client, and with a way back if it does not work out.

Solution
--------

Build the screen as a page whose list sits in a ``{% zone %}``, with a form action that re-renders that zone after a create.
Point the link of the client at the new page, and delete the API endpoint and the client component once nothing calls them.
Pointing the link back is the rollback.

Walkthrough
-----------

The walkthrough assumes the edits of :ref:`intro-install-project` are in place, as :doc:`adopt-in-an-existing-project` applies them to a running project.
The client renders the task screen at ``/app/tasks`` from a component that calls ``GET /api/tasks/`` and ``POST /api/tasks/``.

.. code-block:: python
   :caption: config/urls.py, before the move

   from django.urls import include, path, re_path
   from tasks import api, views

   urlpatterns = [
       path("api/tasks/", api.TaskListCreate.as_view()),
       re_path(r"^app/", views.client_shell),
       path("", include("next.urls")),
   ]

Scope the rows
~~~~~~~~~~~~~~

The API view filtered the rows in its ``get_queryset``, and the page reads them through ``visible_to(scope)`` instead.
Move that filter onto the model and register the ``scope`` dependency once, as :ref:`intro-tutorial04` does for notes.

.. code-block:: python
   :caption: tasks/models.py, the queryset

   from django.db import models

   class TaskQuerySet(models.QuerySet):
       def visible_to(self, scope):
           if not scope.is_authenticated:
               return self.none()
           return self.filter(owner=scope)

The ``Task`` model sets ``objects = TaskQuerySet.as_manager()``, and :ref:`topics-di-named-dependencies` covers the registration of ``scope``.

Build the page
~~~~~~~~~~~~~~

The serializer and the list endpoint become one context function.
The permission classes of the API view become the access rule of the page, which also binds its zone and the actions posted from it.

.. code-block:: python
   :caption: tasks/pages/tasks/page.py

   from tasks.models import Task

   from next import Depends, context, page
   from next.urls import DQuery

   page.login_required()

   @context("query")
   def query(q: DQuery[str] = "") -> str:
       return q.strip()

   @context("tasks")
   def task_list(q: DQuery[str] = "", scope=Depends("scope")) -> list[Task]:
       rows = Task.objects.visible_to(scope)
       if q.strip():
           rows = rows.filter(title__icontains=q.strip())
       return list(rows)

The client component, its loading state, and its store become one template.
The filter form targets the zone, so typing and Enter re-render the list alone, and with JavaScript off the same form loads the filtered page.

.. code-block:: jinja
   :caption: tasks/pages/tasks/template.djx

   {% form "create_task_form" %}
     {{ form.title }}
     <button type="submit">Add</button>
   {% endform %}

   <form method="get" data-next-target="task-list" data-next-trigger="input" data-next-debounce="300">
     <input type="search" name="q" value="{{ query }}">
   </form>

   {% zone "task-list" tag="ul" %}
     {% for task in tasks %}
       <li data-next-key="{{ task.id }}">{{ task.title }}</li>
     {% endfor %}
   {% endzone %}

The page renders inside a layout that carries ``{% collect_styles %}`` and ``{% collect_scripts %}``, which load the client runtime the zone needs, see :doc:`/content/intro/tutorial03`.

Replace the create endpoint
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The ``POST`` of the API view becomes a form action.
Its ``on_valid`` answers a partial request with a morph of the zone and a plain request with the default redirect.

.. code-block:: python
   :caption: tasks/forms.py

   from django.http import HttpRequest, HttpResponse
   from tasks.models import Task

   from next import Depends
   from next.forms import ModelForm
   from next.partial import Patches, is_partial_request

   class CreateTaskForm(ModelForm):
       class Meta:
           model = Task
           fields = ("title",)
           login_required = True

       @classmethod
       def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
           return {"instance": Task(owner=scope)}

       def on_valid(self, request: HttpRequest) -> HttpResponse:
           if is_partial_request(request):
               self.save()
               return Patches(request).morph(zone="task-list").response()
           return super().on_valid(request)

A failed validation re-renders the page with the errors in the form, which replaces the code of the client that mapped serializer errors onto its fields, see :doc:`/content/topics/forms/validation-rerender`.
The form lives outside the page tree, so ``Meta.login_required`` states its access, see :ref:`topics-forms-actions-guards`.

Switch the screen over
~~~~~~~~~~~~~~~~~~~~~~

Change the link of the client menu from its client route to ``/tasks/`` as an ordinary anchor.
The page loads as a document, and from there the client router of next.dj handles every link to another page.
Remove the task route from the router of the client so no other screen reaches the old component.

Once the page has served a full release cycle and the logs show no request to ``/api/tasks/``, delete the ``path("api/tasks/", ...)`` entry, the API view, its serializer, and the client component.
The next build of the client drops the component from the bundle.

Roll back
~~~~~~~~~

Point the menu link back at the client route, and restore the route in the router of the client.
Keep the API endpoint and the component until the page has served a full release cycle, since the rollback needs both.
The page tree can stay in place while it is fixed, because nothing links to it.

Verification
------------

- ``uv run python manage.py check`` reports no issue.
- ``uv run python manage.py routes`` lists ``/tasks/``.
- ``uv run python manage.py permissions`` shows the page and ``create_task_form`` behind a login, as the permission classes of the API view required.
- Typing in the filter field sends a zone request, and the response carries the list alone.
- With JavaScript off, the filter form and the create form still complete a full page cycle.

See also
--------

.. seealso::

   :ref:`intro-why-api-and-client` for the pieces of work this move removes.
   :doc:`adopt-in-an-existing-project` for moving plain Django views section by section.
   :doc:`/content/topics/partial-rendering/index` for zones and the targets that re-render them.
   :doc:`/content/topics/partial-rendering/framework-islands` for a widget whose state stays in the browser.
