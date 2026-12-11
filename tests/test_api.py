"""The web server end to end on a local port: login, rights, starting a test, results, reports, backup."""
import os
import unittest

import harness
from harness import Client


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.url, cls.engine = s["url"], s["H"].engine
        cls.admin = Client(cls.url)
        code, out = cls.admin.login()
        assert code == 200 and out["role"] == "admin", (code, out)

    def test_login(self):
        c = Client(self.url)
        self.assertEqual(c.get("/api/status")[0], 401)
        self.assertEqual(c.login("wrong")[0], 403)
        self.assertEqual(c.login()[0], 200)
        self.assertEqual(c.get("/api/me")[1]["role"], "admin")
        c.post("/api/logout")
        self.assertEqual(c.get("/api/status")[0], 401)

    def test_pages_need_a_login(self):
        c = Client(self.url)
        code, body = c.get("/", raw=True)
        self.assertIn(b"password", body.lower())                       # the login page
        for path in ("/", "/report", "/dashboard", "/versions", "/manual", "/whatsnew", "/static/app.js"):
            with self.subTest(path=path):
                code, body = self.admin.get(path, raw=True)
                self.assertEqual(code, 200)
                self.assertGreater(len(body), 500)

    def test_release_notes(self):
        self.assertEqual(Client(self.url).get("/api/changelog")[0], 401)
        with open(os.path.join(os.path.dirname(harness.WEB), "VERSION")) as f:
            version = f.read().strip()
        code, j = self.admin.get("/api/changelog")
        self.assertEqual((code, j["version"]), (200, version))
        self.assertIn("## %s (" % version, j["text"])
        self.assertEqual(self.admin.get("/api/me")[1]["version"], version)

    def test_post_needs_json_and_same_origin(self):
        self.assertEqual(self.admin.req("POST", "/api/stop", b"x", ctype="text/plain")[0], 415)
        self.assertEqual(self.admin.post("/api/stop", headers={"Origin": "http://evil.example"})[0], 403)

    def test_status(self):
        code, st = self.admin.get("/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(st["state"], "ready")
        self.assertEqual(len(st["ports"]), 2)
        self.assertIn("vlan", st["ports"][0]["cfg"])

    def test_start_validates(self):
        code, out = self.admin.post("/api/start", {"kind": "stl", "params": {"frame_size": 10}})
        self.assertEqual(code, 400)
        self.assertIn("between", out["error"])

    def test_run_a_test_and_open_its_result(self):
        code, out = self.admin.post("/api/start", {"kind": "stl", "params": {"frame_size": 64, "duration": 5}, "device": "API-TEST"})
        self.assertEqual(code, 200, out)
        t = harness.wait_saved(self.engine)
        self.assertEqual(t["summary"]["status"], "pass")
        code, lst = self.admin.get("/api/results")
        mine = [r for r in lst if r["id"] == t["id"]]
        self.assertEqual(len(mine), 1)
        code, r = self.admin.get("/api/results/" + t["id"])
        self.assertEqual(r["device"], "API-TEST")
        self.assertEqual(self.admin.post("/api/results/%s/delete" % t["id"])[0], 200)
        self.assertEqual(self.admin.get("/api/results/" + t["id"])[0], 404)

    def test_viewer_and_read_tokens_cannot_change_anything(self):
        code, out = self.admin.post("/api/access/viewer", {"password": "look-only-1", "current": harness.PASSWORD})
        self.assertEqual(code, 200, out)
        v = Client(self.url)
        self.assertEqual(v.login("look-only-1")[1]["role"], "viewer")
        self.assertEqual(v.get("/api/status")[0], 200)
        self.assertEqual(v.post("/api/stop")[0], 403)
        self.assertEqual(v.get("/api/backup")[0], 403)
        code, tok = self.admin.post("/api/tokens", {"name": "read test", "scope": "read"})
        self.assertEqual(code, 200, tok)
        r = Client(self.url, token=tok["token"])
        self.assertEqual(r.get("/api/results")[0], 200)
        self.assertEqual(r.post("/api/start", {"kind": "stl", "params": {}})[0], 403)
        self.assertEqual(r.req("POST", "/api/pcaps/upload?name=x.pcap", b"x" * 40, ctype="application/octet-stream")[0], 403)
        code, full = self.admin.post("/api/tokens", {"name": "full test"})
        self.assertEqual(Client(self.url, token=full["token"]).post("/api/tokens", {"name": "x"})[0], 403)   # tokens cannot make tokens

    def test_capture_files(self):
        import os
        import pcapgen
        import test_replay
        path = os.path.join(harness.TMP, "api.pcap")
        test_replay.sample(path)
        raw = open(path, "rb").read()
        up = lambda c, ctype="application/octet-stream": c.req("POST", "/api/pcaps/upload?name=api.pcap", raw, ctype=ctype)
        self.assertEqual(up(self.admin, "application/json")[0], 415)
        self.assertEqual(up(Client(self.url))[0], 401)
        code, m = up(self.admin)
        self.assertEqual(code, 200, m)
        self.assertEqual(m["info"]["usable"], 5)
        code, junk = self.admin.req("POST", "/api/pcaps/upload?name=junk.pcap", b"nonsense" * 10, ctype="application/octet-stream")
        self.assertEqual(code, 400)
        self.assertIn("not a capture file", junk["error"])
        code, lst = self.admin.get("/api/pcaps")
        self.assertIn(m["id"], [f["id"] for f in lst["files"]])
        code, out = self.admin.post("/api/start", {"kind": "replay", "params": {"file": m["id"], "speedup": 2, "repeat": 3}})
        self.assertEqual(code, 200, out)
        t = harness.wait_saved(self.engine)
        self.assertEqual(t["summary"]["status"], "pass")
        self.assertTrue(t["title"].startswith("Replay: api.pcap"))
        self.assertEqual(self.admin.post("/api/pcaps/%s/delete" % m["id"])[0], 200)
        self.assertEqual(self.admin.post("/api/pcaps/%s/delete" % m["id"])[0], 400)
        self.assertEqual(self.admin.post("/api/pcaps/cap:x.pcap/delete")[0], 400)

    def test_backup_download(self):
        code, body = self.admin.get("/api/backup?results=0", raw=True)
        self.assertEqual(code, 200)
        self.assertEqual(body[:2], b"\x1f\x8b")                         # gzip

    def test_capture_names_cannot_escape_the_folder(self):
        for name in ("..%2Fconfig.json", "x.json", "nothing.pcap"):
            self.assertEqual(self.admin.get("/api/capture/" + name)[0], 404)


if __name__ == "__main__":
    unittest.main()
