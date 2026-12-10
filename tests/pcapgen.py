"""Builds small capture files for the tests, in plain Python (no scapy), with correct checksums."""
import socket
import struct


def csum(data):
    if len(data) % 2:
        data += b"\x00"
    s = sum(struct.unpack(">%dH" % (len(data) // 2), data))
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def ether(payload, et, tags=()):
    hdr = b"\x02\x00\x00\x00\x00\x01" + b"\x02\x00\x00\x00\x00\x02"
    for tpid, vid in tags:
        hdr += struct.pack(">HH", tpid, vid)
    return hdr + struct.pack(">H", et) + payload


def ipv4(src, dst, proto, l4, frag=0):
    s, d = socket.inet_aton(src), socket.inet_aton(dst)
    if proto in (6, 17):
        pseudo = s + d + struct.pack(">BBH", 0, proto, len(l4))
        pos = 16 if proto == 6 else 6
        l4 = l4[:pos] + b"\x00\x00" + l4[pos + 2:]
        c = csum(pseudo + l4) or 0xFFFF
        l4 = l4[:pos] + struct.pack(">H", c) + l4[pos + 2:]
    h = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(l4), 1, frag, 64, proto, 0, s, d)
    h = h[:10] + struct.pack(">H", csum(h)) + h[12:]
    return h + l4


def ipv6(src, dst, nh, l4):
    s, d = socket.inet_pton(socket.AF_INET6, src), socket.inet_pton(socket.AF_INET6, dst)
    pos = {6: 16, 17: 6, 58: 2}[nh]
    l4 = l4[:pos] + b"\x00\x00" + l4[pos + 2:]
    pseudo = s + d + struct.pack(">I3xB", len(l4), nh)
    c = csum(pseudo + l4) or 0xFFFF
    l4 = l4[:pos] + struct.pack(">H", c) + l4[pos + 2:]
    return struct.pack(">IHBB", 6 << 28, len(l4), nh, 64) + s + d + l4


def udp(sport, dport, payload=b"x" * 18):
    return struct.pack(">HHHH", sport, dport, 8 + len(payload), 0) + payload


def tcp(sport, dport, payload=b""):
    return struct.pack(">HHIIBBHHH", sport, dport, 1, 0, 5 << 4, 0x18, 1024, 0, 0) + payload


def arp():
    return ether(b"\x00\x01\x08\x00\x06\x04\x00\x01" + b"\x00" * 20, 0x0806)


def write_pcap(path, pkts, ns=False):
    """pkts: [(time, frame)] or [(time, frame, original_length)]."""
    with open(path, "wb") as f:
        f.write(struct.pack("<IHHiIII", 0xA1B23C4D if ns else 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        for p in pkts:
            ts, fr = p[0], p[1]
            orig = p[2] if len(p) > 2 else len(fr)
            sec = int(ts)
            frac = int(round((ts - sec) * (1e9 if ns else 1e6)))
            f.write(struct.pack("<IIII", sec, frac, len(fr), orig) + fr)


def write_pcapng(path, pkts, tsresol=6):
    def block(t, body):
        body += b"\x00" * (-len(body) % 4)
        n = len(body) + 12
        return struct.pack("<II", t, n) + body + struct.pack("<I", n)
    out = block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1))
    opt = struct.pack("<HHB3x", 9, 1, tsresol) + struct.pack("<HH", 0, 0)
    out += block(1, struct.pack("<HHI", 1, 0, 0) + opt)
    for ts, fr in pkts:
        units = int(round(ts * 10 ** tsresol))
        out += block(6, struct.pack("<IIIII", 0, units >> 32, units & 0xFFFFFFFF, len(fr), len(fr)) + fr)
    with open(path, "wb") as f:
        f.write(out)


def read_pcap(path):
    """-> [(time, frame)] of a classic little-endian microsecond pcap (what replay.prepare writes)."""
    out = []
    with open(path, "rb") as f:
        f.read(24)
        while True:
            h = f.read(16)
            if len(h) < 16:
                return out
            sec, us, n, _ = struct.unpack("<IIII", h)
            out.append((sec + us / 1e6, f.read(n)))


def l4_ok(frame):
    """True when the IP header and TCP/UDP/ICMPv6 checksums of an (untagged or tagged) frame are right."""
    off = 12
    et = struct.unpack_from(">H", frame, off)[0]
    while et in (0x8100, 0x88A8):
        off += 4
        et = struct.unpack_from(">H", frame, off)[0]
    l3 = off + 2
    if et == 0x0800:
        ihl = (frame[l3] & 15) * 4
        if csum(frame[l3:l3 + ihl]) != 0:
            return False
        tot = struct.unpack_from(">H", frame, l3 + 2)[0]
        proto, l4 = frame[l3 + 9], frame[l3 + ihl:l3 + tot]
        pseudo = frame[l3 + 12:l3 + 20] + struct.pack(">BBH", 0, proto, len(l4))
    else:
        ln = struct.unpack_from(">H", frame, l3 + 4)[0]
        proto, l4 = frame[l3 + 6], frame[l3 + 40:l3 + 40 + ln]
        pseudo = frame[l3 + 8:l3 + 40] + struct.pack(">I3xB", len(l4), proto)
    if proto not in (6, 17, 58):
        return True
    return csum(pseudo + l4) == 0
