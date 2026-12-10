"""ITU-T Y.1564: planning, rates, the verdict of every step, policing, the performance test and availability."""
import os
import unittest

import harness
import engine as E
import results

SERVICES = [{"name": "Voice", "dscp": 46, "size": 128, "cir": 10, "eir": 0, "flr": 0.01, "ftd": 10000, "fdv": 2000},
            {"name": "Data", "dscp": 0, "size": "imix", "cir": 200, "eir": 100, "flr": 0.1, "ftd": 30000}]


class Y1564(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = harness.make_engine(os.path.join(harness.TMP, "y-data"))

    def setUp(self):
        self.dev = dict(harness.FAKE_DEVICE)

    def tearDown(self):
        harness.FAKE_DEVICE.update(self.dev)

    def run_test(self, **prm):
        prm.setdefault("services", SERVICES)
        prm.setdefault("perf_secs", 60)
        prm.setdefault("step_secs", 5)
        self.e.start("y1564", prm, "NID-1")
        t = harness.wait_saved(self.e)
        return t, self.e.results.get(t["id"])

    def bad(self, prm, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan("y1564", dict(prm))
        self.assertIn(words, str(cm.exception))

    # ------------------------------------------------------------------ planning
    def test_steps_per_service(self):
        plan = self.e._plan("y1564", {"services": SERVICES})
        voice, data = plan["services"]
        self.assertEqual([s["label"] for s in voice["steps"]],
                         ["25 % of CIR", "50 % of CIR", "75 % of CIR", "100 % of CIR", "Policing: 125 % of CIR"])
        self.assertEqual([s["label"] for s in data["steps"]][-2:], ["CIR + EIR", "Policing: CIR + 125 % of EIR"])
        self.assertAlmostEqual(voice["steps"][-1]["mbps"], 12.5)
        self.assertAlmostEqual(data["steps"][-1]["mbps"], 325)
        self.assertEqual(plan["summary"]["perf_secs"], 900)            # Y.1564's 15 minutes by default
        self.assertGreater(plan["duration"], 900 + 11 * 60)
        self.assertNotIn("None", results.title_of("y1564", plan["summary"]))
        no_police = self.e._plan("y1564", {"services": SERVICES, "police": False})
        self.assertEqual(len(no_police["services"][0]["steps"]), 4)

    def test_rates_count_the_sample_packets(self):
        plan = self.e._plan("y1564", {"services": SERVICES})
        for sv in plan["services"]:
            for mbps in (1, 10, 200, 5000):
                pps = self.e._y_pps(sv, mbps)
                lat = min(E.QOS_SAMPLE_PPS, pps / 2)
                bps = (pps - lat) * sv["bits"] + lat * sv["lbits"]
                self.assertAlmostEqual(bps / 1e6, mbps, places=6)
        l1 = self.e._plan("y1564", {"services": SERVICES[:1], "rate_layer": "l1"})["services"][0]
        l2 = self.e._plan("y1564", {"services": SERVICES[:1]})["services"][0]
        self.assertAlmostEqual(l1["bits"] - l2["bits"], 160)          # 20 bytes of preamble and gap per frame

    def test_bad_settings(self):
        one = dict(SERVICES[0])
        self.bad({"services": []}, "1 to 8 services")
        self.bad({"services": [dict(one, cir=0)]}, "CIR must be above 0")
        self.bad({"services": [dict(one, cir="")]}, "give the CIR")
        self.bad({"services": [one, dict(one, name="Two")]}, "own DSCP")
        self.bad({"services": [one, dict(one, dscp=1)]}, "own name")
        self.bad({"services": [dict(one, cir=30000)]}, "more than the line")
        self.bad({"services": [dict(one, cir=15000), dict(one, name="B", dscp=1, cir=15000)]}, "All CIRs together")
        self.bad({"services": [one], "steps": [0, 50]}, "1 to 100 %")
        self.bad({"services": [one], "perf_secs": 30}, "1 minute to 24 hours")
        self.bad({"services": [dict(one, ftd=0)]}, "above 0")
        self.bad({"services": [one], "rate_layer": "l3"}, "how rates are counted")
        self.e._plan("y1564", {"services": [dict(one, cir=15000), dict(one, name="B", dscp=1, cir=15000)], "perf_secs": 0})

    # ------------------------------------------------------------------ running (the real runner over fake trials)
    def test_a_good_service_passes(self):
        t, rec = self.run_test()
        r = rec["result"]
        self.assertEqual(len(r["config"]), 5 + 6)
        self.assertTrue(all(x["pass"] for x in r["config"]), [x["why"] for x in r["config"]])
        self.assertEqual([s["pass"] for s in r["perf"]["services"]], [True, True])
        self.assertEqual(r["perf"]["services"][0]["dirs"][0]["avail"], 100.0)
        self.assertEqual(rec["summary"]["status"], "pass", rec["summary"])
        self.assertIn("All 2 services passed every step and the 1-minute performance test", rec["summary"]["headline"])
        labels = [x[0] for x in rec["summary"]["metrics"]]
        self.assertIn("Voice: availability", labels)
        self.assertIn("Data: delay variation (performance test)", labels)
        fdv = r["perf"]["services"][0]["dirs"][0]["fdv"]
        self.assertAlmostEqual(fdv, 8)                                  # 99.9 % delay (14) minus the lowest (6)

    def test_no_policer_fails_the_policing_step(self):
        harness.FAKE_DEVICE["police"] = False
        t, rec = self.run_test(services=SERVICES[1:], perf_secs=0)
        pol = [x for x in rec["result"]["config"] if x["kind"] == "police"][0]
        self.assertFalse(pol["pass"])
        self.assertIn("not policed", pol["why"][0])
        self.assertTrue(all(x["pass"] for x in rec["result"]["config"] if x["kind"] != "police"))
        self.assertEqual(rec["summary"]["status"], "fail")
        self.assertIn("1 of 1 service failed · Data failed at Policing", rec["summary"]["headline"])
        self.assertIn("(no performance test)", results.summarize("y1564", rec["params"], dict(rec["result"], config=[
            dict(x, **{"pass": True, "why": []}) for x in rec["result"]["config"]]))["headline"])

    def test_loss_and_delay_limits(self):
        harness.FAKE_DEVICE.update(loss_pct=0.05, delay_us=12000)
        t, rec = self.run_test(perf_secs=0)
        voice = [x for x in rec["result"]["config"] if x["name"] == "Voice" and x["kind"] == "cir"]
        self.assertFalse(voice[0]["pass"])
        why = " ".join(voice[0]["why"])
        self.assertRegex(why, r"frame loss 0\.05\d* % \(limit 0\.01 %\)")
        self.assertIn("delay 12000 µs (limit 10000)", why)
        data = [x for x in rec["result"]["config"] if x["name"] == "Data" and x["kind"] == "cir"]
        self.assertTrue(all(x["pass"] for x in data), "0.05 % is within Data's 0.1 % and 12 ms within its 30 ms")
        self.assertIn("1 of 2 services failed · Voice failed at 25 % of CIR", rec["summary"]["headline"])

    def test_an_outage_lowers_availability(self):
        harness.FAKE_DEVICE["outage_s"] = 15
        t, rec = self.run_test(services=SERVICES[:1], perf_secs=100, police=False)
        d = rec["result"]["perf"]["services"][0]["dirs"][0]
        self.assertEqual(d["unavailable_s"], 15)
        self.assertAlmostEqual(d["avail"], 85.0)
        self.assertIn("available 85.000 % of the time (limit 99.9 %)", rec["result"]["perf"]["services"][0]["why"][0])
        self.assertEqual(rec["summary"]["status"], "fail")

    def test_availability_rules(self):
        a = E._Availability(1, [0])
        seq = [True] * 9 + [False] + [True] * 12 + [False] * 9 + [True] + [False] * 10
        for bad in seq:
            a.tick((0, 0), bad)
        # 9 bad seconds are not enough; 12 in a row are unavailable; one bad second inside the 10 good ones does not end it early
        self.assertEqual(a.unavailable(0, 0), 12 + 9 + 1)
        self.assertEqual(a.state[(0, 0)]["down"], False)

    def test_stopping_keeps_the_steps_that_ran(self):
        real = self.e._y_trial
        calls = []

        def stop_after_two(*a, **k):
            calls.append(1)
            if len(calls) == 3:
                self.e.test["stopped_by_user"] = True
                raise E._Stopped()
            return real(*a, **k)
        self.e._y_trial = stop_after_two
        try:
            t, rec = self.run_test()
        finally:
            del self.e._y_trial
        self.assertEqual(len(rec["result"]["config"]), 2)
        self.assertEqual(rec["summary"]["status"], "stopped")
        self.assertIn("No service failed in the 2 steps that ran", rec["summary"]["headline"])


if __name__ == "__main__":
    unittest.main()
