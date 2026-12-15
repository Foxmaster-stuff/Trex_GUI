"""Routing tests (BGP / OSPF): settings, the BIRD configuration, reading the counters, and whole runs against a
simulated router (harness.FakeRouter) on a virtual clock."""
import os
import unittest

import harness
import engine as E
import routing as R
import results

F = harness.FAKE_ROUTER


def st(**prm):
    return R.settings(prm, "192.168.20.2", "192.168.20.1", "192.168.10.2", "192.168.10.1", "2001:db8:20::2", "2001:db8:10::2")


class Settings(unittest.TestCase):
    def test_defaults(self):
        g = st()
        self.assertEqual((g["protocol"], g["test"], g["node"], g["neighbor"], g["prefix"], g["plen"], g["max_routes"]),
                         ("bgp", "scale", "192.168.20.3", "192.168.20.1", "20.0.0.0", 24, 100000))
        self.assertEqual(g["steps"], [1000, 10000, 50000, 100000])
        c = st(test="converge")
        self.assertEqual((c["backup"], c["backup_neighbor"], c["events"]), ("192.168.10.3", "192.168.10.1", ["withdraw", "close", "silent"]))
        o = st(protocol="ospf", area="1")
        self.assertEqual((o["area"], o["hello"], o["dead"]), ("0.0.0.1", 10, 40))

    def test_refusals(self):
        for prm, words in [({"protocol": "isis"}, "BGP or OSPF"), ({"node": "192.168.20.1"}, "already the router"),
                           ({"node": "192.168.30.3"}, "not a host address"), ({"prefix": "20.0.0.5/24"}, "look like"),
                           ({"prefix": "223.255.0.0/24", "max_routes": 1000}, "run past"),
                           ({"prefix": "192.168.0.0/16", "max_routes": 1000}, "include the routing port"),
                           ({"max_routes": 3000000}, "between"), ({"protocol": "ospf", "hello": 10, "dead": 10}, "longer"),
                           ({"password": 'a"b'}, "quotes"), ({"test": "converge", "events": []}, "at least one")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                st(**prm)

    def test_overlapping_port_networks(self):
        with self.assertRaisesRegex(ValueError, "overlap"):
            R.settings({"test": "converge", "subnet": 16}, "192.168.20.2", "192.168.20.1", "192.168.10.2", "192.168.10.1")

    def test_targets_and_steps(self):
        g = st(prefix="20.0.0.0/22")
        first, last, step = R.targets(g, 3)
        self.assertEqual((first, last - first, step), (int(R.ipaddress.IPv4Address("20.0.0.1")), 2048, 1024))
        self.assertEqual(R.scale_steps(1000), [1000])
        self.assertEqual(R.scale_steps(300000), [1000, 10000, 50000, 100000, 200000, 300000])


class SettingsV6BfdFlap(unittest.TestCase):
    def test_ipv6_addresses(self):
        g = st(ipver=6, test="converge")
        self.assertEqual((g["node"], g["neighbor"], g["backup"], g["backup_neighbor"], g["node4"], g["backup4"]),
                         ("2001:db8:20::3", "2001:db8:20::1", "2001:db8:10::3", "2001:db8:10::1", "192.168.20.3", "192.168.10.3"))
        self.assertEqual((g["prefix"], g["plen"]), ("2001:db8:1000::", 64))
        first, last, step = R.targets(g, 3)
        self.assertEqual((R.ipaddress.IPv6Address(first << 64 | 1), last - first, step), (R.ipaddress.IPv6Address("2001:db8:1000::1"), 2, 1))
        self.assertEqual(R.targets(st(ipver=6, prefix="2001:db8:4000::/48"), 2)[2], 1 << 16)

    def test_ipv6_refusals(self):
        for prm, words in [({"ipver": 6, "prefix": "20.0.0.0/24"}, "look like 2001"), ({"ipver": 6, "prefix": "2001:db8::/80"}, "/16 to /64"),
                           ({"ipver": 6, "prefix": "fd00::/64"}, "2000::/3"), ({"ipver": 6, "node6": "2001:db8:20::1"}, "already the router"),
                           ({"ipver": 6, "neighbor6": "2001:db8:99::1"}, "not in the routing port"),
                           ({"ipver": 6, "prefix": "2001:db8:20::/64"}, "include the routing port")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                st(**prm)
        with self.assertRaisesRegex(ValueError, "no IPv6 address"):
            R.settings({"ipver": 6}, "192.168.20.2", "192.168.20.1", "192.168.10.2")

    def test_bfd_and_flap(self):
        g = st(test="converge", bfd=True)
        self.assertEqual((g["bfd"], g["bfd_ms"], g["bfd_mult"]), (True, 100, 3))
        self.assertFalse(st(bfd=True)["bfd"], "BFD only for the convergence test")
        with self.assertRaisesRegex(ValueError, "at most 100,000"):
            st(test="converge", bfd=True, pps=500000)
        f = st(test="flap")
        self.assertEqual((f["routes"], f["flap_routes"], f["flap_period"], f["duration"]), (10000, 1000, 10, 120))
        with self.assertRaisesRegex(ValueError, "at least one flap period"):
            st(test="flap", flap_period=60, duration=30)


class BirdConfig(unittest.TestCase):
    def test_ipv6_bfd_flap(self):
        g = st(ipver=6, test="converge", bfd=True, protocol="ospf")
        g.update(if_primary="bird-1-0-L", if_backup="bird-0-0-L")
        c = R.bird_config(g, 2, "up", "up")
        self.assertIn("route 2001:db8:1000:1::/64 blackhole;", c)
        self.assertIn("protocol ospf v3 trex_primary {", c)
        self.assertIn('interface "bird-1-0-L" {', c, "BIRD 2.0 picks OSPFv3 interfaces by name")
        self.assertIn("router id 192.168.10.3;", c)
        self.assertIn("protocol bfd {", c)
        self.assertEqual(c.count("bfd on;"), 2)
        b = R.bird_config(st(ipver=6, test="converge", bfd=True), 1, "up", "up")
        self.assertIn("neighbor 2001:db8:20::1 as 65000;", b)
        self.assertIn("    ipv6 { import none; export", b)
        self.assertIn("    bfd on;", b)
        f = R.bird_config(st(test="flap"), 2, "up", None, 2)
        self.assertIn("protocol static tester_flap {\n    ipv4;\n    route 20.0.2.0/24 blackhole;\n    route 20.0.3.0/24 blackhole;", f)
        self.assertIn('proto != "tester_flap"', f)

    def test_windows(self):
        smp = [(0, 0, 0), (0.5, 50, 50), (1.0, 100, 90), (1.5, 150, 140), (2.0, 200, 190)]
        self.assertEqual(R.windows(smp), [(0, 0.9), (1.0, 1.0)])

    def test_bgp(self):
        g = st(test="converge", routes=3, password="s3cret")
        both = R.bird_config(g, 3, "up", "up")
        self.assertIn("route 20.0.2.0/24 blackhole;", both)
        self.assertEqual(both.count("    route "), 3)
        self.assertIn("protocol bgp trex_primary {", both)
        self.assertIn("neighbor 192.168.20.1 as 65000;", both)
        self.assertIn("local 192.168.10.3 as 65001;", both)
        self.assertIn("neighbor 192.168.10.1 as 65000;", both, "the backup peers on the traffic port's network")
        self.assertEqual(both.count("bgp_path.prepend(65001)"), 3, "the backup's path is 3 longer")
        self.assertIn('password "s3cret";', both)
        self.assertIn("hold time 9; keepalive time 3;", both)
        self.assertIn("export none", R.bird_config(g, 3, "withdrawn", "up"))
        closed = R.bird_config(g, 3, "closed", "up")
        self.assertNotIn("trex_primary", closed)
        self.assertNotIn("primary {", R.bird_config(g, 0, None, None))

    def test_ospf(self):
        g = st(protocol="ospf", test="converge", routes=2, hello=2, dead=8, net_type="ptp")
        c = R.bird_config(g, 2, "up", "up")
        self.assertIn("protocol ospf v2 trex_primary {", c)
        self.assertIn("router id 192.168.10.3;", c)
        self.assertIn("interface 192.168.20.3/32 { type pointopoint; hello 2; dead 8; cost 10; };", c)
        self.assertIn("ospf_metric2 = 20000;", c)
        self.assertNotIn("bgp_path", c)


class Reading(unittest.TestCase):
    def test_states(self):
        txt = ("Name       Proto      Table      State  Since         Info\n"
               "device1    Device     ---        up     21:38:09.170\n"
               "trex_primary BGP        ---        start  21:38:36.524  Active    Socket: Connection refused\n"
               "trex_backup BGP        ---        up     21:38:36.524  Established\n")
        self.assertEqual(R.bgp_states(txt), {"trex_primary": ("start", "Active Socket: Connection refused"), "trex_backup": ("up", "Established")})

    def test_settled_and_outage(self):
        sm = [(0.5, 0.5), (1.0, 1.0), (1.5, 0.99999), (2.0, 1.0), (2.5, 1.0), (3.0, 1.0), (3.5, 1.0), (4.0, 1.0)]
        self.assertEqual(R.settled(sm, "full"), 1.0)
        self.assertIsNone(R.settled(sm[:5], "full"), "3 s needed")
        self.assertEqual(R.settled([(0.5, 0.2), (1, 0), (2, 0), (3, 0), (4, 0)], "empty"), 1)
        # 1000 pps; 300 packets lost = 300 ms on average per prefix; the last prefix back at 1 s
        c = [(0, 0, 0), (0.5, 500, 300), (1.0, 1000, 700)] + [(1.0 + k / 2.0, 1000 + 500 * k, 700 + 500 * k) for k in range(1, 9)]
        o = R.outage(c, 1000)
        self.assertEqual((o["lost"], o["ms"], o["full_at"]), (300, 300.0, 1.0), "the interval from 1.0 s on is full")


class Simulated(unittest.TestCase):
    def setUp(self):
        F.update(harness.FAKE_ROUTER_DEFAULT)
        self.e = harness.make_engine(os.path.join(harness.TMP, "route-%s" % self._testMethodName))
        for p in range(2):
            self.e.port_cfg[p]["mode"] = "L3"

    def tearDown(self):
        F.update(harness.FAKE_ROUTER_DEFAULT)

    def run_test(self, **prm):
        self.e.start("routing", prm, "EDGE-RTR")
        rec = harness.wait_saved(self.e, timeout=20)
        return rec, results.summarize("routing", rec["params"], rec["result"])

    def test_scale_finds_the_forwarding_table_limit(self):
        rec, sm = self.run_test(max_routes=200000)
        r = rec["result"]
        self.assertEqual([s["routes"] for s in r["steps"]], [1000, 10000, 50000, 100000, 200000])
        self.assertEqual((r["max_ok"], r["first_fail"]), (100000, 200000))
        self.assertTrue(abs(r["est_fib"] - 150000) <= 1000, r["est_fib"])
        s100 = r["steps"][3]
        self.assertTrue(2.0 <= s100["secs"] <= 4.0 and 15000 <= s100["rate"] <= 25000, s100)  # 50,000 more at 20,000/s
        self.assertNotIn("removal", r, "the step that failed left routes the router could not forward; no clean removal")
        self.assertEqual(sm["status"], "info")
        self.assertIn("forwards up to 100,000 routes", sm["headline"])
        self.assertIn("about 150,000", sm["headline"])
        self.assertIn(["Routes forwarded", 100000, "", "higher"], sm["metrics"])
        self.assertTrue(results.title_of("routing", rec["params"]).startswith("BGP route scale: up to 200,000 routes"))

    def test_scale_all_fit_and_removal(self):
        rec, sm = self.run_test(max_routes=50000)
        r = rec["result"]
        self.assertEqual((r["max_ok"], r.get("first_fail")), (50000, None))
        self.assertTrue(2.0 <= r["removal"]["secs"] <= 4.5, r["removal"])
        self.assertEqual(sm["status"], "pass")

    def test_max_prefix_drops_the_session(self):
        F.update(max_prefix=20000)
        rec, sm = self.run_test(max_routes=50000, wait=20)
        bad = rec["result"]["steps"][-1]
        self.assertEqual((bad["routes"], bad.get("dropped")), (50000, True))
        self.assertIn("session went down", sm["headline"])
        self.assertEqual(sm["status"], "fail")

    def test_session_never_comes_up(self):
        F.update(established=False)
        rec, sm = self.run_test()
        self.assertIn("did not come up", rec["result"]["error"])
        self.assertEqual(sm["status"], "fail")

    def test_routes_not_used(self):
        F.update(accept=False)
        rec, sm = self.run_test(wait=15)
        self.assertIn("import policy", rec["result"]["error"])

    def test_convergence(self):
        rec, sm = self.run_test(test="converge", routes=20000, steady=3)
        evs = {e["event"]: e for e in rec["result"]["events"]}
        self.assertEqual(list(evs), ["withdraw", "close", "silent"])
        for ev in ("withdraw", "close"):
            f = evs[ev]["fail"]
            # 0.2 s to act + 20,000 prefixes at 20,000/s: the last prefix moves after about 1.2 s, on average after 0.7 s
            self.assertTrue(0.9 <= f["moved"] <= 2.0 and 500 <= f["ms"] <= 1000, (ev, f))
            self.assertTrue(evs[ev]["restore"]["back"] and evs[ev]["restore"]["lost"] == 0, (ev, evs[ev]["restore"]))
        s = evs["silent"]["fail"]
        self.assertTrue(9.0 <= s["moved"] <= 11.0 and 9000 <= s["ms"] <= 10500, s)   # the 9 s hold time first
        self.assertEqual(sm["status"], "info")
        self.assertIn("withdraw", sm["headline"])
        self.assertTrue(any(m[0].startswith("Convergence, primary withdraws") for m in sm["metrics"]))

    def test_bfd_silent_is_fast(self):
        rec, sm = self.run_test(test="converge", routes=20000, steady=3, events=["silent"], bfd=True)
        s = rec["result"]["events"][0]["fail"]
        self.assertTrue(0.5 <= s["moved"] <= 2.5, s)       # 3 x 100 ms instead of the 9 s hold time
        self.assertTrue(results.title_of("routing", rec["params"]).endswith("silent, BFD"))

    def test_ipv6_convergence(self):
        for p, a in ((0, "2001:db8:10::2"), (1, "2001:db8:20::2")):
            self.e.port_cfg[p]["ipv6"] = a
        rec, sm = self.run_test(test="converge", routes=5000, steady=3, events=["withdraw"], ipver=6, protocol="ospf")
        self.assertTrue(rec["result"]["events"][0]["fail"]["back"], rec["result"])
        self.assertIn("protocol ospf v3 trex_primary", self.e.fake_router.configs[-1])
        self.assertTrue(results.title_of("routing", rec["params"]).startswith("OSPFv3 convergence"))

    def test_flap_clean(self):
        rec, sm = self.run_test(test="flap", routes=5000, flap_routes=500, flap_period=4, duration=20)
        f = rec["result"]["flap"]
        self.assertEqual((f["flaps"], f["lost"], f["drops"]), (5, 0, []))
        self.assertEqual(f["updates"], 5000)
        self.assertEqual(sm["status"], "pass")
        self.assertIn("lost nothing", sm["headline"])
        self.assertTrue(results.title_of("routing", rec["params"]).startswith("BGP route flapping: 500 routes every 4 s"))

    def test_flap_costs_stable_routes(self):
        F.update(churn_dip=0.5)
        rec, sm = self.run_test(test="flap", routes=5000, flap_routes=500, flap_period=4, duration=20)
        f = rec["result"]["flap"]
        self.assertTrue(f["lost"] > 0 and f["bad_secs"] >= 5 and f["worst"] < 0.9, f)
        self.assertEqual(sm["status"], "warn")

    def test_flap_drops_the_session(self):
        F.update(flap_drop=2000)
        rec, sm = self.run_test(test="flap", routes=5000, flap_routes=500, flap_period=4, duration=20)
        self.assertTrue(rec["result"]["flap"]["drops"])
        self.assertEqual(sm["status"], "fail")

    def test_refusals(self):
        self.e.port_cfg[0]["mode"] = "L2"
        with self.assertRaisesRegex(ValueError, "Router \\(L3\\)"):
            self.e._plan("routing", {})


if __name__ == "__main__":
    unittest.main()
