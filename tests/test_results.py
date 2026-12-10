"""Verdicts, titles, comparisons and the tester check: the logic every saved result goes through."""
import unittest

import harness  # noqa: F401  (sets up paths)
import health
import results as R


def stl(lost=0, sent=10 ** 6, tester=None):
    r = {"directions": [{"from": 0, "to": 1, "sent": sent, "received": sent - lost, "lost": lost,
                         "loss_pct": 100.0 * lost / sent if sent else 0, "avg_rx_bps": 5e9, "avg_rx_pps": 1e6,
                         "latency": {"min": 4, "avg": 8, "max": 50, "jitter": 1, "p99": 15, "p999": 30}}]}
    if tester:
        r["tester"] = tester
    return r


class Summaries(unittest.TestCase):
    def test_blast(self):
        self.assertEqual(R.summarize("stl", {}, stl())["status"], "pass")
        self.assertEqual(R.summarize("stl", {}, stl(lost=5000))["status"], "fail")
        self.assertEqual(R.summarize("stl", {}, stl(lost=1))["status"], "warn")           # almost no loss
        self.assertEqual(R.summarize("stl", {}, stl(sent=0))["status"], "fail")
        self.assertEqual(R.summarize("stl", {}, None, error="boom")["status"], "error")
        labels = [m[0] for m in R.summarize("stl", {}, stl())["metrics"]]
        for want in ("Throughput received", "Packets lost", "Average delay", "Delay for 99 % of packets"):
            self.assertIn(want, labels)

    def test_tester_limit_turns_into_a_warning_with_the_reason(self):
        smp = [{"cpu": 99.5, "rxcpu": 10, "txe": 3.7e7, "txa": 2.9e7}] * 10
        th = health.assess({}, {}, smp, [0], [1], 0)
        sm = R.summarize("stl", {}, stl(lost=5000, tester=th))
        self.assertEqual(sm["status"], "warn")
        self.assertTrue(sm["headline"].startswith("Tester limit: TRex sent only 78.4 %"), sm["headline"])

    def test_failover(self):
        p = {"pps": 100000, "max_outage_ms": 500, "frame_size": 512, "direction": "ab", "pairs": [0]}
        d = lambda ms, rec=True, warm=0: {"pps": 1e5, "windows": [], "directions": [
            {"from": 0, "to": 1, "sent": 10 ** 7, "received": 10 ** 7 - int(ms * 100), "lost": int(ms * 100), "outage_ms": ms,
             "warm_lost": warm, "recovered": rec}]}
        self.assertEqual(R.summarize("failover", p, d(120))["status"], "pass")
        self.assertEqual(R.summarize("failover", p, d(900))["status"], "fail")
        self.assertEqual(R.summarize("failover", p, d(100, rec=False))["status"], "fail")
        self.assertIn("hitless", R.summarize("failover", p, d(0))["headline"])
        self.assertEqual(R.summarize("failover", p, d(100, warm=5))["status"], "warn")
        self.assertEqual(R.summarize("failover", dict(p, max_outage_ms=None), d(120))["status"], "info")

    def test_qos(self):
        lat = {"avg": 10, "p99": 20, "max": 30}
        cls = lambda prio_loss, normal_loss: [
            {"name": "Voice", "dscp": 46, "priority": True, "per_dir": [{"loss_pct": prio_loss, "latency": lat}]},
            {"name": "Normal", "dscp": 0, "priority": False, "per_dir": [{"loss_pct": normal_loss, "latency": lat}]}]
        base = stl()
        self.assertEqual(R.summarize("qos", {"max_loss_pct": 0}, dict(base, classes=cls(0, 5)))["status"], "pass")
        self.assertEqual(R.summarize("qos", {"max_loss_pct": 0}, dict(base, classes=cls(1, 5)))["status"], "fail")
        self.assertEqual(R.summarize("qos", {"max_loss_pct": 0}, dict(base, classes=cls(0, 0)))["status"], "warn")   # not congested
        self.assertEqual(R.summarize("qos", {"max_loss_pct": 0, "max_delay_us": 5}, dict(base, classes=cls(0, 5)))["status"], "fail")

    def test_rfc2544(self):
        row = lambda s, rate, st="pass": {"size": s, "status": st, "best": {"rate": rate, "gbps": 1e10, "mpps": 1}, "trials": []}
        p = {"sizes": [64, 1518], "precision": 1}
        r = {"throughput": [row(64, 100), row(1518, 100)], "latency": [], "frameloss": [], "b2b": []}
        self.assertEqual(R.summarize("rfc2544", p, r)["status"], "pass")
        r["throughput"][0] = row(64, 60)
        self.assertEqual(R.summarize("rfc2544", p, r)["status"], "info")
        r["throughput"][0] = dict(row(64, 0, "blocked"), best=None)
        self.assertEqual(R.summarize("rfc2544", p, r)["status"], "fail")
        r["throughput"][0] = dict(row(64, 60), tester_limited=True)
        sm = R.summarize("rfc2544", p, r)
        self.assertEqual(sm["status"], "warn")
        self.assertIn("at 64 B the tester itself could not keep up", sm["headline"])


class Titles(unittest.TestCase):
    def test_packet_options_are_part_of_the_title(self):
        p = {"frame_size": 78, "rate_value": 10, "rate_unit": "percent", "direction": "ab", "pairs": [0]}
        plain = R.title_of("stl", p)
        v6 = R.title_of("stl", dict(p, ip_version=6, dscp=46, vlans={"0": [100]}))
        self.assertTrue(v6.startswith(plain))
        self.assertTrue(v6.endswith(", IPv6, DSCP 46, VLAN 100"), v6)

    def test_every_kind_has_a_title(self):
        self.assertTrue(R.title_of("failover", {"frame_size": 512, "pps": 1e5, "direction": "both", "pairs": [0]}).startswith("Failover"))
        self.assertTrue(R.title_of("rfc2544", {"sizes": [64, 1518], "direction": "both", "pairs": [0]}).startswith("RFC 2544: 64–1518 B"))
        self.assertTrue(R.title_of("qos", {"classes": [{"name": "Voice", "dscp": 46, "priority": True}], "direction": "ab",
                                           "pairs": [0]}).startswith("Priority (QoS): Voice (DSCP 46)"))


class Comparisons(unittest.TestCase):
    def verdict(self, label, old, new, unit, better):
        ch = R.compare_metrics([[label, old, unit, better]], [[label, new, unit, better]])
        return ch[0]["verdict"] if ch else None

    def test_rules(self):
        self.assertEqual(self.verdict("Throughput received", 10, 8.5, "Gbit/s", "higher"), "worse")
        self.assertEqual(self.verdict("Throughput received", 10, 9.5, "Gbit/s", "higher"), "same")
        self.assertEqual(self.verdict("Packets lost", 0, 0.001, "%", "lower"), "worse")          # any new loss
        self.assertEqual(self.verdict("Average delay", 10, 11, "µs", "lower"), "same")          # under 20 %
        self.assertEqual(self.verdict("Average delay", 10, 13, "µs", "lower"), "worse")
        self.assertEqual(self.verdict("Highest delay", 10, 500, "µs", "lower"), "same")         # never decides
        self.assertEqual(self.verdict("Delay for 99.9 % of packets", 10, 500, "µs", "lower"), "same")

    def test_failover_packet_counts_do_not_flag_every_rerun(self):
        # two failovers never lose exactly the same number of packets: only a clear change counts
        self.assertEqual(self.verdict("Packets lost", 30000, 30500, "packets", "lower"), "same")
        self.assertEqual(self.verdict("Packets lost", 30000, 45000, "packets", "lower"), "worse")
        sm = R.summarize("failover", {"pps": 1e5}, {"windows": [], "directions": [
            {"from": 0, "to": 1, "sent": 10, "received": 9, "lost": 1, "outage_ms": 0.01, "warm_lost": 0, "recovered": True}]})
        self.assertIn(["Packets lost", 1, "packets", "lower"], sm["metrics"])


class Health(unittest.TestCase):
    def test_a_normal_run_has_no_notes(self):
        th = health.assess({}, {}, [{"cpu": 40, "rxcpu": 5, "txe": 1e6, "txa": 1e6}] * 10, [0], [1], 0)
        self.assertEqual(th["notes"], [])
        self.assertFalse(th["limited"])

    def test_ramp_seconds_are_ignored(self):
        smp = [{"cpu": 40, "txe": 1e6, "txa": 1e5}] + [{"cpu": 40, "txe": 1e6, "txa": 1e6}] * 8 + [{"cpu": 40, "txe": 1e6, "txa": 2e5}]
        self.assertFalse(health.assess({}, {}, smp, [0], [1])["limited"])

    def test_card_drops_and_crc_errors(self):
        b = {1: {"rx_out_of_buffer": 10, "rx_phy_crc_errors": 0}}
        a = {1: {"rx_out_of_buffer": 5010, "rx_phy_crc_errors": 3}}
        th = health.assess(b, a, [], [0], [1], lost=6000)
        self.assertTrue(th["limited"])
        self.assertEqual(th["tester_drops"], {"1": 5000})
        self.assertEqual(th["damaged"], {"1": 3})
        small = health.assess(b, {1: {"rx_out_of_buffer": 20}}, [], [0], [1], lost=6000)   # 10 of 6000: only a warning
        self.assertFalse(small["limited"])
        self.assertTrue(small["notes"])

    def test_merge(self):
        a = health.assess({}, {}, [{"cpu": 99, "txe": 1e6, "txa": 5e5}] * 5, [0], [1])
        m = health.merge([None, a, health.assess({}, {}, [], [0], [1])])
        self.assertTrue(m["limited"])
        self.assertIsNone(health.merge([None]))


class Percentiles(unittest.TestCase):
    def test_histogram(self):
        pc = R.percentiles({"10": 990, "100": 10}, 5, 120)
        self.assertLessEqual(pc["50"], 20)
        self.assertGreaterEqual(pc["99.9"], 90)


if __name__ == "__main__":
    unittest.main()
