"""The demo page's backend: open ticket sales, release simulated fans, report live state.

    POST /demo/api/open      reset the concert in a mode: naive | safe | queue | edge
    POST /demo/api/release   start N simulated fans (app/simulator.py processes)
    POST /demo/api/stop      tell running fans to stop
    GET  /demo/api/state     everything the page draws, once
    GET  /demo/api/stream    the same, pushed about 7 times a second (Server-Sent Events)

The page itself (web/) is served at /demo/. The person using the page books through the
real endpoints (/events/7/holds, /events/7/queue, /edge/events/7/...), like the fans do.
"""
import asyncio
import json
import secrets
import sys
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .events import EventSetup, create_event, get_stats
from .store import Keys

router = APIRouter(prefix="/demo/api")

EVENT_ID = 7
SEATS = 500
SHARDS = 2          # fan processes; each gets its own CPU core
CONCERT = "Lumen Riot: Live at Rush Arena"
PROJECT_DIR = Path(__file__).resolve().parent.parent
SIM = f"sim:{EVENT_ID}:"
DEMO = f"demo:{EVENT_ID}"   # hash: mode, hold_seconds, opened_ms, fresh
STREAM_EVERY_S = 0.15       # how often the live stream sends the page a new state

# A million only works with the edge waiting room: the other modes make one real HTTP
# client per fan, and the laptop runs out long before that.
MAX_FANS = {"naive": 20_000, "safe": 20_000, "queue": 20_000, "edge": 1_000_000}

_children: set = set()      # running fan processes started by THIS worker


class OpenBody(BaseModel):
    mode: str = Field("queue", pattern="^(naive|safe|queue|edge)$")
    hold_seconds: int = Field(30, ge=5, le=600)


class ReleaseBody(OpenBody):
    fans: int = Field(3000, ge=1, le=1_000_000)
    walk_away: float = Field(0.15, ge=0, le=1)


async def _sim_running(r) -> bool:
    """True while fans are running. A heartbeat guards against a crashed fan process
    leaving the state stuck on 'running' forever."""
    state = await r.hget(SIM + "state", "state")
    return state == "running" and bool(await r.exists(SIM + "heartbeat"))


async def _open(store, pool, mode: str, hold_seconds: int):
    await create_event(store, pool, EVENT_ID, EventSetup(
        name=CONCERT, total_seats=SEATS, hold_seconds=hold_seconds,
        queue_enabled=(mode == "queue"), edge_queue=(mode == "edge"),
        # Let 40 people in every half second: slow enough to watch the line move.
        batch_size=40, batch_interval_ms=500,
    ))
    await _clear_run(store.r)  # a new sale has no rush yet; keep only the history
    await store.r.hset(DEMO, mapping={"mode": mode, "hold_seconds": hold_seconds,
                                      "opened_ms": int(time.time() * 1000), "fresh": 1})


async def _clear_run(r):
    keys = [k async for k in r.scan_iter(match=SIM + "*") if not k.endswith(":history")]
    if keys:
        await r.delete(*keys)


@router.post("/open")
async def open_sales(body: OpenBody, request: Request):
    """Reset the concert: every seat free, nobody in line. Fans are not released yet."""
    store, pool = request.app.state.store, request.app.state.pool
    if await _sim_running(store.r):
        raise HTTPException(409, "Fans are still booking. Stop them first.")
    await _open(store, pool, body.mode, body.hold_seconds)
    return {"opened": True, "mode": body.mode}


@router.post("/release")
async def release_fans(body: ReleaseBody, request: Request):
    store, pool = request.app.state.store, request.app.state.pool
    r = store.r
    if body.fans > MAX_FANS[body.mode]:
        raise HTTPException(422, f"Up to {MAX_FANS[body.mode]:,} fans in this mode. "
                                 "Use the waiting room at the edge for more.")
    if await _sim_running(r):
        raise HTTPException(409, "Fans are already booking.")

    # Reuse the sale the person just opened (so they can be first in line), unless it's
    # in a different mode or an earlier rush already used it: then start fresh.
    demo = await r.hgetall(DEMO)
    if (demo.get("fresh") != "1" or demo.get("mode") != body.mode
            or int(demo.get("hold_seconds", 0)) != body.hold_seconds):
        await _open(store, pool, body.mode, body.hold_seconds)
    await r.hset(DEMO, "fresh", 0)

    # Everyone arrives within 3 s; a million arrive over 10 s (100,000 a second).
    arrive_s = max(3.0, body.fans / 100_000)
    run = secrets.token_hex(4)
    await _clear_run(r)
    await r.hset(SIM + "state", mapping={
        "run": run, "mode": body.mode, "fans": body.fans, "state": "running",
        "started_ms": int(time.time() * 1000), "shards": SHARDS, "shards_done": 0,
    })
    await r.set(SIM + "heartbeat", 1, px=5000)  # until the first fan process reports

    for shard in range(SHARDS):
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "app.simulator",
            "--event", str(EVENT_ID), "--mode", body.mode, "--fans", str(body.fans),
            "--shard", str(shard), "--shards", str(SHARDS), "--run", run,
            "--abandon", str(body.walk_away), "--hold-seconds", str(body.hold_seconds),
            "--arrive-s", str(arrive_s),
            cwd=PROJECT_DIR,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        task = asyncio.create_task(proc.wait())   # reap it when it exits
        _children.add(task)
        task.add_done_callback(_children.discard)
    return {"run": run, "fans": body.fans, "mode": body.mode}


@router.post("/stop")
async def stop_fans(request: Request):
    r = request.app.state.store.r
    run = await r.hget(SIM + "state", "run")
    if run:
        await r.set(SIM + "stop", run, ex=600)
    return {"stopping": bool(run)}


@router.get("/state")
async def state(request: Request):
    return await build_state(request.app)


@router.get("/stream")
async def stream(request: Request):
    """The page's live feed: a new state about 7 times a second over one connection
    (Server-Sent Events), instead of the page asking twice a second."""
    async def events():
        yield "retry: 1000\n\n"   # if the connection drops, the browser reconnects in 1 s
        while not await request.is_disconnected():
            body = json.dumps(await build_state(request.app), separators=(",", ":"))
            yield f"data: {body}\n\n"
            await asyncio.sleep(STREAM_EVERY_S)

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


KINDS = ("book", "hold", "confirm", "join", "poll")


async def build_state(app):
    # The dashboard's own pool (db.create_monitor_pool): it must not queue behind bookings.
    store, pool = app.state.store, app.state.monitor_pool
    r = store.r
    demo = await r.hgetall(DEMO)
    stats = await get_stats(store, pool, EVENT_ID)
    if not demo or stats is None:
        return {"opened": False, "history": await _history(r),
                "server_ms": int(time.time() * 1000)}

    k = Keys(EVENT_ID)
    mode = demo["mode"]
    seats = None
    if mode != "naive":
        # One character per seat: f = free, h = held, s = sold.
        async with pool.acquire() as conn:
            sold = {row["seat_no"] for row in await conn.fetch(
                "SELECT seat_no FROM bookings WHERE event_id = $1", EVENT_ID)}
        free = {int(x) for x in await r.lrange(k.free, 0, -1)}
        seats = "".join("s" if n in sold else "f" if n in free else "h"
                        for n in range(1, stats["total_seats"] + 1))

    p = r.pipeline(transaction=False)
    p.hgetall(SIM + "state")
    p.hgetall(SIM + "counts")
    for kind in KINDS:
        p.lrange(SIM + "recent:" + kind, 0, -1)
    p.get(k.q_seq)
    p.get(k.q_admitted)
    sim_state, counts, *recent, q_seq, q_admitted = await p.execute()

    recent_p99 = {}
    for kind, vals in zip(KINDS, recent):
        if vals:
            xs = sorted(float(v) for v in vals)
            recent_p99[kind] = xs[min(len(xs) - 1, int(len(xs) * 0.99))]

    running = await _sim_running(r)
    return {
        "opened": True,
        "concert": CONCERT,
        "event_id": EVENT_ID,
        "mode": mode,
        "hold_seconds": int(demo["hold_seconds"]),
        "opened_ms": int(demo["opened_ms"]),  # changes on every reset: the phone starts over
        "stats": stats,
        "seats": seats,
        "queue": {"joined": int(q_seq or 0), "let_in": int(q_admitted or 0)},
        "sim": {
            "running": running,
            "state": sim_state.get("state") if sim_state else None,
            "mode": sim_state.get("mode"),
            "fans": int(sim_state.get("fans", 0) or 0),
            "started_ms": int(sim_state.get("started_ms", 0) or 0),
            "finished_ms": int(sim_state.get("finished_ms", 0) or 0),
            # requests = reached the server (real); edge_requests = answered by the CDN
            # (edge mode, calculated)
            "counts": {name: int(n) for name, n in counts.items()},
            # p99 of the last 500 requests of each kind: "how slow is it right now".
            "recent_p99_ms": recent_p99,
        },
        "history": await _history(r),
        "server_ms": int(time.time() * 1000),
    }


async def _history(r):
    return [json.loads(x) for x in await r.lrange(SIM + "history", 0, 9)]
