"""CSV downloads: a result's key numbers, its graph data (one row per second), a long test's minutes,
and the list of all saved results. Plain comma-separated UTF-8 with a byte-order mark (Excel then reads
µ and → right), numbers with a decimal point."""
import csv
import io
import re
import time

KIND_NAME = {"stl": "Traffic blast", "sweep": "Packet size sweep", "burst": "Burst / buffer", "rfc2544": "RFC 2544",
             "qos": "Priority traffic (QoS)", "failover": "Failover", "y1564": "Service test (Y.1564)", "replay": "Capture replay",
             "mac": "MAC address table", "vlan": "VLAN separation", "gtpu": "GTP-U (mobile user plane)", "gtpmtu": "GTP-U MTU and fragmentation", "routing": "Routing (BGP / OSPF)", "rfc9411": "Security device benchmark (RFC 9411)", "nat64": "NAT64 / 464XLAT", "overlay": "Overlay tunnels", "emu": "Emulated clients", "astf": "Realistic traffic", "cpsmax": "Connections per second limit",
             "concmax": "Open connections limit", "soak": "Long test", "suite": "Test suite"}

# graph data columns: per-port keys (name + port number) and global keys -> (header, divisor)
PORT_KEYS = [("tx", "Port %d sent (Gbit/s)", 1e9), ("rx", "Port %d received (Gbit/s)", 1e9),
             ("txp", "Port %d sent (packets/s)", 1), ("rxp", "Port %d received (packets/s)", 1),
             ("opk", "Port %d packets sent (total)", 1), ("ipk", "Port %d packets received (total)", 1),
             ("fl", "Port %d packets lost (total)", 1),
             ("lat", "From port %d: delay, average (µs)", 1), ("lmax", "From port %d: delay, highest (µs)", 1),
             ("ldrop", "From port %d: timestamped packets lost (total)", 1)]
GLOBAL_KEYS = [("cps", "New connections per second", 1), ("flows", "Active flows", 1), ("est", "Open connections", 1),
               ("att", "Connections attempted (total)", 1), ("conn", "Connections completed (total)", 1),
               ("drops", "Connections dropped (total)", 1), ("cpu", "TRex CPU load (%)", 1),
               ("rxcpu", "TRex receive CPU load (%)", 1), ("txe", "TRex planned send rate (packets/s)", 1),
               ("txa", "TRex actual send rate (packets/s)", 1)]
_PORT = {k: (h, d) for k, h, d in PORT_KEYS}
_PORT_ORDER = {k: i for i, (k, _, _) in enumerate(PORT_KEYS)}
_GLOBAL = {k: (h, d) for k, h, d in GLOBAL_KEYS}
_GLOBAL_ORDER = {k: i for i, (k, _, _) in enumerate(GLOBAL_KEYS)}
_KEY_RE = re.compile(r"^([a-z]+)(\d+)$")


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float):
        return "%d" % v if v.is_integer() and abs(v) < 1e15 else format(v, ".10g")
    s = str(v)
    if s[:1] in ("=", "+", "-", "@", "\t", "\r"):       # never let a spreadsheet run a typed name as a formula
        s = "'" + s
    return s


def to_csv(rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    for r in rows:
        w.writerow([_cell(v) for v in r])
    return "﻿" + out.getvalue()


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""


def filename(rec, what):
    """e.g. trex-FW-01-rfc2544-20261211-1402-graph.csv"""
    dev = re.sub(r"[^A-Za-z0-9_.-]+", "_", (rec.get("device") or "").strip())[:40].strip("_")
    return "trex-%s%s-%s-%s.csv" % (dev + "-" if dev else "", rec.get("kind") or "test",
                                   time.strftime("%Y%m%d-%H%M", time.localtime(rec.get("started") or 0)), what)


# ----------------------------------------------------------------------------- one result
def numbers_csv(rec):
    """The key numbers of one result, one per row, with the result's identity on every row (files can be joined)."""
    s = rec.get("summary") or {}
    head = ["Result", "Started", "Device", "Version", "Test", "Settings", "Verdict", "Key number", "Value", "Unit", "Better is"]
    ident = [rec.get("id"), _when(rec.get("started")), rec.get("device") or "", rec.get("version") or "",
             KIND_NAME.get(rec.get("kind"), rec.get("kind")), rec.get("title") or "", s.get("status") or ""]
    rows = [head]
    for m in s.get("metrics") or []:
        label, val, unit, better = (list(m) + [None] * 4)[:4]
        rows.append(ident + [label, val, unit or "", better or ""])
    return to_csv(rows)


def _key_sort(k):
    if k == "t":
        return (0, 0, 0, k)
    m = _KEY_RE.match(k)
    if m and m.group(1) in _PORT:
        return (1, int(m.group(2)), _PORT_ORDER[m.group(1)], k)
    if k in _GLOBAL:
        return (2, 0, _GLOBAL_ORDER[k], k)
    return (3, 0, 0, k)


def _header(k):
    if k == "t":
        return "Time (s)", 1
    m = _KEY_RE.match(k)
    if m and m.group(1) in _PORT:
        h, d = _PORT[m.group(1)]
        return h % int(m.group(2)), d
    return _GLOBAL.get(k, (k, 1))


def graph_csv(rec):
    """Every live sample of the test (about one per second, at most 600 per test or suite step)."""
    if rec.get("kind") == "suite":
        parts = [(i + 1, st.get("name") or "", st.get("samples") or []) for i, st in enumerate((rec.get("result") or {}).get("steps") or [])]
    else:
        parts = [(None, None, rec.get("samples") or [])]
    keys = set()
    for _, _, sm in parts:
        for s in sm:
            keys.update(k for k, v in s.items() if isinstance(v, (int, float)) and not isinstance(v, bool))
    keys = sorted(keys, key=_key_sort)
    heads = [_header(k) for k in keys]
    suite = rec.get("kind") == "suite"
    rows = [(["Step", "Step name"] if suite else []) + [h for h, _ in heads]]
    for n, name, sm in parts:
        for s in sm:
            row = [n, name] if suite else []
            for k, (_, d) in zip(keys, heads):
                v = s.get(k)
                row.append(None if v is None else (round(v / d, 6) if d != 1 else v))
            rows.append(row)
    return to_csv(rows)


def minutes_csv(rec):
    """A long test's minute-by-minute record."""
    soak = rec.get("soak") or {}
    ms = soak.get("minutes") or []
    conn = any("att" in m for m in ms)
    base = rec.get("started") or 0
    if conn:
        head = ["Minute", "From", "To", "Throughput sent (Gbit/s)", "Connections attempted", "Connections completed",
                "Succeeded (%)", "Connections dropped", "New connections per second", "Active flows", "Problem", "Partial minute"]
    else:
        head = ["Minute", "From", "To", "Sent (Gbit/s)", "Received (Gbit/s)", "Sent (packets/s)", "Received (packets/s)",
                "Packets sent", "Packets lost", "Loss (%)", "Timestamped packets lost", "Delay, average (µs)",
                "Delay, highest (µs)", "Problem", "Partial minute"]
    rows = [head]
    for i, m in enumerate(ms):
        lead = [i + 1, _when(base + (m.get("t") or 0)), _when(base + (m.get("end") or 0))]
        bad = " + ".join(m.get("bad") or []) or ""
        if conn:
            rows.append(lead + [round((m.get("tx") or 0) / 1e9, 6), m.get("att"), m.get("conn"), m.get("ok_pct"), m.get("drops"),
                                m.get("cps"), m.get("flows"), bad, bool(m.get("partial"))])
        else:
            rows.append(lead + [round((m.get("tx") or 0) / 1e9, 6), round((m.get("rx") or 0) / 1e9, 6), m.get("txp"), m.get("rxp"),
                                m.get("sent"), m.get("lost"), m.get("loss_pct"), m.get("ldrop"), m.get("lat"), m.get("lat_max"),
                                bad, bool(m.get("partial"))])
    return to_csv(rows)


PARTS = {"numbers": numbers_csv, "graph": graph_csv, "minutes": minutes_csv}


# ----------------------------------------------------------------------------- the results list
def list_csv(entries):
    """All saved results (newest first), one row each; every key number gets its own column."""
    cols, seen = [], set()
    for e in entries:
        for m in e.get("metrics") or []:
            key = (m[0], m[2] or "")
            if key not in seen:
                seen.add(key)
                cols.append(key)
    head = ["Result", "Started", "Ended", "Device", "Version", "Test", "Settings", "Port pairs", "Verdict", "Summary",
            "Worse than last time", "Better than last time", "Targets missed", "Notes"]
    rows = [head + ["%s (%s)" % (l, u) if u else l for l, u in cols]]
    for e in entries:
        vp = e.get("vs_prev") or {}
        tg = e.get("targets") or {}
        mv = {(m[0], m[2] or ""): m[1] for m in e.get("metrics") or []}
        rows.append([e.get("id"), _when(e.get("started")), _when(e.get("ended")), e.get("device") or "", e.get("version") or "",
                     KIND_NAME.get(e.get("kind"), e.get("kind")), e.get("title") or "",
                     " ".join(str(p) for p in (e.get("pairs") or [0])), e.get("status") or "", e.get("headline") or "",
                     vp.get("worse") if vp else None, vp.get("better") if vp else None,
                     tg.get("missed") if isinstance(tg, dict) else None, e.get("notes") or ""]
                    + [mv.get(c) for c in cols])
    return to_csv(rows)
