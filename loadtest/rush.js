// Phase 5: the full flow with the waiting room.
//   join queue -> poll until let in -> hold a seat -> pay (80%) or walk away (20%)
// Walk-aways' holds expire after HOLD_SECONDS and their seats are sold to people further back.
//   k6 run loadtest/rush.js
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import {
  BASE, EVENT, SEATS, JSON_HDR, endpointThresholds, resetEvent, recordFinalStats, summarize,
} from './lib.js';

const ABANDON = Number(__ENV.ABANDON || 0.2);       // share of people who hold but never pay
const HOLD_SECONDS = Number(__ENV.HOLD_SECONDS || 10);

const queueWait = new Trend('queue_wait_ms', true);
const confirmed = new Counter('result_confirmed');
const abandoned = new Counter('result_abandoned');
const soldOut = new Counter('result_sold_out');
const retriedAllHeld = new Counter('result_retry_all_held');
const errors = new Counter('result_error');

export const options = {
  scenarios: {
    rush: {
      executor: 'shared-iterations',
      vus: Number(__ENV.VUS || 1000),
      iterations: Number(__ENV.REQUESTS || 10000),   // 10,000 people
      maxDuration: '10m',
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    ...endpointThresholds(['queue_join', 'queue_poll', 'hold', 'confirm']),
    final_oversold: ['value==0'],
    final_double_booked_seats: ['value==0'],
    final_confirmed: [`value==${SEATS}`],
    final_unaccounted: ['value==0'],
    result_error: ['count==0'],
  },
};

export function setup() {
  resetEvent({
    queue_enabled: true,
    hold_seconds: HOLD_SECONDS,
    batch_size: Number(__ENV.BATCH_SIZE || 100),
    batch_interval_ms: Number(__ENV.BATCH_INTERVAL_MS || 500),
  });
}

export default function () {
  const user = `u${__VU}-${__ITER}`;
  const started = Date.now();

  // 1. Join the line, then poll when the server says to.
  let r = http.post(`${BASE}/events/${EVENT}/queue`, JSON.stringify({ user_id: user }),
    { headers: JSON_HDR, tags: { name: 'queue_join' } });
  if (r.status !== 200) { errors.add(1); return; }
  let s = r.json();
  while (s.status === 'waiting') {
    sleep(s.poll_after_ms / 1000);
    r = http.get(`${BASE}/events/${EVENT}/queue/${user}`, { tags: { name: 'queue_poll' } });
    if (r.status !== 200) { errors.add(1); return; }
    s = r.json();
  }
  queueWait.add(Date.now() - started);
  if (s.status === 'sold_out') { soldOut.add(1); return; }

  // 2. Let in: hold a seat. "All held" can happen if others let in at the same time took
  //    the last free seats; wait for expiries and try again (same click, same key).
  const params = {
    headers: { ...JSON_HDR, 'Idempotency-Key': `${user}-click`, 'X-Queue-Token': s.token },
    tags: { name: 'hold' },
  };
  let hold;
  for (let attempt = 0; attempt < 10; attempt++) {
    hold = http.post(`${BASE}/events/${EVENT}/holds`, JSON.stringify({ user_id: user }), params);
    if (hold.status !== 409 || !String(hold.json('detail')).includes('held')) break;
    retriedAllHeld.add(1);
    sleep(2);
  }
  if (hold.status === 409) { soldOut.add(1); return; }
  if (hold.status !== 201 && hold.status !== 200) { errors.add(1); return; }

  // 3. Pay, or walk away and let the hold expire.
  if (Math.random() < ABANDON) { abandoned.add(1); return; }
  sleep(Math.random() * 2);  // a moment on the payment page
  const c = http.post(`${BASE}/events/${EVENT}/holds/${hold.json('hold_id')}/confirm`,
    JSON.stringify({ user_id: user }), { headers: JSON_HDR, tags: { name: 'confirm' } });
  if (c.status === 200) confirmed.add(1);
  else errors.add(1);
}

export function teardown() {
  // Let the last walk-aways' holds expire, so the final count is settled.
  sleep(HOLD_SECONDS + 2);
  recordFinalStats();
}
export function handleSummary(data) { return summarize('rush', data); }
