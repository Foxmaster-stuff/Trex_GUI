"""
TRex engine manager for the web UI.

- Switches the TRex server between stateless (traffic blast, sweep) and ASTF (realistic traffic)
  mode via the trex-stl / trex-astf systemd units.
- Works with any number of port pairs (0-1, 2-3, ...). Each pair is one "link" through a device
  under test. A test runs on one or more selected pairs at the same time.
- Applies the port settings (L2 / L3) that the UI stores.
- Runs one test at a time and samples live stats once per second.
"""
import os
import re
import sys
import json
import math
import time
import socket
import threading
import subprocess
import warnings
import ipaddress
import traceback

warnings.filterwarnings("ignore")

TREX_DIR = os.environ.get("TREX_DIR", "/opt/trex/v3.08")
TREX_CFG = os.environ.get("TREX_CFG", "/etc/trex_cfg.yaml")
sys.path.insert(0, os.path.join(TREX_DIR, "automation/trex_control_plane/interactive"))

from trex.stl.api import (STLClient, STLStream, STLPktBuilder, STLTXCont,  # noqa: E402
                          STLFlowLatencyStats, STLScVmRaw, STLVmFlowVar, STLVmWrFlowVar,
                          Ether, IP, UDP)
from trex.astf.api import (ASTFClient, ASTFProfile, ASTFIPGen, ASTFIPGenDist,  # noqa: E402
                           ASTFIPGenGlobal, ASTFCapInfo)

RPC_PORT = 4501
UNITS = {"stl": "trex-stl.service", "astf": "trex-astf.service"}
MODE_NAMES = {"stl": "Traffic blast", "astf": "Realistic traffic"}
KIND_MODE = {"stl": "stl", "sweep": "stl", "astf": "astf"}      # test kind -> TRex server mode
MAX_SAMPLES = 3600
SWEEP_GAP = 2                       # seconds of silence between sweep steps (lets queues drain)
IMIX = [(64, 7), (594, 4), (1518, 1)]          # classic "simple IMIX": size, weight
MIN_FRAME, MAX_FRAME = 64, 9216                 # frame size incl. CRC; trex_cfg port_mtu must cover MAX_FRAME
MAX_MIX_ROWS = 10
LAT_PG_BASE = 100                   # latency stream pg_id = LAT_PG_BASE + sending port
AVL = os.path.join(TREX_DIR, "avl")

ASTF_PROFILES = {
    "http": {
        "name": "Web browsing (HTTP)",
        "caps": [("delay_10_http_browsing_0.pcap", 1.0, None)],
    },
    "mix": {
        "name": "Enterprise mix (HTTP, HTTPS, mail, Exchange, Oracle, Citrix)",
        "caps": [
            ("delay_10_http_browsing_0.pcap", 709.89, None),
            ("delay_10_http_get_0.pcap", 404.52, 8080),
            ("delay_10_http_post_0.pcap", 404.52, 8081),
            ("delay_10_https_0.pcap", 130.87, None),
            ("delay_10_exchange_0.pcap", 253.81, None),
            ("delay_10_mail_pop_0.pcap", 4.759, None),
            ("delay_10_oracle_0.pcap", 79.3178, None),
            ("delay_10_smtp_0.pcap", 7.3369, None),
            ("delay_10_citrix_0.pcap", 43.6248, None),
        ],
    },
}

# Human-readable names for ASTF error counters
ASTF_ERR_NAMES = {
    "err_no_syn": "Packets for unknown connections (no SYN seen)",
    "err_no_template": "Server got traffic that matches no template (wrong IP/port)",
    "err_no_tcp_udp": "Non TCP/UDP packets received",
    "err_l3_cs": "Bad IP checksum",
    "err_l4_cs": "Bad TCP/UDP checksum",
    "err_len_err": "Bad packet length",
    "err_no_memory": "TRex ran out of memory",
    "err_flow_overflow": "Too many active flows",
    "err_cwf": "Client could not open flow (no free source port)",
    "err_dct": "Flows dropped by client limit",
    "err_redirect_rx": "Internal packet redirect error",
    "err_fragments_ipv4_drop": "IPv4 fragments dropped",
    "err_c_tuple_err": "Client tuple generator error",
    "err_rx_throttled": "Receive throttled",
}


def read_trex_cfg(path=TREX_CFG):
    """Pull the few values the UI needs out of the TRex config (simple parser, no yaml dependency)."""
    info = {"interfaces": [], "line_gbps": None}
    try:
        text = open(path).read()
    except OSError:
        return info
    m = re.search(r"^\s*-?\s*interfaces\s*:\s*\[([^\]]*)\]", text, re.M)
    if m:
        info["interfaces"] = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
    m = re.search(r"^\s*port_bandwidth_gb\s*:\s*([0-9.]+)", text, re.M)
    if m:
        info["line_gbps"] = float(m.group(1))
    return info


def default_port_cfg(p):
    """Port p gets 192.168.<10*(p+1)>.2 with gateway .1 (pair 0: .10/.20, pair 1: .30/.40, ...)."""
    net = 10 * (p + 1) if p < 25 else 250
    return {"mode": "L2", "ip": "192.168.%d.2" % net, "gw": "192.168.%d.1" % net, "dst_mac": ""}


def _valid_ip(s):
    try:
        ipaddress.IPv4Address(s)
        return True
    except Exception:
        return False


def _ip_range(text, label):
    parts = [p.strip() for p in str(text).replace(" to ", "-").split("-")]
    if len(parts) != 2 or not all(_valid_ip(p) for p in parts):
        raise ValueError("%s must look like 16.0.0.1-16.0.0.255" % label)
    if int(ipaddress.IPv4Address(parts[0])) > int(ipaddress.IPv4Address(parts[1])):
        raise ValueError("%s: the first address must be lower than the last" % label)
    return parts


def _shift_first_octet(ip, k):
    a = ip.split(".")
    a[0] = str((int(a[0]) + k) % 256)
    return ".".join(a)


class _Stopped(Exception):
    pass


class Engine:
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.ports_file = os.path.join(data_dir, "ports.json")
        self.lock = threading.RLock()        # guards the TRex client
        self.client = None
        self.mode = None                     # 'stl' | 'astf' | None
        self.state = "offline"               # offline | switching | ready | running | stopping | error
        self.message = "Starting up..."
        self.cfg_info = read_trex_cfg()
        self.hostname = socket.gethostname()
        self.nports = max(2, len(self.cfg_info["interfaces"]) // 2 * 2)
        self.port_cfg = self._load_ports()
        self.port_info = [{} for _ in range(self.nports)]
        self.port_warn = ["" for _ in range(self.nports)]
        self.test = None                     # dict describing current / last test
        self.samples = []
        self.sample_base = 0                 # index of samples[0] (for incremental polling)
        self._stop_req = threading.Event()
        threading.Thread(target=self._boot, daemon=True).start()
        threading.Thread(target=self._idle_poller, daemon=True).start()

    # ------------------------------------------------------------------ helpers
    @property
    def npairs(self):
        return self.nports // 2

    def _load_ports(self):
        cfg = []
        try:
            with open(self.ports_file) as f:
                cfg = json.load(f)
        except Exception:
            pass
        if not isinstance(cfg, list):
            cfg = []
        return [dict(default_port_cfg(p), **(cfg[p] if p < len(cfg) and isinstance(cfg[p], dict) else {}))
                for p in range(self.nports)]

    def _resize(self, n):
        """Adapt to the number of ports the TRex server really has."""
        n = max(2, n // 2 * 2)
        if n == self.nports:
            return
        self.nports = n
        saved = self.port_cfg
        self.port_cfg = [saved[p] if p < len(saved) else default_port_cfg(p) for p in range(n)]
        self.port_info = [{} for _ in range(n)]
        self.port_warn = ["" for _ in range(n)]

    def _save_ports(self):
        tmp = self.ports_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.port_cfg, f, indent=2)
        os.replace(tmp, self.ports_file)

    @staticmethod
    def _systemctl(*args):
        return subprocess.run(["sudo", "-n", "/usr/bin/systemctl"] + list(args),
                              capture_output=True, text=True, timeout=90)

    @staticmethod
    def _unit_active(unit):
        r = subprocess.run(["/usr/bin/systemctl", "is-active", unit], capture_output=True, text=True)
        return r.stdout.strip() == "active"

    @staticmethod
    def _rpc_open():
        try:
            with socket.create_connection(("127.0.0.1", RPC_PORT), timeout=1):
                return True
        except OSError:
            return False

    def _set(self, state, message):
        self.state, self.message = state, message

    def _line_gbps(self, p):
        s = self.port_info[p].get("speed") if p < len(self.port_info) and self.port_info[p] else None
        return float(s) if s else (self.cfg_info["line_gbps"] or 10.0)

    def _pairs_param(self, prm):
        """Which pairs a test uses: list of pair indexes (default: all)."""
        sel = prm.get("pairs")
        if sel is None:
            return list(range(self.npairs))
        try:
            sel = sorted(set(int(x) for x in sel))
        except Exception:
            raise ValueError("Bad list of port pairs")
        if not sel:
            raise ValueError("Pick at least one port pair")
        bad = [k for k in sel if not 0 <= k < self.npairs]
        if bad:
            raise ValueError("Port pair %d does not exist" % (bad[0] + 1))
        return sel

    @staticmethod
    def _directions(direction, pairs):
        """(tx, rx) port tuples. 'ab' = first port of each pair sends to the second."""
        direction = {"0to1": "ab", "1to0": "ba"}.get(direction, direction)
        if direction not in ("ab", "ba", "both"):
            raise ValueError("Pick a direction")
        out = []
        for k in pairs:
            a, b = 2 * k, 2 * k + 1
            if direction in ("ab", "both"):
                out.append((a, b))
            if direction in ("ba", "both"):
                out.append((b, a))
        return direction, out

    # ------------------------------------------------------------------ engine / mode
    def _boot(self):
        try:
            mode = next((m for m, u in UNITS.items() if self._unit_active(u)), None)
            self._switch(mode or "stl")
        except Exception as e:
            self._set("error", "Could not start the traffic engine: %s" % e)

    def _disconnect(self):
        if self.client is not None:
            try:
                self.client.disconnect()
            except Exception:
                pass
        self.client = None

    def _switch(self, mode):
        """Make sure the TRex server runs in `mode` and we are connected."""
        with self.lock:
            if self.mode == mode and self.client is not None and self.client.is_connected():
                return
            self._set("switching", "Starting the traffic engine in '%s' mode (takes about 15 seconds)..."
                      % MODE_NAMES[mode])
            self._disconnect()
            self.mode = None
            if not self._unit_active(UNITS[mode]):
                # Stop the other mode first and wait until it has fully released the ports.
                # (Relying on Conflicts= alone lets systemd stop and start in parallel.)
                other = UNITS["astf" if mode == "stl" else "stl"]
                self._systemctl("stop", other)
                deadline = time.time() + 40
                while self._rpc_open() or self._unit_active(other):
                    if time.time() > deadline:
                        raise RuntimeError("the previous traffic engine did not stop")
                    time.sleep(0.5)
                time.sleep(2)
                self._start_unit(mode)
            self._connect(mode)

    def _start_unit(self, mode, retry=True):
        unit = UNITS[mode]
        r = self._systemctl("start", unit)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.strip() or "systemctl start failed")
        deadline = time.time() + 180
        while not self._rpc_open():
            if time.time() > deadline:
                raise RuntimeError("the traffic engine did not come up within 3 minutes "
                                   "(see: journalctl -u %s)" % unit)
            if not self._unit_active(unit):
                time.sleep(1)
                if not self._unit_active(unit):
                    if retry:                       # one retry: the NIC may need a moment longer
                        time.sleep(3)
                        return self._start_unit(mode, retry=False)
                    raise RuntimeError("the traffic engine stopped while starting "
                                       "(see: journalctl -u %s)" % unit)
            time.sleep(1)

    def _connect(self, mode):
        with self.lock:
            cls = STLClient if mode == "stl" else ASTFClient
            last = None
            for _ in range(20):
                try:
                    c = cls(server="127.0.0.1", verbose_level="error")
                    c.connect()
                    c.acquire(force=True)
                    break
                except Exception as e:
                    last = e
                    time.sleep(1)
            else:
                raise RuntimeError("could not connect to the traffic engine: %s" % last)
            self.client = c
            self.mode = mode
            self._resize(len(c.get_all_ports()))
            try:
                c.reset() if mode == "astf" else c.reset(ports=self._all_ports())
            except Exception:
                pass
            self._refresh_ports()
            self._apply_ports()
            self._refresh_ports()
            self._set("ready", "Ready")

    def _all_ports(self):
        return list(range(self.nports))

    def _apply_ports(self):
        c = self.client
        warns = ["" for _ in range(self.nports)]
        for p in range(self.nports):
            cfg = self.port_cfg[p]
            try:
                c.set_service_mode(ports=[p], enabled=True)
                if cfg["mode"] == "L3":
                    try:
                        c.set_l3_mode(p, cfg["ip"], cfg["gw"])
                    except Exception as e:
                        if "link is DOWN" in str(e):
                            warns[p] = "Link is down, so the gateway %s could not be checked yet." % cfg["gw"]
                        else:
                            warns[p] = "Gateway %s did not answer (ARP). Check the cable and the " \
                                       "device's IP address." % cfg["gw"]
                else:
                    peer = p ^ 1                                      # the other port of the pair
                    dst = cfg.get("dst_mac") or self.port_info[peer].get("src_mac") or \
                        c.get_port_attr(peer).get("src_mac")
                    c.set_l2_mode(p, dst)
            except Exception as e:
                warns[p] = "Could not apply settings: %s" % e
            finally:
                try:
                    c.set_service_mode(ports=[p], enabled=False)
                except Exception:
                    pass
        self.port_warn = warns

    def _refresh_ports(self):
        info = []
        ifs = self.cfg_info["interfaces"]
        for p in range(self.nports):
            a = self.client.get_port_attr(p)
            info.append({
                "link": a.get("link") == "UP",
                "speed": a.get("speed") if a.get("link") == "UP" else None,
                "src_mac": a.get("src_mac"),
                "dest": a.get("dest"),
                "arp": a.get("arp"),
                "layer": a.get("layer_mode"),
                "src_ipv4": a.get("src_ipv4"),
                "hw": a.get("description"),
                "pci": ifs[p] if p < len(ifs) else None,
            })
        self.port_info = info

    def _idle_poller(self):
        while True:
            time.sleep(2)
            if self.state != "ready" or self.client is None:
                continue
            if not self.lock.acquire(blocking=False):
                continue
            try:
                if not self.client.is_connected() or not self._rpc_open():
                    self._set("offline", "Lost connection to the traffic engine. Reconnecting...")
                    self._disconnect()
                    m = self.mode or "stl"
                    self.mode = None
                    threading.Thread(target=self._safe_switch, args=(m,), daemon=True).start()
                    continue
                self._refresh_ports()
            except Exception:
                pass
            finally:
                self.lock.release()

    def _safe_switch(self, mode):
        try:
            self._switch(mode)
        except Exception as e:
            self._set("error", "Traffic engine problem: %s" % e)

    # ------------------------------------------------------------------ public API
    def status(self, since=0):
        since = max(int(since), self.sample_base)
        start = since - self.sample_base
        return {
            "state": self.state,
            "message": self.message,
            "mode": self.mode,
            "ports": [dict(cfg=self.port_cfg[p], info=self.port_info[p], warning=self.port_warn[p],
                           speed=self.port_info[p].get("speed")) for p in range(self.nports)],
            "pairs": self.npairs,
            "test": self.test,
            "samples": self.samples[start:],
            "next": self.sample_base + len(self.samples),
            "profiles": {k: v["name"] for k, v in ASTF_PROFILES.items()},
            "host": self.hostname,
            "line_gbps": max(self._line_gbps(p) for p in range(self.nports)),
        }

    def set_ports(self, ports):
        if self.state in ("running", "stopping", "switching"):
            raise ValueError("Wait until the current test or mode change has finished.")
        if not isinstance(ports, list) or len(ports) != self.nports:
            raise ValueError("Settings for all %d ports are needed" % self.nports)
        new = []
        for p, cfg in enumerate(ports):
            mode = "L3" if cfg.get("mode") == "L3" else "L2"
            ip = str(cfg.get("ip", "")).strip()
            gw = str(cfg.get("gw", "")).strip()
            mac = str(cfg.get("dst_mac", "")).strip().lower()
            if not _valid_ip(ip):
                raise ValueError("Port %d: '%s' is not a valid IP address" % (p, ip))
            if mode == "L3":
                if not _valid_ip(gw):
                    raise ValueError("Port %d: gateway '%s' is not a valid IP address" % (p, gw))
                if gw == ip:
                    raise ValueError("Port %d: the gateway must be a different address than the port" % p)
            if mac:
                hexes = mac.replace("-", ":").split(":")
                if len(hexes) != 6 or not all(len(h) == 2 and all(ch in "0123456789abcdef" for ch in h)
                                              for h in hexes):
                    raise ValueError("Port %d: '%s' is not a valid MAC address (aa:bb:cc:dd:ee:ff)" % (p, mac))
                mac = ":".join(hexes)
            new.append({"mode": mode, "ip": ip, "gw": gw, "dst_mac": mac})
        self.port_cfg = new
        self._save_ports()
        with self.lock:
            if self.client is not None and self.state == "ready":
                self._apply_ports()
                self._refresh_ports()
        return self.port_warn

    def stop(self):
        if self.state != "running":
            return
        self._stop_req.set()

    def start(self, kind, params):
        if self.state in ("running", "stopping", "switching"):
            raise ValueError("A test is already running. Stop it first or wait until it ends.")
        if kind == "stl":
            plan = self._plan_stl(params)
        elif kind == "astf":
            plan = self._plan_astf(params)
        elif kind == "sweep":
            plan = self._plan_sweep(params)
        else:
            raise ValueError("unknown test type")
        self._stop_req.clear()
        self.samples = []
        self.sample_base += 10 ** 6       # make old sample indexes invalid for pollers
        self.test = {"kind": kind, "params": plan["summary"], "started": time.time(),
                     "duration": plan["duration"], "result": None, "error": None, "phase": "preparing"}
        self._set("running", "Preparing the test...")
        threading.Thread(target=self._run, args=(kind, plan), daemon=True).start()

    # ------------------------------------------------------------------ test planning
    def _parse_mix(self, prm):
        size = prm.get("frame_size", 64)
        if size == "imix":
            return IMIX
        if size == "mix":
            rows = prm.get("mix") or []
            if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_MIX_ROWS:
                raise ValueError("A packet mix needs 1 to %d sizes" % MAX_MIX_ROWS)
            mix = []
            for r in rows:
                try:
                    s, w = int(r[0]), float(r[1])
                except Exception:
                    raise ValueError("Every row in the mix needs a size and a share")
                if not MIN_FRAME <= s <= MAX_FRAME:
                    raise ValueError("Packet sizes must be between %d and %d bytes (got %s)"
                                     % (MIN_FRAME, MAX_FRAME, s))
                if w < 0:
                    raise ValueError("Shares cannot be negative")
                if w > 0:
                    mix.append((s, w))
            if not mix:
                raise ValueError("At least one size in the mix needs a share above 0")
            return mix
        size = int(size)
        if not MIN_FRAME <= size <= MAX_FRAME:
            raise ValueError("Packet size must be between %d and %d bytes" % (MIN_FRAME, MAX_FRAME))
        return [(size, 1)]

    def _plan_stl(self, prm):
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        mix = self._parse_mix(prm)
        unit = prm.get("rate_unit", "percent")
        value = float(prm.get("rate_value", 10))
        if value <= 0:
            raise ValueError("Speed must be more than 0")
        duration = int(prm.get("duration", 30))
        if not 1 <= duration <= 86400:
            raise ValueError("Duration must be between 1 second and 24 hours")
        flows = int(prm.get("flows", 1))
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        latency = bool(prm.get("latency", True))
        streams, avg_l2 = self._stream_rates(dirs, mix, unit, value)
        return {
            "dirs": dirs, "pairs": pairs, "mix": mix, "streams": streams, "duration": duration, "flows": flows,
            "latency": latency,
            "summary": {"direction": direction, "pairs": pairs, "frame_size": prm.get("frame_size"),
                        "rate_value": value, "mix": [[s, w] for s, w in mix], "avg_size": round(avg_l2, 1),
                        "rate_unit": unit, "duration": duration, "flows": flows, "latency": latency},
        }

    def _stream_rates(self, dirs, mix, unit, value):
        """packets/s each sending port must send for the requested speed. Returns ({tx: (rx, pps)}, avg size)."""
        wsum = float(sum(w for _, w in mix))
        avg_l1 = sum((s + 20) * w for s, w in mix) / wsum
        avg_l2 = sum(s * w for s, w in mix) / wsum
        streams = {}
        for tx, rx in dirs:
            line = self._line_gbps(tx)
            if unit == "percent":
                if value > 100:
                    raise ValueError("Speed cannot be more than 100% of the line")
                pps = value / 100.0 * line * 1e9 / (8 * avg_l1)
            elif unit == "gbps":
                if value * avg_l1 / avg_l2 > line * 1.0001:
                    raise ValueError("%.1f Gbit/s is more than the %gG port %d can send with this packet size"
                                     % (value, line, tx))
                pps = value * 1e9 / (8 * avg_l2)
            elif unit == "mpps":
                pps = value * 1e6
                if pps * avg_l1 * 8 > line * 1e9 * 1.0001:
                    raise ValueError("%.2f million packets/s is more than the %gG port %d can send with "
                                     "this packet size" % (value, line, tx))
            else:
                raise ValueError("Unknown speed unit")
            streams[tx] = (rx, pps)
        return streams, avg_l2

    def _plan_sweep(self, prm):
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        try:
            sizes = sorted(set(int(x) for x in prm.get("sizes", [])))
        except Exception:
            raise ValueError("Packet sizes must be whole numbers")
        if not sizes:
            raise ValueError("Pick at least one packet size")
        if len(sizes) > 16:
            raise ValueError("Pick at most 16 packet sizes")
        bad = [x for x in sizes if not MIN_FRAME <= x <= MAX_FRAME]
        if bad:
            raise ValueError("Packet sizes must be between %d and %d bytes (got %s)" % (MIN_FRAME, MAX_FRAME, bad[0]))
        method = prm.get("method", "search")
        if method not in ("search", "fixed"):
            raise ValueError("Pick how to test each size")
        rate = float(prm.get("rate", 100))
        if method == "fixed" and not 0 < rate <= 100:
            raise ValueError("Speed must be between 0 and 100 % of the line")
        trial = int(prm.get("trial", 10))
        if not 2 <= trial <= 600:
            raise ValueError("Each step must last between 2 and 600 seconds")
        tol = float(prm.get("tolerance", 0))
        if not 0 <= tol <= 10:
            raise ValueError("Allowed loss must be between 0 and 10 %")
        prec = float(prm.get("precision", 1))
        if not 0.1 <= prec <= 20:
            raise ValueError("Accuracy must be between 0.1 and 20 % of the line")
        flows = int(prm.get("flows", 100))
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        latency = bool(prm.get("latency", True))
        steps = 1 if method == "fixed" else 1 + max(1, math.ceil(math.log2(100.0 / prec)))
        estimate = len(sizes) * steps * (trial + SWEEP_GAP + 2)
        return {"dirs": dirs, "pairs": pairs, "sizes": sizes, "method": method, "rate": rate, "trial": trial,
                "tolerance": tol, "precision": prec, "flows": flows, "latency": latency, "duration": estimate,
                "summary": {"direction": direction, "pairs": pairs, "sizes": sizes, "method": method, "rate": rate,
                            "trial": trial, "tolerance": tol, "precision": prec, "flows": flows,
                            "latency": latency, "estimate": estimate, "max_steps": steps}}

    def _plan_astf(self, prm):
        pairs = self._pairs_param(prm)
        prof = prm.get("profile", "http")
        if prof not in ASTF_PROFILES:
            raise ValueError("Pick a traffic type")
        cps = float(prm.get("cps", 1000))
        if not 1 <= cps <= 20_000_000:
            raise ValueError("Connections per second must be between 1 and 20,000,000")
        duration = int(prm.get("duration", 60))
        if not 5 <= duration <= 86400:
            raise ValueError("Duration must be between 5 seconds and 24 hours")
        crange = _ip_range(prm.get("client_range", "16.0.0.1-16.0.0.255"), "Client addresses")
        srange = _ip_range(prm.get("server_range", "48.0.0.1-48.0.255.255"), "Server addresses")
        # TRex shifts the ranges by 1.0.0.0 for every further pair (ip_offset)
        per_pair = [{"pair": k, "clients": "-".join(_shift_first_octet(x, k) for x in crange),
                     "servers": "-".join(_shift_first_octet(x, k) for x in srange)} for k in pairs]
        return {"profile": prof, "cps": cps, "duration": duration, "crange": crange, "srange": srange,
                "pairs": pairs,
                "summary": {"profile": prof, "profile_name": ASTF_PROFILES[prof]["name"], "cps": cps,
                            "duration": duration, "client_range": "-".join(crange),
                            "server_range": "-".join(srange), "pairs": pairs, "per_pair": per_pair}}

    # ------------------------------------------------------------------ test running
    def _run(self, kind, plan):
        try:
            self._switch(KIND_MODE[kind])
            self._set("running", "Running")
            used = sorted(p for k in plan["pairs"] for p in (2 * k, 2 * k + 1))
            with self.lock:
                down = [p for p in used if not self.port_info[p].get("link")]
                if down:
                    raise RuntimeError("%s no link. Check the cables to the device under test."
                                       % ("Port %d has" % down[0] if len(down) == 1 else
                                          "Ports %s and %d have" % (", ".join(str(p) for p in down[:-1]), down[-1])))
                if any(self.port_cfg[p]["mode"] == "L3" and self.port_warn[p] for p in used):
                    self._apply_ports()           # retry ARP now that the link may be up
                bad = [p for p in used if self.port_cfg[p]["mode"] == "L3" and self.port_warn[p]]
                if bad:
                    raise RuntimeError("Port %d: %s" % (bad[0], self.port_warn[bad[0]]))
            if kind == "stl":
                self._run_stl(plan)
            elif kind == "sweep":
                self._run_sweep(plan)
            else:
                self._run_astf(plan)
            if self.state in ("running", "stopping"):
                self._set("ready", "Ready")
        except Exception as e:
            traceback.print_exc()
            if self.test is not None:
                self.test["error"] = str(e)
                self.test["phase"] = "failed"
            ok = self.client is not None and self.mode is not None
            self._set("ready" if ok else "error", "Ready" if ok else "Traffic engine problem: %s" % e)

    def _sample_loop(self, active_fn, duration, extra_fn, t_offset=0.0):
        """Collect one sample per second until traffic stops, the user stops, or time is up."""
        c = self.client
        t0 = time.time()
        prev = None
        while True:
            time.sleep(1)
            with self.lock:
                st = c.get_stats(skip_zero=False) if self.mode == "astf" else c.get_stats()
                active = active_fn()
            now = time.time() - t0
            smp = {"t": round(t_offset + now, 1)}
            for p in range(self.nports):
                smp["tx%d" % p] = st[p]["tx_bps"]
                smp["rx%d" % p] = st[p]["rx_bps"]
                smp["opk%d" % p] = st[p]["opackets"]
                smp["ipk%d" % p] = st[p]["ipackets"]
            smp.update(extra_fn(st, prev))
            prev = st
            self.samples.append(smp)
            if len(self.samples) > MAX_SAMPLES:
                drop = len(self.samples) - MAX_SAMPLES
                self.samples = self.samples[drop:]
                self.sample_base += drop
            self.test["elapsed"] = round(t_offset + now)
            if self._stop_req.is_set():
                self.test["stopped_by_user"] = True
                return st
            if not active or now > duration + 5:
                return st

    def _run_stl(self, plan):
        self.test["phase"] = "running"
        self.test["result"] = self._stl_trial(plan)
        self.test["phase"] = "done"

    def _stl_trial(self, plan, t_offset=0.0):
        """Send the streams in `plan` for plan['duration'] seconds and return per-direction results."""
        c = self.client
        first_sample = len(self.samples)
        with self.lock:
            c.reset(ports=self._all_ports())
            self._apply_ports()
            tx_ports = []
            wsum = float(sum(w for _, w in plan["mix"]))
            for tx, (rx, pps) in plan["streams"].items():
                src, dst = self.port_cfg[tx]["ip"], self.port_cfg[rx]["ip"]
                streams = []
                for i, (size, w) in enumerate(plan["mix"]):
                    base = Ether() / IP(src=src, dst=dst) / UDP(sport=1025, dport=5001, chksum=0)
                    pkt = base / ("x" * max(0, size - 4 - len(base)))
                    vm = None
                    if plan["flows"] > 1:
                        vm = STLScVmRaw([
                            STLVmFlowVar(name="sp", min_value=1025, max_value=1024 + plan["flows"],
                                         size=2, op="inc"),
                            STLVmWrFlowVar(fv_name="sp", pkt_offset="UDP.sport"),
                        ])
                    streams.append(STLStream(packet=STLPktBuilder(pkt=pkt, vm=vm),
                                             mode=STLTXCont(pps=pps * w / wsum), name="s%d_%d" % (tx, i)))
                if plan["latency"]:
                    lpkt = Ether() / IP(src=src, dst=dst) / UDP(sport=1024, dport=5002, chksum=0) / ("y" * 82)
                    streams.append(STLStream(packet=STLPktBuilder(pkt=lpkt), mode=STLTXCont(pps=1000),
                                             flow_stats=STLFlowLatencyStats(pg_id=LAT_PG_BASE + tx),
                                             name="lat%d" % tx))
                c.add_streams(streams, ports=[tx])
                tx_ports.append(tx)
            c.clear_stats()
            c.start(ports=tx_ports, mult="1", duration=plan["duration"], force=True)
        self._set("running", "Sending traffic")

        pg_ids = [LAT_PG_BASE + tx for tx in tx_ports] if plan["latency"] else []

        def extra(st, prev):
            out = {}
            if pg_ids:
                with self.lock:
                    lat = c.get_pgid_stats(pg_ids).get("latency", {})
                for pg in pg_ids:
                    l = lat.get(pg, {}).get("latency", {})
                    if l:
                        out["lat%d" % (pg - LAT_PG_BASE)] = l.get("average", 0)
            return out

        try:
            self._sample_loop(lambda: c.is_traffic_active(ports=tx_ports), plan["duration"], extra, t_offset)
        finally:
            with self.lock:
                try:
                    c.stop(ports=tx_ports)
                except Exception:
                    pass
        time.sleep(1.0)                                       # let in-flight packets arrive
        with self.lock:
            st = c.get_stats()
            lat = c.get_pgid_stats(pg_ids) if pg_ids else {}
        res = {"directions": []}
        mine = self.samples[first_sample:]
        for tx, (rx, pps) in plan["streams"].items():
            sent, got = st[tx]["opackets"], st[rx]["ipackets"]
            lost = max(0, sent - got)
            d = {"pair": tx // 2, "from": tx, "to": rx, "sent": sent, "received": got, "lost": lost,
                 "loss_pct": (100.0 * lost / sent) if sent else 0.0,
                 "sent_bytes": st[tx]["obytes"], "received_bytes": st[rx]["ibytes"]}
            txs = [s["tx%d" % tx] for s in mine if s["tx%d" % tx] > 0]
            rxs = [s["rx%d" % rx] for s in mine if s["rx%d" % rx] > 0]
            d["avg_tx_bps"] = sum(txs) / len(txs) if txs else 0
            d["avg_rx_bps"] = sum(rxs) / len(rxs) if rxs else 0
            if pg_ids:
                l = lat.get("latency", {}).get(LAT_PG_BASE + tx, {})
                li = l.get("latency", {})
                ec = l.get("err_cntrs", {})
                if li:
                    d["latency"] = {"min": li.get("total_min"), "avg": li.get("average"),
                                    "max": li.get("total_max"), "jitter": li.get("jitter"),
                                    "out_of_order": ec.get("out_of_order", 0), "dup": ec.get("dup", 0)}
            res["directions"].append(d)
        return res

    # ------------------------------------------------------------------ packet size sweep (RFC 2544 style)
    def _run_sweep(self, plan):
        t_start = time.time()
        rows = []
        self.test["phase"] = "running"
        self.test["sweep"] = {"rows": rows, "current": None}
        tx_ports = [tx for tx, _ in plan["dirs"]]

        def trial(size, rate):
            if self._stop_req.is_set():
                raise _Stopped()
            if any(r["trials"] for r in rows):
                time.sleep(SWEEP_GAP)
            streams, _ = self._stream_rates(plan["dirs"], [(size, 1)], "percent", rate)
            tp = {"mix": [(size, 1)], "streams": streams, "duration": plan["trial"],
                  "flows": plan["flows"], "latency": plan["latency"]}
            self.test["sweep"]["current"] = {"size": size, "rate": round(rate, 2),
                                             "step": len(rows[-1]["trials"]) + 1}
            self._set("running", "Testing %d-byte packets at %.1f %% of the line" % (size, rate))
            res = self._stl_trial(tp, t_offset=time.time() - t_start)
            if self.test.get("stopped_by_user"):
                raise _Stopped()
            got = sum(d["received"] for d in res["directions"])
            worst = max(d["loss_pct"] for d in res["directions"])
            passed = all(d["sent"] > 0 and d["received"] > 0 for d in res["directions"]) and \
                worst <= plan["tolerance"] + 1e-12
            rows[-1]["trials"].append({"rate": round(rate, 2), "loss_pct": worst, "passed": passed})
            return passed, res, got

        def summarize(rate, res):
            lat = [d["latency"] for d in res["directions"] if d.get("latency")]
            return {"rate": round(rate, 2),
                    "gbps": sum(d["avg_rx_bps"] for d in res["directions"]),              # total of all directions
                    "mpps": sum(d["sent"] for d in res["directions"]) / float(plan["trial"]) / 1e6,
                    "loss_pct": max(d["loss_pct"] for d in res["directions"]),
                    "lat_avg": max(l["avg"] for l in lat) if lat else None,
                    "lat_max": max(l["max"] for l in lat) if lat else None,
                    "per_dir": [{"from": d["from"], "to": d["to"], "loss_pct": d["loss_pct"],
                                 "gbps": d["avg_rx_bps"]} for d in res["directions"]]}

        try:
            for size in plan["sizes"]:
                row = {"size": size, "status": "running", "trials": [], "best": None,
                       "line_mpps": sum(self._line_gbps(t) for t in tx_ports) * 1e9 / (8 * (size + 20)) / 1e6,
                       "line_gbps": sum(self._line_gbps(t) for t in tx_ports) * size / (size + 20.0)}
                rows.append(row)
                if plan["method"] == "fixed":
                    ok, res, got = trial(size, plan["rate"])
                    row["best"] = summarize(plan["rate"], res)
                    row["status"] = "pass" if ok else ("blocked" if not got else "loss")
                    continue
                lo, hi, rate, best = 0.0, 100.0, 100.0, None
                while True:
                    ok, res, got = trial(size, rate)
                    if ok:
                        lo, best = rate, (rate, res)
                    else:
                        hi = rate
                        if not got and lo == 0.0 and rate > 1.0:
                            ok1, res1, got1 = trial(size, 1.0)        # does anything get through at all?
                            if not got1:
                                row["status"] = "blocked"
                                break
                            if ok1:
                                lo, best = 1.0, (1.0, res1)
                            else:
                                hi = 1.0
                    if hi - lo <= plan["precision"]:
                        break
                    rate = (lo + hi) / 2.0
                if row["status"] != "blocked":
                    row["status"] = "pass" if best else "loss"
                    if best:
                        row["best"] = summarize(*best)
        except _Stopped:
            self.test["stopped_by_user"] = True
            if rows and rows[-1]["status"] == "running":
                rows[-1]["status"] = "stopped"
        self.test["sweep"]["current"] = None
        self.test["result"] = {"rows": rows}
        self.test["phase"] = "done"

    # ------------------------------------------------------------------ realistic traffic (ASTF)
    def _run_astf(self, plan):
        c = self.client
        self.test["phase"] = "running"
        pdef = ASTF_PROFILES[plan["profile"]]
        total_cps = sum(cps for _, cps, _ in pdef["caps"])
        mult = plan["cps"] / total_cps                    # TRex: mult multiplies the profile's total CPS
        ip_gen = ASTFIPGen(glob=ASTFIPGenGlobal(ip_offset="1.0.0.0"),
                           dist_client=ASTFIPGenDist(ip_range=plan["crange"], distribution="seq"),
                           dist_server=ASTFIPGenDist(ip_range=plan["srange"], distribution="seq"))
        caps = []
        for f, cps, port in pdef["caps"]:
            kw = {"file": os.path.join(AVL, f), "cps": cps}
            if port:
                kw["port"] = port
            caps.append(ASTFCapInfo(**kw))
        profile = ASTFProfile(default_ip_gen=ip_gen, cap_list=caps)
        clients = [2 * k for k in plan["pairs"]]
        servers = [2 * k + 1 for k in plan["pairs"]]
        mask = sum(1 << p for p in clients)
        with self.lock:
            c.reset()
            self._apply_ports()
            c.load_profile(profile)
            c.clear_stats()
            c.start(mult=mult, duration=plan["duration"], nc=True, block=False, client_mask=mask)
        self._set("running", "Sending traffic")

        def extra(st, prev):
            tr = st.get("traffic", {})
            cl, sv = tr.get("client", {}), tr.get("server", {})
            g = st.get("global", {})
            return {"cps": g.get("tx_cps", 0), "flows": cl.get("m_active_flows", 0),
                    "est": cl.get("m_est_flows", 0),
                    "drops": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0)}

        def active():
            stt = c.get_profiles_state()
            return any(v not in ("STATE_IDLE", "STATE_LOADED") for v in stt.values())

        try:
            self._sample_loop(active, plan["duration"], extra)
        finally:
            with self.lock:
                try:
                    c.stop(block=True)
                except Exception:
                    pass
        self.test["phase"] = "finishing"
        time.sleep(1.0)
        with self.lock:
            st = c.get_stats(skip_zero=False)
        tr = st.get("traffic", {})
        cl, sv = tr.get("client", {}), tr.get("server", {})
        errors = []
        for side, d in (("client", cl), ("server", sv)):
            for k, v in d.items():
                if k.startswith("err_") and v:
                    errors.append({"side": side, "name": ASTF_ERR_NAMES.get(k, k), "count": v})

        def avg_of(ports):
            vals = [sum(s["tx%d" % p] for p in ports) for s in self.samples]
            vals = [v for v in vals if v > 0]
            return sum(vals) / len(vals) if vals else 0

        cps_s = [s.get("cps", 0) for s in self.samples if s.get("cps", 0) > 0]
        self.test["result"] = {
            "attempted": cl.get("tcps_connattempt", 0) + cl.get("udps_connects", 0),
            "completed": cl.get("tcps_connects", 0) + cl.get("udps_connects", 0),
            "accepted": sv.get("tcps_accepts", 0) + sv.get("udps_accepts", 0),
            "dropped": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0),
            "timeouts": cl.get("tcps_rexmttimeo", 0) + sv.get("tcps_rexmttimeo", 0),
            "retransmits": cl.get("tcps_sndrexmitpack", 0) + sv.get("tcps_sndrexmitpack", 0),
            "client_bytes": cl.get("tcps_sndbyte", 0) + cl.get("udps_sndbyte", 0),
            "server_bytes": sv.get("tcps_sndbyte", 0) + sv.get("udps_sndbyte", 0),
            "avg_up_bps": avg_of(clients),
            "avg_down_bps": avg_of(servers),
            "avg_cps": sum(cps_s) / len(cps_s) if cps_s else 0,
            "peak_flows": max([s.get("flows", 0) for s in self.samples] or [0]),
            "per_pair": [{"pair": k, "up_bps": avg_of([2 * k]), "down_bps": avg_of([2 * k + 1]),
                          "sent": [st[2 * k]["opackets"], st[2 * k + 1]["opackets"]],
                          "received": [st[2 * k]["ipackets"], st[2 * k + 1]["ipackets"]]}
                         for k in plan["pairs"]],
            "errors": errors,
        }
        self.test["phase"] = "done"
