"""The waiting room at the edge: signed places in line, a cacheable status file."""
import asyncio

from app import edge
from app.main import app
from app.store import Keys

from .conftest import hold, reset

EV = 904
EDGE = dict(edge_queue=True, batch_size=2, batch_interval_ms=200)
SECRET = {"X-Edge-Secret": "dev-edge-secret"}


async def join(client, user):
    r = await client.post(f"/edge/events/{EV}/join", json={"user_id": user})
    assert r.status_code == 200, r.text
    return r.json()


async def status(client):
    r = await client.get(f"/edge/events/{EV}/status.json")
    assert r.status_code == 200
    return r


async def wait_admitted(client, position, timeout=5.0):
    for _ in range(int(timeout / 0.1)):
        if (await status(client)).json()["admitted"] >= position:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"place {position} never let in")


def test_tokens_cant_be_forged_or_altered():
    t = edge.sign(EV, "alice", 7)
    assert edge.verify(t) == (EV, "alice", 7)
    body, mac = t[len("e1."):].split(".")
    better_place = edge.sign(EV, "alice", 1).split(".")[1]
    assert edge.verify(f"e1.{better_place}.{mac}") is None     # body swapped, old signature
    assert edge.verify(t[:-2] + "xx") is None                   # signature altered
    assert edge.verify("e1.garbage") is None


async def test_places_go_in_order_and_status_is_cacheable(client):
    await reset(client, EV, total_seats=10, **EDGE)
    places = [(await join(client, f"u{i}"))["position"] for i in range(3)]
    assert places == [1, 2, 3]
    r = await status(client)
    assert r.headers["cache-control"] == "public, max-age=1"
    body = r.json()
    assert body["joined"] == 3 and body["seats_left"] == 10 and not body["sold_out"]


async def test_reserving_a_block_takes_one_request_for_many_places(client):
    await reset(client, EV, total_seats=10, **EDGE)
    assert (await client.post(f"/edge/events/{EV}/reserve", params={"count": 1000})).status_code == 403
    r = await client.post(f"/edge/events/{EV}/reserve", params={"count": 1000}, headers=SECRET)
    assert r.json() == {"first": 1, "last": 1000}
    r = await client.post(f"/edge/events/{EV}/reserve", params={"count": 500}, headers=SECRET)
    assert r.json() == {"first": 1001, "last": 1500}


async def test_booking_needs_a_genuine_admitted_unused_token(client):
    await reset(client, EV, total_seats=10, **EDGE)
    a = await join(client, "alice")
    await wait_admitted(client, a["position"])

    assert (await hold(client, EV, "alice")).status_code == 403                    # no token
    assert (await hold(client, EV, "mallory", token=a["token"])).status_code == 403  # not hers
    forged = edge.sign(EV, "alice", a["position"]).replace("e1.", "e1.x", 1)
    assert (await hold(client, EV, "alice", token=forged)).status_code == 403

    r = await hold(client, EV, "alice", token=a["token"])
    assert r.status_code == 201
    again = await hold(client, EV, "alice", key="second-click", token=a["token"])
    assert again.status_code == 403                                                # single use
    retry = await hold(client, EV, "alice", token=a["token"])
    assert retry.status_code == 200 and retry.json()["hold_id"] == r.json()["hold_id"]


async def test_cant_book_before_your_turn(client):
    await reset(client, EV, total_seats=10, batch_size=1, edge_queue=True,
                batch_interval_ms=60_000)
    await client.post(f"/edge/events/{EV}/reserve", params={"count": 50}, headers=SECRET)
    late = await join(client, "late")                                              # place 51
    r = await hold(client, EV, "late", token=late["token"])
    assert r.status_code == 403
    assert await app.state.store.r.get(Keys(EV).q_used(late["position"])) is None  # not used up


async def test_status_reports_sold_out(client):
    await reset(client, EV, total_seats=1, **EDGE)
    a = await join(client, "alice")
    await wait_admitted(client, a["position"])
    h = (await hold(client, EV, "alice", token=a["token"])).json()
    await client.post(f"/events/{EV}/holds/{h['hold_id']}/confirm", json={"user_id": "alice"})
    await asyncio.sleep(edge.STATUS_CACHE_S + 0.05)                               # cache expires
    assert (await status(client)).json()["sold_out"] is True


async def test_central_queue_events_refuse_edge_joins(client):
    await reset(client, EV, total_seats=10, queue_enabled=True)
    r = await client.post(f"/edge/events/{EV}/join", json={"user_id": "x"})
    assert r.status_code == 409
