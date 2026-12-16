'use strict';
/* TRex Traffic Tester – front end. Polls /api/status once a second and draws everything from it. */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const MODE_NAME = {stl: 'Traffic blast', astf: 'Realistic traffic', route: 'Routing', emu: 'Emulated clients', astfgtp: 'Realistic traffic in GTP-U'};
const TAB_MODE = {stl: 'stl', sweep: 'stl', astf: 'astf', route: 'route'};    // which engine mode each tab needs (suites switch by themselves)
const PANELS = ['stl', 'sweep', 'astf', 'soak', 'route', 'suite', 'results'];
const PANEL_OF = {y1564: 'stl', rfc2544: 'sweep', failover: 'stl', replay: 'stl', qos: 'stl', stl: 'stl', sweep: 'sweep', astf: 'astf', cpsmax: 'astf', concmax: 'astf', rfc9411: 'astf', soak: 'soak', suite: 'suite', burst: 'sweep', mac: 'sweep', vlan: 'sweep', gtpu: 'sweep', gtpmtu: 'sweep', nat64: 'sweep', overlay: 'sweep', emu: 'sweep', routing: 'route'};   // test kind -> tab
const SWEEP_SIZES = [64, 128, 256, 512, 1024, 1280, 1518, 9000, 9216];
const MIX_PRESETS = {
  imix: [[64, 58.33], [594, 33.33], [1518, 8.34]],          // classic simple IMIX, 7:4:1
  jumbo: [[64, 50], [594, 25], [1518, 15], [9000, 10]],
  small: [[64, 60], [128, 20], [256, 10], [1518, 10]],
};
const MIN_FRAME = 64, MAX_FRAME = 9216, MAX_MIX_ROWS = 10;

let S = null;                 // last status from server
let tab = null;               // 'stl' | 'astf'
let samples = [];             // samples of the current/last test
let since = 0;                // next sample index to ask for
let testId = null;            // test + suite step the samples belong to
let editingPorts = false;

// ------------------------------------------------------------------ formatting
const nf = new Intl.NumberFormat();
const int = (n) => nf.format(Math.round(n || 0));
const num = (n, d = 2) => (n == null || isNaN(n) ? '–' : (+n).toLocaleString('en-US', {maximumFractionDigits: d}));
const gbps = (b) => ((b || 0) / 1e9).toFixed((b || 0) >= 1e10 ? 1 : 2);
const pct = (p) => p === 0 ? '0 %' : p < 0.001 ? '< 0.001 %' : (p < 1 ? p.toFixed(3) : p.toFixed(2)) + ' %';
const usec = (u) => u == null ? '–' : (u >= 1000 ? (u / 1000).toFixed(2) + ' ms' : Math.round(u) + ' µs');
const secs = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : s >= 120 ? `${Math.floor(s / 60)} min ${Math.round(s % 60)} s` : s > 0 && s < 10 && s % 1 ? `${s.toFixed(1)} s` : `${Math.round(s)} s`;
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  if (r.status === 401) { location.reload(); throw new Error('Signed out'); }
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `Server error ${r.status}`);
  return j;
}

// ------------------------------------------------------------------ port pairs
const npairs = () => (S && S.pairs) || 1;
const allPairs = () => [...Array(npairs()).keys()];
const pairSel = {stl: null, sweep: null, astf: null, suite: null};          // null = all pairs
const selectedPairs = (form) => (pairSel[form] || allPairs()).filter((k) => k < npairs());
const pairUp = (k) => S && S.ports[2 * k] && S.ports[2 * k + 1] && S.ports[2 * k].info.link && S.ports[2 * k + 1].info.link;
function dirsOf(direction, pairs) {
  direction = {'0to1': 'ab', '1to0': 'ba'}[direction] || direction;
  const out = [];
  pairs.forEach((k) => { const a = 2 * k, b = a + 1; if (direction !== 'ba') out.push([a, b]); if (direction !== 'ab') out.push([b, a]); });
  return out;
}
function dirText(direction, pairs) {
  direction = {'0to1': 'ab', '1to0': 'ba'}[direction] || direction;
  if (direction === 'both') return pairs.length > 1 ? `both ways on ${pairs.length} port pairs` : 'both ways';
  return dirsOf(direction, pairs).map(([t, r]) => `port ${t} → ${r}`).join(', ');
}
let pairSig = '';
function renderPairChips() {
  const sig = JSON.stringify([npairs(), allPairs().map(pairUp), pairSel]);
  if (sig === pairSig) return;
  pairSig = sig;
  $$('.pairchips').forEach((box) => {
    const form = box.dataset.form;
    box.closest('.pairfield').hidden = npairs() <= 1;
    const sel = selectedPairs(form);
    box.innerHTML = allPairs().map((k) => `<label title="${pairUp(k) ? 'Both ports have link' : 'No link on one or both ports'}">
      <input type="checkbox" data-k="${k}" ${sel.includes(k) ? 'checked' : ''}><span class="led ${pairUp(k) ? 'up' : ''}"></span>
      Pair ${k + 1} <small>ports ${2 * k} ↔ ${2 * k + 1}</small></label>`).join('');
  });
  syncDirLabels();
}
document.addEventListener('change', (e) => {
  const box = e.target.closest && e.target.closest('.pairchips'); if (!box) return;
  const ks = $$('input:checked', box).map((i) => +i.dataset.k);
  pairSel[box.dataset.form] = ks.length === npairs() ? null : ks;
  pairSig = ''; renderPairChips(); updateEstimate(); updateRateHelp(); updateSuitePlan(); render();
});
function syncDirLabels() {
  for (const [form, name] of [['stl', 'direction'], ['sweep', 'sdirection'], ['suite', 'udirection']]) {
    const sel = selectedPairs(form), g = $(`[data-name="${name}"]`);
    const ex = (d) => dirsOf(d, sel).slice(0, 3).map(([t, r]) => `${t}→${r}`).join(', ') + (sel.length > 3 ? ' …' : '');
    if (npairs() <= 1) { $('.dir-ab', g).textContent = 'Port 0 → Port 1'; $('.dir-ba', g).textContent = 'Port 1 → Port 0'; }
    else { $('.dir-ab', g).innerHTML = `First → second <small>(${ex('ab')})</small>`; $('.dir-ba', g).innerHTML = `Second → first <small>(${ex('ba')})</small>`; }
  }
}

// ------------------------------------------------------------------ hardware panel (read-only)
let HW = null;
async function loadHardware() {
  try { const r = await fetch('/api/hardware'); if (r.ok) HW = await r.json(); } catch (x) { /* shown as unknown */ }
  renderHardware();
}
function renderHardware() {
  if (!HW || !S) return;
  const hp = HW.ports || [];
  const rows = S.ports.map((sp, p) => {
    const h = hp[p] || {}, i = sp.info || {};
    const link = i.link ? `<span class="up">● up, ${i.speed} Gbit/s</span>` : '<span class="down">○ no link</span>';
    return `<tr><th>TRex port ${p}</th><td>Link ${Math.floor(p / 2) + 1}</td>
      <td><code>${esc(h.pci || i.pci || '?')}</code></td><td>${h.linux_name ? `<code>${esc(h.linux_name)}</code>` : esc(h.driver ? `(${h.driver})` : '–')}</td>
      <td>${esc(h.model || i.hw || '')}</td><td>${esc(h.mac || i.src_mac || '')}</td><td>${h.numa == null ? '–' : h.numa}</td>
      <td>${esc(h.firmware || '–')}</td><td>${link}</td><td>${identBtn(p)}</td></tr>`;
  }).join('');
  const html = `<table><thead><tr><th></th><th></th><th>PCI address</th><th>Linux name</th><th>Card</th><th>MAC address</th>
    <th>CPU socket</th><th>Firmware</th><th>Link</th><th></th></tr></thead><tbody>${rows}</tbody></table>`;
  if ($('#hwTable').innerHTML !== html) $('#hwTable').innerHTML = html;
  const g = HW.generated;
  $('#hwFoot').innerHTML = `${HW.trex ? `Traffic engine: <b>TRex ${esc(HW.trex)}</b> (<a href="/whatsnew#trex" target="_blank">new releases, change version</a>). ` : ''}${g ? `Set up by the installer on ${esc(g.date)}. ` : ''}To use other ports or add more pairs, run
    <code>sudo ./install.sh</code> on the server again; it suggests the free ports and keeps your settings and password.
    This is not done from the web page because picking the wrong port could cut the server off the network.`;
}

// ------------------------------------------------------------------ schedules and API tokens
$$('.schedbtn:not(.queuebtn)').forEach((b) => b.onclick = () => { pendingSched = true; $('#' + b.dataset.form).requestSubmit(); pendingSched = false; });
$$('.queuebtn').forEach((b) => b.onclick = () => { pendingQueue = true; $('#' + b.dataset.form).requestSubmit(); pendingQueue = false; });
// the settings a form would start, without starting anything (null if the form refuses them)
function grabSettings(formId) {
  let got = null;
  pendingGrab = (x) => { got = x; };
  $('#' + formId).requestSubmit();
  pendingGrab = null;
  return got;
}
const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
const dt = (t) => t ? new Date(t * 1000).toLocaleString([], {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '–';
const toLocalInput = (t) => { const d = new Date(t * 1000 - new Date().getTimezoneOffset() * 60000); return d.toISOString().slice(0, 16); };
function whenText(w) {
  if (w.type === 'once') return `Once, ${dt(w.at)}`;
  if (w.type === 'daily') return `Every day at ${w.time}`;
  if (w.type === 'weekly') return `${w.days.map((d) => DAYS[d]).join(', ')} at ${w.time}`;
  return w.every_hours < 1 ? `Every ${Math.round(w.every_hours * 60)} min` : `Every ${w.every_hours} h`;
}
let schedJob = null;
function syncWhen() {
  const v = segValue('swhen');
  ['once', 'daily', 'weekly', 'interval'].forEach((k) => $$('#dlgSched .w-' + k).forEach((e) => { e.hidden = !e.className.split(' ').includes('w-' + v); }));
  $$('#dlgSched .w-daily.w-weekly').forEach((e) => { e.hidden = !['daily', 'weekly'].includes(v); });
}
$('[data-name="swhen"]').addEventListener('click', () => setTimeout(syncWhen));
function openSched(job, existing) {
  schedJob = {...job, id: existing ? existing.id : undefined};
  $('#schedTitle').textContent = existing ? 'Edit schedule' : 'Schedule this test';
  $('#schedWhat').innerHTML = `<b>${esc(KIND_NAME[job.kind] || job.kind)}</b> with the settings ${existing ? 'saved in this schedule' : 'on the page right now'}` +
    `${job.device ? ` · device <b>${esc(job.device)}</b>${job.version ? ` (${esc(job.version)})` : ''}` : ' · <span class="warntxt">no device name: "worse than last time" needs one</span>'}.`;
  const w = existing ? existing.when : {type: 'daily', time: '02:00'};
  $('#sName').value = existing ? existing.name : `${KIND_NAME[job.kind] || job.kind}${job.device ? ' – ' + job.device : ''}`;
  $$('[data-name="swhen"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === w.type));
  $('#sTime').value = w.time || '02:00';
  $('#sAt').value = toLocalInput(w.at || Date.now() / 1000 + 3600);
  $('#sEvery').value = w.every_hours || 6;
  $('#sStart').value = toLocalInput(w.start || Date.now() / 1000 + 300);
  $$('#dlgSched .days input').forEach((c) => { c.checked = w.days ? w.days.includes(+c.value) : +c.value < 5; });
  $('#sAlert').value = existing ? existing.alert : 'fail';
  $('#schedMsg').textContent = ''; $('#sNext').textContent = '';
  syncWhen(); $('#dlgSched').showModal();
}
$('#schedForm').addEventListener('submit', async (e) => {
  if (e.submitter && e.submitter.value === 'cancel') return;
  e.preventDefault();
  const v = segValue('swhen'), ep = (x) => new Date(x).getTime() / 1000;
  const when = v === 'once' ? {type: v, at: ep($('#sAt').value)} : v === 'interval' ? {type: v, every_hours: +$('#sEvery').value, start: ep($('#sStart').value)}
    : v === 'daily' ? {type: v, time: $('#sTime').value} : {type: v, time: $('#sTime').value, days: $$('#dlgSched .days input:checked').map((c) => +c.value)};
  try {
    const r = await api('/api/schedules', {id: schedJob.id, name: $('#sName').value.trim(), kind: schedJob.kind, params: schedJob.params,
      device: schedJob.device, version: schedJob.version, when, alert: $('#sAlert').value});
    $('#dlgSched').close();
    if ($('#dlgAuto').open) loadAuto(); else alert(`Saved. Next run: ${dt(r.next)}.\n\nSee and change your schedules under 🕑 Automation at the top.`);
  } catch (x) { $('#schedMsg').textContent = x.message; }
});
let AUTO = {schedules: []};
async function loadAuto() {
  try { AUTO = await api('/api/schedules'); } catch (x) { $('#autoMsg').textContent = x.message; return; }
  $('#aClock').textContent = new Date(AUTO.now * 1000).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'}) + (AUTO.tz ? ` (${AUTO.tz})` : '');
  const offDiff = AUTO.utc_offset_min + new Date().getTimezoneOffset();
  if (offDiff) $('#aClock').textContent += ` · ${offDiff > 0 ? 'ahead of' : 'behind'} your clock by ${Math.abs(offDiff / 60)} h`;
  const sl = AUTO.schedules;
  $('#schedList').innerHTML = !sl.length ? '<p class="empty">No scheduled tests yet.</p>' : `<table class="res"><thead><tr><th>Name</th><th>When</th><th>Next run</th><th>Last runs</th><th></th></tr></thead><tbody>
    ${sl.map((x) => `<tr class="${x.enabled ? '' : 'off'}"><td><b>${esc(x.name)}</b><small>${esc(KIND_NAME[x.kind] || x.kind)}${x.device ? ' · ' + esc(x.device) : ''}</small></td>
      <td>${esc(whenText(x.when))}<small>alerts: ${{fail: 'on failure', always: 'every run', never: 'off'}[x.alert]}</small></td>
      <td>${x.enabled ? dt(x.next) + (x.waiting_since ? '<small class="warntxt">waiting for the running test</small>' : '') : '<span class="muted">paused</span>'}</td>
      <td>${(x.runs || []).slice(-3).reverse().map((r) => r.skipped ? `<small class="warntxt">${dt(r.due)}: skipped, ${esc(r.skipped)}</small>`
        : `<small>${dt(r.started)} <a class="badge ${r.status || 'running'}" href="/report?id=${encodeURIComponent(r.id)}" target="_blank">${STATUS_TEXT[r.status] || 'running'}</a></small>`).join('') || '<span class="muted">not yet</span>'}</td>
      <td class="act"><button type="button" class="linkbtn" data-run="${x.id}">Run now</button><button type="button" class="linkbtn" data-tog="${x.id}">${x.enabled ? 'Pause' : 'Resume'}</button>
        <button type="button" class="linkbtn" data-edit="${x.id}">Edit</button><button type="button" class="linkbtn del" data-sdel="${x.id}">Delete</button></td></tr>`).join('')}</tbody></table>`;
  try {
    const tk = (await api('/api/tokens')).tokens;
    $('#tokList').innerHTML = !tk.length ? '<p class="empty">No API tokens yet. Create one to let a script use the tester.</p>' : `<table class="res"><thead><tr><th>Token</th><th>Created</th><th>Last used</th><th></th></tr></thead><tbody>
      ${tk.map((t) => `<tr><td><b>${esc(t.name)}</b> ${t.scope === 'read' ? '<span class="badge skipped">read-only</span>' : ''}<small><code>${esc(t.prefix)}…</code></small></td><td>${dt(t.created)}</td><td>${t.last_used ? dt(t.last_used) : '<span class="muted">never</span>'}</td>
        <td class="act"><button type="button" class="linkbtn del" data-tdel="${t.id}">Delete</button></td></tr>`).join('')}</tbody></table>`;
  } catch (x) { $('#tokList').textContent = x.message; }
  apiHelp();
}
function apiHelp(tok) {
  const o = location.origin, T = tok || '$TOKEN', H = `-H "Authorization: Bearer ${T}" -H "Content-Type: application/json"`;
  $('#apiHelp').innerHTML = `<p>Every call needs the token in the <code>Authorization</code> header. ${tok ? '' : 'Put your token in <code>$TOKEN</code>, or create one above to see the examples with it filled in.'}</p>
    <p><b>Run the quick health check and wait for the result</b> (for a CI step; fails the step if the test failed):</p>
    <pre>curl -s -X POST ${H} \\
  -d '{"kind":"suite","params":{"suite":"quick"},"device":"FW-01","version":"7.4.2","wait":true}' \\
  ${o}/api/run | tee result.json | jq -e '.ok'</pre>
    <p><b>Run a saved test again with exactly the same settings</b> (the id is in the report's address):</p>
    <pre>curl -s -X POST ${H} -d '{"from_result":"20261210-140500","wait":true}' ${o}/api/run</pre>
    <p><b>Start without waiting</b>, then follow it:</p>
    <pre>curl -s -X POST ${H} -d '{"kind":"stl","params":{"frame_size":64,"rate_value":50,"duration":60}}' ${o}/api/run
curl -s -H "Authorization: Bearer ${T}" ${o}/api/status
curl -s -H "Authorization: Bearer ${T}" ${o}/api/results/&lt;id&gt;
curl -s -X POST ${H} -d '{}' ${o}/api/stop</pre>
    <p><b>Nightly backup to another machine</b> (for example from cron; <code>?results=0</code> for settings only):</p>
    <pre>curl -s -f -H "Authorization: Bearer ${T}" -o trex-backup-$(date +%F).tar.gz ${o}/api/backup</pre>
    <p>The answer of <code>"wait":true</code> has <code>ok</code>, <code>status</code> (pass, fail, warn, info, error, stopped), <code>headline</code>, the key numbers in <code>metrics</code>,
      <code>worse_than_last_time</code>, <code>targets</code>, <code>meets_targets</code> and <code>report_url</code> (<code>ok</code> is false if the test failed or missed a target). Test types: <code>stl</code>, <code>qos</code>, <code>failover</code>, <code>replay</code>, <code>y1564</code>, <code>sweep</code>, <code>burst</code>, <code>rfc2544</code>, <code>astf</code>, <code>cpsmax</code>, <code>concmax</code>, <code>rfc9411</code>, <code>nat64</code>, <code>overlay</code>, <code>emu</code>, <code>soak</code>, <code>suite</code> (quick, switch, firewall).
      The easiest way to get the right <code>params</code>: run the test once on the page, then use <code>from_result</code>. Tokens cannot change the password or manage tokens.</p>`;
}
$('#btnAuto').onclick = () => { $('#autoMsg').textContent = ''; $('#tokNew').hidden = true; loadAuto(); $('#dlgAuto').showModal(); };
$('#btnTok').onclick = async () => {
  try {
    const r = await api('/api/tokens', {name: $('#tokName').value.trim(), scope: $('#tokScope').value});
    $('#tokName').value = '';
    $('#tokNew').hidden = false;
    $('#tokNew').innerHTML = `<div class="regress better"><b>Token "${esc(r.name)}" created.</b> Copy it now: it is shown only this once.<pre>${esc(r.token)}</pre></div>`;
    await loadAuto(); apiHelp(r.token);
  } catch (x) { $('#autoMsg').textContent = x.message; }
};
$('#dlgAuto').addEventListener('click', async (e) => {
  const d = e.target.dataset || {};
  try {
    if (d.run) { await api(`/api/schedules/${d.run}/run`, {}); poll(); }
    else if (d.tog) { const x = AUTO.schedules.find((y) => y.id === d.tog); await api(`/api/schedules/${d.tog}/enable`, {on: !x.enabled}); }
    else if (d.edit) { const x = AUTO.schedules.find((y) => y.id === d.edit); openSched({kind: x.kind, params: x.params, device: x.device, version: x.version}, x); return; }
    else if (d.sdel) { if (!confirm('Delete this schedule? Its past results stay saved.')) return; await api(`/api/schedules/${d.sdel}/delete`, {}); }
    else if (d.tdel) { if (!confirm('Delete this token? Scripts that use it stop working.')) return; await api(`/api/tokens/${d.tdel}/delete`, {}); }
    else return;
    $('#autoMsg').textContent = ''; loadAuto();
  } catch (x) { $('#autoMsg').textContent = x.message; }
});

// ------------------------------------------------------------------ chart unit: Gbit/s or packets/s
let UNIT = localStorage.getItem('unit') === 'pkts' ? 'pkts' : 'bits';
const rk = (k) => UNIT === 'pkts' ? k + 'p' : k;                 // sample key: 'tx' -> 'txp' (packets/s)
const pktUnit = (mx) => mx >= 1e6 ? [1e6, 'Mpps'] : mx >= 1e3 ? [1e3, 'kpps'] : [1, 'pps'];
function rateAxis(series) {                                       // scale raw bit/s or packet/s points, return the axis label
  const [d, l] = UNIT === 'bits' ? [1e9, 'Gbit/s'] : pktUnit(Math.max(0, ...series.flatMap((x) => x.pts.map((q) => q[1]))));
  series.forEach((x) => { x.pts = x.pts.map(([t, y]) => [t, y / d]); });
  return l;
}
function rateTile(el, bps, pps, show = true) {                    // tile value + its unit line
  const em = el.nextElementSibling;
  if (UNIT === 'bits') { el.textContent = show ? gbps(bps) : '–'; em.textContent = em.textContent.replace(/^[^,]*/, 'Gbit/s'); return; }
  const [d, l] = pktUnit(pps || 0);
  el.textContent = show ? ((pps || 0) / d).toFixed(d === 1 ? 0 : 2) : '–';
  em.textContent = em.textContent.replace(/^[^,]*/, show ? l : 'packets/s');
}
function syncUnit() { $$('.unitsw button').forEach((b) => b.classList.toggle('on', b.dataset.v === UNIT)); }
$$('.unitsw').forEach((g) => g.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  UNIT = b.dataset.v; localStorage.setItem('unit', UNIT); syncUnit(); if (S) render();
}));
syncUnit();

// ------------------------------------------------------------------ GTP-U tunnels for the traffic blast and the long test
// One block, built here for every <div class="gtpbox" data-px="..."> (before the button groups below are wired).
// data-kind="conn": realistic traffic (TCP / UDP connections), one tunnel per subscriber, made by TRex's tunnel mode.
const gtpConn = (px) => $(`.gtpbox[data-px="${px}"]`).dataset.kind === 'conn';
function gtpBoxHtml(px, conn) {
  if (conn) return `<div class="field">
    <label style="font-weight:400"><input type="checkbox" id="${px}On"> Inside GTP-U tunnels <span class="muted">(mobile subscribers, N3 / S1-U)</span></label>
    <div id="${px}In" hidden>
      <div class="seg" data-name="${px}setup" style="margin-top:6px"><button type="button" data-v="transport" class="on">Tunnels through the device</button><button type="button" data-v="upf">The device is the UPF</button></div>
      <div class="row" style="margin-top:6px"><input type="number" id="${px}Tunnels" value="1000" min="1" max="1000000" style="width:120px"><span class="unit">subscribers, first UE address</span>
        <input type="text" id="${px}Ue" value="10.45.0.1" style="width:130px"></div>
      <div class="row" style="margin-top:6px"><span class="unit">First uplink TEID</span><input type="text" id="${px}Teid" value="1" style="width:110px">
        <span class="unit">inner TCP MSS</span><input type="number" id="${px}Mss" value="1400" min="536" max="1460" style="width:90px"><span class="unit">B</span></div>
      <div class="row ${px}-upf" style="margin-top:6px" hidden><span class="unit">The UPF's N3 address</span><input type="text" id="${px}Upf" placeholder="e.g. 10.100.0.1" style="width:150px"></div>
      <p class="help" id="${px}Help"></p>
    </div>
  </div>`;
  return `<div class="field">
    <label style="font-weight:400"><input type="checkbox" id="${px}On"> Inside GTP-U tunnels <span class="muted">(mobile user plane, N3 / S1-U)</span></label>
    <div id="${px}In" hidden>
      <div class="seg" data-name="${px}setup" style="margin-top:6px"><button type="button" data-v="transport" class="on">Tunnels through the device</button><button type="button" data-v="upf">The device is the UPF</button></div>
      <div class="row" style="margin-top:6px"><input type="number" id="${px}Tunnels" value="1000" min="1" max="16000000" style="width:120px"><span class="unit">tunnels, first UE address</span>
        <input type="text" id="${px}Ue" value="10.45.0.1" style="width:130px"></div>
      <div class="row" style="margin-top:6px"><span class="unit">First uplink TEID</span><input type="text" id="${px}Teid" value="1" style="width:110px">
        <span class="unit ${px}-tr">downlink</span><input type="text" class="${px}-tr" id="${px}DlTeid" value="0x80000001" style="width:120px"></div>
      <div class="row ${px}-upf" style="margin-top:6px" hidden><span class="unit">The UPF's N3 address</span><input type="text" id="${px}Upf" placeholder="e.g. 10.100.0.1" style="width:150px"></div>
      <div class="row" style="margin-top:6px"><span class="unit">Server</span><input type="text" id="${px}Server" placeholder="port 1's address" style="width:150px">
        <label style="font-weight:400;margin-left:8px"><input type="checkbox" id="${px}Spread"> vary the outer UDP source port</label></div>
      <p class="help" id="${px}Help"></p>
    </div>
  </div>`;
}
function gtpBoxParams(px) {
  if (!$('#' + px + 'On').checked) return undefined;
  if (gtpConn(px)) {
    const g = {setup: segValue(px + 'setup'), tunnels: +$('#' + px + 'Tunnels').value, ue: $('#' + px + 'Ue').value.trim(), teid: $('#' + px + 'Teid').value.trim(), mss: +$('#' + px + 'Mss').value};
    if (g.setup === 'upf') g.upf = $('#' + px + 'Upf').value.trim();
    return g;
  }
  const setup = segValue(px + 'setup'), g = {setup, tunnels: +$('#' + px + 'Tunnels').value, ue: $('#' + px + 'Ue').value.trim(), teid: $('#' + px + 'Teid').value.trim(),
    server: $('#' + px + 'Server').value.trim(), spread: $('#' + px + 'Spread').checked};
  if (setup === 'upf') g.upf = $('#' + px + 'Upf').value.trim();
  else g.dl_teid = $('#' + px + 'DlTeid').value.trim();
  return g;
}
function syncGtpBox(px) {
  const on = $('#' + px + 'On').checked, upf = segValue(px + 'setup') === 'upf';
  $('#' + px + 'In').hidden = !on;
  $$(`.${px}-upf`).forEach((e) => { e.hidden = !upf; });
  $$(`.${px}-tr`).forEach((e) => { e.hidden = upf; });
  if (gtpConn(px)) {
    $('#' + px + 'Help').innerHTML = (upf
      ? 'Every subscriber (UE address) opens its connections through its own uplink tunnel to the UPF\'s N3 address; the UPF sends them on to the servers on port 1 as plain packets (N6) and puts the answers into the subscriber\'s downlink tunnel (any downlink TEID is accepted). '
        + 'The UPF needs a session for every subscriber beforehand (the tester speaks no PFCP). '
      : 'TRex is both tunnel ends: the device on the path only sees GTP-U between the two ports, one tunnel per subscriber (UE address). ')
      + 'Subscriber <i>n</i> has the first UE address + <i>n</i> and the first TEID + <i>n</i>; the UE addresses replace the client addresses.' + (upf ? ' Set both ports to <i>Router (L3)</i>.' : '') + ' '
      + '<b>Before you start:</b> the device needs a static ARP entry for ' + (upf ? 'port 0\'s address' : 'both ports\' addresses') + ' (address and MAC: see <i>Change port settings</i>; the report lists them too): inside GTP-U TRex cannot answer ARP, so without them the device stops sending to the tester after its ARP entry runs out (with Linux after some 10 to 30 seconds). '
      + 'The MSS keeps the TCP packets small enough for the 36 B of tunnel headers (1400: at most 1476 B on a 1500 B link). '
      + 'TRex runs these tests in software mode: a few Gbit/s and some 10,000s of new connections per second at most. IPv4 only.';
    return;
  }
  $('#' + px + 'Help').innerHTML = upf
    ? 'Uplink: tunnels from port 0 to the UPF\'s N3 address; the UPF sends the inner packets out on N6 to port 1. Downlink: plain packets from port 1 to the UE addresses, which the UPF puts into tunnels to port 0. '
      + 'The UPF needs a session for every tunnel beforehand (the tester speaks no PFCP). Set both ports to <i>Router (L3)</i>. Delay is not measured: the UPF adds and removes the header TRex times.'
    : 'Every packet travels in a tunnel, as between a gNB / eNB and the core: port 0 is the radio side. Tunnel <i>n</i> has the first TEID + <i>n</i> and the first UE address + <i>n</i>, so the traffic spreads evenly over the tunnels (the number of flows is not used). Delay is measured.';
  $('#' + px + 'Help').innerHTML += ' The tunnel adds 36 B (outer IPv4, UDP, GTP-U): the packet size is the size on the tunnel side, at least 82 B; in mixes the smallest packets become 82 B. IPv4 only.';
}
$$('.gtpbox').forEach((el) => {
  const px = el.dataset.px;
  el.innerHTML = gtpBoxHtml(px, el.dataset.kind === 'conn');
  $('#' + px + 'On').addEventListener('change', () => { syncGtpBox(px); if (typeof updateRateHelp === 'function') updateRateHelp(); if (typeof S !== 'undefined' && S) render(); });
  $(`[data-name="${px}setup"]`).addEventListener('click', () => setTimeout(() => syncGtpBox(px)));
  syncGtpBox(px);
});

// ------------------------------------------------------------------ segmented controls
function segValue(name) { const b = $(`[data-name="${name}"] .on`); return b ? b.dataset.v : null; }
$$('.seg, .cards').forEach((g) => g.addEventListener('click', (e) => {
  const b = e.target.closest('button'); if (!b) return;
  $$('button', g).forEach((x) => x.classList.toggle('on', x === b));
  if (g.dataset.name === 'method') syncMethod();
  if (['method', 'sdirection'].includes(g.dataset.name)) updateEstimate();
  if (['suite', 'udirection'].includes(g.dataset.name)) updateSuitePlan();
  if (g.dataset.name === 'astfmode') syncAstfMode();
  if (['profile', 'astfunit'].includes(g.dataset.name)) syncTraffic();
  if (['sweepmode', 'macwhat'].includes(g.dataset.name)) syncSweepMode();
  if (g.dataset.name === 'stlmode') syncStlMode();
  if (g.dataset.name === 'soaktraffic') syncSoak();
  if (g.dataset.name === 'frame_size') { $('#customRow').hidden = b.dataset.v !== 'custom'; $('#mixBox').hidden = b.dataset.v !== 'mix'; }
  updateRateHelp();
}));
$$('#stlForm .chips button[data-d]').forEach((b) => b.onclick = () => { $('#duration').value = b.dataset.d; });
$$('#astfForm .chips button[data-d]').forEach((b) => b.onclick = () => { $('#aDuration').value = b.dataset.d; });
$$('#astfForm .chips button[data-c]').forEach((b) => b.onclick = () => { $('#cps').value = b.dataset.c; syncTraffic(); });
$$('#astfForm .chips button[data-g]').forEach((b) => b.onclick = () => { $('#aGbps').value = b.dataset.g; syncTraffic(); });

// ------------------------------------------------------------------ realistic traffic: mixes, custom mix, speed
const APP_DEFAULT = {web: 50, https: 30, dns: 20};
function buildApps() {                         // once, from the list the server sends
  const apps = (S && S.traffic || {}).apps;
  if (!apps || $('#appGrid').children.length) return;
  $('#appGrid').innerHTML = Object.entries(apps).map(([k, a]) => `<label class="appshare" title="${esc(a.what)}"><span><b>${esc(a.name)}</b><small>${esc(a.what)}</small></span>
    <input type="number" id="app_${k}" data-app="${k}" min="0" max="100" step="any" value="${APP_DEFAULT[k] || 0}"><i>%</i></label>`).join('');
  $$('#appGrid input').forEach((i) => i.addEventListener('input', syncTraffic));
}
function appShares() {
  const o = {};
  $$('#appGrid input').forEach((i) => { const v = +i.value || 0; if (v > 0) o[i.dataset.app] = v; });
  return o;
}
function trafficParams() {
  const prof = segValue('profile'), unit = segValue('astfunit') || 'cps';
  const o = {profile: prof, rate_unit: unit, success_pct: +$('#aOk').value};
  if (unit === 'gbps') o.gbps = +$('#aGbps').value; else o.cps = +$('#cps').value;
  if (prof === 'custom') o.apps = appShares();
  return o;
}
function mixInfo() {                           // {bpc: bytes per connection, shares: {app: %}, long}
  const T = (S && S.traffic) || {}, prof = segValue('profile');
  if (prof === 'custom') {
    const sh = appShares(), tot = Object.values(sh).reduce((a, b) => a + b, 0);
    const bpc = tot ? Object.entries(sh).reduce((a, [k, v]) => a + v / tot * ((T.apps || {})[k] || {}).bytes_per_conn, 0) : 0;
    return {bpc, shares: sh, total: tot};
  }
  const m = (T.mixes || {})[prof] || {};
  return {bpc: m.bytes_per_conn || 0, shares: m.apps || {}, total: 100};
}
const LONG_APPS = ['voice', 'video', 'citrix', 'oracle', 'streaming'];
function syncTraffic() {
  buildApps();
  const prof = segValue('profile'), unit = segValue('astfunit') || 'cps', T = (S && S.traffic) || {};
  $('#appBox').hidden = prof !== 'custom';
  $$('#astfForm .u-cps').forEach((e) => { e.hidden = unit !== 'cps'; });
  $$('#astfForm .u-gbps').forEach((e) => { e.hidden = unit !== 'gbps'; });
  const mi = mixInfo(), kb = mi.bpc / 1000;
  if (prof === 'custom') {
    const off = Math.abs(mi.total - 100) > 0.5;
    $('#appTotal').innerHTML = `Total: <b class="${off ? 'bad' : 'good'}">${num(mi.total, 1)} %</b>${off ? ' – make it 100 %' : ''}`;
  }
  const names = Object.entries(mi.shares).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${esc(((T.apps || {})[k] || {}).name || k)} ${num(v, v < 1 ? 1 : 0)} %`);
  const long = Object.keys(mi.shares).some((k) => LONG_APPS.includes(k));
  $('#mixHelp').innerHTML = (prof !== 'custom' && names.length > 1 ? `Share of new connections: ${names.join(', ')}. ` : '') +
    (long ? 'Calls and long sessions last up to a minute each, so the speed builds up during the first minute: run for at least 2 minutes. ' : '') +
    'Every application is counted on its own in the result.';
  let est = '';
  if (mi.bpc) {
    if (unit === 'gbps') {
      const cps = (+$('#aGbps').value || 0) * 1e9 / 8 / mi.bpc;
      est = `That is about <b>${int(cps)} new connections per second</b> with this mix (${num(kb, 1)} kB per connection on average, both ways).`;
    } else {
      const gb = (+$('#cps').value || 0) * mi.bpc * 8 / 1e9;
      est = `About <b>${num(gb, gb < 1 ? 3 : 2)} Gbit/s</b> with this mix (${num(kb, 1)} kB per connection on average, both ways). Higher rates stress the device's connection table and rules.`;
    }
  }
  $('#astfEst').innerHTML = est;
}
['#cps', '#aGbps'].forEach((q) => $(q).addEventListener('input', syncTraffic));

// ------------------------------------------------------------------ tabs
function setTab(t) {
  tab = t;
  $$('.tabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === t)));
  if (!PANELS.includes(t)) t = tab = 'stl';
  PANELS.forEach((k) => { $('#panel-' + k).hidden = t !== k; });
  localStorage.setItem('tab', t);
  if (t === 'results') loadResults();
  if (t === 'suite') updateSuitePlan();
  render();
}
$$('.tabs button').forEach((b) => b.onclick = () => setTab(b.dataset.tab));

// ------------------------------------------------------------------ rate help text
function frameMix() {
  const v = segValue('frame_size');
  if (v === 'mix') { const m = mixRows().filter(([s, w]) => s >= MIN_FRAME && w > 0); return m.length ? m : [[64, 1]]; }
  if (v === 'custom') return [[+$('#customSize').value || 64, 1]];
  return [[+v, 1]];
}
function lineGbps() {
  const sp = S && S.ports.map((p) => p.speed).filter(Boolean);
  return sp && sp.length ? Math.min(...sp) : (S && S.line_gbps) || 10;
}
function updateRateHelp() {
  const mix = frameMix(), w = mix.reduce((a, [, x]) => a + x, 0);
  const l1 = mix.reduce((a, [s, x]) => a + (s + 20) * x, 0) / w, l2 = mix.reduce((a, [s, x]) => a + s * x, 0) / w;
  const unit = $('#rateUnit').value, v = +$('#rateValue').value || 0, line = lineGbps();
  let pps;
  if (unit === 'percent') pps = v / 100 * line * 1e9 / (8 * l1);
  else if (unit === 'gbps') pps = v * 1e9 / (8 * l2);
  else pps = v * 1e6;
  const g = pps * 8 * l2 / 1e9, pc = pps * 8 * l1 / (line * 1e9) * 100;
  const max = line * 1e9 / (8 * l1);
  let t = `= <b>${g.toFixed(2)} Gbit/s</b> = <b>${(pps / 1e6).toFixed(2)} million packets/s</b> = ${pc.toFixed(1)} % of the ${line}G line.`;
  t += ` At this packet size a ${line}G port can send at most ${(max / 1e6).toFixed(2)} million packets/s.`;
  if (pc > 100.01) t = `<span style="color:var(--bad)">Too fast: that is ${pc.toFixed(0)} % of the line. ${t}</span>`;
  $('#rateHelp').innerHTML = t;
}
['#rateValue', '#rateUnit', '#customSize'].forEach((s) => $(s).addEventListener('input', updateRateHelp));

// ------------------------------------------------------------------ packet mix (IMIX) editor
function mixRows() {
  return $$('#mixRows tr').map((tr) => [+$('.sz', tr).value || 0, +$('.wt', tr).value || 0]);
}
function setMixRows(rows) {
  $('#mixRows').innerHTML = rows.map(([s, w]) => `<tr>
      <td><div class="pctcell"><input class="sz" type="number" min="${MIN_FRAME}" max="${MAX_FRAME}" value="${s}" aria-label="Packet size in bytes"> B</div></td>
      <td><div class="pctcell"><input class="wt" type="number" min="0" max="100" step="any" value="${w}" aria-label="Share of packets in percent"> %</div></td>
      <td class="bytes"></td>
      <td><button type="button" class="del" title="Remove this size" aria-label="Remove this size">×</button></td></tr>`).join('');
  updateMix();
}
function updateMix() {
  const rows = mixRows(), tot = rows.reduce((a, [, w]) => a + Math.max(0, w), 0);
  const bytes = rows.reduce((a, [s, w]) => a + s * Math.max(0, w), 0);
  $$('#mixRows tr').forEach((tr, i) => {
    const [s, w] = rows[i];
    $('.bytes', tr).textContent = bytes ? (100 * s * Math.max(0, w) / bytes).toFixed(1) + ' %' : '–';
    $('.sz', tr).style.borderColor = s < MIN_FRAME || s > MAX_FRAME ? 'var(--bad)' : '';
  });
  $('#mixAdd').disabled = rows.length >= MAX_MIX_ROWS;
  $$('#mixRows .del').forEach((b) => b.disabled = rows.length <= 1);
  let t = tot ? `Average packet: <b>${Math.round(bytes / tot)} B</b>` : '<span style="color:var(--bad)">Give at least one size a share above 0 %</span>';
  if (tot && Math.abs(tot - 100) > 0.05) t += ` · shares add up to ${+tot.toFixed(2)} %, so they are scaled to 100 %`;
  if (rows.some(([s]) => s < MIN_FRAME || s > MAX_FRAME)) t += ` · <span style="color:var(--bad)">sizes must be ${MIN_FRAME}–${MAX_FRAME} B</span>`;
  $('#mixSummary').innerHTML = t;
  updateRateHelp();
}
const MIX_HELP = {
  imix: 'The classic "simple IMIX" used by most test tools: 7 small, 4 medium and 1 large packet in every 12.',
  jumbo: 'An example mix for data-center networks that use jumbo frames. Change the shares to match your network.',
  small: 'An example mix of mostly small packets, like voice, gaming and TCP acknowledgements. Hard work for routers and firewalls.',
  custom: 'Your own mix. Enter up to 10 sizes and the share of packets for each.',
};
function syncMixHelp() { $('#mixPresetHelp').textContent = MIX_HELP[$('#mixPreset').value] || ''; }
$('#mixPreset').onchange = () => { const p = MIX_PRESETS[$('#mixPreset').value]; if (p) setMixRows(p); syncMixHelp(); };
$('#mixRows').addEventListener('input', () => { $('#mixPreset').value = 'custom'; syncMixHelp(); updateMix(); });
$('#mixRows').addEventListener('click', (e) => {
  const b = e.target.closest('.del'); if (!b || b.disabled) return;
  b.closest('tr').remove(); $('#mixPreset').value = 'custom'; syncMixHelp(); updateMix();
});
$('#mixAdd').onclick = () => { const r = mixRows(); r.push([1024, 0]); $('#mixPreset').value = 'custom'; syncMixHelp(); setMixRows(r); };
setMixRows(MIX_PRESETS.imix); syncMixHelp();

// ------------------------------------------------------------------ ports
function portBox(p) {
  const {cfg, info, warning} = S.ports[p];
  const up = info && info.link;
  const rows = [];
  rows.push(['Link', up ? `Connected, ${info.speed} Gbit/s` : 'No link – check the cable']);
  if (info && (info.hw || info.pci)) rows.push(['Hardware', [info.pci, info.hw].filter(Boolean).join(' · ')]);
  if (cfg.mode === 'L3') {
    const res = info && info.arp && /^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i.test(info.arp);
    rows.push(['Device type', 'Router / firewall (L3)']);
    rows.push(['Port IP', cfg.ip]);
    rows.push(['Gateway', `${cfg.gw} ${res ? '<span style="color:var(--ok)">✓ answering</span>' : up ? '<span style="color:var(--warn)">not answering</span>' : ''}`]);
  } else {
    rows.push(['Device type', 'Switch / bridge (L2)']);
    rows.push(['Test IP', cfg.ip]);
    rows.push(['Sends to', cfg.dst_mac ? cfg.dst_mac : `TRex port ${p ^ 1}`]);
  }
  if (cfg.vlan) rows.push(['VLAN', cfg.vlan_outer ? `${cfg.vlan_outer} / ${cfg.vlan} (QinQ)` : String(cfg.vlan)]);
  return `<h3><span class="led ${up ? 'up' : ''}"></span>TRex port ${p}${identBtn(p)}</h3>
    <dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${k === 'Gateway' ? v : esc(v)}</dd>`).join('')}</dl>
    ${warning ? `<div class="warn">${esc(warning)}</div>` : ''}`;
}

// "Identify": blink the port's light on the server for 30 s, to find which socket to cable
function identBtn(p) {
  const left = (S.ports[p] && S.ports[p].blink) || 0;
  return `<button type="button" class="small identbtn" data-port="${p}" ${left ? 'disabled' : ''}
    title="Blink this port's light on the server for 30 seconds, to find which socket to cable">${left ? `Blinking… ${left} s` : 'Identify'}</button>`;
}
document.addEventListener('click', async (e) => {
  const b = e.target.closest('.identbtn'); if (!b || b.disabled) return;
  const p = +b.dataset.port;
  b.disabled = true; b.textContent = 'Starting…';
  try {
    const r = await api('/api/ports/identify', {port: p});
    if (S.ports[p]) S.ports[p].blink = r.seconds || 0;
    b.textContent = r.seconds ? `Blinking… ${r.seconds} s` : 'Identify';
    if (!r.seconds) b.disabled = false;
  } catch (x) { b.disabled = false; b.textContent = 'Identify'; alert(`TRex port ${p}: ${x.message}`); }
});

const DUT_SVG = '<svg viewBox="0 0 48 32" aria-hidden="true"><rect x="2" y="6" width="44" height="20" rx="3" fill="#eef2f8" stroke="#8a94a6" stroke-width="2"/><circle cx="10" cy="16" r="2.4" fill="#3aa65a"/><circle cx="17" cy="16" r="2.4" fill="#3aa65a"/><rect x="26" y="12" width="14" height="8" rx="1.5" fill="#c9d0dc"/></svg>';
function renderLinks() {
  const el = $('#links');
  el.classList.toggle('single', npairs() <= 1);
  el.innerHTML = allPairs().map((k) => `<div class="link"><h3>Link ${k + 1} · ports ${2 * k} ↔ ${2 * k + 1}</h3>
    <div class="topo"><div class="port">${portBox(2 * k)}</div><div class="wire"><span>cable</span></div>
    <div class="dut">${DUT_SVG}<b>Device under test</b><small>switch, router or firewall</small></div>
    <div class="wire"><span>cable</span></div><div class="port">${portBox(2 * k + 1)}</div></div></div>`).join('');
}

function buildPortForm() {
  $('#pfPairs').innerHTML = allPairs().map((k) => `<div class="${npairs() > 1 ? 'pfpair' : ''}">
    ${npairs() > 1 ? `<h3>Link ${k + 1}</h3>` : ''}<div class="pf-grid"><fieldset data-port="${2 * k}"></fieldset><fieldset data-port="${2 * k + 1}"></fieldset></div></div>`).join('');
  $$('#portForm fieldset').forEach((fs) => {
    const p = +fs.dataset.port, c = S.ports[p].cfg;
    fs.innerHTML = `<legend>TRex port ${p}</legend>
      <label class="radio"><input type="radio" name="mode${p}" value="L2" ${c.mode !== 'L3' ? 'checked' : ''}>
        <span><b>Switch or bridge</b> (Layer 2)<small>The device forwards by MAC address. Nothing else is needed.</small></span></label>
      <label class="radio"><input type="radio" name="mode${p}" value="L3" ${c.mode === 'L3' ? 'checked' : ''}>
        <span><b>Router or firewall</b> (Layer 3)<small>The device forwards by IP address. TRex needs an IP and a gateway.</small></span></label>
      <div class="f"><label>${c.mode === 'L3' ? 'TRex port IP address' : 'IP address used in test packets'}
        <input name="ip" value="${esc(c.ip)}" required></label>
        <p class="help l3only">An unused address on the same network as the device's interface on this cable.</p></div>
      <div class="f l3only"><label>Gateway (the device's IP on this cable)<input name="gw" value="${esc(c.gw)}"></label></div>
      <div class="f l2only"><label>Send to MAC address <span class="muted">(optional)</span>
        <input name="dst_mac" value="${esc(c.dst_mac)}" placeholder="empty = TRex port ${p ^ 1}"></label>
        <p class="help">Leave empty when the device is a normal switch.</p></div>
      <div class="f"><label>VLAN <span class="muted">(optional)</span><input name="vlan" value="${esc(c.vlan || '')}" placeholder="none" inputmode="numeric"></label>
        <p class="help">Tags every test packet (and TRex's own ARP) with this VLAN, for a trunk port on the device. Realistic-traffic tests stay untagged.</p></div>
      <div class="f"><label>Outer VLAN for QinQ <span class="muted">(optional)</span><input name="vlan_outer" value="${esc(c.vlan_outer || '')}" placeholder="none" inputmode="numeric"></label></div>
      <div class="f"><label>IPv6 address <span class="muted">(for IPv6 tests)</span><input name="ipv6" value="${esc(c.ipv6 || '')}"></label>
        <p class="help l3only">An address on the device's IPv6 network on this cable. TRex sends IPv6 to the same MAC address it found for the IPv4 gateway, so this interface needs IPv4 as well.</p></div>`;
    const sync = () => {
      const l3 = $(`input[name=mode${p}]:checked`, fs).value === 'L3';
      $$('.l3only', fs).forEach((e) => e.hidden = !l3);
      $$('.l2only', fs).forEach((e) => e.hidden = l3);
      $('.f label', fs).firstChild.textContent = l3 ? 'TRex port IP address' : 'IP address used in test packets';
    };
    $$(`input[name=mode${p}]`, fs).forEach((r) => r.onchange = sync);
    sync();
  });
}
$('#btnEditPorts').onclick = () => {
  if (!S) return;
  editingPorts = !$('#portForm').hidden ? false : true;
  if (editingPorts) buildPortForm();
  $('#portForm').hidden = !editingPorts;
  $('#portMsg').textContent = '';
};
$('#btnCancelPorts').onclick = () => { editingPorts = false; $('#portForm').hidden = true; };
$('#portForm').onsubmit = async (e) => {
  e.preventDefault();
  const ports = $$('#portForm fieldset').map((fs) => {
    const p = +fs.dataset.port;
    return {mode: $(`input[name=mode${p}]:checked`, fs).value, ip: $('[name=ip]', fs).value.trim(),
            gw: $('[name=gw]', fs).value.trim(), dst_mac: $('[name=dst_mac]', fs).value.trim(),
            vlan: $('[name=vlan]', fs).value.trim(), vlan_outer: $('[name=vlan_outer]', fs).value.trim(), ipv6: $('[name=ipv6]', fs).value.trim()};
  });
  const msg = $('#portMsg'); msg.className = 'formmsg'; msg.textContent = 'Saving…';
  try {
    const r = await api('/api/ports', {ports});
    const w = (r.warnings || []).filter(Boolean);
    msg.className = w.length ? 'formmsg' : 'formmsg ok';
    msg.textContent = w.length ? 'Saved, but: ' + w.join(' ') : 'Saved.';
    if (!w.length) setTimeout(() => { editingPorts = false; $('#portForm').hidden = true; }, 700);
    poll();
  } catch (x) { msg.textContent = x.message; }
};

// ------------------------------------------------------------------ start / stop
const pktOpts = (f) => ({ip_version: +segValue('ipv_' + f), dscp: +$('#dscp_' + f).value || 0});
$('#stlForm').onsubmit = async (e) => {
  e.preventDefault();
  if (segValue('stlmode') === 'failover') {
    await startTest('failover', {pairs: selectedPairs('stl'), direction: segValue('direction'), frame_size: +$('#foSize').value,
      pps: +$('#foPps').value, warmup: +$('#foWarm').value, duration: +$('#duration').value, flows: +$('#flows').value,
      max_outage_ms: $('#foMax').value || null, ...pktOpts('stl')}, $('#stlMsg'));
    return;
  }
  if (segValue('stlmode') === 'replay') {
    await startTest('replay', {pairs: selectedPairs('stl'), direction: segValue('direction'), file: $('#rpFile').value,
      timing: $('#rpTiming').value, speedup: +$('#rpSpeedup').value, rate_value: +$('#rpRate').value, repeat: +$('#rpRepeat').value || 1,
      max_seconds: $('#rpMax').value || null, max_loss_pct: +$('#rpLoss').value || 0, addresses: $('#rpAddr').value,
      squeeze: $('#rpSqueeze').checked, keep_vlan: $('#rpKeepVlan').checked}, $('#stlMsg'));
    return;
  }
  if (segValue('stlmode') === 'y1564') {
    await startTest('y1564', yParams(), $('#stlMsg'));
    return;
  }
  if (segValue('stlmode') === 'qos') {
    await startTest('qos', {pairs: selectedPairs('stl'), direction: segValue('direction'), classes: qosClasses.map((c) => ({...c})),
      duration: +$('#duration').value, flows: +$('#flows').value, max_loss_pct: +$('#qosLoss').value || 0,
      max_delay_us: $('#qosDelay').value || null, ip_version: pktOpts('stl').ip_version}, $('#stlMsg'));
    return;
  }
  let fs = segValue('frame_size');
  if (fs === 'custom') fs = +$('#customSize').value;
  else if (fs !== 'mix') fs = +fs;
  const params = {pairs: selectedPairs('stl'), direction: segValue('direction'), frame_size: fs, mix: fs === 'mix' ? mixRows() : undefined, rate_value: +$('#rateValue').value,
    rate_unit: $('#rateUnit').value, duration: +$('#duration').value, flows: +$('#flows').value,
    latency: $('#latency').checked, ...pktOpts('stl'), gtp: gtpBoxParams('stlGtp')};
  await startTest('stl', params, $('#stlMsg'));
};
$('#astfForm').onsubmit = async (e) => {
  e.preventDefault();
  const mode = segValue('astfmode');
  const base = {pairs: selectedPairs('astf'), client_range: $('#crange').value.trim(), server_range: $('#srange').value.trim()};
  const params = mode === 'cpsmax' ? {...base, start_cps: +$('#cpsStart').value, max_cps: +$('#cpsTop').value, trial: +$('#cpsTrial').value,
      success_pct: +$('#cpsOk').value, precision: +$('#cpsPrec').value}
    : mode === 'concmax' ? {...base, target: +$('#concTarget').value, ramp: +$('#concRamp').value, hold: +$('#concHold').value}
    : mode === 'rfc9411' ? {...base, ...sbParams()}
    : {...base, ...trafficParams(), duration: +$('#aDuration').value, gtp: gtpBoxParams('astfGtp')};
  await startTest(mode, params, $('#astfMsg'));
};
// ------------------------------------------------------------------ security device benchmark (RFC 9411)
const SB_SIZES = [1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024];
const SB_NAME = {mix: 'Application mix throughput', cps: 'Connections per second', http: 'HTTP throughput', latency: 'Delay under load', conc: 'Concurrent connections'};
function sbSizes(id) { return $('#' + id + 'V').value.split(',').map(Number).filter((x) => SB_SIZES.includes(x)); }
function drawSbChips() {
  ['sbCpsSizes', 'sbHttpSizes'].forEach((id) => {
    const on = sbSizes(id), el = $('#' + id), sig = on.join(',');
    if (el.dataset.sig === sig) return;
    el.dataset.sig = sig;
    el.innerHTML = SB_SIZES.map((kb) => `<button type="button" data-kb="${kb}" class="${on.includes(kb) ? 'on' : ''}">${kb >= 1024 ? kb / 1024 + ' MB' : kb + ' KB'}</button>`).join('');
    $$('button', el).forEach((b) => b.onclick = () => {
      const cur = new Set(sbSizes(id)), kb = +b.dataset.kb;
      if (cur.has(kb)) { if (cur.size > 1) cur.delete(kb); } else cur.add(kb);
      $('#' + id + 'V').value = [...cur].sort((a, z) => a - z).join(',');
      syncAstfMode();
    });
  });
}
function sbParams() {
  return {parts: $$('.sbPart').filter((c) => c.checked).map((c) => c.value), mix: $('#sbMix').value, cps_sizes: sbSizes('sbCpsSizes'),
    http_sizes: sbSizes('sbHttpSizes'), trans: +$('#sbTrans').value, start_cps: +$('#sbStart').value, max_cps: +$('#sbTop').value,
    trial: +$('#sbTrial').value, precision: +$('#sbPrec').value, success_pct: +$('#sbOk').value, confirm: +$('#sbConfirm').value,
    lat_load: +$('#sbLatLoad').value, lat_secs: +$('#sbLatSecs').value, lat_pps: +$('#sbLatPps').value,
    conc_target: +$('#sbConc').value, conc_ramp: +$('#sbConcRamp').value, conc_hold: +$('#sbConcHold').value};
}
function sbEstimate(p) {
  const searches = (p.parts.includes('mix') ? 1 : 0) + (p.parts.includes('cps') ? p.cps_sizes.length : 0) + (p.parts.includes('http') ? p.http_sizes.length : 0);
  const steps = 10 + Math.max(1, Math.ceil(Math.log2(100 / (p.precision || 5)))), per = steps * (p.trial + 6) + (p.confirm ? p.confirm + 4 : 0);
  let t = 20 + searches * per;
  if (p.parts.includes('latency')) t += p.lat_secs + 4 + (p.parts.includes('cps') ? 0 : per);
  if (p.parts.includes('conc')) t += p.conc_ramp + p.conc_hold + 15;
  return {searches, t};
}
function syncAstfMode() {
  const mode = segValue('astfmode');
  ['astf', 'cpsmax', 'concmax', 'rfc9411'].forEach((m) => $$('.m-' + m).forEach((e) => { e.hidden = m !== mode; }));
  drawSbChips();
  if (mode === 'rfc9411') {
    const p = sbParams(), e = sbEstimate(p);
    $('#sbEst').innerHTML = !p.parts.length ? '<span style="color:var(--bad)">Tick at least one part.</span>'
      : `${e.searches} search${e.searches === 1 ? '' : 'es'}${p.parts.includes('latency') ? ', a delay run' : ''}${p.parts.includes('conc') ? ', the concurrent connections' : ''} · <b>at most about ${secs(e.t)}</b>, usually less.`;
  }
  const st = +$('#cpsStart').value || 1, top = +$('#cpsTop').value || 1, tr = +$('#cpsTrial').value || 10, pr = +$('#cpsPrec').value || 5;
  const steps = Math.max(1, Math.ceil(Math.log2(Math.max(2, top / st)))) + 1 + Math.max(1, Math.ceil(Math.log2(100 / pr)));
  $('#cpsEst').textContent = `Takes at most about ${secs(steps * (tr + 6))} (${steps} steps). It usually finishes sooner.`;
  const n = +$('#concTarget').value || 0, ramp = +$('#concRamp').value || 1, hold = +$('#concHold').value || 0;
  $('#concHelp').textContent = `Opens ${Math.round(n / ramp).toLocaleString('en-US')} new connections per second for ${secs(ramp)}, then keeps them all open for ${secs(hold)}. Takes about ${secs(ramp + hold + 10)}. The device's idle timeout for TCP must be longer than this, or it closes connections by itself.`;
  if (S) render();
}
['#cpsStart', '#cpsTop', '#cpsTrial', '#cpsPrec', '#concTarget', '#concRamp', '#concHold'].forEach((q) => $(q).addEventListener('input', syncAstfMode));
$$('.m-rfc9411 input, .m-rfc9411 select').forEach((e) => { e.addEventListener('input', syncAstfMode); e.addEventListener('change', syncAstfMode); });
$$('#astfForm .chips button[data-n]').forEach((b) => b.onclick = () => { $('#concTarget').value = b.dataset.n; syncAstfMode(); });
let pendingSched = false, pendingQueue = false, pendingGrab = null;
async function startTest(kind, params, msg) {
  msg.textContent = ''; msg.classList.remove('ok');
  if (pendingGrab) { const f = pendingGrab; pendingGrab = null; f({kind, params}); return; }    // only the settings are wanted
  if (pendingSched) { pendingSched = false; openSched({kind, params, device: $('#devName').value.trim(), version: $('#devVersion').value.trim()}); return; }
  if (pendingQueue) {
    pendingQueue = false;
    try {
      const it = await api('/api/queue', {kind, params, device: $('#devName').value.trim(), version: $('#devVersion').value.trim()});
      const now = !(S && S.queue && S.queue.paused) && S && S.state === 'ready' && !(S.queue && (S.queue.items.length || S.queue.current));
      msg.textContent = now ? 'Added to the queue: it starts in a few seconds.' : `Added to the queue as number ${it.position} in line.`;
      msg.classList.add('ok'); poll();
    } catch (x) { msg.textContent = x.message; }
    return;
  }
  try { await api('/api/start', {kind, params, device: $('#devName').value.trim(), version: $('#devVersion').value.trim()}); samples = []; testId = null; poll(); }
  catch (x) { msg.textContent = x.message; }
}
const doStop = (pause) => api('/api/stop', pause ? {pause_queue: true} : {}).then(poll).catch((x) => alert(x.message));
$('#routeStop').onclick = $('#soakStop').onclick = $('#stlStop').onclick = $('#astfStop').onclick = $('#sweepStop').onclick = $('#suiteStop').onclick = () => {
  const q = S && S.queue, n = q && !q.paused ? q.items.length : 0;
  if (!n) return doStop(false);
  $('#stopText').textContent = `${n} more test${n === 1 ? ' is' : 's are'} waiting in the queue. The next one starts a few seconds after this test stops, unless you pause the queue.`;
  $('#dlgStop').returnValue = ''; $('#dlgStop').showModal();
};
$('#dlgStop').addEventListener('close', () => { const v = $('#dlgStop').returnValue; if (v === 'one' || v === 'pause') doStop(v === 'pause'); });

// ------------------------------------------------------------------ the queue
const QWORD = {pass: 'Passed', fail: 'Failed', error: 'Could not finish', warn: 'Remarks', stopped: 'Stopped', info: 'Finished'};
const qClock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
const dayhm = (t) => new Date(t * 1000).toDateString() === new Date().toDateString() ? qClock(t)
  : new Date(t * 1000).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'});
function renderQueue() {
  const Q = S && S.queue, card = $('#queueCard');
  const items = Q ? Q.items : [], done = Q ? Q.batch : [], cur = Q && Q.current, last = Q && Q.last;
  const active = !!(items.length || cur || done.length);
  card.hidden = !Q || (!active && !last);
  if (card.hidden) return;
  const who = (x) => x.device ? ` · ${esc(x.device)}${x.version ? ` (${esc(x.version)})` : ''}` : '';
  const doneRow = (b, i) => `<li class="done"><span class="qn">${i}</span><span class="badge ${esc(b.status)}">${QWORD[b.status] || 'Finished'}</span>
    <span class="qt">${esc(b.title)}${who(b)}<small>${esc(b.headline)}${b.worse && b.worse.length ? ' · worse than last time' : ''}${b.missed && b.missed.length ? ` · missed ${b.missed.length} target${b.missed.length > 1 ? 's' : ''}` : ''}</small></span>
    ${b.result ? `<a href="/report?id=${encodeURIComponent(b.result)}" target="_blank">Report</a>` : ''}</li>`;
  let html = '', n = 0, sub, help;
  if (!active) {
    html = last.tests.map((b) => doneRow(b, ++n)).join('');
    const bad = last.tests.filter((b) => ['fail', 'error'].includes(b.status)).length;
    sub = `The last queue finished ${dayhm(last.ended)}: ${last.tests.length} test${last.tests.length === 1 ? '' : 's'}${bad ? `, ${bad} failed` : ''}.`;
    help = 'Every result is also under <i>Saved results</i>. <button type="button" class="linkbtn qhide">Hide this list</button>';
  } else {
    html = done.map((b) => doneRow(b, ++n)).join('');
    const now = Date.now() / 1000, T = S.test, running = ['running', 'switching', 'stopping'].includes(S.state) && T;
    let t = running && T.duration ? Math.max(now + 10, T.started + T.duration + 15) : now;
    if (cur) html += `<li class="now"><span class="qn">${++n}</span><span class="badge running">Running</span><span class="qt">${esc(cur.title)}${who(cur)}<small>started ${dayhm(cur.started)}</small></span></li>`;
    else if (running) html += `<li class="now"><span class="qn"></span><span class="badge running">Running</span><span class="qt">${esc(T.title || '')}<small>not from the queue: the queue waits until it ends</small></span></li>`;
    items.forEach((it, i) => {
      html += `<li><span class="qn">${++n}</span><span class="badge waiting">Waiting</span><span class="qt">${esc(it.title)}${who(it)}<small>takes about ${secs(it.duration || 0)}</small></span>
        <span class="qwhen">${Q.paused ? 'paused' : 'starts about ' + dayhm(t)}</span>
        <span class="qact"><button type="button" data-q="${esc(it.id)}" data-a="up" title="Run earlier" ${i === 0 ? 'disabled' : ''}>↑</button><button type="button" data-q="${esc(it.id)}" data-a="down" title="Run later" ${i === items.length - 1 ? 'disabled' : ''}>↓</button><button type="button" data-q="${esc(it.id)}" data-a="del" title="Remove from the queue">✕</button></span></li>`;
      t += (it.duration || 0) + 15;
    });
    sub = `${items.length} test${items.length === 1 ? '' : 's'} waiting${done.length ? `, ${done.length} done` : ''}` +
      (Q.paused ? ' · paused' : items.length ? ` · all done about ${dayhm(t)}` : '') + '.';
    help = Q.paused ? 'Paused: a running test finishes, then nothing new starts until you press <i>Resume</i>.'
      : 'Tests run one after another; a scheduled test that is due goes first. Add more with <i>＋ Add to queue</i> on any tab. When the queue is done you get one message listing every result, if alerts are set up (<i>Long test</i> tab → <i>Alert settings</i>). The times are estimates.';
  }
  if ($('#qList').innerHTML !== html) $('#qList').innerHTML = html;
  $('#qSub').textContent = sub;
  if ($('#qHelp').innerHTML !== help) $('#qHelp').innerHTML = help;
  $('#qPause').hidden = $('#qClear').hidden = !active;
  $('.qalert').hidden = !active;
  $('#qPause').textContent = Q.paused ? '▶ Resume' : '⏸ Pause';
  $('#qClear').disabled = !items.length;
  if (document.activeElement !== $('#qAlert')) $('#qAlert').value = Q.alert;
}
const qDo = (path, body) => api(path, body || {}).then(poll).catch((x) => alert(x.message));
$('#qList').onclick = (e) => {
  const b = e.target.closest('button[data-q]'); if (!b) return;
  const id = encodeURIComponent(b.dataset.q);
  if (b.dataset.a === 'del') qDo(`/api/queue/${id}/delete`);
  else qDo(`/api/queue/${id}/move`, {by: b.dataset.a === 'up' ? -1 : 1});
};
$('#qHelp').onclick = (e) => { if (e.target.closest('.qhide')) qDo('/api/queue/dismiss'); };
$('#qPause').onclick = () => qDo('/api/queue/settings', {paused: !S.queue.paused});
$('#qClear').onclick = () => { const n = S.queue.items.length; if (confirm(`Remove the ${n} waiting test${n === 1 ? '' : 's'} from the queue? The running test goes on.`)) qDo('/api/queue/clear'); };
$('#qAlert').onchange = () => qDo('/api/queue/settings', {alert: $('#qAlert').value});

// ------------------------------------------------------------------ header actions
$('#btnLogout').onclick = () => api('/api/logout', {}).finally(() => location.reload());
$('#btnHelp').onclick = () => $('#dlgHelp').showModal();
// ------------------------------------------------------------------ access: passwords, read-only, https
function showAccess(a) {
  $('#acViewerState').textContent = a.viewer ? 'on' : 'off'; $('#acViewerState').className = 'badge ' + (a.viewer ? 'pass' : 'skipped');
  const h = a.https, c = h.cert;
  $('#acHttpsState').textContent = h.active ? (h.only ? 'on, https only' : 'on') : 'off';
  $('#acHttpsState').className = 'badge ' + (h.active ? 'pass' : 'skipped');
  $('#acOn').checked = h.enabled; $('#acOnly').checked = h.only; $('#acPort').value = h.port;
  const host = location.hostname, hurl = `https://${host}${h.port === 443 ? '' : ':' + h.port}/`;
  $('#acHttpsHelp').innerHTML = (h.active ? `The page is also at <a href="${hurl}">${esc(hurl)}</a>${h.here ? ' (you are using it now)' : ''}.`
    : 'Encrypts the page, passwords and API calls on the network.') +
    (h.error ? ` <span class="warntxt">${esc(h.error)}; the page stays on plain http.</span>` : '') +
    ' With the tester\'s own (self-signed) certificate, browsers warn the first time: check that the address is right and continue. Use your own certificate to avoid the warning.';
  $('#acCert').innerHTML = !c ? 'No certificate yet: one is created when you turn https on.' : c.error ? esc(c.error)
    : `Certificate: <b>${c.self_signed ? 'self-signed' : esc(c.issuer)}</b>, valid until ${esc(new Date(c.expires * 1000).toLocaleDateString())}, for ${esc((c.names || []).join(', ') || c.subject)}.` +
      (c.expires && c.expires * 1000 - Date.now() < 30 * 86400e3 ? ' <span class="warntxt">It expires soon.</span>' : '');
}
async function loadAccess() { showAccess(await api('/api/access')); }
const acMsg = (t) => { $('#acMsg').textContent = t; };
async function restartTo(url, text) {
  acMsg(text);
  await new Promise((ok) => setTimeout(ok, 5000));
  location.href = url;
}
$('#btnPw').onclick = () => { $('#accForm').reset(); acMsg(''); loadAccess().catch((x) => acMsg(x.message)); $('#dlgAccess').showModal(); };
$('#btnPwNew').onclick = async () => {
  try {
    await api('/api/password', {current: $('#acCur').value, new: $('#pwNew').value});
    $('#pwNew').value = ''; acMsg('✓ Full access password changed. Tell the other full access users the new one.');
  } catch (x) { acMsg(x.message); }
};
$('#btnViewer').onclick = async () => {
  try { showAccess(await api('/api/access/viewer', {current: $('#acCur').value, password: $('#acViewer').value})); $('#acViewer').value = ''; acMsg('✓ Read-only password set. Anyone signed in with the old one is signed out.'); } catch (x) { acMsg(x.message); }
};
$('#btnViewerOff').onclick = async () => {
  try { showAccess(await api('/api/access/viewer', {current: $('#acCur').value, off: true})); acMsg('✓ Read-only access is off, and read-only users are signed out.'); } catch (x) { acMsg(x.message); }
};
$('#btnHttps').onclick = async () => {
  try {
    if ($('#acOnly').checked && !confirm('Only https: plain http addresses will be sent to https, and scripts must use https (curl -k for the self-signed certificate). Continue?')) return;
    const r = await api('/api/access/https', {enabled: $('#acOn').checked, only: $('#acOnly').checked, port: +$('#acPort').value});
    showAccess(r);
    await restartTo(r.go, `Saved. The tester restarts and opens ${r.go} in a few seconds…`);
  } catch (x) { acMsg(x.message); }
};
$('#btnCertGen').onclick = async () => {
  try {
    if (!confirm('Create a new self-signed certificate? Browsers will warn once more for the new one.')) return;
    const r = await api('/api/access/cert', {generate: true}); showAccess(r);
    if (r.restarting) await restartTo(location.href, 'New certificate made. The tester restarts to use it…'); else acMsg('✓ Certificate made. Turn https on to use it.');
  } catch (x) { acMsg(x.message); }
};
$('#btnCertUp').onclick = async () => {
  try {
    const r = await api('/api/access/cert', {cert: $('#acCertPem').value, key: $('#acKeyPem').value}); showAccess(r);
    $('#acKeyPem').value = '';
    if (r.restarting) await restartTo(location.href, 'Certificate saved. The tester restarts to use it…'); else acMsg('✓ Certificate saved. Turn https on to use it.');
  } catch (x) { acMsg(x.message); }
};
// Read-only sign-in: hide every control that would change something (the server refuses them anyway).
function setReadOnly() {
  document.body.classList.add('ro');
  $('#roPill').hidden = false;
  document.querySelectorAll('#devName, #devVersion').forEach((i) => { i.readOnly = true; });
}

// ------------------------------------------------------------------ chart
// chart colours follow the light / dark theme (theme.css sets the variables; theme.js says when it changes)
const CC = {};
function themeColors() {
  const s = getComputedStyle(document.documentElement), v = (k, d) => s.getPropertyValue(k).trim() || d;
  Object.assign(CC, {text: v('--text', '#1d2433'), muted: v('--muted', '#5b6475'), faint: v('--faint', '#8a94a6'), grid: v('--grid', '#e8ebf0'),
    box: v('--chart-box', '#eef1f6'), boxLine: v('--line2', '#c9d0dc'), c0: v('--c0', '#2b5fd9'), c1: v('--c1', '#e07b00'),
    ok: v('--ok', '#1f8a46'), bad: v('--chart-bad', '#d64545'), run: v('--chart-run', '#9db5ee')});
}
themeColors();
const tc = (c) => ({'#2b5fd9': CC.c0, '#e07b00': CC.c1, '#1f8a46': CC.ok, '#d64545': CC.bad, '#9db5ee': CC.run, '#c9d0dc': CC.boxLine}[c] || c);
function drawChart(canvas, series, xmax, ylabel = 'Gbit/s') {
  const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
  const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const L = 52, R = 12, T = 12, B = 30, w = W - L - R, h = H - T - B;
  let ymax = 0;
  series.forEach((s) => s.pts.forEach(([, y]) => { if (y > ymax) ymax = y; }));
  const step = niceStep((ymax || 1) * 1.1 / 4); const top = Math.max(step * 4, step * Math.ceil(ymax * 1.05 / step));
  xmax = Math.max(xmax || 0, 10, ...series.flatMap((s) => s.pts.map(([x]) => x)));
  const X = (x) => L + x / xmax * w, Y = (y) => T + h - y / top * h;
  g.font = '12px system-ui, sans-serif'; g.fillStyle = CC.muted; g.strokeStyle = CC.grid; g.lineWidth = 1;
  g.textAlign = 'right'; g.textBaseline = 'middle';
  for (let v = 0; v <= top + 1e-9; v += step) {
    g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(L + w, Y(v)); g.stroke();
    g.fillText(fmtAxis(v), L - 8, Y(v));
  }
  g.save(); g.translate(13, T + h / 2); g.rotate(-Math.PI / 2); g.textAlign = 'center'; g.fillText(ylabel, 0, 0); g.restore();
  g.textAlign = 'center'; g.textBaseline = 'top';
  const xs = niceStep(xmax / 6);
  for (let v = 0; v <= xmax + 1e-9; v += xs) g.fillText(v >= 120 && xs % 60 === 0 ? `${v / 60} min` : `${v} s`, X(v), T + h + 8);
  series.forEach((s) => {
    if (!s.pts.length) return;
    g.strokeStyle = tc(s.color); g.lineWidth = s.ghost ? 5 : s.dash ? 2 : 2.4; g.setLineDash(s.dash ? [6, 4] : []);
    g.globalAlpha = s.ghost ? 0.22 : 1; g.lineJoin = 'round';
    g.beginPath(); s.pts.forEach(([x, y], i) => i ? g.lineTo(X(x), Y(y)) : g.moveTo(X(x), Y(y))); g.stroke();
  });
  g.setLineDash([]); g.globalAlpha = 1;
  if (!series.some((s) => s.pts.length && !s.ghost)) {
    g.fillStyle = CC.faint; g.textAlign = 'center'; g.textBaseline = 'middle'; g.font = '14px system-ui, sans-serif';
    g.fillText('The graph fills in when a test is running', L + w / 2, T + h / 2);
  }
}
// ------------------------------------------------------------------ last run of the same test, faded behind the live lines
let GHOST = {id: null, samples: null};
let ghostOn = localStorage.getItem('ghost') !== 'off';
function ghostSamples(T) {                        // the saved samples of T.ghost, loaded once; null until there
  const g = T && T.ghost;
  if (!g) return null;
  if (GHOST.id !== g.id) {
    GHOST = {id: g.id, samples: null};
    api(`/api/results/${encodeURIComponent(g.id)}`)
      .then((r) => { if (GHOST.id === g.id) { GHOST.samples = r.samples || []; if (S) render(); } })
      .catch(() => { if (GHOST.id === g.id) GHOST.samples = []; });
  }
  return GHOST.samples && GHOST.samples.length ? GHOST.samples : null;
}
// adds a faded copy of each live line (key function f) drawn from the last run, plus one legend item
function addGhost(T, ser, leg, lines) {
  const gs = ghostSamples(T);
  if (!gs) return;
  if (ghostOn) ser.unshift(...lines.map(([color, f]) => ({color, ghost: true, pts: gs.map((s) => [s.t, f(s)])})));
  const g = T.ghost;
  leg.push({color: lines[0][0], ghost: true, off: !ghostOn,
    label: `Last run, ${dt(g.started)}${g.version ? ' · ' + esc(g.version) : ''}${g.status === 'fail' ? ' (failed)' : ''}`});
}
document.addEventListener('click', (e) => {
  const it = e.target.closest('.legend [data-ghost]'); if (!it) return;
  ghostOn = !ghostOn; localStorage.setItem('ghost', ghostOn ? 'on' : 'off'); if (S) render();
});
function niceStep(x) {
  const p = Math.pow(10, Math.floor(Math.log10(x || 1))), f = x / p;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
}
const fmtAxis = (v) => v >= 10 ? v.toFixed(0) : v >= 1 ? v.toFixed(1).replace(/\.0$/, '') : v.toFixed(2).replace(/0$/, '');
function legend(el, items) {
  el.innerHTML = items.map((i) => i.ghost
    ? `<span data-ghost class="ghostkey${i.off ? ' off' : ''}" title="${i.off ? 'Click to show the last run of this same test' : 'The last run of this same test, for comparison. Click to hide it'}"><i style="background:${i.color}"></i><span style="color:var(--muted)">${i.label}${i.off ? ' (hidden)' : ''}</span></span>`
    : `<span style="color:${tc(i.color)}"><i class="${i.dash ? 'dash' : ''}" style="background:${tc(i.color)}"></i><span style="color:var(--muted)">${i.label}</span></span>`).join('');
}

// ------------------------------------------------------------------ render
function render() {
  if (!S) return;
  // engine pill
  const pill = $('#engine'), st = S.state;
  pill.className = 'pill ' + st;
  let txt = {ready: 'Ready', running: 'Test running', switching: 'Starting engine…', stopping: 'Stopping…',
    offline: 'Engine offline', error: 'Engine problem'}[st] || st;
  if (st === 'ready' && S.mode) txt += ` · ${MODE_NAME[S.mode]} mode`;
  $('span', pill).textContent = txt;
  pill.title = S.message;

  // things that depend on this server
  const lg = lineGbps();
  $('#rateUnit option[value=percent]').textContent = `% of the ${lg}G line`;
  if (S.host) { $('#hostName').textContent = S.host; document.title = `TRex Traffic Tester – ${S.host}`; }

  // ports
  if (S.ports[0] && S.ports[0].cfg) renderLinks();
  renderPairChips();
  renderAstfHelp();
  if (!HW) { HW = {}; loadHardware(); } else renderHardware();
  $('#btnEditPorts').disabled = st !== 'ready';

  // mode note
  const busy = ['running', 'switching', 'stopping'].includes(st);
  const note = $('#modeNote');
  if (st === 'error' || st === 'offline') { note.hidden = false; note.textContent = S.message; }
  else if (!busy && S.mode && tabMode() && S.mode !== tabMode()) {
    note.hidden = false;
    note.textContent = `The traffic engine is set up for "${MODE_NAME[S.mode]}". Pressing Start here switches it over first, which takes about 15 seconds.`;
  } else note.hidden = true;

  const T = S.test, running = busy && T;
  for (const k of ['stl', 'sweep', 'astf', 'soak', 'route', 'suite']) {
    const mine = running && PANEL_OF[T.kind] === k;
    $(`#${k}Start`).disabled = busy;
    $(`#${k}Start`).textContent = busy && S.job && !S.job.done ? 'Setup check running' : busy && !mine ? 'Another test is running' : k === 'sweep' ? (segValue('sweepmode') === 'burst' ? '▶ Find the longest burst' : segValue('sweepmode') === 'mac' ? '▶ Start MAC table test' : segValue('sweepmode') === 'vlan' ? '▶ Check the VLANs' : segValue('sweepmode') === 'gtp' ? (segValue('gtptest') === 'mtu' ? '▶ Find the tunnel MTU' : '▶ Start GTP-U test') : segValue('sweepmode') === 'rfc' ? '▶ Run RFC 2544' : segValue('sweepmode') === 'emu' ? '▶ Start test' : '▶ Start sweep') : k === 'suite' ? '▶ Start suite' : k === 'stl' && segValue('stlmode') === 'qos' ? '▶ Start QoS test' : k === 'stl' && segValue('stlmode') === 'failover' ? '▶ Start failover test' : k === 'stl' && segValue('stlmode') === 'replay' ? '▶ Replay the file' : k === 'stl' && segValue('stlmode') === 'y1564' ? '▶ Start Y.1564 test' : k === 'soak' ? '▶ Start long test' : k === 'route' ? ({converge: '▶ Start convergence test', flap: '▶ Start flapping test'}[segValue('rtest')] || '▶ Start route scale test') : k === 'astf' && segValue('astfmode') === 'rfc9411' ? '▶ Start benchmark' : k === 'astf' && segValue('astfmode') !== 'astf' ? '▶ Find the limit' : '▶ Start test';
    $(`#${k}Stop`).hidden = !mine;
    // the form stays editable while a test runs: the next test can be set up and queued
    $$(`#${k}Form input, #${k}Form select, #${k}Form .seg button, #${k}Form .cards button, #${k}Form .chips button, #${k}Form .mixbox button, #${k}Form .secondary`).forEach((e) => e.disabled = false);
    if (k === 'sweep') rfcLock();
    if (k === 'stl') updateMix();
  }
  renderLive('stl'); renderLive('astf'); renderSweep(); renderSuite(); renderSoak(); renderRoute(); drawCheck(); renderQueue();
  for (const k of ['stl', 'sweep']) {                 // tester-limit note under the result (RFC 2544 has its own)
    const el = $(`#${k}Result`), T2 = S.test && PANEL_OF[S.test.kind] === k ? S.test : null;
    $$('.testernote.auto', el).forEach((x) => x.remove());
    if (T2 && T2.result && T2.kind !== 'rfc2544' && !el.hidden) el.insertAdjacentHTML('beforeend', testerNote(T2.result).replace('testernote', 'testernote auto'));
  }
  for (const k of ['stl', 'astf', 'sweep', 'route']) savedLine($(`#${k}Result`), S.test && PANEL_OF[S.test.kind] === k ? S.test : null);
  if (S.test && S.test.saved && S.test.id !== lastSavedId) { lastSavedId = S.test.id; if (resLoaded) loadResults(); }
}

function progress(el, T) {
  if (!T || T.phase === 'done' || T.phase === 'failed') { el.hidden = true; return; }
  el.hidden = false;
  const e = T.elapsed || 0, d = T.duration || 1;
  let label;
  if (S.state === 'switching') label = 'Starting the traffic engine… (about 15 seconds)';
  else if (T.phase === 'preparing') label = 'Preparing…';
  else if (T.phase === 'finishing') label = 'Collecting the final numbers…';
  else if (T.phase === 'capturing') label = 'The test failed: sending a few of its packets slowly and capturing them, to show why (about 5 seconds)…';
  else label = `${secs(Math.min(e, d))} of ${secs(d)} · ${secs(Math.max(0, d - e))} left`;
  $('div', el).style.width = (T.phase === 'running' ? Math.min(100, e / d * 100) : T.phase === 'finishing' ? 100 : 0) + '%';
  $('span', el).textContent = label;
}

function renderLive(kind) {
  const T = S.test && PANEL_OF[S.test.kind] === kind ? S.test : null;
  const sm = T ? samples : [];
  const last = sm[sm.length - 1];
  progress($(`#${kind}Prog`), T);
  if (kind === 'stl') {
    const pairs = T ? dirsOf(T.params.direction, T.params.pairs || [0]) : dirsOf(segValue('direction'), selectedPairs('stl'));
    const live = T && T.phase !== 'done' && T.phase !== 'failed' && last;
    rateTile($('#stlSent'), live && pairs.reduce((a, [t]) => a + last['tx' + t], 0), live && pairs.reduce((a, [t]) => a + (last['txp' + t] || 0), 0), !!live);
    rateTile($('#stlRecv'), live && pairs.reduce((a, [, r]) => a + last['rx' + r], 0), live && pairs.reduce((a, [, r]) => a + (last['rxp' + r] || 0), 0), !!live);
    let lost = 0, sent = 0;
    if (last) pairs.forEach(([t, r]) => { sent += last['opk' + t]; lost += Math.max(0, last['opk' + t] - last['ipk' + r]); });
    if (T && T.result) { lost = 0; sent = 0; T.result.directions.forEach((d) => { lost += d.lost; sent += d.sent; }); }
    const lt = $('#stlLoss').parentElement;
    $('#stlLoss').textContent = last || (T && T.result) ? int(lost) : '–';
    $('#stlLossSub').textContent = sent ? pct(100 * lost / sent) + ' of sent' : 'since start';
    lt.className = 'tile ' + (!sent ? '' : lost === 0 ? 'good' : lost / sent > 1e-5 ? 'bad' : '');
    const lats = last ? pairs.map(([t]) => last['lat' + t]).filter((v) => v != null) : [];
    $('#stlLat').textContent = lats.length ? Math.round(Math.max(...lats)) : '–';
    const ser = [], leg = [];
    const name = (t, r) => `Port ${t} → ${r}`;
    if (pairs.length <= 2) {
      pairs.forEach(([t, r], i) => {
        const cc = i === 0 ? '#2b5fd9' : '#e07b00';
        ser.push({color: cc, pts: sm.map((s) => [s.t, s[rk('tx') + t] || 0])});
        ser.push({color: cc, dash: true, pts: sm.map((s) => [s.t, s[rk('rx') + r] || 0])});
        leg.push({color: cc, label: `${name(t, r)}: sent`}, {color: cc, dash: true, label: `${name(t, r)}: received`});
      });
    } else {                                        // many directions: show the totals
      ser.push({color: '#2b5fd9', pts: sm.map((s) => [s.t, pairs.reduce((a, [t]) => a + (s[rk('tx') + t] || 0), 0)])});
      ser.push({color: '#2b5fd9', dash: true, pts: sm.map((s) => [s.t, pairs.reduce((a, [, r]) => a + (s[rk('rx') + r] || 0), 0)])});
      leg.push({color: '#2b5fd9', label: `Sent, all ${pairs.length} directions`}, {color: '#2b5fd9', dash: true, label: 'Received, all directions'});
    }
    addGhost(T, ser, leg, pairs.length <= 2
      ? pairs.map(([, r], i) => [i === 0 ? '#2b5fd9' : '#e07b00', (s) => s[rk('rx') + r] || 0])
      : [['#2b5fd9', (s) => pairs.reduce((a, [, r]) => a + (s[rk('rx') + r] || 0), 0)]]);
    if (leg.length && leg[leg.length - 1].ghost) leg[leg.length - 1].label = leg[leg.length - 1].label.replace('Last run', 'Received in the last run');
    drawChart($('#stlChart'), ser, T ? T.duration : 30, rateAxis(ser));
    legend($('#stlLegend'), leg);
    renderStlResult(T);
  } else {
    const live = T && T.phase !== 'done' && T.phase !== 'failed' && last;
    $('#aCps').textContent = live ? int(last.cps) : '–';
    $('#aFlows').textContent = live ? int(last.flows) : '–';
    const ap = T ? (T.params.pairs || [0]) : selectedPairs('astf');
    const cl = ap.map((k) => 2 * k), sv = ap.map((k) => 2 * k + 1), sum = (s, ps) => ps.reduce((a, p) => a + (s['tx' + p] || 0), 0);
    const sumk = (s, ps, k) => ps.reduce((a, p) => a + (s[k + p] || 0), 0);
    rateTile($('#aTput'), live && sum(last, cl) + sum(last, sv), live && sumk(last, cl.concat(sv), 'txp'), !!live);
    const drops = T && T.result ? T.result.dropped : last ? last.drops : null;
    $('#aDrops').textContent = drops == null ? '–' : int(drops);
    $('#aDrops').parentElement.className = 'tile ' + (drops == null ? '' : drops ? 'bad' : 'good');
    $('#astfChart').parentElement.previousElementSibling.hidden = !!(T && ['cpsmax', 'concmax', 'rfc9411'].includes(T.kind));
    if (T && T.kind === 'rfc9411') {
      const cs = [{color: '#2b5fd9', pts: sm.map((s) => [s.t, s.cps || 0])}], cl2 = [{color: 'var(--c0)', label: 'New connections per second (each step)'}];
      drawChart($('#astfChart'), cs, 30, 'conn/s');
      legend($('#astfLegend'), cl2);
      $('#limitSteps').hidden = true; renderSbResult(T); return;
    }
    if (T && T.kind === 'cpsmax') {
      const cs = [{color: '#2b5fd9', pts: sm.map((s) => [s.t, s.cps || 0])}], cl2 = [{color: 'var(--c0)', label: 'New connections per second (each step)'}];
      addGhost(T, cs, cl2, [['#2b5fd9', (s) => s.cps || 0]]);
      drawChart($('#astfChart'), cs, 30, 'conn/s');
      legend($('#astfLegend'), cl2);
      renderLimitSteps(T); renderCpsResult(T); return;
    }
    if (T && T.kind === 'concmax') {
      const cs = [{color: '#2b5fd9', pts: sm.map((s) => [s.t, s.est || 0])}], cl2 = [{color: 'var(--c0)', label: 'Open connections (fully set up)'}];
      addGhost(T, cs, cl2, [['#2b5fd9', (s) => s.est || 0]]);
      drawChart($('#astfChart'), cs, T.duration, 'open');
      legend($('#astfLegend'), cl2);
      $('#limitSteps').hidden = true; renderConcResult(T); return;
    }
    $('#limitSteps').hidden = true;
    const aser = [{color: '#2b5fd9', pts: sm.map((s) => [s.t, sumk(s, cl, rk('tx'))])},
      {color: '#e07b00', pts: sm.map((s) => [s.t, sumk(s, sv, rk('tx'))])}];
    const aleg = [{color: 'var(--c0)', label: `Clients → servers (port ${cl.join(', ')} → ${sv.join(', ')})`}, {color: 'var(--c1)', label: 'Servers → clients'}];
    addGhost(T, aser, aleg, [['#2b5fd9', (s) => sumk(s, cl, rk('tx'))], ['#e07b00', (s) => sumk(s, sv, rk('tx'))]]);
    drawChart($('#astfChart'), aser, T ? T.duration : 60, rateAxis(aser));
    legend($('#astfLegend'), aleg);
    renderAstfResult(T);
  }
}

function verdict(cls, icon, title, sub) {
  return `<div class="verdict ${cls}"><span>${icon}</span><div>${title}${sub ? `<br><small>${sub}</small>` : ''}</div></div>`;
}
function mixLine(p) {
  if (!p.mix || p.mix.length < 2) return '';
  const tot = p.mix.reduce((a, [, w]) => a + w, 0);
  return `<div class="explain"><b>Packet mix used:</b> ${p.mix.map(([sz, w]) => `${sz} B: ${(100 * w / tot).toFixed(1)} %`).join(' · ')} (share of packets)</div>`;
}
function describeStl(p) {
  const isMix = p.frame_size === 'mix' || p.frame_size === 'imix';
  const size = isMix ? `IMIX packets (average ${Math.round(p.avg_size)} B)` : `${p.frame_size}-byte packets`;
  const rate = p.rate_unit === 'percent' ? `${p.rate_value} % of line rate` : p.rate_unit === 'gbps' ? `${p.rate_value} Gbit/s` : `${p.rate_value} million packets/s`;
  const dir = dirText(p.direction, p.pairs || [0]);
  return `${size} at ${rate}, ${dir}, for ${secs(p.duration)}`;
}

function renderStlResult(T) {
  const el = $('#stlResult');
  if ((T && T.kind === 'qos') || (!T && segValue('stlmode') === 'qos')) return renderQosResult(T, el);
  if ((T && T.kind === 'y1564') || (!T && segValue('stlmode') === 'y1564')) return renderYResult(T, el);
  if ((T && T.kind === 'failover') || (!T && segValue('stlmode') === 'failover')) return renderFailoverResult(T, el);
  if ((T && T.kind === 'replay') || (!T && segValue('stlmode') === 'replay')) return renderReplayResult(T, el);
  if (!T || (!T.result && !T.error)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) {
    el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error));
    return;
  }
  const ds = T.result.directions;
  const lost = ds.reduce((a, d) => a + d.lost, 0), sent = ds.reduce((a, d) => a + d.sent, 0), got = ds.reduce((a, d) => a + d.received, 0);
  let v;
  if (!sent) v = verdict('warn', '!', 'No packets were sent', 'The test was stopped before traffic started.');
  else if (!got) v = verdict('bad', '✖', 'Nothing came back', 'No packets reached the other port. Check the cables, the port settings and the device configuration.');
  else if (!lost) v = verdict('ok', '✔', 'No packets lost', `The device forwarded every packet: ${describeStl(T.params)}.`);
  else if (lost / sent < 1e-5) v = verdict('warn', '!', `Almost no loss: ${int(lost)} packets lost (${pct(100 * lost / sent)})`, `Tiny loss. Often caused by the device's control traffic or a short burst. ${describeStl(T.params)}.`);
  else v = verdict('bad', '✖', `${int(lost)} packets lost (${pct(100 * lost / sent)})`, `The device could not keep up with ${describeStl(T.params)}. Lower the speed to find where it stops losing packets.`);
  if (T.stopped_by_user) v += `<div class="explain">You stopped this test early, after ${secs(T.elapsed || 0)}.</div>`;
  const hasLat = ds.some((d) => d.latency), hasPct = ds.some((d) => d.latency && d.latency.p99 != null);
  const tot = {sent, received: got, lost, tx: ds.reduce((a, d) => a + d.avg_tx_bps, 0), rx: ds.reduce((a, d) => a + d.avg_rx_bps, 0)};
  el.innerHTML = v + `<table>
    <thead><tr><th>Direction</th><th>Sent</th><th>Received</th><th>Lost</th><th>Avg speed sent / received</th>
      ${hasLat ? `<th>Delay low / avg / high</th>${hasPct ? '<th>Delay for 99 % / 99.9 % of packets</th>' : ''}<th>Jitter</th>` : ''}</tr></thead>
    <tbody>${ds.map((d) => `<tr><th>Port ${d.from} → ${d.to}</th><td>${int(d.sent)}</td><td>${int(d.received)}</td>
        <td>${int(d.lost)} (${pct(d.loss_pct)})</td><td>${gbps(d.avg_tx_bps)} / ${gbps(d.avg_rx_bps)} Gbit/s</td>
        ${hasLat ? `<td>${d.latency ? `${usec(d.latency.min)} / ${usec(d.latency.avg)} / ${usec(d.latency.max)}` : '–'}</td>${hasPct ? `<td>${d.latency && d.latency.p99 != null ? `≤ ${usec(d.latency.p99)} / ≤ ${usec(d.latency.p999)}` : '–'}</td>` : ''}<td>${d.latency ? usec(d.latency.jitter) : '–'}</td>` : ''}</tr>`).join('')}
      ${ds.length > 1 ? `<tr><th><b>Total</b></th><td><b>${int(tot.sent)}</b></td><td><b>${int(tot.received)}</b></td>
        <td><b>${int(tot.lost)} (${pct(tot.sent ? 100 * tot.lost / tot.sent : 0)})</b></td><td><b>${gbps(tot.tx)} / ${gbps(tot.rx)} Gbit/s</b></td>${hasLat ? '<td></td><td></td>' + (hasPct ? '<td></td>' : '') : ''}</tr>` : ''}
    </tbody></table>
    ${mixLine(T.params)}
    <div class="explain"><b>What the numbers mean:</b><ul>
      <li><b>Lost</b> = sent minus received. Any loss means the device dropped packets at this speed.</li>
      ${hasLat ? '<li><b>Delay</b> is how long a packet takes from one TRex port, through the device, to the other port. It usually rises sharply just before a device starts losing packets.</li>' : ''}
      ${hasPct ? '<li><b>Delay for 99 % of packets</b>: 99 out of 100 packets were this fast or faster. It shows the delay users actually feel better than the average does, and unlike the highest delay a single odd packet does not move it. Accurate to about 10 %.</li>' : ''}
    </ul></div>`;
}

function renderAstfResult(T) {
  const el = $('#astfResult');
  if (!T || (!T.result && !T.error)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const r = T.result, p = T.params;
  let v;
  const need = p.success_pct || 99.9, apps = r.apps || [];
  const bad = apps.length > 1 ? apps.filter((a) => a.tried && a.success_pct != null && a.success_pct < need).sort((a, b) => a.success_pct - b.success_pct) : [];
  const ok = r.completed >= r.attempted * need / 100 && !r.dropped && !(r.errors || []).filter((e) => !e.minor).length && !bad.length;
  const speed = p.rate_unit === 'gbps' ? `${num(p.gbps, 3)} Gbit/s (${int(p.cps)} new connections/s)` : `${int(p.cps)} new connections/s`;
  if (!r.attempted) v = verdict('warn', '!', 'No connections were started', 'The test was stopped before traffic started.');
  else if (!r.completed) v = verdict('bad', '✖', 'No connection could be made', 'The servers never answered. Check the cables, the port settings and (for a router or firewall) the routes and rules for the client and server address ranges.');
  else if (bad.length) v = verdict('bad', '✖', `${esc(bad[0].name)}: only ${num(bad[0].success_pct, 2)} % of connections worked`,
    `${bad.length > 1 ? `${bad.length - 1} more application${bad.length > 2 ? 's' : ''} also below ${need} %. ` : ''}The other applications may look fine: the device treats this one differently (a rule, an inspection or a helper for this protocol, or a limit).`);
  else if (ok) v = verdict('ok', '✔', apps.length > 1 ? 'Every application worked' : 'All connections worked', `${esc(p.profile_name)} at ${speed} for ${secs(p.duration)}.`);
  else v = verdict('bad', '✖', `${int(r.attempted - r.completed)} of ${int(r.attempted)} connections did not complete`, `The device could not handle ${int(p.cps)} new connections/s. Lower the rate to find its limit.`);
  if (T.stopped_by_user) v += `<div class="explain">You stopped this test early, after ${secs(T.elapsed || 0)}.</div>`;
  el.innerHTML = v + appTable(apps, need) + `<table><tbody>
    <tr><th>Connections started</th><td>${int(r.attempted)}</td></tr>
    <tr><th>Connections completed</th><td>${int(r.completed)}</td></tr>
    <tr><th>Connections failed or dropped</th><td>${int(r.dropped)}</td></tr>
    <tr><th>New connections per second (average reached / asked)</th><td>${int(r.avg_cps)} / ${int(p.cps)}</td></tr>
    <tr><th>Most open connections at once</th><td>${int(r.peak_flows)}</td></tr>
    <tr><th>Average speed, clients → servers</th><td>${gbps(r.avg_up_bps)} Gbit/s</td></tr>
    <tr><th>Average speed, servers → clients</th><td>${gbps(r.avg_down_bps)} Gbit/s</td></tr>
    <tr><th>Resent TCP packets</th><td>${int(r.retransmits)}</td></tr>
    <tr><th>TCP timeouts</th><td>${int(r.timeouts)}</td></tr>
    </tbody></table>
    ${(r.per_pair || []).length > 1 ? `<table><thead><tr><th>Port pair</th><th>Clients → servers</th><th>Servers → clients</th></tr></thead><tbody>
      ${r.per_pair.map((x) => `<tr><th>Pair ${x.pair + 1} (ports ${2 * x.pair} ↔ ${2 * x.pair + 1})</th><td>${gbps(x.up_bps)} Gbit/s</td><td>${gbps(x.down_bps)} Gbit/s</td></tr>`).join('')}</tbody></table>` : ''}
    ${r.errors.length ? `<div class="explain"><b>Problems reported by TRex:</b><ul>${r.errors.map((e) => `<li>${esc(e.name)} (${e.side}): ${int(e.count)}${e.minor ? ' <span class="muted">(harmless, does not fail the test)</span>' : ''}</li>`).join('')}</ul></div>` : ''}
    <div class="explain"><b>What the numbers mean:</b><ul>
      <li><b>Resent TCP packets</b> and <b>timeouts</b> mean packets were lost or delayed on the way; a few are normal, many mean the device is overloaded.</li>
      <li>Connections still open when the test time ends are not counted as failed.</li></ul></div>`;
}

function appTable(apps, need) {
  if (!apps || !apps.length) return '';
  return `<table class="apps"><thead><tr><th>Application</th><th class="n">Tried</th><th class="n">Worked</th><th class="n">Failed</th><th class="n">Data</th><th></th></tr></thead><tbody>
    ${apps.map((a) => { const low = a.tried && a.success_pct != null && a.success_pct < need;
      return `<tr class="${low ? 'bad' : ''}"><th>${esc(a.name)}</th><td class="n">${int(a.tried)}</td><td class="n">${a.success_pct == null ? '–' : num(a.success_pct, 2) + ' %'}</td>
        <td class="n">${int(a.failed)}</td><td class="n">${gbps(a.gbps)} Gbit/s</td><td>${!a.tried ? '<span class="muted">none started (rate too low)</span>' : low ? '✖ below ' + need + ' %' : '✔'}</td></tr>`; }).join('')}</tbody></table>`;
}
function shiftIp(ip, k) { const a = ip.split('.'); a[0] = String((+a[0] + k) % 256); return a.join('.'); }
function renderAstfHelp() {
  const multi = npairs() > 1, sel = selectedPairs('astf');
  $('#astfIntro').innerHTML = multi
    ? `The first port of every selected pair acts as <b>clients</b> (like users' PCs) and the second as <b>servers</b>. Every connection does a real TCP handshake, transfers data and closes, so the device has to track each one, just like real users.`
    : `Port 0 acts as <b>clients</b> (like users' PCs) and port 1 as <b>servers</b>. Every connection does a real TCP handshake, transfers data and closes, so the device has to track each one, just like real users.`;
  $('#cpsTotal').textContent = multi && sel.length > 1 ? '(total for all selected pairs)' : '';
  const cr = $('#crange').value.split('-').map((x) => x.trim()), sr = $('#srange').value.split('-').map((x) => x.trim());
  $('#rangeHelp').innerHTML = multi && cr.length === 2 && sr.length === 2
    ? 'Each further pair uses the same ranges shifted by 1 in the first number:<br>' + sel.map((k) =>
      `Pair ${k + 1}: clients ${shiftIp(cr[0], k)}–${shiftIp(cr[1], k)}, servers ${shiftIp(sr[0], k)}–${shiftIp(sr[1], k)}`).join('<br>')
    : '';
}
['#crange', '#srange'].forEach((q) => $(q).addEventListener('input', renderAstfHelp));

// ------------------------------------------------------------------ connection limits
function renderLimitSteps(T) {
  const el = $('#limitSteps'), tr = (T.limit || {}).trials || (T.result || {}).trials || [], cur = (T.limit || {}).current;
  el.hidden = !tr.length && !cur;
  if (el.hidden) return;
  el.innerHTML = `<table><thead><tr><th>Step</th><th>Rate tried</th><th>Reached</th><th>Succeeded</th><th class="l">Result</th></tr></thead><tbody>
    ${tr.map((x, i) => `<tr><td>${i + 1}</td><td>${int(x.cps)}/s</td><td>${int(x.reached_cps)}/s</td><td>${pct(x.success_pct)}</td>
      <td class="l">${x.tester_limited ? '<span class="badge warn">TRex limit</span>' : x.passed ? '<span class="badge pass">✓ OK</span>' : '<span class="badge fail">✖ Failed</span>'}</td></tr>`).join('')}
    ${cur && T.phase !== 'done' ? `<tr><td>${cur.step}</td><td>${int(cur.cps)}/s</td><td colspan="3" class="muted">running…</td></tr>` : ''}</tbody></table>`;
}
function renderCpsResult(T) {
  const el = $('#astfResult');
  if (!T || (!T.result && !T.error)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const r = T.result, p = T.params;
  let v;
  if (r.limited_by === 'tester') v = verdict('warn', '!', 'TRex reached its own limit first', `The device handled at least ${int(r.best_cps || 0)} new connections/s. To go higher, TRex needs more CPU cores (see the installer's --cores).`);
  else if (r.limited_by === 'max') v = verdict('ok', '✔', `The device handled the highest rate tried: ${int(r.best_cps)} new connections/s`, 'Raise "Stop at" to look for the real limit.');
  else if (!r.best_cps) v = verdict('bad', '✖', `Even ${int(p.start_cps)} new connections/s failed`, 'Check the cables, the port settings and (for a router or firewall) routes and rules for the client and server ranges. Or lower "Start at".');
  else v = verdict('ok', '✔', `Limit: about ${int(r.best_cps)} new connections per second`, `At ${int(r.first_fail)}/s more than ${(100 - p.success_pct).toFixed(1)} % of connections failed. Accuracy: within ${p.precision} %.`);
  if (T.stopped_by_user) v += `<div class="explain">You stopped this test early${r.best_cps ? `; the highest rate that worked so far was ${int(r.best_cps)}/s` : ''}.</div>`;
  el.innerHTML = v + `<div class="explain"><b>How it works:</b> each step opens real TCP connections with a small web request for ${p.trial} s. A step passes when at least ${p.success_pct} % of the connections complete. The rate doubles until a step fails, then the test narrows in between the last good and the first failed rate.</div>`;
}
function sbKeyName(k) {
  const [part, kb] = k.split('-');
  return part === 'mix' ? 'Application mix' : part === 'cps' ? `Connections per second, ${kb} KB` : part === 'http' ? `HTTP throughput, ${kb} KB` : SB_NAME[part] || k;
}
function sbBest(k, x) {
  if (!x) return '…';
  if (!x.best_cps) return `<span class="bad">${esc(x.note || 'even the first rate failed')}</span>`;
  const lim = {tester: ' (TRex was the limit)', line: ' (the link was full)', max: ' (the highest rate tried)'}[x.limited_by] || '';
  return k.startsWith('cps') ? `<b>${int(x.best_cps)}</b> conn/s${lim}` : `<b>${(x.gbps || 0).toFixed(2)} Gbit/s</b>, ${int(x.best_cps)} conn/s${x.trans_s && !k.startsWith('mix') ? `, ${int(x.trans_s)} GETs/s` : ''}${lim}`;
}
function renderSbResult(T) {
  const el = $('#astfResult');
  if (!T) { el.hidden = true; return; }
  const b = T.bench || {}, R = T.result, P = (R && R.parts) || b.results || {}, p = T.params;
  const keys = [...(p.searches || []), ...(p.parts.includes('latency') ? ['latency'] : []), ...(p.parts.includes('conc') ? ['conc'] : [])];
  if (!keys.length && !T.error) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The benchmark could not run', esc(T.error)); return; }
  const sm = T.summary || {}, done = T.phase === 'done';
  const v = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i', 'Benchmark finished', esc(sm.headline || '')) : '';
  const cur = b.current, last = cur && cur.rows && cur.rows[cur.rows.length - 1];
  const row = (k) => {
    const x = P[k], now = b.search === k && !done;
    let val;
    if (k === 'latency') val = !x ? (now ? 'measuring…' : '…') : x.error ? `<span class="bad">${esc(x.error)}</span>` : x.latency ? `<b>${x.latency.avg} µs</b> average, ${int(x.latency.max)} µs at most, at ${int(x.rate)} conn/s (${x.load} %)${x.passed ? '' : ' <span class="bad">connections failed meanwhile</span>'}` : '–';
    else if (k === 'conc') val = !x ? (now ? 'opening connections…' : '…') : `<b>${int(x.peak_open || 0)}</b> open${x.limited_by === 'target' ? ' (all that were tried)' : x.limited_by === 'tester' ? ' (TRex was the limit)' : ''}`;
    else val = x ? sbBest(k, x) : now && last ? `step ${cur.rows.length}: ${int(last.rate)} conn/s ${last.passed ? '✓' : '✗'} ${last.success_pct} %` : now ? 'starting…' : '…';
    return `<tr class="${now ? 'cur' : ''}"><th>${now ? '▶ ' : ''}${sbKeyName(k)}</th><td class="l">${val}</td></tr>`;
  };
  el.innerHTML = v + `<table><tbody>${keys.map(row).join('')}</tbody></table>
    <div class="explain"><b>How it works:</b> each part doubles the rate of real TCP/HTTP connections until more than ${+(100 - p.success_pct).toPrecision(2)} % fail, narrows in to within ${p.precision} %${p.confirm ? `, then confirms the best rate for ${secs(p.confirm)}` : ''}. Gbit/s are both directions together, as the device forwarded them.
    ${done && T.id ? ` <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the report</a>.` : ''}</div>`;
}
function renderConcResult(T) {
  const el = $('#astfResult');
  if (!T || (!T.result && !T.error)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const r = T.result, p = T.params;
  let v;
  if (!r.peak_open) v = verdict('bad', '✖', 'No connection could be opened', 'Check the cables, the port settings and (for a router or firewall) routes and rules for the client and server ranges.');
  else if (r.limited_by === 'tester') v = verdict('warn', '!', `TRex ran out of room at ${int(r.peak_open)} open connections`, 'The device held at least that many. TRex needs more memory (hugepages) for a higher number.');
  else if (r.limited_by === 'target') v = verdict('ok', '✔', `The device held all ${int(p.target)} connections open`, 'Try a higher number to find where it stops.');
  else v = verdict('ok', '✔', `Limit: about ${int(r.peak_open)} open connections`, r.fail_at ? `New connections started failing after ${secs(r.fail_at.t)}, with about ${int(r.fail_at.est)} open.` : 'The number of open connections stopped growing.');
  if (T.stopped_by_user) v += `<div class="explain">You stopped this test early.</div>`;
  el.innerHTML = v + `<table><tbody>
    <tr><th>Most open connections at once</th><td>${int(r.peak_open)}</td></tr>
    <tr><th>Connections tried / completed</th><td>${int(r.attempted)} / ${int(r.completed)}</td></tr>
    <tr><th>Dropped connections</th><td>${int(r.drops)}</td></tr></tbody></table>
    <div class="explain"><b>How it works:</b> TRex opens ${int(p.rate)} connections per second for ${secs(p.ramp)} and keeps every one of them open. The highest number that were fully set up at the same time is the result.</div>`;
}

// ------------------------------------------------------------------ long test
const tabMode = () => tab === 'soak' ? (segValue('soaktraffic') === 'connections' ? ($('#soakCGtpOn').checked ? 'astfgtp' : 'astf') : 'stl')
  : tab === 'astf' && segValue('astfmode') === 'astf' && $('#astfGtpOn').checked ? 'astfgtp' : tab === 'sweep' && segValue('sweepmode') === 'emu' ? 'emu' : TAB_MODE[tab];
let SOAK = {minutes: [], events: []}, soakFetched = 0, soakKey = '';
const clock = (t) => new Date(t * 1000).toLocaleString('en-GB', {weekday: 'short', hour: '2-digit', minute: '2-digit'});
const hm = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${String(Math.floor(s % 3600 / 60)).padStart(2, '0')} min` : secs(s);
function syncSoak() {
  const tr = segValue('soaktraffic');
  $$('.s-packets').forEach((e) => { e.hidden = tr !== 'packets'; });
  $$('.s-connections').forEach((e) => { e.hidden = tr !== 'connections'; });
  const h = +$('#soakHours').value || 0;
  $('#soakEnds').textContent = h > 0 ? `If started now, it ends ${clock(Date.now() / 1000 + h * 3600)}. You can stop it earlier; the results so far are kept.` : '';
  if (S) render();
}
$('#soakHours').addEventListener('input', syncSoak);
$$('#soakForm .chips button[data-h]').forEach((b) => b.onclick = () => { $('#soakHours').value = b.dataset.h; syncSoak(); });
$('#soakForm').onsubmit = async (e) => {
  e.preventDefault();
  const tr = segValue('soaktraffic');
  const fs = $('#soakSize').value;
  const params = {traffic: tr, hours: +$('#soakHours').value, pairs: selectedPairs('soak')};
  if (tr === 'packets') Object.assign(params, {direction: segValue('soakdir'), frame_size: fs === 'imix' ? 'imix' : +fs,
    rate_value: +$('#soakRate').value, rate_unit: $('#soakUnit').value, loss_pct: +$('#soakLoss').value || 0, lat_us: $('#soakLat').value || null, ...pktOpts('soak'), gtp: gtpBoxParams('soakGtp')});
  else Object.assign(params, {profile: segValue('soakprofile'), cps: +$('#soakCps').value, conn_ok_pct: +$('#soakConnOk').value,
    client_range: $('#crange').value.trim(), server_range: $('#srange').value.trim(), gtp: gtpBoxParams('soakCGtp')});
  SOAK = {minutes: [], events: []};
  await startTest('soak', params, $('#soakMsg'));
};
async function fetchSoak(T) {
  const key = `${T.id}:${T.soak ? T.soak.minutes_n : 0}`;
  if (key === soakKey && Date.now() - soakFetched < 60000) return;
  soakKey = key; soakFetched = Date.now();
  try { SOAK = await api('/api/soak'); renderSoak(); } catch (x) { /* next poll */ }
}
function renderSoak() {
  const T = S.test && S.test.kind === 'soak' ? S.test : null;
  progress($('#soakProg'), T);
  if (!T) { drawMinutes($('#soakChart'), [], 0, 'stl'); return; }
  if (T.soak && T.soak.minutes_n !== undefined && (T.soak.minutes_n !== SOAK.minutes.length)) fetchSoak(T);
  const conn = T.params.traffic === 'connections', sm = (T.soak || {}).summary || {}, last = samples[samples.length - 1];
  const ports = T.params.pairs.flatMap((k) => [2 * k, 2 * k + 1]);
  $('#k1l').textContent = conn ? 'New connections' : 'Received';
  if (conn) { $('#k1').textContent = last ? int(last.cps || 0) : '–'; $('#k1u').textContent = 'per second, right now'; }
  else { $('#k1u').textContent = 'Gbit/s, right now'; rateTile($('#k1'), last && ports.reduce((a, p) => a + (last['rx' + p] || 0), 0), last && ports.reduce((a, p) => a + (last['rxp' + p] || 0), 0), !!last); }
  $('#soakChart').parentElement.previousElementSibling.hidden = conn;
  $('#k2').textContent = sm.minutes !== undefined ? int(sm.minutes) : '–';
  $('#k3').textContent = sm.minutes !== undefined ? int(sm.problem_minutes) : '–';
  $('#k3').parentElement.classList.toggle('bad', !!sm.problem_minutes);
  $('#k3u').textContent = sm.ongoing && sm.ongoing.length ? 'a problem is going on now' : 'so far';
  $('#k4').textContent = sm.minutes !== undefined ? int(sm.link_drops) : '–';
  $('#k4').parentElement.classList.toggle('bad', !!sm.link_drops);
  drawMinutes($('#soakChart'), SOAK.minutes, T.duration, conn ? 'astf' : 'stl');
  legend($('#soakLegend'), [{color: 'var(--c0)', label: conn ? 'New connections per second (minute average)' : `${UNIT === 'pkts' ? 'Packets/s' : 'Gbit/s'} received (minute average)`}, {color: '#d64545', label: 'Minute with a problem'}]);
  const evs = (SOAK.events.length >= ((T.soak || {}).events || []).length ? SOAK.events : (T.soak || {}).events) || [];
  $('#soakEvents').innerHTML = evs.length ? evs.slice().reverse().map((e) => `<li class="${['ok', 'link_up'].includes(e.kind) ? 'good' : 'bad'}"><time>${clock(e.t)}</time><span>${esc(e.text)}</span></li>`).join('')
    : '<li class="muted">Nothing yet. Problems and recoveries are listed here with the time.</li>';
  const el = $('#soakResult');
  if (T.phase !== 'done' && T.phase !== 'failed') { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const s = T.summary || {};
  el.innerHTML = verdict(s.status === 'pass' ? 'ok' : s.status === 'fail' ? 'bad' : 'warn', s.status === 'pass' ? '✔' : s.status === 'fail' ? '✖' : '!',
    esc(s.headline || 'Finished'), `Ran for ${hm(T.elapsed || 0)}.${T.stopped_by_user ? ' You stopped it early.' : ''}`);
  savedLine(el, T);
}
function drawMinutes(canvas, ms, duration, kind) {
  const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
  const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const L = 52, R = 12, T = 12, B = 30, w = W - L - R, h = H - T - B;
  const pk = kind !== 'astf' && UNIT === 'pkts', [pd, pl] = pk ? pktUnit(Math.max(0, ...ms.map((m) => m.rxp || 0))) : [1e9, 'Gbit/s'];
  const val = (m) => kind === 'astf' ? (m.cps || 0) : pk ? (m.rxp || 0) / pd : m.rx / 1e9;
  const ymax = Math.max(0, ...ms.map(val));
  const step = niceStep((ymax || 1) * 1.1 / 4), top = Math.max(step * 4, step * Math.ceil(ymax * 1.05 / step));
  const xmax = Math.max(duration || 0, 600, ...ms.map((m) => m.end || m.t + 60));
  const X = (x) => L + x / xmax * w, Y = (y) => T + h - y / top * h;
  g.font = '12px system-ui, sans-serif'; g.fillStyle = CC.muted; g.strokeStyle = CC.grid; g.lineWidth = 1;
  g.textAlign = 'right'; g.textBaseline = 'middle';
  for (let v = 0; v <= top + 1e-9; v += step) { g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(L + w, Y(v)); g.stroke(); g.fillText(fmtAxis(v), L - 8, Y(v)); }
  g.save(); g.translate(13, T + h / 2); g.rotate(-Math.PI / 2); g.textAlign = 'center'; g.fillText(kind === 'astf' ? 'conn/s' : pl, 0, 0); g.restore();
  g.textAlign = 'center'; g.textBaseline = 'top';
  const hours = xmax >= 3 * 3600, xs = hours ? niceStep(xmax / 3600 / 6) * 3600 : niceStep(xmax / 60 / 6) * 60;
  for (let v = 0; v <= xmax + 1e-9; v += xs) { g.textAlign = X(v) > L + w - 30 ? 'right' : 'center'; g.fillText(hours ? `${v / 3600} h` : `${v / 60} min`, X(v), T + h + 8); }
  const bw = Math.max(1, w * 60 / xmax - (w * 60 / xmax > 4 ? 1 : 0));
  const c0 = getComputedStyle(document.documentElement).getPropertyValue('--c0').trim() || '#2b5fd9';
  ms.forEach((m) => {
    const bad = m.bad && m.bad.length;
    g.fillStyle = bad ? CC.bad : c0;
    const y = Y(val(m)), x = X(m.t);
    if (bad) g.fillRect(x, T, bw, h);                       // problem minutes: full-height red band
    else g.fillRect(x, y, bw, T + h - y);
  });
  if (!ms.length) {
    g.fillStyle = CC.faint; g.textAlign = 'center'; g.textBaseline = 'middle'; g.font = '14px system-ui, sans-serif';
    g.fillText('A bar appears for every minute once the long test runs', L + w / 2, T + h / 2);
  }
}

// ------------------------------------------------------------------ alert settings
let ALERTS = null;
async function loadAlerts() {
  try { ALERTS = await api('/api/alerts'); } catch (x) { return; }
  const a = ALERTS, ch = [];
  if (a.email.enabled) ch.push(`e-mail to ${esc(a.email.to)}`);
  if (a.webhook.enabled) ch.push({slack: 'Slack', teams: 'Teams', json: 'webhook'}[a.webhook.kind] + ' message');
  $('#alertState').innerHTML = a.active ? `<span class="alerton">On:</span> ${ch.join(' and ')}.${a.last_error ? ` <span class="bad">Last message failed: ${esc(a.last_error)}</span>` : ''}`
    : 'Off. Set up e-mail or a chat message to hear about problems without watching the page.';
}
$('#btnAlerts').onclick = () => {
  const a = ALERTS || {email: {}, webhook: {}};
  $('#aMail').checked = !!a.email.enabled; $('#aHost').value = a.email.host || ''; $('#aPort').value = a.email.port || 587;
  $('#aSec').value = a.email.security || 'starttls'; $('#aUser').value = a.email.user || ''; $('#aPass').value = '';
  $('#aPass').placeholder = a.email.has_password ? '(saved, leave empty to keep)' : '';
  $('#aFrom').value = a.email.sender || ''; $('#aTo').value = a.email.to || '';
  $('#aHook').checked = !!a.webhook.enabled; $('#aKind').value = a.webhook.kind || 'slack'; $('#aUrl').value = a.webhook.url || '';
  $('#aWorse').checked = a.on_worse !== false; $('#aProblem').checked = a.on_problem !== false; $('#aEnd').checked = a.on_end !== false; $('#aMin').value = a.end_min_minutes ?? 30;
  $('#aPage').value = a.page_url || location.origin; $('#alertMsg').textContent = '';
  $('#dlgAlerts').showModal();
};
$('#aSec').onchange = () => { $('#aPort').value = {starttls: 587, ssl: 465, none: 25}[$('#aSec').value]; };
const alertBody = () => ({email: {enabled: $('#aMail').checked, host: $('#aHost').value.trim(), port: +$('#aPort').value, security: $('#aSec').value,
  user: $('#aUser').value.trim(), password: $('#aPass').value, sender: $('#aFrom').value.trim(), to: $('#aTo').value.trim()},
  webhook: {enabled: $('#aHook').checked, kind: $('#aKind').value, url: $('#aUrl').value.trim()},
  on_problem: $('#aProblem').checked, on_worse: $('#aWorse').checked, on_end: $('#aEnd').checked, end_min_minutes: +$('#aMin').value, page_url: $('#aPage').value.trim()});
$('#alertForm').addEventListener('submit', async (e) => {
  if (e.submitter && e.submitter.value === 'cancel') return;
  e.preventDefault();
  try { await api('/api/alerts', alertBody()); await loadAlerts(); $('#dlgAlerts').close(); }
  catch (x) { $('#alertMsg').textContent = x.message; }
});
$('#btnTestAlert').onclick = async () => {
  const msg = $('#alertMsg');
  msg.className = 'formmsg'; msg.textContent = 'Saving and sending… (can take up to a minute if the server does not answer)';
  try {
    await api('/api/alerts', alertBody()); await loadAlerts();
    await api('/api/alerts/test', {});
    msg.className = 'formmsg okmsg'; msg.textContent = 'Sent. Check that it arrived.';
  } catch (x) { msg.className = 'formmsg'; msg.textContent = x.message; }
};

// ------------------------------------------------------------------ packet size sweep
let sweepSizes = SWEEP_SIZES.map((v) => ({v, on: v <= 1518}));
function drawSizeChips() {
  $('#sweepSizes').innerHTML = sweepSizes.map((x, i) => `<label><input type="checkbox" data-i="${i}" ${x.on ? 'checked' : ''}>
    ${x.v} B${x.v >= 9000 ? ' <small>jumbo</small>' : ''}</label>`).join('');
  updateEstimate();
}
$('#sweepSizes').addEventListener('change', (e) => { const i = e.target.dataset.i; if (i != null) { sweepSizes[i].on = e.target.checked; updateEstimate(); } });
$('#sweepAddBtn').onclick = () => {
  const v = Math.round(+$('#sweepAddSize').value), msg = $('#sweepMsg');
  if (!(v >= 64 && v <= 9216)) { msg.textContent = 'Packet sizes must be between 64 and 9216 bytes'; return; }
  msg.textContent = '';
  const f = sweepSizes.find((x) => x.v === v);
  if (f) f.on = true; else sweepSizes.push({v, on: true});
  sweepSizes.sort((a, b) => a.v - b.v); $('#sweepAddSize').value = ''; drawSizeChips();
};
$('#sweepAddSize').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); $('#sweepAddBtn').click(); } });
$$('#sweepForm .chips button[data-t]').forEach((b) => b.onclick = () => { $('#sweepTrial').value = b.dataset.t; updateEstimate(); });
['#sweepTrial', '#sweepPrec', '#sweepRate'].forEach((q) => $(q).addEventListener('input', updateEstimate));
function syncMethod() {
  const fixed = segValue('method') === 'fixed';
  $('#fixedRateField').hidden = !fixed;
  $$('#sweepForm .searchonly').forEach((e) => e.hidden = fixed);
}
function sweepSteps() {
  return segValue('method') === 'fixed' ? 1 : 1 + Math.max(1, Math.ceil(Math.log2(100 / Math.max(0.1, +$('#sweepPrec').value || 1))));
}
// strict RFC 2544 times: fill in the RFC's values and lock them; going back restores what was there
const RFC_STRICT = {'#sweepTrial': 60, '#rfcLatTrial': 120, '#bRepeats': 50, '#bMaxMs': 2000};
let rfcSaved = null;
function syncSweepMode() {
  const m = segValue('sweepmode');
  $$('#sweepForm .w-sweep, #sweepForm .w-burst, #sweepForm .w-rfc, #sweepForm .w-mac, #sweepForm .w-vlan, #sweepForm .w-gtp, #sweepForm .w-nat64, #sweepForm .w-overlay, #sweepForm .w-emu').forEach((e) => { e.hidden = !e.classList.contains('w-' + m); });
  $$('#sweepForm .n-gtp').forEach((e) => { e.hidden = m === 'gtp' || m === 'nat64' || m === 'overlay'; });
  $$('#sweepForm .n-n64').forEach((e) => { e.hidden = m === 'nat64'; });
  if (m === 'nat64') syncNat64();
  if (m === 'overlay') syncOverlay();
  if (m === 'emu') syncEmu();
  $$('#sweepForm .w-nmac').forEach((e) => { e.hidden = m === 'mac' || m === 'vlan' || m === 'emu'; });
  $$('#sweepForm .vl-hop').forEach((e) => { e.hidden = m !== 'vlan' || !$('#vlHop').checked; });
  if (m === 'gtp') syncGtp();
  if (m === 'mac') { const r = segValue('macwhat') === 'rate'; $$('#sweepForm .mac-cap').forEach((e) => { e.hidden = r; }); $$('#sweepForm .mac-rate').forEach((e) => { e.hidden = !r; }); }
  if (m === 'sweep') syncMethod();
  syncRfcTiming();
  const ms = +$('#bMaxMs').value || 0, lg = lineGbps();
  $('#bMaxHelp').textContent = ms ? `${ms} ms at ${lg}G is ${int(lg * 1e9 * ms / 1000 / 8 / 1024 / 1024)} MB of data, or ${int(lg * 1e9 * ms / 1000 / (8 * 84))} packets of 64 B. If the device takes even this without loss, the result says so.` : '';
  updateEstimate();
  if (S) render();
}
['#bMaxMs', '#bRepeats', '#bPrec'].forEach((q) => $(q).addEventListener('input', syncSweepMode));
// GTP-U test
const GTP_OVERHEAD = 36;
function gtpParams() {
  const upf = segValue('gtpsetup') === 'upf';
  return {pairs: selectedPairs('sweep'), direction: segValue('sdirection'), setup: segValue('gtpsetup'),
    sizes: sweepSizes.filter((x) => x.on && x.v >= gtpMinSize()).map((x) => x.v), method: 'search',
    trial: +$('#sweepTrial').value, tolerance: +$('#sweepTol').value, precision: +$('#sweepPrec').value,
    latency: !upf && $('#sweepLatency').checked, tunnels: +$('#gtpTunnels').value, upf: upf ? $('#gtpUpf').value.trim() : '',
    ue: $('#gtpUe').value.trim(), teid: $('#gtpTeid').value.trim(), dl_teid: $('#gtpDlTeid').value.trim(), server: $('#gtpServer').value.trim(),
    spread: $('#gtpSpread').checked, throughput: $('#gtpTp').checked, scale: $('#gtpScale').checked,
    scale_max: +$('#gtpScaleMax').value, scale_rate: +$('#gtpScaleRate').value, scale_size: +$('#gtpScaleSize').value,
    scale_trial: +$('#gtpScaleTrial').value, dscp: +$('#dscp_sweep').value || 0};
}
function gtpMinSize() {
  const tags = ((S && S.ports) || []).map((p) => [(p.cfg || {}).vlan, (p.cfg || {}).vlan_outer].filter((v) => String(v || '').trim()).length);
  return 14 + 20 + 8 + 4 + GTP_OVERHEAD + 4 * Math.max(0, ...tags);
}
function ipPlus(ip, n) {
  const p = String(ip).split('.').map(Number);
  if (p.length !== 4 || p.some((x) => !(x >= 0 && x <= 255))) return null;
  const v = ((p[0] * 256 + p[1]) * 256 + p[2]) * 256 + p[3] + n;
  return v > 4294967295 ? null : [v >>> 24 & 255, v >>> 16 & 255, v >>> 8 & 255, v & 255].join('.');
}
function teidNum(v) { const s = String(v).trim(); const n = /^0x[0-9a-f]+$/i.test(s) ? parseInt(s, 16) : /^\d+$/.test(s) ? +s : NaN; return n; }
function syncGtp() {
  const upf = segValue('gtpsetup') === 'upf', sc = $('#gtpScale').checked, tp = $('#gtpTp').checked;
  $$('#sweepForm .gtp-upf').forEach((e) => { e.hidden = !upf; });
  $$('#sweepForm .gtp-tr').forEach((e) => { e.hidden = upf; });
  $$('#sweepForm .gtp-sc').forEach((e) => { e.hidden = !sc; });
  if (!tp) ['#sweepSizes', '#sweepTrial', '#sweepPrec'].forEach((q) => { $(q).closest('.field').hidden = true; });   // only the throughput part uses them
  const n = Math.max(+$('#gtpTunnels').value || 1, sc ? +$('#gtpScaleMax').value || 0 : 0), ue = $('#gtpUe').value.trim();
  const last = ipPlus(ue, n - 1), t0 = teidNum($('#gtpTeid').value), d0 = teidNum($('#gtpDlTeid').value);
  syncMtu(upf, ue, t0, d0);
  const hex = (x) => '0x' + x.toString(16).toUpperCase().padStart(8, '0');
  $('#gtpRanges').innerHTML = !last || !(t0 >= 1) ? '<span style="color:var(--bad)">Check the first UE address and TEID under <i>Tunnel details</i>.</span>'
    : `${sc && n > (+$('#gtpTunnels').value || 1) ? `Up to ${int(n)} tunnels with the scale part: ` : ''}UE addresses ${esc(ue)} – ${last}, uplink TEIDs ${t0} – ${t0 + n - 1} (${hex(t0)} – ${hex(t0 + n - 1)})`
      + (!upf && d0 >= 1 ? `, downlink TEIDs ${hex(d0)} – ${hex(d0 + n - 1)}` : '') + '.'
      + (upf ? ' The UPF needs a session for each of these tunnels.' : '');
}
['#gtpTunnels', '#gtpUe', '#gtpTeid', '#gtpDlTeid', '#gtpScaleMax', '#gtpScaleRate', '#gtpScaleSize', '#gtpScaleTrial', '#gtpTp', '#gtpScale', '#gtpUpf']
  .forEach((q) => $(q).addEventListener('input', () => { syncSweepMode(); }));
$$('[data-name="gtpsetup"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
// GTP-U MTU: the same card, "MTU and fragmentation" chosen
function mtuMode() { return segValue('sweepmode') === 'gtp' && segValue('gtptest') === 'mtu'; }
function syncMtu(upf, ue, t0, d0) {
  const m = segValue('gtptest') === 'mtu', speed = $('#mtuSpeed').checked;
  $$('#sweepForm .gtp-mtu').forEach((e) => { e.hidden = !m; });
  if (!m) return;
  $$('#sweepForm .gtp-sp').forEach((e) => { e.hidden = true; });
  ['#sweepSizes', '#sweepTol', '#sweepLatency'].forEach((q) => { $(q).closest('.field').hidden = true; });
  ['#sweepTrial', '#sweepPrec'].forEach((q) => { $(q).closest('.field').hidden = !speed; });
  $('[data-name="sdirection"]').closest('.field').hidden = upf;
  const hex = (x) => '0x' + x.toString(16).toUpperCase().padStart(8, '0');
  $('#mtuTunnel').innerHTML = !ipPlus(ue, 0) || !(t0 >= 1) ? '<span style="color:var(--bad)">Check the first UE address and TEID under <i>Tunnel details</i>.</span>'
    : upf ? `One tunnel: UE ${esc(ue)}, TEID ${t0} (${hex(t0)}). With a UPF the test runs <b>downlink</b>: port 1 sends plain packets to the UE on N6, the UPF puts them into the tunnel towards port 0, which is where the 36 B are added. The UPF needs a session for this UE with its downlink tunnel towards port 0's address.`
    : `One tunnel: UE ${esc(ue)}, uplink TEID ${t0} (${hex(t0)})${d0 >= 1 ? `, downlink TEID ${hex(d0)}` : ''}.`;
}
function mtuParams() {
  const upf = segValue('gtpsetup') === 'upf';
  return {pairs: selectedPairs('sweep').slice(0, 1), direction: upf ? 'ba' : segValue('sdirection'), setup: segValue('gtpsetup'), upf: upf ? $('#gtpUpf').value.trim() : '',
    ue: $('#gtpUe').value.trim(), teid: $('#gtpTeid').value.trim(), dl_teid: $('#gtpDlTeid').value.trim(), server: $('#gtpServer').value.trim(), tunnels: 1,
    min_size: +$('#mtuMin').value, max_size: +$('#mtuMax').value, df: $('#mtuDf').checked, speed: $('#mtuSpeed').checked,
    trial: +$('#sweepTrial').value, precision: +$('#sweepPrec').value, dscp: +$('#dscp_sweep').value || 0};
}
function mtuEstimate() {
  const p = mtuParams(), dirs = p.setup === 'upf' || p.direction !== 'both' ? 1 : 2;
  if (!(p.min_size >= 68) || !(p.max_size > p.min_size)) return '<span style="color:var(--bad)">The sizes go from at least 68 B, smallest first.</span>';
  if (p.setup === 'upf' && !p.upf) return `<span style="color:var(--bad)">Fill in the UPF's N3 address.</span>`;
  const probe = 2 * (1 + 5 / 20 + 1 + 1.5 + 3), steps = 1 + Math.max(1, Math.ceil(Math.log2(100 / Math.max(0.5, p.precision || 2))));
  const speed = p.speed ? dirs * 2 * steps * ((p.trial || 10) + 4) : 0;
  return `${Math.min(40, p.max_size - p.min_size + 1)} sizes, then byte by byte around the limit · probing about ${secs(probe)}`
    + (p.speed ? ` · speed comparison at most about ${secs(speed)} (only if the device fragments)` : '') + ` · <b>at most about ${secs(probe + speed)}</b>`;
}
$$('[data-name="gtptest"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
['#mtuMin', '#mtuMax', '#mtuDf', '#mtuSpeed'].forEach((q) => $(q).addEventListener('input', () => { syncSweepMode(); }));
$$('#sweepForm [data-mtu]').forEach((b) => b.addEventListener('click', () => {
  const [a, z] = b.dataset.mtu.split('-'); $('#mtuMin').value = a; $('#mtuMax').value = z; syncSweepMode();
}));
function gtpEstimate() {
  const p = gtpParams(), dropped = sweepSizes.filter((x) => x.on && x.v < gtpMinSize()).map((x) => x.v);
  const steps = 1 + Math.max(1, Math.ceil(Math.log2(100 / Math.max(0.1, p.precision || 1))));
  let k = 1000, n = 1;
  while (k < p.scale_max) { k = Math.min(p.scale_max, k * 4); n++; }
  const parts = [];
  if (p.throughput) parts.push(['throughput', p.sizes.length * steps * ((p.trial || 10) + 4)]);
  if (p.scale) parts.push(['tunnel scale', (n + 4) * ((p.scale_trial || 20) + 4)]);
  const total = parts.reduce((a, [, v]) => a + v, 0);
  if (!p.throughput && !p.scale) return '<span style="color:var(--bad)">Tick at least one part.</span>';
  if (p.throughput && !p.sizes.length) return `<span style="color:var(--bad)">Pick at least one packet size of ${gtpMinSize()} B or more (the tunnel headers take 36 B).</span>`;
  if (p.setup === 'upf' && !p.upf) return `<span style="color:var(--bad)">Fill in the UPF's N3 address.</span>`;
  return (p.throughput ? `${p.sizes.length} packet size${p.sizes.length > 1 ? 's' : ''}${dropped.length ? ` (${dropped.join(', ')} B left out: too small for the tunnel headers)` : ''} · ` : '')
    + (p.scale ? `up to ${n + 4} tunnel steps · ` : '') + `${parts.map(([a, v]) => `${a} at most about ${secs(v)}`).join(', ')} · <b>at most about ${secs(total)}</b>`;
}
function rfcLoads() { return $('#rfcLoads').value.split(/[,; ]+/).filter(Boolean).map(Number); }
// MAC table test: the same estimate as the server's plan
function macParams() {
  return {pairs: selectedPairs('sweep'), direction: segValue('macdir'), what: segValue('macwhat'), aging: +$('#macAging').value, precision: +$('#macPrec').value,
    max_addrs: +$('#macMax').value, learn_pps: +$('#macPps').value, addrs: +$('#macAddrs').value, min_rate: +$('#macMin').value, max_rate: +$('#macMaxRate').value};
}
function macEstimate() {
  const p = macParams(), wait = p.aging + 10, per = (n, pps) => n / pps + n / 50000 + 4;
  if (!(p.aging >= 5) || !(p.precision > 0)) return null;
  if (p.what === 'rate') {
    if (!(p.addrs > 0 && p.min_rate > 0 && p.max_rate > p.min_rate)) return null;
    const steps = Math.ceil(Math.log2(p.max_rate / p.min_rate)) + 1 + Math.ceil(Math.log2(100 / p.precision));
    return {steps, total: steps * (per(p.addrs, p.min_rate * 4) + wait) + wait, waits: steps + 1};
  }
  if (!(p.max_addrs >= 2048 && p.learn_pps > 0)) return null;
  let t = per(1024, 50000), n = 1024, steps = 0;
  for (;;) { t += per(n, p.learn_pps); steps++; if (n >= p.max_addrs) break; n = Math.min(p.max_addrs, n * 2); }
  const narrow = Math.ceil(Math.log2(100 / p.precision));
  return {steps: steps + narrow, total: t + narrow * per(p.max_addrs, p.learn_pps) + (Math.floor(narrow / 2) + 2) * wait, waits: Math.floor(narrow / 2) + 2};
}
['#macMax', '#macPps', '#macAddrs', '#macMin', '#macMaxRate', '#macAging', '#macPrec'].forEach((q) => $(q).addEventListener('input', updateEstimate));
// VLAN separation test
function vlanParams() {
  return {pairs: selectedPairs('sweep'), direction: segValue('vldir'), allowed: $('#vlAllow').value, blocked: $('#vlBlock').value,
    untagged: segValue('vluntag'), hop: $('#vlHop').checked, native: +$('#vlNative').value || 1, hop_into: +$('#vlHopInto').value || null};
}
['#vlAllow', '#vlBlock'].forEach((q) => { $(q).value = localStorage.getItem('vl' + q) || ''; $(q).addEventListener('input', () => { localStorage.setItem('vl' + q, $(q).value); updateEstimate(); }); });
$('#vlHop').addEventListener('change', syncSweepMode);
function vlanCount(txt) {
  let n = 0;
  for (const part of String(txt).split(/[,; ]+/).filter(Boolean)) { const m = part.match(/^(\d+)-(\d+)$/); n += m ? Math.max(0, +m[2] - +m[1] + 1) : 1; }
  return n;
}
function updateEstimate() {
  if (segValue('sweepmode') === 'gtp') { $('#sweepEstimate').innerHTML = mtuMode() ? mtuEstimate() : gtpEstimate(); return; }
  if (segValue('sweepmode') === 'nat64') { $('#sweepEstimate').innerHTML = n64Estimate(); return; }
  if (segValue('sweepmode') === 'overlay') { $('#sweepEstimate').innerHTML = ovEstimate(); return; }
  if (segValue('sweepmode') === 'emu') { $('#sweepEstimate').innerHTML = emEstimate(); return; }
  if (segValue('sweepmode') === 'vlan') {
    const n = vlanCount($('#vlAllow').value) + vlanCount($('#vlBlock').value);
    $('#sweepEstimate').innerHTML = !n ? 'List at least one VLAN.' : n > 64 ? '<span style="color:var(--bad)">At most 64 VLANs in one test.</span>'
      : `${n} VLAN${n > 1 ? 's' : ''}, 20 frames of each kind per VLAN and direction · <b>about 15 seconds</b>`;
    return;
  }
  if (segValue('sweepmode') === 'mac') {
    const e = macEstimate(), p = macParams();
    $('#sweepEstimate').innerHTML = !e ? '<span style="color:var(--bad)">Fill in every number.</span>'
      : `Up to ${e.steps} steps, waiting about ${e.waits} × ${secs(p.aging)} for the switch to forget · <b>at most about ${secs(e.total)}</b>`
        + (p.aging > 60 ? ' · a shorter aging time on the switch makes this much faster' : '');
    return;
  }
  if (segValue('sweepmode') === 'rfc') {
    const n = sweepSizes.filter((x) => x.on).length, trial = +$('#sweepTrial').value || 10, lt = +$('#rfcLatTrial').value || 20;
    const steps = 1 + Math.max(1, Math.ceil(Math.log2(100 / Math.max(0.1, +$('#sweepPrec').value || 1)))), loads = rfcLoads().length;
    const ms = +$('#bMaxMs').value || 1000, rep = +$('#bRepeats').value || 3;
    const bsteps = Math.ceil(Math.log2(Math.max(2, ms / 0.1))) + Math.ceil(Math.log2(50)) + 1;
    const conf = segValue('rfctiming') === 'strict' ? 0 : +$('#rfcConfirm').value || 0;
    const parts = [['throughput', n * steps * (trial + 4) + n * (conf ? conf + 4 : 0)], ['delay', n * loads * (lt + 4)]];
    if ($('#rfcLoss').checked) parts.push(['frame loss', n * 4 * (trial + 4)]);
    if ($('#rfcB2b').checked) parts.push(['bursts', n * (bsteps * (rep * 2.1 + ms / 2000) + 4 + ms / 250)]);
    const total = parts.reduce((a, [, v]) => a + v, 0);
    $('#sweepEstimate').innerHTML = !n ? '<span style="color:var(--bad)">Pick at least one packet size.</span>'
      : n > 8 && $('#rfcB2b').checked ? '<span style="color:var(--bad)">The back-to-back part takes at most 8 packet sizes.</span>'
      : `${n} packet size${n > 1 ? 's' : ''} · ${parts.map(([k, v]) => `${k} about ${secs(v)}`).join(', ')} · <b>about ${secs(total)} in total</b>`;
    return;
  }
  if (segValue('sweepmode') === 'burst') {
    const n = sweepSizes.filter((x) => x.on).length, ms = +$('#bMaxMs').value || 1000, rep = +$('#bRepeats').value || 3, pr = +$('#bPrec').value || 2;
    const steps = Math.ceil(Math.log2(Math.max(2, ms / 0.1))) + Math.ceil(Math.log2(100 / pr)) + 1;
    const total = n * (steps * (rep * 2.1 + ms / 2000) + 4 + ms / 250);
    $('#sweepEstimate').innerHTML = !n ? '<span style="color:var(--bad)">Pick at least one packet size.</span>'
      : n > 8 ? '<span style="color:var(--bad)">Pick at most 8 packet sizes for the burst test.</span>'
      : `${n} packet size${n > 1 ? 's' : ''} × up to ${steps} burst lengths × ${rep} repeats · <b>at most about ${secs(total)}</b>, usually less`;
    return;
  }
  const n = sweepSizes.filter((x) => x.on).length, steps = sweepSteps(), trial = +$('#sweepTrial').value || 10;
  const total = n * steps * (trial + 4);
  $('#sweepEstimate').innerHTML = !n ? '<span style="color:var(--bad)">Pick at least one packet size.</span>'
    : `${n} packet size${n > 1 ? 's' : ''} × ${steps === 1 ? '1 step' : `up to ${steps} steps`} of ${trial} s · <b>about ${secs(total)}</b> in total`;
}
['#rfcLoads', '#rfcLatTrial', '#rfcLoss', '#rfcB2b', '#rfcConfirm'].forEach((q) => $(q).addEventListener('input', updateEstimate));
// the strict RFC values stay locked; render() re-enables the whole form every second, so this runs after it too
function rfcLock() {
  const on = segValue('sweepmode') === 'rfc' && segValue('rfctiming') === 'strict';
  Object.keys(RFC_STRICT).forEach((q) => { $(q).disabled = on; });
  $$('#sweepForm .chips button[data-t]').forEach((b) => { b.disabled = on; });
}
function syncRfcTiming() {
  const rfc = segValue('sweepmode') === 'rfc', on = rfc && segValue('rfctiming') === 'strict';
  if (on && !rfcSaved) {
    rfcSaved = {};
    Object.entries(RFC_STRICT).forEach(([q, v]) => { rfcSaved[q] = $(q).value; $(q).value = q === '#bMaxMs' ? Math.max(v, +$(q).value || 0) : v; });
  } else if (!on && rfcSaved) {
    Object.entries(rfcSaved).forEach(([q, v]) => { $(q).value = v; });
    rfcSaved = null;
  }
  rfcLock();
  $$('#sweepForm .rfc-quick').forEach((e) => { e.hidden = !rfc || on; });
}
$$('[data-name="rfctiming"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
$('#sweepForm').onsubmit = async (e) => {
  e.preventDefault();
  if (segValue('sweepmode') === 'mac') { await startTest('mac', macParams(), $('#sweepMsg')); return; }
  if (segValue('sweepmode') === 'vlan') { await startTest('vlan', vlanParams(), $('#sweepMsg')); return; }
  if (segValue('sweepmode') === 'nat64') { await startTest('nat64', n64Params(), $('#sweepMsg')); return; }
  if (segValue('sweepmode') === 'overlay') { await startTest('overlay', ovParams(), $('#sweepMsg')); return; }
  if (segValue('sweepmode') === 'emu') { await startTest('emu', emParams(), $('#sweepMsg')); return; }
  if (segValue('sweepmode') === 'gtp') { await (mtuMode() ? startTest('gtpmtu', mtuParams(), $('#sweepMsg')) : startTest('gtpu', gtpParams(), $('#sweepMsg'))); return; }
  if (segValue('sweepmode') === 'rfc') {
    await startTest('rfc2544', {pairs: selectedPairs('sweep'), direction: segValue('sdirection'), sizes: sweepSizes.filter((x) => x.on).map((x) => x.v),
      trial: +$('#sweepTrial').value, precision: +$('#sweepPrec').value, flows: +$('#sweepFlows').value, loads: rfcLoads(),
      lat_trial: +$('#rfcLatTrial').value, frameloss: $('#rfcLoss').checked, b2b: $('#rfcB2b').checked,
      strict: segValue('rfctiming') === 'strict', confirm: +$('#rfcConfirm').value || 0,
      repeats: +$('#bRepeats').value, max_ms: +$('#bMaxMs').value, ...pktOpts('sweep')}, $('#sweepMsg'));
    return;
  }
  if (segValue('sweepmode') === 'burst') {
    await startTest('burst', {pairs: selectedPairs('sweep'), direction: segValue('sdirection'), sizes: sweepSizes.filter((x) => x.on).map((x) => x.v),
      max_ms: +$('#bMaxMs').value, repeats: +$('#bRepeats').value, precision: +$('#bPrec').value, flows: +$('#sweepFlows').value, ...pktOpts('sweep')}, $('#sweepMsg'));
    return;
  }
  const params = {pairs: selectedPairs('sweep'), direction: segValue('sdirection'), sizes: sweepSizes.filter((x) => x.on).map((x) => x.v),
    method: segValue('method'), rate: +$('#sweepRate').value, trial: +$('#sweepTrial').value,
    tolerance: +$('#sweepTol').value, precision: +$('#sweepPrec').value, flows: +$('#sweepFlows').value,
    latency: $('#sweepLatency').checked, ...pktOpts('sweep')};
  await startTest('sweep', params, $('#sweepMsg'));
};
drawSizeChips(); syncMethod();

// ------------------------------------------------------------------ burst / buffer test
const kb = (b) => b >= 1048576 ? `${(b / 1048576).toFixed(2)} MB` : b >= 1024 ? `${(b / 1024).toFixed(1)} KB` : `${int(b)} B`;
const ms = (x) => x >= 100 ? `${x.toFixed(0)} ms` : x >= 1 ? `${x.toFixed(2)} ms` : `${(x * 1000).toFixed(0)} µs`;
function renderBurst(T) {
  progress($('#sweepProg'), T);
  if (!T) T = {phase: 'idle', params: {}};
  if (T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const cur = T.burst && T.burst.current, live = T.phase === 'running', rows = (T.burst && T.burst.rows) || (T.result && T.result.rows) || [];
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  $('#swSize').textContent = live && cur ? `${cur.size} B` : '–';
  tiles[1].querySelector('small').textContent = 'Burst now';
  $('#swRate').textContent = live && cur ? int(cur.frames) : '–';
  $('#swStep').textContent = live && cur ? (cur.drain ? `packets · ${ms(cur.ms)} · measuring forwarding speed` : `packets · ${ms(cur.ms)} · try ${cur.repeat} of ${cur.repeats}`) : 'packets';
  const r = rows[rows.length - 1], best = r ? Math.max(0, ...r.trials.filter((x) => x.passed).map((x) => x.frames)) : 0;
  tiles[2].querySelector('small').textContent = 'Longest without loss';
  $('#swSent').textContent = live && r ? (best ? int(best) : '–') : '–';
  $('#swSent').nextElementSibling.textContent = live && r && best ? `packets · ${ms(best / r.line_pps * 1000)} so far` : 'packets, so far';
  tiles[3].querySelector('small').textContent = 'Steps';
  $('#swRecv').textContent = cur ? cur.step : '–';
  $('#swRecv').nextElementSibling.textContent = 'bursts sent';
  drawBurstBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Longest burst without loss (ms at line rate)'}, {color: '#1f8a46', label: 'No loss up to the longest burst tried'}]);
  const st = $('#burstSteps');
  st.hidden = !rows.length;
  st.innerHTML = rows.length ? `<table><thead><tr><th>Size</th><th>Burst tried</th><th>Length</th><th>Lost</th><th class="l">Result</th></tr></thead><tbody>
    ${rows.flatMap((x) => x.trials.slice(-6).map((y) => `<tr><td>${x.size} B</td><td>${int(y.frames)}</td><td>${ms(y.frames / x.line_pps * 1000)}</td><td>${int(y.lost)}</td>
      <td class="l">${y.passed ? '<span class="badge pass">✓ no loss</span>' : '<span class="badge fail">✖ loss</span>'}</td></tr>`)).join('')}</tbody></table>
    <p class="help">Showing the last tries of each size.</p>` : '';
  const el = $('#sweepResult');
  if (T.phase !== 'done' && T.phase !== 'failed') { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The burst test could not run', esc(T.error)); return; }
  const fin = rows.filter((x) => 'max_frames' in x), sm = T.summary || {};
  let v = sm.status === 'pass' ? verdict('ok', '✔', 'The device kept up with every burst', 'Even the longest burst tried went through without loss. Either the device forwards at full line rate (then no buffer is needed), or its buffer is larger than this. Raise "Longest burst to try" to look further.')
    : sm.status === 'fail' ? verdict('bad', '✖', esc(sm.headline || 'Even short bursts lost packets'), 'Check the cables and port settings. If a short Traffic blast at the same speed works, the device has almost no buffer at this size.')
    : !fin.length ? verdict('warn', '!', 'Stopped before any size finished', '')
    : verdict('ok', '✔', 'Burst limit found', esc(sm.headline || ''));
  el.innerHTML = v + `<table><thead><tr><th>Size</th><th>Longest burst without loss</th><th>Forwards at</th><th>Estimated buffer</th></tr></thead><tbody>
    ${fin.map((x) => `<tr><th>${x.size} B</th><td>${x.cap_reached ? `≥ ${int(x.max_frames)} packets (${ms(x.max_ms)}), no limit found` : `${int(x.max_frames)} packets (${ms(x.max_ms)})`}</td>
      <td>${x.drain_pct != null ? `${x.drain_pct.toFixed(1)} % of the line (${x.forward_gbps} Gbit/s)` : x.cap_reached ? 'full line rate' : '–'}</td>
      <td>${x.buffer_bytes != null ? `about ${kb(x.buffer_bytes)}` : '–'}${x.tx_pct != null && x.tx_pct < 95 ? `<br><small class="warntxt">TRex sent at only ${x.tx_pct.toFixed(0)} % of line rate, so the real limit may be lower</small>` : ''}</td></tr>`).join('')}</tbody></table>
    <div class="explain"><b>How it works:</b> each burst is sent at full line rate, ${T.params.repeats} time${T.params.repeats > 1 ? 's' : ''}; it passes only if not one packet is lost. The burst length doubles until packets are lost, then the test narrows in.
      A final long burst shows how fast the device forwards when it is overloaded. <b>Estimated buffer</b> = longest burst × the part of it the device could not forward at once.</div>`;
}
function drawBurstBars(canvas, rows) {
  const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
  const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const L = 52, R = 12, T = 12, B = 30, w = W - L - R, h = H - T - B;
  const val = (x) => 'max_ms' in x ? x.max_ms : Math.max(0, ...x.trials.filter((y) => y.passed).map((y) => y.frames / x.line_pps * 1000));
  const ymax = Math.max(rows.length ? 0.001 : 1, ...rows.map(val)), step = niceStep(ymax * 1.1 / 4), top = Math.max(step * 4, step * Math.ceil(ymax * 1.05 / step));
  const Y = (y) => T + h - y / top * h;
  g.font = '12px system-ui, sans-serif'; g.fillStyle = CC.muted; g.strokeStyle = CC.grid; g.textAlign = 'right'; g.textBaseline = 'middle';
  for (let v = 0; v <= top + 1e-9; v += step) { g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(L + w, Y(v)); g.stroke(); g.fillText(fmtAxis(v), L - 8, Y(v)); }
  g.save(); g.translate(13, T + h / 2); g.rotate(-Math.PI / 2); g.textAlign = 'center'; g.fillText('ms at line rate', 0, 0); g.restore();
  if (!rows.length) { g.textAlign = 'center'; g.fillStyle = CC.faint; g.font = '14px system-ui, sans-serif'; g.fillText('A bar appears for each packet size', L + w / 2, T + h / 2); return; }
  const bw = w / Math.max(rows.length, 4);
  rows.forEach((x, i) => {
    const v = val(x), cx = L + bw * i + bw * 0.2;
    g.fillStyle = tc(x.cap_reached ? '#1f8a46' : '#2b5fd9'); g.fillRect(cx, Y(v), bw * 0.6, T + h - Y(v));
    g.fillStyle = CC.text; g.textAlign = 'center'; g.textBaseline = 'bottom'; g.fillText(v ? ms(v) : '', cx + bw * 0.3, Y(v) - 3);
    g.fillStyle = CC.muted; g.textBaseline = 'top'; g.fillText(`${x.size} B`, cx + bw * 0.3, T + h + 8);
  });
}

function drawBars(canvas, rows) {
  const dpr = window.devicePixelRatio || 1, W = canvas.clientWidth, H = canvas.clientHeight;
  if (canvas.width !== W * dpr || canvas.height !== H * dpr) { canvas.width = W * dpr; canvas.height = H * dpr; }
  const g = canvas.getContext('2d'); g.setTransform(dpr, 0, 0, dpr, 0, 0); g.clearRect(0, 0, W, H);
  const L = 52, R = 12, T = 22, B = 34, w = W - L - R, h = H - T - B;
  g.font = '12px system-ui, sans-serif';
  if (!rows.length) {
    g.fillStyle = CC.faint; g.textAlign = 'center'; g.textBaseline = 'middle'; g.font = '14px system-ui, sans-serif';
    g.fillText('A bar appears here for each packet size as the sweep runs', L + w / 2, T + h / 2); return;
  }
  const ymax = Math.max(...rows.map((r) => r.line_gbps)), step = niceStep(ymax * 1.05 / 4), top = step * Math.ceil(ymax * 1.05 / step);
  const Y = (v) => T + h - v / top * h;
  g.strokeStyle = CC.grid; g.fillStyle = CC.muted; g.textAlign = 'right'; g.textBaseline = 'middle';
  for (let v = 0; v <= top + 1e-9; v += step) { g.beginPath(); g.moveTo(L, Y(v)); g.lineTo(L + w, Y(v)); g.stroke(); g.fillText(fmtAxis(v), L - 8, Y(v)); }
  g.save(); g.translate(13, T + h / 2); g.rotate(-Math.PI / 2); g.textAlign = 'center'; g.fillText('Gbit/s', 0, 0); g.restore();
  const slot = w / rows.length, bw = Math.min(56, slot * 0.6);
  rows.forEach((r, i) => {
    const x = L + slot * i + (slot - bw) / 2;
    g.fillStyle = CC.box; g.fillRect(x, Y(r.line_gbps), bw, Y(0) - Y(r.line_gbps));                 // what the line allows
    g.strokeStyle = CC.boxLine; g.strokeRect(x + .5, Y(r.line_gbps) + .5, bw - 1, Y(0) - Y(r.line_gbps) - 1);
    const val = r.best ? r.best.rate / 100 * r.line_gbps : 0;
    g.fillStyle = tc(r.status === 'pass' && r.best && r.best.rate >= 99.99 ? '#1f8a46' : r.status === 'running' ? '#9db5ee' : '#2b5fd9');
    if (val) g.fillRect(x, Y(val), bw, Y(0) - Y(val));
    g.textAlign = 'center'; g.textBaseline = 'bottom'; g.fillStyle = CC.text;
    const lab = r.status === 'blocked' ? 'blocked' : r.status === 'running' ? '…' : r.best ? `${+r.best.rate.toFixed(1)} %` : '0 %';
    g.fillText(lab, x + bw / 2, Math.min(Y(val), Y(r.line_gbps)) - 3);
    g.textBaseline = 'top'; g.fillStyle = CC.muted; g.fillText(`${r.size} B`, x + bw / 2, T + h + 8);
  });
}

const SW_STATUS = {pass: ['pass', '✓ Passed'], loss: ['loss', 'Loses packets'], blocked: ['blocked', 'Nothing got through'],
  running: ['running', 'Testing…'], stopped: ['stopped', 'Stopped']};
function renderSweep() {
  const busyHere = S.test && ['sweep', 'burst', 'rfc2544', 'mac', 'vlan', 'gtpu', 'gtpmtu', 'nat64', 'overlay', 'emu'].includes(S.test.kind) && ['running', 'switching', 'stopping'].includes(S.state);
  const shown = busyHere ? S.test.kind : mtuMode() ? 'gtpmtu' : {burst: 'burst', rfc: 'rfc2544', mac: 'mac', vlan: 'vlan', gtp: 'gtpu', nat64: 'nat64', overlay: 'overlay', emu: 'emu'}[segValue('sweepmode')] || 'sweep';
  $('#sweepChart').parentElement.hidden = $('#sweepLegend').hidden = shown === 'mac' || shown === 'vlan' || shown === 'gtpmtu';
  $('#swSize').parentElement.parentElement.querySelectorAll('.tile').forEach((tl, i) => {      // each mode relabels the tiles
    tl.className = 'tile';
    tl.querySelector('small').textContent = ['Now testing', 'At speed', 'Sent', 'Received'][i];
    tl.querySelector('em').textContent = ['packet size', '% of the line', 'Gbit/s, total', 'Gbit/s, total'][i];
  });
  if (shown === 'mac') { renderMac(S.test && S.test.kind === 'mac' ? S.test : null); return; }
  if (shown === 'vlan') { renderVlan(S.test && S.test.kind === 'vlan' ? S.test : null); return; }
  if (shown === 'burst') { renderBurst(S.test && S.test.kind === 'burst' ? S.test : null); return; }
  if (shown === 'rfc2544') { renderRfc(S.test && S.test.kind === 'rfc2544' ? S.test : null); return; }
  if (shown === 'gtpmtu') { renderMtu(S.test && S.test.kind === 'gtpmtu' ? S.test : null); return; }
  if (shown === 'gtpu') { renderGtp(S.test && S.test.kind === 'gtpu' ? S.test : null); return; }
  if (shown === 'nat64') { renderNat64(S.test && S.test.kind === 'nat64' ? S.test : null); return; }
  if (shown === 'overlay') { renderOverlay(S.test && S.test.kind === 'overlay' ? S.test : null); return; }
  if (shown === 'emu') { renderEmu(S.test && S.test.kind === 'emu' ? S.test : null); return; }
  $('#burstSteps').hidden = true;
  $('#swSize').parentElement.parentElement.querySelectorAll('.tile').forEach((tl, i) => {
    tl.querySelector('small').textContent = ['Now testing', 'At speed', 'Sent', 'Received'][i];
    if (i >= 2) tl.querySelector('em').textContent = 'Gbit/s, total';
  });
  const T = S.test && S.test.kind === 'sweep' ? S.test : null;
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left (estimate)`;
  const cur = T && T.sweep && T.sweep.current, last = T && samples[samples.length - 1];
  const live = T && T.phase === 'running';
  const pairs = T ? dirsOf(T.params.direction, T.params.pairs || [0]) : dirsOf(segValue('sdirection'), selectedPairs('sweep'));
  $('#swSize').textContent = live && cur ? `${cur.size} B` : '–';
  $('#swRate').textContent = live && cur ? `${+cur.rate.toFixed(2)} %` : '–';
  $('#swStep').textContent = live && cur && T.params.method === 'search' ? `of the line · step ${cur.step} of up to ${T.params.max_steps}` : '% of the line';
  $('#swSent').textContent = live && last ? gbps(pairs.reduce((a, [t]) => a + last['tx' + t], 0)) : '–';
  $('#swRecv').textContent = live && last ? gbps(pairs.reduce((a, [, r]) => a + last['rx' + r], 0)) : '–';
  const rows = T && T.sweep ? T.sweep.rows : [];
  drawBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Highest speed without loss'}, {color: '#1f8a46', label: 'Full line rate, no loss'},
    {color: '#c9d0dc', label: pairs.length > 1 ? `Most the ${pairs.length} sending ports can carry together` : `Most the ${lineGbps()}G line can carry at this size`}]);

  const el = $('#sweepResult');
  if (!T || (!rows.length && !T.error)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The sweep could not run', esc(T.error)); return; }
  const p = T.params, fixed = p.method === 'fixed', done = T.phase === 'done';
  let v = '';
  if (done) {
    const fin = rows.filter((r) => r.status !== 'stopped');
    const full = fin.filter((r) => r.status === 'pass' && r.best && r.best.rate >= 100 - p.precision);
    if (!fin.length) v = verdict('warn', '!', 'The sweep was stopped before any size finished', '');
    else if (fin.some((r) => r.status === 'blocked')) v = verdict('bad', '✖', 'Some packet sizes did not get through at all',
      'Usually this means jumbo frames are not enabled on the device (or on a switch on the path) for the large sizes.');
    else if (fixed) v = fin.every((r) => r.status === 'pass') ? verdict('ok', '✔', `No packet loss at ${p.rate} % for any packet size`, '')
      : verdict('bad', '✖', `Some packet sizes lose packets at ${p.rate} %`, 'See the table for which ones.');
    else if (full.length === fin.length) v = verdict('ok', '✔', 'Full line rate for every packet size', 'The device forwarded every size at full speed without losing packets.');
    else v = verdict('warn', '!', `Full line rate for ${full.length} of ${fin.length} packet sizes`,
      'The table shows the highest speed without packet loss for each size. Small packets are usually the hardest for a device.');
    if (T.stopped_by_user) v += `<div class="explain">You stopped this sweep early. Sizes that were not tested are not shown.</div>`;
  }
  const hasLat = rows.some((r) => r.best && r.best.lat_avg != null);
  el.innerHTML = v + `<table>
    <thead><tr><th>Packet size</th><th>${fixed ? 'Speed' : 'Highest speed without loss'}</th><th>Gbit/s</th><th>Million packets/s</th>
      ${fixed ? '<th>Lost</th>' : ''}${hasLat ? '<th>Delay avg / max</th>' : ''}<th class="l">Result</th></tr></thead>
    <tbody>${rows.map((r) => { const b = r.best; let [cls, txt] = SW_STATUS[r.status] || ['waiting', r.status];
      if (r.status === 'pass') [cls, txt] = fixed ? ['pass', '✓ No loss'] : b && b.rate >= 100 - p.precision ? ['pass', '✓ Full line rate'] : ['running', 'Limit found'];
      return `<tr><th>${r.size} B</th><td>${b ? +b.rate.toFixed(2) + ' %' : '–'}</td><td>${b ? gbps(b.gbps) : '–'}</td>
        <td>${b ? b.mpps.toFixed(2) : '–'} <span class="muted">/ ${r.line_mpps.toFixed(2)}</span></td>
        ${fixed ? `<td>${b ? pct(b.loss_pct) : '–'}</td>` : ''}
        ${hasLat ? `<td>${b && b.lat_avg != null ? `${usec(b.lat_avg)} / ${usec(b.lat_max)}` : '–'}</td>` : ''}
        <td class="l"><span class="badge ${cls}">${txt}</span></td></tr>`; }).join('')}</tbody></table>
    <div class="explain"><b>What the numbers mean:</b><ul>
      <li>${fixed ? '<b>Speed</b> is the speed each size was sent at.' : `<b>Highest speed without loss</b> is the fastest speed where ${p.tolerance ? `no more than ${p.tolerance} % of packets were` : 'not a single packet was'} lost, found to within ${p.precision} % of the line.`}
        Speeds are per sending port${pairs.length > 1 ? `, with all ${pairs.length} directions sending at once; Gbit/s and packets/s are totals` : ''}.</li>
      <li><b>Million packets/s</b> shows what the device reached / the most a ${lineGbps()}G line can carry at that size.</li>
      <li>Each step lasted ${p.trial} s, with ${p.flows} flows.</li></ul></div>`;
}

// ------------------------------------------------------------------ MAC address table test
const MAC_STAGE = {control: 'checking that the switch floods', learning: 'teaching the switch', checking: 'checking what it learned', waiting: 'waiting for the switch to forget'};
function renderMac(T) {
  if (T && T.phase === 'running') T = Object.assign({}, T, {elapsed: Date.now() / 1000 - T.started});
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed)} so far · at most about ${secs(Math.max(0, T.duration - T.elapsed))} left`;
  const mc = (T && T.mac) || {}, cur = mc.current, live = T && T.phase === 'running', tr = mc.trials || (T && T.result && T.result.trials) || [];
  const rate = T ? T.params.what === 'rate' : segValue('macwhat') === 'rate';
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const set = (i, label, val, sub) => { tiles[i].querySelector('small').textContent = label; tiles[i].querySelector('b').textContent = val; tiles[i].querySelector('em').textContent = sub; };
  const best = tr.filter((x) => x.passed);
  set(0, 'Step', live && cur ? (cur.step || '–') : '–', live && cur ? MAC_STAGE[cur.stage] || '' : 'of the search');
  if (live && cur && cur.stage === 'waiting') set(1, 'Waiting', secs(Math.max(0, cur.until - Date.now() / 1000)), cur.left ? `the switch still knows ${int(cur.left)}` : 'for the switch to forget');
  else set(1, 'Addresses now', live && cur && cur.n ? int(cur.n) : '–', live && cur && cur.rate ? `at ${int(cur.rate)} per second` : 'in this step');
  set(2, rate ? 'Fastest fully learned' : 'Most fully learned', best.length ? int(Math.max(...best.map((x) => rate ? x.rate : x.n))) : '–', rate ? 'addresses per second, so far' : 'addresses, so far');
  const last = tr[tr.length - 1];
  set(3, 'Last step', last ? `${int(last.learned)}` : '–', last ? `of ${int(last.n)} learned` : 'addresses learned');
  const st = $('#burstSteps');
  st.hidden = !tr.length;
  st.innerHTML = tr.length ? `<table><thead><tr><th>Step</th><th>Addresses</th><th>Rate</th><th>Learned</th><th class="l">Result</th></tr></thead><tbody>
    ${tr.map((x, i) => `<tr><td>${i + 1}</td><td>${int(x.n)}</td><td>${int(x.rate)}/s</td><td>${int(x.learned)}</td>
      <td class="l">${x.passed ? '<span class="badge pass">✓ all learned</span>' : `<span class="badge fail">✖ ${int(x.flooded)} not learned</span>`}</td></tr>`).join('')}</tbody></table>` : '';
  const el = $('#sweepResult');
  if (!T || (T.phase !== 'done' && T.phase !== 'failed')) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The MAC table test could not run', esc(T.error)); return; }
  const sm = T.summary || {}, r = T.result || {};
  const title = sm.status === 'pass' ? (rate ? 'Learned every address at the fastest rate tried' : 'Learned every address tried')
    : sm.status === 'fail' ? 'The switch did not learn all the addresses' : sm.status === 'stopped' ? 'Stopped early'
    : rate ? 'Learning rate found' : 'Table size found';
  el.innerHTML = verdict(sm.status === 'fail' ? 'bad' : sm.status === 'stopped' ? 'warn' : 'ok', sm.status === 'fail' ? '✖' : sm.status === 'stopped' ? '!' : '✔', esc(title), esc(sm.headline || ''))
    + `<div class="explain"><b>How it works:</b> port ${T.params.learn_port} teaches the switch the addresses, then sends one frame to each. The switch drops frames for addresses it learned on that port and floods the rest,
      so whatever arrives at port ${T.params.flood_port} is an address it did not learn. A step passes only if every address was learned.${r.cleanup_s ? ` At the end the test waited ${secs(r.cleanup_s)}, so the switch's table is empty again.` : ''}</div>`;
}

// the VLAN separation test: tiles, a row per VLAN and direction, the verdict
const VL_BADGE = {pass: ['pass', '✓'], warn: ['warn', '!'], fail: ['fail', '✖']};
function vlanTable(r) {
  const rows = r.rows || [];
  const where = (x) => [...(x.elsewhere || []), ...(x.back || [])].map((e) => `${int(e.count)} at port ${e.port} (${esc(e.as)})`).join(', ');
  let o = `<table><thead><tr><th>VLAN</th><th>Direction</th><th>Should</th><th>Sent</th><th>Arrived as expected</th><th>Arrived elsewhere</th><th class="l">Result</th></tr></thead><tbody>
    ${rows.map((x) => `<tr><td>${x.vlan ? x.vlan : 'untagged'}</td><td>${x.tx} → ${x.rx}</td><td>${x.expect === 'pass' ? 'get through' : 'be blocked'}</td><td>${int(x.sent)}</td>
      <td>${x.expect === 'pass' ? int(x.arrived) + (x.untagged ? ` + ${int(x.untagged)} untagged` : '') : '–'}</td><td>${where(x) || (x.expect === 'block' && (x.arrived || x.untagged) ? `${int(x.arrived + x.untagged)} at port ${x.rx}` : '–')}</td>
      <td class="l"><span class="badge ${VL_BADGE[x.status][0]}">${VL_BADGE[x.status][1]}</span> ${esc(x.text)}</td></tr>`).join('')}`;
  for (const h of r.hop || []) {
    o += `<tr><td>${h.native}/${h.target}</td><td>${h.tx} → ${h.rx}</td><td>be blocked (double tag)</td><td>${int(h.sent)}</td><td>–</td><td>${h.hopped ? `${int(h.hopped)} in VLAN ${h.target}` : '–'}</td>
      <td class="l"><span class="badge ${VL_BADGE[h.status][0]}">${VL_BADGE[h.status][1]}</span> ${esc(h.text)}</td></tr>`;
  }
  const hopFix = (r.problems || []).find((x) => x.title.startsWith('VLAN hopping'));
  return o + '</tbody></table>' + (hopFix ? `<p class="help"><b>VLAN hopping:</b> ${esc(hopFix.text)}</p>` : '');
}
function renderVlan(T) {
  progress($('#sweepProg'), T);
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const set = (i, label, val, sub, cls) => { tiles[i].querySelector('small').textContent = label; tiles[i].querySelector('b').textContent = val; tiles[i].querySelector('em').textContent = sub; tiles[i].className = 'tile ' + (cls || ''); };
  const r = (T && T.result && T.result.rows) ? T.result : null, p = T ? T.params : null;
  const nA = p ? p.allowed.length : vlanCount($('#vlAllow').value), nB = p ? p.blocked.length : vlanCount($('#vlBlock').value);
  set(0, 'VLANs', int(nA + nB), `${nA} should get through, ${nB} blocked`);
  set(1, 'Getting through', r ? `${int(r.allowed_ok)} of ${int(r.allowed)}` : '–', 'allowed VLANs, in the same VLAN', r ? (r.allowed_ok === r.allowed ? 'good' : 'bad') : '');
  set(2, 'Leaks', r ? int(r.leaks) : '–', 'VLANs leaking into another', r ? (r.leaks ? 'bad' : 'good') : '');
  set(3, 'Blocked VLANs through', r ? `${int(r.blocked_through)} of ${int(r.blocked)}` : '–', (r && r.hop.length) ? (r.hop.some((h) => h.status === 'fail') ? 'and VLAN hopping works' : 'VLAN hopping blocked') : 'should be 0', r ? (r.blocked_through || r.hop.some((h) => h.status === 'fail') ? 'bad' : 'good') : '');
  const st = $('#burstSteps');
  st.hidden = !r;
  st.innerHTML = r ? vlanTable(r) : '';
  const el = $('#sweepResult');
  if (!T || (T.phase !== 'done' && T.phase !== 'failed')) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The VLAN separation test could not run', esc(T.error)); return; }
  const sm = T.summary || {};
  const title = {pass: 'The VLANs are kept apart', fail: 'The VLANs are not kept apart', warn: 'No leaks, but check the notes', stopped: 'Stopped early'}[sm.status] || 'Done';
  el.innerHTML = verdict(sm.status === 'fail' ? 'bad' : sm.status === 'pass' ? 'ok' : 'warn', sm.status === 'fail' ? '✖' : sm.status === 'pass' ? '✔' : '!', esc(title), esc(sm.headline || ''))
    + `<div class="explain"><b>How it works:</b> each port sent 20 broadcasts and 20 frames to the other port in every VLAN, slowly, and both ports captured what arrived.
      Every frame carries a mark saying who sent it and in which VLAN, so a frame that comes out in another VLAN is caught. ${T.result && T.result.capture ? `<a href="/api/results/${encodeURIComponent(T.id)}/capture.pcap">Download the capture</a> (${int(T.result.capture.count)} frames, opens in Wireshark).` : ''}</div>`;
}

// ------------------------------------------------------------------ templates
// A template keeps kind + params (what runs) and a snapshot of the form (to fill it in again): every field with an id,
// every button group, and the lists kept in variables (packet sizes, mix, QoS classes, Y.1564 services, port pairs).
const TPL_TAB = {stlForm: 'stl', sweepForm: 'sweep', astfForm: 'astf', suiteForm: 'suite', soakForm: 'soak', routeForm: 'route'};
let TPLS = [];
function formSnap(formId) {
  const f = $('#' + formId), t = TPL_TAB[formId], fields = {}, segs = {};
  $$('input[id], select[id], textarea[id]', f).forEach((e) => { if (e.type !== 'file') fields[e.id] = e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value; });
  $$('.seg[data-name], .cards[data-name]', f).forEach((g) => { const b = $('.on', g); if (b) segs[g.dataset.name] = b.dataset.v; });
  const state = {pairs: pairSel[t] || null};
  if (t === 'stl') Object.assign(state, {mix: mixRows(), qos: qosClasses.map((c) => ({...c})), y: yServices.map((c) => ({...c}))});
  if (t === 'sweep') state.sizes = sweepSizes.map((x) => ({...x}));
  return {tab: t, form: formId, fields, segs, state};
}
const tplSleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function formLoad(snap) {
  const f = $('#' + snap.form);
  setTab(snap.tab);
  const groups = Object.entries(snap.segs || {}).sort(([a], [b]) => ($(`[data-name="${b}"]`, f)?.classList.contains('cards') ? 1 : 0) - ($(`[data-name="${a}"]`, f)?.classList.contains('cards') ? 1 : 0));
  for (const [name, v] of groups) {                     // the mode cards first: they show and hide the other fields
    const b = $(`[data-name="${name}"] [data-v="${CSS.escape(v)}"]`, f);
    if (b && !b.classList.contains('on')) b.click();
  }
  const st = snap.state || {};
  if (st.mix && st.mix.length) setMixRows(st.mix);
  if (st.qos) { qosClasses = st.qos.map((c) => ({...c})); drawQos(); }
  if (st.y) { yServices = st.y.map((c) => ({...c})); drawY(); }
  if (st.sizes) { sweepSizes = st.sizes.map((x) => ({...x})); drawSizeChips(); }
  pairSel[snap.tab] = st.pairs ? st.pairs.filter((k) => k < npairs()) : null;
  if (pairSel[snap.tab] && (!pairSel[snap.tab].length || pairSel[snap.tab].length === npairs())) pairSel[snap.tab] = null;
  pairSig = ''; renderPairChips();
  const missing = [], until = Date.now() + 3000;
  for (const [id, v] of Object.entries(snap.fields || {})) {
    const e = document.getElementById(id);
    if (!e || !f.contains(e)) continue;
    if (e.tagName === 'SELECT' && ![...e.options].some((o) => o.value === v)) {
      // a list that fills in later (capture files): wait for it, if it is shown, sharing 3 s in all
      while (e.offsetParent && Date.now() < until && ![...e.options].some((o) => o.value === v)) await tplSleep(100);
      if (![...e.options].some((o) => o.value === v)) { if (e.offsetParent) missing.push(id); continue; }
    }
    if (e.type === 'checkbox' || e.type === 'radio') { if (e.checked !== v) { e.checked = v; e.dispatchEvent(new Event('change', {bubbles: true})); } }
    else if (e.value !== v) { e.value = v; e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); }
  }
  updateEstimate(); updateRateHelp(); updateSuitePlan(); render();
  return missing;
}
async function loadTemplates() {
  try { TPLS = await api('/api/templates'); } catch (x) { $('#tplList').innerHTML = `<p class="formmsg">${esc(x.message)}</p>`; return; }
  renderTemplates();
}
function renderTemplates() {
  const q = $('#tplSearch').value.trim().toLowerCase();
  const rows = TPLS.filter((t) => !q || [t.name, t.note, t.title, t.device, KIND_NAME[t.kind]].join(' ').toLowerCase().includes(q));
  const used = (t) => t.used ? `used ${dt(t.used)}${t.runs > 1 ? `, ${t.runs} times` : ''}` : 'not used yet';
  if (!TPLS.length) { $('#tplList').innerHTML = '<p class="empty">No templates yet. Set up a test, then press <b>📋 Save as template…</b> next to its Start button.</p>'; return; }
  $('#tplList').innerHTML = `<table class="res tpl"><thead><tr><th>Name</th><th>Test</th><th>Device</th><th></th></tr></thead><tbody>
    ${rows.map((t) => `<tr data-id="${esc(t.id)}"><td><b>${esc(t.name)}</b>${t.note ? `<small>${esc(t.note)}</small>` : ''}<small class="muted">${used(t)}</small></td>
      <td>${esc(KIND_NAME[t.kind] || t.kind)}<small>${esc((t.title || '').replace(/^[^:]*: /, ''))}${t.duration ? ` · about ${secs(t.duration)}` : ''}</small></td>
      <td>${t.device ? esc(t.device) : `<span class="muted" title="Runs on the device named at the top of the page">the page's device</span>`}</td>
      <td class="act tplact">${t.form ? '<button type="button" class="linkbtn" data-a="load" title="Fill in the form with these settings, to check or change them before starting">Fill in form</button>' : ''}
        <button type="button" class="linkbtn" data-a="run" title="Start this test now">▶ Run</button>
        <button type="button" class="linkbtn" data-a="queue" title="Run it after the tests that are running or waiting">＋ Queue</button>
        <button type="button" class="linkbtn" data-a="sched" title="Run it later or regularly">🕑 Schedule</button>
        <button type="button" class="linkbtn" data-a="rename">Rename</button>
        <button type="button" class="linkbtn del" data-a="del">Delete</button></td></tr>`).join('')}</tbody></table>`;
}
$('#btnTpl').onclick = () => { $('#tplMsg').textContent = ''; $('#dlgTpl').showModal(); loadTemplates(); };
$('#tplSearch').addEventListener('input', renderTemplates);
$('#tplList').addEventListener('click', async (e) => {
  const b = e.target.closest('button[data-a]'); if (!b) return;
  const t = TPLS.find((x) => x.id === b.closest('tr').dataset.id); if (!t) return;
  const msg = $('#tplMsg'); msg.textContent = ''; msg.classList.remove('ok');
  const dev = {device: $('#devName').value.trim(), version: $('#devVersion').value.trim()};
  try {
    if (b.dataset.a === 'load') {
      if (S && S.test && ['running', 'switching', 'stopping'].includes(S.state)) throw new Error('A test is running: wait until it ends, then fill in the form.');
      $('#dlgTpl').close();
      if (t.device && t.device !== dev.device) { $('#devName').value = t.device; $('#devName').dispatchEvent(new Event('input', {bubbles: true})); }
      const missing = await formLoad(t.form);
      const m = $('#' + TPL_TAB[t.form.form].replace(/^/, '') + 'Msg');
      if (m) { m.textContent = `Filled in from the template "${t.name}"${missing.length ? ' (some choices no longer exist, such as a deleted capture file: check them)' : ''}. Check the settings, then start.`; m.classList.toggle('ok', !missing.length); }
      $('#' + t.form.form).scrollIntoView({behavior: 'smooth', block: 'start'});
    } else if (b.dataset.a === 'run') {
      if (!confirm(`Start "${t.name}" now${t.device || dev.device ? ` on ${t.device || dev.device}` : ''}?`)) return;
      await api(`/api/templates/${encodeURIComponent(t.id)}/run`, dev);
      $('#dlgTpl').close(); samples = []; testId = null; setTab(TPL_TAB[(t.form || {}).form] || PANEL_OF[t.kind] || tab); poll();
    } else if (b.dataset.a === 'queue') {
      const it = await api(`/api/templates/${encodeURIComponent(t.id)}/queue`, dev);
      msg.textContent = `"${t.name}" added to the queue as number ${it.position} in line.`; msg.classList.add('ok'); poll(); loadTemplates();
    } else if (b.dataset.a === 'sched') {
      $('#dlgTpl').close();
      openSched({kind: t.kind, params: t.params, device: t.device || dev.device, version: t.device && t.device !== dev.device ? '' : dev.version, title: t.title});
      $('#sName').value = t.name;
    } else if (b.dataset.a === 'rename') {
      const name = prompt('New name for the template', t.name); if (name == null) return;
      const note = prompt('Note (optional)', t.note || ''); if (note == null) return;
      await api(`/api/templates/${encodeURIComponent(t.id)}/rename`, {name, note}); loadTemplates();
    } else if (b.dataset.a === 'del') {
      if (!confirm(`Delete the template "${t.name}"? Results and schedules made from it stay.`)) return;
      await api(`/api/templates/${encodeURIComponent(t.id)}/delete`, {}); loadTemplates();
    }
  } catch (x) { msg.textContent = x.message; }
});
let tplJob = null;
$$('.tplbtn').forEach((b) => b.onclick = () => {
  const form = b.dataset.form, got = grabSettings(form);
  if (!got) return;                                   // the form showed what is wrong
  tplJob = {...got, form: formSnap(form)};
  const dev = $('#devName').value.trim();
  $('#tsWhat').textContent = `${KIND_NAME[got.kind] || got.kind}: every setting of this form.`;
  $('#tsName').value = ''; $('#tsNote').value = ''; $('#tsMsg').textContent = '';
  $('#tsDevRow').hidden = !dev; $('#tsDevName').textContent = dev; $('#tsDev').checked = false;
  $('#dlgTplSave').showModal(); $('#tsName').focus();
});
$('#tplSaveForm').addEventListener('submit', async (e) => {
  if (e.submitter && e.submitter.value === 'cancel') return;
  e.preventDefault();
  const body = {...tplJob, name: $('#tsName').value.trim(), note: $('#tsNote').value.trim(), device: $('#tsDev').checked ? $('#devName').value.trim() : ''};
  try {
    try { await api('/api/templates', body); }
    catch (x) {
      if (!/already exists/.test(x.message) || !confirm(`${x.message}. Replace it with these settings?`)) throw x;
      await api('/api/templates', {...body, replace: true});
    }
    $('#dlgTplSave').close();
    const m = $('#' + TPL_TAB[tplJob.form.form] + 'Msg');
    if (m) { m.textContent = `Saved as the template "${body.name}". Find it under 📋 Templates at the top.`; m.classList.add('ok'); }
  } catch (x) { $('#tsMsg').textContent = x.message; }
});

// ------------------------------------------------------------------ device name
$('#devName').value = localStorage.getItem('device') || '';
$('#devName').addEventListener('input', () => localStorage.setItem('device', $('#devName').value));
$('#devVersion').value = localStorage.getItem('version') || '';
$('#devVersion').addEventListener('input', () => localStorage.setItem('version', $('#devVersion').value));

let lastSavedId = null, resLoaded = false, results = [], resPicked = new Set();
function savedLine(el, T) {
  if (!el || el.hidden || !T || !T.saved || $('.saved', el)) return;
  el.insertAdjacentHTML('beforeend', captureNote(T) + regressionNote(T.regression, T.version) + `<div class="saved">✓ Saved${T.device ? ` for <b>${esc(T.device)}</b>${T.version ? ` (${esc(T.version)})` : ''}` : ''}.
    <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the report</a> to print it, save it as PDF or add notes.</div>`);
}
// what the packet capture after a failed test found (details in the report)
function captureNote(T) {
  const c = T.capture;
  if (!c) return '';
  if (c.error) return `<div class="capnote"><b>Packet capture after the test:</b> ${esc(c.error)}</div>`;
  const f = c.findings || [], shown = f.filter((x) => x.status !== 'info').slice(0, 4);
  const list = shown.length ? shown : f.slice(0, 2);
  const ic = {ok: '✔', fail: '✖', warn: '!', info: 'i'};
  return `<div class="capnote"><b>Why? A few packets at a low rate after the test</b>
    <span class="muted">(${int(c.per_dir)} per direction at ${int(c.rate_pps)} packets/s, captured on the test's ports)</span>
    <ul>${list.map((x) => `<li class="${esc(x.status)}"><span>${ic[x.status] || 'i'}</span><div><b>${esc(x.title)}</b>${x.text ? `<br><small>${esc(x.text)}</small>` : ''}</div></li>`).join('')}</ul>
    ${f.length > list.length ? `${f.length - list.length} more in the report. ` : ''}<a href="/api/results/${encodeURIComponent(T.id)}/capture.pcap">Download the capture</a> (${int(c.count)} packets, opens in Wireshark)</div>`;
}
const changeText = (c) => {
  const u = c.unit === '%' ? ' %' : c.unit ? ' ' + c.unit : '', f = (v) => Number.isInteger(v) ? int(v) : (+v).toLocaleString('en-US', {maximumFractionDigits: Math.abs(v) < 0.01 ? 6 : 3});
  return `${esc(c.label)}: ${f(c.old)}${u} → <b>${f(c.new)}${u}</b>${c.pct != null && c.unit !== '%' ? ` (${c.pct > 0 ? '+' : ''}${c.pct.toFixed(0)} %)` : ''}`;
};
function regressionNote(rg, ver) {
  if (!rg) return '';
  const when = new Date(rg.started * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
  const vtxt = (rg.version || ver) && rg.version !== ver ? `, version ${esc(rg.version || '?')} → ${esc(ver || '?')}` : '';
  const link = `<a href="/report?ids=${encodeURIComponent(rg.id)},${encodeURIComponent(S.test.id)}" target="_blank">Compare the two</a>`;
  if (rg.worse.length) return `<div class="regress worse"><b>▼ Worse than the previous same test of this device</b> (${when}${vtxt}):<ul>${rg.worse.map((c) => `<li>${changeText(c)}</li>`).join('')}</ul>${rg.better.length ? `Better: ${rg.better.map(changeText).join('; ')}. ` : ''}${link}</div>`;
  return `<div class="regress better"><b>▲ Better than the previous same test of this device</b> (${when}${vtxt}): ${rg.better.map(changeText).join('; ')}. ${link}</div>`;
}
const STATUS_TEXT = {pass: '✔ Passed', fail: '✖ Failed', warn: '! Check', info: 'Measured', error: '✖ Could not run', stopped: '■ Stopped', running: 'Running', waiting: 'Waiting', skipped: 'Not run'};
const STATUS_ICON = {pass: '✔', fail: '✖', warn: '!', info: 'i', error: '✖', stopped: '■', skipped: '–'};

// ------------------------------------------------------------------ test suites
let suitePlan = null, planTimer = null;
function suiteParams() {
  return {suite: segValue('suite'), pairs: selectedPairs('suite'), direction: segValue('udirection'),
    expect_gbps: $('#expGbps').value || null, expect_cps: $('#expCps').value || null, jumbo: $('#suiteJumbo').checked,
    max_loss_pct: $('#maxLoss').value || 0, client_range: $('#crange').value.trim(), server_range: $('#srange').value.trim()};
}
function updateSuitePlan() {
  const p = suiteParams();
  $('#expBox').hidden = p.suite !== 'firewall';
  $('#jumboBox').hidden = p.suite !== 'switch';
  if (S && S.suites && S.suites[p.suite]) $('#suiteDesc').textContent = S.suites[p.suite].desc;
  clearTimeout(planTimer);
  planTimer = setTimeout(async () => {
    const q = new URLSearchParams({suite: p.suite, direction: p.direction, pairs: p.pairs.join(','), jumbo: p.jumbo ? '1' : '',
      expect_gbps: p.expect_gbps || '', expect_cps: p.expect_cps || '', max_loss_pct: p.max_loss_pct || ''});
    try { suitePlan = await api('/api/plan?' + q); $('#suiteMsg').textContent = ''; }
    catch (x) { suitePlan = null; $('#suiteMsg').textContent = x.message; }
    renderSuitePlan(); renderSuite();
  }, 250);
}
['#expGbps', '#expCps', '#maxLoss', '#suiteJumbo'].forEach((q) => $(q).addEventListener('input', updateSuitePlan));
function renderSuitePlan() {
  const steps = suitePlan ? suitePlan.steps : [];
  $('#suitePlan').innerHTML = steps.map((st, i) => `<li><span class="ic">${i + 1}</span><span>${esc(st.name)}</span><span class="t">about ${secs(st.duration)}</span></li>`).join('');
  $('#suiteTime').textContent = suitePlan ? `About ${secs(suitePlan.duration)} in total, including switching between test types.` : '';
}
$('#suiteForm').onsubmit = async (e) => { e.preventDefault(); await startTest('suite', suiteParams(), $('#suiteMsg')); };

function renderSuite() {
  const T = S && S.test && S.test.kind === 'suite' ? S.test : null;
  const steps = T ? T.suite.steps : [];
  const cur = T ? T.suite.current : null, live = T && T.phase !== 'done' && T.phase !== 'failed';
  $('#suiteSteps').innerHTML = steps.map((st, i) => {
    if (!live && st.status === 'waiting') st = Object.assign({}, st, {status: 'skipped'});
    const sub = st.status === 'running' ? esc(S.message) : st.summary ? esc(st.summary.headline) : st.status === 'waiting' ? `about ${secs(st.duration)}` : '';
    return `<li class="${st.status}"><span class="ic">${STATUS_ICON[st.status] || i + 1}</span><span>${esc(st.name)}<small>${sub}</small></span>
      <span class="t">${STATUS_TEXT[st.status] || ''}</span></li>`;
  }).join('') || '<li class="waiting"><span class="ic">i</span><span>Pick a suite and press Start. The steps appear here as they run.</span><span></span></li>';
  // progress over the whole suite
  const prog = $('#suiteProg');
  if (live) {
    const doneT = steps.reduce((a, st, i) => a + (i < (cur == null ? steps.length : cur) ? st.duration : 0), 0);
    const curT = cur != null ? Math.min(steps[cur].duration, steps[cur].elapsed || 0) : 0;
    const frac = Math.min(1, (doneT + curT) / Math.max(1, T.duration));
    prog.hidden = false; $('div', prog).style.width = (frac * 100) + '%';
    $('span', prog).textContent = S.state === 'switching' ? 'Switching the traffic engine… (about 15 seconds)' : cur != null ? `Step ${cur + 1} of ${steps.length}` : 'Preparing…';
    $('#uLeft').textContent = secs(Math.max(0, T.duration - (Date.now() / 1000 - T.started)));
  } else { prog.hidden = true; $('#uLeft').textContent = '–'; }
  $('#uStep').textContent = T && cur != null ? `${cur + 1} / ${steps.length}` : '–';
  $('#uStepSub').textContent = T && cur != null ? steps[cur].kind === 'astf' ? 'real connections' : 'packets' : 'of the suite';
  // live numbers of the current step
  const ps = T ? (T.params.pairs || [0]) : selectedPairs('suite');
  const ports = ps.flatMap((k) => [2 * k, 2 * k + 1]);
  const sum = (s, key) => ports.reduce((a, p) => a + (s[key + p] || 0), 0);
  const sm = T ? samples : [], last = sm[sm.length - 1];
  rateTile($('#uSent'), last && sum(last, 'tx'), last && sum(last, 'txp'), !!(live && last));
  rateTile($('#uRecv'), last && sum(last, 'rx'), last && sum(last, 'rxp'), !!(live && last));
  const user = [{color: '#2b5fd9', pts: sm.map((s) => [s.t, sum(s, rk('tx'))])}, {color: '#2b5fd9', dash: true, pts: sm.map((s) => [s.t, sum(s, rk('rx'))])}];
  drawChart($('#suiteChart'), user, T && cur != null ? steps[cur].duration : 30, rateAxis(user));
  legend($('#suiteLegend'), [{color: '#2b5fd9', label: 'Sent (current step)'}, {color: '#2b5fd9', dash: true, label: 'Received'}]);
  // final result
  const el = $('#suiteResult');
  if (!T || live) { el.hidden = true; return; }
  el.hidden = false;
  const sumy = T.summary || {status: T.error ? 'error' : 'stopped', headline: T.error || ''};
  const cls = {pass: 'ok', fail: 'bad', error: 'bad'}[sumy.status] || 'warn';
  const icon = {pass: '✔', fail: '✖', error: '✖'}[sumy.status] || '!';
  const title = {pass: 'The device passed the suite', fail: 'The device did not pass every step', error: 'The suite could not run',
    stopped: 'The suite was stopped early', warn: 'Passed, with remarks'}[sumy.status] || 'Suite finished';
  el.innerHTML = verdict(cls, icon, title, esc(T.error || sumy.headline)) + (T.saved ? `<div class="saved">✓ Saved${T.device ? ` for <b>${esc(T.device)}</b>` : ''}.
    <a class="primary btnlink" href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the full report</a></div>` : '');
}

// ------------------------------------------------------------------ saved results
async function loadResults() {
  try { results = await api('/api/results'); resLoaded = true; } catch (x) { $('#resList').innerHTML = `<p class="formmsg">${esc(x.message)}</p>`; return; }
  renderResults();
}
const KIND_NAME = {y1564: 'Y.1564 service test', rfc2544: 'RFC 2544', failover: 'Failover', replay: 'Replay', qos: 'Priority (QoS)', stl: 'Traffic blast', sweep: 'Packet size sweep', astf: 'Realistic traffic', suite: 'Test suite', cpsmax: 'Connection limit', concmax: 'Connection limit', rfc9411: 'Firewall benchmark (RFC 9411)', soak: 'Long test', burst: 'Burst / buffer test', mac: 'MAC address table', vlan: 'VLAN separation', gtpu: 'GTP-U (mobile)', gtpmtu: 'GTP-U MTU', nat64: 'NAT64 / 464XLAT', overlay: 'Overlay tunnels', emu: 'Emulated clients', routing: 'Routing (BGP / OSPF)'};
function renderResults() {
  const q = $('#resSearch').value.trim().toLowerCase();
  const when = (t) => new Date(t * 1000).toLocaleString([], {year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
  const rows = results.filter((r) => !q || [r.device, r.version, r.title, r.headline, when(r.started), KIND_NAME[r.kind]].join(' ').toLowerCase().includes(q));
  resPicked.forEach((id) => { if (!results.some((r) => r.id === id)) resPicked.delete(id); });
  $('#resCount').textContent = results.length ? `${rows.length} of ${results.length} results` : '';
  $('#btnCompare').disabled = resPicked.size < 2;
  $('#btnCompare').textContent = resPicked.size >= 2 ? `Compare the ${resPicked.size} selected` : 'Compare: tick 2 to 20 results';
  if (!results.length) { $('#resList').innerHTML = '<p class="empty">No results yet. Run a test and it shows up here when it ends.</p>'; return; }
  const tickable = rows.slice(0, CMP_MAX), allOn = tickable.length > 1 && tickable.every((r) => resPicked.has(r.id));
  $('#resList').innerHTML = `<table class="res"><thead><tr><th><input type="checkbox" id="resAll" ${allOn ? 'checked' : ''} title="Tick the newest ${CMP_MAX} results shown (search first to pick one device or test)" aria-label="Tick the results shown"></th><th>When</th><th>Device</th><th>Test</th><th>Result</th><th></th></tr></thead><tbody>
    ${rows.map((r) => `<tr><td><input type="checkbox" data-id="${esc(r.id)}" ${resPicked.has(r.id) ? 'checked' : ''} aria-label="Select for compare"></td>
      <td class="when">${when(r.started)}<small>${secs(Math.round((r.ended || r.started) - r.started))}</small></td>
      <td>${r.device ? esc(r.device) : '<span class="muted">–</span>'}${r.version ? ` <span class="muted">${esc(r.version)}</span>` : ''}${r.notes ? `<small>${esc(r.notes.slice(0, 80))}${r.notes.length > 80 ? '…' : ''}</small>` : ''}</td>
      <td><b>${KIND_NAME[r.kind] || esc(r.kind)}</b><small>${esc((r.title || '').replace(/^[^:]*: /, ''))}</small></td>
      <td><span class="badge ${r.status}">${STATUS_TEXT[r.status] || esc(r.status)}</span>${r.vs_prev && r.vs_prev.worse ? ` <a class="badge worse" href="/report?ids=${encodeURIComponent(r.vs_prev.id)},${encodeURIComponent(r.id)}" target="_blank" title="Compare with the previous same test of this device">▼ worse than last time</a>` : r.vs_prev && r.vs_prev.better ? ` <span class="badge better">▲ better than last time</span>` : ''}${r.targets ? (r.targets.missed ? ` <span class="badge worse" title="Targets set for this device">✖ misses ${r.targets.missed} target${r.targets.missed > 1 ? 's' : ''}</span>` : ` <span class="badge better" title="Targets set for this device">✔ meets targets</span>`) : ''}<small>${esc(r.headline || '')}</small></td>
      <td class="act"><a href="/report?id=${encodeURIComponent(r.id)}" target="_blank">Report</a>${r.vs_prev ? `<a href="/report?like=${encodeURIComponent(r.id)}" target="_blank" title="This test of this device over time: up to ${CMP_MAX} runs side by side, with trends">History</a>` : ''}<button class="linkbtn del" data-del="${esc(r.id)}">Delete</button></td></tr>`).join('')}
    </tbody></table>`;
}
$('#resSearch').addEventListener('input', renderResults);
const CMP_MAX = 20;
$('#resList').addEventListener('change', (e) => {
  if (e.target.id === 'resAll') {
    const ids = [...document.querySelectorAll('#resList tbody input[data-id]')].slice(0, CMP_MAX).map((x) => x.dataset.id);
    resPicked.clear();
    if (e.target.checked) ids.forEach((id) => resPicked.add(id));
    renderResults();
    return;
  }
  const id = e.target.dataset.id; if (!id) return;
  if (e.target.checked) resPicked.add(id); else resPicked.delete(id);
  if (resPicked.size > CMP_MAX) { resPicked.delete([...resPicked][0]); }
  renderResults();
});
$('#resList').addEventListener('click', async (e) => {
  const id = e.target.dataset && e.target.dataset.del; if (!id) return;
  const r = results.find((x) => x.id === id);
  if (!confirm(`Delete this result?\n\n${r ? r.title : id}\n\nThis cannot be undone.`)) return;
  try { await api(`/api/results/${encodeURIComponent(id)}/delete`, {}); resPicked.delete(id); loadResults(); } catch (x) { alert(x.message); }
});
$('#btnVersions').onclick = () => window.open('/versions', '_blank');
$('#btnCompare').onclick = () => { const ids = [...resPicked]; if (ids.length >= 2) window.open(`/report?ids=${ids.map(encodeURIComponent).join(',')}`, '_blank'); };

// ------------------------------------------------------------------ polling
let polling = false;
async function poll() {
  if (polling) return; polling = true;
  try {
    const st = await api('/api/status?since=' + since);
    const id = st.test ? `${st.test.started}:${st.test.epoch || 0}` : null;
    if (id !== testId) { samples = []; testId = id; }
    if (st.samples.length) samples = samples.concat(st.samples);
    since = st.next;
    const first = !S; S = st;
    if (st.role === 'viewer' && !document.body.classList.contains('ro')) setReadOnly();
    if (first && st.test && ['qos', 'failover', 'replay', 'y1564'].includes(st.test.kind)) {
      $$('[data-name="stlmode"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === st.test.kind)); syncStlMode();
    }
    if (first && st.test && ['burst', 'rfc2544', 'mac', 'vlan', 'gtpu', 'gtpmtu', 'nat64', 'overlay', 'emu'].includes(st.test.kind)) {
      const v = {burst: 'burst', rfc2544: 'rfc', mac: 'mac', vlan: 'vlan', gtpu: 'gtp', gtpmtu: 'gtp', nat64: 'nat64', overlay: 'overlay', emu: 'emu'}[st.test.kind];
      $$('[data-name="sweepmode"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === v));
      if (v === 'gtp') $$('[data-name="gtptest"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === (st.test.kind === 'gtpmtu' ? 'mtu' : 'speed')));
    }
    if (first && st.test && ['cpsmax', 'concmax', 'rfc9411'].includes(st.test.kind)) {
      $$('[data-name="astfmode"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === st.test.kind)); syncAstfMode();
    }
    if (first && st.test && st.test.kind === 'routing') {
      const q = st.test.params || {};
      $$('[data-name="rtest"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === (q.test || 'scale')));
      $$('[data-name="rproto"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === (q.protocol || 'bgp')));
      $$('[data-name="ripver"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === String(q.ipver || 4)));
    }
    if (first) { updateSuitePlan(); syncAstfMode(); syncTraffic(); syncSoak(); syncSweepMode(); if (st.role !== 'viewer') loadAlerts(); setTab(localStorage.getItem('tab') || (st.test ? PANEL_OF[st.test.kind] : null) || st.mode || 'stl'); updateRateHelp(); }
    else render();
  } catch (x) {
    if (S) { S.state = 'offline'; S.message = 'Cannot reach the web server'; render(); }
  } finally { polling = false; }
}
window.addEventListener('resize', render);
document.addEventListener('themechange', () => { themeColors(); render(); });
poll(); setInterval(poll, 1000);

// ------------------------------------------------------------------ backup, restore, cleanup
const mb = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${(b / 1e6).toFixed(1)} MB`;
const dshort = (t) => new Date(t * 1000).toLocaleDateString([], {year: 'numeric', month: 'short', day: 'numeric'});
async function loadBackup() {
  const h = await api('/api/housekeeping');
  $('#bkInfo').innerHTML = `${h.results.toLocaleString('en-US')} saved result${h.results === 1 ? '' : 's'} (${mb(h.results_bytes)})${h.oldest ? `, the oldest from ${esc(dshort(h.oldest))}` : ''}. Free disk space on the tester: ${mb(h.disk_free)}.`;
  $('#hkMonths').value = String(h.keep_months); $('#hkMax').value = h.max_results;
  $('#hkNote').innerHTML = (h.keep_months ? `Results older than ${h.keep_months} months are deleted once an hour.` : 'Results are kept until there are more than the maximum; then the oldest are deleted.') +
    (h.last && h.last.time && h.last.deleted ? ` Last cleanup deleted ${h.last.deleted}.` : '');
}
$('#btnBackup').onclick = () => { $('#bkMsg').textContent = ''; $('#bkPreview').hidden = true; $('#bkFile').value = ''; loadBackup().catch((x) => $('#bkMsg').textContent = x.message); $('#dlgBackup').showModal(); };
$('#bkDownload').onclick = () => { location.href = '/api/backup?results=' + ($('#bkResults').checked ? '1' : '0'); };
$('#hkMonths').onchange = async () => {
  const m = +$('#hkMonths').value, cut = Date.now() / 1000 - m * 30.44 * 86400;
  const n = m ? (await api('/api/results')).filter((r) => r.started < cut).length : 0;
  $('#hkNote').innerHTML = n ? `<span class="warntxt">Saving deletes ${n} result${n > 1 ? 's' : ''} older than ${m} months right away.</span> Download a backup first if you may need them.` : (m ? `Nothing is older than ${m} months yet.` : 'Results are kept until there are more than the maximum.');
};
$('#hkSave').onclick = async () => {
  try {
    const m = +$('#hkMonths').value;
    if (m && /deletes/.test($('#hkNote').textContent) && !confirm($('#hkNote').textContent.split('.')[0] + '. Continue?')) return;
    const h = await api('/api/housekeeping', {keep_months: m, max_results: +$('#hkMax').value});
    await loadBackup();
    $('#bkMsg').textContent = '✓ Saved' + (h.last && h.last.deleted ? `; ${h.last.deleted} old result${h.last.deleted > 1 ? 's' : ''} deleted.` : '.');
  } catch (x) { $('#bkMsg').textContent = x.message; }
};
$('#bkFile').onchange = () => {
  const f = $('#bkFile').files[0];
  if (!f) return;
  const box = $('#bkPreview'); box.hidden = false; box.innerHTML = '<p class="help">Uploading and checking the file… <b id="bkPct">0 %</b></p>';
  const x = new XMLHttpRequest();
  x.open('POST', '/api/restore/upload'); x.setRequestHeader('Content-Type', 'application/gzip');
  x.upload.onprogress = (e) => { if (e.lengthComputable && $('#bkPct')) $('#bkPct').textContent = Math.round(100 * e.loaded / e.total) + ' %'; };
  x.onerror = () => { box.innerHTML = '<p class="warntxt">The upload failed.</p>'; };
  x.onload = () => {
    let j = {}; try { j = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
    if (x.status !== 200) { box.innerHTML = `<p class="warntxt">${esc(j.error || 'The upload failed (' + x.status + ')')}</p>`; return; }
    const other = j.host && j.host !== (S && S.host);
    box.innerHTML = `<div class="bkbox">
      <p>Backup from <b>${esc(j.host || '?')}</b>, made ${esc(j.created ? new Date(j.created * 1000).toLocaleString() : '?')}${j.version ? ` (version ${esc(j.version)})` : ''}.</p>
      <label class="check"><input type="checkbox" id="bkTakeRes" ${j.results_new ? 'checked' : 'disabled'}> Add its results: <b>${j.results_new}</b> new${j.results_here ? `, ${j.results_here} already here (kept as they are)` : ''}</label>
      ${j.settings.map((s) => `<label class="check"><input type="checkbox" class="bkSet" value="${esc(s.file)}" ${s.file === 'ports.json' && other ? '' : 'checked'}> Replace: ${esc(s.name)}${s.file === 'ports.json' && other ? ' <span class="help">(only if this tester is cabled the same way)</span>' : ''}</label>`).join('')}
      <p class="help">Results on this tester are never deleted by a restore. Ticked settings replace the ones here. The tester restarts afterwards (a few seconds).</p>
      <div class="row"><button type="button" class="primary" id="bkApply">Restore</button></div></div>`;
    $('#bkApply').onclick = async () => {
      const sets = [...document.querySelectorAll('.bkSet:checked')].map((c) => c.value), res = $('#bkTakeRes').checked;
      if (!res && !sets.length) { $('#bkMsg').textContent = 'Tick at least one thing to restore.'; return; }
      if (!confirm(`Restore ${res ? j.results_new + ' results' : 'no results'}${sets.length ? ' and replace ' + sets.length + ' setting' + (sets.length > 1 ? 's' : '') : ''}? The tester restarts afterwards.`)) return;
      try {
        const r = await api('/api/restore/apply', {results: res, settings: sets});
        box.innerHTML = `<p><b>✓ Restored.</b> ${r.added} result${r.added === 1 ? '' : 's'} added${r.replaced.length ? '; replaced: ' + esc(r.replaced.join(', ')) : ''}. The tester is restarting…</p>`;
        await new Promise((ok) => setTimeout(ok, 4000));
        for (let i = 0; i < 60; i++) {
          try { const s = await fetch('/api/status'); if (s.ok) { location.reload(); return; } } catch (e) { /* still restarting */ }
          await new Promise((ok) => setTimeout(ok, 1000));
        }
        location.reload();
      } catch (e) { $('#bkMsg').textContent = e.message; }
    };
  };
  x.send(f);
};

// ------------------------------------------------------------------ priority (QoS) test
const QOS_PRESETS = {
  voice_video: [{name: 'Voice', dscp: 46, size: 128, rate: 2, priority: true}, {name: 'Video', dscp: 34, size: 1024, rate: 18, priority: true},
    {name: 'Normal traffic', dscp: 0, size: 'imix', rate: 80, priority: false}],
  voice: [{name: 'Voice', dscp: 46, size: 128, rate: 5, priority: true}, {name: 'Normal traffic', dscp: 0, size: 'imix', rate: 95, priority: false}],
};
let qosClasses = QOS_PRESETS.voice_video.map((c) => ({...c}));
const QOS_SIZES = [64, 128, 256, 512, 1024, 1518, 'imix'];
function drawQos() {
  $('#qosRows').innerHTML = qosClasses.map((c, i) => `<tr data-i="${i}">
    <td><input class="qn" value="${esc(c.name)}" maxlength="40"></td>
    <td><input class="qd" type="number" min="0" max="63" value="${c.dscp}"></td>
    <td><select class="qs">${QOS_SIZES.map((z) => `<option value="${z}" ${String(z) === String(c.size) ? 'selected' : ''}>${z === 'imix' ? 'IMIX' : z + ' B'}</option>`).join('')}</select></td>
    <td class="nw"><input class="qr" type="number" min="0.01" max="100" step="any" value="${c.rate}"> %</td>
    <td class="c"><input class="qp" type="checkbox" ${c.priority ? 'checked' : ''}></td>
    <td>${qosClasses.length > 2 ? '<button type="button" class="del" title="Remove this class">×</button>' : ''}</td></tr>`).join('');
  const tot = qosClasses.reduce((a, c) => a + (+c.rate || 0), 0), lg = lineGbps();
  $('#qosSum').innerHTML = `Total: <b style="color:${tot > 100.0001 ? 'var(--bad)' : 'inherit'}">${+tot.toFixed(2)} %</b> of the line (${(lg * tot / 100).toFixed(2)} Gbit/s per sending port)` +
    (tot > 100.0001 ? ' · at most 100 % fits on one port' : tot < 99 ? ' · below 100 %: a device as fast as the line will not be congested' : '');
  $('#qosAdd').hidden = qosClasses.length >= 4;
}
$('#qosRows').addEventListener('input', (e) => {
  const tr = e.target.closest('tr'); if (!tr) return;
  const c = qosClasses[+tr.dataset.i];
  c.name = $('.qn', tr).value; c.dscp = +$('.qd', tr).value; c.rate = +$('.qr', tr).value; c.priority = $('.qp', tr).checked;
  const z = $('.qs', tr).value; c.size = z === 'imix' ? 'imix' : +z;
  $('#qosPreset').value = 'custom';
  const tot = qosClasses.reduce((a, x) => a + (+x.rate || 0), 0);
  $('#qosSum').querySelector('b').textContent = `${+tot.toFixed(2)} %`;
});
$('#qosRows').addEventListener('change', () => drawQos());
$('#qosRows').addEventListener('click', (e) => {
  if (!e.target.classList.contains('del')) return;
  qosClasses.splice(+e.target.closest('tr').dataset.i, 1); $('#qosPreset').value = 'custom'; drawQos();
});
$('#qosAdd').onclick = () => {
  const used = new Set(qosClasses.map((c) => c.dscp)), d = [26, 18, 10, 24, 16, 8].find((x) => !used.has(x)) || 1;
  qosClasses.push({name: `Class ${qosClasses.length + 1}`, dscp: d, size: 512, rate: 5, priority: true}); $('#qosPreset').value = 'custom'; drawQos();
};
$('#qosPreset').onchange = () => { const p = QOS_PRESETS[$('#qosPreset').value]; if (p) { qosClasses = p.map((c) => ({...c})); drawQos(); } };
function syncStlMode() {
  const m = segValue('stlmode'), q = m === 'qos';
  $$('#stlForm .w-blast').forEach((e) => { e.hidden = m !== 'blast'; });
  $$('#stlForm .w-qos').forEach((e) => { e.hidden = !q; });
  $$('#stlForm .w-fo').forEach((e) => { e.hidden = m !== 'failover'; });
  $$('#stlForm .w-rp').forEach((e) => { e.hidden = m !== 'replay'; });
  $$('#stlForm .w-nrp').forEach((e) => { e.hidden = m === 'replay'; });
  if (m === 'replay') { if (!pcapsLoaded) loadPcaps(); rpHelp(); }
  $$('#stlForm .w-nqos').forEach((e) => { e.hidden = q; });
  $$('#stlForm .w-y').forEach((e) => { e.hidden = m !== 'y1564'; });
  if (m === 'y1564') { $$('#stlForm .w-ny').forEach((e) => { e.hidden = true; }); drawY(); }
  if (q) { drawQos(); if (+$('#duration').value < 60) $('#duration').value = 60; }
  if (m === 'failover') { if (+$('#duration').value < 60) $('#duration').value = 120; foHelp(); }
  if (S) render();
}
function renderQosResult(T, el) {
  const last = samples[samples.length - 1];
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const cls = T.params.classes || [];
  if (!T.result) {                       // running: live delay per class
    const tx = dirsOf(T.params.direction, T.params.pairs || [0]).map(([t]) => t);
    el.innerHTML = `<table><thead><tr><th>Class</th><th>DSCP</th><th>Share</th><th>Delay now (average, µs)</th></tr></thead><tbody>
      ${cls.map((c, ci) => { const v = last ? tx.map((t) => last[`q${ci}_${t}`]).filter((x) => x != null) : [];
        return `<tr><th>${esc(c.name)}${c.priority ? ' <span class="badge better">priority</span>' : ''}</th><td>${c.dscp}</td><td>${c.rate} %</td><td>${v.length ? Math.round(Math.max(...v)) : '–'}</td></tr>`; }).join('')}</tbody></table>`;
    return;
  }
  const sm = T.summary || {}, rc = T.result.classes || [];
  const st = sm.status || 'info';
  const icon = {pass: '✔', fail: '✖', warn: '!'}[st] || 'i', cl = {pass: 'ok', fail: 'bad', warn: 'warn'}[st] || 'warn';
  const title = {pass: 'Priority traffic was protected', fail: 'Priority traffic suffered', warn: 'Nothing was congested'}[st] || 'Finished';
  const worst = (c, f) => { const v = c.per_dir.map(f).filter((x) => x != null); return v.length ? Math.max(...v) : null; };
  el.innerHTML = verdict(cl, icon, title, esc(sm.headline || '')) + `<table>
    <thead><tr><th>Class</th><th>DSCP</th><th>Share of the line</th><th>Lost</th><th>Delay avg / 99 % / max</th><th>Jitter</th></tr></thead>
    <tbody>${rc.map((c) => { const loss = worst(c, (x) => x.loss_pct), a = worst(c, (x) => x.latency && x.latency.avg), p = worst(c, (x) => x.latency && x.latency.p99),
      mx = worst(c, (x) => x.latency && x.latency.max), j = worst(c, (x) => x.latency && x.latency.jitter);
      const bad = c.priority && loss != null && loss > (T.params.max_loss_pct || 0);
      return `<tr class="${bad ? 'worse' : ''}"><th>${esc(c.name)}${c.priority ? ' <span class="badge better">priority</span>' : ''}</th><td>${c.dscp}</td><td>${c.rate} %</td>
        <td>${loss == null ? '–' : pct(loss)}</td><td>${a == null ? '–' : `${usec(a)} / ${p != null ? usec(p) : '–'} / ${usec(mx)}`}</td><td>${j == null ? '–' : usec(j)}</td></tr>`; }).join('')}</tbody></table>
    <div class="explain">Loss and delay per class are measured on its timestamped packets (up to 10,000 per second per class). Total over all traffic: ${int(T.result.directions.reduce((a, d) => a + d.lost, 0))} of ${int(T.result.directions.reduce((a, d) => a + d.sent, 0))} packets lost.</div>`;
}
drawQos();

// ------------------------------------------------------------------ ITU-T Y.1564 service test
const Y_PRESETS = {
  voice_video_data: [{name: 'Voice', dscp: 46, size: 128, cir: 10, eir: 0, flr: 0.01, ftd: 10000, fdv: 2000},
    {name: 'Video', dscp: 34, size: 1024, cir: 100, eir: 0, flr: 0.01, ftd: 20000, fdv: 5000},
    {name: 'Data', dscp: 0, size: 'imix', cir: 200, eir: 100, flr: 0.1, ftd: 30000, fdv: null}],
  one: [{name: 'Ethernet service', dscp: 0, size: 1518, cir: 1000, eir: 0, flr: 0.01, ftd: 10000, fdv: 5000}],
};
let yServices = Y_PRESETS.voice_video_data.map((c) => ({...c}));
const yNum = (v) => v === '' || v == null ? null : +v;
function ySteps() { return $('#ySteps').value.split(/[\s,;]+/).filter(Boolean).map(Number); }
function yParams() {
  return {pairs: selectedPairs('stl'), direction: segValue('direction'), services: yServices.map((c) => ({...c})),
    steps: ySteps(), step_secs: +$('#yStepSecs').value, police: $('#yPolice').checked, perf_secs: +$('#yPerf').value,
    avail: +$('#yAvail').value, rate_layer: $('#yLayer').value, flows: +$('#flows').value, ip_version: pktOpts('stl').ip_version};
}
function yEstimate() {
  const n = ySteps().length, st = +$('#yStepSecs').value || 0, perf = +$('#yPerf').value;
  const steps = yServices.reduce((a, c) => a + n + (+c.eir > 0 ? 1 : 0) + ($('#yPolice').checked ? 1 : 0), 0);
  $('#yEstimate').textContent = `${steps} steps of ${st} s${perf ? ` and a ${secs(perf)} performance test` : ''}: about ${secs(steps * (st + 4) + perf)} in total.`;
}
function drawY() {
  $('#yRows').innerHTML = yServices.map((c, i) => `<div class="ysvc" data-i="${i}">
    <div class="yl1"><input class="yn" value="${esc(c.name)}" maxlength="40" aria-label="Service name">
      <label>DSCP <input class="yd" type="number" min="0" max="63" value="${c.dscp}"></label>
      ${yServices.length > 1 ? '<button type="button" class="del" title="Remove this service">×</button>' : ''}</div>
    <div class="yl2"><select class="ys" aria-label="Packet size">${QOS_SIZES.map((z) => `<option value="${z}" ${String(z) === String(c.size) ? 'selected' : ''}>${z === 'imix' ? 'IMIX' : z + ' B'}</option>`).join('')}</select>
      <label title="Committed information rate: the agreed rate">CIR <input class="yc" type="number" min="0.001" step="any" value="${c.cir}"></label>
      <label title="Excess information rate: allowed above the CIR, may be dropped">EIR <input class="ye" type="number" min="0" step="any" value="${c.eir || 0}"></label><span class="unit">Mbit/s</span></div>
    <div class="yl3">Pass when loss ≤ <input class="yl" type="number" min="0" max="100" step="any" value="${c.flr ?? ''}" placeholder="any"> %,
      delay ≤ <input class="yt" type="number" min="1" step="any" value="${c.ftd ?? ''}" placeholder="any"> µs,
      variation ≤ <input class="yv" type="number" min="1" step="any" value="${c.fdv ?? ''}" placeholder="any"> µs</div></div>`).join('');
  $('#yAdd').hidden = yServices.length >= 8;
  ySum(); yEstimate();
}
function ySum() {
  const cir = yServices.reduce((a, c) => a + (+c.cir || 0), 0), line = lineGbps() * 1000;
  $('#ySum').innerHTML = `CIRs together: <b style="color:${cir > line ? 'var(--bad)' : 'inherit'}">${+cir.toFixed(3)} Mbit/s</b> of the ${+line.toFixed(0)} Mbit/s line` +
    (cir > line ? ' · too much for the performance test' : '');
}
$('#yRows').addEventListener('input', (e) => {
  const tr = e.target.closest('.ysvc'); if (!tr) return;
  const c = yServices[+tr.dataset.i];
  c.flr = yNum($('.yl', tr).value); c.ftd = yNum($('.yt', tr).value); c.fdv = yNum($('.yv', tr).value);
  c.name = $('.yn', tr).value; c.dscp = +$('.yd', tr).value; c.cir = +$('.yc', tr).value; c.eir = +$('.ye', tr).value || 0;
  const z = $('.ys', tr).value; c.size = z === 'imix' ? 'imix' : +z;
  $('#yPreset').value = 'custom'; ySum(); yEstimate();
});
$('#yRows').addEventListener('click', (e) => {
  if (!e.target.classList.contains('del')) return;
  yServices.splice(+e.target.closest('.ysvc').dataset.i, 1); $('#yPreset').value = 'custom'; drawY();
});
$('#yAdd').onclick = () => {
  const used = new Set(yServices.map((c) => c.dscp)), d = [26, 18, 10, 24, 16, 8, 0, 46, 34].find((x) => !used.has(x)) ?? 1;
  yServices.push({name: `Service ${yServices.length + 1}`, dscp: d, size: 512, cir: 50, eir: 0, flr: 0.01, ftd: 10000, fdv: null});
  $('#yPreset').value = 'custom'; drawY();
};
$('#yPreset').onchange = () => { const p = Y_PRESETS[$('#yPreset').value]; if (p) { yServices = p.map((c) => ({...c})); drawY(); } };
['#ySteps', '#yStepSecs', '#yPerf', '#yPolice'].forEach((q) => $(q).addEventListener('input', yEstimate));
$('#yPerf').addEventListener('change', yEstimate); $('#yPolice').addEventListener('change', yEstimate);
const mbit = (v) => v == null ? '–' : v >= 1000 ? `${(v / 1000).toFixed(3)} Gbit/s` : `${v >= 100 ? v.toFixed(1) : v.toPrecision(3)} Mbit/s`;
const worstOf = (ds, k, lo) => { const v = (ds || []).map((d) => d[k]).filter((x) => x != null); return v.length ? (lo ? Math.min(...v) : Math.max(...v)) : null; };
function yStepRows(rows) {
  return rows.map((x) => `<tr class="${x.pass ? '' : 'worse'}"><th>${esc(x.name)}</th><td>${esc(x.label)}</td><td>${mbit(x.mbps)}</td>
    <td>${mbit(worstOf(x.dirs, 'ir_rx', true))}</td><td>${pct(worstOf(x.dirs, 'flr'))}</td><td>${usec(worstOf(x.dirs, 'ftd'))}</td><td>${usec(worstOf(x.dirs, 'fdv'))}</td>
    <td>${x.pass ? '<span class="badge pass">pass</span>' : `<span class="badge fail" title="${esc(x.why.join('; '))}">fail</span>`}</td></tr>`).join('');
}
const Y_HEAD = '<thead><tr><th>Service</th><th>Step</th><th>Sent</th><th>Received</th><th>Frame loss</th><th>Delay (avg)</th><th>Delay variation</th><th></th></tr></thead>';
function renderYResult(T, el) {
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const y = T.y1564 || {}, rows = (T.result && T.result.config) || y.rows || [], perf = (T.result && T.result.perf) || y.perf;
  let head = '';
  if (!T.result) {
    const c = y.current;
    head = `<div class="explain"><b>${y.stage === 'perf' ? 'Performance test' : `Step ${rows.length + 1} of ${y.total || '?'}`}:</b> ${c ? esc(c.name ? `${c.name}, ${c.label} (${mbit(c.mbps)})` : c.label) : 'preparing'}</div>`;
  } else {
    const sm = T.summary || {}, st = sm.status || 'info';
    head = verdict({pass: 'ok', fail: 'bad'}[st] || 'warn', {pass: '✔', fail: '✖'}[st] || '!',
      {pass: 'Every service was delivered as agreed', fail: 'A service was not delivered as agreed', stopped: 'Stopped'}[st] || 'Finished', esc(sm.headline || ''));
  }
  let pf = '';
  if (perf) {
    pf = `<h4>Performance test: all services at their CIR for ${secs(perf.secs)}</h4><table class="ytab"><thead><tr><th>Service</th><th>Frame loss</th><th>Delay (avg)</th><th>Delay variation</th><th>Available</th><th></th></tr></thead><tbody>
      ${perf.services.map((x) => `<tr class="${x.pass ? '' : 'worse'}"><th>${esc(x.name)}</th><td>${pct(worstOf(x.dirs, 'flr'))}</td><td>${usec(worstOf(x.dirs, 'ftd'))}</td>
        <td>${usec(worstOf(x.dirs, 'fdv'))}</td><td>${worstOf(x.dirs, 'avail', true) == null ? '–' : worstOf(x.dirs, 'avail', true).toFixed(3) + ' %'}</td>
        <td>${x.pass ? '<span class="badge pass">pass</span>' : '<span class="badge fail">fail</span>'}</td></tr>`).join('')}</tbody></table>`;
  }
  const whys = rows.filter((x) => !x.pass).map((x) => `<li><b>${esc(x.name)}, ${esc(x.label)}:</b> ${esc(x.why.join('; '))}</li>`)
    .concat(perf ? perf.services.filter((x) => !x.pass).map((x) => `<li><b>${esc(x.name)}, performance test:</b> ${esc(x.why.join('; '))}</li>`) : []);
  if (whys.length) pf += `<h4>Why it failed</h4><ul class="ywhy">${whys.join('')}</ul>`;
  el.innerHTML = head + (rows.length ? `<h4>Service configuration test: each service alone</h4><div class="ywrap"><table class="ytab">${Y_HEAD}<tbody>${yStepRows(rows)}</tbody></table></div>` : '') + pf +
    '<div class="explain">Worst direction shown. Received rate and frame loss of the steps come from all packets; in the performance test, loss, delay and availability per service come from its timestamped packets (up to 10,000 per second). Delay variation = the delay 99.9 % of packets stayed within, minus the lowest delay.</div>';
}
drawY();

// ------------------------------------------------------------------ failover test
function foHelp() {
  const pps = +$('#foPps').value || 0, sz = +$('#foSize').value;
  $('#foPpsHelp').textContent = pps ? `= ${(pps * (sz + 20) * 8 / 1e9).toFixed(2)} Gbit/s · each lost packet = ${(1000 / pps).toPrecision(2)} ms` : '';
}
$('#foPps').oninput = foHelp; $('#foSize').onchange = foHelp;
const fms = (v) => v == null ? '–' : v >= 1000 ? `${(v / 1000).toFixed(2)} s` : `${v < 10 ? v.toFixed(2) : v < 100 ? v.toFixed(1) : Math.round(v)} ms`;
function renderFailoverResult(T, el) {
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const dirs = dirsOf(T.params.direction, T.params.pairs || [0]);
  if (!T.result) {
    const fo = T.failover || {}, left = Math.max(0, Math.ceil((fo.warmup || 0) - (T.elapsed || 0)));
    const head = T.phase === 'preparing' ? verdict('warn', '…', 'Getting ready', 'Do not trigger the failover yet.')
      : fo.stage === 'warmup' ? verdict('warn', left || '…', `Wait: checking that nothing is lost at this speed (${left} s)`, 'Do not trigger the failover yet.')
      : verdict('ok', '⚡', 'Now trigger the failover', 'Pull the cable, shut the port or reboot the active unit. Keep the test running until traffic is back.');
    el.innerHTML = head + `<table><thead><tr><th>Direction</th><th>Traffic stopped so far</th><th>Gaps</th></tr></thead><tbody>
      ${dirs.map(([t, r]) => { const w = (fo.windows || []).filter((x) => x.from === t), open = w.some((x) => x.end == null);
        return `<tr><th>Port ${t} → ${r}</th><td>${fms((fo.outage_ms || {})[t])}${open ? ' <span class="badge worse">no traffic now</span>' : ''}</td><td>${w.length}</td></tr>`; }).join('')}</tbody></table>
      ${Object.values(fo.warm_lost || {}).some((x) => x > 0) ? '<div class="explain warntxt">Packets are being lost before the failover. Lower the packets per second, or the result will count overload as failover time.</div>' : ''}`;
    return;
  }
  const sm = T.summary || {}, st = sm.status || 'info';
  const icon = {pass: '✔', fail: '✖', warn: '!'}[st] || 'i', cl = {pass: 'ok', fail: 'bad', warn: 'warn'}[st] || 'ok';
  const title = {pass: 'Failover within the limit', fail: 'Failover took too long', warn: 'Finished, with a warning'}[st] || 'Failover measured';
  const ds = T.result.directions || [];
  el.innerHTML = verdict(cl, icon, title, esc(sm.headline || '')) + `<table>
    <thead><tr><th>Direction</th><th>Traffic stopped</th><th>Lost packets</th><th>Gaps (when)</th><th>Delay avg / max</th></tr></thead>
    <tbody>${ds.map((d) => `<tr class="${d.recovered ? '' : 'worse'}"><th>Port ${d.from} → ${d.to}</th><td><b>${fms(d.outage_ms)}</b></td><td>${int(d.lost)}${d.extra ? ` (+${int(d.extra)} extra)` : ''}</td>
      <td>${(d.windows || []).map((w) => `${secs(w.start)}${w.end != null ? '' : ' (never came back)'}: ${fms(w.ms)}`).join('<br>') || '–'}</td>
      <td>${d.latency ? `${usec(d.latency.avg)} / ${usec(d.latency.max)}` : '–'}</td></tr>`).join('')}</tbody></table>
    <div class="explain">Measured at ${int(T.params.pps)} packets per second per direction: each lost packet is ${(1000 / T.params.pps).toPrecision(2)} ms without traffic. Gap times are accurate to about a second; the gap lengths to the packet.${ds.some((d) => d.extra) ? ' "Extra" packets arrived more often than they were sent (duplicates or flooding while the network converged).' : ''}</div>`;
}

// ------------------------------------------------------------------ replaying a capture file
let pcaps = [], pcapsLoaded = false;
const fsize = (n) => n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} kB`;
async function loadPcaps(select) {
  try {
    const r = await api('/api/pcaps');
    pcaps = r.files; pcapsLoaded = true;
    const cur = select || $('#rpFile').value;
    const up = pcaps.filter((f) => f.source === 'upload'), cap = pcaps.filter((f) => f.source === 'capture');
    const opt = (f) => `<option value="${esc(f.id)}">${esc(f.name)} (${f.info ? int(f.info.usable) + ' packets, ' : ''}${fsize(f.size)})</option>`;
    $('#rpFile').innerHTML = (pcaps.length ? '' : '<option value="">No capture files yet: upload one</option>') +
      (up.length ? `<optgroup label="Uploaded">${up.map(opt).join('')}</optgroup>` : '') +
      (cap.length ? `<optgroup label="Taken on this tester (setup check / capture)">${cap.map(opt).join('')}</optgroup>` : '');
    if (cur && pcaps.some((f) => f.id === cur)) $('#rpFile').value = cur;
    $('#rpUpMsg').textContent = `Uploaded files use ${fsize(r.used)} of ${fsize(r.max_total)}.`;
  } catch (x) { $('#rpUpMsg').textContent = x.message; }
  rpHelp();
}
const bitrate = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(2)} Gbit/s` : b >= 1e6 ? `${(b / 1e6).toFixed(1)} Mbit/s` : b >= 1e3 ? `${(b / 1e3).toFixed(1)} kbit/s` : `${Math.round(b)} bit/s`;
const prate = (n) => n >= 100 ? int(n) : n.toFixed(n >= 10 ? 1 : 2);
function rpFileInfo() { return pcaps.find((f) => f.id === $('#rpFile').value); }
function rpHelp() {
  const f = rpFileInfo(), i = f && f.info, tm = $('#rpTiming').value;
  $('#stlForm .rp-rec').hidden = tm !== 'recorded'; $('#stlForm .rp-rate').hidden = tm === 'recorded';
  $('#rpRateUnit').textContent = tm === 'pps' ? 'packets/s per port' : '% of the line';
  $('#rpDelete').hidden = !f || f.source !== 'upload';
  if (!f) { $('#rpInfo').innerHTML = ''; $('#rpHelp').textContent = ''; return; }
  if (!i) {
    $('#rpInfo').innerHTML = '<p class="help">Captured on this tester. Its details are read when the test starts.</p>';
    $('#rpHelp').textContent = ''; return;
  }
  const pr = i.protocols, tot = i.usable || 1, share = (n) => `${Math.round(100 * n / tot)} %`;
  const sz = ['< 128 B', '128–511 B', '512–1023 B', '1024–1518 B', 'jumbo'];
  const skipped = (i.not_ip || 0) + (i.unsupported || 0) + (i.too_big || 0);
  $('#rpInfo').innerHTML = `<table><tbody>
    <tr><th>Packets</th><td>${int(i.usable)} IP packets${skipped ? ` <span class="muted">(${int(skipped)} other${skipped === 1 ? '' : 's'} left out${i.not_ip ? ': ARP, spanning tree and the like' : ''})</span>` : ''}</td></tr>
    <tr><th>Recorded over</th><td>${i.duration < 1 ? (i.duration * 1000).toFixed(1) + ' ms' : secs(i.duration)}${i.longest_pause > 1 ? ` <span class="muted">(longest pause ${secs(i.longest_pause)}; ${secs(i.duration_squeezed)} with pauses shortened)</span>` : ''}</td></tr>
    <tr><th>Average</th><td>${i.gbps != null ? `${bitrate(i.gbps * 1e9)}, ${prate(i.pps)} packets/s, ` : ''}${Math.round(i.avg_size)} B per packet (${i.min_size}–${i.max_size} B)</td></tr>
    <tr><th>Contents</th><td>${[['IPv4', i.ipv4], ['IPv6', i.ipv6]].filter(([, n]) => n).map(([k, n]) => `${k} ${share(n)}`).join(', ')} · ${Object.entries(pr).filter(([, n]) => n).map(([k, n]) => `${k} ${share(n)}`).join(', ')} · ${int(i.conversations)} conversation${i.conversations === 1 ? '' : 's'}</td></tr>
    <tr><th>Sizes</th><td>${i.sizes.map((n, k) => n ? `${sz[k]}: ${share(n)}` : '').filter(Boolean).join(' · ')}</td></tr>
    ${i.top && i.top.length ? `<tr><th>Busiest</th><td>${i.top.slice(0, 3).map((c) => `${esc(c.a)} ↔ ${esc(c.b)} (${int(c.packets)})`).join('<br>')}</td></tr>` : ''}
    ${i.tagged || i.cut || i.pppoe ? `<tr><th>Note</th><td>${i.pppoe ? `${int(i.pppoe)} packet${i.pppoe === 1 ? ' is' : 's are'} PPPoE (DSL): the IP packet inside is sent. ` : ''}${i.tagged ? `${int(i.tagged)} packet${i.tagged === 1 ? ' carries' : 's carry'} VLAN tags. ` : ''}${i.cut ? `${int(i.cut)} packet${i.cut === 1 ? ' was' : 's were'} cut short when captured; ${i.cut === 1 ? 'it is' : 'they are'} filled up to the real length.` : ''}</td></tr>` : ''}
  </tbody></table>`;
  const rep = +$('#rpRepeat').value || 1, dur = $('#rpSqueeze').checked ? i.duration_squeezed : i.duration;
  let est, txt;
  if (tm === 'recorded') {
    const x = +$('#rpSpeedup').value || 1;
    est = dur / x * rep;
    txt = i.gbps == null ? '' : x === 1 ? `Averages ${bitrate(i.gbps * 1e9)}, with the bursts as recorded.`
      : `Averages ${bitrate(i.gbps * 1e9 * x)} at ${x}×; the bursts in the file are ${x}× faster too.`;
  } else {
    const line = S ? Math.min(...selectedPairs('stl').map((k) => (S.ports[2 * k].info.speed || 10))) : 10;
    const v = +$('#rpRate').value || 0, top = line * 1e9 / 8 / (i.avg_size + 20);
    const p = tm === 'pps' ? v : v / 100 * top;
    est = p ? i.usable / p * rep : 0;
    txt = `${int(p)} packets/s${tm === 'pps' ? ` (${(100 * p / top).toFixed(1)} % of the ${line}G line at this file's sizes)` : ''}. The file's own timing is ignored.`;
  }
  const lim = +$('#rpMax').value || 0;
  if (lim) est = Math.min(est, lim);
  $('#rpHelp').textContent = `${txt} Takes about ${est < 1 ? 'a second' : secs(est)}${rep > 1 ? ` (${int(rep)} times through the file)` : ''}.`;
}
['#rpFile', '#rpTiming', '#rpSqueeze'].forEach((q) => $(q).addEventListener('change', rpHelp));
['#rpSpeedup', '#rpRate', '#rpRepeat', '#rpMax'].forEach((q) => $(q).addEventListener('input', rpHelp));
$('#rpTiming').addEventListener('change', () => { if ($('#rpTiming').value === 'pps' && +$('#rpRate').value <= 100) $('#rpRate').value = 10000; if ($('#rpTiming').value === 'percent' && +$('#rpRate').value > 100) $('#rpRate').value = 10; rpHelp(); });
$('#rpUpload').onclick = () => $('#rpPick').click();
$('#rpPick').onchange = () => {
  const file = $('#rpPick').files[0];
  if (!file) return;
  const msg = $('#rpUpMsg');
  const x = new XMLHttpRequest();
  x.open('POST', '/api/pcaps/upload?name=' + encodeURIComponent(file.name));
  x.setRequestHeader('Content-Type', 'application/octet-stream');
  x.upload.onprogress = (e) => { if (e.lengthComputable) msg.textContent = `Uploading ${esc(file.name)}: ${Math.round(100 * e.loaded / e.total)} %`; };
  x.upload.onload = () => { msg.textContent = 'Reading the file…'; };
  x.onload = () => {
    let j = {};
    try { j = JSON.parse(x.responseText); } catch (e) { /* not JSON */ }
    $('#rpPick').value = '';
    if (x.status === 200) { msg.textContent = `${file.name} is ready.`; loadPcaps(j.id); }
    else msg.innerHTML = `<span class="err">${esc(j.error || 'Upload failed (' + x.status + ')')}</span>`;
  };
  x.onerror = () => { msg.innerHTML = '<span class="err">The upload failed: the connection was lost.</span>'; $('#rpPick').value = ''; };
  msg.textContent = `Uploading ${file.name}…`;
  x.send(file);
};
$('#rpDelete').onclick = async () => {
  const f = rpFileInfo();
  if (!f || !confirm(`Delete ${f.name} from the tester? Results of earlier replays stay.`)) return;
  try { await api(`/api/pcaps/${encodeURIComponent(f.id)}/delete`, {}); await loadPcaps(); } catch (x) { alert(x.message); }
};
function renderReplayResult(T, el) {
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The test could not run', esc(T.error)); return; }
  const rp = T.replay || {}, p = T.params;
  if (!T.result) {
    const last = samples[samples.length - 1];
    const head = rp.stage === 'preparing' || T.phase === 'preparing'
      ? verdict('warn', '…', 'Preparing the file', `${int(rp.prepared || 0)} packets read so far. Large files take a while.`)
      : verdict('ok', '▶', `Replaying ${esc(p.file_name)}`, p.repeat > 1 && rp.loop ? `Time ${int(rp.loop)} of ${int(p.repeat)}` : '');
    const dirs = dirsOf(p.direction, p.pairs || [0]);
    el.innerHTML = head + (last ? `<table><thead><tr><th>Direction</th><th>Sent so far</th><th>Arrived so far</th></tr></thead><tbody>
      ${dirs.map(([t, r]) => `<tr><th>Port ${t} → ${r}</th><td>${int(last['opk' + t])}</td><td>${int(last['ipk' + r])}</td></tr>`).join('')}</tbody></table>` : '');
    return;
  }
  const sm = T.summary || {}, st = sm.status || 'info';
  const icon = {pass: '✔', fail: '✖', warn: '!'}[st] || 'i', cl = {pass: 'ok', fail: 'bad', warn: 'warn'}[st] || 'warn';
  const title = {pass: 'The device passed the replayed traffic', fail: 'Packets were lost', warn: 'Finished, with a warning'}[st] || 'Replay finished';
  const ds = T.result.directions || [], pr = T.result.prep || {};
  const sk = pr.skipped || {}, left = (sk.not_ip || 0) + (sk.unsupported || 0) + (sk.too_big || 0);
  el.innerHTML = verdict(cl, icon, title, esc(sm.headline || '')) + `<table>
    <thead><tr><th>Direction</th><th>Sent</th><th>Received</th><th>Lost</th><th>Avg speed sent / received</th></tr></thead>
    <tbody>${ds.map((d) => `<tr><th>Port ${d.from} → ${d.to}</th><td>${int(d.sent)}${d.expected && d.sent < d.expected ? ` <span class="muted">of ${int(d.expected)}</span>` : ''}</td><td>${int(d.received)}${d.extra ? ` <span class="muted">(+${int(d.extra)} extra)</span>` : ''}</td>
      <td>${int(d.lost)} (${pct(d.loss_pct)})</td><td>${gbps(d.avg_tx_bps)} / ${gbps(d.avg_rx_bps)} Gbit/s</td></tr>`).join('')}</tbody></table>
    <div class="explain">${esc(p.file_name)}: ${int(p.packets)} IP packets${p.repeat > 1 ? `, ${int(T.result.loops || p.repeat)} times through` : ''}, sent in ${secs(T.result.send_seconds || 0)}.
      ${left ? `${int(left)} packet${left === 1 ? '' : 's'} of the file ${left === 1 ? 'was' : 'were'} left out (not IP${sk.too_big ? ', or too large' : ''}).` : ''}
      ${p.addresses === 'tester' ? 'IP addresses were changed to the tester\'s port addresses.' : 'IP addresses as in the file.'}
      ${ds.some((d) => d.extra) ? '"Extra" packets arrived that were not sent from the other port: the device\'s own traffic (LLDP, spanning tree, ARP) or flooding.' : ''}</div>`;
}

// ------------------------------------------------------------------ setup check and packet capture
let ckJob = null;
const CK_ICON = {ok: '✔', warn: '!', fail: '✖', info: 'i'};
function drawCheck() {
  const j = S && S.job;
  if (!$('#dlgCheck').open) return;
  const busy = S && ['running', 'switching', 'stopping'].includes(S.state);
  $('#ckRun').disabled = $('#capRun').disabled = busy;
  if (!j || j.id !== ckJob) { if (!busy) $('#ckProg').textContent = ''; return; }
  $('#ckProg').textContent = j.done ? '' : (S.state === 'switching' ? 'Starting the traffic engine… (about 15 seconds)' : j.progress || 'Working…');
  const out = j.type === 'check' ? $('#ckOut') : $('#capOut');
  let h = '';
  if (j.error) h += `<p class="err">${esc(j.error)}</p>`;
  if (j.type === 'check') {
    const bad = j.steps.filter((x) => x.status === 'fail').length, warn = j.steps.filter((x) => x.status === 'warn').length;
    if (j.done && !j.error) h += verdict(bad ? 'bad' : warn ? 'warn' : 'ok', bad ? '✖' : warn ? '!' : '✔',
      bad ? `${bad} problem${bad > 1 ? 's' : ''} found` : warn ? 'Works, with warnings' : 'Everything looks right', bad ? 'Fix these first; tests will not give useful numbers until then.' : 'You can start a test.');
    h += `<ul class="cklist">${j.steps.map((x) => `<li class="${x.status}"><span>${CK_ICON[x.status] || 'i'}</span><div><b>${esc(x.title)}</b>${x.text ? `<br><small>${esc(x.text)}</small>` : ''}</div></li>`).join('')}</ul>`;
    if (j.summary) h += `<p class="help">${esc(j.summary)}</p>`;
  }
  const c = j.capture;
  if (c) {
    h += `<div class="row"><a class="btnlink" style="margin-left:0" href="/api/capture/${encodeURIComponent(c.file)}">⬇ Download capture (${int(c.count)} packets, for Wireshark)</a></div>`;
    if (c.down && c.down.length) h += `<p class="help warntxt">${c.down.length > 1 ? `Ports ${c.down.slice(0, -1).join(', ')} and ${c.down[c.down.length - 1]} have` : `Port ${c.down[0]} has`} no link, so nothing could arrive there.</p>`;
    if (c.rows.length) h += `<div class="captable"><table><thead><tr><th>Time</th><th>Port</th><th>In / out</th><th>Bytes</th><th>What</th></tr></thead><tbody>
      ${c.rows.map((r) => `<tr><td>${r.t.toFixed(3)}</td><td>${r.port}</td><td>${r.dir === 'rx' ? 'in' : 'out'}</td><td>${r.len}</td><td>${esc(r.info)}</td></tr>`).join('')}</tbody></table></div>
      ${c.count > c.rows.length ? `<p class="help">First ${c.rows.length} shown; the download has all ${int(c.count)}.</p>` : ''}`;
    else if (j.done) h += '<p class="help">No packets were seen.</p>';
  }
  out.innerHTML = h;
}
function capPortChips() {
  const n = S ? S.ports.length : 2, prev = new Set($$('#capPorts button.on').map((b) => +b.dataset.p));
  $('#capPorts').innerHTML = Array.from({length: n}, (_, p) => `<button type="button" data-p="${p}" class="${prev.size ? (prev.has(p) ? 'on' : '') : p < 2 ? 'on' : ''}">Port ${p}</button>`).join('');
}
$('#capPorts').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) b.classList.toggle('on'); });
$('#btnCheck').onclick = () => { $('#ckMsg').textContent = ''; capPortChips(); $('#dlgCheck').showModal(); drawCheck(); };
$('#ckRun').onclick = async () => {
  $('#ckMsg').textContent = ''; $('#ckOut').innerHTML = '';
  try { ckJob = (await api('/api/check', {})).id; $('#ckProg').textContent = 'Starting…'; } catch (x) { $('#ckMsg').textContent = x.message; }
};
$('#capRun').onclick = async () => {
  $('#ckMsg').textContent = ''; $('#capOut').innerHTML = '';
  const ports = $$('#capPorts button.on').map((b) => +b.dataset.p);
  try {
    ckJob = (await api('/api/capture', {ports, seconds: +$('#capSecs').value, test_packets: $('#capTest').checked})).id;
    $('#ckProg').textContent = 'Starting…';
  } catch (x) { $('#ckMsg').textContent = x.message; }
};

// ------------------------------------------------------------------ RFC 2544
const RFC_PART = {throughput: '1. Throughput', confirm: '1b. Throughput check (60 s)', latency: '2. Delay', frameloss: '3. Frame loss', b2b: '4. Back-to-back'};
function renderRfc(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left (estimate)`;
  const rf = (T && T.rfc) || {}, live = T && T.phase === 'running', last = T && samples[samples.length - 1];
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const sc = T && T.sweep && T.sweep.current, bc = T && T.burst && T.burst.current;
  const cur = rf.phase === 'throughput' ? sc : rf.phase === 'b2b' ? bc : rf.current;
  const pairs = T ? dirsOf(T.params.direction, T.params.pairs || [0]) : dirsOf(segValue('sdirection'), selectedPairs('sweep'));
  tiles[0].querySelector('small').textContent = 'Part';
  $('#swSize').textContent = live ? (RFC_PART[rf.phase] || '–').replace(/^\S+\s/, '').replace(/ \(.*\)$/, '') : '–';
  $('#swSize').nextElementSibling.textContent = live && cur ? `${cur.size} B packets` : `of ${(rf.phases || []).length || 4}`;
  tiles[1].querySelector('small').textContent = rf.phase === 'b2b' ? 'Burst now' : 'At speed';
  $('#swRate').textContent = live && cur ? (rf.phase === 'b2b' ? int(cur.frames) : `${+(+cur.rate).toFixed(2)} %`) : '–';
  $('#swStep').textContent = rf.phase === 'b2b' ? 'packets' : rf.phase === 'latency' && cur ? `of the line · ${cur.load} % of throughput` : '% of the line';
  tiles[2].querySelector('small').textContent = 'Sent'; tiles[3].querySelector('small').textContent = 'Received';
  $('#swSent').nextElementSibling.textContent = $('#swRecv').nextElementSibling.textContent = 'Gbit/s, total';
  $('#swSent').textContent = live && last && rf.phase !== 'b2b' ? gbps(pairs.reduce((a, [t]) => a + last['tx' + t], 0)) : '–';
  $('#swRecv').textContent = live && last && rf.phase !== 'b2b' ? gbps(pairs.reduce((a, [, r]) => a + last['rx' + r], 0)) : '–';
  const rows = (T && T.result && T.result.throughput) || (T && T.sweep && T.sweep.rows) || [];
  drawBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Throughput: highest speed without loss'}, {color: '#1f8a46', label: 'Full line rate, no loss'}]);
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) {
    const order = rf.phases || ['throughput', 'latency', 'frameloss', 'b2b'], at = order.indexOf(rf.phase);
    st.innerHTML = `<ol class="rfcparts">${order.map((k, i) => `<li class="${rf.phase === 'done' || i < at ? 'done' : i === at ? 'now' : ''}">${RFC_PART[k]}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`).join('')}</ol>`;
  }
  const el = $('#sweepResult');
  if (!T || (T.phase !== 'done' && T.phase !== 'failed')) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'RFC 2544 could not run', esc(T.error)); return; }
  const sm = T.summary || {}, cl = {pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', icon = {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i';
  const R = T.result || {}, lat = {};
  (R.latency || []).forEach((e) => { lat[e.size] = e; });
  el.innerHTML = verdict(cl, icon, sm.status === 'pass' ? 'Full line rate at every size' : sm.status === 'fail' ? 'Some sizes did not get through' : 'RFC 2544 finished', esc(sm.headline || '')) +
    `<table><thead><tr><th>Size</th><th>Throughput</th><th>Packets/s</th><th>Delay avg at ${T.params.loads ? T.params.loads[T.params.loads.length - 1] : 100} %</th><th>Longest burst</th></tr></thead><tbody>
    ${(R.throughput || []).map((r) => { const b = r.best || {}, e = lat[r.size], top = e && e.points && e.points[e.points.length - 1], bb = (R.b2b || []).find((x) => x.size === r.size);
      const ck = r.confirm ? (r.confirm.ok ? `<br><small>held for ${secs(r.confirm.secs)}${r.search_best ? ` (search found ${+r.search_best.rate.toFixed(2)} %)` : ''}</small>`
        : `<br><small class="warntxt">lost packets in every ${secs(r.confirm.secs)} check</small>`) : '';
      return `<tr><th>${r.size} B</th><td>${r.best ? `${gbps(b.gbps)} Gbit/s (${+b.rate.toFixed(2)} %)` : esc(r.status)}${ck}</td><td>${r.best ? `${b.mpps.toFixed(3)} M` : '–'}</td>
        <td>${top && top.avg != null ? usec(top.avg) : '–'}</td><td>${bb && bb.max_frames != null ? (bb.cap_reached ? 'no limit found' : `${int(bb.max_frames)} packets`) : '–'}</td></tr>`; }).join('')}</tbody></table>
    ${testerNote(R)}<div class="explain">The full tables (delay at every load, the frame loss curve, burst details) are in the report: <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">open the RFC 2544 report</a>.</div>`;
}

// ------------------------------------------------------------------ GTP-U test (live)
const GTP_PART = {throughput: '1. Throughput per packet size', scale: '2. Tunnel scale'};
// ------------------------------------------------------------------ NAT64 / 464XLAT
const N64_SIZES = [84, 148, 276, 532, 1044, 1300, 1518, 4096, 9000];
const N64_PART = {check: 'Translation check', throughput: 'Throughput per frame size', sessions: 'Most sessions at once', timeout: 'Idle mapping timeout'};
function n64Sizes() { return $('#n64SizesV').value.split(',').map(Number).filter((x) => x >= 84); }
function drawN64Chips() {
  const on = n64Sizes(), el = $('#n64Sizes'), sig = on.join(',');
  if (el.dataset.sig === sig) return;
  el.dataset.sig = sig;
  el.innerHTML = N64_SIZES.map((x) => `<button type="button" class="${on.includes(x) ? 'on' : ''}" data-v="${x}">${x} B</button>`).join('');
  $$('button', el).forEach((b) => b.onclick = () => {
    const cur = new Set(n64Sizes()), v = +b.dataset.v;
    if (cur.has(v)) { if (cur.size > 1) cur.delete(v); } else cur.add(v);
    $('#n64SizesV').value = [...cur].sort((a, z) => a - z).join(',');
    syncSweepMode();
  });
}
function n64Params() {
  const sf = segValue('n64setup') === 'stateful';
  const parts = [['check', '#n64Check'], ['throughput', '#n64Tp'], ['sessions', '#n64Sess'], ['timeout', '#n64Timeout']]
    .filter(([k, q]) => $(q).checked && (sf || ['check', 'throughput'].includes(k))).map(([k]) => k);
  return {pairs: selectedPairs('sweep').slice(0, 1), direction: segValue('sdirection'), setup: segValue('n64setup'), parts,
    prefix: $('#n64Prefix').value.trim(), server4: $('#n64Server').value.trim(), client6: $('#n64Client').value.trim(), pool: $('#n64Pool').value.trim(),
    v6_prefix: $('#n64V6Prefix').value.trim(), hosts4: $('#n64Hosts4').value.trim(), sizes: n64Sizes(), sessions: +$('#n64Sessions').value,
    method: 'search', trial: +$('#sweepTrial').value, precision: +$('#sweepPrec').value, tolerance: 0,
    scale_max: +$('#n64ScaleMax').value, scale_rate: +$('#n64ScaleRate').value, scale_size: +$('#n64ScaleSize').value, scale_trial: +$('#n64ScaleTrial').value,
    max_idle: +$('#n64MaxIdle').value, dscp: +$('#dscp_sweep').value || 0};
}
function syncNat64() {
  drawN64Chips();
  const sf = segValue('n64setup') === 'stateful', p = n64Params();
  $$('#sweepForm .n64-sf').forEach((e) => { e.hidden = !sf; });
  $$('#sweepForm .n64-sl').forEach((e) => { e.hidden = sf; });
  $$('#sweepForm .n64-tp').forEach((e) => { e.hidden = !p.parts.includes('throughput'); });
  $$('#sweepForm .n64-sc').forEach((e) => { e.hidden = !p.parts.includes('sessions'); });
  $('#n64Sessions').max = sf ? 20000 : 1000000;
}
function n64Estimate() {
  const p = n64Params();
  if (!p.parts.length) return '<span style="color:var(--bad)">Tick at least one part.</span>';
  const dirs = p.direction === 'both' ? 2 : 1, steps = 1 + Math.ceil(Math.log2(100 / (p.precision || 1)));
  let t = 10;
  if (p.parts.includes('check')) t += 12;
  if (p.parts.includes('throughput')) t += p.sizes.length * steps * (p.trial + 4) + (p.setup === 'stateful' && p.direction !== 'ab' ? p.sessions / 2000 + 6 : 0);
  if (p.parts.includes('sessions')) { let n = 1000, k = 1; while (n < p.scale_max) { n *= 4; k++; } t += (k + 4) * (p.scale_trial + 4); }
  if (p.parts.includes('timeout')) t += p.max_idle + 20;
  return `${p.parts.map((x) => N64_PART[x]).join(' · ')} · <b>at most about ${secs(t)}</b>${dirs === 2 && p.parts.includes('throughput') ? ', both directions at once' : ''}.`;
}
['#n64Check', '#n64Tp', '#n64Sess', '#n64Timeout', '#n64MaxIdle', '#n64Sessions', '#n64ScaleMax', '#n64ScaleTrial'].forEach((q) => $(q).addEventListener('input', syncSweepMode));
['#n64Check', '#n64Tp', '#n64Sess', '#n64Timeout', '#n64MaxIdle'].forEach((q) => $(q).addEventListener('change', syncSweepMode));
$$('[data-name="n64setup"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
function n64Items(r) {
  if (!r) return '<span class="muted">not sent</span>';
  if (!r.got) return '<span class="bad">nothing arrived</span>';
  const bad = r.items.filter((i) => !i.ok && !i.info);
  return (bad.length ? `<span class="bad">✗ ${bad.map((i) => esc(i.name.toLowerCase()) + ` (${esc(i.detail)})`).join('; ')}</span>` : '<span class="good">✓ right</span>')
    + ` <small class="muted">${r.items.filter((i) => i.info).map((i) => esc(i.detail)).join(' · ')}</small>`;
}
function renderNat64(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const n = (T && T.nat) || {}, live = T && T.phase === 'running', last = T && samples[samples.length - 1], p = T ? T.params : n64Params();
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const pairs = dirsOf(p.direction, p.pairs || [0]);
  const sc = T && T.sweep && T.sweep.current, nc = n.current, scaling = n.part === 'sessions';
  tiles[0].querySelector('small').textContent = scaling ? 'Sessions now' : 'Now testing';
  $('#swSize').textContent = live ? (scaling ? (nc ? int(nc.sessions) : '–') : sc && n.part === 'throughput' ? `${sc.size} B` : '–') : '–';
  $('#swSize').nextElementSibling.textContent = scaling ? `step ${nc ? nc.step : '–'}` : 'frame size';
  $('#swRate').textContent = live ? (scaling ? `${+p.scale_rate} %` : sc && n.part === 'throughput' ? `${+sc.rate.toFixed(2)} %` : '–') : '–';
  $('#swStep').textContent = scaling ? `of the line · ${p.scale_size} B` : '% of the line';
  $('#swSent').textContent = live && last ? gbps(pairs.reduce((a, [t]) => a + last['tx' + t], 0)) : '–';
  $('#swRecv').textContent = live && last ? gbps(pairs.reduce((a, [, r]) => a + last['rx' + r], 0)) : '–';
  const R = (T && T.result) || {}, rows = R.throughput || (T && n.part === 'throughput' && T.sweep && T.sweep.rows) || [];
  $('#sweepChart').parentElement.hidden = $('#sweepLegend').hidden = !rows.length;
  drawBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Highest speed without loss'}, {color: '#1f8a46', label: 'Full line rate, no loss'}]);
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) {
    const order = p.parts || [], at = order.indexOf(n.part);
    st.innerHTML = `<ol class="rfcparts">${order.map((k, i) => `<li class="${T.phase === 'done' || (at >= 0 && i < at) ? 'done' : i === at ? 'now' : ''}">${N64_PART[k]}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`).join('')}</ol>`;
  }
  const el = $('#sweepResult');
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The NAT64 test could not run', esc(T.error)); return; }
  const done = T.phase === 'done', sm = T.summary || {};
  let o = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    sm.status === 'pass' ? 'Translated right' : sm.status === 'fail' ? 'Problems found' : 'NAT64 test finished', esc(sm.headline || '')) : '';
  (R.notes || []).forEach((x) => { o += `<div class="explain">${esc(x)}</div>`; });
  const ck = R.check || n.check;
  if (ck) {
    const row = (w, name) => `<tr><th>${name}</th><td class="l">${n64Items(ck.up[w])}</td><td class="l">${n64Items(ck.down[w])}</td></tr>`;
    o += `<h3>1. Translation check</h3><table><thead><tr><th></th><th class="l">IPv6 → IPv4</th><th class="l">IPv4 → IPv6 (the answer)</th></tr></thead><tbody>
      ${row('udp', 'UDP')}${row('tcp', 'TCP (SYN, SYN-ACK)')}${row('icmp', 'ICMP echo')}
      ${ck.down.unasked ? `<tr><th>Unasked IPv4 traffic to the pool</th><td></td><td class="l">${ck.down.unasked.got ? '<span class="bad">✗ got through</span>' : '<span class="good">✓ blocked</span>'}</td></tr>` : ''}
      </tbody></table>`;
    const m = Object.values(ck.up).map((x) => x.mapping).filter(Boolean)[0];
    if (m && p.setup !== 'stateless') o += `<div class="explain">The translator sent the IPv6 client's UDP from <b>${esc(m.addr)}</b> port ${m.port}.</div>`;
  }
  if (R.error) o += verdict('bad', '✖', 'Stopped', esc(R.error));
  if (R.learn) o += `<div class="explain">Learned ${int(R.learn.learned)} of ${int(R.learn.sessions)} sessions' mappings, on ${int(R.learn.addrs)} pool address${R.learn.addrs === 1 ? '' : 'es'}.</div>`;
  if (rows.length) o += `<h3>2. Throughput per frame size</h3><table><thead><tr><th>Frame (IPv6 / IPv4)</th><th>Highest speed without loss</th><th>Gbit/s</th><th>Million packets/s</th><th class="l">Result</th></tr></thead>
    <tbody>${rows.map((r) => { const b = r.best; let [cls, txt] = SW_STATUS[r.status] || ['waiting', r.status];
      if (r.status === 'pass') [cls, txt] = b && b.rate >= 100 - (p.precision || 1) ? ['pass', '✓ Full line rate'] : ['running', 'Limit found'];
      return `<tr><th>${r.size} B <small class="muted">/ ${r.size - 20} B</small></th><td>${b ? +b.rate.toFixed(2) + ' %' : '–'}</td><td>${b ? gbps(b.gbps) : '–'}</td><td>${b ? b.mpps.toFixed(2) : '–'}</td><td class="l"><span class="badge ${cls}">${txt}</span></td></tr>`; }).join('')}</tbody></table>`;
  const ss = R.sessions || n.res;
  if (ss && ss.steps && ss.steps.length) o += `<h3>3. Most sessions at once</h3><table><thead><tr><th>Sessions</th><th>Loss</th><th class="l">Result</th></tr></thead><tbody>
    ${[...ss.steps].sort((x, y) => x.sessions - y.sessions).map((x) => `<tr><th>${int(x.sessions)}</th><td>${x.loss_pct.toFixed(3)} %</td><td class="l">${x.passed ? '<span class="badge pass">✓ no loss</span>' : '<span class="badge loss">loss</span>'}</td></tr>`).join('')}</tbody></table>`;
  const to = R.timeout || n.timeout;
  if (to) o += `<h3>4. Idle UDP mapping</h3>${to.error ? `<p class="bad">${esc(to.error)}</p>` : `<table><thead><tr><th>Idle for</th><th class="l">Answer got back</th></tr></thead><tbody>
    ${to.checks.map((c) => `<tr><th>${secs(c.idle)}</th><td class="l">${c.alive === true ? '<span class="good">✓ yes: the mapping was still there</span>' : c.alive === false ? '<span class="bad">✗ no: the mapping was gone</span>' : live ? 'waiting…' : '–'}</td></tr>`).join('')}</tbody></table>
    <div class="explain">RFC 6146 asks a NAT64 to keep idle UDP mappings for at least 2 minutes (5 by default). Each check uses its own mapping, so an answer never refreshes the next one.</div>`}`;
  el.innerHTML = o || '<p class="muted">Starting…</p>';
}
// ------------------------------------------------------------------ emulated clients (TRex EMU)
const EM_NAME = {dhcp: 'Addresses for clients', neigh: 'Neighbour table (ARP / ND)', mcast: 'Multicast joins (IGMP / MLD)'};
function emVersion(v6) { return segValue('emver') === 'old' ? (v6 ? 1 : 2) : (v6 ? 2 : 3); }
function emParams() {
  const test = segValue('emutest'), v6 = test !== 'dhcp' && segValue('emuipv') === '6';
  const p = {pairs: selectedPairs('sweep').slice(0, 1), test, ipver: v6 ? 6 : 4};
  if (test === 'dhcp') {
    const addr = segValue('emaddr');
    Object.assign(p, {addr, ipver: addr === '6' || addr === 'slaac' ? 6 : 4, clients: +$('#emClients').value, rate: +$('#emRate').value, wait: +$('#emWait').value,
      reach: $('#emReach').checked, pps: +$('#emPps').value, trial: +$('#emTrial').value, vlans: $('#emVlanOn').checked ? +$('#emVlans').value : 0});
    if (p.vlans) Object.assign(p, {vlan_first: +$('#emVlanFirst').value, svlan: +$('#emSvlan').value || 0});
    if (addr === '4' || addr === 'dual') {
      Object.assign(p, {o82: $('#emO82').checked, vendor: $('#emVendor').value.trim()});
      if (p.o82) Object.assign(p, {circuit: $('#emCircuit').value.trim(), remote: $('#emRemote').value.trim()});
    }
  }
  else if (test === 'neigh') Object.assign(p, {hosts: +$('#emHosts').value, first: $('#emFirst').value.trim(), warm: +$('#emWarm').value,
    pps: +$('#emPps').value, trial: +$('#emTrial').value});
  else Object.assign(p, {groups: +$('#emGroups').value, first: $('#emGroup').value.trim(), version: emVersion(v6), leave: $('#emLeave').checked,
    leave_wait: +$('#emLeaveWait').value});
  return p;
}
function emCounts(top) { const out = []; let n = Math.min(500, top); for (;;) { out.push(n); if (n >= top) return out; n = Math.min(top, n * 2); } }
function syncEmu() {
  const t = segValue('emutest'), v6 = segValue('emuipv') === '6';
  ['dhcp', 'neigh', 'mcast'].forEach((k) => $$('#sweepForm .em-' + k).forEach((e) => { e.hidden = t !== k; }));
  $$('#sweepForm .em-v').forEach((e) => { e.hidden = t === 'dhcp'; });
  const addr = segValue('emaddr'), four = addr === '4' || addr === 'dual';
  $$('#sweepForm .em-o4').forEach((e) => { e.hidden = t !== 'dhcp' || !four; });
  $$('#sweepForm .em-o82').forEach((e) => { e.hidden = !$('#emO82').checked; });
  $$('#sweepForm .em-vl').forEach((e) => { e.hidden = !$('#emVlanOn').checked; });
  $('#emAddrHelp').textContent = {'4': 'Each client runs DHCP (Discover, Offer, Request, Ack).',
    '6': 'Each client runs DHCPv6 (Solicit, Advertise, Request, Reply) for one address (IA_NA). The default router comes from the router advertisements. Prefix delegation is not offered: TRex\'s clients cannot ask for it.',
    slaac: 'Each client forms its address from the prefix in the router advertisements (the A flag) and its MAC address.',
    dual: 'Each client runs DHCP and DHCPv6 side by side; both are measured.'}[addr];
  const nv = Math.max(1, +$('#emVlans').value || 1), nc = Math.max(1, +$('#emClients').value || 1), v0 = +$('#emVlanFirst').value || 1, sv = +$('#emSvlan').value || 0;
  $('#emVlanHelp').textContent = `VLANs ${v0}–${v0 + nv - 1}${sv ? ` inside outer VLAN ${sv} (802.1ad)` : ''}: ${nv >= nc ? 'one client per VLAN' : `client 1 in VLAN ${v0}, client 2 in ${Math.min(v0 + 1, v0 + nv - 1)}, ... round robin, about ${int(Math.ceil(nc / nv))} per VLAN`}. Port 0 must have no VLAN of its own. The device needs an address (and a DHCP pool or relay) in every VLAN.`;
  $$('#sweepForm .em-tr').forEach((e) => { e.hidden = !(t === 'neigh' || (t === 'dhcp' && $('#emReach').checked)); });
  $$('#sweepForm .em-v4').forEach((e) => { e.textContent = t === 'mcast' ? 'IGMP' : 'ARP'; });
  $$('#sweepForm .em-v6').forEach((e) => { e.textContent = t === 'mcast' ? 'MLD' : 'ND'; });
  $('#emVerOld').textContent = v6 ? 'MLDv1' : 'IGMPv2';
  $('#emVerNew').textContent = v6 ? 'MLDv2' : 'IGMPv3';
  $('#emGroup').placeholder = v6 ? 'ff3e::1:1' : '239.1.1.1';
  const n = Math.max(1, +$('#emHosts').value || 1);
  $('#emSteps').textContent = `Steps: ${emCounts(n).map(int).join(', ')} hosts. The traffic stops at the first step with loss.`;
  const g = Math.max(1, +$('#emGroups').value || 1);
  $('#emGroupsHelp').textContent = `Also sends to the ${int(Math.min(g, 100))} groups right after them, which nobody joins: they must not arrive.`;
}
function emEstimate() {
  const p = emParams();
  let t;
  if (p.test === 'dhcp') t = 20 + (p.rate ? p.clients / p.rate : 2) + p.wait / 2 + (p.vlans || 0) / 200 + (p.reach ? (p.trial + 5) * (p.addr === 'dual' ? 2 : 1) : 0);
  else if (p.test === 'neigh') t = 20 + emCounts(Math.max(1, p.hosts)).reduce((a, n) => a + p.warm + p.trial + 4 + n / 2000, 0);
  else t = 25 + 2 * (p.groups + Math.min(p.groups, 100)) * 3 / 2000 + (p.leave ? p.leave_wait + 6 : 0);
  return `${EM_NAME[p.test]} · switches TRex to its emulated-clients mode (about 15 s) · <b>at most about ${secs(t + 15)}</b>.`;
}
['#emClients', '#emRate', '#emWait', '#emHosts', '#emWarm', '#emPps', '#emTrial', '#emGroups', '#emLeaveWait', '#emVlans', '#emVlanFirst', '#emSvlan'].forEach((q) => $(q).addEventListener('input', syncSweepMode));
['#emReach', '#emLeave', '#emVlanOn', '#emO82'].forEach((q) => $(q).addEventListener('change', syncSweepMode));
$$('[data-name="emutest"] button, [data-name="emuipv"] button, [data-name="emver"] button, [data-name="emaddr"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
const EM_STAGES = {dhcp: [['dhcp', 'Clients get addresses'], ['reach', 'Traffic to every address']], neigh: [['neigh', 'More and more hosts']],
  mcast: [['join', 'Join and send'], ['leave', 'Leave and send again']]};
function renderEmu(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const em = (T && T.emu) || {}, live = T && T.phase === 'running', p = T ? T.params : emParams();
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const cur = em.current;
  tiles[0].querySelector('small').textContent = p.test === 'dhcp' ? 'Addresses given' : p.test === 'neigh' ? 'Hosts now' : 'Groups';
  $('#swSize').textContent = live ? (p.test === 'dhcp' ? int(em.leased || 0) : p.test === 'neigh' ? (cur ? int(cur.hosts) : '–') : int(p.groups)) : '–';
  $('#swSize').nextElementSibling.textContent = p.test === 'dhcp' ? `of ${int(p.clients)} clients` : p.test === 'neigh' ? `step ${cur ? cur.step : '–'}` : 'joined';
  $('#swRate').textContent = live && p.test !== 'mcast' && em.stage !== 'dhcp' ? int(p.pps) : '–';
  $('#swStep').textContent = 'packets/s';
  $('#swSent').textContent = $('#swRecv').textContent = '–';
  $('#sweepChart').parentElement.hidden = $('#sweepLegend').hidden = true;
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) {
    const order = (EM_STAGES[p.test] || []).filter(([k]) => !(k === 'reach' && !p.reach) && !(k === 'leave' && !p.leave)), at = order.findIndex(([k]) => k === em.stage);
    st.innerHTML = `<ol class="rfcparts">${order.map(([, txt], i) => `<li class="${T.phase === 'done' || (at >= 0 && i < at) ? 'done' : i === at ? 'now' : ''}">${txt}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`).join('')}</ol>`;
  }
  const el = $('#sweepResult');
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The emulated-client test could not run', esc(T.error)); return; }
  const R = T.result || {}, done = T.phase === 'done', sm = T.summary || {};
  if (R.error) { el.innerHTML = verdict('bad', '✖', 'The emulated-client test stopped', esc(R.error)) + emTables(R, p, em); return; }
  let o = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    sm.status === 'pass' ? 'All clients served' : sm.status === 'fail' ? 'Problems found' : 'Test finished', esc(sm.headline || '')) : '';
  o += emTables(R, p, em);
  el.innerHTML = o || '<p class="muted">Starting the emulated clients…</p>';
}
function emTables(R, p, em = {}) {
  let o = '';
  const dd = [R.dhcp, R.dhcp6].filter(Boolean);
  dd.forEach((d) => { o += emDhcpTable(d, p, dd.length > 1); });
  const n = R.neigh || (em.steps && em.steps.length ? {steps: em.steps} : null);
  if (n && n.steps && n.steps.length) {
    const what = (R.ipver || p.ipver) === 6 ? 'neighbour solicitations' : 'ARP requests';
    o += `<h3>Neighbour table <span class="muted">(IPv${R.ipver || p.ipver})</span></h3><table><thead><tr><th>Hosts</th><th>Sent</th><th>Arrived</th><th>Lost</th><th>${what} from the device</th><th class="l">Result</th></tr></thead><tbody>
      ${n.steps.map((x) => `<tr><th>${int(x.hosts)}</th><td>${int(x.sent)}</td><td>${int(x.received)}</td><td>${pct(x.loss_pct)}</td><td>${int(x.asked)}</td><td class="l"><span class="badge ${x.passed ? 'pass' : 'loss'}">${x.passed ? '✓ no loss' : x.received ? 'loss' : 'nothing arrived'}</span></td></tr>`).join('')}</tbody></table>`;
    if (n.max_ok != null || n.first_fail != null) o += `<p class="help">${n.max_ok ? `Every host reached with <b>${int(n.max_ok)}</b> hosts` : 'No step without loss'}${n.first_fail ? `; with ${int(n.first_fail)} packets were lost: the device's neighbour table (or its rate of asking) ends in between.` : '.'}</p>`;
  }
  const m = R.mcast;
  if (m) {
    const row = (x, title) => `<tr><th>${title}</th><td>${int(x.joined_got)} of ${int(x.joined)}</td><td>${int(x.unjoined_got)} of ${int(x.unjoined)}</td><td>${int(x.packets)}</td></tr>`;
    o += `<h3>Multicast <span class="muted">(${(R.ipver || p.ipver) === 6 ? 'MLDv' : 'IGMPv'}${p.version})</span></h3><table><thead><tr><th></th><th>Joined groups that arrived</th><th>Unjoined groups that arrived</th><th>Packets</th></tr></thead><tbody>
      ${row(m.join, 'After joining')}${m.leave ? row(m.leave, `${p.leave_wait} s after leaving`) : ''}</tbody></table>`;
    if (m.join.joined_missing && m.join.joined_missing.length) o += `<p class="help">Missing, for example: ${m.join.joined_missing.slice(0, 6).map(esc).join(', ')}</p>`;
    if (m.join.unjoined_leaked && m.join.unjoined_leaked.length) o += `<p class="help">Flooded, for example: ${m.join.unjoined_leaked.slice(0, 6).map(esc).join(', ')}</p>`;
    if (m.problems && m.problems.length) o += `<div class="explain"><b>Problems:</b><ul>${m.problems.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>`;
  }
  const probs = dd.flatMap((d) => (d.problems || []).map((x) => (dd.length > 1 ? `IPv${d.fam || 4}: ` : '') + x));
  if (probs.length) o += `<div class="explain"><b>Problems:</b><ul>${probs.map((x) => `<li>${esc(x)}</li>`).join('')}</ul></div>`;
  return o;
}
const EM_HOW = {dhcp: 'DHCP', dhcpv6: 'DHCPv6', slaac: 'SLAAC'};
function emDhcpTable(d, p, both) {
  const six = d.fam === 6, vl = d.vlans, more = (n, l) => (n > l.length ? ', ...' : '');
  let o = `<h3>${EM_HOW[d.how] || 'DHCP'}${both ? ` <span class="muted">(IPv${d.fam})</span>` : ''}</h3><table><tbody>
      <tr><th>Clients with an address</th><td>${int(d.leased)} of ${int(d.clients)}${d.missing ? ` <span class="badge loss">${int(d.missing)} without</span>` : ' <span class="badge pass">✓ all</span>'}</td></tr>
      <tr><th>Time until all had one</th><td>${d.t_all != null ? secs(d.t_all) : '–'}${d.t_half != null ? ` <small class="muted">(half: ${secs(d.t_half)})</small>` : ''}</td></tr>
      <tr><th>Addresses per second</th><td>${d.rate}</td></tr>
      <tr><th>Addresses given</th><td>${d.first ? `${esc(d.first)} – ${esc(d.last)}` : '–'}${d.duplicates && d.duplicates.length ? ` <span class="badge loss">${d.duplicates.length} given twice</span>` : ''}</td></tr>
      <tr><th>${six ? 'Router (from the router advertisements)' : 'Default gateway'}</th><td>${d.gateways && d.gateways.length ? d.gateways.map(esc).join(', ') : '<span class="badge loss">none</span>'}</td></tr>
      ${vl ? `<tr><th>VLANs</th><td>${int(vl.full)} of ${int(vl.count)} with every client served${vl.empty ? ` <span class="badge loss">${int(vl.empty)} with none</span> <small class="muted">${vl.empty_list.join(', ')}${more(vl.empty, vl.empty_list)}</small>` : ''}${vl.partial ? ` <span class="badge warn">${int(vl.partial)} with some</span> <small class="muted">${vl.partial_list.join(', ')}${more(vl.partial, vl.partial_list)}</small>` : ''}</td></tr>` : ''}
      ${!six && p.o82 ? `<tr><th>Option 82 sent</th><td><small>circuit ID <code>${esc(p.circuit || '')}</code>${p.remote ? `, remote ID <code>${esc(p.remote)}</code>` : ''}</small></td></tr>` : ''}
      ${d.counters && Object.keys(d.counters).length ? `<tr><th>${d.how === 'slaac' ? 'Neighbour discovery' : EM_HOW[d.how] || 'DHCP'} messages <small class="muted">(${d.how === 'slaac' ? 'all clients' : 'first 20 clients'})</small></th><td><small>${Object.entries(d.counters).map(([k, v]) => `${esc(k)} ${int(v)}`).join(' · ')}</small></td></tr>` : ''}
      ${d.reach ? `<tr><th>Traffic to the ${int(d.reach.hosts)} addresses</th><td>${int(d.reach.sent)} sent, ${int(d.reach.received)} arrived (${pct(d.reach.loss_pct)} lost) <span class="badge ${d.reach.passed ? 'pass' : 'loss'}">${d.reach.passed ? '✓ no loss' : 'loss'}</span></td></tr>` : ''}
      </tbody></table>`;
  if (d.timeline && d.timeline.length > 1) o += `<p class="help">Addresses over time: ${d.timeline.filter((x, i, a) => i === 0 || i === a.length - 1 || i % Math.ceil(a.length / 8) === 0).map(([t, n]) => `${secs(t)}: ${int(n)}`).join(' · ')}</p>`;
  return o;
}

// ------------------------------------------------------------------ overlay tunnels
const OV_NAME = {vxlan: 'VXLAN', geneve: 'Geneve', gre: 'GRE', ipip: 'IP-in-IP', esp: 'IPsec ESP', natt: 'ESP in UDP 4500 (NAT-T)'};
const OV_OVERHEAD = {vxlan: 50, geneve: 50, gre: 28, ipip: 20, esp: 28, natt: 36};   // overlay.py OVERHEAD
const OV_ID = {vxlan: 'VNI', geneve: 'VNI', gre: 'GRE key', esp: 'SPI', natt: 'SPI'};
const OV_PART = {check: 'Check: whole, in pieces or lost', throughput: 'Throughput per packet size', scale: 'Tunnel scale'};
const OV_HELP = {vxlan: 'UDP 4789, 50 B of headers (outer IPv4, UDP, VXLAN and the inner Ethernet header): a full 1,500 B packet needs an IP MTU of 1,550 B on the path.',
  geneve: 'UDP 6081, 50 B of headers without options, as VXLAN.', gre: 'IP protocol 47 with a key per tunnel, 28 B of headers (outer IPv4, GRE with key).',
  ipip: 'IP protocol 4, 20 B (the outer IPv4 header). No tunnel number: no tunnel scale.',
  esp: 'IP protocol 50 with an SPI per tunnel. TRex sends ESP-shaped packets that are not really encrypted: this tests that a firewall or NAT lets IPsec through at speed, not an IPsec end.',
  natt: 'ESP inside UDP 4500, as IPsec uses through NAT. Not really encrypted, as ESP.'};
function ovTags() { return Math.max(0, ...((S && S.ports) || []).map((p) => [(p.cfg || {}).vlan, (p.cfg || {}).vlan_outer].filter((v) => String(v || '').trim()).length)); }
const ovEsp = (t) => t === 'esp' || t === 'natt' ? 14 - 20 : 0;                 // ESP: trailer and ICV, but no inner IP header
function ovMin(t = segValue('ovtype')) { return Math.max(64, 4 + 14 + 4 * ovTags() + OV_OVERHEAD[t] + 20 + 8 + 4 + ovEsp(t)); }
function ovInner(size, t) { return size - 4 - 14 - 4 * ovTags() - OV_OVERHEAD[t] - ovEsp(t); }
function ovParams() {
  const t = segValue('ovtype'), ep = segValue('ovsetup') === 'endpoint';
  const parts = [['check', '#ovCheck'], ['throughput', '#ovTp'], ['scale', '#ovScale']].filter(([k, q]) => $(q).checked && (k !== 'scale' || t !== 'ipip')).map(([k]) => k);
  return {pairs: selectedPairs('sweep').slice(0, 1), direction: segValue('sdirection'), type: t, setup: segValue('ovsetup'), parts,
    sizes: sweepSizes.filter((x) => x.on && x.v >= ovMin()).map((x) => x.v), method: 'search', trial: +$('#sweepTrial').value, precision: +$('#sweepPrec').value, tolerance: 0,
    latency: !ep && $('#sweepLatency').checked, tunnels: +$('#ovTunnels').value, first: $('#ovFirst').value.trim(), host: $('#ovHost').value.trim(),
    server: $('#ovServer').value.trim(), remote: ep ? $('#ovRemote').value.trim() : '', spread: $('#ovSpread').checked,
    scale_max: +$('#ovScaleMax').value, scale_rate: +$('#ovScaleRate').value, scale_size: +$('#ovScaleSize').value, scale_trial: +$('#ovScaleTrial').value,
    dscp: +$('#dscp_sweep').value || 0};
}
function syncOverlay() {
  const t = segValue('ovtype'), ipsec = t === 'esp' || t === 'natt';
  if (ipsec && segValue('ovsetup') === 'endpoint') $$('[data-name="ovsetup"] button').forEach((b) => b.classList.toggle('on', b.dataset.v === 'path'));
  $$('[data-name="ovsetup"] button[data-v="endpoint"]').forEach((b) => { b.disabled = ipsec; });
  const ep = segValue('ovsetup') === 'endpoint', p = ovParams();
  $('#ovTypeHelp').textContent = OV_HELP[t];
  $$('#sweepForm .ov-ep').forEach((e) => { e.hidden = !ep; });
  $$('#sweepForm .ov-id').forEach((e) => { e.hidden = t === 'ipip'; });
  $$('#sweepForm .ov-sp').forEach((e) => { e.hidden = !['vxlan', 'geneve', 'natt'].includes(t); });
  $$('#sweepForm .ov-sc').forEach((e) => { e.hidden = !p.parts.includes('scale'); });
  $$('#sweepForm .ov-lat').forEach((e) => { e.hidden = ep; });
  if (OV_ID[t]) $('#ovFirstL').textContent = 'First ' + OV_ID[t];
  const n = Math.max(1, p.tunnels), first = parseInt(p.first) || 0;
  $('#ovRanges').textContent = `Inner hosts ${p.host}${n > 1 ? ' and up (' + int(n) + ')' : ''}${OV_ID[t] ? `, ${OV_ID[t]} ${int(first)}${n > 1 ? '–' + int(first + n - 1) : ''}` : ''}.`;
}
function ovEstimate() {
  const p = ovParams();
  if (!p.parts.length) return '<span style="color:var(--bad)">Tick at least one part.</span>';
  const steps = 1 + Math.ceil(Math.log2(100 / (p.precision || 1)));
  let t = 10 + (p.parts.includes('check') ? 12 : 0);
  if (p.parts.includes('throughput')) t += p.sizes.length * steps * (p.trial + 4);
  if (p.parts.includes('scale')) { let n = 1000, k = 1; while (n < p.scale_max) { n *= 4; k++; } t += (k + 4) * (p.scale_trial + 4); }
  const small = sweepSizes.filter((x) => x.on && x.v < ovMin()).map((x) => x.v);
  return `${p.parts.map((x) => OV_PART[x]).join(' · ')} · <b>at most about ${secs(t)}</b>${small.length ? ` · ${small.join(', ')} B left out (too small for ${OV_NAME[p.type]})` : ''}.`;
}
['#ovCheck', '#ovTp', '#ovScale', '#ovTunnels', '#ovFirst', '#ovHost', '#ovScaleMax', '#ovScaleTrial'].forEach((q) => $(q).addEventListener('input', syncSweepMode));
['#ovCheck', '#ovTp', '#ovScale'].forEach((q) => $(q).addEventListener('change', syncSweepMode));
$$('[data-name="ovtype"] button, [data-name="ovsetup"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncSweepMode)));
const OV_OUT = {whole: ['pass', '✓ whole'], pieces: ['running', 'in pieces'], lost: ['loss', 'lost']};
function renderOverlay(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const ov = (T && T.ovl) || {}, live = T && T.phase === 'running', last = T && samples[samples.length - 1], p = T ? T.params : ovParams();
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const pairs = dirsOf(p.direction, p.pairs || [0]);
  const sc = T && T.sweep && T.sweep.current, oc = ov.current, scaling = ov.part === 'scale';
  tiles[0].querySelector('small').textContent = scaling ? 'Tunnels now' : 'Now testing';
  $('#swSize').textContent = live ? (scaling ? (oc ? int(oc.tunnels) : '–') : sc && ov.part === 'throughput' ? `${sc.size} B` : '–') : '–';
  $('#swSize').nextElementSibling.textContent = scaling ? `step ${oc ? oc.step : '–'}` : 'packet size';
  $('#swRate').textContent = live ? (scaling ? `${+p.scale_rate} %` : sc && ov.part === 'throughput' ? `${+sc.rate.toFixed(2)} %` : '–') : '–';
  $('#swStep').textContent = scaling ? `of the line · ${p.scale_size} B` : '% of the line';
  $('#swSent').textContent = live && last ? gbps(pairs.reduce((a, [t]) => a + last['tx' + t], 0)) : '–';
  $('#swRecv').textContent = live && last ? gbps(pairs.reduce((a, [, r]) => a + last['rx' + r], 0)) : '–';
  const R = (T && T.result) || {}, rows = R.throughput || (T && ov.part === 'throughput' && T.sweep && T.sweep.rows) || [];
  $('#sweepChart').parentElement.hidden = $('#sweepLegend').hidden = !rows.length;
  drawBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Highest speed without loss'}, {color: '#1f8a46', label: 'Full line rate, no loss'}]);
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) {
    const order = p.parts || [], at = order.indexOf(ov.part);
    st.innerHTML = `<ol class="rfcparts">${order.map((k, i) => `<li class="${T.phase === 'done' || (at >= 0 && i < at) ? 'done' : i === at ? 'now' : ''}">${OV_PART[k]}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`).join('')}</ol>`;
  }
  const el = $('#sweepResult');
  if (!T) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The overlay test could not run', esc(T.error)); return; }
  const done = T.phase === 'done', sm = T.summary || {};
  let o = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    sm.status === 'pass' ? 'Tunnels OK' : sm.status === 'fail' ? 'Problems found' : 'Overlay test finished', esc(sm.headline || '')) : '';
  const ck = R.check || ov.check;
  if (ck) {
    o += `<h3>1. Check</h3><table><thead><tr><th>Inner packet</th><th>Frame</th><th>Port</th><th class="l">What arrived</th></tr></thead><tbody>
      ${ck.rows.map((r) => { const [c, txt] = OV_OUT[r.outcome] || ['waiting', r.outcome]; const bad = r.items.filter((x) => !x[1]);
        return `<tr><th>${r.size} B</th><td>${r.frame} B</td><td>${r.from} → ${r.to}</td><td class="l"><span class="badge ${bad.length ? 'loss' : c}">${bad.length ? 'wrong' : txt}</span>
          ${bad.length ? `<small class="bad">${bad.map((x) => esc(x[0].toLowerCase() + ' (' + x[2] + ')')).join('; ')}</small>` : ''}</td></tr>`; }).join('')}</tbody></table>`;
    if (ck.mtu_note) o += `<div class="explain"><b>MTU:</b> ${esc(ck.mtu_note)}</div>`;
  }
  if (rows.length) o += `<h3>2. Throughput per packet size</h3><table><thead><tr><th>Packet size</th><th>Highest speed without loss</th><th>Gbit/s</th><th>Million packets/s</th><th class="l">Result</th></tr></thead>
    <tbody>${rows.map((r) => { const b = r.best; let [cls, txt] = SW_STATUS[r.status] || ['waiting', r.status];
      if (r.status === 'pass') [cls, txt] = b && b.rate >= 100 - (p.precision || 1) ? ['pass', '✓ Full line rate'] : ['running', 'Limit found'];
      return `<tr><th>${r.size} B <small class="muted">(${Math.max(0, ovInner(r.size, p.type))} B inside)</small></th><td>${b ? +b.rate.toFixed(2) + ' %' : '–'}</td><td>${b ? gbps(b.gbps) : '–'}</td><td>${b ? b.mpps.toFixed(2) : '–'}</td><td class="l"><span class="badge ${cls}">${txt}</span></td></tr>`; }).join('')}</tbody></table>`;
  const ss = R.scale || ov.res;
  if (ss && ss.steps && ss.steps.length) o += `<h3>3. Tunnel scale</h3><table><thead><tr><th>Tunnels</th><th>Loss</th><th class="l">Result</th></tr></thead><tbody>
    ${[...ss.steps].sort((x, y) => x.tunnels - y.tunnels).map((x) => `<tr><th>${int(x.tunnels)}</th><td>${x.loss_pct.toFixed(3)} %</td><td class="l">${x.passed ? '<span class="badge pass">✓ no loss</span>' : '<span class="badge loss">loss</span>'}</td></tr>`).join('')}</tbody></table>`;
  el.innerHTML = o || '<p class="muted">Starting…</p>';
}
function renderGtp(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const g = (T && T.gtp) || {}, live = T && T.phase === 'running', last = T && samples[samples.length - 1], p = T ? T.params : gtpParams();
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const pairs = T ? dirsOf(p.direction, p.pairs || [0]) : dirsOf(segValue('sdirection'), selectedPairs('sweep'));
  const scaling = g.phase === 'scale', sc = T && T.sweep && T.sweep.current, gc = g.current;
  tiles[0].querySelector('small').textContent = scaling ? 'Tunnels now' : 'Now testing';
  $('#swSize').textContent = live ? (scaling ? (gc ? int(gc.tunnels) : '–') : sc ? `${sc.size} B` : '–') : '–';
  $('#swSize').nextElementSibling.textContent = scaling ? `step ${gc ? gc.step : '–'}` : 'packet size';
  $('#swRate').textContent = live ? (scaling ? `${+p.scale_rate} %` : sc ? `${+sc.rate.toFixed(2)} %` : '–') : '–';
  $('#swStep').textContent = scaling ? `of the line · ${p.scale_size} B` : live && sc ? `of the line · step ${sc.step} of up to ${p.max_steps || '…'}` : '% of the line';
  $('#swSent').textContent = live && last ? gbps(pairs.reduce((a, [t]) => a + last['tx' + t], 0)) : '–';
  $('#swRecv').textContent = live && last ? gbps(pairs.reduce((a, [, r]) => a + last['rx' + r], 0)) : '–';
  const rows = (T && T.result && T.result.throughput) || (T && T.sweep && T.sweep.rows) || [];
  $('#sweepChart').parentElement.hidden = $('#sweepLegend').hidden = !rows.length && !!T;
  drawBars($('#sweepChart'), rows);
  legend($('#sweepLegend'), [{color: '#2b5fd9', label: 'Highest speed without loss'}, {color: '#1f8a46', label: 'Full line rate, no loss'}]);
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) {
    const order = [p.throughput !== false ? 'throughput' : null, p.scale ? 'scale' : null].filter(Boolean), at = order.indexOf(g.phase);
    st.innerHTML = `<ol class="rfcparts">${order.map((k, i) => `<li class="${g.phase === 'done' || T.phase === 'done' || i < at ? 'done' : i === at ? 'now' : ''}">${GTP_PART[k]}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`).join('')}</ol>`;
  }
  const el = $('#sweepResult');
  const steps = (T && T.result && T.result.scale && T.result.scale.steps) || g.steps || [];
  if (!T || (!rows.length && !steps.length && !T.error && T.phase !== 'done')) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The GTP-U test could not run', esc(T.error)); return; }
  const done = T.phase === 'done', sm = T.summary || {};
  const v = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    sm.status === 'pass' ? 'No loss' : sm.status === 'fail' ? 'Packets were lost' : 'GTP-U test finished', esc(sm.headline || '')) : '';
  const hasLat = rows.some((r) => r.best && r.best.lat_avg != null);
  const tp = rows.length ? `<h3>1. Throughput per packet size <span class="muted">(${int(p.tunnels)} tunnels)</span></h3><table>
    <thead><tr><th>Packet size</th><th>Highest speed without loss</th><th>Gbit/s</th><th>Million packets/s</th>${hasLat ? '<th>Delay avg / max</th>' : ''}<th class="l">Result</th></tr></thead>
    <tbody>${rows.map((r) => { const b = r.best; let [cls, txt] = SW_STATUS[r.status] || ['waiting', r.status];
      if (r.status === 'pass') [cls, txt] = b && b.rate >= 100 - (p.precision || 1) ? ['pass', '✓ Full line rate'] : ['running', 'Limit found'];
      return `<tr><th>${r.size} B <small class="muted">(${r.size - GTP_OVERHEAD} B without the tunnel)</small></th><td>${b ? +b.rate.toFixed(2) + ' %' : '–'}</td><td>${b ? gbps(b.gbps) : '–'}</td>
        <td>${b ? b.mpps.toFixed(2) : '–'} <span class="muted">/ ${r.line_mpps.toFixed(2)}</span></td>
        ${hasLat ? `<td>${b && b.lat_avg != null ? `${usec(b.lat_avg)} / ${usec(b.lat_max)}` : '–'}</td>` : ''}
        <td class="l"><span class="badge ${cls}">${txt}</span></td></tr>`; }).join('')}</tbody></table>` : '';
  const R = (T.result && T.result.scale) || g.res || {};
  const sct = steps.length ? `<h3>2. Tunnel scale <span class="muted">(${p.scale_size} B at ${+p.scale_rate} % of the line, ${p.scale_trial} s per step)</span></h3><table>
    <thead><tr><th>Tunnels</th><th>Lost</th><th>Gbit/s received</th>${steps.some((x) => x.lat_avg != null) ? '<th>Delay avg / max</th>' : ''}<th class="l">Result</th></tr></thead>
    <tbody>${[...steps].sort((a, b) => a.tunnels - b.tunnels).map((x) => `<tr><th>${int(x.tunnels)}</th><td>${pct(x.loss_pct)}</td><td>${gbps(x.gbps)}</td>
      ${steps.some((y) => y.lat_avg != null) ? `<td>${x.lat_avg != null ? `${usec(x.lat_avg)} / ${usec(x.lat_max)}` : '–'}</td>` : ''}
      <td class="l"><span class="badge ${x.passed ? 'pass' : 'loss'}">${x.passed ? '✓ No loss' : x.got ? 'Loses packets' : 'Nothing got through'}</span>${x.tester ? ' <small class="warntxt">tester limit</small>' : ''}</td></tr>`).join('')}</tbody></table>`
    + (R.max_ok ? `<p class="help">Most tunnels without loss: <b>${int(R.max_ok)}</b>${R.first_fail ? `; with ${int(R.first_fail)} packets were lost` : R.max_ok >= R.max ? ' (the most tried)' : ''}.</p>` : '') : '';
  el.innerHTML = v + tp + sct + (done ? testerNote(T.result || {}) : '')
    + `<div class="explain"><b>What the numbers mean:</b><ul>
      <li>Packet sizes are the frames with the tunnel: the inner packet is 36 B (outer IPv4, UDP, GTP-U) smaller.${p.setup === 'upf' ? ' On the N6 side the packets are that much smaller too.' : ''}</li>
      <li>Speeds are per sending port, as a share of the line on the tunnel side${pairs.length > 1 ? `; Gbit/s and packets/s are totals of all ${pairs.length} directions` : ''}.</li>
      ${p.setup === 'upf' ? '<li>Delay is not measured with a UPF: TRex times packets by their outermost header, which the UPF adds or removes.</li>' : ''}
      </ul>${done && T.id ? ` <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the report</a>.` : ''}</div>`;
}

// ------------------------------------------------------------------ GTP-U MTU test (live)
// runs of sizes with the same outcome become one row: "1200 – 1360 B" (the limit stays visible as a run's end)
function mtuRuns(rows) {
  const out = [];
  rows.forEach((x) => {
    const l = out[out.length - 1];
    if (l && l.outcome === x.outcome && l.pieces === x.pieces && l.arrived === x.arrived && l.icmp_mtu === x.icmp_mtu) { l.to = x.size; l.frameTo = x.frame; l.n++; }
    else out.push(Object.assign({}, x, {to: x.size, frameTo: x.frame, n: 1}));
  });
  return out;
}
const MTU_BADGE = {whole: ['pass', '✓ In one piece'], outer: ['running', 'Tunnel packet fragmented'], inner: ['running', 'User packet fragmented'],
  icmp: ['loss', 'Dropped, ICMP "too big"'], dropped: ['loss', 'Dropped, no message'], partial: ['loss', 'Only some arrived']};
function renderMtu(T) {
  progress($('#sweepProg'), T);
  if (T && T.phase === 'running') $('#sweepProg span').textContent = `${secs(T.elapsed || 0)} so far · at most about ${secs(Math.max(0, (T.duration || 0) - (T.elapsed || 0)))} left`;
  const mt = (T && T.mtu) || {}, R = T && T.result, ds = (R && R.dirs) || mt.dirs || [], live = T && T.phase === 'running', cur = mt.current;
  const tiles = $('#swSize').parentElement.parentElement.querySelectorAll('.tile');
  const set = (i, label, val, sub, cls) => { tiles[i].querySelector('small').textContent = label; tiles[i].querySelector('b').textContent = val; tiles[i].querySelector('em').textContent = sub; tiles[i].className = 'tile ' + (cls || ''); };
  const lim = (d) => { const w = (d.rows || []).filter((x) => x.outcome === 'whole').map((x) => x.size), b = (d.rows || []).filter((x) => x.outcome !== 'whole').map((x) => x.size);
    const bad = b.length ? Math.min(...b) : null; return [d.largest_whole != null ? d.largest_whole : Math.max(-1, ...w.filter((x) => bad == null || x < bad)), bad]; };
  const d0 = ds[0], [good, bad] = d0 ? lim(d0) : [null, null];
  set(0, 'Now', !T ? '–' : live ? (mt.stage === 'speed' ? 'speed' : `round ${mt.round || 1}`) : 'done', mt.stage === 'speed' ? 'what fragmenting costs' : 'probing sizes');
  set(1, 'Largest whole', good != null && good >= 0 ? `${good} B` : '–', `user packet${ds.length > 1 ? `, port ${d0.from} → ${d0.to}` : ''}`, good != null && good >= 0 ? 'good' : '');
  set(2, 'First not whole', bad != null ? `${bad} B` : '–', bad != null && d0 ? (MTU_BADGE[(d0.rows.find((x) => x.size === bad) || {}).outcome] || ['', ''])[1] : 'user packet');
  set(3, live && cur ? 'Speed step' : 'Fragmenting costs', live && cur ? `${cur.rate} %` : d0 && d0.speed && d0.speed.cost_pct != null ? `${d0.speed.cost_pct} %` : '–',
    live && cur ? `${cur.size} B${cur.pieces > 1 ? `, ${cur.pieces} pieces` : ''}` : 'of the packets per second');
  const st = $('#burstSteps');
  st.hidden = !T;
  if (T) st.innerHTML = `<ol class="rfcparts">${['Probe sizes, then byte by byte', ...(T.params.speed ? ['Cost of fragmenting'] : [])].map((k, i) => {
    const at = mt.stage === 'speed' ? 1 : mt.stage === 'done' || T.phase === 'done' ? 9 : 0;
    return `<li class="${i < at ? 'done' : i === at ? 'now' : ''}">${k}${i === at && live ? ` <small>${esc(S.message || '')}</small>` : ''}</li>`; }).join('')}</ol>`;
  const el = $('#sweepResult');
  if (!T || (!ds.length && !T.error && T.phase !== 'done')) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error) { el.innerHTML = verdict('bad', '✖', 'The GTP-U MTU test could not run', esc(T.error)); return; }
  const done = T.phase === 'done', sm = T.summary || {};
  const v = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    {pass: 'Every size crosses whole', fail: 'Big packets are lost', warn: 'Check the result'}[sm.status] || 'Tunnel MTU found', esc(sm.headline || '')) : '';
  el.innerHTML = v + ds.map((d) => `<h3>Port ${d.from} → ${d.to}${d.path_mtu ? ` <span class="muted">(path MTU ${d.path_mtu} B)</span>` : ''}</h3><table>
    <thead><tr><th>User packet</th><th>Frame with the tunnel</th><th>Arrived</th><th class="l">What happened</th></tr></thead>
    <tbody>${mtuRuns(d.rows || []).map((x) => { const b = MTU_BADGE[x.outcome] || ['waiting', x.outcome];
      return `<tr><th>${x.n > 1 ? `${x.size} – ${x.to} B <small class="muted">(${x.n} sizes)</small>` : `${x.size} B`}</th><td>${x.n > 1 ? `${x.frame} – ${x.frameTo}` : x.frame} B</td><td>${x.arrived} of ${(R && R.copies) || 5}${x.n > 1 ? ' each' : ''}</td>
        <td class="l"><span class="badge ${b[0]}">${esc(b[1])}</span>${x.pieces > 1 ? ` <small>${x.pieces} pieces</small>` : ''}${x.icmp_mtu ? ` <small>MTU ${x.icmp_mtu}</small>` : ''}</td></tr>`; }).join('')}</tbody></table>
    ${d.speed && d.speed.whole ? `<p class="help">Highest speed without loss: ${d.speed.whole.size} B whole ${d.speed.whole.rate} % of the line (${d.speed.whole.mpps.toFixed(3)} million packets/s),
      ${d.speed.frag.size} B fragmented ${d.speed.frag.rate} % (${d.speed.frag.mpps.toFixed(3)} million packets/s)${d.speed.cost_pct != null ? ` — <b>${d.speed.cost_pct} % fewer packets per second</b>` : ''}.</p>` : ''}`).join('')
    + `<div class="explain"><b>How it works:</b> ${(R && R.copies) || 5} marked packets of each size went through the tunnel slowly, and every port captured what arrived, so loss here is never for speed reasons.
      The user packet is the IPv4 packet inside the tunnel; the frame adds 36 B of tunnel headers and Ethernet.
      ${R && R.capture ? `<a href="/api/results/${encodeURIComponent(T.id)}/capture.pcap">Download the capture</a> (${int(R.capture.count)} frames, opens in Wireshark).` : ''}
      ${done && T.id ? ` <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the report</a>.` : ''}</div>`;
}

// ------------------------------------------------------------------ routing tests (BGP / OSPF)
const R_STEPS = [1000, 10000, 50000, 100000, 200000, 500000, 1000000, 2000000];
const R_EVENT = {withdraw: 'Primary withdraws its routes', close: 'Primary closes its session', silent: 'Primary goes silent'};
function routeSteps(top) { return [...R_STEPS.filter((x) => x < top), top]; }
const R_PREFIX = {4: '20.0.0.0/24', 6: '2001:db8:1000::/64'}, R_SUBNET = {4: 24, 6: 64};
function routeParams() {
  const test = segValue('rtest'), conv = test === 'converge', bgp = segValue('rproto') === 'bgp', v = (q) => $(q).value.trim();
  const v6 = segValue('ripver') === '6', sfx = v6 ? '6' : '';
  const p = {pairs: selectedPairs('route').slice(0, 1), test, protocol: segValue('rproto'), ipver: v6 ? 6 : 4, prefix: v('#rPrefix'),
    pps: +$('#rPps').value || 0, size: +$('#rSize').value, wait: +$('#rWait').value};
  p['subnet' + sfx] = +$('#rSubnet').value;
  if (v('#rNode')) p['node' + sfx] = v('#rNode');
  if (v('#rNeighbor')) p['neighbor' + sfx] = v('#rNeighbor');
  if (conv) {
    Object.assign(p, {routes: +$('#rRoutes').value, steady: +$('#rSteady').value,
      events: [['withdraw', '#rEvWithdraw'], ['close', '#rEvClose'], ['silent', '#rEvSilent']].filter(([, q]) => $(q).checked).map(([e]) => e)});
    if (v('#rBackup')) p['backup' + sfx] = v('#rBackup');
    if (v('#rBackupNb')) p['backup_neighbor' + sfx] = v('#rBackupNb');
    if ($('#rBfd').checked) Object.assign(p, {bfd: true, bfd_ms: +$('#rBfdMs').value, bfd_mult: +$('#rBfdMult').value});
  } else if (test === 'flap') {
    Object.assign(p, {routes: +$('#rRoutes').value, flap_routes: +$('#rFlapRoutes').value, flap_period: +$('#rFlapPeriod').value, duration: +$('#rDuration').value});
  } else p.max_routes = +$('#rMax').value;
  if (bgp) {
    Object.assign(p, {local_as: +$('#rLocalAs').value, peer_as: +$('#rPeerAs').value, hold: +$('#rHold').value});
    if ($('#rPassword').value) p.password = $('#rPassword').value;
  } else Object.assign(p, {area: v('#rArea'), hello: +$('#rHello').value, dead: +$('#rDead').value, net_type: segValue('rnet')});
  return p;
}
let rIpver = '4';
function ip6Plus(ip, n) {                            // IPv6 address + n, or null
  try {
    let [h, t] = String(ip || '').split('::');
    if (!ip || String(ip).split('::').length > 2) return null;
    const hs = h ? h.split(':') : [], ts = t !== undefined && t ? t.split(':') : [];
    const groups = t === undefined ? hs : [...hs, ...Array(8 - hs.length - ts.length).fill('0'), ...ts];
    if (groups.length !== 8 || groups.some((g) => !/^[0-9a-f]{1,4}$/i.test(g))) return null;
    let v = groups.reduce((a, g) => (a << 16n) + BigInt(parseInt(g, 16)), 0n) + BigInt(n);
    const out = []; for (let i = 0; i < 8; i++) { out.unshift((v & 0xffffn).toString(16)); v >>= 16n; }
    return out.join(':').replace(/(^|:)0(:0)+(:|$)/, '::').replace(/:::+/, '::');
  } catch (x) { return null; }
}
function ip6Net1(ip, len) {                          // the network's ::1, for a /64 or shorter
  const a = ip6Plus(ip, 0); if (!a || len > 64) return null;
  const g = a.includes('::') ? null : a.split(':');
  const full = g || (() => { const [h, t] = a.split('::'), hs = h ? h.split(':') : [], ts = t ? t.split(':') : []; return [...hs, ...Array(8 - hs.length - ts.length).fill('0'), ...ts]; })();
  const keep = Math.floor(len / 16), rest = len % 16, out = full.map((x, i) => i < keep ? x : i === keep && rest ? (parseInt(x, 16) & (0xffff << (16 - rest)) & 0xffff).toString(16) : '0');
  out[7] = '1';
  return ip6Plus(out.join(':'), 0);
}
function syncRoute() {
  const test = segValue('rtest'), conv = test === 'converge', flap = test === 'flap', bgp = segValue('rproto') === 'bgp', v6 = segValue('ripver') === '6';
  if (segValue('ripver') !== rIpver) {                // a new IP version: swap the defaults the user did not change
    const old = rIpver; rIpver = segValue('ripver');
    if (!$('#rPrefix').value.trim() || $('#rPrefix').value.trim() === R_PREFIX[old]) $('#rPrefix').value = R_PREFIX[rIpver];
    if (+$('#rSubnet').value === R_SUBNET[old]) $('#rSubnet').value = R_SUBNET[rIpver];
    $('#rSubnet').max = v6 ? 126 : 30; $('#rSubnet').min = v6 ? 16 : 8;
  }
  $$('#routeForm .r-bgp').forEach((e) => { e.hidden = !bgp; });
  $$('#routeForm .r-ospf').forEach((e) => { e.hidden = bgp; });
  $$('#routeForm .r-scale').forEach((e) => { e.hidden = test !== 'scale'; });
  $$('#routeForm .r-conv').forEach((e) => { e.hidden = !conv; });
  $$('#routeForm .r-flap').forEach((e) => { e.hidden = !flap; });
  $$('#routeForm .r-routes').forEach((e) => { e.hidden = !conv && !flap; });
  $$('#routeForm .r-v6').forEach((e) => { e.hidden = !v6; });
  $$('#routeForm .r-bfd').forEach((e) => { e.hidden = !conv || !$('#rBfd').checked; });
  $('#rRoutesL').textContent = flap ? 'Stable routes' : 'Routes';
  $('#rRoutesU').textContent = flap ? 'with traffic, never withdrawn' : 'announced by both peers';
  $('#rPrefixHelp').textContent = v6 ? 'The prefixes follow on from it (2001:db8:1000::/64, 2001:db8:1000:1::/64, …), /16 to /64. Traffic goes to the ::1 address of each.'
    : 'The prefixes follow on from it (20.0.0.0/24, 20.0.1.0/24, …). Traffic goes to the .1 address of each.';
  $('#rNeighbor').placeholder = $('#rBackupNb').placeholder = v6 ? "the network's ::1" : "the port's gateway";
  const k = selectedPairs('route')[0] || 0, a = 2 * k, b = a + 1, cfg = (p) => ((S && S.ports[p]) || {}).cfg || {};
  const ca = cfg(a), cb = cfg(b), plus = (ip) => (v6 ? ip6Plus(ip || '', 1) : ipPlus(ip || '', 1)) || '?';
  const len = +$('#rSubnet').value || 64;
  const l2 = [a, b].filter((p) => cfg(p).mode && cfg(p).mode !== 'L3');
  const node = $('#rNode').value.trim() || plus(v6 ? cb.ipv6 : cb.ip), nb = $('#rNeighbor').value.trim() || (v6 ? ip6Net1(cb.ipv6, len) : cb.gw) || '?';
  const bk = $('#rBackup').value.trim() || plus(v6 ? ca.ipv6 : ca.ip), bnb = $('#rBackupNb').value.trim() || (v6 ? ip6Net1(ca.ipv6, len) : ca.gw) || '?';
  const bfd = conv && $('#rBfd').checked ? `, with BFD (${+$('#rBfdMs').value} ms × ${+$('#rBfdMult').value})` : '';
  const rt = bgp ? `a BGP${v6 ? ' (IPv6)' : ''} neighbour ${esc(node)} in AS ${int(+$('#rLocalAs').value)}${conv ? ` and a second one, ${esc(bk)}, on port ${a}'s network` : ''}${bfd}`
    : `${v6 ? 'OSPFv3' : 'OSPF'} in area ${esc($('#rArea').value.trim() || '0')} on the interface${conv ? 's' : ''} towards port ${b}${conv ? ` and port ${a}` : ''} (hello ${+$('#rHello').value} s, dead ${+$('#rDead').value} s)${bfd}`;
  const no6 = v6 ? [a, b].filter((p) => !cfg(p).ipv6) : [];
  $('#routeTopo').innerHTML = `<b>Port ${a}</b> sends the traffic, with the router as its gateway. On <b>port ${b}</b> the tester's BIRD peers with the router at ${esc(nb)} from its own address ${esc(node)}.`
    + (conv ? ` The <b>backup</b> peer is on port ${a}'s network (${esc(bk)}, router ${esc(bnb)}): after a failure the router sends the traffic back out of port ${a}.` : '')
    + ` <b>On the router:</b> ${rt}, accepting its routes${bgp ? ' (an import policy, if eBGP needs one)' : ''}.`
    + (l2.length ? ` <span style="color:var(--bad)">Set port${l2.length > 1 ? 's' : ''} ${l2.join(' and ')} to Router (L3) under <i>Change port settings</i>.</span>` : '')
    + (no6.length ? ` <span style="color:var(--bad)">Give port${no6.length > 1 ? 's' : ''} ${no6.join(' and ')} an IPv6 address under <i>Change port settings</i>.</span>` : '');
  const top = +$('#rMax').value || 0;
  $('#rSteps').textContent = top >= 1000 ? `Steps: ${routeSteps(top).map((x) => int(x)).join(', ')}. It stops at the first step that does not get traffic to every prefix.` : '';
  $('#routeEstimate').innerHTML = routeEstimate();
}
function routeEstimate() {
  const p = routeParams(), wait = p.wait || 120;
  if (p.test === 'converge') {
    if (!p.events.length) return '<span style="color:var(--bad)">Tick at least one failure.</span>';
    const hold = p.bfd ? p.bfd_ms * p.bfd_mult / 1000 : p.protocol === 'bgp' ? p.hold : p.dead, per = p.steady + 2 * Math.min(wait, hold + 30) + 10;
    const cap = p.bfd && p.pps > 100000 ? ' <span style="color:var(--bad)">With BFD the traffic can be at most 100,000 packets/s.</span>' : '';
    return `${p.events.length} failure${p.events.length > 1 ? 's' : ''}, ${int(p.routes)} routes · <b>at most about ${secs(60 + Math.min(wait, 60) + per * p.events.length)}</b>, plus about 20 s to switch the traffic engine to routing${cap}`;
  }
  if (p.test === 'flap') {
    const n = Math.floor(p.duration / p.flap_period);
    const bad = p.duration < p.flap_period ? ' <span style="color:var(--bad)">The test time must be at least one flap period.</span>' : '';
    return `${int(n)} flap${n === 1 ? '' : 's'} of ${int(p.flap_routes)} routes (${int(p.flap_routes * 2 / (p.flap_period || 1))} route updates per second on average) · <b>about ${secs(60 + Math.min(wait, 60) + p.duration + 10)}</b>, plus about 20 s to switch the traffic engine to routing${bad}`;
  }
  const st = routeSteps(p.max_routes || 1000);
  return `${st.length} step${st.length > 1 ? 's' : ''} up to ${int(p.max_routes)} routes · <b>at most about ${secs(60 + st.reduce((a, n) => a + Math.min(wait, 10 + n / 2000) + 8, 0) + Math.min(wait, 30))}</b>, plus about 20 s to switch the traffic engine to routing`;
}
$$('[data-name="rtest"] button, [data-name="rproto"] button, [data-name="rnet"] button, [data-name="ripver"] button').forEach((b) => b.addEventListener('click', () => setTimeout(syncRoute)));
$('#routeForm').addEventListener('input', () => syncRoute());
$$('#routeForm [data-rmax]').forEach((b) => b.addEventListener('click', () => { $('#rMax').value = b.dataset.rmax; syncRoute(); }));
$('#routeForm').onsubmit = async (e) => { e.preventDefault(); await startTest('routing', routeParams(), $('#routeMsg')); };
function routeChart(tl, label) {
  const svg = $('#routeChart'), pts = (tl || []).filter((x) => x[1] != null);
  if (!pts.length) { svg.innerHTML = ''; $('#routeLegend').innerHTML = ''; return; }
  const t1 = Math.max(1, pts[pts.length - 1][0]), X = (t) => 4 + t / t1 * 592, Y = (v) => 152 - v * 144;
  const line = (i, color) => `<polyline fill="none" stroke="${color}" stroke-width="2" vector-effect="non-scaling-stroke" points="${pts.filter((x) => x[i] != null).map((x) => `${X(x[0]).toFixed(1)},${Y(x[i]).toFixed(1)}`).join(' ')}"/>`;
  const via = pts.some((x) => x[3] != null), flap = label === 'flap';
  // flapping: shade the time the flapping block is announced, behind the traffic line
  const bands = !flap ? '' : pts.map((x, i) => x[3] && i + 1 < pts.length ? `<rect x="${X(x[0]).toFixed(1)}" width="${Math.max(0.5, X(pts[i + 1][0]) - X(x[0])).toFixed(1)}" y="8" height="144" fill="var(--accent-l,#e8effd)"/>` : '').join('');
  svg.innerHTML = bands + `<line x1="4" x2="596" y1="${Y(1)}" y2="${Y(1)}" stroke="var(--line,#ccc)" stroke-dasharray="4 4"/>` + line(1, '#2b5fd9') + (via && !flap ? line(3, '#1f8a46') : '');
  $('#routeLegend').innerHTML = flap ? `<span><i style="background:#2b5fd9"></i>Traffic to the stable prefixes arriving</span><span><i style="background:var(--accent-l,#e8effd)"></i>Flapping routes announced</span> <span class="muted">${secs(t1)}</span>`
    : `<span><i style="background:#2b5fd9"></i>Traffic arriving (during a failure: the backup way only)</span>${via ? '<span><i style="background:#1f8a46"></i>… of it the primary way</span>' : ''} <span class="muted">${esc(label || '')}, ${secs(t1)}</span>`;
}
function renderRoute() {
  syncRoute();                                       // the hint follows the port settings
  const T = S.test && S.test.kind === 'routing' ? S.test : null;
  progress($('#routeProg'), T);
  const rt = (T && T.route) || {}, R = T && T.result, p = T ? T.params : routeParams(), conv = p.test === 'converge', flap = p.test === 'flap', live = T && T.phase === 'running';
  const set = (i, label, val, sub, cls) => { if (label) $(`#rT${i}l`).textContent = label; $(`#rT${i}`).textContent = val; $(`#rT${i}s`).innerHTML = sub || '&nbsp;'; $(`#rT${i}`).parentElement.className = 'tile ' + (cls || ''); };
  const tl = rt.timeline || [], last = [...tl].reverse().find((x) => x[1] != null);
  set(0, null, !T ? '–' : live ? {connect: 'connecting', scale: 'announcing', withdraw: 'withdrawing', converge: 'failures', flap: 'flapping'}[rt.stage] || rt.stage : 'done',
    live ? esc(S.message || '') : `${String(p.ipver) === '6' ? (p.protocol === 'ospf' ? 'OSPFv3' : 'BGP, IPv6') : (p.protocol || 'bgp').toUpperCase()}${p.bfd ? ' + BFD' : ''}`);
  set(1, 'Traffic arriving', last ? pct(100 * last[1]) : '–', conv ? 'of what is sent' : flap ? 'of the stable prefixes' : 'of the prefixes');
  const steps = (R && R.steps) || rt.steps || [], evs = (R && R.events) || rt.events || [];
  const fl = R && R.flap;
  if (flap) {
    const tlf = tl.filter((x) => x[2] === 'flap'), worst = tlf.length ? Math.min(...tlf.filter((x) => x[1] != null).map((x) => x[1])) : null;
    set(2, 'Stable routes lost', fl ? `${fl.loss_pct != null ? fl.loss_pct : 0} %` : worst != null ? (worst >= 0.9999 ? 'nothing' : 'some') : '–',
      fl ? `${int(fl.lost)} packets, ${fl.bad_secs} s with loss` : worst != null ? `worst reading ${pct(100 * worst)}` : '&nbsp;', fl ? (fl.lost ? 'bad' : 'good') : '');
    set(3, 'Flaps', fl ? int(fl.flaps) : tlf.length ? int(tlf.filter((x, i) => i && x[3] === 0 && tlf[i - 1][3] === 1).length) : '–',
      `of ${int(p.flap_routes)} routes, every ${p.flap_period} s`, fl && fl.drops && fl.drops.length ? 'bad' : '');
  } else if (!conv) {
    const ok = steps.filter((x) => x.full), cur = steps[steps.length - 1];
    set(2, 'Routes forwarded', ok.length ? int(ok[ok.length - 1].routes) : '–', cur && !cur.full && cur.secs === null && !live ? `about ${int(cur.est)} at ${int(cur.routes)}` : cur ? `now: ${int(cur.routes)} announced` : '&nbsp;', ok.length && R && !R.first_fail ? 'good' : '');
    const rates = steps.filter((x) => x.rate && x.added >= 10000).map((x) => x.rate);
    set(3, 'Installed per second', rates.length ? int(Math.min(...rates)) : '–', rates.length ? 'routes, slowest step of 10,000+' : '&nbsp;');
  } else {
    const done = evs.filter((e) => e.fail && e.fail.moved != null), worst = done.length ? Math.max(...done.map((e) => e.fail.moved)) : null;
    set(2, 'Slowest convergence', worst != null ? secs(worst) : '–', done.length ? `${done.length} of ${(p.events || []).length} failures done` : '&nbsp;');
    const ms = done.length ? Math.max(...done.map((e) => e.fail.ms || 0)) : null;
    set(3, 'Outage per prefix', ms != null ? `${int(ms)} ms` : '–', 'average, worst failure');
  }
  routeChart(tl, last ? last[2] : '');
  $('#routeChartBox').hidden = !T || !tl.length;
  const el = $('#routeResult');
  if (!T || (T.phase !== 'done' && T.phase !== 'failed' && !steps.length && !evs.length && !fl)) { el.hidden = true; return; }
  el.hidden = false;
  if (T.error || (R && R.error)) { el.innerHTML = verdict('bad', '✖', 'The routing test could not run', esc(T.error || R.error)); return; }
  const sm = T.summary || {}, done = T.phase === 'done';
  const v = done ? verdict({pass: 'ok', fail: 'bad', warn: 'warn'}[sm.status] || 'ok', {pass: '✔', fail: '✖', warn: '!'}[sm.status] || 'i',
    flap ? (sm.status === 'pass' ? 'The churn cost the stable routes nothing' : sm.status === 'fail' ? 'The session went down' : 'The churn cost the stable routes')
      : conv ? 'Convergence measured' : sm.status === 'pass' ? 'Every route forwarded' : 'Route limit found', esc(sm.headline || '')) : '';
  let tb = '';
  if (!conv && steps.length) tb = `<table><thead><tr><th>Routes</th><th>Traffic to every prefix after</th><th>Installed per second</th><th>Best share reached</th><th class="l">Result</th></tr></thead><tbody>
    ${steps.map((x) => `<tr><th>${int(x.routes)}</th><td>${x.secs != null ? secs(x.secs) : x.full === undefined ? '…' : '–'}</td><td>${x.rate && x.added >= 10000 ? int(x.rate) : '–'}</td><td>${x.best != null ? pct(100 * x.best) : '–'}</td>
      <td class="l">${x.full === undefined ? '<span class="badge running">Testing…</span>' : x.full ? '<span class="badge pass">✓ All forwarded</span>' : x.dropped ? '<span class="badge loss">Session went down</span>' : `<span class="badge loss">About ${int(x.est)} forwarded</span>`}</td></tr>`).join('')}</tbody></table>`
    + (R && R.removal && R.removal.secs != null ? `<p class="help">Withdrawing all ${int(R.removal.routes)} routes: traffic to every prefix stopped after ${secs(R.removal.secs)}.</p>` : '');
  if (conv && evs.length) tb = `<table><thead><tr><th>Failure</th><th>All traffic on the backup after</th><th>Outage per prefix</th><th>Primary back</th><th class="l">Result</th></tr></thead><tbody>
    ${evs.map((e) => { const f = e.fail || {}, r = e.restore || {};
      return `<tr><th>${R_EVENT[e.event] || e.event}</th><td>${f.moved != null ? secs(f.moved) : f.secs != null ? `not within ${secs(f.secs)}` : '…'}</td><td>${f.ms != null ? `${int(f.ms)} ms` : '–'}</td>
        <td>${r.back ? `after ${secs(r.moved)}${r.lost ? `, ${int(r.lost)} packets lost` : ', no loss'}` : r.secs != null ? 'not completely' : '…'}</td>
        <td class="l">${f.moved == null ? (f.secs != null ? '<span class="badge loss">Did not converge</span>' : '<span class="badge running">Testing…</span>') : r.lost ? '<span class="badge loss">Loss on return</span>' : '<span class="badge pass">✓ Converged</span>'}</td></tr>`; }).join('')}</tbody></table>`;
  if (flap && fl) tb = `<table><tbody><tr><th>Flaps</th><td class="l">${int(fl.flaps)} × ${int(fl.flap_routes)} routes, every ${fl.period} s: ${int(fl.updates)} route updates in ${secs(fl.secs)}</td></tr>
    <tr><th>Stable routes</th><td class="l">${fl.lost ? `${int(fl.lost)} of ${int(fl.sent)} packets lost (${fl.loss_pct} %) in ${fl.bad_secs} second${fl.bad_secs === 1 ? '' : 's'}; worst second ${pct(100 * fl.worst)} delivered` : `no loss (${int(fl.sent)} packets)`}</td></tr>
    <tr><th>Session</th><td class="l">${fl.drops && fl.drops.length ? `went down after ${secs(fl.drops[0].at)}: ${esc(fl.drops[0].state)}` : p.protocol === 'bgp' ? 'stayed up' : 'OSPF: not checked'}</td></tr></tbody></table>`;
  el.innerHTML = v + tb + `<div class="explain"><b>How it is measured:</b> traffic goes to one address in every prefix, evenly, so the share that arrives is the share of prefixes the router forwards.
    ${flap ? 'Here the traffic goes only to the stable prefixes, so anything lost is what the flapping cost routes that never changed.' : conv ? 'During a failure only traffic arriving the backup way counts, as in RFC 7747; the outage per prefix is the traffic lost divided by the packet rate.' : 'A step counts once every prefix has had traffic for 3 seconds; the routes per second are the routes added in the step divided by that time.'}
    ${done && T.id ? ` <a href="/report?id=${encodeURIComponent(T.id)}" target="_blank">Open the report</a>.` : ''}</div>`;
}

// ------------------------------------------------------------------ is the tester the bottleneck?
function testerNote(r) {
  const th = r && r.tester;
  if (!th || !(th.notes || []).length) return '';
  return `<div class="explain testernote ${th.limited ? 'limit' : ''}"><b>${th.limited ? '⚠ The tester reached its own limit' : 'About the tester'}:</b> ${th.notes.map((n) => esc(n.text)).join(' ')}</div>`;
}

// ------------------------------------------------------------------ "What's new": a dot until this browser has seen the running version's notes
async function markWhatsNew() {
  try {
    const me = await api('/api/me');
    const a = $('#lnkNew');
    const unread = me.version && localStorage.getItem('seenVersion') !== me.version;
    a.classList.toggle('unread', !!unread);
    $('#verText').textContent = me.version ? `v${me.version}` : '';
    $('#lnkNew .wn').textContent = me.version ? ' · What\'s new' : 'What\'s new';
    a.title = unread ? `Version ${me.version}: see what changed` : `What changed in each version (this tester runs ${me.version || 'an unknown version'})`;
  } catch (x) { /* signed out or offline: leave the link as it is */ }
}
markWhatsNew();
$('#lnkNew').addEventListener('click', () => setTimeout(markWhatsNew, 1500));
window.addEventListener('focus', markWhatsNew);

