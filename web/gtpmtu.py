"""
GTP-U MTU test: which user packets cross the path in one piece once the GTP-U tunnel adds its 36 bytes, and what
happens to the bigger ones.

Probe packets are built here as raw bytes (so the analysis can be tested without TRex): for every user packet size
(the inner IPv4 packet, as the UE sends it) a few marked GTP-U packets go out slowly, and every port captures what
arrives. Each size ends up as one of:

  whole       arrived in one piece
  outer       the tunnel packet was fragmented (outer IPv4 fragments; the far end must reassemble before it can
              read the tunnel)
  inner       the user packet was fragmented before it went into the tunnel (each piece in its own GTP-U packet)
  icmp        dropped, and the device answered "fragmentation needed" (ICMP type 3 code 4), usually with its MTU
  dropped     nothing arrived and nothing came back
  partial     only some copies arrived

The marked packet carries MARK + size + sending port at the start of the user packet's payload, so the first piece
of a fragmented packet is recognised by it, the other pieces by its IP identification.
"""
import socket
import struct

import gtpu

MARK = b"TREXMTU"
COPIES = 5                  # packets per size and direction
PPS = 20                    # per size: slow, so nothing is lost for speed reasons
MIN_INNER = 68              # IPv4's smallest MTU
MAX_FRAME = 9216
ROUND1_SIZES = 40           # at most this many sizes in the first (coarse) round
OUTCOMES = ("whole", "outer", "inner", "icmp", "dropped", "partial")
OUTCOME_TEXT = {"whole": "arrives in one piece", "outer": "the tunnel packet is fragmented",
                "inner": "the user packet is fragmented before it goes into the tunnel",
                "icmp": "dropped with ICMP \"fragmentation needed\"", "dropped": "dropped without a word",
                "partial": "only some copies arrive"}


def checksum(b):
    if len(b) % 2:
        b += b"\0"
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return ~s & 0xFFFF


def ipv4(src, dst, payload, ident, df=False, proto=17, tos=0, ttl=64, frag=0, mf=False):
    flags = (0x4000 if df else 0) | (0x2000 if mf else 0) | (frag & 0x1FFF)
    h = struct.pack("!BBHHHBBH4s4s", 0x45, tos, 20 + len(payload), ident, flags, ttl, proto, 0,
                    socket.inet_aton(src), socket.inet_aton(dst))
    return h[:10] + struct.pack("!H", checksum(h)) + h[12:] + payload


def udp(sport, dport, payload):
    return struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload


def eth(tags, l3):
    """Ethernet with zero MAC addresses (TRex puts the port's own and the next hop's in) and the port's VLAN tags."""
    out = b"\0" * 12
    if len(tags) == 2:
        out += struct.pack("!HH", 0x88A8, tags[0]) + struct.pack("!HH", 0x8100, tags[1])
    elif tags:
        out += struct.pack("!HH", 0x8100, tags[0])
    return out + b"\x08\x00" + l3


def user_packet(size, ident, src, dst, tx, df=False, tos=0):
    """The UE's IPv4/UDP packet of `size` bytes (IP header included), marked."""
    body = MARK + struct.pack("!HB", size, tx)
    body += b"m" * max(0, size - 28 - len(body))
    return ipv4(src, dst, udp(1025, 5001, body), ident, df=df, tos=tos)


def max_inner(tags):
    """The largest user packet whose tunnel frame still fits 9216 B."""
    return MAX_FRAME - 4 - 14 - 4 * tags - gtpu.OVERHEAD


def frame_size(inner, tags, tunnel=True):
    """The frame on the wire (with FCS) for a user packet of `inner` bytes."""
    return inner + (gtpu.OVERHEAD if tunnel else 0) + 14 + 4 * tags + 4


def probe(size, ident, tx, ends, g, tags, df=False, tos=0):
    """One probe: ends = {"tunnel": True/False, "outer_src", "outer_dst", "inner_src", "inner_dst", "teid"}."""
    inner = user_packet(size, ident, ends["inner_src"], ends["inner_dst"], tx, df=df, tos=tos)
    if not ends["tunnel"]:
        return eth(tags, inner)
    tun = gtpu.header(ends["teid"], len(inner)) + inner
    return eth(tags, ipv4(ends["outer_src"], ends["outer_dst"], udp(gtpu.GTP_PORT, gtpu.GTP_PORT, tun), ident, df=df, tos=tos))


def ident_of(rnd, tx, idx):
    """IP identification of a probe: unique per round, sending port and size."""
    return 0x8000 | (rnd & 7) << 12 | (tx & 15) << 8 | (idx & 0xFF)


def coarse_sizes(lo, hi, n=ROUND1_SIZES):
    """First round: lo, hi and evenly spaced sizes between, at most n."""
    if hi <= lo:
        return [lo]
    step = max(1, -(-(hi - lo) // (n - 1)))
    out = list(range(lo, hi, step))
    return out + [hi] if out[-1] != hi else out


def fine_sizes(good, bad, n=ROUND1_SIZES):
    """Second round: every size between the largest good and the smallest bad one (at most n, evenly spread)."""
    if bad - good <= 1:
        return []
    inside = list(range(good + 1, bad))
    if len(inside) <= n:
        return inside
    step = len(inside) / float(n)
    return sorted({inside[int(i * step)] for i in range(n)})


# ----------------------------------------------------------------------------- reading what came back
def parse(b):
    """The fields the analysis needs from a captured frame."""
    d = {}
    off = 12
    et = struct.unpack("!H", b[off:off + 2])[0] if len(b) >= 14 else 0
    off = 14
    while et in (0x8100, 0x88A8, 0x9100) and len(b) >= off + 4:
        et = struct.unpack("!H", b[off + 2:off + 4])[0]
        off += 4
    if et != 0x0800 or len(b) < off + 20:
        return d
    ip = _ip(b, off)
    d["ip"] = ip
    if ip["proto"] == 1 and ip["offset"] == 0 and len(b) >= ip["l4"] + 8:
        t, code = b[ip["l4"]], b[ip["l4"] + 1]
        d["icmp"] = (t, code)
        if t == 3 and code == 4:
            d["icmp_mtu"] = struct.unpack("!H", b[ip["l4"] + 6:ip["l4"] + 8])[0]
            q = ip["l4"] + 8
            if len(b) >= q + 20:
                d["quoted"] = _ip(b, q)
        return d
    if ip["proto"] != 17 or ip["offset"] != 0 or len(b) < ip["l4"] + 8:
        return d
    sport, dport = struct.unpack("!HH", b[ip["l4"]:ip["l4"] + 4])
    p = ip["l4"] + 8
    if gtpu.GTP_PORT in (sport, dport) and len(b) >= p + 8 and b[p] >> 5 == 1 and b[p + 1] == 0xFF:
        flags = b[p]
        d["teid"] = struct.unpack("!I", b[p + 4:p + 8])[0]
        hl = 8
        if flags & 0x07:                       # sequence number / N-PDU / extension headers present
            hl = 12
            nxt = b[p + 11] if len(b) > p + 11 else 0
            while nxt and len(b) > p + hl:
                ln = b[p + hl] * 4
                if not ln:
                    break
                nxt = b[p + hl + ln - 1] if len(b) >= p + hl + ln else 0
                hl += ln
        q = p + hl
        if len(b) >= q + 20 and b[q] >> 4 == 4:
            d["inner"] = _ip(b, q)
            if d["inner"]["offset"] == 0:
                d["mark"] = _mark(b, d["inner"]["l4"] + 8)
        return d
    d["mark"] = _mark(b, p)
    return d


def _ip(b, off):
    ihl = (b[off] & 0x0F) * 4
    tlen, ident, fl = struct.unpack("!HHH", b[off + 2:off + 8])
    return {"len": tlen, "id": ident, "df": bool(fl & 0x4000), "mf": bool(fl & 0x2000), "offset": fl & 0x1FFF,
            "proto": b[off + 9], "src": socket.inet_ntoa(b[off + 12:off + 16]), "dst": socket.inet_ntoa(b[off + 16:off + 20]),
            "l4": off + ihl}


def _mark(b, at):
    if b[at:at + len(MARK)] == MARK and len(b) >= at + len(MARK) + 3:
        size, tx = struct.unpack("!HB", b[at + len(MARK):at + len(MARK) + 3])
        return {"size": size, "tx": tx}
    return None


def analyze(probes, pkts, copies=COPIES):
    """probes: [{"tx", "rx", "size", "id", "tunnel_at_rx": bool}]; pkts: captured [{"binary", "port"}].
    -> {(tx, size): {"outcome", "arrived", "pieces", "icmp_mtu", "port"}}"""
    by_key = {(p["tx"], p["size"]): p for p in probes}
    by_id = {p["id"]: p for p in probes}
    seen = {k: {"first": 0, "pieces": 0, "outer_ids": set(), "inner_frag": 0, "outer_frag": 0, "icmp": [], "ports": set()}
            for k in by_key}
    parsed = [(pk.get("port"), parse(pk["binary"])) for pk in pkts]
    # 1. marked packets (whole ones and first pieces), and the outer IDs they came with
    for port, d in parsed:
        m = d.get("mark")
        if m and (m["tx"], m["size"]) in seen and port != m["tx"]:
            s = seen[(m["tx"], m["size"])]
            s["first"] += 1
            s["ports"].add(port)
            if d["ip"]["mf"]:
                s["outer_frag"] += 1
                s["outer_ids"].add((d["ip"]["src"], d["ip"]["id"]))
            elif d.get("inner") and d["inner"]["mf"]:
                s["inner_frag"] += 1
    owner = {oid: k for k, s in seen.items() for oid in s["outer_ids"]}
    for port, d in parsed:
        ip = d.get("ip")
        if not ip:
            continue
        # 2. later pieces of fragmented tunnel packets
        if ip["offset"] and (ip["src"], ip["id"]) in owner:
            seen[owner[(ip["src"], ip["id"])]]["pieces"] += 1
        # later pieces of user packets fragmented before tunnelling: unmarked GTP-U packets with our inner ID
        inner = d.get("inner")
        if inner and inner["offset"] and inner["id"] in by_id:
            p = by_id[inner["id"]]
            seen[(p["tx"], p["size"])]["pieces"] += 1
        # 3. ICMP "fragmentation needed" that quotes one of our packets
        q = d.get("quoted")
        if q and q["id"] in by_id:
            p = by_id[q["id"]]
            seen[(p["tx"], p["size"])]["icmp"].append(d.get("icmp_mtu") or 0)
    out = {}
    for k, s in seen.items():
        arrived = s["first"]
        frag = s["outer_frag"] or s["inner_frag"]
        pieces = round((s["first"] + s["pieces"]) / float(arrived)) if arrived and frag else 1
        mtu = max(s["icmp"]) if s["icmp"] else None
        if arrived >= copies and not frag:
            oc = "whole"
        elif arrived >= copies and s["outer_frag"] >= s["inner_frag"]:
            oc = "outer"
        elif arrived >= copies:
            oc = "inner"
        elif s["icmp"] and not arrived:
            oc = "icmp"
        elif not arrived:
            oc = "dropped"
        else:
            oc = "partial"
        out[k] = {"outcome": oc, "arrived": arrived, "pieces": pieces if frag else 1, "icmp_mtu": mtu or None,
                  "icmp": len(s["icmp"])}
    return out


def limits(rows):
    """rows: [{"size", "outcome"}] of one direction. -> (largest size in one piece, smallest size that is not)."""
    whole = [r["size"] for r in rows if r["outcome"] == "whole"]
    bad = [r["size"] for r in rows if r["outcome"] != "whole"]
    good = max([w for w in whole if not bad or w < min(bad)], default=None)
    return good, (min(bad) if bad else None)
