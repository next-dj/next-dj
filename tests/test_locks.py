import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.http import HttpResponseBase, StreamingHttpResponse
from django.test import AsyncClient, Client

from next import caches
from tests.support import routed, write_page
from tests.support.access import COMPONENTS
from tests.support.components import write_component


_CARD = """
from next.components import component
from next.deps import Loader

doubled = Loader(lambda keys: {key: key * 2 for key in keys})


@component.context("value")
async def value(n: int) -> int:
    return await doubled.load(n)
"""
_LAYOUT = (
    "<!DOCTYPE html><html><head></head><body>{% template %}"
    "{% collect_scripts %}</body></html>"
)
_CARDS = "".join(f'{{% component "card" n={n} %}}' for n in range(1, 5))


class _Listed(caches._Locks):
    """The locks a fork renews, naming what made each one that joins."""

    __slots__ = ("makers",)

    def __init__(self) -> None:
        super().__init__()
        self.makers: list[str] = []

    def enrol(self, lock: caches._Renewable) -> None:
        self.makers.append(sys._getframe(3).f_code.co_qualname)
        super().enrol(lock)


@pytest.fixture()
def cards(tmp_path: Path) -> Iterator[None]:
    (tmp_path / "layout.djx").write_text(_LAYOUT)
    write_component(tmp_path, "card", module=_CARD, body="<p>{{ value }} ready</p>")
    write_page(tmp_path, "cards", "x = 1\n", body=_CARDS)
    with routed(tmp_path, COMPONENT_BACKENDS=COMPONENTS):
        yield


@pytest.fixture()
def listed(monkeypatch: pytest.MonkeyPatch) -> _Listed:
    listed = _Listed()
    monkeypatch.setattr(caches, "_LOCKS", listed)
    return listed


def _body(response: HttpResponseBase) -> bytes:
    if isinstance(response, StreamingHttpResponse):
        return b"".join(response.streaming_content)
    return response.content


class TestServedRequests:
    """A served request adds no lock to the ones a fork renews."""

    def test_the_list_names_the_maker_of_a_lock(self, listed: _Listed) -> None:
        caches.Serials()
        assert listed.makers == ["Serials.__init__"]

    @pytest.mark.parametrize("threaded", [False, True], ids=["whole", "streamed"])
    def test_a_deferred_page_lists_no_lock(
        self, cards: None, listed: _Listed, *, threaded: bool
    ) -> None:
        client = Client(**{"wsgi.multithread": threaded})
        _body(client.get("/cards/"))
        listed.makers.clear()
        response = client.get("/cards/")
        assert response.streaming is threaded
        assert _body(response).count(b" ready") == 4
        assert listed.makers == []

    async def test_an_async_deferred_page_lists_no_lock(
        self, cards: None, listed: _Listed
    ) -> None:
        client = AsyncClient()
        for _ in range(2):
            listed.makers.clear()
            response = await client.get("/cards/")
            assert response.streaming is True
            body = b"".join([part async for part in response.streaming_content])
            assert body.count(b" ready") == 4
        assert listed.makers == []
