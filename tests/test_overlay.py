"""Overlay tunnels (VXLAN, Geneve, GRE, IP-in-IP, IPsec ESP / NAT-T): settings, packets, and whole runs of the real
runner against a simulated device (harness.FAKE_OVL)."""
import os
import unittest

import harness
import results
import overlay as O

F = harness.FAKE_OVL


class Packets(unittest.TestCase):
    def test_settings(self):
        g = O.settings({})
        self.assertEqual((g["type"], g["setup"], g["first"], g["spread"]), ("vxlan", "path", 5000, True))
        for prm, words in [({"type": "x"}, "tunnel type"), ({"type": "esp", "setup": "endpoint", "remote": "1.1.1.1"}, "does not encrypt"),
                           ({"setup": "endpoint"}, "tunnel address is needed"), ({"first": 0}, "VNI must be between"),
                           ({"first": 0xFFFFFF, "tunnels": 2}, "go past")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                O.settings(prm)

    def test_encap_and_parse(self):
        inner = O.inner_packet("10.200.0.5", "192.168.20.2", 200, mark=b"zz12")
        for t in O.TYPES:
            g = O.settings({"type": t, "first": 777})
            d = O.parse(O.eth((10,), O.encap(g, "1.1.1.1", "2.2.2.2", inner, 0)))
            with self.subTest(t=t):
                self.assertEqual(d["tunnel"]["type"], t)
                self.assertEqual(d["tunnel"]["id"], None if t == "ipip" else 777)
                self.assertEqual(d["tags"], [10])
                self.assertTrue(d["outer"]["ok"])
                self.assertEqual(O.marked(d), b"zz12")
                if t not in ("esp", "natt"):
                    self.assertEqual((d["inner"]["src"], d["inner"]["len"]), ("10.200.0.5", 200))

    def test_sizes(self):
        g = O.settings({"type": "vxlan"})
        self.assertEqual(O.inner_len(g, 1518, 0), 1450)                 # 1518 B on the wire carries a 1450 B packet in VXLAN
        self.assertEqual(O.inner_len(O.settings({"type": "gre"}), 1518, 0), 1472)
        self.assertEqual(O.min_size(g, 0), 100)


class Simulated(unittest.TestCase):
    def setUp(self):
        F.update(harness.FAKE_OVL_DEFAULT)
        self.gap, harness.E.SWEEP_GAP = harness.E.SWEEP_GAP, 0
        self.e = harness.make_engine(os.path.join(harness.TMP, "ovl-%s" % self._testMethodName))

    def tearDown(self):
        F.update(harness.FAKE_OVL_DEFAULT)
        harness.E.SWEEP_GAP = self.gap

    def run_test(self, **prm):
        prm.setdefault("trial", 2)
        prm.setdefault("scale_trial", 2)
        self.e.start("overlay", prm, "VTEP-01")
        rec = harness.wait_saved(self.e, timeout=30)
        self.assertFalse(rec.get("error"), rec.get("error"))
        return rec, results.summarize("overlay", rec["params"], rec["result"])

    def test_vxlan_path(self):
        rec, sm = self.run_test(sizes=[128, 1518], scale_max=100000)
        r = rec["result"]
        self.assertTrue(r["check"]["passed"], r["check"]["problems"])
        self.assertEqual([x["outcome"] for x in r["check"]["rows"]], ["whole"] * 6)
        self.assertEqual([x["size"] for x in r["throughput"]], [128, 1518])
        self.assertTrue(16000 <= r["scale"]["max_ok"] <= 30000 < r["scale"]["first_fail"], r["scale"])
        self.assertTrue(all(x[3] == "vxlan" for x in self.e.fake_ovl_trials))
        self.assertEqual(sm["status"], "pass", sm["headline"])
        self.assertIn("Most tunnels without loss", [x[0] for x in sm["metrics"]])
        self.assertTrue(results.title_of("overlay", rec["params"]).startswith("Overlay tunnels: VXLAN, on the path"))

    def test_small_mtu(self):
        F.update(mtu=1500)
        rec, sm = self.run_test(parts=["check"])
        ck = rec["result"]["check"]
        self.assertEqual([x["outcome"] for x in ck["rows"]], ["whole", "whole", "pieces"] * 2)
        self.assertIn("at least 1550 B", ck["mtu_note"])
        self.assertEqual(sm["status"], "fail")
        F.update(too_big="drop")
        rec, sm = self.run_test(parts=["check"], type="gre")
        ck = rec["result"]["check"]
        self.assertEqual([x["outcome"] for x in ck["rows"]], ["whole", "whole", "lost"] * 2)
        self.assertIn("at least 1528 B", ck["mtu_note"])

    def test_endpoint(self):
        for p, gw in ((0, "192.168.10.1"), (1, "192.168.20.1")):
            self.e.port_cfg[p].update(mode="L3", gw=gw)
        rec, sm = self.run_test(type="gre", setup="endpoint", remote="10.9.9.9", parts=["check", "throughput"], sizes=[256])
        ck = rec["result"]["check"]
        self.assertTrue(ck["passed"], ck["problems"])
        F.update(wrong_id=True)
        rec, sm = self.run_test(type="vxlan", setup="endpoint", remote="10.9.9.9", parts=["check"])
        txt = " | ".join(rec["result"]["check"]["problems"])
        self.assertIn("port 1 → 0: vni 5,000 (5,001)", txt)
        self.assertEqual(sm["status"], "fail")

    def test_esp_blocked(self):
        F.update(block={"esp"})
        rec, sm = self.run_test(type="esp", parts=["check", "throughput"], sizes=[256])
        self.assertEqual({x["outcome"] for x in rec["result"]["check"]["rows"]}, {"lost"})
        self.assertEqual(sm["status"], "fail")
        self.assertIn("nothing got through", sm["headline"].lower())

    def test_plan_refusals(self):
        for prm, words in [({"type": "ipip", "parts": ["scale"]}, "no tunnel number"), ({"sizes": [64]}, "at least 100 B"),
                           ({"parts": []}, "at least one part")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                self.e._plan_overlay(dict(prm))


if __name__ == "__main__":
    unittest.main()
