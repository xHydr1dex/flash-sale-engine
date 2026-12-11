"""Phase 5: the waiting room lets people in batch by batch, in order."""
import asyncio

from .conftest import hold, reset

EV = 903
QUEUED = dict(queue_enabled=True, batch_size=2, batch_interval_ms=300)


async def join(client, user):
    return await client.post(f"/events/{EV}/queue", json={"user_id": user})


async def poll(client, user):
    return (await client.get(f"/events/{EV}/queue/{user}")).json()


async def wait_until_admitted(client, user, timeout=5.0):
    for _ in range(int(timeout / 0.1)):
        s = await poll(client, user)
        if s["status"] != "waiting":
            return s
        await asyncio.sleep(0.1)
    raise AssertionError(f"{user} never admitted")


async def test_booking_requires_the_queue(client):
    await reset(client, EV, total_seats=10, **QUEUED)
    r = await hold(client, EV, "sneaky")
    assert r.status_code == 403
    r = await hold(client, EV, "sneaky", token="made-up-token")
    assert r.status_code == 403


async def test_positions_are_handed_out_in_order_and_kept_on_refresh(client):
    await reset(client, EV, total_seats=10, batch_size=1, queue_enabled=True,
                batch_interval_ms=60_000)
    positions = [(await join(client, f"u{i}")).json()["position"] for i in range(5)]
    assert positions == [1, 2, 3, 4, 5]
    assert (await join(client, "u2")).json()["position"] == 3      # refresh keeps your place
    s = await poll(client, "u4")
    # Position 5; at most one person let in (batch of 1, next batch in 60 s), so at least
    # 3 people (positions 2-4) are still in front.
    assert s["status"] == "waiting" and s["ahead"] >= 3
    first = await poll(client, "u0")
    assert first["status"] == "admitted" or first["ahead"] == 0  # nobody in front of #1


async def test_batches_admit_in_order_and_token_works_once(client):
    await reset(client, EV, total_seats=10, **QUEUED)
    for i in range(6):
        await join(client, f"u{i}")

    first = await wait_until_admitted(client, "u0")
    # One tick admits 2 people. u5 is 3 batches back, so must still be waiting now.
    assert (await poll(client, "u5"))["status"] == "waiting"

    r = await hold(client, EV, "u0", token=first["token"])
    assert r.status_code == 201
    # The same token can't book a second seat (different click = different idempotency key)...
    again = await hold(client, EV, "u0", key="another-click", token=first["token"])
    assert again.status_code == 403
    # ...even after polling the queue again, which hands back the same, used token.
    s = await poll(client, "u0")
    assert (await hold(client, EV, "u0", key="third", token=s["token"])).status_code == 403
    # But a retry of the FIRST click still returns the first hold (idempotency wins).
    retry = await hold(client, EV, "u0", token=first["token"])
    assert retry.status_code == 200 and retry.json()["hold_id"] == r.json()["hold_id"]

    last = await wait_until_admitted(client, "u5")
    assert last["status"] == "admitted"


async def test_someone_elses_token_is_useless(client):
    await reset(client, EV, total_seats=10, **QUEUED)
    await join(client, "alice")
    token = (await wait_until_admitted(client, "alice"))["token"]
    assert (await hold(client, EV, "mallory", token=token)).status_code == 403


async def test_queue_reports_sold_out(client):
    await reset(client, EV, total_seats=1, **QUEUED)
    await join(client, "alice")
    await join(client, "bob")
    a = await wait_until_admitted(client, "alice")
    h = (await hold(client, EV, "alice", token=a["token"])).json()
    await client.post(f"/events/{EV}/holds/{h['hold_id']}/confirm", json={"user_id": "alice"})
    await asyncio.sleep(0.4)
    assert (await poll(client, "bob"))["status"] in ("sold_out", "admitted")
    # Bob may have been let in in the same batch as Alice; either way he can't get a seat.
    b = await poll(client, "bob")
    if b["status"] == "admitted":
        assert (await hold(client, EV, "bob", token=b["token"])).status_code == 409
