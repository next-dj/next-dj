.. _topics-seo-site:

Site identity and indexability
==============================

``NEXT_FRAMEWORK["SITE"]`` says where the site lives, what it is called, and whether search engines may index it.
Every absolute URL of the head, the sitemap, and the robots file is built on its origin, and every robots meta, ``X-Robots-Tag`` header, sitemap, and robots file follows its one indexability answer.

.. contents::
   :local:
   :depth: 2

The scope
---------

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "SITE": {
           "URL": "https://notes.example",
           "NAME": "Notes",
           "INDEXABLE": "auto",
       },
   }

``URL`` is the public origin, an ``http`` or ``https`` URL with a host and no path, query, or fragment, or a callable taking the request, or the dotted path of one.
A path would leak into every URL built on the origin, so ``manage.py check`` rejects ``https://notes.example/app`` as well as a relative value.
``NAME`` is the site name as text or a lazy translation, and it seeds the ``site_name`` metadata key when ``DEFAULTS`` sets none, which fills ``{site_name}`` in the title template and ``og:site_name``.
``INDEXABLE`` decides whether search engines may index the site, and it defaults to ``"auto"``.

The origin
----------

``site_origin(request)`` answers the scheme and the host every absolute URL of a request is built on, the canonical link, an Open Graph image, an hreflang alternate, a JSON-LD ``@id``, a sitemap location, and the ``Sitemap:`` line alike.
It takes the first of the answers below.

#. The origin ``URL`` declares, the literal or what a callable answers for the request.
#. The ``domain`` of the current ``Site`` row, when :doc:`django.contrib.sites <django:ref/contrib/sites>` is installed and a row matches.
#. The ``Host`` of the request, with the request scheme.

The answer is kept on the request, so one response never mixes two origins.
Without ``URL`` and without a request, in a system check or a management command, no origin exists and ``SiteOriginError`` is raised.
Without ``URL`` every absolute URL follows the host of the request or the ``Site`` row, which a misconfigured proxy or a spoofed ``Host`` header turns into someone else's host.
``manage.py check --deploy`` asks for ``URL`` unless ``SITE_ID`` pins a ``Site`` row, and warns harder when ``ALLOWED_HOSTS`` holds ``"*"``.
``site_url(request)`` answers the declared origin alone as text, and ``None`` where ``URL`` declares none.

A callable ``URL`` answers per request, so one process serving several tenants names each tenant's origin.
It receives ``None`` where no request exists, in a sitemap build or a management command, and may answer ``None`` then.
An answer of ``None`` falls through to the ``Site`` row and the request host.
Any other answer goes through the same validation as a literal, and a callable takes the request as its one positional argument, which ``manage.py check`` reads off its signature without calling it.

Under ``DEBUG`` or ``STRICT_LOADING`` a callable that raises fails with its own exception, and one that answers no origin fails with ``ImproperlyConfigured``.
Otherwise the failure is contained and a page falls back to the request host.
``/sitemap.xml`` and ``/robots.txt`` answer 503 with ``Retry-After``, so no crawler document is built on a host a ``Host`` header chose, see :ref:`topics-failure-containment`.

.. code-block:: python
   :caption: tenants/site.py

   from django.http import HttpRequest

   def tenant_origin(request: HttpRequest | None) -> str | None:
       if request is None:
           return None
       return f"https://{request.tenant.domain}"

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {"SITE": {"URL": "tenants.site.tenant_origin", "NAME": "Notes"}}

Indexability
------------

``site_indexable(request)`` is the one answer every robots output reads, and ``INDEXABLE`` takes the forms in the table below.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Value
     - Indexable when
   * - ``"auto"``
     - ``DEBUG`` is off, whatever the host.
   * - ``True`` or ``False``
     - Always, or never.
       ``manage.py check --deploy`` warns about ``False`` while ``/sitemap.xml`` is mounted, :checkcode:`next.seo.W015`.
   * - A callable
     - It answers true for the request, which is ``None`` where no request exists.
       One that raises closes the site for the request outside ``DEBUG``, see below.

A callable is the recipe for preview deployments that share the production settings.

.. code-block:: python
   :caption: config/site.py

   from django.http import HttpRequest

   PUBLIC_HOSTS = frozenset({"notes.example", "www.notes.example"})

   def indexable(request: HttpRequest | None) -> bool:
       return request is None or request.get_host() in PUBLIC_HOSTS

.. code-block:: python
   :caption: config/settings.py

   from config.site import indexable

   NEXT_FRAMEWORK = {"SITE": {"URL": "https://notes.example", "INDEXABLE": indexable}}

A request for ``https://pr-42.preview.notes.example/`` renders ``noindex, nofollow`` on every page, while the production host renders the robots directives the pages declare.

Outside ``DEBUG`` and ``STRICT_LOADING`` a callable that raises fails closed, so a broken rule never opens a preview host to search, and the request reads as not indexable.
Under ``DEBUG`` or ``STRICT_LOADING`` it fails with its own exception, as a failing ``URL`` does.
The answer is cached with the SEO responses per indexability, so a closed host never reads the copy an open one stored.

A site closed to search
-----------------------

A site that is not indexable for a request answers that request as follows.

- Every page renders ``<meta name="robots" content="noindex, nofollow">`` in place of the robots directives its metadata declares.
- Every page response, zone response, and SEO route with a status below 400 carries ``X-Robots-Tag: noindex, nofollow``.
  No engine indexes an error, so a 404 of a page matches the 404 of a missing address.
- ``/robots.txt`` serves the groups and the ``sitemaps`` of the module ``SEO["ROBOTS"]`` names, without the framework's own ``Sitemap:`` line, and it answers 404 when no module is named.
- ``/sitemap.xml`` answers 404.

The framework writes no ``Disallow`` the project did not declare, for the reason :doc:`robots` gives.
The site rule overrides the page, so a page cannot opt back into the index on a closed host.

A site that only ``DEBUG`` closes, under the ``"auto"`` rule, still serves ``/sitemap.xml`` and its own ``/robots.txt`` for a preview, both under ``X-Robots-Tag: noindex, nofollow``.
An explicit ``False`` or a callable answering false serves the closed documents above.

Responses the framework does not build, the admin, an API view, or the media files, get the same header from ``RobotsHeaderMiddleware``, and so do the error responses.
The middleware stands below the static file middleware, so a public static site answered before it carries no ``noindex``, see the recipe in :doc:`robots`.

.. code-block:: python
   :caption: config/settings.py

   MIDDLEWARE = [
       "django.middleware.security.SecurityMiddleware",
       "next.site.middleware.RobotsHeaderMiddleware",
       "django.contrib.sessions.middleware.SessionMiddleware",
       "django.middleware.common.CommonMiddleware",
   ]

The middleware stamps the header only while the site is closed for the request, so production responses carry none.
The form dispatch and the streams take the header from it as well.

What the checks read
--------------------

The system checks run without a request and never call a callable ``INDEXABLE``, which reads as open there so every check runs, and ``"auto"`` reads ``DEBUG`` at check time.
:checkcode:`next.site.E002` reports a callable that cannot take the request as its one positional argument.
On a site closed at check time the checks treat every page as ``noindex``, and the checks that read the served sitemap, :checkcode:`next.seo.W004` and :checkcode:`next.seo.W006`, stay quiet, since no sitemap is served.
:checkcode:`next.seo.W017` counts every page of a site ``INDEXABLE`` closes as ``noindex``, a site only ``DEBUG`` closes under ``"auto"`` aside, and reports a ``Disallow`` of a ``*`` group that covers one.

See also
--------

.. seealso::

   :doc:`social-and-canonical` for the page-level robots directives and ``X-Robots-Tag``.
   :doc:`robots` for the robots file and the recipe of a private app on a public host.
   :doc:`/content/ref/site` for ``site_url``, ``site_indexable``, and the middleware.
   :doc:`/content/ref/settings` for the ``SITE`` defaults.
