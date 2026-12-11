// Shared helpers for the k6 scripts: reset the event, read final stats, write a results file.
import http from 'k6/http';
import { Gauge } from 'k6/metrics';

export const BASE = __ENV.BASE_URL || 'http://localhost:8000';
export const EVENT = Number(__ENV.EVENT_ID || 1);
export const SEATS = Number(__ENV.SEATS || 500);
export const JSON_HDR = { 'Content-Type': 'application/json' };

export function resetEvent(extra = {}) {
  const res = http.post(
    `${BASE}/admin/events/${EVENT}/reset`,
    JSON.stringify({ total_seats: SEATS, ...extra }),
    { headers: { ...JSON_HDR, 'X-Admin-Token': __ENV.ADMIN_TOKEN || 'dev' } },
  );
  if (res.status !== 200) throw new Error(`reset failed: ${res.status} ${res.body}`);
}

// Metrics set in teardown() show up in the end-of-test summary.
const finals = {};
for (const name of ['confirmed', 'oversold', 'double_booked_seats', 'unaccounted',
                    'free', 'held', 'naive_sold', 'naive_oversold']) {
  finals[name] = new Gauge(`final_${name}`);
}

export function recordFinalStats() {
  const stats = http.get(`${BASE}/events/${EVENT}/stats`).json();
  for (const [name, gauge] of Object.entries(finals)) gauge.add(stats[name]);
  console.log(`FINAL STATS ${JSON.stringify(stats)}`);
  return stats;
}

// Short, readable summary on screen + a JSON file in results/ for the comparison report.
export function summarize(name, data) {
  const m = data.metrics;
  const val = (k, f = 'value') => (m[k] ? m[k].values[f] : null);
  const dur = m.http_req_duration ? m.http_req_duration.values : {};
  const counts = {};
  for (const k of Object.keys(m)) {
    if (k.startsWith('result_')) counts[k.slice(7)] = m[k].values.count;
  }
  const out = {
    test: name,
    seats: SEATS,
    requests: val('http_reqs', 'count'),
    rps: Math.round(val('http_reqs', 'rate')),
    latency_ms: latency(dur),
    // Per-endpoint latency: needs a threshold on http_req_duration{name:X} in the script.
    latency_by_endpoint: Object.fromEntries(Object.keys(m)
      .filter((k) => k.startsWith('http_req_duration{name:'))
      .map((k) => [k.slice(23, -1), latency(m[k].values)])),
    // Time from joining the waiting room to being let in (or told sold out). rush.js only.
    queue_wait_ms: m.queue_wait_ms ? latency(m.queue_wait_ms.values) : undefined,
    outcomes: counts,
    final: Object.fromEntries(Object.keys(finals).map((n) => [n, val(`final_${n}`)])),
    thresholds_passed: Object.values(m).every((x) => !x.thresholds
      || Object.values(x.thresholds).every((t) => t.ok)),
  };
  const text = `\n===== ${name} =====\n${JSON.stringify(out, null, 2)}\n`;
  return { [`results/${name}.json`]: JSON.stringify(out, null, 2), stdout: text };
}

function latency(d) {
  return { p50: round(d.med), p95: round(d['p(95)']), p99: round(d['p(99)']), max: round(d.max) };
}

// k6 only reports a per-endpoint breakdown for metrics that have a threshold, so give each
// endpoint a threshold that always passes.
export function endpointThresholds(names) {
  return Object.fromEntries(names.map((n) => [`http_req_duration{name:${n}}`, ['max>=0']]));
}

function round(x) { return x == null ? null : Math.round(x * 10) / 10; }
