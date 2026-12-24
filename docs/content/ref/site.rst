.. _ref-site:

Site reference
==============

Module summary
--------------

``next.site`` reads ``NEXT_FRAMEWORK["SITE"]`` and answers the site origin and its indexability, the facts every head tag, response header, sitemap, and robots file of :doc:`/content/topics/seo/site` reads.
``next.pages`` and ``next.seo`` both read it, so it imports neither.

Site
----

``site_origin(request)`` answers the ``(scheme, host)`` pair every absolute URL of a request is built on, the declared ``URL`` first, then the ``domain`` of the current ``Site`` row, then the ``Host`` of the request.
It keeps the answer on the request, and without a declared ``URL`` and without a request it raises ``SiteOriginError``, a ``ValueError`` whose ``url`` names the URL that stayed relative when one did.
``site_url(request=None)`` answers the declared origin alone, the literal ``URL`` or what a callable ``URL`` answers for the request, and ``None`` without one, when the callable answers ``None``, or when it fails.
A callable ``URL`` is called once per request.
Under ``DEBUG`` or ``STRICT_LOADING`` a callable that raises fails with its own exception and one that answers no origin with ``ImproperlyConfigured``, otherwise both are contained as :ref:`topics-failure-containment` states.
``site_url_failed(request)`` then answers true, so ``/sitemap.xml`` and ``/robots.txt`` answer 503.
``url_origin(value)`` is the validation the runtime and ``check_site_settings`` share, an ``http`` or ``https`` URL with a host and no credentials, path, query, or fragment, and ``url_rule(value)`` reads a setting value the same way for both.

``site_indexable(request=None)`` answers whether search engines may index the site for the request.
``"auto"`` reads ``DEBUG`` on every call, a bool stands as it is, and a callable receives the request or ``None``.
A callable that raises answers false outside ``DEBUG`` and ``STRICT_LOADING`` and raises under them.
``debug_closed()`` answers whether only ``DEBUG`` closes the site under ``"auto"``, the case where the sitemap and the robots file are still served under ``noindex`` for a preview, and ``site_closed_to_crawlers(request)`` whether the SEO routes withhold the sitemap and its ``Sitemap:`` line.
``indexable_without_request()`` is the answer the system checks read, a callable rule never called and read as open.

.. automodule:: next.site.config
   :members: site_origin, site_url, site_url_failed, site_indexable, debug_closed, site_closed_to_crawlers, indexable_without_request, url_origin, url_rule, SITE_KEYS

.. automodule:: next.site.errors
   :members:

The robots header
~~~~~~~~~~~~~~~~~

``stamp_site_robots(response, request)`` overwrites ``X-Robots-Tag`` with ``noindex, nofollow`` while the site is closed for the request, and ``site_robots`` wraps a view so everything it answers is stamped.
Both leave a response with a status of 400 or above as it is, which ``reads_robots(response)`` decides.
The page responses, the zone responses, and the SEO routes are stamped this way.
``RobotsHeaderMiddleware`` stamps every response that passes it, whatever its status, for the form dispatch, the streams, the admin, an API, and the media files.
A response a middleware above it answers never passes it, so it stands below a static file middleware whose files stay indexable.

.. automodule:: next.site.headers
   :members:

.. automodule:: next.site.middleware
   :members:

Checks
~~~~~~

``check_site_settings`` reports an unusable ``SITE`` value, such as a ``URL`` with a path, and a callable ``URL`` or ``INDEXABLE`` that cannot take the request as its one positional argument, and it reports an unknown key.
It never calls either callable.
``check_site_url_for_deploy`` carries ``deploy=True`` and the ``seo`` tag and reports a missing ``URL`` unless ``SITE_ID`` pins a ``django.contrib.sites`` row, more sharply under ``ALLOWED_HOSTS = ["*"]``.
The check on a closed site that still mounts a sitemap lives in ``next.seo.checks``, see :doc:`seo`.
The checks register through the ``next.site`` manifest, since ``next.pages`` imports ``next.site`` early, and :doc:`system-checks` lists their codes.

.. automodule:: next.site.checks
   :members:

See also
--------

.. seealso::

   :doc:`/content/topics/seo/site` for the site scope.
   :doc:`settings` for ``SITE``.
