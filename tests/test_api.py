"""The web server end to end on a local port: login, rights, starting a test, results, reports, backup."""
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
        for path in ("/", "/report", "/dashboard", "/versions", "/static/app.js"):
            with self.subTest(path=path):
                code, body = self.admin.get(path, raw=True)
                self.assertEqual(code, 200)
                self.assertGreater(len(body), 500)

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
        code, full = self.admin.post("/api/tokens", {"name": "full test"})
        self.assertEqual(Client(self.url, token=full["token"]).post("/api/tokens", {"name": "x"})[0], 403)   # tokens cannot make tokens

    def test_backup_download(self):
        code, body = self.admin.get("/api/backup?results=0", raw=True)
        self.assertEqual(code, 200)
        self.assertEqual(body[:2], b"\x1f\x8b")                         # gzip

    def test_capture_names_cannot_escape_the_folder(self):
        for name in ("..%2Fconfig.json", "x.json", "nothing.pcap"):
            self.assertEqual(self.admin.get("/api/capture/" + name)[0], 404)


if __name__ == "__main__":
    unittest.main()
