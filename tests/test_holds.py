"""Phase 4: holds expire, seats come back, and Redis can be rebuilt from Postgres."""
import asyncio

from app.events import load_event_into_redis
from app.main import app
from app.store import Keys

from .conftest import confirm, hold, reset, stats

EV = 902


async def test_expired_hold_returns_its_seat(client):
    await reset(client, EV, total_seats=1, hold_seconds=1)
    h = (await hold(client, EV, "alice")).json()
    assert (await hold(client, EV, "bob")).status_code == 409   # all held

    await asyncio.sleep(1.6)                                    # hold time + a reaper tick
    s = await stats(client, EV)
    assert s["free"] == 1 and s["held"] == 0

    bob = await hold(client, EV, "bob", key="second-try")
    assert bob.status_code == 201 and bob.json()["seat_no"] == h["seat_no"]


async def test_confirm_after_expiry_is_refused(client):
    await reset(client, EV, total_seats=1, hold_seconds=1)
    h = (await hold(client, EV, "alice")).json()
    await asyncio.sleep(1.2)
    r = await confirm(client, EV, h["hold_id"], "alice")
    assert r.status_code == 410
    assert (await stats(client, EV))["confirmed"] == 0


async def test_release_gives_the_seat_back_once(client):
    await reset(client, EV, total_seats=1)
    h = (await hold(client, EV, "alice")).json()
    url = f"/events/{EV}/holds/{h['hold_id']}"
    assert (await client.delete(url, params={"user_id": "mallory"})).status_code == 404
    # Five cancel clicks at once. DELETE is idempotent: each gets "released"...
    results = await asyncio.gather(*(client.delete(url, params={"user_id": "alice"})
                                     for _ in range(5)))
    assert [r.status_code for r in results] == [200] * 5
    s = await stats(client, EV)
    assert s["free"] == 1 and s["held"] == 0                    # ...but ONE seat comes back, not five
    assert (await confirm(client, EV, h["hold_id"], "alice")).status_code == 410


async def test_cannot_release_a_confirmed_booking(client):
    await reset(client, EV, total_seats=1)
    h = (await hold(client, EV, "alice")).json()
    await confirm(client, EV, h["hold_id"], "alice")
    r = await client.delete(f"/events/{EV}/holds/{h['hold_id']}", params={"user_id": "alice"})
    assert r.status_code == 409
    assert (await stats(client, EV))["free"] == 0


async def test_redis_rebuilt_from_postgres_after_data_loss(client):
    await reset(client, EV, total_seats=10)
    for user in ("a", "b", "c"):
        h = (await hold(client, EV, user)).json()
        await confirm(client, EV, h["hold_id"], user)
    await hold(client, EV, "d")                                 # held, never paid

    # Redis loses everything for this event (restart without persistence, flush...)
    keys = [key async for key in app.state.store.r.scan_iter(match=f"ev:{EV}:*")]
    await app.state.store.r.delete(*keys)
    assert await load_event_into_redis(app.state.store, app.state.pool, EV)

    s = await stats(client, EV)
    assert s["confirmed"] == 3 and s["free"] == 7               # the hold is lost; sales aren't
    taken = await app.state.store.r.lrange(Keys(EV).free, 0, -1)
    assert len(set(taken)) == 7                                 # no duplicate seat numbers
