"""VLAN separation test: planning, frames, and the verdict against a simulated switch."""
import base64
import os
import unittest

import harness
import engine as E
import vlantest
import diagcap

SW = harness.FAKE_VLAN_SWITCH
DEFAULT = dict(SW)


class Frames(unittest.TestCase):
    def test_vlan_lists(self):
        self.assertEqual(vlantest.parse_vlans("10, 20;30-32 40", "x"), [10, 20, 30, 31, 32, 40])
        self.assertEqual(vlantest.parse_vlans([5, "6"], "x"), [5, 6])
        self.assertEqual(vlantest.parse_vlans("", "x"), [])
        for bad, words in (("10,abc", "'abc' is not a VLAN"), ("4095", "VLAN 4095 does not exist"), ("0", "does not exist"), ("20-10", "is not")):
            with self.assertRaises(ValueError) as cm:
                vlantest.parse_vlans(bad, "VLANs that should get through")
            self.assertIn(words, str(cm.exception))

    def test_frames_carry_tags_and_mark(self):
        macs = {0: "02:00:00:00:00:00", 1: "02:00:00:00:00:01"}
        items = vlantest.items_of([10], [30], "pass")
        fr = vlantest.frames(items, [(0, 1), (1, 0)], macs, hop=(1, 30))
        self.assertEqual(len(fr), 2 * (2 * 3 + 1))
        hop = [f for f in fr if f["kind"] == vlantest.HOP][0]
        d = diagcap.parse(hop["bytes"])
        self.assertEqual((d["vlans"], d["dst"], len(hop["bytes"])), ([1, 30], "ff:ff:ff:ff:ff:ff", 124))   # + FCS = 128 B
        uc = [f for f in fr if f["kind"] == vlantest.UCAST and f["tx"] == 1][0]
        self.assertEqual((diagcap.parse(uc["bytes"])["dst"], vlantest.mark_of(uc["bytes"])), ("02:00:00:00:00:00", (1, 0, 1)))
        untagged = [f for f in fr if f["tags"] == []]
        self.assertEqual(len(untagged), 4)
        self.assertEqual(diagcap.parse(untagged[0]["bytes"])["ip"], 4)
        self.assertIn("VLAN test frame from port 0 (broadcast)", diagcap.describe(diagcap.parse(fr[0]["bytes"])))


class Separation(unittest.TestCase):
    def setUp(self):
        SW.clear()
        SW.update(DEFAULT, carry=set(DEFAULT["carry"]), leak={})
        self.e = harness.make_engine(os.path.join(harness.TMP, "vlan-%s" % self._testMethodName))

    def tearDown(self):
        SW.clear()
        SW.update(DEFAULT, carry=set(DEFAULT["carry"]), leak={})

    def run_test(self, **prm):
        p = dict({"allowed": "10, 20", "blocked": "30"}, **prm)
        self.e.start("vlan", p, "SW-01")
        return harness.wait_saved(self.e)

    def test_planning(self):
        plan = self.e._plan("vlan", {"allowed": "10,20", "blocked": "30-31", "untagged": "pass", "hop": True})
        self.assertEqual(plan["dirs"], [(0, 1), (1, 0)])
        self.assertEqual(plan["hop"], (1, 30))                        # hop into the first blocked VLAN by default
        self.assertEqual([i["vlan"] for i in plan["items"]], [10, 20, 30, 31, 0])
        self.assertLess(plan["duration"], 20)
        bad = (({}, "List the VLANs"), ({"allowed": "10", "blocked": "10"}, "both as getting through and as blocked"),
               ({"allowed": "1-70"}, "is not a VLAN"), ({"allowed": "1-60,100-110"}, "At most 64"),
               ({"allowed": "10", "hop": True, "native": 10, "hop_into": 10}, "two different VLANs"))
        for prm, words in bad:
            with self.subTest(prm=prm), self.assertRaises(ValueError) as cm:
                self.e._plan("vlan", prm)
            self.assertIn(words, str(cm.exception))
        self.e.port_cfg[1]["mode"] = "L3"
        try:
            with self.assertRaises(ValueError) as cm:
                self.e._plan("vlan", {"allowed": "10"})
            self.assertIn("for switches", str(cm.exception))
        finally:
            self.e.port_cfg[1]["mode"] = "L2"

    def test_kept_apart(self):
        t = self.run_test()
        s = t["summary"]
        self.assertEqual(s["status"], "pass", s)
        self.assertIn("2 VLANs got through in the same VLAN, 1 blocked VLAN stayed out", s["headline"])
        r = t["result"]
        self.assertEqual((r["leaks"], r["blocked_through"], r["allowed_ok"], r["allowed"], r["blocked"]), (0, 0, 2, 2, 1))  # counted per VLAN
        self.assertEqual(t["title"], "VLAN separation: through: 10, 20; blocked: 30, both ways")
        self.assertTrue(self.e.results.capture_file(t["id"]))

    def test_leak(self):
        SW["leak"] = {10: 20}
        t = self.run_test()
        self.assertEqual(t["summary"]["status"], "fail")
        self.assertIn("1 VLAN leaked into another VLAN", t["summary"]["headline"])
        row = [x for x in t["result"]["rows"] if x["vlan"] == 10][0]
        self.assertIn("came out VLAN 20 at port 1", row["text"])

    def test_blocked_vlan_gets_through(self):
        SW["carry"] = {1, 10, 20, 30}
        t = self.run_test()
        self.assertIn("1 blocked VLAN got through", t["summary"]["headline"])
        row = [x for x in t["result"]["rows"] if x["vlan"] == 30][0]
        self.assertEqual(row["status"], "fail")
        self.assertIn("40 of 40 frames did", row["text"])

    def test_allowed_vlan_missing_and_native(self):
        SW["carry"] = {1, 10}
        SW["native"] = 10                                              # VLAN 10 leaves untagged
        t = self.run_test()
        rows = {x["vlan"]: x for x in t["result"]["rows"] if x["tx"] == 0}
        self.assertEqual(rows[20]["status"], "fail")
        self.assertIn("allowed on both switch ports", rows[20]["text"])
        self.assertEqual(rows[10]["status"], "warn")
        self.assertIn("arrives untagged", rows[10]["text"])
        self.assertIn("1 allowed VLAN did not get through", t["summary"]["headline"])

    def test_untagged_and_hopping(self):
        t = self.run_test(untagged="block", hop=True, native=1, hop_into=30)
        r = t["result"]
        self.assertEqual([h["status"] for h in r["hop"]], ["fail", "fail"])   # the native VLAN leaves untagged: inner tag 30 shows
        self.assertIn("double-tagged frames hopped into VLAN 30", t["summary"]["headline"])
        untagged = [x for x in r["rows"] if x["vlan"] == 0][0]
        self.assertEqual(untagged["status"], "fail")                   # untagged frames go to VLAN 1, which the trunk carries
        SW["carry"] = {10, 20}                                         # the native VLAN is not carried: no hopping, untagged blocked
        t = self.run_test(untagged="block", hop=True)
        self.assertEqual(t["summary"]["status"], "pass", t["summary"])
        self.assertIn("VLAN hopping did not work", t["summary"]["headline"])

    def test_low_rate_loss_is_a_warning(self):
        SW["drop"] = 5
        t = self.run_test(blocked="")
        self.assertEqual(t["summary"]["status"], "warn")
        self.assertIn("Only 30 of 40 frames got through", t["result"]["rows"][0]["text"])

    def test_stop(self):
        def stopped(plan, fr):
            raise E._Stopped()
        self.e._vlan_capture = stopped                                 # Stop pressed while the frames were on their way
        t = self.run_test()
        self.assertEqual(t["summary"]["status"], "stopped")


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class RealStreams(unittest.TestCase):
    """Real TRex only: the streams send the frames byte for byte, with their own MACs, as slow bursts."""
    def test_streams_keep_the_frames_macs(self):
        e = harness.make_engine(os.path.join(harness.TMP, "vlan-real"))
        plan = e._plan("vlan", {"allowed": "10", "blocked": "30", "hop": True})
        macs = {0: "02:00:00:00:00:01", 1: "02:00:00:00:00:02"}
        fr = vlantest.frames(plan["items"], plan["dirs"], macs, plan["hop"])
        by_tx = e._vlan_streams(plan, fr)
        self.assertEqual(sorted(by_tx), [0, 1])
        sent = [f for f in fr]
        got = []
        for tx in (0, 1):
            for st in by_tx[tx]:
                js = st.to_json()
                self.assertEqual(js["flags"] & 1, 1, "source MAC from the frame")
                self.assertEqual(js["flags"] >> 1 & 3, 1, "destination MAC from the frame")
                self.assertEqual(js["mode"]["total_pkts"], E.VLAN_COPIES)
                got.append(base64.b64decode(js["packet"]["binary"]))
        self.assertEqual(sorted(got), sorted(f["bytes"] for f in sent))
        self.assertIn(b"\xff" * 6, [g[:6] for g in got])
