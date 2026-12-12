'use strict';
// "What's new": the release notes (CHANGELOG.md, installed with the app) as a page.
// Marks the version this tester runs, and the versions added since this browser last looked.
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const vkey = (v) => (v || '0').split('.').map((x) => parseInt(x, 10) || 0);
const newer = (a, b) => { const x = vkey(a), y = vkey(b); for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); return false; };

// the little Markdown the release notes use: **bold**, *italic*, `code`, [links](...)
function inline(t) {
  t = esc(t);
  t = t.replace(/`([^`]+)`/g, '<code>$1</code>');
  t = t.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  t = t.replace(/(^|[^*])\*([^*]+)\*/g, '$1<i>$2</i>');
  // links to other repository files do not exist on the tester: keep the text; web links stay links
  t = t.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (m, txt, url) => /^https?:\/\//.test(url) ? `<a href="${url}" target="_blank" rel="noopener">${txt}</a>` : txt);
  return t;
}

function render(md, running, seen) {
  const out = [];
  let para = [], lists = [];                 // open list depths
  const flushPara = () => { if (para.length) { out.push(`<p>${inline(para.join(' '))}</p>`); para = []; } };
  const closeLists = (depth) => { while (lists.length > depth) { out.push('</li></ul>'); lists.pop(); } };
  for (const raw of md.split('\n')) {
    const line = raw.replace(/\s+$/, '');
    let m;
    if (!line.trim()) { flushPara(); continue; }
    if ((m = line.match(/^(\s*)- (.*)$/))) {
      flushPara();
      const depth = Math.floor(m[1].length / 2) + 1;
      if (depth > lists.length) { while (lists.length < depth) { out.push('<ul><li>'); lists.push(1); } }
      else { closeLists(depth); out.push('</li><li>'); }
      out.push(inline(m[2]));
      continue;
    }
    if (lists.length && /^\s+\S/.test(line)) { out.push(' ' + inline(line.trim())); continue; }   // list item continued
    closeLists(0);
    if ((m = line.match(/^# (.*)$/))) { flushPara(); out.push(`<h1>${inline(m[1])}</h1>`); continue; }
    if ((m = line.match(/^## (\d+\.\d+\.\d+) \(([^)]+)\)(?::\s*(.*))?$/))) {
      flushPara();
      const v = m[1];
      const tag = v === running ? '<span class="here">running here</span>' : seen && newer(v, seen) && !newer(v, running) ? '<span class="new">new</span>' : '';
      out.push(`<h2 id="v${esc(v)}">${esc(v)}${m[3] ? ` <span class="theme">${inline(m[3])}</span>` : ''} <span class="date">${esc(m[2])}</span> ${tag}</h2>`);
      continue;
    }
    if ((m = line.match(/^## (.*)$/))) { flushPara(); out.push(`<h2>${inline(m[1])}</h2>`); continue; }
    if ((m = line.match(/^\*\*(Added|Changed|Fixed|Removed)\*\*$/))) { flushPara(); out.push(`<div class="kind">${m[1]}</div>`); continue; }
    if (/^---+$/.test(line)) { flushPara(); out.push('<hr>'); continue; }
    if ((m = line.match(/^\*([^*].*)\*$/))) { flushPara(); out.push(`<p class="note">${inline(m[1])}</p>`); continue; }
    para.push(line.trim());
  }
  flushPara(); closeLists(0);
  return out.join('\n');
}

(async () => {
  const page = document.getElementById('page');
  try {
    const r = await fetch('/api/changelog');
    if (r.status === 401) { location.href = '/'; return; }
    const j = await r.json();
    if (!j.text) { page.innerHTML = '<p>No release notes were installed with this version.</p>'; return; }
    const seen = localStorage.getItem('seenVersion');
    let html = render(j.text, j.version, seen);
    if (j.version) {
      const since = seen && newer(j.version, seen) ? ` Since you last looked (version ${esc(seen)}), the versions marked <b>new</b> were added.` : '';
      html = html.replace('</h1>', `</h1><p class="running">This tester runs version <b>${esc(j.version)}</b>.${since} <a href="#v${esc(j.version)}">Jump to it</a></p>`);
      localStorage.setItem('seenVersion', j.version);
    }
    page.innerHTML = html;
    if (location.hash) { const el = document.getElementById(location.hash.slice(1)); if (el) el.scrollIntoView(); }
  } catch (x) { page.innerHTML = `<p class="err">${esc(x.message)}</p>`; }
})();

// ------------------------------------------------------------------ update the tester (full access only)
const $u = (id) => document.getElementById(id);
const PHASES = [['check', 'Package checked'], ['testing', "Running the new version's own tests on this tester"], ['installing', 'Installing'],
  ['restarting', 'Restarting the web page'], ['done', 'Running the new version']];
let U = null, polling = null, sawDown = false;
const updMsg = (t) => { $u('updMsg').textContent = t || ''; };
async function updGet() {
  const r = await fetch('/api/update', {cache: 'no-store'});
  if (r.status === 401) throw new Error('Please sign in again');
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}
async function updPost(path, body, ctype) {
  const r = await fetch(path, {method: 'POST', headers: {'Content-Type': ctype || 'application/json'}, body: ctype ? body : JSON.stringify(body || {})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}
const kb = (n) => n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.round(n / 1024)} kB`;
function stepsHtml(st) {
  const order = PHASES.map((p) => p[0]), ph = st.phase === 'handed' ? 'installing' : st.phase;
  const at = ph === 'failed' || ph === 'rolled_back' ? order.indexOf(st.step || (ph === 'rolled_back' ? 'restarting' : 'installing')) : order.indexOf(ph);
  return PHASES.map(([k, label], i) => {
    if (st.rollback && k === 'testing') return '';
    let cls = i < at ? 'ok' : i === at ? (ph === 'done' ? 'ok' : ph === 'failed' || ph === 'rolled_back' ? 'bad' : 'now') : '';
    if (ph === 'done') cls = 'ok';
    const lab = k === 'done' ? (st.rollback ? `Back on version ${esc(st.version)}` : `Running version ${esc(st.version || '')}`) : k === 'testing' && st.tests ? `Tests passed: ${esc(st.tests)}` : label;
    return `<li class="${cls}">${lab}</li>`;
  }).join('');
}
function updRender() {
  const j = U, st = j.state, active = st && ['testing', 'handed', 'installing', 'restarting'].includes(st.phase);
  $u('updNow').innerHTML = `This tester runs version <b>${esc(j.installed)}</b>.` + (j.previous ? ` The previous version, ${esc(j.previous)}, is kept: <a href="#" id="updBack">go back to ${esc(j.previous)}</a>.` : '');
  $u('updWhyNot').hidden = j.can_update; $u('updWhyNot').textContent = j.why_not || '';
  const pkg = j.staged, finished = st && st.phase === 'done' && Date.now() / 1000 - st.time < 600;
  $u('updPick').hidden = active || finished || !j.can_update;
  $u('updPkg').hidden = !pkg || active || !j.can_update;
  $u('updDiscard').hidden = !pkg || active;
  $u('updGo').hidden = !pkg || active || !j.can_update || pkg.needs_install_sh;
  if (pkg) {
    const dir = {newer: `newer than ${esc(j.installed)}`, same: 'the same version that is installed', older: `<b>older</b> than ${esc(j.installed)}`}[pkg.direction];
    $u('updVer').innerHTML = `Package: version <b>${esc(pkg.version)}</b>, ${dir} <span class="note">(${kb(pkg.size)})</span>`;
    const warn = pkg.needs_install_sh ? `This version must be installed over SSH with <code>sudo ./install.sh</code>, because ${esc(pkg.why)}. The web page cannot install it.`
      : pkg.direction === 'older' ? 'Going back to an older version: settings saved by newer versions are kept, but features they added are gone.' : pkg.direction === 'same' ? 'This is the version that is already installed: installing it again only repairs its files.' : '';
    $u('updWarn').hidden = !warn; $u('updWarn').innerHTML = warn;
    $u('updOlderRow').hidden = pkg.direction !== 'older';
    $u('updChangesBox').hidden = !pkg.changes;
    $u('updChanges').innerHTML = pkg.changes ? render(pkg.changes, j.installed, null) : '';
    $u('updGo').textContent = pkg.direction === 'older' ? `Check and go back to ${pkg.version}` : `Check and install ${pkg.version}`;
  }
  const show = st && (active || ['failed', 'rolled_back', 'done'].includes(st.phase)) && Date.now() / 1000 - st.time < 3600;
  $u('updSteps').hidden = !show;
  $u('updSteps').innerHTML = show ? stepsHtml(st) : '';
  let res = '';
  if (show && st.phase === 'done') res = `<div class="updres ok"><b>✔ ${esc(st.message || 'Done')}</b>${st.version !== j.installed ? ' Reload the page to use it.' : ''}</div>`;
  if (show && (st.phase === 'failed' || st.phase === 'rolled_back')) res = `<div class="updres ${st.phase === 'rolled_back' ? 'warn' : 'bad'}"><b>${st.phase === 'rolled_back' ? '↩' : '✖'} ${esc(st.message || 'The update failed')}</b>
    ${st.log ? `<details><summary>Details</summary><pre>${esc(st.log)}</pre></details>` : ''}</div>`;
  $u('updResult').innerHTML = res;
  $u('updReload').hidden = !(show && st.phase === 'done');
  const back = $u('updBack');
  if (back) back.onclick = (e) => { e.preventDefault(); updBack(); };
  if (active && !polling) polling = setInterval(updPoll, 1500);
  if (!active && polling) { clearInterval(polling); polling = null; }
}
async function updPoll() {
  try {
    U = await updGet();
    if (sawDown) { sawDown = false; }
    updMsg('');
    updRender();
  } catch (x) {                                              // the web page restarts during the update
    sawDown = true;
    updMsg('The web page is restarting…');
  }
}
async function updOpen() {
  updMsg(''); $u('updPw').value = ''; $u('updOlder').checked = false;
  try { U = await updGet(); updRender(); } catch (x) { updMsg(x.message); }
  $u('dlgUpd').showModal();
}
$u('btnUpd').onclick = updOpen;
$u('updFile').onchange = async () => {
  const f = $u('updFile').files[0];
  $u('updFile').value = '';
  if (!f) return;
  if (U && f.size > U.max_package) { updMsg(`The file is larger than ${Math.round(U.max_package / 1048576)} MB.`); return; }
  updMsg(`Checking ${f.name}…`);
  try { await updPost('/api/update/upload', f, 'application/gzip'); U = await updGet(); updMsg(''); updRender(); } catch (x) { updMsg(x.message); }
};
$u('updDiscard').onclick = async () => { try { U = await updPost('/api/update/discard'); updRender(); } catch (x) { updMsg(x.message); } };
$u('updGo').onclick = async () => {
  if (!$u('updPw').value) { updMsg('Type your full access password to confirm.'); $u('updPw').focus(); return; }
  if (U.staged && U.staged.direction === 'older' && !$u('updOlder').checked) { updMsg('Tick the box to confirm going back to an older version.'); return; }
  updMsg('');
  try { U = await updPost('/api/update/apply', {password: $u('updPw').value, allow_older: $u('updOlder').checked}); $u('updPw').value = ''; updRender(); } catch (x) { updMsg(x.message); }
};
async function updBack() {
  const pw = $u('updPw').value || prompt(`Go back to version ${U.previous}? Type your full access password to confirm:`);
  if (!pw) return;
  try { U = await updPost('/api/update/rollback', {password: pw}); $u('updPw').value = ''; updRender(); } catch (x) { updMsg(x.message); }
}
$u('updReload').onclick = () => { location.reload(); };
(async () => {
  try {
    const me = await (await fetch('/api/me')).json();
    $u('btnUpd').hidden = me.role !== 'admin';
    if (me.role === 'admin' && location.hash === '#update') updOpen();
  } catch (x) { /* the release notes still work */ }
})();
