"""Targets per device ("FW-01 must reach 10 Gbit/s") and comparison of two versions of a device."""
import json
import os
import secrets
import threading
import time

from results import compare_metrics, match_key


def _norm(s):
    return " ".join(str(s or "").lower().split())


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


class TargetStore:
    """targets.json: [{id, device, kind, title, label, op: min|max, value, unit, created}].
    kind/title empty = the target applies to every test of the device that has this number."""

    MAX = 2000

    def __init__(self, data_dir):
        self.file = os.path.join(data_dir, "targets.json")
        self.lock = threading.Lock()
        try:
            with open(self.file) as f:
                self.items = json.load(f)
        except Exception:
            self.items = []

    def _write(self):
        tmp = self.file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.items, f, indent=1)
        os.replace(tmp, self.file)

    def list(self, device=None):
        return [dict(t) for t in self.items if device is None or _norm(t["device"]) == _norm(device)]

    def save(self, body):
        device = str(body.get("device") or "").strip()[:200]
        label = str(body.get("label") or "").strip()[:200]
        if not device:
            raise ValueError("Give the device a name first: targets belong to a device")
        if not label:
            raise ValueError("Which number is the target for?")
        op = body.get("op")
        if op not in ("min", "max"):
            raise ValueError("A target is either 'at least' or 'at most'")
        try:
            value = float(body.get("value"))
        except Exception:
            raise ValueError("The target must be a number")
        if value != value or abs(value) > 1e15:
            raise ValueError("The target must be a number")
        scope_test = bool(body.get("this_test"))
        t = {"device": device, "label": label, "op": op, "value": value, "unit": str(body.get("unit") or "")[:20],
             "kind": str(body.get("kind") or "") if scope_test else "",
             "title": str(body.get("title") or "")[:300] if scope_test else ""}
        if scope_test and not (t["kind"] and t["title"]):
            raise ValueError("Which test is the target for?")
        with self.lock:
            same = [x for x in self.items if _norm(x["device"]) == _norm(device) and x["label"] == label
                    and x["kind"] == t["kind"] and x["title"] == t["title"]]
            if body.get("id"):
                same = [x for x in self.items if x["id"] == body["id"]] or same
            if same:                                  # one target per device + test + number: replace it
                same[0].update(t)
                t = same[0]
            else:
                if len(self.items) >= self.MAX:
                    raise ValueError("Too many targets")
                t.update(id=secrets.token_hex(5), created=time.time())
                self.items.append(t)
            self._write()
        return dict(t)

    def delete(self, tid):
        with self.lock:
            n = len(self.items)
            self.items = [x for x in self.items if x["id"] != tid]
            if len(self.items) == n:
                raise ValueError("This target does not exist (any more)")
            self._write()

    def check(self, e):
        """e: a result (index entry or record with device, kind, title, metrics). -> list of checks, or []."""
        dev = _norm(e.get("device"))
        if not dev or not self.items:
            return []
        metrics = e.get("metrics")
        if metrics is None:
            metrics = (e.get("summary") or {}).get("metrics") or []
        mv = {m[0]: m for m in metrics if _num(m[1])}
        found = {}
        for t in self.items:
            if _norm(t["device"]) != dev or t["label"] not in mv:
                continue
            if t["kind"] and (t["kind"] != e.get("kind") or t["title"] != e.get("title")):
                continue
            # a target for this exact test wins over one for every test of the device
            if t["label"] in found and not t["kind"]:
                continue
            found[t["label"]] = t
        out = []
        for label, t in found.items():
            v = mv[label][1]
            ok = v >= t["value"] if t["op"] == "min" else v <= t["value"]
            gap = 100.0 * (v - t["value"]) / abs(t["value"]) if t["value"] else None
            out.append({"id": t["id"], "label": label, "op": t["op"], "value": t["value"], "unit": mv[label][2],
                        "actual": v, "ok": ok, "gap_pct": gap, "this_test": bool(t["kind"])})
        return out


def summary_of(checks):
    if not checks:
        return None
    miss = [c for c in checks if not c["ok"]]
    return {"met": len(checks) - len(miss), "missed": len(miss)}


def check_text(c):
    u = (" " + c["unit"]) if c["unit"] not in ("", "%") else c["unit"]
    f = lambda v: format(int(v), ",") if float(v).is_integer() else ("%.4g" % v)
    return "%s: %s%s, target %s %s%s" % (c["label"], f(c["actual"]), u, "at least" if c["op"] == "min" else "at most",
                                         f(c["value"]), u)


# ----------------------------------------------------------------------------- versions of a device
def devices_and_versions(index):
    devs = {}
    for e in index:
        d = _norm(e.get("device"))
        if not d:
            continue
        x = devs.setdefault(d, {"device": e.get("device"), "versions": {}, "last": 0})
        v = (e.get("version") or "").strip()
        vv = x["versions"].setdefault(v, {"version": v, "count": 0, "last": 0})
        vv["count"] += 1
        vv["last"] = max(vv["last"], e.get("started") or 0)
        if (e.get("started") or 0) >= x["last"]:
            x["last"], x["device"] = e.get("started") or 0, e.get("device")
    out = []
    for x in sorted(devs.values(), key=lambda x: -x["last"]):
        x["versions"] = sorted(x["versions"].values(), key=lambda v: v["last"])
        out.append(x)
    return out


def compare_versions(index, device, va, vb, targets=None):
    """Every test both versions of the device ran: the latest run of each side, and what changed (B against A)."""
    dev = _norm(device)
    if not dev:
        raise ValueError("Pick a device")
    if (va or "") == (vb or ""):
        raise ValueError("Pick two different versions")
    sides = {"a": {}, "b": {}}
    for e in index:                                    # oldest first, so the last one wins
        if _norm(e.get("device")) != dev or e.get("status") == "error" or not e.get("metrics"):
            continue
        v = (e.get("version") or "").strip()
        side = "a" if v == (va or "").strip() else "b" if v == (vb or "").strip() else None
        if not side:
            continue
        k = match_key(e)
        runs = sides[side].setdefault(k, [])
        runs.append(e)

    def brief(runs):
        e = runs[-1]
        out = {"id": e["id"], "started": e.get("started"), "status": e.get("status"), "headline": e.get("headline"),
               "runs": len(runs), "statuses": [r.get("status") for r in runs]}
        if targets is not None:
            ch = targets.check(e)
            if ch:
                out["targets"] = ch
        return out

    rows, only_a, only_b = [], [], []
    for k in sorted(set(sides["a"]) | set(sides["b"]), key=lambda k: (k[1], k[2] or "")):
        a, b = sides["a"].get(k), sides["b"].get(k)
        if a and b:
            ch = compare_metrics(a[-1]["metrics"], b[-1]["metrics"])
            rows.append({"kind": k[1], "title": k[2], "a": brief(a), "b": brief(b), "changes": ch,
                         "worse": len([c for c in ch if c["verdict"] == "worse"]),
                         "better": len([c for c in ch if c["verdict"] == "better"])})
        elif a:
            only_a.append(dict(brief(a), kind=k[1], title=k[2]))
        else:
            only_b.append(dict(brief(b), kind=k[1], title=k[2]))
    name = device
    for e in reversed(index):
        if _norm(e.get("device")) == dev:
            name = e.get("device")
            break
    return {"device": name, "a": va or "", "b": vb or "", "rows": rows, "only_a": only_a, "only_b": only_b,
            "worse": len([r for r in rows if r["worse"]]), "better": len([r for r in rows if r["better"] and not r["worse"]]),
            "targets": targets.list(name) if targets is not None else []}
