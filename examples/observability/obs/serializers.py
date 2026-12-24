from next.serializers import PydanticJsonSerializer, dumps


ENVELOPE_VERSION = 1


class ObsJsonSerializer(PydanticJsonSerializer):
    """Global default, named in settings."""


class WrappedJsonSerializer:
    """Per-key override that wraps the payload in a versioned envelope."""

    def __init__(self) -> None:
        """Build the inner serializer eagerly to surface missing pydantic up front."""
        self._inner = ObsJsonSerializer()

    def dumps(self, value: object) -> str:
        """Return `{"v": <ENVELOPE_VERSION>, "data": <inner-encoded value>}`."""
        data = self._inner.dumps(value)
        return f'{{"v":{dumps(ENVELOPE_VERSION)},"data":{data}}}'
