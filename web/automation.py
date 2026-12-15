"""
API tokens, scheduled tests and the test queue.

Tokens: random secrets shown once; only a SHA-256 hash is stored (<data>/tokens.json).
Schedules: <data>/schedules.json. A background thread starts due tests through Engine.start(); if another
test is running, a due test waits up to WAIT_MAX seconds and is then skipped (and the skip is recorded).
Times are the tester's local time.
Queue: <data>/queue.json. Tests waiting to run one after another; the scheduler's loop starts the next one
when the engine is idle (a due schedule goes first). When the queue runs empty, one message lists every
test of the batch (queued tests send no message of their own).
"""
import os
import json
import time
import hashlib
import secrets
import threading
import traceback
from datetime import datetime, timedelta

from results import change_text
from targets import check_text

WAIT_MAX = 3600
KEEP_RUNS = 20
KINDS = ("stl", "qos", "failover", "replay", "y1564", "sweep", "burst", "rfc2544", "mac", "vlan", "gtpu", "gtpmtu", "routing", "astf", "cpsmax", "concmax", "rfc9411", "nat64", "overlay", "emu", "soak", "suite")
QUEUE_MAX = 50
TICK = 2                                         # seconds between checks: the next queued test starts quickly


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ----------------------------------------------------------------------------- tokens
class TokenStore:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "tokens.json")
        self.lock = threading.Lock()
        self.tokens = _load(self.path, [])

    @staticmethod
    def _hash(tok):
        return hashlib.sha256(tok.encode()).hexdigest()

    def create(self, name, scope="full"):
        name = str(name or "").strip()[:60]
        if scope not in ("full", "read"):
            raise ValueError("A token is either full access or read-only")
        if not name:
            raise ValueError("Give the token a name, for example CI pipeline")
        if len(self.tokens) >= 50:
            raise ValueError("At most 50 tokens. Delete one you no longer use.")
        tok = "trex_" + secrets.token_urlsafe(30)
        e = {"id": secrets.token_hex(6), "name": name, "hash": self._hash(tok), "prefix": tok[:9],
             "created": time.time(), "last_used": None, "scope": scope}
        with self.lock:
            self.tokens.append(e)
            _save(self.path, self.tokens)
        return dict(self.public(e), token=tok)

    @staticmethod
    def public(e):
        return dict({k: e[k] for k in ("id", "name", "prefix", "created", "last_used")}, scope=e.get("scope") or "full")

    def list(self):
        return [self.public(e) for e in self.tokens]

    def delete(self, tid):
        with self.lock:
            self.tokens = [e for e in self.tokens if e["id"] != tid]
            _save(self.path, self.tokens)

    def check(self, tok):
        if not tok or not tok.startswith("trex_"):
            return None
        h = self._hash(tok)
        for e in self.tokens:
            if secrets.compare_digest(e["hash"], h):
                if not e["last_used"] or time.time() - e["last_used"] > 60:      # don't rewrite the file every call
                    e["last_used"] = time.time()
                    with self.lock:
                        _save(self.path, self.tokens)
                return e
        return None


# ----------------------------------------------------------------------------- schedules
def _hm(s):
    try:
        h, m = str(s).split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except Exception:
        pass
    raise ValueError("Time must look like 02:30")


def next_run(when, after):
    """Next time (epoch) after `after` that matches `when`; None if it will not run again."""
    kind = when.get("type")
    now = datetime.fromtimestamp(after)
    if kind == "once":
        at = float(when["at"])
        return at if at > after else None
    if kind == "interval":
        every = float(when["every_hours"]) * 3600
        start = float(when.get("start") or after)
        if start > after:
            return start
        n = int((after - start) // every) + 1
        return start + n * every
    h, m = _hm(when.get("time"))
    days = set(range(7)) if kind == "daily" else set(int(d) for d in when.get("days") or [])
    if not days:
        raise ValueError("Pick at least one day")
    for i in range(0, 8):
        d = (now + timedelta(days=i)).replace(hour=h, minute=m, second=0, microsecond=0)
        if d.weekday() in days and d.timestamp() > after:
            return d.timestamp()
    return None


def check_when(w):
    kind = (w or {}).get("type")
    if kind not in ("once", "daily", "weekly", "interval"):
        raise ValueError("Pick when the test runs")
    out = {"type": kind}
    if kind == "once":
        try:
            out["at"] = float(w["at"])
        except Exception:
            raise ValueError("Pick a date and time")
        if out["at"] < time.time() - 60:
            raise ValueError("That time has already passed")
    elif kind == "interval":
        try:
            out["every_hours"] = float(w["every_hours"])
        except Exception:
            raise ValueError("Every how many hours?")
        if not 0.25 <= out["every_hours"] <= 24 * 30:
            raise ValueError("Pick between 15 minutes (0.25 h) and 30 days")
        out["start"] = float(w.get("start") or time.time() + 60)
    else:
        _hm(w.get("time"))
        out["time"] = str(w["time"])
        if kind == "weekly":
            days = sorted(set(int(d) for d in w.get("days") or [] if 0 <= int(d) <= 6))
            if not days:
                raise ValueError("Pick at least one day")
            out["days"] = days
    return out


class Scheduler:
    def __init__(self, engine, data_dir, queue=None):
        self.engine = engine
        self.queue = queue
        self.path = os.path.join(data_dir, "schedules.json")
        self.lock = threading.RLock()
        self.items = _load(self.path, [])
        for s in self.items:                     # after a restart: missed runs are not caught up
            if s.get("enabled"):
                s["next"] = next_run(s["when"], time.time())
                s.pop("waiting_since", None)
        self._save()
        threading.Thread(target=self._loop, daemon=True).start()

    def _save(self):
        with self.lock:
            _save(self.path, self.items)

    def _get(self, sid):
        for s in self.items:
            if s["id"] == sid:
                return s
        raise ValueError("This schedule does not exist (any more)")

    # ------------------------------------------------------------------ API
    def list(self):
        idx = {e["id"]: e for e in self.engine.results.index}
        out = []
        for s in self.items:
            s = json.loads(json.dumps(s))
            for r in s.get("runs", []):
                e = idx.get(r.get("id"))
                if e:
                    r.update(status=e["status"], headline=e["headline"])
            out.append(s)
        return {"schedules": out, "now": time.time(), "tz": time.strftime("%Z"),
                "utc_offset_min": int(-time.timezone / 60 if not time.localtime().tm_isdst else -time.altzone / 60)}

    def save(self, body):
        kind = body.get("kind")
        if kind not in KINDS:
            raise ValueError("Unknown test type")
        params = body.get("params") or {}
        self.engine._plan(kind, dict(params))                          # refuse settings that would not run
        when = check_when(body.get("when"))
        alert = body.get("alert", "fail")
        if alert not in ("fail", "always", "never"):
            raise ValueError("Pick when to send alerts")
        name = str(body.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("Give the schedule a name")
        with self.lock:
            if body.get("id"):
                s = self._get(body["id"])
            else:
                if len(self.items) >= 100:
                    raise ValueError("At most 100 schedules")
                s = {"id": secrets.token_hex(5), "created": time.time(), "runs": [], "enabled": True}
                self.items.append(s)
            s.update(name=name, kind=kind, params=params, when=when, alert=alert,
                     device=str(body.get("device") or "")[:200], version=str(body.get("version") or "")[:100],
                     title=body.get("title") or "")
            if "enabled" in body:
                s["enabled"] = bool(body["enabled"])
            s["next"] = next_run(when, time.time()) if s["enabled"] else None
            if s["enabled"] and s["next"] is None:
                s["enabled"] = False
            s.pop("waiting_since", None)
            self._save()
            return s

    def set_enabled(self, sid, on):
        with self.lock:
            s = self._get(sid)
            s["enabled"] = bool(on)
            s["next"] = next_run(s["when"], time.time()) if on else None
            if on and s["next"] is None:
                s["enabled"] = False
                raise ValueError("This schedule will not run again (its time has passed). Edit it to pick a new time.")
            s.pop("waiting_since", None)
            self._save()
            return s

    def delete(self, sid):
        with self.lock:
            self.items = [s for s in self.items if s["id"] != sid]
            self._save()

    def run_now(self, sid):
        with self.lock:
            s = self._get(sid)
        return self._start(s, time.time(), manual=True)

    # ------------------------------------------------------------------ the loop
    def _start(self, s, due, manual=False):
        rid = self.engine.start(s["kind"], json.loads(json.dumps(s["params"])), s.get("device", ""), s.get("version", ""),
                                schedule={"id": s["id"], "name": s["name"], "alert": s.get("alert", "fail")})
        with self.lock:
            s.setdefault("runs", []).append({"due": due, "started": time.time(), "id": rid, "manual": manual})
            s["runs"] = s["runs"][-KEEP_RUNS:]
            self._save()
        return rid

    def _record_skip(self, s, due, why):
        s.setdefault("runs", []).append({"due": due, "started": None, "id": None, "skipped": why})
        s["runs"] = s["runs"][-KEEP_RUNS:]

    def _loop(self):
        while True:
            time.sleep(TICK)
            try:
                due = self._tick()
                if self.queue and not due:          # a due schedule goes before the queue
                    self.queue.tick()
            except Exception:
                traceback.print_exc()

    def _tick(self):
        """Start (or keep waiting with) due schedules. True if one is due."""
        now = time.time()
        with self.lock:
            due = [s for s in self.items if s.get("enabled") and s.get("next") and s["next"] <= now]
        for s in sorted(due, key=lambda x: x["next"]):
            if not self.engine.idle():
                with self.lock:
                    s.setdefault("waiting_since", s["next"])
                    if now - s["waiting_since"] > WAIT_MAX:
                        why = "another test was running" if self.engine.state in ("running", "stopping", "switching") \
                            else "the traffic engine was not ready (%s)" % self.engine.state
                        self._record_skip(s, s["next"], why)
                        self._advance(s, now)
                    self._save()
                continue
            planned = s["next"]
            try:
                self._start(s, planned)
            except ValueError as e:
                with self.lock:
                    self._record_skip(s, planned, str(e))
            with self.lock:
                self._advance(s, max(now, planned) + 1)
                self._save()
            break                                    # one test at a time; others start on later ticks
        return bool(due)

    def _advance(self, s, after):
        s.pop("waiting_since", None)
        s["next"] = next_run(s["when"], after)
        if s["next"] is None:
            s["enabled"] = False


class Queue:
    """Tests waiting to run one after another. `batch` collects what ran since the queue was last empty."""
    ALERTS = ("always", "fail", "never")

    def __init__(self, engine, data_dir):
        self.engine = engine
        self.path = os.path.join(data_dir, "queue.json")
        self.lock = threading.RLock()
        st = _load(self.path, {})
        self.items = st.get("items") or []
        self.paused = bool(st.get("paused"))
        self.alert = st.get("alert") if st.get("alert") in self.ALERTS else "always"
        self.batch = st.get("batch") or []
        self.last = st.get("last")                  # the previous finished batch, shown until dismissed
        self.current = None
        if st.get("current"):                       # the tester restarted during a queued test
            c = st["current"]
            self.batch.append(dict(c, status="error", headline="Did not finish: the tester restarted during this test",
                                   ended=time.time()))
        engine.on_finished = self._finished
        self._save()

    def _save(self):
        with self.lock:
            _save(self.path, {"items": self.items, "paused": self.paused, "alert": self.alert, "batch": self.batch,
                              "current": self.current, "last": self.last})

    def public(self):
        with self.lock:
            return json.loads(json.dumps({"items": self.items, "paused": self.paused, "alert": self.alert,
                                          "current": self.current, "batch": self.batch, "last": self.last}))

    # ------------------------------------------------------------------ changes from the page or the API
    def add(self, body):
        kind = body.get("kind")
        if kind not in KINDS:
            raise ValueError("Unknown test type")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        plan = self.engine._plan(kind, json.loads(json.dumps(params)))     # refuse settings that would not run
        from results import title_of
        with self.lock:
            if len(self.items) >= QUEUE_MAX:
                raise ValueError("At most %d tests can wait in the queue" % QUEUE_MAX)
            it = {"id": secrets.token_hex(5), "kind": kind, "params": params, "added": time.time(),
                  "device": str(body.get("device") or "")[:200], "version": str(body.get("version") or "")[:100],
                  "title": title_of(kind, plan["summary"]), "duration": plan.get("duration") or 0}
            self.items.append(it)
            self._save()
            return dict(it, position=len(self.items))

    def _index(self, qid):
        for i, it in enumerate(self.items):
            if it["id"] == qid:
                return i
        raise ValueError("This test is not waiting in the queue (any more)")

    def remove(self, qid):
        with self.lock:
            self.items.pop(self._index(qid))
            self._save()

    def move(self, qid, by):
        with self.lock:
            i = self._index(qid)
            j = max(0, min(len(self.items) - 1, i + (-1 if int(by) < 0 else 1)))
            self.items.insert(j, self.items.pop(i))
            self._save()

    def clear(self):
        with self.lock:
            self.items = []
            self._save()

    def settings(self, body):
        with self.lock:
            if "paused" in body:
                self.paused = bool(body["paused"])
            if "alert" in body:
                if body["alert"] not in self.ALERTS:
                    raise ValueError("Pick when to send a message")
                self.alert = body["alert"]
            self._save()
        return self.public()

    def dismiss(self):
        with self.lock:
            self.last = None
            self._save()

    # ------------------------------------------------------------------ running
    def tick(self):
        """Called every few seconds by the scheduler's loop."""
        it = None
        with self.lock:
            if self.current is None and self.items and not self.paused and self.engine.idle():
                it = self.items.pop(0)
                self.current = {k: it[k] for k in ("id", "kind", "title", "device", "version")}
                self.current["started"] = time.time()
                self._save()
            elif self.current is None and not self.items and self.batch:
                self._batch_done()
                return
        if not it:
            return
        try:
            rid = self.engine.start(it["kind"], json.loads(json.dumps(it["params"])), it["device"], it["version"],
                                    queue=it["id"])
            with self.lock:
                if self.current and self.current["id"] == it["id"]:
                    self.current["result"] = rid
                self._save()
        except ValueError as e:
            with self.lock:
                if self.engine.state in ("running", "stopping", "switching"):   # someone else started a test first
                    self.items.insert(0, it)
                else:
                    self.batch.append(dict(self.current, status="error", headline="Could not start: %s" % e,
                                           ended=time.time()))
                self.current = None
                self._save()

    def _finished(self, t):
        """Engine hook: a test ended (and was saved)."""
        if not t.get("queue"):
            return
        sm = t.get("summary") or {"status": "error" if t.get("error") else "info", "headline": t.get("error") or ""}
        worse = (t.get("regression") or {}).get("worse") or []
        with self.lock:
            entry = {"id": t["queue"], "kind": t["kind"], "title": t.get("title", ""), "device": t.get("device", ""),
                     "version": t.get("version", ""), "started": t.get("started"), "ended": time.time(),
                     "result": t["id"] if t.get("saved") else None, "status": sm["status"], "headline": sm.get("headline", ""),
                     "worse": [change_text(c) for c in worse],
                     "missed": [check_text(c) for c in t.get("targets_missed") or []]}
            self.batch.append(entry)
            if self.current and self.current["id"] == t["queue"]:
                self.current = None
            self._save()

    def _batch_done(self):
        with self.lock:
            batch, self.batch = self.batch, []
            self.last = {"ended": time.time(), "tests": batch}
            self._save()
        try:
            self._send(batch)
        except Exception:
            traceback.print_exc()

    def _send(self, batch):
        a = self.engine.alerter
        if self.alert == "never" or not a.active():
            return
        bad = [b for b in batch if b["status"] in ("fail", "error") or b.get("worse") or b.get("missed")]
        if self.alert == "fail" and not bad:
            return
        n = len(batch)
        count = lambda *st: len([b for b in batch if b["status"] in st])
        passed, failed, stopped = count("pass"), count("fail", "error"), count("stopped")
        parts = ["%d passed" % passed] + (["%d failed" % failed] if failed else []) + (["%d stopped" % stopped] if stopped else []) \
            + (["%d with remarks" % count("warn")] if count("warn") else [])
        worse = len([b for b in batch if b.get("worse") or b.get("missed")])
        if worse:
            parts.append("%d worse than last time or missing targets" % worse)
        status = "fail" if failed else "warn" if (bad or stopped or count("warn")) else "pass"
        word = {"pass": "Passed", "fail": "Failed", "error": "Could not finish", "warn": "Finished with remarks",
                "stopped": "Stopped", "info": "Finished"}
        lines = ["%d test%s ran from the queue: %s." % (n, "" if n == 1 else "s", ", ".join(parts)), ""]
        for i, b in enumerate(batch, 1):
            ran = (b["ended"] - b["started"]) if b.get("started") and b.get("ended") else 0
            lines.append("%d. %s: %s" % (i, word.get(b["status"], "Finished"), b["title"]))
            lines.append("   Device: %s%s%s" % (b["device"] or "(no name)", (", version %s" % b["version"]) if b["version"] else "",
                                               (", ran for %s" % self.engine._dur(ran)) if ran else ""))
            if b["headline"]:
                lines.append("   " + b["headline"])
            for w in b.get("worse") or []:
                lines.append("   Worse than last time: " + w)
            for m in b.get("missed") or []:
                lines.append("   Missed target: " + m)
            if b.get("result"):
                lines.append("   Report: " + a.link(b["result"]))
            lines.append("")
        a.send("Queue done: %s" % ", ".join(parts[:3]), "\n".join(lines).rstrip(), status)


# ----------------------------------------------------------------------------- templates
TEMPLATES_MAX = 200


class TemplateStore:
    """Named test setups: kind + params (checked like a start) and, for the page, a snapshot of the form to fill it in again."""

    def __init__(self, engine, data_dir):
        self.engine = engine
        self.file = os.path.join(data_dir, "templates.json")
        self.lock = threading.RLock()
        self.items = _load(self.file, [])

    def _save(self):
        with self.lock:
            _save(self.file, self.items)

    def list(self):
        with self.lock:
            return sorted((dict(t) for t in self.items), key=lambda t: t["name"].lower())

    def get(self, key):
        """By id, or by name (case ignored), so scripts can say {"template": "Nightly firewall check"}."""
        with self.lock:
            for t in self.items:
                if t["id"] == key:
                    return dict(t)
            k = " ".join(str(key or "").lower().split())
            for t in self.items:
                if " ".join(t["name"].lower().split()) == k:
                    return dict(t)
        raise ValueError("There is no template called %s" % key)

    def save(self, body):
        kind = body.get("kind")
        if kind not in KINDS:
            raise ValueError("Unknown test type")
        params = body.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        plan = self.engine._plan(kind, json.loads(json.dumps(params)))     # refuse settings that would not run
        name = " ".join(str(body.get("name") or "").split())[:80]
        if not name:
            raise ValueError("Give the template a name")
        form = body.get("form")
        if form is not None and (not isinstance(form, dict) or len(json.dumps(form)) > 200000):
            raise ValueError("The form snapshot is not valid")
        from results import title_of
        with self.lock:
            same = [t for t in self.items if " ".join(t["name"].lower().split()) == name.lower() and t["id"] != body.get("id")]
            if body.get("id"):
                t = next((x for x in self.items if x["id"] == body["id"]), None)
                if not t:
                    raise ValueError("This template no longer exists")
                if same:
                    raise ValueError("Another template is already called %s" % name)
            elif same:
                if not body.get("replace"):
                    raise ValueError("A template called %s already exists" % name)
                t = same[0]
            else:
                if len(self.items) >= TEMPLATES_MAX:
                    raise ValueError("At most %d templates" % TEMPLATES_MAX)
                t = {"id": secrets.token_hex(5), "created": time.time(), "used": None, "runs": 0}
                self.items.append(t)
            t.update(name=name, kind=kind, params=params, form=form, updated=time.time(),
                     device=str(body.get("device") or "").strip()[:200],
                     note=str(body.get("note") or "")[:500], title=title_of(kind, plan["summary"]),
                     duration=plan.get("duration") or 0)
            self._save()
            return dict(t)

    def rename(self, tid, name, note=None):
        name = " ".join(str(name or "").split())[:80]
        if not name:
            raise ValueError("Give the template a name")
        with self.lock:
            t = next((x for x in self.items if x["id"] == tid), None)
            if not t:
                raise ValueError("This template no longer exists")
            if any(x is not t and x["name"].lower() == name.lower() for x in self.items):
                raise ValueError("Another template is already called %s" % name)
            t["name"] = name
            if note is not None:
                t["note"] = str(note)[:500]
            self._save()
            return dict(t)

    def delete(self, tid):
        with self.lock:
            n = len(self.items)
            self.items = [x for x in self.items if x["id"] != tid]
            if len(self.items) == n:
                raise ValueError("This template no longer exists")
            self._save()

    def request(self, key, device=None, version=None):
        """What to start for template key: (kind, params, device, version). The template's device is used
        unless another one is given; a template without a device takes the one given (the page's)."""
        t = self.get(key)
        with self.lock:
            for x in self.items:
                if x["id"] == t["id"]:
                    x["used"], x["runs"] = time.time(), x.get("runs", 0) + 1
            self._save()
        dev = t.get("device") or (device or "")
        ver = (version or "") if same_dev(dev, device) else ""          # the page's version only belongs to the page's device
        return t["kind"], json.loads(json.dumps(t["params"])), dev, ver


def same_dev(a, b):
    return " ".join(str(a or "").lower().split()) == " ".join(str(b or "").lower().split())
