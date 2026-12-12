"""GTP-U MTU test: the probe packets, reading what came back, and whole runs against a simulated device that
fragments the tunnel packet, fragments the user packet, answers with ICMP, or drops."""
import os
import struct
import unittest

import harness
import engine as E
import gtpmtu
import gtpu
import results

G = harness.FAKE_GTP


def ends(tunnel=True):
    return {"tunnel": tunnel, "inner_src": "10.45.0.1", "inner_dst": "192.168.20.2", "outer_src": "192.168.10.2",
            "outer_dst": "192.168.20.2", "teid": 7}


class Probes(unittest.TestCase):
    def test_probe_bytes(self):
        b = gtpmtu.probe(1400, 0x8123, 0, ends(), None, [])
        self.assertEqual(len(b), 14 + 36 + 1400, "Ethernet + tunnel headers + the 1400-byte user packet")
        self.assertEqual(gtpmtu.checksum(b[14:34]), 0, "outer IPv4 header checksum is right")
        self.assertEqual(gtpmtu.checksum(b[50:70]), 0, "inner IPv4 header checksum is right")
        d = gtpmtu.parse(b)
        self.assertEqual((d["ip"]["len"], d["ip"]["id"], d["ip"]["df"], d["teid"], d["inner"]["len"], d["mark"]),
                         (1436, 0x8123, False, 7, 1400, {"size": 1400, "tx": 0}))
        df = gtpmtu.parse(gtpmtu.probe(1400, 1, 0, ends(), None, [100], df=True))
        self.assertTrue(df["ip"]["df"] and df["inner"]["df"])
        plain = gtpmtu.probe(1400, 2, 1, ends(tunnel=False), None, [])
        self.assertEqual((len(plain), gtpmtu.parse(plain)["mark"]), (1414, {"size": 1400, "tx": 1}))
        self.assertEqual(gtpmtu.frame_size(1464, 0), 1518)
        self.assertEqual(gtpmtu.max_inner(1), 9158)

    def test_sizes(self):
        c = gtpmtu.coarse_sizes(1200, 1500)
        self.assertEqual((c[0], c[-1], len(c) <= gtpmtu.ROUND1_SIZES), (1200, 1500, True))
        self.assertEqual(gtpmtu.fine_sizes(1456, 1464), [1457, 1458, 1459, 1460, 1461, 1462, 1463])
        self.assertEqual(gtpmtu.fine_sizes(1463, 1464), [])
        self.assertEqual(len(gtpmtu.fine_sizes(1000, 9000)), gtpmtu.ROUND1_SIZES)
        rows = [{"size": 1400, "outcome": "whole"}, {"size": 1464, "outcome": "whole"}, {"size": 1472, "outcome": "outer"},
                {"size": 1500, "outcome": "outer"}]
        self.assertEqual(gtpmtu.limits(rows), (1464, 1472))
        self.assertEqual(gtpmtu.limits(rows[:2]), (1464, None))
        self.assertEqual(gtpmtu.limits([{"size": 1200, "outcome": "dropped"}]), (None, 1200))

    def test_gtp_extension_headers_are_skipped(self):
        inner = gtpmtu.user_packet(200, 5, "10.45.0.1", "1.2.3.4", 0)
        ext = bytes([1, 0, 0, 0])                                 # a 4-byte extension header, no next one
        hdr = struct.pack("!BBHI", 0x34, 0xFF, len(inner) + 4 + 4, 9) + b"\0\0\0\x85" + ext
        b = gtpmtu.eth([], gtpmtu.ipv4("1.1.1.1", "2.2.2.2", gtpmtu.udp(2152, 2152, hdr + inner), 6))
        self.assertEqual(gtpmtu.parse(b)["mark"], {"size": 200, "tx": 0})


class Simulated(unittest.TestCase):
    def setUp(self):
        G.update(harness.FAKE_GTP_DEFAULT)
        self.gap, E.SWEEP_GAP = E.SWEEP_GAP, 0
        self.e = harness.make_engine(os.path.join(harness.TMP, "gmtu-%s" % self._testMethodName))

    def tearDown(self):
        E.SWEEP_GAP = self.gap
        G.update(harness.FAKE_GTP_DEFAULT)

    def run_test(self, **prm):
        self.e.start("gtpmtu", dict({"trial": 2, "precision": 5}, **prm), "N3-RTR")
        rec = harness.wait_saved(self.e)
        return rec, results.summarize("gtpmtu", rec["params"], rec["result"])

    def test_outer_fragmentation_and_its_cost(self):
        rec, sm = self.run_test()
        r = rec["result"]
        self.assertEqual(len(r["dirs"]), 2)
        for d in r["dirs"]:
            self.assertEqual((d["largest_whole"], d["first_bad"], d["above"], d["pieces"], d["path_mtu"]), (1464, 1465, "outer", 2, 1500))
            sp = d["speed"]
            self.assertEqual((sp["whole"]["size"], sp["frag"]["size"], sp["frag"]["pieces"]), (1464, 1465, 2))
            self.assertTrue(75 <= sp["whole"]["rate"] <= 80 and 35 <= sp["frag"]["rate"] <= 40, sp)
            self.assertGreater(sp["cost_pct"], 40)
        self.assertEqual(self.e.fake_probe_rounds, 2, "a coarse round, then byte by byte around the limit")
        self.assertEqual(sm["status"], "info")
        self.assertTrue(sm["headline"].startswith("Both ways: user packets up to 1464 B cross in one piece (1500 B with the tunnel); "
                                                  "bigger ones: the tunnel packet is fragmented into 2 pieces, which costs "), sm["headline"])
        self.assertIn(["Largest user packet in one piece (port 0 → 1)", 1464, "B", "higher"], sm["metrics"])
        self.assertTrue(rec["result"]["capture"]["count"] > 0)

    def test_icmp_with_df(self):
        G.update(too_big="icmp", mtu=1400)
        rec, sm = self.run_test(direction="ab", df=True, speed=False)
        d = rec["result"]["dirs"][0]
        self.assertEqual((d["largest_whole"], d["above"], d["icmp_mtu"]), (1364, "icmp", 1400))
        self.assertNotIn("speed", d)
        self.assertIn("dropped with ICMP \"fragmentation needed\" (the device reports MTU 1400)", sm["headline"])
        self.assertTrue(results.title_of("gtpmtu", rec["params"]).endswith("uplink, DF set"))

    def test_black_hole_fails(self):
        G.update(too_big="dropped")
        rec, sm = self.run_test(direction="ab", speed=False)
        self.assertEqual(sm["status"], "fail")
        self.assertIn("dropped without any message", sm["headline"])

    def test_everything_fits(self):
        G.update(mtu=9000)
        rec, sm = self.run_test(direction="ab")
        self.assertEqual(sm["status"], "pass")
        self.assertEqual(self.e.fake_probe_rounds, 1)
        self.assertIn("Every user packet up to 1500 B crosses in one piece (1536 B with the tunnel)", sm["headline"])

    def test_upf_fragments_the_user_packet(self):
        G.update(too_big="inner")
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        rec, sm = self.run_test(setup="upf", upf="10.0.0.1", speed=False, direction="both")
        ds = rec["result"]["dirs"]
        self.assertEqual([(d["from"], d["to"]) for d in ds], [(1, 0)], "a UPF: downlink only, from N6 to N3")
        self.assertEqual((ds[0]["largest_whole"], ds[0]["above"]), (1464, "inner"))
        self.assertIn("the user packet is fragmented before it goes into the tunnel", sm["headline"])
        self.assertTrue(results.title_of("gtpmtu", rec["params"]).startswith("GTP-U MTU into a UPF: user packets 1200–1500 B, downlink"))

    def test_refusals(self):
        for prm, words in [({"min_size": 1500, "max_size": 1400}, "smallest first"), ({"max_size": 9500}, "at most 9162 B"),
                           ({"ip_version": 6}, "IPv4"), ({"setup": "upf", "upf": "10.0.0.1"}, r"Router \(L3\)"),
                           ({"trial": 1}, "between 2 and 600")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                self.e._plan("gtpmtu", prm)


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class RealTrex(unittest.TestCase):
    """TRex's own scapy reads the probes as the intended GTP-U packets, and takes them as streams."""

    def test_trex_reads_the_probe(self):
        from trex.stl.api import Ether, IP, UDP, STLStream, STLPktBuilder, STLTXSingleBurst
        b = gtpmtu.probe(1400, 0x8123, 0, ends(), None, [100], df=True, tos=46 << 2)
        pk = Ether(b)
        self.assertEqual((pk[IP].len, pk[IP].flags.DF, pk[IP].tos, pk[UDP].dport, pk[UDP].sport), (1436, True, 184, 2152, 2152))
        self.assertEqual(IP(bytes(pk[UDP].payload)[8:]).len, 1400, "the user packet inside the 8-byte GTP-U header")
        s = STLStream(packet=STLPktBuilder(pkt_buffer=b), mode=STLTXSingleBurst(total_pkts=gtpmtu.COPIES, pps=gtpmtu.PPS))
        self.assertTrue(s.to_json())


if __name__ == "__main__":
    unittest.main()
