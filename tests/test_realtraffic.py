"""Realistic traffic: application mixes, speed in Gbit/s, and results per application."""
import os
import unittest

import harness
from harness import Client
import realtraffic as RT
from results import summarize


def ports_of(caps):
    return [port or RT.CAPS[f][1] for f, _, port in caps]


class Mixes(unittest.TestCase):
    def test_every_mix_uses_known_captures_with_unique_ports(self):
        for key, m in RT.MIXES.items():
            with self.subTest(mix=key):
                for f, cps, _ in m["caps"]:
                    self.assertIn(f, RT.CAPS)
                    self.assertGreater(cps, 0)
                ports = ports_of(m["caps"])
                self.assertEqual(len(ports), len(set(ports)), "TRex tells applications apart by port")
        for a, d in RT.APPS.items():
            for f, _ in d["caps"]:
                self.assertEqual(RT.CAPS[f][0], a)
            self.assertLessEqual(len(a), 20, "TRex template group names are at most 20 characters")

    def test_custom_mix(self):
        every = {a: 100.0 / len(RT.APPS) for a in RT.APPS}
        caps = RT.custom_caps(every)
        ports = ports_of(caps)
        self.assertEqual(len(ports), len(set(ports)))
        self.assertEqual(len(caps), sum(len(d["caps"]) for d in RT.APPS.values()))
        self.assertEqual(RT.custom_caps(every), caps, "the same shares always give the same ports")
        sh = RT.app_shares(RT.custom_caps({"web": 70, "dns": 30}))
        self.assertAlmostEqual(sh["web"], 70)
        self.assertAlmostEqual(sh["dns"], 30)
        sh = RT.app_shares(RT.custom_caps({"mail": 50, "https": 50}))
        self.assertAlmostEqual(sh["mail"], 50, msg="an application's captures share its part")
        for bad, why in (({"web": 50}, "add up to 50"), ({"nope": 100}, "Unknown"), ({"web": -5, "dns": 105}, "between 0 and 100"),
                         ({}, "at least one"), ({"web": "x"}, "number")):
            with self.assertRaises(ValueError) as cm:
                RT.custom_caps(bad)
            self.assertIn(why, str(cm.exception))

    def test_speed_in_gbps(self):
        p = RT.plan({"profile": "http", "rate_unit": "gbps", "gbps": 1})
        self.assertAlmostEqual(p["cps"], round(1e9 / 8 / 34573, 1))
        self.assertAlmostEqual(p["est_gbps"], 1, places=2)
        p = RT.plan({"profile": "internet", "cps": 1000})
        self.assertEqual(p["rate_unit"], "cps")
        self.assertIsNone(p["gbps"])
        self.assertTrue(p["long_flows"])
        self.assertIn("dns", p["apps"])
        self.assertAlmostEqual(sum(p["shares"].values()), 100, places=1)
        for bad in ({"profile": "http", "rate_unit": "gbps", "gbps": 0}, {"profile": "http", "rate_unit": "x"},
                    {"profile": "nope"}, {"profile": "dns", "rate_unit": "gbps", "gbps": 1000}):
            with self.assertRaises(ValueError):
                RT.plan(bad)

    def test_counting_per_application(self):
        tg = {"web": {"client": {"tcps_connattempt": 1000, "tcps_connects": 990, "tcps_sndbyte": 100_000},
                      "server": {"tcps_sndbyte": 1_000_000, "tcps_rcvbyte": 100_000}},
              "dns": {"client": {"udps_connects": 500, "udps_sndbyte": 30_000}, "server": {"udps_accepts": 450, "udps_rcvbyte": 27_000}}}
        rows = {r["app"]: r for r in RT.per_app(tg, ["web", "dns", "mail"], 10)}
        self.assertEqual((rows["web"]["tried"], rows["web"]["worked"], rows["web"]["failed"]), (1000, 990, 10))
        self.assertEqual(rows["web"]["success_pct"], 99.0)
        self.assertEqual((rows["dns"]["tried"], rows["dns"]["worked"]), (500, 450), "UDP: worked = reached a server")
        self.assertEqual(rows["dns"]["lost_bytes"], 3000)
        self.assertIsNone(rows["mail"]["success_pct"], "no connections started")
        self.assertAlmostEqual(rows["web"]["gbps"], 1_100_000 * 8 / 1e9 / 10)

    def test_verdict_names_the_application(self):
        p = {"cps": 1000, "success_pct": 99.9, "profile_name": "Internet mix"}
        rows = [{"app": "web", "name": "Web browsing (HTTP)", "tried": 1000, "worked": 1000, "success_pct": 100.0},
                {"app": "dns", "name": "DNS lookups", "tried": 1000, "worked": 900, "success_pct": 90.0}]
        r = {"attempted": 2000, "completed": 1900, "dropped": 0, "errors": [], "avg_cps": 1000, "apps": rows}
        s = summarize("astf", p, r)
        self.assertEqual(s["status"], "fail")
        self.assertIn("DNS lookups: only 90 %", s["headline"])
        self.assertIn(["Connections completed, DNS lookups", 90.0, "%", "higher"], s["metrics"])
        rows[1].update(worked=1000, success_pct=100.0)
        r.update(completed=2000)
        s = summarize("astf", p, r)
        self.assertEqual(s["status"], "pass")
        self.assertIn("Every application worked", s["headline"])
        s = summarize("astf", dict(p, success_pct=99), dict(r, completed=1995, apps=[dict(rows[0], worked=995, success_pct=99.5), rows[1]]))
        self.assertEqual(s["status"], "pass", "the required share can be lowered")

    def test_late_resends_do_not_fail_the_test(self):
        """TRex's err_cwf ("client pkt without flow"): resends that arrive after the client closed the connection."""
        import engine
        self.assertIn("err_cwf", engine.ASTF_MINOR_ERRS)
        p = {"cps": 1000, "success_pct": 99.9, "profile_name": "Web browsing"}
        r = {"attempted": 2000, "completed": 2000, "dropped": 0, "avg_cps": 1000,
             "errors": [{"side": "client", "name": engine.ASTF_ERR_NAMES["err_cwf"], "count": 600, "minor": True}]}
        self.assertEqual(summarize("astf", p, r)["status"], "pass")
        r["errors"].append({"side": "server", "name": engine.ASTF_ERR_NAMES["err_no_template"], "count": 3})
        self.assertEqual(summarize("astf", p, r)["status"], "fail")


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.engine = s["H"].engine
        cls.c = Client(s["url"])
        cls.c.login()

    def tearDown(self):
        harness.FAKE_APP_FAIL.clear()

    def run_astf(self, params):
        code, out = self.c.post("/api/run", {"kind": "astf", "params": dict({"duration": 10}, **params), "wait": True, "timeout": 30})
        self.assertEqual(code, 200, out)
        return out

    def test_a_mix_with_one_failing_application(self):
        harness.FAKE_APP_FAIL["dns"] = 5
        out = self.run_astf({"profile": "internet", "cps": 2000})
        self.assertEqual(out["status"], "fail")
        self.assertIn("DNS lookups", out["headline"])
        rec = self.engine.get_result(out["id"])
        apps = {a["app"]: a for a in rec["result"]["apps"]}
        self.assertEqual(set(apps), set(RT.apps_of(RT.MIXES["internet"]["caps"])))
        self.assertAlmostEqual(apps["dns"]["success_pct"], 95, places=0)
        self.assertEqual(rec["params"]["apps"]["dns"], round(RT.app_shares(RT.MIXES["internet"]["caps"])["dns"], 2))
        self.engine.delete_result(out["id"])

    def test_custom_mix_at_a_speed_in_gbps(self):
        out = self.run_astf({"profile": "custom", "apps": {"https": 60, "voice": 40}, "rate_unit": "gbps", "gbps": 2})
        self.assertEqual(out["status"], "pass", out)
        rec = self.engine.get_result(out["id"])
        p = rec["params"]
        self.assertEqual((p["rate_unit"], p["gbps"]), ("gbps", 2))
        self.assertIn("Custom mix", p["profile_name"])
        self.assertIn("2 Gbit/s", rec["title"])
        self.assertEqual(p["app_shares"], {"https": 60.0, "voice": 40.0})
        self.assertEqual([a["app"] for a in rec["result"]["apps"]], ["https", "voice"])
        code, bad = self.c.post("/api/start", {"kind": "astf", "params": {"profile": "custom", "apps": {"https": 10}}})
        self.assertEqual(code, 400)
        self.assertIn("add up to", bad["error"])
        self.engine.delete_result(out["id"])

    def test_old_settings_still_work(self):
        out = self.run_astf({"profile": "mix", "cps": 500})
        self.assertEqual(out["status"], "pass", out)
        self.assertIn("Enterprise mix", self.engine.get_result(out["id"])["title"])
        self.engine.delete_result(out["id"])


@unittest.skipUnless(harness.REAL_TREX, "needs the real TRex libraries (run on the tester)")
class RealProfiles(unittest.TestCase):
    """Real TRex only: every mix builds a valid TRex profile from the captures, one template group per application."""
    def test_every_mix_builds(self):
        e = harness.make_engine(os.path.join(harness.TMP, "astf-real"))
        every = {a: 100.0 / len(RT.APPS) for a in RT.APPS}
        for key in list(RT.MIXES) + ["custom"]:
            with self.subTest(mix=key):
                plan = e._plan("astf", {"profile": key, "apps": every if key == "custom" else None, "cps": 1000})
                profile, mult, caps = e._astf_profile(plan)
                js = profile.to_json()
                self.assertEqual(sorted(js["tg_names"]), sorted(plan["apps"]))
                self.assertAlmostEqual(mult * sum(c for _, c, _ in caps), 1000)


if __name__ == "__main__":
    unittest.main()
