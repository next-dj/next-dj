"""Errors raised while configuring realtime brokers and topics."""

from typing import Final


class InvalidTopicError(ValueError):
    """Raised when a topic name is malformed or uses a reserved prefix."""

    def __init__(self, topic: str) -> None:
        """Store the rejected topic and describe the accepted format."""
        self.topic = topic
        super().__init__(
            f"Invalid realtime topic {topic!r}. Use 1-200 ASCII letters, digits, "
            "underscores, dots, colons, or hyphens, and do not start with 'next:'."
        )


_LOCAL_REFRESH: Final = (
    "Topics accept only refresh, event, toast, and remove patches. Send "
    "refresh(zone=...) so each subscriber loads its own HTML."
)


class TopicPayloadError(ValueError):
    """Raised when an envelope holds subscriber-specific content or an unusable value.

    `reason` names the rejected part, with the cause JSON gave for a value.
    """

    def __init__(self, reason: str, advice: str = _LOCAL_REFRESH) -> None:
        """Store why the envelope was refused and close the message with `advice`."""
        self.reason = reason
        super().__init__(
            f"A realtime topic cannot carry this envelope because {reason}. {advice}"
        )


class InvalidTicketError(ValueError):
    """Raised when a WebSocket ticket cannot safely grant a topic subscription."""


class InvalidMemberError(ValueError):
    """Raised when a presence member is not a small mapping of JSON values."""

    def __init__(self, reason: str) -> None:
        """Store why the member was refused and name the setting that bounds it."""
        self.reason = reason
        super().__init__(
            "A presence member must be a JSON object of at most "
            f"REALTIME.PRESENCE.MEMBER_BYTES bytes. Rejected because {reason}."
        )


class BrokerConnectionError(ConnectionError):
    """Raised when a broker subscription can no longer guarantee delivery."""


class ConsoleError(Exception):
    """Raised when a terminal request to the broker is refused, with the reason."""


__all__ = [
    "BrokerConnectionError",
    "ConsoleError",
    "InvalidMemberError",
    "InvalidTicketError",
    "InvalidTopicError",
    "TopicPayloadError",
]
