"""Check codes of the server area."""

from typing import Final

from next.checks import CheckCode


E_SERVER_BACKEND_INVALID: Final = CheckCode("next.server.E001")
"""`NEXT_FRAMEWORK['DEV_SERVER']` names a path that is no usable ASGI server.

The path does not import, or is no class with the `run(app, **options)` method of
`ASGIServer`, so the dev server cannot start.
"""

W_SERVER_RUNSERVER_OVERRIDDEN: Final = CheckCode("next.server.W001")
"""`DEV_SERVER` names an ASGI server but another app's `runserver` command wins.

`DEV_SERVER` names the default server with uvicorn installed or any project class, while
an installed app above `next` in `INSTALLED_APPS` ships the `runserver` command, such as
`django.contrib.staticfiles`. Django runs the command of the application listed first,
so `manage.py runserver` stays that command and never serves the project on the ASGI
server with the realtime WebSocket. Moving `next` above the named app clears it.
"""

__all__ = ["E_SERVER_BACKEND_INVALID", "W_SERVER_RUNSERVER_OVERRIDDEN"]
