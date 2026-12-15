"""GTP-U in the traffic blast and the long test: planning (tunnel settings, sizes, delay, ports), titles, a whole
run through the harness, and (with the real TRex libraries) the streams the blast sends."""
import os
import unittest

import harness
import engine as E
import gtpu
import results

TUN = {"setup": "transport", "tunnels": 2000, "ue": "10.60.0.1", "teid": "0x100", "dl_teid": "0x90000000"}


class Planning(unittest.TestCase):
    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "gtpb-%s" % self._testMethodName))

    def bad(self, kind, prm, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan(kind, prm)
        self.assertIn(words, str(cm.exception))

    def test_blast_in_tunnels(self):
        plan = self.e._plan("stl", {"frame_size": 512, "rate_value": 20, "flows": 500, "gtp": dict(TUN)})
        g = plan["pkt"]["gtp"]
        self.assertEqual((g["tunnels"], g["teid"], g["dl_teid"], g["ue"]), (2000, 0x100, 0x90000000, "10.60.0.1"))
        self.assertEqual(plan["flows"], 1, "the tunnels spread the traffic, not UDP ports")
        self.assertTrue(plan["latency"])
        s = plan["summary"]
        self.assertEqual(s["gtp"]["ue_range"], "10.60.0.1–10.60.7.208")
        self.assertNotIn("upf", s["gtp"])
        self.assertEqual(results.title_of("stl", s), results.title_of("stl", dict(s, gtp=None)) + ", inside GTP-U, 2,000 tunnels")
        plain = self.e._plan("stl", {"frame_size": 512, "rate_value": 20, "flows": 500})
        self.assertNotIn("gtp", plain["pkt"])
        self.assertNotIn("gtp", plain["summary"])
        self.assertEqual(plain["flows"], 500)

    def test_mix_grows_to_hold_the_tunnel(self):
        plan = self.e._plan("stl", {"frame_size": "imix", "rate_value": 10, "gtp": dict(TUN)})
        self.assertEqual(min(sz for sz, _ in plan["mix"]), 82, "64 B + 36 B of tunnel headers does not fit: the smallest become 82 B")
        self.bad("stl", {"frame_size": 64, "rate_value": 10, "gtp": dict(TUN)}, "inside GTP-U (36 B of tunnel headers)")

    def test_upf(self):
        prm = {"frame_size": 256, "rate_value": 10, "latency": True, "gtp": {"setup": "upf", "upf": "10.100.0.1", "tunnels": 10}}
        self.bad("stl", prm, "Router (L3)")
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        plan = self.e._plan("stl", prm)
        self.assertFalse(plan["latency"], "TRex cannot time packets whose outer header the UPF changes")
        self.assertEqual(plan["summary"]["gtp"]["upf"], "10.100.0.1")
        self.assertNotIn("dl_teid", plan["summary"]["gtp"])
        self.assertTrue(results.title_of("stl", plan["summary"]).endswith(", to a UPF over GTP-U, 10 tunnels"))

    def test_refusals(self):
        self.bad("stl", {"frame_size": 256, "ip_version": 6, "gtp": dict(TUN)}, "IPv4 for now")
        self.bad("stl", {"frame_size": 256, "gtp": dict(TUN, tunnels=0)}, "Number of tunnels")
        self.bad("stl", {"frame_size": 256, "gtp": {"setup": "upf"}}, "N3 address")
        self.e.port_cfg[1]["ip"] = ""
        self.bad("stl", {"frame_size": 256, "gtp": dict(TUN)}, "Port 1 has no IPv4 address")

    def test_long_test_in_tunnels(self):
        plan = self.e._plan("soak", {"traffic": "packets", "hours": 1, "frame_size": "imix", "rate_value": 30, "gtp": dict(TUN)})
        self.assertEqual(plan["inner"]["pkt"]["gtp"]["tunnels"], 2000)
        self.assertEqual(plan["summary"]["gtp"]["tunnels"], 2000)
        self.assertIn("inside GTP-U, 2,000 tunnels", results.title_of("soak", plan["summary"]))


class Run(unittest.TestCase):
    def test_blast_saved(self):
        e = harness.make_engine(os.path.join(harness.TMP, "gtpb-run"))
        e.start("stl", {"frame_size": 256, "rate_value": 10, "duration": 5, "gtp": dict(TUN)}, "UPF-LAB")
        rec = harness.wait_saved(e)
        self.assertFalse(rec.get("error"), rec.get("error"))
        self.assertEqual(rec["params"]["gtp"]["tunnels"], 2000)
        self.assertIn("inside GTP-U", rec["title"] if "title" in rec else results.title_of("stl", rec["params"]))


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class Streams(unittest.TestCase):
    """The blast's streams inside GTP-U, as TRex compiles them."""

    def test_streams_compile(self):
        e = harness.make_engine(os.path.join(harness.TMP, "gtpb-streams"))
        e.port_cfg[0].update(ip="1.1.1.1")
        e.port_cfg[1].update(ip="2.2.2.2")
        plan = e._plan("stl", {"frame_size": "imix", "rate_value": 10, "gtp": dict(TUN)})
        for tx, (rx, _) in plan["streams"].items():
            for size, _ in plan["mix"]:
                b = E.STLStream(packet=e._data_pkt(tx, rx, size, plan["pkt"], plan["flows"]), mode=E.STLTXCont(pps=10))
                b.to_json()
            lat = bytes(e._pkt(tx, rx, 0, plan["pkt"], 1024, 5002, payload="y" * 82))
            self.assertEqual(lat[42:44], b"\x30\xff", "the delay packets travel in the tunnel too")


if __name__ == "__main__":
    unittest.main()
