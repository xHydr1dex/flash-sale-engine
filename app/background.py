"""The background loop each worker runs: expire old holds, let the next queue batch in.

Every worker runs it. That's safe because each step is an atomic Lua script that is
harmless to repeat: the reaper finds nothing left to expire, and the admitter checks
when the last batch went in, so 8 workers don't let in 8 batches.
"""
import asyncio
import logging

from . import config
from .store import ACTIVE_EVENTS, Keys, Store, now_ms

log = logging.getLogger("rush.background")


async def tick(store: Store):
    for event_id in await store.r.smembers(ACTIVE_EVENTS):
        k = Keys(int(event_id))
        await store.run("reap", keys=[k.holds, k.free], args=[now_ms(), 500, k.hold_prefix])
        await store.run(
            "admit", keys=[k.cfg, k.q_seq, k.q_admitted, k.q_last_tick, k.free, k.holds],
            args=[now_ms()],
        )


async def run_until(store: Store, stop: asyncio.Event):
    """Tick until `stop` is set. Shutdown sets the event instead of cancelling the task:
    cancelling mid-Redis-call could be swallowed by the client and hang shutdown forever."""
    while not stop.is_set():
        try:
            await tick(store)
        except Exception:  # one bad tick (e.g. Redis blip) must not kill the loop
            log.exception("background tick failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=config.REAPER_INTERVAL_S)
        except asyncio.TimeoutError:
            pass
