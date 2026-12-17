.. _topics-forms-modelforms:

ModelForms
==========

On a :doc:`ModelForm <django:topics/forms/modelforms>`, ``Meta.instance_from_url`` loads the row the URL addresses, so an edit form carries no lookup of its own.
The `Before and after`_ section below shows the delta against the hand-written lookup.

next.dj supports ModelForms anywhere a plain ``Form`` works.

.. contents::
   :local:
   :depth: 2

.. _topics-forms-modelforms-row:

How a form gets its row
-----------------------

An edit form loads the row it changes through one of the mechanisms below, and the first that fits the page is the one to use.

.. list-table::
   :header-rows: 1
   :widths: 30 45 25

   * - Mechanism
     - When it fits
     - Detail
   * - ``Meta.instance_from_url``
     - The URL captures a field that finds the row, the default for an edit page.
     - `Loading an instance from the URL`_
   * - ``get_form_kwargs`` with ``DObject``
     - The route captures the primary key under the name of the ``DObject`` parameter, or the constructor needs further arguments such as a ``prefix`` or the owner of a new row.
     - `Scoping the lookup`_
   * - ``get_initial`` returning the row
     - The lookup filters on more than the URL kwargs.
     - `Custom get_initial escape hatch`_

A handler registered through ``@action(form_class=...)`` gets its row through the same hooks on that form class, see :ref:`topics-forms-actions-form-kwargs`.

Base class setup
----------------

Subclass the framework's ``ModelForm`` base class.
The class is the unit of registration.
Declaring it is enough to make it reachable by name from any template, and the action name is the ``snake_case`` of the class name.

.. code-block:: python
   :caption: notes/pages/notes/edit/[slug]/page.py, auto-registered as ``note_edit_form``

   from notes.models import Note

   from next.forms import ModelForm

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["slug", "title", "body"]
           instance_from_url = "slug"

There is no ``@action`` decorator on the class and no ``form_class`` argument anywhere.
Subclassing ``next.forms.ModelForm`` registers the form through the ``__init_subclass__`` hook the moment Python runs the ``class`` statement.
See :doc:`actions` for the full registration rules and scope derivation.

Loading an instance from the URL
--------------------------------

``Meta.instance_from_url`` tells the default ``get_initial`` how to find the model instance an edit page operates on.
It is the primary CRUD path and replaces a hand-written instance lookup otherwise duplicated across ``get_initial`` and the handler.

String form
~~~~~~~~~~~

A string names a URL kwarg that doubles as the model lookup field.

.. code-block:: python
   :caption: notes/pages/notes/edit/[slug]/page.py

   from notes.models import Note

   from next.forms import ModelForm

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["slug", "title", "body"]
           instance_from_url = "slug"

On a page whose route captures ``slug``, the default ``get_initial`` loads the ``Note`` whose ``slug`` is the captured value and binds it as the form instance.

Dict form
~~~~~~~~~

A dict maps a URL kwarg name to a different model lookup field for the case where the two names differ.

.. code-block:: python
   :caption: notes/pages/notes/edit/[int:id]/page.py

   from notes.models import Note

   from next.forms import ModelForm

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["slug", "title", "body"]
           instance_from_url = {"id": "pk"}

Here the route captures ``id`` and the form loads the ``Note`` whose ``pk`` is the captured value.
The dict key is the URL kwarg name and the value is the model field used in the lookup.

The value may also traverse a relation with the usual double-underscore lookup, so ``{"author_slug": "author__slug"}`` finds the row through its related model.
The :checkcode:`next.forms.E006` check resolves only the first segment of such a value against the model, and the literal ``"pk"`` is accepted without being checked against the model fields at all.

Lookup behaviour
~~~~~~~~~~~~~~~~

The declarative key has boundary behaviours worth stating plainly.

A missing URL kwarg yields a 404.
A page whose route captures no ``[slug]`` segment addresses no row, so ``get_initial`` raises ``Http404`` both when the form renders there and when a submission names that page as its origin.
The form never runs as a create, see `Create and edit forms`_.

A not-found object yields a 404.
When the kwarg is present but no row matches, the lookup raises ``Http404`` and the request returns the standard 404 response.

The field named by ``instance_from_url`` should be unique.
The lookup takes the first matching row the scope sees, so a field that repeats across rows loads whichever comes first.

Scoping the lookup
~~~~~~~~~~~~~~~~~~

The lookup reads through ``visible_to(scope)`` as ``DObject`` does, so it needs both halves, a ``visible_to`` on the default manager of the model and a ``scope`` dependency the project registers, see :ref:`topics-di-dobject`.
A row the scope cannot see then answers 404 exactly like a missing one, and a lookup by the primary key shares the row a ``DObject`` of the same render loaded.
An override that reaches the default through ``super()`` passes the request on, as ``super().get_initial(request, **url_kwargs)``, since the scope resolves from it and a call without it raises ``TypeError``.

Without either half the lookup never runs unscoped, the default ``get_initial`` raises ``TypeError`` and :checkcode:`next.forms.E026` reports the form at ``manage.py check``.
A lookup open to every visitor on purpose states it on the manager, with a ``visible_to(scope)`` that returns every row.

.. code-block:: python
   :caption: notes/models.py

   from django.db import models

   class PageQuerySet(models.QuerySet):
       def visible_to(self, scope):
           return self.all()


   class Page(models.Model):
       slug = models.SlugField(unique=True)

       objects = PageQuerySet.as_manager()

A form can also load the row through ``DObject`` in ``get_form_kwargs``.
``DObject`` reads the row through ``visible_to(scope)`` and answers 404 for a row the scope cannot see, see :ref:`topics-di-dobject`.
It looks the row up by primary key, so the route captures the key under the name of the parameter.

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/edit/page.py

   from django.http import HttpRequest
   from notes.models import Note

   from next.deps import DObject
   from next.forms import ModelForm

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["slug", "title", "body"]

       @classmethod
       def get_form_kwargs(cls, request: HttpRequest, note: DObject[Note]) -> dict:
           return {"instance": note}

The form declares no ``instance_from_url``, because the hook supplies the instance on the GET render and on the POST alike.
A create page captures no ``note`` kwarg, so it keeps a form of its own, see :ref:`separate create and edit forms <topics-forms-modelforms-separate>`.
``instance_from_url`` covers a lookup by another field under the same scope.
See :doc:`/content/security/di-and-untrusted-input` for the untrusted-input rules and :doc:`/content/security/overview` for object-level authorization.

Before and after
----------------

Without ``Meta.instance_from_url``, an edit form loads the article twice and maps each field by hand.

.. code-block:: python
   :caption: wiki/pages/articles/[slug]/edit/page.py, before, manual lookup duplicated across get_initial and on_valid

   from django.http import HttpRequest
   from django.shortcuts import get_object_or_404
   from wiki.models import Article

   from next.forms import CharField, Form, HiddenInput, IntegerField, redirect_back

   class ArticleEditForm(Form):
       article_id = IntegerField(widget=HiddenInput)
       slug = CharField()
       title = CharField()
       body_md = CharField(required=False)

       @classmethod
       def get_initial(cls, request: HttpRequest, slug=None):
           if slug is None:
               return {}
           article = get_object_or_404(Article, slug=slug)
           return {
               "article_id": article.pk,
               "slug": article.slug,
               "title": article.title,
               "body_md": article.body_md,
           }

       def on_valid(self, request: HttpRequest):
           article = get_object_or_404(Article, pk=self.cleaned_data["article_id"])
           article.slug = self.cleaned_data["slug"]
           article.title = self.cleaned_data["title"]
           article.body_md = self.cleaned_data.get("body_md", "")
           article.save()
           return redirect_back(request)

Every piece of that plumbing exists only to relocate the instance the page already addressed in its URL.

.. code-block:: python
   :caption: wiki/pages/articles/[slug]/edit/page.py, after, instance loading is a single declarative line

   from wiki.models import Article

   from next.forms import ModelForm

   class ArticleEditForm(ModelForm):
       class Meta:
           model = Article
           fields = ["slug", "title", "body_md"]
           instance_from_url = "slug"

The default ``get_initial`` loads the article and the default ``on_valid`` saves it.
A real ModelForm still carries whatever genuine logic the page needs, such as a custom ``on_valid``, a ``clean_slug`` validator, or widget overrides under ``Meta.widgets``.

.. _topics-forms-modelforms-separate:

Create and edit forms
---------------------

A class that declares ``instance_from_url`` is an edit form on every page.
It runs only where the URL addresses a row, and a route that captures no such kwarg answers 404 rather than turning the form into a create.
A create page therefore takes a class of its own, without the key, so ``self.save()`` inserts a new row.

.. code-block:: python
   :caption: notes/forms.py, one abstract base carries what both forms share

   from notes.models import Note

   from next.forms import ModelForm

   class NoteForm(ModelForm):
       class Meta:
           abstract = True
           model = Note
           fields = ["slug", "title", "body"]
           login_required = True

   class NoteCreateForm(NoteForm):
       class Meta(NoteForm.Meta):
           pass

   class NoteEditForm(NoteForm):
       class Meta(NoteForm.Meta):
           instance_from_url = "slug"

``NoteCreateForm`` serves ``notes/new/`` and ``NoteEditForm`` serves ``notes/edit/[slug]/``, each under its own action name.
Both heirs register, see :ref:`topics-forms-actions-abstract`.
The heirs inherit ``login_required`` from the base, since a form in ``notes/forms.py`` answers no page rule and states its access on its ``Meta``.

In a project whose scope is the user, the create form hands the owner to the new row from its own ``get_form_kwargs``.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note

   from next import Depends
   from next.forms import ModelForm

   class NoteCreateForm(ModelForm):
       class Meta:
           model = Note
           fields = ["slug", "title", "body"]
           login_required = True

       @classmethod
       def get_form_kwargs(cls, scope=Depends("scope")) -> dict:
           return {"instance": Note(owner=scope)}

``self.save()`` in the default ``on_valid`` then inserts the row with its owner already set.

Handling submissions
--------------------

The default ``on_valid`` on ``ModelForm`` calls ``self.save()``, then redirects to ``Meta.success_url`` when the class declares one and to the return page through ``redirect_back`` otherwise.
Override it only when the redirect target differs or extra logic must run after saving.

.. warning::

   An action answers to the access of its page, the ``inherit=True`` declarations of every ``page.py`` above included, and an action nothing guards lets any visitor who can POST to it reach ``on_valid`` and ``self.save()``, which :checkcode:`next.forms.W018` reports in a project that declares access, see :doc:`/content/security/actions`.
   Check the row's ownership before saving, since ``visible_to(scope)`` decides which rows a user may read, not which they may change.
   The ``has_object_permission`` hook is the first-class place for that check, since it runs after binding with ``self.instance`` set to the loaded row, see :ref:`topics-forms-actions-dynamic-guards` and the :ref:`howto-enforce-object-level-permissions` recipe.
   See :doc:`/content/security/overview` for access control and :doc:`/content/howto/require-login-on-pages` for a project-wide login requirement.

.. code-block:: python

   from django.http import HttpRequest, HttpResponseRedirect

   def on_valid(self, request: HttpRequest):
       article = self.save()
       return HttpResponseRedirect(article.url)

To attach a request-derived value before writing the row, save with ``commit=False`` first.

.. code-block:: python

   def on_valid(self, request: HttpRequest):
       note = self.save(commit=False)
       note.modified_by = request.user
       note.save()
       return redirect_back(request)

Call ``self.save_m2m()`` after ``note.save()`` when the model has many-to-many fields.

Custom get_initial escape hatch
-------------------------------

Define ``get_initial`` only when the lookup the page needs cannot be expressed by ``instance_from_url`` or ``DObject``, for example one that filters on more than the URL kwargs.

.. code-block:: python

   from django.shortcuts import get_object_or_404
   from notes.models import Note

   from next import Depends
   from next.forms import ModelForm

   class NoteEditForm(ModelForm):
       class Meta:
           model = Note
           fields = ["title", "body"]

       @classmethod
       def get_initial(cls, slug: str | None = None, scope=Depends("scope")):
           if slug is None:
               return {}
           notes = Note.objects.visible_to(scope).filter(archived=False)
           return get_object_or_404(notes, slug=slug)

The ``scope`` dependency answers the same value ``DObject`` passes to ``visible_to``, so the lookup sees only the rows the scope may see.
Declare ``get_initial`` as a ``classmethod`` with a DI-friendly signature.
The framework resolves ``request`` and captured URL parameters as keyword arguments.
Return a model instance to bind an existing row for editing, or a dict to seed an unbound form.

Validation failure
------------------

A failing validation re-renders the origin page with the bound form in scope.
For a ModelForm the user sees the values they typed plus any field errors.

The framework does not call ``save()`` when validation fails.
``on_valid`` runs only after ``self.is_valid()`` returns ``True``.
See :doc:`validation-rerender` for the re-render pipeline.

System checks
-------------

The checks below guard ``Meta.instance_from_url``, and ``uv run python manage.py check`` surfaces them before a request ever arrives.

:checkcode:`next.forms.E006` fires when ``instance_from_url`` names a field that does not exist on the model.
Correct the field name, or use the dict form to map the URL kwarg to the real model field.

:checkcode:`next.forms.E007` fires when ``instance_from_url`` is set on a class that is not a ModelForm.
The key only loads model instances, so move the declaration onto a ``next.forms.ModelForm`` subclass.

:checkcode:`next.forms.E026` fires when the model of the lookup has no ``visible_to`` on its default manager or the project registers no ``scope``.
Add the missing half, or a ``visible_to`` that returns every row for a lookup open on purpose.

See also
--------

.. seealso::

   :doc:`actions` for auto-registration, name derivation, and scope.
   :doc:`templates` for the ``{% form %}`` tag.
   :doc:`formsets` for collections of model instances.
   :doc:`/content/howto/use-modelform-for-crud` for a step-by-step recipe.
   :doc:`/content/ref/forms` for the public API.
   :doc:`Django ModelForm <django:topics/forms/modelforms>` and :func:`~django.shortcuts.get_object_or_404` for the underlying Django behaviour.
