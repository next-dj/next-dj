"""Wire names the areas below the partial protocol spell, declared once for them all.

`next.partial.keys` and `next.partial.headers` re-export them as part of the protocol.
"""

from typing import Final


REQUEST_FLAG: Final = "X-Next-Request"
"""The header marking a request the client runtime sends."""

SEC_FETCH_SITE: Final = "Sec-Fetch-Site"
"""The request header a browser names the site a request was made from by."""

RESPONSE_FORM: Final = "X-Next-Form"
"""The response header naming the outcome of a form submission."""

FORM_RUNNING: Final = "running"
"""The outcome of a send whose first press still runs, so it was not answered yet."""

RESPONSE_ACTION: Final = "X-Next-Action"
"""The response header naming the form uid an invalid submission belongs to."""

FORM_REPEAT: Final = "X-Next-Repeat"
"""The request header the runtime marks a send with `1` by, one it repeats unasked."""

STREAM_HEARTBEAT: Final = "X-Next-Heartbeat"
"""The response header naming the seconds an event stream is silent for at most."""

STREAM_CURSOR: Final = "X-Next-Cursor"
"""The request header naming the last position seen on each topic, as JSON."""

MAX_CURSOR: Final = 4096
"""The characters of the longest cursor header a server reads."""

MAX_PAUSE: Final = 300
"""The seconds a client stays away at most, whatever pause a server names."""

CSRF_FIELD: Final = "csrfmiddlewaretoken"
"""The form field Django reads the CSRF token of a POST from."""

PLACE_HEADER: Final = "header"
"""The place of a boundary token that travels in a request header."""

PLACE_BODY: Final = "body"
"""The place of a boundary token that travels in a field of the form body."""

BOUNDARY_ATTR: Final = "data-next-boundary"
"""The attribute naming a boundary wrapper by its wire id."""

BOUNDARY_KEY_ATTR: Final = "data-next-boundary-key"
"""The key of the loader call a streamed boundary wrapper stands for."""

ASKS_ATTR: Final = "data-next-asks"
"""The fingerprint of the question the component of a token wrapper answers."""

SOURCE_ATTR: Final = "data-next-boundary-source"
"""The component or page a failed boundary wrapper was declared in."""

STATE_ATTR: Final = "data-next-state"
"""The state of a boundary wrapper, `loading`, `idle`, `ready` or `error`."""

ERROR_ATTR: Final = "data-next-error"
"""The error kind of a boundary wrapper settled as `error`."""

DIGEST_ATTR: Final = "data-next-error-digest"
"""The digest a `DEBUG` server writes on a failed boundary wrapper."""

DETAIL_ATTR: Final = "data-next-error-detail"
"""The message a `DEBUG` server writes on a failed boundary wrapper."""

ADOPTED_ATTR: Final = "data-next-adopted"
"""The mark of a wrapper the root of its content replaces as it settles."""

KEY_ATTR: Final = "data-next-key"
"""The key of an item a list partial or a form names for the client."""

RECORD_ATTR: Final = "data-next-record"
"""The digest of the saved record a form edits, so forms of two records never pair."""

ASSET_ATTR: Final = "data-next-asset"
"""The owner of a stylesheet a routed render writes, `page` for the page."""

NAV_ATTR: Final = "data-next-nav"
"""The author mark of a container whose anchors the active-link pass reads."""

CURRENT_ATTR: Final = "data-next-current"
"""The active-link mark of an anchor, `page` or `ancestor`, and `off` to opt out."""

ACTION_ATTR: Final = "data-next-action"
"""The uid of the form action a form tag posts to."""
