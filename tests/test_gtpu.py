"""GTP-U test: tunnel settings, planning, the packets (with the real TRex libraries), and the throughput search and
tunnel scale against a simulated device."""
import ipaddress
import os
import struct
import unittest

import harness
import engine as E
import gtpu
import results

G = harness.FAKE_GTP


class Settings(unittest.TestCase):
    def test_defaults(self):
        g = gtpu.settings({})
        self.assertEqual((g["setup"], g["tunnels"], g["teid"], g["dl_teid"], g["ue"], g["upf"], g["spread"]),
                         ("transport", 1000, 1, 0x80000001, "10.45.0.1", "", False))
        self.assertEqual(gtpu.ue_range(g), "10.45.0.1–10.45.3.232")
        self.assertEqual(gtpu.settings({"teid": "0x100", "setup": "upf", "upf": " 10.0.3.1 "})["teid"], 256, "hex is fine")
        self.assertEqual(gtpu.settings({"setup": "upf", "upf": "10.0.3.1"})["upf"], "10.0.3.1")

    def test_refusals(self):
        for prm, words in [({"setup": "sgw"}, "where the device"), ({"tunnels": 0}, "Number of tunnels"),
                           ({"tunnels": "many"}, "whole number"), ({"teid": 0}, "First uplink TEID"),
                           ({"teid": 0xFFFFFFFF, "tunnels": 2}, "run past"), ({"ue": "10.45.0"}, "IPv4 address"),
                           ({"ue": "224.0.0.1"}, "cannot be"), ({"setup": "upf"}, "UPF's N3 address"),
                           ({"teid": 1, "dl_teid": 500}, "overlap"), ({"ue": "255.255.255.200", "tunnels": 100}, "run past")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                gtpu.settings(prm)
        with self.assertRaisesRegex(ValueError, "overlap"):
            gtpu.settings({"teid": 1, "dl_teid": 5000}, max_tunnels=10000)    # the scale part's tunnels count too
        self.assertEqual(gtpu.settings({"setup": "upf", "upf": "1.2.3.4", "teid": 1, "dl_teid": 500})["dl_teid"], 500,
                         "the UPF setup sends no downlink tunnels")

    def test_header_and_offsets(self):
        self.assertEqual(gtpu.header(0x12345678, 100), bytes([0x30, 0xFF, 0, 100, 0x12, 0x34, 0x56, 0x78]))
        self.assertEqual(gtpu.offsets(0), {"outer": 14, "outer_sport": 34, "teid": 46, "inner": 50, "inner_src": 62,
                                           "inner_dst": 66, "plain_dst": 30})
        self.assertEqual(gtpu.offsets(2)["teid"], 54)

    def test_scale_steps(self):
        self.assertEqual(gtpu.scale_counts(1000000), [1000, 4000, 16000, 64000, 256000, 1000000])
        self.assertEqual(gtpu.scale_counts(1000), [1000])
        self.assertEqual(gtpu.round_count(214476), 210000)
        self.assertEqual(gtpu.between(64000, 256000), 130000)
        self.assertIsNone(gtpu.between(180000, 210000), "close enough")
        self.assertIsNone(gtpu.between(None, 1000))


class Planning(unittest.TestCase):
    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "gtp-%s" % self._testMethodName))

    def bad(self, prm, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan("gtpu", prm)
        self.assertIn(words, str(cm.exception))

    def test_plan(self):
        plan = self.e._plan("gtpu", {"tunnels": 5000, "scale_max": 100000})
        self.assertEqual(plan["sweep"]["sizes"], gtpu.SIZES)
        self.assertEqual(plan["sweep"]["pkt"]["gtp"]["tunnels"], 5000)
        self.assertTrue(plan["sweep"]["latency"], "through a transport device the delay is measured")
        self.assertEqual(plan["scale"]["counts"], [1000, 4000, 16000, 64000, 100000])
        self.assertEqual(plan["summary"]["ue_range"], "10.45.0.1–10.45.19.136")
        self.assertNotIn("flows", plan["summary"])
        self.assertEqual(results.title_of("gtpu", plan["summary"]),
                         "GTP-U through the device: 128–1518 B (5 sizes), 5,000 tunnels, scale to 100,000 tunnels, uplink and downlink")
        up = self.e._plan("gtpu", {"direction": "ab", "scale": False, "sizes": [256]})
        self.assertEqual(results.title_of("gtpu", up["summary"]), "GTP-U through the device: 256 B, 1,000 tunnels, uplink")

    def test_refusals(self):
        self.bad({"sizes": [64]}, "inside GTP-U (36 B of tunnel headers)")
        self.bad({"sizes": [128], "ip_version": 6}, "IPv4 tunnels")
        self.bad({"throughput": False, "scale": False}, "at least one part")
        self.bad({"scale_rate": 0}, "between 0 and 100")
        self.bad({"scale_max": 10}, "between 1,000")
        self.bad({"scale_size": 70}, "inside GTP-U")
        self.bad({"setup": "upf", "upf": "10.0.0.1"}, "Router (L3)")

    def test_upf_plan(self):
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        plan = self.e._plan("gtpu", {"setup": "upf", "upf": "10.0.0.1", "sizes": [128]})
        self.assertFalse(plan["sweep"]["latency"], "TRex cannot time packets whose outer header the UPF changes")
        self.assertNotIn("dl_teid", plan["summary"])
        self.assertTrue(results.title_of("gtpu", plan["summary"]).startswith("GTP-U UPF: 128 B"))


class Simulated(unittest.TestCase):
    """The real runner (search per size, then tunnel scale) over harness.fake_stl_trial's GTP-U device."""

    def setUp(self):
        G.update(harness.FAKE_GTP_DEFAULT)
        self.gap, E.SWEEP_GAP = E.SWEEP_GAP, 0
        self.e = harness.make_engine(os.path.join(harness.TMP, "gtps-%s" % self._testMethodName))

    def tearDown(self):
        E.SWEEP_GAP = self.gap
        G.update(harness.FAKE_GTP_DEFAULT)

    def run_test(self, **prm):
        self.e.start("gtpu", dict({"sizes": [256, 1024], "trial": 2, "scale_trial": 2, "precision": 5}, **prm), "UPF-1")
        return harness.wait_saved(self.e)

    def test_throughput_and_scale(self):
        rec = self.run_test()
        r = rec["result"]
        self.assertEqual([x["size"] for x in r["throughput"]], [256, 1024])
        for row in r["throughput"]:
            self.assertEqual(row["status"], "pass")
            self.assertTrue(75 <= row["best"]["rate"] <= 80, row["best"]["rate"])      # the device takes up to 80 %
            self.assertIsNotNone(row["best"]["lat_avg"])
        sc = r["scale"]
        self.assertEqual([s["tunnels"] for s in sc["steps"]], [1000, 4000, 16000, 64000, 256000, 130000, 180000, 210000])
        self.assertEqual((sc["max_ok"], sc["first_fail"]), (180000, 210000))
        self.assertEqual(rec["summary"]["status"], "info")
        self.assertIn("up to 180,000 tunnels without loss, loss at 210,000 (512 B at 50 %)", rec["summary"]["headline"])
        sm = results.summarize("gtpu", rec["params"], r)
        self.assertIn(["Most tunnels without loss", 180000, "tunnels", "higher"], sm["metrics"])
        tr = self.e.fake_gtp_trials
        self.assertTrue(all(t[2] == 1000 for t in tr if t[0] != 512), "the search uses the chosen number of tunnels")

    def test_everything_passes(self):
        G.update(max_pct=100, max_tunnels=10 ** 7)
        rec = self.run_test(scale_max=16000)
        self.assertEqual(rec["summary"]["status"], "pass")
        self.assertEqual(rec["summary"]["headline"], "Full line rate at every packet size · all 16,000 tunnels without loss (512 B at 50 %)")

    def test_blocked(self):
        G.update(block=True)
        rec = self.run_test(scale=False)
        self.assertEqual(rec["summary"]["status"], "fail")
        self.assertIn("is GTP-U (UDP 2152) let through?", rec["summary"]["headline"])

    def test_upf_without_sessions(self):
        G.update(block=True)
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        rec = self.run_test(setup="upf", upf="10.0.0.1", throughput=False, scale_max=4000)
        self.assertEqual(rec["summary"]["status"], "fail")
        self.assertIn("Nothing got through with 1,000 tunnels", rec["summary"]["headline"])
        self.assertIn("delay not measured", rec["summary"]["headline"])
        self.assertTrue(all(t[3] == "upf" for t in self.e.fake_gtp_trials))

    def test_few_tunnels_already_fail(self):
        G.update(max_tunnels=500)
        rec = self.run_test(throughput=False)
        self.assertEqual(rec["summary"]["status"], "fail")
        self.assertIn("Loses packets even with 1,000 tunnels", rec["summary"]["headline"])
        self.assertEqual(len(rec["result"]["scale"]["steps"]), 1)


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class Packets(unittest.TestCase):
    """The bytes on the wire, built with TRex's own scapy and field engine."""

    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "gtpp-%s" % self._testMethodName))
        self.e.port_cfg[0].update(ip="1.1.1.1")
        self.e.port_cfg[1].update(ip="2.2.2.2")

    def opts(self, **kw):
        return {"ipv6": False, "dscp": 0, "gtp": gtpu.settings(dict({"tunnels": 3}, **kw))}

    def test_uplink_frame(self):
        b = bytes(self.e._gtp_pkt(0, 1, 256, self.opts()))
        self.assertEqual(len(b), 252, "the frame without its 4-byte FCS")
        o = gtpu.offsets(0)
        self.assertEqual((b[23], struct.unpack("!H", b[36:38])[0]), (17, 2152), "outer UDP to port 2152")
        self.assertEqual(str(ipaddress.IPv4Address(b[30:34])), "2.2.2.2")
        self.assertEqual(b[42:44], b"\x30\xff")
        self.assertEqual(struct.unpack("!H", b[44:46])[0], len(b) - o["inner"], "GTP-U length = the inner packet")
        self.assertEqual(struct.unpack("!I", b[o["teid"]:o["teid"] + 4])[0], 1)
        self.assertEqual(str(ipaddress.IPv4Address(b[o["inner_src"]:o["inner_src"] + 4])), "10.45.0.1")
        self.assertEqual(str(ipaddress.IPv4Address(b[o["inner_dst"]:o["inner_dst"] + 4])), "2.2.2.2", "the server is the core side")

    def test_downlink_and_upf_frames(self):
        b = bytes(self.e._gtp_pkt(1, 0, 256, self.opts()))
        o = gtpu.offsets(0)
        self.assertEqual(struct.unpack("!I", b[o["teid"]:o["teid"] + 4])[0], 0x80000001)
        self.assertEqual(str(ipaddress.IPv4Address(b[o["inner_dst"]:o["inner_dst"] + 4])), "10.45.0.1")
        up = bytes(self.e._gtp_pkt(0, 1, 256, self.opts(setup="upf", upf="9.9.9.9")))
        self.assertEqual(str(ipaddress.IPv4Address(up[30:34])), "9.9.9.9", "uplink goes to the UPF's N3 address")
        plain = bytes(self.e._gtp_pkt(1, 0, 256, self.opts(setup="upf", upf="9.9.9.9")))
        self.assertEqual(len(plain), 252 - 36, "the UPF adds the 36 B back")
        self.assertEqual(str(ipaddress.IPv4Address(plain[30:34])), "10.45.0.1")

    def test_field_engine_compiles(self):
        for tx, kw in [(0, {}), (1, {}), (0, {"spread": True}), (1, {"setup": "upf", "upf": "9.9.9.9"})]:
            with self.subTest(tx=tx, kw=kw):
                s = E.STLStream(packet=self.e._data_pkt(tx, 1 - tx, 256, self.opts(**kw), 1), mode=E.STLTXCont(pps=10))
                s.to_json()
        self.assertIsNone(self.e._gtp_vm(0, self.opts(tunnels=1)), "one tunnel: nothing to vary")


if __name__ == "__main__":
    unittest.main()
