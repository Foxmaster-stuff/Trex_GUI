"""
Saved test results: one JSON file per test in <data>/results, plus a small index for the list.

Also turns a finished test into a plain-language summary (status + headline) and a list of
key numbers ("metrics") that reports and comparisons use.
"""
import os
import re
import json
import time
import threading

MAX_RESULTS = 5000              # oldest results are removed beyond this (changeable under Backup)
MAX_POINTS = 600                # samples kept per test / suite step
ID_RE = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
SIZE_NAMES = {"imix": "IMIX", "mix": "custom mix"}


def downsample(samples, n=MAX_POINTS):
    if len(samples) <= n:
        return list(samples)
    step = len(samples) / float(n)
    return [samples[int(i * step)] for i in range(n)]


# ----------------------------------------------------------------------------- summaries
def _pk(n):
    return "%s packet%s" % (format(n, ","), "" if n == 1 else "s")


def _g(bps):
    return round(bps / 1e9, 3)


def _mp(pps):
    return round(pps / 1e6, 4)


# ----------------------------------------------------------------------------- delay percentiles
def _bucket_end(k):
    """TRex histogram buckets: 0-10 µs, then width 10^(digits-1): 10-20 ... 90-100, 100-200 ... (µs)."""
    return 10 if k == 0 else k + 10 ** (len(str(int(k))) - 1)


def percentiles(hist, lo=None, hi=None, ps=(50, 90, 99, 99.9)):
    """Estimate delay percentiles (µs) from a TRex histogram {bucket_start: count}, interpolating inside a
    bucket. The measured min/max narrow the first and last bucket."""
    items = sorted((int(k), int(v)) for k, v in (hist or {}).items() if int(v) > 0)
    total = sum(v for _, v in items)
    if not total:
        return {}
    out = {}
    for p in ps:
        need = total * p / 100.0
        acc = 0
        for i, (k, v) in enumerate(items):
            if acc + v >= need:
                a, b = k, _bucket_end(k)
                if i == 0 and lo:
                    a = max(a, min(lo, b))
                if i == len(items) - 1 and hi:
                    b = max(a, min(b, hi))
                out[str(p)] = round(a + (b - a) * (need - acc) / float(v), 1)
                break
            acc += v
    return out


# ----------------------------------------------------------------------------- compare with the previous test
def same_device(a, b):
    return " ".join(str(a or "").lower().split()) == " ".join(str(b or "").lower().split())


def match_key(e):
    """Results with the same key are the same test on the same device (only then a comparison is fair)."""
    dev = " ".join(str(e.get("device") or "").lower().split())
    if not dev:
        return None
    return (dev, e.get("kind"), e.get("title"), tuple(e.get("pairs") or [0]))


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def compare_metrics(old, new):
    """[[label, value, unit, better]] x2 -> list of changes with a verdict: worse | better | same."""
    om = {m[0]: m for m in old or [] if _num(m[1])}
    out = []
    for label, nv, unit, better in [m for m in new or [] if _num(m[1])]:
        if label not in om or better not in ("higher", "lower"):
            continue
        ov = om[label][1]
        diff = nv - ov
        pct = 100.0 * diff / abs(ov) if ov else None
        up_is_bad = better == "lower"
        if unit == "%" and up_is_bad:                   # loss: any new loss, or clearly more
            big = (ov == 0 and nv > 0) or (ov > 0 and (nv > ov * 1.5 or nv < ov / 1.5) and abs(diff) >= 1e-6)
            if ov > 0 and nv == 0:
                big = True
        elif unit in ("min", "") and up_is_bad:         # counts: problem minutes, link drops
            big = diff != 0
        elif unit == "µs":
            # Extreme delays depend on a handful of packets and jump between identical runs:
            # the highest delay and the 99.9 % value are shown but never decide.
            if label.startswith("Highest delay") or "99.9 %" in label:
                big = False
            elif "99 %" in label:
                big = ov > 0 and abs(diff) / ov >= 0.3 and abs(diff) >= 3
            else:                                        # average delay, jitter: 20 % and at least 2 µs
                big = ov > 0 and abs(diff) / ov >= 0.2 and abs(diff) >= 2
        else:                                            # throughput, rates, counts: 10 %
            big = ov > 0 and abs(diff) / ov >= 0.10
        if not big:
            verdict = "same"
        else:
            verdict = "worse" if (diff > 0) == up_is_bad else "better"
        out.append({"label": label, "old": ov, "new": nv, "unit": unit, "pct": pct, "verdict": verdict})
    return out


COMPARE_MAX = 20                # results in one comparison


def _per_size(rec):
    """Highest speed without loss per packet size, for sweeps and RFC 2544 reports: {size: Gbit/s}."""
    r = rec.get("result") or {}
    rows = r.get("rows") if rec.get("kind") == "sweep" else r.get("throughput") if rec.get("kind") in ("rfc2544", "gtpu") else None
    out = {}
    for row in rows or []:
        best = row.get("best") or {}
        if _num(row.get("size")) and _num(best.get("gbps")):
            out[int(row["size"])] = best["gbps"] / 1e9
    return out


def compare_many(recs):
    """Line up 2..COMPARE_MAX results, oldest first: every key number per run, each run judged against the first
    and the previous run with the same rules as "worse than last time", the best and worst run, and per-size speeds."""
    if not 2 <= len(recs) <= COMPARE_MAX:
        raise ValueError("Pick between 2 and %d results to compare" % COMPARE_MAX)
    recs = sorted(recs, key=lambda r: (r.get("started") or 0, r.get("id")))
    runs = [{"id": r.get("id"), "started": r.get("started"), "ended": r.get("ended"), "device": r.get("device") or "",
             "version": r.get("version") or "", "kind": r.get("kind"), "title": r.get("title") or "",
             "status": (r.get("summary") or {}).get("status"), "headline": (r.get("summary") or {}).get("headline") or ""}
            for r in recs]
    keys = {match_key(dict(r, pairs=(r.get("params") or {}).get("pairs", r.get("pairs")))) for r in recs}
    same = len(keys) == 1 and None not in keys
    labels, info = [], {}
    for r in recs:
        for m in (r.get("summary") or {}).get("metrics") or []:
            if _num(m[1]) and m[0] not in info:
                labels.append(m[0])
                info[m[0]] = (m[2], m[3])
    metrics = []
    for label in labels:
        unit, better = info[label]
        vals = []
        for r in recs:
            v = [m[1] for m in (r.get("summary") or {}).get("metrics") or [] if m[0] == label and _num(m[1])]
            vals.append(v[0] if v else None)
        first = next((i for i, v in enumerate(vals) if v is not None), None)
        vs_first, vs_prev, last = [], [], None
        for i, v in enumerate(vals):
            def judge(j):
                if v is None or j is None or j == i:
                    return None
                c = compare_metrics([[label, vals[j], unit, better]], [[label, v, unit, better]])
                return {"verdict": c[0]["verdict"], "pct": c[0]["pct"]} if c else None
            vs_first.append(judge(first))
            vs_prev.append(judge(last))
            if v is not None:
                last = i
        have = [(v, i) for i, v in enumerate(vals) if v is not None]
        best = worst = None
        if better in ("higher", "lower") and len(have) > 1 and len({v for v, _ in have}) > 1:
            hi, lo = max(have)[1], min(have)[1]
            best, worst = (hi, lo) if better == "higher" else (lo, hi)
        metrics.append({"label": label, "unit": unit, "better": better, "values": vals, "vs_first": vs_first,
                        "vs_prev": vs_prev, "best": best, "worst": worst})
    sizes = [_per_size(r) for r in recs]
    per_size = None
    if all(sizes):
        all_sizes = sorted(set().union(*sizes))
        per_size = {"sizes": all_sizes, "gbps": [[sz.get(k) for k in all_sizes] for sz in sizes]}
    last = [m["vs_first"][-1]["verdict"] for m in metrics if m["vs_first"][-1]]
    worse, better = last.count("worse"), last.count("better")
    if not metrics:
        headline = "These results have no key numbers to line up"
    elif not last:
        headline = "The newest run has no key numbers in common with the first"
    elif not worse and not better:
        headline = "The newest run is about the same as the first in every key number"
    else:
        bits = (["%d key number%s worse" % (worse, "s" if worse > 1 else "")] if worse else []) + \
               (["%d better" % better] if better else [])
        headline = "The newest run compared with the first: " + ", ".join(bits)
    return {"runs": runs, "same_test": same, "metrics": metrics, "per_size": per_size, "headline": headline,
            "status": "worse" if worse else "better" if better else "same"}


def change_text(c):
    unit = (" " + c["unit"]) if c["unit"] not in ("", "%") else c["unit"]
    pct = (" (%+.0f %%)" % c["pct"]) if c["pct"] is not None and c["unit"] != "%" else ""
    return "%s: %s%s → %s%s%s" % (c["label"], _short(c["old"]), unit, _short(c["new"]), unit, pct)


def _short(v):
    if isinstance(v, int) or float(v).is_integer():
        return format(int(v), ",")
    return ("%.6f" % v).rstrip("0").rstrip(".") if abs(v) < 0.01 else ("%.3f" % v).rstrip("0").rstrip(".")


def _dir_text(p):
    d = {"0to1": "ab", "1to0": "ba"}.get(p.get("direction"), p.get("direction"))
    pairs = p.get("pairs") or [0]
    if d == "both":
        return "both ways" + (" on %d port pairs" % len(pairs) if len(pairs) > 1 else "")
    return ", ".join("port %d → %d" % ((2 * k, 2 * k + 1) if d == "ab" else (2 * k + 1, 2 * k)) for k in pairs)


def _pkt_text(p):
    """', IPv6, DSCP 46, VLAN 100' — part of the title, so such tests are only compared with the same kind."""
    out = []
    if str(p.get("ip_version", 4)) == "6":
        out.append("IPv6")
    if p.get("dscp"):
        out.append("DSCP %s" % p["dscp"])
    tags = sorted({"/".join(str(v) for v in t) for t in (p.get("vlans") or {}).values()})
    if tags:
        out.append("VLAN " + ", ".join(tags))
    g = p.get("gtp")
    if isinstance(g, dict):                       # traffic blast / long test inside GTP-U
        n = int(g.get("tunnels", 1))
        out.append("%s GTP-U, %s tunnel%s" % ("to a UPF over" if g.get("setup") == "upf" else "inside",
                                              format(n, ","), "" if n == 1 else "s"))
    return (", " + ", ".join(out)) if out else ""


def _conn_gtp_text(p):
    """Realistic traffic / long test with connections inside GTP-U: ", inside GTP-U, 1,000 subscribers"."""
    g = p.get("gtp")
    if not isinstance(g, dict):
        return ""
    n = int(g.get("tunnels", 1))
    return ", %s GTP-U, %s subscriber%s" % ("to a UPF over" if g.get("setup") == "upf" else "inside", format(n, ","), "" if n == 1 else "s")


def title_of(kind, p, suite_name=None):
    return _title(kind, p, suite_name) + (_pkt_text(p) if kind in ("stl", "sweep", "burst", "qos", "soak", "failover", "rfc2544", "y1564", "mac", "vlan", "gtpu", "gtpmtu") else "")


def _title(kind, p, suite_name=None):
    if kind == "routing":
        proto = (p.get("protocol") or "bgp").upper()
        if str(p.get("ipver")) == "6":
            proto = "OSPFv3" if proto == "OSPF" else "BGP IPv6"
        if p.get("test") == "converge":
            return "%s convergence: %s routes, %s%s" % (proto, "{:,}".format(int(p.get("routes") or 0)),
                                                        ", ".join(p.get("events") or []), ", BFD" if p.get("bfd") else "")
        if p.get("test") == "flap":
            return "%s route flapping: %s routes every %s s next to %s stable ones" % (
                proto, "{:,}".format(int(p.get("flap_routes") or 0)), p.get("flap_period"), "{:,}".format(int(p.get("routes") or 0)))
        return "%s route scale: up to %s routes" % (proto, "{:,}".format(int(p.get("max_routes") or 0)))
    if kind == "gtpmtu":
        d = {"0to1": "ab", "1to0": "ba"}.get(p.get("direction"), p.get("direction"))
        way = {"ab": "uplink", "ba": "downlink"}.get(d, "uplink and downlink")
        where = "into a UPF" if p.get("setup") == "upf" else "through the device"
        return "GTP-U MTU %s: user packets %s–%s B, %s%s" % (where, p.get("min_size"), p.get("max_size"), way,
                                                           ", DF set" if p.get("df") else "")
    if kind == "gtpu":
        parts = []
        sz = p.get("sizes") or []
        if p.get("throughput", True) and sz:
            parts.append(("%d–%d B (%d sizes)" % (sz[0], sz[-1], len(sz))) if len(sz) > 1 else "%s B" % sz[0])
            parts.append("%s tunnel%s" % (format(int(p.get("tunnels", 1)), ","), "" if p.get("tunnels") == 1 else "s"))
        if p.get("scale"):
            parts.append("scale to %s tunnels" % format(int(p.get("scale_max", 0)), ","))
        where = "UPF" if p.get("setup") == "upf" else "through the device"
        d = {"0to1": "ab", "1to0": "ba"}.get(p.get("direction"), p.get("direction"))
        way = {"ab": "uplink", "ba": "downlink"}.get(d, "uplink and downlink")
        npairs = len(p.get("pairs") or [0])
        return "GTP-U %s: %s, %s%s" % (where, ", ".join(parts), way, " on %d port pairs" % npairs if npairs > 1 else "")
    if kind == "rfc2544":
        sz = p.get("sizes") or []
        return "RFC 2544: %s, %s" % (("%d–%d B (%d sizes)" % (sz[0], sz[-1], len(sz))) if len(sz) > 1 else "%s B" % (sz[0] if sz else "?"),
                                     _dir_text(p))
    if kind == "replay":
        tm = p.get("timing")
        if tm == "recorded":
            sp = "as recorded" if (p.get("speedup") or 1) == 1 else "%g× as fast as recorded" % p["speedup"]
        elif tm == "percent":
            sp = "at %g %% of the line" % (p.get("rate_value") or 0)
        else:
            sp = "at %s packets/s" % format(int(p.get("pps") or 0), ",")
        rep = ", %s times" % format(p["repeat"], ",") if (p.get("repeat") or 1) > 1 else ""
        return "Replay: %s, %s%s, %s" % (p.get("file_name", "?"), sp, rep, _dir_text(p))
    if kind == "failover":
        return "Failover: %d B at %s packets/s, %s" % (p.get("frame_size", 0), format(int(p.get("pps", 0)), ","), _dir_text(p))
    if kind == "vlan":
        def vl(xs):
            xs = list(xs or [])
            return ", ".join(str(v) for v in xs[:8]) + (" and %d more" % (len(xs) - 8) if len(xs) > 8 else "")
        parts = []
        if p.get("allowed"):
            parts.append("through: %s" % vl(p["allowed"]))
        if p.get("blocked"):
            parts.append("blocked: %s" % vl(p["blocked"]))
        if p.get("untagged") in ("pass", "block"):
            parts.append("untagged %s" % ("through" if p["untagged"] == "pass" else "blocked"))
        if p.get("hop"):
            parts.append("hopping from native VLAN %s" % p.get("native"))
        return "VLAN separation: %s, %s" % ("; ".join(parts), _dir_text(p))
    if kind == "mac":
        where = "learned on port %s" % p.get("learn_port", 0)
        if p.get("what") == "rate":
            return "MAC learning rate: %s addresses, %s–%s per second, %s" % (
                format(int(p.get("addrs", 0)), ","), format(int(p.get("min_rate", 0)), ","), format(int(p.get("max_rate", 0)), ","), where)
        return "MAC table size: up to %s addresses, %s" % (format(int(p.get("max_addrs", 0)), ","), where)
    if kind == "y1564":
        sv = p.get("services") or []
        return "Y.1564: %s, %s" % (", ".join("%s %g Mbit/s" % (x["name"], x["cir"]) for x in sv), _dir_text(p))
    if kind == "qos":
        cl = p.get("classes") or []
        return "Priority (QoS): %s, %s" % (" + ".join("%s (DSCP %s)" % (c["name"], c["dscp"]) for c in cl if c.get("priority")),
                                          _dir_text(p))
    if kind == "stl":
        fs = p.get("frame_size")
        size = SIZE_NAMES.get(fs, "%s B" % fs)
        unit = {"percent": " %", "gbps": " Gbit/s", "mpps": " Mpps"}.get(p.get("rate_unit"), "")
        return "Traffic blast: %s at %g%s, %s" % (size, p.get("rate_value", 0), unit, _dir_text(p))
    if kind == "sweep":
        sz = p.get("sizes") or []
        rng = ("%d–%d B" % (sz[0], sz[-1])) if len(sz) > 1 else ("%s B" % (sz[0] if sz else "?"))
        return "Packet size sweep: %s (%d sizes), %s" % (rng, len(sz), _dir_text(p))
    if kind == "astf":
        if p.get("rate_unit") == "gbps" and p.get("gbps"):
            return "Realistic traffic: %s, %g Gbit/s (%s new connections/s)%s" % (p.get("profile_name", p.get("profile")), p["gbps"],
                                                                                  format(int(p.get("cps", 0)), ","), _conn_gtp_text(p))
        return "Realistic traffic: %s, %s new connections/s%s" % (p.get("profile_name", p.get("profile")),
                                                                 format(int(p.get("cps", 0)), ","), _conn_gtp_text(p))
    if kind == "suite":
        return "Test suite: %s" % (suite_name or p.get("suite_name") or p.get("suite"))
    if kind == "burst":
        sz = p.get("sizes") or []
        return "Burst / buffer test: %s, %s" % (", ".join("%s B" % x for x in sz), _dir_text(p))
    if kind == "overlay":
        import overlay
        where = "on the path" if p.get("setup") != "endpoint" else "the device is the tunnel end"
        n = p.get("tunnels", 1)
        return "Overlay tunnels: %s, %s, %s tunnel%s" % (overlay.NAME.get(p.get("type"), p.get("type")), where, format(int(n), ","), "" if n == 1 else "s")
    if kind == "emu":
        t = p.get("test")
        if t == "dhcp":
            how = {"6": "DHCPv6", "slaac": "SLAAC", "dual": "dual stack"}.get(str(p.get("addr", "4")), "DHCP")
            v = int(p.get("vlans") or 0)
            return "Emulated clients: %s, %s clients%s" % (how, format(int(p.get("clients", 0)), ","),
                                                           " in %s VLANs" % format(v, ",") if v else "")
        if t == "neigh":
            return "Emulated clients: neighbour table (%s), up to %s hosts" % ("IPv6 ND" if p.get("ipver") == 6 else "ARP", format(int(p.get("hosts", 0)), ","))
        return "Emulated clients: multicast (%sv%s), %s groups" % ("MLD" if p.get("ipver") == 6 else "IGMP", p.get("version", ""), format(int(p.get("groups", 0)), ","))
    if kind == "nat64":
        names = {"check": "translation check", "throughput": "throughput", "sessions": "sessions", "timeout": "mapping timeout"}
        what = "stateful NAT64" if p.get("setup") != "stateless" else "stateless SIIT / CLAT"
        return "NAT64 / 464XLAT (%s, %s): %s" % (what, p.get("prefix", ""), ", ".join(names.get(x, x) for x in p.get("parts") or []))
    if kind == "rfc9411":
        names = {"mix": "application mix", "cps": "connections/s", "http": "HTTP throughput", "latency": "delay", "conc": "concurrent connections"}
        return "Security device benchmark (RFC 9411): %s" % ", ".join(names.get(x, x) for x in p.get("parts") or [])
    if kind == "cpsmax":
        return "Connection limit: most new connections per second (%s to %s)" % (
            format(int(p.get("start_cps", 0)), ","), format(int(p.get("max_cps", 0)), ","))
    if kind == "concmax":
        return "Connection limit: most open connections (up to %s)" % format(int(p.get("target", 0)), ",")
    if kind == "soak":
        h = p.get("hours", 0)
        dur = ("%g h" % h) if h >= 1 else ("%d min" % round(h * 60))
        if p.get("traffic") == "connections":
            return "Long test: %s, %s new connections/s%s" % (dur, format(int(p.get("cps", 0)), ","), _conn_gtp_text(p))
        unit = {"percent": " %", "gbps": " Gbit/s", "mpps": " Mpps"}.get(p.get("rate_unit"), "")
        size = SIZE_NAMES.get(p.get("frame_size"), "%s B" % p.get("frame_size"))
        return "Long test: %s, %s at %g%s, %s" % (dur, size, p.get("rate_value", 0), unit, _dir_text(p))
    return kind


def _hm(sec):
    sec = int(sec)
    return "%d h %02d min" % (sec // 3600, (sec % 3600) // 60) if sec >= 3600 else "%d min" % max(1, sec // 60)


def _ms(v):
    return "%.1f" % v if v < 100 else format(int(round(v)), ",")


def summarize(kind, p, r, error=None, stopped=False, crit=None):
    """
    -> {"status": pass|warn|fail|info|error|stopped, "headline": str, "metrics": [[label, value, unit, better]]}
    crit (suites): {"max_loss_pct", "expect_gbps", "expect_cps"}
    """
    crit = crit or {}
    if error:
        return {"status": "error", "headline": "Could not run: %s" % error, "metrics": []}
    if not r:
        return {"status": "stopped" if stopped else "error", "headline": "No result", "metrics": []}
    m = []
    if kind == "stl":
        ds = r.get("directions", [])
        sent = sum(d["sent"] for d in ds)
        got = sum(d["received"] for d in ds)
        lost = sum(d["lost"] for d in ds)
        loss = 100.0 * lost / sent if sent else 0.0
        lat = [d["latency"] for d in ds if d.get("latency")]
        m.append(["Throughput received", _g(sum(d["avg_rx_bps"] for d in ds)), "Gbit/s", "higher"])
        m.append(["Packets per second received", _mp(sum(d.get("avg_rx_pps", 0) for d in ds)), "Mpps", "higher"])
        m.append(["Packets lost", round(loss, 6), "%", "lower"])
        if lat:
            m.append(["Average delay", round(max(l["avg"] or 0 for l in lat), 1), "µs", "lower"])
            if any(l.get("p99") is not None for l in lat):
                m.append(["Delay for 99 % of packets", round(max(l.get("p99") or 0 for l in lat), 1), "µs", "lower"])
                m.append(["Delay for 99.9 % of packets", round(max(l.get("p999") or 0 for l in lat), 1), "µs", "lower"])
            m.append(["Highest delay", round(max(l["max"] or 0 for l in lat), 1), "µs", "lower"])
            m.append(["Jitter", round(max(l["jitter"] or 0 for l in lat), 1), "µs", "lower"])
        limit = crit.get("max_loss_pct", 0.0)
        if not sent:
            st, h = "stopped" if stopped else "fail", "No packets were sent (are the links up?)"
        elif not got:
            st, h = "fail", "Nothing came back through the device"
        elif lost == 0:
            st, h = "pass", "No packets lost"
        elif loss <= limit:
            st, h = "pass", "%s lost (%.4f %%), within the allowed %g %%" % (_pk(lost), loss, limit)
        elif loss < 1e-3 and "max_loss_pct" not in crit:
            st, h = "warn", "Almost no loss: %s (%.5f %%)" % (_pk(lost), loss)
        else:
            st, h = "fail", "%s lost (%.3f %%)" % (_pk(lost), loss)
        if sent:
            h += " · %.2f Gbit/s received" % (sum(d["avg_rx_bps"] for d in ds) / 1e9)
    elif kind == "replay":
        ds = r.get("directions", [])
        sent = sum(d["sent"] for d in ds)
        got = sum(d["received"] for d in ds)
        lost = sum(d["lost"] for d in ds)
        loss = 100.0 * lost / sent if sent else 0.0
        m.append(["Throughput received", _g(sum(d["avg_rx_bps"] for d in ds)), "Gbit/s", "higher"])
        m.append(["Packets per second received", _mp(sum(d.get("avg_rx_pps", 0) for d in ds)), "Mpps", "higher"])
        m.append(["Packets lost", round(loss, 6), "%", "lower"])
        limit = p.get("max_loss_pct") or 0.0
        if not sent:
            st, h = "stopped" if stopped else "fail", "No packets were sent (are the links up?)"
        elif not got:
            st, h = "fail", "Nothing came back through the device"
        elif lost == 0:
            st, h = "pass", "No packets lost: %s replayed" % _pk(sent)
        elif loss <= limit:
            st, h = "pass", "%s lost (%.4f %%), within the allowed %g %%" % (_pk(lost), loss, limit)
        elif loss < 1e-3 and not limit:
            st, h = "warn", "Almost no loss: %s (%.5f %%)" % (_pk(lost), loss)
        else:
            st, h = "fail", "%s of %s packets lost (%.3f %%)" % (format(lost, ","), format(sent, ","), loss)
        want = sum(d.get("expected", 0) for d in ds)
        if sent and want and sent < want * 0.999 and not stopped and not p.get("max_seconds"):
            h += " · only %s of the %s packets were sent" % (format(sent, ","), format(want, ","))
    elif kind == "rfc2544":
        rows = r.get("throughput", [])
        for row in rows:
            b = row.get("best") or {}
            m.append(["Max speed without loss, %d B" % row["size"], _g(b.get("gbps", 0)), "Gbit/s", "higher"])
            m.append(["Max packets/s without loss, %d B" % row["size"], round(b.get("mpps", 0), 3), "Mpps", "higher"])
        for e in r.get("latency", []):
            top = max(e.get("points") or [], key=lambda x: x["load"], default=None)
            if top and top.get("avg") is not None:
                m.append(["Average delay at %g %% of throughput, %d B" % (top["load"], e["size"]), round(top["avg"], 1), "µs", "lower"])
        for row in r.get("b2b", []):
            if row.get("max_frames") is not None:
                m.append(["Longest burst without loss, %d B" % row["size"], row["max_frames"], "packets", "higher"])
        blocked = [x["size"] for x in rows if x["status"] == "blocked"]
        full = [x for x in rows if x["status"] == "pass" and x.get("best") and x["best"]["rate"] >= 100 - (p.get("precision") or 1)]
        lats = [pt["avg"] for e in r.get("latency", []) for pt in e.get("points", []) if pt.get("avg") is not None]
        tail = (" · delay up to %.0f µs" % max(lats)) if lats else ""
        if not rows:
            st, h = "stopped" if stopped else "error", "The throughput part did not finish"
        elif blocked:
            st, h = "fail", "Nothing got through at %s B" % ", ".join(str(x) for x in blocked)
        elif any(x["status"] == "unconfirmed" for x in rows):
            un = [x for x in rows if x["status"] == "unconfirmed"]
            secs = (un[0].get("confirm") or {}).get("secs", 60)
            st, h = "warn", "No speed held for %d s without loss at %s B (the short search steps passed)" % (
                secs, ", ".join(str(x["size"]) for x in un))
        elif len(full) == len(rows):
            st, h = "pass", "Full line rate at every packet size" + tail
        else:
            st = "info"
            h = "Throughput " + "; ".join("%d B: %.2f Gbit/s" % (x["size"], (x.get("best") or {}).get("gbps", 0) / 1e9) for x in rows[:5]) + tail
        if stopped:
            h += " (stopped early: some parts are missing)"
    elif kind == "gtpu":
        st, h = _gtpu_summary(p, r, m, stopped)
    elif kind == "gtpmtu":
        st, h = _gtpmtu_summary(p, r, m, stopped)
    elif kind == "routing":
        st, h = _routing_summary(p, r, m, stopped)
    elif kind == "rfc9411":
        st, h = _rfc9411_summary(p, r, m, stopped)
    elif kind == "nat64":
        st, h = _nat64_summary(p, r, m, stopped)
    elif kind == "overlay":
        st, h = _overlay_summary(p, r, m, stopped)
    elif kind == "emu":
        st, h = _emu_summary(p, r, m, stopped)
    elif kind == "failover":
        ds = r.get("directions", [])
        sent = sum(d["sent"] for d in ds)
        for d in ds:
            m.append(["Traffic stopped, port %d → %d" % (d["from"], d["to"]), round(d["outage_ms"], 1), "ms", "lower"])
        worst = max((d["outage_ms"] for d in ds), default=0)
        m.append(["Longest stop", round(worst, 1), "ms", "lower"])
        m.append(["Packets lost", sum(d["lost"] for d in ds), "packets", "lower"])
        lim = p.get("max_outage_ms")
        warm = sum(d.get("warm_lost", 0) for d in ds)
        nwin = len(r.get("windows", []))
        down = [d for d in ds if not d.get("recovered", True)]
        txt = ", ".join("%s ms (port %d → %d)" % (_ms(d["outage_ms"]), d["from"], d["to"]) for d in ds)
        if not sent:
            st, h = "stopped" if stopped else "fail", "No packets were sent (are the links up?)"
        elif down:
            st, h = "fail", "Traffic did not come back by the end of the test (port %s)" % ", ".join("%d → %d" % (d["from"], d["to"]) for d in down)
        elif lim and worst > lim:
            st, h = "fail", "Traffic stopped for %s ms, more than the allowed %g ms: %s" % (_ms(worst), lim, txt)
        elif worst == 0:
            st, h = "pass", "No packet was lost: if a failover happened, it was hitless"
        else:
            st = "pass" if lim else "info"
            h = "Traffic stopped for %s" % txt + (" in %d separate gaps" % nwin if nwin > len(ds) else "")
        if warm and sent:
            h += " · note: %s packets were already lost before the failover (lower the speed)" % format(warm, ",")
            if st == "pass":
                st = "warn"
    elif kind == "y1564":
        st, h = _y1564_summary(p, r, m, stopped)
    elif kind == "mac":
        st, h = _mac_summary(p, r, m, stopped)
    elif kind == "vlan":
        st, h = _vlan_summary(p, r, m, stopped)
    elif kind == "qos":
        ds = r.get("directions", [])
        cls = r.get("classes", [])
        m.append(["Throughput received", _g(sum(d["avg_rx_bps"] for d in ds)), "Gbit/s", "higher"])
        sent = sum(d["sent"] for d in ds)
        tot_loss = 100.0 * sum(d["lost"] for d in ds) / sent if sent else 0.0
        m.append(["Packets lost, all traffic", round(tot_loss, 6), "%", "lower"])
        lim, dlim = p.get("max_loss_pct", 0) or 0, p.get("max_delay_us")
        bad, worst_normal = [], 0.0
        for c in cls:
            per = c.get("per_dir", [])
            ls = [x["loss_pct"] for x in per if x.get("loss_pct") is not None]
            loss = max(ls) if ls else None
            lats = [x["latency"] for x in per if x.get("latency")]
            avg = max(l["avg"] or 0 for l in lats) if lats else None
            p99 = max((l.get("p99") or 0) for l in lats) if lats else None
            c["loss_pct"], c["delay_avg"], c["delay_p99"] = loss, avg, p99
            if loss is not None:
                m.append(["%s: packets lost" % c["name"], round(loss, 6), "%", "lower"])
            if avg is not None:
                m.append(["%s: average delay" % c["name"], round(avg, 1), "µs", "lower"])
            if p99:
                m.append(["%s: delay for 99 %% of packets" % c["name"], round(p99, 1), "µs", "lower"])
            if c.get("priority"):
                if loss is None:
                    bad.append("%s: nothing measured" % c["name"])
                elif loss > lim:
                    bad.append("%s lost %.3g %%" % (c["name"], loss))
                if dlim and (p99 or avg or 0) > dlim:
                    bad.append("%s delay %.0f µs (limit %g)" % (c["name"], p99 or avg, dlim))
            elif loss is not None:
                worst_normal = max(worst_normal, loss)
        congested = worst_normal > 0 or tot_loss > 0
        prio = [c for c in cls if c.get("priority")]
        pdelay = max((c["delay_p99"] or c["delay_avg"] or 0) for c in prio) if prio else 0
        if not sent:
            st, h = "stopped" if stopped else "fail", "No packets were sent (are the links up?)"
        elif bad:
            st, h = "fail", "Priority traffic suffered: " + "; ".join(bad)
            if congested:
                h += " (normal traffic lost %.3g %%)" % worst_normal
        elif congested:
            st = "pass"
            h = "Priority traffic got through untouched (delay ≤ %.0f µs for 99 %%) while normal traffic lost %.3g %%" % (pdelay, worst_normal)
        else:
            st = "warn"
            h = "Nothing was congested: all traffic got through, so priority handling was not really tested"
    elif kind == "sweep":
        rows = r.get("rows", [])
        for row in rows:
            b = row.get("best") or {}
            m.append(["Max speed without loss, %d B" % row["size"], _g(b.get("gbps", 0)), "Gbit/s", "higher"])
            m.append(["Max packets/s without loss, %d B" % row["size"], round(b.get("mpps", 0), 3), "Mpps", "higher"])
        blocked = [x["size"] for x in rows if x["status"] == "blocked"]
        full = [x for x in rows if x["status"] == "pass" and x.get("best") and x["best"]["rate"] >= 99.99]
        if p.get("method") == "fixed":
            bad = [x["size"] for x in rows if x["status"] != "pass"]
            st = "fail" if bad else "pass"
            h = ("Loss at %s B" % ", ".join(str(x) for x in bad)) if bad else \
                "No loss at any size (%g %% of the line)" % p.get("rate", 100)
        elif blocked:
            st, h = "fail", "Nothing got through at %s B" % ", ".join(str(x) for x in blocked)
        elif rows and len(full) == len(rows):
            st, h = "pass", "Full line rate at every packet size"
        else:
            st = "info"
            h = "; ".join("%d B: %.2f Gbit/s" % (x["size"], (x.get("best") or {}).get("gbps", 0) / 1e9) for x in rows[:6])
        exp = crit.get("expect_gbps")
        if exp and rows:
            big = rows[-1]
            got = (big.get("best") or {}).get("gbps", 0) / 1e9
            st = "pass" if got >= exp * 0.98 else "fail"
            h = "%.2f Gbit/s at %d B, expected %g Gbit/s" % (got, big["size"], exp) + ("" if st == "pass" else " (below)")
    elif kind == "astf":
        att, comp = r.get("attempted", 0), r.get("completed", 0)
        pct = 100.0 * comp / att if att else 0.0
        m.append(["New connections per second reached", round(r.get("avg_cps", 0)), "conn/s", "higher"])
        m.append(["Connections completed", round(pct, 3), "%", "higher"])
        m.append(["Connections failed or dropped", r.get("dropped", 0), "", "lower"])
        m.append(["Throughput, both ways", _g(r.get("avg_up_bps", 0) + r.get("avg_down_bps", 0)), "Gbit/s", "higher"])
        m.append(["Most open connections at once", r.get("peak_flows", 0), "", "higher"])
        m.append(["Resent TCP packets", r.get("retransmits", 0), "", "lower"])
        cps = p.get("cps", 0)
        need = p.get("success_pct", 99.9)
        apps = r.get("apps") or []
        for a in apps if len(apps) > 1 else []:
            if a.get("success_pct") is not None:
                m.append(["Connections completed, %s" % a["name"], round(a["success_pct"], 3), "%", "higher"])
        bad = [a for a in apps if a.get("tried") and a.get("success_pct") is not None and a["success_pct"] < need]
        bad.sort(key=lambda a: a["success_pct"])
        if not att:
            st, h = "stopped" if stopped else "fail", "No connections were started"
        elif not comp:
            st, h = "fail", "No connection could be made"
        elif bad and len(apps) > 1:
            st = "fail"
            h = "%s: only %s of connections worked" % (bad[0]["name"], "%g %%" % round(bad[0]["success_pct"], 2))
            if len(bad) > 1:
                h += ", and %d more application%s below %g %%" % (len(bad) - 1, "s" if len(bad) > 2 else "", need)
        elif pct >= need and not r.get("dropped") and not [e for e in r.get("errors") or [] if not e.get("minor")]:
            what = "every application" if len(apps) > 1 else "all connections"
            h = "%s worked at %s new connections/s" % (what[0].upper() + what[1:], format(int(cps), ","))
            if p.get("rate_unit") == "gbps":
                h += " (%.2f Gbit/s asked, %.2f Gbit/s reached)" % (p.get("gbps", 0), (r.get("avg_up_bps", 0) + r.get("avg_down_bps", 0)) / 1e9)
            st = "pass"
        else:
            st, h = "fail", "%s of %s connections did not complete" % (format(att - comp, ","), format(att, ","))
        exp = crit.get("expect_cps")
        if st == "pass" and exp and r.get("avg_cps", 0) < exp * 0.95:
            st, h = "fail", "Reached %s new connections/s, expected %s" % (format(int(r["avg_cps"]), ","),
                                                                          format(int(exp), ","))
    elif kind == "cpsmax":
        best, fail, lim = r.get("best_cps"), r.get("first_fail"), r.get("limited_by")
        tr = r.get("trials", [])
        if best:
            m.append(["Most new connections per second", best, "conn/s", "higher"])
        f = lambda x: format(int(x), ",")
        if not tr:
            st, h = "stopped" if stopped else "error", "No step finished"
        elif lim == "tester":
            st = "warn"
            h = "TRex itself could not open more than about %s connections/s" % f(max(x["reached_cps"] for x in tr))
            h += (", and the device handled at least %s/s" % f(best)) if best else ""
        elif lim == "max":
            st, h = "pass", "Handled the highest rate tried, %s new connections/s, without failures" % f(best)
        elif not best:
            st, h = "fail", "Even %s new connections/s failed" % f(tr[0]["cps"])
        else:
            st, h = "info", "Up to %s new connections/s" % f(best) + (" (failed at %s/s)" % f(fail) if fail else "")
        exp = crit.get("expect_cps")
        if exp and st in ("info", "pass", "warn"):
            st = "pass" if (best or 0) >= exp else "fail"
            h += "; expected %s" % f(exp)
    elif kind == "concmax":
        peak, lim = r.get("peak_open", 0), r.get("limited_by")
        f = lambda x: format(int(x), ",")
        m.append(["Most open connections at once", peak, "", "higher"])
        if not peak:
            st, h = "stopped" if stopped else "fail", "No connection could be opened"
        elif lim == "tester":
            st, h = "warn", "TRex itself ran out of room for connections at %s open; the device held at least that many" % f(peak)
        elif lim == "target":
            st, h = "pass", "Held all %s connections open. Try a higher number to find the device's limit" % f(r.get("target", peak))
        else:
            st, h = "info", "Held up to %s open connections; new ones failed after that" % f(peak)
    elif kind == "suite":
        steps = r.get("steps", [])
        for s in steps:
            for x in (s.get("summary") or {}).get("metrics", []):
                m.append(["%s: %s" % (s["name"], x[0])] + x[1:])
        cnt = {}
        for s in steps:
            cnt[s["status"]] = cnt.get(s["status"], 0) + 1
        bad = cnt.get("fail", 0) + cnt.get("error", 0)
        ran = len([s for s in steps if s["status"] not in ("skipped", "waiting")])
        if bad:
            st = "fail"
        elif stopped or cnt.get("skipped") or cnt.get("stopped"):
            st = "stopped"
        elif cnt.get("warn"):
            st = "warn"
        else:
            st = "pass"
        h = "%d of %d steps passed" % (cnt.get("pass", 0), len(steps))
        if cnt.get("warn"):
            h += ", %d with remarks" % cnt["warn"]
        if cnt.get("info"):
            h += ", %d measured" % cnt["info"]
        if bad:
            h += ", %d failed" % bad
        if ran < len(steps):
            h += ", %d not run" % (len(steps) - ran)
    elif kind == "burst":
        rows = [x for x in r.get("rows", []) if "max_frames" in x]
        for x in rows:
            m.append(["Longest burst without loss, %d B" % x["size"], x["max_frames"], "packets", "higher"])
            if x.get("buffer_bytes") is not None:
                m.append(["Estimated buffer, %d B packets" % x["size"], round(x["buffer_bytes"] / 1024.0, 1), "KB", "higher"])
        parts = []
        for x in rows:
            if x["cap_reached"]:
                parts.append("%d B: no loss up to %s ms" % (x["size"], _short(x["max_ms"])))
            elif x["max_frames"]:
                parts.append("%d B: %s packets (%s ms)" % (x["size"], format(x["max_frames"], ","), _short(x["max_ms"])))
            else:
                parts.append("%d B: even short bursts lost packets" % x["size"])
        if not rows:
            st, h = "stopped" if stopped else "error", "No packet size finished"
        elif any(x.get("nothing_sent") for x in rows):
            st, h = "fail", "Nothing was sent (are the links up?)"
        elif any(not x["max_frames"] for x in rows):
            st, h = "fail", "; ".join(parts)
        elif all(x["cap_reached"] for x in rows):
            st, h = "pass", "Kept up with every burst at line rate (%s)" % "; ".join(parts)
        else:
            st, h = "info", "Longest burst without loss: " + "; ".join(parts)
    elif kind == "soak":
        sm = r.get("soak") or {}
        mins = sm.get("minutes", 0)
        bad = sm.get("problem_minutes", 0)
        drops = sm.get("link_drops", 0)
        if p.get("traffic") == "connections":
            ok = 100.0 * sm.get("conn", 0) / sm["att"] if sm.get("att") else 0.0
            m.append(["Connections completed", round(ok, 4), "%", "higher"])
            m.append(["Minutes with failing connections", sm.get("fail_minutes", 0), "min", "lower"])
            nothing = not sm.get("att")
        else:
            loss = 100.0 * sm.get("lost", 0) / sm["sent"] if sm.get("sent") else 0.0
            m.append(["Throughput received", _g(sm.get("avg_rx_bps", 0)), "Gbit/s", "higher"])
            m.append(["Packets per second received", _mp(sm.get("avg_rx_pps", 0)), "Mpps", "higher"])
            m.append(["Packets lost", round(loss, 6), "%", "lower"])
            m.append(["Minutes with loss", sm.get("loss_minutes", 0), "min", "lower"])
            if sm.get("lat_max"):
                m.append(["Highest delay", round(sm["lat_max"], 1), "µs", "lower"])
            nothing = not sm.get("sent")
        m.append(["Link drops", drops, "", "lower"])
        ran = _hm(mins * 60)
        if nothing:
            st, h = "stopped" if stopped else "fail", "Nothing was sent (are the links up?)"
        elif bad or drops:
            parts = []
            if bad:
                parts.append("problems in %d of %d minutes" % (bad, mins))
            if drops:
                parts.append("%d link drop%s" % (drops, "" if drops == 1 else "s"))
            st, h = "fail", "%s: %s" % (ran, ", ".join(parts))
        elif stopped:
            st, h = "stopped", "No problems in %s (stopped early)" % ran
        else:
            st, h = "pass", "No problems in %s" % ran
    else:
        st, h = "info", ""
    if stopped and st not in ("fail", "error"):
        st = "stopped"
        h = "Stopped early. " + h
    st, h = _tester_verdict(kind, r, st, h)
    return {"status": st, "headline": h, "metrics": m}


def _no_port(why):
    """'frame loss 1 % (limit 0.1 %) (port 0 → 1)' -> without the direction, for the one-line verdict."""
    return re.sub(r" \(port \d+ → \d+\)$", "", why)


def _y1564_summary(p, r, m, stopped):
    """Verdict per service: every configuration step and the performance test must pass."""
    rows, perf = r.get("config") or [], r.get("perf")
    names = [x["name"] for x in p.get("services") or []]
    failed, notes = [], []
    for name in names:
        mine = [x for x in rows if x["name"] == name]
        bad = [x for x in mine if not x["pass"]]
        pf = next((x for x in (perf or {}).get("services", []) if x["name"] == name), None)
        if bad:
            failed.append(name)
            notes.append("%s failed at %s: %s" % (name, bad[0]["label"], _no_port(bad[0]["why"][0])))
        elif pf and not pf["pass"]:
            failed.append(name)
            notes.append("%s failed the performance test: %s" % (name, _no_port(pf["why"][0])))
        cir = [x for x in mine if x["kind"] == "cir" and x.get("dirs")]
        if cir:
            top = cir[-1]
            m.append(["%s: frame loss at %s" % (name, top["label"]), round(max(d["flr"] for d in top["dirs"]), 6), "%", "lower"])
        if pf and pf["dirs"]:
            ds = pf["dirs"]
            vals = lambda k: [d[k] for d in ds if d.get(k) is not None]
            if vals("flr"):
                m.append(["%s: frame loss (performance test)" % name, round(max(vals("flr")), 6), "%", "lower"])
            if vals("ftd"):
                m.append(["%s: delay (performance test)" % name, round(max(vals("ftd")), 1), "µs", "lower"])
            if vals("fdv"):
                m.append(["%s: delay variation (performance test)" % name, round(max(vals("fdv")), 1), "µs", "lower"])
            if vals("avail"):
                m.append(["%s: availability" % name, round(min(vals("avail")), 4), "%", "higher"])
    planned = len(names)
    if not rows:
        return ("stopped" if stopped else "fail"), "No step finished"
    if failed:
        more = " (and %d more)" % (len(notes) - 2) if len(notes) > 2 else ""
        return "fail", "%d of %d service%s failed · %s%s" % (len(failed), planned, "" if planned == 1 else "s", "; ".join(notes[:2]), more)
    if stopped:
        return "stopped", "No service failed in the %d step%s that ran" % (len(rows), "" if len(rows) == 1 else "s")
    if any(not d["sent"] for x in rows for d in x["dirs"]):
        return "fail", "No packets were sent (are the links up?)"
    if perf:
        mins = perf["secs"] // 60
        return "pass", "All %d service%s passed every step and the %s performance test" % (
            planned, "" if planned == 1 else "s", ("%d-minute" % mins) if mins < 120 else "%d-hour" % (mins // 60))
    return "pass", "All %d service%s passed every step (no performance test)" % (planned, "" if planned == 1 else "s")


def _vlan_summary(p, r, m, stopped):
    if r.get("stopped") or "rows" not in r:
        return "stopped", "Stopped before a result"
    m.append(["VLANs leaking into another VLAN", r["leaks"], "", "lower"])
    m.append(["Blocked VLANs getting through", r["blocked_through"], "", "lower"])
    if r["allowed"]:
        m.append(["Allowed VLANs getting through", r["allowed_ok"], "", "higher"])
    hopped = [h for h in r.get("hop") or [] if h["status"] == "fail"]
    if hopped:
        m.append(["VLAN hopping works", 1, "", "lower"])
    fails = [x for x in r["problems"] if x["status"] == "fail"]
    if fails:
        bits = []
        if r["leaks"]:
            bits.append("%d VLAN%s leaked into another VLAN" % (r["leaks"], "s" if r["leaks"] > 1 else ""))
        if r["blocked_through"]:
            bits.append("%d blocked VLAN%s got through" % (r["blocked_through"], "s" if r["blocked_through"] > 1 else ""))
        missing = len({x["vlan"] for x in r["rows"] if x["expect"] == "pass" and x["status"] == "fail" and not x["text"].startswith("Leaked")})
        if missing > 0:
            bits.append("%d allowed VLAN%s did not get through" % (missing, "s" if missing > 1 else ""))
        if hopped:
            bits.append("double-tagged frames hopped into VLAN %s" % hopped[0]["target"])
        return "fail", "VLANs are not kept apart: " + "; ".join(bits)
    n, k = r["allowed"], r["blocked"]
    parts = []
    if n:
        parts.append("%d VLAN%s got through in the same VLAN" % (n, "s" if n > 1 else ""))
    if k:
        parts.append("%d blocked VLAN%s stayed out" % (k, "s" if k > 1 else ""))
    if r.get("hop"):
        parts.append("VLAN hopping did not work")
    if r["problems"]:
        return "warn", "No leaks, but check: " + "; ".join("%s: %s" % (x["title"], x["text"].split(":")[0]) for x in r["problems"][:3])
    return "pass", "VLANs are kept apart: " + ", ".join(parts) + ", and nothing leaked into another VLAN"


def _gtpu_summary(p, r, m, stopped):
    rows = r.get("throughput") or []
    sc = r.get("scale") or {}
    upf = p.get("setup") == "upf"
    for row in rows:
        b = row.get("best") or {}
        m.append(["Max speed without loss, %d B" % row["size"], _g(b.get("gbps", 0)), "Gbit/s", "higher"])
        m.append(["Max packets/s without loss, %d B" % row["size"], round(b.get("mpps", 0), 3), "Mpps", "higher"])
    if sc.get("max_ok"):
        m.append(["Most tunnels without loss", sc["max_ok"], "tunnels", "higher"])
    lats = [x["best"]["lat_avg"] for x in rows if x.get("best") and x["best"].get("lat_avg") is not None]
    if lats:
        m.append(["Average delay at the highest speed", round(max(lats), 1), "µs", "lower"])
    bits, st = [], None
    blocked = [x["size"] for x in rows if x["status"] == "blocked"]
    if blocked:
        st = "fail"
        why = "do the UPF's sessions match the TEIDs and UE addresses?" if upf else "is GTP-U (UDP 2152) let through?"
        bits.append("nothing got through at %s B (%s)" % (", ".join(str(x) for x in blocked), why))
    elif rows:
        prec = p.get("precision") or 1
        full = [x for x in rows if x["status"] == "pass" and x.get("best") and x["best"]["rate"] >= 100 - prec]
        if p.get("method") == "fixed":
            lossy = [x["size"] for x in rows if x["status"] != "pass"]
            bits.append("loss at %s B at %g %%" % (", ".join(str(x) for x in lossy), p.get("rate", 100)) if lossy
                        else "no loss at %g %% for any size" % p.get("rate", 100))
            st = "fail" if lossy else "pass"
        elif len(full) == len(rows):
            bits.append("full line rate at every packet size")
            st = "pass"
        else:
            bits.append("throughput " + "; ".join("%d B: %.2f Gbit/s" % (x["size"], (x.get("best") or {}).get("gbps", 0) / 1e9)
                                                  for x in rows[:5]))
            st = "info"
    if sc.get("steps"):
        ok, bad = sc.get("max_ok"), sc.get("first_fail")
        at = "%d B at %g %%" % (sc["size"], sc["rate"])
        if bad is None and ok == sc.get("max"):
            bits.append("all %s tunnels without loss (%s)" % (format(ok, ","), at))
            st = st or "pass"
        elif not ok:
            nothing = not any(x.get("got") for x in sc["steps"])
            bits.append(("nothing got through with %s tunnels (%s)" if nothing else "loses packets even with %s tunnels (%s)")
                        % (format(bad, ","), at) if bad else "no tunnel count finished")
            st = "fail"
        elif bad:
            bits.append("up to %s tunnels without loss, loss at %s (%s)" % (format(ok, ","), format(bad, ","), at))
            st = "info" if st in (None, "pass", "info") else st
        else:
            bits.append("up to %s tunnels without loss so far (%s)" % (format(ok, ","), at))
    if not bits:
        return ("stopped" if stopped else "error"), "The test did not finish a step"
    h = bits[0][0].upper() + bits[0][1:] + "".join(" · " + b for b in bits[1:])
    if upf:
        h += " · delay not measured (the UPF adds and removes the tunnel header)"
    if stopped:
        h += " (stopped early: some parts are missing)"
        if st == "pass":
            st = "warn"
    return st or "info", h


MTU_ABOVE = {"outer": "the tunnel packet is fragmented", "inner": "the user packet is fragmented before it goes into the tunnel",
             "icmp": "dropped with ICMP \"fragmentation needed\"", "dropped": "dropped without any message",
             "partial": "only some get through"}


def _gtpmtu_summary(p, r, m, stopped):
    ds = r.get("dirs") or []
    if not ds:
        return ("stopped" if stopped else "error"), "The test did not finish"
    two = len(ds) > 1
    texts, st = [], "pass"
    for d in ds:
        way = (" (port %d → %d)" % (d["from"], d["to"])) if two else ""
        good, sp = d.get("largest_whole"), d.get("speed") or {}
        if good is not None:
            m.append(["Largest user packet in one piece%s" % way, good, "B", "higher"])
        if sp.get("cost_pct") is not None:
            m.append(["Packets/s lost to fragmenting%s" % way, sp["cost_pct"], "%", "lower"])
        texts.append(_mtu_text(d))
        above = d.get("above")
        if good is None or above == "dropped":       # big packets vanish without a word: a black hole for them
            st = "fail"
        elif above == "partial" and st != "fail":
            st = "warn"
        elif above and st == "pass":
            st = "info"
    if two and texts[0] == texts[1]:
        h = "Both ways: " + texts[0]
    elif two:
        h = "; ".join("port %d → %d: %s" % (d["from"], d["to"], t) for d, t in zip(ds, texts))
        h = h[0].upper() + h[1:]
    else:
        h = texts[0][0].upper() + texts[0][1:]
    if stopped:
        h += " (stopped early)"
        if st == "pass":
            st = "warn"
    return st, h


ROUTE_EVENT = {"withdraw": "primary withdraws", "close": "primary closes the session", "silent": "primary goes silent"}


def _n(v):
    return "{:,}".format(int(v))


def _routing_summary(p, r, m, stopped):
    if r.get("error"):
        return "fail", r["error"]
    if r.get("test") == "flap":
        f = r.get("flap")
        if not f:
            return ("stopped" if stopped else "error"), "The test did not get to the flapping"
        m.append(["Stable routes' traffic lost while flapping", f.get("loss_pct"), "%", "lower"])
        m.append(["Flap updates per second", round(f["updates"] / f["secs"], 1) if f.get("secs") else 0, "/s", "higher"])
        h = "%d times %s routes withdrawn and announced again in %s" % (f["flaps"], _n(f["flap_routes"]), _secs(f["secs"]))
        if f.get("drops"):
            h += ": the BGP session went down (%s after %g s)" % (f["drops"][0]["state"], f["drops"][0]["at"])
            st = "fail"
        elif f.get("lost"):
            h += ": the %s stable routes lost %s packets (%g %%), in %d second%s, worst second %g %% delivered" % (
                _n(f["routes"]), _n(f["lost"]), f.get("loss_pct") or 0, f["bad_secs"], "" if f["bad_secs"] == 1 else "s",
                round(100 * f["worst"], 2))
            st = "warn"
        else:
            h += ": the %s stable routes lost nothing" % _n(f["routes"])
            st = "pass"
        h = h[0].upper() + h[1:]
        if stopped:
            h, st = h + " (stopped early)", "warn" if st == "pass" else st
        return st, h
    if r.get("test") == "converge":
        evs = r.get("events") or []
        if not evs:
            return ("stopped" if stopped else "error"), "The test did not get to a failure"
        parts, st = [], "info"
        for e in evs:
            f, rs = e.get("fail") or {}, e.get("restore") or {}
            name = ROUTE_EVENT.get(e["event"], e["event"])
            if f.get("moved") is not None:
                m.append(["Convergence, %s" % name, f["moved"], "s", "lower"])
                m.append(["Average outage per prefix, %s" % name, f.get("ms"), "ms", "lower"])
                t = "%s: all traffic on the backup after %g s (%g ms per prefix on average)" % (name, f["moved"], f.get("ms") or 0)
            else:
                t = "%s: traffic did not all move to the backup within %g s" % (name, f.get("secs") or 0)
                st = "fail"
            if rs.get("lost"):
                t += "; %s packets lost when the primary came back" % _n(rs["lost"])
                st = "fail" if st == "fail" else "warn"
            elif not rs.get("back"):
                t += "; traffic did not all return to the primary"
                st = "fail" if st == "fail" else "warn"
            parts.append(t)
        h = "; ".join(parts)
        h = h[0].upper() + h[1:]
        if stopped:
            h, st = h + " (stopped early)", "warn" if st == "info" else st
        return st, h
    steps = r.get("steps") or []
    if not steps:
        return ("stopped" if stopped else "error"), "The test did not get to the first step"
    ok, bad = r.get("max_ok") or 0, next((s for s in steps if not s.get("full")), None)
    m.append(["Routes forwarded", ok, "", "higher"])
    fast = [s["rate"] for s in steps if s.get("rate") and s["added"] >= 10000]
    if fast:
        m.append(["Routes installed per second", min(fast), "/s", "higher"])
    if bad is None:
        h = "The router forwards all %s routes" % _n(ok)
        if fast:
            h += ", installing at least %s per second" % _n(min(fast))
        rm = r.get("removal") or {}
        if rm.get("secs") is not None:
            h += "; removing them took %g s" % rm["secs"]
        st = "pass"
    else:
        h = "The router forwards up to %s routes" % _n(ok) if ok else "The router did not forward even %s routes" % _n(bad["routes"])
        if bad.get("dropped"):
            h += "; with %s the BGP session went down (a maximum-prefix limit?)" % _n(bad["routes"])
            st = "fail"
        else:
            h += "; with %s only %d %% of the prefixes got traffic within %g s, so its forwarding table holds about %s" % (
                _n(bad["routes"]), int(100 * bad.get("best", 0)), p.get("wait") or 0, _n(r.get("est_fib") or 0))
            st = "info"
        if fast:
            h += "; it installed at least %s routes per second" % _n(min(fast))
    if stopped:
        h, st = h + " (stopped early)", "warn" if st == "pass" else st
    return st, h


def _overlay_summary(p, r, m, stopped):
    bits, fail = [], False
    ck = r.get("check")
    if ck:
        rows = ck.get("rows") or []
        if ck["passed"]:
            bits.append("check packets of %s B crossed whole and right, both ways" % ", ".join(str(x) for x in sorted({x["size"] for x in rows})))
        else:
            fail = True
            pr = ck.get("problems") or []
            bits.append("check: %s%s" % ("; ".join(pr[:2]), " and %d more" % (len(pr) - 2) if len(pr) > 2 else ""))
        m.append(["Check problems", len(ck.get("problems") or []), "", "lower"])
    rows = r.get("throughput") or []
    for row in rows:
        b = row.get("best") or {}
        m.append(["Max speed without loss, %d B" % row["size"], _g(b.get("gbps", 0)), "Gbit/s", "higher"])
        m.append(["Max packets/s without loss, %d B" % row["size"], round(b.get("mpps", 0), 3), "Mpps", "higher"])
    blocked = [x["size"] for x in rows if x.get("status") == "blocked"]
    if blocked:
        fail = True
        bits.append("nothing got through at %s B" % ", ".join(str(x) for x in blocked))
    elif rows:
        prec = p.get("precision") or 1
        full = [x for x in rows if x.get("status") == "pass" and x.get("best") and x["best"]["rate"] >= 100 - prec]
        bits.append("full line rate at every size" if len(full) == len(rows) else
                    "throughput " + "; ".join("%d B: %.2f Gbit/s" % (x["size"], (x.get("best") or {}).get("gbps", 0) / 1e9) for x in rows[:5]))
    sc = r.get("scale") or {}
    if sc.get("steps"):
        ok, bad = sc.get("max_ok"), sc.get("first_fail")
        if ok:
            m.append(["Most tunnels without loss", ok, "tunnels", "higher"])
        if bad is None and ok == sc.get("max"):
            bits.append("all %s tunnels without loss" % format(ok, ","))
        elif not ok:
            fail = True
            bits.append("loss already with %s tunnels" % format(bad, ","))
        else:
            bits.append("up to %s tunnels without loss (loss at %s)" % (format(ok, ","), format(bad, ",")))
    if not bits:
        return ("stopped" if stopped else "error"), "No part finished"
    h = "; ".join(bits)
    h = h[0].upper() + h[1:]
    st = "fail" if fail else "pass" if ck else "info"
    if stopped:
        h += " (stopped early: some parts are missing)"
        st = st if st == "fail" else "warn"
    return st, h


def _emu_summary(p, r, m, stopped):
    err = r.get("error")
    if err and not (r.get("dhcp") or r.get("dhcp6") or (r.get("neigh") or {}).get("steps") or r.get("mcast")):
        return "error", err
    fail, h = False, None
    n, mc = r.get("neigh"), r.get("mcast")
    parts = [d for d in (r.get("dhcp"), r.get("dhcp6")) if d]
    if parts:
        bits = []
        for d in parts:
            six = d.get("fam") == 6
            sfx = " (IPv6)" if six else ""
            m.append(["Clients with an %saddress" % ("IPv6 " if six else ""), d["leased"], "clients", "higher"])
            m.append(["Addresses per second" + sfx, d["rate"], "per s", "higher"])
            if d.get("t_all") is not None:
                m.append(["Time until all had an address" + sfx, d["t_all"], "s", "lower"])
            if d.get("reach"):
                m.append(["Loss to the clients" + sfx, round(d["reach"]["loss_pct"], 3), "%", "lower"])
            vl = d.get("vlans") or {}
            if vl:
                m.append(["VLANs where every client got an address" + sfx, vl["full"], "VLANs", "higher"])
            fail = fail or not d["passed"]
            by = {"dhcpv6": " by DHCPv6", "slaac": " by SLAAC"}.get(d.get("how"), "")
            if d["passed"]:
                t = "%s %s clients got an %saddress%s in %s s (%s per second), %s %s%s" % (
                    "all" if len(parts) > 1 else "All", format(d["clients"], ","), "IPv6 " if six else "", by if len(parts) == 1 else "",
                    d["t_all"], d["rate"], "router" if six else "gateway", ", ".join(d["gateways"]),
                    ", and traffic reached them all" if d.get("reach") else "")
                if vl:
                    t += " (%s VLANs)" % format(vl["count"], ",")
            else:
                probs = list(d["problems"])
                if vl.get("empty"):
                    probs.insert(1, "no client got an address in %s of %s VLANs (%s%s)" % (
                        format(vl["empty"], ","), format(vl["count"], ","), ", ".join(str(x) for x in vl["empty_list"]),
                        ", ..." if vl["empty"] > len(vl["empty_list"]) else ""))
                t = "; ".join(probs)
            if len(parts) > 1:
                t = ("IPv6" if six else "IPv4") + ": " + t
            elif not d["passed"]:
                t = {"dhcpv6": "DHCPv6", "slaac": "SLAAC"}.get(d.get("how"), "DHCP") + ": " + t
            bits.append(t)
        h = ". ".join(bits)
    elif n:
        ok, bad = n.get("max_ok"), n.get("first_fail")
        if ok:
            m.append(["Most hosts without loss", ok, "hosts", "higher"])
        if not n.get("steps"):
            return ("stopped" if stopped else "error"), "No step finished"
        what = "IPv6 neighbours" if r.get("ipver") == 6 else "ARP entries"
        if bad is None and ok == n.get("max"):
            h = "All %s hosts reached without loss (%s)" % (format(ok, ","), what)
        elif not ok:
            fail, h = True, "Loss already with %s hosts" % format(bad, ",")
        elif bad:
            fail, h = True, "Up to %s hosts without loss; loss with %s (%s)" % (format(ok, ","), format(bad, ","), what)
        else:
            h = "Up to %s hosts without loss" % format(ok, ",")
    elif mc:
        j = mc["join"]
        m.append(["Joined groups that arrived", j["joined_got"], "groups", "higher"])
        m.append(["Unjoined groups that arrived", j["unjoined_got"], "groups", "lower"])
        fail = not mc["passed"]
        h = ("All %d joined groups arrived, none of the %d others%s" % (j["joined"], j["unjoined"], ", and they stopped after leaving" if mc.get("leave") else "")
             if mc["passed"] else "; ".join(mc["problems"]))
        h = h[0].upper() + h[1:]
    else:
        return ("stopped" if stopped else "error"), "No part finished"
    st = "fail" if fail else "pass"
    if err:
        h += ". Then: " + err
        st = st if st == "fail" else "warn"
    if stopped:
        h += " (stopped early)"
        st = st if st == "fail" else "warn"
    return st, h


def _nat64_summary(p, r, m, stopped):
    bits, fail = [], False
    ck = r.get("check")
    if ck:
        if ck["passed"]:
            bits.append("translations right both ways (UDP, TCP, ICMP echo)")
        else:
            fail = True
            pr = ck.get("problems") or []
            bits.append("translation problems: %s%s" % ("; ".join(pr[:2]), " and %d more" % (len(pr) - 2) if len(pr) > 2 else ""))
        m.append(["Translation check problems", len(ck.get("problems") or []), "", "lower"])
    if r.get("error"):
        fail = True
        bits.append(r["error"][0].lower() + r["error"][1:].rstrip("."))
    rows = r.get("throughput") or []
    for row in rows:
        b = row.get("best") or {}
        m.append(["Throughput, %d B" % row["size"], _g(b.get("gbps", 0)), "Gbit/s", "higher"])
        m.append(["Packets/s, %d B" % row["size"], round(b.get("mpps", 0), 3), "Mpps", "higher"])
    blocked = [x["size"] for x in rows if x.get("status") == "blocked"]
    if blocked:
        fail = True
        bits.append("nothing got through at %s B" % ", ".join(str(x) for x in blocked))
    elif rows:
        bits.append("throughput " + "; ".join("%d B: %.2f Gbit/s" % (x["size"], (x.get("best") or {}).get("gbps", 0) / 1e9) for x in rows[:4]))
    sc = r.get("sessions") or {}
    if sc.get("steps"):
        ok, bad = sc.get("max_ok"), sc.get("first_fail")
        if ok:
            m.append(["Most sessions at once", ok, "sessions", "higher"])
        if bad is None and ok == sc.get("max"):
            bits.append("all %s sessions without loss" % format(ok, ","))
        elif not ok:
            fail = True
            bits.append("loss already with %s sessions" % format(bad, ","))
        else:
            bits.append("up to %s sessions at once (loss at %s)" % (format(ok, ","), format(bad, ",")))
    to = r.get("timeout")
    if to:
        if to.get("error"):
            fail = True
            bits.append("mapping timeout: " + to["error"])
        else:
            lasted, gone = to.get("lasted"), to.get("gone")
            if lasted:
                m.append(["Idle UDP mapping lasted at least", lasted, "s", "higher"])
            if gone is not None and gone <= 121:
                fail = True
                bits.append("idle UDP mappings lasted less than the 2 minutes RFC 6146 asks for (gone after %s)" % _secs(gone))
            elif gone is not None:
                bits.append("idle UDP mappings last between %s and %s" % (_secs(lasted or 0), _secs(gone)))
            elif lasted:
                bits.append("idle UDP mappings last at least %s (the longest checked)" % _secs(lasted))
    if not bits:
        return ("stopped" if stopped else "error"), "No part finished"
    h = "; ".join(bits)
    h = h[0].upper() + h[1:]
    st = "fail" if fail else "pass" if ck and ck["passed"] else "info"
    if stopped:
        h += " (stopped early: some parts are missing)"
        st = st if st == "fail" else "warn"
    return st, h


RFC9411_LIMIT = {"tester": "TRex itself was the limit", "line": "the link was full", "max": "the highest rate tried passed"}


def _rfc9411_summary(p, r, m, stopped):
    parts, out, st = r.get("parts") or {}, [], "info"
    if not parts:
        return ("stopped" if stopped else "error"), "The benchmark did not get to its first part"
    f = lambda x: format(int(round(x)), ",")
    for key in p.get("searches") or [k for k in parts if k not in ("latency", "conc")]:
        x = parts.get(key)
        if not x:
            continue
        kind, kb = key.split("-")[0], key.split("-")[1] if "-" in key else None
        best = x.get("best_cps")
        if kind == "mix":
            name = "Application mix"
            if best:
                m.append(["Application mix throughput", x.get("gbps"), "Gbit/s", "higher"])
                t = "application mix %g Gbit/s (%s conn/s)" % (x.get("gbps") or 0, f(best))
        elif kind == "cps":
            name = "Connections per second, %s KB" % kb
            if best:
                m.append(["Connections per second, %s KB" % kb, best, "conn/s", "higher"])
                t = "%s conn/s with %s KB" % (f(best), kb)
        else:
            name = "HTTP throughput, %s KB" % kb
            if best:
                m.append(["HTTP throughput, %s KB" % kb, x.get("gbps"), "Gbit/s", "higher"])
                m.append(["HTTP transactions per second, %s KB" % kb, x.get("trans_s"), "/s", "higher"])
                t = "HTTP %g Gbit/s with %s KB" % (x.get("gbps") or 0, kb)
        if not best:
            t = "%s: %s" % (name.lower(), x.get("note") or "even the first rate failed")
            st = "fail"
        elif x.get("limited_by") in RFC9411_LIMIT:
            t += " (%s)" % RFC9411_LIMIT[x["limited_by"]]
            if x["limited_by"] == "tester" and st == "info":
                st = "warn"
        out.append(t)
    lat = parts.get("latency")
    if lat:
        if lat.get("error"):
            out.append("delay: %s" % lat["error"])
        elif lat.get("latency"):
            L = lat["latency"]
            m.append(["Delay under load, average", L["avg"], "µs", "lower"])
            m.append(["Delay under load, highest", L["max"], "µs", "lower"])
            out.append("delay at %d %% load %g µs on average, %s µs at most" % (lat["load"], L["avg"], f(L["max"])))
            if not lat.get("passed") and st == "info":
                st = "warn"
                out[-1] += " (connections failed meanwhile)"
    conc = parts.get("conc")
    if conc:
        peak = conc.get("peak_open", 0)
        m.append(["Concurrent TCP connections", peak, "", "higher"])
        out.append("%s concurrent connections%s" % (f(peak), " (the number tried: it may hold more)" if conc.get("limited_by") == "target"
                                                     else " (TRex itself was the limit)" if conc.get("limited_by") == "tester" else ""))
        if not peak:
            st = "fail"
    h = "; ".join(out) or "No part finished"
    h = h[0].upper() + h[1:]
    if stopped:
        h, st = h + " (stopped early: some parts are missing)", "warn" if st == "info" else st
    return st, h


def _secs(s):
    s = int(round(s or 0))
    return "%d s" % s if s < 120 else "%d min %d s" % (s // 60, s % 60) if s % 60 else "%d min" % (s // 60)


def _mtu_text(d):
    good, bad, above, sp = d.get("largest_whole"), d.get("first_bad"), d.get("above"), d.get("speed") or {}
    if good is None:
        first = (d.get("rows") or [{}])[0]
        return "even %s-byte user packets did not cross in one piece: %s" % (first.get("size"), MTU_ABOVE.get(first.get("outcome"), first.get("outcome")))
    if bad is None:
        return "every user packet up to %d B crosses in one piece (%d B with the tunnel)" % (good, good + 36)
    t = "user packets up to %d B cross in one piece (%d B with the tunnel); bigger ones: %s" % (good, good + 36, MTU_ABOVE.get(above, above))
    if above in ("outer", "inner") and (d.get("pieces") or 0) > 1:
        t += " into %d pieces" % d["pieces"]
    if d.get("icmp_mtu"):
        t += " (the device reports MTU %d)" % d["icmp_mtu"]
    if sp.get("cost_pct") is not None:
        t += ", which costs %g %% of the packets per second" % sp["cost_pct"]
    return t


def _mac_summary(p, r, m, stopped):
    tr = r.get("trials") or []
    if r.get("stopped") or "first_fail" not in r:
        ok = [x for x in tr if x["passed"]]
        if not ok:
            return "stopped", "Stopped before a result"
        if r.get("what") == "capacity":
            return "stopped", "Stopped early: learned every address up to %s so far" % format(max(x["n"] for x in ok), ",")
        return "stopped", "Stopped early: learned %s addresses at up to %s per second so far" % (
            format(ok[0]["n"], ","), format(max(x["rate"] for x in ok), ","))
    if r["what"] == "capacity":
        cap, bad = r["capacity"], r["first_fail"]
        m.append(["MAC addresses learned (table size)", cap, "addresses", "higher"])
        if r["cap_reached"]:
            return "pass", "Learned all %s addresses, the most tried: the table holds at least that many" % format(cap, ",")
        held = r.get("most_learned") or 0
        if not cap:
            return "fail", "The switch did not learn all of even %s addresses (it learned %s). Is learning limited on the port " \
                           "(port security, a MAC limit)?" % (format(bad, ","), format(held, ","))
        h = "Table size about %s addresses: it learned all of %s, not all of %s" % (format(cap, ","), format(cap, ","), format(bad, ","))
        if held > cap:
            h += " · when sent more, it held up to %s" % format(held, ",")
        return "info", h
    n, rate, bad = r["addrs"], r["rate"], r["first_fail"]
    m.append(["MAC learning rate", rate, "addresses/s", "higher"])
    if r["cap_reached"]:
        return "pass", "Learned all %s addresses even at %s per second, the fastest tried" % (format(n, ","), format(rate, ","))
    if not rate:
        return "fail", "The switch did not learn all %s addresses even at %s per second (it learned %s). Fewer addresses than " \
                       "its table holds?" % (format(n, ","), format(bad, ","), format(r.get("learned_at_fail") or 0, ","))
    return "info", "Learns %s new addresses per second (all %s learned); at %s per second it missed %s" % (
        format(rate, ","), format(n, ","), format(bad, ","), format(n - (r.get("learned_at_fail") or 0), ","))


def _tester_verdict(kind, r, st, h):
    """If TRex itself was the bottleneck, say so: the numbers then describe the tester, not the device."""
    if not r or kind not in ("stl", "qos", "failover", "sweep", "burst", "rfc2544", "y1564", "gtpu"):
        return st, h
    th = r.get("tester") or {}
    rows = r.get("rows") or ((r.get("throughput") or []) + (r.get("b2b") or []))
    capped = [x["size"] for x in rows if x.get("tester_limited")]
    if capped:
        why = "at %s B the tester itself could not keep up, so the device may do more there" % ", ".join(str(x) for x in capped)
    elif th.get("limited"):
        lim = [n.get("short") or n["text"] for n in th.get("notes", []) if n["level"] == "limit"]
        why = lim[0] if lim else "the tester reached its own limit"
    else:
        return st, h
    if st in ("fail", "warn", "pass", "info"):
        st = "warn"
    return st, "Tester limit: %s · %s" % (why, h)


# ----------------------------------------------------------------------------- store
class ResultStore:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "results")
        os.makedirs(self.dir, exist_ok=True)
        self.index_file = os.path.join(self.dir, "index.json")
        self.lock = threading.Lock()
        self.max_results = MAX_RESULTS
        self.index = self._load_index()

    def _path(self, rid):
        if not ID_RE.match(str(rid)):
            raise ValueError("Unknown result")
        return os.path.join(self.dir, rid + ".json")

    @staticmethod
    def _entry(rec):
        e = {k: rec.get(k) for k in ("id", "kind", "title", "device", "version", "notes", "started", "ended", "host")}
        e.update(status=rec["summary"]["status"], headline=rec["summary"]["headline"],
                 pairs=(rec.get("params") or {}).get("pairs"),
                 metrics=[m for m in rec["summary"].get("metrics", []) if isinstance(m[1], (int, float))][:80])
        return e

    def _load_index(self):
        try:
            with open(self.index_file) as f:
                idx = json.load(f)
            if isinstance(idx, list) and all("metrics" in e for e in idx):   # older index: rebuild below
                return idx
        except Exception:
            pass
        idx = []                                   # rebuild from the result files
        for name in sorted(os.listdir(self.dir)):
            if name.endswith(".json") and name != "index.json":
                try:
                    with open(os.path.join(self.dir, name)) as f:
                        idx.append(self._entry(json.load(f)))
                except Exception:
                    pass
        self._write(self.index_file, idx)
        return idx

    @staticmethod
    def _write(path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f, separators=(",", ":"))
        os.replace(tmp, path)

    def new_id(self):
        base = time.strftime("%Y%m%d-%H%M%S")
        rid, n = base, 1
        while os.path.exists(os.path.join(self.dir, rid + ".json")):
            n += 1
            rid = "%s-%d" % (base, n)
        return rid

    def save(self, rec):
        with self.lock:
            self._write(self._path(rec["id"]), rec)
            self.index = [e for e in self.index if e["id"] != rec["id"]] + [self._entry(rec)]
            self.index.sort(key=lambda e: e["id"])
            while len(self.index) > self.max_results:
                old = self.index.pop(0)
                self._remove_files(old["id"])
            self._write(self.index_file, self.index)

    def list(self):
        """Newest first; each entry says if it was worse or better than the previous test of the same device."""
        last, out = {}, []
        for e in self.index:                               # oldest first
            e = dict(e)
            k = match_key(e)
            prev = last.get(k) if k else None
            if prev:
                ch = compare_metrics(prev["metrics"], e["metrics"])
                e["vs_prev"] = {"id": prev["id"], "worse": len([c for c in ch if c["verdict"] == "worse"]),
                                "better": len([c for c in ch if c["verdict"] == "better"])}
            if k and e.get("status") not in ("error",) and e.get("metrics"):
                last[k] = e
            out.append(e)
        return list(reversed(out))

    def previous(self, rec):
        """The latest earlier result of the same test on the same device, and what changed."""
        e = self._entry(rec)
        k = match_key(e)
        if not k:
            return None
        cands = [x for x in self.index if x["id"] < e["id"] and match_key(x) == k
                 and x.get("status") not in ("error",) and x.get("metrics")]
        if not cands:
            return None
        p = cands[-1]
        ch = compare_metrics(p["metrics"], e["metrics"])
        return {"id": p["id"], "started": p.get("started"), "version": p.get("version") or "", "title": p.get("title"),
                "status": p.get("status"), "changes": ch,
                "worse": [c for c in ch if c["verdict"] == "worse"], "better": [c for c in ch if c["verdict"] == "better"]}

    def last_like(self, kind, title, pairs, device, before_id):
        """The newest earlier result of the same test (kind, settings, port pairs) on the same device name,
        blank matching blank: its samples are drawn behind the live chart as 'last run'."""
        pairs = tuple(pairs or [0])
        for x in reversed(self.index):
            if (x["id"] < before_id and x.get("kind") == kind and x.get("title") == title
                    and tuple(x.get("pairs") or [0]) == pairs and same_device(x.get("device"), device)
                    and x.get("status") not in ("error",)):
                return x
        return None

    def history(self, rid, limit=COMPARE_MAX):
        """The newest runs (at most limit, oldest first) of the same test on the same device as result rid, rid included."""
        e = self._entry(self.get(rid))
        out = [x for x in self.index if x["id"] <= rid and x.get("kind") == e.get("kind") and x.get("title") == e.get("title")
               and tuple(x.get("pairs") or [0]) == tuple(e.get("pairs") or [0]) and same_device(x.get("device"), e.get("device"))
               and x.get("status") not in ("error",)]
        if not any(x["id"] == rid for x in out):
            out.append(e)
        return [x["id"] for x in out[-limit:]]

    # the packet capture after a failed test sits next to the result: <id>.pcap
    def capture_file(self, rid):
        p = self._path(rid)[:-5] + ".pcap"
        return p if os.path.isfile(p) else None

    def save_capture(self, rid, pkts, base):
        import diagcap
        p = self._path(rid)[:-5] + ".pcap"
        diagcap.write_pcap(p, pkts, base)
        return os.path.basename(p)

    def _remove_files(self, rid):
        for ext in (".json", ".pcap"):
            try:
                os.remove(self._path(rid)[:-5] + ext)
            except OSError:
                pass

    def get(self, rid):
        try:
            with open(self._path(rid)) as f:
                return json.load(f)
        except FileNotFoundError:
            raise ValueError("This result does not exist (any more)")

    def update(self, rid, device=None, notes=None, version=None):
        rec = self.get(rid)
        if device is not None:
            rec["device"] = str(device)[:200]
        if version is not None:
            rec["version"] = str(version)[:100]
        if notes is not None:
            rec["notes"] = str(notes)[:5000]
        self.save(rec)
        return self._entry(rec)

    def trim(self):
        """Remove the oldest results beyond max_results; returns how many."""
        n = 0
        with self.lock:
            while len(self.index) > self.max_results:
                old = self.index.pop(0)
                n += 1
                self._remove_files(old["id"])
            if n:
                self._write(self.index_file, self.index)
        return n

    def delete(self, rid):
        with self.lock:
            self._path(rid)                            # checks the id
            self._remove_files(rid)
            self.index = [e for e in self.index if e["id"] != rid]
            self._write(self.index_file, self.index)
