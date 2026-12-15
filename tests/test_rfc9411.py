"""Security device benchmark (RFC 9411): settings, the HTTP messages, and whole runs of the real runner against a
simulated firewall (harness.FAKE_FW)."""
import os
import unittest

import harness
import results
import secbench as B

F = harness.FAKE_FW
MIXES = {"http": 1, "mix": 1, "custom": 1}


class Settings(unittest.TestCase):
    def test_defaults(self):
        g = B.settings({}, MIXES)
        self.assertEqual(g["parts"], ["mix", "cps", "http", "latency", "conc"])
        self.assertEqual((g["cps_sizes"], g["http_sizes"], g["trans"], g["success_pct"], g["confirm"]), ([1, 4, 64], [64, 256], 10, 99.999, 60))
        self.assertEqual([k for _, k, _ in B.specs(g)], ["mix", "cps-1", "cps-4", "cps-64", "http-64", "http-256"])
        self.assertTrue(600 < B.estimate(g) < 6 * 3600, B.estimate(g))

    def test_refusals(self):
        for prm, words in [({"parts": []}, "at least one"), ({"parts": ["mix"], "mix": "custom"}, "traffic mixes"),
                           ({"cps_sizes": [3]}, "choose from"), ({"start_cps": 5000, "max_cps": 1000}, "above the first"),
                           ({"success_pct": 80}, "between"), ({"parts": ["http"], "trans": 1}, "between")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                B.settings(prm, MIXES)

    def test_messages(self):
        self.assertIn(b"Content-Length: 65536\r\n\r\n", B.response_head(64))
        self.assertTrue(B.request(4).startswith(b"GET /trex-4k HTTP/1.1\r\n"))
        self.assertTrue(10 * 65536 < B.conn_bytes(64, 10) < 10 * 70000)


class Simulated(unittest.TestCase):
    def setUp(self):
        F.update(harness.FAKE_FW_DEFAULT)
        self.e = harness.make_engine(os.path.join(harness.TMP, "fw-%s" % self._testMethodName))

    def tearDown(self):
        F.update(harness.FAKE_FW_DEFAULT)

    def run_test(self, **prm):
        self.e.start("rfc9411", prm, "FW-01")
        rec = harness.wait_saved(self.e, timeout=20)
        return rec, results.summarize("rfc9411", rec["params"], rec["result"])

    def test_whole_benchmark(self):
        rec, sm = self.run_test(confirm=30)
        P = rec["result"]["parts"]
        c1 = P["cps-1"]
        self.assertEqual(c1["limited_by"], "device")
        self.assertTrue(38000 <= c1["best_cps"] <= 40000 and c1["confirmed"], c1)      # 40,000/s, within 5 %
        self.assertTrue(c1["rows"][-1]["confirm"] and c1["rows"][-1]["secs"] == 30)
        h = P["http-256"]                                                               # 6 Gbit/s: about 285 conn/s of 10 x 256 KB
        self.assertTrue(5.5 <= h["gbps"] <= 6.0, h)
        self.assertTrue(h["trans_s"] > 2000)
        self.assertTrue(5.5 <= P["mix"]["gbps"] <= 6.0, P["mix"])
        L = P["latency"]
        self.assertEqual((L["load"], L["kb"]), (50, 1))
        self.assertTrue(abs(L["rate"] - c1["best_cps"] / 2) <= 1 and 45 <= L["latency"]["avg"] <= 55, L)
        self.assertEqual(P["conc"]["peak_open"], 100000)
        self.assertEqual(sm["status"], "info")
        names = [x[0] for x in sm["metrics"]]
        for n in ("Application mix throughput", "Connections per second, 1 KB", "HTTP throughput, 256 KB",
                  "HTTP transactions per second, 64 KB", "Delay under load, average", "Concurrent TCP connections"):
            self.assertIn(n, names)
        self.assertIn("conn/s with 1 KB", sm["headline"])
        self.assertTrue(results.title_of("rfc9411", rec["params"]).startswith("Security device benchmark (RFC 9411): application mix"))

    def test_line_limit(self):
        F.update(max_gbps=100.0)
        rec, sm = self.run_test(parts=["http"], http_sizes=[256], confirm=0)
        h = rec["result"]["parts"]["http-256"]
        self.assertEqual(h["limited_by"], "line")
        self.assertIn("the link was full", sm["headline"])

    def test_unconfirmed(self):
        F.update(flaky=0.01)
        rec, sm = self.run_test(parts=["cps"], cps_sizes=[1], confirm=20)
        c = rec["result"]["parts"]["cps-1"]
        self.assertFalse(c["confirmed"])
        self.assertIsNone(c["best_cps"])
        self.assertEqual(len([r for r in c["rows"] if r["confirm"]]), 2, "one step down after a failed confirmation")
        self.assertEqual(sm["status"], "fail")

    def test_tester_limit(self):
        F.update(tester_cps=20000)
        rec, sm = self.run_test(parts=["cps"], cps_sizes=[1], confirm=0)
        self.assertEqual(rec["result"]["parts"]["cps-1"]["limited_by"], "tester")
        self.assertEqual(sm["status"], "warn")

    def test_latency_alone_searches_first(self):
        rec, sm = self.run_test(parts=["latency"], cps_sizes=[4], confirm=0, lat_load=25)
        P = rec["result"]["parts"]
        self.assertIn("cps-4", P)
        self.assertEqual(P["latency"]["load"], 25)


if __name__ == "__main__":
    unittest.main()
