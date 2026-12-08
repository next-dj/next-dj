.. _topics-assets-custom-stems:

Custom stems
============

A stem is the filename without the extension.
The framework ships ``template``, ``layout``, and ``component`` as default stems.

.. contents::
   :local:
   :depth: 2

The stem registry
-----------------

The stem registry is ``next.assets.default_stems``, an instance of ``StemRegistry``.
It maps a role to a list of stems.

.. list-table::
   :header-rows: 1
   :widths: 30 35 35

   * - Role
     - Default stem
     - Matches
   * - ``template``
     - ``template``
     - Files next to ``template.djx``.
   * - ``layout``
     - ``layout``
     - Files next to ``layout.djx``.
   * - ``component``
     - ``component``
     - Files inside a component folder.

A role can hold several stems.
Discovery combines every stem of a role with every registered kind extension.

When to add a stem
------------------

Add a stem when a project ships an asset under a filename that the default stems do not cover.

- A ``page`` stem so that a project can name the page asset ``page.css`` instead of ``template.css``.
- A ``vendor`` stem for a component folder whose third-party file has an extension no ``component`` file uses, such as a ``vendor.js`` beside ``component.css``.

.. warning::

   Two stems of one role share one logical static path per extension, because the path is built from the directory and drops the stem.
   ``template.css`` and ``page.css`` in one directory collide on ``.css``, while ``vendor.js`` beside ``component.css`` does not.
   A directory holding both ``template.css`` and ``page.css`` therefore ships ``template.css`` only, the second file is dropped with a logged warning, and ``manage.py check`` reports :checkcode:`next.assets.E010`.
   In a component folder the finder keeps one file of a colliding pair with no warning and no system check, so the clash surfaces only as the wrong file in the browser.
   Register an extra stem as a rename, not as an addition.

Registering a stem
------------------

Register stems in ``AppConfig.ready``.

.. code-block:: python
   :caption: notes/apps.py

   from django.apps import AppConfig

   from next.assets import default_stems

   class NotesConfig(AppConfig):
       name = "notes"

       def ready(self) -> None:
           default_stems.register("template", "page")
           default_stems.register("component", "vendor")

After the registration, discovery picks up ``page.css`` and ``page.js`` next to ``template.djx``, and ``vendor.js`` inside a component folder.

The ``register`` method takes the role and the new stem.
The role is created when it does not exist.
A repeated registration of the same stem is a no-op.

.. warning::

   Discovery probes only the three built-in roles, ``template``, ``layout``, and ``component``.
   Registering a stem under a new role name has no effect on asset collection.

Stem and kind interaction
-------------------------

A new stem participates in every registered kind, so a registration combines with every kind extension automatically.
A stem does not change ownership, so a ``vendor.js`` inside a component folder still belongs to the component and a ``page.css`` next to ``template.djx`` still belongs to the page.
See :doc:`/content/howto/add-a-custom-stem` for a worked example, and :doc:`asset-kinds` for pairing a stem with a custom kind.

See also
--------

.. seealso::

   :doc:`co-located-files` for the default stem mapping.
   :doc:`asset-kinds` for the kind side of the pair.
   :doc:`/content/howto/add-a-custom-stem` for a recipe.
