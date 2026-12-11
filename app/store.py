"""Redis: the connection, every key name, and the Lua scripts.

Redis runs one command (or one Lua script) at a time, start to finish. That is the
whole trick: a Lua script that checks "is a seat free?" and takes it cannot be
interrupted halfway by another request, so two people can never get the same seat.
"""
import time
from pathlib import Path

import redis.asyncio as redis

from . import config

LUA_DIR = Path(__file__).with_name("lua")


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------- key names
# Every key for one event starts with "ev:<id>:" so a reset can wipe them all.
class Keys:
    def __init__(self, event_id: int):
        p = f"ev:{event_id}:"
        self.prefix = p
        self.cfg = p + "cfg"                  # hash: total, hold_ms, queue settings
        self.free = p + "free"                # list of free seat numbers
        self.holds = p + "holds"              # sorted set: hold_id -> expiry time (ms)
        self.hold_prefix = p + "hold:"        # hash per hold: seat, user, expires, status
        self.q_seq = p + "q:seq"              # last queue position handed out
        self.q_admitted = p + "q:admitted"    # everyone at or below this position may book
        self.q_last_tick = p + "q:last_tick"  # when the last batch was let in (ms)

    def hold(self, hold_id: str) -> str:
        return self.hold_prefix + hold_id

    def idem(self, user_id: str, key: str) -> str:
        return f"{self.prefix}idem:{user_id}:{key}"

    def q_user(self, user_id: str) -> str:
        return f"{self.prefix}q:user:{user_id}"

    def q_token_of(self, user_id: str) -> str:
        return f"{self.prefix}q:tok:{user_id}"

    def access(self, token: str) -> str:
        return f"{self.prefix}access:{token}"

    def q_used(self, position: int) -> str:
        """Edge waiting room: this place in line has booked (tokens are single-use)."""
        return f"{self.prefix}q:used:{position}"


ACTIVE_EVENTS = "events:active"  # set of event ids the background loop looks after


# ---------------------------------------------------------------- client + scripts
class Store:
    def __init__(self):
        pool = redis.BlockingConnectionPool.from_url(
            config.REDIS_URL,
            max_connections=config.REDIS_POOL_SIZE,
            timeout=10,
            decode_responses=True,
        )
        self.r = redis.Redis(connection_pool=pool)
        # Each .lua file becomes self.scripts["<name>"], callable as (keys=[...], args=[...]).
        self.scripts = {
            f.stem: self.r.register_script(f.read_text())
            for f in sorted(LUA_DIR.glob("*.lua"))
        }

    async def run(self, name: str, keys: list, args: list):
        return await self.scripts[name](keys=keys, args=args)

    async def close(self):
        await self.r.aclose()
