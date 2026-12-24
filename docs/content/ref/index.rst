.. _ref:

API reference
=============

Module by module reference for the next.dj public API.
Each page lists the public surface plus configuration and signal entries that belong to the subsystem.

.. rubric:: Top-level API

The ``next`` package itself exports curated names, the ones that page modules, component modules, and form handlers use most often.
Import them from the package root with ``from next import Depends, action, component, context, page``.

``next.page``
   The page manager that owns template registration and rendering, re-exported from :doc:`pages`.

``next.context``
   The page context decorator, re-exported from :doc:`pages` and documented in :doc:`decorators`.

``next.component``
   The component context manager behind ``@component.context``, re-exported from :doc:`components`.

``next.action``
   The form action decorator, re-exported from :doc:`forms`.

``next.Depends``
   The dependency marker for injected values, re-exported from :doc:`deps`.

``next.VERSION``
   The framework version string, the only eager name in ``next.__all__``.

Every name above except ``VERSION`` resolves from its owning subpackage on first attribute access, so ``import next`` on its own pulls in no Django module.
Anything outside these names stays a deep import, such as ``from next.urls import DUrl`` or ``from next.forms import Form``.
The subsystem pages below are the reference for that wider surface.

.. warning::

   ``next.page`` and ``next.pages`` differ by one letter and name different things.
   ``next.page`` is the manager object re-exported at the package root, while ``next.pages`` is the subpackage that owns it together with the rest of the pages API.

.. note::

   The curated ``context`` is the decorator, not the ``Context`` and ``ContextResult`` classes that share the word.
   Those classes belong to the same subpackage and stay behind ``from next.pages import Context, ContextResult``.

The laziness covers the package root, not the subsystems it fronts.
Reading ``Depends`` imports ``next.deps``, which pulls in ``django.core.exceptions`` and ``django.dispatch``, and with them a large part of ``django.core`` and ``django.utils``.
Reading ``page``, ``context``, ``component``, or ``action`` loads a much larger part of Django.

.. rubric:: What these pages promise

Every name these pages document is public API, and a name with a leading underscore is internal, as :ref:`faq-safe-symbols` states.
That covers the extension contract as well, the backend base classes, the ports of :doc:`ports`, the dependency providers of :doc:`deps`, and the other seams :doc:`/content/topics/extending` names.
A change that breaks a public name is listed under the breaking changes of the release notes, see :ref:`misc-project-status-stability`.

.. rubric:: API tiers and the cross-area contract

Subsystem pages carry their own tier vocabularies, which name the audience of a name rather than whether it is public.
:doc:`forms` and :doc:`partial` group their surface into Stable, Advanced, and Internal hooks, while :doc:`components` uses Application imports, Framework extension, and Internal infrastructure.
The cross-area contract is a further category beside those tiers and replaces none of them.
It covers underscore-free methods that one ``next`` area calls on another, which serve framework areas rather than application code, and :doc:`pages` lists them.

.. rubric:: Subsystems

:doc:`pages`
   ``next.pages`` for page modules, page access, layouts, context, and template loaders, and ``next.middleware`` for the opt-in middleware classes.

:doc:`components`
   ``next.components`` for component discovery and rendering.

:doc:`urls`
   ``next.urls`` for the file router, ``pages()``, URL reverse helpers, and dispatcher, and ``next.intercept`` for intercepting routes.

:doc:`forms`
   ``next.forms`` for form actions, dispatch, formsets, and frozen specs.

:doc:`assets`
   ``next.assets`` for the asset collector, asset kinds, and backends.

:doc:`partial`
   ``next.partial`` for the patch builder, zones, SSE streams, and the protocol backend.

:doc:`partial-protocol`
   The wire protocol of partial rendering, the envelope fields, verbs, headers, status codes, ``data-next-*`` attribute values, and ``PARTIAL_BACKENDS``.

:doc:`compression`
   ``next.compression`` for the zstd, brotli and gzip codecs, the negotiation, the compression middleware, and the streams that compress themselves.

:doc:`boundaries`
   ``next.boundaries`` for the boundary unit, its options, error kinds, deferred calls and wire ids, and the inline error boundary.

:doc:`transactions`
   ``next.transactions`` for the transaction rule of next.dj views and the savepoint an error boundary takes.

:doc:`defer`
   ``next.defer`` for deferred boundaries, the delivery policy, the lanes, and the boundary tokens.

:doc:`views`
   ``next.views`` for the page view the router mounts, the route of one request, and the transaction it runs in, with the request kinds of ``next.requests`` and the participants of ``next.lifecycle``.

:doc:`router`
   ``next.router`` for the client router, the cut and the chrome digest, active links, ``router_clear``, and the navigation wire.

:doc:`realtime`
   ``next.realtime`` for topics and publishing, broker backends, topic streams, the WebSocket application, the ticket bindings of ``next.identity``, presence, upstream handlers, the form tunnel, and the wire protocol.

:doc:`metadata`
   ``next.pages.metadata`` for the metadata dicts, value objects, renderer, and ``ld`` nodes.

:doc:`seo`
   ``next.seo`` for the sitemap of the page roots and the sitemap backends, and for the robots file of the module ``SEO["ROBOTS"]`` names.

:doc:`site`
   ``next.site`` for the site origin and indexability.

:doc:`csrf`
   ``next.csrf`` for the CSRF delivery and the token endpoint.

:doc:`scripts`
   ``next.scripts`` and ``next.consent`` for third-party scripts and consent.

:doc:`deps`
   ``next.deps`` for the dependency resolver, providers, and ``DObject``.

:doc:`bridge`
   ``next.bridge`` for ``drive``, the async runtime that runs ``async def`` code from sync code, and the context snapshots of deferred work.

:doc:`permissions`
   ``next.permissions`` for object permission predicates and the authentication backend that answers them.

:doc:`conf`
   ``next.conf`` for settings loading and the ``extend_default_backend`` helper.

:doc:`server`
   ``next.server`` for the autoreload watcher and the ASGI development server.

:doc:`signals`
   ``next.signals`` aggregator that re-exports every framework signal.

:doc:`testing`
   ``next.testing`` for the test client, signal recorder, isolation, metadata and sitemap assertions, and the realtime broker, SSE, and WebSocket helpers.

:doc:`apps`
   ``next.apps`` for the Django application configuration.

:doc:`utils`
   ``next.utils`` for ``PageRoot`` and the shared path helpers, ``next.grammar`` for the directory-name grammars, ``next.html`` for the HTML scan, and ``next.conf.durations`` for durations.

:doc:`errors`
   ``next.errors`` for the configuration exceptions shared by more than one subsystem.

:doc:`backends`
   ``next.backends`` for the shared loading of settings-driven backend families.

:doc:`ports`
   ``next.ports`` for the narrow protocols one subsystem calls another through.

:doc:`serializers`
   ``next.serializers`` for the JSON of the values a project sends to client code.

.. rubric:: Client runtime

:doc:`client`
   The ``window.Next`` runtime, its events, and the ``data-next-*`` attribute contract.

:doc:`client-extras`
   ``Next.ready("scripts")``, ``Next.consent``, ``Next.scripts``, ``Next.navigation``, and their events.

.. rubric:: Configuration

:doc:`settings`
   Every ``NEXT_FRAMEWORK`` key with defaults.

:doc:`system-checks`
   Django system checks that the framework contributes.

:doc:`management`
   The ``routes``, ``permissions``, ``showmetadata``, ``realtime``, and ``runserver`` management commands.

.. rubric:: Templates and decorators

:doc:`template-tags`
   Every template tag registered by next.dj, the ``NextTemplates`` backend of ``next.templates``, and ``next.djx``.

:doc:`decorators`
   Every public decorator and dependency marker.

.. toctree::
   :hidden:
   :maxdepth: 1

   pages
   components
   urls
   forms
   assets
   partial
   partial-protocol
   compression
   boundaries
   transactions
   defer
   views
   router
   realtime
   metadata
   seo
   site
   csrf
   scripts
   deps
   bridge
   permissions
   conf
   server
   signals
   testing
   apps
   utils
   errors
   backends
   ports
   serializers
   client
   client-extras
   settings
   system-checks
   management
   template-tags
   decorators
