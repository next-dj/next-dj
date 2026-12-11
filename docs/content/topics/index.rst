.. _topics:

Topic guides
============

Read the topic that matches the part you are touching, then jump to the reference for the exact API.

.. rubric:: Routing

:doc:`file-router`
   File based routing, captured parameters, page roots, hot reload.

:doc:`url-reversing`
   ``page_reverse`` and ``with_query`` helpers.

:doc:`router/index`
   The client router, shared layouts and the verified cut, history, scroll and snapshots, session clearing, and active links.

.. rubric:: Pages, layouts, and components

:doc:`pages`
   Page modules, body sources, render functions, template loaders.

:doc:`layouts`
   Layout discovery and composition of the ``layout.djx`` chain.

:doc:`access`
   The access a ``page.py`` declares for its page and its subtree, the default login, and ``public()``.

:doc:`context`
   ``@context`` and ``@component.context`` patterns and inheritance.

:doc:`components`
   Simple and composite components, props, slots, co-located assets.

:doc:`seo/index`
   Page metadata and its merge, the site scope, head tags, structured data, the sitemap and robots files, and the checks.

:doc:`caching`
   ``cache`` and ``headers`` in ``page.py``, what passes down the tree, and the rules that keep a shared page anonymous.

:doc:`compression`
   Content coding negotiation, buffered and streamed responses, what stays plain, and ``page.compress``.

:doc:`scripts/index`
   Third-party scripts, consent, and page views.

.. rubric:: Forms and assets

:doc:`forms/index`
   Actions, templates, modelforms, field components, formsets, multi-step wizards, dispatch internals, signals.

:doc:`assets/index`
   Co-located files, deduplication, asset kinds, backends, JS context.

:doc:`partial-rendering/index`
   Zones, patches, forms, the modal wizard, components that load later, co-located JavaScript, and the SSE bridge.

:doc:`boundaries/index`
   ``loading.djx`` and ``error.djx``, the delivery modes, streamed pages, error containment and rollback, async code, the ``Loader``, and the lanes a deferred job runs on.

:doc:`realtime`
   Topic publication, broker selection, authorized streams, and delivery guarantees.

.. rubric:: Cross-cutting concerns

:doc:`dependency-injection`
   Markers, providers, the resolver, request scoped cache.

:doc:`permissions`
   Object permissions in ``permissions.py``, the backend, the ``{% has_perm %}`` tag, and form guards.

:doc:`signals`
   Every signal emitted by the framework, when it fires, and how a receiver connects.

:doc:`testing`
   ``NextClient``, ``SignalRecorder``, registry isolation.

:doc:`extending`
   The backends, providers, registries, and ports a project or a package extends the framework through.

.. rubric:: Project layout

:doc:`project-layout`
   Application composition, the page tree as delivery, project sizes, and settings.

:doc:`application-layout`
   Where models, querysets, services, and signals hold the logic of an application.

:doc:`multi-project`
   Shared UI kit and per project page DIRS.

.. toctree::
   :hidden:
   :maxdepth: 1

   file-router
   url-reversing
   router/index
   pages
   layouts
   access
   context
   components
   seo/index
   caching
   compression
   scripts/index
   forms/index
   assets/index
   partial-rendering/index
   boundaries/index
   realtime
   dependency-injection
   permissions
   signals
   testing
   extending
   project-layout
   application-layout
   multi-project

.. seealso::

   :doc:`/content/security/index` for the guard model, the trust boundary, and the obligations a custom backend takes on.
