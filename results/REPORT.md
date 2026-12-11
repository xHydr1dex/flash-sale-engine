# Rush: load test report

Generated 2026-12-11 04:08. Every test: same machine, 500 seats, 10,000 people (1,000 at a time).

## Correctness

| Test | Seats sold | Oversold | Seats sold twice | Errors | Checks |
|---|---|---|---|---|---|
| Naive (read, then write) | 10000 | **9500** | not tracked* | 0 | - |
| Safe (Redis Lua + idempotency) | 500 | **0** | 0 | 0 | pass |
| Safe + waiting room | 500 | **0** | 0 | 0 | pass |

\* The naive table has no seat numbers, which is part of the problem: every booking past the 500th is a seat that doesn't exist.

## Speed

Latency of the booking step (naive: `book`; safe: `hold`), and throughput.

| Test | Requests/s | p50 | p95 | p99 | Slowest |
|---|---|---|---|---|---|
| Naive (read, then write) | 134 | 6.2 s | 16.7 s | 18.4 s | 31.3 s |
| Safe (Redis Lua + idempotency) | 1767 | 233 ms | 3.5 s | 5.1 s | 5.4 s |
| Safe + waiting room | 586 | 4 ms | 39 ms | 53 ms | 75 ms |

Requests/s is lower with the waiting room on purpose: people wait in line (polling now and then) instead of all hitting the booking endpoint at once. That is what keeps the booking step fast. The cost moves to *time in queue*, shown below.

### Every endpoint

**Naive (read, then write)**

| Endpoint | p50 | p95 | p99 | Slowest |
|---|---|---|---|---|
| `book` | 6.2 s | 16.7 s | 18.4 s | 31.3 s |

Outcomes: booked 10000

**Safe (Redis Lua + idempotency)**

| Endpoint | p50 | p95 | p99 | Slowest |
|---|---|---|---|---|
| `confirm` | 303 ms | 1.3 s | 2.5 s | 2.9 s |
| `hold` | 233 ms | 3.5 s | 5.1 s | 5.4 s |

Outcomes: double_click_same_hold 56, held 500, double_click_two_holds 0, error 0, sold_out 9500, confirmed 500

**Safe + waiting room**

| Endpoint | p50 | p95 | p99 | Slowest |
|---|---|---|---|---|
| `queue_poll` | 4 ms | 63 ms | 670 ms | 2.0 s |
| `queue_join` | 729 ms | 1.1 s | 1.2 s | 2.2 s |
| `hold` | 4 ms | 39 ms | 53 ms | 75 ms |
| `confirm` | 14 ms | 67 ms | 92 ms | 164 ms |
| time in queue | 811 ms | 45.2 s | 46.7 s | 47.7 s |

Outcomes: abandoned 135, sold_out 9365, retry_all_held 633, error 0, confirmed 500

