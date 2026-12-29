from django.contrib.sessions.backends import cached_db

from . import HashedRows


class SessionStore(HashedRows, cached_db.SessionStore):
    """The cached database engine over hashed rows, its cache keyed by the raw key."""
