import threading
from typing import override

from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.backends.sqlite3 import base


class DatabaseWrapper(base.DatabaseWrapper):
    """An in-memory sqlite whose close closes every connection but the main thread's.

    The main thread keeps the shared in-memory database alive for the whole run.
    """

    @override
    def close(self) -> None:
        if threading.current_thread() is threading.main_thread():
            super().close()
            return
        self.validate_thread_sharing()
        BaseDatabaseWrapper.close(self)
