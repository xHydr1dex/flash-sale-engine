"""Simulated fans for the demo page: real HTTP clients hitting the real API.

app/demo.py starts these as separate processes, so the fans don't take CPU from the API's
own workers. Each process plays its share of the fans:

    python -m app.simulator --event 7 --mode safe --fans 2500 --shard 0 --shards 2 --run ab12

Progress goes to Redis under sim:<event>:..., and the demo page reads it from there.

How a fan behaves (the same for every mode, so the modes compare fairly):
  - arrives at a random moment in the first few seconds ("sales open at 10:00")
  - 10% double-click "Book"
  - waits 1-4 s on the payment page, then pays; a share walk away instead
  - if every seat is held, keeps refreshing for a while: held seats might come back

Edge mode (up to a million fans) works differently: see edge_node() below. Each process
plays an edge node of a CDN, and the waiting crowd is modeled; everything that reaches
the server is still real.
"""
import argparse
import asyncio
import json
import random
import time
from collections import Counter, defaultdict, deque

import aiohttp
import redis.asyncio as redis

from . import config, edge

FLUSH_EVERY_S = 0.3


# The fans use aiohttp, not httpx. Measured on this laptop, one process sending to a cheap
# endpoint: httpx got SLOWER with more requests in flight (680 req/s at 10, 149 at 400),
# aiohttp held about 3,000 req/s at any concurrency. A load generator slower than the
# server it tests would make the server look slow.
class Response:
    def __init__(self, status: int, body: bytes):
        self.status_code = status
        self._body = body

    def json(self):
        return json.loads(self._body) if self._body else {}


class Http:
    """A tiny client with the two methods the fans need."""

    def __init__(self, base: str, limit: int):
        self.base = base
        self.session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(limit=limit),
            # Generous: 10,000 fans on the simple version need about 77 s to be served
            # (it handles about 130 bookings/s). A shorter limit would turn slowness into
            # "errors" that are really the simulator giving up.
            timeout=aiohttp.ClientTimeout(total=180),
        )

    async def _send(self, method, path, **kw):
        async with self.session.request(method, self.base + path, **kw) as r:
            return Response(r.status, await r.read())

    def get(self, path):
        return self._send("GET", path)

    def post(self, path, json=None, headers=None):
        return self._send("POST", path, json=json, headers=headers)

    async def close(self):
        await self.session.close()


class Fans:
    def __init__(self, a):
        self.a = a
        self.ev = a.event
        self.r = redis.from_url(config.REDIS_URL, decode_responses=True)
        self.k = f"sim:{a.event}:"
        self.counts = Counter()
        self.lat = defaultdict(list)
        self.stopped = False
        # Requests in flight, per process: at most one per connection. Fans past that wait
        # here (cheap), like a browser waiting for a free connection.
        self.inflight = asyncio.Semaphore(a.connections)

    # ------------------------------------------------------------ bookkeeping
    def count(self, name, n=1):
        self.counts[name] += n

    async def timed(self, kind, request):
        """Send one request and record how long it took. The clock starts before the
        wait for a free slot: a fan stuck waiting experiences that as a slow site."""
        t = time.perf_counter()
        try:
            async with self.inflight:
                return await request
        finally:
            self.lat[kind].append(round((time.perf_counter() - t) * 1000, 1))
            self.counts["requests"] += 1

    async def flush(self):
        """Send this process's counters and timings to Redis; see if we were told to stop."""
        counts, self.counts = self.counts, Counter()
        lat, self.lat = self.lat, defaultdict(list)
        p = self.r.pipeline(transaction=False)
        for name, n in counts.items():
            whole = int(n)
            if n != whole:                       # modeled counts are fractional per tick:
                self.counts[name] += n - whole   # carry the remainder to the next flush
            if whole:
                p.hincrby(self.k + "counts", name, whole)
        for kind, vals in lat.items():
            if vals:
                p.rpush(self.k + "lat:" + kind, *vals)          # whole run, for the summary
                p.rpush(self.k + "recent:" + kind, *vals)       # last 500, for the live chart
                p.ltrim(self.k + "recent:" + kind, -500, -1)
        p.set(self.k + "heartbeat", int(time.time() * 1000), px=5000)
        p.get(self.k + "stop")
        res = await p.execute()
        if res[-1] == self.a.run:
            self.stopped = True

    async def flush_loop(self, stop: asyncio.Event):
        """Flush every 0.3 s; once `stop` is set, flush one last time and return.
        (A stop flag, not task.cancel(): see "Shutdown hung forever" in the README.)"""
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=FLUSH_EVERY_S)
            except asyncio.TimeoutError:
                pass
            await self.flush()

    # ------------------------------------------------------------ one fan
    async def fan(self, c, i):
        await asyncio.sleep(random.uniform(0, self.a.arrive_s))
        if self.stopped:
            return
        user = f"fan-{self.a.run}-{self.a.shard}-{i}"
        try:
            if self.a.mode == "naive":
                await self.naive(c, user)
            elif self.a.mode == "queue":
                await self.queue(c, user)
            else:
                await self.safe(c, user)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            self.count("error")
        finally:
            self.count("done")

    async def naive(self, c, user):
        r = await self.timed("book", c.post(f"/naive/events/{self.ev}/book",
                                             json={"user_id": user}))
        self.count({201: "got_ticket", 409: "sold_out"}.get(r.status_code, "error"))

    async def safe(self, c, user, token=""):
        headers = {"Idempotency-Key": f"{user}-click"}
        if token:
            headers["X-Queue-Token"] = token
        body = {"user_id": user}
        url = f"/events/{self.ev}/holds"
        # Keep refreshing while seats are only held: walk-aways' seats come back one hold
        # time after they leave, and can be held and dropped again. Give up only if this
        # drags on far longer than a few hold times.
        give_up_at = time.monotonic() + max(60, 3 * self.a.hold_seconds)

        double_click = random.random() < 0.1
        while True:
            if double_click:
                double_click = False
                r1, r2 = await asyncio.gather(
                    self.timed("hold", c.post(url, json=body, headers=headers)),
                    self.timed("hold", c.post(url, json=body, headers=headers)),
                )
                ok = [r for r in (r1, r2) if r.status_code in (200, 201)]
                if len(ok) == 2:
                    same = ok[0].json()["hold_id"] == ok[1].json()["hold_id"]
                    self.count("double_click_one_hold" if same else "double_click_two_holds")
                r = ok[0] if ok else r1
            else:
                r = await self.timed("hold", c.post(url, json=body, headers=headers))
            all_held = r.status_code == 409 and "held" in r.json().get("detail", "")
            if not all_held or time.monotonic() > give_up_at or self.stopped:
                break
            self.count("refreshed_all_held")
            await asyncio.sleep(random.uniform(1.5, 3.5))

        if r.status_code == 409:
            self.count("sold_out")
            return
        if r.status_code not in (200, 201):
            self.count("error")
            return
        if random.random() < self.a.abandon:
            self.count("walked_away")
            return
        await asyncio.sleep(random.uniform(1, 4))  # typing card details
        hold_id = r.json()["hold_id"]
        c2 = await self.timed("confirm", c.post(f"{url}/{hold_id}/confirm", json=body))
        self.count({200: "got_ticket", 410: "hold_expired"}.get(c2.status_code, "error"))

    async def queue(self, c, user):
        r = await self.timed("join", c.post(f"/events/{self.ev}/queue", json={"user_id": user}))
        if r.status_code != 200:
            self.count("error")
            return
        s = r.json()
        while s["status"] == "waiting":
            if self.stopped:
                return
            await asyncio.sleep(s["poll_after_ms"] / 1000)
            r = await self.timed("poll", c.get(f"/events/{self.ev}/queue/{user}"))
            if r.status_code != 200:
                self.count("error")
                return
            s = r.json()
        if s["status"] == "sold_out":
            self.count("sold_out")
            return
        self.count("let_in")
        await self.safe(c, user, token=s["token"])

    # ------------------------------------------------------------ edge mode
    async def edge_node(self, c, fans: int):
        """Play one edge node of a CDN serving `fans` people, up to a million.

        Real (reaches the server):  reserving places in blocks, fetching the status file a
            few times a second (as a CDN refreshes its cache), and every hold and payment
            by people who are let in.
        Modeled (counted, not sent): each person's join and their polls of the status
            file. A CDN answers those from its cache; one laptop can't send 100,000
            requests a second, so they're counted as "edge_requests".

        A waiting person is just a place number: this node keeps its places as ranges, in
        order. A person only becomes a real HTTP client (edge_fan) once the status file
        says their place has been let in.
        """
        tick = 0.05
        started = time.monotonic()
        blocks = deque()        # [first, last] places this node handed out, in order
        arrived = waiting = 0
        status = {"admitted": 0, "sold_out": False, "batch_size": 40, "batch_interval_ms": 500}
        next_status = 0.0
        active = set()

        while not self.stopped:
            now = time.monotonic()
            elapsed = now - started

            # 1. People arrive across arrive_s seconds. Lease places for them in ONE request.
            target = min(fans, int(fans * min(1.0, elapsed / self.a.arrive_s)))
            new = target - arrived
            if new > 0:
                arrived = target
                self.count("edge_requests", new)          # each join is answered by the edge
                if status["sold_out"]:
                    self.count("sold_out", new)           # the edge shows them "sold out"
                    self.count("done", new)
                else:
                    r = await self.timed("reserve", c.post(
                        f"/edge/events/{self.ev}/reserve?count={new}",
                        headers={"X-Edge-Secret": config.EDGE_SECRET}))
                    if r.status_code != 200:
                        self.count("error", new)
                        self.count("done", new)
                    else:
                        b = r.json()
                        blocks.append([b["first"], b["last"]])
                        waiting += new

            # 2. Refresh the cached status file, as a CDN would (a few times a second).
            if now >= next_status:
                next_status = now + 0.25
                r = await self.timed("status", c.get(f"/edge/events/{self.ev}/status.json"))
                if r.status_code == 200:
                    status = r.json()

            # 3. Everyone whose place is now let in becomes a real fan.
            while blocks and blocks[0][0] <= status["admitted"]:
                first, last = blocks[0]
                upto = min(last, status["admitted"])
                for place in range(first, upto + 1):
                    task = asyncio.create_task(self.edge_fan(c, place))
                    active.add(task)
                    task.add_done_callback(active.discard)
                waiting -= upto - first + 1
                if upto == last:
                    blocks.popleft()
                else:
                    blocks[0][0] = upto + 1

            # 4. Sold out: everyone still waiting here reads it in the status file.
            if status["sold_out"] and waiting:
                self.count("sold_out", waiting)
                self.count("done", waiting)
                waiting = 0
                blocks.clear()

            # 5. Model the waiting crowd's polling of the cached file.
            self.count("edge_requests", self._poll_rate(waiting, status) * tick)

            if arrived >= fans and not waiting and not active:
                break
            await asyncio.sleep(tick)

        if active:  # stopped early: let people mid-booking finish
            await asyncio.gather(*active, return_exceptions=True)

    @staticmethod
    def _poll_rate(waiting: int, status: dict) -> float:
        """Requests/s that `waiting` people make polling the status file, using the same
        rule as the central waiting room: about when your batch comes up, 1 to 10 s.
        The closest ~1,000 poll faster; everyone further back polls every 10 s."""
        if waiting <= 0:
            return 0.0
        per_batch_ms = status["batch_interval_ms"] * 0.8
        batch = max(1, status["batch_size"])
        near = min(waiting, int(10_000 / per_batch_ms * batch))   # people who wait < 10 s
        rate = (waiting - near) / 10.0
        for ahead in range(0, near, 25):                           # step 25: close enough
            wait_s = max(1.0, (ahead / batch) * per_batch_ms / 1000)
            rate += min(25, near - ahead) / wait_s
        return rate

    async def edge_fan(self, c, place: int):
        """One person whose place was let in: from here on, everything is real HTTP."""
        user = f"fan-{self.a.run}-{self.a.shard}-{place}"
        try:
            self.count("let_in")
            # The edge node signed this token when the person joined; doing it now gives
            # the same token, since it only holds the event, the user and the place.
            await self.safe(c, user, token=edge.sign(self.ev, user, place))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            self.count("error")
        finally:
            self.count("done")

    # ------------------------------------------------------------ the end
    async def finish(self, c):
        """The last process to finish writes the run's summary into the history."""
        done = await self.r.hincrby(self.k + "state", "shards_done", 1)
        if done < self.a.shards:
            return
        state = await self.r.hgetall(self.k + "state")
        counts = await self.r.hgetall(self.k + "counts")
        stats = (await c.get(f"/events/{self.ev}/stats")).json()
        step = "book" if self.a.mode == "naive" else "hold"
        lat = sorted(float(x) for x in await self.r.lrange(self.k + "lat:" + step, 0, -1))

        def pct(p):
            return lat[min(len(lat) - 1, int(len(lat) * p))] if lat else None

        naive = self.a.mode == "naive"
        summary = {
            "run": self.a.run,
            "mode": self.a.mode,
            "fans": int(state.get("fans", 0)),
            "seats": stats["total_seats"],
            "sold": stats["naive_sold"] if naive else stats["confirmed"],
            "oversold": stats["naive_oversold"] if naive else stats["oversold"],
            "booking_p50_ms": pct(0.5),
            "booking_p99_ms": pct(0.99),
            "errors": int(counts.get("error", 0)),
            # Requests that reached the server, and (edge mode) requests the CDN answered.
            "server_requests": int(counts.get("requests", 0)),
            "edge_requests": int(counts.get("edge_requests", 0)),
            "seconds": round((time.time() * 1000 - int(state["started_ms"])) / 1000, 1),
            "stopped": self.stopped,
        }
        p = self.r.pipeline()
        p.lpush(self.k + "history", json.dumps(summary))
        p.ltrim(self.k + "history", 0, 9)
        p.hset(self.k + "state", mapping={"state": "stopped" if self.stopped else "done",
                                          "finished_ms": int(time.time() * 1000)})
        await p.execute()


async def main(a):
    fans = Fans(a)
    mine = a.fans // a.shards + (1 if a.shard < a.fans % a.shards else 0)
    c = Http(a.base, a.connections)
    try:
        stop = asyncio.Event()
        flusher = asyncio.create_task(fans.flush_loop(stop))
        if a.mode == "edge":
            await fans.edge_node(c, mine)
        else:
            await asyncio.gather(*(fans.fan(c, i) for i in range(mine)))
        stop.set()
        await flusher
        await fans.finish(c)
    finally:
        await c.close()
        await fans.r.aclose()


def parse():
    p = argparse.ArgumentParser(description="Simulated fans for the Rush demo")
    p.add_argument("--event", type=int, default=7)
    p.add_argument("--mode", choices=["naive", "safe", "queue", "edge"], default="safe")
    p.add_argument("--fans", type=int, default=2000)
    p.add_argument("--shard", type=int, default=0)
    p.add_argument("--shards", type=int, default=1)
    p.add_argument("--run", default="manual")
    p.add_argument("--abandon", type=float, default=0.15)
    p.add_argument("--hold-seconds", type=int, default=30)
    p.add_argument("--arrive-s", type=float, default=3.0)
    p.add_argument("--connections", type=int, default=400)
    p.add_argument("--base", default="http://127.0.0.1:8000")
    return p.parse_args()


if __name__ == "__main__":
    asyncio.run(main(parse()))
