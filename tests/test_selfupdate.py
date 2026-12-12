"""Updating the tester from the web page: package checks, the tests-then-install flow with the real helper
(run as a normal user against temporary folders), the automatic put-back, going back, and who may do it."""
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
import selfupdate

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "web")
HELPER = os.path.join(WEB, "updater.py")
with open(HELPER) as _f:
    HELPER_TEXT = _f.read()
CHANGELOG = """# Release notes

## 9.9.9 (2026-12-31): the future

**Added**
- Something new.

## 1.5.0 (2026-06-01): middle

**Fixed**
- A fix.

## 1.0.0 (2026-01-01): first
"""


def package(version="9.9.9", tests_ok=True, setup=1, helper=None, extra=None, top=None, crash=False, drop=()):
    """A package like make-package.sh builds, small: -> bytes of the .tar.gz"""
    top = top or "trex-traffic-tester-%s" % version
    files = {
        "VERSION": version + "\n",
        "CHANGELOG.md": CHANGELOG,
        "install.py": "SYSTEM_SETUP = %d\n" % setup,
        "web/server.py": "# server %s%s\n" % (version, " crash" if crash else ""),
        "web/engine.py": "# engine %s\n" % version,
        "web/static/app.js": "// app %s\n" % version,
        "web/updater.py": helper if helper is not None else HELPER_TEXT,
        "tests/run.py": "import sys\nprint('ALL PASSED: 3 tests' if %r else 'FAILED: 1 test')\nsys.exit(0 if %r else 1)\n" % (tests_ok, tests_ok),
    }
    files.update(extra or {})
    for d in drop:
        files.pop(d)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        for name, text in files.items():
            data = text.encode()
            ti = tarfile.TarInfo("%s/%s" % (top, name))
            ti.size, ti.mode = len(data), 0o644
            t.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def evil(kind):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        good = tarfile.open(fileobj=io.BytesIO(package()), mode="r:gz")
        for m in good.getmembers():
            t.addfile(m, good.extractfile(m))
        ti = tarfile.TarInfo({"link": "trex-traffic-tester-9.9.9/web/static/x.js", "dots": "trex-traffic-tester-9.9.9/../../etc/x",
                              "abs": "/etc/x", "two": "other/README"}[kind])
        if kind == "link":
            ti.type, ti.linkname = tarfile.SYMTYPE, "/etc/shadow"
            t.addfile(ti)
        else:
            ti.size = 1
            t.addfile(ti, io.BytesIO(b"x"))
    return buf.getvalue()


def fake_tester(u, tmp, data=None):
    """Points Updater u at a pretend installed tester (version 1.0.0) in tmp, with the real helper run as this user.
    data: the folder u keeps its files in (the helper must use the same). -> the app folder"""
    app = os.path.join(tmp, "trex-web")
    data = data or os.path.join(app, "data")
    os.makedirs(os.path.join(app, "static"))
    os.makedirs(os.path.join(app, "data"), exist_ok=True)
    os.makedirs(data, exist_ok=True)
    for name, text in (("VERSION", "1.0.0\n"), ("server.py", "# server 1.0.0\n"), ("engine.py", "# engine 1.0.0\n"),
                       ("static/app.js", "// app 1.0.0\n"), ("data/config.json", '{"keep": true}')):
        with open(os.path.join(app, name), "w") as f:
            f.write(text)
    hd = os.path.join(tmp, "helper")
    os.makedirs(hd)
    shutil.copy(HELPER, os.path.join(hd, "updater.py"))
    with open(os.path.join(hd, "SETUP"), "w") as f:
        f.write("1\n")
    upd = os.path.join(data, "update")
    # the "restart": the web service comes back and reports its version, unless its server.py says crash
    restart = ("import json, time, os\napp = %r\nsrv = open(os.path.join(app, 'server.py')).read()\n"
               "if 'crash' not in srv:\n    json.dump({'version': open(os.path.join(app, 'VERSION')).read().strip(), 'started': time.time()},"
               " open(os.path.join(%r, 'running.json'), 'w'))\n") % (app, upd)
    u.helper, u.setup_file = os.path.join(hd, "updater.py"), os.path.join(hd, "SETUP")
    u.prev_dir = app + ".prev"
    u.sudo = [sys.executable, u.helper]
    u.helper_args = ["--app", app, "--data", data, "--restart", restart, "--wait", "4"]
    return app


class Flow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(dir=harness.TMP)
        self.data = os.path.join(self.tmp, "trex-web", "data")
        os.makedirs(self.data)
        self.u = selfupdate.Updater(self.data, "1.0.0")
        shutil.rmtree(os.path.join(self.tmp, "trex-web"))
        self.app = fake_tester(self.u, self.tmp)
        os.makedirs(self.u.dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def read(self, name):
        with open(os.path.join(self.app, name)) as f:
            return f.read()

    def upload(self, data):
        return self.u.upload(io.BytesIO(data), len(data))

    def wait(self, *phases, secs=30):
        end = time.time() + secs
        while time.time() < end:
            st = self.u.state() or {}
            if st.get("phase") in phases:
                if self.u.thread:
                    self.u.thread.join(10)
                return self.u.state()
            time.sleep(0.2)
        self.fail("no %s, last state %s" % (phases, self.u.state()))

    def test_checks_the_package(self):
        info = self.upload(package())
        self.assertEqual((info["version"], info["direction"], info["needs_install_sh"]), ("9.9.9", "newer", False))
        self.assertIn("Something new", info["changes"])
        self.assertIn("A fix", info["changes"])
        self.assertNotIn("first", info["changes"], "only the versions after the installed one")
        self.assertEqual(self.upload(package("1.0.0"))["direction"], "same")
        self.assertEqual(self.upload(package("0.9.0"))["direction"], "older")
        info = self.upload(package(setup=2))
        self.assertTrue(info["needs_install_sh"])
        self.assertIn("system setup", info["why"])
        info = self.upload(package(helper="# another helper\n"))
        self.assertTrue(info["needs_install_sh"])
        self.assertIn("update helper", info["why"])
        for kind, why in (("link", "unsafe"), ("dots", "unsafe"), ("abs", "unsafe"), ("two", "one folder")):
            with self.subTest(kind=kind):
                with self.assertRaises(ValueError) as cm:
                    self.upload(evil(kind))
                self.assertIn(why, str(cm.exception))
                self.assertFalse(os.path.exists(self.u.stage), "a refused package is not kept")
        with self.assertRaises(ValueError) as cm:
            self.upload(b"not a package at all")
        self.assertIn("not a tester package", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.upload(package(drop=("tests/run.py",)))
        self.assertIn("tests/run.py is missing", str(cm.exception))
        with self.assertRaises(ValueError):
            self.u.apply()                                       # nothing staged now

    def test_install_then_go_back(self):
        self.upload(package())
        self.u.apply()
        st = self.wait("done", "failed", "rolled_back")
        self.assertEqual(st["phase"], "done", st)
        self.assertEqual(self.read("VERSION").strip(), "9.9.9")
        self.assertEqual(self.read("server.py"), "# server 9.9.9\n")
        self.assertEqual(self.read("static/app.js"), "// app 9.9.9\n")
        self.assertEqual(self.read("data/config.json"), '{"keep": true}', "the data folder is never touched")
        self.assertFalse(os.path.exists(os.path.join(self.app, "install.py")), "only the web app files are copied")
        self.assertEqual(self.u.info()["previous"], "1.0.0")
        self.u.version = "9.9.9"                                 # what the restarted service would say
        self.u.rollback()
        st = self.wait("done", "failed", "rolled_back")
        self.assertEqual(st["phase"], "done", st)
        self.assertEqual(self.read("VERSION").strip(), "1.0.0")
        self.assertEqual(self.read("server.py"), "# server 1.0.0\n")
        self.assertEqual(self.u.info()["previous"], "9.9.9", "going back again returns to where we came from")
        self.assertEqual(self.read("data/config.json"), '{"keep": true}')

    def test_failing_tests_install_nothing(self):
        self.upload(package(tests_ok=False))
        self.u.apply()
        st = self.wait("failed", "done")
        self.assertEqual(st["phase"], "failed")
        self.assertIn("tests failed", st["message"])
        self.assertIn("FAILED", st["log"])
        self.assertEqual(self.read("VERSION").strip(), "1.0.0")

    def test_a_version_that_does_not_start_is_put_back(self):
        self.upload(package(crash=True))
        self.u.apply()
        st = self.wait("rolled_back", "failed", "done")
        self.assertEqual(st["phase"], "rolled_back", st)
        self.assertIn("did not start", st["message"])
        self.assertEqual(self.read("VERSION").strip(), "1.0.0")
        self.assertEqual(self.read("server.py"), "# server 1.0.0\n")

    def test_refusals(self):
        self.upload(package("0.9.0"))
        with self.assertRaises(ValueError) as cm:
            self.u.apply()
        self.assertIn("older", str(cm.exception))
        self.upload(package(setup=5))
        with self.assertRaises(ValueError) as cm:
            self.u.apply()
        self.assertIn("install.sh", str(cm.exception))
        with self.assertRaises(ValueError):
            self.u.rollback()                                    # no previous version yet
        self.u.helper = os.path.join(self.tmp, "nothing.py")
        self.assertFalse(self.u.info()["can_update"])
        self.assertIn("install this tester once", self.u.info()["why_not"])


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.H = s["H"]
        cls.c = Client(s["url"])
        cls.c.login()

    def tearDown(self):
        self.H.updater.discard()

    def test_who_may_update(self):
        code, info = self.c.get("/api/update")
        self.assertEqual(code, 200)
        self.assertFalse(info["can_update"], "no helper in the test setup")
        code, out = self.c.req("POST", "/api/update/upload", package(), ctype="application/gzip")
        self.assertEqual(code, 200, out)
        self.assertEqual(out["version"], "9.9.9")
        code, out = self.c.post("/api/update/apply", {"password": "wrong"})
        self.assertEqual(code, 403)
        self.assertIn("Wrong password", out["error"])
        code, out = self.c.post("/api/update/apply", {"password": harness.PASSWORD})
        self.assertEqual(code, 400)
        self.assertIn("install this tester once", out["error"])
        code, tok = self.c.post("/api/tokens", {"name": "full token", "scope": "full"})
        try:
            t = Client(self.c.base, token=tok["token"])
            self.assertEqual(t.get("/api/update")[0], 401, "API tokens cannot update")
            self.assertEqual(t.req("POST", "/api/update/upload", package(), ctype="application/gzip")[0], 401)
            self.assertEqual(t.post("/api/update/apply", {"password": harness.PASSWORD})[0], 403)
        finally:
            self.c.post("/api/tokens/%s/delete" % tok["id"])
        self.assertEqual(self.c.req("POST", "/api/update/upload", package(), ctype="application/octet-stream")[0], 415)
        code, out = self.c.post("/api/update/discard")
        self.assertEqual((code, out["staged"]), (200, None))


if __name__ == "__main__":
    unittest.main()
