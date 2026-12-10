"""Create clearly labelled sample results for the TRex web UI (devices named DEMO ..., note says so).
Usage on the tester:  sudo python3 demo_data.py add | remove"""
import sys, time, math, random
sys.path.insert(0, "/opt/trex-web")
from results import ResultStore, summarize, title_of, downsample, percentiles
from soak import SoakWatcher
from targets import TargetStore

NOTE = "Sample data, not a real measurement. Delete with: sudo python3 /opt/trex-web/demo_data.py remove"
LINE = 25.0
rnd = random.Random(42)
st = ResultStore("/opt/trex-web/data")
NOW = time.time()


def rid_for(t):
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(t))


def l2pps(size, pct):
    return LINE * 1e9 * pct / 100.0 / (8 * (size + 20))


def bucket(v):
    if v < 10:
        return 0
    m = 10 ** (len(str(int(v))) - 1)
    return int(v // m) * m


def hist_for(avg, spread, n=200000, tail=0.002, tail_x=8):
    h = {}
    for _ in range(4000):
        v = rnd.lognormvariate(math.log(avg), spread)
        if rnd.random() < tail:
            v *= tail_x * rnd.random() + 1
        b = bucket(v)
        h[b] = h.get(b, 0) + n // 4000
    return h


def latency(avg, spread=0.18, tail_x=8):
    h = hist_for(avg, spread, tail_x=tail_x)
    lo = round(avg * 0.62, 1)
    hi = round(max(h) * 1.6 + 9, 1)
    pc = percentiles(h, lo, hi)
    return {"min": lo, "avg": round(avg, 1), "max": hi, "jitter": round(avg * 0.06, 2), "p50": pc.get("50"),
            "p90": pc.get("90"), "p99": pc.get("99"), "p999": pc.get("99.9"),
            "hist": sorted([k, v] for k, v in h.items()), "out_of_order": 0, "dup": 0}


def save(kind, started, dur, params, result, device, version, samples=None, extra=None, request=None):
    rec = {"id": rid_for(started), "kind": kind, "title": title_of(kind, params), "device": device, "version": version,
           "started": started, "ended": started + dur, "params": params, "request": request or dict(params),
           "result": result, "error": None, "stopped_by_user": False, "duration": dur, "notes": NOTE,
           "host": "trex", "mode": "astf" if kind in ("astf", "cpsmax", "concmax") else "stl",
           "ports": [{"port": 0, "cfg": {"ip": "192.168.10.2", "gw": "192.168.10.1"}, "speed": 25, "hw": {"model": "MT27800 Family [ConnectX-5]"}},
                     {"port": 1, "cfg": {"ip": "192.168.20.2", "gw": "192.168.20.1"}, "speed": 25, "hw": {"model": "MT27800 Family [ConnectX-5]"}}],
           "samples": downsample(samples or [])}
    if extra:
        rec.update(extra)
    if kind == "suite":
        rec["summary"] = summarize("suite", params, result)
    else:
        rec["summary"] = summarize(kind, params, result)
    while any(e["id"] == rec["id"] for e in st.index):
        started += 1
        rec["id"] = rid_for(started)
    st.save(rec)
    return rec


# ----------------------------------------------------------------------------- traffic blast
def stl(started, size, pct, direction, dur, rx_ratio, lat_avg, device, version, lost_frac=0.0, tail_x=8):
    dirs = [(0, 1)] if direction == "ab" else [(1, 0)] if direction == "ba" else [(0, 1), (1, 0)]
    avg = 354.0 if size == "imix" else size
    pps_set = l2pps(avg, pct)
    pps = pps_set                                             # TRex sends the set rate; the device may lose some
    ds, samples = [], []
    for tx, rx in dirs:
        sent = int(pps * dur)
        lost = int(sent * lost_frac)
        ds.append({"pair": 0, "from": tx, "to": rx, "sent": sent, "received": sent - lost, "lost": lost,
                   "loss_pct": 100.0 * lost / sent, "sent_bytes": int(sent * avg), "received_bytes": int((sent - lost) * avg),
                   "avg_tx_bps": pps * avg * 8, "avg_rx_bps": pps * (1 - lost_frac) * avg * 8,
                   "avg_tx_pps": pps, "avg_rx_pps": pps * (1 - lost_frac), "latency": latency(lat_avg, tail_x=tail_x)})
    for s in range(1, dur + 1):
        smp = {"t": float(s)}
        for p in (0, 1):
            smp.update({"tx%d" % p: 0.0, "rx%d" % p: 0.0, "txp%d" % p: 0.0, "rxp%d" % p: 0.0, "opk%d" % p: 0, "ipk%d" % p: 0})
        for tx, rx in dirs:
            j = 1 + rnd.uniform(-0.004, 0.004)
            ramp = min(1.0, s / 1.5)
            smp["tx%d" % tx] = pps * avg * 8 * j * ramp
            smp["txp%d" % tx] = pps * j * ramp
            smp["rx%d" % rx] = pps * (1 - lost_frac) * avg * 8 * j * ramp
            smp["rxp%d" % rx] = pps * (1 - lost_frac) * j * ramp
            smp["opk%d" % tx] = int(pps * s)
            smp["ipk%d" % rx] = int(pps * s * (1 - lost_frac))
            smp["lat%d" % tx] = lat_avg * (1 + rnd.uniform(-0.08, 0.08))
        samples.append(smp)
    p = {"direction": direction, "pairs": [0], "frame_size": size, "rate_value": pct, "rate_unit": "percent",
         "mix": [[64, 7], [594, 4], [1518, 1]] if size == "imix" else [[size, 1]], "avg_size": avg, "duration": dur,
         "flows": 100, "latency": True}
    req = {"direction": direction, "frame_size": size, "rate_value": pct, "rate_unit": "percent", "duration": dur, "flows": 100, "latency": True}
    return save("stl", started, dur + 3, p, {"directions": ds}, device, version, samples, request=req)


# ----------------------------------------------------------------------------- packet size sweep
def sweep(started, device, version, cap_pct=None):
    sizes = [64, 128, 256, 512, 1024, 1280, 1518]
    rows = []
    for size in sizes:
        line_gbps = 2 * LINE * size / (size + 20.0)
        rate = 100.0 if not cap_pct else min(100.0, cap_pct.get(size, 100.0))
        tr = [{"rate": 100.0, "loss_pct": 0.0 if rate >= 100 else round(100 - rate, 3), "passed": rate >= 100}]
        if rate < 100:
            lo, hi, r = 0.0, 100.0, 50.0
            for _ in range(7):
                ok = r <= rate
                tr.append({"rate": round(r, 2), "loss_pct": 0.0 if ok else round((r - rate) / r * 100, 3), "passed": ok})
                lo, hi = (r, hi) if ok else (lo, r)
                r = (lo + hi) / 2
            rate = lo
        lat = latency(4.2 + size / 400.0, 0.12)
        rows.append({"size": size, "status": "pass", "trials": tr,
                     "line_mpps": 2 * LINE * 1e9 / (8 * (size + 20)) / 1e6, "line_gbps": line_gbps,
                     "best": {"rate": round(rate, 2), "gbps": line_gbps * rate / 100 * 1e9,
                              "mpps": 2 * l2pps(size, rate) / 1e6, "loss_pct": 0.0, "lat_avg": lat["avg"], "lat_max": lat["max"],
                              "lat_p99": lat["p99"], "per_dir": [{"from": 0, "to": 1, "loss_pct": 0.0, "gbps": line_gbps / 2 * rate / 100 * 1e9},
                                                                  {"from": 1, "to": 0, "loss_pct": 0.0, "gbps": line_gbps / 2 * rate / 100 * 1e9}]}})
    p = {"direction": "both", "pairs": [0], "sizes": sizes, "method": "search", "rate": 100, "trial": 10, "tolerance": 0,
         "precision": 1, "flows": 100, "latency": True, "estimate": 700, "max_steps": 8}
    return save("sweep", started, 640 if cap_pct else 95, p, {"rows": rows}, device, version)


# ----------------------------------------------------------------------------- burst
def burst(started, device, version, switch=False):
    rows = []
    for size, frames, drain in ([(64, 12288, 0.334), (512, 2511, 0.61), (1518, None, 1.0)] if not switch else
                                [(64, None, 1.0), (1518, None, 1.0)]):
        lp = l2pps(size, 100)
        if frames is None:
            cap = int(lp)
            rows.append({"size": size, "line_pps": lp, "cap": cap, "status": "pass", "max_frames": cap, "first_fail": None,
                         "cap_reached": True, "max_ms": 1000.0, "nothing_sent": False,
                         "trials": [{"frames": int(lp * 1e-4) * 2 ** i, "sent": int(lp * 1e-4) * 2 ** i, "lost": 0, "passed": True} for i in range(14)]})
            continue
        n0 = int(lp * 1e-4)
        tr, n = [], n0
        while n <= frames * 2:
            ok = n <= frames
            for r in range(3 if ok else 1):
                tr.append({"frames": n, "sent": n, "lost": 0 if ok else int((n - frames) * 0.9), "passed": ok})
            n *= 2
        rows.append({"size": size, "line_pps": lp, "cap": int(lp), "status": "measured", "max_frames": frames,
                     "first_fail": int(frames * 1.02), "cap_reached": False, "max_ms": round(frames / lp * 1000, 4),
                     "drain_pct": round(drain * 100, 2), "buffer_bytes": int(frames * (1 - drain) * size),
                     "forward_gbps": round(drain * LINE * size / (size + 20.0), 3), "tx_pct": 99.7, "nothing_sent": False, "trials": tr})
    sizes = [r["size"] for r in rows]
    p = {"direction": "ab", "pairs": [0], "sizes": sizes, "repeats": 3, "max_ms": 1000, "precision": 2, "flows": 1, "estimate": 300}
    return save("burst", started, 260, p, {"rows": rows}, device, version)


# ----------------------------------------------------------------------------- realistic traffic
def astf(started, cps, device, version, profile="http", fail_frac=0.0):
    import engine
    dur = 60
    att = int(cps * dur)
    comp = int(att * (1 - fail_frac))
    up, down = cps * 9_800 * 8, cps * 112_000 * 8
    samples = []
    for s in range(1, dur + 1):
        r = min(1.0, s / 3.0) * (1 + rnd.uniform(-0.01, 0.01))
        flows = int(cps * 0.35 * r)
        samples.append({"t": float(s), "tx0": up * r, "rx0": down * r, "tx1": down * r, "rx1": up * r,
                        "txp0": up * r / 8 / 600, "rxp0": down * r / 8 / 1400, "txp1": down * r / 8 / 1400, "rxp1": up * r / 8 / 600,
                        "opk0": 0, "ipk0": 0, "opk1": 0, "ipk1": 0,
                        "cps": cps * r, "flows": flows, "est": flows, "drops": int(att * fail_frac * s / dur)})
    res = {"attempted": att, "completed": comp, "accepted": comp, "dropped": att - comp, "timeouts": int((att - comp) * 0.4),
           "retransmits": int(att * 0.0004 + (att - comp) * 3), "client_bytes": int(up / 8 * dur), "server_bytes": int(down / 8 * dur),
           "avg_up_bps": up, "avg_down_bps": down, "avg_pps": (up / 600 + down / 1400) / 8, "avg_cps": cps * 0.995,
           "peak_flows": int(cps * 0.36),
           "per_pair": [{"pair": 0, "up_bps": up, "down_bps": down, "sent": [att * 6, att * 9], "received": [att * 9, att * 6]}],
           "errors": [] if not fail_frac else [{"side": "client", "name": "Connection attempts that timed out", "count": att - comp}]}
    p = {"profile": profile, "profile_name": engine.ASTF_PROFILES[profile]["name"], "cps": cps, "duration": dur,
         "client_range": "16.0.0.1-16.0.0.255", "server_range": "48.0.0.1-48.0.255.255", "pairs": [0],
         "per_pair": [{"pair": 0, "clients": "16.0.0.1-16.0.0.255", "servers": "48.0.0.1-48.0.255.255"}]}
    req = {"profile": profile, "cps": cps, "duration": dur}
    return save("astf", started, dur + 4, p, res, device, version, samples, request=req)


def cpsmax(started, limit, device, version):
    trials, samples, t = [], [], 0.0
    rate, lo, hi = 1000, None, None
    def run(r):
        nonlocal t
        ok_pct = 100.0 if r <= limit else max(40.0, 100 - (r - limit) / r * 140)
        att = int(r * 10 * (1 if r <= limit * 1.3 else 0.97))
        row = {"cps": r, "attempted": att, "completed": int(att * ok_pct / 100), "success_pct": round(ok_pct, 4),
               "reached_cps": round(att / 10), "drops": int(att * (100 - ok_pct) / 100 * 0.5), "timeouts": 0, "errors": {},
               "tester_limited": False, "passed": ok_pct >= 99.9}
        trials.append(row)
        for s in range(10):
            samples.append({"t": round(t + s + 1, 1), "cps": r * min(1, (s + 1) / 2) * (1 + rnd.uniform(-0.01, 0.01)),
                            "flows": int(r * 0.3), "est": int(r * 0.3), "tx0": 0.0, "rx0": 0.0, "tx1": 0.0, "rx1": 0.0})
        for s in range(6):
            samples.append({"t": round(t + 11 + s, 1), "cps": 0, "flows": 0, "est": 0, "tx0": 0.0, "rx0": 0.0, "tx1": 0.0, "rx1": 0.0})
        t += 16
        return row["passed"]
    while True:
        if run(rate):
            lo = rate
            rate *= 2
        else:
            hi = rate
            break
    while (hi - lo) / hi > 0.05:
        mid = (lo + hi) // 2
        if run(mid):
            lo = mid
        else:
            hi = mid
    p = {"pairs": [0], "start_cps": 1000, "max_cps": 1000000, "trial": 10, "success_pct": 99.9, "precision": 5,
         "client_range": "16.0.0.1-16.0.0.255", "server_range": "48.0.0.1-48.0.255.255",
         "per_pair": [{"pair": 0, "clients": "16.0.0.1-16.0.0.255", "servers": "48.0.0.1-48.0.255.255"}], "estimate": 300}
    res = {"best_cps": lo, "first_fail": hi, "limited_by": "device", "trials": trials}
    return save("cpsmax", started, int(t), p, res, device, version, samples)


def concmax(started, peak, device, version, target=1000000):
    ramp, hold = 60, 30
    rate = target / ramp
    samples, fail_t = [], None
    for s in range(1, ramp + hold + 1):
        est = min(peak, rate * min(s, ramp)) * (1 if s < ramp else 1 - (s - ramp) * 0.0004)
        if est >= peak and fail_t is None and peak < target:
            fail_t = s
        samples.append({"t": float(s), "est": int(est), "flows": int(est), "cps": rate if s <= ramp else 0,
                        "att": int(rate * min(s, ramp)), "conn": int(est), "drops": 0, "tx0": 0.0, "rx0": 0.0, "tx1": 0.0, "rx1": 0.0})
    p = {"pairs": [0], "target": target, "ramp": ramp, "hold": hold, "rate": round(rate),
         "client_range": "16.0.0.1-16.0.0.255", "server_range": "48.0.0.1-48.0.255.255",
         "per_pair": [{"pair": 0, "clients": "16.0.0.1-16.0.0.255", "servers": "48.0.0.1-48.0.255.255"}]}
    res = {"peak_open": int(peak), "target": target, "attempted": target, "completed": int(peak), "drops": int(target - peak) // 3,
           "timeouts": int(target - peak) // 2, "errors": {}, "fail_at": {"t": fail_t, "est": int(peak)} if fail_t else None,
           "tester_limited": False, "limited_by": "device" if peak < target * 0.99 else "target"}
    return save("concmax", started, ramp + hold + 5, p, res, device, version, samples)


# ----------------------------------------------------------------------------- long test
def soak(started, hours, device, version, problems):
    secs = int(hours * 3600)
    size, pct = "imix", 60
    pps = l2pps(354, pct)
    w = SoakWatcher("packets", {"loss_pct": 0, "lat_us": 60, "conn_ok_pct": 99.9})
    sent = recv = ldrop = 0
    for s in range(0, secs + 1):
        t = started + s
        lost_now = 0
        lat = 18 + rnd.uniform(-1.5, 1.5)
        link_down = False
        for kind, a, b in problems:
            if a <= s < b:
                if kind == "loss":
                    lost_now = int(pps * 0.004)
                    lat = 85 + rnd.uniform(-10, 10)
                elif kind == "link":
                    link_down = True
        if link_down:
            sent += pps
            lost_now = pps
        else:
            sent += pps
        recv += pps - lost_now
        if lost_now:
            ldrop += 1
        w.on_second({"t": t, "sent": sent, "recv": recv - int(pps * 30e-6), "ldrop": ldrop, "tx_bps": pps * 354 * 8,
                     "rx_bps": (pps - lost_now) * 354 * 8, "tx_pps": pps, "rx_pps": pps - lost_now, "lat": lat, "lat_max": lat * 2.4})
        if s % 5 == 0:
            w.on_link(1, not link_down, t)
    w.finish()
    sm = w.summary()
    lat = latency(18.4, 0.1, tail_x=6)
    ds = [{"pair": 0, "from": 0, "to": 1, "sent": int(sent), "received": int(recv), "lost": int(sent - recv),
           "loss_pct": 100.0 * (sent - recv) / sent, "sent_bytes": int(sent * 354), "received_bytes": int(recv * 354),
           "avg_tx_bps": pps * 354 * 8, "avg_rx_bps": sm["avg_rx_bps"], "avg_tx_pps": pps, "avg_rx_pps": sm["avg_rx_pps"], "latency": lat}]
    limits = {"loss_pct": 0.0, "lat_us": 60, "conn_ok_pct": 99.9}
    p = {"direction": "ab", "pairs": [0], "frame_size": "imix", "rate_value": pct, "rate_unit": "percent",
         "mix": [[64, 7], [594, 4], [1518, 1]], "avg_size": 354.0, "duration": secs, "flows": 100, "latency": True,
         "traffic": "packets", "hours": hours, "limits": limits}
    req = {"traffic": "packets", "hours": hours, "frame_size": "imix", "rate_value": pct, "rate_unit": "percent", "direction": "ab", "lat_us": 60}
    return save("soak", started, secs + 5, p, {"directions": ds, "soak": sm}, device, version,
                extra={"soak": {"minutes": w.minutes, "events": w.events, "limits": limits}}, request=req)


# ----------------------------------------------------------------------------- suite
def suite_quick(started, device, version, imix_loss=0.0):
    steps, t = [], started
    defs = [("Small packets (64 B) at 10 % of the line", 64, 10), ("Large packets (1518 B) at 50 % of the line", 1518, 50),
            ("Mixed sizes (IMIX) at 50 % of the line", "imix", 50)]
    for name, size, pct in defs:
        lf = imix_loss if size == "imix" else 0.0
        r = stl(t, size, pct, "both", 20, 1.0, 9.5 if size != 1518 else 12.0, "__tmp__", "", lost_frac=lf)
        st.delete(r["id"])
        steps.append({"name": name, "kind": "stl", "params": r["params"], "status": r["summary"]["status"], "result": r["result"],
                      "error": None, "summary": r["summary"], "duration": 20, "samples": r["samples"]})
        t += 30
    r = astf(t, 100, "__tmp__", "")
    st.delete(r["id"])
    steps.append({"name": "Web connections, 100 per second", "kind": "astf", "params": r["params"], "status": r["summary"]["status"],
                  "result": r["result"], "error": None, "summary": r["summary"], "duration": 30, "samples": r["samples"]})
    p = {"suite": "quick", "suite_name": "Quick health check", "pairs": [0], "direction": "both", "expect_gbps": None,
         "expect_cps": None, "jumbo": False, "max_loss_pct": 0.0, "steps": [s["name"] for s in steps]}
    return save("suite", started, 160, p, {"steps": steps}, device, version, request={"suite": "quick", "direction": "both"})


# ----------------------------------------------------------------------------- the story
def add():
    D = 86400
    day = lambda n, h, m=0: time.mktime(time.localtime(NOW - n * D)[:3] + (h, m, 0, 0, 0, -1))
    fw, sw, lab = "DEMO FW-01", "DEMO SW-CORE-1", "DEMO RTR-LAB"
    # firewall: firmware 7.4.1 for 12 days, then 7.4.2 (worse at small packets)
    for n in (13, 11, 10, 8, 6, 4, 3):
        stl(day(n, 2, 0), 64, 50, "ab", 60, 0.998, 14.8 + rnd.uniform(-0.6, 0.6), fw, "7.4.1")
    for n in (2, 1, 0):
        stl(day(n, 2, 0), 64, 50, "ab", 60, 1.0, 24.0 + rnd.uniform(-1, 1), fw, "7.4.2", lost_frac=0.0021, tail_x=14)
    for n in (12, 5):
        stl(day(n, 10, 15), "imix", 80, "both", 60, 1.0, 16.2, fw, "7.4.1")
    stl(day(1, 10, 20), "imix", 80, "both", 60, 1.0, 17.1, fw, "7.4.2")
    for n, c in ((12, 48000), (6, 49500), (1, 41000)):
        astf(day(n, 11, 0), 20000, fw, "7.4.1" if n > 2 else "7.4.2")
        cpsmax(day(n, 11, 30), c, fw, "7.4.1" if n > 2 else "7.4.2")
    concmax(day(9, 14, 0), 742000, fw, "7.4.1")
    concmax(day(1, 14, 0), 738500, fw, "7.4.2")
    burst(day(7, 15, 0), fw, "7.4.1")
    sweep(day(7, 16, 0), fw, "7.4.1", cap_pct={64: 47.5, 128: 71.0, 256: 96.0})
    suite_quick(day(4, 9, 0), fw, "7.4.1")
    suite_quick(day(0, 9, 0), fw, "7.4.2", imix_loss=0.00003)
    soak(day(5, 18, 0), 8, fw, "7.4.1", problems=[("loss", 3 * 3600 + 600, 3 * 3600 + 780), ("link", 6 * 3600, 6 * 3600 + 25)])
    astf(day(2, 13, 0), 20000, fw, "7.4.2", profile="mix", fail_frac=0.0)
    # core switch: line rate everywhere
    for n in (9, 2):
        sweep(day(n, 21, 0), sw, "NX-OS 10.3(4a)")
    for n in (9, 6, 2):
        stl(day(n, 22, 0), 1518, 100, "both", 120, 1.0, 2.9 + rnd.uniform(-0.1, 0.1), sw, "NX-OS 10.3(4a)")
    burst(day(6, 21, 30), sw, "NX-OS 10.3(4a)", switch=True)
    soak(day(3, 20, 0), 12, sw, "NX-OS 10.3(4a)", problems=[])
    # lab router: one failing quick check
    suite_quick(day(10, 13, 0), lab, "", imix_loss=0.012)
    stl(day(10, 13, 30), "imix", 30, "both", 30, 1.0, 31.0, lab, "")
    add_targets()
    print("added; %d results in total now" % len(st.index))


def add_targets():
    ts = TargetStore("/opt/trex-web/data")
    def title(dev, kind, start):
        return next(e["title"] for e in st.index if e["device"] == dev and e["kind"] == kind and e["title"].startswith(start))
    fw, sw = "DEMO FW-01", "DEMO SW-CORE-1"
    for dev, kind, start, label, op, value, unit in (
            (fw, "stl", "Traffic blast: 64 B", "Packets lost", "max", 0.001, "%"),
            (fw, "stl", "Traffic blast: 64 B", "Throughput received", "min", 9.0, "Gbit/s"),
            (fw, "stl", "Traffic blast: IMIX", "Throughput received", "min", 35, "Gbit/s"),
            (fw, "cpsmax", "Connection limit", "Most new connections per second", "min", 45000, "conn/s"),
            (fw, "concmax", "Connection limit", "Most open connections at once", "min", 700000, "connections"),
            (fw, None, None, "Average delay", "max", 20, "µs"),
            (sw, "stl", "Traffic blast: 1518 B", "Throughput received", "min", 49, "Gbit/s"),
            (sw, None, None, "Packets lost", "max", 0, "%")):
        ts.save({"device": dev, "label": label, "op": op, "value": value, "unit": unit, "this_test": bool(kind),
                 "kind": kind or "", "title": title(dev, kind, start) if kind else ""})


def remove():
    ids = []
    for e in list(st.index):
        try:
            rec = st.get(e["id"])
        except Exception:
            continue
        if (rec.get("notes") or "").startswith("Sample data") or str(rec.get("device") or "").startswith("DEMO "):
            st.delete(e["id"])
            ids.append(e["id"])
    ts = TargetStore("/opt/trex-web/data")
    gone = [t["id"] for t in ts.list() if t["device"].startswith("DEMO ")]
    for t in gone:
        ts.delete(t)
    print("removed %d sample results and %d sample targets" % (len(ids), len(gone)))


if __name__ == "__main__":
    {"add": add, "remove": remove, "targets": add_targets}[sys.argv[1] if len(sys.argv) > 1 else "add"]()
