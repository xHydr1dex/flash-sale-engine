"""The waiting room at the edge: built so a million people can wait without the server
noticing.

The central waiting room (waiting_room.py) answers every "where am I in line?" itself. At
a million people asking every 10 s, that's 100,000 requests a second. Here the server is
taken out of that loop:

  Joining    An edge node (in production: a CDN worker near the user; here: the fan
             processes, and the /join endpoint below for the phone) gives each arriving
             person the next place in line and a SIGNED token with that place inside.
             Places come from the server in blocks: one request per batch of arrivals,
             not one per person.
  Waiting    Everyone fetches the same small status file, "admitted up to #X". It's the
             same for everybody, so a CDN can cache it and answer millions of requests
             from the cache; the server builds it a few times a second, however many
             people are waiting. Each person compares X with their own place, on their
             own device.
  Booking    POST /holds with the token. The server checks the signature (no lookup:
             the token can't be forged without the secret), that the place has been let
             in, and that it hasn't booked before (hold.lua).

    POST /edge/events/{id}/join          one person joins (the phone uses this)
    POST /edge/events/{id}/reserve       an edge node leases a block of places
    GET  /edge/events/{id}/status.json   the cacheable status file
"""
import base64
import hashlib
import hmac
import json
import time

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel

from . import config
from .store import Keys

router = APIRouter(prefix="/edge/events/{event_id}")

TOKEN_PREFIX = "e1."  # versioned, so the format can change later
STATUS_CACHE_S = 0.25  # how stale the status file may be, per worker


# ---------------------------------------------------------------- tokens
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(body: str) -> str:
    digest = hmac.new(config.EDGE_SECRET.encode(), body.encode(), hashlib.sha256).digest()
    return _b64(digest[:16])  # 128 bits is plenty to make forging impossible


def sign(event_id: int, user_id: str, position: int) -> str:
    body = _b64(json.dumps({"e": event_id, "u": user_id, "p": position},
                           separators=(",", ":")).encode())
    return f"{TOKEN_PREFIX}{body}.{_mac(body)}"


def verify(token: str):
    """Return (event_id, user_id, position) if the token is genuine, else None."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    try:
        body, mac = token[len(TOKEN_PREFIX):].split(".")
        if not hmac.compare_digest(mac, _mac(body)):  # constant time: no timing hints
            return None
        data = json.loads(_unb64(body))
        return int(data["e"]), str(data["u"]), int(data["p"])
    except (ValueError, KeyError, TypeError):
        return None


def is_edge_token(token: str) -> bool:
    return token.startswith(TOKEN_PREFIX)


# ---------------------------------------------------------------- endpoints
class JoinBody(BaseModel):
    user_id: str


async def _require_edge_event(store, k: Keys):
    mode = await store.r.hget(k.cfg, "queue_enabled")
    if mode is None:
        raise HTTPException(404, "no such event")
    if mode != "2":
        raise HTTPException(409, "this event doesn't use the edge waiting room")


@router.post("/join")
async def join(event_id: int, body: JoinBody, request: Request):
    """One person joins. In production a CDN worker does this, without the server."""
    store = request.app.state.store
    k = Keys(event_id)
    await _require_edge_event(store, k)
    position = await store.r.incr(k.q_seq)
    return {"position": position, "token": sign(event_id, body.user_id, position)}


@router.post("/reserve")
async def reserve(event_id: int, request: Request,
                  count: int = Query(..., gt=0, le=100_000),
                  x_edge_secret: str = Header("")):
    """An edge node leases `count` places in line for the people who just arrived there.
    One INCRBY, however many people: a million arrivals cost the server ~1,000 of these."""
    if not hmac.compare_digest(x_edge_secret, config.EDGE_SECRET):
        raise HTTPException(403, "edge nodes only")
    store = request.app.state.store
    k = Keys(event_id)
    await _require_edge_event(store, k)
    last = await store.r.incrby(k.q_seq, count)
    return {"first": last - count + 1, "last": last}


_status_cache: dict = {}  # event_id -> (bytes, built_at): per worker process


@router.get("/status.json")
async def status(event_id: int, request: Request):
    """The file everyone in line reads. Identical for everybody, so it's cacheable: the
    Cache-Control header lets a CDN answer from its copy for a second."""
    cached = _status_cache.get(event_id)
    now = time.monotonic()
    if cached is None or now - cached[1] > STATUS_CACHE_S:
        k = Keys(event_id)
        p = request.app.state.store.r.pipeline(transaction=False)
        p.get(k.q_admitted)
        p.get(k.q_seq)
        p.llen(k.free)
        p.zcard(k.holds)
        p.hmget(k.cfg, "queue_enabled", "batch_size", "batch_interval_ms")
        admitted, joined, free, held, (mode, batch, interval) = await p.execute()
        if mode is None:
            raise HTTPException(404, "no such event")
        body = json.dumps({
            "event_id": event_id,
            "admitted": int(admitted or 0),   # everyone at or below this place may book
            "joined": int(joined or 0),
            "seats_left": free + held,        # free now, or held and maybe coming back
            "sold_out": free == 0 and held == 0,
            "batch_size": int(batch),
            "batch_interval_ms": int(interval),
            "updated_ms": int(time.time() * 1000),
        }, separators=(",", ":")).encode()
        cached = (body, now)
        _status_cache[event_id] = cached
    return Response(cached[0], media_type="application/json",
                    headers={"Cache-Control": "public, max-age=1"})
