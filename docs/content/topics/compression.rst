.. _topics-compression:

Response compression
====================

next.dj encodes a response in the content coding the client accepts.
The application compresses because a streamed page has to be compressed and flushed write by write, and a proxy that compresses often buffers the stream and hides the early shell, see `Why the application compresses`_.
One middleware compresses every buffered response, and a streamed page compresses itself so the browser decodes each chunk as it arrives.
The codecs, the middleware, and the settings are in :doc:`/content/ref/compression`, and :doc:`/content/howto/enable-response-compression` walks through turning it on.

.. contents::
   :local:
   :depth: 1

.. _topics-compression-why:

Why the application compresses
------------------------------

One layer compresses, either the application or the proxy in front of it.
The application is the better place in the cases below.

- A page streams boundaries, because the application compresses and flushes each write, while a proxy that compresses often buffers the stream and removes the early shell.
- The BREACH padding has to stay in one place, see `Opting a page out`_.
- The platform puts no configurable proxy in front of the application.

A proxy or a CDN that compresses everything and forwards each write as it arrives takes the job instead, with ``ENABLED`` set to ``False``.
The application sets ``Content-Encoding`` and ``Vary`` on what it compresses, and a proxy that finds them passes the body through.
:ref:`deployment-compression` covers both setups and the request that checks them.

What is negotiated
------------------

The client states what it decodes in ``Accept-Encoding``, and the server answers one coding or none.
The client weight decides first, and a tie goes to the server order in ``COMPRESSION["ORDER"]``.
``q=0`` excludes a coding, and an absent or empty header asks for identity.
zstd, brotli, and gzip are offered, in that order of preference.
A coding whose library is missing is left out, so a server without the brotli package answers a client that accepts both brotli and gzip with gzip.

gzip comes with the standard library, zstd from Python 3.14 and from the ``zstd`` extra below it, and brotli from the ``brotli`` extra.
``deflate`` is not shipped, and a project that needs it adds a codec of its own, see `Adding a codec`_.

Every compressed response carries ``Content-Encoding`` and ``Vary: Accept-Encoding``.
A strong ``ETag`` becomes weak, since the encoded bytes differ from the plain ones.
A response left plain for its media type, its size, or an exclusion carries no ``Vary``.
A ``HEAD`` request negotiates like ``GET`` and gets the same headers, with ``Content-Length`` dropped and the body untouched.

Buffered and streamed responses
-------------------------------

The middleware compresses a buffered response in one call, whether it is a page that arrives in one piece, a JSON answer, or any other Django view.
A small body and a media type outside ``CONTENT_TYPES`` stay plain, and a compressed body is kept only when it comes out smaller.
The patch envelope of a navigation, a zone, or an action, ``application/vnd.next.patches+json``, matches the default ``application/*+json`` entry and is compressed like any JSON answer.

A streamed page, and a partial response that streams, compresses itself, and the middleware passes such a response through untouched.
Each write is padded, compressed, and flushed, so the client decodes everything written so far and the shell is on screen before the last boundary settles.
A stream from any other view is wrapped and compressed by the middleware.
The size thresholds, the coalescing window, and the ``STREAMS`` modes are in :ref:`ref-compression-middleware` and :ref:`ref-compression-streams`.

What is left alone
------------------

A response is not compressed when compression is off or when it already carries ``Content-Encoding``.
A ``1xx``, ``204``, ``206``, or ``304`` status, a ``Content-Range``, and a file response stay plain too, and so does ``Cache-Control: no-transform`` while ``RESPECT_NO_TRANSFORM`` holds.
A media type outside ``CONTENT_TYPES`` stays plain, and so does a response the ``EXCLUDE`` callable keeps.
An event stream follows ``SSE``, and a realtime topic stream follows ``SSE_TOPICS``, off by default, since one stream interleaves content other users wrote with the subscriber's own.
A request body is never decoded, so a compressed upload cannot unpack into a decompression bomb.

A page that sets ``no-transform`` streams plain, because a streamed page negotiates after its ``Cache-Control`` is final.
Django's ``GZipMiddleware`` below Django 6.1 holds a stream until it ends, so a client that takes gzip from it receives a page assembled in one piece, see :doc:`boundaries/streaming`.

Opting a page out
-----------------

Compressing a response that holds a secret beside input an attacker controls lets the attacker learn the secret from the compressed sizes.
Django masks its CSRF token per response, and next.dj adds filler of random length to each compressed body, which adds noise to each observed size.
A gzip body carries it in the file name field of its header, as Django's ``GZipMiddleware`` does.
A body in any coding ends with a comment for HTML, XML, CSS, JavaScript, and event streams, or with blanks for JSON, see :ref:`ref-compression-breach`.
A page that renders a secret beside reflected input opts out.

.. code-block:: python
   :caption: statements/pages/statement/page.py

   from next import page

   page.compress(enabled=False)

``page.compress(enabled=False)`` keeps every response of the page plain, the full page, its stream, and its zone answers.
``page.compress(enabled=True)`` states the default.
The call binds its own page alone, and the last call of a module wins.
A value that is no bool or a call inside a function raises when the module runs, and a call outside a ``page.py`` declares nothing and is reported as :checkcode:`next.compression.E003`.
A plain Django view takes the ``no_compress`` decorator, and the ``EXCLUDE`` setting names a callable that keeps a response plain by its request.

The ``COMPRESSION`` scope
-------------------------

``NEXT_FRAMEWORK["COMPRESSION"]`` holds the settings.
``ENABLED`` switches everything on and off, and ``MIN_SIZE`` and ``CONTENT_TYPES`` choose what is compressed.
``BACKENDS`` lists the codecs, each entry with the ``LEVEL`` and ``WINDOW`` that tune it in its ``OPTIONS``, and ``ORDER`` ranks them.
``STREAMS``, ``SSE``, ``SSE_TOPICS``, ``PADDING``, and ``COALESCE`` shape the streams, and ``RESPECT_NO_TRANSFORM`` and ``EXCLUDE`` keep responses plain.
Every key, its default, and its allowed values are in :doc:`/content/ref/settings`, and the checks that report a wrong value are in :doc:`/content/ref/system-checks`.

.. _topics-compression-codec:

Adding a codec
--------------

A codec is a ``CompressionBackend`` subclass that names its content-coding token and builds one ``Compressor`` per stream.
The framework builds it with no arguments, checks ``LEVEL`` against ``levels``, and refuses a ``WINDOW`` for a codec whose ``windows`` is ``None``.
This one serves the zlib-wrapped ``deflate`` coding, which the framework does not ship, to a client that asks for it.

.. code-block:: python
   :caption: notes/codecs.py

   import zlib
   from typing import override

   from next.compression import CompressionBackend, Compressor

   class DeflateStream(Compressor):
       __slots__ = ("_stream",)

       def __init__(self, level: int) -> None:
           self._stream = zlib.compressobj(level)

       @override
       def compress(self, data: bytes) -> bytes:
           return self._stream.compress(data)

       @override
       def flush(self) -> bytes:
           return self._stream.flush(zlib.Z_SYNC_FLUSH)

       @override
       def finish(self) -> bytes:
           return self._stream.flush(zlib.Z_FINISH)

       @override
       def reset(self) -> bytes:
           return self._stream.flush(zlib.Z_FULL_FLUSH)


   class DeflateBackend(CompressionBackend):
       coding = "deflate"
       level = 6
       levels = (1, 9)

       @override
       def available(self) -> bool:
           return True

       @override
       def create(self, level: int, window: int | None, *, pad: int = 0) -> Compressor:
           return DeflateStream(level)

       @override
       def compress_once(self, data: bytes, level: int, *, pad: int = 0) -> bytes:
           return zlib.compress(data, level)

A ``BACKENDS`` list replaces the default one, so it names the shipped codecs it keeps beside the new entry, and ``ORDER`` ranks the new token.

.. code-block:: python
   :caption: config/settings.py

   NEXT_FRAMEWORK = {
       "COMPRESSION": {
           "BACKENDS": [
               {"BACKEND": "next.compression.GzipBackend", "OPTIONS": {"LEVEL": 4}},
               {"BACKEND": "notes.codecs.DeflateBackend", "OPTIONS": {"LEVEL": 6}},
           ],
           "ORDER": ("gzip", "deflate"),
       },
   }

``pad`` is ignored here, as the zstd and brotli backends ignore it, because deflate has no field its decoders are known to skip.
``reset`` serves a stream that drops its window after each write, such as a realtime topic stream, and a codec that cannot do that sets ``resets = False`` and leaves the base method, which raises.
``decoder()`` is optional and returns a function that decodes one stream, which tests read responses with, see :doc:`/content/ref/compression`.

.. seealso::

   :doc:`/content/howto/enable-response-compression` for the steps and the tests.
   :doc:`/content/ref/compression` for the codecs, the middleware, and the stream encoder.
   :doc:`boundaries/streaming` for how a streamed page decides to compress itself.
   :doc:`caching` for ``Cache-Control`` and the shared-page rules compression leaves alone.
   :doc:`/content/security/overview` for the threat model the padding and the opt-out answer.
