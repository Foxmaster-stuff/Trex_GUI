"""The packet capture after a failed test: reading the packets, what they mean, the pcap file, and the engine part."""
import base64
import os
import socket
import struct
import unittest

import harness
import diagcap
from diagcap import MARK
import engine as E

A, B = "02:00:00:00:00:00", "02:00:00:00:00:01"


def mac(s):
    return bytes(int(x, 16) for x in s.split(":"))


def frame(src=A, dst=B, vlans=(), ips=("16.0.0.1", "48.0.0.1"), dscp=0, ttl=64, sport=4000, dport=5003, payload=b"",
          proto=17, l4=None, etype=0x0800, body=None):
    h = mac(dst) + mac(src)
    for v in vlans:
        h += struct.pack("!HH", 0x8100, v)
    h += struct.pack("!H", etype)
    if body is not None:
        return h + body
    if l4 is None:
        l4 = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, dscp << 2, 20 + len(l4), 0, 0, ttl, proto, 0,
                     socket.inet_aton(ips[0]), socket.inet_aton(ips[1]))
    return h + ip + l4


def ours(tx, var=0, **kw):
    return frame(payload=MARK + bytes([tx, var]) + b"x" * 30, **kw)


def pk(b, port, origin="RX", ts=0.0):
    return {"binary": b, "port": port, "origin": origin, "ts": ts}


def run(pkts, dirs=((0, 1),), n=5, tags=None, l3=None):
    return diagcap.analyze(pkts, list(dirs), n, tags or {}, l3 or {}, {"16.0.0.1", "48.0.0.1"}, 100)


def sent(tx, n=5, **kw):
    return [pk(ours(tx, **kw), tx, "TX") for _ in range(n)]


class Reading(unittest.TestCase):
    def test_parse(self):
        d = diagcap.parse(ours(0, vlans=(100, 200), dscp=46))
        self.assertEqual(d["vlans"], [100, 200])
        self.assertEqual((d["ip"], d["dscp"], d["ipsrc"], d["udp"], d["mark"]), (4, 46, "16.0.0.1", (4000, 5003), (0, 0)))
        arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac(A) + socket.inet_aton("16.0.0.254") + b"\0" * 6 + socket.inet_aton("16.0.0.9")
        self.assertEqual(diagcap.parse(frame(etype=0x0806, body=arp))["arp"], {"op": 1, "sender": "16.0.0.254", "target": "16.0.0.9"})
        self.assertEqual(diagcap.parse(b"\x01\x02")["vlans"], [])            # short junk does not break it

    def test_icmp_texts(self):
        icmp = lambda t, c: frame(proto=1, l4=bytes([t, c, 0, 0, 0, 0, 0, 0]), ips=("16.0.0.254", "16.0.0.1"))
        self.assertIn("firewall rule", diagcap.category(diagcap.parse(icmp(3, 13)))[0])
        self.assertIn("MTU", diagcap.category(diagcap.parse(icmp(3, 4)))[0])
        self.assertEqual(diagcap.category(diagcap.parse(icmp(3, 0)))[1], "fail")
        self.assertIn("routing loop", diagcap.category(diagcap.parse(icmp(11, 0)))[0])
        lldp = frame(dst="01:80:c2:00:00:0e", etype=0x88CC, body=b"\0" * 40)
        self.assertEqual(diagcap.category(diagcap.parse(lldp)), ("LLDP (the device announces itself)", "info"))


class Meaning(unittest.TestCase):
    def test_all_through_unchanged_means_speed(self):
        r = run(sent(0) + [pk(ours(0), 1)] * 5 + [pk(frame(dst="01:80:c2:00:00:00", etype=0x26, body=b"\0" * 40), 1)])
        self.assertTrue(r["clean"])
        self.assertEqual(r["findings"][0]["status"], "ok")
        self.assertIn("speed", r["findings"][0]["text"])
        self.assertEqual(r["dirs"][0]["arrived"], 5)
        self.assertEqual(r["other"][0]["text"], "Spanning tree (STP)")

    def test_nothing_arrives_and_the_firewall_says_why(self):
        block = frame(proto=1, l4=bytes([3, 13, 0, 0, 0, 0, 0, 0]), ips=("16.0.0.254", "16.0.0.1"))
        r = run(sent(0) + [pk(block, 0)] * 5)
        self.assertFalse(r["clean"])
        titles = [f["title"] for f in r["findings"]]
        self.assertTrue(titles[0].startswith("Port 0 → port 1: none of the 5 packets arrived"), titles)
        self.assertTrue(any("firewall rule" in t for t in titles), titles)

    def test_changes_on_the_way(self):
        r = run(sent(0, vlans=(100,), dscp=46) + [pk(ours(0, vlans=(200,), dscp=0, ips=("203.0.113.5", "48.0.0.1"), ttl=63), 1)] * 5,
                tags={1: [100]})
        texts = " | ".join(c["text"] for c in r["dirs"][0]["changes"])
        self.assertIn("VLAN changed: sent VLAN 100, arrived VLAN 200", texts)
        self.assertIn("DSCP changed from 46 to 0", texts)
        self.assertIn("source 16.0.0.1 became 203.0.113.5", texts)
        self.assertIn("Routed: the TTL went down by 1", texts)
        self.assertFalse(r["clean"])
        # a router port expects the TTL to go down: no note then
        r = run(sent(0) + [pk(ours(0, ttl=63), 1)] * 5, l3={0: True})
        self.assertTrue(r["clean"])

    def test_wrong_port_duplicates_and_partial(self):
        r = run(sent(0) + [pk(ours(0), 0)] * 5)
        self.assertIn("came back on the port that sent them", r["findings"][0]["title"])
        self.assertEqual(r["findings"][0]["status"], "fail")
        r = run(sent(0) + [pk(ours(0), 1)] * 10)
        self.assertIn("10 packets arrived for 5 sent", r["findings"][0]["title"])
        r = run(sent(0) + [pk(ours(0), 1)] * 2)
        self.assertIn("only 2 of 5 packets arrived", r["findings"][0]["title"])

    def test_arp_for_an_unknown_address(self):
        arp = struct.pack("!HHBBH", 1, 0x0800, 6, 4, 1) + mac(A) + socket.inet_aton("48.0.0.254") + b"\0" * 6 + socket.inet_aton("10.9.9.9")
        r = run(sent(0) + [pk(ours(0), 1)] * 5 + [pk(frame(dst="ff:ff:ff:ff:ff:ff", etype=0x0806, body=arp), 1)] * 3)
        self.assertFalse(r["clean"])
        self.assertTrue(any("looks for 10.9.9.9" in f["title"] and f["status"] == "warn" for f in r["findings"]))

    def test_rows_and_pcap(self):
        pkts = sent(0, 2) + [pk(ours(0), 1, ts=0.5)]
        rows = diagcap.rows(pkts)
        self.assertEqual(rows[2]["dir"], "rx")
        self.assertTrue(rows[2]["info"].startswith("Test packet from port 0, IPv4 16.0.0.1 → 48.0.0.1"), rows[2])
        path = os.path.join(harness.TMP, "t.pcap")
        diagcap.write_pcap(path, pkts, 1000.0)
        b = open(path, "rb").read()
        self.assertEqual(struct.unpack("<I", b[:4])[0], 0xA1B2C3D4)
        n, off = 0, 24
        while off < len(b):
            sec, usec, incl, _ = struct.unpack("<IIII", b[off:off + 16])
            off += 16 + incl
            n += 1
        self.assertEqual((n, sec, usec), (3, 1000, 500000))


class FakeClient:
    """Just enough of TRex for the capture: the 'device' is a function from sent packets to received ones."""
    def __init__(self, device):
        self.device, self.calls, self.dirs = device, [], []

    def __getattr__(self, name):                      # reset, set_service_mode, add_streams, start, stop, remove_all_streams
        def f(*a, **kw):
            self.calls.append(name)
            if name == "add_streams":
                self.dirs.append(kw["ports"][0])
        return f

    def start_capture(self, **kw):
        self.calls.append("start_capture")
        return {"id": 1, "ts": 0}

    def stop_capture(self, cid, output):
        self.calls.append("stop_capture")
        for tx in self.dirs:
            tx_pkts = [pk(ours(tx), tx, "TX") for _ in range(10)]
            output.extend(tx_pkts + self.device(tx))


class EngineCapture(unittest.TestCase):
    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "cap-%s" % self._testMethodName))
        self.e._apply_ports = lambda: None
        self.e._diag_streams = lambda dp: {tx: ["stream"] for tx, _ in dp["dirs"]}
        self.old = E.DIAG_LISTEN, E.DIAG_TAIL, E.DIAG_PPS
        E.DIAG_LISTEN, E.DIAG_TAIL, E.DIAG_PPS = 0, 0, 10 ** 6

    def tearDown(self):
        E.DIAG_LISTEN, E.DIAG_TAIL, E.DIAG_PPS = self.old

    def failed(self, kind="stl", params=None, lost=5000, request=None):
        plan = self.e._plan(kind, params or {"frame_size": 512, "rate_value": 90, "rate_unit": "percent", "duration": 10})
        r = harness.fake_result(kind, plan)
        for d in r.get("directions", []):
            d.update(lost=lost, received=d["sent"] - lost, loss_pct=lost / 1e4)
        t = {"id": self.e.results.new_id(), "kind": kind, "params": plan["summary"], "result": r, "request": request or {}, "phase": "done"}
        self.e.test = t
        return plan, t

    def test_a_failed_blast_gets_a_capture(self):
        self.e.client = FakeClient(lambda tx: [pk(ours(tx), tx ^ 1)] * 10)
        plan, t = self.failed()
        self.e._maybe_capture("stl", plan, t)
        c = t["capture"]
        self.assertEqual(c["findings"][0]["status"], "ok", c["findings"])
        self.assertEqual([d["arrived"] for d in c["dirs"]], [10, 10])
        self.assertEqual(c["variants"], [{"size": 512, "dscp": 0}])
        self.assertTrue(self.e.results.capture_file(t["id"]))
        self.assertEqual(t["phase"], "done")
        calls = self.e.client.calls
        self.assertLess(calls.index("set_service_mode"), calls.index("start_capture"))
        self.assertEqual(calls[-2:], ["set_service_mode", "remove_all_streams"])     # service mode off again
        # saved with the result, and removed with it
        self.e._save_result(t)
        self.assertIn("capture", self.e.results.get(t["id"]))
        self.e._set("ready", "Ready")                    # as Engine._run does after the capture
        self.e.delete_result(t["id"])
        self.assertIsNone(self.e.results.capture_file(t["id"]))

    def test_only_after_a_failed_packet_test(self):
        self.e.client = FakeClient(lambda tx: [])
        plan, t = self.failed(lost=0)                                  # passed
        self.e._maybe_capture("stl", plan, t)
        self.assertNotIn("capture", t)
        plan, t = self.failed(request={"capture": False})               # turned off by the API
        self.e._maybe_capture("stl", plan, t)
        self.assertNotIn("capture", t)
        plan, t = self.failed()
        t["stopped_by_user"] = True
        self.e._maybe_capture("stl", plan, t)
        self.assertNotIn("capture", t)
        self.assertEqual(self.e.client.calls, [])

    def test_packet_types_from_the_test(self):
        dp = self.e._diag_plan("stl", self.e._plan("stl", {"frame_size": "imix", "rate_value": 10, "rate_unit": "percent", "duration": 10}))
        self.assertEqual([s for s, _ in dp["variants"]], [64, 1518])
        dp = self.e._diag_plan("qos", self.e._plan("qos", {}))
        self.assertTrue(len({d for _, d in dp["variants"]}) > 1)              # one per priority class
        dp = self.e._diag_plan("sweep", self.e._plan("sweep", {"sizes": [64, 512, 1518], "direction": "both"}))
        self.assertEqual((dp["dirs"], [s for s, _ in dp["variants"]], dp["count"]), ([(0, 1), (1, 0)], [64, 1518], 100))
        self.assertIsNone(self.e._diag_plan("soak", self.e._plan("soak", {"traffic": "connections", "hours": 1})))

    def test_a_broken_capture_does_not_break_the_test(self):
        class Broken(FakeClient):
            def start_capture(self, **kw):
                raise RuntimeError("capture not supported")
        self.e.client = Broken(lambda tx: [])
        plan, t = self.failed()
        self.e._maybe_capture("stl", plan, t)
        self.assertIn("capture not supported", t["capture"]["error"])
        self.assertEqual(t["phase"], "done")


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class CapturePackets(unittest.TestCase):
    """Real TRex only: the capture packets are built from the test's own settings and carry the mark."""
    @classmethod
    def setUpClass(cls):
        cls.e = harness.make_engine(os.path.join(harness.TMP, "cap-real"))

    def test_marked_packets_with_vlan_and_size(self):
        e = self.e
        e.port_cfg[0]["vlan"] = e.port_cfg[1]["vlan"] = "100"
        try:
            dp = e._diag_plan("stl", e._plan("stl", {"frame_size": 256, "rate_value": 10, "rate_unit": "percent", "duration": 10, "dscp": 46}))
            ss = e._diag_streams(dp)
            self.assertEqual(sorted(ss), [0, 1])
            for tx in (0, 1):
                js = ss[tx][0].to_json()                                         # what TRex is sent
                d = diagcap.parse(base64.b64decode(js["packet"]["binary"]))
                self.assertEqual((d["vlans"], d["dscp"], d["mark"], d["len"]), ([100], 46, (tx, 0), 252))   # + 4 B FCS = 256
                self.assertEqual(js["mode"]["total_pkts"], dp["count"])
        finally:
            e.port_cfg[0]["vlan"] = e.port_cfg[1]["vlan"] = ""
