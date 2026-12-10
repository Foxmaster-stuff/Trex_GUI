"""The test queue: order, pause, one message for the whole batch, restarts, and its API."""
import os
import tempfile
import time
import unittest

import harness
from harness import Client
import automation
import engine as E

STL = {"frame_size": 64, "rate_value": 10, "rate_unit": "percent", "duration": 10}


def run_until_empty(q, e, timeout=10):
    """Drive the queue like the scheduler's loop does, until everything ran and the batch was reported."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        q.tick()
        if not q.items and q.current is None and not q.batch and e.idle():
            return
        time.sleep(0.02)
    raise AssertionError("the queue did not finish: %r" % q.public())


class Queue(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=harness.TMP)
        self.e = harness.make_engine(os.path.join(self.dir, "data"))
        self.sent = []
        self.e.alerter.active = lambda: True
        self.e.alerter.cfg["end_min_minutes"] = 0          # a test that is not queued would send its own message
        self.e.alerter.send = lambda subject, text, status="info", rid=None, wait=False: self.sent.append((subject, text, status))
        self.q = automation.Queue(self.e, self.dir)

    def add(self, kind="stl", params=None, device="FW-01"):
        return self.q.add({"kind": kind, "params": dict(params or STL), "device": device, "version": "7.4"})

    def test_tests_run_in_order_and_one_message_lists_them_all(self):
        a = self.add()
        b = self.add("sweep", {"sizes": [64, 1518]})
        self.assertEqual((a["position"], b["position"]), (1, 2))
        self.assertIn("64", a["title"])
        run_until_empty(self.q, self.e)
        tests = self.q.last["tests"]
        self.assertEqual([t["id"] for t in tests], [a["id"], b["id"]])
        self.assertEqual([t["kind"] for t in tests], ["stl", "sweep"])
        for t in tests:
            self.assertTrue(t["result"])
            self.assertEqual(self.e.results.get(t["result"])["queue"], t["id"])   # the result knows it came from the queue
        self.assertEqual(len(self.sent), 1, "queued tests send no message of their own, the queue sends one")
        subject, text, _ = self.sent[0]
        self.assertTrue(subject.startswith("Queue done:"), subject)
        self.assertIn("2 tests ran from the queue", text)
        for t in tests:
            self.assertIn(t["title"], text)
            self.assertIn("/report?id=" + t["result"], text)

    def test_a_test_that_is_not_queued_still_sends_its_own_message(self):
        self.e.start("stl", dict(STL), "FW-01")
        harness.wait_saved(self.e)
        time.sleep(0.05)
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.sent[0][0].startswith("Queue"))

    def test_message_settings(self):
        self.q.settings({"alert": "never"})
        self.add()
        run_until_empty(self.q, self.e)
        self.assertEqual(self.sent, [])
        self.q.settings({"alert": "fail"})               # the fake results pass: nothing to report
        self.add()
        run_until_empty(self.q, self.e)
        self.assertEqual(self.sent, [])
        with self.assertRaises(ValueError):
            self.q.settings({"alert": "sometimes"})

    def test_nothing_starts_while_paused_or_busy(self):
        self.add()
        self.q.settings({"paused": True})
        self.q.tick()
        self.assertIsNone(self.q.current)
        self.assertEqual(len(self.q.items), 1)
        self.q.settings({"paused": False})
        self.e.state = "running"                          # someone else's test
        self.q.tick()
        self.assertIsNone(self.q.current)
        self.e.state = "ready"
        run_until_empty(self.q, self.e)
        self.assertEqual(len(self.q.last["tests"]), 1)

    def test_move_remove_clear(self):
        a, b, c = self.add(), self.add(device="A"), self.add(device="B")
        self.q.move(c["id"], -1)
        self.assertEqual([i["id"] for i in self.q.items], [a["id"], c["id"], b["id"]])
        self.q.move(a["id"], -1)                          # already first: stays
        self.q.move(b["id"], 1)                           # already last: stays
        self.assertEqual([i["id"] for i in self.q.items], [a["id"], c["id"], b["id"]])
        self.q.remove(c["id"])
        self.assertEqual([i["id"] for i in self.q.items], [a["id"], b["id"]])
        with self.assertRaises(ValueError):
            self.q.remove(c["id"])
        self.q.clear()
        self.assertEqual(self.q.items, [])

    def test_bad_tests_are_refused_when_added(self):
        with self.assertRaises(ValueError):
            self.q.add({"kind": "nonsense"})
        with self.assertRaises(ValueError):
            self.add(params={"frame_size": 64, "rate_value": 500, "rate_unit": "percent", "duration": 10})
        self.assertEqual(self.q.items, [])

    def test_a_test_that_cannot_start_is_listed_and_the_queue_goes_on(self):
        self.add()
        self.add(device="second")
        real = self.e.start
        calls = []

        def flaky(*a, **k):
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("Port 1 has no link")
            return real(*a, **k)
        self.e.start = flaky
        run_until_empty(self.q, self.e)
        first, second = self.q.last["tests"]
        self.assertEqual(first["status"], "error")
        self.assertIn("no link", first["headline"])
        self.assertNotEqual(second["status"], "error")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][2], "fail")
        self.assertIn("Could not start: Port 1 has no link", self.sent[0][1])

    def test_kept_over_a_restart(self):
        self.add()
        self.add(device="second")
        self.q.current = {"id": "x1", "kind": "stl", "title": "Traffic blast", "device": "FW-01", "version": "", "started": time.time()}
        self.q._save()
        q2 = automation.Queue(self.e, self.dir)
        self.assertEqual(len(q2.items), 2)
        self.assertIsNone(q2.current)
        self.assertEqual(q2.batch[0]["status"], "error")
        self.assertIn("restarted", q2.batch[0]["headline"])
        q2.paused = True
        q2.items = []
        q2.tick()                                         # the batch is reported without crashing
        self.assertIn("restarted", self.sent[-1][1])

    def test_the_queue_knows_every_test_type(self):
        self.assertEqual(set(automation.KINDS), set(E.KIND_MODE) | {"suite"})


class QueueApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.url, cls.H = s["url"], s["H"]
        cls.admin = Client(cls.url)
        assert cls.admin.login()[0] == 200

    def tearDown(self):
        self.admin.post("/api/queue/settings", {"paused": False})
        self.admin.post("/api/queue/clear")

    def test_add_list_and_status(self):
        self.admin.post("/api/queue/settings", {"paused": True})
        code, it = self.admin.post("/api/queue", {"kind": "stl", "params": STL, "device": "API-1"})
        self.assertEqual(code, 200, it)
        code, q = self.admin.get("/api/queue")
        self.assertEqual([i["id"] for i in q["items"]], [it["id"]])
        self.assertTrue(q["paused"])
        self.assertEqual(self.admin.get("/api/status")[1]["queue"]["items"][0]["device"], "API-1")
        self.assertEqual(self.admin.post("/api/queue", {"kind": "stl", "params": {"rate_value": -1}})[0], 400)
        self.assertEqual(self.admin.post("/api/queue/nope/delete")[0], 400)
        code, q = self.admin.post("/api/queue/%s/delete" % it["id"])
        self.assertEqual(q["items"], [])

    def test_the_loop_runs_queued_tests(self):
        code, it = self.admin.post("/api/queue", {"kind": "stl", "params": STL, "device": "API-2"})
        self.assertEqual(code, 200, it)
        t0 = time.time()
        while time.time() - t0 < 15:
            q = self.admin.get("/api/queue")[1]
            done = (q.get("last") or {}).get("tests") or []
            if any(t["id"] == it["id"] for t in done):
                break
            time.sleep(0.2)
        else:
            self.fail("the queued test did not run: %r" % q)

    def test_stop_can_pause_the_queue(self):
        self.assertEqual(self.admin.post("/api/stop", {"pause_queue": True})[0], 200)
        self.assertTrue(self.admin.get("/api/queue")[1]["paused"])

    def test_read_only_cannot_change_the_queue(self):
        code, tok = self.admin.post("/api/tokens", {"name": "queue read", "scope": "read"})
        r = Client(self.url, token=tok["token"])
        self.assertEqual(r.get("/api/queue")[0], 200)
        for path in ("/api/queue", "/api/queue/clear", "/api/queue/settings"):
            self.assertEqual(r.post(path, {"kind": "stl", "params": STL})[0], 403, path)


if __name__ == "__main__":
    unittest.main()
