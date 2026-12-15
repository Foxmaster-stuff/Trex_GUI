"""
Overlay tunnels: test traffic inside VXLAN, Geneve, GRE or IP-in-IP tunnels, and IPsec (ESP, or ESP in UDP 4500
"NAT traversal") passing through, as in data centre fabrics, enterprise WANs and mobile transport networks.

The first port of a pair is side A, the second side B.

- setup "path": the device under test is on the path of the tunnels (an underlay router or switch, a firewall, a
  transport network). Both ports send and receive tunnel packets, from port address to port address, and the device
  forwards them as they are. Delay is measured.
- setup "endpoint": the device is the tunnel end (a VTEP, a GRE / IP-in-IP router). Port A sends tunnel packets to
  the device's tunnel address; the device takes the tunnel header off and sends the inner packet to port B. Port B
  sends plain packets to the hosts behind port A; the device puts them into tunnels towards port A. Delay is not
  measured (TRex marks the outermost header, which the device adds or removes). Not for IPsec (TRex does not encrypt).

Each tunnel n has its own tunnel number (VNI, GRE key, SPI) first+n and inner host address host+n; the field engine
counts both up together, packet by packet. Sizes are the frame on the tunnel side; plain frames are the overhead
shorter. Packets are built as bytes (the tests run without scapy).
"""
import ipaddress
import socket
import struct

TYPES = ("vxlan", "geneve", "gre", "ipip", "esp", "natt")
NAME = {"vxlan": "VXLAN", "geneve": "Geneve", "gre": "GRE", "ipip": "IP-in-IP", "esp": "IPsec ESP", "natt": "IPsec ESP in UDP (NAT-T)"}
ENDPOINT_TYPES = ("vxlan", "geneve", "gre", "ipip")
UDP_PORT = {"vxlan": 4789, "geneve": 6081, "natt": 4500}
# bytes the tunnel adds in front of the inner packet: outer IPv4 + tunnel headers (+ inner Ethernet for VXLAN / Geneve)
OVERHEAD = {"vxlan": 20 + 8 + 8 + 14, "geneve": 20 + 8 + 8 + 14, "gre": 20 + 8, "ipip": 20, "esp": 20 + 8, "natt": 20 + 8 + 8}
ESP_TAIL = 2 + 12                     # pad length, next header and a 12-byte ICV after the payload
SETUPS = ("path", "endpoint")
SIZES = [128, 256, 512, 1024, 1518]
MAX_TUNNELS = 16000000
MARK = b"OVL\x01"
HOST_MAC = "02:4f:56:00:00:01"        # VXLAN / Geneve: inner source MAC of the hosts behind port A (n: +n in the last 3 bytes)
INNER_SPORT, INNER_DPORT = 1025, 5001
CHECK_SIZES = (512, 1400, 1500)       # inner IP packet sizes of the check: 1500 is a full standard packet
DEFAULTS = {"type": "vxlan", "setup": "path", "tunnels": 100, "first": 5000, "host": "10.200.0.1", "remote": "", "server": "",
            "spread": True, "parts": ["check", "throughput", "scale"]}


def _int(v, what, lo, hi):
    try:
        n = int(str(v).strip(), 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a whole number" % what)
    if not lo <= n <= hi:
        raise ValueError("%s must be between %s and %s" % (what, format(lo, ","), format(hi, ",")))
    return n


def _ip(v, what, required=False):
    v = str(v or "").strip()
    if not v:
        if required:
            raise ValueError("%s is needed" % what)
        return ""
    try:
        return str(ipaddress.IPv4Address(v))
    except ValueError:
        raise ValueError("%s must be an IPv4 address (got '%s')" % (what, v))


def id_range(typ):
    """(lowest, highest, name) of the tunnel number."""
    if typ in ("vxlan", "geneve"):
        return 1, 0xFFFFFF, "VNI"
    if typ == "gre":
        return 0, 0xFFFFFFFF, "GRE key"
    if typ in ("esp", "natt"):
        return 256, 0xFFFFFFFF, "SPI"
    return 0, 0, None


def settings(prm, max_tunnels=None):
    g = {}
    g["type"] = str(prm.get("type") or DEFAULTS["type"])
    if g["type"] not in TYPES:
        raise ValueError("Choose a tunnel type: %s" % ", ".join(NAME[t] for t in TYPES))
    g["setup"] = str(prm.get("setup") or DEFAULTS["setup"])
    if g["setup"] not in SETUPS:
        raise ValueError("Choose where the device is: on the path of the tunnels, or the tunnel end")
    if g["setup"] == "endpoint" and g["type"] not in ENDPOINT_TYPES:
        raise ValueError("TRex does not encrypt, so it cannot talk to an IPsec end: test IPsec passing through (on the path)")
    g["tunnels"] = _int(prm.get("tunnels", DEFAULTS["tunnels"]), "Tunnels", 1, MAX_TUNNELS)
    lo, hi, name = id_range(g["type"])
    g["first"] = _int(prm.get("first", DEFAULTS["first"]), "The first %s" % (name or "tunnel number"), lo, hi) if name else 0
    top = max(g["tunnels"], max_tunnels or 0)
    if name and g["first"] + top - 1 > hi:
        raise ValueError("The %ss from %s for %s tunnels go past %s" % (name, format(g["first"], ","), format(top, ","), format(hi, ",")))
    g["host"] = _ip(prm.get("host") or DEFAULTS["host"], "The first inner host address", True)
    if int(ipaddress.IPv4Address(g["host"])) + top - 1 > 0xFFFFFFFF:
        raise ValueError("The inner host addresses run out of IPv4 addresses")
    g["remote"] = _ip(prm.get("remote"), "The device's tunnel address", g["setup"] == "endpoint")
    g["server"] = _ip(prm.get("server"), "The inner server address")
    g["spread"] = prm.get("spread", DEFAULTS["spread"]) is not False and g["type"] in ("vxlan", "geneve", "natt")
    return g


def ranges(g, n=None):
    n = n or g["tunnels"]
    lo, hi, name = id_range(g["type"])
    host_end = str(ipaddress.IPv4Address(int(ipaddress.IPv4Address(g["host"])) + n - 1))
    out = {"hosts": "%s - %s" % (g["host"], host_end) if n > 1 else g["host"]}
    if name:
        out["ids"] = "%s %s - %s" % (name, format(g["first"], ","), format(g["first"] + n - 1, ",")) if n > 1 else "%s %s" % (name, format(g["first"], ","))
    return out


# ------------------------------------------------------------------ bytes
def csum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def ipv4(src, dst, proto, payload, tos=0, ident=1, ttl=64, df=False):
    h = struct.pack("!BBHHHBBH4s4s", 0x45, tos, 20 + len(payload), ident, 0x4000 if df else 0, ttl, proto, 0,
                    socket.inet_aton(src), socket.inet_aton(dst))
    return h[:10] + struct.pack("!H", csum(h)) + h[12:] + payload


def udp(sport, dport, payload):
    return struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload


def mac(s):
    return bytes(int(x, 16) for x in s.split(":"))


def host_mac(k):
    b = bytearray(mac(HOST_MAC))
    v = (int.from_bytes(b[3:], "big") + k) & 0xFFFFFF
    b[3:] = v.to_bytes(3, "big")
    return bytes(b)


def eth(tags, l3, dst=b"\0" * 6, src=b"\0" * 6):
    out = dst + src
    if len(tags) == 2:
        out += struct.pack("!HH", 0x88A8, tags[0]) + struct.pack("!HH", 0x8100, tags[1])
    elif tags:
        out += struct.pack("!HH", 0x8100, tags[0])
    return out + b"\x08\x00" + l3


def inner_packet(src, dst, l3len, tos=0, mark=b"", ident=1):
    """The user's IPv4/UDP packet of l3len bytes, marked."""
    body = MARK + mark
    body += b"o" * max(0, l3len - 28 - len(body))
    return ipv4(src, dst, 17, udp(INNER_SPORT, INNER_DPORT, body), tos=tos, ident=ident)


def encap(g, outer_src, outer_dst, inner, k=0, tos=0, inner_dst_mac=b"\0" * 6, sport=None, ident=1):
    """The tunnel packet (outer IPv4 and on) of tunnel k around `inner` (an IPv4 packet)."""
    t, tid = g["type"], g["first"] + k
    if t in ("vxlan", "geneve"):
        l2 = inner_dst_mac + host_mac(k) + b"\x08\x00"
        hdr = struct.pack("!BBHI", 0x08, 0, 0, tid << 8) if t == "vxlan" else struct.pack("!BBHI", 0x00, 0x00, 0x6558, tid << 8)
        sp = sport or 49152                      # spread: the field engine counts it up on its own
        return ipv4(outer_src, outer_dst, 17, udp(sp, UDP_PORT[t], hdr + l2 + inner), tos=tos, ident=ident)
    if t == "gre":
        return ipv4(outer_src, outer_dst, 47, struct.pack("!HHI", 0x2000, 0x0800, tid) + inner, tos=tos, ident=ident)
    if t == "ipip":
        return ipv4(outer_src, outer_dst, 4, inner, tos=tos, ident=ident)
    esp = struct.pack("!II", tid, 1) + inner[20:] + b"\x00\x04" + b"\xee" * 12     # not encrypted: just the right shape
    if t == "esp":
        return ipv4(outer_src, outer_dst, 50, esp, tos=tos, ident=ident)
    return ipv4(outer_src, outer_dst, 17, udp(sport or 4500, 4500, esp), tos=tos, ident=ident)


def inner_len(g, size, tags):
    """The inner IPv4 packet's length in a tunnel frame of `size` bytes (with FCS)."""
    extra = ESP_TAIL - 20 if g["type"] in ("esp", "natt") else 0          # ESP carries the inner UDP without the IP header
    return size - 4 - 14 - 4 * tags - OVERHEAD[g["type"]] - extra


def min_size(g, tags):
    """The smallest tunnel frame: the inner packet must hold IPv4, UDP and the mark."""
    return max(64, 4 + 14 + 4 * tags + OVERHEAD[g["type"]] + 20 + 8 + len(MARK) + (ESP_TAIL - 20 if g["type"] in ("esp", "natt") else 0))


def offsets(g, tags):
    """Byte offsets in a tunnel frame: outer IP, outer UDP source port, tunnel number, inner IP and its source."""
    o = 14 + 4 * tags
    t = g["type"]
    if t in ("vxlan", "geneve"):
        return {"outer": o, "sport": o + 20, "id": o + 28 + 4, "id_size": 3, "inner": o + 50, "inner_src": o + 62, "inner_mac": o + 36 + 6 + 3}
    if t == "gre":
        return {"outer": o, "id": o + 24, "id_size": 4, "inner": o + 28, "inner_src": o + 40}
    if t == "ipip":
        return {"outer": o, "inner": o + 20, "inner_src": o + 32}
    if t == "esp":
        return {"outer": o, "id": o + 20, "id_size": 4}
    return {"outer": o, "sport": o + 20, "id": o + 28, "id_size": 4}


def plain_offsets(tags):
    o = 14 + 4 * tags
    return {"ip": o, "dst": o + 16}


# ------------------------------------------------------------------ reading captured frames
def parse(frame):
    """-> {"outer": {...}, "tunnel": {"type", "id"}, "inner": {...}} or {"outer"...} for a plain packet, or None."""
    o = 12
    et = struct.unpack("!H", frame[o:o + 2])[0]
    tags = []
    while et in (0x8100, 0x88A8):
        tags.append(struct.unpack("!H", frame[o + 2:o + 4])[0] & 0xFFF)
        o += 4
        et = struct.unpack("!H", frame[o:o + 2])[0]
    if et != 0x0800:
        return None
    b = frame[o + 2:]
    ip = _ip4(b)
    if not ip:
        return None
    d = {"outer": ip, "tags": tags, "tunnel": None, "inner": None, "dst_mac": frame[:6]}
    seg = b[ip["hl"]:ip["len"]]
    if ip["frag"]:
        return d
    if ip["proto"] == 17 and len(seg) >= 8:
        sport, dport = struct.unpack("!HH", seg[:4])
        ip["sport"], ip["dport"] = sport, dport
        if dport in (4789, 6081) and len(seg) >= 16 + 14:
            vni = struct.unpack("!I", seg[12:16])[0] >> 8
            d["tunnel"] = {"type": "vxlan" if dport == 4789 else "geneve", "id": vni}
            if seg[16 + 12:16 + 14] == b"\x08\x00":
                d["inner"] = _ip4(seg[30:])
                d["inner_src_mac"] = seg[16 + 6:16 + 12]
            return d
        if dport == 4500 and len(seg) >= 16:
            d["tunnel"] = {"type": "natt", "id": struct.unpack("!I", seg[8:12])[0]}
            d["payload"] = seg[16:]
            return d
        d["payload"] = seg[8:]
        return d
    if ip["proto"] == 47 and len(seg) >= 8:
        flags, proto = struct.unpack("!HH", seg[:4])
        key_at = 4 + (4 if flags & 0x8000 else 0)
        key = struct.unpack("!I", seg[key_at:key_at + 4])[0] if flags & 0x2000 else None
        d["tunnel"] = {"type": "gre", "id": key}
        if proto == 0x0800:
            d["inner"] = _ip4(seg[key_at + (4 if flags & 0x2000 else 0):])
        return d
    if ip["proto"] == 4:
        d["tunnel"] = {"type": "ipip", "id": None}
        d["inner"] = _ip4(seg)
        return d
    if ip["proto"] == 50 and len(seg) >= 8:
        d["tunnel"] = {"type": "esp", "id": struct.unpack("!I", seg[:4])[0]}
        d["payload"] = seg[8:]
        return d
    return d


def _ip4(b):
    if len(b) < 20 or b[0] >> 4 != 4:
        return None
    hl = (b[0] & 15) * 4
    flags = struct.unpack("!H", b[6:8])[0]
    out = {"tos": b[1], "len": struct.unpack("!H", b[2:4])[0], "ttl": b[8], "proto": b[9], "src": socket.inet_ntoa(b[12:16]),
           "dst": socket.inet_ntoa(b[16:20]), "hl": hl, "df": bool(flags & 0x4000), "frag": bool(flags & 0x2000) or bool(flags & 0x1FFF),
           "id": struct.unpack("!H", b[4:6])[0], "ok": csum(b[:hl]) == 0}
    if out["proto"] == 17 and len(b) >= hl + 8:
        out["payload"] = b[hl + 8:out["len"]]
    return out


def marked(d):
    """The mark carried by a captured test packet (inner payload, or the ESP payload), or None."""
    if not d:
        return None
    for pl in ((d.get("inner") or {}).get("payload"), d["outer"].get("payload") if not d.get("tunnel") else None, d.get("payload")):
        if pl:
            i = pl.find(MARK)
            if 0 <= i <= 16:
                return pl[i + len(MARK):i + len(MARK) + 4]
    return None
