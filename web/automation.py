"""
API tokens and scheduled tests.

Tokens: random secrets shown once; only a SHA-256 hash is stored (<data>/tokens.json).
Schedules: <data>/schedules.json. A background thread starts due tests through Engine.start(); if another
test is running, a due test waits up to WAIT_MAX seconds and is then skipped (and the skip is recorded).
Times are the tester's local time.
"""
import os
import json
import time
import hashlib
import secrets
import threading
import traceback
from datetime import datetime, timedelta

WAIT_MAX = 3600
KEEP_RUNS = 20
KINDS = ("stl", "sweep", "burst", "astf", "cpsmax", "concmax", "soak", "suite")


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
    def __init__(self, engine, data_dir):
        self.engine = engine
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
            time.sleep(15)
            try:
                self._tick()
            except Exception:
                traceback.print_exc()

    def _tick(self):
        now = time.time()
        with self.lock:
            due = [s for s in self.items if s.get("enabled") and s.get("next") and s["next"] <= now]
        for s in sorted(due, key=lambda x: x["next"]):
            busy = self.engine.state in ("running", "stopping", "switching") or self.engine.state != "ready"
            if busy:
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

    def _advance(self, s, after):
        s.pop("waiting_since", None)
        s["next"] = next_run(s["when"], after)
        if s["next"] is None:
            s["enabled"] = False
