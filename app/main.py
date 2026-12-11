"""FastAPI app: wires the routers together and starts/stops connections."""
import asyncio
import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import background, booking, db, demo, edge, events, naive, waiting_room

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
from .store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pool = await db.create_pool()
    app.state.monitor_pool = await db.create_monitor_pool()  # for the demo dashboard only
    app.state.store = Store()
    await events.rebuild_missing_events(app.state.store, app.state.pool)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(background.run_until(app.state.store, stop))
    yield
    stop.set()  # the loop finishes its current tick, then exits
    await asyncio.wait_for(loop_task, timeout=15)
    await app.state.store.close()
    await app.state.monitor_pool.close()
    await app.state.pool.close()


app = FastAPI(title="Rush", lifespan=lifespan)
app.include_router(events.router)
app.include_router(naive.router)
app.include_router(booking.router)
app.include_router(waiting_room.router)
app.include_router(edge.router)
app.include_router(demo.router)  # before the static mount, so /demo/api/* isn't a file lookup
app.mount("/demo", StaticFiles(directory=WEB_DIR, html=True), name="demo")


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/demo/")


@app.get("/health")
async def health():
    s = app.state.store
    await s.r.ping()
    async with app.state.pool.acquire() as conn:
        await conn.fetchval("SELECT 1")
    return {"ok": True}
