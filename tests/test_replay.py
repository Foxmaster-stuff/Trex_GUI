"""Replaying capture files: reading pcap / pcapng, describing them, preparing what each port sends, planning."""
import os
import socket
import tempfile
import unittest

import harness
import pcapgen as G
import replay


def sample(path, fmt="pcap"):
    """A small conversation: client 10.0.0.1 talks to 10.0.0.2 (UDP and TCP), one IPv6 exchange, ARP, a VLAN tag."""
    c, s = "10.0.0.1", "10.0.0.2"
    pk = [(100.0, G.ether(G.ipv4(c, s, 17, G.udp(1000, 53)), 0x0800)),
          (100.001, G.ether(G.ipv4(s, c, 17, G.udp(53, 1000, b"y" * 60)), 0x0800)),
          (100.5, G.arp()),
          (101.0, G.ether(G.ipv4(c, s, 6, G.tcp(40000, 80, b"GET / HTTP/1.1\r\n\r\n")), 0x0800, tags=[(0x8100, 42)])),
          (130.0, G.ether(G.ipv6("2001:db8::1", "2001:db8::2", 17, G.udp(5000, 6000)), 0x86DD)),   # after a 29 s pause
          (130.002, G.ether(G.ipv6("2001:db8::2", "2001:db8::1", 6, G.tcp(6000, 5000)), 0x86DD))]
    if fmt == "pcapng":
        G.write_pcapng(path, pk)
    else:
        G.write_pcap(path, pk, ns=(fmt == "ns"))
    return pk


class Reading(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=harness.TMP)

    def test_formats_read_the_same(self):
        got = {}
        for fmt in ("pcap", "ns", "pcapng"):
            p = os.path.join(self.d, "s." + fmt)
            sample(p, fmt)
            got[fmt] = [(round(ts, 6), d) for ts, lt, d, _ in replay.read_packets(p)]
        self.assertEqual(len(got["pcap"]), 6)
        self.assertEqual(got["pcap"], got["ns"])
        self.assertEqual(got["pcap"], got["pcapng"])

    def test_description(self):
        p = os.path.join(self.d, "s.pcap")
        sample(p)
        i = replay.analyse(p)
        self.assertEqual((i["packets"], i["usable"], i["not_ip"], i["ipv4"], i["ipv6"], i["tagged"]), (6, 5, 1, 3, 2, 1))
        self.assertEqual(i["protocols"]["TCP"], 2)
        self.assertEqual(i["conversations"], 2)
        self.assertAlmostEqual(i["duration"], 30.002, places=3)
        self.assertAlmostEqual(i["duration_squeezed"], 2.002, places=3)       # the 29 s pause counts as 1 s
        self.assertEqual(i["top"][0]["a"], "10.0.0.1")
        self.assertEqual(i["min_size"], 64)

    def test_not_a_capture(self):
        p = os.path.join(self.d, "x.pcap")
        for content, words in ((b"hello world, not a pcap", "not a capture file"), (b"", "empty")):
            with open(p, "wb") as f:
                f.write(content)
            with self.assertRaises(replay.CaptureError) as cm:
                replay.analyse(p)
            self.assertIn(words, str(cm.exception))
        G.write_pcap(p, [(1.0, G.arp())])
        with self.assertRaises(replay.CaptureError) as cm:
            replay.analyse(p)
        self.assertIn("no IPv4 or IPv6", str(cm.exception))

    def test_linux_cooked_capture(self):
        p = os.path.join(self.d, "sll.pcap")
        ip = G.ipv4("10.1.1.1", "10.1.1.2", 17, G.udp(1, 2))
        sll = b"\x00\x00\x00\x01\x00\x06" + b"\x00" * 8 + b"\x08\x00"
        with open(p, "wb") as f:
            import struct
            f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 113))
            f.write(struct.pack("<IIII", 1, 0, len(sll + ip), len(sll + ip)) + sll + ip)
        self.assertEqual(replay.analyse(p)["usable"], 1)


class Preparing(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=harness.TMP)
        self.src = os.path.join(self.d, "s.pcap")
        sample(self.src)
        self.out = {"a": os.path.join(self.d, "a.pcap"), "b": os.path.join(self.d, "b.pcap")}

    def test_both_ways_splits_by_conversation(self):
        st = replay.prepare(self.src, self.out, "both")
        self.assertEqual((st["a"]["packets"], st["b"]["packets"]), (3, 2))
        self.assertEqual(st["skipped"]["not_ip"], 1)
        a = G.read_pcap(self.out["a"])
        b = G.read_pcap(self.out["b"])
        self.assertEqual(socket.inet_ntoa(a[0][1][26:30]), "10.0.0.1")       # client side sends from port A
        self.assertEqual(socket.inet_ntoa(b[0][1][26:30]), "10.0.0.2")
        self.assertAlmostEqual(b[0][0], 0.001, places=6)                     # the reply keeps its place in time
        self.assertAlmostEqual(a[-1][0], 2.0, places=6)                      # 29 s pause shortened to 1 s
        self.assertTrue(all(len(fr) >= 60 for _, fr in a + b))

    def test_one_way(self):
        st = replay.prepare(self.src, self.out, "ba", max_gap=None)
        self.assertIsNone(st["a"])
        self.assertEqual(st["b"]["packets"], 5)
        self.assertAlmostEqual(st["duration"], 30.002, places=3)

    def test_vlan_tags(self):
        replay.prepare(self.src, self.out, "ab", tags={"a": replay.vlan_bytes([200, 100]), "b": b""})
        frames = [fr for _, fr in G.read_pcap(self.out["a"])]
        self.assertTrue(all(fr[12:14] == b"\x88\xa8" and fr[16:18] == b"\x81\x00" for fr in frames))   # QinQ on every packet
        self.assertTrue(all(G.l4_ok(fr) for fr in frames))
        replay.prepare(self.src, self.out, "ab", keep_vlan=True)
        frames = [fr for _, fr in G.read_pcap(self.out["a"])]
        self.assertEqual(sum(1 for fr in frames if fr[12:14] == b"\x81\x00"), 1)                     # only the one from the file

    def test_tester_addresses_keep_checksums_right(self):
        addrs = {"a": {4: socket.inet_aton("192.168.10.2"), 6: socket.inet_pton(socket.AF_INET6, "2001:db8:10::2")},
                 "b": {4: socket.inet_aton("192.168.20.2"), 6: socket.inet_pton(socket.AF_INET6, "2001:db8:20::2")}}
        replay.prepare(self.src, self.out, "both", addrs=addrs)
        a = [fr for _, fr in G.read_pcap(self.out["a"])]
        b = [fr for _, fr in G.read_pcap(self.out["b"])]
        for fr in a + b:
            self.assertTrue(G.l4_ok(fr), fr.hex())
        self.assertEqual((socket.inet_ntoa(a[0][26:30]), socket.inet_ntoa(a[0][30:34])), ("192.168.10.2", "192.168.20.2"))
        self.assertEqual(socket.inet_ntoa(b[0][26:30]), "192.168.20.2")
        v6 = [fr for fr in b if fr[12:14] == b"\x86\xdd"][0]
        self.assertEqual(socket.inet_ntop(socket.AF_INET6, v6[22:38]), "2001:db8:20::2")

    def test_pppoe_is_unwrapped(self):
        import struct
        ip = G.ipv4("100.64.0.9", "8.8.8.8", 6, G.tcp(2131, 80))
        fr = G.ether(struct.pack(">BBHH", 0x11, 0, 0x0976, len(ip) + 2) + b"\x00\x21" + ip, 0x8864)
        G.write_pcap(self.src, [(1.0, fr)])
        self.assertEqual(replay.analyse(self.src)["pppoe"], 1)
        replay.prepare(self.src, self.out, "ab", addrs={"a": {4: socket.inet_aton("192.168.10.2")}, "b": {4: socket.inet_aton("192.168.20.2")}})
        out = G.read_pcap(self.out["a"])[0][1]
        self.assertEqual(out[12:14], b"\x08\x00")                  # plain IPv4 now
        self.assertEqual(socket.inet_ntoa(out[30:34]), "192.168.20.2")
        self.assertTrue(G.l4_ok(out))

    def test_cut_packets_are_filled_up(self):
        fr = G.ether(G.ipv4("1.1.1.1", "2.2.2.2", 17, G.udp(1, 2, b"z" * 400)), 0x0800)
        G.write_pcap(self.src, [(1.0, fr[:96], len(fr))])
        self.assertEqual(replay.analyse(self.src)["cut"], 1)
        st = replay.prepare(self.src, self.out, "ab")
        self.assertEqual(st["cut"], 1)
        self.assertEqual(len(G.read_pcap(self.out["a"])[0][1]), len(fr))


class Library(unittest.TestCase):
    def test_upload_list_delete(self):
        import io
        d = tempfile.mkdtemp(dir=harness.TMP)
        lib = replay.Library(d)
        p = os.path.join(d, "x.pcap")
        sample(p)
        raw = open(p, "rb").read()
        m = lib.add("../../etc/My capture?.pcap", io.BytesIO(raw), len(raw))
        self.assertEqual(m["name"], "My capture_.pcap")
        self.assertEqual(m["info"]["usable"], 5)
        self.assertEqual([x["id"] for x in lib.list()], [m["id"]])
        meta, path = lib.get(m["id"])
        self.assertTrue(os.path.isfile(path))
        for bad in ("../x", "cap:../config.json", "cap:x.json", ""):
            self.assertEqual(lib.get(bad), (None, None))
        with self.assertRaises(replay.CaptureError):
            lib.add("junk.pcap", io.BytesIO(b"not a capture at all"), 20)
        self.assertEqual(len(lib.list()), 1)                     # the bad upload is not kept
        lib.delete(m["id"])
        self.assertEqual(lib.list(), [])


class Planning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import io
        cls.e = harness.make_engine(os.path.join(harness.TMP, "replay-data"))
        p = os.path.join(harness.TMP, "plan.pcap")
        sample(p)
        raw = open(p, "rb").read()
        cls.fid = cls.e.pcaps.add("plan.pcap", io.BytesIO(raw), len(raw))["id"]

    def plan(self, **kw):
        return self.e._plan("replay", dict({"file": self.fid}, **kw))

    def test_good(self):
        p = self.plan()
        self.assertEqual(p["summary"]["addresses"], "keep")                  # L2 ports: the file's addresses
        self.assertEqual(p["summary"]["duration"], 3)                        # 2.002 s with the pause shortened
        self.assertEqual(self.plan(speedup=2, repeat=10)["summary"]["duration"], 11)
        self.assertEqual(self.plan(timing="pps", rate_value=1, repeat=2)["summary"]["duration"], 10)
        self.assertEqual(self.plan(repeat=1000, max_seconds=60)["summary"]["duration"], 60)
        import results
        self.assertEqual(results.title_of("replay", self.plan(speedup=2, repeat=3)["summary"]),
                         "Replay: plan.pcap, 2× as fast as recorded, 3 times, both ways")

    def test_routed_ports_get_the_tester_addresses(self):
        self.e.port_cfg[0]["mode"] = "L3"
        try:
            self.assertEqual(self.plan()["summary"]["addresses"], "tester")
            self.assertEqual(self.plan(addresses="keep")["summary"]["addresses"], "keep")
        finally:
            self.e.port_cfg[0]["mode"] = "L2"

    def test_bad(self):
        for kw, words in (({"file": ""}, "Pick a capture file"), ({"file": "aaaaaaaaaaaa"}, "no longer exists"),
                          ({"repeat": 0}, "1 to 100,000"), ({"speedup": 0}, "Speed-up"),
                          ({"speedup": 10 ** 4, "repeat": 1}, None), ({"timing": "pps", "rate_value": 10 ** 9}, "Packets per second"),
                          ({"timing": "percent", "rate_value": 150}, "100 %"), ({"repeat": 100000, "timing": "pps", "rate_value": 1}, "24 hours"),
                          ({"timing": "fast"}, "how fast")):
            with self.subTest(kw=kw):
                if words is None:
                    self.plan(**kw)
                    continue
                with self.assertRaises(ValueError) as cm:
                    self.plan(**kw)
                self.assertIn(words, str(cm.exception))


class Verdict(unittest.TestCase):
    def test_summary(self):
        import results
        d = lambda sent, got, exp=None: {"directions": [{"from": 0, "to": 1, "sent": sent, "received": got, "lost": max(0, sent - got),
                                                          "expected": exp or sent, "avg_rx_bps": 1e9, "avg_rx_pps": 1e5}]}
        p = {"max_loss_pct": 0, "file_name": "x.pcap"}
        sm = results.summarize("replay", p, d(1000, 1000))
        self.assertEqual(sm["status"], "pass")
        self.assertTrue(sm["headline"].startswith("No packets lost: 1,000 packets replayed"))
        self.assertEqual(results.summarize("replay", p, d(1000, 900))["status"], "fail")
        self.assertEqual(results.summarize("replay", dict(p, max_loss_pct=20), d(1000, 900))["status"], "pass")
        self.assertIn("only 500 of the 1,000 packets were sent", results.summarize("replay", p, d(500, 500, 1000))["headline"])


if __name__ == "__main__":
    unittest.main()
