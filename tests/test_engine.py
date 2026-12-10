"""Planning every test type: good settings are accepted, bad ones get a clear message. Port settings. Packets."""
import json
import os
import unittest

import harness
import results


class Planning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.e = harness.make_engine(os.path.join(harness.TMP, "plan-data"))

    def bad(self, kind, params, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan(kind, params)
        self.assertIn(words, str(cm.exception))

    def test_every_kind_plans_with_defaults(self):
        cases = {
            "stl": {"frame_size": 64, "rate_value": 10, "rate_unit": "percent", "duration": 10},
            "sweep": {"sizes": [64, 1518]},
            "burst": {"sizes": [64]},
            "qos": {},
            "failover": {},
            "rfc2544": {"sizes": [64, 512]},
            "astf": {"profile": "http", "cps": 1000, "duration": 10},
            "cpsmax": {},
            "concmax": {},
            "soak": {"traffic": "packets", "hours": 1, "frame_size": 512, "rate_value": 10, "rate_unit": "percent"},
            "suite": {"suite": "quick"},
        }
        for kind, prm in cases.items():
            with self.subTest(kind=kind):
                plan = self.e._plan(kind, dict(prm))
                self.assertGreater(plan["duration"], 0)
                json.dumps(plan["summary"])                         # saved with the result: must be JSON
                self.assertTrue(results.title_of(kind, plan["summary"], plan["summary"].get("suite_name")))

    def test_fake_results_summarize_for_every_kind(self):
        for kind, prm in {"stl": {"frame_size": 64}, "qos": {}, "failover": {}, "sweep": {"sizes": [64]}, "burst": {"sizes": [64]},
                          "rfc2544": {"sizes": [64]}, "astf": {"profile": "http", "cps": 100}}.items():
            with self.subTest(kind=kind):
                plan = self.e._plan(kind, prm)
                sm = results.summarize(kind, plan["summary"], harness.fake_result(kind, plan))
                self.assertIn(sm["status"], ("pass", "warn", "fail", "info"), sm)
                self.assertTrue(sm["metrics"])

    def test_bad_settings(self):
        self.bad("stl", {"frame_size": 63}, "between")
        self.bad("stl", {"frame_size": 64, "ip_version": 6}, "at least 66 bytes")
        self.bad("stl", {"frame_size": 64, "dscp": 64}, "DSCP")
        self.bad("qos", {"classes": [{"name": "a", "dscp": 46, "size": 128, "rate": 60, "priority": True},
                                     {"name": "b", "dscp": 0, "size": 512, "rate": 60}]}, "add up to 120")
        self.bad("qos", {"classes": [{"name": "a", "dscp": 0, "size": 128, "rate": 10, "priority": True},
                                     {"name": "b", "dscp": 0, "size": 512, "rate": 60}]}, "own DSCP")
        self.bad("failover", {"frame_size": 64, "pps": 5e7}, "Packets per second")
        self.bad("failover", {"warmup": 30, "duration": 40}, "at least 45 seconds")
        self.bad("rfc2544", {"loads": [0]}, "Delay loads")
        self.bad("rfc2544", {"sizes": list(range(64, 1100, 100))}, "at most 8 packet sizes")
        self.bad("nonsense", {}, "unknown test type")

    def test_ipv6_mix_grows_small_packets(self):
        plan = self.e._plan("stl", {"frame_size": "imix", "ip_version": 6})
        self.assertEqual(min(s for s, _ in plan["mix"]), 78)

    def test_vlan_minimum_size(self):
        cfg = [dict(c) for c in self.e.port_cfg]
        try:
            self.e.port_cfg[0].update(vlan=100, vlan_outer=200)
            self.bad("stl", {"frame_size": 70, "ip_version": 6, "direction": "ab"}, "at least 74 bytes")
            plan = self.e._plan("stl", {"frame_size": 64, "direction": "ab"})
            self.assertEqual(plan["summary"]["vlans"], {"0": [200, 100]})
        finally:
            self.e.port_cfg = cfg


class Ports(unittest.TestCase):
    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "port-data"))
        self.good = [dict(c) for c in self.e.port_cfg]

    def test_save_and_reload(self):
        new = [dict(self.good[0], mode="L3", vlan="100", ipv6="2001:db8:10::2"), dict(self.good[1])]
        self.e.set_ports(new)
        again = harness.make_engine(self.e.data_dir)
        self.assertEqual(again.port_cfg[0]["vlan"], 100)
        self.assertEqual(again.port_cfg[0]["mode"], "L3")

    def test_bad_port_settings(self):
        for change, words in ((dict(ip="300.1.1.1"), "not a valid IP"), (dict(vlan="5000"), "1 to 4094"),
                              (dict(vlan_outer="10"), "needs the inner VLAN"), (dict(ipv6="nope"), "not a valid IPv6")):
            with self.subTest(change=change):
                with self.assertRaises(ValueError) as cm:
                    self.e.set_ports([dict(self.good[0], **change), self.good[1]])
                self.assertIn(words, str(cm.exception))


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class Packets(unittest.TestCase):
    """Builds real packets with scapy: only where TRex is installed."""

    @classmethod
    def setUpClass(cls):
        cls.e = harness.make_engine(os.path.join(harness.TMP, "pkt-data"))

    def test_qinq_and_dscp(self):
        self.e.port_cfg[0].update(vlan=100, vlan_outer=200)
        try:
            p = self.e._pkt(0, 1, 128, {"ipv6": False, "dscp": 46})
            self.assertEqual(p.type, 0x88A8)
            self.assertEqual(p["IP"].tos, 46 << 2)
            self.assertEqual(len(p), 124)                       # 128 minus the 4-byte FCS the card adds
        finally:
            self.e.port_cfg[0].update(vlan="", vlan_outer="")

    def test_ipv6_checksum_stays_valid_when_ports_move_together(self):
        from scapy.layers.l2 import Ether
        p = self.e._pkt(0, 1, 128, {"ipv6": True, "dscp": 34}, 1025, 5100)
        a = Ether(bytes(p))
        b = Ether(bytes(p))
        b["UDP"].sport, b["UDP"].dport = 1025 + 37, 5100 - 37
        del b["UDP"].chksum
        self.assertEqual(a["UDP"].chksum, Ether(bytes(b))["UDP"].chksum)

    def test_check_packets_are_recognised(self):
        import checks
        pk = self.e._pkt(0, 1, 0, {"ipv6": False}, 4000, 5003, payload=checks.MARK + bytes([0]) + b"4" + b"." * 40)
        self.assertIn("TRex test packet from port 0, IPv4", checks._describe(bytes(pk)))


class SetupCheckWording(unittest.TestCase):
    def test_diagnoses(self):
        e = harness.make_engine(os.path.join(harness.TMP, "chk-data"))
        j = {"steps": []}
        e._judge(j, 0, 1, 4, {1: 50}, [0, 1])
        e._judge(j, 1, 0, 4, {1: 50}, [0, 1])
        e._judge(j, 1, 0, 6, {}, [0, 1])
        s = [(x["status"], x["title"]) for x in j["steps"]]
        self.assertEqual(s[0], ("ok", "Port 0 → port 1, IPv4: test packets get through"))
        self.assertEqual(s[1][0], "fail")
        self.assertIn("came back on the port that sent them", j["steps"][1]["text"])
        self.assertEqual(s[2][0], "fail")                           # IPv4 failed too, so IPv6 is not "only IPv6"
        self.assertNotIn("IPv4 works", j["steps"][2]["text"])


if __name__ == "__main__":
    unittest.main()
