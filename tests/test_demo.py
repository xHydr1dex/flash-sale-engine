"""The demo page's backend: opening sales and the state the page draws.
(Uses the demo's event 7, so running the tests resets whatever the demo page showed.)
The fan processes aren't started here: they need the real server on port 8000."""
from .conftest import hold, confirm


async def open_sales(client, mode, hold_seconds=30):
    r = await client.post("/demo/api/open", json={"mode": mode, "hold_seconds": hold_seconds})
    assert r.status_code == 200, r.text


async def test_open_sales_gives_a_fresh_arena(client):
    await open_sales(client, "safe")
    s = (await client.get("/demo/api/state")).json()
    assert s["opened"] and s["mode"] == "safe"
    assert s["seats"] == "f" * 500                       # one character per seat, all free
    assert s["stats"]["confirmed"] == 0
    assert not s["sim"]["running"] and s["sim"]["state"] is None   # no rush yet


async def test_seat_map_shows_held_and_sold_seats(client):
    await open_sales(client, "safe")
    a = (await hold(client, 7, "alice")).json()
    b = (await hold(client, 7, "bob")).json()
    await confirm(client, 7, b["hold_id"], "bob")
    seats = (await client.get("/demo/api/state")).json()["seats"]
    assert seats[a["seat_no"] - 1] == "h" and seats[b["seat_no"] - 1] == "s"
    assert seats.count("f") == 498


async def test_reopening_resets_bookings_and_changes_the_sale(client):
    await open_sales(client, "naive")
    first = (await client.get("/demo/api/state")).json()["opened_ms"]
    await client.post("/naive/events/7/book", json={"user_id": "alice"})
    await open_sales(client, "queue")
    s = (await client.get("/demo/api/state")).json()
    assert s["mode"] == "queue" and s["stats"]["naive_sold"] == 0
    assert s["opened_ms"] >= first                       # the page restarts the phone on change


async def test_unknown_mode_is_refused(client):
    r = await client.post("/demo/api/open", json={"mode": "chaos"})
    assert r.status_code == 422
