"""
VLAN separation test: does traffic stay in its VLAN?

One port pair through a switch. Each sending port sends a few frames in every VLAN of the test, tagged as the user
lists them: broadcasts (which a switch floods to every port of the VLAN) and frames to the other TRex port's MAC.
Both ports capture what arrives (TRex service mode, slowly), and every frame carries a mark saying who sent it, in
which VLAN, and what kind it was. Then, per VLAN:

  * VLANs that should get through must arrive at the other port with the same tag;
  * VLANs that must not get through must not arrive anywhere;
  * a frame that comes out with another tag than it went in has leaked into another VLAN;
  * optionally untagged frames, and double-tagged frames (outer = native VLAN, inner = another VLAN): if those come out
    with only the inner tag, the switch lets traffic hop into a VLAN it should not reach ("VLAN hopping").

Frames are built here as bytes (no scapy), so the whole test can be checked anywhere.
"""
import socket
import struct

import diagcap

MARK = b"TREXVLN"          # + sending port (1 B) + item number (2 B) + kind (1 B)
BCAST, UCAST, HOP = 0, 1, 2
KIND_TEXT = {BCAST: "broadcast", UCAST: "to the other port", HOP: "double-tagged"}
MAX_VLANS = 64
FRAME = 128                # bytes on the wire, FCS included


def parse_vlans(text, what):
    """'10, 20, 30-35' -> [10, 20, 30, 31, 32, 33, 34, 35]"""
    if isinstance(text, list):
        text = ",".join(str(x) for x in text)
    out = []
    for part in str(text or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = (int(x) for x in part.split("-", 1))
                if b < a or b - a > MAX_VLANS:
                    raise ValueError
                out += list(range(a, b + 1))
            else:
                out.append(int(part))
        except ValueError:
            raise ValueError("%s: '%s' is not a VLAN number or range (for example 10, 20, 30-35)" % (what, part))
    for v in out:
        if not 1 <= v <= 4094:
            raise ValueError("%s: VLAN %d does not exist (VLANs are 1 to 4094)" % (what, v))
    return sorted(set(out))


def items_of(allowed, blocked, untagged):
    """The test's rows: [{'vlan': n (0 = untagged), 'expect': 'pass' | 'block'}]"""
    items = [{"vlan": v, "expect": "pass"} for v in allowed] + [{"vlan": v, "expect": "block"} for v in blocked]
    if untagged in ("pass", "block"):
        items.append({"vlan": 0, "expect": untagged})
    return items


def _mac(s):
    return bytes(int(x, 16) for x in s.split(":"))


def _csum(b):
    s = sum(struct.unpack("!%dH" % (len(b) // 2), b))
    s = (s >> 16) + (s & 0xFFFF)
    s += s >> 16
    return ~s & 0xFFFF


def frame(src, dst, tags, tx, idx, kind, ipsrc, ipdst, size=FRAME):
    """An Ethernet frame with 802.1Q tags (outer first), IPv4/UDP and the test mark; size includes the 4-byte FCS."""
    h = _mac(dst) + _mac(src)
    for v in tags:
        h += struct.pack("!HH", 0x8100, v)
    h += struct.pack("!H", 0x0800)
    body = MARK + struct.pack("!BHB", tx, idx, kind)
    pad = max(0, size - 4 - len(h) - 28 - len(body))
    udp = struct.pack("!HHHH", 7000 + kind, 7001, 8 + len(body) + pad, 0) + body + b"\0" * pad
    ip = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), 0, 0, 64, 17, 0, socket.inet_aton(ipsrc), socket.inet_aton(ipdst))
    ip = ip[:10] + struct.pack("!H", _csum(ip)) + ip[12:]
    return h + ip + udp


def mark_of(b):
    i = b.find(MARK)
    if i < 0 or len(b) < i + len(MARK) + 4:
        return None
    return struct.unpack("!BHB", b[i + len(MARK):i + len(MARK) + 4])


def frames(items, dirs, macs, hop=None):
    """What to send: [{'tx', 'rx', 'idx', 'kind', 'tags', 'bytes'}]. macs: {port: 'xx:..'}. hop: (native, target) or None.
    The item number of the double-tagged frames is len(items)."""
    out = []
    for tx, rx in dirs:
        ipsrc, ipdst = "198.18.%d.1" % tx, "198.18.%d.1" % rx
        for idx, it in enumerate(items):
            tags = [it["vlan"]] if it["vlan"] else []
            out.append({"tx": tx, "rx": rx, "idx": idx, "kind": BCAST, "tags": tags,
                        "bytes": frame(macs[tx], "ff:ff:ff:ff:ff:ff", tags, tx, idx, BCAST, ipsrc, "255.255.255.255")})
            out.append({"tx": tx, "rx": rx, "idx": idx, "kind": UCAST, "tags": tags,
                        "bytes": frame(macs[tx], macs[rx], tags, tx, idx, UCAST, ipsrc, ipdst)})
        if hop:
            out.append({"tx": tx, "rx": rx, "idx": len(items), "kind": HOP, "tags": list(hop),
                        "bytes": frame(macs[tx], "ff:ff:ff:ff:ff:ff", list(hop), tx, len(items), HOP, ipsrc, "255.255.255.255")})
    return out


def _tag_text(tags):
    return "untagged" if not tags else "VLAN " + "/".join(str(v) for v in tags)


def _vname(v):
    return "VLAN %d" % v if v else "Untagged frames"


def analyze(items, dirs, per_frame, pkts, hop=None, my_ips=()):
    """pkts: captured packets [{'binary', 'origin' RX|TX, 'port'}]; per_frame: copies sent of each frame.
    -> {'status', 'rows': [...], 'hop': [...], 'other': [...], 'leaks', 'blocked_through', 'allowed_ok', 'allowed', 'problems': [...]}"""
    got = {}                                       # (tx, idx, kind) -> [(port, tags)]
    other = {}
    for pk in pkts:
        if str(pk.get("origin", "RX")).upper() != "RX":
            continue
        b = pk["binary"]
        m = mark_of(b)
        d = diagcap.parse(b)
        if m:
            got.setdefault(m[0:2], []).append((pk.get("port"), d["vlans"], m[2]))
        else:
            key = diagcap.category(d, my_ips)
            o = other.setdefault(key, {"text": key[0], "status": key[1], "count": 0, "ports": set()})
            o["count"] += 1
            o["ports"].add(pk.get("port"))
    rows, problems = [], []
    for tx, rx in dirs:
        for idx, it in enumerate(items):
            v, want = it["vlan"], [it["vlan"]] if it["vlan"] else []
            arr = [(p, tags) for p, tags, kind in got.get((tx, idx), []) if kind in (BCAST, UCAST)]
            sent = 2 * per_frame
            same = sum(1 for p, tags in arr if p == rx and tags == want)
            untagged = sum(1 for p, tags in arr if p == rx and not tags and want)
            moved, back = {}, {}
            for p, tags in arr:
                if p == rx and (tags == want or (not tags and want)):
                    continue
                where = back if p == tx else moved
                k = (p, _tag_text(tags))
                where[k] = where.get(k, 0) + 1
            row = {"tx": tx, "rx": rx, "vlan": v, "expect": it["expect"], "sent": sent, "arrived": same, "untagged": untagged,
                   "elsewhere": [{"port": p, "as": t, "count": n} for (p, t), n in sorted(moved.items())],
                   "back": [{"port": p, "as": t, "count": n} for (p, t), n in sorted(back.items())]}
            name = "%s, port %d → %d" % (_vname(v), tx, rx)
            leaked = [e for e in row["elsewhere"] + row["back"] if e["as"] != _tag_text(want)]
            if it["expect"] == "block":
                through = same + untagged + sum(e["count"] for e in row["elsewhere"] + row["back"])
                if through:
                    seen = ["%d at port %d (%s)" % (n, rx, _tag_text(want)) for n in [same] if n] + \
                           ["%d at port %d (untagged)" % (untagged, rx)] * bool(untagged) + \
                           ["%d at port %d (%s)" % (e["count"], e["port"], e["as"]) for e in row["elsewhere"] + row["back"]]
                    row.update(status="fail", text="Must not get through, but %d of %d frames did: %s" % (through, sent, ", ".join(seen)))
                else:
                    row.update(status="pass", text="Blocked, as it should be")
            else:
                if leaked:
                    row.update(status="fail", text="Leaked: frames sent in %s came out %s" % (
                        _tag_text(want), ", ".join("%s at port %d (%d)" % (e["as"], e["port"], e["count"]) for e in leaked)))
                elif same >= sent:
                    row.update(status="pass", text="Gets through in the same VLAN" if v else "Gets through untagged")
                elif untagged and same + untagged >= sent:
                    row.update(status="warn", text="Gets through, but arrives untagged: it is the native VLAN of the other switch port, "
                                                   "or that port is an access port")
                elif same + untagged == 0:
                    row.update(status="fail", text="Does not get through: is %s allowed on both switch ports (the trunk's allowed VLANs)?"
                                                   % ("the VLAN" if v else "untagged traffic"))
                else:
                    row.update(status="warn", text="Only %d of %d frames got through, even at a low rate" % (same + untagged, sent))
                if row["back"] and row["status"] != "fail":
                    row.update(status="warn", text=row["text"] + "; %d came back on the sending port (a loop?)" % sum(e["count"] for e in row["back"]))
            if row["status"] != "pass":
                problems.append({"status": row["status"], "title": name, "text": row["text"]})
            rows.append(row)
    hops = []
    if hop:
        native, target = hop
        for tx, rx in dirs:
            arr = [(p, tags) for p, tags, kind in got.get((tx, len(items)), []) if kind == HOP]
            hopped = sum(1 for p, tags in arr if tags == [target])
            h = {"tx": tx, "rx": rx, "native": native, "target": target, "sent": per_frame, "hopped": hopped,
                 "arrived": [{"port": p, "as": _tag_text(tags)} for p, tags in arr]}
            if hopped:
                h.update(status="fail", text="VLAN hopping works: %d of %d reached VLAN %d" % (hopped, per_frame, target))
                problems.append({"status": "fail", "title": "VLAN hopping works, port %d → %d" % (tx, rx),
                                 "text": "%d of %d double-tagged frames reached VLAN %d: the switch removed the outer tag (VLAN %d) and forwarded "
                                         "the frame in VLAN %d. Do not use the native VLAN for users, or tag the native VLAN on trunks."
                                         % (hopped, per_frame, target, native, target)})
            elif arr:
                h.update(status="pass", text="Did not reach VLAN %d (arrived %s)" % (target, ", ".join(sorted({a["as"] for a in h["arrived"]}))))
            else:
                h.update(status="pass", text="Did not reach VLAN %d: dropped" % target)
            hops.append(h)
    for o in other.values():
        o["ports"] = sorted(o["ports"])
    by_vlan = {}
    for r in rows:
        by_vlan.setdefault((r["vlan"], r["expect"]), []).append(r)
    leaks = sum(1 for rs in by_vlan.values() if any(r["text"].startswith("Leaked") for r in rs))
    blocked_through = sum(1 for (v, e), rs in by_vlan.items() if e == "block" and any(r["status"] == "fail" for r in rs))
    allowed_ok = sum(1 for (v, e), rs in by_vlan.items() if e == "pass" and all(r["status"] != "fail" and r["text"].startswith("Gets through") for r in rs))
    allowed = sum(1 for (v, e) in by_vlan if e == "pass")
    blocked = sum(1 for (v, e) in by_vlan if e == "block")
    st = "fail" if any(x["status"] == "fail" for x in problems) else "warn" if problems else "pass"
    return {"status": st, "rows": rows, "hop": hops, "other": sorted(other.values(), key=lambda o: -o["count"]), "problems": problems,
            "leaks": leaks, "blocked_through": blocked_through, "allowed_ok": allowed_ok, "allowed": allowed, "blocked": blocked}
