"""Phase 3: atomic seat-taking, double-click protection, and safe confirms."""
import asyncio

from .conftest import confirm, hold, reset, stats

EV = 901


async def test_many_users_never_get_more_seats_than_exist(client):
    await reset(client, EV, total_seats=50)
    users = [f"u{i}" for i in range(400)]
    results = await asyncio.gather(*(hold(client, EV, u) for u in users))

    won = [(u, r.json()) for u, r in zip(users, results) if r.status_code == 201]
    assert len(won) == 50
    assert len({h["seat_no"] for _, h in won}) == 50       # all different seats
    assert all(r.status_code in (201, 409) for r in results)

    # Confirm them all at once too: still exactly 50 bookings.
    confirms = await asyncio.gather(*(confirm(client, EV, h["hold_id"], u) for u, h in won))
    assert all(c.status_code == 200 for c in confirms), [c.text for c in confirms][:3]
    s = await stats(client, EV)
    assert s["confirmed"] == 50 and s["oversold"] == 0 and s["double_booked_seats"] == 0
    assert s["free"] == 0 and s["unaccounted"] == 0


async def test_holds_report_sold_out_vs_all_held(client):
    await reset(client, EV, total_seats=1)
    assert (await hold(client, EV, "a")).status_code == 201
    r = await hold(client, EV, "b")
    assert r.status_code == 409 and "held" in r.json()["detail"]


async def test_double_click_returns_the_same_hold(client):
    await reset(client, EV, total_seats=10)
    clicks = await asyncio.gather(*(hold(client, EV, "alice", key="click-1") for _ in range(20)))
    ids = {c.json()["hold_id"] for c in clicks}
    assert len(ids) == 1                                    # one hold, not twenty
    assert sorted(c.status_code for c in clicks) == [200] * 19 + [201]
    assert (await stats(client, EV))["held"] == 1


async def test_same_key_different_users_are_separate(client):
    await reset(client, EV, total_seats=10)
    a = await hold(client, EV, "alice", key="k")
    b = await hold(client, EV, "bob", key="k")
    assert a.json()["hold_id"] != b.json()["hold_id"]


async def test_confirm_twice_books_once(client):
    await reset(client, EV, total_seats=5)
    h = (await hold(client, EV, "alice")).json()
    results = await asyncio.gather(*(confirm(client, EV, h["hold_id"], "alice") for _ in range(10)))
    codes = [r.status_code for r in results]
    assert 200 in codes and set(codes) <= {200, 409}         # 409 = "another confirm in progress"
    again = await confirm(client, EV, h["hold_id"], "alice")
    assert again.status_code == 200 and again.json()["seat_no"] == h["seat_no"]
    assert (await stats(client, EV))["confirmed"] == 1


async def test_cannot_confirm_someone_elses_hold(client):
    await reset(client, EV, total_seats=5)
    h = (await hold(client, EV, "alice")).json()
    assert (await confirm(client, EV, h["hold_id"], "mallory")).status_code == 404


async def test_postgres_rejects_a_seat_sold_twice(client):
    """The backstop: even if Redis handed out a seat twice, Postgres refuses the second sale."""
    await reset(client, EV, total_seats=2)
    h1 = (await hold(client, EV, "alice")).json()
    assert (await confirm(client, EV, h1["hold_id"], "alice")).status_code == 200
    # Simulate a Redis bug: put the sold seat back on the free list.
    from app.main import app
    from app.store import Keys
    await app.state.store.r.lpush(Keys(EV).free, h1["seat_no"])
    h2 = (await hold(client, EV, "bob")).json()
    assert h2["seat_no"] == h1["seat_no"]                  # Redis was fooled...
    r = await confirm(client, EV, h2["hold_id"], "bob")
    assert r.status_code == 409                             # ...Postgres was not
    s = await stats(client, EV)
    assert s["confirmed"] == 1 and s["double_booked_seats"] == 0


async def test_unknown_event(client):
    assert (await hold(client, 999_999, "x")).status_code == 404
