"""Test templates: named test setups that can be run, queued and filled in again."""
import unittest

import harness
from harness import Client

BLAST = {"frame_size": 512, "rate_value": 10, "rate_unit": "percent", "duration": 10}


class Templates(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.H, cls.engine = s["H"], s["H"].engine
        cls.c = Client(s["url"])
        cls.c.login()

    def setUp(self):
        for t in self.H.templates.list():
            self.H.templates.delete(t["id"])

    def save(self, **kw):
        body = dict({"name": "Blast 512", "kind": "stl", "params": BLAST, "form": {"tab": "stl", "form": "stlForm", "fields": {}}}, **kw)
        return self.c.post("/api/templates", body)

    def test_save_list_and_refuse_bad_ones(self):
        code, t = self.save(note="after every update")
        self.assertEqual(code, 200, t)
        self.assertIn("512", t["title"])
        self.assertGreater(t["duration"], 0)
        code, lst = self.c.get("/api/templates")
        self.assertEqual([x["name"] for x in lst], ["Blast 512"])
        self.assertEqual(lst[0]["note"], "after every update")
        for bad, why in ((dict(name=""), "name"), (dict(kind="nope"), "Unknown"), (dict(params={"frame_size": 10}), ""),
                         (dict(name="blast  512"), "already exists")):
            code, out = self.save(**bad)
            self.assertEqual(code, 400, bad)
            self.assertIn(why, out["error"])
        code, t2 = self.save(name="BLAST 512", replace=True, params=dict(BLAST, frame_size=1518))
        self.assertEqual((code, t2["id"]), (200, t["id"]), "replace keeps the same template")
        self.assertEqual(len(self.H.templates.list()), 1)

    def test_rename_and_delete(self):
        a = self.save()[1]
        self.save(name="Other")
        self.assertEqual(self.c.post("/api/templates/%s/rename" % a["id"], {"name": "Other"})[0], 400)
        code, r = self.c.post("/api/templates/%s/rename" % a["id"], {"name": "Nightly", "note": "n"})
        self.assertEqual((code, r["name"], r["note"]), (200, "Nightly", "n"))
        self.assertEqual(self.c.post("/api/templates/%s/delete" % a["id"])[0], 200)
        self.assertEqual(self.c.post("/api/templates/%s/delete" % a["id"])[0], 400)
        self.assertEqual([x["name"] for x in self.c.get("/api/templates")[1]], ["Other"])

    def test_run_uses_the_templates_device_or_the_pages(self):
        own = self.save(name="FW only", device="FW-9")[1]
        anyd = self.save(name="Any device")[1]
        code, out = self.c.post("/api/templates/%s/run" % own["id"], {"device": "SW-1", "version": "3.1"})
        self.assertEqual((code, out["device"]), (200, "FW-9"), out)
        t = harness.wait_saved(self.engine)
        self.assertEqual((t["device"], t["version"], t["params"]["frame_size"]), ("FW-9", "", 512))
        code, out = self.c.post("/api/templates/%s/run" % anyd["id"], {"device": "SW-1", "version": "3.1"})
        t = harness.wait_saved(self.engine)
        self.assertEqual((t["device"], t["version"]), ("SW-1", "3.1"))
        lst = {x["name"]: x for x in self.c.get("/api/templates")[1]}
        self.assertEqual(lst["Any device"]["runs"], 1)
        self.assertTrue(lst["Any device"]["used"])

    def test_queue_and_scripts(self):
        t = self.save(name="Nightly blast", device="FW-9")[1]
        code, it = self.c.post("/api/templates/%s/queue" % t["id"], {})
        self.assertEqual((code, it["device"], it["kind"]), (200, "FW-9", "stl"), it)
        self.H.queue.clear()
        code, out = self.c.post("/api/run", {"template": "nightly BLAST", "params": {"frame_size": 64}})   # by name, settings changed
        self.assertEqual(code, 200, out)
        rec = harness.wait_saved(self.engine)
        self.assertEqual((rec["device"], rec["params"]["frame_size"]), ("FW-9", 64))
        code, out = self.c.post("/api/run", {"template": "no such"})
        self.assertEqual(code, 400)
        self.assertIn("no template", out["error"])

    def test_read_only_can_list_but_not_change(self):
        t = self.save()[1]
        code, tok = self.c.post("/api/tokens", {"name": "read templates", "scope": "read"})
        self.assertEqual(code, 200, tok)
        ro = Client(self.c.base, token=tok["token"])
        self.assertEqual(ro.get("/api/templates")[0], 200)
        self.assertEqual(ro.post("/api/templates", {"name": "x", "kind": "stl", "params": BLAST})[0], 403)
        self.assertEqual(ro.post("/api/templates/%s/run" % t["id"])[0], 403)
        self.assertEqual(ro.post("/api/run", {"template": t["id"]})[0], 403)
        self.c.post("/api/tokens/%s/delete" % tok["id"])

    def test_kept_in_backups(self):
        import backup
        self.assertIn("templates.json", backup.SETTINGS)


if __name__ == "__main__":
    unittest.main()
