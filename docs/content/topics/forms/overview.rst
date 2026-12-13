.. _topics-forms-overview:

Forms overview
==============

A Django form usually costs a URL entry, a view, a ``{% csrf_token %}`` tag, and a redirect-on-success per action before it accepts a single POST.
Declaring a subclass of ``next.forms.Form`` or ``next.forms.ModelForm`` is enough to make that form reachable by name from every template its scope covers, with a POST endpoint, CSRF, and re-render-on-failure already attached.
A form declared outside every page tree answers 403 to every POST until it states who may post, see :ref:`security-actions-outside-tree`.

.. contents::
   :local:
   :depth: 2

Auto-registration
-----------------

Subclass ``next.forms.Form`` for a plain form and ``next.forms.ModelForm`` for a form backed by a model.
The class registers itself through the ``__init_subclass__`` hook the moment Python executes the ``class`` statement.
``next.forms.BaseForm`` and ``next.forms.BaseModelForm`` carry the same hooks without the declarative field metaclass, the role Django's own ``BaseForm`` plays, so they serve authors of a form base of their own rather than application code.

The framework derives the action name from the class name by converting ``CamelCase`` to ``snake_case``.
``CreateNoteForm`` becomes ``create_note_form``, ``ContactForm`` becomes ``contact_form``.

.. code-block:: python
   :caption: notes/forms.py, auto-registered as ``create_note_form``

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

This is the form of :doc:`/content/intro/tutorial04`.
A form in an app's ``forms.py`` sits outside every page tree, so it states who may post through ``Meta.login_required``, ``Meta.permission_required``, or ``Meta.public = True``.
Without one of them the dispatcher refuses every POST to it with a 403, and ``manage.py check`` reports it as :checkcode:`next.forms.W019`.

A form written in a ``page.py`` belongs to that page instead.
Its action answers to the access rule of the page, so it needs no ``Meta`` guard of its own, and its name is local to the page, see `Scope`_.

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/edit/page.py, auto-registered as ``note_edit_form``

   from typing import Any

   from notes.models import Note

   from next import page
   from next.deps import DObject
   from next.forms import ModelForm

   page.login_required()

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       @classmethod
       def get_form_kwargs(cls, note: DObject[Note]) -> dict[str, Any]:
           return {"instance": note}

``DObject[Note]`` loads the row the ``[int:note]`` segment of the URL names, through ``visible_to(scope)`` of the model manager, and a row the scope cannot see answers 404, see :ref:`topics-di-dobject`.
:doc:`actions` is the canonical reference for name derivation, the owning file, and scope.

.. _topics-forms-overview-renderer:

The form renderer
-----------------

``Form`` and ``ModelForm`` render through Django's ``FORM_RENDERER`` setting like any Django form, see :doc:`django:ref/forms/renderers`.
With Django's default renderer a bare ``{{ form }}`` renders the ``div`` form template, and form and widget templates come from Django and from the ``templates/`` directory of each installed app.
Overrides in ``TEMPLATES["DIRS"]`` apply when ``FORM_RENDERER`` points at ``django.forms.renderers.TemplatesSetting``.

Why a stable URL
----------------

The framework hashes the action's scope key and name into a single POST endpoint at ``/_next/form/<uid>/``.
The URL is derived deterministically from the class, so a form needs no URL wiring and no per-page route.
The same form can be embedded on any page that renders its tag and every copy submits to the same endpoint.

Scope
-----

A form declared in ``page.py`` or ``component.py`` is page-scoped and keyed to its file, so two pages may each declare a ``NoteEditForm`` without collision.
A form declared in any other file is shared, carries a project-wide name, and is reachable from any template once it states its access, see :checkcode:`next.forms.W019`.
Set ``Meta.scope`` to ``"page"`` or ``"shared"`` to pin the scope regardless of file name.
See :doc:`actions` for the anchor-file rule, the ``Meta.scope`` override, the :checkcode:`next.forms.E005` check, and the table of which rules guard an action in each place.

Autodiscover
------------

At startup the ``next`` application imports the ``forms`` submodule of every installed app outside Django and next.dj, so shared forms declared in ``app/forms.py`` register before the first request arrives.
The ``deps`` modules of all apps load first, so a form finds every provider and named dependency in place.
Set ``NEXT_FRAMEWORK["FORM_AUTODISCOVER"] = False`` to disable the automatic import and import the ``forms`` modules from ``AppConfig.ready`` instead.
``next.forms.autodiscover_forms()`` runs the same sweep on a manual call, and the key turns it off as well.

Handling submissions
--------------------

Override ``on_valid`` to run code after the form passes validation, ``on_invalid`` to answer a submission that fails it, and declare ``get_initial`` as a classmethod to prepopulate the form before its first render.
Declare ``get_form_kwargs`` as a classmethod when the constructor needs further arguments, such as an ``instance`` the scope may see.
The framework calls these hooks through the dependency injector, so each may declare any parameter the injector resolves.
The default ``on_valid`` saves first on a ``ModelForm``, then follows ``Meta.success_url`` when it is declared and the origin page otherwise, with ``Meta.success_message`` queued as a flash message.
See :doc:`actions` for the default behaviour, the return contract, and the full signature rules of these hooks.

.. _topics-forms-overview-cbv-map:

Coming from Django class-based views
------------------------------------

A ``FormView`` splits its behaviour across overridden methods and mixins.
next.dj keeps the same set of decisions and moves them onto the form class itself, either as a ``Meta`` key or as a method the dependency injector calls.

.. list-table::
   :header-rows: 1
   :widths: 30 40 30

   * - Django class-based view
     - next.dj
     - Detail
   * - ``form_valid(form)``
     - ``on_valid``, a method on the form class
     - :doc:`actions`
   * - ``form_invalid(form)``
     - Nothing to write, the dispatcher re-renders the origin page with the bound form and its errors, and ``on_invalid`` on the form class answers instead when it returns a value
     - :doc:`validation-rerender`
   * - ``success_url``
     - ``Meta.success_url``, which the default ``on_valid`` follows
     - :ref:`topics-forms-actions-success`
   * - :class:`~django.contrib.messages.views.SuccessMessageMixin` with ``success_message``
     - ``Meta.success_message``, interpolated over ``cleaned_data``
     - :ref:`topics-forms-actions-success`
   * - :class:`~django.contrib.auth.mixins.LoginRequiredMixin`
     - ``Meta.login_required = True``
     - :ref:`topics-forms-actions-guards`
   * - :class:`~django.contrib.auth.mixins.PermissionRequiredMixin` with ``permission_required``
     - ``Meta.permission_required``, a string or an iterable of strings
     - :ref:`topics-forms-actions-guards`
   * - :class:`~django.contrib.auth.mixins.UserPassesTestMixin` with ``test_func``
     - ``check_permissions``, a dependency-injected classmethod evaluated per request
     - :ref:`topics-forms-actions-dynamic-guards`
   * - ``get_form_kwargs``
     - ``get_form_kwargs``, a dependency-injected classmethod returning the constructor kwargs
     - :ref:`topics-forms-actions-form-kwargs`
   * - ``get_initial``
     - ``get_initial``, a dependency-injected classmethod, which on a ``ModelForm`` may also return a model instance that binds as ``instance``, unlike Django's dict-only ``initial``
     - :ref:`topics-forms-modelforms-row`
   * - ``get_object()`` of :class:`~django.views.generic.detail.SingleObjectMixin`
     - ``Meta.instance_from_url``, which loads the row through ``Model._default_manager.visible_to(scope)`` and answers 404 for a row the scope cannot see
     - :doc:`modelforms`

A few differences are worth stating rather than inferring.
The ``Meta`` guard keys are static and freeze at import time, while ``check_permissions`` and its object-level sibling ``has_object_permission`` run per request and may read the database.
A ``permission_required`` name registered in a ``permissions.py`` is checked on the bound row rather than at import time, see :ref:`topics-permissions`.
The guards also protect the POST endpoint rather than the page, so rendering a guarded form on a public page is allowed and hiding it in the template is the author's job.

.. _topics-forms-overview-compared:

Compared with a Django FormView
-------------------------------

A contact form open to every visitor and shown on two pages lists what each side asks the developer to write.

.. list-table::
   :header-rows: 1
   :widths: 20 40 40

   * - Piece
     - Django ``FormView``
     - next.dj
   * - The form
     - A ``forms.Form`` subclass.
     - A ``next.forms.Form`` subclass with ``Meta.public = True``.
   * - The view
     - A ``FormView`` subclass with ``form_class``, ``template_name``, and ``success_url``.
     - None, the form class is the endpoint.
   * - The URL
     - A ``path()`` entry in ``urls.py``.
     - None, the action answers at ``/_next/form/<uid>/``.
   * - The markup
     - A ``<form>`` element with its ``action``, its ``method``, and ``{% csrf_token %}``.
     - A ``{% form "contact_form" %}`` block.
   * - The second page
     - A context entry in the view of that page, and a failed POST re-renders the template of the ``FormView`` rather than that page.
     - The same ``{% form %}`` block, and a failed POST re-renders the page it came from.
   * - A login
     - ``LoginRequiredMixin`` on the view.
     - ``Meta.login_required = True``, or nothing for a form in the ``page.py`` of a page that requires a login.

A view that answers something other than a page, such as JSON for another client, stays a Django view beside the file router, see :ref:`topics-pages-plain-django-views`.

Shared dependency cache
-----------------------

``get_initial``, ``get_form_kwargs``, the handler, and the re-render share one per-request dependency cache.
An expensive provider such as a tenant lookup or a permission check runs once per request, even when validation fails and the page re-renders.
See :doc:`validation-rerender` for the cache mechanics and the access path.

Form-less actions
-----------------

Use ``@action`` to register a plain function when no form fields are needed, such as a logout button or a delete confirmation.
The name is optional, and a bare ``@action`` registers the function under its own name.
The template tag works the same way, but ``form`` is ``None`` inside the block because there is no form class.
See :doc:`actions` for the decorator arguments, the handler signature, and the return contract.

Template usage
--------------

The ``{% form "name" %}`` block tag renders the ``<form>`` element, injects the CSRF token, and publishes ``form`` inside the block body.

.. code-block:: jinja
   :caption: notes/pages/notes/[int:note]/edit/template.djx

   {% form "note_edit_form" %}
     {{ form.title }}
     {{ form.body }}
     <button type="submit">Save</button>
   {% endform %}

See :doc:`templates` for the full tag reference.

See also
--------

.. seealso::

   :doc:`actions` for auto-registration details, name derivation, and system checks.
   :doc:`templates` for the ``{% form %}`` tag.
   :doc:`validation-rerender` for the re-render pipeline.
   :doc:`backends` for swapping the dispatch backend.
