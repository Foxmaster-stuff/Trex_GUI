'use strict';
// Dashboard: live view of the running test (wall screen) and trends from saved results.
const $ = (q, el = document) => el.querySelector(q);
const $$ = (q, el = document) => [...el.querySelectorAll(q)];
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const fmt = (n, d = 2) => (n == null || isNaN(n) ? '–' : (+n).toLocaleString('en-US', {maximumFractionDigits: d}));
const gb = (bps) => fmt((bps || 0) / 1e9, (bps || 0) >= 10e9 ? 1 : 2);
function secs(s) {
  s = Math.max(0, Math.round(s || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
const ago = (t) => { const s = Date.now() / 1000 - t; return s < 90 ? 'just now' : s < 5400 ? `${Math.round(s / 60)} min ago` : s < 129600 ? `${Math.round(s / 3600)} h ago` : `${Math.round(s / 86400)} days ago`; };
const dateStr = (t) => new Date(t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const KIND = {y1564: 'Y.1564', rfc2544: 'RFC 2544', failover: 'Failover', replay: 'Replay', qos: 'Priority (QoS)', stl: 'Traffic blast', sweep: 'Packet size sweep', astf: 'Realistic traffic', suite: 'Test suite', cpsmax: 'Connection limit', concmax: 'Connection limit', soak: 'Long test', burst: 'Burst / buffer test', mac: 'MAC table', vlan: 'VLAN separation', gtpu: 'GTP-U', gtpmtu: 'GTP-U MTU', routing: 'Routing', rfc9411: 'RFC 9411 benchmark', nat64: 'NAT64', overlay: 'Overlay', emu: 'Emulated clients'};
const ST = {pass: 'Passed', fail: 'Failed', warn: 'Check', info: 'Measured', error: 'Could not run', stopped: 'Stopped'};
const PALETTE = ['#5b8cff', '#f5a524', '#3ccf6e', '#c77dff', '#4dd4d4', '#ff7eb3', '#b5c94c', '#ff8a5b'];

async function get(path) {
  const r = await fetch(path);
  if (r.status === 401) { location.href = '/'; throw new Error('signed out'); }
  if (!r.ok) throw new Error('HTTP ' + r.status);
  return r.json();
}

// ------------------------------------------------------------------ canvas helper
function setup(canvas) {
  const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const c = canvas.getContext('2d'); c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, w, h);
  return {c, w, h};
}
function niceMax(v) { if (v <= 0) return 1; const p = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10]) if (m * p >= v * 1.05) return m * p; return 10 * p; }
function axes(c, w, h, L, T, B, ymax, ylabel) {
  c.font = '11px system-ui'; c.fillStyle = '#8d97ab'; c.strokeStyle = '#263047'; c.lineWidth = 1; c.textAlign = 'right';
  for (let i = 0; i <= 5; i++) {
    const y = T + (h - T - B) * (1 - i / 5);
    c.beginPath(); c.moveTo(L, y); c.lineTo(w - 8, y); c.stroke();
    c.fillText(fmt(ymax * i / 5, ymax < 5 ? 2 : 0), L - 6, y + 4);
  }
  if (ylabel) { c.save(); c.translate(11, T + (h - T - B) / 2); c.rotate(-Math.PI / 2); c.textAlign = 'center'; c.fillText(ylabel, 0, 0); c.restore(); }
}

// ------------------------------------------------------------------ live part
let S = null, samples = [], since = 0, key = null, results = [], lastSaved = null, targets = [];
const curKind = (T) => !T ? null : T.kind === 'suite' ? (T.suite && T.suite.current != null ? T.suite.steps[T.suite.current].kind : null) : T.kind;

async function poll() {
  try {
    const st = await get('/api/status?since=' + since);
    const k = st.test ? `${st.test.started}:${st.test.epoch || 0}` : null;
    if (k !== key) { samples = []; key = k; }
    samples = samples.concat(st.samples).slice(-900);
    since = st.next; S = st;
    if (st.test && st.test.saved && st.test.id !== lastSaved) { lastSaved = st.test.id; loadResults(); }
  } catch (x) { if (S) { S.state = 'offline'; S.message = 'Cannot reach the tester'; } }
  renderLive();
}

function renderLive() {
  $('#clock').textContent = new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit'});
  if (!S) return;
  $('#host').textContent = S.host || '';
  document.title = `Dashboard – ${S.host || 'TRex'}`;
  const pill = $('#pill'); pill.className = 'pill ' + S.state;
  $('span', pill).textContent = {ready: 'Ready', running: 'Test running', switching: 'Switching mode…', stopping: 'Stopping…', offline: 'Offline', error: 'Engine problem'}[S.state] || S.state;
  const T = S.test, live = T && !['done', 'failed'].includes(T.phase) && ['running', 'switching', 'stopping'].includes(S.state);
  const kind = live ? curKind(T) : null, last = live ? samples[samples.length - 1] : null;
  const np = S.ports.length, sum = (s, k) => { let a = 0; for (let p = 0; p < np; p++) a += s[k + p] || 0; return a; };

  // status card
  const sc = $('#statusCard');
  if (live) {
    let prog, meta, steps = '';
    const el = Date.now() / 1000 - T.started;
    if (T.kind === 'suite') {
      const st = T.suite.steps, cur = T.suite.current;
      const done = st.reduce((a, s, i) => a + (cur != null && i < cur ? s.duration : 0), 0);
      prog = Math.min(1, (done + (cur != null ? Math.min(st[cur].duration, st[cur].elapsed || 0) : 0)) / T.duration);
      meta = `<span>${cur != null ? `Step ${cur + 1} of ${st.length}: ${esc(st[cur].name)}` : esc(S.message)}</span><span>about ${secs(T.duration - el)} left</span>`;
      steps = `<div class="steps">${st.map((s, i) => `<span class="${s.status}" title="${esc(s.name)}">${i + 1}</span>`).join('')}</div>`;
    } else {
      prog = Math.min(1, (T.elapsed || 0) / Math.max(1, T.duration));
      meta = `<span>${esc(S.message)}</span><span>${secs(T.elapsed || 0)} of ${T.kind === 'sweep' ? 'about ' : ''}${secs(T.duration)}</span>`;
      if (T.kind === 'soak' && T.soak && T.soak.summary) { const q = T.soak.summary; meta += `<span class="${q.problem_minutes || q.link_drops ? 'bad' : ''}">${q.problem_minutes} of ${q.minutes} minutes with problems · ${q.link_drops} link drops</span>`; }
      if (T.kind === 'burst' && T.burst && T.burst.current) meta = `<span>${T.burst.current.size} B: burst of ${fmt(T.burst.current.frames, 0)} packets</span><span>at most ${secs(T.duration - el)} left</span>`;
      if (T.kind === 'cpsmax' && T.limit && T.limit.current) meta = `<span>Step ${T.limit.current.step}: trying ${fmt(T.limit.current.cps, 0)} new connections/s</span><span>at most ${secs(T.duration - el)} left</span>`;
      if (T.kind === 'sweep' && T.sweep && T.sweep.current) meta = `<span>Testing ${T.sweep.current.size}-byte packets at ${fmt(T.sweep.current.rate, 1)} % of the line</span><span>about ${secs(T.duration - el)} left</span>`;
    }
    sc.className = 'card status';
    sc.innerHTML = `<div class="kind">${esc(KIND[T.kind] || T.kind)} · running</div><div class="ttl">${esc((T.title || '').replace(/^[^:]*: /, ''))}</div>
      <div class="dev">${T.device ? 'Device: ' + esc(T.device) : '<span class="muted">No device name given</span>'}</div>
      <div class="bar"><div style="width:${(prog * 100).toFixed(1)}%"></div></div><div class="meta">${meta}</div>${steps}`;
  } else {
    const r = results[0];
    const head = S.state === 'error' || S.state === 'offline' ? `<div class="big" style="color:var(--bad)">${esc(S.message)}</div>` :
      S.state === 'switching' ? '<div class="big">Switching the traffic engine…</div>' : '<div class="big">Ready · no test running</div>';
    sc.className = 'card status idle';
    sc.innerHTML = `<div class="kind">Now</div>${head}` + (r ? `<div class="last"><div class="kind" style="color:var(--muted)">Last test · ${ago(r.ended || r.started)}</div>
      <div style="font-size:16px;font-weight:600;margin:3px 0">${esc(r.title)}</div>
      <div><span class="badge ${r.status}">${ST[r.status] || r.status}</span>${r.vs_prev && r.vs_prev.worse ? ' <span class="badge fail">▼ worse than last time</span>' : r.vs_prev && r.vs_prev.better ? ' <span class="badge pass">▲ better than last time</span>' : ''}${r.targets ? (r.targets.missed ? ` <span class="badge fail" title="Targets set for this device">✖ misses ${r.targets.missed} target${r.targets.missed > 1 ? 's' : ''}</span>` : ` <span class="badge pass" title="Targets set for this device">✔ meets targets</span>`) : ''} ${esc(r.headline)}</div>
      <div class="muted" style="margin-top:4px">${r.device ? esc(r.device) + ' · ' : ''}<a href="/report?id=${encodeURIComponent(r.id)}" target="_blank">Open report</a></div></div>` : '<div class="muted">No saved results yet.</div>');
  }

  // tiles
  const conn = ['astf', 'cpsmax', 'concmax'].includes(kind) || (kind === 'soak' && S.test && S.test.params.traffic === 'connections');
  const r1 = rate(last ? sum(last, 'tx') : 0, last ? sum(last, 'txp') : 0), r2 = rate(last ? sum(last, 'rx') : 0, last ? sum(last, 'rxp') : 0);
  $('#t1').textContent = last ? r1[0] : '–'; $('#t1u').textContent = last ? r1[1] : UNIT === 'pkts' ? 'packets/s' : 'Gbit/s';
  $('#t2').textContent = last ? r2[0] : '–'; $('#t2u').textContent = last ? r2[1] : UNIT === 'pkts' ? 'packets/s' : 'Gbit/s';
  if (conn) {
    $('#t3l').textContent = 'New connections'; $('#t3').textContent = last ? fmt(last.cps, 0) : '–'; $('#t3u').textContent = 'per second'; $('#t3box').className = 'tile';
    $('#t4l').textContent = 'Open connections'; $('#t4').textContent = last ? fmt(kind === 'concmax' ? last.est : last.flows, 0) : '–'; $('#t4u').textContent = 'right now';
  } else {
    const sent = last ? sum(last, 'opk') : 0, lost = last ? Math.max(0, sent - sum(last, 'ipk')) : 0;
    const lp = sent ? 100 * lost / sent : 0;
    $('#t3l').textContent = 'Lost packets'; $('#t3u').textContent = !sent ? 'of sent' : lost && lp < 0.0001 ? 'less than 0.0001 % of sent' : `${fmt(lp, 4)} % of sent`;
    $('#t3').textContent = last ? fmt(lost, 0) : '–';
    $('#t3box').className = 'tile ' + (!sent ? '' : lost === 0 ? 'good' : lost / sent > 1e-5 ? 'bad' : 'warnc');
    const lats = last ? Object.keys(last).filter((k) => /^lat\d+$/.test(k)).map((k) => last[k]) : [];
    $('#t4l').textContent = 'Delay'; $('#t4u').textContent = 'average, µs (worst direction)';
    $('#t4').textContent = lats.length ? fmt(Math.max(...lats), 1) : '–';
  }

  // live chart: last 5 minutes
  const win = live ? samples.filter((s) => s.t >= (last ? last.t : 0) - 300) : [];
  $('#liveTitle').textContent = live ? `Live throughput${T.kind === 'suite' ? ' · current step' : ''}` : 'Live throughput · waiting for a test';
  drawLive($('#liveChart'), win, sum);

  // ports
  $('#portTable').innerHTML = `<thead><tr><th>Port</th><th>Link</th><th>Card</th><th class="n">Sending</th><th class="n">Receiving</th></tr></thead><tbody>
    ${S.ports.map((p, i) => { const inf = p.info || {}; return `<tr><td>${i}${S.pairs > 1 ? ` <span class="muted">· link ${Math.floor(i / 2) + 1}</span>` : ''}</td>
      <td><span class="led ${inf.link ? 'up' : ''}"></span>${inf.link ? `${inf.speed}G` : '<span class="muted">down</span>'}</td>
      <td class="muted">${esc((inf.hw || '').replace(/^.*\[(.*)\].*$/, '$1'))}</td>
      <td class="n">${last ? rate(last['tx' + i], last['txp' + i]).join(' ') : '–'}</td><td class="n">${last ? rate(last['rx' + i], last['rxp' + i]).join(' ') : '–'}</td></tr>`; }).join('')}</tbody>`;
}

let UNIT = localStorage.getItem('unit') === 'pkts' ? 'pkts' : 'bits';
const pktUnit = (mx) => mx >= 1e6 ? [1e6, 'Mpps'] : mx >= 1e3 ? [1e3, 'kpps'] : [1, 'pps'];
function rate(bps, pps) {                       // -> [value text, unit]
  if (UNIT === 'bits') return [gb(bps), 'Gbit/s'];
  const [d, l] = pktUnit(pps || 0);
  return [fmt((pps || 0) / d, d === 1 ? 0 : 2), l];
}
function syncUnit() { $$('.unitsw button').forEach((b) => b.classList.toggle('on', b.dataset.v === UNIT)); }
$$('.unitsw').forEach((g) => g.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  UNIT = b.dataset.v; localStorage.setItem('unit', UNIT); syncUnit(); if (S) render();
}));
syncUnit();
function drawLive(canvas, sm, sum) {
  const {c, w, h} = setup(canvas), L = 46, T = 8, B = 22, pk = UNIT === 'pkts';
  const mxp = Math.max(0, ...sm.map((s) => Math.max(sum(s, 'txp'), sum(s, 'rxp')))), [d, ul] = pk ? pktUnit(mxp) : [1e9, 'Gbit/s'];
  const tx = sm.map((s) => [s.t, sum(s, pk ? 'txp' : 'tx') / d]), rx = sm.map((s) => [s.t, sum(s, pk ? 'rxp' : 'rx') / d]);
  const ymax = niceMax(Math.max(1, ...tx.map((p) => p[1]), ...rx.map((p) => p[1])));
  axes(c, w, h, L, T, B, ymax, ul);
  const t1 = sm.length ? sm[sm.length - 1].t : 300, t0 = Math.max(0, t1 - 300), span = Math.max(30, t1 - t0);
  const X = (t) => L + (w - L - 8) * (t - t0) / span, Y = (v) => T + (h - T - B) * (1 - v / ymax);
  c.textAlign = 'center'; c.fillStyle = '#8d97ab';
  for (let i = 0; i <= 5; i++) { const t = t0 + span * i / 5; c.textAlign = i === 5 ? 'right' : i ? 'center' : 'left'; c.fillText(secs(t), X(t), h - 6); }
  c.textAlign = 'center';
  if (!sm.length) { c.fillText('The graph moves when a test is running', L + (w - L) / 2, T + (h - B) / 2); }
  for (const [pts, dash] of [[tx, false], [rx, true]]) {
    c.strokeStyle = '#5b8cff'; c.lineWidth = 2.2; c.setLineDash(dash ? [7, 5] : []); c.beginPath();
    pts.forEach(([t, v], i) => (i ? c.lineTo(X(t), Y(v)) : c.moveTo(X(t), Y(v)))); c.stroke();
  }
  c.setLineDash([]);
  $('#liveLegend').innerHTML = '<span><i style="border-color:#5b8cff"></i>Sent, all ports</span><span><i class="d" style="border-color:#5b8cff"></i>Received, all ports</span>';
}

// ------------------------------------------------------------------ trends
const fDev = $('#fDev'), fPeriod = $('#fPeriod'), fAdd = $('#fAdd');
let picked = [];
const devName = (r) => r.device || '(no name)';
async function loadResults() {
  try { results = await get('/api/results'); targets = (await get('/api/targets')).targets; } catch (x) { return; }
  const devs = [...new Set(results.map(devName))].sort();
  const cur = fDev.value || localStorage.getItem('dashDev') || '';
  fDev.innerHTML = `<option value="">All devices</option>` + devs.map((d) => `<option ${d === cur ? 'selected' : ''}>${esc(d)}</option>`).join('');
  renderTrends();
}
function filtered() {
  const days = +fPeriod.value, dev = fDev.value;
  return results.filter((r) => (!dev || devName(r) === dev) && (!days || r.started >= Date.now() / 1000 - days * 86400));
}
function renderTrends() {
  const rs = filtered();
  const pass = rs.filter((r) => r.status === 'pass').length, fail = rs.filter((r) => ['fail', 'error'].includes(r.status)).length;
  $('#sCount').textContent = rs.length; $('#sPass').textContent = pass; $('#sFail').textContent = fail;
  $('#sPassPct').textContent = rs.length ? `${Math.round(100 * pass / rs.length)} % of tests` : '';
  $('#sLast').textContent = rs.length ? ago(rs[0].started) : '–';
  $('#sLastSub').textContent = rs.length ? (ST[rs[0].status] || rs[0].status) + ' · ' + KIND[rs[0].kind] : '';
  // which numbers exist, and how often
  const count = new Map(), unit = new Map();
  rs.forEach((r) => (r.metrics || []).forEach((m) => { count.set(m[0], (count.get(m[0]) || 0) + 1); unit.set(m[0], m); }));
  const labels = [...count.keys()].sort((a, b) => count.get(b) - count.get(a) || a.localeCompare(b));
  const store = 'dashCharts:' + fDev.value;
  picked = JSON.parse(localStorage.getItem(store) || 'null') || labels.filter((l) => count.get(l) >= 2).slice(0, 4);
  if (!picked.length) picked = labels.slice(0, 4);
  picked = picked.filter((l) => count.has(l));
  fAdd.innerHTML = `<option value="">Pick a number…</option>` + labels.filter((l) => !picked.includes(l))
    .map((l) => `<option value="${esc(l)}">${esc(l)} (${count.get(l)})</option>`).join('');
  const box = $('#charts');
  box.innerHTML = picked.length ? picked.map((l, i) => `<div class="card tchart"><button class="x" data-i="${i}" title="Remove this chart">×</button>
      <h3>${esc(l)}</h3><div class="sub">${esc(unit.get(l)[2] || 'value')} · ${unit.get(l)[3] === 'lower' ? 'lower is better' : 'higher is better'} · ${count.get(l)} test${count.get(l) === 1 ? '' : 's'}</div>
      <canvas data-l="${esc(l)}"></canvas><div class="legend tleg"></div></div>`).join('')
    : '<p class="empty">No saved results with numbers in this period yet. Run a test, and its key numbers show up here over time.</p>';
  $$('canvas', box).forEach((cv) => drawTrend(cv, cv.dataset.l, rs));
  $$('.x', box).forEach((b) => b.onclick = () => { picked.splice(+b.dataset.i, 1); localStorage.setItem(store, JSON.stringify(picked)); renderTrends(); });
  $('#recent').innerHTML = `<thead><tr><th>When</th><th>Device</th><th>Test</th><th>Result</th></tr></thead><tbody>
    ${rs.slice(0, 10).map((r) => `<tr><td class="muted">${dateStr(r.started)}</td><td>${esc(r.device || '–')}</td>
      <td><a href="/report?id=${encodeURIComponent(r.id)}" target="_blank">${esc(r.title)}</a></td>
      <td><span class="badge ${r.status}">${ST[r.status] || r.status}</span>${r.vs_prev && r.vs_prev.worse ? ' <span class="badge fail">▼ worse than last time</span>' : r.vs_prev && r.vs_prev.better ? ' <span class="badge pass">▲ better than last time</span>' : ''}${r.targets ? (r.targets.missed ? ` <span class="badge fail" title="Targets set for this device">✖ misses ${r.targets.missed} target${r.targets.missed > 1 ? 's' : ''}</span>` : ` <span class="badge pass" title="Targets set for this device">✔ meets targets</span>`) : ''} <span class="muted">${esc(r.headline)}</span></td></tr>`).join('')
    || '<tr><td colspan="4" class="muted">No results in this period.</td></tr>'}</tbody>`;
}
fAdd.onchange = () => { if (!fAdd.value) return; picked.push(fAdd.value); localStorage.setItem('dashCharts:' + fDev.value, JSON.stringify(picked)); renderTrends(); };
fDev.onchange = () => { localStorage.setItem('dashDev', fDev.value); renderTrends(); };
fPeriod.onchange = renderTrends;

const trendPts = new WeakMap();
function drawTrend(canvas, label, rs) {
  const {c, w, h} = setup(canvas), L = 50, T = 8, B = 22;
  const pts = rs.filter((r) => (r.metrics || []).some((m) => m[0] === label))
    .map((r) => ({r, t: r.started, v: r.metrics.find((m) => m[0] === label)[1], dev: devName(r) + '\u0001' + r.title}))
    .sort((a, b) => a.t - b.t);
  // one line per device and test: different tests of one device are not comparable with each other
  const devs = [...new Set(pts.map((p) => p.dev))];
  const oneDev = new Set(devs.map((d) => d.split('\u0001')[0])).size === 1;
  const oneTest = new Set(devs.map((d) => d.split('\u0001')[1])).size === 1;
  const name = (d) => { const [dv, ti] = d.split('\u0001'); return oneTest ? dv : oneDev ? ti : dv + ' · ' + ti; };
  const norm = (x) => String(x || '').toLowerCase().split(/\s+/).filter(Boolean).join(' ');
  const tgtOf = (d) => {
    const r = pts.find((p) => p.dev === d).r, ts = targets.filter((t) => t.label === label && norm(t.device) === norm(r.device));
    return ts.find((t) => t.kind === r.kind && t.title === r.title) || ts.find((t) => !t.kind);
  };
  const tl = [...new Set(pts.map((p) => p.dev))].map((d) => [d, tgtOf(d)]).filter((x) => x[1]);
  const ymax = niceMax(Math.max(...pts.map((p) => p.v), ...tl.map((x) => x[1].value * 1.05), 0) || 1);
  axes(c, w, h, L, T, B, ymax, '');
  let t0 = Math.min(...pts.map((p) => p.t)), t1 = Math.max(...pts.map((p) => p.t));
  if (t1 - t0 < 3600) { t0 -= 1800; t1 += 1800; }
  const X = (t) => L + 8 + (w - L - 24) * (t - t0) / (t1 - t0), Y = (v) => T + (h - T - B) * (1 - v / ymax);
  c.textAlign = 'center'; c.fillStyle = '#8d97ab';
  for (let i = 0; i <= 3; i++) { const t = t0 + (t1 - t0) * i / 3; c.fillText(dateStr(t), Math.min(w - 40, Math.max(L + 30, X(t))), h - 6); }
  const drawn = new Set();
  tl.forEach(([d, t]) => {
    if (drawn.has(t.id)) return; drawn.add(t.id);
    const col = PALETTE[devs.indexOf(d) % PALETTE.length], y = Y(t.value);
    c.save(); c.strokeStyle = col; c.globalAlpha = 0.75; c.lineWidth = 1.2; c.setLineDash([2, 4]);
    c.beginPath(); c.moveTo(L + 4, y); c.lineTo(w - 8, y); c.stroke(); c.restore();
    c.fillStyle = col; c.font = '10.5px system-ui'; c.textAlign = 'right';
    c.fillText(`target ${t.op === 'min' ? '≥' : '≤'} ${fmt(t.value, 4)}`, w - 10, y - 4);
  });
  devs.forEach((d, di) => {
    const col = PALETTE[di % PALETTE.length], dp = pts.filter((p) => p.dev === d);
    c.strokeStyle = col; c.lineWidth = 1.8; c.setLineDash(di >= PALETTE.length ? [5, 4] : []); c.beginPath(); dp.forEach((p, i) => (i ? c.lineTo(X(p.t), Y(p.v)) : c.moveTo(X(p.t), Y(p.v)))); c.stroke(); c.setLineDash([]);
    dp.forEach((p) => {
      const bad = ['fail', 'error'].includes(p.r.status);
      c.beginPath(); c.arc(X(p.t), Y(p.v), bad ? 5 : 4, 0, 7); c.fillStyle = bad ? '#ff5d5d' : col; c.fill();
      c.strokeStyle = '#171e2d'; c.lineWidth = 1.5; c.stroke(); p.x = X(p.t); p.y = Y(p.v); p.col = col;
    });
  });
  const leg = canvas.nextElementSibling;
  if (leg) leg.innerHTML = devs.length > 1 || !oneDev ? devs.map((d, di) =>
    `<span><i style="border-color:${PALETTE[di % PALETTE.length]}${di >= PALETTE.length ? ';border-top-style:dashed' : ''}"></i>${esc(name(d))}</span>`).join('') : '';
  trendPts.set(canvas, pts);
  const unitOf = (rs.find((r) => (r.metrics || []).some((m) => m[0] === label)) || {metrics: []}).metrics.find((m) => m[0] === label);
  canvas.onmousemove = (e) => {
    const b = canvas.getBoundingClientRect(), mx = e.clientX - b.left, my = e.clientY - b.top;
    let best = null, bd = 400;
    for (const p of trendPts.get(canvas) || []) { const d = (p.x - mx) ** 2 + (p.y - my) ** 2; if (d < bd) { bd = d; best = p; } }
    const tip = $('#tip');
    if (!best) { tip.hidden = true; canvas.style.cursor = 'crosshair'; canvas._hit = null; return; }
    canvas.style.cursor = 'pointer'; canvas._hit = best;
    tip.hidden = false; tip.style.left = Math.min(innerWidth - 350, e.clientX + 14) + 'px'; tip.style.top = (e.clientY + 14) + 'px';
    tip.innerHTML = `<b>${fmt(best.v, 4)} ${esc(unitOf ? unitOf[2] : '')}</b> · ${esc(dateStr(best.t))}<br>${esc(best.dev.split('\u0001')[0])}<br>
      <span class="muted">${esc(best.r.title)}</span><br><span class="badge ${best.r.status}">${ST[best.r.status] || best.r.status}</span> <span class="muted">click to open the report</span>`;
  };
  canvas.onmouseleave = () => { $('#tip').hidden = true; };
  canvas.onclick = () => { if (canvas._hit) window.open('/report?id=' + encodeURIComponent(canvas._hit.r.id), '_blank'); };
}

// ------------------------------------------------------------------ wall screen / full screen
function setTv(on) {
  document.body.classList.toggle('tv', on);
  $('#btnTv').textContent = on ? 'Show trends' : 'Wall screen mode';
  localStorage.setItem('dashTv', on ? '1' : '');
  renderLive(); if (!on) renderTrends();
}
$('#btnTv').onclick = () => setTv(!document.body.classList.contains('tv'));
$('#btnFull').onclick = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()).catch(() => {});
const q = new URLSearchParams(location.search);
setTv(q.has('tv') ? q.get('tv') !== '0' : !!localStorage.getItem('dashTv'));
window.addEventListener('resize', () => { renderLive(); renderTrends(); });

loadResults(); poll();
setInterval(poll, 1000);
setInterval(loadResults, 60000);
