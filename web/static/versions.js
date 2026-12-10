'use strict';
// One device, two versions: every test both versions ran, side by side, with targets.
const $ = (q, el = document) => el.querySelector(q);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const num = (n, d = 2) => (n == null || isNaN(n) ? '–' : (+n).toLocaleString('en-US', {maximumFractionDigits: d, minimumFractionDigits: 0}));
const day = (t) => new Date(t * 1000).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
const ST = {pass: 'Passed', fail: 'Failed', warn: 'Passed, check the details', info: 'Measured', error: 'Could not run', stopped: 'Stopped early'};
const badge = (s) => `<span class="badge ${esc(s)}">${esc(ST[s] || s)}</span>`;
const vname = (v) => v ? v : '(no version)';
const u = (unit) => unit === '%' ? ' %' : unit ? ' ' + unit : '';
const f = (v) => num(v, Math.abs(v) < 0.01 ? 6 : 3);
const rep = (id) => `/report?id=${encodeURIComponent(id)}`;

async function get(path) {
  const r = await fetch(path);
  if (r.status === 401) { location.href = '/'; throw new Error('Please sign in'); }
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}

let devices = [];
const q = new URLSearchParams(location.search);

function fillVersions(keep) {
  const d = devices.find((x) => x.device === $('#vDev').value) || devices[0];
  const vs = d ? d.versions : [];
  const opts = vs.map((v) => `<option value="${esc(v.version)}">${esc(vname(v.version))} (${v.count} test${v.count > 1 ? 's' : ''})</option>`).join('');
  $('#vA').innerHTML = opts; $('#vB').innerHTML = opts;
  const has = (v) => vs.some((x) => x.version === v);
  $('#vA').value = keep && has(q.get('a')) ? q.get('a') : (vs.length > 1 ? vs[vs.length - 2].version : (vs[0] || {}).version || '');
  $('#vB').value = keep && has(q.get('b')) ? q.get('b') : (vs[vs.length - 1] || {}).version || '';
}

async function show() {
  const dev = $('#vDev').value, a = $('#vA').value, b = $('#vB').value;
  history.replaceState(null, '', `/versions?device=${encodeURIComponent(dev)}&a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
  if (a === b) {
    $('#page').innerHTML = `<p class="loading">Pick two different versions of ${esc(dev)} above.${(devices.find((x) => x.device === dev) || {versions: []}).versions.length < 2
      ? '<br><br>This device has results for only one version so far. Enter the version in "Version" on the tester page before you start a test, or add it in a saved report.' : ''}</p>`;
    return;
  }
  const c = await get(`/api/versions?device=${encodeURIComponent(dev)}&a=${encodeURIComponent(a)}&b=${encodeURIComponent(b)}`);
  document.title = `${c.device}: ${vname(c.a)} vs ${vname(c.b)} – TRex Traffic Tester`;
  const n = c.rows.length;
  const missB = c.rows.filter((r) => (r.b.targets || []).some((t) => !t.ok));
  let st, head;
  if (!n) { st = 'info'; head = 'The two versions have no test in common yet, so nothing can be compared. Run the same tests on both.'; }
  else if (c.worse) { st = 'fail'; head = `${vname(c.b)} is worse than ${vname(c.a)} in ${c.worse} of ${n} test${n > 1 ? 's' : ''}`; }
  else if (c.better) { st = 'pass'; head = `${vname(c.b)} is better in ${c.better} of ${n} test${n > 1 ? 's' : ''} and worse in none`; }
  else { st = 'pass'; head = `${vname(c.b)} performs the same as ${vname(c.a)} in all ${n} test${n > 1 ? 's' : ''}`; }
  if (missB.length) head += ` · misses targets in ${missB.length} test${missB.length > 1 ? 's' : ''}`;
  const word = {fail: 'Worse', pass: c.better ? 'Better' : 'Same', info: 'Nothing to compare'}[st];
  const ic = {fail: '▼', pass: c.better ? '▲' : '=', info: 'i'}[st];
  let o = `<header class="rh"><div><div class="brand">TRex Traffic Tester · version comparison</div><h1>${esc(c.device)}</h1>
      <div class="dev ver">Version A: <b>${esc(vname(c.a))}</b> &nbsp;→&nbsp; Version B: <b>${esc(vname(c.b))}</b></div></div>
    <div class="meta">${esc(day(Date.now() / 1000))}<br>${n} test${n === 1 ? '' : 's'} compared</div></header>
    <div class="verdict ${st === 'pass' && missB.length ? 'warn' : st}"><span class="ic">${ic}</span><div><b>${esc(word)}</b>${esc(head)}</div></div>`;
  const tgtCell = (s) => {
    const t = s.targets || [];
    if (!t.length) return '<span class="note">–</span>';
    const m = t.filter((x) => !x.ok).length;
    return m ? `<b class="wtxt">✖ misses ${m} of ${t.length}</b>` : `<b class="btxt">✔ meets ${t.length}</b>`;
  };
  if (n) {
    o += `<h2>Overview</h2><table><thead><tr><th>Test</th><th>A: ${esc(vname(c.a))}</th><th>B: ${esc(vname(c.b))}</th><th>B compared with A</th><th>Targets (B)</th></tr></thead><tbody>
      ${c.rows.map((r, i) => `<tr class="${r.worse ? 'worse' : r.better ? 'better' : ''}"><td><a href="#t${i}">${esc(r.title)}</a></td>
        <td>${badge(r.a.status)}</td><td>${badge(r.b.status)}</td>
        <td>${r.worse ? `<b class="wtxt">▼ worse in ${r.worse} number${r.worse > 1 ? 's' : ''}</b>` : r.better ? `<b class="btxt">▲ better in ${r.better}</b>` : '<span class="note">about the same</span>'}</td>
        <td>${tgtCell(r.b)}</td></tr>`).join('')}</tbody></table>
      <p class="note">Each test uses the latest run on each version. Worse and better follow the same rules as "worse than last time": throughput or rates 10 %, average delay 20 % and at least 2 µs, 99 % delay 30 % and 3 µs, any new packet loss.</p>`;
    o += c.rows.map((r, i) => {
      const tg = new Map((r.b.targets || []).map((t) => [t.label, t]));
      return `<div class="step" id="t${i}"><h2>${esc(r.title)}</h2>
      <p class="note">A: ${esc(day(r.a.started))}${r.a.runs > 1 ? ` (latest of ${r.a.runs} runs)` : ''} · <a href="${rep(r.a.id)}">report</a> &nbsp;·&nbsp;
        B: ${esc(day(r.b.started))}${r.b.runs > 1 ? ` (latest of ${r.b.runs} runs)` : ''} · <a href="${rep(r.b.id)}">report</a> &nbsp;·&nbsp;
        <a href="/report?ids=${encodeURIComponent(r.a.id)},${encodeURIComponent(r.b.id)}">side by side</a></p>
      <table><thead><tr><th>Key number</th><th class="n">A</th><th class="n">B</th><th class="n">Change</th><th></th><th>Target</th></tr></thead><tbody>
      ${r.changes.map((x) => { const t = tg.get(x.label); return `<tr class="${x.verdict}"><td>${esc(x.label)}</td><td class="n">${f(x.old)}${u(x.unit)}</td><td class="n">${f(x.new)}${u(x.unit)}</td>
        <td class="n">${x.pct != null ? `${x.pct > 0 ? '+' : ''}${num(x.pct, 1)} %` : '–'}</td>
        <td>${{worse: '<b class="wtxt">▼ worse</b>', better: '<b class="btxt">▲ better</b>', same: '<span class="note">same</span>'}[x.verdict]}</td>
        <td>${t ? `${t.ok ? '<span class="btxt">✔</span>' : '<b class="wtxt">✖</b>'} ${t.op === 'min' ? '≥' : '≤'} ${f(t.value)}${u(t.unit)}` : ''}</td></tr>`; }).join('')}</tbody></table></div>`;
    }).join('');
  }
  const only = (list, v) => list.length ? `<h2>Only run on ${esc(vname(v))}</h2><table><tbody>${list.map((r) =>
    `<tr><td><a href="${rep(r.id)}">${esc(r.title)}</a></td><td>${badge(r.status)}</td><td class="note">${esc(r.headline || '')}</td></tr>`).join('')}</tbody></table>` : '';
  o += only(c.only_a, c.a) + only(c.only_b, c.b);
  o += `<h2>Targets for ${esc(c.device)}</h2>` + (c.targets.length ? `<table><thead><tr><th>Key number</th><th>Applies to</th><th class="n">Target</th></tr></thead><tbody>
    ${c.targets.map((t) => `<tr><td>${esc(t.label)}</td><td>${t.kind ? esc(t.title) : 'every test that has this number'}</td>
      <td class="n">${t.op === 'min' ? 'at least' : 'at most'} ${f(t.value)}${u(t.unit)}</td></tr>`).join('')}</tbody></table>
    <p class="note noprint">Set or remove targets in any report of this device, next to its key numbers.</p>`
    : `<p class="note">No targets set. Open any report of ${esc(c.device)} and use <b>Set target</b> next to a key number.</p>`);
  o += `<footer><span>TRex Traffic Tester</span><span>${esc(c.device)}: ${esc(vname(c.a))} vs ${esc(vname(c.b))}</span></footer>`;
  $('#page').innerHTML = o;
}

$('#btnPrint').onclick = () => window.print();
const run = () => show().catch((x) => { $('#page').innerHTML = `<p class="err">${esc(x.message)}</p>`; });
(async () => {
  try {
    try { if ((await get('/api/me')).role === 'viewer') document.body.classList.add('ro'); } catch (x) { /* ignore */ }
    devices = (await get('/api/versions')).devices;
    if (!devices.length) { $('#page').innerHTML = '<p class="loading">No saved results with a device name yet.</p>'; return; }
    $('#vDev').innerHTML = devices.map((d) => `<option value="${esc(d.device)}">${esc(d.device)}</option>`).join('');
    const want = q.get('device');
    const pick = devices.find((d) => want && d.device.toLowerCase() === want.toLowerCase()) || devices.find((d) => d.versions.length > 1) || devices[0];
    $('#vDev').value = pick.device;
    fillVersions(!!want);
    $('#vDev').onchange = () => { fillVersions(false); run(); };
    $('#vA').onchange = run; $('#vB').onchange = run;
    run();
  } catch (x) { $('#page').innerHTML = `<p class="err">${esc(x.message)}</p>`; }
})();
