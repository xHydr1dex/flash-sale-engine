# Rush: a ticket system that never oversells

10,000 people hit "Book" for 500 seats in the same second. A simple booking app sells
the same seats over and over. Rush sells exactly 500, and a load test proves it. With a
waiting room at the edge, it handles **a million people in line** while the server
answers about 2,000 requests.

**Watch it: [flash-sale-engine-web.vercel.app](https://flash-sale-engine-web.vercel.app)**
(recordings of real runs; [run it yourself](#how-to-run-it) to book a seat live).

Built with FastAPI, Redis (Lua scripts), Postgres and k6, plus a live demo page in plain
HTML, CSS and SVG with no build step.

![The simple version: 10,000 tickets sold for a 500-seat arena. The pink block is 9,500 people with tickets and no seat.](docs/simple-oversells.png)

*The simple version under a 10,000-fan rush: 10,000 tickets sold for 500 seats. Every pink
dot outside the arena wall is a person holding a ticket for a seat that doesn't exist.*

![A million fans through the waiting room at the edge: 500 sold, none twice; about 2,000 requests reached the server.](docs/million-at-the-edge.png)

*A million fans through the waiting room at the edge: sold out with none sold twice. The
server answered about 2,000 requests; a CDN would have answered the other ~7 million.*

| Same rush, same laptop | Seats sold | Oversold | Slowest bookings (p99) |
|---|---|---|---|
| Naive version | 10,000 | **9,500** | 18.4 s |
| Rush, safe booking | 500 | **0** | 5.1 s |
| Rush, safe booking + waiting room | 500 | **0** | **53 ms** |
| Rush, waiting room at the edge, **1,000,000 fans** | 500 | **0** | about 110 ms |

**What's in it**
- **No overselling, by construction:** seats are handed out by atomic Redis Lua scripts,
  and Postgres refuses a second sale of any seat even if Redis were wrong.
- **Double-clicks book once** (idempotency keys). **Holds expire** after a few minutes and
  the seat goes back on sale.
- **Two waiting rooms:** a central one, and one at the edge (signed tokens and a
  cacheable status file) whose server load doesn't grow with the line.
- **Proof:** k6 load tests, 29 automated tests against real Redis and Postgres, and a
  live demo page where you can release up to a million simulated fans and buy a ticket
  yourself while they rush.

Full numbers: [results/REPORT.md](results/REPORT.md). The rest of this file explains what
every part does, phase by phase, in the order it was built.

---

## How to run it

Everything runs inside **WSL Ubuntu** (Linux, like a real server). You edit files in
VS Code on Windows as usual; WSL sees the same folder under `/mnt/c/...`. On Ubuntu
itself, run the same scripts without the `wsl -d Ubuntu --` prefix (with `sudo` for setup).

```powershell
# One time: installs Redis, Postgres, a Python venv and k6 inside Ubuntu
wsl -d Ubuntu -u root -- bash scripts/setup_wsl.sh

# Terminal 1: start the API (8 worker processes on http://localhost:8000)
wsl -d Ubuntu -- bash scripts/start.sh

# Terminal 2: tests, then the three load tests + report
wsl -d Ubuntu -- bash -c "~/.venvs/rush/bin/python -m pytest -q"
wsl -d Ubuntu -- bash scripts/run_all.sh

# Stop the API (closing the terminal does NOT stop it inside WSL)
wsl -d Ubuntu -- bash scripts/stop.sh
```

Windows can reach the API at `http://localhost:8000` (WSL forwards the port).

- **The concert demo:** http://localhost:8000 (see [The demo page](#the-demo-page))
- Interactive API docs: http://localhost:8000/docs

Run one load test with your own numbers:
`wsl -d Ubuntu -- k6 run -e REQUESTS=20000 -e VUS=2000 -e SEATS=1000 loadtest/safe.js`

**Secrets are local-development defaults** (`ADMIN_TOKEN=dev`, `EDGE_SECRET=dev-edge-secret`,
database password `rush`), all in `app/config.py` and overridable with environment
variables. Set real values before running this anywhere but your own machine.

### The hosted demo (recorded runs)

The live demo needs the server, Redis, Postgres and fan processes running, which static
hosting can't do. So the hosted version **replays recordings of real runs**: when the page
finds no server behind it, it plays `web/recordings/*.json` through the same arena,
charts and numbers, with a playback speed control and a banner saying it's a recording.
The phone points to this repository instead of booking. Open
`http://localhost:8000/demo/?replay` to see that version locally.

- **Make new recordings** (API running): `wsl -d Ubuntu -- ~/.venvs/rush/bin/python scripts/record_demo.py`.
  It records each booking system (simple 10,000 fans, safe and waiting room 3,000, edge
  1,000,000) at five frames a second.
- **Deploy on Vercel:** import this repository on vercel.com, set **Root Directory** to
  `web`, framework preset **Other**, no build command. Every push to `main` redeploys.

---

## Project map: what does what

| Path | What it does |
|---|---|
| **app/** | **The API** |
| `app/main.py` | Creates the FastAPI app. On startup: opens Postgres and Redis, rebuilds Redis if it lost data, starts the background loop. |
| `app/config.py` | All settings, read from environment variables, with local defaults. |
| `app/schema.sql` | Postgres tables. Run on every startup (safe to repeat). |
| `app/db.py` | Postgres connection pool. Runs the schema under a lock so workers don't collide. |
| `app/store.py` | Redis connection, **every Redis key name**, and the loader for the Lua scripts. |
| `app/events.py` | Admin reset, `/stats`, and rebuilding Redis from Postgres. |
| `app/naive.py` | **Phase 2.** The deliberately broken booking endpoint. |
| `app/booking.py` | **Phases 3–4.** Hold, confirm, release, and look up a seat. |
| `app/waiting_room.py` | **Phase 5.** Join the queue, poll your position, get a booking token. |
| `app/edge.py` | **Phase 7.** The waiting room at the edge: signed places in line, a cacheable status file. |
| `app/background.py` | **Phases 4–5.** Loop in every worker: expire old holds, let in the next batch. |
| `app/demo.py` | **Demo.** Open sales in a mode, release simulated fans, report live state to the page. |
| `app/simulator.py` | **Demo.** Simulated fans: real HTTP clients, run as separate processes. |
| **web/** | **The demo page** (plain HTML, CSS and JavaScript; no build step) |
| `index.html` | Layout: controls, arena, phone. |
| `styles.css` | The look: a gig poster on ticket stock. |
| `app.js` | Reads the live stream (`/demo/api/stream`) and animates between updates; runs the phone's ticket flow. With no server behind it, replays the recordings instead. |
| `recordings/` | Recorded real runs of each booking system, played by the hosted demo. |
| **app/lua/** | **The atomic parts.** Each script runs in Redis start to finish, with nothing in between. |
| `hold.lua` | Idempotency check, queue-token check, take a free seat, start its 5-minute clock. |
| `confirm.lua` | Check the hold is yours and still valid; take it off the clock. |
| `finish.lua` | After the Postgres write: mark confirmed, or undo. |
| `release.lua` | Give a held seat back early. |
| `reap.lua` | Return seats from expired holds. |
| `join.lua` | Give out the next place in line (the same place if you rejoin). |
| `admit.lua` | Let the next batch in, at most once per interval. |
| **tests/** | **29 automated tests** against real Redis and Postgres (`pytest`). Running them resets the demo's event. |
| **loadtest/** | **k6 scripts** |
| `naive.js` | 10,000 clicks on the naive endpoint. |
| `safe.js` | 10,000 users on hold → confirm; 10% double-click. |
| `rush.js` | 10,000 users through the waiting room; 20% abandon their hold. |
| `lib.js` | Shared: reset the event, read final stats, write `results/<test>.json`. |
| **docs/** | Screenshots for this README. |
| **scripts/** | |
| `setup_wsl.sh` | One-time install of everything inside WSL. |
| `start.sh` / `stop.sh` | Start and stop the API. |
| `run_all.sh` | Runs the three load tests, then `report.py`. |
| `record_demo.py` | Records real runs into `web/recordings/` for the hosted (replay) demo. |
| `report.py` | Turns `results/*.json` into `results/REPORT.md`. |

---

## Phase 1: the skeleton

**Goal:** one event, a database, a cache and a health check. No booking yet.

### Two stores, two jobs

| | Redis | Postgres |
|---|---|---|
| Role | Decides *who gets a seat*, fast | Keeps the *permanent record* |
| Holds | Free seats, active holds, the queue | Events, seats, confirmed bookings |
| If it dies | Rebuilt from Postgres on startup | Data is on disk |

Redis keeps everything in memory and runs **one command (or one Lua script) at a time**,
start to finish. That makes it very fast and free of race conditions. Postgres is
slower but durable. Redis handles the thousands of "can I have a seat?" requests per
second; Postgres is written to only when someone actually buys.

### Tables (`app/schema.sql`)

- **`events`**: one row per event, including the hold time and waiting-room settings.
- **`seats`**: one row per physical seat (1..500). A booking must point at a real seat,
  so "seat 501" is impossible at the database level.
- **`bookings`**: confirmed sales. `UNIQUE (event_id, seat_no)` means a seat can't be
  sold twice even if every other layer had a bug. `UNIQUE (hold_id)` means confirming the
  same hold twice books once.
- **`naive_bookings`**: used only by phase 2's broken endpoint. **No constraints**, like a
  first draft.

### Redis keys (`app/store.py`)

All keys for event 1 start with `ev:1:`, so a reset can wipe them in one sweep.

| Key | Type | Holds |
|---|---|---|
| `ev:1:cfg` | hash | total seats, hold time, queue settings (copied from Postgres) |
| `ev:1:free` | list | free seat numbers |
| `ev:1:holds` | sorted set | hold id → expiry time; sorted, so finding expired holds is cheap |
| `ev:1:hold:<id>` | hash | seat, user, expiry, status (`held` → `confirming` → `confirmed`, or `expired` / `released` / `failed`) |
| `ev:1:idem:<user>:<key>` | string | which hold an Idempotency-Key produced |
| `ev:1:q:seq`, `ev:1:q:admitted` | counters | last place in line handed out; everyone up to here may book |
| `ev:1:q:user:<user>` | string | your place in line |
| `ev:1:access:<token>` | string | the user a booking token belongs to, then `used` |

### Rebuilding Redis after a crash

On startup, `rebuild_missing_events()` checks each event in Postgres. If Redis has
forgotten it, the free list is rebuilt as *all seats minus the ones in `bookings`*.
Bookings are never lost. Seats that were only *held* come back as free, which is
acceptable because a hold is a 5-minute reservation, not a sale.
(Tested: `test_redis_rebuilt_from_postgres_after_data_loss`.)

---

## Phase 2: the naive version, and watching it fail

`app/naive.py` does what most first drafts do:

```
1. READ   SELECT naive_available FROM events      -> 1 left
2. WRITE  UPDATE events SET naive_available = 0
3. WRITE  INSERT INTO naive_bookings ...
```

It works perfectly with one user. With 1,000 at once, hundreds of requests read the same
number before any of them writes, and all of them "win":

```
request A: reads 1        request B: reads 1      <- both see a seat left
request A: writes 0, books    request B: writes 0, books   <- same last seat, sold twice
```

**Result: 10,000 "booked" responses for 500 seats (9,500 oversold).**

It is also **slow: 134 requests/s, with a p99 of 18 s.** Every request updates the *same*
row in `events`. Postgres makes updates to one row wait in line, and each one waits for
a disk flush before committing. On this laptop a flush takes about 4 ms (measured with
`pg_test_fsync`), and each request does two writes, so it tops out at roughly 125
requests/s. That is the "hot row" problem: thousands of requests fighting over one row.

---

## Phase 3: booking that can't oversell

Two changes fix both problems: seats are handed out **in Redis, by an atomic script**,
and Postgres is written to only for actual sales.

### The atomic seat grab (`app/lua/hold.lua`)

```
LPOP ev:1:free        -> "17"  (seat 17 is now yours and nobody else's)
```

`LPOP` removes and returns one item, in one step. Two requests can't both get seat 17;
Redis runs one after the other. The whole hold script (check, take, record) is one Lua
script, so nothing can happen between its lines.

### Double-click protection: the Idempotency-Key

The browser makes up a random key when the "Book" button appears and sends it as a
header. A double-click or a network retry sends **the same key**:

```
POST /events/1/holds   Idempotency-Key: 7f3a...   -> 201, hold abc, seat 17
POST /events/1/holds   Idempotency-Key: 7f3a...   -> 200, hold abc, seat 17  (same answer)
```

The script stores `key → hold id` in the same atomic step that creates the hold, so even
twenty simultaneous clicks produce one hold. Keys are per user, so two users can't clash.
**Load test: 56 real double-clicks, 0 extra holds.** (Tested: `test_double_click_returns_the_same_hold`.)

### Confirming a hold: two steps, in a careful order

1. `confirm.lua` (atomic): is the hold yours, still `held`, not expired? Then take it off
   the expiry clock and mark it `confirming`. From here, nothing can give the seat away.
2. `INSERT INTO bookings`. Postgres is the record of truth.
3. `finish.lua`: mark `confirmed`. If the INSERT failed (database down), put the seat back
   on sale and tell the user to try again.

Calling confirm twice is safe: `UNIQUE (hold_id)` makes the second insert do nothing, and
the second call returns the same booking.

### The safety net

Even if Redis had a bug and handed seat 17 out twice, `UNIQUE (event_id, seat_no)` would
make the second sale fail. (Tested: `test_postgres_rejects_a_seat_sold_twice` corrupts
Redis on purpose; Postgres still refuses.)

**Result: 500 sold, 0 oversold, 1,767 requests/s.** But the slowest 1% still wait
**5 seconds**. Phase 6 explains why.

---

## Phase 4: holds that expire

You get a seat for 5 minutes (`hold_seconds`) while you pay. If you don't, it goes back
on sale.

- **Expiry:** each hold is in the sorted set `ev:1:holds`, scored by expiry time.
  `reap.lua` takes everything with a score in the past, returns those seats to the free
  list, and marks the holds `expired`, all in one step.
- **Who runs it:** `app/background.py`, a loop in every worker, every 0.25 s. Eight
  workers running it at once is fine: the first one removes an expired hold, and the
  others find nothing to do.
- **Paying late:** `confirm.lua` checks the clock itself, so a payment one millisecond after
  expiry is refused (`410 Gone`) even if the reaper hasn't run yet.
- **Cancel:** `DELETE /events/1/holds/{id}` gives the seat back. Pressing it five times
  returns one seat, not five: the seat is only returned if the hold was still on the clock.

**Load test: 135 people walked away from their hold; every one of those seats expired and
was sold to someone else. Final count: exactly 500.**

---

## Phase 5: the waiting room

Every server has a ceiling (here about 1,800 requests/s). Past it, requests wait in line
*inside* the server, and the unlucky ones wait seconds. A waiting room moves that line
**outside** the booking path:

```
POST /events/1/queue          -> {"status": "waiting", "position": 4213, "ahead": 3900,
                                  "poll_after_ms": 10000}
GET  /events/1/queue/{user}   -> ... later ...
                              -> {"status": "admitted", "token": "Qx9..."}
POST /events/1/holds   X-Queue-Token: Qx9...   -> your seat
```

- **Place in line** (`join.lua`): a counter hands out 1, 2, 3... Rejoining (refreshing the
  page) keeps your place.
- **Batches** (`admit.lua`): every `batch_interval_ms`, raise `admitted` by `batch_size`,
  but never by more than the number of free seats. If all seats are held, nobody moves
  until some expire. Every worker calls it, and it checks the time of the last batch, so
  only one batch goes in per interval.
- **Polling politely:** the response says when to ask again, about when your batch
  should come up (1–10 s). Without this, 2,000 people polling every second would overload
  the server the queue is protecting.
- **Single-use token:** booking requires the token you got when let in. It works for one
  hold, then it's marked `used`. (It's overwritten, not deleted; deleting it was a
  loophole, because the next poll would re-create it and let one person book seat after seat.)

**Result: booking p99 dropped from 5.1 s to 53 ms; confirm p99 from 2.5 s to 92 ms.**
The waiting moved to the queue: half the people were let in within 0.8 s, and the
slowest waited about 47 s. Most of those were people far back who were finally told
"sold out" once the last walk-aways' holds expired.

---

## Phase 6: what the load tests show

See [results/REPORT.md](results/REPORT.md). All tests: 500 seats, 10,000 people, 1,000
at a time, on one laptop (k6 and the server sharing 12 CPU threads).

**Correctness doesn't depend on the machine.** The naive version oversells on any
hardware, and the safe one never does: that comes from atomic operations and database
constraints, not from speed.

**Speed does depend on the machine,** and two findings are worth knowing:

1. **The ceiling is Python, not Redis.** During the safe test, all 4 workers (the first
   setup) ran at 90–100% CPU while Redis sat around 11%. A profile showed the time
   going to HTTP parsing and the web framework, with each request costing about 3.5 ms of
   CPU. Going from 4 to 8 workers raised throughput from about 1,150 to 1,767 requests/s.
2. **Throughput has a ceiling; latency doesn't.** At 200 users at once, the hold p99 was
   0.4 s. At 1,000 users, throughput was the same and the p99 was 8 s: the extra
   users just waited in line. Adding servers raises the ceiling, but only a waiting room
   keeps latency flat however many people show up.

---

## Phase 7: a million in line

The waiting room in phase 5 answers every "where am I in line?" itself. That's fine at
10,000 people. At a million, each asking every 10 seconds, it's **100,000 requests a
second**, about 50 times what this server handles. The booking isn't the problem at that
size; **the waiting is.** `app/edge.py` takes the server out of the waiting entirely.

### How it works

1. **Joining happens at the edge.** In production, a CDN worker (code running on servers
   near the user, like Cloudflare's) gives each arriving person the next place in line,
   and a **signed token** with that place inside: `e1.<event, user, place>.<signature>`.
   Places come from the server in **blocks** (`POST /edge/events/{id}/reserve?count=N`,
   one `INCRBY`), so a million arrivals cost the server about a thousand requests, not a
   million.
2. **Waiting reads one shared file.** `GET /edge/events/{id}/status.json` says
   "everyone up to place X may book". It's the same for everybody, so it carries
   `Cache-Control: public, max-age=1` and a CDN answers it from its cache. The server
   rebuilds it a few times a second, however many people are waiting. **Each phone
   compares X with its own place**: the decision happens on the device.
3. **Booking checks the token, not a database.** `POST /holds` with the token: the server
   checks the signature (it can't be forged without the secret), then `hold.lua` checks
   that place has been let in and hasn't booked before (`ev:7:q:used:<place>`).

Admission is unchanged: `admit.lua` still lets in 40 people every half second, never more
than there are free seats.

### Simulating a million on one laptop

One laptop can't *send* 100,000 requests a second, so the simulation is split, and the
page says which part is which:

- **Real (reaches your server):** reserving places in blocks, fetching the status file a
  few times a second (as a CDN refreshes its cache), and every hold and payment by
  people who are let in.
- **Calculated:** each person's join and their polls of the cached file. The 2 fan
  processes act as 2 CDN edge nodes. A waiting person is just a place number (the node
  keeps its places as ranges, so each node process stays around 50 MB with half a
  million people waiting). They become a real HTTP client only when the status file says
  they're let in.

### Result: 1,000,000 fans, 500 seats

| | |
|---|---|
| Sold | 500, none twice, 0 errors |
| Fans accounted for | all 1,000,000: 500 tickets, the rest told "sold out" |
| **Requests that reached the server** | **1,800** |
| Requests the CDN would have answered | about 4.2 million (about 180,000 a second while everyone arrives, then about 100,000 a second while they wait) |
| Slowest 1% of bookings | about 110 ms |
| Sold out in | 39 s (with 15-second holds, so walk-aways' seats are resold) |

The server's load depends on **how fast it lets people in**, not on how many are waiting.
That's what makes it scale: 10,000 or 10 million in line cost the server about the same.

---

## The demo page

A fictional concert, *Lumen Riot: Live at Rush Arena*, with 500 seats. Open
http://localhost:8000 while the API is running.

**Left: run a ticket drop.** Pick how bookings are handled (simple, safe, safe with a
waiting room, or the waiting room at the edge), how many fans (1k to 1M; over 10k only
with the edge) and how long a held seat lasts. Then: **1. Open ticket sales** (resets
the arena) and **2. Release the fans**. 15% of fans walk away from their hold, so you
can watch those seats expire and get resold. Past drops are listed below, to compare
the versions.

**Middle: the arena.** One dot per seat: blue = sold, amber with an outline = on hold,
hollow = free. With the simple version, every ticket past the 500th appears as a pink
dot *outside* the arena wall: a person with a ticket and no seat. Below: live requests
per second and the slowest 1% of bookings (plus, at the edge, the CDN's share).

**It moves continuously.** The page holds one connection open to `/demo/api/stream`
(Server-Sent Events: the server pushes a new state about 7 times a second). Between
updates, numbers glide to their new value, changed seats fill in a front-to-back wave,
and the charts scroll every frame (about 60 per second). With the operating system's
"reduce motion" setting on, everything updates instantly instead.

**Right: your phone.** Buy a ticket yourself, through the same endpoints the fans use.
Open sales, then press *Get tickets* on the phone before releasing the fans to be near
the front of the line. Things to try:
- **Double-click "Book a seat".** Safe versions: still one hold, and the phone says so.
  Simple version: you've paid for two tickets.
- **Don't pay.** The countdown runs out and your seat goes back on sale.
- **Join after the fans.** You'll see your place in line (#3,002, or #666,492 at the
  edge) and the number ahead of you count down.

**How the fans work.** `app/simulator.py` runs as 2 separate processes so the fans
don't take CPU from the API. Each fan arrives in the first 3 seconds, double-clicks 10% of
the time, takes 1–4 s to "pay", and keeps refreshing while every seat is held. They
report counts and timings to Redis (`sim:7:*`), where the page reads them.

| A typical run, 3,000 fans | Sold | Oversold | Slowest 1% of bookings |
|---|---|---|---|
| Simple booking | 3,000 | 2,500 | 14 s |
| Safe booking | 500 | 0 | 5 ms |
| Safe booking with a waiting room | 500 | 0 | 66 ms |

Safe booking looks fastest here because most of its requests are instant "all seats are
held" answers. The cost shows elsewhere: its fans sent about **50,000 requests**, mostly
refreshing, against about **24,000** with the waiting room.

---

## Bugs found while building (and what they taught)

- **Too many database connections.** 8 workers × 20 connections + the tests' own pool went
  past Postgres' limit of 100. Rule: `workers × pool size` must stay under
  `max_connections`. Now 8 × 10.
- **Shutdown hung forever.** The background loop was stopped by cancelling it. When the
  cancellation landed in the middle of a Redis call, it could get lost inside the client
  library, so the loop kept running and shutdown waited for it forever. Fixed by asking
  the loop to stop (an `asyncio.Event`) instead of cancelling it.
- **Token reuse loophole** in the waiting room, described in phase 5.
- **The load generator was the bottleneck.** The demo's first fans used httpx and stalled
  at 1,500 fans: 100% CPU in the fan process, the API idle. Measured alone, httpx got
  *slower* with more requests in flight (680 req/s at 10, 149 at 400); aiohttp held about
  3,000 req/s at any concurrency. Lesson: before believing a load test, check the load
  generator isn't the slowest part.
- **"#1 in line, 1 person ahead of you."** "Ahead" counted you too. Now
  `position - admitted - 1`.
- **Synchronized polling.** Fans who joined together polled at the same moments, so
  the server saw a spike every few seconds. The poll interval now has ±20% randomness
  (jitter), as real waiting rooms do.
- **Out-of-order answers on the page.** A status poll sent just before "Open ticket sales"
  could answer after a newer one and make the phone restart twice. Every state now carries
  the server's time, and older answers are ignored.
- **The dashboard froze exactly when it mattered.** Under the simple version's rush,
  thousands of bookings queued for the database connections, and the live dashboard's
  queries waited behind them: about 6 updates in 74 seconds. The dashboard now has its own
  one-connection pool per worker (`db.create_monitor_pool`). Lesson: monitoring must not
  share a bottleneck with the thing it monitors.

---

## Known gaps (what a production version would add)

- **Payments.** Confirm is where a payment (Razorpay, Stripe) would go. In this demo,
  confirming always succeeds.
- **Login.** `user_id` comes from the request body; a real app takes it from the session.
  Anyone can currently claim to be anyone.
- **Bots.** The queue is fair to scripts too. Real drops add CAPTCHAs, per-account
  limits and device checks.
- **Seats stuck mid-confirm.** If a worker crashes *between* taking a hold off the clock and
  writing to Postgres, that seat stays `confirming`: not sold, not for sale. It can never
  cause an oversell, only an undersell, and `/stats` shows it as `unaccounted`. A cleanup
  job that returns old `confirming` holds with no booking would fix it.
- **Over-admission.** People just let in take a moment to book, so the next batch is let
  in against the same free-seat count. Their extra attempts see "all held" and retry (633
  retries in the test). Tracking "let in but not booked yet" would fix it, but needs
  care for people who close the tab.
- **Joining the central queue is unprotected.** Its very first request (join) takes the
  full burst; its p99 was 1.2 s. The edge waiting room (phase 7) fixes this by joining at
  the CDN. Running that for real needs an actual CDN and edge workers; here they're
  simulated.
- **Edge tokens aren't revocable.** A signed token is valid until its place books. A real
  system would add an expiry time inside the token, and the CDN would need bot
  protection at join.
- **One Redis.** The Lua scripts build some key names at runtime, which Redis Cluster
  doesn't allow. To shard, put each event's keys in one slot (`ev:{1}:...`) and pass all
  keys in explicitly. Production also needs Redis replication or AOF persistence; a
  restart without them loses holds and the queue (but never bookings).
- **Hold time comes from the app server's clock.** Fine on one machine; across many
  servers, use Redis' own clock (`TIME`) instead.

---

## API reference

| Method | Path | What it does |
|---|---|---|
| GET | `/health` | Pings Redis and Postgres. |
| POST | `/admin/events/{id}/reset` | Wipe and recreate an event. Header `X-Admin-Token: dev`. Body (all optional): `total_seats`, `hold_seconds`, `queue_enabled`, `edge_queue`, `batch_size`, `batch_interval_ms`. |
| GET | `/events/{id}/stats` | `free`, `held`, `confirmed`, `oversold`, `double_booked_seats`, `unaccounted`, `naive_sold`, `naive_oversold`. |
| POST | `/naive/events/{id}/book` | The broken version. Body `{user_id}`. |
| POST | `/events/{id}/holds` | Hold a seat. Body `{user_id}`; headers `Idempotency-Key` (required) and `X-Queue-Token` (when the queue is on). `201` new hold, `200` same hold again, `409` sold out or all held, `403` not let in. |
| GET | `/events/{id}/holds/{hold}` | Look up a hold. |
| POST | `/events/{id}/holds/{hold}/confirm` | Pay. Body `{user_id}`. `200` booking (also on repeat), `410` expired or released. |
| DELETE | `/events/{id}/holds/{hold}?user_id=` | Give the seat back. |
| POST | `/events/{id}/queue` | Join the waiting room. Body `{user_id}`. |
| GET | `/events/{id}/queue/{user}` | `waiting` (with `ahead`, `poll_after_ms`), `admitted` (with `token`) or `sold_out`. |
| POST | `/edge/events/{id}/join` | Edge waiting room: one person joins. Body `{user_id}`. Returns `position` and a signed `token` for `X-Queue-Token`. |
| POST | `/edge/events/{id}/reserve?count=N` | An edge node leases N places in one go. Header `X-Edge-Secret`. Returns `first`, `last`. |
| GET | `/edge/events/{id}/status.json` | The cacheable status file: `admitted`, `joined`, `seats_left`, `sold_out`. |
| GET | `/demo/api/stream` | The demo page's live feed (Server-Sent Events). |
