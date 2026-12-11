// Phase 3/4: the same rush against the SAFE flow (hold -> confirm).
// 10% of users double-click: two identical requests at the same moment, same Idempotency-Key.
//   k6 run loadtest/safe.js
import http from 'k6/http';
import { Counter } from 'k6/metrics';
import {
  BASE, EVENT, SEATS, JSON_HDR, endpointThresholds, resetEvent, recordFinalStats, summarize,
} from './lib.js';

const held = new Counter('result_held');
const dupSame = new Counter('result_double_click_same_hold');
const dupDifferent = new Counter('result_double_click_two_holds'); // must stay 0
const soldOut = new Counter('result_sold_out');
const confirmed = new Counter('result_confirmed');
const errors = new Counter('result_error');

export const options = {
  scenarios: {
    rush: {
      executor: 'shared-iterations',
      vus: Number(__ENV.VUS || 1000),
      iterations: Number(__ENV.REQUESTS || 10000),
      maxDuration: '5m',
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
  thresholds: {
    ...endpointThresholds(['hold', 'confirm']),
    final_oversold: ['value==0'],
    final_double_booked_seats: ['value==0'],
    final_confirmed: [`value==${SEATS}`],      // every seat sold, none twice
    final_unaccounted: ['value==0'],
    result_double_click_two_holds: ['count==0'],
    result_error: ['count==0'],
  },
};

export function setup() { resetEvent(); }

export default function () {
  const user = `u${__VU}-${__ITER}`;
  const params = {
    headers: { ...JSON_HDR, 'Idempotency-Key': `${user}-click` },
    tags: { name: 'hold' },
  };
  const req = ['POST', `${BASE}/events/${EVENT}/holds`, JSON.stringify({ user_id: user }), params];

  let res;
  if (Math.random() < 0.1) {
    // Double-click: both requests in flight together.
    const [a, b] = http.batch([req, req]);
    const ok = [a, b].filter((r) => r.status === 201 || r.status === 200);
    if (ok.length === 2) {
      if (ok[0].json('hold_id') === ok[1].json('hold_id')) dupSame.add(1);
      else dupDifferent.add(1);
    }
    res = ok[0] || a;
  } else {
    res = http.post(req[1], req[2], params);
  }

  if (res.status === 409) { soldOut.add(1); return; }
  if (res.status !== 201 && res.status !== 200) { errors.add(1); return; }
  held.add(1);

  const c = http.post(
    `${BASE}/events/${EVENT}/holds/${res.json('hold_id')}/confirm`,
    JSON.stringify({ user_id: user }),
    { headers: JSON_HDR, tags: { name: 'confirm' } },
  );
  if (c.status === 200) confirmed.add(1);
  else errors.add(1);
}

export function teardown() { recordFinalStats(); }
export function handleSummary(data) { return summarize('safe', data); }
