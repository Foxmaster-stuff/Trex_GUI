"""Saved results, targets, backup / restore and API tokens, each in its own temporary folder."""
import os
import tempfile
import unittest

import harness
import automation
import backup
import results
import targets


def rec(rid, device="FW-01", version="1.0", gbps=10.0, kind="stl", title="Traffic blast: 64 B"):
    return {"id": rid, "kind": kind, "title": title, "device": device, "version": version, "started": 1.7e9 + int(rid[-2:]),
            "params": {"pairs": [0]}, "result": {}, "notes": "",
            "summary": {"status": "pass", "headline": "ok", "metrics": [["Throughput received", gbps, "Gbit/s", "higher"]]}}


class Store(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=harness.TMP)
        self.s = results.ResultStore(self.dir)

    def test_save_list_previous_delete(self):
        self.s.save(rec("20260101-000001", gbps=10))
        self.s.save(rec("20260101-000002", gbps=8))
        self.assertEqual(len(self.s.list()), 2)
        prev = self.s.previous(self.s.get("20260101-000002"))
        self.assertEqual(prev["id"], "20260101-000001")
        self.assertTrue(prev["worse"])                    # 8 vs 10 Gbit/s
        self.s.delete("20260101-000001")
        self.assertEqual([e["id"] for e in self.s.list()], ["20260101-000002"])

    def test_trim_keeps_the_newest(self):
        self.s.max_results = 3
        for i in range(1, 6):
            self.s.save(rec("20260101-0000%02d" % i))
        self.s.trim()
        self.assertEqual(sorted(e["id"] for e in self.s.list()), ["20260101-000003", "20260101-000004", "20260101-000005"])


class Targets(unittest.TestCase):
    def test_targets_and_versions(self):
        d = tempfile.mkdtemp(dir=harness.TMP)
        ts = targets.TargetStore(d)
        ts.save({"device": "FW-01", "label": "Throughput received", "op": "min", "value": 9})
        r = rec("20260101-000001", gbps=8)
        self.assertFalse(ts.check(dict(r, metrics=r["summary"]["metrics"]))[0]["ok"])
        # a target for this exact test wins over the device-wide one
        ts.save({"device": "FW-01", "label": "Throughput received", "op": "min", "value": 5, "this_test": True,
                 "kind": "stl", "title": r["title"]})
        self.assertTrue(ts.check(dict(r, metrics=r["summary"]["metrics"]))[0]["ok"])
        for bad, words in (({"device": "", "label": "x", "op": "min", "value": 1}, "name"),
                           ({"device": "a", "label": "x", "op": "eq", "value": 1}, "at least"),
                           ({"device": "a", "label": "x", "op": "min", "value": "x"}, "number")):
            with self.assertRaises(ValueError) as cm:
                ts.save(bad)
            self.assertIn(words, str(cm.exception))

        s = results.ResultStore(d)
        s.save(rec("20260101-000001", version="1.0", gbps=10))
        s.save(rec("20260101-000002", version="2.0", gbps=8))
        dv = targets.devices_and_versions(s.index)
        self.assertEqual(dv[0]["device"], "FW-01")
        cmp = targets.compare_versions(s.index, "FW-01", "1.0", "2.0", ts)
        self.assertTrue(cmp)


class Backup(unittest.TestCase):
    def test_round_trip(self):
        src = tempfile.mkdtemp(dir=harness.TMP)
        s = results.ResultStore(src)
        s.save(rec("20260101-000001"))
        targets.TargetStore(src).save({"device": "FW-01", "label": "Throughput received", "op": "min", "value": 9})
        path = backup.make_backup(src, s, app_version="test", host="here")
        dst = tempfile.mkdtemp(dir=harness.TMP)
        d = results.ResultStore(dst)
        info = backup.inspect(path, d)
        self.assertEqual((info["results"], info["results_new"]), (1, 1))
        self.assertIn("targets.json", [x["file"] for x in info["settings"]])
        out = backup.apply(path, dst, d, take_results=True, take_settings=["targets.json"])
        self.assertEqual(out["added"], 1)
        self.assertEqual(len(results.ResultStore(dst).list()), 1)          # index rebuilt from the files
        self.assertEqual(len(targets.TargetStore(dst).list()), 1)

    def test_foreign_files_are_refused(self):
        bad = os.path.join(harness.TMP, "not-a-backup.tar.gz")
        with open(bad, "wb") as f:
            f.write(b"hello")
        with self.assertRaises(ValueError):
            backup.inspect(bad, results.ResultStore(tempfile.mkdtemp(dir=harness.TMP)))


class Tokens(unittest.TestCase):
    def test_tokens(self):
        ts = automation.TokenStore(tempfile.mkdtemp(dir=harness.TMP))
        full = ts.create("CI", "full")["token"]
        read = ts.create("Wall screen", "read")["token"]
        self.assertEqual(ts.check(full)["scope"], "full")
        self.assertEqual(ts.check(read)["scope"], "read")
        self.assertFalse(ts.check("trex_wrong"))
        with self.assertRaises(ValueError):
            ts.create("x", "admin")
        self.assertNotIn("token", ts.list()[0])                       # only shown once, stored hashed

    def test_schedule_times(self):
        from datetime import datetime
        w = {"type": "daily", "time": "02:30"}
        automation.check_when(w)
        n = datetime.fromtimestamp(automation.next_run(w, datetime(2026, 12, 10, 3, 0).timestamp()))
        self.assertEqual((n.day, n.hour, n.minute), (11, 2, 30))
        once = {"type": "once", "at": datetime(2026, 12, 10, 1, 0).timestamp()}
        self.assertIsNone(automation.next_run(once, datetime(2026, 12, 10, 3, 0).timestamp()))


if __name__ == "__main__":
    unittest.main()
