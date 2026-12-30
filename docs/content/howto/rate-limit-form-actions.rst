.. _howto-rate-limit-form-actions:

Rate limit form actions
=======================

Problem
-------

A form action answers as many POSTs as a client sends, and a login, signup, or contact form draws clients that send thousands.
The framework ships no throttling of its own on ``/_next/form/<uid>/``, see :doc:`/content/security/actions`.

Solution
--------

Count the submissions of each client per action in a form action backend and answer 429 past a limit.
Put a coarser limit on the proxy in front of every ``/_next/`` endpoint, which also bounds the requests the backend never counts.

Walkthrough
-----------

Count submissions in the backend
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python
   :caption: notes/backends.py

   from typing import Any

   from django.core.cache import caches
   from django.http import HttpRequest, HttpResponse, HttpResponseBase

   from next.forms import RegistryFormActionBackend

   class RateLimitedBackend(RegistryFormActionBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           options = (config or {}).get("OPTIONS", {})
           self.limit = options.get("LIMIT", 10)
           self.window = options.get("WINDOW", 60)
           self.cache_alias = options.get("CACHE_ALIAS", "default")

       def dispatch(self, request: HttpRequest, uid: str) -> HttpResponseBase:
           if self.over_limit(request, uid):
               return HttpResponse(status=429, headers={"Retry-After": str(self.window)})
           return super().dispatch(request, uid)

       def over_limit(self, request: HttpRequest, uid: str) -> bool:
           return self.hit(f"form-rate:{uid}:{self.client(request)}", self.limit)

       def hit(self, key: str, limit: int) -> bool:
           cache = caches[self.cache_alias]
           cache.add(key, 0, timeout=self.window)
           try:
               return cache.incr(key) > limit
           except ValueError:
               cache.set(key, 1, timeout=self.window)
               return False

       def client(self, request: HttpRequest) -> str:
           if request.user.is_authenticated:
               return f"user:{request.user.pk}"
           return f"addr:{request.META['REMOTE_ADDR']}"

The key joins the UID of the action with the client, so every action keeps a budget of its own, and ``self.action_name(uid)`` names the action for a budget per name.
A signed-in user counts by account and an anonymous one by address.
The ``ValueError`` branch starts a new window when the key expired between ``add`` and ``incr``.
The 429 carries ``Retry-After``, and the client runtime holds its polls, zone refreshes, and prefetches back for that time, five minutes at most, and a random extra on top.

Register the backend in place of the default one.

.. code-block:: python
   :caption: config/settings.py, the added keys

   NEXT_FRAMEWORK = {
       "FORM_ACTION_BACKENDS": [
           {
               "BACKEND": "notes.backends.RateLimitedBackend",
               "OPTIONS": {"LIMIT": 10, "WINDOW": 60, "CACHE_ALIAS": "default"},
           },
       ]
   }

The count holds under the conditions below.

- The cache alias names a cache every process shares, such as Redis or Memcached, because a ``LocMemCache`` counts per process.
- Behind a reverse proxy ``REMOTE_ADDR`` holds the address of the proxy, so the project sets it from the header that proxy writes and discards a value the client sent, or every anonymous visitor shares one budget.
- The dispatch view checks the CSRF token before it calls ``dispatch``, so the backend counts only requests that carry a valid token, and the proxy limit below bounds the rest.
- A repeat of a form counts as well, although it runs no action, because the backend sees it before the guard of :ref:`topics-forms-actions-repeats`.
  That guard is no limit on its own, since a client draws as many numbers as it likes.

See :doc:`write-a-form-action-backend` for the other hooks a backend overrides.

.. _howto-rate-limit-form-actions-username:

Budget a login per username
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Credential stuffing spreads the attempts on one account over many addresses, so each address stays under its own budget.
A login form adds a second budget keyed on the submitted username, which every address shares.

.. code-block:: python
   :caption: accounts/backends.py

   import hashlib
   from typing import Any

   from django.http import HttpRequest
   from notes.backends import RateLimitedBackend

   class LoginRateLimitedBackend(RateLimitedBackend):
       def __init__(self, config: dict[str, Any] | None = None) -> None:
           super().__init__(config)
           self.name_limit = (config or {}).get("OPTIONS", {}).get("NAME_LIMIT", 30)

       def over_limit(self, request: HttpRequest, uid: str) -> bool:
           over = super().over_limit(request, uid)
           username = request.POST.get("username", "").strip().casefold()
           if username and self.action_name(uid) == "login_form":
               digest = hashlib.sha256(username.encode()).hexdigest()
               over = self.hit(f"form-rate:{uid}:name:{digest}", self.name_limit) or over
           return over

It registers the way ``RateLimitedBackend`` does, with ``NAME_LIMIT`` beside the other ``OPTIONS``.
The digest keeps the key short and free of the characters Memcached refuses.
Every address can spend the budget of a username, so a client that knows a name can lock its owner out for one window.
``NAME_LIMIT`` therefore stays above the address budget, and the window stays short.

Limit the endpoints at the proxy
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The framework serves its endpoints under ``/_next/``, the action dispatch at ``/_next/form/<uid>/``, the CSRF token at ``/_next/csrf/``, see :doc:`/content/ref/csrf`, and the route table at ``/_next/routes/<digest>/``, see :doc:`/content/ref/router`.
A zone request and a client-side navigation travel the URL of their page, so a limit on the prefix leaves page traffic alone.

.. code-block:: nginx
   :caption: nginx.conf

   limit_req_zone $binary_remote_addr zone=next_endpoints:10m rate=5r/s;

   server {
       location /_next/ {
           limit_req zone=next_endpoints burst=20 nodelay;
           limit_req_status 429;
           proxy_pass http://app;
       }
   }

The proxy limit is per address and blind to the action, so it stays loose enough for a busy page and leaves the budget of each action to the backend.

Verification
------------

Post one submission past the limit and expect 429, with the backend configured as above and the ``create_note_form`` of :doc:`/content/intro/tutorial04`.

.. code-block:: python
   :caption: tests/test_rate_limit.py

   from django.contrib.auth import get_user_model
   from django.core.cache import caches

   from next.testing.client import NextClient

   def test_submission_past_the_limit_is_refused(db) -> None:
       caches["default"].clear()
       client = NextClient()
       client.force_login(get_user_model().objects.create_user("writer"))
       data = {"title": "Note", "body": ""}
       for _ in range(10):
           client.post_action("create_note_form", data, origin="/")
       response = client.post_action("create_note_form", data, origin="/")
       assert response.status_code == 429
       assert response.headers["Retry-After"] == "60"

The signed-in user counts by account, and the origin names the index page that renders the form.

See also
--------

.. seealso::

   :doc:`write-a-form-action-backend` for the backend hooks and their registration.
   :ref:`ref-forms-overridable-surface` for the members a backend subclass overrides.
   :doc:`/content/security/overview` for the rest of the attack surface of the endpoints.
