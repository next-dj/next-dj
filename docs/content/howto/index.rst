.. _howto:

How-to guides
=============

Each recipe states a problem, gives one minimal solution, walks through the steps, and shows how to verify the result.
Topic guides cover the underlying concepts, see :doc:`/content/topics/index`.

.. rubric:: Pages and routing

:doc:`adopt-in-an-existing-project`
   Move an existing Django project over one section at a time, with a rollback for each.

:doc:`replace-a-react-screen-with-pages-and-zones`
   Move one screen of a React or Vue client and its API endpoint to a page with a zone, with a rollback.

:doc:`add-a-page`
   Add a new page to a running project.

:doc:`reverse-urls`
   Build URLs from page templates and Python.

:doc:`serve-an-application-under-a-prefix`
   Serve the page tree of an application under a URL prefix with ``pages()``.

:doc:`serve-a-subdomain-from-its-own-urlconf`
   Give a host pages, forms, and a sitemap of its own through ``request.urlconf`` and ``URLCONFS``.

:doc:`reload-routes-from-code`
   Trigger router reload at runtime.

:doc:`read-query-parameters`
   Read query-string values with the ``DQuery`` marker.

:doc:`page-a-list-by-cursor`
   Page an infinite list by an opaque cursor with ``KeysetPager``, and sign its tokens or write a pager of another scheme.

:doc:`require-login-on-pages`
   Gate routed pages behind authentication.

:doc:`hide-a-page`
   Answer a page as a missing address, to every visitor or to some, and keep it out of the route table and the sitemap.

:doc:`internationalize-routes`
   Serve the page tree under per-language URL prefixes.

:doc:`customize-error-pages`
   Replace the default 404 and 500 pages.

:doc:`give-a-section-its-own-document-shell`
   Cut the layout chain so an embed or print view renders its own document.

:doc:`open-a-page-as-a-modal-over-another`
   Serve a page as a modal over the page that links to it with an intercepting route.

:doc:`group-pages-by-section`
   Scope layouts and access to a section of pages with a route group that leaves the URL alone.

.. rubric:: SEO

:doc:`/content/topics/seo/quickstart` covers titles, the head, the sitemap, and the robots file of a new site.

:doc:`audit-seo-before-deploy`
   Gate CI on the SEO checks and on tests that pin the head and the sitemap.

:doc:`cache-pages-on-a-cdn`
   Serve public pages from a CDN edge with lazy CSRF and a bypass for partial requests.

:doc:`move-and-remove-pages`
   Answer 301 for a moved page and 410 for a removed one through ``django.contrib.redirects``.

.. rubric:: Context and components

:doc:`share-context-across-pages`
   Publish values once for an entire page tree.

:doc:`call-an-injected-function-outside-a-request`
   Call a function that takes injected parameters from a management command or a queue worker.

:doc:`resolve-feature-flags-with-di`
   Resolve feature flags through a custom dependency provider.

:doc:`build-a-composite-component`
   Build a component that takes content through slots.

:doc:`share-components-across-projects`
   Reuse a UI kit across several page roots.

.. rubric:: Boundaries, transactions, and the router

:doc:`show-a-loading-state`
   Send a page with a loading UI and fill a slow component in when it is ready.

:doc:`contain-a-failure-with-an-error-boundary`
   Show an error UI in place of a failed component or page body, know what happens to its writes, and offer a retry.

:doc:`batch-lookups-with-a-loader`
   Gather the lookups of many components into one query with a ``Loader``.

:doc:`run-a-page-in-a-transaction`
   Wrap a page in a transaction with ``page.transaction()`` or take it out of one, and read what the boundaries issue.

:doc:`tune-router-prefetch-and-press`
   Tune or turn off the prefetch on hover, scroll, and press, for the project, a link, or a page.

:doc:`replay-request-state-on-a-pool-thread`
   Carry a tenant ``search_path`` or a thread-local to the pool thread of a deferred job with ``ConnectionState`` and ``ThreadState``.

:doc:`switch-boundaries-off-in-an-incident`
   Take streaming and parallel jobs back to a plain page with settings, a proxy rule, or a policy that reads a shared flag.

:doc:`send-boundary-failures-to-sentry-and-tracing`
   Forward contained and uncontained boundary failures to Sentry, trace each job with OpenTelemetry, and count how streams end.

.. rubric:: Assets

:doc:`ship-a-site-wide-stylesheet`
   Load one stylesheet on every page of the site.

:doc:`use-a-compiled-stylesheet`
   Connect a bundler output that belongs to no page or component.

.. rubric:: Forms

:doc:`handle-file-uploads`
   Accept file inputs in a form action.

:doc:`use-modelform-for-crud`
   Power create, update, and delete pages with ``ModelForm``.

:doc:`enforce-object-level-permissions`
   Gate a ``ModelForm`` edit on the loaded row's owner.

:doc:`use-formsets`
   Render and validate a Django formset.

:doc:`build-a-multi-step-wizard`
   Gather data across several steps and finalise one row at the end.

:doc:`move-from-django-formtools`
   Port a formtools ``WizardView`` flow to ``FormWizard``.

:doc:`style-forms-with-crispy-and-widget-tweaks`
   Render forms through crispy-forms and widget-tweaks inside ``{% form %}``.

:doc:`drive-form-actions-with-htmx`
   Submit forms over htmx and swap only the form region.

:doc:`integrate-django-allauth-forms`
   Drive the allauth login, signup, and reset forms through form actions.

:doc:`rate-limit-form-actions`
   Throttle form submissions per client in a backend and at the proxy.

:doc:`change-what-a-repeated-submission-does`
   Decide what a form sent twice gets, what happens while the store of the numbers is down, and where it lives.

:doc:`run-a-job-that-must-not-be-lost`
   Store a job with the change in one transaction through a database task backend, and let a worker run it.

.. rubric:: Testing

:doc:`test-a-page-with-actions`
   Test a page that posts to a registered action.

:doc:`test-a-page-with-deferred-boundaries`
   Read the shell and the chunks of a streamed page, hold a job with a gate, and reload a client-trip component.

:doc:`test-a-component-in-isolation`
   Render and assert on one component without a page.

.. rubric:: Integration and operations

:doc:`develop-with-a-coding-agent`
   Link the official skill of the package into a project, so a coding agent writes current next.dj code.

:doc:`enable-response-compression`
   Compress responses and streamed pages, keep a page plain, and decide who compresses behind a proxy.

:doc:`integrate-django-admin`
   Run Django admin alongside next.dj pages.

:doc:`scope-requests-per-tenant`
   Scope every request to one tenant across the stack.

:doc:`observe-framework-signals`
   Receive framework signals in production receivers.

:doc:`stream-live-updates-with-sse`
   Push live updates to the browser with server-sent events.

:doc:`stream-over-websockets`
   Serve topic streams over a WebSocket and run it in development and production.

:doc:`bind-tickets-to-your-own-identity`
   Bind WebSocket tickets to signed-cookie sessions or a project identity.

:doc:`deliver-events-durably`
   Publish events that must not be lost through an outbox table and a worker.

:doc:`count-down-to-a-server-deadline`
   Display a countdown using the server's estimated clock.

:doc:`fan-out-across-processes-with-redis`
   Share realtime publications across workers through Redis.

:doc:`split-settings-per-environment`
   Split settings into base, dev, and prod modules.

.. rubric:: Extend the framework

:doc:`/content/topics/extending` names the seam for each task, and the guides below write a backend, a provider, an adapter, a declaration, or a check code against it.

:doc:`extend-a-default-backend`
   Patch one key of a default backend entry through ``extend_default_backend``.

:doc:`write-a-page-backend`
   Implement a page backend that reads URLs from a database.

:doc:`add-a-custom-template-loader`
   Plug an extra ``TemplateLoader`` into ``TEMPLATE_LOADERS``.

:doc:`add-a-page-declaration`
   Add a project ``page.py`` call beside ``page.transaction()`` and ``page.router()``, with its parse, default, and inheritance.

:doc:`write-a-component-backend`
   Serve components from a project source, such as a database or a package.

:doc:`write-an-asset-backend`
   Customise the rendered link and script tags.

:doc:`build-a-custom-asset-backend`
   Resolve asset URLs through a Vite manifest instead of staticfiles.

:doc:`add-a-new-asset-kind`
   Recognise a new file extension during asset collection.

:doc:`add-a-custom-stem`
   Recognise additional filenames as page, layout, or component assets.

:doc:`override-the-json-serializer`
   Send Pydantic models and other types to client code.

:doc:`write-a-form-action-backend`
   Plug a new validation pipeline into the dispatcher.

:doc:`replace-the-boundary-token-storage`
   Keep the claims of a boundary token in a project store, or replace the token backend.

:doc:`write-a-broker-backend`
   Carry topics through a custom broker with replay, or reach Redis through Sentinel.

:doc:`write-a-vendor-adapter`
   Load Plausible or GA4 under consent and count every partial navigation as a page view.

:doc:`declare-your-own-check-codes`
   Give the system checks of an application stable ids with ``CheckCode`` and guard their numbering in a test.

.. toctree::
   :hidden:
   :maxdepth: 1

   adopt-in-an-existing-project
   replace-a-react-screen-with-pages-and-zones
   add-a-page
   reverse-urls
   serve-an-application-under-a-prefix
   serve-a-subdomain-from-its-own-urlconf
   reload-routes-from-code
   write-a-page-backend
   write-a-component-backend
   read-query-parameters
   page-a-list-by-cursor
   add-a-custom-template-loader
   require-login-on-pages
   hide-a-page
   internationalize-routes
   customize-error-pages
   give-a-section-its-own-document-shell
   open-a-page-as-a-modal-over-another
   group-pages-by-section
   add-a-page-declaration
   audit-seo-before-deploy
   cache-pages-on-a-cdn
   move-and-remove-pages
   share-context-across-pages
   call-an-injected-function-outside-a-request
   resolve-feature-flags-with-di
   build-a-composite-component
   share-components-across-projects
   show-a-loading-state
   contain-a-failure-with-an-error-boundary
   batch-lookups-with-a-loader
   run-a-page-in-a-transaction
   tune-router-prefetch-and-press
   replace-the-boundary-token-storage
   replay-request-state-on-a-pool-thread
   switch-boundaries-off-in-an-incident
   send-boundary-failures-to-sentry-and-tracing
   ship-a-site-wide-stylesheet
   use-a-compiled-stylesheet
   add-a-new-asset-kind
   add-a-custom-stem
   write-an-asset-backend
   override-the-json-serializer
   build-a-custom-asset-backend
   handle-file-uploads
   use-modelform-for-crud
   enforce-object-level-permissions
   use-formsets
   build-a-multi-step-wizard
   move-from-django-formtools
   style-forms-with-crispy-and-widget-tweaks
   drive-form-actions-with-htmx
   integrate-django-allauth-forms
   write-a-form-action-backend
   rate-limit-form-actions
   change-what-a-repeated-submission-does
   run-a-job-that-must-not-be-lost
   extend-a-default-backend
   test-a-page-with-actions
   test-a-component-in-isolation
   test-a-page-with-deferred-boundaries
   develop-with-a-coding-agent
   enable-response-compression
   integrate-django-admin
   scope-requests-per-tenant
   observe-framework-signals
   declare-your-own-check-codes
   write-a-vendor-adapter
   stream-live-updates-with-sse
   stream-over-websockets
   bind-tickets-to-your-own-identity
   deliver-events-durably
   count-down-to-a-server-deadline
   fan-out-across-processes-with-redis
   write-a-broker-backend
   split-settings-per-environment

.. seealso::

   :doc:`/content/security/index` for the checks a recipe touching forms, uploads, or assets is measured against.
