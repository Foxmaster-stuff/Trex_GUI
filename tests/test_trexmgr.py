"""TRex versions from the web page: Cisco's release list and notes, and the root helper's trex job (run as this user
against a temporary /opt/trex, with a fake systemctl and a fake Cisco site made of files): install, the automatic
switch back when a version does not start, switching, removing, unsafe files, and who may do it."""
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest

import harness
from harness import Client
import trexmgr

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")
HELPER = os.path.join(WEB, "updater.py")

NOTES_HTML = """<html><body><div class="sect1"><h2 id="_release_3_09">Release 3.09</h2><div class="sectionbody">
<div class="ulist"><ul><li><p>Faster &amp; better
ConnectX-7 support</p></li><li><p>Bug fixes</p><div class="ulist"><ul><li><p>ASTF crash fixed</p></li></ul></div></li></ul></div></div></div>
<div class="sect1"><h2 id="_release_3_08">Release 3.08</h2><div class="sectionbody"><div class="ulist"><ul><li><p>
Python 3.12 support (client side)</p></li></ul></div></div></div>
<div class="sect1"><h2 id="_release_3_07">Release 3.07</h2><div class="sectionbody"><h3>Highlights</h3><div class="ulist"><ul>
<li><p>Upgrade to DPDK 25.07</p></li></ul></div></div></div></body></html>"""
LIST_HTML = ('<li><a href="v3.07.tar.gz"> v3.07.tar.gz</a></li><li><a href="v3.09.tar.gz">x</a></li>'
             '<li><a href="v3.08.tar.gz">x</a></li><a href="v2.81-ixgbe.tar.gz">x</a><a href="latest">l</a>')

# The fake systemctl: TRex "answers" (the rpc flag) when the folder /opt/trex/current points at holds a t-rex-64 that
# says ok; restarting the web page reports which TRex it found, like the real web page does once it is connected.
FAKE_SYSTEMCTL = r'''#!%(py)s
import json, os, sys, time
root, flag, upd, log = %(root)r, %(flag)r, %(upd)r, %(log)r
with open(log, "a") as f:
    f.write(" ".join(sys.argv[1:]) + "\n")
cur = os.path.realpath(os.path.join(root, "current"))
good = "ok" in open(os.path.join(cur, "t-rex-64")).read()
act = sys.argv[1]
if act == "start" and "trex-astf.service" in sys.argv and good:
    open(flag, "w").close()
elif act == "stop" and any(u.startswith("trex-") and u != "trex-web.service" for u in sys.argv[2:]):
    if os.path.exists(flag):
        os.remove(flag)
elif act == "restart" and "trex-web.service" in sys.argv and "noweb" in open(os.path.join(cur, "t-rex-64")).read():
    n = int(open(log + ".restarts").read()) if os.path.exists(log + ".restarts") else 0
    open(log + ".restarts", "w").write(str(n + 3))           # the web page cannot load this TRex: systemd keeps restarting it
elif act == "restart" and "trex-web.service" in sys.argv:
    json.dump({"trex": os.path.basename(cur), "state": "ready" if good else "error",
               "message": "" if good else "could not connect", "started": time.time()},
              open(os.path.join(upd, "trex-running.json"), "w"))
elif act == "show":
    print(open(log + ".restarts").read() if os.path.exists(log + ".restarts") else "0")
elif act == "is-active":
    print("active" if os.path.exists(flag) else "inactive")
'''


def trex_tgz(ver, good=True, extra=None, top=None, web=True):
    """A TRex release file like Cisco's: one folder vX.YY with t-rex-64 in it."""
    top = top or ver
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        def add(name, data=b"", kind=tarfile.REGTYPE, link="", mode=0o755):
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname, ti.mode = kind, link, mode
            ti.size = len(data) if kind == tarfile.REGTYPE else 0
            t.addfile(ti, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
        add(top, kind=tarfile.DIRTYPE)
        add(top + "/t-rex-64", b"#!/bin/sh\n# " + (b"ok" if good else b"fails") + (b"" if web else b" noweb") + b"\n")
        add(top + "/so", kind=tarfile.DIRTYPE)
        add(top + "/so/libx.so.1", b"lib", mode=0o4755)                # a set-user-ID bit is dropped
        add(top + "/so/libx.so", kind=tarfile.SYMTYPE, link="libx.so.1")
        add(top + "/so/hard.so", kind=tarfile.LNKTYPE, link=top + "/so/libx.so.1")
        for e in extra or []:
            add(*e)
    return buf.getvalue()


def fake_trex_site(u_tmp):
    """-> (folder of the fake site, helper --url template)"""
    site = os.path.join(u_tmp, "cisco")
    os.makedirs(site)
    return site, "file://" + site + "/{ver}.tar.gz"


class Notes(unittest.TestCase):
    def test_release_list_and_notes(self):
        self.assertEqual(trexmgr.release_list(LIST_HTML), ["v3.07", "v3.08", "v3.09"])
        n = trexmgr.parse_notes(NOTES_HTML)
        self.assertEqual(sorted(n), ["v3.07", "v3.08", "v3.09"])
        self.assertEqual(n["v3.09"][0], {"t": "li", "text": "Faster & better ConnectX-7 support", "level": 1})
        self.assertEqual([x["text"] for x in n["v3.09"]], ["Faster & better ConnectX-7 support", "Bug fixes", "ASTF crash fixed"])
        self.assertEqual(n["v3.09"][2]["level"], 2)
        self.assertEqual(n["v3.07"][0], {"t": "h", "text": "Highlights", "level": 1})
        self.assertEqual(n["v3.08"][0]["text"], "Python 3.12 support (client side)")


def fake_trex(m, tmp):
    """Points TrexManager m at a pretend /opt/trex in tmp (v3.07 in use), the real helper run as this user, a fake
    systemctl and a fake Cisco site. -> dict(root, site, config, log, flag)"""
    root = os.path.join(tmp, "opt-trex")
    os.makedirs(os.path.join(root, "v3.07"))
    with open(os.path.join(root, "v3.07", "t-rex-64"), "w") as f:
        f.write("# ok\n")
    os.symlink(os.path.join(root, "v3.07"), os.path.join(root, "current"))
    flag, log = os.path.join(tmp, "rpc"), os.path.join(tmp, "systemctl.log")
    fake = os.path.join(tmp, "systemctl")
    with open(fake, "w") as f:
        f.write(FAKE_SYSTEMCTL % dict(py=sys.executable, root=root, flag=flag, upd=m.dir, log=log))
    os.chmod(fake, 0o755)
    site, url = fake_trex_site(tmp)
    config = os.path.join(tmp, "config.json")
    with open(config, "w") as f:
        json.dump({"setup": 2, "allow_trex_upload": False}, f)
    hd = os.path.join(tmp, "helper")
    os.makedirs(hd)
    shutil.copy(HELPER, os.path.join(hd, "updater.py"))
    m.helper = os.path.join(hd, "updater.py")
    m.conf = dict(m.conf, setup=2, allow_trex_upload=False)
    m.root, m.link = root, os.path.join(root, "current")
    m.sudo = [sys.executable, m.helper]
    m.helper_args = ["--data", os.path.dirname(m.dir), "--config", config, "--trex-root", root, "--systemctl", fake,
                     "--url", url, "--rpc-check", "import os, sys; sys.exit(0 if os.path.exists(%r) else 1)" % flag,
                     "--trex-wait", "3", "--wait", "4"]
    m.fetch = lambda u: LIST_HTML if u == trexmgr.RELEASES_URL else NOTES_HTML
    m.check(wait=True)
    return dict(root=root, site=site, config=config, log=log, flag=flag)


class Helper(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=harness.TMP)
        self.data = os.path.join(self.tmp, "data")
        self.m = trexmgr.TrexManager(self.data)
        f = fake_trex(self.m, self.tmp)
        self.root, self.site, self.config, self.log, self.flag = f["root"], f["site"], f["config"], f["log"], f["flag"]

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_config(self, **kw):
        with open(self.config, "w") as f:
            json.dump(dict({"setup": 2}, **kw), f)

    def publish(self, ver, **kw):
        with open(os.path.join(self.site, ver + ".tar.gz"), "wb") as f:
            f.write(trex_tgz(ver, **kw))

    def cur(self):
        return os.path.basename(os.path.realpath(os.path.join(self.root, "current")))

    def test_info(self):
        i = self.m.info()
        self.assertEqual(i["in_use"], "v3.07")
        self.assertEqual(i["newest"], "v3.09")
        self.assertEqual([x["version"] for x in i["newer"]], ["v3.09", "v3.08"], "newest first")
        self.assertEqual(i["newer"][0]["notes"][0]["text"], "Faster & better ConnectX-7 support")
        self.assertEqual(i["installed"], [{"version": "v3.07", "in_use": True, "size": 5}])
        self.assertTrue(i["can_manage"])
        self.assertIsNone(i["error"])
        self.m.fetch = lambda url: (_ for _ in ()).throw(OSError("network unreachable"))
        self.m.check(wait=True)
        i = self.m.info()
        self.assertIn("Could not reach Cisco", i["error"])
        self.assertEqual(i["newest"], "v3.09", "the last good list is kept")

    def test_install_then_switch_back_then_remove(self):
        self.publish("v3.09")
        self.m.install("v3.09")
        st = self.m.state()
        self.assertEqual(st["phase"], "done", st)
        self.assertEqual(self.cur(), "v3.09")
        d = os.path.join(self.root, "v3.09")
        self.assertEqual(os.readlink(os.path.join(d, "so", "libx.so")), "libx.so.1")
        self.assertEqual(os.stat(os.path.join(d, "so", "libx.so.1")).st_mode & 0o7777, 0o755, "no set-user-ID bit")
        self.assertTrue(os.path.isfile(os.path.join(d, "so", "hard.so")))
        self.assertEqual([n for n in os.listdir(self.root) if n.startswith(".")], [], "download and unpack folder cleaned up")
        with open(self.log) as f:
            log = f.read()
        self.assertIn("start trex-astf.service", log, "realistic traffic mode was checked")
        self.assertLess(log.index("stop trex-web.service"), log.index("start trex-astf.service"))
        with self.assertRaises(ValueError):
            self.m.remove("v3.09")                       # in use
        with self.assertRaises(ValueError):
            self.m.install("v3.09")                      # already here
        self.m.switch("v3.07")
        self.assertEqual(self.m.state()["phase"], "done")
        self.assertEqual(self.cur(), "v3.07")
        self.m.remove("v3.09")
        self.assertEqual(self.m.state()["phase"], "done")
        self.assertFalse(os.path.exists(d))
        self.assertEqual([x["version"] for x in self.m.info()["installed"]], ["v3.07"])

    def test_a_version_that_does_not_start_is_switched_back(self):
        self.publish("v3.08", good=False)
        self.m.install("v3.08")
        st = self.m.state()
        self.assertEqual(st["phase"], "rolled_back", st)
        self.assertIn("did not start in realistic traffic mode", st["message"])
        self.assertIn("TRex v3.07 is in use again", st["message"])
        self.assertIn("stays on this tester", st["message"])
        self.assertEqual(self.cur(), "v3.07")
        self.assertTrue(os.path.isdir(os.path.join(self.root, "v3.08")))
        info = self.m.info()
        self.assertEqual([x["version"] for x in info["installed"]], ["v3.08", "v3.07"])

    def test_a_version_the_web_page_cannot_use_is_switched_back_quickly(self):
        self.publish("v3.08", web=False)
        t0 = time.time()
        self.m.install("v3.08")
        st = self.m.state()
        self.assertEqual(st["phase"], "rolled_back", st)
        self.assertIn("stopped right after starting", st["message"])
        self.assertLess(time.time() - t0, 3.5, "does not wait for the full time limit")
        self.assertEqual(self.cur(), "v3.07")

    def test_unsafe_files_are_refused(self):
        cases = {
            "v3.09": [("v3.09/so/evil", b"", tarfile.SYMTYPE, "../../../etc/passwd")],
            "v3.10": [("v3.10/abs", b"", tarfile.SYMTYPE, "/etc/shadow")],
            "v3.11": [("v3.11/up", b"", tarfile.SYMTYPE, "."), ("v3.11/up/x", b"", tarfile.SYMTYPE, "../../escape")],
            "v3.12": [("v3.12/dev", b"", tarfile.CHRTYPE)],
            "v3.13": [("other/file", b"x")],
        }
        for ver, extra in cases.items():
            with self.subTest(ver=ver):
                self.publish(ver, extra=extra)
                rel = self.m.releases()
                rel["versions"].append(ver)
                self.m._write(None, rel, self.m.cache_file)
                self.m.install(ver)
                st = self.m.state()
                self.assertEqual(st["phase"], "failed", st)
                self.assertIn("v3.07 is still in use", st["message"])
                self.assertFalse(os.path.exists(os.path.join(self.root, ver)))
                self.assertEqual(self.cur(), "v3.07")
                self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape")))
        self.publish("v3.09", top="v9.99")
        self.m.install("v3.09")
        self.assertIn("holds v9.99, not v3.09", self.m.state()["message"])

    def test_upload_only_when_switched_on(self):
        data = trex_tgz("v3.10")
        with self.assertRaises(ValueError):
            self.m.upload(io.BytesIO(data), len(data))
        self.m.conf = dict(self.m.conf, allow_trex_upload=True)
        self.m.upload(io.BytesIO(data), len(data))
        self.m.install("upload")
        st = self.m.state()
        self.assertEqual(st["phase"], "failed", "the helper's own setting (install.sh) decides, not the web page's")
        self.assertIn("switched off", st["message"])
        self.set_config(allow_trex_upload=True)
        self.m.upload(io.BytesIO(data), len(data))
        self.m.install("upload")
        self.assertEqual(self.m.state()["phase"], "done", self.m.state())
        self.assertEqual(self.cur(), "v3.10")
        self.assertFalse(os.path.exists(self.m.upload_path), "the uploaded file is removed")
        with self.assertRaises(ValueError):
            self.m.upload(io.BytesIO(b"not gzip"), 8)

    def test_requests_are_checked(self):
        with self.assertRaises(ValueError):
            self.m.install("v9.99")                      # not in Cisco's list
        with self.assertRaises(ValueError):
            self.m.install("../../etc")
        with self.assertRaises(ValueError):
            self.m.switch("v3.07")                       # already in use
        # a request the web page did not just write is refused by the helper
        self.m._write("trex-request.json", {"action": "remove", "version": "v3.07", "time": time.time() - 3600})
        import subprocess
        subprocess.run(self.m.sudo + ["trex"] + self.m.helper_args, capture_output=True)
        self.assertIn("no recent request", self.m.state()["message"])
        self.m._write("trex-request.json", {"action": "switch", "version": "v3.07/../../x", "time": time.time()})
        subprocess.run(self.m.sudo + ["trex"] + self.m.helper_args, capture_output=True)
        self.assertIn("not a TRex version name", self.m.state()["message"])
        self.assertTrue(os.path.isdir(os.path.join(self.root, "v3.07")))


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.H = s["H"]
        cls.c = Client(s["url"])
        cls.c.login()

    def test_who_may_change_trex(self):
        code, info = self.c.get("/api/trex")
        self.assertEqual(code, 200)
        self.assertFalse(info["can_manage"], "no helper in the test setup")
        self.assertIn("1.32.0", info["why_not"])
        code, out = self.c.post("/api/trex/switch", {"version": "v3.07", "password": "wrong"})
        self.assertEqual(code, 403)
        self.assertIn("Wrong password", out["error"])
        code, out = self.c.post("/api/trex/install", {"version": "v3.08", "password": harness.PASSWORD})
        self.assertEqual(code, 400)
        self.assertIn("1.32.0", out["error"])
        code, tok = self.c.post("/api/tokens", {"name": "full token", "scope": "full"})
        try:
            t = Client(self.c.base, token=tok["token"])
            self.assertEqual(t.get("/api/trex")[0], 200, "scripts may read which TRex runs")
            self.assertEqual(t.post("/api/trex/switch", {"version": "v3.07", "password": harness.PASSWORD})[0], 403)
            self.assertEqual(t.post("/api/trex/check")[0], 403)
            self.assertEqual(t.req("POST", "/api/trex/upload", b"\x1f\x8b", ctype="application/gzip")[0], 401)
        finally:
            self.c.post("/api/tokens/%s/delete" % tok["id"])
        code, out = self.c.req("POST", "/api/trex/upload", b"\x1f\x8bxx", ctype="application/gzip")
        self.assertEqual(code, 400)
        self.assertIn("switched off", out["error"])


if __name__ == "__main__":
    unittest.main()
