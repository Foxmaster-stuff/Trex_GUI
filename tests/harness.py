"""
Shared setup for the tests.

- Uses the real TRex client and scapy when TRex is installed (on a tester), else small stand-ins (tests/stubs),
  so the tests run on any machine with Python 3.
- Everything writes to a temporary data folder; the real /opt/trex-web/data and /etc/trex_cfg.yaml are never touched.
- The engine is the real Engine class, but it never starts TRex or systemctl: its background threads are not started
  and running a test is replaced by `fake_run`, which "finishes" a test instantly with a made-up result.
"""
import json
import os
import re
import shutil
import sys
import tempfile
import struct
import ipaddress
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
WEB = os.path.join(ROOT, "web")


def _find_trex():
    """The TRex the tester uses: $TREX_DIR, /opt/trex/current, or the newest /opt/trex/v*."""
    if os.environ.get("TREX_DIR"):
        return os.environ["TREX_DIR"]
    if os.path.isdir("/opt/trex/current"):
        return "/opt/trex/current"
    import glob
    found = sorted(glob.glob("/opt/trex/v*/automation"), key=lambda p: [int(x) for x in re.findall(r"\d+", p)])
    return os.path.dirname(found[-1]) if found else "/opt/trex/current"


TREX_DIR = _find_trex()
os.environ["TREX_DIR"] = TREX_DIR                  # the engine imports TRex from here too
REAL_TREX = os.path.isdir(os.path.join(TREX_DIR, "automation/trex_control_plane/interactive/trex"))

TMP = tempfile.mkdtemp(prefix="trexweb-test-")
DATA = os.path.join(TMP, "data")
os.makedirs(DATA)
CFG = os.path.join(TMP, "trex_cfg.yaml")
with open(CFG, "w") as f:
    f.write("- port_limit: 2\n  version: 2\n  interfaces: ['07:00.0', '08:00.0']\n  port_bandwidth_gb: 25\n")
os.environ["TREX_CFG"] = CFG
os.environ["TREX_WEB_DATA"] = DATA
if not REAL_TREX:
    sys.path.insert(0, os.path.join(HERE, "stubs"))
sys.path.insert(0, WEB)

import engine as E  # noqa: E402
import results  # noqa: E402

PASSWORD = "test-pass-1"


def cleanup():
    shutil.rmtree(TMP, ignore_errors=True)


def fake_result(kind, plan):
    """A plausible finished result for a plan, so saving, summaries and reports can be exercised."""
    lat = {"min": 5, "avg": 9.5, "max": 40, "jitter": 1.2, "p50": 9, "p90": 12, "p99": 18, "p999": 30,
           "hist": [[10, 900], [20, 90], [40, 10]], "out_of_order": 0, "dup": 0}
    dirs = plan.get("dirs") or [(0, 1)]

    def d(tx, rx, lost=0):
        return {"pair": tx // 2, "from": tx, "to": rx, "sent": 1000000, "received": 1000000 - lost, "lost": lost,
                "loss_pct": lost / 1e4, "avg_tx_bps": 2e9, "avg_rx_bps": 2e9, "avg_tx_pps": 1e5, "avg_rx_pps": 1e5,
                "sent_bytes": 1, "received_bytes": 1, "latency": dict(lat)}
    if kind in ("stl", "qos"):
        r = {"directions": [d(tx, rx) for tx, rx in dirs],
             "tester": {"cpu_peak": 20, "rxcpu_peak": 5, "tx_ratio": 1.0, "notes": [], "limited": False}}
        if kind == "qos":
            r["directions"] = [d(tx, rx, 5000) for tx, rx in dirs]
            r["classes"] = [{"name": c["name"], "dscp": c["dscp"], "priority": c["priority"], "size": c["size"], "rate": c["rate"],
                             "avg_size": c["avg_size"], "per_dir": [{"from": tx, "to": rx, "sample_sent": 1000,
                                                                     "sample_lost": 0 if c["priority"] else 50,
                                                                     "loss_pct": 0.0 if c["priority"] else 5.0,
                                                                     "latency": dict(lat), "rate_gbps": 1} for tx, rx in dirs]}
                            for c in plan["classes"]]
        return r
    if kind == "replay":
        n = plan["summary"]["packets"] * plan["repeat"]
        return {"directions": [{k: v for k, v in dict(d(tx, rx), sent=n, received=n, expected=n).items() if k != "latency"}
                               for tx, rx in dirs],
                "prep": {"a": n, "b": n, "skipped": {"not_ip": 1, "unsupported": 0, "too_big": 0}, "cut": 0},
                "loops": plan["repeat"], "send_seconds": 2.0,
                "tester": {"cpu_peak": 20, "rxcpu_peak": 5, "tx_ratio": None, "notes": [], "limited": False}}
    if kind == "failover":
        return {"pps": plan["pps"], "windows": [{"from": tx, "to": rx, "start": 12.0, "end": 13.0, "lost": 30000, "ms": 300.0} for tx, rx in dirs],
                "directions": [dict(d(tx, rx, 30000), outage_ms=300.0, extra=0, warm_lost=0, recovered=True,
                                    windows=[{"from": tx, "start": 12.0, "end": 13.0, "ms": 300.0}]) for tx, rx in dirs]}
    if kind == "sweep":
        return {"rows": [{"size": s, "status": "pass", "trials": [{"rate": 100, "loss_pct": 0, "passed": True}],
                          "best": {"rate": 100, "gbps": 2e10, "mpps": 10, "loss_pct": 0, "lat_avg": 9, "lat_max": 40, "lat_p99": 18,
                                   "per_dir": []}, "line_gbps": 25 * s / (s + 20.0), "line_mpps": 10} for s in plan["sizes"]],
                "tester": None}
    if kind == "burst":
        return {"rows": [{"size": s, "status": "measured", "line_pps": 1e7, "cap": 10 ** 7, "max_frames": 5000, "first_fail": 5200,
                          "cap_reached": False, "max_ms": 0.5, "trials": [{"frames": 5000, "sent": 5000, "lost": 0, "passed": True}],
                          "drain_pct": 40, "buffer_bytes": 100000, "forward_gbps": 10, "tx_pct": 99.9} for s in plan["sizes"]]}
    if kind == "rfc2544":
        sw = fake_result("sweep", plan["sweep"])
        if plan.get("confirm"):
            for i, row in enumerate(sw["rows"]):
                ok = i != 1                                  # the second size never holds for the full check
                row["confirm"] = {"secs": plan["confirm"], "ok": ok,
                                  "tries": [{"rate": 100, "loss_pct": 0 if ok else 0.1, "tester": False}]}
                if not ok:
                    row["status"] = "unconfirmed"
        return {"throughput": sw["rows"],
                "latency": [{"size": s, "throughput_rate": 100, "points": [dict(lat, load=l, rate=l, loss_pct=0, gbps=1, mpps=1, tester=False)
                                                                            for l in plan["loads"]]} for s in plan["sweep"]["sizes"]],
                "frameloss": [{"size": s, "points": [{"rate": 100, "loss_pct": 0}, {"rate": 90, "loss_pct": 0}]} for s in plan["sweep"]["sizes"]],
                "b2b": fake_result("burst", plan["burst"])["rows"] if plan.get("burst") else [], "tester": None}
    if kind == "astf":
        import realtraffic
        apps = plan.get("apps") or ["web"]
        shares = realtraffic.app_shares(plan["caps"]) if plan.get("caps") else {a: 100.0 / len(apps) for a in apps}
        tg = {}
        for a in apps:
            n = int(10000 * shares.get(a, 0) / 100)
            ok = int(n * (1 - FAKE_APP_FAIL.get(a, 0) / 100.0))
            udp = a in ("dns", "voice", "video")
            tg[a] = {"client": {"udps_connects": n} if udp else {"tcps_connattempt": n, "tcps_connects": ok, "tcps_sndbyte": n * 400},
                     "server": {"udps_accepts": ok} if udp else {"tcps_sndbyte": n * 4000, "tcps_rcvbyte": n * 400}}
            if not udp:
                tg[a]["client"]["tcps_rcvbyte"] = n * 4000
        rows = realtraffic.per_app(tg, apps, plan["duration"])
        att, comp = sum(x["tried"] for x in rows), sum(x["worked"] for x in rows)
        return {"attempted": att, "completed": comp, "dropped": 0, "avg_cps": plan.get("cps", 1000), "avg_up_bps": 1e8, "avg_down_bps": 1e9,
                "peak_flows": 500, "retransmits": 0, "errors": [], "apps": rows}
    return {}


FAKE_APP_FAIL = {}                      # realistic traffic: application -> % of its connections that fail


FAKE_DEVICE = {"police": True, "loss_pct": 0.0, "delay_us": 8.0, "outage_s": 0}
# GTP-U runs: a device that forwards up to max_pct % of the line and keeps up to max_tunnels tunnels; block: nothing through
FAKE_GTP = {"max_pct": 80.0, "max_tunnels": 200000, "block": False,
            # MTU test: the path's IPv4 MTU and what the device does with bigger packets (outer / inner / icmp / dropped);
            # fragmented traffic gets through up to frag_pct % of the line
            "mtu": 1500, "too_big": "outer", "frag_pct": 40.0}
FAKE_GTP_DEFAULT = dict(FAKE_GTP)


def fake_stl_trial(self, plan, t, t_offset=0.0):
    """Stands in for Engine._stl_trial in Y.1564 runs: a device that forwards everything up to each service's
    CIR+EIR (or everything, with FAKE_DEVICE["police"] False), losing FAKE_DEVICE["loss_pct"] %."""
    secs, cls = plan["duration"], plan.get("classes") or []
    lat = {"min": FAKE_DEVICE["delay_us"] - 2, "avg": FAKE_DEVICE["delay_us"], "max": FAKE_DEVICE["delay_us"] + 20,
           "jitter": 1.0, "p50": 8, "p90": 9, "p99": FAKE_DEVICE["delay_us"] + 4, "p999": FAKE_DEVICE["delay_us"] + 6,
           "hist": [], "out_of_order": 0, "dup": 0}
    keep = 1 - FAKE_DEVICE["loss_pct"] / 100.0
    g = (plan.get("pkt") or {}).get("gtp")
    if g:
        size = plan["mix"][0][0]
        pct = max(pps * 8 * (size + 20) / (self._line_gbps(tx) * 1e9) * 100 for tx, (_, pps) in plan["streams"].items())
        keep = 0.0 if FAKE_GTP["block"] else 0.9 if pct > FAKE_GTP["max_pct"] + 1e-9 or g["tunnels"] > FAKE_GTP["max_tunnels"] else 1.0
        if size - 18 > FAKE_GTP["mtu"]:                       # the MTU test's speed part: fragmented into 2 pieces
            keep = 0.0 if FAKE_GTP["too_big"] in ("icmp", "dropped") else 2.0 if pct <= FAKE_GTP["frag_pct"] + 1e-9 else 1.5
        self.fake_gtp_trials = getattr(self, "fake_gtp_trials", []) + [(size, round(pct, 3), g["tunnels"], g["setup"])]
    n6 = (plan.get("pkt") or {}).get("nat64")
    if n6:
        size = plan["mix"][0][0]
        pct = max(pps * 8 * (size + 20) / (self._line_gbps(tx) * 1e9) * 100 for tx, (_, pps) in plan["streams"].items())
        keep = 0.0 if FAKE_NAT["block"] else 0.9 if pct > FAKE_NAT["max_pct"] + 1e-9 or n6["n"] > FAKE_NAT["max_sessions"] else 1.0
        self.fake_nat_trials = getattr(self, "fake_nat_trials", []) + [(size, round(pct, 3), n6["n"], sorted(plan["streams"]),
                                                                        len(n6.get("map") or []))]
    ov = (plan.get("pkt") or {}).get("ovl")
    if ov:
        size = plan["mix"][0][0]
        pct = max(pps * 8 * (size + 20) / (self._line_gbps(tx) * 1e9) * 100 for tx, (_, pps) in plan["streams"].items())
        keep = 0.0 if ov["type"] in FAKE_OVL["block"] else 0.9 if pct > FAKE_OVL["max_pct"] + 1e-9 or ov["n"] > FAKE_OVL["max_tunnels"] else 1.0
        self.fake_ovl_trials = getattr(self, "fake_ovl_trials", []) + [(size, round(pct, 3), ov["n"], ov["type"])]
    res = {"directions": [], "classes": [], "tester": {"cpu_peak": 20, "rxcpu_peak": 5, "tx_ratio": 1.0, "notes": [], "limited": False}}
    for tx, (rx, pps) in plan["streams"].items():
        sent = int(pps * secs)
        got = sent
        if FAKE_DEVICE["police"] and len(cls) == 1:
            got = min(sent, int(self._y_pps(cls[0], cls[0]["cir"] + cls[0]["eir"]) * secs))
        got = int(got * keep)
        res["directions"].append({"pair": tx // 2, "from": tx, "to": rx, "sent": sent, "received": got, "lost": sent - got,
                                  "loss_pct": 100.0 * (sent - got) / sent if sent else 0.0, "avg_tx_bps": 1, "avg_rx_bps": 1,
                                  "avg_tx_pps": pps, "avg_rx_pps": pps, "sent_bytes": 1, "received_bytes": 1})
        if g and plan.get("latency"):
            res["directions"][-1]["latency"] = dict(lat)
    for ci, c in enumerate(cls):
        res["classes"].append({"name": c["name"], "dscp": c["dscp"], "priority": True, "size": c["size"], "rate": c["rate"],
                               "avg_size": c["avg_size"], "per_dir": [{"from": tx, "to": rx, "sample_sent": 1000,
                                                                       "sample_lost": int(1000 * (1 - keep)),
                                                                       "loss_pct": 100 * (1 - keep), "latency": dict(lat), "rate_gbps": 1}
                                                                      for tx, (rx, _) in plan["streams"].items()]})
    if plan.get("pg_hook"):                     # one call per second, like the sample loop
        n = {}
        for sec in range(int(secs)):
            down = sec < FAKE_DEVICE["outage_s"]
            fs = {}
            for ci in range(len(cls)):
                for tx in plan["streams"]:
                    pg = E.QOS_PG_BASE + 8 * tx + ci
                    a, b = n.get(pg, (0, 0))
                    n[pg] = (a + 100, b + (0 if down else 100))
                    fs[pg] = {"tx_pkts": {"total": n[pg][0]}, "rx_pkts": {"total": n[pg][1]}}
            plan["pg_hook"]({"flow_stats": fs})
    return res


def _frag(ip, mtu):
    """Split an IPv4 packet (bytes) into fragments of at most mtu bytes, like a router does."""
    import gtpmtu, struct, socket
    hdr, data = ip[:20], ip[20:]
    ident = struct.unpack("!H", hdr[4:6])[0]
    src, dst = socket.inet_ntoa(hdr[12:16]), socket.inet_ntoa(hdr[16:20])
    step = (mtu - 20) // 8 * 8
    out = []
    for off in range(0, len(data), step):
        out.append(gtpmtu.ipv4(src, dst, data[off:off + step], ident, proto=hdr[9], frag=off // 8, mf=off + step < len(data)))
    return out


def fake_probe_capture(self, plan, probes):
    """Stands in for Engine._probe_capture: a device whose path MTU is FAKE_GTP["mtu"] (IPv4 bytes). In the UPF setup it
    puts the plain downlink packets into tunnels first. Bigger packets: FAKE_GTP["too_big"]."""
    import gtpmtu, gtpu, socket
    mtu, how, pkts = FAKE_GTP["mtu"], FAKE_GTP["too_big"], []
    g = plan["gtp"]
    for f in probes:
        b = f["bytes"]
        ip = b[14:]
        upf = g["setup"] == "upf"
        if upf:                                         # the UPF: tunnel towards port A's address
            outer_src, outer_dst = g["upf"], self.port_cfg[f["rx"]]["ip"]
            wrap = lambda inner: gtpmtu.ipv4(outer_src, outer_dst, gtpmtu.udp(2152, 2152, gtpu.header(9, len(inner)) + inner), 4242)
        out = []
        if len(ip) + (gtpu.OVERHEAD if upf else 0) <= mtu:
            out = [wrap(ip) if upf else ip]
        elif how == "outer":
            out = _frag(wrap(ip) if upf else ip, mtu)
        elif how == "inner":
            inner = ip if upf else ip[gtpu.OVERHEAD:]
            pieces = _frag(inner, mtu - gtpu.OVERHEAD)
            if upf:
                out = [wrap(x) for x in pieces]
            else:
                src, dst = socket.inet_ntoa(ip[12:16]), socket.inet_ntoa(ip[16:20])
                out = [gtpmtu.ipv4(src, dst, gtpmtu.udp(2152, 2152, gtpu.header(1, len(x)) + x), 77) for x in pieces]
        elif how == "icmp":
            quote = ip[:28]
            icmp = bytes([3, 4, 0, 0, 0, 0]) + (mtu).to_bytes(2, "big") + quote
            icmp = icmp[:2] + gtpmtu.checksum(icmp).to_bytes(2, "big") + icmp[4:]
            for _ in range(gtpmtu.COPIES):
                pkts.append({"binary": b"\0" * 12 + b"\x08\x00" + gtpmtu.ipv4("10.9.9.9", self.port_cfg[f["tx"]]["ip"], icmp, 1, proto=1),
                             "port": f["tx"], "origin": "RX", "ts": 0.0})
        for _ in range(gtpmtu.COPIES):
            for x in out:
                pkts.append({"binary": b"\0" * 12 + b"\x08\x00" + x, "port": f["rx"], "origin": "RX", "ts": 0.0})
    self.fake_probe_rounds = getattr(self, "fake_probe_rounds", 0) + 1
    return pkts, 0.0


FAKE_SWITCH = {"capacity": 30000, "rate": 200000, "floods": True, "forgets": True}


# a simulated switch for the VLAN separation test: two trunk ports carrying `carry`, untagged frames go to VLAN
# `native`, which leaves the other port untagged; `leak` moves frames from one VLAN to another; `drop` loses frames.
FAKE_VLAN_SWITCH = {"carry": {10, 20, 1}, "native": 1, "leak": {}, "drop": 0}


def fake_vlan_capture(self, plan, fr):
    import vlantest
    sw, pkts = FAKE_VLAN_SWITCH, []
    if self._stop_req.is_set():
        raise E._Stopped()
    for f in fr:
        tags = list(f["tags"])
        vlan = tags.pop(0) if tags else sw["native"]          # the outer tag decides the VLAN
        if vlan not in sw["carry"]:
            continue
        vlan = sw["leak"].get(vlan, vlan)
        out = tags if vlan == sw["native"] else [vlan] + tags  # the native VLAN leaves untagged
        b = f["bytes"]
        src = ":".join("%02x" % x for x in b[6:12])
        dst = ":".join("%02x" % x for x in b[0:6])
        m = vlantest.mark_of(b)
        nb = vlantest.frame(src, dst, out, m[0], m[1], m[2], "198.18.%d.1" % f["tx"], "198.18.%d.1" % f["rx"])
        pkts += [{"binary": nb, "port": f["rx"], "origin": "RX", "ts": 1.0}] * (E.VLAN_COPIES - sw["drop"])
    return pkts, time.time()


def fake_mac_learn(self, plan, tag, n, pps):
    """A switch with FAKE_SWITCH["capacity"] table entries that learns at most FAKE_SWITCH["rate"] addresses/s."""
    got = n if pps <= FAKE_SWITCH["rate"] else int(n * FAKE_SWITCH["rate"] / float(pps))
    self.fake_known = min(FAKE_SWITCH["capacity"], max(self.fake_known, got))
    return n


def fake_mac_probe(self, plan, tag, n):
    if not FAKE_SWITCH["floods"]:
        return n, 0
    return n, n - min(n, self.fake_known)


def fake_mac_pause(self, secs):
    if self._stop_req.is_set():
        raise E._Stopped()
    self.fake_paused = getattr(self, "fake_paused", 0) + secs
    if FAKE_SWITCH["forgets"] and secs >= 5:          # the aging time has passed
        self.fake_known = 0


def fake_run(self, kind, plan):
    """Stands in for Engine._run: finishes the test at once with fake_result, then saves it like a real run."""
    t = self.test
    try:
        t["phase"] = "running"
        if kind in ("y1564", "mac", "vlan", "gtpu", "gtpmtu", "routing", "rfc9411", "nat64", "overlay", "emu"):    # the real runners, over a simulated device
            try:
                {"y1564": self._run_y1564, "mac": self._run_mac, "vlan": self._run_vlan, "gtpu": self._run_gtpu,
                 "gtpmtu": self._run_gtpmtu, "routing": self._run_routing, "rfc9411": self._run_rfc9411,
                 "nat64": self._run_nat64, "overlay": self._run_overlay, "emu": self._run_emu}[kind](plan, t)
            except Exception as ex:             # as Engine._run does
                t["error"], t["phase"] = str(ex), "failed"
            self._set("ready", "Ready")
            return
        t["result"] = fake_result(kind, plan)
        # the real runners also keep live progress in the test (the page reads it)
        if kind == "sweep":
            t["sweep"] = {"rows": t["result"]["rows"], "current": None}
        elif kind == "burst":
            t["burst"] = {"rows": t["result"]["rows"], "current": None}
        elif kind == "rfc2544":
            t["sweep"] = {"rows": t["result"]["throughput"], "current": None}
            t["rfc"] = {"phase": "done", "phases": ["throughput", "latency", "frameloss", "b2b"], "latency": t["result"]["latency"],
                        "frameloss": t["result"]["frameloss"], "current": None}
        elif kind == "replay":
            t["replay"] = {"stage": "done", "prepared": plan["summary"]["packets"], "loop": plan["repeat"], "repeat": plan["repeat"]}
        elif kind == "failover":
            t["failover"] = {"stage": "trigger", "warmup": plan["warmup"], "outage_ms": {}, "warm_lost": {}, "windows": t["result"]["windows"]}
        t["phase"] = "done"
        self._set("ready", "Ready")
    finally:
        self._finish(t)


# ----------------------------------------------------------------------------- a simulated router for the routing tests
FAKE_ROUTER = {"rate": 20000.0,        # routes installed in the forwarding table per second
               "fib": 150000,          # forwarding table size: routes beyond it are learned, never forwarded
               "max_prefix": None,     # BGP: the session drops when more routes than this are announced
               "react": 0.2,           # seconds until the router acts on a withdraw / closed session
               "reconnect": 6.0,       # seconds until a silent primary's session is back once it reappears
               "established": True,    # False: BGP never comes up
               "accept": True}         # False: the session is up but the routes are not used
FAKE_ROUTER.update(churn_dip=0.0,        # share of the stable prefixes' traffic lost for 0.5 s after each flap
                   flap_drop=None)       # the BGP session drops after this many flap updates (e.g. damping / CPU)
FAKE_ROUTER_DEFAULT = dict(FAKE_ROUTER)


class FakeRouter:
    """The router under test, on a virtual clock. It moves prefixes to their best path one by one, in order, at
    FAKE_ROUTER["rate"] per second (installing, removing and repointing alike). The traffic goes to every prefix
    evenly, so the share arriving at a port is the share of prefixes pointing there. Like a real router it keeps
    sending to the old next hop until it has moved a prefix, so the tester still receives that traffic."""

    def __init__(self, plan):
        self.plan, self.g, self.t = plan, plan["g"], 0.0
        self.n_traffic, self.tx, self.rx = 0, 0.0, {plan["a"]: 0.0, plan["b"]: 0.0}
        self.routes = {"primary": None, "backup": None}       # routes announced per peer (None: no session)
        self.present = {"primary": True, "backup": self.g["test"] == "converge"}
        self.cur = 0.0                                        # prefixes [0, cur) go the primary way
        self.lost_at, self.back_at = None, None               # the primary stops / starts counting at these times
        self.configs = []
        self.flap, self.flap_updates, self.dip_until = None, 0, -1.0

    def _usable(self, who):
        n = self.routes[who]
        if n is None or not FAKE_ROUTER["accept"] or not FAKE_ROUTER["established"]:
            return 0
        if FAKE_ROUTER["max_prefix"] is not None and n > FAKE_ROUTER["max_prefix"]:
            return 0
        if who == "primary" and ((self.lost_at is not None and self.t >= self.lost_at) or (self.back_at is not None and self.t < self.back_at)):
            return 0
        return min(n, FAKE_ROUTER["fib"])

    def advance(self, dt):
        while dt > 1e-9:
            d = min(0.05, dt)
            want = self._usable("primary")
            mv = FAKE_ROUTER["rate"] * d
            self.cur = min(want, self.cur + mv) if self.cur < want else max(want, self.cur - mv)
            if self.n_traffic:
                pk = self.g["pps"] * d
                self.tx += pk
                via_p = min(self.cur, self.n_traffic)
                via_b = max(0.0, min(self._usable("backup"), self.n_traffic) - via_p)
                keep = 1.0 - (FAKE_ROUTER["churn_dip"] if self.t < self.dip_until else 0.0)
                self.rx[self.plan["b"]] += pk * via_p / self.n_traffic * keep
                self.rx[self.plan["a"]] += pk * via_b / self.n_traffic * keep
            self.t += d
            dt -= d

    def config(self, text):
        import re
        self.configs.append(text)
        blk = re.search(r"protocol static tester_routes \{(.*?)\n\}", text, re.S)
        n = blk.group(1).count("    route ") if blk else 0
        fl = re.search(r"protocol static tester_flap \{(.*?)\n\}", text, re.S)
        fl = fl.group(1).count("    route ") if fl else 0
        if self.flap is not None and fl != self.flap:
            self.flap_updates += abs(fl - self.flap)
            self.dip_until = self.t + 0.5
            if FAKE_ROUTER["flap_drop"] is not None and self.flap_updates >= FAKE_ROUTER["flap_drop"]:
                FAKE_ROUTER["established"] = False
        self.flap = fl
        self.bfd = "bfd on" in text
        for who in ("primary", "backup"):
            m = re.search(r"protocol (?:bgp|ospf v[23]) trex_%s \{(.*?)\n\}" % who, text, re.S)
            new = "closed" if not m else "withdrawn" if "export none" in m.group(1) else "up"
            if who == "backup":
                self.routes[who] = n if new == "up" else None
                continue
            prev, self.pstate = self.pstate, new
            if new == "up":
                self.routes[who] = n
                if prev in ("withdrawn", "closed") and self.lost_at is not None:
                    self.lost_at = None
                    self.back_at = self.t + (0.0 if prev == "withdrawn" else 2.0)   # a closed session must reconnect
            elif prev == "up" and self.routes[who] is not None:
                self.lost_at = self.t + FAKE_ROUTER["react"]

    pstate = None

    def node(self, who, present):
        self.present[who] = present
        if who == "primary" and not present:                 # silent: noticed when BFD or the hold / dead timer runs out
            det = self.g["bfd_ms"] * self.g["bfd_mult"] / 1000.0 if getattr(self, "bfd", False) else (self.g.get("hold") or self.g.get("dead"))
            self.lost_at = self.t + det
        elif who == "primary":
            self.lost_at, self.back_at = None, self.t + FAKE_ROUTER["reconnect"]

    def states(self):
        rows = ["Name       Proto      Table      State  Since         Info"]
        for who in ("primary", "backup"):
            if not self.present[who]:
                continue
            up = FAKE_ROUTER["established"] and not (FAKE_ROUTER["max_prefix"] is not None and (self.routes[who] or 0) > FAKE_ROUTER["max_prefix"])
            rows.append("trex_%s BGP        ---        %s     10:00:00.000  %s" % (who, "up" if up else "start", "Established" if up else "Active"))
        return "\n".join(rows)


# ----------------------------------------------------------------------------- a simulated firewall for the RFC 9411 benchmark
FAKE_FW = {"max_cps": 40000.0,       # connections per second it completes
           "max_gbps": 6.0,          # Gbit/s it forwards (both ways)
           "max_conc": 250000,       # connections it can keep open
           "tester_cps": None,       # TRex itself cannot open more than this per second
           "lat_us": 25.0,           # delay without load, µs
           "flaky": 0.0}             # share of connections failing in the longer confirmation runs
FAKE_FW_DEFAULT = dict(FAKE_FW)


def fake_sb_trial(self, plan, t, spec, rate, secs, latency=0):
    import secbench
    self.fake_trials.append((spec, rate, secs))
    bpc = secbench.conn_bytes(spec["kb"], spec["trans"]) if spec["type"] == "http" else self._sb_mix_bytes(spec)
    limit = min(FAKE_FW["max_cps"], FAKE_FW["max_gbps"] * 1e9 / 8 / bpc)
    att = rate * secs
    tester = FAKE_FW["tester_cps"] is not None and rate > FAKE_FW["tester_cps"]
    if tester:
        att = FAKE_FW["tester_cps"] * secs
    ok = 1.0 if rate <= limit else limit / rate
    if secs > plan["g"]["trial"] and not latency:
        ok *= 1.0 - FAKE_FW["flaky"]
    gb = min(rate, limit) * bpc * 8 / 1e9
    out = {"secs": float(secs), "att": int(att), "conn": int(att * ok), "success_pct": round(100.0 * ok, 4), "reached_cps": round(att / secs),
           "drops": int(att * (1 - ok)), "timeouts": 0, "errors": {}, "down_gbps": round(gb * 0.95, 3), "up_gbps": round(gb * 0.05, 3),
           "tester_limited": tester}
    if latency:
        load = min(rate, limit) / limit
        out["latency"] = {"avg": round(FAKE_FW["lat_us"] * (1 + 2 * load), 1), "max": int(FAKE_FW["lat_us"] * 10), "jitter": 3,
                          "sent": latency * secs, "received": latency * secs}
    return out


def fake_sb_conc(self, plan, t):
    g = plan["g"]
    peak = min(g["conc_target"], FAKE_FW["max_conc"])
    return {"peak_open": peak, "target": g["conc_target"], "limited_by": "target" if peak >= g["conc_target"] else "device",
            "attempted": g["conc_target"], "completed": peak, "drops": 0, "timeouts": 0, "errors": {}, "fail_at": None}


# ----------------------------------------------------------------------------- a simulated NAT64 / SIIT translator
FAKE_NAT = {"max_pct": 70.0,          # % of the line it translates without loss
            "max_sessions": 50000,    # sessions it holds (stateful)
            "timeout": 300,           # seconds an idle UDP mapping lasts
            "pool": "198.51.100.0/30", "block": False,
            "ttl": True,              # takes 1 off the hop limit / TTL
            "tos": True,              # copies the traffic class / type of service
            "bad_csum": False,        # sends IPv4 UDP with a wrong checksum
            "unasked": False,         # lets unasked IPv4 traffic to the pool through
            "no_icmp": False}         # does not translate ICMP echo
FAKE_NAT_DEFAULT = dict(FAKE_NAT)


class FakeNat:
    def __init__(self):
        self.now = 1000.0
        self.maps = {}                # (proto, src6, port) -> [addr, port, last]
        self.back = {}                # (proto, addr, port) -> (src6, port)
        self.next = 0

    def _pool(self):
        import ipaddress
        hosts = list(ipaddress.IPv4Network(FAKE_NAT["pool"]).hosts())
        a = str(hosts[self.next % len(hosts)])
        port = 20000 + self.next // len(hosts)
        self.next += 1
        return a, port

    def translate(self, g, frame, port, a, b):
        import nat64 as N
        d = N.parse(frame)
        if FAKE_NAT["block"] or not d or d["frag"]:
            return []
        L, pl = d["l4"], d["payload"]
        hop = d["ttl"] - (1 if FAKE_NAT["ttl"] else 0)
        tos = d["tos"] if FAKE_NAT["tos"] else 0
        if port == a and d["ver"] == 6:
            if not N.in_prefix(g["prefix"], d["dst"]):
                return []
            dst4 = N.extract(g["prefix"], d["dst"])
            key = L.get("sport", L.get("id"))
            if d["proto"] == 58 and FAKE_NAT["no_icmp"]:
                return []
            if g["setup"] == "stateful":
                k = (d["proto"], d["src"], key)
                if k not in self.maps or self.now - self.maps[k][2] > FAKE_NAT["timeout"]:
                    ad, pt = self._pool()
                    self.maps[k] = [ad, pt, self.now]
                    self.back[(d["proto"], ad, pt)] = (d["src"], key)
                self.maps[k][2] = self.now
                src4, nport = self.maps[k][0], self.maps[k][1]
            else:
                src4, nport = N.extract(g["v6_prefix"], d["src"]), key
            if d["proto"] == 17:
                seg = N.udp(src4, dst4, nport, L["dport"], pl)
                if FAKE_NAT["bad_csum"]:
                    seg = seg[:6] + b"\x12\x34" + seg[8:]
                proto = 17
            elif d["proto"] == 6:
                seg, proto = N.tcp(src4, dst4, nport, L["dport"], L["seq"], L["ack"], L["flags"]), 6
            elif d["proto"] == 58 and L["type"] in (128, 129):
                seg, proto = N.echo(src4, dst4, L["type"] == 128, nport, L["seq"], pl), 1
            else:
                return []
            return [(b, N.eth((), N.ip4(src4, dst4, proto, seg, ttl=hop, tos=tos)))]
        if port == b and d["ver"] == 4:
            key = L.get("dport", L.get("id"))
            proto6 = {17: 17, 6: 6, 1: 58}.get(d["proto"])
            if g["setup"] == "stateful":
                hit = self.back.get((proto6, d["dst"], key))
                k = hit and (proto6, hit[0], hit[1])
                if not hit or self.now - self.maps[k][2] > FAKE_NAT["timeout"]:
                    if not FAKE_NAT["unasked"]:
                        return []
                    hit = (N.client6(g, 0), key)
                else:
                    self.maps[k][2] = self.now
                dst6, oport = hit
            else:
                dst6, oport = N.embed(g["v6_prefix"], d["dst"]), key
            src6 = N.embed(g["prefix"], d["src"])
            if d["proto"] == 17:
                seg = N.udp(src6, dst6, L["sport"], oport, pl)
            elif d["proto"] == 6:
                seg = N.tcp(src6, dst6, L["sport"], oport, L["seq"], L["ack"], L["flags"])
            elif d["proto"] == 1 and L["type"] in (0, 8) and not FAKE_NAT["no_icmp"]:
                seg = N.echo(src6, dst6, L["type"] == 8, oport, L["seq"], pl)
            else:
                return []
            return [(a, N.eth((), N.ip6(src6, dst6, proto6, seg, hlim=hop, tc=tos)))]
        return []


def _fake_nat(self):
    if getattr(self, "fake_nat", None) is None:
        self.fake_nat = FakeNat()
    return self.fake_nat


def fake_nat_exchange(self, plan, frames):
    nat, out = _fake_nat(self), []
    nat.now += 1.0                                       # nat64test.LISTEN
    for f in frames:
        for port, b in nat.translate(plan["g"], f["bytes"], f["tx"], plan["a"], plan["b"]):
            out.append({"binary": b, "port": port, "origin": "RX", "ts": 0.0})
    nat.now += 1.5
    self.fake_nat_rounds = getattr(self, "fake_nat_rounds", 0) + 1
    return out


def fake_nat_learn(self, plan, n):
    import nat64 as N, nat64test
    nat, out = _fake_nat(self), []
    for k in range(n):
        for port, b in nat.translate(plan["g"], N.up_frame(plan["g"], k, 148), plan["a"], plan["a"], plan["b"]):
            out.append({"binary": b, "port": port})
    nat.now += n / float(N.LEARN_PPS) + 2.5
    return nat64test.learned(plan["g"], out, plan["b"], n)


def fake_nat_wait(self, secs):
    if self._stop_req.is_set():
        return False
    _fake_nat(self).now += secs
    return True


# ----------------------------------------------------------------------------- a simulated overlay device
FAKE_OVL = {"max_pct": 60.0, "max_tunnels": 30000, "block": set(),
            "mtu": 1600,              # IP MTU of the path (bytes); bigger outer packets ...
            "too_big": "frag",        # ... are fragmented ("frag") or dropped ("drop")
            "wrong_id": False}        # tunnel end: puts the answers into the wrong VNI / key
FAKE_OVL_DEFAULT = dict(FAKE_OVL, block=set())


def fake_ovl_exchange(self, plan, frames):
    """The device: on the path it forwards tunnel packets as they are (TTL - 1); as the tunnel end it takes the
    tunnel off towards port B and puts B's packets into a tunnel towards port A."""
    import overlay as O, gtpmtu
    g, a, b = plan["g"], plan["a"], plan["b"]
    out = []

    def send(port, l3):
        if len(l3) > FAKE_OVL["mtu"]:
            if FAKE_OVL["too_big"] == "drop":
                return
            for x in _frag(l3, FAKE_OVL["mtu"]):
                out.append({"binary": b"\0" * 12 + b"\x08\x00" + x, "port": port})
            return
        out.append({"binary": b"\0" * 12 + b"\x08\x00" + l3, "port": port})

    for f in frames:
        d = O.parse(f["bytes"])
        l3 = f["bytes"][14 + 4 * len(self._tags(f["tx"])):]
        if not d or g["type"] in FAKE_OVL["block"]:
            continue
        ttl_less = l3[:8] + bytes([l3[8] - 1]) + l3[9:10] + b"\0\0" + l3[12:20]
        ttl_less = ttl_less[:10] + gtpmtu.checksum(ttl_less[:20]).to_bytes(2, "big") + ttl_less[12:20] + l3[20:]
        if g["setup"] == "path":
            send(b if f["tx"] == a else a, ttl_less)
        elif f["tx"] == a:                                        # the tunnel end: take the tunnel off
            inner = d.get("inner")
            if not inner:
                continue
            at = {"vxlan": 50, "geneve": 50, "gre": 28, "ipip": 20}[g["type"]]
            send(b, l3[at:at + inner["len"]])
        else:                                                     # B's plain packet into a tunnel towards A
            k = int(ipaddress.IPv4Address(d["outer"]["dst"])) - int(ipaddress.IPv4Address(g["host"]))
            g2 = dict(g, first=g["first"] + (1 if FAKE_OVL["wrong_id"] else 0))
            send(a, O.encap(g2, g["remote"], self.port_cfg[a]["ip"], l3, k, ident=d["outer"]["id"]))
    self.fake_ovl_rounds = getattr(self, "fake_ovl_rounds", 0) + 1
    return out


def _fake_rt(name):
    def f(self, *a):
        r = self.fake_router
        if name == "open":
            self.fake_router = r = FakeRouter(a[0])
            return None
        if name == "node":
            return r.node(a[1], a[2])
        if name == "config":
            r.advance(0.3)                                   # BIRD takes a moment
            return r.config(a[0])
        if name == "states":
            return r.states()
        if name == "traffic":
            r.n_traffic = a[1]
            return None
        if name == "stop":
            r.n_traffic = 0
            return None
        if name == "counts":
            return int(r.tx), int(sum(r.rx.values())), {k: int(v) for k, v in r.rx.items()}
        if name == "now":
            return r.t if r else 0.0
        if name == "sleep":
            if self._stop_req.is_set():
                raise E._Stopped()
            return r.advance(a[0])
        if name == "close":
            return None
    return f


# ------------------------------------------------------------------ emulated clients: a simulated device
# pool: DHCP addresses it has; lease_rate: addresses per second; dup: gives client 5 the address of client 4; gateway: the
# DHCP gateway ("" = none); neigh_max: neighbour table size; snoop: multicast only to joined groups; leave: stops after leaving;
# router: the IPv6 router the clients learn ("" = no router advertisements); dead_vlans: VLANs where nobody answers;
# v6_lost: of the IPv6 traffic to the clients, the share that is lost
FAKE_EMU = {"pool": 1000, "lease_rate": 400.0, "dup": False, "gateway": "10.1.0.1", "neigh_max": 3000, "snoop": True, "leave": True,
            "router": "fe80::1", "dead_vlans": (), "v6_lost": 0.0}
FAKE_EMU_DEFAULT = dict(FAKE_EMU)


def _emu_state(e):
    if not hasattr(e, "fake_emu_st"):
        e.fake_emu_st = {"now": 1000.0, "clients": {}, "joined": False, "asked": 0}
    return e.fake_emu_st


def fake_emu_open(self, plan):
    self.fake_emu_st = {"now": 1000.0, "clients": {}, "joined": False, "asked": 0}


def fake_emu_sleep(self, secs):
    if self._stop_req.is_set():
        raise E._Stopped()
    _emu_state(self)["now"] += secs


def fake_emu_add(self, plan, cl, rate=None):
    st = _emu_state(self)
    for x in cl:
        st["clients"][x["mac"]] = {"k": x["k"], "t": st["now"]}
    st["now"] += len(cl) / float(rate) if rate else 0.01


def fake_emu_info(self, plan, cl):
    import ipaddress as ia
    st = _emu_state(self)
    g = plan["g"]
    out = []
    for x in cl:
        m = x["mac"]
        c = st["clients"][m]
        k = c["k"] - (1 if FAKE_EMU["dup"] and c["k"] == 5 else 0)
        ok = (c["k"] < FAKE_EMU["pool"] and st["now"] >= c["t"] + 0.5 + c["k"] / FAKE_EMU["lease_rate"]
              and x.get("vlan") not in FAKE_EMU["dead_vlans"])
        v4 = 4 in g.get("fams", (4,))
        v6 = ok and 6 in g.get("fams", ())
        six = (str(ia.IPv6Address("2001:db8:1::45:4dff:fe00:0") + c["k"]) if g.get("addr") == "slaac" else str(ia.IPv6Address("2001:db8:1::1000") + k))
        out.append({"mac": m, "vlan": x.get("vlan"), "ipv4": str(ia.IPv4Address("10.1.0.10") + k) if ok and v4 else "0.0.0.0",
                    "dg": FAKE_EMU["gateway"] if ok and v4 and FAKE_EMU["gateway"] else "0.0.0.0",
                    "ipv6": six if v6 else "::", "router": FAKE_EMU["router"] if v6 and FAKE_EMU["router"] else None})
    return out


def fake_emu_traffic(self, plan, dst, secs, ipver=None):
    st = _emu_state(self)
    n = len(dst) if isinstance(dst, list) else dst[1]
    sent = int(plan["g"].get("pps", 10000) * secs)
    held = min(n, FAKE_EMU["neigh_max"])
    st["asked"] += held
    st["now"] += secs
    st.setdefault("traffic", []).append((ipver or plan["g"]["ipver"], n))
    got = int(sent * held / float(n))
    if (ipver or plan["g"]["ipver"]) == 6:
        got = int(got * (1 - FAKE_EMU["v6_lost"]))
    return sent, got


def fake_emu_capture(self, plan):
    import emu as EM
    g = plan["g"]
    src = self.port_cfg[plan["b"]]["ipv6" if g["ipver"] == 6 else "ip"]
    frames = [EM.mc_frame(g["ipver"], src, x, (), k) for k, x in enumerate(EM.groups(g, True) + EM.groups(g, False))] * EM.MC_PER_GROUP
    st = _emu_state(self)
    joined = set(EM.groups(plan["g"], True)) if st["joined"] else set()
    st["now"] += len(frames) / float(EM.MC_PPS) + 2.5
    return [f for f in frames if (EM.dst_of(f) or ("",))[0] in joined or not FAKE_EMU["snoop"]]


def fake_emu_groups(self, plan, join):
    st = _emu_state(self)
    st["joined"] = join or not FAKE_EMU["leave"]


def make_engine(data=DATA):
    """The real Engine, without its TRex threads, with two linked 25G ports."""
    boot, idle = E.Engine._boot, E.Engine._idle_poller
    E.Engine._boot = E.Engine._idle_poller = lambda self: None
    try:
        e = E.Engine(data)
    finally:
        E.Engine._boot, E.Engine._idle_poller = boot, idle
    e.state, e.mode, e.message = "ready", "stl", "Ready"
    e.port_info = [{"link": True, "speed": 25, "src_mac": "02:00:00:00:00:%02x" % p} for p in range(e.nports)]
    e._run = fake_run.__get__(e)
    e._stl_trial = fake_stl_trial.__get__(e)
    e.step_gap = 0
    e.fake_known = 0
    e._mac_learn = fake_mac_learn.__get__(e)
    e._mac_probe = fake_mac_probe.__get__(e)
    e._mac_pause = fake_mac_pause.__get__(e)
    e._vlan_capture = fake_vlan_capture.__get__(e)
    e._probe_capture = fake_probe_capture.__get__(e)
    e.fake_router = None
    e.fake_trials = []
    e._sb_trial = fake_sb_trial.__get__(e)
    e._sb_conc = fake_sb_conc.__get__(e)
    e._sb_open = e._sb_close = lambda plan: None
    e.fake_nat = None
    e._nat_exchange = fake_nat_exchange.__get__(e)
    e._nat_learn = fake_nat_learn.__get__(e)
    e._nat_wait = fake_nat_wait.__get__(e)
    e._nat_now = lambda: _fake_nat(e).now
    e._ovl_exchange = fake_ovl_exchange.__get__(e)
    e._emu_open = fake_emu_open.__get__(e)
    e._emu_close = lambda plan: None
    e._emu_now = lambda: _emu_state(e)["now"]
    e._emu_sleep = fake_emu_sleep.__get__(e)
    e._emu_add = fake_emu_add.__get__(e)
    e._emu_info = fake_emu_info.__get__(e)
    e._emu_traffic = fake_emu_traffic.__get__(e)
    e._emu_capture = fake_emu_capture.__get__(e)
    e._emu_groups = fake_emu_groups.__get__(e)
    e._emu_counters = lambda plan, plug: {"pktRxArpQuery": _emu_state(e)["asked"], "pktRxNeighborSolicitation": _emu_state(e)["asked"]}
    e._emu_client_counters = lambda plan, cl, plug: {"pktTxDiscover": len(cl), "pktRxAck": len(cl)}
    for name, meth in (("open", "_rt_open"), ("node", "_rt_node"), ("config", "_rt_config"), ("states", "_rt_states"),
                       ("traffic", "_rt_traffic"), ("stop", "_rt_stop_traffic"), ("counts", "_rt_counts"), ("now", "_rt_now"),
                       ("sleep", "_rt_sleep"), ("close", "_rt_close")):
        setattr(e, meth, _fake_rt(name).__get__(e))
    return e


def wait_saved(e, timeout=5):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if e.test and e.test.get("saved"):
            return e.test
        time.sleep(0.02)
    raise AssertionError("the test was not saved (see the traceback above)")


# ------------------------------------------------------------------ the real web server on a free local port
_server = {}


def start_server():
    if _server:
        return _server
    import server
    import automation
    import backup
    import access
    import branding
    import selfupdate
    import trexmgr
    conf = server.load_conf()
    server.set_password(conf, PASSWORD)
    H = server.Handler
    H.conf = conf
    H.engine = make_engine()
    H.tokens = automation.TokenStore(DATA)
    H.queue = automation.Queue(H.engine, DATA)
    H.sched = automation.Scheduler(H.engine, DATA, H.queue)
    H.templates = automation.TemplateStore(H.engine, DATA)
    H.branding = branding.Branding(DATA)
    H.updater = selfupdate.Updater(DATA, server.APP_VERSION, H.engine, H.queue)
    H.updater.helper = os.path.join(DATA, "no-helper", "updater.py")       # tests set up their own helper
    H.updater.prev_dir = os.path.join(DATA, "no-prev")
    H.trexmgr = trexmgr.TrexManager(DATA, H.engine, H.queue, H.updater)
    H.trexmgr.helper = os.path.join(DATA, "no-helper", "updater.py")
    H.trexmgr.root = os.path.join(DATA, "no-trex")
    H.trexmgr.link = os.path.join(H.trexmgr.root, "current")
    H.trexmgr.fetch = lambda url: (_ for _ in ()).throw(OSError("no network in the self-tests"))
    H.house = backup.Housekeeping(DATA, H.engine.results)
    H.tls = access.Tls(DATA)
    srv = server.QuietServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    _server.update(url="http://127.0.0.1:%d" % srv.server_address[1], srv=srv, H=H, server=server)
    return _server


class Client:
    """A tiny HTTP client that keeps the session cookie, like a browser."""

    def __init__(self, base, token=None):
        self.base, self.cookie, self.token = base, None, token

    def req(self, method, path, body=None, ctype="application/json", raw=False, headers=None):
        data = None
        h = dict(headers or {})
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            h["Content-Type"] = ctype
        if self.cookie:
            h["Cookie"] = self.cookie
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        r = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with urllib.request.urlopen(r, timeout=20) as resp:
                code, hdrs, out = resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as e:
            code, hdrs, out = e.code, e.headers, e.read()
        sc = hdrs.get("Set-Cookie")
        if sc and sc.startswith("trexweb="):
            v = sc.split(";")[0]
            self.cookie = None if v == "trexweb=" else v
        if raw:
            return code, out
        try:
            return code, json.loads(out or b"null")
        except ValueError:
            return code, out.decode(errors="replace")

    def get(self, path, **kw):
        return self.req("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.req("POST", path, body if body is not None else {}, **kw)

    def login(self, pw=PASSWORD):
        return self.post("/api/login", {"password": pw})
