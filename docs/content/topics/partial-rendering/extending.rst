.. _topics-partial-rendering-extending:

Extending the protocol
======================

The protocol is closed by design.
The server authors every verb and the client never invents one, so a page cannot be asked to do anything the server did not name.
Seams open that protocol to an application without forking the runtime.
A custom verb, a server-pushed context value, and a server-fired event each ride the same envelope and the same apply pipeline as the built-ins.
A reads declaration tells a zone render what context a third-party tag needs.
Another seam replaces the wire format itself with a protocol backend of the project's own.
Every name these seams use is documented under :doc:`/content/ref/index`, mainly in :doc:`/content/ref/partial` and :doc:`/content/ref/client`, so each one is public API as :doc:`/content/misc/project-status` defines it.

.. contents::
   :local:
   :depth: 1

A custom verb
-------------

A verb beyond the built-in set is registered on both sides.
The server registers the name and the client supplies the handler.
A registered name earns the generic ``op()`` channel on the builder, so the typed methods stay the only authors of the built-in verbs.
``register_patch_op`` raises ``BuiltinPatchOpError`` for a built-in verb name, because the client applies the built-in verb and a custom handler under that name would never run.
``manage.py check`` reads the registered names and reports :checkcode:`next.partial.E010` for a name that is not a valid verb token.
An unregistered verb fails at runtime with ``UnknownPatchOpError``.

Register the name once on the server.

.. code-block:: python
   :caption: dashboard/page.py

   from dashboard.forms import GoalForm
   from django.http import HttpRequest, HttpResponse

   from next import action
   from next.forms.markers import DForm
   from next.partial import Patches, register_patch_op

   register_patch_op("confetti")


   @action("save_goal", form_class=GoalForm)
   def save_goal(request: HttpRequest, form: DForm[GoalForm]) -> HttpResponse:
       """Save the goal and rain confetti on every watching tab."""
       form.save()
       return Patches(request).op("confetti", count=80).toast("Goal reached").response()

``register_patch_op`` runs at import, so a page module or an app ``ready`` hook is a natural home.
``op(name, **payload)`` emits the verb with an open payload the handler reads on the client.
A payload key may be anything except the structural keys ``op``, ``target``, and ``html``, which raise ``ReservedPatchKeyError``.
An unregistered name raises ``UnknownPatchOpError`` and a built-in name raises ``BuiltinPatchOpError``, so a typo fails loudly rather than reaching a client that cannot handle it.

Supply the handler on the client through a co-located asset.

.. code-block:: javascript
   :caption: static/dashboard/confetti.js

   import { burst } from "./confetti-lib.js";

   Next.partial.defineOp("confetti", (patch, ctx) => {
     burst(patch.count ?? 50);
     ctx.dispatch("confetti", { count: patch.count });
   });

The handler receives the patch and an apply context.
The patch carries the payload fields the server authored, here ``patch.count``.
The context exposes ``dispatch`` for an event on the ``Next.on`` bus, ``mergeContext`` for a context merge, and ``root`` for the document.
It also exposes ``dev`` for the runtime's dev mode, which follows Django ``DEBUG`` and is described in :ref:`ref-partial-protocol-dev`.
Registering the handler at load time is safe, because ``defineOp`` records a handler rather than scanning the DOM.

The envelope carries the custom verb beside the built-ins.

.. code-block:: json
   :caption: response body

   {
     "version": "9f3c2e1b",
     "ops": [
       {"op": "confetti", "count": 80},
       {"op": "toast", "text": "Goal reached", "variant": "info"}
     ]
   }

Without the runtime the mutation falls back to the full ``POST`` then ``303`` then ``GET`` cycle and the custom verb never ships, so a custom verb is an enhancement, never the only path to a result.

Pushing context
---------------

The ``context`` verb merges named values into ``window.Next.context`` and fires ``context-updated``.
A value is pushed by the name of a registered ``serialize=True`` provider on the origin page, so the wire carries plain data the same serializer produced on the full render.
The examples of this section share one ``cart/page.py``, and ``Cart`` stands for a model of the project with a ``for_request()`` lookup scoped to the visitor.

.. code-block:: python
   :caption: cart/page.py

   from cart.models import Cart
   from django.http import HttpRequest, HttpResponse

   from next import action, context
   from next.partial import Patches

   @context("cart_count", serialize=True)
   def cart_count(request: HttpRequest) -> int:
       """Expose the cart size to the client context."""
       return Cart.for_request(request).count


   @action("add_to_cart")
   def add_to_cart(request: HttpRequest) -> HttpResponse:
       """Add the item and push the new cart count to the client."""
       cart = Cart.for_request(request)
       cart.add(request.POST["sku"])
       return Patches(request).context(cart_count=cart.count).response()

A name that is not a ``serialize=True`` provider of the origin page raises ``UnknownContextNameError``, so the verb cannot smuggle an arbitrary value past the provider contract.
The reserved keys of the init payload, ``$csrf``, ``$dev``, ``$chunks``, ``$realtime``, ``$scripts``, ``$consent``, ``$stream``, ``$version``, ``$protocol``, and ``$router``, raise ``ReservedContextKeyError`` whether or not the origin page registered them, symmetric to ``event()`` refusing a framework-owned event name.
The ``$`` namespace therefore stays the framework's on a patch as it is on a full render.
A page that registers such a name loses that value on the full render too, so no patch has anything to update, see :doc:`/content/topics/assets/js-context`.

Read the merged value on the client through ``Next.context`` and react to the merge through ``context-updated``.
The event payload carries the whole merged store in ``context`` and the keys of the delta in ``changed``, so a listener filters on ``changed`` instead of re-reading every value.

.. code-block:: javascript
   :caption: static/cart/badge.js

   Next.on("context-updated", ({ context, changed }) => {
     if (!changed.includes("cart_count")) return;
     document.querySelector("[data-cart-badge]").textContent =
       String(context.cart_count);
   });

A zone morph carries the context of its render on its own.
``morph(zone=...)`` in a handler, the re-render of an invalid form in a zone, and the success funnel of a zoned form follow the morph with the same ``context`` op a zone GET sends, the ``serialize=True`` values of the origin page and of the components the zone rendered.
The client applies it through the same ``context-updated``, so an island next to the zone sees the state the server re-rendered, an error re-render included.

.. code-block:: python
   :caption: cart/page.py, added below add_to_cart

   @action("remove_from_cart")
   def remove_from_cart(request: HttpRequest) -> HttpResponse:
       """Re-render the cart zone, with the badge count riding along."""
       cart = Cart.for_request(request)
       cart.remove(request.POST["sku"])
       return (
           Patches(request)
           .morph(zone="cart", context={"cart_count": cart.count})
           .response()
       )

``context=`` takes a mapping of ``serialize=True`` provider names, validated as ``context()`` validates them and merged over the zone delta in one op, for a value the handler holds fresher than the provider computed.
``context=False`` keeps the morph alone.
The validate pass of a form morphs its zone with ``context=False``, so an island does not re-render on every keystroke.
A foreign-page morph, ``morph(zone=, page=)``, sends no context op, because the client context belongs to the origin page.

A stream source cannot build a ``context`` patch, because it has no page-render origin to read a provider value from.
A stream that needs to push fresh context drives a ``refresh`` instead, and the re-fetched zone delivers the new context through its own render, see :doc:`sse`.

A value the zone template reads rather than a client listener rides the render context instead of the client one.
``morph(zone=, overrides=)`` merges a mapping into the context the zone renders under, so a handler binds a value it computed without registering a provider for it.

.. code-block:: python
   :caption: cart/page.py, added below remove_from_cart

   @action("apply_coupon")
   def apply_coupon(request: HttpRequest) -> HttpResponse:
       """Re-render the cart zone with the coupon already applied."""
       cart = Cart.for_request(request)
       cart.apply_coupon(request.POST["code"])
       return Patches(request).morph(zone="cart", overrides={"cart": cart}).response()

The mapping wins over the providers of the same names for that render only, and it reaches the zone body alone rather than the whole page.

Firing an event
---------------

The ``event`` verb dispatches a ``CustomEvent`` on the document and the ``Next.on`` bus.
It is the seam for a server-authored signal that no morph expresses, a notification an existing widget already listens for.

.. code-block:: python
   :caption: orders/page.py

   from django.http import HttpRequest, HttpResponse
   from orders.forms import OrderForm

   from next import action
   from next.forms.markers import DForm
   from next.partial import Patches

   @action("place_order", form_class=OrderForm)
   def place_order(request: HttpRequest, form: DForm[OrderForm]) -> HttpResponse:
       """Place the order and signal the analytics island."""
       order = form.save()
       return (
           Patches(request)
           .event("order-placed", {"id": order.pk, "total": str(order.total)})
           .toast("Order placed", variant="success")
           .response()
       )

Consume it with a delegated document listener or the ``Next.on`` bus.

.. code-block:: javascript
   :caption: static/orders/analytics.js

   document.addEventListener("order-placed", (event) => {
     analytics.track("purchase", event.detail);
   });

The ``toast`` verb appends a text item to the first ``[data-next-toasts]`` tray the runtime finds top layer down, and the runtime builds a tray of its own only when the page renders none.
A project that wants its own notification surface renders that tray where the toasts belong, in a layout or inside a modal.
A project that renders notifications itself listens for ``next:toast``, which fires once the item is in its tray, and hides the tray with CSS.

.. _topics-partial-rendering-extending-reads:

Declaring the reads of a template tag
-------------------------------------

A zone render runs only the context callables its zones read, see :ref:`topics-context-zone-render`.
The analysis knows the built-in Django tags and the tags of next.dj.
A tag of another library may read any name, so a zone that holds it runs every callable of the page, and ``manage.py check`` reports :checkcode:`next.partial.W008` for its class.
A simple tag that takes the context counts the same, since its function reads the context directly.

``register_node_reads(key, reader)`` of ``next.reads`` declares what such a tag reads, see :ref:`ref-utils-reads`.
``key`` is a node class, which answers for its subclasses as well, or the function a ``simple_tag``, a ``simple_block_tag``, or an ``inclusion_tag`` compiles from.
``reader`` takes the node and the running ``Reading`` and returns a ``Reads`` of the names the node reads, its child node lists left to the walk.
``own_reads`` returns the variables of the arguments the node holds, the whole read of a tag that reads nothing beyond them.

.. code-block:: python
   :caption: shop/templatetags/cart.py

   from django import template
   from django.template import Context

   register = template.Library()

   @register.simple_tag(takes_context=True)
   def cart_badge(context: Context, size: str = "sm") -> str:
       return f"{len(context['cart'])} items"

.. code-block:: python
   :caption: shop/apps.py

   from django.apps import AppConfig
   from django.template import Node
   from shop.templatetags.cart import cart_badge

   from next.reads import Reading, Reads, own_reads, register_node_reads

   def cart_badge_reads(node: Node, reading: Reading) -> Reads:
       """Return what the cart badge reads, its arguments and the cart."""
       return own_reads(node, reading) | Reads(frozenset({"cart"}))


   class ShopConfig(AppConfig):
       name = "shop"

       def ready(self) -> None:
           register_node_reads(cart_badge, cart_badge_reads)

Register the reads in ``AppConfig.ready()``, before the first render analyses a template.
A reader of a tag that renders a template of its own adds ``reading.template(template)``, the read of that template, which the running read walks once.
A declaration that leaves out a name the tag reads makes a zone render skip the callable of that key.
Under ``DEBUG`` or ``NEXT_FRAMEWORK["STRICT_LOADING"]`` the read then raises ``UndeclaredReadError`` naming the key and the callable, see :doc:`/content/ref/partial`.

Replacing the wire format
-------------------------

The seams above extend the envelope from inside.
The wire format itself is replaced rather than extended, and the replacement is a protocol backend, one of the backend families :doc:`/content/topics/extending` lists beside the seams of every other subsystem.
Subclass ``PartialProtocolBackend`` for a format of its own, or the shipped ``JsonPartialProtocolBackend`` to keep its serialization and change one part of it, then install the subclass as the single entry of ``PARTIAL_BACKENDS``, see :doc:`/content/ref/partial-protocol` for that settings rule.

The example below keeps compact JSON and wraps it in an object of its own, which is the smallest change a format can make.

.. code-block:: python
   :caption: wire/backends.py

   import json

   from next.partial import Envelope, JsonPartialProtocolBackend

   class WrappedJsonBackend(JsonPartialProtocolBackend):
       """Carry every envelope inside a versioned wrapper object."""

       content_type = "application/vnd.example.patches+json"

       def serialize_envelope(self, envelope: Envelope) -> bytes:
           payload = {"wire": 1, "envelope": envelope.as_dict()}
           return json.dumps(payload, separators=(",", ":")).encode("utf-8")

       def deserialize_envelope(self, body: bytes) -> Envelope:
           return Envelope.from_dict(json.loads(body.decode("utf-8"))["envelope"])


.. code-block:: python
   :caption: settings.py

   NEXT_FRAMEWORK = {
       "PARTIAL_BACKENDS": [
           {"BACKEND": "wire.backends.WrappedJsonBackend", "OPTIONS": {}},
       ],
   }

``content_type`` is stamped on every patch response and is the marker the runtime keys on, so the client learns the new type through a ``Next.partial.parseHook`` registered for it, see :doc:`/content/ref/client`.
``serialize_envelope`` and ``deserialize_envelope`` are inverses, because a reader such as the test-client helper parses a response through the backend that wrote it.
The constructor receives the whole ``PARTIAL_BACKENDS`` entry and exposes its ``OPTIONS`` mapping through ``self.options``, so a format of its own reads its own keys there.

A topic stream frames each message through ``stream_data(envelope, meta)``, where ``meta`` is a ``StreamMeta`` of ``server_time``, ``topic``, ``epoch``, and ``seq``.
The base class builds the SSE frame from it, so a codec overrides this one method for both transports.
The example overrides ``stream_data`` to put the metadata where its parse hook reads it.
The ``PARTIAL_BACKENDS`` entry then names ``wire.streaming.StreamingWrappedJsonBackend`` in place of the first class.

.. code-block:: python
   :caption: wire/streaming.py, carrying stream metadata

   import json

   from wire.backends import WrappedJsonBackend

   from next.partial import Envelope, StreamMeta

   class StreamingWrappedJsonBackend(WrappedJsonBackend):
       """Carry the stream metadata inside the same wrapper."""

       def stream_data(self, envelope: Envelope, meta: StreamMeta) -> str:
           payload = {"wire": 1, "envelope": envelope.as_dict(), "meta": meta.as_dict()}
           return json.dumps(payload, separators=(",", ":"))

Every SSE frame reaches ``Next.partial.parseHook`` registered for the backend's ``content_type``.
A WebSocket ``patches`` frame reaches it too when its ``data`` is text.
The stock ``JsonPartialProtocolBackend`` sends an object instead and skips the hook, but only with the stock ``content_type``.
A backend whose ``stream_data`` returns text sends that text unchanged, as the ``data:`` lines of the SSE frame and as the ``data`` of the WebSocket frame, so a non-JSON format works on both transports.
The hook must return the regular patch envelope with ``topic``, ``epoch``, ``seq``, and ``server_time`` beside it, so the runtime can apply the patches, detect gaps and epoch changes, and keep topic listeners informed.

The ``next-hello``, ``next-skip``, and ``next-end`` control frames are a fixed JSON schema that the client parses without the hook.
``sse_hello``, ``sse_skip``, and ``sse_end`` exist on the backend for completeness, and a backend leaves them alone, since a re-encoded control frame silently disables gap recovery.

A backend that leaves ``stream_data`` unimplemented earns :checkcode:`next.partial.E022` at ``manage.py check``, see :doc:`/content/ref/system-checks`.
Left unfixed, a backend without ``stream_data`` stays abstract, and the first request that reads the protocol backend through ``partial_backend_manager.get()`` raises ``AbstractBackendError`` naming ``stream_data``.

See :doc:`/content/ref/partial` for the ``PartialProtocolBackend`` API.

See also
--------

.. seealso::

   :doc:`/content/ref/partial-protocol` for the verbs, the lifecycle events, and the backend settings.
   :doc:`/content/ref/client` for the runtime surface the client half of a seam is written against.
   :doc:`co-located-js` for keeping the handler alive across a morph.
   :doc:`sse` for why a stream pushes ``refresh`` rather than ``context``.
   :doc:`/content/ref/partial` for the Python API of ``register_patch_op`` and ``Patches``.
   :doc:`/content/topics/extending` for the backends, registries, signals, and ports of the whole framework.
