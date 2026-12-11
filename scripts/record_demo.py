"""Record real runs for the static demo (web/recordings/), the version hosted on Vercel.

With the API running (scripts/start.sh):
    wsl -d Ubuntu -- ~/.venvs/rush/bin/python scripts/record_demo.py

For each booking system it opens sales, releases the fans and saves the dashboard's live
state five times a second until the run ends. With no server behind it, web/app.js plays
these back through the same arena, charts and numbers.
"""
import json
import time
from pathlib import Path

import httpx

API = "http://127.0.0.1:8000/demo/api"
OUT = Path(__file__).resolve().parent.parent / "web" / "recordings"
EVERY_S = 0.2
HOLD_SECONDS = 15   # short holds keep the recordings short
RUNS = [            # (mode, fans)
    ("naive", 10_000),
    ("safe", 3_000),
    ("queue", 3_000),
    ("edge", 1_000_000),
]
# The page only needs these parts of the state to draw a frame.
KEEP = ("opened", "mode", "hold_seconds", "stats", "seats", "queue", "sim", "server_ms")


def frame(state: dict, t: float) -> dict:
    f = {k: state[k] for k in KEEP if k in state}
    f["t"] = round(t, 2)
    return f


def wait_until_idle(c: httpx.Client):
    c.post(f"{API}/stop")
    for _ in range(300):
        if not c.get(f"{API}/state").json().get("sim", {}).get("running"):
            return
        time.sleep(1)
    raise SystemExit("fans still running after 5 minutes")


def record(c: httpx.Client, mode: str, fans: int) -> dict:
    wait_until_idle(c)
    c.post(f"{API}/open", json={"mode": mode, "hold_seconds": HOLD_SECONDS}).raise_for_status()
    frames = [frame(c.get(f"{API}/state").json(), -0.2)]   # the empty arena, before the rush
    c.post(f"{API}/release", json={"mode": mode, "fans": fans, "hold_seconds": HOLD_SECONDS,
                                   "walk_away": 0.15}).raise_for_status()
    released = time.monotonic()
    ended_at = None
    while True:
        time.sleep(EVERY_S)
        state = c.get(f"{API}/state").json()
        t = time.monotonic() - released
        frames.append(frame(state, t))
        sim = state["sim"]
        if ended_at is None and not sim["running"] and sim["state"] in ("done", "stopped"):
            ended_at = t
        if ended_at is not None and t - ended_at > 1.0:   # a second of the finished state
            break
    summary = state["history"][0]
    print(f"  {mode}: {len(frames)} frames, {ended_at:.1f} s, sold {summary['sold']}, "
          f"oversold {summary['oversold']}")
    return {"mode": mode, "fans": fans, "hold_seconds": HOLD_SECONDS,
            "recorded_at": time.strftime("%Y-%m-%d"), "summary": summary, "frames": frames}


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=30) as c:
        for mode, fans in RUNS:
            print(f"recording {mode} with {fans:,} fans...")
            rec = record(c, mode, fans)
            path = OUT / f"{mode}.json"
            path.write_text(json.dumps(rec, separators=(",", ":")))
            print(f"  wrote {path.name}: {path.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
