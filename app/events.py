"""Event setup (admin reset), the stats page, and rebuilding Redis from Postgres."""
import logging

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, Field

from . import config
from .store import ACTIVE_EVENTS, Keys, Store

log = logging.getLogger("rush.events")
router = APIRouter()


class EventSetup(BaseModel):
    name: str = "Rush Fest 2026"
    total_seats: int = Field(500, gt=0, le=200_000)
    hold_seconds: int = Field(300, gt=0)
    queue_enabled: bool = False
    # The waiting room at the edge (app/edge.py) instead of the central one: signed tokens,
    # a cached status file. Implies a queue.
    edge_queue: bool = False
    batch_size: int = Field(100, gt=0)
    batch_interval_ms: int = Field(1000, gt=0)


async def load_event_into_redis(store: Store, pool, event_id: int) -> bool:
    """Make Redis match Postgres for one event: free seats = seats with no booking.

    Runs on reset, and on startup when Redis has lost an event (restart, flush).
    Seats that were only *held* when Redis died come back as free: holds are
    short-lived, so losing them is acceptable; losing bookings is not, and
    bookings live in Postgres.
    """
    async with pool.acquire() as conn:
        ev = await conn.fetchrow("SELECT * FROM events WHERE id = $1", event_id)
        if ev is None:
            return False
        free = await conn.fetch(
            """SELECT s.seat_no FROM seats s
               LEFT JOIN bookings b ON b.event_id = s.event_id AND b.seat_no = s.seat_no
               WHERE s.event_id = $1 AND b.id IS NULL ORDER BY s.seat_no""",
            event_id,
        )
    k = Keys(event_id)
    await _delete_event_keys(store, event_id)
    pipe = store.r.pipeline(transaction=True)
    seats = [row["seat_no"] for row in free]
    for i in range(0, len(seats), 5000):  # RPUSH in chunks: one huge command blocks Redis
        pipe.rpush(k.free, *seats[i : i + 5000])
    pipe.hset(
        k.cfg,
        mapping={
            "total": ev["total_seats"],
            "hold_ms": ev["hold_seconds"] * 1000,
            # 0 = no queue, 1 = central waiting room, 2 = waiting room at the edge
            "queue_enabled": 2 if ev["edge_queue"] else int(ev["queue_enabled"]),
            "batch_size": ev["batch_size"],
            "batch_interval_ms": ev["batch_interval_ms"],
        },
    )
    pipe.sadd(ACTIVE_EVENTS, event_id)
    await pipe.execute()
    return True


async def _delete_event_keys(store: Store, event_id: int):
    batch = []
    async for key in store.r.scan_iter(match=f"ev:{event_id}:*", count=1000):
        batch.append(key)
        if len(batch) >= 1000:
            await store.r.unlink(*batch)
            batch = []
    if batch:
        await store.r.unlink(*batch)


async def rebuild_missing_events(store: Store, pool):
    """Startup check: any event in Postgres that Redis has forgotten gets reloaded.

    Several workers start at once, so a short Redis lock makes sure only one rebuilds.
    """
    if not await store.r.set("lock:rebuild", "1", nx=True, ex=30):
        return
    try:
        async with pool.acquire() as conn:
            ids = [r["id"] for r in await conn.fetch("SELECT id FROM events")]
        for event_id in ids:
            if not await store.r.exists(Keys(event_id).cfg):
                log.warning("Redis lost event %s; rebuilding it from Postgres", event_id)
                await load_event_into_redis(store, pool, event_id)
    finally:
        await store.r.delete("lock:rebuild")


@router.post("/admin/events/{event_id}/reset")
async def reset_event(
    event_id: int, setup: EventSetup, request: Request, x_admin_token: str = Header("")
):
    """Wipe an event and create it fresh. Load tests call this before each run."""
    if x_admin_token != config.ADMIN_TOKEN:
        raise HTTPException(403, "bad admin token")
    await create_event(request.app.state.store, request.app.state.pool, event_id, setup)
    return {"event_id": event_id, **setup.model_dump()}


async def create_event(store: Store, pool, event_id: int, setup: EventSetup):
    """Delete the event (and all its bookings) if it exists, then create it fresh."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM events WHERE id = $1", event_id)  # cascades to seats, bookings
        await conn.execute("DELETE FROM naive_bookings WHERE event_id = $1", event_id)
        await conn.execute(
            """INSERT INTO events (id, name, total_seats, hold_seconds, queue_enabled,
                                   edge_queue, batch_size, batch_interval_ms, naive_available)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $3)""",
            event_id, setup.name, setup.total_seats, setup.hold_seconds,
            setup.queue_enabled or setup.edge_queue, setup.edge_queue,
            setup.batch_size, setup.batch_interval_ms,
        )
        await conn.execute(
            "INSERT INTO seats (event_id, seat_no) SELECT $1, generate_series(1, $2)",
            event_id, setup.total_seats,
        )
    await load_event_into_redis(store, pool, event_id)


@router.get("/events/{event_id}/stats")
async def stats(event_id: int, request: Request):
    """Where every seat is right now. The load tests read this to prove correctness."""
    result = await get_stats(request.app.state.store, request.app.state.pool, event_id)
    if result is None:
        raise HTTPException(404, "no such event")
    return result


async def get_stats(store: Store, pool, event_id: int):
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """SELECT e.total_seats,
                      (SELECT count(*) FROM bookings b WHERE b.event_id = e.id) AS confirmed,
                      (SELECT count(DISTINCT seat_no) FROM bookings b WHERE b.event_id = e.id)
                          AS distinct_seats,
                      (SELECT count(*) FROM naive_bookings n WHERE n.event_id = e.id) AS naive_sold
               FROM events e WHERE e.id = $1""",
            event_id,
        )
    if row is None:
        return None
    k = Keys(event_id)
    free, held = await store.r.llen(k.free), await store.r.zcard(k.holds)
    total, confirmed = row["total_seats"], row["confirmed"]
    return {
        "total_seats": total,
        # --- safe path
        "free": free,
        "held": held,
        "confirmed": confirmed,
        "double_booked_seats": confirmed - row["distinct_seats"],
        "oversold": max(0, confirmed - total),
        # free + held + confirmed should equal total. A shortfall means seats stuck
        # mid-confirm (see README, "known gaps"). It can never go over.
        "unaccounted": total - (free + held + confirmed),
        # --- naive path
        "naive_sold": row["naive_sold"],
        "naive_oversold": max(0, row["naive_sold"] - total),
    }
