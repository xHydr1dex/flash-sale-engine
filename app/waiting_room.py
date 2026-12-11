"""Waiting room: everyone gets a place in line; the server lets in a batch at a time.

    POST /events/{id}/queue              join -> your position
    GET  /events/{id}/queue/{user_id}    poll: still waiting (how many ahead, when to poll
                                         again), let in (with a token), or sold out

Why: the server can only serve so many requests per second (about 1,100-2,000 on a laptop).
Past that, requests just wait in line inside the server, and some wait 10+ seconds.
A waiting room moves that line OUT of the booking path: waiting users only make a cheap
poll every second or two, and the people actually booking get fast responses.

When you're let in, the poll returns a token. Booking (POST /holds) requires it, and it
works once, so you can't skip the line by calling /holds directly.
"""
import random
import secrets

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .store import Keys

router = APIRouter(prefix="/events/{event_id}/queue")
ACCESS_TTL_S = 600  # a let-in user has 10 minutes to start booking


class JoinBody(BaseModel):
    user_id: str


@router.post("")
async def join(event_id: int, body: JoinBody, request: Request):
    store = request.app.state.store
    k = Keys(event_id)
    res = await store.run("join", keys=[k.cfg, k.q_seq, k.q_user(body.user_id)], args=[])
    if res[0] == "no_event":
        raise HTTPException(404, "no such event")
    if res[0] == "queue_off":
        raise HTTPException(409, "this event has no waiting room; book directly")
    return await _status(store, k, body.user_id, int(res[1]))


@router.get("/{user_id}")
async def status(event_id: int, user_id: str, request: Request):
    store = request.app.state.store
    k = Keys(event_id)
    pos = await store.r.get(k.q_user(user_id))
    if pos is None:
        raise HTTPException(404, "not in the queue; join first")
    return await _status(store, k, user_id, int(pos))


async def _status(store, k: Keys, user_id: str, pos: int):
    pipe = store.r.pipeline(transaction=False)
    pipe.get(k.q_admitted)
    pipe.llen(k.free)
    pipe.zcard(k.holds)
    pipe.hmget(k.cfg, "batch_size", "batch_interval_ms")
    admitted, free, held, (batch_size, interval_ms) = await pipe.execute()
    admitted = int(admitted or 0)

    if pos <= admitted:
        # Your turn. Hand out the access token (the same one if you poll again).
        token = secrets.token_urlsafe(16)
        if not await store.r.set(k.q_token_of(user_id), token, nx=True, ex=ACCESS_TTL_S):
            token = await store.r.get(k.q_token_of(user_id))
            if token is None:  # expired between the two calls; rare, so ask to poll again
                return {"status": "waiting", "position": pos, "ahead": 0}
        await store.r.set(k.access(token), user_id, ex=ACCESS_TTL_S, nx=True)
        return {"status": "admitted", "position": pos, "token": token}

    if free == 0 and held == 0:
        return {"status": "sold_out", "position": pos}
    ahead = pos - admitted - 1  # people still waiting in front of you (not counting you)
    return {"status": "waiting", "position": pos, "ahead": ahead,
            "seats_left": free + held,
            "poll_after_ms": _poll_after_ms(ahead, int(batch_size), int(interval_ms))}


def _poll_after_ms(ahead: int, batch_size: int, interval_ms: int) -> int:
    """When to ask again: about when your batch should come up, between 1 and 10 s.
    Polling every second from position 9,000 would just add load to the server
    the queue is there to protect."""
    batches_ahead = ahead / max(batch_size, 1)
    wait = min(10_000, max(1_000, batches_ahead * interval_ms * 0.8))
    # Jitter (±20%): people who joined together would otherwise all poll at the same
    # moment, sending the server a spike every few seconds (a "thundering herd").
    return int(wait * random.uniform(0.8, 1.2))
