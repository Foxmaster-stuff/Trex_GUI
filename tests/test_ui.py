"""
The pages in a real headless browser: every tab, mode and dialog of the tester page is clicked through, a few tests
are started (they finish at once with made-up results), and every report, the dashboard and the version page are
opened. Any JavaScript error fails the test.

Needs Chrome or Chromium (set CHROME=/path/to/chrome, or have chromium / google-chrome / a Playwright download).
Skipped when none is found.
"""
import base64
import glob
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import unittest
import urllib.request

import harness
from harness import Client


def find_chrome():
    cands = [os.environ.get("CHROME")] + [shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome",
                                                                     "google-chrome-stable", "chrome-headless-shell")]
    cands += sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell")))
    cands += sorted(glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome")))
    return next((c for c in cands if c and os.access(c, os.X_OK)), None)


CHROME = find_chrome()


class DevTools:
    """Just enough of the Chrome DevTools protocol over a WebSocket (no extra Python packages needed)."""

    def __init__(self, ws_url):
        hostport, path = ws_url[len("ws://"):].split("/", 1)
        host, port = hostport.split(":")
        self.s = socket.create_connection((host, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall(("GET /%s HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n" % (path, hostport, key)).encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.s.recv(4096)
        assert b" 101 " in buf.split(b"\r\n")[0], buf[:200]
        self.rest = buf.split(b"\r\n\r\n", 1)[1]
        self.n, self.events = 0, []

    def _read(self, n):
        while len(self.rest) < n:
            chunk = self.s.recv(65536)
            if not chunk:
                raise ConnectionError("browser closed the connection")
            self.rest += chunk
        out, self.rest = self.rest[:n], self.rest[n:]
        return out

    def _recv(self):
        msg = b""
        while True:
            b0, b1 = self._read(2)
            ln = b1 & 0x7F
            if ln == 126:
                ln = struct.unpack(">H", self._read(2))[0]
            elif ln == 127:
                ln = struct.unpack(">Q", self._read(8))[0]
            data = self._read(ln)
            if b0 & 0x0F in (0x1, 0x0):
                msg += data
            if b0 & 0x80 and b0 & 0x0F in (0x0, 0x1):
                return json.loads(msg)

    def _send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        hdr = bytes([0x81])
        if len(data) < 126:
            hdr += bytes([0x80 | len(data)])
        elif len(data) < 65536:
            hdr += bytes([0x80 | 126]) + struct.pack(">H", len(data))
        else:
            hdr += bytes([0x80 | 127]) + struct.pack(">Q", len(data))
        self.s.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def call(self, method, **params):
        self.n += 1
        my = self.n
        self._send({"id": my, "method": method, "params": params})
        while True:
            m = self._recv()
            if m.get("id") == my:
                if "error" in m:
                    raise RuntimeError("%s: %s" % (method, m["error"]))
                return m.get("result", {})
            if "method" in m:
                self.events.append(m)

    def js(self, expr, timeout=60):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=True, returnByValue=True, timeout=timeout * 1000)
        if r.get("exceptionDetails"):
            d = r["exceptionDetails"]
            raise AssertionError("JavaScript error: %s" % ((d.get("exception") or {}).get("description") or d.get("text")))
        return (r.get("result") or {}).get("value")

    def errors(self):
        out = []
        for ev in self.events:
            p = ev.get("params", {})
            if ev["method"] == "Runtime.exceptionThrown":
                d = p["exceptionDetails"]
                out.append((d.get("exception") or {}).get("description") or d.get("text"))
            elif ev["method"] == "Runtime.consoleAPICalled" and p.get("type") == "error":
                out.append(" ".join(str(a.get("value") or a.get("description")) for a in p.get("args", [])))
            elif ev["method"] == "Log.entryAdded" and p["entry"].get("level") == "error":
                e = p["entry"]
                if "favicon" not in (e.get("url") or ""):
                    out.append("%s %s" % (e.get("text"), e.get("url") or ""))
        self.events = []
        return out


WALK = r"""
(async () => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  const seen = [];
  const visible = (e) => e && !e.disabled && e.offsetParent !== null;
  for (const tab of document.querySelectorAll('nav.tabs [data-tab]')) {
    tab.click(); await sleep(250); seen.push('tab:' + tab.dataset.tab);
    const panel = document.getElementById('panel-' + tab.dataset.tab);
    for (const g of panel.querySelectorAll('.cards[data-name], .seg[data-name]')) {
      for (const b of g.querySelectorAll('button')) if (visible(b)) { b.click(); await sleep(60); }
      const first = g.querySelector('button'); if (visible(first)) { first.click(); await sleep(60); }
    }
    for (const d of panel.querySelectorAll('details')) d.open = true;
  }
  for (const id of ['btnCheck', 'btnBackup', 'btnPw', 'btnAuto', 'btnAlerts', 'btnHelp']) {
    const b = document.getElementById(id);
    if (!b) continue;
    if (!visible(b)) { const tab = b.closest('.panel'); if (tab) document.querySelector(`[data-tab="${tab.id.slice(6)}"]`).click(); await sleep(150); }
    b.click(); await sleep(400); seen.push('dialog:' + id);
    document.querySelectorAll('dialog[open]').forEach((d) => d.close());
  }
  document.querySelector('[data-tab="stl"]').click(); await sleep(100);
  document.getElementById('btnEditPorts').click(); await sleep(200); seen.push('ports');
  document.getElementById('btnCancelPorts').click();
  return seen;
})()
"""

START = r"""
(async (tab, group, mode, btn) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  document.querySelector(`[data-tab="${tab}"]`).click(); await sleep(150);
  if (group) { document.querySelector(`[data-name="${group}"] [data-v="${mode}"]`).click(); await sleep(150); }
  if (mode === 'vlan') {                           // the VLAN lists start empty
    for (const [id, v] of [['vlAllow', '10, 20'], ['vlBlock', '30']]) { const el = document.getElementById(id); el.value = v; el.dispatchEvent(new Event('input')); }
  }
  if (mode === 'replay') {                         // wait for the list of capture files
    for (let i = 0; i < 40 && !document.getElementById('rpFile').value; i++) await sleep(100);
    if (!document.getElementById('rpInfo').textContent.includes('IP packets')) throw new Error('no file details shown');
  }
  document.getElementById(btn).click();
  for (let i = 0; i < 60; i++) {
    await sleep(250);
    const el = document.getElementById(tab + 'Result');
    if (S && S.test && S.test.saved && el && !el.hidden && el.textContent.trim()) return el.textContent.trim().slice(0, 300);
  }
  throw new Error('no result shown for ' + mode + ': ' + (document.getElementById(tab + 'Msg') || {}).textContent);
})
"""

TPL_SAVE = r"""
(async (tab, group, mode, form, name) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  document.querySelector(`[data-tab="${tab}"]`).click(); await sleep(120);
  if (group) { document.querySelector(`[data-name="${group}"] [data-v="${mode}"]`).click(); await sleep(120); }
  const set = (id, v) => { const e = document.getElementById(id); if (!e) return; e.value = v; e.dispatchEvent(new Event('input', {bubbles: true})); e.dispatchEvent(new Event('change', {bubbles: true})); };
  // change some settings away from the defaults, so filling in again has something to restore
  if (mode === 'blast') { document.querySelector('[data-name="frame_size"] [data-v="custom"]').click(); set('customSize', '777'); set('duration', '37'); }
  if (mode === 'vlan') { set('vlAllow', '11, 12'); set('vlBlock', '40-42'); document.querySelector('[data-name="vluntag"] [data-v="block"]').click(); }
  if (mode === 'sweep' || mode === 'rfc' || mode === 'burst') { const c = [...document.querySelectorAll('#sweepForm .chips button')].find((b) => b.textContent.trim().startsWith('256')); if (c) c.click(); }
  if (tab === 'soak') set('soakHours', '3');
  document.querySelector(`.tplbtn[data-form="${form}"]`).click(); await sleep(150);
  if (!document.getElementById('dlgTplSave').open) throw new Error('no save dialog for ' + mode + ': ' + document.getElementById(tab + 'Msg').textContent);
  document.getElementById('tsName').value = name;
  document.querySelector('#tplSaveForm button.primary').click();
  for (let i = 0; i < 40 && document.getElementById('dlgTplSave').open; i++) await sleep(100);
  if (document.getElementById('dlgTplSave').open) throw new Error(document.getElementById('tsMsg').textContent);
  return true;
})
"""

TPL_LOAD = r"""
(async (tab, group, other, form, name) => {
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  document.querySelector(`[data-tab="${tab}"]`).click(); await sleep(100);
  if (group && other) { document.querySelector(`[data-name="${group}"] [data-v="${other}"]`).click(); await sleep(100); }   // somewhere else first
  document.getElementById('btnTpl').click();
  let row = null;
  for (let i = 0; i < 40 && !row; i++) { await sleep(100); row = [...document.querySelectorAll('#tplList tr[data-id]')].find((r) => r.querySelector('b').textContent === name); }
  if (!row) throw new Error('template not listed: ' + name);
  row.querySelector('[data-a="load"]').click();
  const msg = document.getElementById(tab + 'Msg');
  for (let i = 0; i < 60 && !msg.textContent.includes('Filled in'); i++) await sleep(100);
  if (!msg.textContent.includes('Filled in')) throw new Error('the form was not filled in: ' + document.getElementById('tplMsg').textContent);
  const got = grabSettings(form);
  if (!got) throw new Error('the filled-in form does not start: ' + document.getElementById(tab + 'Msg').textContent);
  return JSON.stringify(got);
})
"""


@unittest.skipUnless(CHROME, "no Chrome or Chromium found (set CHROME=/path/to/chrome)")
class Pages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.url, cls.engine = s["url"], s["H"].engine
        cls.H = s["H"]
        c = Client(cls.url)
        assert c.login()[0] == 200
        cls.cookie = c.cookie.split("=", 1)[1]
        import os
        import test_replay
        p = os.path.join(harness.TMP, "ui.pcap")
        test_replay.sample(p)
        code, m = c.req("POST", "/api/pcaps/upload?name=ui.pcap", open(p, "rb").read(), ctype="application/octet-stream")
        assert code == 200, m
        cls.prof = tempfile.mkdtemp(dir=harness.TMP)
        cls.proc = subprocess.Popen([CHROME, "--headless", "--no-sandbox", "--disable-gpu", "--remote-debugging-port=0",
                                     "--user-data-dir=" + cls.prof, "--window-size=1400,1000", "about:blank"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        port = None
        t0 = time.time()
        while time.time() - t0 < 30 and port is None:
            line = cls.proc.stderr.readline().decode(errors="replace")
            if "DevTools listening on ws://" in line:
                port = int(line.split("ws://", 1)[1].split("/")[0].split(":")[1])
        if port is None:
            raise RuntimeError("the browser did not start")
        pages = json.load(urllib.request.urlopen("http://127.0.0.1:%d/json/list" % port))
        cls.dt = DevTools(next(p for p in pages if p["type"] == "page")["webSocketDebuggerUrl"])
        for m in ("Runtime.enable", "Page.enable", "Network.enable", "Log.enable"):
            cls.dt.call(m)
        cls.dt.call("Network.setCookie", name="trexweb", value=cls.cookie, url=cls.url)

    @classmethod
    def tearDownClass(cls):
        cls.dt.s.close()
        cls.proc.kill()
        cls.proc.wait()
        cls.proc.stderr.close()

    def open(self, path, wait=2.5):
        self.dt.events = []
        self.dt.call("Page.navigate", url=self.url + path)
        time.sleep(wait)
        self.assertTrue(self.dt.js("document.readyState") in ("interactive", "complete"))

    def assertNoErrors(self, where):
        errs = self.dt.errors()
        self.assertEqual(errs, [], "JavaScript errors on %s:\n%s" % (where, "\n".join(errs)))

    def test_1_tester_page_every_tab_mode_and_dialog(self):
        self.open("/")
        seen = self.dt.js(WALK)
        self.assertIn("tab:results", seen)
        self.assertIn("dialog:btnCheck", seen)
        self.assertNoErrors("the tester page")

    def test_2_start_tests_and_open_their_reports(self):
        self.open("/")
        ids = []
        for tab, group, mode, btn in (("stl", "stlmode", "blast", "stlStart"), ("stl", "stlmode", "qos", "stlStart"),
                                      ("stl", "stlmode", "failover", "stlStart"), ("stl", "stlmode", "replay", "stlStart"), ("stl", "stlmode", "y1564", "stlStart"), ("sweep", "sweepmode", "sweep", "sweepStart"),
                                      ("sweep", "sweepmode", "burst", "sweepStart"), ("sweep", "sweepmode", "rfc", "sweepStart"), ("sweep", "sweepmode", "mac", "sweepStart"),
                                      ("sweep", "sweepmode", "vlan", "sweepStart")):
            with self.subTest(mode=mode):
                text = self.dt.js("%s(%s)" % (START, ", ".join(json.dumps(x) for x in (tab, group, mode, btn))))
                self.assertTrue(text)
                if mode == "y1564":
                    self.assertIn("Every service was delivered as agreed", text)
                if mode == "mac":
                    self.assertIn("Table size about", text)
                if mode == "vlan":
                    self.assertIn("The VLANs are kept apart", text)
                ids.append(self.engine.test["id"])
                self.assertNoErrors("the result of " + mode)
        for rid in ids:
            with self.subTest(report=rid):
                self.open("/report?id=" + rid)
                self.assertGreater(self.dt.js("document.body.innerText.length"), 500)
                self.assertNoErrors("the report " + rid)
        self.open("/report?ids=%s,%s" % (ids[0], ids[1]))
        self.assertIn("Comparison of two tests", self.dt.js("document.body.innerText"))
        self.assertNoErrors("comparing two results")
        self.open("/report?ids=" + ",".join(ids[:12]))
        text = self.dt.js("document.body.innerText")
        self.assertIn("Comparison of %d runs" % len(ids[:12]), text)
        self.assertIn("compare with care", text)                  # different kinds of tests
        self.assertNoErrors("comparing many results")

    def test_2_blast_inside_gtp(self):
        """The traffic blast's GTP-U block: what the form sends, and that the result names the tunnels."""
        self.open("/")
        text = self.dt.js(r"""(async () => {
          const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
          document.querySelector('[data-tab="stl"]').click(); await sleep(150);
          document.querySelector('[data-name="stlmode"] [data-v="blast"]').click(); await sleep(100);
          document.querySelector('[data-name="frame_size"] [data-v="512"]').click();
          const on = document.getElementById('stlGtpOn'); on.click(); await sleep(100);
          if (document.getElementById('stlGtpIn').hidden) throw new Error('the tunnel settings stay hidden');
          document.getElementById('stlGtpTunnels').value = '300';
          document.getElementById('stlStart').click();
          for (let i = 0; i < 60; i++) {
            await sleep(250);
            if (S && S.test && S.test.saved) { on.click(); return S.test.title || ''; }
          }
          throw new Error('no result: ' + document.getElementById('stlMsg').textContent);
        })()""")
        p = self.engine.test["params"]
        self.assertEqual((p["gtp"]["tunnels"], p["gtp"]["setup"], p["flows"]), (300, "transport", 1))
        self.assertIn("inside GTP-U, 300 tunnels", text)
        self.assertNoErrors("a blast inside GTP-U")

    def test_4_strict_rfc_times(self):
        self.open("/")
        out = self.dt.js(r"""(async () => {
          const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
          document.querySelector('[data-tab="sweep"]').click(); await sleep(150);
          document.querySelector('[data-name="sweepmode"] [data-v="rfc"]').click(); await sleep(150);
          const quick = document.getElementById('sweepEstimate').textContent;
          document.querySelector('[data-name="rfctiming"] [data-v="strict"]').click(); await sleep(150);
          const strict = [document.getElementById('sweepTrial').value, document.getElementById('rfcLatTrial').value,
                          document.getElementById('bRepeats').value, document.getElementById('sweepTrial').disabled,
                          document.querySelector('.rfc-quick').hidden, document.getElementById('sweepEstimate').textContent];
          document.querySelector('[data-name="sweepmode"] [data-v="sweep"]').click(); await sleep(150);
          const back = [document.getElementById('sweepTrial').value, document.getElementById('sweepTrial').disabled];
          document.querySelector('[data-name="sweepmode"] [data-v="rfc"]').click(); await sleep(150);
          document.querySelector('[data-name="rfctiming"] [data-v="quick"]').click(); await sleep(150);
          return {quick, strict, back};
        })()""")
        self.assertEqual(out["strict"][:5], ["60", "120", "50", True, True])
        self.assertRegex(out["strict"][5], r"about \d+ h \d+ min in total")
        self.assertRegex(out["quick"], r"about \d+ min \d+ s in total")
        self.assertEqual(out["back"], ["10", False])             # the plain sweep gets its own step length back
        self.assertNoErrors("switching RFC 2544 step lengths")

    def test_5_queue(self):
        H = harness.start_server()["H"]
        H.queue.dismiss()                                   # no list of an earlier queue
        H.queue.settings({"paused": True})                 # so the queued tests wait and can be looked at
        try:
            self.open("/")
            out = self.dt.js(r"""(async () => {
              const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
              const hidden0 = document.getElementById('queueCard').hidden;
              document.querySelector('[data-tab="stl"]').click(); await sleep(100);
              document.querySelector('.queuebtn[data-form="stlForm"]').click(); await sleep(400);
              document.querySelector('[data-tab="sweep"]').click(); await sleep(100);
              document.querySelector('.queuebtn[data-form="sweepForm"]').click(); await sleep(400);
              await poll(); await sleep(200);
              const rows = [...document.querySelectorAll('#qList li')].map((li) => li.textContent.replace(/\s+/g, ' ').trim());
              const msg = document.getElementById('sweepMsg').textContent;
              document.querySelector('#qList button[data-a="up"]:not([disabled])').click(); await sleep(400); await poll(); await sleep(200);
              const first = document.querySelector('#qList li .qt').textContent;
              document.querySelector('#qList button[data-a="del"]').click(); await sleep(400); await poll(); await sleep(200);
              const left = document.querySelectorAll('#qList li').length;
              return {hidden0, visible: !document.getElementById('queueCard').hidden, rows, msg, first, left,
                      sub: document.getElementById('qSub').textContent, pause: document.getElementById('qPause').textContent};
            })()""")
        finally:
            H.queue.clear()
            H.queue.settings({"paused": False})
        self.assertTrue(out["hidden0"], "the queue card only shows when something is queued")
        self.assertTrue(out["visible"])
        self.assertEqual(len(out["rows"]), 2, out["rows"])
        self.assertIn("paused", out["rows"][0])
        self.assertIn("number 2", out["msg"])
        self.assertIn(out["first"][:25], out["rows"][1], "moving the second test up puts it first")
        self.assertEqual(out["left"], 1)
        self.assertIn("paused", out["sub"])
        self.assertIn("Resume", out["pause"])
        self.assertNoErrors("the queue")

    def test_3_dashboard_and_versions(self):
        for path in ("/dashboard", "/versions", "/manual"):
            with self.subTest(path=path):
                self.open(path)
                self.assertNoErrors(path)

    def test_6_whats_new(self):
        self.open("/")
        self.dt.js("localStorage.removeItem('seenVersion')")
        self.open("/")
        self.assertTrue(self.dt.js("document.querySelector('#lnkNew').classList.contains('unread')"))      # dot: not read yet
        self.open("/whatsnew")
        self.assertNoErrors("/whatsnew")
        v = self.dt.js("document.querySelector('h2 .here') && document.querySelector('h2 .here').parentElement.id")
        self.assertTrue(v and v.startswith("v1."), v)                                     # the running version is marked
        self.assertGreater(self.dt.js("document.querySelectorAll('main h2').length"), 10)
        self.assertGreater(self.dt.js("document.querySelectorAll('main .kind').length"), 10)
        self.assertFalse(self.dt.js("document.querySelector('main').innerHTML.includes('**')"))   # no Markdown left over
        self.open("/")
        self.assertFalse(self.dt.js("document.querySelector('#lnkNew').classList.contains('unread')"))     # seen now

    def test_7_history_of_a_test(self):
        from test_compare import rec
        recs = [rec(i, 9.6 - 0.4 * i, loss=0.02 if i == 4 else 0.0, version="2.%d" % i, device="FW-HIST", kind="sweep",
                    sizes=[(64, 5.0 - 0.3 * i), (512, 9.0), (1518, 9.9)]) for i in range(1, 7)]
        for r in recs:
            self.engine.results.save(r)
        try:
            self.open("/report?like=" + recs[-1]["id"])
            self.assertNoErrors("the history of a test")
            text = self.dt.js("document.body.innerText")
            for want in ("Comparison of 6 runs", "Where it got worse", "Trends", "Highest speed without loss per packet size", "RUN 6 VS RUN 1"):
                self.assertIn(want, text)
            worse = self.dt.js("[...document.querySelectorAll('h2')].find((h) => h.textContent === 'Where it got worse').nextElementSibling.nextElementSibling.innerText")
            self.assertIn("Throughput", worse)                    # a slow drift (-4 % a run) shows up where it adds up
            self.assertIn("run 4", worse)
            self.assertGreaterEqual(self.dt.js("document.querySelectorAll('svg.trend').length"), 2)
            self.assertGreater(self.dt.js("document.querySelectorAll('td.c-worse').length"), 0)
            self.open("/")
            self.dt.js("document.querySelector('[data-tab=\"results\"]').click()")
            for _ in range(40):
                if self.dt.js("!!document.querySelector('#resList a[href^=\"/report?like=\"]')"):
                    break
                time.sleep(0.1)
            self.assertTrue(self.dt.js("!!document.querySelector('#resList a[href=\"/report?like=%s\"]')" % recs[-1]["id"]))
            self.dt.js("const s = document.getElementById('resSearch'); s.value = 'FW-HIST'; s.dispatchEvent(new Event('input'))")
            self.dt.js("document.getElementById('resAll').click()")
            self.assertEqual(self.dt.js("document.getElementById('btnCompare').textContent"), "Compare the 6 selected")
            self.assertNoErrors("ticking every result shown")
        finally:
            for r in recs:
                self.engine.delete_result(r["id"])

    def test_8_templates_fill_in_the_form_again(self):
        """Every kind of form: save it as a template, go elsewhere, fill it in again: it must start exactly the saved settings."""
        for t in self.H.templates.list():
            self.H.templates.delete(t["id"])
        cases = (("stl", "stlmode", "blast", "qos", "stlForm"), ("stl", "stlmode", "qos", "blast", "stlForm"),
                 ("stl", "stlmode", "y1564", "blast", "stlForm"), ("stl", "stlmode", "failover", "blast", "stlForm"),
                 ("sweep", "sweepmode", "sweep", "mac", "sweepForm"), ("sweep", "sweepmode", "burst", "sweep", "sweepForm"),
                 ("sweep", "sweepmode", "rfc", "sweep", "sweepForm"), ("sweep", "sweepmode", "mac", "sweep", "sweepForm"),
                 ("sweep", "sweepmode", "vlan", "sweep", "sweepForm"), ("astf", "astfmode", "astf", "cpsmax", "astfForm"),
                 ("astf", "astfmode", "cpsmax", "astf", "astfForm"), ("astf", "astfmode", "concmax", "astf", "astfForm"),
                 ("suite", "suite", "firewall", "quick", "suiteForm"), ("soak", None, None, None, "soakForm"))
        self.open("/")
        try:
            for tab, group, mode, other, form in cases:
                name = ("T %s %s" % (tab, mode or "")).strip()
                with self.subTest(template=name):
                    self.assertTrue(self.dt.js("%s(%s)" % (TPL_SAVE, ", ".join(json.dumps(x) for x in (tab, group, mode, form, name)))))
                    saved = [t for t in self.H.templates.list() if t["name"] == name][0]
                    got = json.loads(self.dt.js("%s(%s)" % (TPL_LOAD, ", ".join(json.dumps(x) for x in (tab, group, other, form, name)))))
                    self.assertEqual(got["kind"], saved["kind"])
                    self.assertEqual(got["params"], saved["params"])
                    self.assertNoErrors(name)
            blast = [t for t in self.H.templates.list() if t["name"] == "T stl blast"][0]["params"]
            self.assertEqual((blast["frame_size"], blast["duration"]), (777, 37))
            vl = [t for t in self.H.templates.list() if t["name"] == "T sweep vlan"][0]["params"]
            self.assertEqual((vl["allowed"], vl["blocked"], vl["untagged"]), ("11, 12", "40-42", "block"))
        finally:
            for t in self.H.templates.list():
                self.H.templates.delete(t["id"])

    def loaded(self, img, timeout=5):
        """The width of an image once it has loaded: the page may still be fetching it."""
        end = time.time() + timeout
        while True:
            w = self.dt.js("(i => i && i.complete ? i.naturalWidth : -1)(%s)" % img)
            if w > 0 or time.time() > end:
                return w
            time.sleep(0.05)

    def test_9_logo_and_footer_on_reports(self):
        from test_branding import png
        from test_compare import rec
        r = rec(1, 9.5, device="FW-LOGO")
        self.engine.results.save(r)
        try:
            self.H.branding.set_logo(png(120, 20))
            self.H.branding.set_text({"company": "Test lab", "footer": "Internal only"})
            self.open("/report?id=" + r["id"])
            self.assertNoErrors("a report with a logo")
            self.assertEqual(self.loaded("document.querySelector('header.rh .rlogo')"), 120)
            self.assertEqual(self.dt.js("document.querySelector('header.rh .brand').innerText"), "TEST LAB · TEST REPORT")
            self.assertIn("Internal only", self.dt.js("document.querySelector('footer').innerText"))
            self.assertFalse(self.dt.js("document.getElementById('btnBrand').hidden"))
            # the dialog: change the text, and the report follows at once
            self.dt.js("document.getElementById('btnBrand').click()")
            self.assertTrue(self.dt.js("document.getElementById('dlgBrand').open"))
            self.assertEqual(self.loaded("document.getElementById('brImg')"), 120)
            self.dt.js("document.getElementById('brCompany').value = 'Lab two'; document.getElementById('brFooter').value = ''; document.getElementById('brSave').click()")
            for _ in range(40):
                if "LAB TWO" in self.dt.js("document.querySelector('header.rh .brand').innerText"):
                    break
                time.sleep(0.1)
            self.assertEqual(self.dt.js("document.querySelector('header.rh .brand').innerText"), "LAB TWO · TEST REPORT")
            self.assertNotIn("Internal only", self.dt.js("document.querySelector('footer').innerText"))
            self.assertNoErrors("the logo dialog")
            self.H.branding.clear_logo()
            self.H.branding.set_text({})
            self.open("/report?id=" + r["id"])
            self.assertFalse(self.dt.js("!!document.querySelector('header.rh .rlogo')"))
            self.assertEqual(self.dt.js("document.querySelector('header.rh .brand').innerText"), "TREX TRAFFIC TESTER · TEST REPORT")
        finally:
            self.H.branding.clear_logo()
            self.H.branding.set_text({})
            self.engine.delete_result(r["id"])

    def test_10_dark_mode(self):
        bg = "getComputedStyle(document.body).backgroundColor"
        self.open("/")
        self.dt.js("localStorage.removeItem('trex-theme')")
        self.open("/")
        self.assertEqual(self.dt.js("document.documentElement.dataset.theme"), "light")      # follows the computer (light here)
        light = self.dt.js(bg)
        self.dt.js("document.querySelector('[data-theme-btn]').click()")
        self.assertEqual(self.dt.js("document.documentElement.dataset.theme"), "dark")
        self.assertEqual(self.dt.js("localStorage.getItem('trex-theme')"), "dark")
        self.assertNotEqual(self.dt.js(bg), light)
        self.assertEqual(self.dt.js("document.querySelector('[data-theme-btn]').textContent"), "☀️")
        self.assertNoErrors("switching to dark")
        try:
            self.open("/")                                                            # remembered, and drawn dark from the start
            self.assertEqual(self.dt.js("document.documentElement.dataset.theme"), "dark")
            seen = self.dt.js(WALK)
            self.assertIn("tab:results", seen)
            self.assertNoErrors("the tester page in dark")
            from test_compare import rec
            r = rec(3, 9.2, device="FW-DARK")
            self.engine.results.save(r)
            rid = r["id"]
            for page in ("/report?id=" + rid, "/manual", "/whatsnew", "/versions"):
                with self.subTest(page=page):
                    self.open(page)
                    self.assertEqual(self.dt.js("document.documentElement.dataset.theme"), "dark")
                    self.assertEqual(self.dt.js(bg), "rgb(15, 20, 32)")
                    self.assertNoErrors(page + " in dark")
            self.open("/report?id=" + rid)
            self.dt.call("Emulation.setEmulatedMedia", media="print")                   # printing and the PDF stay light
            try:
                self.assertEqual(self.dt.js("getComputedStyle(document.querySelector('main')).backgroundColor"), "rgb(255, 255, 255)")
                self.assertEqual(self.dt.js("getComputedStyle(document.body).color"), "rgb(29, 36, 51)")
            finally:
                self.dt.call("Emulation.setEmulatedMedia", media="")
            self.dt.js("document.querySelector('[data-theme-btn]').click()")
            self.assertEqual(self.dt.js("document.documentElement.dataset.theme"), "light")
            self.engine.delete_result(rid)
        finally:
            self.dt.js("localStorage.removeItem('trex-theme')")

    def test_11_realistic_traffic_custom_mix(self):
        for t in self.H.templates.list():
            self.H.templates.delete(t["id"])
        self.open("/")
        setup = r"""(async () => {
          const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
          document.querySelector('[data-tab="astf"]').click(); await sleep(100);
          document.querySelector('[data-name="astfmode"] [data-v="astf"]').click();
          document.querySelector('[data-name="profile"] [data-v="internet"]').click(); await sleep(50);
          const internet = document.getElementById('mixHelp').textContent;
          document.querySelector('[data-name="profile"] [data-v="custom"]').click(); await sleep(50);
          document.querySelectorAll('#appGrid input').forEach((i) => { i.value = 0; });
          const set = (id, v) => { const e = document.getElementById(id); e.value = v; e.dispatchEvent(new Event('input', {bubbles: true})); };
          set('app_https', 60); set('app_voice', 30);
          const short = document.getElementById('appTotal').textContent;
          set('app_dns', 10);
          document.querySelector('[data-name="astfunit"] [data-v="gbps"]').click(); set('aGbps', 2); set('aOk', 99);
          return JSON.stringify({internet, short, total: document.getElementById('appTotal').textContent, est: document.getElementById('astfEst').textContent,
                                 box: !document.getElementById('appBox').hidden, cps: document.querySelector('#astfForm .u-cps').hidden, got: grabSettings('astfForm')});
        })()"""
        out = json.loads(self.dt.js(setup))
        self.assertIn("DNS lookups", out["internet"])
        self.assertIn("first minute", out["internet"])
        self.assertIn("90 %", out["short"])
        self.assertIn("make it 100 %", out["short"])
        self.assertIn("100 %", out["total"])
        self.assertIn("new connections per second", out["est"])
        self.assertTrue(out["box"] and out["cps"])
        p = out["got"]["params"]
        self.assertEqual((p["profile"], p["rate_unit"], p["gbps"], p["success_pct"]), ("custom", "gbps", 2, 99))
        self.assertEqual(p["apps"], {"https": 60, "voice": 30, "dns": 10})
        self.assertNoErrors("the custom mix form")
        # a template keeps the custom mix
        self.assertTrue(self.dt.js("%s(%s)" % (TPL_SAVE, ", ".join(json.dumps(x) for x in ("astf", "astfmode", "astf", "astfForm", "T custom mix")))))
        self.dt.js("document.querySelector('[data-name=\"profile\"] [data-v=\"http\"]').click(); document.querySelector('[data-name=\"astfunit\"] [data-v=\"cps\"]').click()")
        got = json.loads(self.dt.js("%s(%s)" % (TPL_LOAD, ", ".join(json.dumps(x) for x in ("astf", "astfmode", "cpsmax", "astfForm", "T custom mix")))))
        self.assertEqual(got["params"]["apps"], {"https": 60, "voice": 30, "dns": 10})
        self.assertEqual((got["params"]["profile"], got["params"]["rate_unit"], got["params"]["gbps"]), ("custom", "gbps", 2))
        # run it with DNS failing: the result names DNS, the report has the table
        harness.FAKE_APP_FAIL["dns"] = 4
        try:
            self.dt.js("document.getElementById('astfStart').click()")
            for _ in range(60):
                if self.dt.js("!!document.querySelector('#astfResult table.apps')"):
                    break
                time.sleep(0.2)
            text = self.dt.js("document.getElementById('astfResult').innerText")
            self.assertIn("DNS lookups: only 96 % of connections worked", text)
            self.assertEqual(self.dt.js("document.querySelectorAll('#astfResult table.apps tbody tr').length"), 3)
            self.assertNoErrors("the custom mix result")
            rid = self.engine.test["id"]
            for _ in range(50):
                if (self.engine.test or {}).get("saved"):
                    break
                time.sleep(0.1)
            self.open("/report?id=" + rid)
            rep = self.dt.js("document.body.innerText")
            for want in ("Per application", "Encrypted web (HTTPS) 60 %", "Speed asked", "2 Gbit/s", "at least 99 % of connections work, for every application"):
                self.assertIn(want, rep)
            self.assertEqual(self.dt.js("document.querySelectorAll('table.apps tr.worse').length"), 1)
            self.assertNoErrors("the custom mix report")
            self.engine.delete_result(rid)
        finally:
            harness.FAKE_APP_FAIL.clear()
            for t in self.H.templates.list():
                self.H.templates.delete(t["id"])

    def test_12_update_the_tester(self):
        import test_selfupdate as TS
        u = self.H.updater
        saved = (u.helper, u.setup_file, u.prev_dir, u.sudo, u.helper_args, u.version)
        tmp = tempfile.mkdtemp(dir=harness.TMP)
        try:
            self.open("/whatsnew#update")
            self.assertTrue(self.dt.js("document.getElementById('dlgUpd').open"), "#update opens the dialog")
            self.assertIn("install this tester once", self.dt.js("document.getElementById('updWhyNot').textContent"))
            self.assertTrue(self.dt.js("document.getElementById('updPick').hidden"))
            self.assertNoErrors("the update dialog without the helper")
            TS.fake_tester(u, tmp, data=os.path.dirname(u.dir))
            u.version = "1.0.0"
            pkg = base64.b64encode(TS.package()).decode()
            self.open("/whatsnew")
            self.dt.js("document.getElementById('btnUpd').click()")
            time.sleep(0.5)
            self.assertFalse(self.dt.js("document.getElementById('updPick').hidden"))
            # choosing the file = this upload, then the dialog shows what it found
            self.dt.js("""(async () => { const b = Uint8Array.from(atob('%s'), (c) => c.charCodeAt(0));
              await fetch('/api/update/upload', {method: 'POST', headers: {'Content-Type': 'application/gzip'}, body: b});
              U = await updGet(); updRender(); })()""" % pkg)
            time.sleep(0.5)
            self.assertIn("version 9.9.9, newer than 1.0.0", self.dt.js("document.getElementById('updVer').textContent"))
            self.assertIn("Something new", self.dt.js("document.getElementById('updChanges').textContent"))
            self.assertEqual(self.dt.js("document.getElementById('updGo').textContent"), "Check and install 9.9.9")
            self.dt.js("document.getElementById('updGo').click()")
            time.sleep(0.3)
            self.assertIn("password", self.dt.js("document.getElementById('updMsg').textContent"))
            self.dt.js("document.getElementById('updPw').value = %s; document.getElementById('updGo').click()" % json.dumps(harness.PASSWORD))
            for _ in range(100):
                if "installed and running" in self.dt.js("document.getElementById('updResult').textContent"):
                    break
                time.sleep(0.2)
            self.assertIn("Version 9.9.9 is installed and running", self.dt.js("document.getElementById('updResult').textContent"))
            self.assertEqual(self.dt.js("document.querySelectorAll('#updSteps li.ok').length"), 5)
            self.assertIn("Tests passed: ALL PASSED", self.dt.js("document.getElementById('updSteps').textContent"))
            self.assertFalse(self.dt.js("document.getElementById('updReload').hidden"))
            self.assertIn("go back to 1.0.0", self.dt.js("document.getElementById('updNow').textContent"))
            self.assertNoErrors("an update from the web page")
            with open(os.path.join(tmp, "trex-web", "VERSION")) as f:
                self.assertEqual(f.read().strip(), "9.9.9")
        finally:
            if u.thread:
                u.thread.join(10)
            u.helper, u.setup_file, u.prev_dir, u.sudo, u.helper_args, u.version = saved
            u.discard()
            for n in ("status.json", "helper.json"):
                try:
                    os.remove(os.path.join(u.dir, n))
                except OSError:
                    pass

    def test_13_trex_engine(self):
        import test_trexmgr as TT
        m = self.H.trexmgr
        saved = (m.helper, m.conf, m.root, m.link, m.sudo, m.helper_args, m.fetch)
        tmp = tempfile.mkdtemp(dir=harness.TMP)
        try:
            self.open("/whatsnew#trex")
            self.assertTrue(self.dt.js("document.getElementById('dlgTrex').open"), "#trex opens the dialog")
            self.assertIn("1.32.0", self.dt.js("document.getElementById('trWhyNot').textContent"))
            self.assertNoErrors("the TRex dialog without the helper")
            f = TT.fake_trex(m, tmp)
            with open(os.path.join(f["site"], "v3.09.tar.gz"), "wb") as fh:
                fh.write(TT.trex_tgz("v3.09"))
            self.open("/whatsnew")
            self.dt.js("document.getElementById('btnTrex').click()")
            time.sleep(0.6)
            self.assertIn("TRex v3.07", self.dt.js("document.getElementById('trNow').textContent"))
            self.assertEqual(self.dt.js("document.getElementById('trNewHead').textContent"), "New at Cisco: v3.09, v3.08")
            self.assertIn("ConnectX-7 support", self.dt.js("document.getElementById('trNotes').textContent"))
            self.assertEqual(self.dt.js("document.getElementById('trInstallNewest').textContent"), "Download and install v3.09")
            self.assertIn("in use", self.dt.js("document.getElementById('trHere').textContent"))
            self.dt.js("document.getElementById('trInstallNewest').click()")
            time.sleep(0.3)
            self.assertIn("password", self.dt.js("document.getElementById('trMsg').textContent"))
            self.dt.js("document.getElementById('trPw').value = %s; document.getElementById('trInstallNewest').click()" % json.dumps(harness.PASSWORD))
            for _ in range(100):
                if "in use" in self.dt.js("document.getElementById('trResult').textContent"):
                    break
                time.sleep(0.2)
            self.assertIn("TRex v3.09 is in use", self.dt.js("document.getElementById('trResult').textContent"))
            self.assertEqual(self.dt.js("document.querySelectorAll('#trSteps li.ok').length"), 5)
            self.assertIn("TRex v3.09", self.dt.js("document.getElementById('trNow').textContent"))
            self.assertIn("This is the newest TRex (v3.09)", self.dt.js("document.getElementById('trNewHead').textContent"))
            self.assertEqual(self.dt.js("document.querySelectorAll('#trHere [data-use]').length"), 1, "v3.07 can be used again")
            self.assertNoErrors("installing a TRex version from the web page")
        finally:
            m.helper, m.conf, m.root, m.link, m.sudo, m.helper_args, m.fetch = saved
            for n in ("trex-status.json", "trex-helper.json", "trex-running.json"):
                try:
                    os.remove(os.path.join(m.dir, n))
                except OSError:
                    pass
            try:
                os.remove(m.cache_file)
            except OSError:
                pass

    def test_14_update_in_the_top_bar(self):
        self.open("/")
        self.assertTrue(self.dt.js("!!document.getElementById('btnUpdate').offsetParent"), "full access sees ⬆ Update")
        self.assertTrue(self.dt.js("document.getElementById('btnUpdate').href.endsWith('/whatsnew#update')"))
        self.dt.js("document.body.classList.add('ro')")
        self.assertFalse(self.dt.js("!!document.getElementById('btnUpdate').offsetParent"), "hidden for read-only users")
        self.open("/whatsnew#update")
        self.dt.js("document.querySelector('#updTrexLink a').click()")
        time.sleep(0.5)
        self.assertTrue(self.dt.js("document.getElementById('dlgTrex').open && !document.getElementById('dlgUpd').open"))
        self.assertNoErrors("Update in the top bar")


if __name__ == "__main__":
    unittest.main()
