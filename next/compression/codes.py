"""Check codes of the compression area."""

from typing import Final

from next.checks import CheckCode


E_COMPRESSION_MIDDLEWARE_DUPLICATED: Final = CheckCode("next.compression.E001")
"""`MIDDLEWARE` lists both `CompressionMiddleware` and Django's `GZipMiddleware`.

The first is `next.middleware.CompressionMiddleware`, and a subclass of either counts
too. Each skips a response that already carries `Content-Encoding`, so the lower one
encodes every response and the other never runs. Removing `GZipMiddleware` clears it.
"""

E_COMPRESS_OUTSIDE_PAGE: Final = CheckCode("next.compression.E003")
"""A `page.compress()` call sits outside a `page.py`, so it names no page.

A value other than `True` or `False` raises `ImproperlyConfigured` and a call inside a
function raises `DeclarationOutsideModuleError` when the module runs.
"""

E_COMPRESSION_CODEC_INVALID: Final = CheckCode("next.compression.E004")
"""`NEXT_FRAMEWORK['COMPRESSION']` names a coding, option or codec that cannot work.

A written `ORDER` names a coding that no loaded `BACKENDS` entry serves while no entry
was skipped, a `BACKENDS` entry sets a `LEVEL` or a `WINDOW` in its `OPTIONS` outside
the range of its codec or a `WINDOW` for gzip, whose window is fixed, or `ORDER` names a
codec whose library does not import while compression is on. A codec of an extra, zstd
below Python 3.14 and brotli, is reported only when the project names it in `ORDER` or
`BACKENDS`, and the hint names the extra to install, such as
`pip install 'next.dj[zstd]'`, while the defaults leave a missing one out quietly. It
also covers `SSE_TOPICS` set to `"reset"` while no available codec of `ORDER` can drop
its window, brotli being unable to, so topic streams stay uncompressed. An unserved
coding and a level or a window out of range also raise `ImproperlyConfigured` at the
first response that negotiates a coding, as a server runs no system checks.
"""

W_COMPRESSION_MIDDLEWARE_ORDER: Final = CheckCode("next.compression.W001")
"""`CompressionMiddleware` sits below a middleware that reads the response body.

`next.middleware.CompressionMiddleware` sits below `CommonMiddleware`,
`ConditionalGetMiddleware`, or `FetchFromCacheMiddleware` in `settings.MIDDLEWARE`, a
subclass such as `CacheMiddleware` counting too. Those then read the compressed body, so
an ETag, a `Content-Length`, or a cache hit describes compressed bytes, the placement
Django's `GZipMiddleware` avoids too. Listing the middleware directly below
`SecurityMiddleware` clears the warning.
"""

W_COMPRESSION_COOKIES_BREACH: Final = CheckCode("next.compression.W002")
"""A cookie `SameSite` is `'None'` while compression is on.

`SESSION_COOKIE_SAMESITE` or `CSRF_COOKIE_SAMESITE` is `'None'`. Another site can then
send credentialed requests and measure compressed response lengths, the BREACH attack.
Setting the cookie to `'Lax'` or `'Strict'`, or keeping the pages that reflect input
beside a secret uncompressed, clears the warning.
"""

W_COMPRESSION_STREAMS_NO_MIDDLEWARE: Final = CheckCode("next.compression.W003")
"""`COMPRESSION['STREAMS']` is `"middleware"` but no `CompressionMiddleware` is listed.

Compression is on and `settings.MIDDLEWARE` lists no
`next.middleware.CompressionMiddleware`, a subclass counting too. Page streams are then
left to a missing middleware, so next.dj compresses none. Listing the middleware
directly below `SecurityMiddleware`, or setting `STREAMS` to `"self"`, clears it.
"""

__all__ = [
    "E_COMPRESSION_CODEC_INVALID",
    "E_COMPRESSION_MIDDLEWARE_DUPLICATED",
    "E_COMPRESS_OUTSIDE_PAGE",
    "W_COMPRESSION_COOKIES_BREACH",
    "W_COMPRESSION_MIDDLEWARE_ORDER",
    "W_COMPRESSION_STREAMS_NO_MIDDLEWARE",
]
