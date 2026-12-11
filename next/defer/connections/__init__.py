"""Job safety for rendering on a pool thread, facts, replay, settled request state.

The view's thread reads the facts that pin a job to the request lane and captures the
state a pool thread replays before each job, so a job sees the connections it would see.
"""

from .backends import ConnectionState, Seams, ThreadState, seams
from .carriers import (
    DeadlineCarrier,
    NoDeadline,
    SessionDeadline,
    TransactionDeadline,
    deadline_carriers,
)
from .detection import (
    TENANT_MIDDLEWARE,
    THREAD_LOCAL_LIBRARIES,
    connection_sources,
    thread_sources,
)
from .facts import Outlived, States, capture_states, forcing_pool, lane_facts, server_of
from .guard import TIMEOUT_FLOOR, Replayable, deadline_guard, job_guard, timeout_ms
from .settle import Settled, effects, request_state, settle_request
from .snapshot import fresh_querysets


__all__ = [
    "TENANT_MIDDLEWARE",
    "THREAD_LOCAL_LIBRARIES",
    "TIMEOUT_FLOOR",
    "ConnectionState",
    "DeadlineCarrier",
    "NoDeadline",
    "Outlived",
    "Replayable",
    "Seams",
    "SessionDeadline",
    "Settled",
    "States",
    "ThreadState",
    "TransactionDeadline",
    "capture_states",
    "connection_sources",
    "deadline_carriers",
    "deadline_guard",
    "effects",
    "forcing_pool",
    "fresh_querysets",
    "job_guard",
    "lane_facts",
    "request_state",
    "seams",
    "server_of",
    "settle_request",
    "thread_sources",
    "timeout_ms",
]
