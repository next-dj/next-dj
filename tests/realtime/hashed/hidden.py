from django.contrib.sessions.backends import cached_db

from . import HashedRows, row_key


class SessionStore(HashedRows, cached_db.SessionStore):
    """The cached database engine with a hash in both places, so neither shows a key."""

    @property
    def cache_key(self) -> str:
        """Return the cache key of the session, hashed like its row."""
        return self.cache_key_prefix + row_key(self._get_or_create_session_key())
