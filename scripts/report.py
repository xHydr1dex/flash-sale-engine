"""Turn results/*.json (written by the k6 scripts) into results/REPORT.md.

    python3 scripts/report.py
"""
import json
from datetime import datetime
from pathlib import Path

RESULTS = Path(__file__).resolve().parent.parent / "results"
TESTS = [
    ("naive", "Naive (read, then write)"),
    ("safe", "Safe (Redis Lua + idempotency)"),
    ("rush", "Safe + waiting room"),
]


def load(name):
    f = RESULTS / f"{name}.json"
    return json.loads(f.read_text()) if f.exists() else None


def ms(x):
    if x is None:
        return "-"
    return f"{x / 1000:.1f} s" if x >= 1000 else f"{x:.0f} ms"


def main():
    runs = [(label, load(name)) for name, label in TESTS]
    runs = [(label, r) for label, r in runs if r]
    if not runs:
        raise SystemExit("no results yet: run the k6 tests first")

    out = [
        "# Rush: load test report",
        "",
        f"Generated {datetime.now():%Y-%m-%d %H:%M}. Every test: same machine, "
        f"{runs[0][1]['seats']} seats, 10,000 people (1,000 at a time).",
        "",
        "## Correctness",
        "",
        "| Test | Seats sold | Oversold | Seats sold twice | Errors | Checks |",
        "|---|---|---|---|---|---|",
    ]
    for label, r in runs:
        f, o = r["final"], r["outcomes"]
        naive = r["test"] == "naive"
        sold = f["naive_sold"] if naive else f["confirmed"]
        oversold = f["naive_oversold"] if naive else f["oversold"]
        double = "not tracked*" if naive else f["double_booked_seats"]
        checks = "-" if naive else ("pass" if r["thresholds_passed"] else "**FAIL**")
        out.append(f"| {label} | {sold} | **{oversold}** | {double} | "
                   f"{o.get('error', 0)} | {checks} |")
    out += [
        "",
        "\\* The naive table has no seat numbers, which is part of the problem: every booking "
        "past the 500th is a seat that doesn't exist.",
        "",
        "## Speed",
        "",
        "Latency of the booking step (naive: `book`; safe: `hold`), and throughput.",
        "",
        "| Test | Requests/s | p50 | p95 | p99 | Slowest |",
        "|---|---|---|---|---|---|",
    ]
    for label, r in runs:
        by = r.get("latency_by_endpoint") or {}
        lat = by.get("hold") or r["latency_ms"]
        out.append(f"| {label} | {r['rps']} | {ms(lat['p50'])} | {ms(lat['p95'])} | "
                   f"{ms(lat['p99'])} | {ms(lat['max'])} |")
    out += [
        "",
        "Requests/s is lower with the waiting room on purpose: people wait in line (polling "
        "now and then) instead of all hitting the booking endpoint at once. That is what "
        "keeps the booking step fast. The cost moves to *time in queue*, shown below.",
    ]

    out += ["", "### Every endpoint", ""]
    for label, r in runs:
        by = r.get("latency_by_endpoint") or {"book": r["latency_ms"]}
        out += [f"**{label}**", "", "| Endpoint | p50 | p95 | p99 | Slowest |",
                "|---|---|---|---|---|"]
        for ep, lat in by.items():
            out.append(f"| `{ep}` | {ms(lat['p50'])} | {ms(lat['p95'])} | "
                       f"{ms(lat['p99'])} | {ms(lat['max'])} |")
        if r.get("queue_wait_ms"):
            q = r["queue_wait_ms"]
            out.append(f"| time in queue | {ms(q['p50'])} | {ms(q['p95'])} | "
                       f"{ms(q['p99'])} | {ms(q['max'])} |")
        out += ["", "Outcomes: " + ", ".join(f"{k} {v}" for k, v in r["outcomes"].items()), ""]

    (RESULTS / "REPORT.md").write_text("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
