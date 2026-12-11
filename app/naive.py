"""The simple version: correct-looking, and broken under load. Kept on purpose for comparison.

The bug is the gap between READ and WRITE:

    request A: SELECT naive_available  -> 1
    request B: SELECT naive_available  -> 1      (A hasn't written yet)
    request A: UPDATE ... = 0, INSERT booking
    request B: UPDATE ... = 0, INSERT booking     <- the same last seat, sold twice

With one user at a time it works perfectly, which is why bugs like this ship.
"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter(prefix="/naive")


class BookRequest(BaseModel):
    user_id: str


@router.post("/events/{event_id}/book", status_code=201)
async def naive_book(event_id: int, body: BookRequest, request: Request):
    async with request.app.state.pool.acquire() as conn:
        # 1. READ: how many are left?
        available = await conn.fetchval(
            "SELECT naive_available FROM events WHERE id = $1", event_id
        )
        if available is None:
            raise HTTPException(404, "no such event")
        if available <= 0:
            raise HTTPException(409, "sold out")
        # 2. WRITE: one fewer. (By now, other requests may have read the same number.)
        await conn.execute(
            "UPDATE events SET naive_available = $1 WHERE id = $2", available - 1, event_id
        )
        await conn.execute(
            "INSERT INTO naive_bookings (event_id, user_id) VALUES ($1, $2)",
            event_id, body.user_id,
        )
    return {"booked": True}
