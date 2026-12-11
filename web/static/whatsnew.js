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
