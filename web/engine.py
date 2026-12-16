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
import random
import time
import socket
import threading
import subprocess
import warnings
import ipaddress
import traceback

warnings.filterwarnings("ignore")

import sysconf  # noqa: E402
SYS = sysconf.load()
TREX_DIR = os.environ.get("TREX_DIR") or sysconf.TREX_LINK
TREX_CFG = os.environ.get("TREX_CFG", "/etc/trex_cfg.yaml")
IDENTIFY = os.path.join(sysconf.HELPER_DIR, "identify.py")       # blinks a port's light (root helper, own sudo rule)
IDENTIFY_SECONDS = 30
sys.path.insert(0, os.path.join(TREX_DIR, "automation/trex_control_plane/interactive"))

from trex.stl.api import (STLClient, STLStream, STLPktBuilder, STLTXCont, STLTXSingleBurst,  # noqa: E402
                          STLFlowLatencyStats, STLScVmRaw, STLVmFlowVar, STLVmWrFlowVar,
                          STLVmFixIpv4, Ether, IP, UDP)
from scapy.layers.inet6 import IPv6  # noqa: E402
from scapy.layers.l2 import Dot1Q  # noqa: E402
from results import ResultStore, summarize, title_of, downsample, percentiles, change_text  # noqa: E402
import results  # noqa: E402
import realtraffic  # noqa: E402
from alerts import Alerter, Throttle  # noqa: E402
from targets import TargetStore, summary_of, check_text, devices_and_versions, compare_versions  # noqa: E402
from soak import SoakWatcher  # noqa: E402
from checks import ChecksMixin  # noqa: E402
from routetest import RoutingMixin  # noqa: E402
from secbench import SecBenchMixin  # noqa: E402
from nat64test import Nat64Mixin  # noqa: E402
from overlaytest import OverlayMixin  # noqa: E402
from emutest import EmuMixin  # noqa: E402
import overlay  # noqa: E402
import nat64  # noqa: E402
import health  # noqa: E402
import replay  # noqa: E402
import diagcap  # noqa: E402
import vlantest  # noqa: E402
import gtpu  # noqa: E402
import gtpmtu  # noqa: E402
from trex.astf.api import (ASTFClient, ASTFProfile, ASTFIPGen, ASTFIPGenDist,  # noqa: E402
                           ASTFIPGenGlobal, ASTFCapInfo, ASTFProgram, ASTFTCPClientTemplate,
                           ASTFTCPServerTemplate, ASTFTemplate, ASTFGlobalInfo)

RPC_PORT = 4501
ROUTE_UNIT_FILE = "/etc/systemd/system/trex-route.service"
EMU_UNIT_FILE = "/etc/systemd/system/trex-emu.service"
ASTFGTP_UNIT_FILE = "/etc/systemd/system/trex-astfgtp.service"
UNITS = {"stl": "trex-stl.service", "astf": "trex-astf.service", "route": "trex-route.service", "emu": "trex-emu.service",
         "astfgtp": "trex-astfgtp.service"}
MODE_NAMES = {"stl": "Traffic blast", "astf": "Realistic traffic", "route": "Routing", "emu": "Emulated clients",
              "astfgtp": "Realistic traffic in GTP-U"}
ASTF_MODES = ("astf", "astfgtp")           # stateful TRex (the second in software mode, for GTP-U tunnels)
KIND_MODE = {"stl": "stl", "sweep": "stl", "burst": "stl", "qos": "stl", "failover": "stl", "rfc2544": "stl", "replay": "stl", "y1564": "stl", "mac": "stl", "vlan": "stl", "gtpu": "stl", "gtpmtu": "stl", "routing": "route", "nat64": "stl", "overlay": "stl", "emu": "emu", "astf": "astf", "soak": None,   # test kind -> TRex server mode
             "cpsmax": "astf", "concmax": "astf", "rfc9411": "astf"}
MAX_SOAK_HOURS = 168
RFC_TRIAL, RFC_LAT_TRIAL, RFC_B2B_REPEATS, RFC_B2B_MS = 60, 120, 50, 2000      # RFC 2544 section 24 and 26.4
CONFIRM_TRIES = 5
CONN_REQ = b"GET /trex-test HTTP/1.1\r\nHost: trex\r\n\r\n"
CONN_RESP = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"
LIMIT_GAP = 4                       # seconds between steps of the connection-rate search (old flows finish)
SUITE_GAP = 3                       # seconds between suite steps
MAX_SAMPLES = 3600
SWEEP_GAP = 2                       # seconds of silence between sweep steps (lets queues drain)
IMIX = [(64, 7), (594, 4), (1518, 1)]          # classic "simple IMIX": size, weight
MIN_FRAME, MAX_FRAME = 64, 9216                 # frame size incl. CRC; trex_cfg port_mtu must cover MAX_FRAME
MAX_MIX_ROWS = 10
LAT_PG_BASE = 100                   # latency stream pg_id = LAT_PG_BASE + sending port
QOS_PG_BASE = 200                   # QoS: pg_id = QOS_PG_BASE + 8 * sending port + class
QOS_MAX_CLASSES = 4
MAC_PG = 900                        # MAC table test: pg_id of the probe frames (counted one by one at the receiving port)
MAC_PROBE_PPS = 50000               # probe frames per second
MAC_FIRST = 1024                    # the table size search starts with this many addresses
MAC_MAX = 1 << 24                   # at most 16,777,216 addresses per test
# packet capture after a failed packet test: the test's own packets again, slowly, in service mode
CAPTURE_KINDS = ("stl", "qos", "y1564", "sweep", "rfc2544", "burst", "soak")
DIAG_PKTS = 100                      # packets per direction and packet type (fewer with many directions)
DIAG_PPS = 100                       # per direction and packet type
DIAG_BUDGET = 2000                   # packets sent in all
DIAG_LIMIT = 6000                    # packets kept in the capture (sent + received + the device's own)
DIAG_LISTEN = 1.0                    # seconds of listening before sending: STP, LLDP, ARP from the device
DIAG_TAIL = 1.5                      # seconds of listening after the last packet: late answers, ICMP errors
VLAN_COPIES = 20
VLAN_DST_MAC_PKT = 1             # STLStreamDstMAC_PKT: send the destination MAC written in the frame                     # VLAN separation test: copies of each frame (per VLAN, kind and direction)
VLAN_TOTAL_PPS = 4000                # all its frames together (service mode: the frames are captured in software)
QOS_SAMPLE_PPS = 10000              # timestamped packets per class and port (the rest of the class is plain)
QOS_PRESETS = {
    "voice_video": [{"name": "Voice", "dscp": 46, "size": 128, "rate": 2, "priority": True},
                    {"name": "Video", "dscp": 34, "size": 1024, "rate": 18, "priority": True},
                    {"name": "Normal traffic", "dscp": 0, "size": "imix", "rate": 80, "priority": False}],
    "voice": [{"name": "Voice", "dscp": 46, "size": 128, "rate": 5, "priority": True},
              {"name": "Normal traffic", "dscp": 0, "size": "imix", "rate": 95, "priority": False}],
}
Y1564_MAX = 8                       # services; pg_id QOS_PG_BASE + 8 * port + service
Y1564_STEPS = [25, 50, 75, 100]     # % of CIR (ITU-T Y.1564 section 8.1.2)
Y1564_PRESETS = {
    "voice_video_data": [
        {"name": "Voice", "dscp": 46, "size": 128, "cir": 10, "eir": 0, "flr": 0.01, "ftd": 10000, "fdv": 2000},
        {"name": "Video", "dscp": 34, "size": 1024, "cir": 100, "eir": 0, "flr": 0.01, "ftd": 20000, "fdv": 5000},
        {"name": "Data", "dscp": 0, "size": "imix", "cir": 200, "eir": 100, "flr": 0.1, "ftd": 30000, "fdv": None}],
    "one": [{"name": "Ethernet service", "dscp": 0, "size": 1518, "cir": 1000, "eir": 0, "flr": 0.01, "ftd": 10000, "fdv": 5000}],
}
AVL = os.path.join(TREX_DIR, "avl")

ASTF_PROFILES = realtraffic.MIXES                 # realistic traffic mixes (realtraffic.py)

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
    "err_cwf": "Packets for connections the client had already closed (late resends)",
    "err_dct": "Flows dropped by client limit",
    "err_redirect_rx": "Internal packet redirect error",
    "err_fragments_ipv4_drop": "IPv4 fragments dropped",
    "err_c_tuple_err": "Client tuple generator error",
    "err_rx_throttled": "Receive throttled",
}

# TRex counters that do not mean a connection failed: listed in the result, but they do not fail the test.
# err_cwf ("client pkt without flow"): a late resend (a FIN, an ACK) that reaches the client after it closed the connection.
ASTF_MINOR_ERRS = ("err_cwf",)


# ----------------------------------------------------------------------------- test suites
# Every step is (name, kind, params, criteria). Steps run one after the other; the engine
# switches between stateless and realistic mode by itself.
def _suite_quick(sp):
    base = {"pairs": sp["pairs"], "direction": sp["direction"], "flows": 100, "latency": True}
    crit = {"max_loss_pct": sp["max_loss_pct"]}
    return [
        ("Small packets (64 B) at 10 % of the line", "stl",
         dict(base, frame_size=64, rate_unit="percent", rate_value=10, duration=20), crit),
        ("Large packets (1518 B) at 50 % of the line", "stl",
         dict(base, frame_size=1518, rate_unit="percent", rate_value=50, duration=20), crit),
        ("Mixed sizes (IMIX) at 50 % of the line", "stl",
         dict(base, frame_size="imix", rate_unit="percent", rate_value=50, duration=20), crit),
        ("Web connections, 100 per second", "astf",
         {"pairs": sp["pairs"], "profile": "http", "cps": 100, "duration": 30,
          "client_range": sp["client_range"], "server_range": sp["server_range"]}, {}),
    ]


def _suite_switch(sp):
    sizes = [64, 128, 256, 512, 1024, 1280, 1518] + ([9216] if sp["jumbo"] else [])
    crit = {"max_loss_pct": sp["max_loss_pct"]}
    return [
        ("Line rate at every packet size", "sweep",
         {"pairs": sp["pairs"], "direction": sp["direction"], "sizes": sizes, "method": "fixed", "rate": 100,
          "trial": 30, "tolerance": sp["max_loss_pct"], "flows": 100, "latency": True}, crit),
        ("Mixed sizes (IMIX) at line rate for 2 minutes", "stl",
         {"pairs": sp["pairs"], "direction": sp["direction"], "frame_size": "imix", "rate_unit": "percent",
          "rate_value": 100, "duration": 120, "flows": 100, "latency": True}, crit),
    ]


def _suite_firewall(sp):
    cps = sp["expect_cps"] or 1000
    steps = [
        ("Maximum throughput per packet size (RFC 2544)", "sweep",
         {"pairs": sp["pairs"], "direction": sp["direction"], "sizes": [64, 512, 1518], "method": "search",
          "trial": 10, "tolerance": sp["max_loss_pct"], "precision": 2, "flows": 1000, "latency": True},
         {"expect_gbps": sp["expect_gbps"]} if sp["expect_gbps"] else {}),
    ]
    imix = {"pairs": sp["pairs"], "direction": sp["direction"], "frame_size": "imix", "duration": 60,
            "flows": 1000, "latency": True}
    if sp["expect_gbps"]:
        n_tx = len(sp["pairs"]) * (2 if sp["direction"] == "both" else 1)
        imix.update(rate_unit="gbps", rate_value=round(sp["expect_gbps"] / n_tx, 3), _fallback_percent=100)
        name = "Mixed sizes (IMIX) at the expected %g Gbit/s" % sp["expect_gbps"]
    else:
        imix.update(rate_unit="percent", rate_value=100)
        name = "Mixed sizes (IMIX) at line rate"
    steps.append((name, "stl", imix, {"max_loss_pct": sp["max_loss_pct"]}))
    rng = {"client_range": sp["client_range"], "server_range": sp["server_range"], "pairs": sp["pairs"]}
    steps.append(("Web connections, %s per second" % format(int(cps), ","), "astf",
                  dict(rng, profile="http", cps=cps, duration=60),
                  {"expect_cps": sp["expect_cps"]} if sp["expect_cps"] else {}))
    steps.append(("Enterprise traffic mix, %s connections per second" % format(int(cps), ","), "astf",
                  dict(rng, profile="mix", cps=cps, duration=60), {}))
    return steps


SUITES = {
    "quick": {"name": "Quick health check", "build": _suite_quick,
              "desc": "A short check that the device forwards small, large and mixed packets and real "
                      "connections. Good first test after cabling or a configuration change."},
    "switch": {"name": "Switch line-rate test", "build": _suite_switch,
               "desc": "Checks that a switch forwards every packet size at full line rate without loss, "
                       "then mixed sizes for 2 minutes."},
    "firewall": {"name": "Firewall / router acceptance test", "build": _suite_firewall,
                 "desc": "Measures the maximum throughput (RFC 2544), then runs mixed traffic and real "
                         "connections. Enter the datasheet values to get pass/fail against them."},
}


def read_trex_cfg(path=TREX_CFG):
    """Pull the few values the UI needs out of the TRex config (simple parser, no yaml dependency)."""
    info = {"interfaces": [], "line_gbps": None}
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return info
    m = re.search(r"^\s*-?\s*interfaces\s*:\s*\[([^\]]*)\]", text, re.M)
    if m:
        info["interfaces"] = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
    m = re.search(r"^\s*port_bandwidth_gb\s*:\s*([0-9.]+)", text, re.M)
    if m:
        info["line_gbps"] = float(m.group(1))
    m = re.search(r"^### Generated by the TRex Traffic Tester installer on (\S+) \(([^)]*)\)", text, re.M)
    info["generated"] = {"host": m.group(1), "date": m.group(2)} if m else None
    info["models"] = {int(m.group(1)): m.group(2).strip()
                      for m in re.finditer(r"^### Port (\d+): \S+ (?:\S+ )?(.*)$", text, re.M)}
    return info


def _sysread(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def port_hardware(pci, model=""):
    """What Linux knows about the PCI function TRex uses (read-only, no root needed)."""
    full = pci if pci.count(":") == 2 else "0000:" + pci
    dev = "/sys/bus/pci/devices/" + full
    hw = {"pci": pci, "model": model, "linux_name": "", "driver": "", "numa": None, "mac": "", "firmware": "",
          "present": os.path.isdir(dev)}
    if not hw["present"]:
        return hw
    if os.path.exists(dev + "/driver"):
        hw["driver"] = os.path.basename(os.path.realpath(dev + "/driver"))
    n = _sysread(dev + "/numa_node")
    hw["numa"] = max(0, int(n)) if n.lstrip("-").isdigit() else None
    try:
        names = sorted(os.listdir(dev + "/net"))
    except OSError:
        names = []
    if names:
        hw["linux_name"] = names[0]
        hw["mac"] = _sysread("/sys/class/net/%s/address" % names[0])
        try:
            r = subprocess.run(["ethtool", "-i", names[0]], capture_output=True, text=True, timeout=3)
            m = re.search(r"firmware-version:\s*(\S+)", r.stdout)
            hw["firmware"] = m.group(1) if m else ""
        except Exception:
            pass
    return hw


def default_port_cfg(p):
    """Port p gets 192.168.<10*(p+1)>.2 with gateway .1 (pair 0: .10/.20, pair 1: .30/.40, ...)."""
    net = 10 * (p + 1) if p < 25 else 250
    return {"mode": "L2", "ip": "192.168.%d.2" % net, "gw": "192.168.%d.1" % net, "dst_mac": "",
            "vlan": "", "vlan_outer": "", "ipv6": "2001:db8:%d::2" % net}


def _vlan_id(v, label):
    v = str(v if v is not None else "").strip()
    if not v:
        return ""
    try:
        n = int(v)
    except ValueError:
        raise ValueError("%s must be a number from 1 to 4094" % label)
    if not 1 <= n <= 4094:
        raise ValueError("%s must be a number from 1 to 4094" % label)
    return n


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


class _Availability:
    """Y.1564 availability per service and sending port, from per-second loss of the timestamped packets
    (ITU-T Y.1563): a second with more than 50 % loss is severely errored; 10 of them in a row start unavailable
    time (counting those 10 s), 10 good seconds in a row end it."""

    def __init__(self, nserv, tx_ports):
        self.last, self.state = {}, {}
        self.keys = [(si, tx) for si in range(nserv) for tx in tx_ports]
        for k in self.keys:
            self.state[k] = {"secs": 0, "unavail": 0, "down": False, "run": 0}

    def add(self, allpg):
        fs = allpg.get("flow_stats") or {}
        for si, tx in self.keys:
            f = fs.get(QOS_PG_BASE + 8 * tx + si) or {}
            sent, got = (f.get("tx_pkts") or {}).get("total", 0), (f.get("rx_pkts") or {}).get("total", 0)
            s0, g0 = self.last.get((si, tx), (0, 0))
            self.last[(si, tx)] = (sent, got)
            ds, dg = sent - s0, got - g0
            if ds <= 0:
                continue
            self.tick((si, tx), (ds - dg) / float(ds) > 0.5)

    def tick(self, k, bad):
        s = self.state[k]
        s["secs"] += 1
        if s["down"]:
            s["unavail"] += 1
            s["run"] = s["run"] + 1 if not bad else 0
            if s["run"] >= 10:                      # back: the last 10 good seconds were available after all
                s["down"], s["unavail"], s["run"] = False, s["unavail"] - 10, 0
        else:
            s["run"] = s["run"] + 1 if bad else 0
            if s["run"] >= 10:                      # down: the 10 bad seconds count as unavailable
                s["down"], s["unavail"], s["run"] = True, s["unavail"] + 10, 0

    def unavailable(self, si, tx):
        return self.state[(si, tx)]["unavail"]

    def availability(self, si, tx):
        s = self.state[(si, tx)]
        return 100.0 * (1 - s["unavail"] / float(s["secs"])) if s["secs"] else None


class _Stopped(Exception):
    pass


class Engine(ChecksMixin, RoutingMixin, SecBenchMixin, Nat64Mixin, OverlayMixin, EmuMixin):
    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.ports_file = os.path.join(data_dir, "ports.json")
        self.lock = threading.RLock()        # guards the TRex client
        self.client = None
        self.mode = None                     # 'stl' | 'astf' | None
        self._emu_hung = False               # TRex's EMU server stopped answering: restart its mode before the next test
        self.state = "offline"               # offline | switching | ready | running | stopping | error
        self.message = "Starting up..."
        self.cfg_info = read_trex_cfg()
        self.hostname = socket.gethostname()
        self.nports = max(2, len(self.cfg_info["interfaces"]) // 2 * 2)
        self.port_cfg = self._load_ports()
        self.port_info = [{} for _ in range(self.nports)]
        self.port_warn = ["" for _ in range(self.nports)]
        self.hardware = self._read_hardware()
        self.test = None                     # dict describing current / last test
        self._step_samples = {}
        self.results = ResultStore(data_dir)
        self.targets = TargetStore(data_dir)
        self.pcaps = replay.Library(data_dir)
        self.alerter = Alerter(data_dir, self.hostname)
        self.step_gap = SWEEP_GAP                # silence between Y.1564 steps (the tests set it to 0)
        self.on_finished = None                  # called with the test when it has been saved (the queue uses it)
        self._soak = None
        self.job = None                      # last setup check / packet capture (not a saved test)
        self.samples = []
        self.sample_base = 0                 # index of samples[0] (for incremental polling)
        self._stop_req = threading.Event()
        self.identify_cmd = ["sudo", "-n", SYS["python"], IDENTIFY]   # the tests point this at a fake helper
        self._blink = {}                     # port -> time its light stops blinking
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

    def _read_hardware(self):
        ifs, models = self.cfg_info["interfaces"], self.cfg_info.get("models", {})
        return {"ports": [port_hardware(pci, models.get(p, "")) for p, pci in enumerate(ifs)],
                "generated": self.cfg_info.get("generated"), "cfg": TREX_CFG,
                "trex": os.path.basename(os.path.realpath(TREX_DIR)) if os.path.isdir(TREX_DIR) else None}

    def _save_ports(self):
        tmp = self.ports_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.port_cfg, f, indent=2)
        os.replace(tmp, self.ports_file)

    @staticmethod
    def _systemctl(*args):
        return subprocess.run(["sudo", "-n", SYS["systemctl"]] + list(args),
                              capture_output=True, text=True, timeout=90)

    @staticmethod
    def _unit_active(unit):
        r = subprocess.run([SYS["systemctl"], "is-active", unit], capture_output=True, text=True)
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
            if mode == "emu" and self._emu_hung:          # it does not come back by itself
                self._emu_hung = False
                self._set("switching", "Restarting the emulated-clients mode (its EMU server stopped answering)...")
                self._disconnect()
                self.mode = None
                self._systemctl("stop", UNITS["emu"])
                deadline = time.time() + 40
                while self._rpc_open() or self._unit_active(UNITS["emu"]):
                    if time.time() > deadline:
                        raise RuntimeError("the emulated-clients mode did not stop")
                    time.sleep(0.5)
                time.sleep(2)
            if self.mode == mode and self.client is not None and self.client.is_connected():
                return
            self._set("switching", "Starting the traffic engine in '%s' mode (takes about 15 seconds)..."
                      % MODE_NAMES[mode])
            self._disconnect()
            self.mode = None
            if not self._unit_active(UNITS[mode]):
                # Stop the other mode first and wait until it has fully released the ports.
                # (Relying on Conflicts= alone lets systemd stop and start in parallel.)
                others = [u for m, u in UNITS.items() if m != mode]
                if mode == "route" and not os.path.exists(ROUTE_UNIT_FILE):
                    raise RuntimeError("the routing mode is not installed on this tester yet: run sudo ./install.sh once more")
                if mode == "emu" and not os.path.exists(EMU_UNIT_FILE):
                    raise RuntimeError("the emulated-clients mode is not installed on this tester yet: run sudo ./install.sh once more")
                if mode == "astfgtp" and not os.path.exists(ASTFGTP_UNIT_FILE):
                    raise RuntimeError("realistic traffic in GTP-U is not installed on this tester yet: run sudo ./install.sh once more")
                for other in others:
                    if self._unit_active(other):
                        self._systemctl("stop", other)
                deadline = time.time() + 40
                while self._rpc_open() or any(self._unit_active(o) for o in others):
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
            cls = ASTFClient if mode in ASTF_MODES else STLClient          # the routing mode is stateless TRex too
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
                c.reset() if mode in ASTF_MODES else c.reset(ports=self._all_ports())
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
                tags = self._tags(p)
                try:
                    c.set_vlan(ports=[p], vlan=tags or None)       # tags TRex's own ARP / neighbour packets
                except Exception as e:
                    warns[p] = "Could not set the VLAN: %s" % e
                if cfg["mode"] == "L3" and cfg.get("ipv6"):
                    try:
                        c.conf_ipv6(p, True, cfg["ipv6"])           # answer the device's IPv6 neighbour requests
                    except Exception:
                        pass
                if cfg["mode"] == "L3":
                    try:
                        c.set_l3_mode(p, cfg["ip"], cfg["gw"], vlan=tags or None)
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

    # ------------------------------------------------------------------ port light
    def _blink_left(self, port):
        return max(0, int(round(self._blink.get(port, 0) - time.time())))

    def identify(self, port):
        """Blink a port's light for IDENTIFY_SECONDS, to find it on the server. Returns the seconds it blinks."""
        if not isinstance(port, int) or isinstance(port, bool) or not 0 <= port < self.nports:
            raise ValueError("No such port")
        if self._blink_left(port):
            return self._blink_left(port)
        if self.identify_cmd[:2] == ["sudo", "-n"] and not os.path.exists(IDENTIFY):
            raise ValueError("Blinking a port's light is not installed on this tester yet: run sudo ./install.sh once more")
        proc = subprocess.Popen(self.identify_cmd + [str(port)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True)
        try:
            out, _ = proc.communicate(timeout=2)            # errors come at once; a blinking light takes 30 s
        except subprocess.TimeoutExpired:
            self._blink[port] = time.time() + IDENTIFY_SECONDS
            threading.Thread(target=self._reap_blink, args=(proc, port), daemon=True).start()
            return IDENTIFY_SECONDS
        if proc.returncode == 0:
            return 0
        out = (out or "").strip()
        if "password is required" in out or "not allowed" in out or "sudo:" in out:
            raise ValueError("The tester may not blink port lights yet: run sudo ./install.sh once more")
        raise ValueError(out.splitlines()[-1] if out else "Could not blink the port's light")

    def _reap_blink(self, proc, port):
        try:
            proc.communicate(timeout=IDENTIFY_SECONDS + 30)
        except subprocess.TimeoutExpired:
            pass
        self._blink.pop(port, None)

    # ------------------------------------------------------------------ public API
    def status(self, since=0):
        since = max(int(since), self.sample_base)
        start = since - self.sample_base
        return {
            "state": self.state,
            "message": self.message,
            "mode": self.mode,
            "ports": [dict(cfg=self.port_cfg[p], info=self.port_info[p], warning=self.port_warn[p],
                           speed=self.port_info[p].get("speed"), blink=self._blink_left(p)) for p in range(self.nports)],
            "pairs": self.npairs,
            "test": self.test,
            "job": self.job,
            "samples": self.samples[start:],
            "next": self.sample_base + len(self.samples),
            "profiles": {k: v["name"] for k, v in ASTF_PROFILES.items()},
            "traffic": {"mixes": {k: {"name": v["name"], "bytes_per_conn": round(realtraffic.bytes_per_conn(v["caps"])),
                                      "apps": realtraffic.app_shares(v["caps"])} for k, v in ASTF_PROFILES.items()},
                        "apps": {k: {"name": v["name"], "what": v["what"],
                                     "bytes_per_conn": round(realtraffic.bytes_per_conn([(f, w, None) for f, w in v["caps"]]))}
                                 for k, v in realtraffic.APPS.items()}},
            "suites": {k: {"name": v["name"], "desc": v["desc"]} for k, v in SUITES.items()},
            "host": self.hostname,
            "line_gbps": max(self._line_gbps(p) for p in range(self.nports)),
        }

    def hardware_info(self):
        return self.hardware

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
            vlan = _vlan_id(cfg.get("vlan"), "Port %d: VLAN" % p)
            outer = _vlan_id(cfg.get("vlan_outer"), "Port %d: outer VLAN" % p)
            if outer and not vlan:
                raise ValueError("Port %d: an outer VLAN (QinQ) needs the inner VLAN too" % p)
            v6 = str(cfg.get("ipv6", "")).strip()
            if v6:
                try:
                    v6 = str(ipaddress.IPv6Address(v6))
                except Exception:
                    raise ValueError("Port %d: '%s' is not a valid IPv6 address" % (p, v6))
            new.append({"mode": mode, "ip": ip, "gw": gw, "dst_mac": mac, "vlan": vlan, "vlan_outer": outer, "ipv6": v6})
        self.port_cfg = new
        self._save_ports()
        with self.lock:
            if self.client is not None and self.state == "ready":
                self._apply_ports()
                self._refresh_ports()
        return self.port_warn

    def stop(self):
        if self.test and self.test.get("phase") not in ("done", "failed") and \
                self.state in ("running", "switching"):
            self._stop_req.set()

    def _plan(self, kind, params):
        if kind == "stl":
            return self._plan_stl(params)
        if kind == "astf":
            return self._plan_astf(params)
        if kind == "sweep":
            return self._plan_sweep(params)
        if kind == "burst":
            return self._plan_burst(params)
        if kind == "qos":
            return self._plan_qos(params)
        if kind == "y1564":
            return self._plan_y1564(params)
        if kind == "mac":
            return self._plan_mac(params)
        if kind == "vlan":
            return self._plan_vlan(params)
        if kind == "gtpu":
            return self._plan_gtpu(params)
        if kind == "routing":
            return self._plan_routing(params)
        if kind == "gtpmtu":
            return self._plan_gtpmtu(params)
        if kind == "failover":
            return self._plan_failover(params)
        if kind == "rfc2544":
            return self._plan_rfc2544(params)
        if kind == "replay":
            return self._plan_replay(params)
        if kind == "suite":
            return self._plan_suite(params)
        if kind == "soak":
            return self._plan_soak(params)
        if kind == "cpsmax":
            return self._plan_cpsmax(params)
        if kind == "rfc9411":
            return self._plan_rfc9411(params)
        if kind == "nat64":
            return self._plan_nat64(params)
        if kind == "overlay":
            return self._plan_overlay(params)
        if kind == "emu":
            return self._plan_emu(params)
        if kind == "concmax":
            return self._plan_concmax(params)
        raise ValueError("unknown test type")

    _start_lock = threading.Lock()

    def start(self, kind, params, device="", version="", schedule=None, queue=None):
        """Start a test in the background; returns its result id."""
        with self._start_lock:
            return self._start(kind, params, device, version, schedule, queue)

    def idle(self):
        """Ready, and the last test is completely finished (saved, alerts sent)."""
        return self.state == "ready" and (self.test is None or bool(self.test.get("finished")))

    def _start(self, kind, params, device, version, schedule, queue=None):
        if self.state in ("running", "stopping", "switching"):
            raise ValueError("A test is already running. Stop it first or wait until it ends.")
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        request = json.loads(json.dumps(params))
        plan = self._plan(kind, params)
        self._stop_req.clear()
        self._new_samples(None)
        self.test = {"id": self.results.new_id(), "kind": kind, "params": plan["summary"], "started": time.time(),
                     "duration": plan["duration"], "result": None, "error": None, "phase": "preparing",
                     "device": str(device or "")[:200], "version": str(version or "")[:100], "epoch": 0, "saved": False,
                     "request": request, "schedule": schedule, "queue": queue}
        self.test["title"] = title_of(kind, plan["summary"])
        self.test["ghost"] = self._ghost(self.test)
        if kind == "suite":
            self.test["suite"] = {"current": None, "steps": [
                {"name": st["name"], "kind": st["kind"], "params": st["plan"]["summary"], "status": "waiting",
                 "duration": st["plan"]["duration"], "phase": None, "result": None, "error": None}
                for st in plan["steps"]]}
        self._set("running", "Preparing the test...")
        threading.Thread(target=self._run, args=(kind, plan), daemon=True).start()
        return self.test["id"]

    def _ghost(self, t):
        """The last run of this same test, for the faded line in the live chart (the page loads its samples)."""
        if t["kind"] in ("suite", "soak"):
            return None
        try:
            x = self.results.last_like(t["kind"], t["title"], t["params"].get("pairs"), t["device"], t["id"])
        except Exception:
            traceback.print_exc()
            return None
        return x and {"id": x["id"], "started": x.get("started"), "version": x.get("version") or "", "status": x.get("status")}

    def _new_samples(self, t):
        """Start a fresh live sample series (new test or new suite step)."""
        self.samples = []
        if t is None or not t.get("suite"):
            self._soak = None
        self.sample_base += 10 ** 6       # make old sample indexes invalid for pollers
        if t is not None:
            t["epoch"] = t.get("epoch", 0) + 1

    # ------------------------------------------------------------------ saved results
    def list_results(self):
        out = self.results.list()
        for e in out:
            sm = summary_of(self.targets.check(e))
            if sm:
                e["targets"] = sm
        return out

    def get_result(self, rid):
        rec = self.results.get(rid)
        try:
            rec["previous"] = self.results.previous(rec)
            rec["targets"] = self.targets.check(rec)
        except Exception:
            traceback.print_exc()
        return rec

    # ------------------------------------------------------------------ device targets and versions
    def target_list(self, device=None):
        return self.targets.list(device)

    def target_save(self, body):
        return self.targets.save(body)

    def target_delete(self, tid):
        self.targets.delete(tid)

    def compare(self, ids=None, like=None):
        """Many results side by side: the given ids, or the latest runs of the same test of the same device as result like."""
        if like:
            ids = self.results.history(like)
            if len(ids) < 2:
                raise ValueError("This is the only saved run of this test on this device: nothing to compare with yet")
        ids = list(dict.fromkeys(i for i in (ids or []) if i))
        if not 2 <= len(ids) <= results.COMPARE_MAX:
            raise ValueError("Pick between 2 and %d results to compare" % results.COMPARE_MAX)
        return results.compare_many([self.results.get(i) for i in ids])

    def versions(self, device=None, a=None, b=None):
        idx = list(self.results.index)
        if device is None:
            return {"devices": devices_and_versions(idx)}
        return compare_versions(idx, device, a, b, self.targets)

    def update_result(self, rid, device=None, notes=None, version=None):
        return self.results.update(rid, device, notes, version)

    def delete_result(self, rid):
        if self.test and self.test.get("id") == rid and self.state == "running":
            raise ValueError("This test is still running")
        self.results.delete(rid)

    def _save_result(self, t):
        try:
            p = t["params"]
            used = sorted(q for k in (p.get("pairs") or [0]) for q in (2 * k, 2 * k + 1))
            hw = self.hardware.get("ports", [])
            rec = {k: t.get(k) for k in ("id", "kind", "title", "device", "version", "started", "params", "request", "schedule", "queue",
                                         "result", "error",
                                         "stopped_by_user", "duration", "capture")}
            rec.update(notes="", ended=time.time(), host=self.hostname, mode=self.mode,
                       ports=[{"port": q, "cfg": self.port_cfg[q], "speed": self.port_info[q].get("speed"),
                               "hw": hw[q] if q < len(hw) else {}} for q in used if q < self.nports])
            if t["kind"] == "suite":
                rec["result"] = {"steps": [dict(s, samples=self._step_samples.get(i, []))
                                           for i, s in enumerate(t["suite"]["steps"])]}
                rec["summary"] = summarize("suite", p, rec["result"], t.get("error"), t.get("stopped_by_user"))
            else:
                rec["samples"] = downsample(self.samples)
                if t["kind"] == "soak" and self._soak is not None:
                    rec["soak"] = {"minutes": self._soak.minutes, "events": self._soak.events,
                                   "limits": t["soak"]["limits"]}
                rec["summary"] = summarize(t["kind"], p, t.get("result"), t.get("error"), t.get("stopped_by_user"))
            self.results.save(rec)
            try:
                prev = self.results.previous(rec)
            except Exception:
                traceback.print_exc()
                prev = None
            if prev and (prev["worse"] or prev["better"]):
                t["regression"] = {k: prev[k] for k in ("id", "started", "version", "worse", "better")}
            try:
                t["targets_missed"] = [c for c in self.targets.check(rec) if not c["ok"]]
            except Exception:
                traceback.print_exc()
            t["saved"] = True
            t["summary"] = {k: rec["summary"][k] for k in ("status", "headline")}
        except Exception:
            traceback.print_exc()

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
        opts = self._pkt_opts(prm, dirs)
        gtp = self._gtp_opts(prm.get("gtp"), dirs, opts)
        if gtp:                                           # inside GTP-U tunnels: the tunnels spread the traffic
            opts["gtp"], flows = gtp, 1
            latency = latency and gtp["setup"] == "transport"
        mix = self._fit_mix(mix, dirs, opts)
        streams, avg_l2 = self._stream_rates(dirs, mix, unit, value)
        summary = dict({"direction": direction, "pairs": pairs, "frame_size": prm.get("frame_size", 64),
                        "rate_value": value, "mix": [[s, w] for s, w in mix], "avg_size": round(avg_l2, 1),
                        "rate_unit": unit, "duration": duration, "flows": flows, "latency": latency},
                       **self._pkt_summary(opts, dirs))
        if gtp:
            drop = "upf" if gtp["setup"] == "transport" else "dl_teid"
            summary["gtp"] = dict(((k, v) for k, v in gtp.items() if k != drop), ue_range=gtpu.ue_range(gtp))
        return {
            "dirs": dirs, "pairs": pairs, "mix": mix, "streams": streams, "duration": duration, "flows": flows,
            "latency": latency, "pkt": opts, "summary": summary,
        }

    def _gtp_opts(self, gp, dirs, opts):
        """The GTP-U tunnel settings of a traffic blast or long test (None: plain packets). Checks the ports."""
        if not gp:
            return None
        if not isinstance(gp, dict):
            gp = {}
        if opts.get("ipv6"):
            raise ValueError("Inside GTP-U tunnels the test traffic is IPv4 for now: choose IPv4")
        g = gtpu.settings(gp)
        used = sorted({p for d in dirs for p in d})
        for p in used:
            if not self.port_cfg[p].get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % p)
        if g["setup"] == "upf":
            l2 = [p for p in used if self.port_cfg[p]["mode"] != "L3"]
            if l2:
                raise ValueError("With a UPF, both ports must be set to Router (L3) under Change port settings, with the "
                                 "UPF (or a router in front of it) as gateway: port %d is not" % l2[0])
        return g

    def _plan_qos(self, prm):
        """Priority classes (DSCP) next to normal traffic; checks that priority traffic is not lost or delayed."""
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "ab"), pairs)
        opts = self._pkt_opts(dict(prm, dscp=0), dirs)
        raw = prm.get("classes") or QOS_PRESETS["voice_video"]
        if not isinstance(raw, list) or not 2 <= len(raw) <= QOS_MAX_CLASSES:
            raise ValueError("Use 2 to %d traffic classes" % QOS_MAX_CLASSES)
        classes, total = [], 0.0
        for i, c in enumerate(raw):
            name = str(c.get("name") or "Class %d" % (i + 1)).strip()[:40]
            try:
                dscp, rate = int(c.get("dscp", 0)), float(c.get("rate", 0))
            except Exception:
                raise ValueError("%s: DSCP and share must be numbers" % name)
            if not 0 <= dscp <= 63:
                raise ValueError("%s: DSCP must be from 0 to 63" % name)
            if not 0 < rate <= 100:
                raise ValueError("%s: the share of the line must be above 0 and at most 100 %%" % name)
            size = c.get("size", 64)
            if size == "imix":
                mix = self._fit_mix(IMIX, dirs, opts, True)
            else:
                try:
                    size = int(size)
                except Exception:
                    raise ValueError("%s: packet size must be a number or imix" % name)
                if not MIN_FRAME <= size <= MAX_FRAME:
                    raise ValueError("%s: packet size must be between %d and %d bytes" % (name, MIN_FRAME, MAX_FRAME))
                self._check_sizes([size], dirs, opts)
                mix = [(size, 1)]
            wsum = float(sum(w for _, w in mix))
            classes.append({"name": name, "dscp": dscp, "rate": rate, "size": size, "mix": mix,
                            "priority": bool(c.get("priority")), "avg_size": sum(s * w for s, w in mix) / wsum})
            total += rate
        if total > 100.0001:
            raise ValueError("The classes add up to %g %% of the line; at most 100 %% fits on one port" % total)
        if not any(c["priority"] for c in classes):
            raise ValueError("Mark at least one class as priority traffic")
        if all(c["priority"] for c in classes):
            raise ValueError("Leave at least one class as normal (not priority) traffic")
        if len(set(c["dscp"] for c in classes)) < len(classes):
            raise ValueError("Give every class its own DSCP value")
        duration = int(prm.get("duration", 60))
        if not 5 <= duration <= 86400:
            raise ValueError("Duration must be between 5 seconds and 24 hours")
        flows = int(prm.get("flows", 100))
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        try:
            max_loss = float(prm.get("max_loss_pct", 0) or 0)
            max_delay = prm.get("max_delay_us")
            max_delay = float(max_delay) if max_delay not in (None, "", 0, "0") else None
        except Exception:
            raise ValueError("The limits must be numbers")
        class_pps, streams = {}, {}
        for tx, rx in dirs:
            l1 = self._line_gbps(tx) * 1e9 / 8
            class_pps[tx] = [c["rate"] / 100.0 * l1 / (sum((s + 20) * w for s, w in c["mix"]) / sum(w for _, w in c["mix"]))
                             for c in classes]
            streams[tx] = (rx, sum(class_pps[tx]))
        summary = dict({"direction": direction, "pairs": pairs, "duration": duration, "flows": flows,
                        "classes": [{k: c[k] for k in ("name", "dscp", "rate", "size", "priority")} for c in classes],
                        "total_rate": round(total, 2), "max_loss_pct": max_loss, "max_delay_us": max_delay},
                       **self._pkt_summary(opts, dirs))
        return {"dirs": dirs, "pairs": pairs, "streams": streams, "classes": classes, "class_pps": class_pps,
                "duration": duration, "flows": flows, "latency": True, "pkt": opts, "mix": [(64, 1)], "summary": summary}

    # ------------------------------------------------------------------ ITU-T Y.1564 service activation
    def _plan_y1564(self, prm):
        """Each service alone, ramped up to its CIR, then CIR+EIR and a policing step; then all services together
        at CIR for the performance test. Each step is checked against the service's limits (SAC)."""
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        opts = self._pkt_opts(dict(prm, dscp=0), dirs)
        layer = prm.get("rate_layer", "l2")
        if layer not in ("l2", "l1"):
            raise ValueError("Pick how rates are counted: frames (layer 2) or the line (layer 1)")
        extra = 0 if layer == "l2" else 20
        raw = prm.get("services")
        if raw is None:
            raw = Y1564_PRESETS["voice_video_data"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= Y1564_MAX:
            raise ValueError("Use 1 to %d services" % Y1564_MAX)
        try:
            steps = sorted(set(float(x) for x in (prm.get("steps") or Y1564_STEPS)))
            step_secs = int(prm.get("step_secs", 60))
            perf_secs = int(prm.get("perf_secs", 900))
            tol = float(prm.get("police_tol", 5))
            avail = float(prm.get("avail", 99.9))
        except Exception:
            raise ValueError("The Y.1564 settings must be numbers")
        if not 1 <= len(steps) <= 10 or any(not 1 <= x <= 100 for x in steps):
            raise ValueError("Give 1 to 10 steps, each 1 to 100 % of the CIR")
        if not 5 <= step_secs <= 600:
            raise ValueError("Each step must last 5 to 600 seconds (Y.1564: 60)")
        if perf_secs and not 60 <= perf_secs <= 86400:
            raise ValueError("The performance test must last 1 minute to 24 hours (Y.1564: 15 minutes), or 0 to leave it out")
        if not 0 <= tol <= 50:
            raise ValueError("The rate tolerance must be 0 to 50 %")
        if not 0 <= avail <= 100:
            raise ValueError("Availability must be 0 to 100 %")
        police = bool(prm.get("police", True))
        line = min(self._line_gbps(tx) for tx, _ in dirs) * 1e9
        services, names, dscps = [], set(), set()

        def num(c, k, name, label, opt=False):
            v = c.get(k)
            if v in (None, ""):
                if opt:
                    return None
                raise ValueError("%s: give the %s" % (name, label))
            try:
                return float(v)
            except Exception:
                raise ValueError("%s: the %s must be a number" % (name, label))

        for i, c in enumerate(raw):
            name = str(c.get("name") or "Service %d" % (i + 1)).strip()[:40]
            if name in names:
                raise ValueError("Give every service its own name (%s is used twice)" % name)
            names.add(name)
            try:
                dscp = int(c.get("dscp", 0))
            except Exception:
                raise ValueError("%s: DSCP must be a number" % name)
            if not 0 <= dscp <= 63:
                raise ValueError("%s: DSCP must be from 0 to 63" % name)
            dscps.add(dscp)
            cir, eir = num(c, "cir", name, "CIR (Mbit/s)"), num(c, "eir", name, "EIR", True) or 0.0
            if cir <= 0 or eir < 0:
                raise ValueError("%s: the CIR must be above 0 and the EIR 0 or more" % name)
            flr = num(c, "flr", name, "frame loss limit", True)
            ftd = num(c, "ftd", name, "delay limit", True)
            fdv = num(c, "fdv", name, "delay variation limit", True)
            if flr is not None and not 0 <= flr <= 100:
                raise ValueError("%s: the frame loss limit must be 0 to 100 %%" % name)
            if any(x is not None and x <= 0 for x in (ftd, fdv)):
                raise ValueError("%s: delay limits must be above 0 µs (or empty for no limit)" % name)
            size = c.get("size", 512)
            if size == "imix":
                mix = self._fit_mix(IMIX, dirs, opts, True)
            else:
                try:
                    size = int(size)
                except Exception:
                    raise ValueError("%s: packet size must be a number or imix" % name)
                if not MIN_FRAME <= size <= MAX_FRAME:
                    raise ValueError("%s: packet size must be between %d and %d bytes" % (name, MIN_FRAME, MAX_FRAME))
                self._check_sizes([size], dirs, opts)
                mix = [(size, 1)]
            wsum = float(sum(w for _, w in mix))
            sv = {"name": name, "dscp": dscp, "size": size, "mix": mix, "cir": cir, "eir": eir, "flr": flr, "ftd": ftd,
                  "fdv": fdv, "priority": True, "rate": cir, "avg_size": sum(s * w for s, w in mix) / wsum,
                  "lsize": max(mix[0][0], 128)}
            sv["bits"] = sum((s + extra) * 8 * w for s, w in mix) / wsum           # per packet, as counted for the rates
            sv["lbits"] = (sv["lsize"] + extra) * 8
            st = [{"kind": "cir", "pct": x, "mbps": cir * x / 100.0, "label": "%g %% of CIR" % x} for x in steps]
            if eir:
                st.append({"kind": "eir", "mbps": cir + eir, "label": "CIR + EIR"})
            if police:
                st.append({"kind": "police", "mbps": cir + 1.25 * eir if eir else 1.25 * cir,
                           "label": "Policing: CIR + 125 % of EIR" if eir else "Policing: 125 % of CIR"})
            for x in st:
                if self._y_l1(sv, x["mbps"]) > line * 1.0001:
                    raise ValueError("%s: the step '%s' needs %g Mbit/s, more than the line carries" % (name, x["label"], x["mbps"]))
            sv["steps"] = st
            services.append(sv)
        if len(dscps) < len(services):
            raise ValueError("Give every service its own DSCP value: the device tells them apart by it")
        if perf_secs and sum(self._y_l1(sv, sv["cir"]) for sv in services) > line * 1.0001:
            raise ValueError("All CIRs together are more than the line carries, so the performance test cannot run")
        flows = int(prm.get("flows", 100))
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        nsteps = sum(len(sv["steps"]) for sv in services)
        duration = nsteps * (step_secs + SWEEP_GAP + 2) + (perf_secs + 3 if perf_secs else 0)
        summary = dict({"direction": direction, "pairs": pairs, "flows": flows, "steps": steps, "step_secs": step_secs,
                        "perf_secs": perf_secs, "police": police, "police_tol": tol, "avail": avail, "rate_layer": layer,
                        "services": [{k: sv[k] for k in ("name", "dscp", "size", "cir", "eir", "flr", "ftd", "fdv")} for sv in services]},
                       **self._pkt_summary(opts, dirs))
        return {"dirs": dirs, "pairs": pairs, "services": services, "step_secs": step_secs, "perf_secs": perf_secs,
                "tol": tol, "avail": avail, "flows": flows, "pkt": opts, "duration": duration, "summary": summary}

    @staticmethod
    def _y_pps(sv, mbps):
        """Packets/s for a service rate, counting its timestamped sample stream (same rule as _stl_trial)."""
        bps = mbps * 1e6
        pps = 2 * bps / (sv["bits"] + sv["lbits"])               # half of the packets are samples ...
        if pps / 2 > QOS_SAMPLE_PPS:                             # ... up to QOS_SAMPLE_PPS
            pps = QOS_SAMPLE_PPS + (bps - QOS_SAMPLE_PPS * sv["lbits"]) / sv["bits"]
        return pps

    def _y_l1(self, sv, mbps):
        pps = self._y_pps(sv, mbps)
        lat = min(QOS_SAMPLE_PPS, pps / 2)
        return (pps - lat) * (sv["avg_size"] + 20) * 8 + lat * (sv["lsize"] + 20) * 8

    @staticmethod
    def _y_fdv(l):
        """Frame delay variation (ITU-T Y.1541): the 99.9 % delay minus the lowest delay."""
        if not l or l.get("min") is None:
            return None
        top = l.get("p999") or l.get("p99") or l.get("max")
        return max(0.0, (top or 0) - l["min"]) if top is not None else None

    def _y_trial(self, plan, t, svcs, mbps_of, secs, t_start, hook=None):
        streams, class_pps = {}, {}
        for tx, rx in plan["dirs"]:
            class_pps[tx] = [self._y_pps(sv, mbps_of(sv)) for sv in svcs]
            streams[tx] = (rx, sum(class_pps[tx]))
        tp = {"streams": streams, "classes": svcs, "class_pps": class_pps, "duration": secs, "flows": plan["flows"],
              "latency": True, "pkt": plan["pkt"], "mix": [(64, 1)], "pg_hook": hook}
        res = self._stl_trial(tp, t, t_offset=time.time() - t_start)
        if t.get("stopped_by_user"):
            raise _Stopped()
        return res

    def _run_y1564(self, plan, t):
        t_start = time.time()
        rows, tol = [], plan["tol"] / 100.0
        y = t["y1564"] = {"stage": "config", "rows": rows, "perf": None, "current": None,
                          "total": sum(len(sv["steps"]) for sv in plan["services"])}
        t["phase"] = "running"
        testers = []
        try:
            for si, sv in enumerate(plan["services"]):
                for step in sv["steps"]:
                    if self._stop_req.is_set():
                        raise _Stopped()
                    if rows:
                        time.sleep(self.step_gap)
                    y["current"] = {"service": si, "name": sv["name"], "label": step["label"], "mbps": step["mbps"]}
                    self._set("running", "%s: %s (%g Mbit/s)" % (sv["name"], step["label"], step["mbps"]))
                    res = self._y_trial(plan, t, [sv], lambda _s, m=step["mbps"]: m, plan["step_secs"], t_start)
                    testers.append(res.get("tester") or {})
                    rows.append(self._y_config_row(sv, si, step, res, plan, tol))
            if plan["perf_secs"]:
                y["stage"], y["current"] = "perf", {"label": "All services at their CIR"}
                time.sleep(self.step_gap)
                self._set("running", "Performance test: all services at their CIR")
                av = _Availability(len(plan["services"]), [tx for tx, _ in plan["dirs"]])
                res = self._y_trial(plan, t, plan["services"], lambda s: s["cir"], plan["perf_secs"], t_start, hook=av.add)
                testers.append(res.get("tester") or {})
                y["perf"] = self._y_perf(plan, res, av)
        except _Stopped:
            t["stopped_by_user"] = True
        y["current"] = None
        y["stage"] = "done"
        lim = [x for x in testers if x.get("limited")]
        t["result"] = {"config": rows, "perf": y["perf"], "tester": lim[0] if lim else (testers[-1] if testers else {}),
                       "directions": []}
        t["phase"] = "done"

    def _y_config_row(self, sv, si, step, res, plan, tol):
        dirs, why = [], []
        bits = step["mbps"] * 1e6 / max(1e-9, self._y_pps(sv, step["mbps"]))          # average bits per packet
        cl = (res.get("classes") or [{}])[0]
        for d, cd in zip(res["directions"], cl.get("per_dir") or [{}] * len(res["directions"])):
            secs = plan["step_secs"]
            ir_tx = d["sent"] * bits / secs / 1e6
            ir_rx = d["received"] * bits / secs / 1e6
            l = cd.get("latency")
            dirs.append({"from": d["from"], "to": d["to"], "sent": d["sent"], "lost": d["lost"], "flr": d["loss_pct"],
                         "ir_tx": ir_tx, "ir_rx": ir_rx, "ftd": l and l.get("avg"), "fdv": self._y_fdv(l), "latency": l})
        for x in dirs:
            way = " (port %d → %d)" % (x["from"], x["to"]) if len(dirs) > 1 else ""
            if step["kind"] == "cir":
                if sv["flr"] is not None and x["flr"] > sv["flr"]:
                    why.append("frame loss %.3g %% (limit %g %%)%s" % (x["flr"], sv["flr"], way))
                if sv["ftd"] and x["ftd"] is not None and x["ftd"] > sv["ftd"]:
                    why.append("delay %.0f µs (limit %g)%s" % (x["ftd"], sv["ftd"], way))
                if sv["fdv"] and x["fdv"] is not None and x["fdv"] > sv["fdv"]:
                    why.append("delay variation %.0f µs (limit %g)%s" % (x["fdv"], sv["fdv"], way))
            else:                                  # CIR+EIR and policing: the received rate must stay within CIR .. CIR+EIR
                if x["ir_rx"] < sv["cir"] * (1 - tol):
                    why.append("received %.4g Mbit/s, less than the CIR of %g%s" % (x["ir_rx"], sv["cir"], way))
                if step["kind"] == "police" and x["ir_rx"] > (sv["cir"] + sv["eir"]) * (1 + tol):
                    why.append("received %.4g Mbit/s, more than CIR + EIR (%g): the excess was not policed%s"
                               % (x["ir_rx"], sv["cir"] + sv["eir"], way))
            if x["sent"] == 0:
                why.append("nothing was sent%s" % way)
        return {"service": si, "name": sv["name"], "kind": step["kind"], "label": step["label"], "mbps": step["mbps"],
                "dirs": dirs, "pass": not why, "why": why, "tester_limited": bool((res.get("tester") or {}).get("limited"))}

    def _y_perf(self, plan, res, av):
        out = []
        for si, (sv, c) in enumerate(zip(plan["services"], res.get("classes") or [])):
            per, why = [], []
            for cd in c.get("per_dir") or []:
                l = cd.get("latency")
                x = {"from": cd["from"], "to": cd["to"], "flr": cd.get("loss_pct"), "ftd": l and l.get("avg"),
                     "fdv": self._y_fdv(l), "latency": l, "avail": av.availability(si, cd["from"]),
                     "unavailable_s": av.unavailable(si, cd["from"])}
                x["ir_rx"] = sv["cir"] * (1 - (x["flr"] or 0) / 100.0)
                per.append(x)
                way = " (port %d → %d)" % (x["from"], x["to"]) if len(c.get("per_dir") or []) > 1 else ""
                if x["flr"] is None:
                    why.append("nothing measured%s" % way)
                    continue
                if sv["flr"] is not None and x["flr"] > sv["flr"]:
                    why.append("frame loss %.3g %% (limit %g %%)%s" % (x["flr"], sv["flr"], way))
                if sv["ftd"] and x["ftd"] is not None and x["ftd"] > sv["ftd"]:
                    why.append("delay %.0f µs (limit %g)%s" % (x["ftd"], sv["ftd"], way))
                if sv["fdv"] and x["fdv"] is not None and x["fdv"] > sv["fdv"]:
                    why.append("delay variation %.0f µs (limit %g)%s" % (x["fdv"], sv["fdv"], way))
                if x["avail"] is not None and x["avail"] < plan["avail"]:
                    why.append("available %.3f %% of the time (limit %g %%)%s" % (x["avail"], plan["avail"], way))
            out.append({"service": si, "name": sv["name"], "dirs": per, "pass": not why, "why": why})
        return {"secs": plan["perf_secs"], "services": out}

    # ------------------------------------------------------------------ RFC 2544: the four classic tests, one report
    RFC_SIZES = [64, 128, 256, 512, 1024, 1280, 1518]

    def _plan_rfc2544(self, prm):
        """Throughput per size (binary search), delay at loads relative to that throughput, frame loss from 100 %
        down in 10 % steps until two loss-free steps, and back-to-back bursts. RFC 2544 sections 26.1-26.4."""
        sizes = prm.get("sizes") or self.RFC_SIZES
        try:
            loads = sorted(set(float(x) for x in (prm.get("loads") or [10, 50, 90, 100])))
            lat_trial = int(prm.get("lat_trial", 20))
            trial = int(prm.get("trial", 10))
            confirm = int(prm.get("confirm", 60) if prm.get("confirm") not in (None, "") else 60)
            repeats = int(prm.get("repeats", 3))
            max_ms = float(prm.get("max_ms", 1000))
        except Exception:
            raise ValueError("The RFC 2544 settings must be numbers")
        strict = bool(prm.get("strict"))
        if strict:                      # the RFC's own times: 60 s steps, 120 s delay steps, 50 repeats, bursts of 2 s or more
            trial, lat_trial, repeats, max_ms, confirm = RFC_TRIAL, RFC_LAT_TRIAL, RFC_B2B_REPEATS, max(max_ms, RFC_B2B_MS), 0
        if confirm and not 10 <= confirm <= 600:
            raise ValueError("The check of each throughput must last 10 to 600 seconds (RFC 2544: 60), or 0 for no check")
        if not 1 <= len(loads) <= 10 or any(not 1 <= x <= 100 for x in loads):
            raise ValueError("Delay loads must be 1 to 10 values between 1 and 100 %")
        if not 5 <= lat_trial <= 600:
            raise ValueError("Each delay step must last 5 to 600 seconds (RFC 2544: 120)")
        if not 2 <= trial <= 600:
            raise ValueError("Each throughput step must last 2 to 600 seconds (RFC 2544: 60)")
        base = {k: prm[k] for k in ("pairs", "direction", "flows", "ip_version", "dscp") if k in prm}
        sweep = self._plan_sweep(dict(base, sizes=sizes, method="search", trial=trial, tolerance=0,
                                      precision=prm.get("precision", 1), latency=True))
        do_loss, do_b2b = prm.get("frameloss", True) is not False, prm.get("b2b", True) is not False
        burst = None
        if do_b2b:
            if len(sweep["sizes"]) > 8:
                raise ValueError("The back-to-back part takes at most 8 packet sizes; pick fewer or leave it out")
            burst = self._plan_burst(dict(base, sizes=sweep["sizes"], repeats=repeats, max_ms=max_ms,
                                          precision=2, flows=1))
        n = len(sweep["sizes"])
        est = sweep["duration"] + n * len(loads) * (lat_trial + SWEEP_GAP + 2) + \
            (n * 4 * (trial + SWEEP_GAP + 2) if do_loss else 0) + (burst["duration"] if burst else 0) + \
            (n * (confirm + SWEEP_GAP + 2) if confirm else 0)
        summary = dict(sweep["summary"], loads=loads, lat_trial=lat_trial, frameloss=do_loss, b2b=do_b2b, strict=strict, confirm=confirm,
                       repeats=burst["summary"]["repeats"] if burst else None, max_ms=burst["summary"]["max_ms"] if burst else None,
                       estimate=est)
        summary.pop("method", None)
        return {"dirs": sweep["dirs"], "pairs": sweep["pairs"], "sweep": sweep, "burst": burst, "loads": loads,
                "lat_trial": lat_trial, "trial": trial, "frameloss": do_loss, "confirm": confirm, "duration": est, "summary": summary}

    def _run_rfc2544(self, plan, t):
        sw = plan["sweep"]
        rf = t["rfc"] = {"phase": "throughput", "phases": ["throughput"] + (["confirm"] if plan["confirm"] else []) + ["latency"]
                         + (["frameloss"] if plan["frameloss"] else [])
                         + (["b2b"] if plan["burst"] else []), "latency": [], "frameloss": [], "current": None}
        t0 = time.time()
        parts = []
        out = {"throughput": [], "latency": rf["latency"], "frameloss": rf["frameloss"], "b2b": []}

        def step(size, rate, secs, latency):
            if self._stop_req.is_set():
                raise _Stopped()
            time.sleep(SWEEP_GAP)
            streams, _ = self._stream_rates(sw["dirs"], [(size, 1)], "percent", rate)
            tp = {"mix": [(size, 1)], "streams": streams, "duration": secs, "flows": sw["flows"], "latency": latency, "pkt": sw.get("pkt") or {}}
            res = self._stl_trial(tp, t, t_offset=time.time() - t0)
            if t.get("stopped_by_user"):
                raise _Stopped()
            parts.append(res.get("tester"))
            ds = res["directions"]
            lat = [d["latency"] for d in ds if d.get("latency")]
            mx = lambda k: max((l.get(k) or 0) for l in lat) if lat else None
            return {"rate": round(rate, 3), "loss_pct": max(d["loss_pct"] for d in ds) if ds else None,
                    "gbps": sum(d["avg_rx_bps"] for d in ds), "mpps": sum(d["sent"] for d in ds) / float(secs) / 1e6,
                    "avg": mx("avg"), "min": min((l.get("min") or 0) for l in lat) if lat else None, "max": mx("max"),
                    "p99": mx("p99"), "p999": mx("p999"), "jitter": mx("jitter"),
                    "tester": bool((res.get("tester") or {}).get("limited"))}

        try:
            # 1. throughput (the sweep keeps its own progress in t["sweep"])
            self._run_sweep(sw, t)
            out["throughput"] = t["result"]["rows"]
            parts.append(t["result"].get("tester"))
            t["phase"], t["result"] = "running", None
            if t.get("stopped_by_user"):
                raise _Stopped()
            # 1b. the search uses short steps; RFC 2544 asks for 60 s: check each throughput for that long
            if plan["confirm"]:
                rf["phase"] = "confirm"
                for row in out["throughput"]:
                    self._confirm_throughput(row, plan, rf, step)
            # 2. delay at loads relative to each size's throughput
            rf["phase"] = "latency"
            for row in out["throughput"]:
                b = row.get("best")
                entry = {"size": row["size"], "throughput_rate": b["rate"] if b else None, "points": []}
                rf["latency"].append(entry)
                if not b:
                    entry["skipped"] = "nothing got through" if row["status"] == "blocked" else "no loss-free speed found"
                    continue
                for load in plan["loads"]:
                    rate = b["rate"] * load / 100.0
                    rf["current"] = {"size": row["size"], "load": load, "rate": round(rate, 2)}
                    self._set("running", "Delay: %d-byte packets at %g %% of their throughput (%.1f %% of the line)" % (row["size"], load, rate))
                    entry["points"].append(dict(step(row["size"], rate, plan["lat_trial"], True), load=load))
            # 3. frame loss rate: 100 % down in 10 % steps until two steps in a row without loss
            if plan["frameloss"]:
                rf["phase"] = "frameloss"
                for size in sw["sizes"]:
                    entry = {"size": size, "points": []}
                    rf["frameloss"].append(entry)
                    clean = 0
                    for rate in range(100, 0, -10):
                        rf["current"] = {"size": size, "rate": rate}
                        self._set("running", "Frame loss: %d-byte packets at %d %% of the line" % (size, rate))
                        pt = step(size, float(rate), plan["trial"], False)
                        entry["points"].append(pt)
                        clean = clean + 1 if pt["loss_pct"] == 0 else 0
                        if clean >= 2:
                            break
            # 4. back-to-back bursts
            if plan["burst"]:
                rf["phase"] = "b2b"
                rf["current"] = None
                time.sleep(SWEEP_GAP)
                self._run_burst(plan["burst"], t)
                out["b2b"] = t["result"]["rows"]
                t["phase"] = "running"
                if t.get("stopped_by_user"):
                    raise _Stopped()
        except _Stopped:
            t["stopped_by_user"] = True
        rf["phase"], rf["current"] = "done", None
        out["tester"] = health.merge(parts)
        t["result"] = out
        t["phase"] = "done"

    def _confirm_throughput(self, row, plan, rf, step):
        """Run the found throughput for plan['confirm'] seconds. If packets are lost, step down (1, 2, 4, 8 times the
        accuracy below) until a speed holds. The row's best becomes the speed that held for the full time."""
        b = row.get("best")
        if not b:
            return
        prec = max(0.1, float(plan["sweep"].get("precision") or 1))
        rate, tries = b["rate"], []
        for i in range(CONFIRM_TRIES):
            rf["current"] = {"size": row["size"], "rate": round(rate, 2)}
            self._set("running", "Checking the %d-byte throughput: %.2f %% of the line for %d s"
                      % (row["size"], rate, plan["confirm"]))
            pt = step(row["size"], rate, plan["confirm"], True)
            tries.append({"rate": pt["rate"], "loss_pct": pt["loss_pct"], "tester": pt["tester"]})
            if pt["loss_pct"] == 0:
                if i:
                    row["search_best"] = dict(b)
                    b.update(rate=pt["rate"], gbps=pt["gbps"], mpps=pt["mpps"], loss_pct=0.0)
                b.update(lat_avg=pt["avg"], lat_max=pt["max"], lat_p99=pt["p99"])
                break
            rate -= prec * 2 ** i
            if rate < prec:
                break
        ok = bool(tries) and tries[-1]["loss_pct"] == 0
        row["confirm"] = {"secs": plan["confirm"], "tries": tries, "ok": ok}
        if not ok:
            row["status"] = "unconfirmed"
            if any(x["tester"] for x in tries):
                row["tester_limited"] = True

    # ------------------------------------------------------------------ failover / convergence
    def _plan_failover(self, prm):
        """Steady traffic at a known packet rate; every lost packet is 1/pps seconds without traffic."""
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        opts = self._pkt_opts(prm, dirs)
        try:
            size = int(prm.get("frame_size", 512))
            pps = float(prm.get("pps", 100000))
            duration = int(prm.get("duration", 120))
            warmup = int(prm.get("warmup", 10))
            flows = int(prm.get("flows", 100))
            mx = prm.get("max_outage_ms")
            mx = float(mx) if mx not in (None, "", 0, "0") else None
        except Exception:
            raise ValueError("The failover settings must be numbers")
        if not MIN_FRAME <= size <= MAX_FRAME:
            raise ValueError("Packet size must be between %d and %d bytes" % (MIN_FRAME, MAX_FRAME))
        self._check_sizes([size], dirs, opts)
        top = min(self._line_gbps(tx) for tx, _ in dirs) * 1e9 / 8 / (size + 20)
        if not 1000 <= pps <= top:
            raise ValueError("Packets per second must be between 1,000 and %s (the line at %d B)" % (format(int(top), ","), size))
        if not 5 <= warmup <= 300:
            raise ValueError("The quiet time before the failover must be 5 to 300 seconds")
        if not warmup + 15 <= duration <= 3600:
            raise ValueError("Duration must be at least %d seconds (quiet time + 15 s) and at most 1 hour" % (warmup + 15))
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        summary = dict({"direction": direction, "pairs": pairs, "frame_size": size, "pps": pps, "duration": duration,
                        "warmup": warmup, "flows": flows, "max_outage_ms": mx,
                        "gbps": round(pps * (size + 20) * 8 / 1e9, 3)}, **self._pkt_summary(opts, dirs))
        return {"dirs": dirs, "pairs": pairs, "size": size, "pps": pps, "duration": duration, "warmup": warmup,
                "flows": flows, "pkt": opts, "summary": summary}

    def _run_failover(self, plan, t):
        c = self.client
        dirs, pps, opts = plan["dirs"], plan["pps"], plan["pkt"]
        t["phase"] = "running"
        fo = t["failover"] = {"stage": "warmup", "warmup": plan["warmup"], "outage_ms": {}, "warm_lost": {}, "windows": []}
        with self.lock:
            c.reset(ports=self._all_ports())
            self._apply_ports()
            for tx, rx in dirs:
                lpkt = self._pkt(tx, rx, 0, opts, 1024, 5002, payload="y" * 82)
                c.add_streams([STLStream(packet=self._data_pkt(tx, rx, plan["size"], opts, plan["flows"]),
                                         mode=STLTXCont(pps=pps - 1000), name="fo%d" % tx),
                               STLStream(packet=STLPktBuilder(pkt=lpkt), mode=STLTXCont(pps=1000), name="lat%d" % tx,
                                         flow_stats=STLFlowLatencyStats(pg_id=LAT_PG_BASE + tx))], ports=[tx])
            c.clear_stats()
            txs = [tx for tx, _ in dirs]
            rxs = [rx for _, rx in dirs]
            xs0 = health.snapshot(c, sorted(set(txs) | set(rxs)))
            first_sample = len(self.samples)
            c.start(ports=txs, mult="1", duration=plan["duration"], force=True)
        self._set("running", "Sending traffic: trigger the failover after %d seconds" % plan["warmup"])
        t0 = time.time()
        open_w = {}
        pg_ids = [LAT_PG_BASE + tx for tx in txs]

        def extra(st, prev):
            el = time.time() - t0
            out = {}
            if fo["stage"] == "warmup" and el >= plan["warmup"]:
                fo["stage"] = "trigger"
                self._set("running", "Now trigger the failover")
            for tx, rx in dirs:
                lost = max(0, st[tx]["opackets"] - st[rx]["ipackets"])
                out["fl%d" % tx] = lost
                fo["outage_ms"][str(tx)] = round(lost / pps * 1000.0, 3)
                if fo["stage"] == "warmup":
                    fo["warm_lost"][str(tx)] = lost
                if prev is not None:
                    dtx = st[tx]["opackets"] - prev[tx]["opackets"]
                    drx = st[rx]["ipackets"] - prev[rx]["ipackets"]
                    gap = dtx - drx
                    bad = dtx > 0 and gap > max(20, 0.002 * dtx)
                    w = open_w.get(tx)
                    if bad and w is None:
                        w = open_w[tx] = {"from": tx, "to": rx, "start": round(el - 1, 1), "end": None, "lost": 0}
                        fo["windows"].append(w)
                    if w is not None:
                        w["lost"] += max(0, gap)
                        w["ms"] = round(w["lost"] / pps * 1000.0, 3)
                        if not bad:
                            w["end"] = round(el, 1)
                            open_w.pop(tx)
            with self.lock:
                lat = c.get_pgid_stats(pg_ids).get("latency", {})
            for pg in pg_ids:
                l = lat.get(pg, {}).get("latency", {})
                if l:
                    out["lat%d" % (pg - LAT_PG_BASE)] = l.get("average", 0)
            return out

        def active():
            return c.is_traffic_active(ports=txs)
        self._sample_loop(t, active, plan["duration"], extra)
        t["phase"] = "finishing"
        with self.lock:
            if c.is_traffic_active(ports=txs):
                c.stop(ports=txs)
        time.sleep(1.5)
        with self.lock:
            st = c.get_stats()
            lat = c.get_pgid_stats(pg_ids)
            xs1 = health.snapshot(c, sorted(set(txs) | set(rxs)))
        res = {"pps": pps, "directions": [], "windows": fo["windows"]}
        tail = {}
        for w in fo["windows"]:
            if w["end"] is None:
                tail[w["from"]] = True
        for tx, rx in dirs:
            sent, got = st[tx]["opackets"], st[rx]["ipackets"]
            lost = max(0, sent - got)
            d = {"from": tx, "to": rx, "sent": sent, "received": got, "lost": lost, "extra": max(0, got - sent),
                 "loss_pct": 100.0 * lost / sent if sent else 0.0, "outage_ms": round(lost / pps * 1000.0, 3),
                 "warm_lost": fo["warm_lost"].get(str(tx), 0), "recovered": not tail.get(tx),
                 "avg_tx_bps": 0, "avg_rx_bps": 0}
            el = max(1.0, t.get("elapsed") or plan["duration"])
            d["avg_tx_bps"] = sent * (plan["size"] + 20) * 8 / el
            d["avg_rx_bps"] = got * (plan["size"] + 20) * 8 / el
            d["windows"] = [w for w in fo["windows"] if w["from"] == tx]
            lt = self._lat_of(lat, LAT_PG_BASE + tx)
            if lt:
                d["latency"] = lt
            res["directions"].append(d)
        res["tester"] = health.assess(xs0, xs1, self.samples[first_sample:], txs, rxs, sum(d["lost"] for d in res["directions"]))
        t["result"] = res
        t["phase"] = "done"

    # ------------------------------------------------------------------ replaying a capture file
    def _plan_replay(self, prm):
        """Send the packets of an uploaded capture through the device, at its own timing or at a set rate."""
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        fid = prm.get("file")
        if not fid:
            raise ValueError("Pick a capture file first (upload one with ⬆)")
        try:
            meta, path = self.pcaps.get(fid)
        except replay.CaptureError as e:
            raise ValueError(str(e))
        if not meta:
            raise ValueError("That capture file no longer exists")
        info = meta["info"]
        timing = prm.get("timing", "recorded")
        try:
            given = lambda k, d: d if prm.get(k) in (None, "") else prm.get(k)
            speedup = float(given("speedup", 1))
            value = float(given("rate_value", 0))
            repeat = int(given("repeat", 1))
            limit = prm.get("max_seconds")
            limit = float(limit) if limit not in (None, "", 0, "0") else None
            max_loss = float(prm.get("max_loss_pct") or 0)
        except Exception:
            raise ValueError("The replay settings must be numbers")
        if not 1 <= repeat <= 100000:
            raise ValueError("Repeat the file 1 to 100,000 times")
        if limit is not None and not 1 <= limit <= 86400:
            raise ValueError("The time limit must be 1 second to 24 hours")
        if not 0 <= max_loss <= 100:
            raise ValueError("Allowed loss must be 0 to 100 %")
        squeeze = prm.get("squeeze", True) not in (False, 0, "0", "false")
        addresses = prm.get("addresses", "auto")
        if addresses not in ("auto", "keep", "tester"):
            raise ValueError("Pick which IP addresses to use")
        if addresses == "auto":
            addresses = "tester" if any(self.port_cfg[q]["mode"] == "L3" for d in dirs for q in d) else "keep"
        fdur = info["duration_squeezed"] if squeeze else info["duration"]
        line = min(self._line_gbps(tx) for tx, _ in dirs)
        top_pps = line * 1e9 / 8 / (info["avg_size"] + 20)
        pps = None
        if timing == "recorded":
            if not 0.01 <= speedup <= 10000:
                raise ValueError("Speed-up must be between 0.01 and 10,000 times")
            avg = info["bytes"] * 8 / fdur / 1e9 if fdur > 0 else None
            if avg and avg * speedup > line:
                raise ValueError("At %g× this file averages %.1f Gbit/s: more than the %gG port can send. Use a smaller speed-up."
                                 % (speedup, avg * speedup, line))
            est = fdur / speedup * repeat
        elif timing in ("pps", "percent"):
            pps = value if timing == "pps" else value / 100.0 * top_pps
            if timing == "percent" and not 0 < value <= 100:
                raise ValueError("Speed must be more than 0 and at most 100 % of the line")
            if not 1 <= pps <= top_pps * 1.0001:
                raise ValueError("Packets per second must be between 1 and %s (the line at this file's average %d B)"
                                 % (format(int(top_pps), ","), info["avg_size"]))
            est = info["usable"] / pps * repeat
        else:
            raise ValueError("Pick how fast to replay the file")
        if limit:
            est = min(est, limit)
        if est > 86400:
            raise ValueError("This would take %.0f hours. Repeat the file fewer times or set a time limit (at most 24 hours)." % (est / 3600))
        summary = {"direction": direction, "pairs": pairs, "file": meta["id"], "file_name": meta["name"],
                   "packets": info["usable"], "file_duration": round(fdur, 3), "avg_size": info["avg_size"],
                   "timing": timing, "speedup": speedup if timing == "recorded" else None,
                   "pps": round(pps, 1) if pps else None, "rate_value": value if timing == "percent" else None,
                   "repeat": repeat, "max_seconds": limit, "squeeze": squeeze, "keep_vlan": bool(prm.get("keep_vlan")),
                   "addresses": addresses, "max_loss_pct": max_loss, "duration": max(1, int(math.ceil(est)))}
        return {"dirs": dirs, "pairs": pairs, "path": path, "duration": summary["duration"], "est": est,
                "summary": summary, "timing": timing, "speedup": speedup, "pps": pps, "repeat": repeat, "limit": limit}

    def _replay_files(self, plan, t, rp):
        """Prepare the files each sending port replays. -> list of (port, path, first_ts, stats)."""
        s = plan["summary"]
        work = self.pcaps.work_dir()
        for f in os.listdir(work):
            try:
                os.remove(os.path.join(work, f))
            except OSError:
                pass
        cache, jobs = {}, []

        def progress(n):
            rp["prepared"] = n
            self._set("running", "Preparing the capture file: %s packets read" % format(n, ","))
        for k in plan["pairs"]:
            a, b = 2 * k, 2 * k + 1
            tags = {"a": replay.vlan_bytes(self._tags(a)), "b": replay.vlan_bytes(self._tags(b))}
            addrs = None
            if s["addresses"] == "tester":
                addrs = {}
                for side, q in (("a", a), ("b", b)):
                    cfg = self.port_cfg[q]
                    addrs[side] = {4: socket.inet_aton(cfg["ip"]),
                                   6: socket.inet_pton(socket.AF_INET6, cfg["ipv6"]) if cfg.get("ipv6") else None}
            key = repr((tags, addrs))
            if key not in cache:
                out = {side: os.path.join(work, "%s-%d-%s.pcap" % (t["id"], k, side)) for side in "ab"}
                st = replay.prepare(plan["path"], out, s["direction"], s["keep_vlan"], tags, addrs,
                                    1.0 if s["squeeze"] else None, progress)
                cache[key] = (out, st)
            out, st = cache[key]
            rp["prep"] = {"a": st["a"] and st["a"]["packets"], "b": st["b"] and st["b"]["packets"],
                          "skipped": st["skipped"], "cut": st["cut"]}
            for side, q in (("a", a), ("b", b)):
                if st[side]:
                    jobs.append((q, out[side], st[side]["first"], st[side]))
        if not jobs:
            raise ValueError("Nothing left to send: the file has no IPv4 or IPv6 packets that fit")
        return jobs

    def _run_replay(self, plan, t):
        c = self.client
        s = plan["summary"]
        rp = t["replay"] = {"stage": "preparing", "prepared": 0, "loop": 0, "repeat": plan["repeat"]}
        try:
            jobs = self._replay_files(plan, t, rp)
            txs = sorted(j[0] for j in jobs)
            rxs = [q ^ 1 for q in txs]
            dirs = [(q, q ^ 1) for q in txs]
            recorded = plan["timing"] == "recorded"
            speedup = plan["speedup"] if recorded else 1.0
            ipg = None if recorded else 1e6 / plan["pps"]
            # both directions at the recorded timing: start each loop together so requests and replies keep their order
            aligned = recorded and any((q ^ 1) in txs for q in txs)
            loops, count = (plan["repeat"], 1) if aligned else (1, plan["repeat"])
            t0_first = min(j[2] for j in jobs)
            with self.lock:
                c.reset(ports=self._all_ports())
                self._apply_ports()
                c.clear_stats()
                xs0 = health.snapshot(c, sorted(set(txs) | set(rxs)))
            first_sample = len(self.samples)
            t["phase"] = "running"
            rp["stage"] = "sending"
            self._set("running", "Replaying %s" % s["file_name"])
            deadline = time.time() + plan["limit"] if plan["limit"] else None
            clock = {"start": time.time(), "end": None}

            def driver():
                try:
                    for i in range(loops):
                        if self._stop_req.is_set() or (deadline and time.time() >= deadline - 0.01):
                            break
                        rp["loop"] = i + 1
                        ts = time.time()
                        for q, path, first, _ in sorted(jobs, key=lambda j: j[2]):
                            if aligned:
                                while not self._stop_req.is_set():
                                    wait = ts + (first - t0_first) / speedup - time.time()
                                    if wait <= 0:
                                        break
                                    time.sleep(min(wait, 0.2))
                            dur = max(0.01, deadline - time.time()) if deadline else -1
                            with self.lock:
                                c.push_remote(path, ports=[q], ipg_usec=ipg, speedup=speedup, count=count, duration=dur,
                                              force=True)
                        while not self._stop_req.is_set():
                            time.sleep(0.05)
                            with self.lock:
                                if not c.is_traffic_active(ports=txs):
                                    break
                except Exception as e:
                    traceback.print_exc()
                    rp["error"] = str(e)
                finally:
                    clock["end"] = time.time()
                    rp["stage"] = "done"

            th = threading.Thread(target=driver, daemon=True)
            th.start()
            self._sample_loop(t, lambda: rp["stage"] != "done", plan["est"] * 4 + 120, lambda st, prev: {})
            t["phase"] = "finishing"
            with self.lock:
                if c.is_traffic_active(ports=txs):
                    c.stop(ports=txs)
            th.join(10)
            if rp.get("error"):
                raise RuntimeError("TRex could not replay the file: %s" % rp["error"])
            time.sleep(1.5)
            with self.lock:
                st = c.get_stats()
                xs1 = health.snapshot(c, sorted(set(txs) | set(rxs)))
            took = max(0.001, (clock["end"] or time.time()) - clock["start"])
            res = {"directions": [], "prep": rp.get("prep"), "loops": rp["loop"] if aligned else plan["repeat"],
                   "send_seconds": round(took, 3)}
            for tx, rx in dirs:
                sent, got = st[tx]["opackets"], st[rx]["ipackets"]
                lost = max(0, sent - got)
                file_pk = next(j[3]["packets"] for j in jobs if j[0] == tx)
                res["directions"].append({
                    "from": tx, "to": rx, "sent": sent, "received": got, "lost": lost, "extra": max(0, got - sent),
                    "loss_pct": 100.0 * lost / sent if sent else 0.0, "expected": file_pk * plan["repeat"],
                    "avg_tx_bps": st[tx]["obytes"] * 8 / took,
                    "avg_rx_bps": st[rx]["ibytes"] * 8 / took,
                    "avg_tx_pps": sent / took, "avg_rx_pps": got / took})
            th_ = health.assess(xs0, xs1, self.samples[first_sample:], txs, rxs, sum(d["lost"] for d in res["directions"]))
            # did TRex keep the requested pace? (pcap replay runs on one core per port)
            want = plan["est"] if not t.get("stopped_by_user") else None
            if want and want >= 2 and not plan["limit"] and took > want * 1.1 + 1:
                ratio = want / took
                th_["notes"].append({"level": "limit", "short": "TRex replayed at only %.0f %% of the requested speed" % (100 * ratio),
                                     "text": "TRex needed %.1f s to send what should have taken %.1f s: it replayed at only %.0f %% "
                                     "of the requested speed. Replaying a file runs on one core per port; ask for less speed, "
                                     "or use the traffic blast for the device's top speed." % (took, want, 100 * ratio)})
                th_["limited"] = True
            res["tester"] = th_
            t["result"] = res
            t["phase"] = "done"
        finally:
            work = self.pcaps.work_dir()
            for f in os.listdir(work):
                if f.startswith(t["id"]):
                    try:
                        os.remove(os.path.join(work, f))
                    except OSError:
                        pass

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

    # ------------------------------------------------------------------ packets: VLAN tags, IPv4 / IPv6, DSCP
    def _tags(self, p):
        cfg = self.port_cfg[p]
        return [int(v) for v in (cfg.get("vlan_outer"), cfg.get("vlan")) if str(v or "").strip()]

    def _pkt_opts(self, prm, dirs):
        """Per-test packet options: IP version and DSCP. VLAN tags come from the port settings."""
        ipv6 = str(prm.get("ip_version", 4)) == "6"
        try:
            dscp = int(prm.get("dscp", 0) or 0)
        except Exception:
            raise ValueError("DSCP must be a number from 0 to 63")
        if not 0 <= dscp <= 63:
            raise ValueError("DSCP must be a number from 0 to 63")
        if ipv6:
            for p in sorted({q for d in dirs for q in d}):
                if not self.port_cfg[p].get("ipv6"):
                    raise ValueError("Port %d has no IPv6 address. Add one under Change port settings." % p)
        return {"ipv6": ipv6, "dscp": dscp}

    def _min_frame(self, dirs, opts):
        """Smallest frame that holds the headers (Ethernet, VLAN tags, IP, UDP) plus the 4-byte FCS."""
        extra = gtpu.OVERHEAD if opts.get("gtp") else 0                  # GTP-U: outer IP + UDP + GTP-U header
        if opts.get("ovl"):
            return max(overlay.min_size(opts["ovl"], len(self._tags(tx))) for tx, _ in dirs)
        if opts.get("nat64"):                                            # the IPv4 side (20 B shorter) must stay 64 B
            return max(nat64.MIN_SIZE + 4 * len(self._tags(tx)) for tx, _ in dirs)
        return max(MIN_FRAME, max(14 + 4 * len(self._tags(tx)) + (40 if opts["ipv6"] else 20) + 8 + 4 + extra for tx, _ in dirs))

    def _check_sizes(self, sizes, dirs, opts):
        low = self._min_frame(dirs, opts)
        bad = [x for x in sizes if x < low]
        if bad:
            if opts.get("ovl"):
                raise ValueError("Inside %s, frames must be at least %d B to hold the tunnel and inner headers (got %d)"
                                 % (overlay.NAME[opts["ovl"]["type"]], low, bad[0]))
            if opts.get("nat64"):
                raise ValueError("NAT64 frame sizes are the IPv6 side's: at least %d B, so the IPv4 side (20 B shorter) is still "
                                 "64 B (got %d)" % (low, bad[0]))
            what = ("IPv6" if opts["ipv6"] else "IPv4") + (" inside GTP-U (36 B of tunnel headers)" if opts.get("gtp") else "") + \
                (" and VLAN tags" if any(self._tags(t) for t, _ in dirs) else "")
            hint = " 78 B is the usual smallest IPv6 test size." if opts["ipv6"] else ""
            raise ValueError("With %s, packets must be at least %d bytes to hold the headers (got %d).%s"
                             % (what, low, bad[0], hint))

    def _fit_mix(self, mix, dirs, opts, preset=False):
        """A packet mix with IPv6: its smallest packets grow to 78 bytes (the usual IPv6 IMIX). One size: checked."""
        low = self._min_frame(dirs, opts)
        if len(mix) > 1 or preset:
            floor = max(low, 78) if opts["ipv6"] else low
            return [(max(sz, floor), w) for sz, w in mix]
        self._check_sizes([sz for sz, _ in mix], dirs, opts)
        return mix

    def _pkt_summary(self, opts, dirs):
        out = {}
        if opts.get("ipv6"):
            out["ip_version"] = 6
        if opts.get("dscp"):
            out["dscp"] = opts["dscp"]
        tags = {str(tx): self._tags(tx) for tx, _ in dirs if self._tags(tx)}
        if tags:
            out["vlans"] = tags
        return out

    def _pkt(self, tx, rx, size, opts, sport=1025, dport=5001, dscp=None, fill="x", payload=None, macs=None):
        """One test packet from port tx to port rx: Ethernet, VLAN tag(s), IPv4 or IPv6 (with DSCP), UDP.
        macs = (source, destination) MAC addresses; by default TRex fills in the port's own and its peer's."""
        if opts.get("gtp"):
            return self._gtp_pkt(tx, rx, size, opts, fill, payload)
        if opts.get("ovl"):
            return self._ovl_pkt(tx, rx, size, opts, payload)
        tags = self._tags(tx)
        l2kw = {"src": macs[0], "dst": macs[1]} if macs else {}
        l2 = Ether(type=0x88A8, **l2kw) if len(tags) == 2 else Ether(**l2kw)
        for i, v in enumerate(tags):
            l2 = l2 / Dot1Q(vlan=v)
        d = (opts.get("dscp", 0) if dscp is None else dscp) << 2
        if opts.get("ipv6"):
            l3 = IPv6(src=self.port_cfg[tx]["ipv6"], dst=self.port_cfg[rx]["ipv6"], tc=d)
            l4 = UDP(sport=sport, dport=dport)                       # IPv6 needs a real UDP checksum
        else:
            l3 = IP(src=self.port_cfg[tx]["ip"], dst=self.port_cfg[rx]["ip"], tos=d)
            l4 = UDP(sport=sport, dport=dport, chksum=0)
        base = l2 / l3 / l4
        return base / (payload if payload is not None else fill * max(0, size - 4 - len(base)))

    def _flow_vm(self, flows, opts):
        """Vary the UDP ports over `flows` flows. IPv6: the source port goes up while the destination port goes
        down by the same amount, so the UDP checksum of the packet stays right without recomputing it."""
        if flows <= 1:
            return None
        ins = [STLVmFlowVar(name="sp", min_value=1025, max_value=1024 + flows, size=2, op="inc", init_value=1025),
               STLVmWrFlowVar(fv_name="sp", pkt_offset="UDP.sport")]
        if opts.get("ipv6"):
            ins += [STLVmFlowVar(name="dp", min_value=5001, max_value=5000 + flows, size=2, op="dec", init_value=5000 + flows),
                    STLVmWrFlowVar(fv_name="dp", pkt_offset="UDP.dport")]
        return STLScVmRaw(ins)

    def _data_pkt(self, tx, rx, size, opts, flows, dscp=None):
        if opts.get("nat64"):
            return self._nat_data_pkt(tx, rx, size, opts)
        if opts.get("ovl"):
            return self._ovl_data_pkt(tx, rx, size, opts)
        if opts.get("gtp"):
            return STLPktBuilder(pkt=self._gtp_pkt(tx, rx, size, opts), vm=self._gtp_vm(tx, opts))
        dport = 5000 + flows if (opts.get("ipv6") and flows > 1) else 5001
        return STLPktBuilder(pkt=self._pkt(tx, rx, size, opts, 1025, dport, dscp), vm=self._flow_vm(flows, opts))

    # ------------------------------------------------------------------ GTP-U packets (see gtpu.py)
    def _gtp_ends(self, tx, rx):
        """(uplink?, radio-side port, core-side port): the first port of a pair is the radio side."""
        up = tx % 2 == 0
        return up, (tx if up else rx), (rx if up else tx)

    def _gtp_pkt(self, tx, rx, size, opts, fill="x", payload=None):
        """A test packet of the first tunnel. size is the frame on the GTP-U side; in the UPF setup the plain
        downlink packet from the core side is 36 B smaller, so after the UPF adds the tunnel it is `size` again."""
        g = opts["gtp"]
        up, ran, core = self._gtp_ends(tx, rx)
        tags = self._tags(tx)
        l2 = Ether(type=0x88A8) if len(tags) == 2 else Ether()
        for v in tags:
            l2 = l2 / Dot1Q(vlan=v)
        tos = opts.get("dscp", 0) << 2
        server = g["server"] or self.port_cfg[core]["ip"]
        if g["setup"] == "upf" and not up:
            base = l2 / IP(src=server, dst=g["ue"], tos=tos) / UDP(sport=5001, dport=1025, chksum=0)
            return base / (payload if payload is not None else fill * max(0, size - gtpu.OVERHEAD - 4 - len(base)))
        src, dst = (g["ue"], server) if up else (server, g["ue"])
        inner = IP(src=src, dst=dst, tos=tos) / UDP(sport=1025 if up else 5001, dport=5001 if up else 1025, chksum=0)
        outer_dst = g["upf"] if g["setup"] == "upf" else self.port_cfg[rx]["ip"]
        outer = l2 / IP(src=self.port_cfg[tx]["ip"], dst=outer_dst, tos=tos) / UDP(sport=gtpu.GTP_PORT, dport=gtpu.GTP_PORT, chksum=0)
        body = payload if payload is not None else fill * max(0, size - 4 - len(outer) - 8 - len(inner))
        inner = bytes(inner / body)
        return outer / (gtpu.header(g["teid"] if up else g["dl_teid"], len(inner)) + inner)

    def _gtp_vm(self, tx, opts):
        """Field engine: tunnel n gets TEID first+n and UE address first+n, counted up together packet by packet."""
        g = opts["gtp"]
        n = g["tunnels"]
        up = tx % 2 == 0
        off = gtpu.offsets(len(self._tags(tx)))
        ue = int(ipaddress.IPv4Address(g["ue"]))
        if g["setup"] == "upf" and not up:              # plain downlink: only the UE address changes
            if n <= 1:
                return None
            return STLScVmRaw([STLVmFlowVar(name="ue", min_value=ue, max_value=ue + n - 1, size=4, op="inc"),
                               STLVmWrFlowVar(fv_name="ue", pkt_offset=off["plain_dst"]),
                               STLVmFixIpv4(offset=off["outer"])])
        ins = []
        if n > 1:
            teid = g["teid"] if up else g["dl_teid"]
            ins += [STLVmFlowVar(name="te", min_value=teid, max_value=teid + n - 1, size=4, op="inc"),
                    STLVmWrFlowVar(fv_name="te", pkt_offset=off["teid"]),
                    STLVmFlowVar(name="ue", min_value=ue, max_value=ue + n - 1, size=4, op="inc"),
                    STLVmWrFlowVar(fv_name="ue", pkt_offset=off["inner_src"] if up else off["inner_dst"]),
                    STLVmFixIpv4(offset=off["inner"])]
        if g["spread"]:                                  # vary the outer UDP source port too (spreads load on many devices)
            ins += [STLVmFlowVar(name="sp", min_value=49152, max_value=65535, size=2, op="inc"),
                    STLVmWrFlowVar(fv_name="sp", pkt_offset=off["outer_sport"])]
        return STLScVmRaw(ins) if ins else None

    def _plan_gtpu(self, prm):
        """GTP-U: 1. the highest speed without loss per packet size (or one speed for all), with the chosen number
        of tunnels; 2. tunnel scale: the most tunnels at one speed and size without loss."""
        if str(prm.get("ip_version", 4)) == "6":
            raise ValueError("The GTP-U test uses IPv4 tunnels for now")
        do_tp = prm.get("throughput", True) is not False
        do_scale = prm.get("scale", True) is not False
        if not (do_tp or do_scale):
            raise ValueError("Choose at least one part: throughput per packet size, or tunnel scale")
        try:
            sc_rate = float(prm.get("scale_rate", 50))
            sc_size = int(prm.get("scale_size", 512))
            sc_trial = int(prm.get("scale_trial", 20))
            sc_max = int(prm.get("scale_max", 1000000))
        except (TypeError, ValueError):
            raise ValueError("The tunnel scale settings must be numbers")
        g = gtpu.settings(prm, sc_max if do_scale else None)
        base = {k: prm[k] for k in ("pairs", "direction", "dscp") if k in prm}
        sizes = prm.get("sizes") or gtpu.SIZES
        sweep = self._plan_sweep(dict(base, sizes=sizes, method=prm.get("method", "search"), rate=prm.get("rate", 100),
                                      trial=prm.get("trial", 10), tolerance=prm.get("tolerance", 0),
                                      precision=prm.get("precision", 1), flows=1,
                                      latency=g["setup"] == "transport" and prm.get("latency", True) is not False))
        dirs = sweep["dirs"]
        sweep["pkt"]["gtp"] = g
        if do_tp:
            self._check_sizes(sweep["sizes"], dirs, sweep["pkt"])
        used = sorted({p for d in dirs for p in d})
        for p in used:
            if not self.port_cfg[p].get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % p)
        if g["setup"] == "upf":
            l2 = [p for p in used if self.port_cfg[p]["mode"] != "L3"]
            if l2:
                raise ValueError("With a UPF, both ports must be set to Router (L3) under Change port settings, with the "
                                 "UPF (or a router in front of it) as gateway: port %d is not" % l2[0])
        scale = None
        if do_scale:
            if not 0 < sc_rate <= 100:
                raise ValueError("The tunnel scale speed must be between 0 and 100 % of the line")
            if not 2 <= sc_trial <= 600:
                raise ValueError("Each tunnel scale step must last between 2 and 600 seconds")
            if not 1000 <= sc_max <= gtpu.MAX_TUNNELS:
                raise ValueError("The most tunnels to try must be between 1,000 and %s" % format(gtpu.MAX_TUNNELS, ","))
            if not MIN_FRAME <= sc_size <= MAX_FRAME:
                raise ValueError("The tunnel scale packet size must be between %d and %d bytes" % (MIN_FRAME, MAX_FRAME))
            self._check_sizes([sc_size], dirs, sweep["pkt"])
            scale = {"rate": sc_rate, "size": sc_size, "trial": sc_trial, "max": sc_max, "counts": gtpu.scale_counts(sc_max)}
        est = (sweep["duration"] if do_tp else 0) + \
            (gtpu.scale_steps_max(sc_max) * (sc_trial + SWEEP_GAP + 2) if scale else 0)
        summary = dict(sweep["summary"], setup=g["setup"], tunnels=g["tunnels"], teid=g["teid"], ue=g["ue"],
                       ue_range=gtpu.ue_range(g), upf=g["upf"], server=g["server"], spread=g["spread"],
                       throughput=do_tp, scale=bool(scale), estimate=est)
        if g["setup"] == "transport":
            summary["dl_teid"] = g["dl_teid"]
        if scale:
            summary.update(scale_rate=sc_rate, scale_size=sc_size, scale_trial=sc_trial, scale_max=sc_max)
        if not do_tp:
            for k in ("sizes", "method", "rate", "trial", "tolerance", "precision", "max_steps"):
                summary.pop(k, None)
            summary["tolerance"] = sweep["tolerance"]
        summary.pop("flows", None)
        return {"dirs": dirs, "pairs": sweep["pairs"], "sweep": sweep, "throughput": do_tp, "scale": scale, "gtp": g,
                "duration": est, "summary": summary}

    def _run_gtpu(self, plan, t):
        gt = t["gtp"] = {"phase": "throughput" if plan["throughput"] else "scale", "steps": [], "current": None}
        out = {"throughput": [], "scale": None}
        parts = []
        try:
            if plan["throughput"]:
                self._run_sweep(plan["sweep"], t)
                out["throughput"] = t["result"]["rows"]
                parts.append(t["result"].get("tester"))
                t["phase"], t["result"] = "running", None
                if t.get("stopped_by_user"):
                    raise _Stopped()
            if plan["scale"]:
                gt["phase"] = "scale"
                self._gtp_scale(plan, t, gt, parts)
        except _Stopped:
            t["stopped_by_user"] = True
        out["scale"] = gt.get("res")                     # also what was measured before a stop
        gt["phase"], gt["current"] = "done", None
        out["tester"] = health.merge(parts)
        t["result"] = out
        t["phase"] = "done"

    def _gtp_scale(self, plan, t, gt, parts):
        """More and more tunnels at one speed: 1,000, then 4 times more each step up to the most to try; after the
        first step with loss, narrow in between the last good and that count."""
        sc, sw = plan["scale"], plan["sweep"]
        steps = gt["steps"]
        res = gt["res"] = {"rate": sc["rate"], "size": sc["size"], "trial": sc["trial"], "max": sc["max"], "steps": steps,
                           "max_ok": None, "first_fail": None}
        t0 = time.time()

        def trial(n):
            if self._stop_req.is_set():
                raise _Stopped()
            if steps or plan["throughput"]:
                time.sleep(self.step_gap)
            opts = dict(sw["pkt"], gtp=dict(sw["pkt"]["gtp"], tunnels=n))
            streams, _ = self._stream_rates(sw["dirs"], [(sc["size"], 1)], "percent", sc["rate"])
            gt["current"] = {"tunnels": n, "step": len(steps) + 1}
            self._set("running", "Tunnel scale: %s tunnels, %d-byte packets at %g %% of the line" % (format(n, ","), sc["size"], sc["rate"]))
            r = self._stl_trial({"mix": [(sc["size"], 1)], "streams": streams, "duration": sc["trial"], "flows": 1,
                                 "latency": sw["latency"], "pkt": opts}, t, t_offset=time.time() - t0)
            if t.get("stopped_by_user"):
                raise _Stopped()
            ds = r["directions"]
            worst = max(d["loss_pct"] for d in ds)
            ok = all(d["sent"] > 0 and d["received"] > 0 for d in ds) and worst <= sw["tolerance"] + 1e-12
            lat = [d["latency"] for d in ds if d.get("latency")]
            th = r.get("tester") or {}
            parts.append(th)
            steps.append({"tunnels": n, "loss_pct": worst, "passed": ok, "got": sum(d["received"] for d in ds),
                          "gbps": sum(d["avg_rx_bps"] for d in ds), "mpps": sum(d["sent"] for d in ds) / float(sc["trial"]) / 1e6,
                          "lat_avg": max(l["avg"] for l in lat) if lat else None, "lat_max": max(l["max"] for l in lat) if lat else None,
                          "tester": bool(th.get("limited")),
                          "per_dir": [{"from": d["from"], "to": d["to"], "loss_pct": d["loss_pct"]} for d in ds]})
            if ok:
                res["max_ok"] = n if res["max_ok"] is None else max(res["max_ok"], n)
            elif res["first_fail"] is None or n < res["first_fail"]:
                res["first_fail"] = n
            return ok

        for n in sc["counts"]:
            if not trial(n):
                break
        for _ in range(gtpu.SCALE_NARROW):
            if res["first_fail"] is None:
                break
            mid = gtpu.between(res["max_ok"], res["first_fail"])
            if mid is None:
                break
            trial(mid)
        gt["current"] = None
        return res

    # ------------------------------------------------------------------ GTP-U MTU (see gtpmtu.py)
    def _plan_gtpmtu(self, prm):
        """Which user packets cross in one piece inside the tunnel, what happens to bigger ones, and (optionally) what
        fragmenting costs in speed. One port pair; in the UPF setup downlink only (N6 -> UPF -> N3)."""
        if str(prm.get("ip_version", 4)) == "6":
            raise ValueError("The GTP-U MTU test uses IPv4 for now")
        g = gtpu.settings(prm)
        pairs = self._pairs_param(prm)[:1]
        if g["setup"] == "upf":
            direction, dirs = "ba", [(2 * pairs[0] + 1, 2 * pairs[0])]
        else:
            direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        tags = max(len(self._tags(p)) for d in dirs for p in d)
        try:
            lo, hi = int(prm.get("min_size", 1200)), int(prm.get("max_size", 1500))
            trial, prec = int(prm.get("trial", 10)), float(prm.get("precision", 2))
        except (TypeError, ValueError):
            raise ValueError("The sizes and times must be numbers")
        top = gtpmtu.max_inner(tags)
        if not gtpmtu.MIN_INNER <= lo < hi <= top:
            raise ValueError("User packet sizes must go from at least %d B up to at most %d B (the tunnel frame must fit %d B), smallest first"
                             % (gtpmtu.MIN_INNER, top, gtpmtu.MAX_FRAME))
        speed = prm.get("speed", True) is not False
        if speed and not 2 <= trial <= 600:
            raise ValueError("Each speed step must last between 2 and 600 seconds")
        if speed and not 0.5 <= prec <= 20:
            raise ValueError("Accuracy must be between 0.5 and 20 % of the line")
        used = sorted({p for d in dirs for p in d})
        for p in used:
            if not self.port_cfg[p].get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % p)
        if g["setup"] == "upf":
            l2 = [p for p in used if self.port_cfg[p]["mode"] != "L3"]
            if l2:
                raise ValueError("With a UPF, both ports must be set to Router (L3) under Change port settings, with the "
                                 "UPF (or a router in front of it) as gateway: port %d is not" % l2[0])
        try:
            dscp = int(prm.get("dscp", 0) or 0)
        except (TypeError, ValueError):
            dscp = -1
        if not 0 <= dscp <= 63:
            raise ValueError("DSCP must be a number from 0 to 63")
        n1 = len(gtpmtu.coarse_sizes(lo, hi))
        secs = gtpmtu.COPIES / float(gtpmtu.PPS) + 1
        probe_t = 2 * (DIAG_LISTEN + secs + DIAG_TAIL + 3)
        steps = 1 + max(1, math.ceil(math.log2(100.0 / prec)))
        est = int(probe_t + (len(dirs) * 2 * steps * (trial + SWEEP_GAP + 2) if speed else 0))
        summary = {"setup": g["setup"], "upf": g["upf"], "ue": g["ue"], "teid": g["teid"], "server": g["server"],
                   "direction": direction, "pairs": pairs, "min_size": lo, "max_size": hi, "df": bool(prm.get("df")),
                   "speed": speed, "trial": trial, "precision": prec, "tunnels": g["tunnels"], "first_round": n1,
                   "copies": gtpmtu.COPIES, "estimate": est}
        if dscp:
            summary["dscp"] = dscp
        if g["setup"] == "transport":
            summary["dl_teid"] = g["dl_teid"]
        return {"dirs": dirs, "pairs": pairs, "gtp": g, "lo": lo, "hi": hi, "df": bool(prm.get("df")), "dscp": dscp,
                "speed": speed, "trial": trial, "precision": prec, "secs": secs, "duration": est, "summary": summary}

    def _mtu_probes(self, plan, rnd, sizes_by_dir):
        """The probe frames of one round: [{"tx", "rx", "size", "id", "bytes"}]."""
        g, out = plan["gtp"], []
        for tx, rx in plan["dirs"]:
            up, ran, core = self._gtp_ends(tx, rx)
            server = g["server"] or self.port_cfg[core]["ip"]
            plain = g["setup"] == "upf" and not up
            ends = {"tunnel": not plain, "inner_src": g["ue"] if up else server, "inner_dst": server if up else g["ue"],
                    "outer_src": self.port_cfg[tx]["ip"], "outer_dst": g["upf"] if g["setup"] == "upf" else self.port_cfg[rx]["ip"],
                    "teid": g["teid"] if up else g["dl_teid"]}
            for i, size in enumerate(sizes_by_dir.get((tx, rx), [])):
                ident = gtpmtu.ident_of(rnd, tx, i)
                out.append({"tx": tx, "rx": rx, "size": size, "id": ident,
                            "bytes": gtpmtu.probe(size, ident, tx, ends, g, self._tags(tx), plan["df"], plan["dscp"] << 2)})
        return out

    def _probe_capture(self, plan, probes):
        """Send every probe gtpmtu.COPIES times, slowly, in service mode, and capture what every used port receives.
        TRex fills in the MAC addresses (the port's own, and the next hop's or the peer port's)."""
        c = self.client
        used = sorted({p for d in plan["dirs"] for p in d})
        pkts, by_tx = [], {}
        for i, f in enumerate(probes):
            by_tx.setdefault(f["tx"], []).append(STLStream(packet=STLPktBuilder(pkt_buffer=f["bytes"]), name="mtu%d" % i,
                                                           mode=STLTXSingleBurst(total_pkts=gtpmtu.COPIES, pps=gtpmtu.PPS)))
        try:
            with self.lock:
                c.reset(ports=used)
                self._apply_ports()
                c.set_service_mode(ports=used, enabled=True)
                for tx, ss in by_tx.items():
                    c.add_streams(ss, ports=[tx])
                cap = c.start_capture(rx_ports=used, limit=len(probes) * gtpmtu.COPIES * 8 + 2000)
                started = time.time()
            ok = self._diag_wait(DIAG_LISTEN)
            if ok:
                with self.lock:
                    c.start(ports=list(by_tx), force=True)
                ok = self._diag_wait(plan["secs"] + DIAG_TAIL)
            with self.lock:
                try:
                    c.stop(ports=list(by_tx))
                except Exception:
                    pass
                c.stop_capture(cap["id"], output=pkts)
        finally:
            with self.lock:
                try:
                    c.set_service_mode(ports=used, enabled=False)
                    c.remove_all_streams(ports=used)
                except Exception:
                    traceback.print_exc()
        if not ok:
            raise _Stopped()
        return pkts, started

    def _run_gtpmtu(self, plan, t):
        t["phase"] = "running"
        mt = t["mtu"] = {"stage": "probe", "round": 1, "dirs": []}
        rows = {d: {} for d in plan["dirs"]}
        res = {"dirs": [], "copies": gtpmtu.COPIES}
        allpkts, base = [], None

        def show():
            mt["dirs"] = [{"from": tx, "to": rx, "rows": [rows[(tx, rx)][k] for k in sorted(rows[(tx, rx)])]} for tx, rx in plan["dirs"]]

        def round_(rnd, sizes_by_dir, what):
            nonlocal base
            mt["round"] = rnd
            self._set("running", what)
            probes = self._mtu_probes(plan, rnd, sizes_by_dir)
            pkts, started = self._probe_capture(plan, probes)
            base = base or started
            allpkts.extend(pkts)
            got = gtpmtu.analyze(probes, pkts, gtpmtu.COPIES)
            for p in probes:
                r = dict(got[(p["tx"], p["size"])], size=p["size"],
                         frame=gtpmtu.frame_size(p["size"], len(self._tags(p["tx"])), tunnel=not (plan["gtp"]["setup"] == "upf")))
                rows[(p["tx"], p["rx"])][p["size"]] = r
            show()

        try:
            coarse = gtpmtu.coarse_sizes(plan["lo"], plan["hi"])
            round_(1, {d: coarse for d in plan["dirs"]}, "Sending %d user packet sizes inside the tunnel, slowly, and capturing what arrives" % len(coarse))
            fine = {}
            for d in plan["dirs"]:
                good, bad = gtpmtu.limits(list(rows[d].values()))
                if good is not None and bad is not None:
                    fine[d] = gtpmtu.fine_sizes(good, bad)
            if any(fine.values()):
                round_(2, fine, "Narrowing in on the largest size that crosses in one piece")
            for tx, rx in plan["dirs"]:
                rs = [rows[(tx, rx)][k] for k in sorted(rows[(tx, rx)])]
                good, bad = gtpmtu.limits(rs)
                above = next((r for r in rs if r["size"] == bad), None) if bad is not None else None
                d = {"from": tx, "to": rx, "rows": rs, "largest_whole": good, "first_bad": bad,
                     "above": above["outcome"] if above else None, "pieces": above["pieces"] if above else None,
                     "icmp_mtu": max((r["icmp_mtu"] or 0 for r in rs), default=0) or None}
                if good is not None:
                    d["path_mtu"] = good + gtpu.OVERHEAD          # the outer IPv4 packet that still crossed whole
                res["dirs"].append(d)
            mt["stage"] = "speed" if plan["speed"] else "done"
            if plan["speed"]:
                for d in res["dirs"]:
                    if d["largest_whole"] is None or d["above"] not in ("outer", "inner"):
                        continue
                    d["speed"] = {}
                    for key, size, pieces in (("whole", d["largest_whole"], 1), ("frag", d["first_bad"], d["pieces"] or 2)):
                        d["speed"][key] = self._mtu_speed(plan, t, (d["from"], d["to"]), size, pieces)
                    w, f = d["speed"]["whole"], d["speed"]["frag"]
                    if w.get("mpps") and f.get("mpps") is not None:
                        d["speed"]["cost_pct"] = round(100.0 * (1 - f["mpps"] / w["mpps"]), 1)
        except _Stopped:
            t["stopped_by_user"] = True
            res["stopped"] = True
        if allpkts:
            mine = {self.port_cfg[p].get("ip") for p in range(self.nports) if self.port_cfg[p].get("ip")}
            res["capture"] = {"file": self.results.save_capture(t["id"], allpkts, base), "count": len(allpkts),
                              "rows": diagcap.rows(allpkts, mine, 200)}
        mt["stage"] = "done"
        t["result"] = res
        t["phase"] = "done"

    def _mtu_speed(self, plan, t, d, inner, pieces):
        """Highest speed without loss for user packets of `inner` bytes in one direction. A fragmented packet arrives
        as `pieces` frames, so it counts as arrived only if all of them do."""
        tx, rx = d
        frame = gtpmtu.frame_size(inner, len(self._tags(tx)))       # the tunnel-side frame (the UPF case sends it 36 B smaller)
        opts = {"ipv6": False, "dscp": plan["dscp"], "gtp": plan["gtp"]}
        lo, hi, rate, best = 0.0, 100.0, 100.0, None
        t0 = time.time()
        while True:
            if self._stop_req.is_set():
                raise _Stopped()
            time.sleep(self.step_gap)
            streams, _ = self._stream_rates([d], [(frame, 1)], "percent", rate)
            t["mtu"]["current"] = {"from": tx, "size": inner, "rate": round(rate, 2), "pieces": pieces}
            self._set("running", "Speed with %d-byte user packets%s, port %d → %d: %.1f %% of the line"
                      % (inner, " (fragmented into %d)" % pieces if pieces > 1 else "", tx, rx, rate))
            r = self._stl_trial({"mix": [(frame, 1)], "streams": streams, "duration": plan["trial"], "flows": 1,
                                 "latency": False, "pkt": opts}, t, t_offset=time.time() - t0)
            if t.get("stopped_by_user"):
                raise _Stopped()
            x = r["directions"][0]
            want = x["sent"] * pieces
            loss = 100.0 * max(0, want - x["received"]) / want if want else 100.0
            if x["sent"] and loss <= 1e-9:
                lo, best = rate, {"rate": round(rate, 2), "mpps": x["sent"] / float(plan["trial"]) / 1e6,
                                  "gbps": x["sent"] * inner * 8 / float(plan["trial"]) / 1e9}
            else:
                hi = rate
            if hi - lo <= plan["precision"]:
                break
            rate = (lo + hi) / 2.0
        t["mtu"]["current"] = None
        return dict(best or {"rate": 0, "mpps": 0, "gbps": 0}, size=inner, pieces=pieces, frame=frame)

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
        opts = self._pkt_opts(prm, dirs)
        self._check_sizes(sizes, dirs, opts)
        steps = 1 if method == "fixed" else 1 + max(1, math.ceil(math.log2(100.0 / prec)))
        estimate = len(sizes) * steps * (trial + SWEEP_GAP + 2)
        return {"dirs": dirs, "pairs": pairs, "sizes": sizes, "method": method, "rate": rate, "trial": trial,
                "tolerance": tol, "precision": prec, "flows": flows, "latency": latency, "duration": estimate, "pkt": opts,
                "summary": dict({"direction": direction, "pairs": pairs, "sizes": sizes, "method": method, "rate": rate,
                                 "trial": trial, "tolerance": tol, "precision": prec, "flows": flows,
                                 "latency": latency, "estimate": estimate, "max_steps": steps}, **self._pkt_summary(opts, dirs))}

    def _plan_astf(self, prm):
        pairs = self._pairs_param(prm)
        tr = realtraffic.plan(prm)
        duration = int(prm.get("duration", 60))
        if not 5 <= duration <= 86400:
            raise ValueError("Duration must be between 5 seconds and 24 hours")
        crange = _ip_range(prm.get("client_range", "16.0.0.1-16.0.0.255"), "Client addresses")
        srange = _ip_range(prm.get("server_range", "48.0.0.1-48.0.255.255"), "Server addresses")
        # TRex shifts the ranges by 1.0.0.0 for every further pair (ip_offset)
        per_pair = [{"pair": k, "clients": "-".join(_shift_first_octet(x, k) for x in crange),
                     "servers": "-".join(_shift_first_octet(x, k) for x in srange)} for k in pairs]
        summary = {"profile": tr["profile"], "profile_name": tr["profile_name"], "cps": tr["cps"],
                   "duration": duration, "client_range": "-".join(crange),
                   "server_range": "-".join(srange), "pairs": pairs, "per_pair": per_pair,
                   "rate_unit": tr["rate_unit"], "success_pct": tr["success_pct"], "apps": tr["shares"],
                   "bytes_per_conn": tr["bytes_per_conn"], "est_gbps": round(tr["est_gbps"], 3), "long_flows": tr["long_flows"]}
        if tr["gbps"] is not None:
            summary["gbps"] = tr["gbps"]
        if tr["profile"] == realtraffic.CUSTOM:
            summary["app_shares"] = {a: float(v) for a, v in (prm.get("apps") or {}).items() if float(v or 0) > 0}
        plan = {"profile": tr["profile"], "caps": tr["caps"], "apps": tr["apps"], "cps": tr["cps"], "duration": duration,
                "crange": crange, "srange": srange, "pairs": pairs, "success_pct": tr["success_pct"], "summary": summary}
        if prm.get("gtp"):
            self._astf_gtp(prm["gtp"], plan)
        return plan

    def _astf_gtp(self, gp, plan):
        """Realistic traffic inside GTP-U: one tunnel per subscriber; the UE addresses replace the client range."""
        g = gtpu.conn_settings(gp if isinstance(gp, dict) else {})
        used = sorted(p for k in plan["pairs"] for p in (2 * k, 2 * k + 1))
        for p in used:
            if not self.port_cfg[p].get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % p)
        l2 = [p for p in used if self.port_cfg[p]["mode"] != "L3"]
        if l2 and g["setup"] == "upf":
            raise ValueError("With a UPF, both ports must be set to Router (L3) under Change port settings, with the "
                             "UPF (or a router in front of it) as gateway: port %d is not" % l2[0])
        first = ipaddress.IPv4Address(g["ue"])
        crange = [str(first), str(first + (g["tunnels"] - 1))]
        ctx = gtpu.conn_contexts(g, plan["pairs"], lambda p: self.port_cfg[p]["ip"])
        sm = plan["summary"]
        sm["client_range"] = "-".join(crange)
        for pp, c in zip(sm["per_pair"], ctx):
            pp["clients"] = "%s-%s" % (c["src_start"], c["src_end"])
            pp["teids"] = gtpu.teid_range(c["initial_teid"], g["tunnels"])
        sm["gtp"] = dict(g, ue_range=gtpu.ue_range(g))
        if g["setup"] == "transport":
            sm["gtp"].pop("upf")
        # In tunnel mode TRex drops every packet that is not GTP-U, ARP requests too, and sends nothing else either: it
        # cannot answer the device's ARP checks, so the device needs fixed (static) entries for the tunnel-side ports.
        tun_ports = [p for k in plan["pairs"] for p in ((2 * k, 2 * k + 1) if g["setup"] == "transport" else (2 * k,))]
        sm["gtp"]["static_arp"] = [{"port": p, "ip": self.port_cfg[p]["ip"], "mac": self.port_info[p].get("src_mac") or ""} for p in tun_ports]
        plan.update(crange=crange, gtp=g, gtp_ctx=ctx, mode="astfgtp")

    # ------------------------------------------------------------------ test running
    def _check_links(self, pairs):
        used = sorted(p for k in pairs for p in (2 * k, 2 * k + 1))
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

    def _runner(self, kind):
        return {"stl": self._run_stl, "qos": self._run_stl, "failover": self._run_failover, "rfc2544": self._run_rfc2544, "y1564": self._run_y1564, "mac": self._run_mac, "vlan": self._run_vlan, "gtpu": self._run_gtpu, "gtpmtu": self._run_gtpmtu, "routing": self._run_routing, "nat64": self._run_nat64, "overlay": self._run_overlay, "emu": self._run_emu, "replay": self._run_replay, "sweep": self._run_sweep, "burst": self._run_burst, "astf": self._run_astf,
                "cpsmax": self._run_cpsmax, "concmax": self._run_concmax, "rfc9411": self._run_rfc9411, "soak": self._run_soak}[kind]

    def _run(self, kind, plan):
        t = self.test
        try:
            if kind == "suite":
                self._run_suite(plan, t)
            else:
                self._switch(plan.get("mode") or KIND_MODE[kind])
                self._set("running", "Running")
                self._check_links(plan["pairs"])
                self._runner(kind)(plan, t)
                self._maybe_capture(kind, plan, t)
            if self.state in ("running", "stopping"):
                self._set("ready", "Ready")
        except Exception as e:
            traceback.print_exc()
            t["error"] = str(e)
            t["phase"] = "failed"
            ok = self.client is not None and self.mode is not None
            self._set("ready" if ok else "error", "Ready" if ok else "Traffic engine problem: %s" % e)
        finally:
            self._finish(t)

    # ------------------------------------------------------------------ packet capture after a failed test
    def _maybe_capture(self, kind, plan, t):
        """A failed packet test sends a few of its own packets again, slowly, and captures what happens to them."""
        if kind not in CAPTURE_KINDS or t.get("stopped_by_user") or t.get("error") or self._stop_req.is_set():
            return
        if (t.get("request") or {}).get("capture") in (False, 0, "off", "no"):
            return
        try:
            if summarize(kind, t["params"], t.get("result"))["status"] != "fail":
                return
            dp = self._diag_plan(kind, plan)
            if not dp:
                return
            cap = self._diag_capture(dp, t)
            if cap:
                t["capture"] = cap
        except Exception as e:
            traceback.print_exc()
            t["capture"] = {"error": "The packet capture after the test did not work: %s" % e}
        finally:
            if t.get("phase") == "capturing":
                t["phase"] = "done"

    def _diag_plan(self, kind, plan):
        """What to send: every direction of the test, with up to 4 packet types (size, DSCP) from its settings."""
        if kind == "soak":
            if plan.get("mode") != "stl":
                return None
            plan = plan["inner"]
        if kind == "rfc2544":
            plan = plan.get("sweep") or plan
        dirs = [tuple(d) for d in plan.get("dirs") or []]
        if not dirs:
            return None
        size_of = lambda v: int(v) if str(v).isdigit() else 512         # a class of mixed sizes (IMIX): 512 B
        vs = [(size_of(c.get("size")), int(c.get("dscp") or 0)) for c in (plan.get("classes") or plan.get("services") or [])]
        if not vs:
            sizes = [sz for sz, _ in plan.get("mix") or []] or list(plan.get("sizes") or []) or [plan.get("size") or 512]
            sizes = sorted(set(int(x) for x in sizes))
            vs = [(sz, None) for sz in ([sizes[0], sizes[-1]] if len(sizes) > 1 else sizes)]
        vs = list(dict.fromkeys(vs))[:4]
        per = max(10, min(DIAG_PKTS, DIAG_BUDGET // (len(dirs) * len(vs))))
        return {"dirs": dirs, "opts": dict(plan.get("pkt") or {}), "variants": vs, "count": per}

    def _diag_streams(self, dp):
        """{sending port: [streams]}: each packet type once per direction, marked so the capture can tell them apart."""
        out = {}
        for tx, rx in dp["dirs"]:
            for i, (size, dscp) in enumerate(dp["variants"]):
                sport = 4000 + i
                head = len(self._pkt(tx, rx, 0, dp["opts"], sport, 5003, dscp=dscp, payload=b""))
                body = diagcap.MARK + bytes([tx, i])
                payload = body + b"x" * max(0, size - 4 - head - len(body))
                pkt = self._pkt(tx, rx, size, dp["opts"], sport, 5003, dscp=dscp, payload=payload)
                out.setdefault(tx, []).append(STLStream(packet=STLPktBuilder(pkt=pkt), name="cap%d_%d" % (tx, i),
                                                        mode=STLTXSingleBurst(total_pkts=dp["count"], pps=DIAG_PPS)))
        return out

    def _diag_wait(self, secs):
        end = time.time() + secs
        while time.time() < end:
            if self._stop_req.is_set():
                return False
            time.sleep(0.1)
        return True

    def _diag_capture(self, dp, t):
        c = self.client
        dirs = dp["dirs"]
        used = sorted({p for d in dirs for p in d})
        t["phase"] = "capturing"
        self._set("running", "The test failed: sending a few of its packets slowly to see what happens to them")
        pkts, done = [], False
        try:
            with self.lock:
                c.reset(ports=used)
                self._apply_ports()
                c.set_service_mode(ports=used, enabled=True)
                streams = self._diag_streams(dp)
                for tx, ss in streams.items():
                    c.add_streams(ss, ports=[tx])
                cap = c.start_capture(tx_ports=used, rx_ports=used, limit=DIAG_LIMIT)
                started = time.time()
            if self._diag_wait(DIAG_LISTEN):
                with self.lock:
                    c.start(ports=list(streams), force=True)
                done = self._diag_wait(dp["count"] / float(DIAG_PPS) + DIAG_TAIL)
            with self.lock:
                try:
                    c.stop(ports=list(streams))
                except Exception:
                    pass
                c.stop_capture(cap["id"], output=pkts)
        finally:
            with self.lock:
                try:
                    c.set_service_mode(ports=used, enabled=False)
                    c.remove_all_streams(ports=used)
                except Exception:
                    traceback.print_exc()
        if not done:
            return None                                     # stopped by hand
        tags = {p: self._tags(p) for p in used}
        l3 = {p: self.port_cfg[p]["mode"] == "L3" for p in used}
        mine = {self.port_cfg[p].get(k) for p in range(self.nports) for k in ("ip", "ipv6") if self.port_cfg[p].get(k)}
        per_dir = dp["count"] * len(dp["variants"])
        an = diagcap.analyze(pkts, dirs, per_dir, tags, l3, mine, DIAG_PPS * len(dp["variants"]))
        name = self.results.save_capture(t["id"], pkts, started)
        return dict(an, file=name, count=len(pkts), full=len(pkts) >= DIAG_LIMIT, per_dir=per_dir,
                    rate_pps=DIAG_PPS * len(dp["variants"]), rows=diagcap.rows(pkts, mine),
                    variants=[{"size": sz, "dscp": dp["opts"].get("dscp", 0) if d is None else d} for sz, d in dp["variants"]])

    def _finish(self, t):
        """After every test: save it, send its alert, tell the queue, then mark it finished."""
        self._save_result(t)
        self._end_alert(t)
        if self.on_finished:
            try:
                self.on_finished(t)
            except Exception:
                traceback.print_exc()
        t["finished"] = True

    # ------------------------------------------------------------------ test suites
    def _plan_suite(self, prm):
        sid = prm.get("suite")
        if sid not in SUITES:
            raise ValueError("Pick a test suite")
        pairs = self._pairs_param(prm)
        direction, _ = self._directions(prm.get("direction", "both"), pairs)

        def opt_num(key, label, lo, hi):
            v = prm.get(key)
            if v in (None, "", 0):
                return None
            try:
                v = float(v)
            except Exception:
                raise ValueError("%s must be a number" % label)
            if not lo <= v <= hi:
                raise ValueError("%s must be between %g and %g" % (label, lo, hi))
            return v
        sp = {"pairs": pairs, "direction": direction, "jumbo": bool(prm.get("jumbo")),
              "expect_gbps": opt_num("expect_gbps", "Expected throughput", 0.001, 100000),
              "expect_cps": opt_num("expect_cps", "Expected connections per second", 1, 20_000_000),
              "max_loss_pct": opt_num("max_loss_pct", "Allowed loss", 0, 10) or 0.0,
              "client_range": prm.get("client_range") or "16.0.0.1-16.0.0.255",
              "server_range": prm.get("server_range") or "48.0.0.1-48.0.255.255"}
        steps = []
        for name, kind, params, crit in SUITES[sid]["build"](sp):
            fb = params.pop("_fallback_percent", None)
            try:
                plan = self._plan(kind, params)
            except ValueError as e:
                if fb is None:
                    raise ValueError("%s: %s" % (name, e))
                params.update(rate_unit="percent", rate_value=fb)   # expected speed is above the line: use line rate
                plan = self._plan(kind, params)
                name += " (capped at line rate)"
            steps.append({"name": name, "kind": kind, "plan": plan, "crit": crit})
        total = sum(st["plan"]["duration"] for st in steps) + SUITE_GAP * len(steps) + \
            15 * len(set(KIND_MODE[st["kind"]] for st in steps))
        summary = {"suite": sid, "suite_name": SUITES[sid]["name"], "pairs": pairs, "direction": direction,
                   "expect_gbps": sp["expect_gbps"], "expect_cps": sp["expect_cps"], "jumbo": sp["jumbo"],
                   "max_loss_pct": sp["max_loss_pct"], "steps": [st["name"] for st in steps]}
        return {"steps": steps, "pairs": pairs, "duration": total, "summary": summary}

    def suite_preview(self, q):
        """Steps and time estimate for the suite form (query string values)."""
        one = lambda k, d=None: (q.get(k) or [d])[0]
        prm = {"suite": one("suite"), "direction": one("direction", "both"), "jumbo": one("jumbo") == "1",
               "expect_gbps": one("expect_gbps"), "expect_cps": one("expect_cps"),
               "max_loss_pct": one("max_loss_pct")}
        if one("pairs"):
            prm["pairs"] = [x for x in one("pairs").split(",") if x != ""]
        plan = self._plan_suite(prm)
        return {"steps": [{"name": st["name"], "kind": st["kind"], "duration": st["plan"]["duration"]}
                          for st in plan["steps"]], "duration": plan["duration"]}

    def _run_suite(self, plan, t):
        self._step_samples = {}
        self._switch(KIND_MODE[plan["steps"][0]["kind"]])
        self._check_links(plan["pairs"])              # fail fast: every step would fail the same way
        t["phase"] = "running"
        steps = t["suite"]["steps"]
        for i, (st, sp) in enumerate(zip(steps, plan["steps"])):
            if self._stop_req.is_set():
                st["status"] = "skipped"
                continue
            if i:
                time.sleep(SUITE_GAP)
            t["suite"]["current"] = i
            st["status"] = "running"
            st["started"] = time.time()
            try:
                self._switch(KIND_MODE[sp["kind"]])
                self._set("running", "Step %d of %d: %s" % (i + 1, len(steps), st["name"]))
                self._check_links(plan["pairs"])
                self._new_samples(t)
                self._runner(sp["kind"])(sp["plan"], st)
                sm = summarize(sp["kind"], st["params"], st.get("result"), stopped=st.get("stopped_by_user"),
                               crit=sp["crit"])
            except Exception as e:
                traceback.print_exc()
                st["error"] = str(e)
                sm = summarize(sp["kind"], st["params"], None, error=str(e))
                if self.client is None or self.mode is None:          # engine gone: no point going on
                    self._stop_req.set()
            st["summary"] = sm
            st["status"] = sm["status"]
            st["phase"] = "done"
            self._step_samples[i] = downsample(self.samples)
            if st.get("stopped_by_user"):
                t["stopped_by_user"] = True
                self._stop_req.set()
        t["suite"]["current"] = None
        if self._stop_req.is_set():
            t["stopped_by_user"] = True
        t["result"] = {"steps_run": len([s for s in steps if s["status"] not in ("skipped", "waiting")])}
        t["phase"] = "done"

    def _sample_loop(self, t, active_fn, duration, extra_fn, t_offset=0.0):
        """Collect one sample per second until traffic stops, the user stops, or time is up."""
        c = self.client
        t0 = time.time()
        prev = None
        while True:
            time.sleep(1)
            with self.lock:
                st = c.get_stats(skip_zero=False) if self.mode in ASTF_MODES else c.get_stats()
                active = active_fn()
            now = time.time() - t0
            smp = {"t": round(t_offset + now, 1)}
            for p in range(self.nports):
                smp["tx%d" % p] = st[p]["tx_bps"]
                smp["rx%d" % p] = st[p]["rx_bps"]
                smp["txp%d" % p] = st[p].get("tx_pps", 0)
                smp["rxp%d" % p] = st[p].get("rx_pps", 0)
                smp["opk%d" % p] = st[p]["opackets"]
                smp["ipk%d" % p] = st[p]["ipackets"]
            g = st.get("global") or {}
            if self.mode in ("stl", "route", "emu"):             # is TRex keeping up? (see health.py)
                smp["cpu"] = round(g.get("cpu_util") or 0, 1)
                smp["rxcpu"] = round(g.get("rx_cpu_util") or 0, 1)
                smp["txe"] = g.get("tx_expected_pps") or 0
                smp["txa"] = g.get("tx_pps") or 0
            smp.update(extra_fn(st, prev))
            prev = st
            self.samples.append(smp)
            if len(self.samples) > MAX_SAMPLES:
                drop = len(self.samples) - MAX_SAMPLES
                self.samples = self.samples[drop:]
                self.sample_base += drop
            t["elapsed"] = round(t_offset + now)
            if self._stop_req.is_set():
                t["stopped_by_user"] = True
                return st
            if not active or now > duration + 5:
                return st

    def _run_stl(self, plan, t):
        t["phase"] = "running"
        t["result"] = self._stl_trial(plan, t)
        t["phase"] = "done"

    def _stl_trial(self, plan, t, t_offset=0.0):
        """Send the streams in `plan` for plan['duration'] seconds and return per-direction results."""
        c = self.client
        first_sample = len(self.samples)
        with self.lock:
            c.reset(ports=self._all_ports())
            self._apply_ports()
            tx_ports = []
            opts = plan.get("pkt") or {}
            for tx, (rx, pps) in plan["streams"].items():
                streams = []
                if plan.get("classes"):                   # QoS: one set of streams per traffic class
                    for ci, cl in enumerate(plan["classes"]):
                        cpps = plan["class_pps"][tx][ci]
                        lat_pps = min(QOS_SAMPLE_PPS, cpps / 2.0)
                        wsum = float(sum(w for _, w in cl["mix"]))
                        for i, (size, w) in enumerate(cl["mix"]):
                            streams.append(STLStream(packet=self._data_pkt(tx, rx, size, opts, plan["flows"], cl["dscp"]),
                                                     mode=STLTXCont(pps=(cpps - lat_pps) * w / wsum), name="q%d_%d_%d" % (tx, ci, i)))
                        lsize = max(cl["mix"][0][0], 128)
                        streams.append(STLStream(packet=STLPktBuilder(pkt=self._pkt(tx, rx, lsize, opts, 1024, 5002, cl["dscp"], "y")),
                                                 mode=STLTXCont(pps=lat_pps), name="ql%d_%d" % (tx, ci),
                                                 flow_stats=STLFlowLatencyStats(pg_id=QOS_PG_BASE + 8 * tx + ci)))
                else:
                    wsum = float(sum(w for _, w in plan["mix"]))
                    for i, (size, w) in enumerate(plan["mix"]):
                        streams.append(STLStream(packet=self._data_pkt(tx, rx, size, opts, plan["flows"]),
                                                 mode=STLTXCont(pps=pps * w / wsum), name="s%d_%d" % (tx, i),
                                                 **(self._ovl_stream_kw(tx, opts) if opts.get("ovl") else {})))
                    if plan["latency"]:
                        lpkt = self._pkt(tx, rx, 0, opts, 1024, 5002, payload="y" * 82)
                        streams.append(STLStream(packet=STLPktBuilder(pkt=lpkt), mode=STLTXCont(pps=1000),
                                                 flow_stats=STLFlowLatencyStats(pg_id=LAT_PG_BASE + tx),
                                                 name="lat%d" % tx))
                c.add_streams(streams, ports=[tx])
                tx_ports.append(tx)
            c.clear_stats()
            rx_ports = sorted({rx for rx, _ in plan["streams"].values()})
            xs0 = health.snapshot(c, sorted(set(tx_ports) | set(rx_ports)))
            c.start(ports=tx_ports, mult="1", duration=plan["duration"], force=True)
        self._set("running", "Sending traffic")

        ncl = len(plan.get("classes") or [])
        if ncl:
            pg_ids = [QOS_PG_BASE + 8 * tx + ci for tx in tx_ports for ci in range(ncl)]
        else:
            pg_ids = [LAT_PG_BASE + tx for tx in tx_ports] if plan["latency"] else []
        top = min(range(ncl), key=lambda ci: (not plan["classes"][ci]["priority"], ci)) if ncl else None

        def extra(st, prev):
            out = {}
            if pg_ids:
                with self.lock:
                    allpg = c.get_pgid_stats(pg_ids)
                lat = allpg.get("latency", {})
                if plan.get("pg_hook"):
                    try:
                        plan["pg_hook"](allpg)
                    except Exception:
                        traceback.print_exc()
                for pg in pg_ids:
                    l = lat.get(pg, {}).get("latency", {})
                    if ncl:                                # QoS: q<class>_<port> = delay; lat<port> = top priority class
                        tx, ci = (pg - QOS_PG_BASE) // 8, (pg - QOS_PG_BASE) % 8
                        if l:
                            out["q%d_%d" % (ci, tx)] = l.get("average", 0)
                            if ci == top:
                                out["lat%d" % tx] = l.get("average", 0)
                        continue
                    if l:
                        out["lat%d" % (pg - LAT_PG_BASE)] = l.get("average", 0)
                        out["lmax%d" % (pg - LAT_PG_BASE)] = l.get("last_max", 0)
                    out["ldrop%d" % (pg - LAT_PG_BASE)] = lat.get(pg, {}).get("err_cntrs", {}).get("dropped", 0)
            if plan.get("hook"):
                try:
                    plan["hook"](st, out)
                except Exception:
                    traceback.print_exc()
            return out

        try:
            self._sample_loop(t, lambda: c.is_traffic_active(ports=tx_ports), plan["duration"], extra, t_offset)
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
            xs1 = health.snapshot(c, sorted(set(tx_ports) | set(rx_ports)))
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
            txp = [s.get("txp%d" % tx, 0) for s in mine if s.get("txp%d" % tx, 0) > 0]
            rxp = [s.get("rxp%d" % rx, 0) for s in mine if s.get("rxp%d" % rx, 0) > 0]
            d["avg_tx_pps"] = sum(txp) / len(txp) if txp else 0
            d["avg_rx_pps"] = sum(rxp) / len(rxp) if rxp else 0
            if pg_ids and not ncl:
                lt = self._lat_of(lat, LAT_PG_BASE + tx)
                if lt:
                    d["latency"] = lt
            res["directions"].append(d)
        res["tester"] = health.assess(xs0, xs1, self.samples[first_sample:], tx_ports, rx_ports,
                                      sum(d["lost"] for d in res["directions"]))
        if ncl:
            res["classes"] = []
            for ci, cl in enumerate(plan["classes"]):
                per = []
                for tx, (rx, _) in plan["streams"].items():
                    pg = QOS_PG_BASE + 8 * tx + ci
                    fs = lat.get("flow_stats", {}).get(pg, {})
                    sent_s = (fs.get("tx_pkts") or {}).get("total", 0)
                    got_s = (fs.get("rx_pkts") or {}).get("total", 0)
                    drop = (lat.get("latency", {}).get(pg, {}).get("err_cntrs") or {}).get("dropped", 0)
                    lost_s = max(drop, sent_s - got_s, 0) if sent_s else drop
                    per.append({"from": tx, "to": rx, "sample_sent": sent_s, "sample_lost": lost_s,
                                "loss_pct": 100.0 * lost_s / sent_s if sent_s else None, "latency": self._lat_of(lat, pg),
                                "rate_gbps": plan["class_pps"][tx][ci] * cl["avg_size"] * 8 / 1e9})
                res["classes"].append({"name": cl["name"], "dscp": cl["dscp"], "priority": cl["priority"], "size": cl["size"],
                                       "rate": cl["rate"], "avg_size": round(cl["avg_size"], 1), "per_dir": per})
        return res

    @staticmethod
    def _lat_of(lat, pg):
        l = lat.get("latency", {}).get(pg, {}) if lat else {}
        li, ec = l.get("latency", {}), l.get("err_cntrs", {})
        if not li:
            return None
        hist = li.get("histogram") or {}
        pc = percentiles(hist, li.get("total_min"), li.get("total_max"))
        return {"min": li.get("total_min"), "avg": li.get("average"), "max": li.get("total_max"), "jitter": li.get("jitter"),
                "p50": pc.get("50"), "p90": pc.get("90"), "p99": pc.get("99"), "p999": pc.get("99.9"),
                "hist": sorted([int(k), int(v)] for k, v in hist.items() if int(v) > 0),
                "out_of_order": ec.get("out_of_order", 0), "dup": ec.get("dup", 0)}

    # ------------------------------------------------------------------ packet size sweep (RFC 2544 style)
    def _run_sweep(self, plan, t):
        t_start = time.time()
        rows = []
        t["phase"] = "running"
        t["sweep"] = {"rows": rows, "current": None}
        tx_ports = [tx for tx, _ in plan["dirs"]]

        def trial(size, rate):
            if self._stop_req.is_set():
                raise _Stopped()
            if any(r["trials"] for r in rows):
                time.sleep(SWEEP_GAP)
            streams, _ = self._stream_rates(plan["dirs"], [(size, 1)], "percent", rate)
            tp = {"mix": [(size, 1)], "streams": streams, "duration": plan["trial"],
                  "flows": plan["flows"], "latency": plan["latency"], "pkt": plan.get("pkt") or {}}
            t["sweep"]["current"] = {"size": size, "rate": round(rate, 2),
                                             "step": len(rows[-1]["trials"]) + 1}
            self._set("running", "Testing %d-byte packets at %.1f %% of the line" % (size, rate))
            res = self._stl_trial(tp, t, t_offset=time.time() - t_start)
            if t.get("stopped_by_user"):
                raise _Stopped()
            got = sum(d["received"] for d in res["directions"])
            worst = max(d["loss_pct"] for d in res["directions"])
            passed = all(d["sent"] > 0 and d["received"] > 0 for d in res["directions"]) and \
                worst <= plan["tolerance"] + 1e-12
            th = res.get("tester") or {}
            rows[-1]["trials"].append({"rate": round(rate, 2), "loss_pct": worst, "passed": passed, "tester": bool(th.get("limited"))})
            rows[-1].setdefault("_health", []).append(th)
            if not passed and th.get("limited"):
                rows[-1]["tester_limited"] = True
            return passed, res, got

        def summarize(rate, res):
            lat = [d["latency"] for d in res["directions"] if d.get("latency")]
            return {"rate": round(rate, 2),
                    "gbps": sum(d["avg_rx_bps"] for d in res["directions"]),              # total of all directions
                    "mpps": sum(d["sent"] for d in res["directions"]) / float(plan["trial"]) / 1e6,
                    "loss_pct": max(d["loss_pct"] for d in res["directions"]),
                    "lat_avg": max(l["avg"] for l in lat) if lat else None,
                    "lat_max": max(l["max"] for l in lat) if lat else None,
                    "lat_p99": max((l.get("p99") or 0) for l in lat) if lat and any(l.get("p99") for l in lat) else None,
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
            t["stopped_by_user"] = True
            if rows and rows[-1]["status"] == "running":
                rows[-1]["status"] = "stopped"
        t["sweep"]["current"] = None
        parts = []
        for r in rows:
            parts += r.pop("_health", [])
        t["result"] = {"rows": rows, "tester": health.merge(parts)}
        t["phase"] = "done"

    # ------------------------------------------------------------------ realistic traffic (ASTF)
    @staticmethod
    def _astf_profile(plan):
        """The TRex profile of a realistic-traffic plan: one template group per application. -> (profile, mult, caps)"""
        caps_def = plan.get("caps") or ASTF_PROFILES[plan["profile"]]["caps"]
        total_cps = sum(cps for _, cps, _ in caps_def)
        mult = plan["cps"] / total_cps                    # TRex: mult multiplies the profile's total CPS
        ip_gen = ASTFIPGen(glob=ASTFIPGenGlobal(ip_offset="1.0.0.0"),
                           dist_client=ASTFIPGenDist(ip_range=plan["crange"], distribution="seq"),
                           dist_server=ASTFIPGenDist(ip_range=plan["srange"], distribution="seq"))
        caps = []
        for f, cps, port in caps_def:
            kw = {"file": os.path.join(AVL, f), "cps": cps, "tg_name": realtraffic.CAPS[f][0]}   # one group per application
            if port:
                kw["port"] = port
            caps.append(ASTFCapInfo(**kw))
        kw = {}
        if plan.get("gtp"):                                 # inside GTP-U: room for the 36 B of tunnel headers
            gi = ASTFGlobalInfo()
            gi.tcp.mss = plan["gtp"]["mss"]
            kw = {"default_c_glob_info": gi, "default_s_glob_info": gi}
        profile = ASTFProfile(default_ip_gen=ip_gen, cap_list=caps, **kw)
        return profile, mult, caps_def

    def _run_astf(self, plan, t):
        c = self.client
        t["phase"] = "running"
        profile, mult, caps_def = self._astf_profile(plan)
        clients = [2 * k for k in plan["pairs"]]
        servers = [2 * k + 1 for k in plan["pairs"]]
        mask = sum(1 << p for p in clients)
        with self.lock:
            c.reset()
            self._apply_ports()
            if plan.get("gtp"):
                self._astf_tunnels(plan)
            c.load_profile(profile)
            c.clear_stats()
            c.start(mult=mult, duration=plan["duration"], nc=True, block=False, client_mask=mask)
        self._set("running", "Sending traffic")

        def extra(st, prev):
            tr = st.get("traffic", {})
            cl, sv = tr.get("client", {}), tr.get("server", {})
            g = st.get("global", {})
            out = {"cps": g.get("tx_cps", 0), "flows": cl.get("m_active_flows", 0),
                   "est": cl.get("m_est_flows", 0),
                   "drops": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0)}
            if plan.get("hook"):
                try:
                    plan["hook"](st, out)
                except Exception:
                    traceback.print_exc()
            return out

        def active():
            stt = c.get_profiles_state()
            return any(v not in ("STATE_IDLE", "STATE_LOADED") for v in stt.values())

        try:
            self._sample_loop(t, active, plan["duration"], extra)
        finally:
            with self.lock:
                try:
                    c.stop(block=True)
                except Exception:
                    pass
        t["phase"] = "finishing"
        time.sleep(1.0)
        with self.lock:
            st = c.get_stats(skip_zero=False)
            apps = plan.get("apps") or realtraffic.apps_of(caps_def)
            try:
                tg = c.get_traffic_tg_stats(apps, skip_zero=False)
            except Exception:
                traceback.print_exc()
                tg = None
        tr = st.get("traffic", {})
        cl, sv = tr.get("client", {}), tr.get("server", {})
        errors = []
        for side, d in (("client", cl), ("server", sv)):
            for k, v in d.items():
                if k.startswith("err_") and v:
                    errors.append(dict({"side": side, "name": ASTF_ERR_NAMES.get(k, k), "count": v},
                                       **({"minor": True} if k in ASTF_MINOR_ERRS else {})))

        def avg_of(ports, key="tx"):
            vals = [sum(s.get("%s%d" % (key, p), 0) for p in ports) for s in self.samples]
            vals = [v for v in vals if v > 0]
            return sum(vals) / len(vals) if vals else 0

        cps_s = [s.get("cps", 0) for s in self.samples if s.get("cps", 0) > 0]
        t["result"] = {
            "attempted": cl.get("tcps_connattempt", 0) + cl.get("udps_connects", 0),
            "completed": cl.get("tcps_connects", 0) + min(cl.get("udps_connects", 0), sv.get("udps_accepts", 0)),
            "accepted": sv.get("tcps_accepts", 0) + sv.get("udps_accepts", 0),
            "dropped": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0),
            "timeouts": cl.get("tcps_rexmttimeo", 0) + sv.get("tcps_rexmttimeo", 0),
            "retransmits": cl.get("tcps_sndrexmitpack", 0) + sv.get("tcps_sndrexmitpack", 0),
            "client_bytes": cl.get("tcps_sndbyte", 0) + cl.get("udps_sndbyte", 0),
            "server_bytes": sv.get("tcps_sndbyte", 0) + sv.get("udps_sndbyte", 0),
            "avg_up_bps": avg_of(clients),
            "avg_down_bps": avg_of(servers),
            "avg_pps": avg_of(clients + servers, "txp"),
            "avg_cps": sum(cps_s) / len(cps_s) if cps_s else 0,
            "peak_flows": max([s.get("flows", 0) for s in self.samples] or [0]),
            "per_pair": [{"pair": k, "up_bps": avg_of([2 * k]), "down_bps": avg_of([2 * k + 1]),
                          "sent": [st[2 * k]["opackets"], st[2 * k + 1]["opackets"]],
                          "received": [st[2 * k]["ipackets"], st[2 * k + 1]["ipackets"]]}
                         for k in plan["pairs"]],
            "errors": errors,
        }
        if tg is not None:
            secs = max(1.0, (self.samples[-1]["t"] - self.samples[0]["t"]) if len(self.samples) > 1 else plan["duration"])
            t["result"]["apps"] = realtraffic.per_app(tg, apps, secs)
        t["phase"] = "done"

    def _astf_tunnels(self, plan):
        """TRex's GTP-U tunnel mode for a realistic-traffic run: loopback (TRex is both tunnel ends) for a device on the
        path, without loopback for a UPF (the server side sees plain packets)."""
        from trex.astf.tunnels_topo import TunnelsTopo
        c = self.client
        sup = c.is_tunnel_supported(1) or {}
        if not sup.get("is_tunnel_supported"):
            raise RuntimeError("TRex cannot run GTP-U tunnels here: %s" % (sup.get("error_msg") or "not supported"))
        c.activate_tunnel(tunnel_type=1, activate=True, loopback=plan["gtp"]["setup"] == "transport")
        try:
            c.tunnels_topo_clear()                          # the last run's tunnels (a second load would overlap them)
        except Exception:
            pass
        topo = TunnelsTopo()
        for ctx in plan["gtp_ctx"]:
            topo.add_tunnel_ctx(**dict((k, v) for k, v in ctx.items() if k != "pair"))
        c.tunnels_topo_load(topo)

    # ------------------------------------------------------------------ connection limits (ASTF)
    def _conn_common(self, prm):
        pairs = self._pairs_param(prm)
        crange = _ip_range(prm.get("client_range", "16.0.0.1-16.0.0.255"), "Client addresses")
        srange = _ip_range(prm.get("server_range", "48.0.0.1-48.0.255.255"), "Server addresses")
        per_pair = [{"pair": k, "clients": "-".join(_shift_first_octet(x, k) for x in crange),
                     "servers": "-".join(_shift_first_octet(x, k) for x in srange)} for k in pairs]
        return pairs, crange, srange, per_pair

    def _plan_cpsmax(self, prm):
        pairs, crange, srange, per_pair = self._conn_common(prm)

        def num(key, label, default, lo, hi):
            try:
                v = float(prm.get(key, default))
            except Exception:
                raise ValueError("%s must be a number" % label)
            if not lo <= v <= hi:
                raise ValueError("%s must be between %s and %s" % (label, format(lo, ","), format(hi, ",")))
            return v
        start = num("start_cps", "Starting rate", 1000, 10, 10_000_000)
        top = num("max_cps", "Highest rate to try", 1_000_000, 100, 50_000_000)
        if top <= start:
            raise ValueError("The highest rate to try must be above the starting rate")
        trial = int(num("trial", "Each step", 10, 3, 300))
        ok_pct = num("success_pct", "Connections that must succeed", 99.9, 90, 100)
        prec = num("precision", "Accuracy", 5, 1, 50)
        doubling = max(1, math.ceil(math.log2(top / start)))
        steps = doubling + 1 + max(1, math.ceil(math.log2(100.0 / prec)))
        estimate = steps * (trial + LIMIT_GAP + 2)
        summary = {"pairs": pairs, "start_cps": start, "max_cps": top, "trial": trial, "success_pct": ok_pct,
                   "precision": prec, "client_range": "-".join(crange), "server_range": "-".join(srange),
                   "per_pair": per_pair, "estimate": estimate}
        return {"pairs": pairs, "crange": crange, "srange": srange, "start": start, "top": top, "trial": trial,
                "ok_pct": ok_pct, "prec": prec, "duration": estimate, "summary": summary}

    def _plan_concmax(self, prm):
        pairs, crange, srange, per_pair = self._conn_common(prm)
        try:
            target = int(float(prm.get("target", 100000)))
            ramp = int(float(prm.get("ramp", 60)))
            hold = int(float(prm.get("hold", 30)))
        except Exception:
            raise ValueError("Numbers only, please")
        if not 100 <= target <= 50_000_000:
            raise ValueError("Open connections to try must be between 100 and 50,000,000")
        if not 5 <= ramp <= 3600:
            raise ValueError("Ramp-up time must be between 5 seconds and 1 hour")
        if not 5 <= hold <= 3600:
            raise ValueError("Hold time must be between 5 seconds and 1 hour")
        rate = target / float(ramp)
        n_cl = sum(int(ipaddress.IPv4Address(crange[1])) - int(ipaddress.IPv4Address(crange[0])) + 1 for _ in pairs)
        if target > n_cl * 60000:
            raise ValueError("%s open connections need more client addresses: each address can hold about "
                             "60,000. Widen the client range." % format(target, ","))
        summary = {"pairs": pairs, "target": target, "ramp": ramp, "hold": hold, "rate": round(rate),
                   "client_range": "-".join(crange), "server_range": "-".join(srange), "per_pair": per_pair}
        return {"pairs": pairs, "crange": crange, "srange": srange, "target": target, "ramp": ramp, "hold": hold,
                "rate": rate, "duration": ramp + hold + 5, "summary": summary}

    @staticmethod
    def _conn_profile(crange, srange, hold_s=0):
        """One small HTTP request/response per connection; optionally keep the connection open hold_s seconds."""
        prog_c = ASTFProgram()
        prog_c.send(CONN_REQ)
        prog_c.recv(len(CONN_RESP))
        if hold_s:
            prog_c.delay(int(hold_s * 1000000))
        prog_s = ASTFProgram()
        prog_s.recv(len(CONN_REQ))
        prog_s.send(CONN_RESP)
        prog_s.wait_for_peer_close()
        ip_gen = ASTFIPGen(glob=ASTFIPGenGlobal(ip_offset="1.0.0.0"),
                           dist_client=ASTFIPGenDist(ip_range=crange, distribution="seq"),
                           dist_server=ASTFIPGenDist(ip_range=srange, distribution="seq"))
        tmpl = ASTFTemplate(client_template=ASTFTCPClientTemplate(program=prog_c, ip_gen=ip_gen, cps=1),
                            server_template=ASTFTCPServerTemplate(program=prog_s))
        return ASTFProfile(default_ip_gen=ip_gen, templates=tmpl)

    @staticmethod
    def _conn_counters(st):
        tr = st.get("traffic", {})
        cl, sv = tr.get("client", {}), tr.get("server", {})
        errs = {}
        for side, d in (("client", cl), ("server", sv)):
            for k, v in d.items():
                if k.startswith("err_") and v:
                    errs["%s:%s" % (side, k)] = v
        return {"att": cl.get("tcps_connattempt", 0), "conn": cl.get("tcps_connects", 0),
                "acc": sv.get("tcps_accepts", 0), "est": cl.get("m_est_flows", 0),
                "flows": cl.get("m_active_flows", 0),
                "drops": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0),
                "rexmit": cl.get("tcps_rexmttimeo", 0) + sv.get("tcps_rexmttimeo", 0), "errs": errs}

    @staticmethod
    def _tester_limited(errs):
        return any(k.split(":")[1] in ("err_no_memory", "err_flow_overflow", "err_cwf") for k in errs)

    def _conn_extra(self):
        def extra(st, prev):
            k = self._conn_counters(st)
            g = st.get("global", {})
            return {"cps": g.get("tx_cps", 0), "flows": k["flows"], "est": k["est"], "att": k["att"],
                    "conn": k["conn"], "drops": k["drops"]}
        return extra

    def _run_cpsmax(self, plan, t):
        c = self.client
        t["phase"] = "running"
        trials = []
        t["limit"] = {"trials": trials, "current": None}
        mask = sum(1 << (2 * k) for k in plan["pairs"])
        with self.lock:
            c.reset()
            self._apply_ports()
            c.load_profile(self._conn_profile(plan["crange"], plan["srange"]))
        t0 = time.time()

        def trial(rate):
            if self._stop_req.is_set():
                raise _Stopped()
            if trials:
                time.sleep(LIMIT_GAP)
            t["limit"]["current"] = {"cps": round(rate), "step": len(trials) + 1}
            self._set("running", "Trying %s new connections per second" % format(int(rate), ","))
            with self.lock:
                c.clear_stats()
                c.start(mult=rate, duration=plan["trial"], nc=True, block=False, client_mask=mask)
            try:
                self._sample_loop(t, lambda: any(v not in ("STATE_IDLE", "STATE_LOADED")
                                                 for v in c.get_profiles_state().values()),
                                  plan["trial"], self._conn_extra(), t_offset=time.time() - t0)
            finally:
                with self.lock:
                    try:
                        c.stop(block=True)
                    except Exception:
                        pass
            if t.get("stopped_by_user"):
                raise _Stopped()
            time.sleep(1.0)
            with self.lock:
                k = self._conn_counters(c.get_stats(skip_zero=False))
            asked = rate * plan["trial"]
            ok = 100.0 * k["conn"] / k["att"] if k["att"] else 0.0
            row = {"cps": round(rate), "attempted": k["att"], "completed": k["conn"], "success_pct": round(ok, 4),
                   "reached_cps": round(k["att"] / float(plan["trial"])), "drops": k["drops"],
                   "timeouts": k["rexmit"], "errors": k["errs"],
                   "tester_limited": k["att"] < 0.9 * asked or self._tester_limited(k["errs"])}
            row["passed"] = (not row["tester_limited"]) and k["att"] > 0 and ok >= plan["ok_pct"]
            trials.append(row)
            return row

        res = {"best_cps": None, "first_fail": None, "limited_by": None, "trials": trials}
        try:
            rate, lo, hi = plan["start"], None, None
            while True:                                   # 1. double until something fails
                r = trial(rate)
                if r["tester_limited"]:
                    res["limited_by"] = "tester"
                    break
                if not r["passed"]:
                    hi = rate
                    break
                lo = rate
                if rate >= plan["top"]:
                    res["limited_by"] = "max"
                    break
                rate = min(plan["top"], rate * 2)
            if hi is not None and lo is not None:         # 2. narrow down between last pass and first fail
                while (hi - lo) / hi * 100 > plan["prec"]:
                    rate = (lo + hi) / 2.0
                    r = trial(rate)
                    if r["tester_limited"]:
                        res["limited_by"] = "tester"
                        break
                    if r["passed"]:
                        lo = rate
                    else:
                        hi = rate
            if hi is not None and res["limited_by"] is None:
                res["limited_by"] = "device"
            res["best_cps"] = round(lo) if lo else None
            res["first_fail"] = round(hi) if hi else None
        except _Stopped:
            t["stopped_by_user"] = True
            passed = [x["cps"] for x in trials if x["passed"]]
            res["best_cps"] = max(passed) if passed else None
        t["limit"]["current"] = None
        t["result"] = res
        t["phase"] = "done"

    def _run_concmax(self, plan, t):
        c = self.client
        t["phase"] = "running"
        mask = sum(1 << (2 * k) for k in plan["pairs"])
        total = plan["ramp"] + plan["hold"]
        with self.lock:
            c.reset()
            self._apply_ports()
            # every connection stays open past the end of the test, so the count only goes up
            c.load_profile(self._conn_profile(plan["crange"], plan["srange"], hold_s=total + 30))
            c.clear_stats()
            c.start(mult=plan["rate"], duration=plan["ramp"], nc=True, block=False, client_mask=mask)
        self._set("running", "Opening %s connections per second and keeping them open" % format(int(plan["rate"]), ","))
        t0 = time.time()

        def active():
            el = time.time() - t0
            if el > plan["ramp"]:
                self._set("running", "Holding the connections open")
            return el < total
        try:
            self._sample_loop(t, active, total, self._conn_extra())
        finally:
            t["phase"] = "finishing"
            with self.lock:
                try:
                    k = self._conn_counters(c.get_stats(skip_zero=False))
                except Exception:
                    k = None
                try:
                    c.stop(block=False)
                    c.reset()
                except Exception:
                    pass
        sm = self.samples
        peak = max([x.get("est", 0) for x in sm] or [0])
        # when did new connections start failing? first second where many attempts did not complete
        fail_at, prev = None, None
        for x in sm:
            if prev is not None and x["t"] <= plan["ramp"] + 2:
                d_att, d_conn = x["att"] - prev["att"], x["conn"] - prev["conn"]
                if d_att > 50 and d_conn < 0.95 * d_att:
                    fail_at = {"t": x["t"], "est": prev.get("est", 0)}
                    break
            prev = x
        k = k or {"att": 0, "conn": 0, "drops": 0, "rexmit": 0, "errs": {}}
        res = {"peak_open": peak, "target": plan["target"], "attempted": k["att"], "completed": k["conn"],
               "drops": k["drops"], "timeouts": k["rexmit"], "errors": k["errs"], "fail_at": fail_at,
               "tester_limited": self._tester_limited(k["errs"])}
        if res["tester_limited"]:
            res["limited_by"] = "tester"
        elif peak >= 0.99 * plan["target"] and not fail_at:
            res["limited_by"] = "target"                  # held them all: the device may handle more
        else:
            res["limited_by"] = "device"
        t["result"] = res
        t["phase"] = "done"

    # ------------------------------------------------------------------ long tests (soak) and alerts
    def _plan_soak(self, prm):
        traffic = prm.get("traffic", "packets")
        if traffic not in ("packets", "connections"):
            raise ValueError("Pick packets or connections")
        try:
            hours = float(prm.get("hours", 8))
        except Exception:
            raise ValueError("Duration must be a number of hours")
        if not 0.05 <= hours <= MAX_SOAK_HOURS:
            raise ValueError("A long test can last from 3 minutes to %d hours (7 days)" % MAX_SOAK_HOURS)
        secs = int(hours * 3600)

        def opt(key, lo, hi, label):
            v = prm.get(key)
            if v in (None, ""):
                return None
            try:
                v = float(v)
            except Exception:
                raise ValueError("%s must be a number" % label)
            if not lo <= v <= hi:
                raise ValueError("%s must be between %g and %g" % (label, lo, hi))
            return v
        limits = {"loss_pct": opt("loss_pct", 0, 100, "Allowed loss") or 0.0,
                  "lat_us": opt("lat_us", 1, 10_000_000, "Delay limit"),
                  "conn_ok_pct": opt("conn_ok_pct", 50, 100, "Connection success") or 99.9}
        inner_prm = dict(prm)
        if traffic == "packets":
            inner_prm.update(duration=60, latency=True)
            inner = self._plan_stl(inner_prm)
            mode = "stl"
        else:
            inner_prm.update(duration=60)
            inner = self._plan_astf(inner_prm)
            mode = inner.get("mode") or "astf"
        inner["duration"] = secs
        summary = dict(inner["summary"], traffic=traffic, hours=hours, duration=secs, limits=limits)
        return {"traffic": traffic, "mode": mode, "inner": inner, "pairs": inner["pairs"], "limits": limits,
                "duration": secs, "summary": summary}

    def _run_soak(self, plan, t):
        c = self.client
        inner = plan["inner"]
        used = sorted(p for k in plan["pairs"] for p in (2 * k, 2 * k + 1))
        name = t.get("title", "Long test") + (" on %s" % t["device"] if t.get("device") else "")
        throttle = Throttle(self.alerter, t.get("id"), name)

        def on_event(ev):
            t["soak"]["events"] = w.events[-50:]
            t["soak"]["summary"] = w.summary()
            if ev["kind"] != "ok" or throttle.sent_problem:
                self._set("running", ev["text"] if ev["kind"] not in ("ok", "link_up") else "Running")
            throttle.add(ev)
        w = SoakWatcher(plan["traffic"], plan["limits"], on_event)
        self._soak = w
        t["soak"] = {"events": [], "summary": w.summary(), "limits": plan["limits"]}
        last_link = [0.0]

        if plan["traffic"] == "packets":
            txs = list(inner["streams"].keys())
            rxs = [inner["streams"][x][0] for x in txs]

            def hook(st, out):
                lats = [out[k] for k in out if k.startswith("lat")]
                w.on_second({"t": time.time(), "sent": sum(st[x]["opackets"] for x in txs),
                             "recv": sum(st[x]["ipackets"] for x in rxs),
                             "ldrop": sum(v for k, v in out.items() if k.startswith("ldrop")),
                             "tx_bps": sum(st[x]["tx_bps"] for x in txs), "rx_bps": sum(st[x]["rx_bps"] for x in rxs),
                             "tx_pps": sum(st[x].get("tx_pps", 0) for x in txs),
                             "rx_pps": sum(st[x].get("rx_pps", 0) for x in rxs),
                             "lat": max(lats) if lats else None,
                             "lat_max": max([v for k, v in out.items() if k.startswith("lmax")] or [0]) or None})
                tick()
        else:
            def hook(st, out):
                k = self._conn_counters(st)
                w.on_second({"t": time.time(), "att": k["att"], "conn": k["conn"], "drops": k["drops"],
                             "cps": out.get("cps", 0), "flows": out.get("flows", 0),
                             "tx_bps": sum(st[p]["tx_bps"] for p in used if p in st),
                             "rx_bps": sum(st[p]["rx_bps"] for p in used if p in st),
                             "tx_pps": sum(st[p].get("tx_pps", 0) for p in used if p in st),
                             "rx_pps": sum(st[p].get("rx_pps", 0) for p in used if p in st)})
                tick()

        def tick():
            now = time.time()
            if now - last_link[0] >= 5:                       # link check every 5 seconds
                last_link[0] = now
                with self.lock:
                    for p in used:
                        try:
                            w.on_link(p, c.get_port_attr(p).get("link") == "UP", now)
                        except Exception:
                            pass
            t["soak"]["summary"] = w.summary()
            t["soak"]["minutes_n"] = len(w.minutes)
            throttle.flush()

        inner["hook"] = hook
        try:
            self._runner("stl" if plan["traffic"] == "packets" else "astf")(inner, t)
        finally:
            w.finish()
            t["soak"]["summary"] = w.summary()
            t["soak"]["events"] = w.events[-50:]
            throttle.flush(force=True)
        if isinstance(t.get("result"), dict):
            t["result"]["soak"] = w.summary()

    def soak_series(self):
        w = self._soak
        if w is None:
            return {"minutes": [], "events": []}
        return {"minutes": w.minutes, "events": w.events}

    def _end_alert(self, t):
        a = self.alerter
        try:
            if not a.active() or t.get("queue"):        # queued tests: one message when the queue is done
                return
            ran = time.time() - t["started"]
            worse = (t.get("regression") or {}).get("worse") or []
            want_end = a.cfg["on_end"] and (t["kind"] == "soak" or ran >= a.cfg["end_min_minutes"] * 60)
            missed = t.get("targets_missed") or []
            want_worse = (worse or missed) and a.cfg.get("on_worse", True)
            sch = t.get("schedule")
            if sch:                                      # scheduled tests: the schedule decides
                st0 = (t.get("summary") or {}).get("status") or ("error" if t.get("error") else "info")
                if sch.get("alert") == "never":
                    return
                want_end = sch.get("alert") == "always" or st0 in ("fail", "error")
                want_worse = bool(worse or missed)
            if not (want_end or want_worse):
                return
            sm = t.get("summary") or {"status": "error" if t.get("error") else "info", "headline": t.get("error") or ""}
            word = {"pass": "Passed", "fail": "Failed", "error": "Could not finish", "warn": "Finished with remarks",
                    "stopped": "Stopped", "info": "Finished"}.get(sm["status"], "Finished")
            lines = (["Scheduled: %s" % t["schedule"]["name"]] if t.get("schedule") else []) + [t.get("title", ""), "Device: %s%s" % (t.get("device") or "(no name)", (", version %s" % t["version"]) if t.get("version") else ""),
                     "Ran for %s" % self._dur(ran), "", sm.get("headline", "")]
            if t.get("error"):
                lines.append("Error: %s" % t["error"])
            if worse:
                rg = t["regression"]
                lines += ["", "Worse than the previous test of this device (%s%s):" % (
                    time.strftime("%d %b %H:%M", time.localtime(rg["started"])),
                    ", version %s → %s" % (rg["version"] or "?", t.get("version") or "?") if (rg["version"] or t.get("version")) and rg["version"] != t.get("version") else "")]
                lines += ["  " + change_text(c) for c in worse]
                word = "Worse than last time" if sm["status"] in ("pass", "info", "warn") else word
            if missed:
                lines += ["", "Missed %d target%s of this device:" % (len(missed), "" if len(missed) == 1 else "s")]
                lines += ["  " + check_text(c) for c in missed]
                word = "Missed targets" if sm["status"] in ("pass", "info", "warn") and not worse else word
            a.send("%s: %s" % (word, t.get("title", "test")), "\n".join(lines),
                   "warn" if (worse or missed) and sm["status"] in ("pass", "info") else sm["status"], t.get("id"))
        except Exception:
            traceback.print_exc()

    @staticmethod
    def _dur(s):
        s = int(s)
        return "%d h %02d min" % (s // 3600, (s % 3600) // 60) if s >= 3600 else "%d min %02d s" % (s // 60, s % 60)

    def alert_settings(self):
        return self.alerter.public()

    def save_alert_settings(self, cfg):
        return self.alerter.update(cfg)

    def test_alert(self):
        errs = self.alerter.send("Test message", "This is a test from the TRex Traffic Tester. If you can read it, "
                                 "alerts work.", "ok", None, wait=True)
        if errs:
            raise ValueError("; ".join(errs))

    # ------------------------------------------------------------------ burst / buffer test (RFC 2544 back-to-back)
    BURST_GAP = 1.5                                   # seconds between bursts: the device empties its buffers

    def _plan_burst(self, prm):
        pairs = self._pairs_param(prm)
        direction, dirs = self._directions(prm.get("direction", "ab"), pairs)
        try:
            sizes = sorted(set(int(x) for x in prm.get("sizes", [64])))
        except Exception:
            raise ValueError("Packet sizes must be whole numbers")
        if not 1 <= len(sizes) <= 8:
            raise ValueError("Pick between 1 and 8 packet sizes")
        bad = [x for x in sizes if not MIN_FRAME <= x <= MAX_FRAME]
        if bad:
            raise ValueError("Packet sizes must be between %d and %d bytes (got %s)" % (MIN_FRAME, MAX_FRAME, bad[0]))
        try:
            repeats = int(prm.get("repeats", 3))
            max_ms = float(prm.get("max_ms", 1000))
            prec = float(prm.get("precision", 2))
            flows = int(prm.get("flows", 1))
        except Exception:
            raise ValueError("The burst settings must be numbers")
        if not 1 <= repeats <= 50:
            raise ValueError("Repeats must be between 1 and 50")
        if not 1 <= max_ms <= 10000:
            raise ValueError("The longest burst must be between 1 and 10,000 ms")
        if not 0.5 <= prec <= 20:
            raise ValueError("Accuracy must be between 0.5 and 20 %")
        if not 1 <= flows <= 60000:
            raise ValueError("Number of flows must be between 1 and 60000")
        opts = self._pkt_opts(prm, dirs)
        self._check_sizes(sizes, dirs, opts)
        # doubling from 0.1 ms up to max_ms, then halving the gap down to the accuracy, each step `repeats` times
        steps = math.ceil(math.log2(max(2, max_ms / 0.1))) + math.ceil(math.log2(100.0 / prec)) + 1
        per_step = repeats * (self.BURST_GAP + 0.6) + max_ms / 1000.0 / 2
        estimate = int(len(sizes) * (steps * per_step + 4 + max_ms / 1000.0 * 4))
        return {"dirs": dirs, "pairs": pairs, "sizes": sizes, "repeats": repeats, "max_ms": max_ms, "precision": prec,
                "flows": flows, "duration": estimate, "pkt": opts,
                "summary": dict({"direction": direction, "pairs": pairs, "sizes": sizes, "repeats": repeats, "max_ms": max_ms,
                                 "precision": prec, "flows": flows, "estimate": estimate}, **self._pkt_summary(opts, dirs))}

    def _burst_once(self, plan, size, n_by_tx, pps_by_tx):
        """Send one burst of n packets at line rate from every sending port. -> ({tx: (sent, received)}, seconds)"""
        c = self.client
        with self.lock:
            c.reset(ports=self._all_ports())
            self._apply_ports()
            for tx, rx in plan["dirs"]:
                c.add_streams([STLStream(packet=self._data_pkt(tx, rx, size, plan.get("pkt") or {}, plan["flows"]),
                                         mode=STLTXSingleBurst(total_pkts=int(n_by_tx[tx]), pps=pps_by_tx[tx]),
                                         name="burst%d" % tx)], ports=[tx])
            c.clear_stats()
            txs = [tx for tx, _ in plan["dirs"]]
            rxs = [rx for _, rx in plan["dirs"]]
            xs0 = health.snapshot(c, rxs)
            c.start(ports=txs, force=True)
        t0 = time.time()
        longest = max(n_by_tx[tx] / pps_by_tx[tx] for tx in txs)
        while True:
            time.sleep(min(0.05, max(0.005, longest / 4)))
            with self.lock:
                if not c.is_traffic_active(ports=txs):
                    break
            if time.time() - t0 > longest * 3 + 30:
                with self.lock:
                    c.stop(ports=txs)
                raise RuntimeError("A burst did not finish in time")
        took = time.time() - t0
        time.sleep(0.5)                                  # packets still in the device
        with self.lock:
            st = c.get_stats()
            xs1 = health.snapshot(c, rxs)
        self._burst_drops = sum(health._delta(xs0, xs1, p, health.XS_DROP) for p in rxs)   # tester's own drops
        return {tx: (st[tx]["opackets"], st[rx]["ipackets"]) for tx, rx in plan["dirs"]}, took

    def _run_burst(self, plan, t):
        t["phase"] = "running"
        rows = []
        t["burst"] = {"rows": rows, "current": None}
        t0 = time.time()
        step_no = [0]

        def trial(row, size, n, pps, repeats):
            """n packets per sending port, `repeats` times; passes only if none is lost in any of them."""
            for r in range(repeats):
                if self._stop_req.is_set():
                    raise _Stopped()
                step_no[0] += 1
                t["burst"]["current"] = {"size": size, "frames": n, "ms": round(n / min(pps.values()) * 1000, 3),
                                         "repeat": r + 1, "repeats": repeats, "step": step_no[0]}
                self._set("running", "%d B: burst of %s packets (%d of %d)" % (size, format(n, ","), r + 1, repeats))
                time.sleep(self.BURST_GAP)
                res, _ = self._burst_once(plan, size, {tx: n for tx in pps}, pps)
                t["elapsed"] = round(time.time() - t0)
                sent = sum(a for a, _ in res.values())
                lost = sum(max(0, a - b) for a, b in res.values())
                ok = lost == 0 and sent >= n * len(pps)
                tdrop = getattr(self, "_burst_drops", 0)
                row["trials"].append({"frames": n, "sent": sent, "lost": lost, "passed": ok, "tester_drops": tdrop})
                if not ok:
                    if tdrop and tdrop >= 0.5 * lost:
                        row["tester_limited"] = True
                    return False
            return True

        try:
            for size in plan["sizes"]:
                pps = {tx: self._line_gbps(tx) * 1e9 / (8.0 * (size + 20)) for tx, _ in plan["dirs"]}
                line_pps = min(pps.values())
                cap = max(10, int(line_pps * plan["max_ms"] / 1000.0))
                row = {"size": size, "line_pps": line_pps, "cap": cap, "status": "running", "trials": []}
                rows.append(row)
                good, bad = 0, None
                n = min(cap, max(100, int(line_pps * 1e-4)))           # start at 0.1 ms of line rate
                while True:                                            # 1. double until a burst fails
                    if trial(row, size, n, pps, plan["repeats"]):
                        good = n
                        if n >= cap:
                            break
                        n = min(cap, n * 2)
                    else:
                        bad = n
                        break
                if bad is not None:                                    # 2. narrow in between good and bad
                    lo, hi = good, bad
                    while hi - lo > 1 and (hi - lo) / float(hi) * 100 > plan["precision"]:
                        mid = (lo + hi) // 2
                        if trial(row, size, mid, pps, plan["repeats"]):
                            lo = mid
                        else:
                            hi = mid
                    good, bad = lo, hi
                row.update(max_frames=good, first_fail=bad, cap_reached=bad is None,
                           max_ms=round(good / line_pps * 1000, 4) if good else 0)
                # 3. how fast does the device empty its buffer? One long burst, many times the longest good one.
                if bad is not None and good > 0:
                    if self._stop_req.is_set():
                        raise _Stopped()
                    f = int(min(max(good * 8, line_pps * 0.3), line_pps * 3))
                    t["burst"]["current"] = {"size": size, "frames": f, "ms": round(f / line_pps * 1000, 1),
                                             "repeat": 1, "repeats": 1, "step": step_no[0] + 1, "drain": True}
                    self._set("running", "%d B: measuring how fast the device forwards" % size)
                    time.sleep(self.BURST_GAP)
                    res, took = self._burst_once(plan, size, {tx: f for tx in pps}, pps)
                    recv = sum(b for _, b in res.values()) / float(len(res))
                    sent = sum(a for a, _ in res.values()) / float(len(res))
                    drain = max(0.0, min(1.0, (recv - good) / float(max(1, sent - good))))
                    tx_pct = min(100.0, 100.0 * (f / max(took - 0.02, 1e-6)) / line_pps) if took > 0.25 else None
                    buf = good * (1.0 - drain) * size
                    row.update(drain_pct=round(100 * drain, 2), buffer_bytes=int(buf), tx_pct=tx_pct,
                               forward_gbps=round(drain * line_pps * 8 * (size + 20) / 1e9, 3))
                row["nothing_sent"] = all(x["sent"] == 0 for x in row["trials"])
                row["status"] = "pass" if row["cap_reached"] else ("measured" if good else "loss")
        except _Stopped:
            t["stopped_by_user"] = True
            if rows and rows[-1]["status"] == "running":
                rows[-1]["status"] = "stopped"
        t["burst"]["current"] = None
        t["result"] = {"rows": rows}
        t["phase"] = "done"

    # ------------------------------------------------------------------ MAC address table (RFC 2889)
    # One pair is enough: addresses are learned on port lp, then lp sends one frame to each of them. The switch
    # drops a frame whose destination it learned on the port the frame came in on, and floods the others, so
    # what arrives at port rp is exactly the addresses the switch did not learn.
    def _plan_mac(self, prm):
        pairs = self._pairs_param(prm)
        if len(pairs) != 1:
            raise ValueError("The MAC table test uses one port pair: pick just one")
        k = pairs[0]
        d = prm.get("direction", "ab")
        if d not in ("ab", "ba"):
            raise ValueError("Pick the port that the addresses are learned on (port 0 or port 1 of the pair)")
        lp, rp = (2 * k, 2 * k + 1) if d == "ab" else (2 * k + 1, 2 * k)
        for p in (lp, rp):
            if self.port_cfg[p]["mode"] != "L2":
                raise ValueError("The MAC table test is for switches: set port %d to Switch / bridge (L2) under "
                                 "Change port settings" % p)
        what = prm.get("what", "capacity")
        if what not in ("capacity", "rate"):
            raise ValueError("Choose the table size or the learning rate")
        try:
            aging = int(prm.get("aging", 300))
            prec = float(prm.get("precision", 1 if what == "capacity" else 5))
            max_addrs = int(prm.get("max_addrs", 131072))
            learn_pps = int(prm.get("learn_pps", 10000))
            addrs = int(prm.get("addrs", 8192))
            min_rate = int(prm.get("min_rate", 1000))
            max_rate = int(prm.get("max_rate", 1000000))
        except Exception:
            raise ValueError("The MAC table settings must be whole numbers")
        if not 5 <= aging <= 3600:
            raise ValueError("The switch's aging time must be between 5 and 3600 seconds")
        if not 0.1 <= prec <= 20:
            raise ValueError("Accuracy must be between 0.1 and 20 %")
        opts = {"ipv6": False, "dscp": 0}
        size = max(64, 14 + 4 * len(self._tags(lp)) + 20 + 8 + 16 + 4)   # headers, TRex's 16-byte counting mark, FCS
        line_pps = int(self._line_gbps(lp) * 1e9 / (8.0 * (size + 20)))
        per = lambda n, pps: n / float(pps) + n / float(MAC_PROBE_PPS) + 4      # one step: learn, check
        wait = aging + 10                                                        # forgetting between steps
        if what == "capacity":
            if not 2 * MAC_FIRST <= max_addrs <= MAC_MAX:
                raise ValueError("Most addresses to try must be between %s and %s" % (format(2 * MAC_FIRST, ","), format(MAC_MAX, ",")))
            if not 100 <= learn_pps <= line_pps:
                raise ValueError("The learning speed must be between 100 and %s addresses per second (line rate)" % format(line_pps, ","))
            if max_addrs / float(learn_pps) > 0.8 * aging:
                raise ValueError("Sending %s addresses at %s per second takes %d s, too close to the aging time (%d s): the switch "
                                 "would forget the first addresses before the last ones arrive. Send faster, try fewer addresses "
                                 "or check the aging time." % (format(max_addrs, ","), format(learn_pps, ","),
                                                               max_addrs / learn_pps, aging))
            sizes, n = [], MAC_FIRST
            while True:
                sizes.append(n)
                if n >= max_addrs:
                    break
                n = min(max_addrs, n * 2)
            narrow = int(math.ceil(math.log2(100.0 / prec)))
            estimate = int(per(MAC_FIRST, MAC_PROBE_PPS) + sum(per(x, learn_pps) for x in sizes)
                           + narrow * per(max_addrs, learn_pps) + (narrow // 2 + 2) * wait)
            summ = {"what": what, "max_addrs": max_addrs, "learn_pps": learn_pps}
        else:
            if not 16 <= addrs <= MAC_MAX:
                raise ValueError("The number of addresses must be between 16 and %s" % format(MAC_MAX, ","))
            if not 100 <= min_rate < max_rate:
                raise ValueError("The slowest learning rate must be at least 100 per second and below the fastest")
            if max_rate > line_pps:
                raise ValueError("The fastest learning rate can be at most %s per second (line rate with %d B frames)" % (format(line_pps, ","), size))
            if addrs / float(min_rate) > 0.8 * aging:
                raise ValueError("Sending %s addresses at %s per second takes %d s, too close to the aging time (%d s). "
                                 "Use fewer addresses or a higher slowest rate." % (format(addrs, ","), format(min_rate, ","),
                                                                                     addrs / min_rate, aging))
            steps = int(math.ceil(math.log2(max_rate / float(min_rate)))) + 1 + int(math.ceil(math.log2(100.0 / prec)))
            estimate = int(steps * (per(addrs, min_rate * 4) + wait) + wait)
            summ = {"what": what, "addrs": addrs, "min_rate": min_rate, "max_rate": max_rate}
        summ.update(pairs=pairs, learn_port=lp, flood_port=rp, aging=aging, precision=prec, frame_size=size, estimate=estimate)
        summ.update(self._pkt_summary(opts, [(lp, rp)]))
        return {"pairs": pairs, "dirs": [(lp, rp)], "lp": lp, "rp": rp, "what": what, "aging": aging, "precision": prec,
                "max_addrs": max_addrs, "learn_pps": learn_pps, "addrs": addrs, "min_rate": min_rate, "max_rate": max_rate,
                "size": size, "pkt": opts, "duration": estimate, "summary": summ}

    def _mac_of(self, p):
        m = self.port_info[p].get("src_mac")
        if not m:
            with self.lock:
                m = self.client.get_port_attr(p).get("src_mac")
        return m

    @staticmethod
    def _mac_base(tag):
        """Our test addresses: 02:<tag>:<32-bit number>, locally administered unicast."""
        return "02:%02x:00:00:00:00" % tag

    def _mac_send(self, port, stream, expect_s):
        """Send one burst from port on a single core (so every address goes out exactly once) and wait for it."""
        c = self.client
        with self.lock:
            c.remove_all_streams(ports=[port])
            c.add_streams([stream], ports=[port])
            c.clear_stats()
            c.start(ports=[port], force=True, core_mask=getattr(STLClient, "CORE_MASK_SINGLE", 3))
        t0 = time.time()
        while True:
            time.sleep(0.05 if expect_s < 2 else 0.25)
            with self.lock:
                active = c.is_traffic_active(ports=[port])
            if not active:
                break
            if self._stop_req.is_set() or time.time() - t0 > expect_s * 2 + 30:
                with self.lock:
                    c.stop(ports=[port])
                if self._stop_req.is_set():
                    raise _Stopped()
                raise RuntimeError("Sending the frames did not finish in time")
        time.sleep(0.5)                                  # frames still in the switch

    def _mac_learn(self, plan, tag, n, pps):
        """Port lp sends n frames from n new source addresses to rp's MAC, at pps. -> frames sent"""
        c, lp, rp, opts, size = self.client, plan["lp"], plan["rp"], plan["pkt"], plan["size"]
        lmac, rmac = self._mac_of(lp), self._mac_of(rp)
        with self.lock:
            c.reset(ports=[lp, rp])
            self._apply_ports()
            c.set_port_attr(ports=[rp], promiscuous=True)            # flooded frames are not addressed to rp
        # rp introduces itself first, so the learning frames to its MAC are forwarded, not flooded
        self._mac_send(rp, STLStream(packet=STLPktBuilder(pkt=self._pkt(rp, lp, size, opts, macs=(rmac, lmac))),
                                     mode=STLTXSingleBurst(total_pkts=5, pps=100)), 0.1)
        vm = STLScVmRaw([STLVmFlowVar(name="m", min_value=0, max_value=n - 1, size=4, op="inc", split_to_cores=False),
                         STLVmWrFlowVar(fv_name="m", pkt_offset=8)])               # last 4 bytes of the source MAC
        self._mac_send(lp, STLStream(packet=STLPktBuilder(pkt=self._pkt(lp, rp, size, opts, macs=(self._mac_base(tag), rmac)), vm=vm),
                                     mode=STLTXSingleBurst(total_pkts=n, pps=pps), name="learn"), n / float(pps))
        with self.lock:
            return c.get_stats()[lp]["opackets"]

    def _mac_probe(self, plan, tag, n):
        """Port lp sends one frame to each of the n addresses. Frames to addresses the switch learned on lp are
        dropped; the others are flooded and counted at rp (only our frames: they carry a TRex counting mark).
        -> (sent, flooded)"""
        c, lp, rp, opts, size = self.client, plan["lp"], plan["rp"], plan["pkt"], plan["size"]
        vm = STLScVmRaw([STLVmFlowVar(name="m", min_value=0, max_value=n - 1, size=4, op="inc", split_to_cores=False),
                         STLVmWrFlowVar(fv_name="m", pkt_offset=2)])               # last 4 bytes of the destination MAC
        with self.lock:
            c.set_port_attr(ports=[rp], promiscuous=True)
        self._mac_send(lp, STLStream(packet=STLPktBuilder(pkt=self._pkt(lp, rp, size, opts, macs=(self._mac_of(lp), self._mac_base(tag))), vm=vm),
                                     mode=STLTXSingleBurst(total_pkts=n, pps=MAC_PROBE_PPS), name="probe",
                                     flow_stats=STLFlowLatencyStats(pg_id=MAC_PG)), n / float(MAC_PROBE_PPS))
        with self.lock:
            fs = c.get_pgid_stats([MAC_PG]).get("flow_stats", {}).get(MAC_PG, {})
        return int(fs.get("tx_pkts", {}).get("total", 0) or 0), int(fs.get("rx_pkts", {}).get("total", 0) or 0)

    def _mac_pause(self, secs):
        end = time.time() + secs
        while time.time() < end:
            if self._stop_req.is_set():
                raise _Stopped()
            time.sleep(min(1.0, max(0.0, end - time.time())))

    def _run_mac(self, plan, t):
        t["phase"] = "running"
        trials = []
        mac = t["mac"] = {"what": plan["what"], "trials": trials, "current": None, "control": None}
        tag = random.randint(1, 254)                # new addresses every run: none left over from an earlier one
        aging, t0 = plan["aging"], time.time()
        known = {"n": 0, "exact": False}            # our addresses the switch may still know; exact: precisely 0..n-1

        def forget(n):
            """Wait until the switch has forgotten our n addresses: its aging time, then check until every frame floods."""
            waited = 0
            mac["current"] = {"stage": "waiting", "until": time.time() + aging, "step": len(trials) + 1}
            self._set("running", "Waiting %d s for the switch to forget the test addresses (its aging time)" % aging)
            self._mac_pause(aging)
            waited += aging
            while True:
                sent, fl = self._mac_probe(plan, tag, n)
                left = max(0, sent - fl)
                if sent and left <= sent // 10000:
                    break
                if waited > 2 * aging + 60:
                    raise RuntimeError("After %d s the switch still knew %s of the %s addresses from the previous step. Is its "
                                       "MAC aging time really %d s? Enter the switch's aging time, or clear its MAC table before "
                                       "the test." % (waited, format(left, ","), format(sent, ","), aging))
                gap = min(10, max(2, aging // 5))
                mac["current"] = {"stage": "waiting", "until": time.time() + gap, "left": left, "step": len(trials) + 1}
                self._set("running", "The switch still knows %s of the addresses: waiting" % format(left, ","))
                self._mac_pause(gap)
                waited += gap
            known.update(n=0, exact=False)
            return waited

        def trial(n, pps):
            if self._stop_req.is_set():
                raise _Stopped()
            waited = 0
            if known["n"] and not (plan["what"] == "capacity" and known["exact"] and n >= known["n"]):
                waited = forget(known["n"])
            mac["current"] = {"stage": "learning", "n": n, "rate": pps, "step": len(trials) + 1}
            self._set("running", "Teaching the switch %s addresses at %s per second" % (format(n, ","), format(int(pps), ",")))
            learn_sent = self._mac_learn(plan, tag, n, pps)
            known.update(n=max(n, known["n"]), exact=False)
            mac["current"] = {"stage": "checking", "n": n, "rate": pps, "step": len(trials) + 1}
            self._set("running", "Checking which of the %s addresses the switch learned" % format(n, ","))
            self._mac_pause(1)
            sent, fl = self._mac_probe(plan, tag, n)
            ok = sent >= n and learn_sent >= n and fl == 0
            if ok:
                known.update(n=n, exact=True)
            trials.append({"n": n, "rate": int(pps), "learn_sent": learn_sent, "probe_sent": sent, "flooded": fl,
                           "learned": max(0, sent - fl), "passed": ok, "waited": waited})
            t["elapsed"] = round(time.time() - t0)
            return ok

        def search(first, cap, grow, ok_fn):
            """Double from first until a step fails or cap passes, then halve the gap down to the accuracy."""
            good, bad, x = 0, None, first
            while True:
                if ok_fn(x):
                    good = x
                    if x >= cap:
                        break
                    x = min(cap, grow(x))
                else:
                    bad = x
                    break
            if bad is not None and good:             # the first step failing ends it: nothing below what was asked
                lo, hi = good, bad
                while hi - lo > 1 and (hi - lo) * 100.0 / hi > plan["precision"]:
                    mid = (lo + hi) // 2
                    if ok_fn(mid):
                        lo = mid
                    else:
                        hi = mid
                good, bad = lo, hi
            return good, bad

        try:
            # 1. does the switch flood frames to addresses it does not know? The method needs it.
            n0 = MAC_FIRST if plan["what"] == "capacity" else plan["addrs"]
            mac["current"] = {"stage": "control", "n": n0, "step": 0}
            self._set("running", "Checking that the switch floods frames for unknown addresses")
            sent, fl = self._mac_probe(plan, tag, n0)
            mac["control"] = {"sent": sent, "flooded": fl}
            if not sent:
                raise RuntimeError("No frames were sent. Are the links up?")
            if fl < 0.99 * sent:
                rp = plan["rp"]
                if fl == 0:
                    raise RuntimeError("Frames to unknown addresses did not arrive at port %d: the switch does not flood them. "
                                       "This test needs flooding of unknown unicast frames. Check that both ports are in the same "
                                       "VLAN, and that unknown-unicast blocking, storm control and port security are off on them." % rp)
                raise RuntimeError("Only %.1f %% of the frames to unknown addresses arrived at port %d. The switch limits flooding "
                                   "(storm control?) or already knows some of these addresses. Turn storm control off on both "
                                   "ports for the test." % (100.0 * fl / sent, rp))
            if plan["what"] == "capacity":
                lpps = plan["learn_pps"]
                good, bad = search(MAC_FIRST, plan["max_addrs"], lambda x: x * 2, lambda n: trial(n, lpps))
                res = {"what": "capacity", "capacity": good, "first_fail": bad, "cap_reached": bad is None,
                       "most_learned": max([x["learned"] for x in trials] or [0])}
            else:
                n = plan["addrs"]
                good, bad = search(plan["min_rate"], plan["max_rate"], lambda r: r * 2, lambda r: trial(n, r))
                res = {"what": "rate", "addrs": n, "rate": good, "first_fail": bad, "cap_reached": bad is None,
                       "learned_at_fail": next((x["learned"] for x in reversed(trials) if x["rate"] == bad), None)}
            # 3. leave the switch with an empty table, so that the next test (a queue, a schedule) starts clean
            if known["n"]:
                res["cleanup_s"] = forget(known["n"])
        except _Stopped:
            t["stopped_by_user"] = True
            res = {"what": plan["what"], "stopped": True}
        finally:
            try:
                with self.lock:
                    self.client.set_port_attr(ports=[plan["rp"]], promiscuous=False)
            except Exception:
                pass
        mac["current"] = None
        res.update(trials=trials, control=mac["control"])
        t["result"] = res
        t["phase"] = "done"

    def repeat_request(self, rid):
        """kind, params, device and version of a saved result, to run the same test again."""
        rec = self.results.get(rid)
        if not rec.get("request"):
            raise ValueError("This result was saved by an older version and cannot be repeated. Run the test once from the page.")
        return rec["kind"], rec["request"], rec.get("device") or "", rec.get("version") or ""

    # ------------------------------------------------------------------ VLAN separation (switches)
    def _plan_vlan(self, prm):
        pairs = self._pairs_param(prm)
        if len(pairs) != 1:
            raise ValueError("The VLAN separation test uses one port pair: pick just one")
        k = pairs[0]
        direction = prm.get("direction", "both")
        if direction not in ("ab", "ba", "both"):
            raise ValueError("Pick a direction")
        a, b = 2 * k, 2 * k + 1
        dirs = {"ab": [(a, b)], "ba": [(b, a)], "both": [(a, b), (b, a)]}[direction]
        for p in (a, b):
            if self.port_cfg[p]["mode"] != "L2":
                raise ValueError("The VLAN separation test is for switches: set port %d to Switch / bridge (L2) under Change port settings" % p)
        allowed = vlantest.parse_vlans(prm.get("allowed", ""), "VLANs that should get through")
        blocked = vlantest.parse_vlans(prm.get("blocked", ""), "VLANs that must not get through")
        both = sorted(set(allowed) & set(blocked))
        if both:
            raise ValueError("VLAN %s is listed both as getting through and as blocked" % ", ".join(str(v) for v in both))
        if not allowed and not blocked:
            raise ValueError("List the VLANs that should get through, the ones that must not, or both")
        if len(allowed) + len(blocked) > vlantest.MAX_VLANS:
            raise ValueError("At most %d VLANs in one test" % vlantest.MAX_VLANS)
        untagged = prm.get("untagged", "skip")
        if untagged not in ("skip", "pass", "block"):
            raise ValueError("Untagged frames: choose don't check, should get through, or must not")
        hop = None
        if prm.get("hop"):
            try:
                native = int(prm.get("native", 1))
                target = int(prm.get("hop_into") or (blocked or allowed)[0])
            except (TypeError, ValueError):
                raise ValueError("The native VLAN and the VLAN to hop into must be numbers")
            if not (1 <= native <= 4094 and 1 <= target <= 4094) or native == target:
                raise ValueError("The native VLAN and the VLAN to hop into must be two different VLANs (1 to 4094)")
            hop = (native, target)
        items = vlantest.items_of(allowed, blocked, untagged)
        nframes = len(dirs) * (2 * len(items) + (1 if hop else 0))
        pps = max(5, min(50, VLAN_TOTAL_PPS // nframes))
        secs = VLAN_COPIES / float(pps)
        estimate = int(DIAG_LISTEN + secs + 2 + 8)
        summary = {"pairs": pairs, "direction": direction, "allowed": allowed, "blocked": blocked, "untagged": untagged,
                   "hop": bool(hop), "native": hop[0] if hop else None, "hop_into": hop[1] if hop else None,
                   "copies": VLAN_COPIES, "frame_size": vlantest.FRAME, "estimate": estimate}
        return {"pairs": pairs, "dirs": dirs, "items": items, "hop": hop, "pps": pps, "secs": secs, "duration": estimate, "summary": summary}

    @staticmethod
    def _vlan_streams(plan, fr):
        """One slow burst per frame, grouped by sending port. Raw bytes count as "default MACs" to TRex, which would put the
        port's own addresses in: the flags keep the frame's MACs (broadcast, or the other port's address)."""
        by_tx = {}
        for i, f in enumerate(fr):
            by_tx.setdefault(f["tx"], []).append(STLStream(packet=STLPktBuilder(pkt_buffer=f["bytes"]), name="vlan%d" % i,
                                                           mode=STLTXSingleBurst(total_pkts=VLAN_COPIES, pps=plan["pps"]),
                                                           mac_src_override_by_pkt=True, mac_dst_override_mode=VLAN_DST_MAC_PKT))
        return by_tx

    def _vlan_capture(self, plan, fr):
        """Send every frame VLAN_COPIES times, slowly, in service mode, and capture what both ports receive."""
        c = self.client
        used = sorted({p for d in plan["dirs"] for p in d})
        pkts = []
        try:
            with self.lock:
                c.reset(ports=used)
                self._apply_ports()
                c.set_service_mode(ports=used, enabled=True)
                by_tx = self._vlan_streams(plan, fr)
                for tx, ss in by_tx.items():
                    c.add_streams(ss, ports=[tx])
                limit = len(fr) * VLAN_COPIES * 3 + 2000
                cap = c.start_capture(rx_ports=used, limit=limit)
                started = time.time()
            ok = self._diag_wait(DIAG_LISTEN)
            if ok:
                with self.lock:
                    c.start(ports=list(by_tx), force=True)
                ok = self._diag_wait(plan["secs"] + DIAG_TAIL)
            with self.lock:
                try:
                    c.stop(ports=list(by_tx))
                except Exception:
                    pass
                c.stop_capture(cap["id"], output=pkts)
        finally:
            with self.lock:
                try:
                    c.set_service_mode(ports=used, enabled=False)
                    c.remove_all_streams(ports=used)
                except Exception:
                    traceback.print_exc()
        if not ok:
            raise _Stopped()
        return pkts, started

    def _run_vlan(self, plan, t):
        t["phase"] = "running"
        t["vlan"] = {"stage": "sending"}
        self._set("running", "Sending frames in every VLAN and capturing where they arrive")
        macs = {p: self._mac_of(p) for d in plan["dirs"] for p in d}
        fr = vlantest.frames(plan["items"], plan["dirs"], macs, plan["hop"])
        try:
            pkts, started = self._vlan_capture(plan, fr)
        except _Stopped:
            t["stopped_by_user"] = True
            t["result"] = {"stopped": True}
            t["phase"] = "done"
            return
        mine = {self.port_cfg[p].get(k) for p in range(self.nports) for k in ("ip", "ipv6") if self.port_cfg[p].get(k)}
        r = vlantest.analyze(plan["items"], plan["dirs"], VLAN_COPIES, pkts, plan["hop"], mine)
        r["capture"] = {"file": self.results.save_capture(t["id"], pkts, started), "count": len(pkts),
                        "rows": diagcap.rows(pkts, mine, 200)}
        t["result"] = r
        t["vlan"] = {"stage": "done"}
        t["phase"] = "done"

