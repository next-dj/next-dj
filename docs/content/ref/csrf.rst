.. _ref-csrf:

CSRF delivery reference
=======================

Module summary
--------------

``next.csrf`` decides where a rendered page puts its CSRF token and serves the ``/_next/csrf/`` endpoint the runtime fetches a deferred token from.
It is a flat, cross-area module, so ``next.pages``, ``next.forms``, ``next.assets``, and ``next.partial`` read it without importing each other.

Delivery modes
--------------

``CsrfDelivery`` names the modes of the ``CSRF_DELIVERY`` setting, which :doc:`settings` describes, and ``csrf_delivery()`` answers the configured one and raises :exc:`~django.core.exceptions.ImproperlyConfigured` for a value that names none.
``delivery_mode`` is the predicate that tells whether a ``CSRF_DELIVERY`` value names a mode, the one the setting check asks too.
``document_csrf(request, streams=...)`` answers the ``$csrf`` of a rendered page.
Under ``AUTO`` a render that read no token, which ``token_minted(request)`` tells, names the endpoint, and a streamed page always embeds the token.

A deferred render leaves the hidden field out of ``{% form %}``, and ``$csrf`` carries ``{"header": ..., "url": ...}`` in place of ``{"header": ..., "token": ...}``.
The runtime fetches the token from ``url`` before the first unsafe request, and Django reads it from the header, so the form posts with a valid token.
``csrf_url()`` reverses ``next:csrf``, and where ``next.urls`` is itself the active URLconf, without a namespace, it reverses ``csrf_view`` itself, so a project pattern named ``csrf`` is never taken for the endpoint.
The address is reversed once per URLconf, script prefix, and language, and again after the routes change.
When the URLconf of the request does not route the endpoint, ``csrf_payload`` embeds the token after all, so forms still post, see :ref:`topics-failure-containment`.
A payload naming the endpoint also names ``CSRF_COOKIE_NAME`` under ``cookie`` while neither ``CSRF_COOKIE_HTTPONLY`` nor ``CSRF_USE_SESSIONS`` holds, and the runtime then sends the cookie it reads in the CSRF header and asks the endpoint only when the cookie is absent, once per page.
:checkcode:`next.pages.E039` reports the missing route at startup, for each served URLconf with a page whose token may be deferred.
``defer_token`` marks the request, ``token_deferred`` reads the mark, and a framework settings reload drops the memoised mode and endpoint address.
``memoised_nonce`` and ``memoise_nonce`` read and store the nonce memo of a request, which ``UNSET`` marks as not resolved yet and ``None`` as resolved to no nonce.
``nonce_minted(request)`` answers whether the render minted a CSP nonce, read off that memo for the framework's nonce, off the public ``request.csp_nonce`` of django-csp, and off the ``LazyNonce`` that ``get_nonce`` of Django's CSP middleware answers, each truthy once evaluated, so the response path makes such a page private without importing ``next.assets``.
``django_nonce_getter()`` answers that ``get_nonce``, typed as ``NonceResolver``, or ``None`` on a Django before 6.0.
``CSRF_USE_SESSIONS = True`` reads the session on every render, so every shared page is sent with ``Cache-Control: private`` whatever the mode, and ``manage.py check`` warns about it.

.. automodule:: next.csrf
   :members: CsrfDelivery, csrf_delivery, delivery_mode, csrf_header_name, csrf_payload, csrf_token_payload, csrf_url, defer_token, document_csrf, token_deferred, CSRF_URL_NAME, memoised_nonce, memoise_nonce, nonce_minted, NonceResolver, django_nonce_getter, csrf_view, token_contract, require_token_contract, token_secret, token_minted, secret_changed, seed_secret, carry_token

The header name
---------------

``csrf_header_name()`` is the one derivation of the header a client sends the token in, read by the ``$csrf`` payload, the token endpoint, and the request tunnel of a WebSocket.
Django reads the token under ``request.META[settings.CSRF_HEADER_NAME]``, and a request header reaches ``META`` only under the ``HTTP_`` prefix, so ``"HTTP_X_CSRFTOKEN"`` answers ``X-Csrftoken``.
A value without the prefix names no header, the function answers ``None``, every payload leaves ``header`` out, and the runtime then posts without a token header.
:checkcode:`next.apps.E004` reports such a value.

The token state of a request
----------------------------

Django keeps what a token read left on a request under the undocumented ``META`` keys ``CSRF_COOKIE`` and ``CSRF_COOKIE_NEEDS_UPDATE``.
``next.csrf`` is the only module that names them, and every other area asks through the functions below.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Function
     - Answer
   * - ``token_secret(request)``
     - The CSRF secret the request holds, ``None`` before one was read or made.
   * - ``token_minted(request)``
     - Whether a token was read on the request, which stays true once ``CsrfViewMiddleware`` sent the cookie.
   * - ``secret_changed(request)``
     - Whether the response sets a secret other than the one the request brought.
   * - ``seed_secret(request)``
     - Makes the secret parallel jobs share without asking the response to send the cookie.
   * - ``carry_token(source, target)``
     - Copies the state a render of ``source`` left onto ``target``, whose response sets the cookie.

A page in a shared cache stays private by ``token_minted``, so a Django release that renamed either key would send a tokened page to a CDN.
``token_contract()`` calls ``get_token`` on a probe request once per process and answers the problem when either key is missing.
:checkcode:`next.apps.E003` reports it at check time, and ``require_token_contract()`` raises ``ImproperlyConfigured`` with the same text when ``SharedCacheGuardMiddleware`` loads, where no system check runs.

The token endpoint
------------------

``csrf_view`` answers ``GET`` and ``HEAD`` at ``/_next/csrf/``, named ``next:csrf``, with ``{"header": ..., "token": ...}`` and a freshly masked token.
A method other than ``GET`` or ``HEAD`` answers 405.
A request without ``X-Next-Request: 1`` answers 400, since the custom header forces a CORS preflight no other site passes, and a ``Sec-Fetch-Site`` header other than ``same-origin`` answers 403.
The response carries the headers :func:`~django.utils.cache.add_never_cache_headers` sets, ``Cache-Control: max-age=0, no-cache, no-store, must-revalidate, private`` and an ``Expires`` in the past, then ``Vary: Cookie``, ``X-Content-Type-Options: nosniff``, ``Cross-Origin-Resource-Policy: same-origin``, and ``X-Robots-Tag: noindex``.
The endpoint reads the token through :func:`~django.middleware.csrf.get_token`, so it works with ``CSRF_USE_SESSIONS`` and ``CSRF_COOKIE_HTTPONLY`` alike.

See also
--------

.. seealso::

   :doc:`/content/security/csrf-and-forms` for the delivery modes from the security side.
   :doc:`/content/howto/cache-pages-on-a-cdn` for lazy CSRF behind a CDN.
   :doc:`/content/topics/caching` for the shared pages that defer the token.
   :doc:`settings` for ``CSRF_DELIVERY``.
