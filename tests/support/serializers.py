import json

from django.core.serializers.json import DjangoJSONEncoder


class Loose:
    """A project serializer that leaves NaN and every escape in its output."""

    def dumps(self, value: object) -> str:
        return json.dumps(value, cls=DjangoJSONEncoder)


class Wrapping:
    """A project serializer that puts every value under a key of its own."""

    def dumps(self, value: object) -> str:
        return json.dumps({"data": value})


WRAPPING = f"{__name__}.Wrapping"
LOOSE = f"{__name__}.Loose"


def cycle() -> list[object]:
    """Return a list that holds itself."""
    loop: list[object] = []
    loop.append(loop)
    return loop


def nested(depth: int) -> list[object]:
    """Return an empty list wrapped in `depth` more lists."""
    value: list[object] = []
    for _ in range(depth):
        value = [value]
    return value
