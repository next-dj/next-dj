import logging

import pytest


def logged(
    caplog: pytest.LogCaptureFixture, logger: str, *, request: object = None
) -> list[logging.LogRecord]:
    """Return the records the `logger` under test wrote, for `request` when given.

    The capture handler sits on the root logger, so it also holds every other logger.
    """
    return [
        record
        for record in caplog.records
        if record.name == logger
        and (request is None or getattr(record, "request", None) is request)
    ]


def messages(
    caplog: pytest.LogCaptureFixture, logger: str, *, request: object = None
) -> list[str]:
    """Return the rendered messages `logged` selects, in order."""
    return [record.getMessage() for record in logged(caplog, logger, request=request)]


def count_logged(caplog: pytest.LogCaptureFixture, logger: str, text: str) -> int:
    """Count the messages `logger` wrote that hold `text`."""
    return sum(text in message for message in messages(caplog, logger))
