.. _ref-apps:

Apps reference
==============

Module summary
--------------

``next.apps`` contains the Django ``AppConfig`` and the helpers that the framework runs at application startup.

Importing ``next.apps`` registers the framework system checks, because the package imports its own ``checks`` and ``config.py`` imports ``next.apps.areas``, whose area manifests import the ``checks`` of every other area.
``NextFrameworkConfig.check_modules`` holds that catalogue, ``CHECK_MODULES`` of ``next.apps.areas``, and ``ready()`` leaves the checks alone.
The codes of those checks live in the codes module each manifest names in its ``codes`` field, ``CODE_MODULES`` of ``next.apps.areas``, see :ref:`ref-system-checks`.
``NextFrameworkConfig.ready()`` walks ``MANIFESTS``, the ordered manifest of every area, connecting every signal receiver first, then binding the port slots, running the startup steps such as the resolver setting, and registering the page declarations, the lifecycle participants, the page script providers, the page passes, and the node reads of each area, and runs the installers last, see :ref:`internals-adding-an-area-manifest`.

#. ``setting_changed`` receiver ``reload_on_setting_changed`` connected
#. ``request_started`` receiver ``watch_request`` connected
#. ``settings_reloaded`` receiver ``reapply_resolver_setting`` connected
#. ``setting_changed`` receiver ``forget_render_pipeline`` connected
#. ``request_started`` receiver ``declare_before_request`` connected
#. ``user_logged_in`` receiver ``mark_signing`` connected
#. ``user_logged_out`` receiver ``mark_signing`` connected
#. ``setting_changed`` receiver ``reload_app_routers`` connected
#. ``settings_reloaded`` receiver ``reload_router_settings`` connected
#. ``user_logged_in`` receiver ``clear_on_login`` connected
#. ``user_logged_out`` receiver ``clear_on_logout`` connected
#. ``autoreload_started`` receiver ``watch_next_filesystem`` connected
#. ``clock_slot.set(SystemClock())``
#. ``apply_resolver_setting()``
#. ``page_scan_slot.set(PageScanImpl())``
#. ``assets_slot.set(AssetsImpl())``
#. ``register_defaults()``
#. ``action_owners_slot.set(ActionOwnersImpl())``
#. ``form_routes_slot.set(form_action_manager)``
#. ``route_access_slot.set(RouteAccessImpl())``
#. ``served_page_slot.set(InterceptServing())``
#. ``seo_routes_slot.set(SeoRoutesImpl())``
#. ``SEO_ROUTES.move()``
#. ``deferrals_slot.set(inline_sink)``
#. ``server_load_slot.set(defer_manager)``
#. ``router_stamp_slot.set(stamp_action)``
#. ``zone_marking_slot.set(action_marking)``
#. ``page_views_slot.set(page_view)``
#. ``template_pass_slot.set(mark_containers)``
#. ``autodiscover.install()``
#. ``components.install()``

Each receiver is connected with ``dispatch_uid`` set to its module and qualified name, so a second ``ready`` call connects nothing twice, and the list below names what each one does.

- ``setting_changed`` runs ``reload_on_setting_changed`` of ``next.conf.settings`` first, which moves the ``SETTINGS`` source of ``next.caches`` or, for ``NEXT_FRAMEWORK``, rebuilds the merged mapping, moves ``SETTINGS`` and ``FRAMEWORK`` and sends ``settings_reloaded``, then the receivers that act on Django settings, ``forget_render_pipeline`` and ``reload_app_routers``.
- ``settings_reloaded`` runs ``reapply_resolver_setting`` and ``reload_router_settings``, which rebuild the resolver and the routers.
- No receiver drops a memo.
  Each memo attaches to the source it follows, so a move drops every one before either signal reaches its receivers, see :ref:`internals-process-state`.
  ``route_manager.reload`` moves ``ROUTES`` before it sends ``routes_reloaded``, so every memo derived from the old routers goes with them, see :doc:`/content/howto/reload-routes-from-code`.
- ``request_started`` runs ``watch_request`` of ``next.diagnostics``, which starts the request with no contained failure marked on its thread, then ``declare_before_request`` of ``next.forms.autodiscover``, which redoes the form walk a source move dropped before the request reaches any action.
- ``user_logged_in`` and ``user_logged_out`` run ``mark_signing`` of ``next.identity``, which counts the login or the logout on its request, so the forms tell that an action signed its visitor in or out, see :ref:`topics-forms-actions-repeats`.
- The same signals then run ``clear_on_login`` and ``clear_on_logout`` of ``next.router.navigation``, which mark the request so its response tells the client router to drop what it cached for the previous identity, see :doc:`router`.

``apply_resolver_setting()`` points the dependency-injection singleton at the class named by ``DEPENDENCY_RESOLVER``, see :doc:`settings`.
It runs ahead of every install because the discovery steps import user modules, and a ``component.py``, a ``deps.py``, a ``permissions.py``, a ``forms.py``, or a ``signals.py`` that resolves at import time has to see the configured resolver rather than the base one.

``autodiscover.install()`` imports the ``deps``, ``permissions``, ``forms``, ``realtime``, and ``signals`` submodules of every installed app outside Django and next.dj, finishing one module name across all apps before it starts the next.
It then declares the form actions of every routed ``page.py`` and every ``component.py``, unless ``LAZY_COMPONENT_MODULES`` is true.
That declaration comes after the submodules, so a ``component.py`` it imports finds every provider and named dependency registered.

The ``deps``, ``permissions``, ``realtime``, and ``signals`` sweeps always run, the way Django's admin imports every ``admin.py``, and ``FORM_AUTODISCOVER`` turns off the ``forms`` one, see :doc:`settings`.
The walk covers project and third-party apps, and skips every app whose name is ``django``, ``next``, or starts with ``django.`` or ``next.``.
The ``realtime`` sweep imports the modules that ``REALTIME["HANDLERS"]`` selects.

The ``set`` steps bind every :doc:`next.ports <ports>` slot, ahead of every step that imports user code so that a module touching a framework path at import time never reads an unbound slot.
They also run ahead of the discovery steps so a discovery failure leaves no process behind with a slot still empty.
Each implementation resolves its manager when a method is called rather than when the slot is bound, so the asset manager is still built on first use.
``register_defaults()`` of ``next.assets`` registers the built-in ``css``, ``js``, and ``module`` kinds and the ``head``, ``styles``, and ``scripts`` slots.
The ``SEO_ROUTES.move()`` step right after the ``seo_routes_slot`` binding moves the source of ``next.urls.manager`` the lazy urlpatterns key their cache on, so they rebuild their pattern list with the routes of the port just bound.

The framework writes no setting.
The project lists ``NextStaticFilesFinder`` in ``STATICFILES_FINDERS``, see :ref:`ref-assets`.
Template tags reach the engines through the ``TEMPLATES`` backend, see :ref:`ref-template-tags-backend`.

Public API
----------

.. automodule:: next.apps
   :members:

The installer submodules below run from ``NextFrameworkConfig.ready``.
None of them is part of the project-level public API.
They are documented here for framework contributors and for projects that instrument startup behaviour.

Autodiscover installer
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: next.apps.autodiscover
   :members:

Components installer
~~~~~~~~~~~~~~~~~~~~

.. automodule:: next.apps.components
   :members:

``install()`` runs the discovery of every component backend.
Unless ``LAZY_COMPONENT_MODULES`` is true, the autodiscovery installer has already loaded the backends and imported every discovered ``component.py`` while it declared the form actions, so ``install()`` finds them in place.
When the flag is true, ``install()`` populates the registries without importing a ``component.py``, and the first request declares the actions.
See :doc:`/content/internals/component-pipeline` for the discovery and load sequence.

See also
--------

.. seealso::

   :doc:`/content/topics/project-layout` for the application setup.
   :doc:`/content/topics/extending` for the extension surface.
   :doc:`/content/internals/overview` for the subsystem map the startup steps wire together.
