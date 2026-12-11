"""MAC address table test (RFC 2889): planning, the table size and learning rate searches against a simulated
switch, the flooding check, forgetting between steps, stopping, and the verdicts."""
import os
import threading
import unittest

import harness
import engine as E


class MacTable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = harness.make_engine(os.path.join(harness.TMP, "mac-data"))

    def setUp(self):
        self.sw = dict(harness.FAKE_SWITCH)
        self.e.fake_known = 0

    def tearDown(self):
        harness.FAKE_SWITCH.update(self.sw)
        for p in self.e.port_cfg:
            p["mode"] = "L2"

    def run_test(self, **prm):
        prm.setdefault("aging", 60)
        self.e.start("mac", prm, "SW-1")
        t = harness.wait_saved(self.e)
        return t, self.e.results.get(t["id"])

    def bad(self, prm, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan("mac", dict(prm))
        self.assertIn(words, str(cm.exception))

    # ------------------------------------------------------------------ planning
    def test_planning(self):
        plan = self.e._plan("mac", {})
        self.assertEqual((plan["lp"], plan["rp"], plan["what"]), (0, 1, "capacity"))
        self.assertEqual(plan["size"], 64)
        self.assertGreater(plan["duration"], 2 * 300)              # at least the forgetting steps at the default aging time
        back = self.e._plan("mac", {"direction": "ba", "what": "rate"})
        self.assertEqual((back["lp"], back["rp"]), (1, 0))
        self.bad({"direction": "both"}, "Pick the port")
        self.bad({"what": "x"}, "table size or the learning rate")
        self.bad({"aging": 2}, "aging time must be between")
        self.bad({"max_addrs": 1000}, "Most addresses to try")
        self.bad({"aging": 10}, "too close to the aging time")    # 131,072 addresses at 10,000/s take 13 s
        self.bad({"what": "rate", "min_rate": 5000, "max_rate": 1000}, "below the fastest")
        self.bad({"what": "rate", "max_rate": 10 ** 9}, "at most")
        self.e.port_cfg[1]["mode"] = "L3"
        self.bad({}, "set port 1 to Switch / bridge (L2)")

    def test_titles_tell_the_settings_apart(self):
        a = self.e._plan("mac", {})["summary"]
        b = self.e._plan("mac", {"what": "rate"})["summary"]
        self.assertEqual(E.title_of("mac", a), "MAC table size: up to 131,072 addresses, learned on port 0")
        self.assertEqual(E.title_of("mac", b), "MAC learning rate: 8,192 addresses, 1,000–1,000,000 per second, learned on port 0")

    # ------------------------------------------------------------------ the searches
    def test_table_size_found_to_the_accuracy(self):
        t, rec = self.run_test()
        r = rec["result"]
        self.assertLessEqual(r["capacity"], 30000)
        self.assertGreaterEqual(r["capacity"], 30000 * 0.99)
        self.assertEqual(r["most_learned"], 30000)
        self.assertEqual(rec["summary"]["status"], "info")
        self.assertIn("Table size about", rec["summary"]["headline"])
        self.assertIn(["MAC addresses learned (table size)", r["capacity"], "addresses", "higher"], rec["summary"]["metrics"])
        # it only waits after a failed step: growing after a passed one reuses the addresses already learned
        tr = r["trials"]
        for prev, cur in zip(tr, tr[1:]):
            self.assertEqual(bool(cur["waited"]), not prev["passed"], (prev, cur))
        self.assertTrue(r["cleanup_s"])                           # leaves the table empty for the next test
        self.assertEqual(self.e.fake_known, 0)

    def test_table_larger_than_tried(self):
        t, rec = self.run_test(max_addrs=16384)
        self.assertTrue(rec["result"]["cap_reached"])
        self.assertEqual(rec["summary"]["status"], "pass")
        self.assertIn("at least", rec["summary"]["headline"])

    def test_port_that_learns_almost_nothing(self):
        harness.FAKE_SWITCH["capacity"] = 100                    # port security or a MAC limit on the port
        t, rec = self.run_test()
        self.assertEqual(len(rec["result"]["trials"]), 1)          # no search below the first step
        self.assertEqual(rec["summary"]["status"], "fail")
        self.assertIn("it learned 100", rec["summary"]["headline"])

    def test_learning_rate(self):
        t, rec = self.run_test(what="rate", addrs=2000)
        r = rec["result"]
        self.assertLessEqual(r["rate"], 200000)
        self.assertGreaterEqual(r["rate"], 200000 * 0.95)
        self.assertTrue(all(x["n"] == 2000 for x in r["trials"]))
        self.assertTrue(all(x["waited"] for x in r["trials"][1:]))   # the same addresses must be forgotten every time
        self.assertIn("new addresses per second", rec["summary"]["headline"])
        harness.FAKE_SWITCH["rate"] = 500
        t, rec = self.run_test(what="rate", addrs=200)
        self.assertEqual(rec["summary"]["status"], "fail")

    # ------------------------------------------------------------------ when the method cannot work
    def test_switch_that_does_not_flood(self):
        harness.FAKE_SWITCH["floods"] = False
        t, rec = self.run_test()
        self.assertIn("does not flood", rec["error"])
        self.assertEqual(rec["summary"]["status"], "error")

    def test_switch_that_never_forgets(self):
        harness.FAKE_SWITCH["forgets"] = False
        t, rec = self.run_test()
        self.assertIn("still knew", rec["error"])
        self.assertIn("aging time", rec["error"])

    def test_stop(self):
        e = self.e
        orig = harness.fake_mac_learn

        def learn(self_, plan, tag, n, pps):
            if n >= 4096:
                e._stop_req.set()
            return orig(self_, plan, tag, n, pps)
        e._mac_learn = learn.__get__(e)
        try:
            t, rec = self.run_test()
        finally:
            e._mac_learn = orig.__get__(e)
        self.assertEqual(rec["summary"]["status"], "stopped")
        self.assertIn("up to 2,048", rec["summary"]["headline"])


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class MacPackets(unittest.TestCase):
    """The field engine writes the address number into the last 4 bytes of the source or destination MAC."""

    def test_offsets(self):
        e = harness.make_engine(os.path.join(harness.TMP, "macpkt-data"))
        e.port_cfg[0].update(vlan=100, vlan_outer=200)
        try:
            p = bytes(e._pkt(0, 1, 64, {"ipv6": False, "dscp": 0}, macs=(e._mac_base(7), "02:00:00:00:00:01")))
            self.assertEqual(p[6:12], bytes([2, 7, 0, 0, 0, 0]))            # source: offset 8 = its last 4 bytes
            self.assertEqual(p[0:6], bytes([2, 0, 0, 0, 0, 1]))
            q = bytes(e._pkt(0, 1, 64, {"ipv6": False, "dscp": 0}, macs=("02:00:00:00:00:00", e._mac_base(9))))
            self.assertEqual(q[0:2], bytes([2, 9]))                           # destination: offset 2
            self.assertEqual(p[12:14], b"\x88\xa8")                           # QinQ tags come after the addresses
        finally:
            e.port_cfg[0].update(vlan="", vlan_outer="")


if __name__ == "__main__":
    unittest.main()
