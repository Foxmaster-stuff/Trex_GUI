"""
Capture files for the replay test.

Reads pcap and pcapng (Wireshark, tcpdump) in plain Python, describes what is in a file, and prepares the files TRex
sends: one per sending side, with only IP packets, the port's VLAN tags, optionally the tester's own addresses
(checksums corrected), and long pauses shortened. TRex itself puts each port's MAC addresses on the packets.
"""
import json
import os
import re
import secrets
import struct
import threading
import time

MAX_FILE = 1 << 30                 # 1 GiB per uploaded file
MAX_TOTAL = 4 << 30                # all uploaded files together
MAX_FILES = 50
MAX_PACKETS = 5_000_000
MAX_WIRE = 9216                    # largest frame the tester sends, with the 4-byte checksum
TAGS = (0x8100, 0x88A8, 0x9100)
LINKTYPES = {1: "Ethernet", 113: "Linux cooked capture", 276: "Linux cooked capture v2", 101: "raw IP", 12: "raw IP",
             14: "raw IP", 228: "raw IPv4", 229: "raw IPv6"}
NAME_RE = re.compile(r"^[A-Za-z0-9 ._()+-]{1,120}$")


class CaptureError(ValueError):
    pass


# ------------------------------------------------------------------ reading
def read_packets(path):
    """Yield (timestamp, linktype, data, original_length) for every packet of a pcap or pcapng file."""
    with open(path, "rb") as f:
        head = f.read(4)
        if len(head) < 4:
            raise CaptureError("The file is empty")
        if head == b"\x0a\x0d\x0d\x0a":
            f.seek(0)
            yield from _pcapng(f)
            return
        magic = {b"\xa1\xb2\xc3\xd4": (">", 1e-6), b"\xd4\xc3\xb2\xa1": ("<", 1e-6),
                 b"\xa1\xb2\x3c\x4d": (">", 1e-9), b"\x4d\x3c\xb2\xa1": ("<", 1e-9)}.get(head)
        if not magic:
            raise CaptureError("This is not a capture file (pcap or pcapng from Wireshark or tcpdump)")
        e, res = magic
        rest = f.read(20)
        if len(rest) < 20:
            raise CaptureError("The capture file is cut off")
        lt = struct.unpack(e + "I", rest[16:20])[0] & 0x0FFFFFFF
        rec = struct.Struct(e + "IIII")
        while True:
            h = f.read(16)
            if len(h) < 16:
                return
            sec, frac, incl, orig = rec.unpack(h)
            if incl > 262144:
                raise CaptureError("The capture file is damaged (a packet claims %d bytes)" % incl)
            data = f.read(incl)
            if len(data) < incl:
                return                                   # cut off at the end: keep what is complete
            yield sec + frac * res, lt, data, orig


def _pcapng(f):
    e = "<"
    ifaces = []
    while True:
        h = f.read(8)
        if len(h) < 8:
            return
        btype = struct.unpack(e + "I", h[:4])[0]
        if btype == 0x0A0D0D0A:                          # section header: byte order may change
            bom = f.read(4)
            e = "<" if bom == b"\x4d\x3c\x2b\x1a" else ">" if bom == b"\x1a\x2b\x3c\x4d" else None
            if e is None:
                raise CaptureError("The pcapng file is damaged")
            blen = struct.unpack(e + "I", h[4:8])[0]
            if blen < 28 or blen > 1 << 24:
                raise CaptureError("The pcapng file is damaged")
            f.read(blen - 12)
            ifaces = []
            continue
        blen = struct.unpack(e + "I", h[4:8])[0]
        if blen < 12 or blen % 4 or blen > 1 << 24:
            raise CaptureError("The pcapng file is damaged")
        body = f.read(blen - 8)
        if len(body) < blen - 8:
            return
        body = body[:-4]
        if btype == 1:                                   # interface description
            lt, _, snap = struct.unpack(e + "HHI", body[:8])
            res, off = 1e-6, 0.0
            p = 8
            while p + 4 <= len(body):
                code, ln = struct.unpack(e + "HH", body[p:p + 4])
                val = body[p + 4:p + 4 + ln]
                if code == 0:
                    break
                if code == 9 and ln >= 1:
                    v = val[0]
                    res = 2.0 ** -(v & 0x7F) if v & 0x80 else 10.0 ** -v
                elif code == 14 and ln == 8:
                    off = float(struct.unpack(e + "q", val)[0])
                p += 4 + ln + (-ln % 4)
            ifaces.append((lt, res, off, snap))
        elif btype in (6, 2):                            # enhanced / old packet block
            if btype == 6:
                iid, hi, lo, cap, orig = struct.unpack(e + "IIIII", body[:20])
                data = body[20:20 + cap]
            else:
                iid, _, hi, lo, cap, orig = struct.unpack(e + "HHIIII", body[:20])
                data = body[20:20 + cap]
            if iid >= len(ifaces):
                raise CaptureError("The pcapng file is damaged (packet for an unknown interface)")
            lt, res, off, _ = ifaces[iid]
            yield off + ((hi << 32) | lo) * res, lt, data, orig
        elif btype == 3:                                 # simple packet block: no time stamp
            if not ifaces:
                raise CaptureError("The pcapng file is damaged")
            orig = struct.unpack(e + "I", body[:4])[0]
            lt, _, _, snap = ifaces[0]
            cap = min(orig, snap or orig, len(body) - 4)
            yield 0.0, lt, body[4:4 + cap], orig


def to_ether(lt, data):
    """The packet as an Ethernet frame (without the 4-byte checksum), or None for link types that cannot be sent."""
    z = b"\x00" * 12
    if lt == 1:
        return data if len(data) >= 14 else None
    if lt == 113 and len(data) >= 16:
        return z + data[14:16] + data[16:]
    if lt == 276 and len(data) >= 20:
        return z + data[0:2] + data[20:]
    if lt in (101, 12, 14, 228, 229) and data:
        v = data[0] >> 4
        if v in (4, 6):
            return z + (b"\x08\x00" if v == 4 else b"\x86\xdd") + data
    return None


def _parse(frame):
    """-> (tags as bytes, ethertype, offset of the IP header, PPPoE removed?)."""
    off, et = 12, struct.unpack_from(">H", frame, 12)[0]
    while et in TAGS and len(frame) >= off + 8:
        off += 4
        et = struct.unpack_from(">H", frame, off)[0]
    if et == 0x8864 and len(frame) >= off + 10:          # PPPoE session (DSL): the IP packet is inside
        ppp = struct.unpack_from(">H", frame, off + 8)[0]
        if ppp in (0x0021, 0x0057):
            return frame[12:off], 0x0800 if ppp == 0x0021 else 0x86DD, off + 10, True
    return frame[12:off], et, off + 2, False


def _addrs(frame, et, l3):
    if et == 0x0800 and len(frame) >= l3 + 20 and frame[l3] >> 4 == 4:
        return frame[l3 + 12:l3 + 16], frame[l3 + 16:l3 + 20], frame[l3 + 9]
    if et == 0x86DD and len(frame) >= l3 + 40:
        return frame[l3 + 8:l3 + 24], frame[l3 + 24:l3 + 40], frame[l3 + 6]
    return None


def _ip_text(b):
    if len(b) == 4:
        return ".".join(str(x) for x in b)
    import ipaddress
    return str(ipaddress.IPv6Address(b))


# ------------------------------------------------------------------ describing a file
def analyse(path, max_gap=1.0):
    """What is in a capture file. Raises CaptureError when it cannot be replayed at all."""
    n = ipv4 = ipv6 = other = tagged = cut = unsupported = too_big = pppoe = 0
    proto = {"TCP": 0, "UDP": 0, "ICMP": 0, "other": 0}
    sizes = [0, 0, 0, 0, 0]                              # <128, <512, <1024, <=1518, jumbo
    wire = 0
    first = last = prev = None
    squeezed = 0.0
    longest = 0.0
    convs = {}
    lts = set()
    smallest, largest = None, 0
    for ts, lt, data, orig in read_packets(path):
        n += 1
        if n > MAX_PACKETS:
            raise CaptureError("The file has more than %s packets. Cut it down, for example with editcap -r."
                               % format(MAX_PACKETS, ","))
        lts.add(lt)
        fr = to_ether(lt, data)
        if fr is None:
            unsupported += 1
            continue
        if orig > len(data):
            cut += 1
        tags, et, l3, unwrapped = _parse(fr)
        if tags:
            tagged += 1
        pppoe += unwrapped
        a = _addrs(fr, et, l3)
        if a is None:
            other += 1
            continue
        size = max(64, len(fr) + max(0, orig - len(data)) + 4 - (8 if unwrapped else 0))   # on the wire, with the checksum
        if size > MAX_WIRE:
            too_big += 1
            continue
        if et == 0x0800:
            ipv4 += 1
        else:
            ipv6 += 1
        p = a[2]
        proto["TCP" if p == 6 else "UDP" if p == 17 else "ICMP" if p in (1, 58) else "other"] += 1
        wire += size
        smallest = size if smallest is None else min(smallest, size)
        largest = max(largest, size)
        sizes[0 if size < 128 else 1 if size < 512 else 2 if size < 1024 else 3 if size <= 1518 else 4] += 1
        if first is None:
            first = ts
        if prev is not None:
            gap = max(0.0, ts - prev)
            longest = max(longest, gap)
            squeezed += min(gap, max_gap)
        prev = ts
        last = ts
        key = (a[0], a[1]) if a[0] <= a[1] else (a[1], a[0])
        c = convs.get(key)
        if c is None:
            if len(convs) < 200000:
                convs[key] = [a[0], 1, size]
        else:
            c[1] += 1
            c[2] += size
    if n == 0:
        raise CaptureError("The capture file has no packets")
    usable = ipv4 + ipv6
    if not usable:
        bad = [LINKTYPES.get(x, "link type %d" % x) for x in lts if x not in LINKTYPES]
        raise CaptureError("Nothing in this file can be replayed: it has no IPv4 or IPv6 packets%s"
                           % (" (it was captured as %s)" % ", ".join(bad) if bad else ""))
    dur = (last - first) if usable > 1 else 0.0
    top_out = [{"a": _ip_text(c[0]), "b": _ip_text(k[1] if c[0] == k[0] else k[0]), "packets": c[1], "bytes": c[2]}
               for k, c in sorted(convs.items(), key=lambda kc: -kc[1][2])[:5]]
    return {"packets": n, "usable": usable, "ipv4": ipv4, "ipv6": ipv6, "not_ip": other, "unsupported": unsupported,
            "too_big": too_big, "tagged": tagged, "cut": cut, "pppoe": pppoe, "protocols": proto, "sizes": sizes,
            "min_size": smallest, "max_size": largest, "avg_size": round(wire / usable, 1), "bytes": wire,
            "duration": round(dur, 6), "duration_squeezed": round(squeezed, 6), "longest_pause": round(longest, 3),
            "pps": round(usable / dur, 1) if dur > 0 else None,
            "gbps": round(wire * 8 / dur / 1e9, 6) if dur > 0 else None,
            "conversations": len(convs), "top": top_out,
            "linktype": ", ".join(sorted(LINKTYPES.get(x, "type %d" % x) for x in lts)),
            "started": first}


# ------------------------------------------------------------------ preparing the files TRex sends
def _csum_fix(csum, old, new):
    """RFC 1624: update a ones' complement checksum when `old` bytes (even length) become `new`."""
    s = (~csum) & 0xFFFF
    for i in range(0, len(old), 2):
        s += (~((old[i] << 8) | old[i + 1])) & 0xFFFF
        s += (new[i] << 8) | new[i + 1]
    while s >> 16:
        s = (s & 0xFFFF) + (s >> 16)
    return (~s) & 0xFFFF


def _l4_offset(fr, et, l3):
    """(offset of the TCP/UDP/ICMPv6 header, protocol) or (None, None) for fragments and unknown headers."""
    if et == 0x0800:
        ihl = (fr[l3] & 0x0F) * 4
        if struct.unpack_from(">H", fr, l3 + 6)[0] & 0x1FFF:
            return None, None                            # not the first fragment: no L4 header here
        return l3 + ihl, fr[l3 + 9]
    nh, off = fr[l3 + 6], l3 + 40
    for _ in range(8):
        if nh in (0, 43, 60) and len(fr) >= off + 8:
            nh, off = fr[off], off + 8 + fr[off + 1] * 8
        elif nh == 44 and len(fr) >= off + 8:
            if struct.unpack_from(">H", fr, off + 2)[0] & 0xFFF8:
                return None, None
            nh, off = fr[off], off + 8
        else:
            break
    return off, nh


def _rewrite(fr, et, l3, src, dst):
    """Replace the IP addresses and correct the checksums."""
    b = bytearray(fr)
    if et == 0x0800:
        a0, a1 = l3 + 12, l3 + 20
    else:
        a0, a1 = l3 + 8, l3 + 40
    old = bytes(b[a0:a1])
    new = src + dst
    if old == new:
        return fr
    b[a0:a1] = new
    if et == 0x0800:
        c = struct.unpack_from(">H", b, l3 + 10)[0]
        struct.pack_into(">H", b, l3 + 10, _csum_fix(c, old, new))
    l4, p = _l4_offset(fr, et, l3)
    if l4 is not None:
        pos = {6: 16, 17: 6, 58: 2}.get(p)
        if pos is not None and len(b) >= l4 + pos + 2 and not (p == 58 and et == 0x0800):
            c = struct.unpack_from(">H", b, l4 + pos)[0]
            if not (p == 17 and c == 0 and et == 0x0800):     # IPv4 UDP without checksum stays so
                c = _csum_fix(c, old, new)
                if p == 17 and c == 0:
                    c = 0xFFFF
                struct.pack_into(">H", b, l4 + pos, c)
    return bytes(b)


class _Writer:
    def __init__(self, path):
        self.f = open(path, "wb", buffering=1 << 20)
        self.f.write(struct.pack("<IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        self.packets = self.wire = 0
        self.first = self.last = None

    def add(self, ts, frame):
        us = int(round(ts * 1e6))
        self.f.write(struct.pack("<IIII", us // 1000000, us % 1000000, len(frame), len(frame)))
        self.f.write(frame)
        self.packets += 1
        self.wire += len(frame) + 4
        if self.first is None:
            self.first = ts
        self.last = ts

    def close(self):
        self.f.close()


def prepare(path, out, direction="both", keep_vlan=False, tags=None, addrs=None, max_gap=1.0, progress=None):
    """
    Write the files TRex sends. out: {"a": path, "b": path}; side "a" is the first port of a pair.
    direction: "both" (each conversation's first sender is on side a), "ab" (everything from a), "ba" (everything from b).
    tags: {"a": bytes, "b": bytes} VLAN tags each side sends with (used unless keep_vlan).
    addrs: None to keep the file's addresses, else {"a": {4: bytes, 6: bytes}, "b": {...}}.
    -> {"a": {...}, "b": {...}, "skipped": {...}, "duration": seconds}
    """
    tags = tags or {"a": b"", "b": b""}
    w = {}
    conv = {}
    skipped = {"not_ip": 0, "unsupported": 0, "too_big": 0}
    cut = 0
    t, prev = 0.0, None
    n = 0
    try:
        for ts, lt, data, orig in read_packets(path):
            n += 1
            if n > MAX_PACKETS:
                break
            if progress and n % 50000 == 0:
                progress(n)
            fr = to_ether(lt, data)
            if fr is None:
                skipped["unsupported"] += 1
                continue
            if orig > len(data):                         # cut short when captured: fill up to the real length
                fr = fr + b"\x00" * min(orig - len(data), MAX_WIRE)
                cut += 1
            ftags, et, l3, _ = _parse(fr)
            a = _addrs(fr, et, l3)
            if a is None:
                skipped["not_ip"] += 1
                continue
            if direction == "both":
                key = (a[0], a[1]) if a[0] <= a[1] else (a[1], a[0])
                client = conv.setdefault(key, a[0])
                side = "a" if a[0] == client else "b"
            else:
                side = "a" if direction == "ab" else "b"
            if addrs:
                v = 4 if et == 0x0800 else 6
                mine, peer = addrs[side].get(v), addrs["b" if side == "a" else "a"].get(v)
                if mine and peer:
                    fr = _rewrite(fr, et, l3, mine, peer)
            out_tags = ftags if keep_vlan else tags.get(side, b"")
            fr = fr[:12] + out_tags + struct.pack(">H", et) + fr[l3:]
            if len(fr) < 60:
                fr = fr + b"\x00" * (60 - len(fr))
            if len(fr) + 4 > MAX_WIRE:
                skipped["too_big"] += 1
                continue
            if prev is not None:
                gap = max(0.0, ts - prev)
                t += min(gap, max_gap) if max_gap else gap
            prev = ts
            if side not in w:
                w[side] = _Writer(out[side])
            w[side].add(t, fr)
    finally:
        for x in w.values():
            x.close()
    res = {"skipped": skipped, "cut": cut, "duration": t}
    for side in ("a", "b"):
        x = w.get(side)
        res[side] = {"packets": x.packets, "wire": x.wire, "first": x.first, "last": x.last} if x else None
    return res


def vlan_bytes(ids):
    """VLAN ids outer first -> tag bytes (802.1ad outer tag for QinQ, like the other tests)."""
    out = b""
    for i, v in enumerate(ids):
        tpid = 0x88A8 if len(ids) > 1 and i == 0 else 0x8100
        out += struct.pack(">HH", tpid, int(v) & 0x0FFF)
    return out


# ------------------------------------------------------------------ the library of uploaded files
class Library:
    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "pcaps")
        self.cap_dir = os.path.join(data_dir, "captures")
        self.lock = threading.Lock()
        os.makedirs(self.dir, exist_ok=True)
        for f in os.listdir(self.dir):                   # half-finished uploads
            if f.startswith(".up-"):
                try:
                    os.remove(os.path.join(self.dir, f))
                except OSError:
                    pass

    def _meta(self, fid):
        try:
            with open(os.path.join(self.dir, fid + ".json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def list(self):
        out = []
        for f in sorted(os.listdir(self.dir)):
            if f.endswith(".json"):
                m = self._meta(f[:-5])
                if m:
                    out.append(m)
        out.sort(key=lambda m: -m["uploaded"])
        caps = []
        if os.path.isdir(self.cap_dir):
            for f in os.listdir(self.cap_dir):
                if f.endswith(".pcap") and not f.startswith("."):
                    p = os.path.join(self.cap_dir, f)
                    caps.append({"id": "cap:" + f, "name": f, "size": os.path.getsize(p), "uploaded": os.path.getmtime(p),
                                 "source": "capture", "info": None})
        caps.sort(key=lambda m: -m["uploaded"])
        return out + caps

    def used(self):
        return sum(m["size"] for m in self.list() if m.get("source") == "upload")

    def get(self, fid):
        """-> (meta, path); analyses a tester capture on first use."""
        fid = str(fid or "")
        if fid.startswith("cap:"):
            name = fid[4:]
            if "/" in name or name.startswith(".") or not name.endswith(".pcap"):
                return None, None
            p = os.path.join(self.cap_dir, name)
            if not os.path.isfile(p):
                return None, None
            return {"id": fid, "name": name, "size": os.path.getsize(p), "source": "capture",
                    "info": analyse(p)}, p
        if not re.match(r"^[0-9a-f]{12}$", fid):
            return None, None
        m = self._meta(fid)
        p = os.path.join(self.dir, fid + ".cap")
        if not m or not os.path.isfile(p):
            return None, None
        return m, p

    def add(self, name, stream, length):
        """Store an upload (read from `stream`), analyse it, keep it if it can be replayed."""
        name = os.path.basename(str(name or "")).strip() or "capture.pcap"
        name = re.sub(r"[^A-Za-z0-9 ._()+-]", "_", name)[:120]
        if not 0 < length <= MAX_FILE:
            raise CaptureError("The file is empty or larger than %d MB" % (MAX_FILE >> 20))
        with self.lock:
            if len([m for m in self.list() if m.get("source") == "upload"]) >= MAX_FILES:
                raise CaptureError("At most %d capture files. Delete one you no longer need." % MAX_FILES)
            if self.used() + length > MAX_TOTAL:
                raise CaptureError("Not enough room: capture files may use %d GB together. Delete some first."
                                   % (MAX_TOTAL >> 30))
            st = os.statvfs(self.dir)
            if st.f_bavail * st.f_frsize < 2 * length + (512 << 20):
                raise CaptureError("Not enough free disk space on the tester for this file")
        fid = secrets.token_hex(6)
        tmp = os.path.join(self.dir, ".up-" + fid)
        try:
            with open(tmp, "wb") as f:
                left = length
                while left:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise CaptureError("The upload was interrupted")
                    f.write(chunk)
                    left -= len(chunk)
            info = analyse(tmp)
            os.replace(tmp, os.path.join(self.dir, fid + ".cap"))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        m = {"id": fid, "name": name, "size": length, "uploaded": time.time(), "source": "upload", "info": info}
        with open(os.path.join(self.dir, fid + ".json"), "w") as f:
            json.dump(m, f)
        return m

    def delete(self, fid):
        if not re.match(r"^[0-9a-f]{12}$", str(fid or "")):
            raise CaptureError("Only uploaded files can be deleted here")
        found = False
        for ext in (".cap", ".json"):
            p = os.path.join(self.dir, fid + ext)
            if os.path.exists(p):
                os.remove(p)
                found = True
        if not found:
            raise CaptureError("This file does not exist (any more)")

    def work_dir(self):
        d = os.path.join(self.dir, "work")
        os.makedirs(d, exist_ok=True)
        return d
