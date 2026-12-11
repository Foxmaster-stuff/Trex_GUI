"""Comparing many runs: 2 to 20 results side by side, judged against the first run, with trends."""
import unittest

import harness
from harness import Client
import results as R

TPUT = "Throughput, port 0 → 1"
LOSS = "Packet loss"
DELAY = "Average delay"


def rec(n, tput, loss=0.0, delay=10.0, device="FW-1", version="1.0", kind="stl", title="Traffic blast: 512 B", sizes=None):
    r = {"id": "20261201-1200%02d" % n, "kind": kind, "title": title, "device": device, "version": version,
         "started": 1000.0 + n * 100, "ended": 1060.0 + n * 100, "host": "test", "params": {"pairs": [0]},
         "summary": {"status": "pass", "headline": "run %d" % n,
                     "metrics": [[TPUT, tput, "Gbit/s", "higher"], [LOSS, loss, "%", "lower"], [DELAY, delay, "µs", "lower"]]},
         "result": {}}
    if sizes:
        r["result"] = {"rows": [{"size": s, "best": {"gbps": g * 1e9}} for s, g in sizes]}
    return r


class CompareMany(unittest.TestCase):
    def test_runs_in_time_order_judged_against_the_first(self):
        c = R.compare_many([rec(3, 7.0, delay=10.5), rec(1, 9.4), rec(2, 9.3, loss=0.01)])
        self.assertEqual([x["headline"] for x in c["runs"]], ["run 1", "run 2", "run 3"])
        self.assertTrue(c["same_test"])
        m = {x["label"]: x for x in c["metrics"]}
        t = m[TPUT]
        self.assertEqual(t["values"], [9.4, 9.3, 7.0])
        self.assertIsNone(t["vs_first"][0])
        self.assertEqual([x["verdict"] for x in t["vs_first"][1:]], ["same", "worse"])      # -1 % is noise, -26 % is not
        self.assertEqual((t["best"], t["worst"]), (0, 2))
        self.assertEqual(m[LOSS]["vs_first"][1]["verdict"], "worse")                      # any new loss
        self.assertEqual(m[LOSS]["vs_prev"][2]["verdict"], "better")                      # loss gone again
        self.assertEqual(m[DELAY]["vs_first"][2]["verdict"], "same")                      # +0.5 µs is not worse
        self.assertEqual(c["status"], "worse")
        self.assertIn("1 key number worse", c["headline"])

    def test_same_results_and_missing_numbers(self):
        a, b = rec(1, 9.4), rec(2, 9.4)
        b["summary"]["metrics"] = b["summary"]["metrics"][:1] + [["New number", 5, "", "higher"]]
        c = R.compare_many([a, b])
        m = {x["label"]: x for x in c["metrics"]}
        self.assertEqual(m[LOSS]["values"], [0.0, None])
        self.assertIsNone(m[LOSS]["vs_first"][1])
        self.assertEqual(m["New number"]["values"], [None, 5])
        self.assertEqual((m[TPUT]["best"], m[TPUT]["worst"]), (None, None))               # all equal: no best or worst
        self.assertEqual(c["status"], "same")
        self.assertIn("about the same", c["headline"])

    def test_different_tests_are_flagged(self):
        c = R.compare_many([rec(1, 9.4), rec(2, 9.4, device="FW-2")])
        self.assertFalse(c["same_test"])
        c = R.compare_many([rec(1, 9.4, device=""), rec(2, 9.4, device="")])
        self.assertFalse(c["same_test"], "results without a device name are never the same test")

    def test_per_packet_size(self):
        c = R.compare_many([rec(1, 9, kind="sweep", sizes=[(64, 5.0), (1518, 9.9)]),
                            rec(2, 9, kind="sweep", sizes=[(64, 4.0), (512, 9.0), (1518, 9.9)])])
        self.assertEqual(c["per_size"], {"sizes": [64, 512, 1518], "gbps": [[5.0, None, 9.9], [4.0, 9.0, 9.9]]})
        self.assertIsNone(R.compare_many([rec(1, 9), rec(2, 9)])["per_size"])

    def test_limits(self):
        with self.assertRaises(ValueError):
            R.compare_many([rec(1, 9)])
        with self.assertRaises(ValueError):
            R.compare_many([rec(i, 9) for i in range(R.COMPARE_MAX + 1)])
        self.assertEqual(len(R.compare_many([rec(i, 9) for i in range(R.COMPARE_MAX)])["runs"]), R.COMPARE_MAX)


class CompareApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.engine = s["H"].engine
        cls.c = Client(s["url"])
        cls.c.login()
        cls.recs = [rec(i, 9.5 - i * 0.5, version="1.%d" % i) for i in range(1, 6)] + [rec(6, 9.0, device="Other")]
        for r in cls.recs:
            cls.engine.results.save(r)

    @classmethod
    def tearDownClass(cls):
        for r in cls.recs:
            try:
                cls.engine.delete_result(r["id"])
            except ValueError:
                pass

    def test_ids(self):
        ids = [r["id"] for r in self.recs[:3]]
        code, c = self.c.get("/api/compare?ids=" + ",".join(reversed(ids)))
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in c["runs"]], ids)
        self.assertEqual(c["metrics"][0]["values"], [9.0, 8.5, 8.0])

    def test_history_of_one_test(self):
        code, c = self.c.get("/api/compare?like=" + self.recs[3]["id"])
        self.assertEqual(code, 200)
        self.assertEqual([x["id"] for x in c["runs"]], [r["id"] for r in self.recs[:4]], "earlier runs of the same test, not later or other devices")
        self.assertTrue(c["same_test"])
        tp = c["metrics"][0]
        self.assertEqual([x and x["verdict"] for x in tp["vs_first"]], [None, "same", "worse", "worse"])

    def test_errors(self):
        self.assertEqual(self.c.get("/api/compare?ids=" + self.recs[0]["id"])[0], 400)
        code, out = self.c.get("/api/compare?like=" + self.recs[5]["id"])
        self.assertEqual(code, 400)
        self.assertIn("only saved run", out["error"])
        self.assertEqual(self.c.get("/api/compare?ids=%s,20990101-000000" % self.recs[0]["id"])[0], 400)
        self.assertEqual(Client(self.c.base).get("/api/compare?ids=a,b")[0], 401)


if __name__ == "__main__":
    unittest.main()
