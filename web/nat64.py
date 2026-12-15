"""
NAT64 / 464XLAT test: IPv6 to IPv4 translation (RFC 7915, stateful NAT64 RFC 6146, 464XLAT RFC 6877), benchmarked
after RFC 8219 ("Benchmarking Methodology for IPv6 Transition Technologies").

The first port of a pair is on the IPv6 side, the second on the IPv4 side. Setups:

- stateful (NAT64, the PLAT of 464XLAT): IPv6 clients (client6, client6+1 ...) send to servers written as
  pref64 + IPv4 address (RFC 6052, 64:ff9b::/96 by default). The translator sends them on from an address and port of
  its pool, which TRex learns from what arrives; the answers go back to that address and port. Unasked IPv4 traffic to
  the pool must not get through.
- stateless (SIIT, or a CLAT seen from its IPv4 side): every IPv6-side host k has an IPv4 address hosts4+k and the IPv6
  address v6_prefix + that address; the IPv4-side host is pref64 + server4 on the IPv6 side. Both ways are fixed.

Parts: check (are the packets translated right, both ways: UDP, TCP, ICMP echo), throughput (per frame size, RFC 8219
sizes: 84 ... 1518 B on the IPv6 side, 20 B less on the IPv4 side), sessions (the most at once, stateful: more and more
sessions at one speed until loss) and timeout (stateful: how long an idle UDP mapping lasts; RFC 6146 asks for at
least 2 minutes).

Packets are built and read as bytes here (the tests run without scapy). Every test packet's payload starts with MARK;
packets of session k carry a 4-byte number (COMP - k) so the UDP checksum stays right while the field engine counts
the address up (see up_frame).
"""
import ipaddress
import socket
import struct

import gtpu

SETUPS = ("stateful", "stateless")
PARTS = ("check", "throughput", "sessions", "timeout")
WKP = "64:ff9b::/96"                      # the well-known prefix (RFC 6052)
SIZES = [84, 148, 276, 532, 1044, 1300, 1518]     # RFC 8219: IPv6-side frames; the IPv4 side is 20 B shorter
MIN_SIZE = 84                             # the IPv4 side must still be 64 B
MARK = b"T64\x01"
COMP = 0x7FFFFFFF                          # session k carries COMP - k (stateless IPv4 side: the same)
SPORT, DPORT = 1025, 5001                  # traffic's UDP ports (client, server)
PROBE_PORT = 30000                        # translation check probes: client ports 30001 ...
TIMEOUT_PORT = 40000                      # timeout probes: client ports 40001 ...
IDLE_TIMES = [10, 60, 121, 300, 600, 1200, 2400, 3600]   # 121: just over RFC 6146's 2 minutes
REQ_IDLE = 120
MAX_SESSIONS = 16000000
MAX_LEARN = 20000                          # stateful throughput: sessions whose mapping TRex learns (one capture)
LEARN_PPS = 2000
POS = {32: (4, 5, 6, 7), 40: (5, 6, 7, 9), 48: (6, 7, 9, 10), 56: (7, 9, 10, 11), 64: (9, 10, 11, 12), 96: (12, 13, 14, 15)}
DEFAULTS = {"setup": "stateful", "parts": ["check", "throughput", "sessions", "timeout"], "prefix": WKP,
            "client6": "2001:db8:64::1", "v6_prefix": "2001:db8:46::/96", "hosts4": "10.64.0.1", "server4": "",
            "pool": "", "sessions": 1000, "max_idle": 300}


# ------------------------------------------------------------------ RFC 6052 addresses
def check_prefix(p, what="The NAT64 prefix"):
    try:
        net = ipaddress.IPv6Network(str(p).strip(), strict=True)
    except ValueError:
        raise ValueError("%s must be an IPv6 prefix such as 64:ff9b::/96 (got '%s')" % (what, p))
    if net.prefixlen not in POS:
        raise ValueError("%s must be /32, /40, /48, /56, /64 or /96 (RFC 6052)" % what)
    return str(net)


def embed(prefix, v4):
    net = ipaddress.IPv6Network(prefix)
    b = bytearray(net.network_address.packed)
    for i, p in enumerate(POS[net.prefixlen]):
        b[p] = ipaddress.IPv4Address(v4).packed[i]
    return str(ipaddress.IPv6Address(bytes(b)))


def extract(prefix, v6):
    net = ipaddress.IPv6Network(prefix)
    b = ipaddress.IPv6Address(v6).packed
    return str(ipaddress.IPv4Address(bytes(b[p] for p in POS[net.prefixlen])))


def in_prefix(prefix, v6):
    try:
        return ipaddress.IPv6Address(v6) in ipaddress.IPv6Network(prefix)
    except ValueError:
        return False


def v4_offset(prefix):
    """Where the IPv4 address sits in the IPv6 address, if in one piece (/32, /64, /96)."""
    p = POS[ipaddress.IPv6Network(prefix).prefixlen]
    return p[0] if p[3] - p[0] == 3 else None


def _plus(a, k, v6=False):
    return str((ipaddress.IPv6Address if v6 else ipaddress.IPv4Address)(int(ipaddress.ip_address(a)) + k))


# ------------------------------------------------------------------ settings
def settings(prm, port6, port4):
    """port6: the IPv6-side port's IPv6 address; port4: the IPv4-side port's IPv4 address."""
    g = {}
    g["setup"] = str(prm.get("setup") or DEFAULTS["setup"])
    if g["setup"] not in SETUPS:
        raise ValueError("Choose the stateful (NAT64) or stateless (SIIT / CLAT) setup")
    parts = prm.get("parts", DEFAULTS["parts"])
    parts = [p for p in PARTS if p in (parts if isinstance(parts, (list, tuple)) else str(parts).split(","))]
    if g["setup"] == "stateless":
        parts = [p for p in parts if p != "timeout"]
    if not parts:
        raise ValueError("Choose at least one part of the test")
    g["parts"] = parts
    g["prefix"] = check_prefix(prm.get("prefix") or WKP)
    server = str(prm.get("server4") or port4 or "").strip()
    try:
        g["server4"] = str(ipaddress.IPv4Address(server))
    except ValueError:
        raise ValueError("The IPv4 server address must be an IPv4 address (default: the IPv4-side port's own)")
    try:
        n = int(prm.get("sessions", DEFAULTS["sessions"]))
    except (TypeError, ValueError):
        raise ValueError("Sessions must be a whole number")
    hi = MAX_LEARN if g["setup"] == "stateful" else 1000000
    if not 1 <= n <= hi:
        raise ValueError("Sessions for the throughput test must be between 1 and %s" % format(hi, ","))
    g["sessions"] = n
    if g["setup"] == "stateful":
        c = str(prm.get("client6") or DEFAULTS["client6"]).strip()
        try:
            g["client6"] = str(ipaddress.IPv6Address(c))
        except ValueError:
            raise ValueError("The first IPv6 client address must be an IPv6 address (got '%s')" % c)
        if in_prefix(g["prefix"], g["client6"]):
            raise ValueError("The IPv6 clients must not be inside the NAT64 prefix")
        if port6 and g["client6"] == port6:
            raise ValueError("The IPv6 clients must be other addresses than the port's own: route them to it on the translator")
        pool = str(prm.get("pool") or "").strip()
        if pool:
            try:
                g["pool"] = str(ipaddress.IPv4Network(pool, strict=False))
            except ValueError:
                raise ValueError("The IPv4 pool must be a network such as 198.51.100.0/28")
        else:
            g["pool"] = ""
        try:
            g["max_idle"] = int(prm.get("max_idle", DEFAULTS["max_idle"]))
        except (TypeError, ValueError):
            raise ValueError("The longest idle time must be a number of seconds")
        if "timeout" in parts and not 60 <= g["max_idle"] <= 3600:
            raise ValueError("The longest idle time to check must be between 60 and 3,600 seconds")
        g["idle_times"] = [x for x in IDLE_TIMES if x <= g["max_idle"]] if "timeout" in parts else []
    else:
        g["v6_prefix"] = check_prefix(prm.get("v6_prefix") or DEFAULTS["v6_prefix"], "The IPv6 hosts' prefix")
        if v4_offset(g["v6_prefix"]) is None:
            raise ValueError("The IPv6 hosts' prefix must be /32, /64 or /96 here (the IPv4 address must be in one piece)")
        if g["v6_prefix"] == g["prefix"]:
            raise ValueError("The two prefixes must differ")
        h = str(prm.get("hosts4") or DEFAULTS["hosts4"]).strip()
        try:
            g["hosts4"] = str(ipaddress.IPv4Address(h))
        except ValueError:
            raise ValueError("The IPv6 hosts' first IPv4 address must be an IPv4 address (got '%s')" % h)
        if g["hosts4"] == g["server4"]:
            raise ValueError("The IPv6 hosts' IPv4 addresses must differ from the server address")
    g["notes"] = notes(g)
    return g


def notes(g):
    out = []
    if g["prefix"] == WKP and ipaddress.IPv4Address(g["server4"]).is_private:
        out.append("RFC 6052 does not allow the well-known prefix 64:ff9b::/96 with a private IPv4 address such as %s; "
                   "some translators drop such packets. Use a network-specific prefix, or a public test address on the "
                   "IPv4 side." % g["server4"])
    return out


def max_sessions(g, want):
    """How many sessions the client range allows (the field engine counts the last 32 bits of the address)."""
    if g["setup"] == "stateful":
        low = int(ipaddress.IPv6Address(g["client6"])) & 0xFFFFFFFF
    else:
        low = int(ipaddress.IPv4Address(g["hosts4"]))
    return min(want, 0x100000000 - low)


def client6(g, k):
    """The IPv6 address of IPv6-side host k."""
    return _plus(g["client6"], k, True) if g["setup"] == "stateful" else embed(g["v6_prefix"], _plus(g["hosts4"], k))


def server6(g):
    return embed(g["prefix"], g["server4"])


# ------------------------------------------------------------------ packets as bytes
def csum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def _a(x):
    return ipaddress.ip_address(x).packed


def l4(proto, src, dst, seg):
    """Put the checksum into a UDP / TCP / ICMPv6 segment (pseudo-header of IPv4 or IPv6); ICMP has none."""
    at = {17: 6, 6: 16, 58: 2, 1: 2}[proto]
    seg = seg[:at] + b"\0\0" + seg[at + 2:]
    if proto == 1:
        c = csum(seg)
    elif ":" in src:
        c = csum(_a(src) + _a(dst) + struct.pack("!IxxxB", len(seg), proto) + seg)
    else:
        c = csum(_a(src) + _a(dst) + struct.pack("!xBH", proto, len(seg)) + seg)
    if proto == 17 and c == 0:
        c = 0xFFFF
    return seg[:at] + struct.pack("!H", c) + seg[at + 2:]


def udp(src, dst, sport, dport, payload):
    return l4(17, src, dst, struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload)


def tcp(src, dst, sport, dport, seq, ack, flags):
    return l4(6, src, dst, struct.pack("!HHIIBBHHH", sport, dport, seq, ack, 5 << 4, flags, 64240, 0, 0))


def echo(src, dst, request, ident, seq, payload):
    v6 = ":" in src
    t = (128 if request else 129) if v6 else (8 if request else 0)
    return l4(58 if v6 else 1, src, dst, struct.pack("!BBHHH", t, 0, 0, ident, seq) + payload)


def ip6(src, dst, nh, seg, hlim=64, tc=0):
    return struct.pack("!IHBB16s16s", (6 << 28) | (tc << 20), len(seg), nh, hlim, _a(src), _a(dst)) + seg


def ip4(src, dst, proto, seg, ttl=64, tos=0, ident=1, df=True):
    h = struct.pack("!BBHHHBBH4s4s", 0x45, tos, 20 + len(seg), ident, 0x4000 if df else 0, ttl, proto, 0, _a(src), _a(dst))
    return h[:10] + struct.pack("!H", csum(h)) + h[12:] + seg


def eth(tags, l3):
    """Ethernet with zero MAC addresses (TRex puts the port's own and the next hop's in) and the port's VLAN tags."""
    out = b"\0" * 12
    if len(tags) == 2:
        out += struct.pack("!HH", 0x88A8, tags[0]) + struct.pack("!HH", 0x8100, tags[1])
    elif tags:
        out += struct.pack("!HH", 0x8100, tags[0])
    return out + (b"\x86\xdd" if (l3[0] >> 4) == 6 else b"\x08\x00") + l3


def parse(frame):
    """A captured frame -> {"ver", "src", "dst", "ttl", "tos", "proto", "frag", "l4": {...}, "payload"} or None."""
    o = 12
    et = struct.unpack("!H", frame[o:o + 2])[0]
    while et in (0x8100, 0x88A8):
        o += 4
        et = struct.unpack("!H", frame[o:o + 2])[0]
    b = frame[o + 2:]
    try:
        if et == 0x0800 and b[0] >> 4 == 4:
            hl = (b[0] & 15) * 4
            tot, flags = struct.unpack("!H", b[2:4])[0], struct.unpack("!H", b[6:8])[0]
            d = {"ver": 4, "tos": b[1], "ttl": b[8], "proto": b[9], "src": socket.inet_ntoa(b[12:16]),
                 "dst": socket.inet_ntoa(b[16:20]), "df": bool(flags & 0x4000), "frag": bool(flags & 0x3FFF & ~0x4000) or bool(flags & 0x2000),
                 "ip_ok": csum(b[:hl]) == 0}
            seg = b[hl:tot]
        elif et == 0x86DD and b[0] >> 4 == 6:
            plen, nh = struct.unpack("!HB", b[4:7])
            d = {"ver": 6, "tos": (struct.unpack("!I", b[:4])[0] >> 20) & 0xFF, "ttl": b[7], "proto": nh,
                 "src": str(ipaddress.IPv6Address(b[8:24])), "dst": str(ipaddress.IPv6Address(b[24:40])), "frag": nh == 44, "ip_ok": True}
            seg = b[40:40 + plen]
        else:
            return None
    except (IndexError, struct.error):
        return None
    p, L = d["proto"], {}
    if d["frag"]:
        d["l4"], d["payload"] = {}, b""
        return d
    if p in (17, 6) and len(seg) >= 8:
        L["sport"], L["dport"] = struct.unpack("!HH", seg[:4])
        if p == 6 and len(seg) >= 20:
            L["seq"], L["ack"] = struct.unpack("!II", seg[4:12])
            L["flags"] = seg[13]
            d["payload"] = seg[(seg[12] >> 4) * 4:]
        else:
            d["payload"] = seg[8:]
    elif p in (1, 58) and len(seg) >= 8:
        L["type"], L["code"] = seg[0], seg[1]
        L["id"], L["seq"] = struct.unpack("!HH", seg[4:8])
        d["payload"] = seg[8:]
    else:
        d["payload"] = seg
    if p in (17, 6, 58, 1) and seg:
        if p == 1:
            L["csum_ok"] = csum(seg) == 0
        elif p == 17 and seg[6:8] == b"\0\0":
            L["csum_ok"] = d["ver"] == 4 and None              # IPv4 UDP without a checksum
        else:
            ph = (_a(d["src"]) + _a(d["dst"]) + struct.pack("!IxxxB", len(seg), p)) if d["ver"] == 6 else \
                (_a(d["src"]) + _a(d["dst"]) + struct.pack("!xBH", p, len(seg)))
            L["csum_ok"] = csum(ph + seg) == 0
    d["l4"] = L
    return d


# ------------------------------------------------------------------ traffic frames (what the field engine makes)
def _body(size_l3, head_len, comp_at, k):
    """The UDP payload: MARK, then COMP - k at comp_at (0 or 1: the same byte parity as the field that counts),
    filled up so the IP packet is size_l3 bytes."""
    body = MARK + b"\0" * comp_at + struct.pack("!I", (COMP - k) & 0xFFFFFFFF)
    return body + b"n" * max(0, size_l3 - head_len - len(body))


def comp_parity(g):
    """0 or 1: byte parity of the counted IPv4 address inside the IPv6 address (stateless /64 is odd)."""
    if g["setup"] == "stateful":
        return 0
    return v4_offset(g["v6_prefix"]) % 2


def up_frame(g, k, size, tags=(), tc=0):
    """Session k's packet from the IPv6 side; size: the whole frame with FCS."""
    src, dst = client6(g, k), server6(g)
    l3len = size - 4 - 14 - 4 * len(tags)
    seg = udp(src, dst, SPORT, DPORT, _body(l3len, 48, comp_parity(g), k))
    return eth(tags, ip6(src, dst, 17, seg, tc=tc))


def down_frame(g, k, size, tags=(), tos=0, mapping=None):
    """Session k's packet from the IPv4 side: 20 B shorter than `size` (after translation it is `size`).
    stateful: to the pool address and port in mapping[k]."""
    l3len = size - 20 - 4 - 14 - 4 * len(tags)
    if g["setup"] == "stateful":
        dst, dport = mapping[k]
        body = _body(l3len, 28, 0, 0)
        body = body[:4] + struct.pack("!I", down_comp(dst, dport)) + body[8:]
    else:
        dst, dport = _plus(g["hosts4"], k), SPORT
        body = _body(l3len, 28, 0, k)
    return eth(tags, ip4(g["server4"], dst, 17, udp(g["server4"], dst, DPORT, dport, body), tos=tos))


def down_comp(addr, port):
    """Stateful answers: the number for the payload that keeps the UDP checksum the same for every pool address and port."""
    a = _a(addr)
    s = (struct.unpack("!H", a[:2])[0] + struct.unpack("!H", a[2:])[0] + port) % 0xFFFF
    return (0xFFFF * 2 - s) % 0xFFFF


def session_of(payload, g):
    """The session number a test packet's payload carries, or None."""
    if not payload.startswith(MARK) or len(payload) < 9:
        return None
    at = 4 + comp_parity(g)
    return (COMP - struct.unpack("!I", payload[at:at + 4])[0]) & 0xFFFFFFFF


def offsets(g, tags, up):
    """Byte offsets in a frame for the field engine: the counted address and the number in the payload."""
    o = 14 + 4 * tags
    if up:
        a = o + 8 + (12 if g["setup"] == "stateful" else v4_offset(g["v6_prefix"]))     # in the IPv6 source address
        return {"l3": o, "addr": a, "comp": o + 48 + 4 + comp_parity(g)}
    return {"l3": o, "addr": o + 16, "dport": o + 22, "comp": o + 28 + 4}


# ------------------------------------------------------------------ translation check
def check_probes(g, tags6=(), tags4=(), tc=0x28):
    """Round 1, from the IPv6 side: UDP, TCP SYN and ICMPv6 echo, each with its own client port / identifier."""
    src, dst = client6(g, 0), server6(g)
    out = []
    for i, (what, proto) in enumerate((("udp", 17), ("tcp", 6), ("icmp", 58))):
        sp = PROBE_PORT + 1 + i
        if what == "udp":
            seg = udp(src, dst, sp, DPORT, MARK + b"chk-udp-" + b"u" * 40)
        elif what == "tcp":
            seg = tcp(src, dst, sp, DPORT + 1, 0x64000000 + i, 0, 0x02)
        else:
            seg = echo(src, dst, True, sp, 1, MARK + b"chk-icmp" + b"i" * 40)
        out.append({"what": what, "dir": "up", "id": sp, "src": src, "dst": dst, "tc": tc,
                    "bytes": eth(tags6, ip6(src, dst, proto, seg, tc=tc))})
    return out


def _find_up(p, pkts, port4):
    for port, d in pkts:
        if port != port4 or not d or d["ver"] != 4:
            continue
        L = d["l4"]
        if p["what"] == "udp" and d["proto"] == 17 and d["payload"].startswith(MARK + b"chk-udp"):
            return d
        if p["what"] == "tcp" and d["proto"] == 6 and L.get("dport") == DPORT + 1 and L.get("seq") == 0x64000000 + 1 and L.get("flags", 0) & 0x02:
            return d
        if p["what"] == "icmp" and d["proto"] == 1 and L.get("type") == 8 and d["payload"].startswith(MARK + b"chk-icmp"):
            return d
    return None


def _item(name, ok, detail, info=False):
    return {"name": name, "ok": ok, "detail": detail, "info": info}


def check_up(g, probes, captured, port4):
    """What arrived on the IPv4 side for each probe. -> {what: {"got", "items", "mapping"}}."""
    pkts = [(c.get("port"), parse(c["binary"])) for c in captured]
    out = {}
    for p in probes:
        d = _find_up(p, pkts, port4)
        r = {"got": bool(d), "items": []}
        out[p["what"]] = r
        if not d:
            continue
        it = r["items"]
        want_src = None if g["setup"] == "stateful" else g["hosts4"]
        it.append(_item("Destination is the embedded IPv4 address", d["dst"] == g["server4"], d["dst"]))
        if want_src:
            it.append(_item("Source is the host's IPv4 address", d["src"] == want_src, d["src"]))
        elif g.get("pool"):
            it.append(_item("Source is from the IPv4 pool", ipaddress.IPv4Address(d["src"]) in ipaddress.IPv4Network(g["pool"]), d["src"]))
        it.append(_item("IPv4 header checksum", d["ip_ok"], "right" if d["ip_ok"] else "wrong"))
        ok_cs = d["l4"].get("csum_ok")
        it.append(_item("%s checksum" % p["what"].upper(), bool(ok_cs), "right" if ok_cs else "missing" if ok_cs is None else "wrong"))
        it.append(_item("TTL is the hop limit less 1", d["ttl"] == 63, "hop limit 64 -> TTL %d" % d["ttl"], info=True))
        it.append(_item("Traffic class copied to the type of service", d["tos"] == p["tc"],
                        "0x%02x -> 0x%02x" % (p["tc"], d["tos"]), info=True))
        if p["what"] == "icmp":
            it.append(_item("ICMPv6 echo request became ICMP echo request", d["l4"].get("type") == 8, "type %s" % d["l4"].get("type")))
        if p["what"] == "udp":
            it.append(_item("Payload unchanged", d["payload"] == MARK + b"chk-udp-" + b"u" * 40, "%d B" % len(d["payload"])))
        if g["setup"] == "stateless":
            same = d["l4"].get("sport", d["l4"].get("id")) == p["id"]
            it.append(_item("Port / identifier unchanged (stateless)", same, str(d["l4"].get("sport", d["l4"].get("id")))))
        r["mapping"] = {"addr": d["src"], "port": d["l4"].get("sport", d["l4"].get("id"))}
    return out


def answers(g, probes, up, tags4=(), tos=0x28):
    """Round 2, from the IPv4 side: the answers to what got through (stateful: to the learned pool address and port),
    and (stateful) one unasked packet to a pool port nobody used, which must not get through."""
    out = []
    srv = g["server4"]
    for p in probes:
        u = up.get(p["what"]) or {}
        m = u.get("mapping")
        if g["setup"] == "stateful" and not m:
            continue
        dst, port = (m["addr"], m["port"]) if m else (g["hosts4"], p["id"])
        if p["what"] == "udp":
            seg, proto = udp(srv, dst, DPORT, port, MARK + b"ans-udp-" + b"a" * 40), 17
        elif p["what"] == "tcp":
            seg, proto = tcp(srv, dst, DPORT + 1, port, 0x46000000, 0x64000000 + 2, 0x12), 6
        else:
            seg, proto = echo(srv, dst, False, port, 1, MARK + b"chk-icmp" + b"i" * 40), 1
        out.append({"what": p["what"], "dir": "down", "id": p["id"], "tos": tos, "bytes": eth(tags4, ip4(srv, dst, proto, seg, tos=tos))})
    ms = [u["mapping"] for u in up.values() if u.get("mapping")]
    if g["setup"] == "stateful" and ms:
        used = {m["port"] for m in ms}
        port = next(x for x in range(61001, 65536) if x not in used)
        seg = udp(srv, ms[0]["addr"], DPORT, port, MARK + b"unasked" + b"z" * 40)
        out.append({"what": "unasked", "dir": "down", "id": port, "tos": 0, "bytes": eth(tags4, ip4(srv, ms[0]["addr"], 17, seg))})
    return out


def check_down(g, answers_, captured, port6):
    pkts = [(c.get("port"), parse(c["binary"])) for c in captured]
    out = {}
    want_src = server6(g)
    for a in answers_:
        d = None
        for port, x in pkts:
            if port != port6 or not x or x["ver"] != 6:
                continue
            L = x["l4"]
            if a["what"] in ("udp", "unasked") and x["proto"] == 17 and x["payload"].startswith(MARK + (b"ans-udp" if a["what"] == "udp" else b"unasked")):
                d = x
            elif a["what"] == "tcp" and x["proto"] == 6 and L.get("flags", 0) & 0x12 == 0x12 and L.get("ack") == 0x64000000 + 2:
                d = x
            elif a["what"] == "icmp" and x["proto"] == 58 and L.get("type") == 129 and x["payload"].startswith(MARK + b"chk-icmp"):
                d = x
            if d:
                break
        if a["what"] == "unasked":
            out["unasked"] = {"got": bool(d), "items": [_item("Unasked IPv4 traffic to the pool is blocked", not d,
                                                               "got through" if d else "blocked")]}
            continue
        r = {"got": bool(d), "items": []}
        out[a["what"]] = r
        if not d:
            continue
        it = r["items"]
        it.append(_item("Source is the prefix plus the server's IPv4 address", d["src"] == want_src, d["src"]))
        it.append(_item("Destination is the IPv6 client", d["dst"] == client6(g, 0), d["dst"]))
        port = d["l4"].get("dport", d["l4"].get("id"))
        it.append(_item("Back to the client's own port / identifier", port == a["id"], str(port)))
        ok_cs = d["l4"].get("csum_ok")
        it.append(_item("%s checksum" % a["what"].upper(), bool(ok_cs), "right" if ok_cs else "wrong"))
        it.append(_item("Hop limit is the TTL less 1", d["ttl"] == 63, "TTL 64 -> hop limit %d" % d["ttl"], info=True))
        it.append(_item("Type of service copied to the traffic class", d["tos"] == a["tos"], "0x%02x -> 0x%02x" % (a["tos"], d["tos"]), info=True))
        if a["what"] == "icmp":
            it.append(_item("ICMP echo reply became ICMPv6 echo reply", d["l4"].get("type") == 129, "type %s" % d["l4"].get("type")))
    return out


def check_verdict(up, down, g):
    """-> (passed, problems): problems are the failed items (info items do not count)."""
    bad = []
    for side, res, names in (("IPv6 -> IPv4", up, ("udp", "tcp", "icmp")), ("IPv4 -> IPv6", down, ("udp", "tcp", "icmp", "unasked"))):
        for w in names:
            r = res.get(w)
            if r is None:
                if side == "IPv4 -> IPv6" and w != "unasked" and (up.get(w) or {}).get("got") is False and g["setup"] == "stateful":
                    continue                                 # no answer was sent: the way out already failed
                if w == "unasked" and g["setup"] == "stateless":
                    continue
                if r is None and w != "unasked":
                    bad.append("%s %s: not tested" % (side, w.upper()))
                continue
            if not r["got"] and w != "unasked":
                bad.append("%s %s: nothing arrived" % (side, "ICMP echo" if w == "icmp" else w.upper()))
            bad += ["%s %s: %s (%s)" % (side, w.upper(), i["name"].lower(), i["detail"]) for i in r["items"] if not i["ok"] and not i["info"]]
    return not bad, bad


# ------------------------------------------------------------------ mapping timeout
def timeout_probe(g, i, tags6=()):
    src, dst = client6(g, 0), server6(g)
    sp = TIMEOUT_PORT + 1 + i
    return eth(tags6, ip6(src, dst, 17, udp(src, dst, sp, DPORT, MARK + b"idle" + struct.pack("!H", i) + b"t" * 40)))


def timeout_answer(g, i, mapping, tags4=()):
    srv = g["server4"]
    return eth(tags4, ip4(srv, mapping["addr"], 17, udp(srv, mapping["addr"], DPORT, mapping["port"],
                                                          MARK + b"back" + struct.pack("!H", i) + b"t" * 40)))


def timeout_seen(captured, port, i, up):
    tag = MARK + (b"idle" if up else b"back") + struct.pack("!H", i)
    for c in captured:
        if c.get("port") != port:
            continue
        d = parse(c["binary"])
        if d and d["proto"] == 17 and d["payload"].startswith(tag):
            return d
    return None


def timeout_text(checks):
    """[{"idle", "alive"}] -> (lasted at least, gone by) seconds."""
    alive = [c["idle"] for c in checks if c["alive"]]
    gone = [c["idle"] for c in checks if c["alive"] is False]
    return (max(alive) if alive else None), (min(gone) if gone else None)


# ------------------------------------------------------------------ session scale (as the GTP-U tunnel scale)
scale_counts = gtpu.scale_counts
between = gtpu.between
scale_steps_max = gtpu.scale_steps_max
