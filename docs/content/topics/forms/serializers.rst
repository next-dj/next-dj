.. _topics-forms-serializers:

Frozen form specs
=================

The forms subsystem ships frozen dataclass specs that describe a form, a formset, or a single field as plain immutable data.
This module (``next.forms.serializers``) is unrelated to JSON serializers for :doc:`the browser context object </content/topics/assets/js-context>`.
Those live under ``next.assets``.

Each descriptor is a frozen dataclass, so it is immutable once built.
Its ``__eq__`` compares the Django-bound members ``FieldSpec.bound`` and ``FormsetSpec.management_form`` by identity, so compare specs on their plain-data attributes as `Snapshot diffing`_ shows.

.. contents::
   :local:
   :depth: 2

Overview
--------

The module ``next.forms.serializers`` exposes the frozen specs below, the ``FieldKind`` literal that classifies a widget, and the builders under `Building a spec`_.

FieldSpec.
   Render-time descriptor for one ``BoundField``.
   Includes the field kind, the input type, the current value, the tuple of selected values of a choice widget, and an ``is_extra`` flag.
   The ``bound`` attribute is the underlying Django ``BoundField`` and is Django-only.

FormsetRowSpec.
   One row inside a formset spec.
   Includes the row fields, the hidden HTML, the delete field, the row errors, and an ``is_extra`` flag.
   ``hidden_html`` joins the hidden inputs of the row into one HTML string, which a Django template renders with ``|safe``.

FormsetSpec.
   Template-friendly view of a Django formset.
   Includes the prefix, the model verbose name plural, the management form, every row, the non form errors, and a ``can_delete`` flag.
   The ``management_form`` attribute is a Django form and is Django-only.

FormSectionSpec.
   One labelled section in a ``FormSpec``, matching a Django admin fieldset.
   Includes the section label, a description string (empty when none was supplied), and the tuple of ``FieldSpec`` it groups.

FormSpec.
   Top-level descriptor for rendering a form with optional sections.
   Includes a tuple of ``FormSectionSpec`` plus non field errors.

Use these specs to inspect a form structure from Python or to render in a custom template engine.
A spec describes a form rather than replacing it, so the handler keeps working with the bound Django form and only the rendering layer reads the spec.

Building a spec
---------------

The module provides constructor helpers.

.. code-block:: python
   :caption: building specs

   from next.forms import field_spec, form_spec, formset_spec

   spec_one_field = field_spec(form["title"])
   spec_one_formset = formset_spec(my_formset)
   spec_one_form = form_spec(form, [
       ("Basic info", {"fields": ["title", "body"]}),
       ("Meta", {"fields": ["tags", "is_public"], "description": "Optional"}),
   ])

Without the second argument ``form_spec`` returns one unlabelled section holding every field of the form.

The second argument of ``form_spec`` is a Django admin style ``fieldsets`` sequence of ``(label, options)`` pairs.
Each ``options`` mapping carries a ``fields`` list and an optional ``description``.
A field the fieldsets never name is omitted from the resulting ``FormSpec`` entirely, matching the Django admin contract, so a fieldsets list names every field it renders.
Fieldsets that name no field at all are the exception.
Each still yields its own empty section, and one unlabelled section after them holds every field.
Each helper returns a frozen instance ready to pass into a template.

``field_spec`` accepts an ``is_extra`` keyword argument that defaults to ``False``.
It sets the ``is_extra`` field on the resulting ``FieldSpec``, a structural flag that marks a field as belonging to an extra formset row rather than an instance-backed row.
The flag describes the row's origin, not whether the user filled it in.
``formset_spec`` computes ``is_extra`` per row and propagates it to every ``FieldSpec`` and ``FormsetRowSpec`` it builds, so a template can tell an extra row apart from an instance-backed one and style or hide it accordingly.
A standalone ``field_spec`` call leaves ``is_extra`` at ``False`` unless the caller passes the argument.

Using a spec in templates
-------------------------

Specs are designed to render in any template engine because they expose stable, immutable attributes.
Some members are still Django bound objects, such as ``FieldSpec.bound`` and ``FormsetSpec.management_form``.
Use them when the standard ``{% form %}`` tag does not match the layout a page needs.

.. code-block:: jinja
   :caption: custom render

   {% for section in form.sections %}
     <fieldset>
       <legend>{{ section.label }}</legend>
       {% for field in section.fields %}
         {% if field.kind == "textarea" %}
           <textarea name="{{ field.bound.name }}">{{ field.value }}</textarea>
         {% elif field.kind == "checkbox" %}
           <input type="checkbox" name="{{ field.bound.name }}" {% if field.value %}checked{% endif %}>
         {% elif field.kind == "radio" or field.kind == "checkbox_multi" %}
           {% for value, label in field.bound.field.widget.choices %}
             {% with key=value|stringformat:"s" %}
               <label>
                 <input type="{% if field.kind == 'radio' %}radio{% else %}checkbox{% endif %}" name="{{ field.bound.name }}" value="{{ key }}" {% if key in field.selected %}checked{% endif %}>
                 {{ label }}
               </label>
             {% endwith %}
           {% endfor %}
         {% elif field.kind == "select" or field.kind == "select_multi" %}
           <select name="{{ field.bound.name }}" {% if field.kind == "select_multi" %}multiple{% endif %}>
             {% for value, label in field.bound.field.widget.choices %}
               {% with key=value|stringformat:"s" %}
                 <option value="{{ key }}" {% if key in field.selected %}selected{% endif %}>{{ label }}</option>
               {% endwith %}
             {% endfor %}
           </select>
         {% else %}
           <input type="{{ field.input_type }}" name="{{ field.bound.name }}" value="{{ field.value }}">
         {% endif %}
       {% endfor %}
     </fieldset>
   {% endfor %}

A spec holds no options, so the template reads them from ``field.bound.field.widget.choices``, which a ``NullBooleanField`` fills as well.
``selected`` holds strings, and the ``stringformat`` filter turns the key of an option into one before the comparison.
The template above expects a flat list, while a field with option groups yields a group name and a list of pairs instead.

Non-Django engine notes
-----------------------

The spec members below are Django objects, not plain data.
A renderer running outside Django templates handles them explicitly.

``FieldSpec.bound`` is a Django ``BoundField``.
   Call ``str(spec.bound)`` to get the default widget HTML, or ``spec.bound.as_widget(...)`` to render with custom attributes.
   The plain-data attributes (``kind``, ``input_type``, ``value``, ``selected``) cover most layouts without touching ``bound``, so a custom control can be built from those alone.
   ``selected`` holds the chosen values as strings for every choice widget, a single one included, and is empty for any other widget.
   A single choice without a value holds the empty string, which marks the empty option.
   A ``checkbox`` keeps its state in ``value``.

``FormsetSpec.management_form`` is a Django form.
   Its hidden inputs (``TOTAL_FORMS``, ``INITIAL_FORMS``, and the rest) must be rendered into the POSTed markup, or Django raises a ``ManagementForm`` error and the whole formset fails validation.
   Render ``str(spec.management_form)`` inside the form, the same role ``{{ form.management_form }}`` plays in the bundled tag.

Treat these members as opaque HTML producers in a non-Django engine.
The rest of every spec is plain immutable data safe to project to JSON or pass to any template language.

Field kinds
-----------

Each field carries a ``FieldKind`` literal that classifies the widget.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - kind
     - Source widget
   * - ``textarea``
     - ``Textarea`` widget.
   * - ``checkbox``
     - ``CheckboxInput`` widget.
   * - ``checkbox_multi``
     - ``CheckboxSelectMultiple`` widget.
   * - ``radio``
     - ``RadioSelect`` widget.
   * - ``select``
     - ``Select`` widget.
   * - ``select_multi``
     - ``SelectMultiple`` widget.
   * - ``input``
     - Every other widget.
       ``input_type`` carries the HTML input type.

A subclass takes the kind of the widget it extends, so ``ComponentRadioSelect`` is a ``radio`` and ``ComponentCheckboxInput`` is a ``checkbox``, see :doc:`field-components`.
A plain ``ComponentWidget`` is an ``input``.

Admin ``RelatedFieldWidgetWrapper`` widgets are unwrapped to their inner widget before classification.

The framework classifies the widget once when constructing the spec.
Custom renderers can branch on ``kind`` without re instantiating the widget.

Common patterns
---------------

Render a form in a different engine
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use the spec to ship form structure to a Jinja2 macro or a JSON consumer.
Each spec is a frozen dataclass, so a custom renderer can read its fields directly or build its own plain-dict projection.
A bare Django ``Form`` is not JSON-encodable, so a form destined for ``@context(..., serialize=True)`` (see :doc:`/content/topics/assets/js-context`) must travel as a ``FormSpec`` (or a custom projection) rather than as the form instance itself.

Snapshot diffing
~~~~~~~~~~~~~~~~

The dataclass ``__eq__`` does not detect structural drift on its own because ``FieldSpec.bound`` carries a Django ``BoundField`` without value equality.
Compare on stable attributes instead.

.. code-block:: python
   :caption: detect added or removed fields

   def field_names(spec: FormSpec) -> tuple[str, ...]:
       return tuple(field.bound.name for section in spec.sections for field in section.fields)

   added = set(field_names(new_spec)) - set(field_names(old_spec))
   removed = set(field_names(old_spec)) - set(field_names(new_spec))

See also
--------

.. seealso::

   :doc:`validation-rerender` for how the dispatcher reuses the dependency cache.
   :doc:`/content/ref/forms` for the public ``next.forms.serializers`` API.
   :doc:`/content/internals/action-dispatch` for the dispatch pipeline.
