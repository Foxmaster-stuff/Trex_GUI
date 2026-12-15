"""Realistic traffic inside GTP-U (TRex's ASTF tunnel mode): planning (subscribers, TEIDs, ports, engine mode), the
tunnel set-up sent to TRex, titles, the long test with connections, the installer's service, and (with the real TRex
libraries) the profile and tunnel topology as TRex builds them."""
import os
import sys
import unittest

import harness
import engine as E
import gtpu
import results

sys.path.insert(0, os.path.dirname(harness.WEB))
import install  # noqa: E402

TUN = {"setup": "transport", "tunnels": 500, "ue": "10.45.0.1", "teid": "0x100"}
BASE = {"profile": "http", "cps": 200, "duration": 30}


class Recorder:
    """Stands in for the ASTF client: records the tunnel calls."""
    def __init__(self, supported=True):
        self.calls, self.supported = [], supported

    def is_tunnel_supported(self, t):
        return {"is_tunnel_supported": self.supported, "error_msg": "" if self.supported else "needs --software"}

    def activate_tunnel(self, **kw):
        self.calls.append(("activate", kw))

    def tunnels_topo_clear(self):
        self.calls.append(("clear", None))

    def tunnels_topo_load(self, topo):
        self.calls.append(("load", topo))


class Planning(unittest.TestCase):
    def setUp(self):
        self.e = harness.make_engine(os.path.join(harness.TMP, "gtpa-%s" % self._testMethodName))
        self.e.port_cfg[0]["ip"], self.e.port_cfg[1]["ip"] = "10.77.0.2", "10.78.0.2"

    def bad(self, kind, prm, words):
        with self.assertRaises(ValueError) as cm:
            self.e._plan(kind, prm)
        self.assertIn(words, str(cm.exception))

    def test_subscribers_replace_the_clients(self):
        plan = self.e._plan("astf", dict(BASE, gtp=dict(TUN)))
        self.assertEqual(plan["mode"], "astfgtp", "tunnel mode needs TRex in software mode: its own engine mode")
        self.assertEqual(plan["crange"], ["10.45.0.1", "10.45.1.244"])
        g = plan["gtp"]
        self.assertEqual((g["tunnels"], g["teid"], g["mss"], g["upf"]), (500, 0x100, 1400, ""))
        (ctx,) = plan["gtp_ctx"]
        self.assertEqual((ctx["src_start"], ctx["src_end"], ctx["initial_teid"], ctx["src_ip"], ctx["dst_ip"], ctx["sport"]),
                         ("10.45.0.1", "10.45.1.244", 0x100, "10.77.0.2", "10.78.0.2", 2152))
        s = plan["summary"]
        self.assertEqual(s["client_range"], "10.45.0.1-10.45.1.244")
        self.assertNotIn("upf", s["gtp"])
        self.assertEqual(s["per_pair"][0]["teids"], gtpu.teid_range(0x100, 500))
        self.assertEqual(results.title_of("astf", s), results.title_of("astf", dict(s, gtp=None)) + ", inside GTP-U, 500 subscribers")
        plain = self.e._plan("astf", dict(BASE))
        self.assertNotIn("mode", plain)
        self.assertNotIn("gtp", plain["summary"])

    def test_two_pairs(self):
        self.e._resize(4)
        self.e.port_info = [{"link": True, "speed": 25, "src_mac": "02:00:00:00:00:%02x" % p} for p in range(4)]
        self.e.port_cfg[2]["ip"], self.e.port_cfg[3]["ip"] = "10.79.0.2", "10.80.0.2"
        plan = self.e._plan("astf", dict(BASE, pairs=[0, 1], gtp=dict(TUN)))
        a, b = plan["gtp_ctx"]
        self.assertEqual((b["src_start"], b["src_end"]), ("11.45.0.1", "11.45.1.244"), "TRex shifts the clients by 1.0.0.0 per pair")
        self.assertEqual(b["initial_teid"], a["initial_teid"] + 500, "the TEIDs of the pairs do not overlap")
        self.assertEqual((b["src_ip"], b["dst_ip"]), ("10.79.0.2", "10.80.0.2"))

    def test_upf(self):
        prm = dict(BASE, gtp={"setup": "upf", "upf": "10.100.0.1", "tunnels": 20, "mss": 1360})
        self.bad("astf", prm, "Router (L3)")
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        plan = self.e._plan("astf", prm)
        self.assertEqual(plan["gtp_ctx"][0]["dst_ip"], "10.100.0.1", "uplink tunnels end at the UPF's N3 address")
        self.assertEqual(plan["gtp"]["mss"], 1360)
        self.assertTrue(results.title_of("astf", plan["summary"]).endswith(", to a UPF over GTP-U, 20 subscribers"))

    def test_refusals(self):
        self.bad("astf", dict(BASE, gtp=dict(TUN, tunnels=0)), "Number of subscribers")
        self.bad("astf", dict(BASE, gtp=dict(TUN, mss=1500)), "Inner TCP MSS")
        self.bad("astf", dict(BASE, gtp=dict(TUN, ue="255.255.255.0")), "run past 255.255.255.255")
        self.bad("astf", dict(BASE, gtp={"setup": "upf"}), "N3 address")
        self.e.port_cfg[1]["ip"] = ""
        self.bad("astf", dict(BASE, gtp=dict(TUN)), "Port 1 has no IPv4 address")

    def test_long_test_with_connections(self):
        plan = self.e._plan("soak", {"traffic": "connections", "hours": 1, "profile": "http", "cps": 100, "gtp": dict(TUN)})
        self.assertEqual(plan["mode"], "astfgtp")
        self.assertEqual(plan["inner"]["gtp_ctx"][0]["src_start"], "10.45.0.1")
        self.assertIn("inside GTP-U, 500 subscribers", results.title_of("soak", plan["summary"]))
        self.assertEqual(self.e._plan("soak", {"traffic": "connections", "hours": 1, "profile": "http", "cps": 100})["mode"], "astf")

    def test_tunnel_setup_sent_to_trex(self):
        for setup, loop in (("transport", True), ("upf", False)):
            for p in range(2):
                self.e.port_cfg[p]["mode"] = "L3"
            plan = self.e._plan("astf", dict(BASE, gtp=dict(TUN, setup=setup, upf="10.100.0.1")))
            self.e.client = rec = Recorder()
            self.e._astf_tunnels(plan)
            names = [c[0] for c in rec.calls]
            self.assertEqual(names, ["activate", "clear", "load"], "the last run's tunnels go before the new ones load")
            self.assertEqual(rec.calls[0][1], {"tunnel_type": 1, "activate": True, "loopback": loop},
                             "through a device TRex is both tunnel ends; with a UPF the servers see plain packets")
            (ctx,) = rec.calls[2][1].tunnel_ctxs if not harness.REAL_TREX else [c.get_data() for c in rec.calls[2][1].tunnel_ctxs]
            self.assertEqual(ctx["dst_ip"], "10.100.0.1" if setup == "upf" else "10.78.0.2")
        self.e.client = Recorder(supported=False)
        with self.assertRaises(RuntimeError) as cm:
            self.e._astf_tunnels(plan)
        self.assertIn("needs --software", str(cm.exception))

    def test_static_arp_entries(self):
        """TRex's tunnel mode cannot answer ARP: the plan lists the fixed entries the device needs."""
        plan = self.e._plan("astf", dict(BASE, gtp=dict(TUN)))
        self.assertEqual(plan["summary"]["gtp"]["static_arp"], [{"port": 0, "ip": "10.77.0.2", "mac": "02:00:00:00:00:00"},
                                                                {"port": 1, "ip": "10.78.0.2", "mac": "02:00:00:00:00:01"}])
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"
        upf = self.e._plan("astf", dict(BASE, gtp={"setup": "upf", "upf": "10.100.0.1"}))
        self.assertEqual([x["port"] for x in upf["summary"]["gtp"]["static_arp"]], [0], "with a UPF the N6 side is plain: TRex answers there")

    def test_engine_mode_known(self):
        self.assertEqual(E.UNITS["astfgtp"], "trex-astfgtp.service")
        self.assertIn("astfgtp", E.ASTF_MODES)
        unit = install.unit_text("astfgtp", "/opt/trex/current", 2, "")
        self.assertIn("--astf -i --software --tso-disable", unit)
        self.assertIn("Conflicts=trex-stl.service trex-astf.service trex-route.service trex-emu.service", unit)
        self.assertIn("trex-astfgtp.service", install.unit_text("stl", "/opt/trex/current", 2, ""))


class Run(unittest.TestCase):
    def test_saved(self):
        e = harness.make_engine(os.path.join(harness.TMP, "gtpa-run"))
        e.port_cfg[0]["ip"], e.port_cfg[1]["ip"] = "10.77.0.2", "10.78.0.2"
        e.start("astf", dict(BASE, duration=10, gtp=dict(TUN)), "UPF-LAB")
        rec = harness.wait_saved(e)
        self.assertFalse(rec.get("error"), rec.get("error"))
        self.assertEqual(rec["params"]["gtp"]["tunnels"], 500)
        self.assertIn("inside GTP-U, 500 subscribers", results.title_of("astf", rec["params"]))


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class Profile(unittest.TestCase):
    def test_profile_carries_the_mss(self):
        e = harness.make_engine(os.path.join(harness.TMP, "gtpa-prof"))
        e.port_cfg[0]["ip"], e.port_cfg[1]["ip"] = "10.77.0.2", "10.78.0.2"
        plan = e._plan("astf", dict(BASE, gtp=dict(TUN, mss=1380)))
        profile, _, _ = e._astf_profile(plan)
        js = profile.to_json()
        self.assertEqual(js["c_glob_info"]["tcp"]["mss"], 1380)
        self.assertEqual(js["s_glob_info"]["tcp"]["mss"], 1380)


if __name__ == "__main__":
    unittest.main()
