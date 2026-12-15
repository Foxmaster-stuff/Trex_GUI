'use strict';
// Printable report for one saved result (?id=...), or a comparison of 2 to 20 (?ids=a,b,c or ?like=id: the runs of that test).
const $ = (q, el = document) => el.querySelector(q);
const $$ = (q, el = document) => [...el.querySelectorAll(q)];
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const int = (n) => Math.round(n || 0).toLocaleString('en-US');
const num = (n, d = 2) => (n == null || isNaN(n) ? '–' : (+n).toLocaleString('en-US', {maximumFractionDigits: d, minimumFractionDigits: 0}));
const g = (bps) => num((bps || 0) / 1e9, 3);
const pct = (x) => (x == null ? '–' : x === 0 ? '0 %' : x < 0.001 ? (+x).toExponential(1) + ' %' : num(x, 4) + ' %');
const us = (x) => (x == null ? '–' : num(x, 1) + ' µs');
const when = (t) => new Date(t * 1000).toLocaleString([], {year: 'numeric', month: 'long', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'});
function secs(s) {
  if (s > 0 && s < 10 && s % 1) return `${s.toFixed(1)} s`;
  s = Math.round(s || 0);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min${s % 60 ? ' ' + (s % 60) + ' s' : ''}`;
  return `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min`;
}
const KIND = window.KIND_NAMES = {y1564: 'Service activation test (ITU-T Y.1564)', rfc2544: 'RFC 2544 benchmark', failover: 'Failover / convergence', replay: 'Replay of a capture file', qos: 'Priority traffic under load (QoS)', stl: 'Traffic blast', sweep: 'Packet size sweep', astf: 'Realistic traffic', suite: 'Test suite', cpsmax: 'Connection limit: new connections per second', concmax: 'Connection limit: open connections', soak: 'Long test', burst: 'Burst / buffer test (RFC 2544 back-to-back)', mac: 'MAC address table (RFC 2889)', vlan: 'VLAN separation', gtpu: 'Mobile user plane (GTP-U)', gtpmtu: 'GTP-U MTU and fragmentation', routing: 'Routing: BGP / OSPF', rfc9411: 'Security device benchmark (RFC 9411)', nat64: 'NAT64 / 464XLAT translation (RFC 8219)', overlay: 'Overlay tunnels (VXLAN, Geneve, GRE, IPsec)', emu: 'Emulated clients (DHCP, DHCPv6, SLAAC, ARP / ND, multicast)'};
const ST = {pass: ['✔', 'Passed'], fail: ['✖', 'Failed'], warn: ['!', 'Passed, check the details'], info: ['i', 'Measured'],
  error: ['✖', 'Could not run'], stopped: ['■', 'Stopped early'], skipped: ['–', 'Not run'], waiting: ['–', 'Not run']};
const badge = (s) => `<span class="badge ${esc(s)}">${esc((ST[s] || ['', s])[1])}</span>`;
const dirName = (d) => ({'0to1': 'ab', '1to0': 'ba'}[d] || d);
function dirText(p) {
  const d = dirName(p.direction), pairs = p.pairs || [0];
  if (d === 'both') return 'Both ways' + (pairs.length > 1 ? ` on ${pairs.length} port pairs` : '');
  return pairs.map((k) => d === 'ab' ? `port ${2 * k} → ${2 * k + 1}` : `port ${2 * k + 1} → ${2 * k}`).join(', ');
}
const pairsText = (p) => (p.pairs || [0]).map((k) => `pair ${k + 1} (ports ${2 * k} ↔ ${2 * k + 1})`).join(', ');

async function get(path) {
  const r = await fetch(path);
  if (r.status === 401) { location.href = '/'; throw new Error('Please sign in'); }
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}

// ------------------------------------------------------------------ SVG charts
function niceMax(v) { if (v <= 0) return 1; const p = Math.pow(10, Math.floor(Math.log10(v))); for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p; return 10 * p; }
const pps = (v) => v == null ? '–' : v >= 1e6 ? `${num(v / 1e6, 3)} M` : v >= 1e3 ? `${num(v / 1e3, 1)} k` : num(v, 0);
function lineChart(series, unit, xfmt) {
  const W = 900, H = 240, L = 54, R = 12, T = 10, B = 30;
  const xs = series.flatMap((s) => s.pts.map((p) => p[0])), ys = series.flatMap((s) => s.pts.map((p) => p[1]));
  if (!xs.length) return '<p class="note">No live samples were recorded.</p>';
  const xmax = Math.max(1, ...xs), ymax = niceMax(Math.max(...ys, 0) * 1.08);
  const X = (x) => L + (W - L - R) * x / xmax, Y = (y) => T + (H - T - B) * (1 - y / ymax);
  let o = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img">`;
  for (let i = 0; i <= 4; i++) {
    const y = ymax * i / 4;
    o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 6}" y="${Y(y) + 4}" font-size="11" text-anchor="end" fill="#5b6475">${num(y, 2)}</text>`;
  }
  for (let i = 0; i <= 5; i++) { const x = xmax * i / 5; o += `<text x="${X(x)}" y="${H - 10}" font-size="11" text-anchor="middle" fill="#5b6475">${(xfmt || secs)(x)}</text>`; }
  o += `<text x="12" y="${T + (H - B) / 2}" font-size="11" fill="#5b6475" transform="rotate(-90 12 ${T + (H - B) / 2})" text-anchor="middle">${esc(unit)}</text>`;
  for (const s of series) {
    if (!s.pts.length) continue;
    o += `<polyline fill="none" stroke="${s.color}" stroke-width="2" ${s.dash ? 'stroke-dasharray="6 4"' : ''} points="${s.pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')}"/>`;
  }
  return o + '</svg>' + `<div class="legend">${series.map((s) => `<span><i class="${s.dash ? 'd' : ''}" style="border-color:${s.color}"></i>${esc(s.label)}</span>`).join('')}</div>`;
}
function histChart(ds) {
  // TRex buckets: 0-10, 10-20 … 90-100, 100-200 … µs. One group of bars per bucket, one bar per direction.
  const keys = [...new Set(ds.flatMap((d) => d.latency.hist.map((h) => h[0])))].sort((a, b) => a - b);
  const end = (k) => k === 0 ? 10 : k + Math.pow(10, String(k).length - 1);
  const W = 900, H = 240, L = 54, R = 12, T = 10, B = 42, cols = ['#e07b00', '#7b4bd6', '#1f8a46', '#c62828'];
  const share = ds.map((d) => { const tot = d.latency.hist.reduce((a, h) => a + h[1], 0); return Object.fromEntries(d.latency.hist.map(([k, v]) => [k, 100 * v / tot])); });
  const ymax = niceMax(Math.max(...share.flatMap((m) => Object.values(m))) * 1.08);
  const gw = (W - L - R) / keys.length, bw = gw * 0.8 / ds.length, Y = (y) => T + (H - T - B) * (1 - y / ymax);
  let o = `<h3>How the delay was spread</h3><svg class="chart" viewBox="0 0 ${W} ${H}" role="img">`;
  for (let i = 0; i <= 4; i++) { const y = ymax * i / 4; o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 6}" y="${Y(y) + 4}" font-size="11" text-anchor="end" fill="#5b6475">${num(y, 1)}</text>`; }
  keys.forEach((k, i) => {
    ds.forEach((d, j) => { const v = share[j][k] || 0; if (v) o += `<rect x="${L + i * gw + gw * 0.1 + j * bw}" y="${Y(v)}" width="${bw}" height="${Y(0) - Y(v)}" fill="${cols[j % 4]}"><title>${num(v, 3)} % of packets: ${k}–${end(k)} µs</title></rect>`; });
    if (keys.length <= 24 || i % 2 === 0) o += `<text x="${L + i * gw + gw / 2}" y="${H - 24}" font-size="10.5" text-anchor="middle" fill="#5b6475">${k}–${end(k)}</text>`;
  });
  o += `<text x="${L + (W - L - R) / 2}" y="${H - 6}" font-size="11" text-anchor="middle" fill="#5b6475">delay, µs</text>`;
  o += `<text x="12" y="${T + (H - B) / 2}" font-size="11" fill="#5b6475" transform="rotate(-90 12 ${T + (H - B) / 2})" text-anchor="middle">% of packets</text>`;
  return o + `</svg><div class="legend">${ds.map((d, j) => `<span><i style="border-color:${cols[j % 4]}"></i>Port ${d.from} → ${d.to}</span>`).join('')}</div>`;
}
function barChart(rows) {
  const W = 900, H = 240, L = 54, R = 12, T = 10, B = 30;
  if (!rows.length) return '';
  const ymax = niceMax(Math.max(...rows.map((r) => Math.max(r.line_gbps || 0, ((r.best || {}).gbps || 0) / 1e9))) * 1.05);
  const bw = (W - L - R) / rows.length, Y = (y) => T + (H - T - B) * (1 - y / ymax);
  let o = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img">`;
  for (let i = 0; i <= 4; i++) { const y = ymax * i / 4; o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 6}" y="${Y(y) + 4}" font-size="11" text-anchor="end" fill="#5b6475">${num(y, 1)}</text>`; }
  rows.forEach((r, i) => {
    const x = L + i * bw + bw * 0.18, w = bw * 0.64, got = ((r.best || {}).gbps || 0) / 1e9;
    const full = r.status === 'pass' && r.best && r.best.rate >= 99.5;
    o += `<rect x="${x}" y="${Y(r.line_gbps)}" width="${w}" height="${Y(0) - Y(r.line_gbps)}" fill="#e3e7ee"/>`;
    o += `<rect x="${x}" y="${Y(got)}" width="${w}" height="${Y(0) - Y(got)}" fill="${full ? '#1f8a46' : '#2b5fd9'}"/>`;
    o += `<text x="${x + w / 2}" y="${H - 10}" font-size="11" text-anchor="middle" fill="#5b6475">${r.size} B</text>`;
    o += `<text x="${x + w / 2}" y="${Y(got) - 4}" font-size="10.5" text-anchor="middle" fill="#1d2433">${num(got, 2)}</text>`;
  });
  o += `<text x="12" y="${T + (H - B) / 2}" font-size="11" fill="#5b6475" transform="rotate(-90 12 ${T + (H - B) / 2})" text-anchor="middle">Gbit/s</text>`;
  return o + '</svg><div class="legend"><span><i style="border-color:#2b5fd9"></i>Highest speed without loss</span><span><i style="border-color:#1f8a46"></i>Full line rate</span><span><i style="border-color:#e3e7ee"></i>Most the line can carry</span></div>';
}

// ------------------------------------------------------------------ sections per test type
function txPorts(p) { const d = dirName(p.direction); return (p.pairs || [0]).flatMap((k) => d === 'ab' ? [2 * k] : d === 'ba' ? [2 * k + 1] : [2 * k, 2 * k + 1]); }
function gtpRows(g) {
  const upf = g.setup === 'upf';
  if (g.mss) {                                       // realistic traffic: one tunnel per subscriber
    return [['Inside GTP-U', upf ? `to the UPF: uplink tunnels to its N3 address ${g.upf}, the servers see plain packets (N6); the answers come back in the subscribers' tunnels`
      : 'tunnels through the device: TRex is both tunnel ends (the first port of each pair is the radio side)'],
    ['Subscribers', `${int(g.tunnels)} per pair, one tunnel each: UE addresses ${g.ue_range}, uplink TEIDs from ${int(g.teid)} (any downlink TEID is accepted)`],
    ['Inner TCP MSS', `${int(g.mss)} B (TCP packets up to ${int(g.mss) + 40} B inside the tunnel, ${int(g.mss) + 76} B outside)`]]
      .concat((g.static_arp || []).length ? [['Static ARP entries needed on the device', g.static_arp.map((x) => `${esc(x.ip)} → ${esc(x.mac)} (port ${int(x.port)})`).join(', ')
        + ' (TRex cannot answer ARP inside GTP-U)']] : []);
  }
  return [['Inside GTP-U', upf ? `to the UPF: uplink tunnels to its N3 address ${g.upf}, inner packets out on N6; downlink plain packets to the UEs` : 'tunnels through the device (both sides send and receive GTP-U; the first port of each pair is the radio side)'],
    ['Tunnels', `${int(g.tunnels)}: UE addresses ${g.ue_range}, uplink TEIDs from ${int(g.teid)}${!upf && g.dl_teid ? `, downlink TEIDs from 0x${Number(g.dl_teid).toString(16).toUpperCase()}` : ''}`
      + `${g.server ? `, server ${g.server}` : ''}; outer UDP source port ${g.spread ? 'varied' : '2152'}`]];
}
function settings(kind, p) {
  const rows = [];
  if (kind === 'stl') {
    const size = p.frame_size === 'imix' ? `IMIX (average ${num(p.avg_size, 0)} B)` : p.frame_size === 'mix' ? `Custom mix (average ${num(p.avg_size, 0)} B)` : `${p.frame_size} B`;
    rows.push(['Packet size', size]);
    if (p.mix && p.mix.length > 1) { const tot = p.mix.reduce((a, m) => a + m[1], 0); rows.push(['Packet mix', p.mix.map(([s, w]) => `${s} B: ${num(100 * w / tot, 1)} %`).join(', ')]); }
    rows.push(['Speed per sending port', `${p.rate_value} ${{percent: '% of line rate', gbps: 'Gbit/s', mpps: 'million packets/s'}[p.rate_unit]}`]);
    rows.push(['Direction', dirText(p)], ['Duration', secs(p.duration)]);
    if (!p.gtp) rows.push(['Flows', int(p.flows)]);
    rows.push(['Delay measured', p.latency ? 'Yes' : p.gtp && p.gtp.setup === 'upf' ? 'No (the UPF adds and removes the header TRex times)' : 'No']);
  } else if (kind === 'rfc2544') {
    rows.push(['Packet sizes', (p.sizes || []).map((x) => x + ' B').join(', ')], ['Direction', dirText(p)], ['Flows', int(p.flows)],
      ['Step lengths', p.strict ? 'Strict RFC 2544 times (section 24): 60 s per throughput and frame-loss step, 120 s per delay step, every burst length 50 times'
        : `${secs(p.trial)} search steps${p.confirm ? `, then each throughput checked for ${secs(p.confirm)}` : ', no longer check'} (RFC 2544 asks for 60 s steps)`],
      ['Throughput', `binary search to within ${p.precision} % of the line, ${secs(p.trial)} per step, no loss allowed${p.confirm ? `; the result must then hold for ${secs(p.confirm)} without loss, or the speed steps down until it does` : ''}`],
      ['Delay', `at ${(p.loads || []).map((x) => x + ' %').join(', ')} of each size's throughput, ${secs(p.lat_trial)} per step`],
      ['Frame loss', p.frameloss ? `from 100 % of the line down in 10 % steps until two steps lose nothing, ${secs(p.trial)} per step` : 'not run'],
      ['Back-to-back', p.b2b ? `bursts at line rate up to ${p.max_ms} ms, each length ${p.repeats} times` : 'not run']);
  } else if (kind === 'replay') {
    const speed = p.timing === 'recorded' ? (p.speedup === 1 ? 'At the recorded timing' : `${p.speedup}× as fast as recorded`)
      : p.timing === 'percent' ? `${p.rate_value} % of the line (${int(p.pps)} packets/s per port), file timing ignored` : `${int(p.pps)} packets/s per port, file timing ignored`;
    rows.push(['Capture file', `${p.file_name}: ${int(p.packets)} IP packets over ${secs(p.file_duration)}, ${num(p.avg_size, 0)} B on average`],
      ['Speed', speed], ['Repeated', p.repeat > 1 ? `${int(p.repeat)} times` : 'once'],
      ['Direction', p.direction === 'both' ? `Both ways: each conversation's first sender on port ${2 * (p.pairs || [0])[0]}, the replies from port ${2 * (p.pairs || [0])[0] + 1}` : dirText(p) + ', every packet'],
      ['IP addresses', p.addresses === 'tester' ? "The tester's port addresses (checksums corrected)" : 'As in the file'],
      ['Pauses longer than 1 s', p.squeeze ? 'Shortened to 1 s' : 'Kept'], ['VLAN tags', p.keep_vlan ? 'As in the file' : "The ports' own VLAN settings"],
      ['Passes when', p.max_loss_pct ? `at most ${p.max_loss_pct} % of the packets are lost` : 'no packet is lost']);
    if (p.max_seconds) rows.push(['Time limit', secs(p.max_seconds)]);
  } else if (kind === 'failover') {
    rows.push(['Traffic', `${p.frame_size} B packets at ${int(p.pps)} per second per direction (${num(p.gbps, 2)} Gbit/s)`],
      ['Resolution', `each lost packet = ${num(1000 / p.pps, 3)} ms without traffic`], ['Direction', dirText(p)],
      ['Quiet time before the failover', secs(p.warmup)], ['Duration', secs(p.duration)], ['Flows', int(p.flows)]);
    if (p.max_outage_ms) rows.push(['Passes when traffic stops for at most', `${p.max_outage_ms} ms`]);
  } else if (kind === 'y1564') {
    (p.services || []).forEach((c) => rows.push([`Service: ${c.name}`, `DSCP ${c.dscp}, ${c.size === 'imix' ? 'IMIX' : c.size + ' B'} packets, CIR ${c.cir} Mbit/s${c.eir ? `, EIR ${c.eir} Mbit/s` : ''}; ` +
      `passes with loss ≤ ${c.flr == null ? 'any' : c.flr + ' %'}, delay ≤ ${c.ftd == null ? 'any' : c.ftd + ' µs'}, delay variation ≤ ${c.fdv == null ? 'any' : c.fdv + ' µs'}`]));
    rows.push(['Configuration steps', `${(p.steps || []).join(', ')} % of the CIR${p.police ? ', CIR + EIR (when there is an EIR) and policing' : ', CIR + EIR (when there is an EIR)'}; ${secs(p.step_secs)} each`],
      ['Performance test', p.perf_secs ? `all services together at their CIR for ${secs(p.perf_secs)}; available at least ${p.avail} % of the time` : 'left out'],
      ['Rates count', p.rate_layer === 'l1' ? 'the line (layer 1, with the 20 B preamble and gap)' : 'frames (layer 2)'],
      ['Policing and CIR + EIR steps pass when', `the received rate is between the CIR and CIR + EIR, ${p.police_tol} % tolerance`],
      ['Direction', dirText(p)], ['Flows', int(p.flows)]);
  } else if (kind === 'qos') {
    (p.classes || []).forEach((c) => rows.push([`Class: ${c.name}`, `DSCP ${c.dscp}, ${c.size === 'imix' ? 'IMIX' : c.size + ' B'} packets, ${c.rate} % of the line${c.priority ? ', priority' : ''}`]));
    rows.push(['Total per sending port', `${p.total_rate} % of the line`], ['Direction', dirText(p)], ['Duration', secs(p.duration)], ['Flows', int(p.flows)],
      ['Passes when priority traffic', `loses at most ${p.max_loss_pct || 0} %${p.max_delay_us ? ` and 99 % of it arrives within ${p.max_delay_us} µs` : ''}`]);
  } else if (kind === 'burst') {
    rows.push(['Packet sizes', (p.sizes || []).map((x) => x + ' B').join(', ')], ['Direction', dirText(p)],
      ['Bursts', `at full line rate, up to ${p.max_ms} ms long`], ['Each burst length', `sent ${p.repeats} time${p.repeats > 1 ? 's' : ''}; passes only without any loss`],
      ['Accuracy', `within ${p.precision} %`], ['Flows', int(p.flows)]);
  } else if (kind === 'vlan') {
    const vl = (xs) => (xs || []).length ? xs.join(', ') : 'none';
    rows.push(['VLANs that should get through', vl(p.allowed)], ['VLANs that must not get through', vl(p.blocked)],
      ['Untagged frames', {pass: 'should get through', block: 'must not get through', skip: 'not checked'}[p.untagged] || 'not checked'],
      ['Direction', dirText(p)],
      ['Frames', `${int(p.copies)} broadcasts and ${int(p.copies)} frames to the other TRex port per VLAN and direction, ${p.frame_size} B, sent slowly and captured on both ports`]);
    if (p.hop) rows.push(['VLAN hopping check', `double-tagged frames: native VLAN ${p.native} outside, VLAN ${p.hop_into} inside`]);
  } else if (kind === 'mac') {
    rows.push(['Measures', p.what === 'rate' ? 'how fast the switch learns new MAC addresses (RFC 2889 address learning rate)' : 'how many MAC addresses the switch learns (RFC 2889 address caching capacity)'],
      ['Addresses learned on', `port ${p.learn_port}; flooded frames counted on port ${p.flood_port}`]);
    if (p.what === 'rate') rows.push(['Addresses per step', int(p.addrs)], ['Learning rates tried', `${int(p.min_rate)} to ${int(p.max_rate)} per second, to within ${p.precision} %`]);
    else rows.push(['Most addresses tried', int(p.max_addrs)], ['Learning speed', `${int(p.learn_pps)} new addresses per second`], ['Accuracy', `within ${p.precision} %`]);
    rows.push(['Switch aging time', `${p.aging} s (waited between steps until the switch forgot the addresses)`], ['Frame size', `${p.frame_size} B`]);
  } else if (kind === 'soak') {
    const L = p.limits || {};
    rows.push(['Planned duration', hm(p.duration)]);
    if (p.traffic === 'connections') {
      rows.push(['Traffic', `Real connections: ${esc(p.profile_name || p.profile)}`], ['New connections per second', int(p.cps)],
        ['A minute is a problem when', `fewer than ${L.conn_ok_pct} % of connections complete`]);
    } else {
      const size = p.frame_size === 'imix' ? `IMIX (average ${num(p.avg_size, 0)} B)` : `${p.frame_size} B`;
      rows.push(['Traffic', 'Packets at a steady speed'], ['Packet size', size],
        ['Speed per sending port', `${p.rate_value} ${{percent: '% of line rate', gbps: 'Gbit/s', mpps: 'million packets/s'}[p.rate_unit]}`],
        ['Direction', dirText(p)], ['A minute is a problem when', (L.loss_pct ? `more than ${L.loss_pct} % of packets are lost` : 'any packet is lost') +
          (L.lat_us ? `, or the delay goes above ${L.lat_us} µs` : '')]);
    }
  } else if (kind === 'sweep') {
    rows.push(['Packet sizes', (p.sizes || []).map((s) => s + ' B').join(', ')]);
    rows.push(['Method', p.method === 'fixed' ? `Fixed speed: ${p.rate} % of the line for every size` : `Search for the highest speed without loss (accuracy ${p.precision} % of the line)`]);
    rows.push(['Allowed loss', p.tolerance ? p.tolerance + ' %' : 'None (RFC 2544)'], ['Each step', secs(p.trial)], ['Direction', dirText(p)], ['Flows', int(p.flows)]);
  } else if (kind === 'astf') {
    rows.push(['Traffic type', p.profile_name]);
    if (p.apps && Object.keys(p.apps).length > 1) rows.push(['Share of new connections', Object.entries(p.apps).sort((a, b) => b[1] - a[1]).map(([k, v]) => `${APP_NAMES[k] || k} ${num(v, v < 1 ? 1 : 0)} %`).join(', ')]);
    if (p.rate_unit === 'gbps') rows.push(['Speed asked', `${num(p.gbps, 3)} Gbit/s, both ways`]);
    rows.push(['New connections per second', int(p.cps) + ((p.pairs || []).length > 1 ? ' (total)' : '') + (p.rate_unit === 'gbps' ? ` (from the Gbit/s, at ${num(p.bytes_per_conn / 1000, 1)} kB per connection)` : '')], ['Duration', secs(p.duration)]);
    if (p.success_pct != null) rows.push(['Passes when', `at least ${p.success_pct} % of connections work${p.apps && Object.keys(p.apps).length > 1 ? ', for every application' : ''}`]);
    (p.per_pair || [{pair: 0, clients: p.client_range, servers: p.server_range}]).forEach((x) => rows.push([`Addresses, pair ${x.pair + 1}`, `clients ${x.clients}, servers ${x.servers}${x.teids ? `, uplink TEIDs ${x.teids}` : ''}`]));
  } else if (kind === 'cpsmax') {
    rows.push(['Rates tried', `from ${int(p.start_cps)} up to ${int(p.max_cps)} new connections/s`], ['Each step', secs(p.trial)],
      ['A step passes when', `at least ${p.success_pct} % of connections complete`], ['Accuracy', `within ${p.precision} %`]);
    (p.per_pair || []).forEach((x) => rows.push([`Addresses, pair ${x.pair + 1}`, `clients ${x.clients}, servers ${x.servers}`]));
  } else if (kind === 'concmax') {
    rows.push(['Open connections tried', int(p.target)], ['Ramp-up', `${secs(p.ramp)} at ${int(p.rate)} new connections/s`], ['Hold', secs(p.hold)]);
    (p.per_pair || []).forEach((x) => rows.push([`Addresses, pair ${x.pair + 1}`, `clients ${x.clients}, servers ${x.servers}`]));
  } else if (kind === 'overlay') {
    const nm = {vxlan: 'VXLAN (UDP 4789)', geneve: 'Geneve (UDP 6081)', gre: 'GRE with key', ipip: 'IP-in-IP', esp: 'IPsec ESP (not encrypted, pass-through)', natt: 'ESP in UDP 4500 (not encrypted, pass-through)'};
    const idn = {vxlan: 'VNI', geneve: 'VNI', gre: 'GRE key', esp: 'SPI', natt: 'SPI'}[p.type];
    rows.push(['Tunnel', nm[p.type] || esc(p.type)], ['Device', p.setup === 'endpoint' ? `the tunnel end, at ${esc(p.remote)}` : 'on the path of the tunnels'],
      ['Tunnels', `${int(p.tunnels)}${idn ? `, ${idn} from ${int(p.first)}` : ''}; inner hosts ${esc((p.ranges || {}).hosts || p.host)}, server ${esc(p.server)}`],
      ['Parts', (p.parts || []).join(', ')]);
    if ((p.parts || []).includes('throughput')) rows.push(['Packet sizes', `${(p.sizes || []).join(', ')} B (frames with the tunnel headers)`], ['Search', `${secs(p.trial)} per step, to within ${p.precision} % of the line; no loss allowed`]);
    if ((p.parts || []).includes('scale')) rows.push(['Tunnel scale', `up to ${int(p.scale_max)}, ${p.scale_size} B at ${p.scale_rate} % of the line, ${secs(p.scale_trial)} per step`]);
    if (p.spread) rows.push(['Outer UDP source port', 'varied (load sharing)']);
  } else if (kind === 'emu') {
    const nm = {dhcp: {'6': 'DHCPv6 clients', slaac: 'SLAAC clients', dual: 'Dual-stack clients (DHCP and DHCPv6)'}[p.addr] || 'DHCP clients', neigh: 'Neighbour table (' + (p.ipver === 6 ? 'IPv6 neighbour discovery' : 'ARP') + ')', mcast: 'Multicast joins (' + (p.ipver === 6 ? 'MLDv' : 'IGMPv') + p.version + ')'};
    rows.push(['Test', nm[p.test] || esc(p.test)], ['Ports', `clients on port ${p.client_port}, far side port ${p.traffic_port}${(p.tags || []).length ? `, VLAN ${p.tags.join(' / ')}` : ''}`]);
    if (p.test === 'dhcp') rows.push(['Clients', `${int(p.clients)}, started at ${p.rate ? int(p.rate) + ' per second' : 'once'}; up to ${secs(p.wait)} for the addresses`]);
    if (p.test === 'dhcp' && p.vlans) rows.push(['Client VLANs', `${int(p.vlans)}: ${p.vlan_first}–${p.vlan_first + p.vlans - 1}${p.svlan ? ` inside outer VLAN ${p.svlan}` : ''}, round robin`]);
    if (p.test === 'dhcp' && p.o82) rows.push(['Option 82', `circuit ID ${esc(p.circuit || '–')}${p.remote ? `, remote ID ${esc(p.remote)}` : ''}`]);
    if (p.test === 'dhcp' && p.vendor) rows.push(['Vendor class (option 60)', esc(p.vendor)]);
    if (p.test === 'neigh') rows.push(['Hosts', `${(p.steps || []).map(int).join(', ')} from ${esc(p.first)}`], ['Each step', `${secs(p.warm)} warm-up, ${secs(p.trial)} measured, ${int(p.pps)} packets/s in all`]);
    if (p.test === 'dhcp' && p.reach) rows.push(['Traffic to the clients', `${int(p.pps)} packets/s for ${secs(p.trial)}`]);
    if (p.test === 'mcast') rows.push(['Groups', `${int(p.groups)} from ${esc(p.first)}, and ${int(p.unjoined)} that nobody joins`], ['Leave', p.leave ? `checked ${secs(p.leave_wait)} after leaving` : 'not checked']);
    rows.push(['Client MAC addresses', '02:45:4d:00:00:00 and up']);
  } else if (kind === 'nat64') {
    const nm = {check: 'translation check', throughput: 'throughput per frame size', sessions: 'most sessions at once', timeout: 'idle UDP mapping timeout'};
    rows.push(['Translator', p.setup === 'stateless' ? 'stateless (SIIT / CLAT)' : 'stateful NAT64 (PLAT)'], ['Parts', (p.parts || []).map((x) => nm[x] || x).join('; ')],
      ['NAT64 prefix', esc(p.prefix)], ['IPv4 server', esc(p.server4)]);
    if (p.setup === 'stateless') rows.push(['IPv6 hosts', `${esc(p.v6_prefix)} with IPv4 addresses from ${esc(p.hosts4)}`]);
    else rows.push(['IPv6 clients', `from ${esc(p.client6)}`], ['IPv4 pool checked', p.pool ? esc(p.pool) : 'any']);
    if ((p.parts || []).includes('throughput')) rows.push(['Frame sizes (IPv6 side)', `${(p.sizes || []).join(', ')} B; the IPv4 side 20 B shorter`], ['Sessions', int(p.sessions)],
      ['Search', `${secs(p.trial)} per step, to within ${p.precision} % of the line; no loss allowed`]);
    if ((p.parts || []).includes('sessions')) rows.push(['Session scale', `up to ${int(p.scale_max)}, ${p.scale_size} B at ${p.scale_rate} % of the line, ${secs(p.scale_trial)} per step`]);
    if ((p.parts || []).includes('timeout')) rows.push(['Idle times checked', (p.idle_times || []).map(secs).join(', ')]);
  } else if (kind === 'gtpu') {
    const upf = p.setup === 'upf', way = {ab: 'uplink only', ba: 'downlink only', '0to1': 'uplink only', '1to0': 'downlink only'}[p.direction] || 'uplink and downlink';
    rows.push(['Device under test', upf ? `the UPF: uplink tunnels to its N3 address ${esc(p.upf)}, inner packets out on N6; downlink the other way` : 'on the path of the tunnels (both sides send and receive GTP-U)'],
      ['Direction', `${way} (the first port of each pair is the radio side)`],
      ['Tunnels', `UE addresses ${esc(p.ue_range)}, uplink TEIDs from ${int(p.teid)}${!upf && p.dl_teid ? `, downlink TEIDs from 0x${Number(p.dl_teid).toString(16).toUpperCase()}` : ''}`
        + `${p.server ? `, server ${esc(p.server)}` : ''}; outer UDP source port ${p.spread ? 'varied' : '2152'}`]);
    if (p.throughput !== false) rows.push(['Throughput', `${(p.sizes || []).map((x) => x + ' B').join(', ')} with ${int(p.tunnels)} tunnels: ${p.method === 'fixed' ? `${p.rate} % of the line` : `search to within ${p.precision} % of the line`}, ${secs(p.trial)} per step`]);
    if (p.scale) rows.push(['Tunnel scale', `${p.scale_size} B at ${p.scale_rate} % of the line, ${secs(p.scale_trial)} per step, 1,000 tunnels and 4 times more each step up to ${int(p.scale_max)}, then narrowed in`]);
    rows.push(['Allowed loss', p.tolerance ? p.tolerance + ' %' : 'None'], ['Delay measured', p.latency && !upf ? 'Yes' : upf ? 'No (the UPF adds and removes the header TRex times)' : 'No']);
  } else if (kind === 'rfc9411') {
    const nm = {mix: 'throughput with an application mix', cps: 'TCP/HTTP connections per second', http: 'HTTP throughput', latency: 'delay under load', conc: 'concurrent TCP connections'};
    rows.push(['Parts', (p.parts || []).map((x) => nm[x] || x).join('; ')]);
    if ((p.parts || []).includes('mix')) rows.push(['Application mix', esc(({mix: 'Enterprise mix', internet: 'Internet mix', http: 'Web browsing', https: 'Encrypted web'})[p.mix] || p.mix)]);
    if ((p.parts || []).some((x) => x === 'cps' || x === 'latency')) rows.push(['Objects, connections per second', `${(p.cps_sizes || []).join(', ')} KB, one GET per connection`]);
    if ((p.parts || []).includes('http')) rows.push(['Objects, HTTP throughput', `${(p.http_sizes || []).join(', ')} KB, ${p.trans} GETs per connection`]);
    rows.push(['Search', `from ${int(p.start_cps)} connections/s (throughput: about 2 % of the link), doubling up to ${int(p.max_cps)}, then narrowing to within ${p.precision} %; ${secs(p.trial)} per step`],
      ['Pass', `at least ${p.success_pct} % of the connections complete`], ['Confirmation', p.confirm ? `the best rate again for ${secs(p.confirm)} (10 % lower if that fails)` : 'none']);
    if ((p.parts || []).includes('latency')) rows.push(['Delay', `${int(p.lat_pps)} ICMP probes per second for ${secs(p.lat_secs)}, at ${p.lat_load} % of the most connections per second`]);
    if ((p.parts || []).includes('conc')) rows.push(['Concurrent connections', `up to ${int(p.conc_target)}: ${secs(p.conc_ramp)} opening, ${secs(p.conc_hold)} holding`]);
    rows.push(['Addresses', `clients ${esc(p.client_range)}, servers ${esc(p.server_range)}`]);
  } else if (kind === 'routing') {
    const bgp = p.protocol !== 'ospf', conv = p.test === 'converge', flap = p.test === 'flap', v6 = String(p.ipver) === '6';
    rows.push(['Test', conv ? 'convergence: a primary and a backup peer, the primary fails' : flap ? 'route flapping: a block of routes withdrawn and announced again and again, traffic to stable routes'
      : 'route scale: more and more prefixes, until traffic does not reach every one'],
      ['Protocol', bgp ? `BGP${v6 ? ' over IPv6' : ''}: tester AS ${p.local_as}, router AS ${p.peer_as}${p.local_as === p.peer_as ? ' (iBGP)' : ' (eBGP)'}, hold time ${p.hold} s${p.password ? ', TCP MD5 password' : ''}`
        : `${v6 ? 'OSPFv3' : 'OSPF'} area ${esc(p.area)}, hello ${p.hello} s, dead ${p.dead} s, ${p.net_type === 'ptp' ? 'point-to-point' : 'broadcast'}; the routes are external (E2)`],
      ['Ports', `port ${p.traffic_port} sends the traffic; BIRD on port ${p.routing_port} at ${esc(p.node)}/${v6 ? p.subnet6 : p.subnet}, router ${esc(p.neighbor)}${conv ? `; backup peer on port ${p.traffic_port} at ${esc(p.backup)}, router ${esc(p.backup_neighbor)}` : ''}`],
      ['Prefixes', `/${p.plen} from ${esc(p.prefix)}, traffic to the ${v6 ? '::1' : '.1'} address of each`],
      [conv ? 'Routes' : flap ? 'Routes' : 'Steps', conv ? int(p.routes) : flap ? `${int(p.routes)} stable; ${int(p.flap_routes)} flapping, every ${p.flap_period} s, for ${secs(p.duration)}` : (p.steps || []).map((x) => int(x)).join(', ')]);
    if (conv) rows.push(['Failures', (p.events || []).map((e) => ({withdraw: 'the primary withdraws its routes', close: 'it closes its session', silent: 'it goes silent'})[e] || e).join('; ')],
      ['Before each failure', `${secs(p.steady)} of steady traffic`], ['BFD', p.bfd ? `on: every ${p.bfd_ms} ms, down after ${p.bfd_mult} missed (${num(p.bfd_ms * p.bfd_mult / 1000, 2)} s)` : 'off']);
    rows.push(['Traffic', `${int(p.pps)} packets/s of ${p.size} B`], ['Longest wait', `${secs(p.wait)} per step`]);
  } else if (kind === 'gtpmtu') {
    const upf = p.setup === 'upf', way = {ab: 'uplink only', ba: 'downlink only', '0to1': 'uplink only', '1to0': 'downlink only'}[p.direction] || 'uplink and downlink';
    rows.push(['Device under test', upf ? `the UPF (N3 address ${esc(p.upf)}): plain packets in on N6, tunnels out on N3` : 'on the path of the tunnels (both sides send and receive GTP-U)'],
      ['Direction', upf ? 'downlink (N6 → UPF → N3), where the UPF adds the 36 B' : `${way} (the first port of each pair is the radio side)`],
      ['User packet sizes', `${int(p.min_size)} to ${int(p.max_size)} B (the IPv4 packet inside the tunnel), ${int(p.copies)} copies of each, sent slowly; then byte by byte around the limit`],
      ['Don\'t fragment (DF)', p.df ? 'set on the tunnel and the user packet' : 'not set: routers may fragment'],
      ['Tunnel', `UE ${esc(p.ue)}, TEID ${int(p.teid)}${p.server ? `, server ${esc(p.server)}` : ''}`]);
    rows.push(['Cost of fragmenting', p.speed ? `highest speed without loss for the largest whole size and the first fragmented one, ${secs(p.trial)} per step, within ${p.precision} % of the line` : 'not measured']);
  } else if (kind === 'suite') {
    rows.push(['Suite', p.suite_name], ['Direction', dirText(p)]);
    if (p.expect_gbps) rows.push(['Expected throughput (datasheet)', p.expect_gbps + ' Gbit/s']);
    if (p.expect_cps) rows.push(['Expected connections per second (datasheet)', int(p.expect_cps)]);
    rows.push(['Allowed loss', p.max_loss_pct ? p.max_loss_pct + ' %' : 'None']);
  }
  if (['stl', 'sweep', 'burst', 'qos', 'soak', 'failover', 'rfc2544', 'y1564', 'mac', 'gtpu', 'gtpmtu'].includes(kind) && p.traffic !== 'connections') {
    if (kind !== 'mac') rows.push(['IP version', String(p.ip_version) === '6' ? 'IPv6' : 'IPv4']);
    if (p.dscp) rows.push(['DSCP marking', String(p.dscp)]);
    const vl = Object.entries(p.vlans || {});
    if (vl.length) rows.push(['VLAN tags', vl.map(([port, t]) => `port ${port}: ${t.length === 2 ? `${t[0]} / ${t[1]} (QinQ)` : t[0]}`).join(', ')]);
  }
  if ((kind === 'stl' || kind === 'soak' || kind === 'astf') && p.gtp) rows.push(...gtpRows(p.gtp));
  if ((p.pairs || []).length) rows.push(['Port pairs', pairsText(p)]);
  return `<table class="kv"><tbody>${rows.map(([k, v]) => `<tr><th>${esc(k)}</th><td>${esc(v)}</td></tr>`).join('')}</tbody></table>`;
}

function stlSection(p, r, samples) {
  const ds = r.directions || [];
  const hasPct = ds.some((d) => d.latency && d.latency.p99 != null);
  const hasLat = ds.some((d) => d.latency), hasPps = ds.some((d) => d.avg_tx_pps != null);
  const tot = ds.reduce((a, d) => ({sent: a.sent + d.sent, received: a.received + d.received, lost: a.lost + d.lost, tx: a.tx + d.avg_tx_bps, rx: a.rx + d.avg_rx_bps}), {sent: 0, received: 0, lost: 0, tx: 0, rx: 0});
  let o = `<table><thead><tr><th>Direction</th><th class="n">Sent</th><th class="n">Received</th><th class="n">Lost</th><th class="n">Gbit/s sent / received</th>${hasPps ? '<th class="n">Packets/s sent / received</th>' : ''}
    ${hasLat ? `<th class="n">Delay min / avg / max</th>${hasPct ? '<th class="n">99 % / 99.9 % of packets within</th>' : ''}<th class="n">Jitter</th>` : ''}</tr></thead><tbody>
    ${ds.map((d) => `<tr><td>Port ${d.from} → ${d.to}</td><td class="n">${int(d.sent)}</td><td class="n">${int(d.received)}</td><td class="n">${int(d.lost)} (${pct(d.loss_pct)})</td>
      <td class="n">${g(d.avg_tx_bps)} / ${g(d.avg_rx_bps)}</td>${hasPps ? `<td class="n">${pps(d.avg_tx_pps)} / ${pps(d.avg_rx_pps)}</td>` : ''}${hasLat ? `<td class="n">${d.latency ? `${us(d.latency.min)} / ${us(d.latency.avg)} / ${us(d.latency.max)}` : '–'}</td>${hasPct ? `<td class="n">${d.latency && d.latency.p99 != null ? `${us(d.latency.p99)} / ${us(d.latency.p999)}` : '–'}</td>` : ''}<td class="n">${d.latency ? us(d.latency.jitter) : '–'}</td>` : ''}</tr>`).join('')}
    ${ds.length > 1 ? `<tr class="tot"><td>Total</td><td class="n">${int(tot.sent)}</td><td class="n">${int(tot.received)}</td><td class="n">${int(tot.lost)} (${pct(tot.sent ? 100 * tot.lost / tot.sent : 0)})</td><td class="n">${g(tot.tx)} / ${g(tot.rx)}</td>${hasPps ? `<td class="n">${pps(ds.reduce((a, d) => a + d.avg_tx_pps, 0))} / ${pps(ds.reduce((a, d) => a + d.avg_rx_pps, 0))}</td>` : ''}${hasLat ? '<td></td><td></td>' + (hasPct ? '<td></td>' : '') : ''}</tr>` : ''}
    </tbody></table>`;
  if (ds.some((d) => d.latency && (d.latency.hist || []).length)) o += histChart(ds.filter((d) => d.latency && (d.latency.hist || []).length));
  if (samples && samples.length) {
    const tx = txPorts(p), rx = tx.map((x) => x ^ 1);
    o += lineChart([{color: '#2b5fd9', label: 'Sent', pts: samples.map((s) => [s.t, tx.reduce((a, q) => a + (s['tx' + q] || 0), 0) / 1e9])},
      {color: '#2b5fd9', dash: true, label: 'Received', pts: samples.map((s) => [s.t, rx.reduce((a, q) => a + (s['rx' + q] || 0), 0) / 1e9])}], 'Gbit/s');
    if (samples.some((s) => s['txp' + tx[0]] != null)) {
      const mx = Math.max(0, ...samples.map((s) => tx.reduce((a, q) => a + (s['txp' + q] || 0), 0))), [d, l] = mx >= 1e6 ? [1e6, 'Mpps'] : mx >= 1e3 ? [1e3, 'kpps'] : [1, 'packets/s'];
      o += lineChart([{color: '#1f8a46', label: 'Packets/s sent', pts: samples.map((s) => [s.t, tx.reduce((a, q) => a + (s['txp' + q] || 0), 0) / d])},
        {color: '#1f8a46', dash: true, label: 'Packets/s received', pts: samples.map((s) => [s.t, rx.reduce((a, q) => a + (s['rxp' + q] || 0), 0) / d])}], l);
    }
    if (samples.some((s) => tx.some((q) => s['lat' + q] != null))) {
      o += lineChart(tx.map((q, i) => ({color: ['#e07b00', '#7b4bd6', '#1f8a46', '#c62828'][i % 4], label: `Average delay, port ${q} → ${q ^ 1}`,
        pts: samples.filter((s) => s['lat' + q] != null).map((s) => [s.t, s['lat' + q]])})), 'µs');
    }
  }
  return o;
}

function testerSection(r) {
  const th = r && r.tester;
  if (!th) return '';
  const bits = [];
  if (th.cpu_peak != null) bits.push(`sending cores up to ${num(th.cpu_peak, 0)} % busy`);
  if (th.rxcpu_peak != null) bits.push(`receive core up to ${num(th.rxcpu_peak, 0)} %`);
  if (th.tx_ratio != null) bits.push(`sent ${num(100 * th.tx_ratio, 1)} % of the requested packets`);
  const notes = th.notes || [];
  if (!notes.length) return `<p class="note">Tester check: TRex kept up (${bits.join(', ') || 'no problems seen'}), so these numbers are about the device.</p>`;
  return `<div class="testerbox ${th.limited ? 'limit' : ''}"><b>${th.limited ? '⚠ The tester reached its own limit' : 'Tester check'}</b>
    <ul>${notes.map((n) => `<li>${esc(n.text)}</li>`).join('')}</ul>${bits.length ? `<small>${bits.join(' · ')}</small>` : ''}</div>`;
}

function rfcSection(p, r) {
  let o = '<h3>1. Throughput (RFC 2544, 26.1)</h3>' + sweepSection(Object.assign({}, p, {method: 'search'}), {rows: r.throughput || []});
  const ck = (r.throughput || []).filter((x) => x.confirm);
  if (ck.length) {
    o += `<p class="note"><b>Checked for ${secs(ck[0].confirm.secs)}:</b> ${ck.map((x) => { const c = x.confirm, tr = c.tries || [];
      if (c.ok && !x.search_best) return `${x.size} B held at ${num(tr[0].rate, 2)} %`;
      if (c.ok) return `${x.size} B lost packets at the ${num(x.search_best.rate, 2)} % the search found and held at ${num(x.best.rate, 2)} %`;
      return `<span class="worse">${x.size} B lost packets at every speed tried (${tr.map((t) => num(t.rate, 2) + ' %').join(', ')})</span>`; }).join('; ')}.
      The search steps are ${secs(p.trial)}; each throughput above then had to run for the full check time without losing a packet.</p>`;
  }
  const lat = r.latency || [];
  if (lat.length) {
    const loads = p.loads || [];
    o += `<h3>2. Delay at load (26.2)</h3><p class="note">Average delay, and in brackets the delay 99 % of packets stayed within, at each share of the size's own throughput.</p>
      <table><thead><tr><th>Size</th>${loads.map((l) => `<th class="n">${l} %</th>`).join('')}<th class="n">Highest delay</th><th class="n">Jitter</th></tr></thead><tbody>
      ${lat.map((e) => { const by = {}; (e.points || []).forEach((x) => { by[x.load] = x; });
        const pts = e.points || [], mx = pts.length ? Math.max(...pts.map((x) => x.max || 0)) : null, jt = pts.length ? Math.max(...pts.map((x) => x.jitter || 0)) : null;
        return `<tr><td>${e.size} B</td>${e.skipped ? `<td colspan="${loads.length + 2}">not measured: ${esc(e.skipped)}</td>` : loads.map((l) => { const x = by[l];
          return `<td class="n">${x && x.avg != null ? `${us(x.avg)}${x.p99 ? ` (${us(x.p99)})` : ''}${x.loss_pct ? ` <span class="worse">${pct(x.loss_pct)} lost</span>` : ''}` : '–'}</td>`; }).join('') +
          `<td class="n">${mx != null ? us(mx) : '–'}</td><td class="n">${jt != null ? us(jt) : '–'}</td>`}</tr>`; }).join('')}</tbody></table>`;
  }
  const fl = r.frameloss || [];
  if (fl.length) {
    const rates = [...new Set(fl.flatMap((e) => (e.points || []).map((x) => x.rate)))].sort((a, b) => b - a);
    o += `<h3>3. Frame loss rate (26.3)</h3><p class="note">Share of packets lost at each speed (% of the line). Steps stop after two loss-free speeds in a row.</p>
      <table><thead><tr><th>Size</th>${rates.map((x) => `<th class="n">${x} %</th>`).join('')}</tr></thead><tbody>
      ${fl.map((e) => { const by = {}; (e.points || []).forEach((x) => { by[x.rate] = x; });
        return `<tr><td>${e.size} B</td>${rates.map((x) => `<td class="n">${by[x] ? (by[x].loss_pct ? `<span class="worse">${pct(by[x].loss_pct)}</span>` : '0') : ''}</td>`).join('')}</tr>`; }).join('')}</tbody></table>`;
    const cols = ['#2b5fd9', '#e07b00', '#1f8a46', '#7b4bd6', '#c62828', '#00838f', '#6d4c41', '#ad1457'];
    o += lineChart(fl.map((e, i) => ({color: cols[i % cols.length], label: `${e.size} B`, pts: (e.points || []).slice().sort((a, b) => a.rate - b.rate).map((x) => [x.rate, x.loss_pct])})), '% lost', (x) => `${num(x, 0)} %`);
  }
  if ((r.b2b || []).length) o += '<h3>4. Back-to-back frames (26.4)</h3>' + burstSection(p, {rows: r.b2b});
  return o;
}

function gtpSection(p, r) {
  let o = '';
  if ((r.throughput || []).length) {
    o += `<h3>1. Throughput per packet size (${int(p.tunnels)} tunnels)</h3><p class="note">Sizes are the frames with the tunnel; the inner packet is 36 B smaller.</p>`
      + sweepSection(Object.assign({}, p, {flows: p.tunnels}), {rows: r.throughput});
  }
  const sc = r.scale;
  if (sc && (sc.steps || []).length) {
    const st = [...sc.steps].sort((a, b) => a.tunnels - b.tunnels), lat = st.some((x) => x.lat_avg != null);
    o += `<h3>2. Tunnel scale</h3><p class="note">${sc.size} B packets at ${sc.rate} % of the line, ${secs(sc.trial)} per step.
      ${sc.max_ok ? `<b>Most tunnels without loss: ${int(sc.max_ok)}</b>${sc.first_fail ? `; with ${int(sc.first_fail)} packets were lost.` : sc.max_ok >= sc.max ? ', the most tried.' : '.'}` : '<b>No tunnel count passed.</b>'}</p>
      <table><thead><tr><th>Tunnels</th><th class="n">Lost</th><th class="n">Gbit/s received</th>${lat ? '<th class="n">Delay avg</th><th class="n">Delay max</th>' : ''}<th>Result</th></tr></thead><tbody>
      ${st.map((x) => `<tr><td>${int(x.tunnels)}</td><td class="n">${x.loss_pct ? `<span class="worse">${pct(x.loss_pct)}</span>` : '0'}</td><td class="n">${num(x.gbps / 1e9, 2)}</td>
        ${lat ? `<td class="n">${x.lat_avg != null ? us(x.lat_avg) : '–'}</td><td class="n">${x.lat_max != null ? us(x.lat_max) : '–'}</td>` : ''}
        <td>${x.passed ? 'no loss' : x.got ? '<span class="worse">loses packets</span>' : '<span class="worse">nothing got through</span>'}${x.tester ? ' (tester limit)' : ''}</td></tr>`).join('')}</tbody></table>`;
  }
  return o;
}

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
const MTU_OUT = {whole: ['pass', '✓', 'in one piece'], outer: ['warn', '!', 'tunnel packet fragmented'], inner: ['warn', '!', 'user packet fragmented, then tunnelled'],
  icmp: ['warn', '!', 'dropped, ICMP "fragmentation needed"'], dropped: ['fail', '✖', 'dropped, no message'], partial: ['fail', '✖', 'only some arrived']};
function mtuSection(p, r) {
  const ds = r.dirs || [];
  if (!ds.length) return '<p class="note">Stopped before a result.</p>';
  let o = '';
  ds.forEach((d) => {
    const sp = d.speed || {};
    o += `<h3>Port ${d.from} → ${d.to}</h3><table class="kv"><tbody>
      <tr><th>Largest user packet in one piece</th><td><b>${d.largest_whole != null ? int(d.largest_whole) + ' B' : 'none of the sizes tried'}</b>${d.path_mtu ? ` (${int(d.path_mtu)} B with the tunnel: the path's IPv4 MTU)` : ''}</td></tr>
      ${d.first_bad != null ? `<tr><th>From ${int(d.first_bad)} B</th><td>${esc((MTU_OUT[d.above] || [, , d.above])[2])}${d.pieces > 1 ? `, ${int(d.pieces)} pieces` : ''}${d.icmp_mtu ? `; the device reports MTU ${int(d.icmp_mtu)}` : ''}</td></tr>` : ''}
      ${sp.whole && sp.frag ? `<tr><th>Highest speed without loss</th><td>${int(sp.whole.size)} B whole: ${sp.whole.rate} % of the line, ${num(sp.whole.mpps, 3)} million packets/s;
        ${int(sp.frag.size)} B fragmented: ${sp.frag.rate} %, ${num(sp.frag.mpps, 3)} million packets/s${sp.cost_pct != null ? ` — <b>${sp.cost_pct} % fewer packets per second</b>` : ''}</td></tr>` : ''}
      </tbody></table>
      <table><thead><tr><th class="n">User packet</th><th class="n">Frame</th><th class="n">Arrived</th><th>What happened</th></tr></thead><tbody>
      ${mtuRuns(d.rows || []).map((x) => { const b = MTU_OUT[x.outcome] || ['warn', '?', x.outcome];
        return `<tr><td class="n">${x.n > 1 ? `${int(x.size)} – ${int(x.to)} B (${x.n} sizes)` : `${int(x.size)} B`}</td><td class="n">${x.n > 1 ? `${int(x.frame)} – ${int(x.frameTo)}` : int(x.frame)} B</td><td class="n">${int(x.arrived)} of ${int(r.copies)}${x.n > 1 ? ' each' : ''}</td>
          <td><span class="badge ${b[0]}">${b[1]}</span> ${esc(b[2])}${x.pieces > 1 ? ` (${int(x.pieces)} pieces)` : ''}${x.icmp_mtu ? ` (MTU ${int(x.icmp_mtu)})` : ''}</td></tr>`; }).join('')}</tbody></table>`;
  });
  o += `<p class="note">User packet: the IPv4 packet the phone sends, inside the tunnel. Frame: what goes on the cable on the tunnel side, 36 B of outer IPv4, UDP and GTP-U header plus Ethernet.
    Every probe is marked, so a fragmented packet is recognised by its first piece and the others by their IP identification. Probes are sent slowly, so loss here is never for speed reasons.
    ${ds.some((d) => d.above === 'outer') ? 'When the tunnel packet is fragmented, the receiving end must reassemble it before it can read the tunnel, which many UPFs and gNBs do slowly or not at all.' : ''}</p>`;
  if (r.capture) o += `<p class="noprint"><a href="/api/results/${encodeURIComponent(window.REC_ID || '')}/capture.pcap">Download the capture</a> (${int(r.capture.count)} frames, pcap for Wireshark).</p>`;
  return o;
}

function ovlSection(p, r) {
  let o = '';
  const ck = r.check;
  if (ck) {
    const out = {whole: 'whole', pieces: '<span class="worse">in pieces</span>', lost: '<span class="worse">lost</span>'};
    o += `<h3>Check ${ck.passed ? '' : '<span class="worse">(problems)</span>'}</h3><table><thead><tr><th class="n">Inner packet</th><th class="n">Frame</th><th>Port</th><th>What arrived</th></tr></thead><tbody>
      ${ck.rows.map((x) => { const bad = x.items.filter((i) => !i[1]); return `<tr><td class="n">${x.size} B</td><td class="n">${x.frame} B</td><td>${x.from} → ${x.to}</td>
        <td>${bad.length ? `<span class="worse">${bad.map((i) => esc(i[0] + ': ' + i[2])).join('; ')}</span>` : out[x.outcome] || esc(x.outcome)}</td></tr>`; }).join('')}</tbody></table>`;
    if (ck.mtu_note) o += `<p class="note"><b>MTU:</b> ${esc(ck.mtu_note)}</p>`;
  }
  const rows = r.throughput || [];
  if (rows.length) o += `<h3>Throughput per packet size</h3><table><thead><tr><th class="n">Frame</th><th class="n">% of the line</th><th class="n">Gbit/s</th><th class="n">Mpps</th><th class="n">Delay avg / max</th></tr></thead><tbody>
    ${rows.map((x) => { const b = x.best; return `<tr><td class="n">${x.size} B</td><td class="n">${b ? num(b.rate, 2) : '–'}</td><td class="n">${b ? num(b.gbps / 1e9, 2) : '–'}</td><td class="n">${b ? num(b.mpps, 3) : '–'}</td>
      <td class="n">${b && b.lat_avg != null ? `${num(b.lat_avg, 1)} / ${num(b.lat_max, 1)} µs` : '–'}</td></tr>`; }).join('')}</tbody></table>`;
  const ss = r.scale;
  if (ss && ss.steps) o += `<h3>Tunnel scale: ${ss.max_ok ? int(ss.max_ok) + ' without loss' : 'loss from the first step'}</h3><table><thead><tr><th class="n">Tunnels</th><th class="n">Loss</th><th>Result</th></tr></thead><tbody>
    ${[...ss.steps].sort((x, y) => x.tunnels - y.tunnels).map((x) => `<tr><td class="n">${int(x.tunnels)}</td><td class="n">${num(x.loss_pct, 3)} %</td><td>${x.passed ? 'no loss' : '<span class="worse">loss</span>'}</td></tr>`).join('')}</tbody></table>`;
  o += `<p class="note">Packet sizes are frames on the wire with the tunnel headers; the check's sizes are the inner IP packets (1500 B = a full standard packet). Each tunnel has its own tunnel number and inner host address, counted up together.
    ${p.type === 'esp' || p.type === 'natt' ? 'The ESP packets are shaped like IPsec but not encrypted: this shows whether IPsec gets through, and at what speed, not how an IPsec end performs.' : ''}</p>`;
  return o;
}

function emuSection(p, r) {
  let o = '';
  for (const d of [r.dhcp, r.dhcp6].filter(Boolean)) {
    const six = d.fam === 6, vl = d.vlans;
    o += `<h3>${{dhcpv6: 'DHCPv6', slaac: 'SLAAC'}[d.how] || 'DHCP'} ${d.passed ? '' : '<span class="worse">(problems)</span>'}</h3><table><tbody>
      <tr><td>Clients with an address</td><td class="n">${int(d.leased)} of ${int(d.clients)}${d.missing ? ` <span class="worse">(${int(d.missing)} without)</span>` : ''}</td></tr>
      <tr><td>Time until all had one</td><td class="n">${d.t_all != null ? secs(d.t_all) : '–'}</td></tr>
      <tr><td>Addresses per second</td><td class="n">${d.rate}</td></tr>
      <tr><td>Addresses given</td><td class="n">${d.first ? esc(d.first) + ' – ' + esc(d.last) : '–'}${(d.duplicates || []).length ? ` <span class="worse">(${d.duplicates.length} given twice)</span>` : ''}</td></tr>
      <tr><td>${six ? 'Router' : 'Default gateway'}</td><td class="n">${(d.gateways || []).length ? d.gateways.map(esc).join(', ') : '<span class="worse">none</span>'}</td></tr>
      ${vl ? `<tr><td>VLANs with every client served</td><td class="n">${int(vl.full)} of ${int(vl.count)}${vl.empty ? ` <span class="worse">(none in ${int(vl.empty)}: ${vl.empty_list.join(', ')}${vl.empty > vl.empty_list.length ? ', ...' : ''})</span>` : ''}</td></tr>` : ''}
      ${d.reach ? `<tr><td>Traffic to the ${int(d.reach.hosts)} addresses</td><td class="n">${num(d.reach.loss_pct, 3)} % lost${d.reach.passed ? '' : ' <span class="worse">(loss)</span>'}</td></tr>` : ''}
      </tbody></table>`;
    (d.problems || []).forEach((x) => { o += `<p class="note"><span class="worse">${esc(x)}</span></p>`; });
  }
  const n = r.neigh;
  if (n && n.steps && n.steps.length) {
    o += `<h3>Neighbour table: ${n.max_ok ? int(n.max_ok) + ' hosts without loss' : 'loss from the first step'}</h3><table><thead><tr><th class="n">Hosts</th><th class="n">Sent</th><th class="n">Arrived</th><th class="n">Loss</th><th class="n">${r.ipver === 6 ? 'Solicitations' : 'ARP requests'}</th></tr></thead><tbody>
      ${n.steps.map((x) => `<tr><td class="n">${int(x.hosts)}</td><td class="n">${int(x.sent)}</td><td class="n">${int(x.received)}</td><td class="n">${x.passed ? num(x.loss_pct, 3) : `<span class="worse">${num(x.loss_pct, 3)}</span>`} %</td><td class="n">${int(x.asked)}</td></tr>`).join('')}</tbody></table>`;
  }
  const m = r.mcast;
  if (m) {
    const row = (x, t) => `<tr><td>${t}</td><td class="n">${int(x.joined_got)} of ${int(x.joined)}</td><td class="n">${x.unjoined_got ? `<span class="worse">${int(x.unjoined_got)}</span>` : 0} of ${int(x.unjoined)}</td></tr>`;
    o += `<h3>Multicast ${m.passed ? '' : '<span class="worse">(problems)</span>'}</h3><table><thead><tr><th></th><th class="n">Joined groups that arrived</th><th class="n">Unjoined groups that arrived</th></tr></thead><tbody>
      ${row(m.join, 'After joining')}${m.leave ? row(m.leave, `${secs(p.leave_wait)} after leaving`) : ''}</tbody></table>`;
    (m.problems || []).forEach((x) => { o += `<p class="note"><span class="worse">${esc(x)}</span></p>`; });
  }
  o += `<p class="note">The clients are simulated by TRex's EMU server: each has its own MAC address and answers ARP, neighbour discovery and ping like a real host.</p>`;
  if (r.error) o += `<p class="err" style="text-align:left;padding:0">${esc(r.error)}</p>`;
  return o;
}

function natSection(p, r) {
  let o = '';
  (r.notes || []).forEach((x) => { o += `<p class="note">${esc(x)}</p>`; });
  const items = (x) => !x ? '–' : !x.got ? '<span class="worse">nothing arrived</span>' : x.items.map((i) => `${i.ok || i.info ? '' : '<span class="worse">✗ '}${esc(i.name)}: ${esc(i.detail)}${i.ok || i.info ? '' : '</span>'}`).join('<br>');
  const ck = r.check;
  if (ck) {
    o += `<h3>Translation check ${ck.passed ? '' : '<span class="worse">(problems)</span>'}</h3><table><thead><tr><th></th><th>IPv6 → IPv4</th><th>IPv4 → IPv6 (the answer)</th></tr></thead><tbody>
      ${[['udp', 'UDP'], ['tcp', 'TCP (SYN / SYN-ACK)'], ['icmp', 'ICMP echo']].map(([w, n]) => `<tr><td>${n}</td><td>${items(ck.up[w])}</td><td>${items(ck.down[w])}</td></tr>`).join('')}
      ${ck.down.unasked ? `<tr><td>Unasked IPv4 traffic to the pool</td><td></td><td>${ck.down.unasked.got ? '<span class="worse">got through</span>' : 'blocked'}</td></tr>` : ''}</tbody></table>`;
  }
  if (r.error) o += `<p class="err" style="text-align:left;padding:0">${esc(r.error)}</p>`;
  if (r.learn) o += `<p>Mappings learned for ${int(r.learn.learned)} of ${int(r.learn.sessions)} sessions, on ${int(r.learn.addrs)} pool address(es): ${esc((r.learn.pool_addrs || []).slice(0, 8).join(', '))}${r.learn.addrs > 8 ? ' …' : ''}.</p>`;
  const rows = r.throughput || [];
  if (rows.length) o += `<h3>Throughput per frame size</h3><table><thead><tr><th class="n">Frame, IPv6 / IPv4</th><th class="n">% of the line</th><th class="n">Gbit/s</th><th class="n">Mpps</th></tr></thead><tbody>
    ${rows.map((x) => { const b = x.best; return `<tr><td class="n">${x.size} / ${x.size - 20} B</td><td class="n">${b ? num(b.rate, 2) : '–'}</td><td class="n">${b ? num(b.gbps / 1e9, 2) : '–'}</td><td class="n">${b ? num(b.mpps, 3) : '–'}</td></tr>`; }).join('')}</tbody></table>`;
  const ss = r.sessions;
  if (ss && ss.steps) o += `<h3>Most sessions at once: ${ss.max_ok ? int(ss.max_ok) : 'none without loss'}</h3><table><thead><tr><th class="n">Sessions</th><th class="n">Loss</th><th>Result</th></tr></thead><tbody>
    ${[...ss.steps].sort((x, y) => x.sessions - y.sessions).map((x) => `<tr><td class="n">${int(x.sessions)}</td><td class="n">${num(x.loss_pct, 3)} %</td><td>${x.passed ? 'no loss' : '<span class="worse">loss</span>'}</td></tr>`).join('')}</tbody></table>`;
  const to = r.timeout;
  if (to) o += `<h3>Idle UDP mapping</h3>${to.error ? `<p class="worse">${esc(to.error)}</p>` : `<table class="kv"><tbody>${to.checks.map((c) => `<tr><th>Idle ${secs(c.idle)}</th><td>${c.alive ? 'answer got back' : c.alive === false ? '<span class="worse">mapping gone</span>' : 'not checked'}</td></tr>`).join('')}</tbody></table>`}`;
  o += `<p class="note">Methods: translation after RFC 7915 and RFC 6146, addresses after RFC 6052, frame sizes and throughput after RFC 8219 (frames are the IPv6 side's; the IPv4 side is 20 B shorter, at the same packet rate).
    Throughput allows no loss. Stateful answers go to the pool addresses and ports TRex learned from the first packets. Each idle check uses its own mapping, so an answer never refreshes another. Delay is not measured: TRex marks packets in a header the translator replaces.</p>`;
  return o;
}

function sbSection(p, r) {
  const P = r.parts || {}, f = (x) => int(Math.round(x || 0));
  const name = (k) => { const [a, kb] = k.split('-'); return a === 'mix' ? 'Throughput with an application mix' : a === 'cps' ? `Connections per second, ${kb} KB` : `HTTP throughput, ${kb} KB`; };
  const lim = {tester: 'TRex itself', line: 'the link', max: 'the highest rate tried', device: 'the device'};
  const keys = (p.searches || []).filter((k) => P[k]);
  let o = `<table><thead><tr><th>Measurement</th><th class="n">Connections/s</th><th class="n">Gbit/s</th><th class="n">GETs/s</th><th>Limited by</th><th>Confirmed</th></tr></thead><tbody>
    ${keys.map((k) => { const x = P[k];
      return `<tr><td>${name(k)}</td><td class="n">${x.best_cps ? `<b>${f(x.best_cps)}</b>` : '–'}</td><td class="n">${x.gbps != null ? (k.startsWith('cps') ? num(x.gbps, 2) : `<b>${num(x.gbps, 2)}</b>`) : '–'}</td>
        <td class="n">${x.trans_s && !k.startsWith('mix') ? f(x.trans_s) : '–'}</td><td>${x.best_cps ? lim[x.limited_by] || '–' : `<span class="worse">${esc(x.note || 'even the first rate failed')}</span>`}</td>
        <td>${x.confirmed === undefined ? '–' : x.confirmed ? 'yes' : '<span class="worse">no</span>'}</td></tr>`; }).join('')}</tbody></table>`;
  const L = P.latency;
  if (L) o += L.error ? `<p class="err" style="text-align:left;padding:0">Delay: ${esc(L.error)}</p>` : L.latency ? `<h3>Delay under load</h3><table class="kv"><tbody>
    <tr><th>Load</th><td>${f(L.rate)} connections/s of ${L.kb} KB (${L.load} % of the most), ${L.passed ? 'all completing' : `<span class="worse">${L.success_pct} % completing</span>`}</td></tr>
    <tr><th>Delay average / highest</th><td><b>${L.latency.avg} µs</b> / ${f(L.latency.max)} µs (jitter ${f(L.latency.jitter)} µs)</td></tr>
    <tr><th>Probes sent / answered</th><td>${f(L.latency.sent)} / ${f(L.latency.received)}</td></tr></tbody></table>` : '';
  const C = P.conc;
  if (C) o += `<h3>Concurrent TCP connections</h3><table class="kv"><tbody><tr><th>Most open at once</th><td><b>${f(C.peak_open)}</b>${C.limited_by === 'target' ? ' (all that were tried: the device may hold more)' : C.limited_by === 'tester' ? ' (TRex itself ran out of room)' : ''}</td></tr>
    <tr><th>Tried / completed / dropped</th><td>${f(C.attempted)} / ${f(C.completed)} / ${f(C.drops)}</td></tr></tbody></table>`;
  keys.forEach((k) => { const rows = P[k].rows || []; if (!rows.length) return;
    o += `<details><summary>${name(k)}: every step</summary><table><thead><tr><th class="n">Rate tried</th><th class="n">Seconds</th><th class="n">Completed</th><th class="n">Gbit/s</th><th>Result</th></tr></thead><tbody>
      ${rows.map((x) => `<tr><td class="n">${f(x.rate)}</td><td class="n">${x.secs}</td><td class="n">${x.success_pct} %</td><td class="n">${num(x.down_gbps + x.up_gbps, 2)}</td>
        <td>${x.confirm ? 'confirmation: ' : ''}${x.tester_limited ? 'TRex could not keep up' : x.passed ? 'passed' + (x.line ? ' (link full)' : '') : '<span class="worse">failed</span>'}</td></tr>`).join('')}</tbody></table></details>`; });
  o += `<p class="note">Method after RFC 9411 (which replaces RFC 3511). Every connection is a real TCP handshake with HTTP/1.1 GETs, closed by the client.
    A rate passes when at least ${p.success_pct} % of its connections complete. Gbit/s are both directions together, on the wire without Ethernet preamble and gap. The delay is measured with ICMP probes through the device while the connections run, in microseconds;
    RFC 9411's time to first and last byte cannot be measured with TRex (it times connections in 10 ms steps). Encrypted (TLS) benchmarks are not part of this: TRex replays recorded TLS sessions but does not run real handshakes, so a device that inspects TLS would not pass them.</p>`;
  return o;
}

function routeSection(p, r) {
  if (r.error) return `<p class="err" style="text-align:left;padding:0">${esc(r.error)}</p>`;
  const tl = (x) => { const pts = (x || []).filter((y) => y[1] != null); if (pts.length < 2) return '';
    const t1 = Math.max(1, pts[pts.length - 1][0]), X = (t) => 40 + t / t1 * 650, Y = (v) => 110 - v * 100;
    const pl = (i, c) => `<polyline fill="none" stroke="${c}" stroke-width="1.5" points="${pts.filter((y) => y[i] != null).map((y) => `${X(y[0]).toFixed(1)},${Y(y[i]).toFixed(1)}`).join(' ')}"/>`;
    return `<svg viewBox="0 0 700 130" style="width:100%;max-width:700px;height:auto"><text x="0" y="14" font-size="10">100 %</text><text x="0" y="112" font-size="10">0 %</text>
      <line x1="40" x2="690" y1="${Y(1)}" y2="${Y(1)}" stroke="#ccc" stroke-dasharray="3 3"/><line x1="40" x2="690" y1="${Y(0)}" y2="${Y(0)}" stroke="#ccc"/>${pl(1, '#2b5fd9')}${pts.some((y) => y[3] != null) ? pl(3, '#1f8a46') : ''}
      <text x="690" y="126" font-size="10" text-anchor="end">${secs(t1)}</text></svg>`; };
  let o = r.connect ? `<p class="note">${p.protocol === 'ospf' ? 'OSPF' : 'BGP sessions up'}${r.connect.secs ? ` after ${secs(r.connect.secs)}` : ''}; traffic to the first prefix arrived after ${secs(r.connect.first_route_s)}.</p>` : '';
  if (p.test === 'flap') {
    const f = r.flap;
    if (!f) return o;
    o += `<table class="kv"><tbody>
      <tr><th>Flaps</th><td>${int(f.flaps)} × ${int(f.flap_routes)} routes withdrawn and announced again, every ${f.period} s, in ${secs(f.secs)}: ${int(f.updates)} route updates</td></tr>
      <tr><th>Stable routes' traffic</th><td><b>${f.lost ? `<span class="worse">${int(f.lost)} of ${int(f.sent)} packets lost (${f.loss_pct} %)</span>` : `no loss (${int(f.sent)} packets)`}</b></td></tr>
      <tr><th>Seconds with loss</th><td>${f.bad_secs}${f.lost ? `; the worst second delivered ${pct(100 * f.worst)}` : ''}</td></tr>
      <tr><th>Session</th><td>${f.drops && f.drops.length ? `<span class="worse">went down after ${secs(f.drops[0].at)}: ${esc(f.drops[0].state)}</span>` : p.protocol === 'ospf' ? 'OSPF: not checked' : 'stayed up'}</td></tr>
      </tbody></table>${tl(r.flap_timeline || [])}
      <p class="note">Traffic goes only to the ${int(f.routes)} stable prefixes, at ${int(p.pps)} packets/s, so anything lost is what the flapping cost routes that never changed.
      Route flap damping on the router may hold the flapping routes back; that is not counted here.</p>`;
    return o;
  }
  if (p.test !== 'converge') {
    const st = r.steps || [];
    o += `<table><thead><tr><th class="n">Routes</th><th class="n">Added</th><th class="n">Every prefix reached after</th><th class="n">Installed per second</th><th class="n">Best share</th><th>Result</th></tr></thead><tbody>
      ${st.map((x) => `<tr><td class="n">${int(x.routes)}</td><td class="n">${int(x.added)}</td><td class="n">${x.secs != null ? secs(x.secs) : '–'}</td><td class="n">${x.rate && x.added >= 10000 ? int(x.rate) : '–'}</td><td class="n">${pct(100 * (x.best || 0))}</td>
        <td>${x.full ? 'all forwarded' : x.dropped ? '<span class="worse">the session went down</span>' : `<span class="worse">about ${int(x.est)} forwarded</span>`}</td></tr>`).join('')}</tbody></table>`;
    if (r.removal && r.removal.secs != null) o += `<p class="note">Withdrawing all ${int(r.removal.routes)} routes: no prefix had traffic any more after ${secs(r.removal.secs)}.</p>`;
    o += `<p class="note">Traffic goes to the .1 address of every announced prefix, evenly, at ${int(p.pps)} packets/s, so the share that arrives is the share of prefixes the router forwards.
      A step counts once that share stays at 100 % for 3 seconds, timed from when BIRD has the new routes. A step that never gets there shows about how many routes the router forwards: the best share × the routes.</p>`;
  } else {
    const ev = {withdraw: 'The primary withdraws its routes', close: 'The primary closes its session', silent: 'The primary goes silent'};
    (r.events || []).forEach((e) => { const f = e.fail || {}, b = e.restore || {};
      o += `<h3>${ev[e.event] || e.event}</h3><table class="kv"><tbody>
        <tr><th>All traffic on the backup after</th><td><b>${f.moved != null ? secs(f.moved) : `not within ${secs(f.secs || 0)}`}</b></td></tr>
        <tr><th>Outage per prefix (average)</th><td>${f.ms != null ? `${int(f.ms)} ms` : '–'} (${int(f.lost || 0)} packets not arriving the backup way)</td></tr>
        <tr><th>The primary back</th><td>${b.back ? `all traffic the primary way after ${secs(b.moved)}, ${b.lost ? `<span class="worse">${int(b.lost)} packets lost</span>` : 'no loss'}` : b.note || 'not completely'}</td></tr>
        </tbody></table>${tl(f.timeline)}`; });
    o += `<p class="note">Blue: the traffic that counts as arriving (during the failure only the backup way); green: the traffic arriving the primary way. Traffic still sent the old way counts as lost, as in RFC 7747, because in a real failure that way would be gone.
      The clock starts when BIRD has acted. A silent primary is only noticed when the router's hold or dead timer runs out${p.bfd ? ', or here BFD' : ''}.</p>`;
  }
  return o;
}

function replaySection(p, r, samples) {
  const pr = r.prep || {}, sk = pr.skipped || {}, ds = r.directions || [];
  const left = (sk.not_ip || 0) + (sk.unsupported || 0) + (sk.too_big || 0);
  const short = ds.filter((d) => d.expected && d.sent < d.expected);
  return stlSection(p, r, samples) + `<p class="note">Sent in ${secs(r.send_seconds || 0)}${p.repeat > 1 ? `, ${int(r.loops || p.repeat)} times through the file` : ''}.
    ${left ? `${int(left)} packet${left === 1 ? '' : 's'} of the file ${left === 1 ? 'was' : 'were'} left out (${[sk.not_ip ? `${int(sk.not_ip)} not IP` : '', sk.unsupported ? `${int(sk.unsupported)} of an unsupported link type` : '', sk.too_big ? `${int(sk.too_big)} larger than 9216 B` : ''].filter(Boolean).join(', ')}).` : ''}
    ${pr.cut ? `${int(pr.cut)} packet${pr.cut === 1 ? ' was' : 's were'} cut short in the capture and filled up to the real length.` : ''}
    ${short.length ? `Not everything was sent: ${short.map((d) => `port ${d.from}: ${int(d.sent)} of ${int(d.expected)}`).join(', ')}.` : ''}
    ${ds.some((d) => d.extra) ? 'More packets arrived than were sent in some direction: the device\'s own traffic (LLDP, spanning tree, ARP) or flooding.' : ''}
    Delay is not measured when replaying a file.</p>`;
}

function failoverSection(p, r, samples) {
  const ms = (v) => v == null ? '–' : v >= 1000 ? `${num(v / 1000, 2)} s` : `${num(v, v < 10 ? 2 : 1)} ms`;
  const ds = r.directions || [];
  let o = `<table><thead><tr><th>Direction</th><th class="n">Traffic stopped</th><th class="n">Sent</th><th class="n">Lost</th><th class="n">Lost before the failover</th><th>Gaps (seconds into the test: length)</th></tr></thead><tbody>
    ${ds.map((d) => `<tr class="${d.recovered ? '' : 'worse'}"><td>Port ${d.from} → ${d.to}</td><td class="n"><b>${ms(d.outage_ms)}</b></td><td class="n">${int(d.sent)}</td><td class="n">${int(d.lost)}${d.extra ? ` (+${int(d.extra)} extra)` : ''}</td>
      <td class="n">${int(d.warm_lost || 0)}</td><td>${(d.windows || []).map((w) => `${num(w.start, 0)} s: ${ms(w.ms)}${w.end == null ? ' (never came back)' : ''}`).join(', ') || '–'}</td></tr>`).join('')}</tbody></table>
    <p class="note">Each lost packet counts as ${num(1000 / p.pps, 3)} ms without traffic (${int(p.pps)} packets per second). The gap times are accurate to about one second; the lengths to one packet.</p>`;
  if (samples && samples.length) {
    const tx = txPorts(p);
    o += '<h3>Packets per second received</h3>' + lineChart(tx.map((q, i) => ({color: ['#2b5fd9', '#e07b00', '#1f8a46', '#7b4bd6'][i % 4], label: `Port ${q} → ${q ^ 1}`,
      pts: samples.map((s) => [s.t, (s['rxp' + (q ^ 1)] || 0) / 1000])})), 'kpps');
    if (samples.some((s) => tx.some((q) => s['lat' + q] != null)))
      o += '<h3>Delay</h3>' + lineChart(tx.map((q, i) => ({color: ['#2b5fd9', '#e07b00', '#1f8a46', '#7b4bd6'][i % 4], label: `Average delay, port ${q} → ${q ^ 1}`,
        pts: samples.filter((s) => s['lat' + q] != null).map((s) => [s.t, s['lat' + q]])})), 'µs');
  }
  return o;
}

function ySection(p, r) {
  const W = (ds, k, lo) => { const v = (ds || []).map((d) => d[k]).filter((x) => x != null); return v.length ? (lo ? Math.min(...v) : Math.max(...v)) : null; };
  const mb = (v) => v == null ? '–' : v >= 1000 ? num(v / 1000, 3) + ' Gbit/s' : num(v, 3) + ' Mbit/s';
  const ok = (x) => x.pass ? '<b class="btxt">pass</b>' : `<b class="wtxt">fail</b>: ${esc((x.why || []).join('; '))}`;
  let o = `<h3>Service configuration test</h3><p class="note">Each service alone, step by step. Worst direction shown.</p><table><thead><tr><th>Service</th><th>Step</th><th class="n">Sent</th><th class="n">Received</th>
    <th class="n">Frame loss</th><th class="n">Delay avg</th><th class="n">Delay variation</th><th>Result</th></tr></thead><tbody>
    ${(r.config || []).map((x) => `<tr class="${x.pass ? '' : 'worse'}"><td>${esc(x.name)}</td><td>${esc(x.label)}</td><td class="n">${mb(x.mbps)}</td><td class="n">${mb(W(x.dirs, 'ir_rx', true))}</td>
      <td class="n">${pct(W(x.dirs, 'flr'))}</td><td class="n">${us(W(x.dirs, 'ftd'))}</td><td class="n">${us(W(x.dirs, 'fdv'))}</td><td>${ok(x)}</td></tr>`).join('')}</tbody></table>`;
  if (r.perf) {
    o += `<h3>Service performance test</h3><p class="note">All services together at their CIR for ${secs(r.perf.secs)}. Loss, delay and availability per service come from its timestamped packets (up to 10,000 per second per service and sending port).
      A second with more than half the packets lost is severely errored; 10 of them in a row make the service unavailable until 10 good seconds in a row (ITU-T Y.1563).</p>
      <table><thead><tr><th>Service</th><th class="n">Frame loss</th><th class="n">Delay avg</th><th class="n">Delay variation</th><th class="n">Available</th><th class="n">Unavailable</th><th>Result</th></tr></thead><tbody>
      ${r.perf.services.map((x) => `<tr class="${x.pass ? '' : 'worse'}"><td>${esc(x.name)}</td><td class="n">${pct(W(x.dirs, 'flr'))}</td><td class="n">${us(W(x.dirs, 'ftd'))}</td>
        <td class="n">${us(W(x.dirs, 'fdv'))}</td><td class="n">${W(x.dirs, 'avail', true) == null ? '–' : num(W(x.dirs, 'avail', true), 3) + ' %'}</td>
        <td class="n">${secs(W(x.dirs, 'unavailable_s') || 0)}</td><td>${ok(x)}</td></tr>`).join('')}</tbody></table>`;
  }
  return o + '<p class="note">Delay variation (FDV) = the delay 99.9 % of packets stayed within, minus the lowest delay (ITU-T Y.1541).</p>';
}

function qosSection(p, r, samples) {
  const worst = (c, f) => { const v = (c.per_dir || []).map(f).filter((x) => x != null); return v.length ? Math.max(...v) : null; };
  let o = `<h3>Per traffic class</h3><table><thead><tr><th>Class</th><th class="n">DSCP</th><th class="n">Share</th><th class="n">Lost</th><th class="n">Delay min / avg / max</th><th class="n">99 % / 99.9 % within</th><th class="n">Jitter</th></tr></thead><tbody>
    ${(r.classes || []).map((c) => { const L = (f) => worst(c, (x) => x.latency && x.latency[f]);
      const loss = worst(c, (x) => x.loss_pct), bad = c.priority && loss != null && loss > (p.max_loss_pct || 0);
      return `<tr class="${bad ? 'worse' : ''}"><td>${esc(c.name)}${c.priority ? ' <b class="btxt">priority</b>' : ''}</td><td class="n">${c.dscp}</td><td class="n">${c.rate} %</td>
        <td class="n">${loss == null ? '–' : pct(loss)}</td><td class="n">${us(L('min'))} / ${us(L('avg'))} / ${us(L('max'))}</td>
        <td class="n">${us(L('p99'))} / ${us(L('p999'))}</td><td class="n">${us(L('jitter'))}</td></tr>`; }).join('')}</tbody></table>
    <p class="note">Loss and delay per class are measured on its timestamped packets: up to 10,000 per second per class and sending port, sent with the class's DSCP and through the same queues.</p>
    <h3>All traffic</h3>`;
  o += stlSection(p, {directions: r.directions || []}, samples);
  if (samples && samples.length && (r.classes || []).length) {
    const tx = txPorts(p), cols = ['#c62828', '#7b4bd6', '#1f8a46', '#e07b00'];
    o += '<h3>Delay per class</h3>' + lineChart((r.classes || []).map((c, ci) => ({color: cols[ci % 4], label: c.name,
      pts: samples.filter((s) => tx.some((q) => s[`q${ci}_${q}`] != null)).map((s) => [s.t, Math.max(...tx.map((q) => s[`q${ci}_${q}`] || 0))])})), 'µs');
  }
  return o;
}

function sweepSection(p, r) {
  const rows = r.rows || [];
  const fixed = p.method === 'fixed';
  const label = (x) => ({pass: fixed ? 'No loss' : x.best && x.best.rate >= 99.5 ? 'Full line rate' : 'Limit found', unconfirmed: 'Not stable over the longer check', loss: 'Loss', blocked: 'Nothing got through', stopped: 'Stopped', running: 'Not finished'}[x.status] || x.status);
  const hasLat = rows.some((x) => x.best && x.best.lat_avg != null);
  return barChart(rows) + `<table><thead><tr><th>Packet size</th><th class="n">${fixed ? 'Speed' : 'Highest speed without loss'}</th><th class="n">Gbit/s</th><th class="n">Million packets/s</th>
    <th class="n">Line rate Gbit/s</th>${hasLat ? '<th class="n">Delay avg / max</th>' : ''}<th>Result</th></tr></thead><tbody>
    ${rows.map((x) => { const b = x.best || {}; return `<tr><td>${x.size} B</td><td class="n">${x.best ? num(b.rate, 2) + ' %' : '–'}</td><td class="n">${x.best ? g(b.gbps) : '–'}</td>
      <td class="n">${x.best ? num(b.mpps, 3) : '–'}</td><td class="n">${num(x.line_gbps, 2)}</td>${hasLat ? `<td class="n">${x.best && b.lat_avg != null ? `${us(b.lat_avg)} / ${us(b.lat_max)}` : '–'}</td>` : ''}
      <td>${esc(label(x))}${x.trials ? `<br><span class="note">${x.trials.length} step${x.trials.length === 1 ? '' : 's'}</span>` : ''}</td></tr>`; }).join('')}
    </tbody></table><p class="note">Gbit/s and packets/s are totals over all sending ports. Line rate counts the 20 bytes of preamble and gap per packet that the cable carries but the device never sees.</p>`;
}

const APP_NAMES = {web: 'Web browsing (HTTP)', webapp: 'Web downloads and uploads', https: 'Encrypted web (HTTPS)', mail: 'E-mail (SMTP, POP3)', exchange: 'Microsoft Exchange',
  oracle: 'Oracle database', citrix: 'Citrix remote desktop', dns: 'DNS lookups', voice: 'Voice calls (SIP and RTP)', video: 'Video calls', streaming: 'Video streaming control (RTSP)'};
function astfSection(p, r, samples) {
  const need = p.success_pct || 99.9;
  let o = '';
  if ((r.apps || []).length) {
    o += `<h3>Per application</h3><table class="apps"><thead><tr><th>Application</th><th class="n">Connections tried</th><th class="n">Worked</th><th class="n">Failed</th><th class="n">Resent TCP packets</th><th class="n">Data lost</th><th class="n">Average speed</th><th>Result</th></tr></thead><tbody>
      ${r.apps.map((a) => { const low = a.tried && a.success_pct != null && a.success_pct < need;
        return `<tr class="${low ? 'worse' : ''}"><td>${esc(a.name)}</td><td class="n">${int(a.tried)}</td><td class="n">${a.success_pct == null ? '–' : num(a.success_pct, 3) + ' %'}</td><td class="n">${int(a.failed)}</td>
          <td class="n">${int(a.retransmits)}</td><td class="n">${a.lost_bytes ? num(a.lost_bytes / 1e6, 2) + ' MB' : '0'}</td><td class="n">${g(a.gbps * 1e9)} Gbit/s</td>
          <td>${!a.tried ? 'None started' : low ? `<span class="wtxt">✖ below ${need} %</span>` : '<span class="btxt">✔</span>'}</td></tr>`; }).join('')}</tbody></table>
      <p class="note">TCP: <i>worked</i> means the connection was set up. UDP (DNS, voice, video): the first packet reached the server side. <i>Data lost</i> is data one side sent that the other did not receive; a little is normal for transfers still running when the test stopped. Connections still open when the test ended are not counted as failed.</p>
      <h3>All applications together</h3>`;
  }
  o += `<table class="kv"><tbody>
    <tr><th>Connections started</th><td>${int(r.attempted)}</td></tr>
    <tr><th>Connections completed</th><td>${int(r.completed)} (${r.attempted ? num(100 * r.completed / r.attempted, 3) : 0} %)</td></tr>
    <tr><th>Connections failed or dropped</th><td>${int(r.dropped)}</td></tr>
    <tr><th>New connections per second, reached / asked</th><td>${int(r.avg_cps)} / ${int(p.cps)}</td></tr>
    <tr><th>Most open connections at once</th><td>${int(r.peak_flows)}</td></tr>
    <tr><th>Throughput clients → servers / back</th><td>${g(r.avg_up_bps)} / ${g(r.avg_down_bps)} Gbit/s</td></tr>
    <tr><th>Resent TCP packets / TCP timeouts</th><td>${int(r.retransmits)} / ${int(r.timeouts)}</td></tr></tbody></table>`;
  if ((r.per_pair || []).length > 1) o += `<table><thead><tr><th>Port pair</th><th class="n">Clients → servers</th><th class="n">Servers → clients</th></tr></thead><tbody>
    ${r.per_pair.map((x) => `<tr><td>Pair ${x.pair + 1} (ports ${2 * x.pair} ↔ ${2 * x.pair + 1})</td><td class="n">${g(x.up_bps)} Gbit/s</td><td class="n">${g(x.down_bps)} Gbit/s</td></tr>`).join('')}</tbody></table>`;
  if ((r.errors || []).length) o += `<h3>Problems reported by TRex</h3><table><tbody>${r.errors.map((e) => `<tr><td>${esc(e.name)} (${esc(e.side)})${e.minor ? ' <span class="muted">(harmless, does not fail the test)</span>' : ''}</td><td class="n">${int(e.count)}</td></tr>`).join('')}</tbody></table>`;
  if (samples && samples.length) {
    const cl = (p.pairs || [0]).map((k) => 2 * k), sv = cl.map((x) => x + 1);
    o += lineChart([{color: '#2b5fd9', label: 'New connections per second', pts: samples.map((s) => [s.t, s.cps || 0])}], 'conn/s');
    o += lineChart([{color: '#2b5fd9', label: 'Clients → servers', pts: samples.map((s) => [s.t, cl.reduce((a, q) => a + (s['tx' + q] || 0), 0) / 1e9])},
      {color: '#e07b00', label: 'Servers → clients', pts: samples.map((s) => [s.t, sv.reduce((a, q) => a + (s['tx' + q] || 0), 0) / 1e9])}], 'Gbit/s');
  }
  return o;
}

function cpsSection(p, r, samples) {
  const tr = r.trials || [];
  let o = `<table class="kv"><tbody><tr><th>Most new connections per second</th><td><b>${r.best_cps ? int(r.best_cps) + '/s' : '–'}</b></td></tr>
    ${r.first_fail ? `<tr><th>First rate that failed</th><td>${int(r.first_fail)}/s</td></tr>` : ''}
    <tr><th>What stopped the search</th><td>${esc({device: 'The device: connections started failing', tester: 'TRex itself could not go faster', max: 'The highest rate to try was reached'}[r.limited_by] || 'Stopped early')}</td></tr></tbody></table>`;
  o += `<table><thead><tr><th>Step</th><th class="n">Rate tried</th><th class="n">Reached</th><th class="n">Tried</th><th class="n">Completed</th><th class="n">Succeeded</th><th>Result</th></tr></thead><tbody>
    ${tr.map((x, i) => `<tr><td>${i + 1}</td><td class="n">${int(x.cps)}/s</td><td class="n">${int(x.reached_cps)}/s</td><td class="n">${int(x.attempted)}</td><td class="n">${int(x.completed)}</td>
      <td class="n">${num(x.success_pct, 3)} %</td><td>${x.tester_limited ? 'TRex limit' : x.passed ? 'OK' : 'Failed'}</td></tr>`).join('')}</tbody></table>`;
  if (samples && samples.length) o += lineChart([{color: '#2b5fd9', label: 'New connections per second', pts: samples.map((s) => [s.t, s.cps || 0])}], 'conn/s');
  return o;
}
function concSection(p, r, samples) {
  let o = `<table class="kv"><tbody><tr><th>Most open connections at once</th><td><b>${int(r.peak_open)}</b></td></tr>
    <tr><th>Connections tried / completed</th><td>${int(r.attempted)} / ${int(r.completed)}</td></tr>
    ${r.fail_at ? `<tr><th>New connections started failing</th><td>after ${secs(r.fail_at.t)}, with about ${int(r.fail_at.est)} open</td></tr>` : ''}
    <tr><th>Dropped connections</th><td>${int(r.drops)}</td></tr>
    <tr><th>What limited the result</th><td>${esc({device: 'The device', tester: 'TRex ran out of room for connections', target: 'Nothing: the device held every connection tried'}[r.limited_by] || '')}</td></tr></tbody></table>`;
  if (samples && samples.length) o += lineChart([{color: '#2b5fd9', label: 'Open connections (fully set up)', pts: samples.map((s) => [s.t, s.est || 0])}], 'open');
  return o;
}

const hm = (s) => s >= 3600 ? `${Math.floor(s / 3600)} h ${String(Math.floor(s % 3600 / 60)).padStart(2, '0')} min` : secs(s);
function soakSection(p, r, sk, started) {
  const sm = (r || {}).soak || {}, ms = sk.minutes || [], evs = sk.events || [], conn = p.traffic === 'connections';
  const when = (t) => new Date(t * 1000).toLocaleString('en-GB', {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
  let o = `<table class="kv"><tbody>
    <tr><th>Minutes checked</th><td>${int(sm.minutes || 0)} (${hm((sm.minutes || 0) * 60)})</td></tr>
    <tr><th>Minutes with a problem</th><td><b>${int(sm.problem_minutes || 0)}</b></td></tr>
    <tr><th>Link drops</th><td>${int(sm.link_drops || 0)}</td></tr>`;
  if (conn) o += `<tr><th>Connections tried / completed</th><td>${int(sm.att || 0)} / ${int(sm.conn || 0)}${sm.att ? ` (${num(100 * sm.conn / sm.att, 4)} %)` : ''}</td></tr>
    <tr><th>Most open connections</th><td>${int(sm.peak_flows || 0)}</td></tr>`;
  else o += `<tr><th>Packets sent / lost</th><td>${int(sm.sent || 0)} / ${int(sm.lost || 0)}${sm.sent ? ` (${num(100 * sm.lost / sm.sent, 6)} %)` : ''}</td></tr>
    <tr><th>Average speed received</th><td>${num((sm.avg_rx_bps || 0) / 1e9, 3)} Gbit/s (lowest minute ${num((sm.min_rx_bps || 0) / 1e9, 3)})</td></tr>
    ${sm.avg_rx_pps != null ? `<tr><th>Average packets per second received</th><td>${pps(sm.avg_rx_pps)} (lowest minute ${pps(sm.min_rx_pps)})</td></tr>` : ''}
    ${sm.lat_max ? `<tr><th>Delay</th><td>worst minute average ${num(sm.lat_avg_worst, 1)} µs, highest single packet ${num(sm.lat_max, 1)} µs</td></tr>` : ''}`;
  o += '</tbody></table>';
  if (ms.length) {
    const W = 900, H = 220, L = 54, R = 12, T = 10, B = 30, val = (m) => conn ? (m.cps || 0) : m.rx / 1e9;
    const xmax = Math.max(60, ...ms.map((m) => m.end || m.t + 60)), ymax = niceMax(Math.max(...ms.map(val), 0) * 1.08);
    const X = (x) => L + (W - L - R) * x / xmax, Y = (y) => T + (H - T - B) * (1 - y / ymax), bw = Math.max(0.6, (W - L - R) * 60 / xmax - 0.3);
    o += `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img">`;
    for (let i = 0; i <= 4; i++) { const y = ymax * i / 4; o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 6}" y="${Y(y) + 4}" font-size="11" text-anchor="end" fill="#5b6475">${num(y, 2)}</text>`; }
    for (let i = 0; i <= 6; i++) { const x = xmax * i / 6; o += `<text x="${X(x)}" y="${H - 10}" font-size="11" text-anchor="middle" fill="#5b6475">${hm(x)}</text>`; }
    o += `<text x="12" y="${T + (H - B) / 2}" font-size="11" fill="#5b6475" transform="rotate(-90 12 ${T + (H - B) / 2})" text-anchor="middle">${conn ? 'conn/s' : 'Gbit/s'}</text>`;
    ms.forEach((m) => {
      o += m.bad && m.bad.length ? `<rect x="${X(m.t)}" y="${T}" width="${bw}" height="${H - T - B}" fill="#d64545" opacity=".85"/>`
        : `<rect x="${X(m.t)}" y="${Y(val(m))}" width="${bw}" height="${Y(0) - Y(val(m))}" fill="#2b5fd9"/>`;
    });
    o += `</svg><div class="legend"><span><i style="border-color:#2b5fd9"></i>${conn ? 'New connections per second' : 'Gbit/s received'}, minute average</span><span><i style="border-color:#d64545"></i>Minute with a problem</span></div>`;
  }
  o += '<h3>What happened</h3>';
  o += evs.length ? `<table><thead><tr><th>Time</th><th>After</th><th>Event</th></tr></thead><tbody>${evs.map((e) => `<tr><td>${when(e.t)}</td><td>${hm(e.at)}</td><td>${esc(e.text)}</td></tr>`).join('')}</tbody></table>`
    : '<p class="note">Nothing: no loss, no link drops and no failing connections during the whole test.</p>';
  return o;
}

function burstSection(p, r) {
  const rows = (r.rows || []).filter((x) => 'max_frames' in x);
  const msf = (x) => x >= 1 ? `${num(x, 2)} ms` : `${num(x * 1000, 0)} µs`;
  const kbf = (b) => b >= 1048576 ? `${num(b / 1048576, 2)} MB` : `${num(b / 1024, 1)} KB`;
  let o = `<table><thead><tr><th>Packet size</th><th class="n">Longest burst without loss</th><th class="n">Length at line rate</th><th class="n">Forwards at (overloaded)</th><th class="n">Estimated buffer</th></tr></thead><tbody>
    ${rows.map((x) => `<tr><td>${x.size} B</td><td class="n">${x.cap_reached ? '≥ ' : ''}${int(x.max_frames)} packets</td><td class="n">${x.cap_reached ? '≥ ' : ''}${msf(x.max_ms)}</td>
      <td class="n">${x.drain_pct != null ? `${num(x.drain_pct, 1)} % (${num(x.forward_gbps, 2)} Gbit/s)` : x.cap_reached ? 'full line rate' : '–'}</td>
      <td class="n">${x.buffer_bytes != null ? 'about ' + kbf(x.buffer_bytes) : x.cap_reached ? 'not needed / larger' : '–'}</td></tr>`).join('')}</tbody></table>`;
  if (rows.some((x) => x.tx_pct != null && x.tx_pct < 95)) o += '<p class="note">For some sizes TRex could not send at full line rate, so those bursts were gentler than intended and the real limit may be lower.</p>';
  o += `<p class="note">Each burst is sent at full line rate and passes only if not one packet is lost in any repeat. "Forwards at" comes from one long burst far beyond the limit. Estimated buffer = longest burst × the share the device could not forward at once × packet size. A device that forwards at full line rate (most switches, one port to one port) needs no buffer and passes every burst.</p>`;
  const tr = (r.rows || []).flatMap((x) => x.trials.map((y) => ({size: x.size, ...y, msv: y.frames / x.line_pps * 1000})));
  if (tr.length) o += `<details><summary>All ${tr.length} bursts</summary><table><thead><tr><th>Size</th><th class="n">Packets</th><th class="n">Length</th><th class="n">Lost</th><th>Result</th></tr></thead><tbody>
    ${tr.map((y) => `<tr><td>${y.size} B</td><td class="n">${int(y.frames)}</td><td class="n">${msf(y.msv)}</td><td class="n">${int(y.lost)}</td><td>${y.passed ? 'no loss' : 'loss'}</td></tr>`).join('')}</tbody></table></details>`;
  return o;
}

function vlanSection(p, r) {
  if (!r || !r.rows) return '<p class="note">Stopped before a result.</p>';
  const B = {pass: ['pass', '✓'], warn: ['warn', '!'], fail: ['fail', '✖']};
  const where = (x) => [...(x.elsewhere || []), ...(x.back || [])].map((e) => `${int(e.count)} at port ${e.port} (${esc(e.as)})`).join(', ');
  let o = `<table><thead><tr><th>VLAN</th><th>Direction</th><th>Should</th><th>Sent</th><th>Arrived as expected</th><th>Arrived elsewhere</th><th>Result</th></tr></thead><tbody>
    ${r.rows.map((x) => `<tr><td>${x.vlan || 'untagged'}</td><td>port ${x.tx} → ${x.rx}</td><td>${x.expect === 'pass' ? 'get through' : 'be blocked'}</td><td>${int(x.sent)}</td>
      <td>${x.expect === 'pass' ? int(x.arrived) + (x.untagged ? ` + ${int(x.untagged)} untagged` : '') : '–'}</td>
      <td>${where(x) || (x.expect === 'block' && (x.arrived || x.untagged) ? `${int(x.arrived + x.untagged)} at port ${x.rx}` : '–')}</td>
      <td><span class="badge ${B[x.status][0]}">${B[x.status][1]}</span> ${esc(x.text)}</td></tr>`).join('')}
    ${(r.hop || []).map((h) => `<tr><td>${h.native} / ${h.target}</td><td>port ${h.tx} → ${h.rx}</td><td>be blocked (double tag)</td><td>${int(h.sent)}</td><td>–</td>
      <td>${h.hopped ? `${int(h.hopped)} in VLAN ${h.target}` : '–'}</td><td><span class="badge ${B[h.status][0]}">${B[h.status][1]}</span> ${esc(h.text)}</td></tr>`).join('')}</tbody></table>
    <p class="note">Every frame carries a mark with its sending port and VLAN, so a frame that comes out with another VLAN tag than it went in is counted as a leak.
      Frames are sent slowly (a few dozen per second), so this checks the switch's configuration, not its speed.</p>`;
  const hopFix = (r.problems || []).find((x) => x.title.startsWith('VLAN hopping'));
  if (hopFix) o += `<p class="note"><b>VLAN hopping:</b> ${esc(hopFix.text)}</p>`;
  if ((r.other || []).length) {
    o += `<h3>Other frames the switch sent</h3><table><thead><tr><th>What</th><th>Frames</th><th>At port</th></tr></thead><tbody>
      ${r.other.map((x) => `<tr><td>${esc(x.text)}</td><td>${int(x.count)}</td><td>${(x.ports || []).join(', ')}</td></tr>`).join('')}</tbody></table>`;
  }
  if (r.capture) o += `<p class="noprint"><a href="/api/results/${encodeURIComponent(window.REC_ID || '')}/capture.pcap">Download the capture</a> (${int(r.capture.count)} frames, pcap for Wireshark).</p>`;
  return o;
}
function macSection(p, r) {
  const tr = r.trials || [], rate = p.what === 'rate';
  let o = '';
  if (!r.stopped && 'first_fail' in r) {
    o += `<table class="kv"><tbody>` + (rate
      ? `<tr><th>Learning rate</th><td>${r.cap_reached ? '≥ ' : ''}${int(r.rate)} new addresses per second${r.rate ? ` (all ${int(r.addrs)} learned)` : ''}</td></tr>
         ${r.first_fail ? `<tr><th>First rate that missed addresses</th><td>${int(r.first_fail)} per second: ${int(r.learned_at_fail)} of ${int(r.addrs)} learned</td></tr>` : ''}`
      : `<tr><th>Table size</th><td>${r.cap_reached ? '≥ ' : 'about '}${int(r.capacity)} addresses (every one learned)</td></tr>
         ${r.first_fail ? `<tr><th>First count not fully learned</th><td>${int(r.first_fail)} addresses</td></tr>` : ''}
         ${r.most_learned > r.capacity ? `<tr><th>Most held at once</th><td>${int(r.most_learned)} addresses</td></tr>` : ''}`) + '</tbody></table>';
  }
  if (r.control) o += `<p class="note">Flooding check before the test: ${int(r.control.flooded)} of ${int(r.control.sent)} frames to unknown addresses were flooded, so the method works on this switch.</p>`;
  o += `<p class="note">How it works: port ${p.learn_port} sends frames from many new source addresses, so the switch learns them on that port. Then port ${p.learn_port} sends one frame to each of those addresses.
    The switch drops a frame whose destination it learned on the port the frame came in on, and floods a frame for an address it does not know, so every frame arriving at port ${p.flood_port} is an address the switch did not learn.
    A step passes only if all addresses were learned. Before each step that needs it, the test waits until the switch has forgotten the previous addresses${r.cleanup_s ? `, and at the end it waited ${secs(r.cleanup_s)} so the switch's table is empty again` : ''}.</p>`;
  if (tr.length) o += `<table><thead><tr><th>Step</th><th class="n">Addresses</th><th class="n">Learning rate</th><th class="n">Learned</th><th class="n">Not learned</th><th>Result</th></tr></thead><tbody>
    ${tr.map((x, i) => `<tr><td>${i + 1}</td><td class="n">${int(x.n)}</td><td class="n">${int(x.rate)}/s</td><td class="n">${int(x.learned)}</td><td class="n">${int(x.flooded)}</td>
      <td>${x.passed ? 'all learned' : x.learn_sent < x.n || x.probe_sent < x.n ? 'not all frames were sent' : 'missed addresses'}${x.waited ? ` <span class="note">(waited ${secs(x.waited)} first)</span>` : ''}</td></tr>`).join('')}</tbody></table>`;
  return o;
}

function resultSection(kind, p, r, samples, error) {
  if (error) return `<p class="err" style="text-align:left;padding:0">${esc(error)}</p>`;
  if (!r) return '<p class="note">No result was recorded.</p>';
  return testerSection(r) + (kind === 'gtpu' ? gtpSection(p, r) : kind === 'nat64' ? natSection(p, r) : kind === 'overlay' ? ovlSection(p, r) : kind === 'emu' ? emuSection(p, r) : kind === 'gtpmtu' ? mtuSection(p, r) : kind === 'routing' ? routeSection(p, r) : kind === 'rfc9411' ? sbSection(p, r) : kind === 'rfc2544' ? rfcSection(p, r) : kind === 'failover' ? failoverSection(p, r, samples) : kind === 'replay' ? replaySection(p, r, samples) : kind === 'qos' ? qosSection(p, r, samples) : kind === 'y1564' ? ySection(p, r) : kind === 'mac' ? macSection(p, r) : kind === 'vlan' ? vlanSection(p, r) : kind === 'stl' ? stlSection(p, r, samples) : kind === 'sweep' ? sweepSection(p, r) : kind === 'astf' ? astfSection(p, r, samples)
    : kind === 'burst' ? burstSection(p, r) : kind === 'cpsmax' ? cpsSection(p, r, samples) : kind === 'concmax' ? concSection(p, r, samples) : '');
}

function portsSection(rec) {
  const ps = rec.ports || [];
  if (!ps.length) return '';
  return `<table><thead><tr><th>TRex port</th><th>Card</th><th>PCI / Linux name</th><th>Link</th><th>Device type</th><th>Addresses</th></tr></thead><tbody>
    ${ps.map((x) => { const h = x.hw || {}, c = x.cfg || {}; return `<tr><td>Port ${x.port}</td><td>${esc(h.model || '')}${h.firmware ? `<br><span class="note">firmware ${esc(h.firmware)}</span>` : ''}</td>
      <td>${esc(h.pci || '')}${h.linux_name ? ` / ${esc(h.linux_name)}` : ''}</td><td>${x.speed ? x.speed + ' Gbit/s' : 'down'}</td>
      <td>${c.mode === 'L3' ? 'Router / firewall (L3)' : 'Switch / bridge (L2)'}</td>
      <td>${esc(c.ip)}${c.mode === 'L3' ? ` via ${esc(c.gw)}` : c.dst_mac ? ` → ${esc(c.dst_mac)}` : ''}</td></tr>`; }).join('')}</tbody></table>`;
}

function metricsTable(m, rec) {
  if (!m || !m.length) return '';
  const can = rec && rec.device;
  return `<table class="keys"><thead><tr><th>Key number</th><th class="n">Value</th>${rec ? '<th class="noprint"></th>' : ''}</tr></thead><tbody>
    ${m.map(([l, v, u, better], i) => `<tr><td>${esc(l)}</td><td class="n">${esc(num(v, 4))} ${esc(u)}</td>${rec ? `<td class="noprint r">${
      typeof v === 'number' && ['higher', 'lower'].includes(better)
        ? (can ? `<a href="#" class="settgt" data-i="${i}">Set target</a>` : '<span class="note" title="Give the device a name at the top first">Set target</span>') : ''}</td>` : ''}</tr>
      <tr class="tgtform" id="tf${i}" hidden><td colspan="3"></td></tr>`).join('')}</tbody></table>`;
}
const tgtVal = (c) => `${num(c.value, 4)}${c.unit === '%' ? ' %' : c.unit ? ' ' + c.unit : ''}`;
function targetsSection(rec) {
  if (!rec.device) return '';
  const tg = rec.targets || [];
  if (!tg.length) return `<p class="note noprint">No targets for ${esc(rec.device)} cover this test yet. Use <b>Set target</b> next to a key number below, for example "throughput at least 10 Gbit/s", and every later result is checked against it.</p>`;
  const miss = tg.filter((c) => !c.ok);
  const head = miss.length ? `<div class="regress worse"><b>✖ Misses ${miss.length} of ${tg.length} target${tg.length > 1 ? 's' : ''}</b> set for ${esc(rec.device)}.</div>`
    : `<div class="regress better"><b>✔ Meets ${tg.length > 1 ? `all ${tg.length} targets` : 'the target'}</b> set for ${esc(rec.device)}.</div>`;
  return `<h2>Targets for this device</h2>${head}
    <table><thead><tr><th>Key number</th><th class="n">Target</th><th class="n">This test</th><th>Result</th><th class="noprint"></th></tr></thead><tbody>
    ${tg.map((c) => `<tr class="${c.ok ? '' : 'worse'}"><td>${esc(c.label)}${c.this_test ? '' : ' <span class="note">(every test)</span>'}</td>
      <td class="n">${c.op === 'min' ? 'at least' : 'at most'} ${esc(tgtVal(c))}</td>
      <td class="n">${esc(num(c.actual, 4))}${c.unit === '%' ? ' %' : c.unit ? ' ' + esc(c.unit) : ''}</td>
      <td>${c.ok ? '<b class="btxt">✔ met</b>' : `<b class="wtxt">✖ missed</b>${c.gap_pct != null && c.unit !== '%' && Math.abs(c.gap_pct) < 1000 ? ` <span class="note">by ${num(Math.abs(c.gap_pct), 1)} %</span>` : ''}`}</td>
      <td class="noprint r"><a href="#" class="deltgt" data-id="${esc(c.id)}">Remove</a></td></tr>`).join('')}</tbody></table>`;
}
let roCache = null;
async function readOnly() {
  if (roCache === null) { try { roCache = (await get('/api/me')).role === 'viewer'; } catch (x) { roCache = false; } }
  return roCache;
}
async function post(path, body) {
  const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body || {})});
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}
function wireTargets(rec) {
  const m = (rec.summary || {}).metrics || [];
  document.querySelectorAll('.settgt').forEach((a) => a.onclick = (ev) => {
    ev.preventDefault();
    const i = +a.dataset.i, [label, v, unit, better] = m[i], row = $('#tf' + i);
    const have = (rec.targets || []).find((c) => c.label === label);
    row.hidden = false;
    row.firstElementChild.innerHTML = `<div class="tform">
      <b>${esc(label)}</b> should be
      <select class="op"><option value="min">at least</option><option value="max">at most</option></select>
      <input class="val" type="number" step="any" value="${esc(have ? have.value : +(+v).toPrecision(4))}"> ${esc(unit)}
      <span class="scope">for <label><input type="radio" name="sc${i}" value="1" checked> this test only</label>
      <label><input type="radio" name="sc${i}" value="0"> every test of ${esc(rec.device)} that has this number</label></span>
      <button class="primary sv">Save target</button> <a href="#" class="cx">Cancel</a> <span class="err2"></span></div>`;
    $('.op', row).value = have ? have.op : (better === 'higher' ? 'min' : 'max');
    if (have && !have.this_test) $(`input[value="0"]`, row).checked = true;
    $('.cx', row).onclick = (e) => { e.preventDefault(); row.hidden = true; };
    $('.sv', row).onclick = async () => {
      try {
        await post('/api/targets', {device: rec.device, label, unit, op: $('.op', row).value, value: $('.val', row).value,
          this_test: $(`input[name="sc${i}"]:checked`, row).value === '1', kind: rec.kind, title: rec.title});
        await showOne(rec.id);
      } catch (x) { $('.err2', row).textContent = x.message; }
    };
  });
  document.querySelectorAll('.deltgt').forEach((a) => a.onclick = async (ev) => {
    ev.preventDefault();
    if (!confirm('Remove this target? It no longer applies to any test of this device.')) return;
    await post(`/api/targets/${encodeURIComponent(a.dataset.id)}/delete`);
    await showOne(rec.id);
  });
}

// ------------------------------------------------------------------ one result
// your logo, company name and footer line (set with "Logo and footer" in the toolbar)
let BR = {company: '', footer: '', logo: false, rev: 0};
const brandLine = (what) => `${esc(BR.company || 'TRex Traffic Tester')} · ${what}`;
const footLeft = (dflt) => BR.footer ? `${esc(BR.footer)}<br><small>${esc(dflt)}</small>` : esc(dflt);
function header(title, rec, sub) {
  const logo = BR.logo ? `<img class="rlogo" src="/api/branding/logo?v=${encodeURIComponent(BR.rev)}" alt="${esc(BR.company || 'Logo')}">` : '';
  return `<header class="rh${BR.logo ? ' haslogo' : ''}"><div>${logo}<div class="brand">${brandLine(rec ? 'test report' : 'comparison')}</div><h1>${esc(title)}</h1>${sub || ''}</div>
    <div class="meta">${rec ? `${esc(when(rec.started))}<br>Duration ${esc(secs((rec.ended || rec.started) - rec.started))}<br>Tester: ${esc(rec.host || '')}<br>Report ${esc(rec.id)}` : ''}</div></header>`;
}
function verdictBox(s) {
  const [ic, word] = ST[s.status] || ['?', s.status];
  return `<div class="verdict ${esc(s.status)}"><span class="ic">${ic}</span><div><b>${esc(word)}</b>${esc(s.headline || '')}</div></div>`;
}

async function showOne(id) {
  const rec = await get('/api/results/' + encodeURIComponent(id));
  window.REC_ID = rec.id;
  document.title = `${rec.device ? rec.device + ' – ' : ''}${KIND[rec.kind] || rec.kind} – ${when(rec.started)}`;
  const base = `/api/results/${encodeURIComponent(id)}`;
  $('#dlMenu').hidden = false;
  $('#dlJson').href = `${base}?download=1`;
  $('#dlNumbers').href = `${base}/numbers.csv`;
  const hasGraph = (rec.samples || []).length || (rec.kind === 'suite' && ((rec.result || {}).steps || []).some((s) => (s.samples || []).length));
  $('#dlGraph').hidden = !hasGraph; $('#dlGraph').href = `${base}/graph.csv`;
  $('#dlMinutes').hidden = !((rec.soak || {}).minutes || []).length; $('#dlMinutes').href = `${base}/minutes.csv`;
  pdfName = [rec.device, KIND[rec.kind] || rec.kind, localStamp(rec.started)]
    .filter(Boolean).join(' – ').replace(/[\\/:*?"<>|]+/g, '_');
  const p = rec.params || {}, r = rec.result || {};
  let o = header(KIND[rec.kind] || rec.kind, rec,
    `<div class="dev">Device tested: <input id="dev" value="${esc(rec.device || '')}" placeholder="(click to add the device name)" maxlength="200"></div>
     <div class="dev ver">Version: <input id="ver" value="${esc(rec.version || '')}" placeholder="(click to add firmware or software version)" maxlength="100"></div>`);
  o += verdictBox(rec.summary || {status: 'info'});
  o += targetsSection(rec);
  o += previousSection(rec);
  o += `<h2>What was tested</h2><p>${esc(rec.title || '')}</p>${settings(rec.kind, p)}`;
  if (rec.stopped_by_user) o += '<p class="note">The test was stopped by hand before it finished.</p>';
  o += `<h2>Test setup</h2>${portsSection(rec)}`;
  if (rec.kind === 'suite') {
    const steps = r.steps || [];
    o += `<h2>Steps</h2><table><thead><tr><th>#</th><th>Step</th><th>Result</th><th>Summary</th></tr></thead><tbody>
      ${steps.map((s, i) => `<tr><td>${i + 1}</td><td>${esc(s.name)}</td><td>${badge(s.status)}</td><td>${esc((s.summary || {}).headline || s.error || '')}</td></tr>`).join('')}</tbody></table>`;
    steps.forEach((s, i) => {
      if (['skipped', 'waiting'].includes(s.status)) return;
      o += `<div class="step"><h2>Step ${i + 1}: ${esc(s.name)} ${badge(s.status)}</h2>${settings(s.kind, s.params || {})}
        ${resultSection(s.kind, s.params || {}, s.result, s.samples, s.error)}</div>`;
    });
  } else {
    o += `<h2>Results</h2>${rec.kind === 'soak' && !rec.error ? soakSection(p, r, rec.soak || {}, rec.started) : resultSection(rec.kind, p, r, rec.samples, rec.error)}`;
  }
  o += captureSection(rec);
  o += `<h2>Key numbers</h2>${metricsTable((rec.summary || {}).metrics, rec) || '<p class="note">None.</p>'}`;
  o += `<h2>Notes <span class="savestate noprint" id="saveState"></span></h2>
    <textarea id="notes" placeholder="Add notes for this test: device configuration, cabling, what changed since the last test…">${esc(rec.notes || '')}</textarea>
    <div class="notesprint" id="notesPrint">${esc(rec.notes || '–')}</div>`;
  o += `<footer><span>${footLeft('TRex Traffic Tester on ' + (rec.host || ''))}</span><span>${esc(rec.id)}</span></footer>`;
  $('#page').innerHTML = o;
  tableCsv();
  if (await readOnly()) {
    document.body.classList.add('ro');
    ['#dev', '#ver', '#notes'].forEach((q) => { const el = $(q); if (el) el.readOnly = true; });
    return;
  }
  wireTargets(rec);
  let timer = null;
  const save = () => {
    clearTimeout(timer); $('#saveState').textContent = 'Saving…';
    timer = setTimeout(async () => {
      try {
        const r2 = await fetch('/api/results/' + encodeURIComponent(id), {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({device: $('#dev').value.trim(), version: $('#ver').value.trim(), notes: $('#notes').value})});
        if (!r2.ok) throw new Error((await r2.json()).error);
        $('#saveState').textContent = '✓ Saved';
      } catch (x) { $('#saveState').textContent = 'Could not save: ' + x.message; }
    }, 600);
    $('#notesPrint').textContent = $('#notes').value || '–';
  };
  $('#notes').addEventListener('input', save);
  $('#dev').addEventListener('input', save);
  $('#ver').addEventListener('input', save);
}

// the packet capture after a failed test: what happened to a few of its packets at a low rate
function captureSection(rec) {
  const c = rec.capture;
  if (!c) return '';
  if (c.error) return `<h2>Packet capture after the test</h2><p class="note">${esc(c.error)}</p>`;
  const ic = {ok: '✔', fail: '✖', warn: '!', info: 'i'}, cls = {ok: 'pass', fail: 'fail', warn: 'warn', info: 'info'};
  const vt = (c.variants || []).map((v) => `${int(v.size)} B${v.dscp ? `, DSCP ${v.dscp}` : ''}`).join(' and ');
  let o = `<h2>Packet capture after the test</h2>
    <p>The test failed, so right after it the tester sent ${int(c.per_dir)} of the test's own packets per direction (${esc(vt)}) again,
      slowly (${int(c.rate_pps)} packets per second), and captured everything sent and received on the test's ports.
      Loss that only happens at full speed does not show here; packets the device drops anyway, changes, sends to the wrong port or answers with an error do.</p>
    <ul class="findings">${(c.findings || []).map((x) => `<li class="${cls[x.status] || 'info'}"><span>${ic[x.status] || 'i'}</span><div><b>${esc(x.title)}</b>${x.text ? `<br>${esc(x.text)}` : ''}</div></li>`).join('')}</ul>`;
  if ((c.dirs || []).length) {
    o += `<table><thead><tr><th>Direction</th><th>Sent</th><th>Arrived at the right port</th><th>Arrived elsewhere</th><th>Changed on the way</th></tr></thead><tbody>
      ${c.dirs.map((d) => `<tr><td>Port ${d.tx} → ${d.rx}</td><td>${int(d.sent)}</td><td>${int(d.arrived)}</td>
        <td>${Object.entries(d.elsewhere || {}).map(([p, n]) => `${int(n)} at port ${esc(p)}`).join(', ') || '–'}</td>
        <td>${(d.changes || []).map((x) => esc(x.text.split(': ')[0])).join('; ') || (d.arrived ? 'Nothing' : '–')}</td></tr>`).join('')}</tbody></table>`;
  }
  if ((c.other || []).length) {
    o += `<h3>Other packets the device sent</h3><table><thead><tr><th>What</th><th>Packets</th><th>At port</th></tr></thead><tbody>
      ${c.other.map((x) => `<tr><td><span class="badge ${cls[x.status] || 'info'}">${x.status === 'info' ? 'normal' : x.status === 'warn' ? 'check' : 'problem'}</span> ${esc(x.text)}</td><td>${int(x.count)}</td><td>${(x.ports || []).join(', ')}</td></tr>`).join('')}</tbody></table>`;
  }
  o += `<p class="noprint"><a href="/api/results/${encodeURIComponent(rec.id)}/capture.pcap">Download the capture</a> (${int(c.count)} packets, pcap for Wireshark)${c.full ? '. The capture was full, so some packets are missing from it' : ''}.</p>`;
  if ((c.rows || []).length) {
    o += `<details class="noprint"><summary>The first ${c.rows.length} captured packets</summary><table class="caprows"><thead><tr><th>Time</th><th>Port</th><th></th><th>Bytes</th><th>Packet</th></tr></thead><tbody>
      ${c.rows.map((r) => `<tr><td>${(+r.t).toFixed(3)} s</td><td>${r.port}</td><td>${r.dir === 'rx' ? 'received' : 'sent'}</td><td>${int(r.len)}</td><td>${esc(r.info)}</td></tr>`).join('')}</tbody></table></details>`;
  }
  return o;
}
function previousSection(rec) {
  const pv = rec.previous;
  if (!rec.device) return '<p class="note noprint">Give the device a name above, and the next test of it is compared with this one.</p>';
  if (!pv) return '<p class="note">This is the first saved run of this test on this device, so there is nothing to compare with yet.</p>';
  const f = (v) => num(v, Math.abs(v) < 0.01 ? 6 : 3), u = (c) => c.unit === '%' ? ' %' : c.unit ? ' ' + c.unit : '';
  const word = {worse: '<b class="wtxt">▼ worse</b>', better: '<b class="btxt">▲ better</b>', same: '<span class="note">about the same</span>'};
  const vtxt = (pv.version || rec.version) && pv.version !== rec.version ? ` · version ${esc(pv.version || '?')} → ${esc(rec.version || '?')}` : '';
  const head = pv.worse.length ? `<div class="regress worse"><b>▼ Worse than the previous same test of this device</b> in ${pv.worse.length} of ${pv.changes.length} key numbers.</div>`
    : pv.better.length ? `<div class="regress better"><b>▲ Better than the previous same test of this device</b> in ${pv.better.length} key number${pv.better.length > 1 ? 's' : ''}, and nowhere worse.</div>`
    : '<div class="regress same"><b>= Same as the previous same test of this device</b> (no key number changed by more than 10 %).</div>';
  return `<h2>Compared with the previous test</h2>${head}
    <p>Previous run: ${esc(when(pv.started))}${vtxt} · <a href="/report?id=${encodeURIComponent(pv.id)}">its report</a> · <a href="/report?ids=${encodeURIComponent(pv.id)},${encodeURIComponent(rec.id)}">side by side</a> · <a href="/report?like=${encodeURIComponent(rec.id)}">all runs of this test</a>${(pv.version || rec.version) && pv.version !== rec.version ? ` · <a href="/versions?device=${encodeURIComponent(rec.device)}&a=${encodeURIComponent(pv.version || '')}&b=${encodeURIComponent(rec.version || '')}">all tests of these two versions</a>` : ''}</p>
    <table><thead><tr><th>Key number</th><th class="n">Previous</th><th class="n">This test</th><th class="n">Change</th><th></th></tr></thead><tbody>
    ${pv.changes.map((c) => `<tr class="${c.verdict}"><td>${esc(c.label)}</td><td class="n">${f(c.old)}${u(c)}</td><td class="n">${f(c.new)}${u(c)}</td>
      <td class="n">${c.pct != null ? `${c.pct > 0 ? '+' : ''}${num(c.pct, 1)} %` : '–'}</td><td>${word[c.verdict]}</td></tr>`).join('')}</tbody></table>
    <p class="note">Worse means: throughput or rates down 10 % or more; average delay up 20 % and at least 2 µs; the 99 % delay up 30 % and at least 3 µs; any new packet loss; or more problem minutes or link drops. The 99.9 % and highest delay are shown but never decide, because a handful of odd packets moves them.</p>`;
}

// ------------------------------------------------------------------ comparison of 2 to 20 results
// run colours, oldest light to newest dark, for the per-size chart
const runColor = (i, n) => `hsl(220, 70%, ${Math.round(78 - 50 * (n > 1 ? i / (n - 1) : 1))}%)`;
const mval = (v, unit) => v == null ? '–' : esc(num(v, 4)) + (unit === '%' ? ' %' : unit ? ' ' + esc(unit) : '');
const pctText = (c) => c && c.pct != null ? `${c.pct > 0 ? '+' : ''}${num(c.pct, 1)} %` : '';
// one small chart per key number: the value of every run, the first run as a dashed line, worse/better points coloured
function trendChart(m, n) {
  const W = 420, H = 150, L = 50, R = 10, T = 12, B = 24;
  const pts = m.values.map((v, i) => [i, v]).filter((p) => p[1] != null);
  if (pts.length < 2) return '';
  const ys = pts.map((p) => p[1]);
  let lo = Math.min(...ys), hi = Math.max(...ys);
  if (hi === lo) { hi = hi ? hi * 1.1 : 1; lo = lo > 0 ? lo * 0.9 : 0; }
  lo = Math.max(0, lo - (hi - lo) * 0.15); hi = hi + (hi - lo) * 0.15;
  const X = (i) => L + (W - L - R) * (n > 1 ? i / (n - 1) : 0.5), Y = (y) => T + (H - T - B) * (1 - (y - lo) / (hi - lo));
  let o = `<svg class="chart trend" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(m.label)} per run">`;
  const dec = Math.min(6, Math.max(0, 2 - Math.floor(Math.log10(hi - lo))));      // enough decimals that the labels differ
  for (let k = 0; k <= 2; k++) { const y = lo + (hi - lo) * k / 2; o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 5}" y="${Y(y) + 4}" font-size="10" text-anchor="end" fill="#5b6475">${num(y, dec)}</text>`; }
  o += `<line x1="${L}" x2="${W - R}" y1="${Y(pts[0][1])}" y2="${Y(pts[0][1])}" stroke="#8a93a6" stroke-dasharray="4 3"/>`;
  const step = Math.ceil(n / 10);
  for (let i = 0; i < n; i += step) o += `<text x="${X(i)}" y="${H - 7}" font-size="10" text-anchor="middle" fill="#5b6475">${i + 1}</text>`;
  o += `<polyline fill="none" stroke="#2b5fd9" stroke-width="2" points="${pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')}"/>`;
  for (const [i, v] of pts) {
    const c = m.vs_first[i], col = c && c.verdict === 'worse' ? '#c62828' : c && c.verdict === 'better' ? '#1f8a46' : '#2b5fd9';
    o += `<circle cx="${X(i).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="4" fill="${col}"><title>Run ${i + 1}: ${num(v, 4)} ${esc(m.unit)}</title></circle>`;
  }
  return o + '</svg>';
}
function sizeChart(ps, runs) {
  const W = 900, H = 240, L = 54, R = 30, T = 10, B = 30, k = ps.sizes.length;
  const top = Math.max(0, ...ps.gbps.flat().filter((v) => v != null)) * 1.05;
  const ymax = top > 0 ? 4 * [1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8, 10].map((m) => m * Math.pow(10, Math.floor(Math.log10(top / 4)))).find((st) => 4 * st >= top) : 1;
  const X = (i) => L + (W - L - R) * (k > 1 ? i / (k - 1) : 0.5), Y = (y) => T + (H - T - B) * (1 - y / ymax);
  let o = `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Highest speed per packet size, per run">`;
  for (let i = 0; i <= 4; i++) { const y = ymax * i / 4; o += `<line x1="${L}" x2="${W - R}" y1="${Y(y)}" y2="${Y(y)}" stroke="#e5e9f0"/><text x="${L - 6}" y="${Y(y) + 4}" font-size="11" text-anchor="end" fill="#5b6475">${num(y, 1)}</text>`; }
  ps.sizes.forEach((sz, i) => { o += `<text x="${X(i)}" y="${H - 10}" font-size="11" text-anchor="middle" fill="#5b6475">${sz} B</text>`; });
  o += `<text x="12" y="${T + (H - B) / 2}" font-size="11" fill="#5b6475" transform="rotate(-90 12 ${T + (H - B) / 2})" text-anchor="middle">Gbit/s</text>`;
  ps.gbps.forEach((row, r) => {
    const pts = row.map((v, i) => [i, v]).filter((p) => p[1] != null), col = runColor(r, runs.length);
    o += `<polyline fill="none" stroke="${col}" stroke-width="${r === runs.length - 1 ? 2.5 : 1.6}" points="${pts.map((p) => `${X(p[0]).toFixed(1)},${Y(p[1]).toFixed(1)}`).join(' ')}"/>`;
    o += pts.map((p) => `<circle cx="${X(p[0]).toFixed(1)}" cy="${Y(p[1]).toFixed(1)}" r="3" fill="${col}"><title>Run ${r + 1}, ${ps.sizes[p[0]]} B: ${num(p[1], 3)} Gbit/s</title></circle>`).join('');
  });
  return o + `</svg><div class="legend">${runs.map((x, r) => `<span><i style="border-color:${runColor(r, runs.length)}"></i>${runs.length === 2 ? (r ? 'B' : 'A') : 'Run ' + (r + 1)}</span>`).join('')}</div>`;
}
async function showCompare(ids, like) {
  const C = await get(like ? '/api/compare?like=' + encodeURIComponent(like) : '/api/compare?ids=' + ids.map(encodeURIComponent).join(','));
  const R = C.runs, n = R.length, first = R[0], lastR = R[n - 1];
  const who = C.same_test ? (first.device || first.id) : 'several tests';
  document.title = `Comparison of ${n} runs – ${who}`;
  const sub = C.same_test
    ? `<p class="note">${n} runs of the same test on <b>${esc(first.device)}</b>, oldest first. Every number is compared with run 1 using the same rules as "worse than last time".</p>`
    : `<p class="note">${n} results, oldest first. They are not all the same test of the same device, so only numbers with the same name are lined up: compare with care.</p>`;
  let o = header(n === 2 ? 'Comparison of two tests' : `Comparison of ${n} runs`, null, sub);
  o += `<div class="regress ${C.status}"><b>${C.status === 'worse' ? '▼ ' : C.status === 'better' ? '▲ ' : ''}${esc(C.headline)}</b>${n > 2 ? ' (run ' + n + ' against run 1)' : ''}.</div>`;
  o += `<h2>The runs</h2><table><thead><tr><th class="n">Run</th><th>When</th><th>Device</th><th>Version</th>${C.same_test ? '' : '<th>Test</th>'}<th>Result</th><th class="noprint"></th></tr></thead><tbody>
    ${R.map((r, i) => `<tr><td class="n"><b>${i + 1}</b></td><td>${esc(when(r.started))}</td><td>${esc(r.device || '–')}</td><td>${esc(r.version || '–')}</td>
      ${C.same_test ? '' : `<td>${esc(KIND[r.kind] || r.kind)}<br><small>${esc(r.title)}</small></td>`}<td>${badge(r.status)} <small>${esc(r.headline)}</small></td>
      <td class="noprint"><a href="/report?id=${encodeURIComponent(r.id)}">report</a></td></tr>`).join('')}</tbody></table>`;
  if (C.same_test) o += `<p class="note">The test: ${esc(first.title)}</p>`;
  if (!C.metrics.length) o += '<p class="note">These results have no key numbers to line up.</p>';
  else {
    const cell = (m, i) => {
      const v = m.values[i], c = i ? m.vs_first[i] : null, mark = i === m.best ? ' <span class="better" title="best run">▲</span>' : i === m.worst ? ' <span class="worse" title="worst run">▼</span>' : '';
      return `<td class="n ${c && c.verdict !== 'same' ? 'c-' + c.verdict : ''}">${mval(v, m.unit)}${mark}${c && n > 2 && c.verdict !== 'same' ? `<small>${pctText(c)}</small>` : ''}</td>`;
    };
    const change = (m) => {
      const c = m.vs_first[n - 1];
      if (!c) return '<td class="n"><span class="same">–</span></td>';
      const w = {worse: '▼ worse', better: '▲ better', same: 'about the same'}[c.verdict];
      return `<td class="n"><span class="${c.verdict}">${pctText(c) ? pctText(c) + ' ' : ''}${w}</span></td>`;
    };
    o += `<h2>Key numbers</h2><div class="scrollx"><table class="cmp"><thead><tr><th>Number</th>${R.map((r, i) => `<th class="n">${n === 2 ? (i ? 'B' : 'A') : 'Run ' + (i + 1)}</th>`).join('')}<th class="n">${n === 2 ? 'Change' : `Run ${n} vs run 1`}</th></tr></thead><tbody>
      ${C.metrics.map((m) => `<tr><td>${esc(m.label)}</td>${R.map((r, i) => cell(m, i)).join('')}${change(m)}</tr>`).join('')}</tbody></table></div>
      <p class="note">${n > 2 ? 'Red and green cells are worse or better than run 1; ▲ and ▼ mark the best and worst run. ' : ''}Worse means: throughput or rates down 10 % or more; average delay up 20 % and at least 2 µs; the 99 % delay up 30 % and at least 3 µs; any new packet loss; or more problem minutes or link drops. Smaller changes count as about the same.</p>`;
    // per key number, the first run that is worse than run 1 (a slow drift counts too), and the step that got it there
    const firstWorse = C.metrics.map((m) => [m, m.vs_first.findIndex((c) => c && c.verdict === 'worse')]).filter(([, i]) => i > 0);
    if (n > 2 && firstWorse.length) {
      o += `<h2>Where it got worse</h2><table><thead><tr><th>Number</th><th>First worse than run 1</th><th class="n">Run 1</th><th class="n">That run</th><th>Version</th></tr></thead><tbody>
        ${firstWorse.map(([m, i]) => { const j = m.values.slice(0, i).map((v, k) => v != null ? k : -1).filter((k) => k >= 0).pop();
          return `<tr><td>${esc(m.label)}</td><td>run ${i + 1}</td><td class="n">${mval(m.values[0], m.unit)}</td><td class="n">${mval(m.values[i], m.unit)} <span class="worse">${pctText(m.vs_first[i])}</span></td>
            <td>${R[j].version !== R[i].version ? `${esc(R[j].version || '–')} → <b>${esc(R[i].version || '–')}</b> (run ${j + 1} → ${i + 1})` : esc(R[i].version || '–')}</td></tr>`; }).join('')}</tbody></table>
        <p class="note">The first run that counted as worse than run 1, per key number, and the version change on the way there. A slow drift shows up here too, at the run where it adds up.</p>`;
    }
    if (n > 2) {
      o += `<h2>Trends</h2><p class="note">One chart per key number: run 1 to ${n} from left to right; the dashed line is run 1; red points are worse than run 1, green better.</p>
        <div class="trends">${C.metrics.filter((m) => m.values.filter((v) => v != null).length > 1).map((m) => `<figure><figcaption>${esc(m.label)}${m.unit ? ` <small>(${esc(m.unit)}, ${m.better === 'lower' ? 'lower' : 'higher'} is better)</small>` : ''}</figcaption>${trendChart(m, n)}</figure>`).join('')}</div>`;
    }
  }
  if (C.per_size) {
    const ps = C.per_size;
    o += `<h2>Highest speed without loss per packet size</h2>${sizeChart(ps, R)}
      <table><thead><tr><th>Packet size</th>${R.map((r, i) => `<th class="n">${n === 2 ? (i ? 'B' : 'A') : 'Run ' + (i + 1)}</th>`).join('')}</tr></thead><tbody>
      ${ps.sizes.map((sz, k) => `<tr><td>${sz} B</td>${ps.gbps.map((row) => `<td class="n">${row[k] == null ? '–' : num(row[k], 3) + ' Gbit/s'}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
  }
  o += `<footer><span>${footLeft('TRex Traffic Tester')}</span><span>${esc(first.id)} … ${esc(lastR.id)}</span></footer>`;
  $('#page').innerHTML = o;
  pdfName = n === 2 ? `Compare ${first.id} and ${lastR.id}` : `Compare ${n} runs ${first.id} to ${lastR.id}`;
  tableCsv();
}

// ------------------------------------------------------------------ downloads
let pdfName = null;
const localStamp = (t) => { const d = new Date(t * 1000), z = (n) => String(n).padStart(2, '0'); return `${d.getFullYear()}-${z(d.getMonth() + 1)}-${z(d.getDate())} ${z(d.getHours())}.${z(d.getMinutes())}`; };                               // the browser names the PDF after the page title
function printPdf() {
  const old = document.title;
  if (pdfName) document.title = pdfName;
  window.print();
  setTimeout(() => { document.title = old; }, 500);
}
$('#btnPrint').onclick = printPdf;
$('#dlPdf').onclick = (e) => { e.preventDefault(); $('#dlMenu').open = false; printPdf(); };
document.addEventListener('click', (e) => { if (!e.target.closest('#dlMenu')) $('#dlMenu').open = false; });
$('#dlMenu').addEventListener('click', (e) => { if (e.target.closest('.dlpop a')) setTimeout(() => { $('#dlMenu').open = false; }, 0); });

// every table of the report gets a small CSV button: the table as shown, numbers without thousands separators
const csvCell = (t) => {
  t = t.replace(/\s+/g, ' ').trim();
  if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(t)) t = t.replace(/,/g, '');
  if (/^[=+\-@]/.test(t) && !/^-?[\d.]+$/.test(t)) t = "'" + t;
  return /[",\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
};
function tableCsv() {
  $$('#page table').forEach((tb, i) => {
    if (!tb.rows.length) return;
    let h = tb.previousElementSibling;
    while (h && !/^H[1-4]$/.test(h.tagName)) h = h.previousElementSibling;
    if (!h) { const up = tb.closest('section, .step, div'); h = up && up.querySelector('h2, h3'); }
    const name = (h ? h.textContent : `table ${i + 1}`).replace(/\s+/g, ' ').trim();
    const b = document.createElement('button');
    b.className = 'tcsv noprint'; b.type = 'button'; b.textContent = 'CSV'; b.title = `Download this table (${name}) as CSV`;
    b.onclick = () => {
      const rows = [...tb.rows].filter((r) => !r.closest('.noprint')).map((r) => [...r.cells].filter((c) => !c.classList.contains('noprint'))
        .map((c) => csvCell(c.textContent)).join(','));
      const blob = new Blob(['\ufeff' + rows.join('\r\n') + '\r\n'], {type: 'text/csv;charset=utf-8'});
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${(pdfName || 'trex-report')} – ${name}.csv`.replace(/[\\/:*?"<>|]+/g, '_');
      document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
    tb.parentNode.insertBefore(b, tb);
  });
}
async function showPage() {
  const q = new URLSearchParams(location.search);
  try {
    if (q.get('like')) await showCompare(null, q.get('like'));
    else if (q.get('ids')) {
      const ids = q.get('ids').split(',').filter(Boolean);
      if (ids.length < 2 || ids.length > 20) throw new Error('Pick between 2 and 20 results to compare');
      await showCompare(ids);
    } else if (q.get('id')) await showOne(q.get('id'));
    else throw new Error('No result chosen. Open a report from "Saved results".');
  } catch (x) { $('#page').innerHTML = `<p class="err">${esc(x.message)}</p>`; }
}

// ------------------------------------------------------------------ logo and footer
const brMsg = (t, ok) => { const m = $('#brMsg'); m.textContent = t || ''; m.className = 'formmsg' + (ok ? ' ok' : ''); };
function brPreview() {
  $('#brNone').hidden = BR.logo;
  $('#brImg').hidden = !BR.logo;
  if (BR.logo) $('#brImg').src = `/api/branding/logo?v=${encodeURIComponent(BR.rev)}`;
  $('#brDel').hidden = !BR.logo;
}
async function brSend(path, body, ctype) {
  const r = await fetch(path, {method: 'POST', headers: {'Content-Type': ctype || 'application/json'}, body: ctype ? body : JSON.stringify(body || {})});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || 'Server error');
  return j;
}
$('#btnBrand').onclick = () => {
  $('#brCompany').value = BR.company; $('#brFooter').value = BR.footer; $('#brFile').value = '';
  brMsg(''); brPreview(); $('#dlgBrand').showModal();
};
$('#brFile').onchange = async () => {
  const f = $('#brFile').files[0];
  if (!f) return;
  if (f.size > BR.max_logo) { brMsg(`The picture is too large: at most ${Math.round(BR.max_logo / 1024)} KB.`); return; }
  try { BR = await brSend('/api/branding/logo', f, f.type || 'image/png'); brPreview(); brMsg('Logo saved.', true); showPage(); } catch (x) { brMsg(x.message); }
  $('#brFile').value = '';
};
$('#brDel').onclick = async () => {
  if (!confirm('Remove the logo from all reports?')) return;
  try { BR = await brSend('/api/branding/logo/delete'); brPreview(); brMsg('Logo removed.', true); showPage(); } catch (x) { brMsg(x.message); }
};
$('#brSave').onclick = async () => {
  try {
    BR = await brSend('/api/branding', {company: $('#brCompany').value, footer: $('#brFooter').value});
    $('#dlgBrand').close(); showPage();
  } catch (x) { brMsg(x.message); }
};

(async () => {
  try {
    const [b, me] = await Promise.all([get('/api/branding'), get('/api/me')]);
    BR = b;
    $('#btnBrand').hidden = me.role !== 'admin';
  } catch (x) { /* the report still works without it */ }
  await showPage();
})();
