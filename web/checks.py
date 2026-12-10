"""
Setup check and packet capture for the TRex web UI.

The setup check answers "is everything cabled and configured so a test can work?" before a real test:
links, ARP to the gateway, ping, and a few marked test packets per direction (IPv4, and IPv6 when the ports
have IPv6 addresses), captured on every port so we can tell where they arrived. Problems come back as plain
sentences with the likely fix.

Packet capture listens on chosen ports for a few seconds, optionally while sending a few test packets, and
saves a pcap file that opens in Wireshark.

Both run in TRex service mode (every received packet goes to software), at a few hundred packets per second.
"""
import os
import time
import threading
import traceback

from trex.stl.api import STLStream, STLPktBuilder, STLTXSingleBurst
from scapy.layers.l2 import Ether, Dot1Q
from scapy.layers.inet import IP, UDP, ICMP
from scapy.layers.inet6 import IPv6
from scapy.utils import wrpcap

MARK = b"TREXCHK"                    # payload marker of check packets: MARK + sending port + ip version
CHECK_PKTS = 50                      # test packets per direction and IP version
CHECK_PPS = 100
MAX_CAPTURES = 20                    # pcap files kept in data/captures
CAPTURE_LIMIT = 5000                 # packets per capture


def _describe(b):
    """Short text for a captured packet, like Wireshark's info column."""
    try:
        p = Ether(b)
    except Exception:
        return "%d bytes" % len(b)
    tags = []
    q = p
    while q.haslayer(Dot1Q) and isinstance(q.payload, Dot1Q):
        q = q.payload
        tags.append(str(q.vlan))
    vl = ("VLAN %s · " % "/".join(tags)) if tags else ""
    dst = p.dst.lower()
    if dst.startswith("01:80:c2:00:00:0e") or p.type == 0x88CC:
        return vl + "LLDP (the device announces itself)"
    if dst.startswith("01:80:c2:00:00:00") or dst.startswith("01:00:0c:cc:cc:cd"):
        return vl + "Spanning tree (STP)"
    if dst.startswith("01:00:0c:cc:cc:cc"):
        return vl + "CDP (Cisco discovery)"
    if MARK in b:
        i = b.index(MARK)
        try:
            return vl + "TRex test packet from port %d, IPv%s" % (b[i + 7], chr(b[i + 8]))
        except Exception:
            return vl + "TRex test packet"
    s = p.summary()
    return vl + s.replace("Ether / ", "").replace("Dot1Q / ", "")[:160]


def _tags_of(b):
    try:
        p = Ether(b)
    except Exception:
        return []
    out, q = [], p
    while isinstance(q.payload, Dot1Q):
        q = q.payload
        out.append(q.vlan)
    return out


class ChecksMixin:
    """Mixed into Engine: needs self.client, self.lock, self.port_cfg, self.port_info, self._pkt, self._tags ..."""

    # ------------------------------------------------------------------ jobs (not saved as test results)
    def _job_start(self, kind, fn, *args):
        with self._start_lock:
            if self.state in ("running", "stopping", "switching"):
                raise ValueError("A test is running. Wait until it ends or stop it first.")
            if self.state in ("offline", "error"):
                raise ValueError("The traffic engine is not ready: %s" % self.message)
            self.job = {"id": time.strftime("%Y%m%d-%H%M%S"), "type": kind, "started": time.time(), "done": False,
                        "error": None, "steps": [], "capture": None, "progress": "Starting..."}
            self._set("running", "Setup check running" if kind == "check" else "Capturing packets")
            threading.Thread(target=self._job_run, args=(fn,) + args, daemon=True).start()
            return self.job["id"]

    def _job_run(self, fn, *args):
        j = self.job
        try:
            self._switch("stl")
            self._set("running", "Setup check running" if j["type"] == "check" else "Capturing packets")
            fn(j, *args)
        except Exception as e:
            traceback.print_exc()
            j["error"] = str(e)
        finally:
            try:
                with self.lock:
                    self.client.set_service_mode(ports=self._all_ports(), enabled=False)
                    self.client.reset(ports=self._all_ports())
                    self._apply_ports()
                    self._refresh_ports()
            except Exception:
                pass
            j["done"], j["finished"] = True, time.time()
            ok = self.client is not None and self.mode is not None
            self._set("ready" if ok else "error", "Ready" if ok else "Traffic engine problem: %s" % j["error"])

    def _step(self, j, status, title, text="", port=None):
        j["steps"].append({"status": status, "title": title, "text": text, "port": port})

    # ------------------------------------------------------------------ capture helpers
    def _cap_dir(self):
        d = os.path.join(self.data_dir, "captures")
        os.makedirs(d, exist_ok=True)
        return d

    def capture_path(self, name):
        if not name or "/" in name or not name.endswith(".pcap") or name.startswith("."):
            return None
        p = os.path.join(self._cap_dir(), name)
        return p if os.path.isfile(p) else None

    def _save_pcap(self, name, pkts):
        d = self._cap_dir()
        out = []
        for pk in pkts:
            try:
                e = Ether(pk["binary"])
                e.time = pk.get("ts", 0)
                out.append(e)
            except Exception:
                pass
        path = os.path.join(d, name)
        wrpcap(path, out)
        old = sorted((f for f in os.listdir(d) if f.endswith(".pcap")), key=lambda f: os.path.getmtime(os.path.join(d, f)))
        for f in old[:-MAX_CAPTURES]:
            try:
                os.remove(os.path.join(d, f))
            except OSError:
                pass
        return name

    def _capture_rows(self, pkts, n=300):
        rows = []
        for pk in pkts[:n]:
            rows.append({"t": round(pk.get("ts", 0), 4), "port": pk.get("port"), "dir": pk.get("origin", "").lower(),
                         "len": len(pk["binary"]), "info": _describe(pk["binary"])})
        return rows

    def _send_marked(self, dirs, versions, count=CHECK_PKTS, pps=CHECK_PPS):
        """Add a small burst of marked packets per direction and IP version (ports must be in service mode)."""
        c = self.client
        by_tx = {}
        for tx, rx in dirs:
            for v in versions.get(tx, [4]):
                opts = {"ipv6": v == 6, "dscp": 0}
                payload = MARK + bytes([tx]) + str(v).encode() + b"." * 40
                pkt = self._pkt(tx, rx, 0, opts, 4000 + tx, 5003, payload=payload)
                by_tx.setdefault(tx, []).append(STLStream(packet=STLPktBuilder(pkt=pkt), name="chk%d_%d" % (tx, v),
                                                          mode=STLTXSingleBurst(total_pkts=count, pps=pps)))
        for tx, ss in by_tx.items():
            c.add_streams(ss, ports=[tx])
        return list(by_tx)

    # ------------------------------------------------------------------ setup check
    def start_check(self, pairs=None):
        pairs = self._pairs_param({"pairs": pairs} if pairs else {})
        return self._job_start("check", self._run_check, pairs)

    def _run_check(self, j, pairs):
        c = self.client
        used = sorted(p for k in pairs for p in (2 * k, 2 * k + 1))
        j["pairs"] = pairs
        with self.lock:
            c.reset(ports=self._all_ports())
            self._refresh_ports()
        # 1. links
        j["progress"] = "Checking the links"
        up = []
        for p in used:
            i = self.port_info[p]
            if i.get("link"):
                up.append(p)
                self._step(j, "ok", "Port %d: link up" % p, "%s Gbit/s" % (i.get("speed") or "?"), p)
            else:
                self._step(j, "fail", "Port %d: no link" % p,
                           "Check the cable and that the device port is enabled (not shut down). "
                           "The port LED on the device should be on.", p)
        for k in pairs:
            a, b = 2 * k, 2 * k + 1
            sa, sb = self.port_info[a].get("speed"), self.port_info[b].get("speed")
            if a in up and b in up and sa and sb and sa != sb:
                self._step(j, "warn", "Pair %d: the two ports run at different speeds" % (k + 1),
                           "Port %d is at %s Gbit/s and port %d at %s Gbit/s. Speeds in % of the line use each "
                           "sending port's own speed; at full speed the slower side will lose packets." % (a, sa, b, sb))
        if not up:
            j["summary"] = "No port has a link, so nothing else can be checked."
            return
        # 2. addresses: ARP, ping the gateway, ping across the device
        j["progress"] = "Checking addresses (ARP and ping)"
        with self.lock:
            self._apply_ports()
            self._refresh_ports()
            c.set_service_mode(ports=up, enabled=True)
            for p in up:
                cfg = self.port_cfg[p]
                if cfg["mode"] != "L3":
                    continue
                if self.port_warn[p]:
                    self._step(j, "fail", "Port %d: gateway %s does not answer ARP" % (p, cfg["gw"]),
                               "The device has no interface with address %s on this cable%s, or the port IP %s is "
                               "in the wrong subnet. Check the device's interface address%s."
                               % (cfg["gw"], " in VLAN %s" % self._vlan_text(p) if self._tags(p) else "", cfg["ip"],
                                  " and that the VLAN is allowed on the port" if self._tags(p) else ""), p)
                    continue
                self._step(j, "ok", "Port %d: gateway %s answers ARP" % (p, cfg["gw"]),
                           "MAC address %s" % (self.port_info[p].get("arp") or "?"), p)
                rtt = self._ping(p, cfg["gw"])
                if rtt is not None:
                    self._step(j, "ok", "Port %d: gateway answers ping" % p, "round trip %.2f ms" % rtt, p)
                else:
                    self._step(j, "info", "Port %d: gateway does not answer ping" % p,
                               "Many firewalls block ping on their interfaces; this is fine if the test packets below get through.", p)
            for k in pairs:
                a, b = 2 * k, 2 * k + 1
                if a in up and b in up and self.port_cfg[a]["mode"] == "L3" and not self.port_warn[a] and not self.port_warn[b]:
                    rtt = self._ping(a, self.port_cfg[b]["ip"])
                    if rtt is not None:
                        self._step(j, "ok", "Ping through the device: port %d → %s (port %d)" % (a, self.port_cfg[b]["ip"], b),
                                   "round trip %.2f ms" % rtt)
                    else:
                        self._step(j, "info", "No ping through the device from port %d to port %d" % (a, b),
                                   "The device does not route or allow ping between the two networks. Fine for a firewall "
                                   "that blocks ICMP; the test packets below are what counts.")
        # 3. marked test packets in every direction, captured on all ports
        dirs = [(tx, rx) for k in pairs for tx, rx in ((2 * k, 2 * k + 1), (2 * k + 1, 2 * k)) if tx in up]
        versions = {tx: [4] + ([6] if self.port_cfg[tx].get("ipv6") and self.port_cfg[rx].get("ipv6") else []) for tx, rx in dirs}
        if not dirs:
            return
        j["progress"] = "Sending test packets through the device"
        pkts = self._capture_while(up, dirs, versions, seconds=CHECK_PKTS / float(CHECK_PPS) + 1.0)
        j["capture"] = {"file": self._save_pcap("check-%s.pcap" % j["id"], pkts), "count": len(pkts),
                        "rows": self._capture_rows(pkts)}
        got = {}                                       # (tx, version) -> {port: count}
        rx_tags = {}
        for pk in pkts:
            b = pk["binary"]
            if pk.get("origin", "").upper() != "RX" or MARK not in b:
                continue
            i = b.index(MARK)
            key = (b[i + 7], int(chr(b[i + 8])))
            got.setdefault(key, {})
            got[key][pk["port"]] = got[key].get(pk["port"], 0) + 1
            rx_tags.setdefault(pk["port"], set()).add(tuple(_tags_of(b)))
        for tx, rx in dirs:
            for v in versions[tx]:
                self._judge(j, tx, rx, v, got.get((tx, v), {}), up)
        for p in up:                                   # tags as they arrive vs. the port's own setting
            want = tuple(self._tags(p))
            seen = rx_tags.get(p, set())
            if seen and want not in seen:
                self._step(j, "warn", "Port %d: test packets arrive with a different VLAN tag" % p,
                           "They arrive %s, but port %d is set to %s. TRex still counts them, but a real test may "
                           "behave differently; check the VLAN settings on the device and under Change port settings."
                           % (" or ".join(("with VLAN " + "/".join(str(x) for x in t)) if t else "untagged" for t in seen),
                              p, ("VLAN " + self._vlan_text(p)) if want else "untagged"), p)
        other = {}
        for pk in pkts:
            if pk.get("origin", "").upper() == "RX" and MARK not in pk["binary"]:
                d = _describe(pk["binary"])
                kind = d.split(" (")[0] if any(x in d for x in ("LLDP", "Spanning", "CDP")) else None
                if kind:
                    other.setdefault(kind, set()).add(pk["port"])
        if other:
            self._step(j, "info", "The device also sends", "; ".join("%s on port %s" % (k, ", ".join(str(p) for p in sorted(v)))
                                                                    for k, v in sorted(other.items())) +
                       ". Harmless; TRex ignores it. Spanning tree on a test port can block traffic for 30 seconds after "
                       "the link comes up; consider PortFast / edge port on the device.")

    def _vlan_text(self, p):
        t = self._tags(p)
        return "%d/%d (QinQ)" % (t[0], t[1]) if len(t) == 2 else str(t[0]) if t else ""

    def _ping(self, port, ip):
        try:
            r = self.client.ping_ip(port, ip, count=3, interval_sec=0.2)
        except Exception:
            return None
        ok = [x.get("rtt") for x in r if x.get("status") == "success" and x.get("rtt") is not None]
        return min(ok) if ok else None

    def _capture_while(self, ports, dirs, versions, seconds):
        c = self.client
        with self.lock:
            cap = c.start_capture(tx_ports=ports, rx_ports=ports, limit=CAPTURE_LIMIT)
            txs = self._send_marked(dirs, versions) if dirs else []
            if txs:
                c.start(ports=txs, force=True)
        t_end = time.time() + seconds
        while time.time() < t_end:
            time.sleep(0.2)
            if self._stop_req.is_set():
                break
        time.sleep(0.5)                                # packets still in the device
        out = []
        with self.lock:
            if txs:
                try:
                    c.stop(ports=txs)
                except Exception:
                    pass
            c.stop_capture(cap["id"], output=out)
            c.remove_all_streams(ports=self._all_ports())
        return out

    def _judge(self, j, tx, rx, v, where, up):
        n = CHECK_PKTS
        at_rx, elsewhere = where.get(rx, 0), {p: c for p, c in where.items() if p != rx}
        if v == 4:
            j.setdefault("v4ok", {})[tx] = at_rx > 0
        name = "Port %d → port %d, IPv%d" % (tx, rx, v)
        if at_rx >= n:
            self._step(j, "ok", name + ": test packets get through", "%d of %d arrived at port %d" % (min(at_rx, n), n, rx))
            if at_rx > n:
                self._step(j, "warn", name + ": some packets arrived twice",
                           "%d packets arrived for %d sent. The device floods or duplicates traffic (for example a hub, a "
                           "mirror port, or a switch that has not learned the MAC address yet)." % (at_rx, n))
        elif at_rx:
            self._step(j, "warn", name + ": only %d of %d test packets arrived" % (at_rx, n),
                       "Even at %d packets per second some are lost. Check for errors on the device ports, a policer or rate "
                       "limit, or a link that flaps." % CHECK_PPS)
        if elsewhere:
            p, cnt = max(elsewhere.items(), key=lambda x: x[1])
            if p == tx:
                txt = ("They came back on the port that sent them (port %d). The device sends traffic back where it came "
                       "from: check the device's routing or forwarding, or whether both cables are in the same network." % tx)
            else:
                txt = ("They arrived at port %d instead of port %d. The cables may be swapped, or the device forwards to "
                       "the wrong port." % (p, rx))
            self._step(j, "fail" if not at_rx else "warn", name + ": %d test packets arrived at the wrong port" % cnt, txt)
        if not where:
            hints = []
            if self._tags(tx) or self._tags(rx):
                hints.append("is VLAN %s allowed (tagged) on both device ports?" % " / ".join(
                    sorted({self._vlan_text(p) for p in (tx, rx) if self._tags(p)})))
            if v == 6:
                hints.append("is IPv6 forwarding on, and does the device have addresses in the same IPv6 networks as "
                             "%s and %s?" % (self.port_cfg[tx]["ipv6"], self.port_cfg[rx]["ipv6"]))
            if self.port_cfg[tx]["mode"] == "L3":
                hints.append("does the device send traffic for %s out of the port cabled to TRex port %d, and does a firewall "
                             "rule allow UDP from %s to %s?" % (self.port_cfg[rx]["ip"], rx, self.port_cfg[tx]["ip"], self.port_cfg[rx]["ip"]))
            else:
                hints.append("are both device ports in the same VLAN / bridge and not blocked by spanning tree?")
            v4ok = v == 6 and j.get("v4ok", {}).get(tx)
            self._step(j, "info" if v4ok else "fail", name + ": no test packet arrived anywhere",
                       ("IPv4 works, so this only matters for IPv6 tests. " if v4ok else "") +
                       "Check: " + " Also: ".join(h[0].upper() + h[1:] for h in hints))

    # ------------------------------------------------------------------ packet capture on request
    def start_capture_job(self, ports, seconds=5, test_packets=False):
        try:
            ports = sorted(set(int(p) for p in (ports or [])))
            seconds = float(seconds)
        except Exception:
            raise ValueError("Bad ports or time")
        if not ports or any(not 0 <= p < self.nports for p in ports):
            raise ValueError("Pick one or more existing ports")
        if not 1 <= seconds <= 60:
            raise ValueError("Capture for 1 to 60 seconds")
        return self._job_start("capture", self._run_capture, ports, seconds, bool(test_packets))

    def _run_capture(self, j, ports, seconds, test_packets):
        c = self.client
        with self.lock:
            c.reset(ports=self._all_ports())
            self._apply_ports()
            self._refresh_ports()
            up = [p for p in ports if self.port_info[p].get("link")]
            c.set_service_mode(ports=self._all_ports(), enabled=True)
        dirs = []
        if test_packets:
            dirs = [(p, p ^ 1) for p in up if self.port_info[p ^ 1].get("link")]
        versions = {tx: [4] for tx, _ in dirs}
        j["progress"] = "Capturing for %g seconds" % seconds
        cap_ports = sorted(set(ports) | {rx for _, rx in dirs})
        pkts = self._capture_while(cap_ports, dirs, versions, seconds)
        j["capture"] = {"file": self._save_pcap("capture-%s.pcap" % j["id"], pkts), "count": len(pkts),
                        "rows": self._capture_rows(pkts), "ports": cap_ports, "seconds": seconds,
                        "down": [p for p in ports if p not in up]}
