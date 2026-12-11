// Rush demo page. A live stream (/demo/api/stream, about 7 updates a second) feeds the
// arena, the counters and the charts; between updates, numbers glide, seats change in a
// wave and the charts scroll. The phone books through the same real endpoints the
// simulated fans use.

const EVENT = 7;
const PRICE = '₹2,499';
const SVG_NS = 'http://www.w3.org/2000/svg';
const STREAM_MS = 150;      // the server sends a new state about this often

const $ = (sel, el = document) => el.querySelector(sel);
const fmt = (n) => Math.round(Number(n || 0)).toLocaleString('en-US');
const fmtBig = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} million` : fmt(n));
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const randomId = () => Math.random().toString(36).slice(2, 8);
const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

const MODE_NAMES = {
  naive: 'Simple booking',
  safe: 'Safe booking',
  queue: 'Safe booking with a waiting room',
  edge: 'Waiting room at the edge',
};
const MAX_FANS = { naive: 20000, safe: 20000, queue: 20000, edge: 1000000 };
const GITHUB_URL = 'https://github.com/xHydr1dex/flash-sale-engine';
const RECORDINGS = ['naive', 'safe', 'queue', 'edge'];
// ?replay forces the recorded version even when a server is running (for testing it).
const FORCE_REPLAY = new URLSearchParams(location.search).has('replay');

async function api(method, url, body, headers = {}) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json', ...headers } : headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  return { status: res.status, data };
}

/* ================================================================== motion */

// Numbers glide to their new value instead of jumping.
const tweens = new Map();   // element -> {from, to, t0}
const TWEEN_MS = 450;

function tweenTo(el, value) {
  if (!el) return;
  const now = performance.now();
  const shown = tweens.has(el) ? tweenValue(tweens.get(el), now) : Number(el.dataset.v ?? value);
  if (reduceMotion || shown === value) {
    tweens.delete(el);
    el.dataset.v = value;
    el.textContent = fmt(value);
    return;
  }
  if (tweens.get(el)?.to === value) return;
  tweens.set(el, { from: shown, to: value, t0: now });
}

function tweenValue(t, now) {
  const p = Math.min(1, (now - t.t0) / TWEEN_MS);
  return t.from + (t.to - t.from) * (1 - (1 - p) ** 3);   // ease out
}

function stepTweens(now) {
  for (const [el, t] of tweens) {
    const v = tweenValue(t, now);
    el.dataset.v = v;
    el.textContent = fmt(v);
    if (now - t.t0 >= TWEEN_MS) tweens.delete(el);
  }
}

/* ================================================================== arena */

const ROWS = 14;
const TOTAL = 500;

// Rows are gentle arcs facing the stage, like a theatre. They share a centre far above
// the stage (so they curve only slightly) and widen a little towards the back.
// Seat 1 is front row, far left: the order Redis hands seats out in.
const GEO = { cx: 500, cy: -1200, r0: 1340, dr: 31, halfFront: 380, halfBack: 430 };

function layoutSeats() {
  const { cx, cy, r0, dr, halfFront, halfBack } = GEO;
  const rows = Array.from({ length: ROWS }, (_, i) => {
    const r = r0 + i * dr;
    const half = halfFront + ((halfBack - halfFront) * i) / (ROWS - 1);
    const phi = Math.asin(half / r);           // half the row's angle
    return { r, phi, arc: 2 * r * phi };
  });
  const sumArc = rows.reduce((a, b) => a + b.arc, 0);
  const counts = rows.map((row) => Math.round((TOTAL * row.arc) / sumArc));
  counts[ROWS - 1] += TOTAL - counts.reduce((a, b) => a + b, 0);
  const seats = [];
  rows.forEach(({ r, phi }, i) => {
    const n = counts[i];
    for (let j = 0; j < n; j++) {
      const a = -phi + (2 * phi * j) / (n - 1);
      seats.push({
        n: seats.length + 1,
        row: String.fromCharCode(65 + i),
        seat: j + 1,
        x: cx + r * Math.sin(a),
        y: cy + r * Math.cos(a),
      });
    }
  });
  return { seats, rows, counts };
}

const LAYOUT = layoutSeats();
const seatInfo = (n) => LAYOUT.seats[n - 1];

function el(name, attrs = {}, parent) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  if (parent) parent.appendChild(node);
  return node;
}

const arena = {
  svg: $('#arena'),
  seatEls: [],
  target: 'f'.repeat(TOTAL),   // the latest state from the server
  pending: [],                 // [{i, ch, at}] seat changes waiting for their moment
  crowdG: null,
  crowdLabel: null,
  crowdDrawn: 0,
  youG: null,

  build() {
    const svg = this.svg;
    const { cx, cy } = GEO;
    el('path', { class: 'stage', d: `M ${cx - 190} 10 H ${cx + 190} L ${cx + 150} 66 H ${cx - 150} Z` }, svg);
    const label = el('text', { class: 'stage-label', x: cx, y: 48, 'text-anchor': 'middle' }, svg);
    label.textContent = 'Stage';
    // the arena's back wall: everything inside it is a real seat
    const last = LAYOUT.rows[LAYOUT.rows.length - 1];
    const rw = last.r + 30;
    const pw = Math.asin((GEO.halfBack + 50) / rw);
    el('path', {
      class: 'wall',
      d: `M ${cx - rw * Math.sin(pw)} ${cy + rw * Math.cos(pw)} A ${rw} ${rw} 0 0 0 ${cx + rw * Math.sin(pw)} ${cy + rw * Math.cos(pw)}`,
    }, svg);
    let first = 0;
    LAYOUT.counts.forEach((n, i) => {
      const s = LAYOUT.seats[first];
      const tx = el('text', { class: 'row-label', x: s.x - 20, y: s.y + 4, 'text-anchor': 'middle' }, svg);
      tx.textContent = String.fromCharCode(65 + i);
      first += n;
    });
    const g = el('g', {}, svg);
    for (const s of LAYOUT.seats) {
      this.seatEls.push(el('circle', { class: 'seat f', cx: s.x.toFixed(1), cy: s.y.toFixed(1), r: 6.5 }, g));
    }
    this.crowdG = el('g', {}, svg);
    this.youG = el('g', {}, svg);
  },

  // states: one character per seat, f / h / s. Changes are spread across the time until
  // the next update, front to back, so the arena fills like a wave instead of blinking.
  setSeats(states) {
    if (states === this.target) return;
    const changed = [];
    for (let i = 0; i < TOTAL; i++) {
      const ch = states[i] || 'f';
      if (ch !== this.target[i]) changed.push({ i, ch });
    }
    this.target = states;
    const now = performance.now();
    if (reduceMotion || changed.length > 250) {     // big jumps (a reset): all at once
      this.pending = [];
      changed.forEach(({ i, ch }) => this.seatEls[i].setAttribute('class', `seat ${ch}`));
      return;
    }
    changed.forEach((c, k) => this.pending.push({ ...c, at: now + (k / changed.length) * (STREAM_MS - 20) }));
  },

  step(now) {
    if (!this.pending.length) return;
    const due = this.pending.filter((p) => p.at <= now);
    if (!due.length) return;
    this.pending = this.pending.filter((p) => p.at > now);
    due.forEach(({ i }) => this.seatEls[i].setAttribute('class', `seat ${this.target[i]}`));
  },

  // The simple version has no seat numbers: fill seats in order to show the count,
  // and draw everyone past 500 as a crowd outside the walls.
  setNaive(sold) {
    const filled = Math.min(sold, TOTAL);
    this.setSeats('s'.repeat(filled) + 'f'.repeat(TOTAL - filled));
    const over = Math.max(0, sold - TOTAL);
    if (over < this.crowdDrawn) this.clearCrowd();
    const cols = 250, gap = 4, top = 640;
    for (let i = this.crowdDrawn; i < over && i < cols * 30; i++) {
      el('rect', { class: 'crowd', x: (i % cols) * gap, y: top + Math.floor(i / cols) * gap, width: 2.6, height: 2.6 }, this.crowdG);
    }
    this.crowdDrawn = Math.max(this.crowdDrawn, over);
    if (over > 0) {
      if (!this.crowdLabel) this.crowdLabel = el('text', { class: 'crowd-label', x: 0, y: 628 }, this.crowdG);
      this.crowdLabel.textContent = `${fmt(over)} people with tickets and no seat`;
    }
    const crowdRows = Math.ceil(Math.min(over, cols * 30) / cols);
    this.svg.setAttribute('viewBox', over > 0 ? `0 0 1000 ${top + crowdRows * gap + 8}` : '0 0 1000 600');
  },

  clearCrowd() {
    this.crowdG.replaceChildren();
    this.crowdLabel = null;
    this.crowdDrawn = 0;
    this.svg.setAttribute('viewBox', '0 0 1000 600');
  },

  markYou(seatNo) {
    this.youG.replaceChildren();
    if (!seatNo) return;
    const s = seatInfo(seatNo);
    el('circle', { class: 'you-ring', cx: s.x, cy: s.y, r: 13 }, this.youG);
    const t = el('text', { class: 'you-label', x: s.x, y: s.y - 19, 'text-anchor': 'middle' }, this.youG);
    t.textContent = 'You';
  },
};

/* ================================================================== charts */

// One small line chart: one series, recessive grid, crosshair + tooltip on hover.
// Elements are built once and moved every frame, so the time axis scrolls smoothly.
class LineChart {
  constructor(svg, { format, emptyText }) {
    this.svg = svg;
    this.tip = svg.parentElement.querySelector('.tip');
    this.format = format;
    this.emptyText = emptyText;
    this.points = [];
    this.H = 150;
    this.pad = { l: 52, r: 8, t: 10, b: 22 };
    const { H, pad } = this;
    this.grid = [0, 1, 2, 3].map(() => el('line', { class: 'grid', x1: pad.l }, svg));
    this.yLabels = [0, 1, 2, 3].map(() => el('text', { class: 'axis-text', x: pad.l - 6, 'text-anchor': 'end' }, svg));
    this.x0 = el('text', { class: 'axis-text', x: pad.l, y: H - 4 }, svg);
    this.x0.textContent = '0 s';
    this.xMax = el('text', { class: 'axis-text', y: H - 4, 'text-anchor': 'end' }, svg);
    this.path = el('path', { class: 'line' }, svg);
    this.cross = el('line', { class: 'cross', y1: pad.t, y2: H - pad.b, visibility: 'hidden' }, svg);
    this.empty = el('text', { class: 'empty', y: H / 2, 'text-anchor': 'middle' }, svg);
    this.empty.textContent = emptyText;
    // Draw in real pixels: the coordinate space is the chart's actual width, so text is
    // never stretched. Charts change width with the window (and with the CDN chart
    // appearing), so follow it.
    this.resize(svg.clientWidth || 400);
    new ResizeObserver(([entry]) => {
      this.resize(entry.contentRect.width);
      this.draw(this.lastT || 0, false);
    }).observe(svg);
    svg.addEventListener('pointermove', (e) => this.hover(e));
    svg.addEventListener('pointerleave', () => this.unhover());
    this.draw(0);
  }

  resize(width) {
    if (!width) return;
    this.W = Math.round(width);
    const { W, H, pad } = this;
    this.svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    this.grid.forEach((g) => g.setAttribute('x2', W - pad.r));
    this.xMax.setAttribute('x', W - pad.r);
    this.empty.setAttribute('x', (W + pad.l) / 2);
  }

  reset() { this.points = []; this.vMaxShown = null; }

  push(t, v) {
    if (v == null || !Number.isFinite(v)) return;
    this.points.push({ t, v });
  }

  scales(tNow) {
    const { W, H, pad } = this;
    const tMax = Math.max(10, tNow, this.points.at(-1)?.t || 0);
    // Three gridlines at round numbers: the step is 1, 2 or 5 times a power of ten.
    const step = niceStep(Math.max(1, ...this.points.map((p) => p.v)) / 3);
    return {
      x: (t) => pad.l + (t / tMax) * (W - pad.l - pad.r),
      y: (v) => H - pad.b - (v / (step * 3)) * (H - pad.t - pad.b),
      tMax, step,
    };
  }

  // tNow: seconds since the rush started, "now" on the server's clock. While a rush runs,
  // the line is extended flat to now, so it advances every frame, not only on updates.
  draw(tNow, live = false) {
    this.lastT = tNow;
    const s = this.scales(tNow);
    const has = this.points.length >= 2;
    this.empty.style.display = has ? 'none' : '';
    this.grid.forEach((g, i) => {
      const y = has ? s.y(s.step * i) : this.H - this.pad.b;
      g.setAttribute('y1', y); g.setAttribute('y2', y);
      g.style.display = has || i === 0 ? '' : 'none';
      this.yLabels[i].setAttribute('y', y + 4);
      this.yLabels[i].textContent = has ? this.format(s.step * i) : '';
    });
    this.xMax.textContent = has ? `${Math.round(s.tMax)} s` : '';
    this.x0.style.display = has ? '' : 'none';
    if (!has) { this.path.setAttribute('d', ''); return; }
    let d = this.points.map((p, i) => `${i ? 'L' : 'M'} ${s.x(p.t).toFixed(1)} ${s.y(p.v).toFixed(1)}`).join(' ');
    const last = this.points.at(-1);
    if (live && tNow > last.t) d += ` L ${s.x(tNow).toFixed(1)} ${s.y(last.v).toFixed(1)}`;
    this.path.setAttribute('d', d);
    this.lastScales = s;
    this.svg.setAttribute('aria-label', `Latest: ${this.format(last.v)} at ${last.t.toFixed(0)} seconds.`);
  }

  hover(e) {
    if (this.points.length < 2 || !this.lastScales) return;
    const box = this.svg.getBoundingClientRect();
    const s = this.lastScales;
    const x = ((e.clientX - box.left) / box.width) * this.W;
    let best = this.points[0];
    for (const p of this.points) if (Math.abs(s.x(p.t) - x) < Math.abs(s.x(best.t) - x)) best = p;
    const px = s.x(best.t);
    this.cross.setAttribute('x1', px); this.cross.setAttribute('x2', px);
    this.cross.setAttribute('visibility', 'visible');
    this.tip.hidden = false;
    this.tip.style.left = `${(px / this.W) * box.width}px`;
    this.tip.textContent = `${this.format(best.v)} at ${best.t.toFixed(1)} s`;
  }

  unhover() {
    this.cross.setAttribute('visibility', 'hidden');
    this.tip.hidden = true;
  }
}

function niceStep(raw) {
  const p = 10 ** Math.floor(Math.log10(Math.max(raw, 1)));
  for (const m of [1, 2, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}

const fmtMs = (ms) => {
  if (ms >= 10000) return `${Math.round(ms / 1000)} s`;
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.round(ms)} ms`;
};
const fmtRate = (v) => {
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)}M/s`;
  if (v >= 1000) return `${(v / 1000).toFixed(v >= 10000 ? 0 : 1)}k/s`;
  return `${Math.round(v)}/s`;
};

/* ================================================================== live state */

let state = null;          // the latest state from the server
let lastServerMs = 0;      // ...and when the server made it: older ones are ignored
let lastMessageAt = 0;
let clockOffset = null;    // our clock minus the server's, to place "now" on the charts
let lastRun = null;
let samples = [];          // [{t, req, edge}] request counters over time, turned into rates
const charts = {};

function applyState(s) {
  // The stream and one-off refreshes can arrive out of order; never go backwards.
  if (!s || s.server_ms < lastServerMs) return;
  lastServerMs = s.server_ms;
  lastMessageAt = Date.now();
  const off = Date.now() - s.server_ms;
  clockOffset = clockOffset == null ? off : clockOffset * 0.9 + off * 0.1;
  state = s;
  renderControls();
  renderArena(s);
  feedCharts(s);
  renderHistory(s.history);
  if (!replay.on) phone.onState(s);   // a recording has no phone to drive
}

function connect() {
  if (!window.EventSource) return startPolling();
  const es = new EventSource('/demo/api/stream');
  es.onmessage = (e) => applyState(JSON.parse(e.data));
  // EventSource reconnects by itself; the watchdog below tells the person meanwhile.
}

function startPolling() {
  setInterval(refresh, 500);
}

async function refresh() {
  try {
    const r = await api('GET', '/demo/api/state');
    if (r.status === 200) applyState(r.data);
  } catch { /* the watchdog reports it */ }
}

setInterval(() => {
  if (!replay.on && lastMessageAt && Date.now() - lastMessageAt > 3000) {
    $('#arena-status').textContent = 'Lost contact with the server. Is it running? (scripts/start.sh)';
  }
}, 1000);

/* ================================================================== controls */

function selected(name) { return document.querySelector(`input[name="${name}"]:checked`).value; }

function renderControls() {
  if (replay.on) return renderReplayControls();
  const running = state?.sim?.running;
  const mode = selected('mode');
  // 100k and 1M fans only work with the edge waiting room.
  document.querySelectorAll('input[name="fans"]').forEach((i) => {
    i.disabled = Number(i.value) > MAX_FANS[mode];
  });
  $('#fans-note').hidden = mode === 'edge';
  const fans = Number(selected('fans'));
  $('#release-btn').textContent = `Release ${fmt(fans)} fans`;
  $('#release-btn').disabled = !!running;
  $('#open-btn').disabled = !!running;
  $('#stop-btn').hidden = !running;
}

function onModeChange() {
  if (replay.on) return replay.load(selected('mode'));
  const mode = selected('mode');
  const fans = document.querySelector('input[name="fans"]:checked');
  if (mode === 'edge' && Number(fans.value) <= 10000) {
    $('input[name="fans"][value="1000000"]').checked = true;      // the point of this mode
  } else if (mode !== 'edge' && Number(fans.value) > MAX_FANS[mode]) {
    $('input[name="fans"][value="10000"]').checked = true;
  }
  renderControls();
}

function setMsg(text, bad = false) {
  const m = $('#control-msg');
  m.textContent = text;
  m.classList.toggle('bad', bad);
}

async function openSales() {
  setMsg('Opening sales...');
  const r = await api('POST', '/demo/api/open', { mode: selected('mode'), hold_seconds: Number(selected('hold')) });
  if (r.status !== 200) return setMsg(r.data?.detail || 'Could not open sales.', true);
  setMsg(`Sales are open: ${MODE_NAMES[selected('mode')]}.`);
  await refresh();
}

async function releaseFans() {
  if (replay.on) return replay.play();
  const body = {
    mode: selected('mode'),
    hold_seconds: Number(selected('hold')),
    fans: Number(selected('fans')),
    walk_away: 0.15,
  };
  setMsg(`Releasing ${fmt(body.fans)} fans...`);
  const r = await api('POST', '/demo/api/release', body);
  if (r.status !== 200) {
    const d = r.data?.detail;
    return setMsg(typeof d === 'string' ? d : 'Could not release the fans.', true);
  }
  setMsg(`${fmt(body.fans)} fans released.`);
  await refresh();
}

async function stopFans() {
  if (replay.on) return replay.pause();
  await api('POST', '/demo/api/stop');
  setMsg('Stopping the fans. Those mid-booking finish first.');
}

/* ================================================================== arena panel */

function statusSentence(s) {
  if (!s.opened) return 'Ticket sales are closed. Choose how bookings work, then open sales.';
  const st = s.stats;
  const naive = s.mode === 'naive';
  const sold = naive ? st.naive_sold : st.confirmed;
  const sim = s.sim;
  const secs = ((sim.finished_ms || s.server_ms) - sim.started_ms) / 1000;
  const c = sim.counts;
  const edgeLine = sim.mode === 'edge'
    ? ` Your server has answered ${fmt(c.requests || 0)} requests; the CDN, about ${fmtBig(c.edge_requests || 0)}.`
    : '';
  if (sim.running) {
    return `${fmt(sim.fans)} fans are booking with ${MODE_NAMES[sim.mode].toLowerCase()}. ${secs.toFixed(1)} s in.${edgeLine}`;
  }
  if (sim.state === 'done' || sim.state === 'stopped') {
    const verb = sim.state === 'stopped' ? 'Stopped after' : 'Finished in';
    if (naive) return `${verb} ${secs.toFixed(1)} s. ${fmt(sold)} tickets sold for ${fmt(st.total_seats)} seats.`;
    if (sold === st.total_seats) return `Sold out in ${secs.toFixed(1)} s to ${fmt(sim.fans)} fans. ${fmt(sold)} tickets for ${fmt(st.total_seats)} seats, none sold twice.${edgeLine}`;
    return `${verb} ${secs.toFixed(1)} s. ${fmt(sold)} of ${fmt(st.total_seats)} seats sold, none sold twice.${edgeLine}`;
  }
  return `Sales are open with ${MODE_NAMES[s.mode].toLowerCase()}. ${fmt(st.total_seats - sold)} seats left.`;
}

function renderArena(s) {
  $('#arena-status').textContent = statusSentence(s);
  if (!s.opened) return;
  const st = s.stats;
  const naive = s.mode === 'naive';
  if (naive) {
    arena.setNaive(st.naive_sold);
  } else {
    arena.clearCrowd();
    arena.setSeats(s.seats);
  }
  $('#naive-note').hidden = !naive;

  const sold = naive ? Math.min(st.naive_sold, st.total_seats) : st.confirmed;
  const held = naive ? 0 : st.held + Math.max(0, st.unaccounted);
  const free = naive ? Math.max(0, st.total_seats - st.naive_sold) : st.free;
  const over = naive ? st.naive_oversold : st.oversold + st.double_booked_seats;
  tweenTo($('#t-sold'), sold);
  tweenTo($('#t-held'), held);
  tweenTo($('#t-free'), free);
  tweenTo($('#t-oversold'), over);
  $('#oversold-box').classList.toggle('bad', over > 0);
  arena.svg.setAttribute('aria-label',
    `Seat map: ${fmt(sold)} sold, ${fmt(held)} on hold, ${fmt(free)} free, ${fmt(over)} sold beyond capacity.`);

  const queued = s.mode === 'queue' || s.mode === 'edge';
  $('#queue-strip').hidden = !queued;
  if (queued) {
    const soldOut = st.free === 0 && st.held === 0;
    tweenTo($('#q-line'), Math.max(0, s.queue.joined - s.queue.let_in));
    $('#q-line-label').textContent = soldOut ? 'in line, told it sold out' : 'waiting in line';
    tweenTo($('#q-in'), s.queue.let_in);
  }
  const edge = s.mode === 'edge';
  $('#edge-strip').hidden = !edge;
  if (edge) {
    tweenTo($('#e-server'), s.sim.counts.requests || 0);
    tweenTo($('#e-cdn'), s.sim.counts.edge_requests || 0);
  }
  $('#chart-cdn-fig').hidden = !edge;
}

function feedCharts(s) {
  const sim = s.sim;
  if (!sim || !sim.started_ms) return;
  if (sim.started_ms !== lastRun) {
    lastRun = sim.started_ms;
    samples = [];
    Object.values(charts).forEach((c) => c.reset());
  }
  if (!sim.running && samples.final) return;   // run over: keep the finished charts
  const t = (s.server_ms - sim.started_ms) / 1000;
  // Rates over the last ~2 s. Fans report every 0.3 s and updates come every 0.15 s, so a
  // rate between two updates jumps around; over 2 s it settles.
  samples.push({ t, req: sim.counts.requests || 0, edge: sim.counts.edge_requests || 0 });
  while (samples.length > 2 && samples[1].t <= t - 2) samples.shift();
  const old = samples[0];
  if (t - old.t >= 1) {
    charts.rps.push(t, (samples.at(-1).req - old.req) / (t - old.t));
    if (sim.mode === 'edge') charts.cdn.push(t, (samples.at(-1).edge - old.edge) / (t - old.t));
  }
  charts.p99.push(t, sim.recent_p99_ms[sim.mode === 'naive' ? 'book' : 'hold']);
  samples.final = !sim.running;
}

let historyKey = '';
function renderHistory(list) {
  const key = JSON.stringify(list?.slice(0, 5).map((h) => h.run));
  if (!list?.length || key === historyKey) return;   // only redraw when a drop finishes
  historyKey = key;
  // A list, newest first: a table doesn't fit this narrow column.
  const items = list.slice(0, 5).map((h) => `
    <li>
      <p class="h-name">${MODE_NAMES[h.mode]}${h.stopped ? ' (stopped)' : ''}, ${fmt(h.fans)} fans</p>
      <p class="h-facts">
        <span>${fmt(h.sold)} sold</span>
        <span class="${h.oversold > 0 ? 'bad' : ''}">${fmt(h.oversold)} oversold</span>
        <span>slowest 1% of bookings: ${h.booking_p99_ms == null ? '-' : fmtMs(h.booking_p99_ms)}</span>
        ${h.mode === 'edge' ? `<span>${fmt(h.server_requests)} requests reached the server; the CDN answered about ${fmtBig(h.edge_requests)}</span>` : ''}
      </p>
    </li>`).join('');
  $('#history').innerHTML = `<ol class="history-list">${items}</ol>`;
}

/* ================================================================== replay */

// With no server behind the page (the hosted version on Vercel), it plays recordings of
// real runs (web/recordings/, made by scripts/record_demo.py) through the same drawing
// code: each recorded frame is a state exactly as the live stream sent it.
const replay = {
  on: false,
  loading: false,    // fetching the recordings (slow connections take a moment)
  recs: {},          // mode -> recording
  rec: null,         // the recording on screen
  playing: false,
  clock: 0,          // seconds since the fans were released, on the recording's clock
  next: 0,           // index of the next frame to show
  lastWall: 0,

  async start() {
    this.on = true;
    $('#replay-banner').hidden = false;
    $('#open-step').hidden = true;
    $('.steps').classList.add('single');
    $('#speed-field').hidden = false;
    $('#docs-link').hidden = true;
    document.querySelectorAll('input[name="fans"], input[name="hold"]').forEach((i) => { i.disabled = true; });
    this.loading = true;
    renderControls();
    const loaded = await Promise.all(RECORDINGS.map(async (mode) => {
      try {
        const r = await fetch(`recordings/${mode}.json`);
        return r.ok ? await r.json() : null;
      } catch { return null; }
    }));
    loaded.filter(Boolean).forEach((rec) => { this.recs[rec.mode] = rec; });
    this.loading = false;
    // The four recorded runs, for comparing in Past drops (most dramatic first).
    renderHistory(RECORDINGS.map((m) => this.recs[m]?.summary).filter(Boolean).reverse());
    this.load(selected('mode'));
  },

  load(mode) {
    if (this.loading) return;   // start() loads the selected one when the files arrive
    this.playing = false;
    this.rec = this.recs[mode] || null;
    if (!this.rec) {
      $('#arena-status').textContent = 'This recording is missing. Run scripts/record_demo.py to make it.';
      return renderControls();
    }
    $(`input[name="fans"][value="${this.rec.fans}"]`).checked = true;
    $(`input[name="hold"][value="${this.rec.hold_seconds}"]`).checked = true;
    this.rewind();
  },

  rewind() {
    this.next = 0;
    this.clock = this.rec.frames[0].t;
    lastServerMs = 0;          // the recording starts over: let earlier times through again
    lastRun = null;            // ...and clear the charts
    this.show(this.rec.frames[this.next++]);
    renderControls();
  },

  play() {
    if (!this.rec) return;
    if (this.next >= this.rec.frames.length) this.rewind();   // "Play again"
    this.playing = true;
    this.lastWall = performance.now();
    renderControls();
  },

  pause() {
    this.playing = false;
    renderControls();
  },

  step(now) {
    if (!this.playing) return;
    this.clock += ((now - this.lastWall) / 1000) * Number(selected('speed'));
    this.lastWall = now;
    const frames = this.rec.frames;
    let latest = null;
    while (this.next < frames.length && frames[this.next].t <= this.clock) latest = frames[this.next++];
    if (latest) this.show(latest);
    if (this.next >= frames.length) this.pause();
  },

  show(frame) {
    // history: null keeps the four recorded runs in Past drops.
    applyState({ ...frame, history: null });
  },

  // "Now" on the recording's clock, so the charts keep scrolling between frames.
  serverNow() {
    return (state?.sim?.started_ms || 0) + this.clock * 1000;
  },
};

function renderReplayControls() {
  const done = replay.rec && replay.next >= replay.rec.frames.length;
  const btn = $('#release-btn');
  btn.textContent = replay.loading ? 'Loading the recordings...'
    : !replay.rec ? 'Recording missing'
    : done ? 'Play again'
    : replay.playing ? 'Playing...'
    : replay.next > 1 ? 'Resume' : `Play the run with ${fmt(replay.rec.fans)} fans`;
  btn.disabled = !replay.rec || replay.playing;
  $('#stop-btn').hidden = !replay.playing;
  $('#stop-btn').textContent = 'Pause';
  $('#fans-note').hidden = true;
}

/* ================================================================== frame loop */

let chartsDrawnFor = 0;   // server_ms of the last state drawn while no rush is running
function frame(now) {
  if (replay.on) replay.step(now);
  stepTweens(now);
  arena.step(now);
  const sim = state?.sim;
  // During a rush the charts redraw every frame (they scroll); otherwise only when a new
  // state arrives.
  if (sim?.started_ms && (sim.running || chartsDrawnFor !== state.server_ms)) {
    chartsDrawnFor = state.server_ms;
    const now = replay.on ? replay.serverNow() : Date.now() - (clockOffset || 0);
    const end = sim.running ? now : (sim.finished_ms || state.server_ms);
    const tNow = Math.max(0, (end - sim.started_ms) / 1000);
    Object.values(charts).forEach((c) => c.draw(tNow, sim.running && !reduceMotion));
  }
  requestAnimationFrame(frame);
}

/* ================================================================== phone */

// The person using the page, as one fan. Uses the real booking endpoints.
const phone = {
  screen: $('#phone-screen'),
  me: null,
  view: 'closed',
  openedMs: null,
  timers: [],

  newFan() {
    this.clearTimers();
    this.me = { user: `you-${randomId()}`, key: null, clicks: 0, hold: null, token: null,
                booking: null, pos: null, aheadAtJoin: null, naiveTickets: 0 };
    $('#phone-user').textContent = this.me.user;
    arena.markYou(null);
  },

  clearTimers() { this.timers.forEach(clearTimeout); this.timers = []; },
  later(fn, ms) { this.timers.push(setTimeout(fn, ms)); },

  onState(s) {
    if (!s.opened) {
      if (this.view !== 'closed') { this.newFan(); this.show('closed'); }
      return;
    }
    // Every reset (Open ticket sales, or a rush that reopened the sale) wipes all holds
    // and bookings, so the phone starts over too.
    if (s.opened_ms !== this.openedMs) {
      this.openedMs = s.opened_ms;
      this.newFan();
      this.show('event');
      return;
    }
    // Update numbers in place. Re-rendering would replace the button mid-click.
    const left = $('#ph-left');
    if (left) left.textContent = fmt(this.seatsLeft());
  },

  seatsLeft() {
    const st = state?.stats;
    if (!st) return 0;
    return state.mode === 'naive' ? Math.max(0, st.total_seats - st.naive_sold) : st.free + st.held;
  },

  show(view, extra = {}) {
    this.view = view;
    const s = state;
    const mode = s?.mode;
    const html = {
      closed: () => `
        <p class="ph-title">Sales haven't opened</p>
        <p class="ph-note">Open ticket sales on the left, then come back here and buy a ticket yourself.</p>`,

      event: () => `
        <div class="ph-poster">
          <p class="ph-title">Lumen Riot</p>
          <p>Rush Arena, Saturday 14 February, 8 pm</p>
        </div>
        <p class="ph-price">${PRICE} <span class="ph-note">per seat</span></p>
        <p class="ph-note"><span id="ph-left">${fmt(this.seatsLeft())}</span> of ${fmt(s.stats.total_seats)} seats left.
          ${mode === 'queue' || mode === 'edge' ? 'You join a waiting room first.' : ''}
          ${mode === 'naive' ? 'This is the version with the overselling bug.' : ''}</p>
        <div class="ph-push"><button class="btn primary" data-action="start">Get tickets</button></div>`,

      waiting: () => `
        <p class="ph-lead">You're in line</p>
        <p class="ph-position${this.me.pos >= 10000 ? ' long' : ''}">#${fmt(this.me.pos)}</p>
        <p><span id="ph-ahead" data-v="${extra.ahead}">${fmt(extra.ahead)}</span> ahead of you</p>
        <div class="progress" role="progressbar" aria-label="Your place in line"
             aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><span id="ph-progress"></span></div>
        <p class="ph-note">You'll be let in automatically. Keep this page open.</p>
        ${mode === 'edge' ? `<p class="ph-note">Your phone checks a shared status file each second.
          The ticket server doesn't hear from you until it's your turn.</p>` : ''}`,

      book: () => `
        <p class="ph-title">${mode === 'queue' || mode === 'edge' ? "You're in" : 'Seats available'}</p>
        <p class="ph-lead">${mode === 'queue' || mode === 'edge' ? 'Your turn to book.' : `<span id="ph-left">${fmt(this.seatsLeft())}</span> seats left.`}</p>
        <p class="ph-note">The best seat left is given to you: front rows go first.
          ${mode === 'naive' ? '' : `You then have ${holdText()} to pay.`}</p>
        <div class="ph-push">
          <button class="btn primary" data-action="${mode === 'naive' ? 'naive-book' : 'book'}">Book a seat</button>
          <p class="ph-note">Try double-clicking. ${mode === 'naive' ? "Let's see what happens." : "It's safe."}</p>
          <p class="ph-clicks" id="ph-clicks"></p>
        </div>`,

      checkout: () => {
        const si = seatInfo(this.me.hold.seat_no);
        return `
          <p class="ph-lead">Seat on hold</p>
          <p class="ph-seat">Row ${si.row}, seat ${si.seat}</p>
          <p class="countdown" id="countdown">--:--</p>
          <p class="ph-note">left to pay. After that, the seat goes back on sale.</p>
          <p class="ph-clicks" id="ph-clicks">${this.me.clicks > 1 ? `You clicked ${this.me.clicks} times and still have one seat on hold.` : ''}</p>
          <div class="ph-push">
            <button class="btn primary" data-action="pay">Pay ${PRICE}</button>
            <button class="btn quiet" data-action="release">Give the seat back</button>
          </div>`;
      },

      ticket: () => {
        const b = this.me.booking;
        const si = seatInfo(b.seat_no);
        return `
          <div class="stub">
            <div class="stub-main">
              <p class="ph-title">Lumen Riot</p>
              <p>Rush Arena, Saturday 14 February, 8 pm</p>
              <dl><div><dt>Row</dt><dd>${si.row}</dd></div><div><dt>Seat</dt><dd>${si.seat}</dd></div><div><dt>Gate</dt><dd>${1 + (b.seat_no % 4)}</dd></div></dl>
            </div>
            <div class="stub-tear" aria-hidden="true"></div>
            <div class="stub-code">${barcode(`${b.id}-${b.seat_no}`)}<p>Booking ${fmt(b.id)}</p></div>
          </div>
          <p class="ph-note">Booked. Seat ${si.row}${si.seat} is yours and nobody else's: the database won't accept a second booking for it.</p>
          <div class="ph-push"><button class="btn quiet" data-action="restart">Start over as a new fan</button></div>`;
      },

      naiveTicket: () => {
        const n = this.me.naiveTickets;
        const sold = state.stats.naive_sold;
        return `
          <p class="ph-title">${n === 1 ? 'Booked' : `${n} tickets booked`}</p>
          ${n > 1 ? `<p class="ph-warn">You clicked ${n} times and paid for ${n} tickets.</p>` : ''}
          <p class="ph-lead">Seat: not assigned</p>
          <p class="ph-note">This version only counts tickets; it never gives out seat numbers.
            ${sold > s.stats.total_seats ? `<span class="ph-warn">It has sold ${fmt(sold)} tickets for ${fmt(s.stats.total_seats)} seats.</span>` : ''}</p>
          <div class="ph-push"><button class="btn quiet" data-action="restart">Start over as a new fan</button></div>`;
      },

      soldout: () => `
        <p class="ph-title">Sold out</p>
        <p class="ph-lead">All ${fmt(s.stats.total_seats)} seats are taken.</p>
        ${this.me.pos ? `<p class="ph-note">You were #${fmt(this.me.pos)} in line.</p>` : ''}
        <p class="ph-note">Open sales again on the left to try once more.</p>`,

      expired: () => `
        <p class="ph-title">Time ran out</p>
        <p class="ph-lead">Your hold on seat ${extra.seat} ended and it went back on sale.</p>
        <p class="ph-note">Someone else can book it now. That's how walk-aways' seats get resold.</p>
        <div class="ph-push"><button class="btn primary" data-action="restart">Try again as a new fan</button></div>`,

      released: () => `
        <p class="ph-title">Seat given back</p>
        <p class="ph-lead">Seat ${extra.seat} is on sale again.</p>
        <div class="ph-push"><button class="btn primary" data-action="restart">Start over as a new fan</button></div>`,

      replay: () => `
        <p class="ph-title">Book on the live version</p>
        <p class="ph-lead">This page replays recorded runs, so there's no ticket server behind it to book from.</p>
        <p class="ph-note">Run Rush on your own machine to buy a seat while the fans rush:
          join the line, double-click "Book", let a hold run out. One setup script installs everything.</p>
        <div class="ph-push"><a class="btn primary" href="${GITHUB_URL}">Get it on GitHub</a></div>`,

      problem: () => `
        <p class="ph-title">That didn't work</p>
        <p class="ph-lead">${esc(extra.message)}</p>
        <div class="ph-push"><button class="btn primary" data-action="restart">Start over</button></div>`,
    }[view];
    this.screen.innerHTML = html();
  },

  // The waiting screen updates in place, so "ahead of you" can glide down.
  showWaiting(ahead) {
    const me = this.me;
    if (me.aheadAtJoin == null) me.aheadAtJoin = Math.max(1, ahead);
    if (this.view !== 'waiting') this.show('waiting', { ahead });
    tweenTo($('#ph-ahead'), ahead);
    const done = 1 - ahead / me.aheadAtJoin;
    const bar = $('#ph-progress');
    if (bar) bar.style.width = `${Math.max(3, done * 100).toFixed(0)}%`;
    $('#phone-screen .progress')?.setAttribute('aria-valuenow', Math.round(done * 100));
  },

  async act(action) {
    const s = state;
    if (action === 'restart') { this.newFan(); this.show(s?.opened ? 'event' : 'closed'); return; }
    if (action === 'start') {
      if (s.mode === 'queue') return this.joinQueue();
      if (s.mode === 'edge') return this.joinEdge();
      return this.show('book');
    }
    if (action === 'book') return this.book();
    if (action === 'naive-book') return this.naiveBook();
    if (action === 'pay') return this.pay();
    if (action === 'release') return this.release();
  },

  // ---- central waiting room: the server answers every poll
  async joinQueue() {
    const r = await api('POST', `/events/${EVENT}/queue`, { user_id: this.me.user });
    if (r.status !== 200) return this.show('problem', { message: r.data?.detail || 'Could not join the line.' });
    this.onQueueStatus(r.data);
  },

  onQueueStatus(q) {
    if (q.status === 'admitted') { this.me.token = q.token; this.me.pos = q.position; return this.show('book'); }
    if (q.status === 'sold_out') { this.me.pos = q.position; return this.show('soldout'); }
    this.me.pos = q.position;
    this.showWaiting(q.ahead);
    // Ask again when the server says to, but at least every 1.5 s so the demo feels live.
    this.later(async () => {
      const r = await api('GET', `/events/${EVENT}/queue/${this.me.user}`);
      if (r.status === 200) this.onQueueStatus(r.data);
      else this.show('problem', { message: r.data?.detail || 'Lost your place in line.' });
    }, Math.min(q.poll_after_ms || 1000, 1500));
  },

  // ---- waiting room at the edge: a signed token, and a shared cached status file
  async joinEdge() {
    const r = await api('POST', `/edge/events/${EVENT}/join`, { user_id: this.me.user });
    if (r.status !== 200) return this.show('problem', { message: r.data?.detail || 'Could not join the line.' });
    this.me.token = r.data.token;          // your place in line, signed by the edge
    this.me.pos = r.data.position;
    this.pollEdge();
  },

  async pollEdge() {
    const r = await api('GET', `/edge/events/${EVENT}/status.json`);
    if (r.status !== 200) return this.show('problem', { message: 'Lost the waiting room. Try again.' });
    const st = r.data;
    // The decision happens here, on the phone: the file only says "admitted up to #X".
    if (st.admitted >= this.me.pos) return this.show('book');
    if (st.sold_out) return this.show('soldout');
    this.showWaiting(this.me.pos - st.admitted - 1);
    this.later(() => this.pollEdge(), 1000);
  },

  async book() {
    const me = this.me;
    me.key ||= `${me.user}-${randomId()}`;   // one key per "Book" screen: every click reuses it
    me.clicks += 1;
    const clicks = $('#ph-clicks');
    if (clicks && me.clicks > 1) clicks.textContent = `You clicked ${me.clicks} times. Still one hold.`;
    const headers = { 'Idempotency-Key': me.key };
    if (me.token) headers['X-Queue-Token'] = me.token;
    const r = await api('POST', `/events/${EVENT}/holds`, { user_id: me.user }, headers);
    if (this.view !== 'book') return;            // an earlier click already moved us on
    if (r.status === 201 || r.status === 200) {
      if (me.hold && me.hold.hold_id !== r.data.hold_id) {
        // Would mean the idempotency key failed. Say so loudly rather than hide it.
        return this.show('problem', { message: 'Two different holds came back for one click. Idempotency is broken.' });
      }
      me.hold = r.data;
      arena.markYou(me.hold.seat_no);
      // Give a double-click a moment to land, so the screen can say what happened.
      if (!me.checkoutSoon) {
        me.checkoutSoon = true;
        this.later(() => this.startCheckout(), 350);
      }
      return;
    }
    if (r.status === 409 && /held/.test(r.data?.detail || '')) {
      if (clicks) clicks.textContent = 'Every seat is on hold right now. Some may come back: try again in a few seconds.';
      me.key = null;
      return;
    }
    if (r.status === 409) return this.show('soldout');
    return this.show('problem', { message: r.data?.detail || 'Booking failed.' });
  },

  startCheckout() {
    this.show('checkout');
    const tick = () => {
      if (this.view !== 'checkout') return;
      const left = Math.max(0, this.me.hold.expires_at_ms - Date.now());
      const cd = $('#countdown');
      const secs = Math.ceil(left / 1000);
      cd.textContent = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`;
      cd.classList.toggle('low', secs <= 10);
      if (left <= 0) {
        const si = seatInfo(this.me.hold.seat_no);
        arena.markYou(null);
        return this.show('expired', { seat: `${si.row}${si.seat}` });
      }
      this.later(tick, 250);
    };
    tick();
  },

  async pay() {
    const me = this.me;
    const r = await api('POST', `/events/${EVENT}/holds/${me.hold.hold_id}/confirm`, { user_id: me.user });
    if (r.status === 200) {
      if (this.view === 'ticket') return;
      me.booking = r.data;
      arena.markYou(r.data.seat_no);
      return this.show('ticket');
    }
    if (r.status === 409 && /another request/.test(r.data?.detail || '')) return;  // a double-click on Pay
    const si = seatInfo(me.hold.seat_no);
    if (r.status === 410) { arena.markYou(null); return this.show('expired', { seat: `${si.row}${si.seat}` }); }
    return this.show('problem', { message: r.data?.detail || 'Payment failed.' });
  },

  async release() {
    const me = this.me;
    const si = seatInfo(me.hold.seat_no);
    await api('DELETE', `/events/${EVENT}/holds/${me.hold.hold_id}?user_id=${encodeURIComponent(me.user)}`);
    arena.markYou(null);
    this.show('released', { seat: `${si.row}${si.seat}` });
  },

  async naiveBook() {
    const me = this.me;
    me.clicks += 1;
    const r = await api('POST', `/naive/events/${EVENT}/book`, { user_id: me.user });
    if (r.status === 201) me.naiveTickets += 1;
    else if (r.status === 409 && !me.naiveTickets) return this.show('soldout');
    // Wait for the last click of a burst to land, then show what was bought.
    this.clearTimers();
    this.later(() => this.show('naiveTicket'), 600);
  },
};

function holdText() {
  const s = state?.hold_seconds || 30;
  return s >= 60 ? `${s / 60} minute${s === 60 ? '' : 's'}` : `${s} seconds`;
}

// A barcode drawn from the booking id, so every ticket looks different.
function barcode(text) {
  let x = 0, bars = '', seed = 0;
  for (const c of text) seed = (seed * 31 + c.charCodeAt(0)) >>> 0;
  while (x < 280) {
    seed = (seed * 1103515245 + 12345) >>> 0;
    const w = 1 + (seed % 4);
    if ((seed >> 5) % 3) bars += `<rect x="${x}" y="0" width="${w}" height="44"/>`;
    x += w + 1 + ((seed >> 9) % 2);
  }
  return `<svg viewBox="0 0 280 44" preserveAspectRatio="none" aria-hidden="true">${bars}</svg>`;
}

/* ================================================================== start */

// Is the real server behind this page? On a static host (Vercel) /demo/api/state is a 404
// page, not JSON.
async function serverIsThere() {
  try {
    const r = await fetch('/demo/api/state');
    return r.ok && (r.headers.get('content-type') || '').includes('application/json');
  } catch {
    return false;
  }
}

async function start() {
  arena.build();
  const empty = 'Fills in once fans are released';
  charts.rps = new LineChart($('#chart-rps'), { format: fmtRate, emptyText: empty });
  charts.cdn = new LineChart($('#chart-cdn'), { format: fmtRate, emptyText: empty });
  charts.p99 = new LineChart($('#chart-p99'), { format: fmtMs, emptyText: empty });

  $('#open-btn').addEventListener('click', openSales);
  $('#release-btn').addEventListener('click', releaseFans);
  $('#stop-btn').addEventListener('click', stopFans);
  document.querySelectorAll('input[name="fans"]').forEach((i) => i.addEventListener('change', renderControls));
  document.querySelectorAll('input[name="mode"]').forEach((i) => i.addEventListener('change', onModeChange));
  phone.screen.addEventListener('click', (e) => {
    const b = e.target.closest('[data-action]');
    if (b) phone.act(b.dataset.action);
  });

  requestAnimationFrame(frame);
  if (!FORCE_REPLAY && await serverIsThere()) {
    phone.newFan();
    phone.show('closed');
    renderControls();
    refresh();
    connect();
  } else {
    $('#phone-user').textContent = '';
    phone.show('replay');
    await replay.start();
  }
}

start();
