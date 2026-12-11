"""
The packet capture after a failed test: what it means, in plain words.

When a packet test fails, the engine sends a few of the test's own packets again at a low rate (about a hundred per
direction and packet type) in TRex service mode, and captures everything sent and received on the test's ports. This
module reads that capture without scapy (so it can be tested anywhere):

  * did the packets get through at a low rate? If yes, the loss in the test was a matter of speed; if no, the device
    drops this traffic whatever the speed;
  * did they arrive at the right port, changed (VLAN, DSCP, addresses, size, fragments), twice?
  * what else did the device send: ICMP errors (no route, blocked by a rule, MTU too small), ARP for addresses
    nobody has, spanning tree, LLDP ...

It also writes the capture as a pcap file for Wireshark.
"""
import socket
import struct

MARK = b"TREXCAP"            # payload start of the capture packets: MARK + sending port + variant number


# ----------------------------------------------------------------------------- reading packets
def _mac(b):
    return ":".join("%02x" % x for x in b)


def parse(b):
    """The fields we look at, from raw Ethernet bytes; missing layers are left out."""
    d = {"len": len(b), "vlans": []}
    if len(b) < 14:
        return d
    d["dst"], d["src"] = _mac(b[0:6]), _mac(b[6:12])
    et = struct.unpack("!H", b[12:14])[0]
    off = 14
    while et in (0x8100, 0x88A8, 0x9100) and len(b) >= off + 4:
        tci, et = struct.unpack("!HH", b[off:off + 4])
        d["vlans"].append(tci & 0xFFF)
        off += 4
    d["etype"] = et
    proto, l4, frag_off = None, None, 0
    if et == 0x0800 and len(b) >= off + 20:
        ihl = (b[off] & 0x0F) * 4
        tlen, _, frag = struct.unpack("!HHH", b[off + 2:off + 8])
        proto = b[off + 9]
        frag_off = frag & 0x1FFF
        d.update(ip=4, dscp=b[off + 1] >> 2, ip_len=tlen, ttl=b[off + 8], proto=proto,
                 ipsrc=socket.inet_ntoa(b[off + 12:off + 16]), ipdst=socket.inet_ntoa(b[off + 16:off + 20]),
                 frag=bool(frag & 0x2000 or frag_off))
        l4 = off + ihl
    elif et == 0x86DD and len(b) >= off + 40:
        vtf, plen, nh, hlim = struct.unpack("!IHBB", b[off:off + 8])
        d.update(ip=6, dscp=((vtf >> 20) & 0xFF) >> 2, ip_len=plen + 40, ttl=hlim, proto=nh,
                 ipsrc=socket.inet_ntop(socket.AF_INET6, b[off + 8:off + 24]),
                 ipdst=socket.inet_ntop(socket.AF_INET6, b[off + 24:off + 40]), frag=False)
        l4 = off + 40
        if nh == 44 and len(b) >= l4 + 8:                     # fragment header
            proto = b[l4]
            fo = struct.unpack("!H", b[l4 + 2:l4 + 4])[0]
            frag_off = fo >> 3
            d.update(proto=proto, frag=True)
            l4 += 8
    elif et == 0x0806 and len(b) >= off + 28:
        op = struct.unpack("!H", b[off + 6:off + 8])[0]
        d["arp"] = {"op": op, "sender": socket.inet_ntoa(b[off + 14:off + 18]), "target": socket.inet_ntoa(b[off + 24:off + 28])}
    if l4 is not None and not frag_off:
        if proto == 17 and len(b) >= l4 + 8:
            d["udp"] = struct.unpack("!HH", b[l4:l4 + 4])
        elif proto == 6 and len(b) >= l4 + 14:
            sp, dp = struct.unpack("!HH", b[l4:l4 + 4])
            d["tcp"] = {"sport": sp, "dport": dp, "flags": b[l4 + 13]}
        elif proto in (1, 58) and len(b) >= l4 + 2:
            d["icmp"] = (b[l4], b[l4 + 1])
            if proto == 58 and b[l4] in (135, 136) and len(b) >= l4 + 24:
                d["nd_target"] = socket.inet_ntop(socket.AF_INET6, b[l4 + 8:l4 + 24])
    i = b.find(MARK)
    if i >= 0 and len(b) >= i + len(MARK) + 2:
        d["mark"] = (b[i + len(MARK)], b[i + len(MARK) + 1])  # (sending port, variant)
    i = b.find(b"TREXVLN")                                  # a frame of the VLAN separation test
    if i >= 0 and len(b) >= i + 11:
        d["vmark"] = (b[i + 7], b[i + 10])                   # (sending port, kind)
    return d


def _vl(tags):
    return "untagged" if not tags else "VLAN " + "/".join(str(v) for v in tags)


ICMP4_UNREACH = {0: ("No route to the network", "fail"), 1: ("No route to the host", "fail"),
                 3: ("Port unreachable (nothing listens on that UDP port)", "info"),
                 4: ("Packet too big: fragmentation needed but not allowed (MTU)", "fail"),
                 9: ("Blocked: network administratively prohibited (a firewall rule or ACL)", "fail"),
                 10: ("Blocked: host administratively prohibited (a firewall rule or ACL)", "fail"),
                 13: ("Blocked: communication administratively prohibited (a firewall rule or ACL)", "fail")}
ICMP6_UNREACH = {0: ("No route to the destination", "fail"), 1: ("Blocked: administratively prohibited (a firewall rule or ACL)", "fail"),
                 3: ("Address unreachable (no neighbour answers for it)", "fail"), 4: ("Port unreachable", "info"),
                 5: ("Blocked: source address failed the ingress/egress policy", "fail"), 6: ("Blocked: reject route", "fail")}


def category(d, my_ips=()):
    """(text, severity) for a packet that is not one of ours. severity: fail | warn | info."""
    dst = d.get("dst", "")
    if dst.startswith("01:80:c2:00:00:0e") or d.get("etype") == 0x88CC:
        return "LLDP (the device announces itself)", "info"
    if dst.startswith("01:80:c2:00:00:00") or dst.startswith("01:00:0c:cc:cc:cd"):
        return "Spanning tree (STP)", "info"
    if dst.startswith("01:80:c2:00:00:02"):
        return "LACP or other slow protocol", "info"
    if dst.startswith("01:00:0c:cc:cc:cc"):
        return "CDP (Cisco discovery)", "info"
    if "arp" in d:
        a = d["arp"]
        if a["op"] == 1:
            if a["target"] in my_ips:
                return "ARP: who has %s (a TRex port)? asked by %s" % (a["target"], a["sender"]), "info"
            return "ARP: the device looks for %s, which no TRex port has (asked by %s)" % (a["target"], a["sender"]), "warn"
        return "ARP reply from %s" % a["sender"], "info"
    ic = d.get("icmp")
    if ic and d.get("proto") == 1:
        t, c = ic
        if t == 3:
            txt, sev = ICMP4_UNREACH.get(c, ("Destination unreachable (code %d)" % c, "fail"))
            return "ICMP from %s: %s" % (d.get("ipsrc"), txt), sev
        if t == 11:
            return "ICMP from %s: time exceeded (TTL ran out: a routing loop or too many hops)" % d.get("ipsrc"), "fail"
        if t == 5:
            return "ICMP redirect from %s (the device says: use another gateway)" % d.get("ipsrc"), "warn"
        if t in (0, 8):
            return "Ping %s from %s" % ("reply" if t == 0 else "request", d.get("ipsrc")), "info"
        return "ICMP type %d from %s" % (t, d.get("ipsrc")), "info"
    if ic and d.get("proto") == 58:
        t, c = ic
        if t == 1:
            txt, sev = ICMP6_UNREACH.get(c, ("Destination unreachable (code %d)" % c, "fail"))
            return "ICMPv6 from %s: %s" % (d.get("ipsrc"), txt), sev
        if t == 2:
            return "ICMPv6 from %s: packet too big (MTU)" % d.get("ipsrc"), "fail"
        if t == 3:
            return "ICMPv6 from %s: time exceeded (hop limit ran out: a routing loop?)" % d.get("ipsrc"), "fail"
        if t == 135:
            tg = d.get("nd_target")
            if tg in my_ips:
                return "Neighbour solicitation: who has %s (a TRex port)?" % tg, "info"
            return "Neighbour solicitation: the device looks for %s, which no TRex port has" % tg, "warn"
        if t == 136:
            return "Neighbour advertisement from %s" % d.get("ipsrc"), "info"
        if t in (133, 134):
            return "IPv6 router %s" % ("solicitation" if t == 133 else "advertisement"), "info"
        if t == 137:
            return "ICMPv6 redirect from %s" % d.get("ipsrc"), "warn"
        return "ICMPv6 type %d from %s" % (t, d.get("ipsrc")), "info"
    if d.get("tcp") and d["tcp"]["flags"] & 0x04:
        return "TCP reset from %s" % d.get("ipsrc"), "info"
    if d.get("ip"):
        p = {6: "TCP", 17: "UDP"}.get(d.get("proto"), "protocol %s" % d.get("proto"))
        return "Other IPv%d %s from %s to %s" % (d["ip"], p, d.get("ipsrc"), d.get("ipdst")), "info"
    return "Other Ethernet frame (type 0x%04x)" % d.get("etype", 0), "info"


def describe(d, my_ips=()):
    """One line for the packet list, like Wireshark's info column."""
    vl = "%s · " % _vl(d["vlans"]) if d["vlans"] else ""
    if "mark" in d:
        tx, var = d["mark"]
        extra = []
        if d.get("ip"):
            extra.append("IPv%d %s → %s" % (d["ip"], d.get("ipsrc"), d.get("ipdst")))
            if d.get("dscp"):
                extra.append("DSCP %d" % d["dscp"])
            if d.get("frag"):
                extra.append("fragment")
        return vl + "Test packet from port %d%s" % (tx, (", " + ", ".join(extra)) if extra else "")
    if "vmark" in d:
        tx, kind = d["vmark"]
        return vl + "VLAN test frame from port %d (%s)" % (tx, {0: "broadcast", 1: "to the other port", 2: "double-tagged"}.get(kind, "?"))
    return vl + category(d, my_ips)[0]


# ----------------------------------------------------------------------------- what it means
def analyze(pkts, dirs, sent_per_dir, tags, l3, my_ips, rate_pps):
    """pkts: [{'binary', 'origin' RX|TX, 'port', 'ts'}]; dirs: [(tx, rx)]; sent_per_dir: packets sent per direction;
    tags: {port: [vlan, ...]} as set on each TRex port; l3: {port: True if the port is in router mode}.
    Returns {'findings': [{status, title, text}], 'dirs': [...], 'other': [...], 'clean': bool}."""
    ours_tx, ours_rx, other = {}, {}, {}
    for pk in pkts:
        d = parse(pk["binary"])
        port, rx = pk.get("port"), str(pk.get("origin", "")).upper() == "RX"
        if "mark" in d:
            (ours_rx if rx else ours_tx).setdefault(d["mark"][0], []).append((port, d))
        elif rx:
            key = category(d, my_ips)
            o = other.setdefault(key, {"text": key[0], "status": key[1], "count": 0, "ports": set()})
            o["count"] += 1
            o["ports"].add(port)
    findings, out_dirs, clean = [], [], True
    for tx, rx in dirs:
        sent = len([1 for p, _ in ours_tx.get(tx, []) if p == tx]) or sent_per_dir
        got = ours_rx.get(tx, [])
        at_rx = [d for p, d in got if p == rx]
        firsts = at_rx                                     # fragments after the first carry no mark
        elsewhere = {}
        for p, _ in got:
            if p != rx:
                elsewhere[p] = elsewhere.get(p, 0) + 1
        name = "Port %d → port %d" % (tx, rx)
        n_at = len(firsts)
        row = {"tx": tx, "rx": rx, "sent": sent, "arrived": n_at, "elsewhere": elsewhere, "changes": []}
        out_dirs.append(row)
        if n_at == 0 and not elsewhere:
            clean = False
            findings.append({"status": "fail", "title": "%s: none of the %d packets arrived, even at %d packets per second" % (name, sent, rate_pps),
                             "text": "So this is not a speed problem: the device drops this traffic. Look at the other packets the "
                                     "device sent (below) for a reason, and check the VLANs, routes and rules on the device."})
            continue
        if elsewhere:
            clean = False
            p, cnt = max(elsewhere.items(), key=lambda x: x[1])
            where = ("came back on the port that sent them (port %d): the device sends the traffic back where it came from" % p
                     if p == tx else "arrived at port %d instead of port %d: swapped cables, or the device forwards to the wrong port" % (p, rx))
            findings.append({"status": "fail" if n_at == 0 else "warn", "title": "%s: %d packets %s" % (name, cnt, where.split(":")[0]),
                             "text": where[0].upper() + where[1:] + "."})
        if 0 < n_at < sent:
            clean = False
            findings.append({"status": "warn", "title": "%s: only %d of %d packets arrived, even at %d packets per second" % (name, n_at, sent, rate_pps),
                             "text": "Some are lost even at a low rate: look for errors on the device ports, a policer, or a link that drops packets."})
        elif n_at > sent:
            clean = False
            findings.append({"status": "warn", "title": "%s: %d packets arrived for %d sent" % (name, n_at, sent),
                             "text": "The device duplicates or floods this traffic (a mirror port, a hub, a loop, or a switch that "
                                     "has not learned the address)."})
        # what changed on the way: first packet sent vs first packet received, per packet type
        sent_by_var = {}
        for p, d in ours_tx.get(tx, []):
            sent_by_var.setdefault(d["mark"][1], d)
        seen = set()
        for d in firsts:
            var = d["mark"][1]
            if var in seen or var not in sent_by_var:
                continue
            seen.add(var)
            s = sent_by_var[var]
            for ch in _changes(s, d, tags.get(rx, []), bool(l3.get(tx))):
                if ch not in row["changes"]:
                    row["changes"].append(ch)
        if any(d.get("frag") for d in at_rx):
            row["changes"].append({"status": "warn", "text": "The device split the packets into fragments: the MTU on the way is "
                                                             "smaller than the packet size. Raise the MTU or test smaller packets."})
        for ch in row["changes"]:
            if ch["status"] != "info":
                clean = False
            head, _, rest = ch["text"].partition(": ")
            findings.append({"status": ch["status"], "title": "%s: %s" % (name, head), "text": rest[:1].upper() + rest[1:] + "." if rest else ""})
    for o in sorted(other.values(), key=lambda o: ({"fail": 0, "warn": 1, "info": 2}[o["status"]], -o["count"])):
        o["ports"] = sorted(o["ports"])
        if o["status"] != "info":
            clean = False
            findings.append({"status": o["status"], "title": o["text"],
                             "text": "%d such packet%s arrived at port %s." % (o["count"], "s" if o["count"] != 1 else "",
                                                                                ", ".join(str(p) for p in o["ports"]))})
    if clean and out_dirs:
        findings.insert(0, {"status": "ok", "title": "At a low rate every packet got through, unchanged",
                            "text": "The device forwards this traffic correctly. The loss in the test comes from the speed: the device, "
                                    "a link on the way, or a policer or shaper cannot keep up with that rate."})
    return {"findings": findings, "dirs": out_dirs, "other": list(other.values()), "clean": clean}


def _changes(s, r, rx_tags, routed):
    out = []
    if r["vlans"] != list(rx_tags):
        out.append({"status": "warn", "text": "VLAN changed: sent %s, arrived %s, but TRex port expects %s. The device puts the "
                                              "traffic in another VLAN than the test is set up for" % (_vl(s["vlans"]), _vl(r["vlans"]), _vl(rx_tags))})
    if s.get("ip") and r.get("ip"):
        if s.get("dscp") != r.get("dscp"):
            out.append({"status": "warn", "text": "DSCP changed from %d to %d: the device re-marks the priority of this traffic, so "
                                                  "priority tests see a different class" % (s["dscp"], r["dscp"])})
        if s.get("ipsrc") != r.get("ipsrc") or s.get("ipdst") != r.get("ipdst"):
            parts = []
            if s.get("ipsrc") != r.get("ipsrc"):
                parts.append("source %s became %s" % (s["ipsrc"], r["ipsrc"]))
            if s.get("ipdst") != r.get("ipdst"):
                parts.append("destination %s became %s" % (s["ipdst"], r["ipdst"]))
            out.append({"status": "info", "text": "Addresses translated (NAT): %s" % ", ".join(parts)})
        if s.get("udp") and r.get("udp") and s["udp"] != r["udp"]:
            out.append({"status": "info", "text": "UDP ports translated: %d → %d became %d → %d" % (s["udp"] + r["udp"])})
        if not r.get("frag") and s.get("ip_len") != r.get("ip_len"):
            diff = r["ip_len"] - s["ip_len"]
            out.append({"status": "warn", "text": "Size changed: packets arrived %d bytes %s than sent" % (abs(diff), "longer" if diff > 0 else "shorter")})
        if not routed and s.get("ttl") is not None and r.get("ttl") is not None and r["ttl"] < s["ttl"]:
            out.append({"status": "info", "text": "Routed: the TTL went down by %d although the TRex port is set up as a switch port" % (s["ttl"] - r["ttl"])})
    return out


def rows(pkts, my_ips=(), n=300):
    out = []
    for pk in pkts[:n]:
        d = parse(pk["binary"])
        out.append({"t": round(pk.get("ts", 0), 4), "port": pk.get("port"), "dir": str(pk.get("origin", "")).lower(),
                    "len": len(pk["binary"]), "info": describe(d, my_ips)})
    return out


# ----------------------------------------------------------------------------- pcap
def write_pcap(path, pkts, base=0.0):
    """Classic pcap (microseconds, Ethernet), packets in capture order; base = wall time of the capture start."""
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for pk in pkts:
            b = pk["binary"]
            ts = base + float(pk.get("ts", 0) or 0)
            sec = int(ts)
            f.write(struct.pack("<IIII", sec, int((ts - sec) * 1e6), len(b), len(b)))
            f.write(b)
