.. _howto-from-formtools:

Move from django-formtools
==========================

Problem
-------

You maintain a multi-step flow built on the django-formtools ``WizardView`` and want the equivalent in next.dj.

Solution
--------

Port the flow to a ``next.forms.FormWizard``.
The step forms move unchanged, the wizard hooks keep the formtools vocabulary, and the URL wiring disappears.
Declare the ordered steps under ``Meta.steps``, place the wizard on a route with a ``[step]`` segment, and move the finalising code into ``done``.
:doc:`build-a-multi-step-wizard` walks through a complete wizard from scratch.

Method map
----------

The wizard API deliberately reuses the formtools names where the semantics match.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - formtools ``WizardView``
     - ``next.forms.FormWizard``
   * - ``form_list`` / ``as_view(form_list=...)``
     - ``Meta.steps``, an ordered list of ``(name, FormClass)`` tuples.
   * - ``condition_dict``
     - A ``get_steps()`` override returning the filtered step list.
   * - ``get_form_kwargs(step)``
     - ``get_form_kwargs(step)``, same name and shape.
   * - ``get_all_cleaned_data()``
     - ``get_all_cleaned_data()``, same name, returns the merged dict of every listed step, each stored step validated again from its stored data.
   * - ``get_cleaned_data_for_step(step)``
     - ``get_cleaned_data_for_step(step)``, same name, returns ``None`` when the step has no stored data or no longer validates.
   * - ``done(form_list, **kwargs)``
     - ``done(request, cleaned_data, form)``, receives the merged cleaned data and the bound last step form instead of every form instance.
   * - ``NamedUrlSessionWizardView`` and the named step URLs
     - The ``[step]`` route segment, matched by the default ``Meta.url_param`` of ``"step"``.
   * - ``storage_name`` with the session and cookie storages
     - The ``FORM_WIZARD_BACKEND`` setting with the session and cache backends.
   * - ``file_storage``
     - No equivalent, uploads go on the last step, see `Files in steps`_.
   * - ``as_view()`` mounted in ``urlpatterns``
     - Auto-registration on subclassing, no URLconf entry.

What changes in substance
-------------------------

No URL plumbing
~~~~~~~~~~~~~~~

A ``WizardView`` is a class-based view mounted with ``as_view`` in ``urlpatterns``.
A ``FormWizard`` registers itself the moment Python runs the ``class`` statement and lives on a routed page, where the ``[step]`` directory captures the current step.
See :doc:`/content/topics/forms/wizard` for the registration and scope rules.

Steps live in the URL
~~~~~~~~~~~~~~~~~~~~~

The base ``WizardView`` keeps the current step in storage behind a single URL, and only ``NamedUrlWizardView`` exposes it.
The ``FormWizard`` always resolves the current step from the URL segment, so bookmarks and the browser back button work by construction.
There is no ``{{ wizard.management_form }}`` and no ``wizard_goto_step`` POST field.
Navigation to an earlier step is a plain link to its URL, built with ``wizard.goto(step)``.

``done`` receives data, not forms
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

formtools revalidates every form at the end and passes the instances into ``done``.
The ``FormWizard`` stores the posted data of each step another step follows through the backend, validates every stored step again before ``done``, and passes one merged dict of their cleaned data together with the posted last step.
``done`` also receives the bound last step form under the ``form`` parameter, and per-step access goes through ``get_cleaned_data_for_step``.
A field declared by two steps takes the value of the later step, and the :checkcode:`next.forms.W017` system check warns about such collisions unless ``Meta.shared_fields`` of the wizard names the field.

Validation re-render is free
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An invalid step re-renders the page with the bound failing form under the same ``form`` variable the template already uses.
There is no per-step template selection and no ``{{ wizard.form }}`` indirection.
The one ``{% form %}`` block covers every step.

Files in steps
~~~~~~~~~~~~~~

formtools supports uploads inside steps through ``file_storage``.
The ``FormWizard`` has no ``file_storage`` equivalent and takes uploads on its last step only.
The draft stores the posted data of each step another step follows without its uploads, while the last step is never stored and ``done`` reads its uploads from ``form``.
The :checkcode:`next.forms.W021` system check warns when a static step before the last declares a ``FileField`` or ``ImageField``.
A flow with uploads on several steps moves them to the last step or collects them in a standalone form action, see :doc:`handle-file-uploads`.

Verification
------------

Run the system checks after the port.

.. code-block:: bash
   :caption: shell

   uv run python manage.py check

:checkcode:`next.forms.E008` catches an empty step list, and :checkcode:`next.forms.E012` a page-scoped wizard whose page path lacks the ``[step]`` segment.
:checkcode:`next.forms.W005` flags a step class doubling as a standalone action, :checkcode:`next.forms.W021` a file field on a step before the last, and :checkcode:`next.forms.W017` a field declared by two steps.
Then walk the flow once.
Fill the first step, use the browser back button to confirm the draft reappears, and finish to confirm ``done`` runs exactly once.

See also
--------

.. seealso::

   :doc:`/content/topics/forms/wizard` for the full wizard topic guide.
   :doc:`/content/topics/forms/wizard-backend` for the storage backends.
   :doc:`build-a-multi-step-wizard` for the step-by-step recipe.
   :doc:`/content/ref/system-checks` for the check conditions.
