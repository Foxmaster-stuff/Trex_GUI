"""NAT64 / 464XLAT: addresses (RFC 6052), packets, settings, and whole runs of the real runner against a simulated
translator (harness.FakeNat / FAKE_NAT)."""
import os
import unittest

import harness
import results
import nat64 as N

F = harness.FAKE_NAT


class Addresses(unittest.TestCase):
    def test_rfc6052_examples(self):
        # RFC 6052 section 2.4: 192.0.2.33 in each prefix length
        for pfx, want in [("2001:db8::/32", "2001:db8:c000:221::"), ("2001:db8:100::/40", "2001:db8:1c0:2:21::"),
                          ("2001:db8:122::/48", "2001:db8:122:c000:2:2100::"), ("2001:db8:122:300::/56", "2001:db8:122:3c0:0:221::"),
                          ("2001:db8:122:344::/64", "2001:db8:122:344:c0:2:2100:0"), ("2001:db8:122:344::/96", "2001:db8:122:344::c000:221"),
                          ("64:ff9b::/96", "64:ff9b::c000:221")]:
            with self.subTest(pfx=pfx):
                self.assertEqual(N.embed(pfx, "192.0.2.33"), want)
                self.assertEqual(N.extract(pfx, want), "192.0.2.33")

    def test_prefix_rules(self):
        for bad, words in [("2001:db8::/80", "/32, /40"), ("10.0.0.0/8", "IPv6 prefix")]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, words):
                N.check_prefix(bad)


class Packets(unittest.TestCase):
    def test_build_and_parse(self):
        g = N.settings({}, "2001:db8:1::2", "203.0.113.5")
        f = N.up_frame(g, 7, 148, (100,))
        self.assertEqual(len(f), 144)
        d = N.parse(f)
        self.assertEqual((d["ver"], d["src"], d["dst"], d["l4"]["csum_ok"]), (6, "2001:db8:64::8", "64:ff9b::cb00:7105", True))
        self.assertEqual(N.session_of(d["payload"], g), 7)
        m = [("198.51.100.1", 20001)]
        d4 = N.parse(N.down_frame(g, 0, 148, mapping=m))
        self.assertEqual((d4["ver"], d4["dst"], d4["l4"]["dport"], d4["l4"]["csum_ok"], d4["ip_ok"]), (4, "198.51.100.1", 20001, True, True))
        self.assertEqual(len(N.down_frame(g, 0, 148, mapping=m)), 124)

    def test_constant_checksum(self):
        """The field engine changes the address and the number in the payload together; the checksum must stay right."""
        for prm in ({}, {"setup": "stateless"}, {"setup": "stateless", "v6_prefix": "2001:db8:46::/64", "prefix": "2001:db8:99::/64"}):
            g = N.settings(prm, "", "203.0.113.5")
            c0 = N.up_frame(g, 0, 200)[14 + 40 + 6:14 + 40 + 8]
            for k in (1, 77, 65535, 70000):
                f = N.up_frame(g, k, 200)
                self.assertEqual(f[14 + 40 + 6:14 + 40 + 8], c0, (prm, k))
                self.assertTrue(N.parse(f)["l4"]["csum_ok"])
        maps = [("198.51.100.1", 1024), ("198.51.100.2", 65000), ("203.0.113.250", 4242)]
        g = N.settings({}, "", "203.0.113.5")
        cs = {N.down_frame(g, i, 200, mapping=maps)[14 + 20 + 6:14 + 20 + 8] for i in range(3)}
        self.assertEqual(len(cs), 1)


class Settings(unittest.TestCase):
    def test_defaults_and_refusals(self):
        g = N.settings({}, "2001:db8:1::2", "192.168.20.2")
        self.assertEqual((g["setup"], g["prefix"], g["server4"], g["idle_times"]), ("stateful", "64:ff9b::/96", "192.168.20.2", [10, 60, 121, 300]))
        self.assertIn("RFC 6052 does not allow", g["notes"][0])
        self.assertEqual(N.settings({"setup": "stateless"}, "", "1.2.3.4")["parts"], ["check", "throughput", "sessions"])
        for prm, words in [({"client6": "64:ff9b::1"}, "inside the NAT64 prefix"), ({"setup": "x"}, "stateful"),
                           ({"sessions": 30000}, "between 1 and 20,000"), ({"setup": "stateless", "v6_prefix": "2001:db8::/48"}, "one piece"),
                           ({"parts": []}, "at least one"), ({"max_idle": 30}, "between 60")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                N.settings(prm, "2001:db8:1::2", "192.168.20.2")


class Simulated(unittest.TestCase):
    def setUp(self):
        F.update(harness.FAKE_NAT_DEFAULT)
        self.gap, harness.E.SWEEP_GAP = harness.E.SWEEP_GAP, 0
        self.e = harness.make_engine(os.path.join(harness.TMP, "n64-%s" % self._testMethodName))

    def tearDown(self):
        F.update(harness.FAKE_NAT_DEFAULT)
        harness.E.SWEEP_GAP = self.gap

    def run_test(self, **prm):
        prm.setdefault("prefix", "2001:db8:64ff::/96")
        prm.setdefault("trial", 2)
        self.e.start("nat64", prm, "NAT-01")
        rec = harness.wait_saved(self.e, timeout=30)
        self.assertFalse(rec.get("error"), rec.get("error"))
        return rec, results.summarize("nat64", rec["params"], rec["result"])

    def test_whole_stateful(self):
        rec, sm = self.run_test(sizes=[84, 1518], sessions=500, scale_max=200000, scale_trial=2, pool="198.51.100.0/30")
        r = rec["result"]
        ck = r["check"]
        self.assertTrue(ck["passed"], ck["problems"])
        self.assertEqual(set(ck["up"]), {"udp", "tcp", "icmp"})
        self.assertFalse(ck["down"]["unasked"]["got"])
        self.assertEqual(r["learn"]["learned"], 500)
        self.assertEqual([x["size"] for x in r["throughput"]], [84, 1518])
        tr = self.e.fake_nat_trials
        self.assertTrue(any(x[4] == 500 for x in tr), "the answers go to the 500 learned mappings")
        self.assertTrue(40000 <= r["sessions"]["max_ok"] <= 50000 < r["sessions"]["first_fail"], r["sessions"])
        to = r["timeout"]
        self.assertEqual([c["alive"] for c in to["checks"]], [True, True, True, True])
        self.assertEqual((to["lasted"], to["gone"]), (300, None))
        self.assertEqual(sm["status"], "pass", sm["headline"])
        for m in ("Most sessions at once", "Throughput, 84 B"):
            self.assertIn(m, [x[0] for x in sm["metrics"]])

    def test_short_timeout_and_bad_checksum(self):
        F.update(timeout=90, bad_csum=True)
        rec, sm = self.run_test(parts=["check", "timeout"])
        r = rec["result"]
        self.assertFalse(r["check"]["passed"])
        self.assertTrue(any("udp checksum" in p.lower() for p in r["check"]["problems"]), r["check"]["problems"])
        self.assertEqual((r["timeout"]["lasted"], r["timeout"]["gone"]), (60, 121))
        self.assertEqual(sm["status"], "fail")
        self.assertIn("less than the 2 minutes", sm["headline"])

    def test_unasked_and_no_icmp(self):
        F.update(unasked=True, no_icmp=True, ttl=False)
        rec, sm = self.run_test(parts=["check"])
        ck = rec["result"]["check"]
        txt = " | ".join(ck["problems"])
        self.assertIn("unasked", txt.lower())
        self.assertIn("ICMP echo: nothing arrived", txt)
        self.assertNotIn("TTL", txt, "a hop limit not taken off is only noted")
        self.assertEqual(sm["status"], "fail")

    def test_stateless(self):
        rec, sm = self.run_test(setup="stateless", parts=["check", "throughput"], sizes=[148], sessions=100)
        r = rec["result"]
        self.assertTrue(r["check"]["passed"], r["check"]["problems"])
        self.assertNotIn("unasked", r["check"]["down"])
        self.assertNotIn("learn", r)
        self.assertEqual(sm["status"], "pass", sm["headline"])

    def test_nothing_through(self):
        F.update(block=True)
        rec, sm = self.run_test(parts=["check", "throughput"], sizes=[148])
        self.assertIn("could not learn", rec["result"]["error"])
        self.assertEqual(sm["status"], "fail")

    def test_plan_refusals(self):
        for prm, words in [({"direction": "ba"}, "only answers"), ({"sizes": [64]}, "at least 84"),
                           ({"client6": "2001:db8:64::ffff:ffff", "scale_max": 100000}, "room for only")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                self.e._plan_nat64(dict(prm))


if __name__ == "__main__":
    unittest.main()
