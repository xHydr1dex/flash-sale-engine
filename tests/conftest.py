"""Test helpers. Tests use the real Redis and Postgres (event ids 900+ so they
don't disturb event 1, which the load tests use)."""
import asyncio
import os

# The API server may be running too, holding 4 workers x 20 Postgres connections.
# Keep the tests' own pool small so both fit under Postgres' limit of 100.
os.environ.setdefault("PG_POOL_SIZE", "5")

import httpx  # noqa: E402
import pytest  # noqa: E402

from app.main import app  # noqa: E402

ADMIN = {"X-Admin-Token": "dev"}


@pytest.fixture
async def client():
    lifespan = app.router.lifespan_context(app)
    await lifespan.__aenter__()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    # Shut the app down, but fail loudly (with every pending task's stack) instead of
    # hanging forever if something never lets go.
    try:
        await asyncio.wait_for(lifespan.__aexit__(None, None, None), timeout=10)
    except asyncio.TimeoutError:
        for task in asyncio.all_tasks():
            task.print_stack()
        raise


async def reset(client, event_id, **setup):
    r = await client.post(f"/admin/events/{event_id}/reset", json=setup, headers=ADMIN)
    assert r.status_code == 200, r.text


async def hold(client, event_id, user, key=None, token=""):
    headers = {"Idempotency-Key": key or f"{user}-click"}
    if token:
        headers["X-Queue-Token"] = token
    return await client.post(f"/events/{event_id}/holds", json={"user_id": user}, headers=headers)


async def confirm(client, event_id, hold_id, user):
    return await client.post(
        f"/events/{event_id}/holds/{hold_id}/confirm", json={"user_id": user}
    )


async def stats(client, event_id):
    return (await client.get(f"/events/{event_id}/stats")).json()
