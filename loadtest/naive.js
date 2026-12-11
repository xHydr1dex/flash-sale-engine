// Phase 2: hammer the NAIVE endpoint. Expect more bookings than seats.
//   k6 run loadtest/naive.js
//   k6 run -e REQUESTS=10000 -e VUS=1000 -e SEATS=500 loadtest/naive.js
import http from 'k6/http';
import { Counter } from 'k6/metrics';
import { BASE, EVENT, JSON_HDR, resetEvent, recordFinalStats, summarize } from './lib.js';

const booked = new Counter('result_booked');
const soldOut = new Counter('result_sold_out');
const errors = new Counter('result_error');

export const options = {
  scenarios: {
    rush: {
      executor: 'shared-iterations',          // everyone starts at once
      vus: Number(__ENV.VUS || 1000),         // concurrent users
      iterations: Number(__ENV.REQUESTS || 10000), // total "Book" clicks
      maxDuration: '5m',
    },
  },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'max'],
};

export function setup() { resetEvent(); }

export default function () {
  const res = http.post(
    `${BASE}/naive/events/${EVENT}/book`,
    JSON.stringify({ user_id: `u${__VU}-${__ITER}` }),
    { headers: JSON_HDR, tags: { name: 'naive_book' } },
  );
  if (res.status === 201) booked.add(1);
  else if (res.status === 409) soldOut.add(1);
  else errors.add(1);
}

export function teardown() { recordFinalStats(); }
export function handleSummary(data) { return summarize('naive', data); }
