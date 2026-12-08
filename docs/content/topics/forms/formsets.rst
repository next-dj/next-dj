.. _topics-forms-formsets:

Formsets
========

A formset bundles several forms that submit together as a unit.
Django provides ``formset_factory`` and ``modelformset_factory`` to construct them.
next.dj dispatches formset submissions through the same action pipeline that handles single forms.

.. contents::
   :local:
   :depth: 2

Overview
--------

A formset action looks like any other action but takes the entire formset as a single ``form`` parameter.
The ``form`` value in the handler is the bound formset, not an individual form.

The ``next.forms.Form`` and ``next.forms.ModelForm`` base classes apply to each row form inside the formset.
Use Django's standard :doc:`factory functions <django:topics/forms/formsets>` to build the formset class.
``next.forms`` re-exports ``formset_factory``, ``modelformset_factory``, ``inlineformset_factory``, and ``modelform_factory`` unchanged, so one import line covers the row form and its factory.

Registering a formset action
----------------------------

Pass the formset class as ``form_class``.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note

   from next.forms import ModelForm, formset_factory

   class NoteRowForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           abstract = True

   NoteFormSet = formset_factory(NoteRowForm, extra=3, can_delete=True)

Mark the row form ``abstract``.
Without the flag, ``__init_subclass__`` registers ``NoteRowForm`` as a standalone single-row save action next to the formset action.
``formset_factory`` accepts the abstract class as usual, see :ref:`Preventing registration <topics-forms-actions-abstract>`.

``formset_factory`` builds an ordinary set of row forms, where each row saves itself and the set exposes no ``save()`` of its own, which is why the handler below loops over the rows.
Reach for ``modelformset_factory`` when the set has to load an existing queryset and save it as a unit, because that factory adds the ``queryset`` argument and a ``save()`` covering every row.

.. code-block:: python
   :caption: notes/pages/notes/bulk/page.py

   from django.forms.formsets import BaseFormSet
   from django.http import HttpRequest, HttpResponseRedirect
   from notes.forms import NoteFormSet

   from next import action
   from next.forms import redirect_to_origin

   def build_bulk_formset() -> tuple[type[BaseFormSet], dict]:
       return NoteFormSet, {"initial": [{"title": "Draft"}]}

   @action("bulk_create_notes", form_class=build_bulk_formset)
   def bulk_create_notes(request: HttpRequest, form: NoteFormSet) -> HttpResponseRedirect:
       for row in form:
           if row.cleaned_data and not row.cleaned_data.get("DELETE"):
               row.save()
       return redirect_to_origin(request)

Passing a formset class directly to ``form_class`` is accepted at decoration time but fails at request time, because the dispatcher calls ``get_initial`` on a directly passed class and Django formset classes have none.
Register a factory callable that returns a ``(FormSetClass, init_kwargs)`` tuple instead.
The ``init_kwargs`` reach the formset constructor, and a non-empty dict makes the dispatcher skip the ``get_initial`` step.
An empty dict routes back into ``get_initial``, so keep ``init_kwargs`` non-empty, even when the only entry is a ``prefix`` or the neutral ``{"initial": {}}``.
See :doc:`/content/howto/use-formsets` for the recipe built on this rule.

Rendering the formset
---------------------

Use the standard ``{% form %}`` tag.
The block body iterates the formset and renders each row.

.. code-block:: jinja
   :caption: notes/pages/notes/bulk/template.djx

   {% form "bulk_create_notes" %}
     {{ form.management_form }}
     {% for row in form %}
       <fieldset>
         <legend>Row {{ forloop.counter }}</legend>
         {{ row.title }}
         {{ row.body }}
         {% if row.errors %}
           <ul class="errors">
             {% for field, errors in row.errors.items %}
               {% for error in errors %}<li>{{ field }} {{ error }}</li>{% endfor %}
             {% endfor %}
           </ul>
         {% endif %}
       </fieldset>
     {% endfor %}
     <button type="submit">Save all</button>
   {% endform %}

Always render ``{{ form.management_form }}`` inside the form.
Without it Django cannot reconstruct the formset on POST.

cleanup_extra_initial
---------------------

A formset that allows extra rows often comes with ``empty_permitted=True`` rows that have no saved instance behind them.
The framework helper drops those initial values so untouched rows pass validation without producing spurious errors.

Build the formset inside a ``@context`` callable named after the action and return a ``SimpleNamespace`` with a ``form`` attribute, the shape the ``{% form %}`` tag reads on the initial render.

.. code-block:: python
   :caption: notes/pages/notes/bulk/page.py

   from types import SimpleNamespace

   from notes.forms import NoteFormSet

   from next import context
   from next.forms import cleanup_extra_initial

   def build_formset(initial: list[dict]) -> NoteFormSet:
       formset = NoteFormSet(initial=initial)
       cleanup_extra_initial(formset)
       return formset

   @context("bulk_create_notes")
   def bulk_create_notes_form() -> SimpleNamespace:
       return SimpleNamespace(form=build_formset([{"title": "Draft"}]))

The helper is idempotent.
Call it once after constructing the formset.

Edit existing rows
------------------

Use ``modelformset_factory`` for editing several existing instances.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note

   from next.forms import ModelForm, modelformset_factory

   class NoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           abstract = True

   NoteEditFormSet = modelformset_factory(Note, form=NoteForm, extra=0, can_delete=True)

.. code-block:: python
   :caption: notes/pages/notes/edit-all/page.py

   from types import SimpleNamespace

   from django.forms.formsets import BaseFormSet
   from django.http import HttpRequest, HttpResponseRedirect
   from notes.forms import NoteEditFormSet
   from notes.models import Note

   from next import action, context
   from next.forms import redirect_to_origin

   @context("edit_all_notes")
   def edit_formset() -> SimpleNamespace:
       formset = NoteEditFormSet(queryset=Note.objects.all())
       return SimpleNamespace(form=formset)

   def build_edit_formset() -> tuple[type[BaseFormSet], dict]:
       return NoteEditFormSet, {"queryset": Note.objects.all()}

   @action("edit_all_notes", form_class=build_edit_formset)
   def edit_all_notes(request: HttpRequest, form: NoteEditFormSet) -> HttpResponseRedirect:
       form.save()
       return redirect_to_origin(request)

The ``@context("edit_all_notes")`` callable publishes a bound formset under the action-named key the ``{% form %}`` tag reads.
The handler receives the same formset for save.

Validation failure
------------------

A failing validation re-renders the origin page with the bound formset in scope.
Field errors render on each row through ``row.errors`` and non field errors render through ``form.non_form_errors``.
A failure of the whole set, such as ``max_num``, ``min_num``, or a ``clean()`` across rows, fails the submission even when every row is valid, and its messages come back under ``__all__``.
Under the partial runtime the form meta names every error by its wire name, ``form-1-title`` for a field of a row, ``form-1-__all__`` for the ``clean()`` of one row, and ``__all__`` for the set.
It skips the rows marked ``DELETE``, as Django's own validation does.

Validating an inline formset
----------------------------

A parent form that owns an inline formset attaches the formset on construction and validates it inside ``clean``.
Raising ``ValidationError`` from ``clean`` routes the failure through the standard re-render pipeline.

Pass the parent instance through ``get_form_kwargs``, because the constructor needs ``instance=`` before it can rebind the inline formset to the POST data.
The hook loads the note through ``DObject``, which reads it through ``visible_to(scope)``, see :ref:`topics-di-dobject`, and the dispatcher passes the returned kwargs to the constructor.
``NoteForm.__init__`` rebinds ``row_formset`` to ``self.data`` with ``instance=self.instance`` so the formset validates against the same POST as the parent form.
A parent form that declares ``Meta.instance_from_url`` gets the same ``instance=`` from the default ``get_initial`` without the hook, through the same ``visible_to(scope)``.
The parent form is ``abstract`` because it dispatches only through the ``update_note`` action, not as a standalone ``note_form`` action.

.. code-block:: python
   :caption: notes/forms.py

   from notes.models import Note, Row

   from next.deps import DObject
   from next.forms import ModelForm, inlineformset_factory

   RowFormSet = inlineformset_factory(Note, Row, fields=("label",), extra=1)

   class NoteForm(ModelForm):
       class Meta:
           model = Note
           fields = ("title", "body")
           abstract = True

       @classmethod
       def get_form_kwargs(cls, note: DObject[Note]) -> dict:
           return {"instance": note}

       def __init__(self, *args, **kwargs):
           super().__init__(*args, **kwargs)
           self.row_formset = RowFormSet(
               data=self.data or None,
               instance=self.instance,
               prefix="rows",
           )

       def clean(self):
           cleaned = super().clean()
           if not self.row_formset.is_valid():
               self.add_error(None, "Fix the row errors below.")
           return cleaned

.. code-block:: python
   :caption: notes/pages/notes/[int:note]/edit/page.py

   from django.http import HttpResponseRedirect
   from notes.forms import NoteForm

   from next import action

   @action("update_note", form_class=NoteForm)
   def update_note(form: NoteForm) -> HttpResponseRedirect:
       form.save()
       form.row_formset.save()
       return HttpResponseRedirect("/")

The parent page re-renders with both the parent and the row errors in scope on validation failure.

Common patterns
---------------

Add form button
~~~~~~~~~~~~~~~

Pair the formset with client side JS that clones the empty extra row.
The framework processes whatever the management form reports.

Saving only some rows
~~~~~~~~~~~~~~~~~~~~~

The handler runs only when every row validates, so a set with one invalid row re-renders whole and saves nothing.
Skip a blank extra row by its empty ``cleaned_data`` and a deleted row by its ``DELETE`` flag, as ``bulk_create_notes`` above does.

See also
--------

.. seealso::

   :doc:`modelforms` for single instance edit pages.
   :doc:`validation-rerender` for the re-render pipeline.
   :doc:`/content/howto/use-formsets` for a recipe.
   :doc:`/content/ref/forms` for the public API.
   :doc:`Django formsets <django:topics/forms/formsets>` for ``formset_factory``, ``modelformset_factory``, and ``inlineformset_factory``.
