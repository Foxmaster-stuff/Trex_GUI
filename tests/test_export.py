"""CSV downloads: key numbers, graph data, a long test's minutes, the results list."""
import csv
import io
import time
import unittest
import urllib.request

import harness
from harness import Client
import export


def rows(text):
    assert text.startswith("﻿"), "Excel needs the byte-order mark to read µ and → right"
    return list(csv.reader(io.StringIO(text[1:])))


class Export(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.url, cls.engine = s["url"], s["H"].engine
        cls.c = Client(cls.url)
        cls.c.login()
        cls.c.post("/api/start", {"kind": "stl", "params": {"frame_size": 512, "rate_value": 10, "rate_unit": "percent", "duration": 10},
                                   "device": "=FW-CSV", "version": "1.2"})
        t = harness.wait_saved(cls.engine)
        cls.rid = t["id"]
        rec = cls.engine.results.get(cls.rid)        # the fake run has no live samples: give it some
        rec["samples"] = [{"t": i, "tx0": 2.5e9, "rx1": 2.5e9, "txp0": 587000, "rxp1": 587000, "lat0": 12.5, "cpu": 3.1}
                          for i in range(5)]
        cls.engine.results.save(rec)
        time.sleep(0.01)

    def fetch(self, path):
        r = urllib.request.Request(self.url + path, headers={"Cookie": self.c.cookie})
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.headers, resp.read().decode("utf-8")

    def test_key_numbers(self):
        h, body = self.fetch("/api/results/%s/numbers.csv" % self.rid)
        self.assertIn("text/csv", h["Content-Type"])
        self.assertIn('filename="trex-FW-CSV-stl-', h["Content-Disposition"])
        r = rows(body)
        self.assertEqual(r[0][:3], ["Result", "Started", "Device"])
        self.assertEqual(r[1][2], "'=FW-CSV")                     # a typed name never becomes a formula
        labels = [x[7] for x in r[1:]]
        self.assertTrue(any("received" in l.lower() for l in labels), labels)

    def test_graph_data(self):
        r = rows(self.fetch("/api/results/%s/graph.csv" % self.rid)[1])
        self.assertEqual(r[0], ["Time (s)", "Port 0 sent (Gbit/s)", "Port 0 sent (packets/s)", "From port 0: delay, average (µs)",
                                "Port 1 received (Gbit/s)", "Port 1 received (packets/s)", "TRex CPU load (%)"])
        self.assertEqual(r[1], ["0", "2.5", "587000", "12.5", "2.5", "587000", "3.1"])
        self.assertEqual(len(r), 6)

    def test_results_list(self):
        r = rows(self.fetch("/api/results.csv")[1])
        self.assertEqual(r[0][0], "Result")
        mine = [x for x in r[1:] if x[0] == self.rid]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0][3:6], ["'=FW-CSV", "1.2", "Traffic blast"])
        heads = r[0]
        self.assertTrue(any(c.endswith("(Gbit/s)") for c in heads[14:]), heads)

    def test_unknown_part_and_result_and_login(self):
        self.assertEqual(self.c.get("/api/results/%s/other.csv" % self.rid, raw=True)[0], 404)
        self.assertEqual(self.c.get("/api/results/20990101-000000/graph.csv", raw=True)[0], 404)
        self.assertEqual(Client(self.url).get("/api/results.csv", raw=True)[0], 401)

    def test_minutes_and_suite(self):
        soak = {"id": "x", "kind": "soak", "started": 1000, "soak": {"minutes": [
            {"t": 0, "end": 60, "tx": 1e10, "rx": 1e10, "txp": 1, "rxp": 1, "sent": 100, "lost": 0, "loss_pct": 0.0, "ldrop": 0,
             "lat": 10.0, "lat_max": 30.0, "bad": []},
            {"t": 60, "end": 120, "tx": 1e10, "rx": 9e9, "txp": 1, "rxp": 1, "sent": 100, "lost": 10, "loss_pct": 10.0, "ldrop": 1,
             "lat": 10.0, "lat_max": 30.0, "bad": ["loss"], "partial": True}]}}
        r = rows(export.minutes_csv(soak))
        self.assertEqual(len(r), 3)
        self.assertEqual(r[2][0], "2")
        self.assertEqual(r[2][-2:], ["loss", "yes"])
        suite = {"kind": "suite", "result": {"steps": [{"name": "A", "samples": [{"t": 0, "tx0": 1e9}]},
                                                       {"name": "B", "samples": [{"t": 0, "cps": 5}]}]}}
        r = rows(export.graph_csv(suite))
        self.assertEqual(r[0], ["Step", "Step name", "Time (s)", "Port 0 sent (Gbit/s)", "New connections per second"])
        self.assertEqual(r[2], ["2", "B", "0", "", "5"])
