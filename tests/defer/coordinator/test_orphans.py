import asyncio

from next.defer.coordinator.orphans import Orphans


class TestOrphans:
    """A hop its response left stays held until it ends, and a fork drops them all."""

    def test_a_hop_is_held_until_it_ends(self) -> None:
        held = Orphans()

        async def scenario() -> tuple[int, int]:
            gate = asyncio.Event()
            hop = asyncio.ensure_future(gate.wait())
            during = held.adopt(hop)
            gate.set()
            await hop
            await asyncio.sleep(0)
            return during, held.hung

        assert asyncio.run(scenario()) == (1, 0)

    def test_a_fork_forgets_every_hop(self) -> None:
        held = Orphans()

        async def scenario() -> int:
            hop = asyncio.ensure_future(asyncio.Event().wait())
            held.adopt(hop)
            held.forget()
            hung = held.hung
            hop.cancel()
            await asyncio.sleep(0)
            return hung

        assert asyncio.run(scenario()) == 0
