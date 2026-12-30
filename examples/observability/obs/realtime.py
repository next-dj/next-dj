from next.partial import Patches
from next.realtime import Upstream, apublish, on


PULSE_TOPIC = "obs:pulse"
REALTIME_TOTALS_ZONE = "realtime-totals"
REALTIME_TOTALS_WINDOW = "1s"


def can_watch(_user: object, topic: str) -> bool:
    """Grant the pulse topic to every visitor and nothing else."""
    return topic == PULSE_TOPIC


@on(PULSE_TOPIC, "nudge")
async def nudge(upstream: Upstream) -> None:
    """Ask every open realtime page to re-read its totals after a nudge."""
    refresh = Patches(None).refresh(
        zone=REALTIME_TOTALS_ZONE, within=REALTIME_TOTALS_WINDOW
    )
    await apublish(upstream.topic, refresh)
