.. _topics-seo-robots:

Robots
======

``/robots.txt`` comes from the module ``NEXT_FRAMEWORK["SEO"]["ROBOTS"]`` names by its dotted path.
The module declares the groups in Python, and a page tree holds no robots source.
The file describes the access of crawlers to the whole host, the static files, an API, and the pages outside next.dj included.
The ``INDEXABLE`` answer of :doc:`site` describes the documents the project renders, so a closed site still publishes the rules of its host.

.. contents::
   :local:
   :depth: 2

The declared form
-----------------

``ROBOTS`` defaults to ``None``, and the route is not mounted then.
A dotted path such as ``"config.robots"`` mounts ``/robots.txt``, and the module is imported on the first request or by ``manage.py check``, as ``ROOT_URLCONF`` is.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "SITE": {"URL": "https://notes.example"},
       "SEO": {"ROBOTS": "config.robots"},
   }

The module declares ``rules``, a list of ``RobotsRule`` groups or a callable answering one, and optionally ``sitemaps`` and ``cache``.
Each ``RobotsRule`` names one user agent or several, the paths it allows and disallows, and a crawl delay, and a bare string counts as one value.

.. code-block:: python
   :caption: config/robots.py

   from next.seo import RobotsRule

   cache = 3600
   sitemaps = ["https://cdn.notes.example/sitemap-news.xml"]

   rules = [
       RobotsRule(disallow=["/search/", "/account/"]),
       RobotsRule(user_agent=("GPTBot", "ClaudeBot"), disallow="/"),
   ]

The view renders one block per group, the ``User-agent`` lines first, then ``Allow``, ``Disallow``, and ``Crawl-delay``, with a blank line between groups, and the ``Sitemap:`` lines last.
A group with neither ``allow`` nor ``disallow`` writes an empty ``Disallow:``, which allows everything explicitly, and an empty module answers ``User-agent: *`` with an empty ``Disallow:``.
The response is ``text/plain; charset=utf-8``.

.. code-block:: text
   :caption: GET /robots.txt

   User-agent: *
   Disallow: /search/
   Disallow: /account/

   User-agent: GPTBot
   User-agent: ClaudeBot
   Disallow: /

   Sitemap: https://notes.example/sitemap.xml
   Sitemap: https://cdn.notes.example/sitemap-news.xml

``RobotsRule`` validates on construction and raises ``RobotsRuleError`` for an agent that is no token, a path that does not start with ``/`` or ``*``, carries a space, a control character, or ``#``, or holds ``$`` before its end, and a crawl delay that is no finite number of seconds from 0.
A module that raises at import keeps the route answering 503 with ``Retry-After`` and ``manage.py check`` reports the reason, as it reports a ``rules``, ``sitemaps``, or ``cache`` of the wrong shape.
A module that raises at import answers 503 on every site, open or closed, since a 404 would read as no restriction at all.
A ``ROBOTS`` value that is no dotted path is :checkcode:`next.conf.E005`, and a module that is not found is :checkcode:`next.conf.E004`.

Rules and sitemaps per request
------------------------------

``rules`` and ``sitemaps`` may be callables, resolved through dependency injection with the request on every uncached response, for rules that depend on the host.

.. code-block:: python
   :caption: config/robots.py

   from django.http import HttpRequest

   from next.seo import RobotsRule

   def rules(request: HttpRequest) -> list[RobotsRule]:
       groups = [RobotsRule(disallow="/search/")]
       if request.get_host().startswith("beta."):
           groups.append(RobotsRule(disallow="/"))
       return groups

   def sitemaps(request: HttpRequest) -> list[str]:
       return [f"https://{request.get_host()}/sitemap-news.xml"]

The module is read by the dependency resolver, so it keeps ``from __future__ import annotations`` out.
A callable that raises answers 503 with ``Retry-After``, see :ref:`topics-failure-containment`.
The checks read a static ``rules`` list alone, so a callable's groups are never compared against the sitemap.

The Sitemap lines
-----------------

The project's own ``Sitemap:`` line is written while the request is served a sitemap, and the ``sitemaps`` the module lists follow it.
Its URL is absolute and built on ``site_origin(request)`` of :doc:`site`, followed by the path of the sitemap route.
The path is reversed in the namespace the request reached the robots route through, so a robots served from ``include("next.seo.urls")`` names a sitemap under the same include.
A listed URL is an absolute ``http`` or ``https`` URL on one line.

Blocking AI crawlers
--------------------

AI vendors name their crawlers by what they fetch for, training, search, or a fetch a user asked for, and each one reads its own ``User-agent`` group.
A project that keeps the training crawlers out while answer engines may still cite it lists the training agents in one rule.

.. code-block:: python
   :caption: config/robots.py

   from next.seo import RobotsRule

   AI_TRAINING = ("GPTBot", "ClaudeBot", "Google-Extended", "Applebot-Extended", "Meta-ExternalAgent", "CCBot")

   rules = [
       RobotsRule(disallow="/search/"),
       RobotsRule(user_agent=AI_TRAINING, disallow="/"),
   ]

Vendors add agents over time, so the tuple belongs to the project and follows the vendors' own documentation.

A site closed to search
-----------------------

A site that ``INDEXABLE`` closes still serves the groups the module declares and the ``sitemaps`` it lists.
The framework's own ``Sitemap:`` line is written only while the request is served a sitemap, and a closed site serves none.
The framework writes no ``Disallow`` the project did not declare.
A crawler must fetch a page to read its ``noindex``, so a closed site that answered ``Disallow: /`` would keep the directive unread.
The response carries ``X-Robots-Tag: noindex, nofollow`` like every other successful response of a closed site, which keeps the file itself out of the results.

Without a module, ``/robots.txt`` answers 404, which RFC 9309 reads as no restriction, and a closed site that wants to publish rules declares the module.
Under the ``"auto"`` rule, a site that only ``DEBUG`` closes answers as an open one, with its sitemap line, under the same header.

No Disallow from noindex
------------------------

A page that declares ``"robots": {"index": False}`` is not added to ``Disallow``.
``Disallow`` stops the fetch, and a crawler that never fetches the page never sees the ``noindex`` inside it, so a page linked from elsewhere stays in the index under its URL.
A private area therefore keeps its ``noindex`` and stays crawlable, and ``manage.py check`` reports a ``Disallow`` that covers a ``noindex`` page, :checkcode:`next.seo.W017`.
Every page of a site ``INDEXABLE`` closes at check time counts as ``noindex``, so a ``Disallow`` of a ``*`` group that covers a page of a closed site is reported too.
A site that only ``DEBUG`` closes under ``"auto"`` serves its robots as an open site does, so its pages count by their own metadata.
The checks also report the opposite mistake, a ``Disallow`` covering a URL the sitemap lists or the sitemap address itself.
Both checks read only the groups that name ``*``, since a crawler named in a group of its own follows that group alone, so a group that keeps AI crawlers out of the whole site warns about nothing.

A static file before the route
------------------------------

A static file server answers its files before the URL resolver runs.
A ``robots.txt``, ``sitemap.xml``, or ``sitemap-<slug>.xml`` at the top of ``WHITENOISE_ROOT`` answers its address in place of the mounted route, and :checkcode:`next.seo.W018` reports the file.
The check reads the ``WHITENOISE_ROOT`` setting and the file system alone.
A CDN or a proxy that answers ``/robots.txt`` before Django is out of reach of any check, so the deploy checklist asks to compare the body of ``/robots.txt`` on the deployed host with the response of the test client, see :doc:`/content/deployment/checklist`.
A byte-for-byte ``robots.txt`` belongs to the static file server, and a project that wants one serves it there and leaves ``SEO["ROBOTS"]`` unset.

A private app on a public host
-------------------------------

A host can serve a public static site next to a private next.dj app.
The app mounts under a prefix and stays out of search, while the host publishes the rules of the whole origin.

.. code-block:: python
   :caption: config/urls.py

   from django.urls import include, path

   urlpatterns = [
       path("", include("next.seo.urls")),
       path("admin-panel/", include("next.urls")),
   ]

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "SITE": {"URL": "https://notes.example", "INDEXABLE": False},
       "SEO": {"ROBOTS": "config.robots"},
   }

   WHITENOISE_ROOT = BASE_DIR / "public"

   MIDDLEWARE = [
       "django.middleware.security.SecurityMiddleware",
       "whitenoise.middleware.WhiteNoiseMiddleware",
       "next.site.middleware.RobotsHeaderMiddleware",
       "django.contrib.sessions.middleware.SessionMiddleware",
       "django.middleware.common.CommonMiddleware",
   ]

.. code-block:: python
   :caption: config/robots.py

   from next.seo import RobotsRule

   sitemaps = ["https://notes.example/sitemap-site.xml"]

   rules = [RobotsRule(user_agent=("GPTBot", "ClaudeBot"), disallow="/")]

- ``include("next.seo.urls")`` at the root of the URLconf serves ``/robots.txt`` at the root of the host, and ``include("next.urls")`` under a prefix keeps the pages there.
- ``INDEXABLE`` is ``False``, so every page and every response the middleware passes carries ``noindex, nofollow``, and ``/sitemap.xml`` answers 404.
- ``SEO["ROBOTS"]`` publishes the host rules, which the closed site still serves.
- No ``*`` group disallows ``/admin-panel/``, since a crawler must fetch a page to read its ``noindex``, see :checkcode:`next.seo.W017`.
- The static site lives in ``WHITENOISE_ROOT`` without its own ``robots.txt``, since the file would answer before the route, see :checkcode:`next.seo.W018`.
- The sitemap of the static site is named through ``sitemaps`` of the module.
- ``RobotsHeaderMiddleware`` stands below the static file middleware in ``MIDDLEWARE``, so the middleware answers a static file before the header is stamped and the public static site gets no ``noindex``.

See also
--------

.. seealso::

   :doc:`sitemaps` for the document the ``Sitemap:`` line points at.
   :doc:`site` for the closed site and the header middleware.
   :doc:`quickstart` for the first robots file of a site.
   :doc:`/content/ref/seo` for ``RobotsRule`` and the ``next.seo.urls`` include.
   :repo:`wiki <tree/main/examples/wiki>` for a ``config/robots.py`` that keeps AI training crawlers out of the whole site.
   :repo:`shortener <tree/main/examples/shortener>` for a ``config/robots.py`` that keeps crawlers off the redirect URLs.
   :repo:`admin <tree/main/examples/admin>` for a private app that publishes the rules of its host.
