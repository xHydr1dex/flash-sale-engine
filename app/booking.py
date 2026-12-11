"""The safe booking flow: hold a seat in Redis, then confirm it into Postgres.

    POST   /events/{id}/holds                       take a seat for a few minutes
    POST   /events/{id}/holds/{hold_id}/confirm     pay -> permanent booking
    DELETE /events/{id}/holds/{hold_id}             give the seat back early
    GET    /events/{id}/holds/{hold_id}             look up a hold

Why it can't oversell:
  1. Seats are handed out by LPOP inside a Lua script (hold.lua). Redis runs the whole
     script before anything else, so each seat number goes to exactly one hold.
  2. Postgres has UNIQUE (event_id, seat_no) on bookings. Even if Redis were wrong,
     the second sale of a seat would be rejected.
"""
import logging
import secrets

import asyncpg
from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel

from . import edge
from .store import Keys, now_ms

log = logging.getLogger("rush.booking")
router = APIRouter(prefix="/events/{event_id}")


class UserBody(BaseModel):
    # A real system takes this from the login session, never from the request body.
    user_id: str


def _hold_json(event_id, hold_id, seat, expires, status):
    return {
        "event_id": event_id,
        "hold_id": hold_id,
        "seat_no": int(seat) if seat else None,
        "expires_at_ms": int(float(expires)) if expires else None,
        "status": status,
    }


@router.post("/holds", status_code=201)
async def create_hold(
    event_id: int,
    body: UserBody,
    request: Request,
    response: Response,
    idempotency_key: str = Header(..., max_length=100),
    x_queue_token: str = Header(""),
):
    """Hold one seat. The browser makes up one Idempotency-Key per click of "Book",
    so a double-click or a network retry gets the SAME hold back, not a second seat."""
    store = request.app.state.store
    k = Keys(event_id)
    if edge.is_edge_token(x_queue_token):
        # Edge waiting room: the token carries its own place in line. Check the signature
        # here (no lookup needed); hold.lua checks the place was let in and is unused.
        claim = edge.verify(x_queue_token)
        position = claim[2] if claim and claim[:2] == (event_id, body.user_id) else None
        queue_key = k.q_used(position or 0)
        edge_position = "" if position is None else str(position)
    else:
        queue_key = k.access(x_queue_token or "-")
        edge_position = ""
    res = await store.run(
        "hold",
        keys=[k.cfg, k.free, k.holds, k.idem(body.user_id, idempotency_key),
              queue_key, k.q_admitted],
        args=[secrets.token_urlsafe(12), body.user_id, now_ms(), k.hold_prefix, edge_position],
    )
    outcome = res[0]
    if outcome == "ok":
        return _hold_json(event_id, res[1], res[2], res[3], "held")
    if outcome == "duplicate":
        response.status_code = 200  # not a new hold: the one made by the first click
        return {**_hold_json(event_id, res[1], res[2], res[3], res[4]), "duplicate": True}
    if outcome == "no_event":
        raise HTTPException(404, "no such event")
    if outcome == "not_admitted":
        raise HTTPException(403, "join the waiting room first (missing or used queue token)")
    if outcome == "all_held":
        raise HTTPException(409, "all seats are held right now; some may free up")
    raise HTTPException(409, "sold out")


@router.post("/holds/{hold_id}/confirm")
async def confirm_hold(event_id: int, hold_id: str, body: UserBody, request: Request):
    """Turn a hold into a booking. Payment would happen here; this demo skips it.

    Safe to call twice: the second call returns the same booking."""
    store, pool = request.app.state.store, request.app.state.pool
    k = Keys(event_id)
    hkey = k.hold(hold_id)
    status, seat = await store.run(
        "confirm", keys=[k.holds, k.free, hkey], args=[hold_id, body.user_id, now_ms()]
    )

    if status == "confirmed":  # repeat call: answer from Postgres, the record of truth
        return await _booking_json(pool, hold_id)
    if status in ("not_found", "not_yours"):
        raise HTTPException(404, "no such hold")
    if status in ("expired", "released"):
        raise HTTPException(410, f"hold {status}; the seat went back on sale")
    if status == "confirming":
        raise HTTPException(409, "this hold is being confirmed by another request; retry")
    if status == "failed":
        raise HTTPException(409, "this hold failed to confirm earlier; book again")

    # status == 'ok': Redis has taken the seat off the market for us. Write the sale.
    try:
        async with pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO bookings (event_id, seat_no, user_id, hold_id)
                   VALUES ($1, $2, $3, $4) ON CONFLICT (hold_id) DO NOTHING""",
                event_id, int(seat), body.user_id, hold_id,
            )
    except asyncpg.UniqueViolationError:
        # Postgres says this seat is already sold. Redis and Postgres disagree, which
        # should never happen; the constraint just stopped an oversell. Keep the seat off sale.
        log.error("seat %s/%s already booked; Redis was out of sync", event_id, seat)
        await store.run("finish", keys=[hkey, k.free], args=["failed_keep"])
        raise HTTPException(409, "seat already sold; book again")
    except (asyncpg.PostgresError, OSError):
        log.exception("booking insert failed; putting seat %s back on sale", seat)
        await store.run("finish", keys=[hkey, k.free], args=["failed_return"])
        raise HTTPException(503, "could not save booking; please book again")

    await store.run("finish", keys=[hkey, k.free], args=["confirmed"])
    return await _booking_json(pool, hold_id)


@router.delete("/holds/{hold_id}")
async def release_hold(event_id: int, hold_id: str, user_id: str, request: Request):
    """Give the seat back early. (user_id is a query parameter: DELETE has no body.)"""
    k = Keys(event_id)
    status = await request.app.state.store.run(
        "release", keys=[k.holds, k.free, k.hold(hold_id)], args=[hold_id, user_id]
    )
    if status == "released":
        return {"hold_id": hold_id, "status": "released"}
    if status == "not_found":
        raise HTTPException(404, "no such hold")
    raise HTTPException(409, f"hold is already {status}")


@router.get("/holds/{hold_id}")
async def get_hold(event_id: int, hold_id: str, request: Request):
    h = await request.app.state.store.r.hgetall(Keys(event_id).hold(hold_id))
    if not h:
        raise HTTPException(404, "no such hold")
    return _hold_json(event_id, hold_id, h["seat"], h["expires"], h["status"])


async def _booking_json(pool, hold_id: str):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, event_id, seat_no, user_id, created_at FROM bookings WHERE hold_id = $1",
            hold_id,
        )
    if row is None:
        raise HTTPException(404, "no booking for this hold")
    return {**dict(row), "hold_id": hold_id, "status": "confirmed"}
