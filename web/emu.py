"""
Emulated clients (TRex EMU): many simulated hosts behind one port, each with its own MAC address, to test what a
device does for its clients rather than how fast it forwards.

Tests (port A has the clients, port B is the far side):

- dhcp: N clients ask for an address (the device's DHCP server, or its relay to a server): IPv4 by DHCP, IPv6 by
  DHCPv6 or by SLAAC (router advertisements), or both (dual stack: DHCP and DHCPv6). Measures how many got one, how
  fast, whether they are all different, and the gateway (IPv6: the router) they were given; then (optional) sends
  traffic from port B to every leased address, so the device must find each client (ARP / neighbour discovery).
  The clients can sit in VLANs of their own (one per subscriber, or spread over a range; QinQ with an outer S-VLAN),
  and can put option 82 (circuit ID, remote ID) in their DHCP requests, as an access node in front of them would.
- neigh: N hosts with fixed addresses (IPv4: ARP, IPv6: neighbour discovery) behind the device, more and more of them:
  port B sends to every host, the device has to learn each one's MAC address. Finds how many neighbours it can hold
  (the first step with loss after the warm-up).
- mcast: the clients join N multicast groups (IGMPv2/v3, or MLDv1/v2 for IPv6); port B sends to every group and to as
  many groups that nobody joined. Every joined group must arrive, no unjoined one may (snooping or multicast routing),
  and after the clients leave the groups must stop.

TRex runs in its own mode for these (trex-emu.service: stateless TRex in software mode with the EMU channel, and the
EMU server). Packets are built and read as bytes here (the tests run without scapy).
"""
import ipaddress
import struct

import nat64

TESTS = ("dhcp", "neigh", "mcast")
NAME = {"dhcp": "Addresses for clients (DHCP, DHCPv6, SLAAC)", "neigh": "Neighbour table (ARP / ND)", "mcast": "Multicast joins (IGMP / MLD)"}
MAC_BASE = 0x02454D000000                 # 02:45:4D:00:00:00 ("EM"), client k: + k
MAX_CLIENTS = 65536
BATCH = 250                               # clients per EMU call
INFO_BATCH = 1000                         # clients per information request
SCALE_START, SCALE_FACTOR = 500, 2        # neighbour steps: 500, 1000, 2000 ... up to the most asked
MARK = b"EMU\x01"
COMP = nat64.COMP                         # host k's packets carry COMP - k (IPv6: keeps the UDP checksum right)
SPORT, DPORT = 1025, 5001
MC_PER_GROUP = 3                          # multicast check: packets per group
MC_PPS = 2000
MC_UNJOINED_MAX = 100                     # groups nobody joined that are sent to as well (at most)
DEFAULTS = {"test": "dhcp", "ipver": 4, "clients": 100, "rate": 200, "wait": 60, "reach": True, "hosts": 4000,
            "pps": 10000, "warm": 5, "trial": 10, "groups": 50, "version": 2, "leave": True, "leave_wait": 5,
            "addr": "4", "o82": False, "circuit": "trex/{vlan}/{n}", "remote": "", "vendor": "", "vlans": 0,
            "vlan_first": 100, "svlan": 0}
ADDRS = {"4": "IPv4 (DHCP)", "6": "IPv6 (DHCPv6)", "slaac": "IPv6 (SLAAC)", "dual": "Dual stack (DHCP and DHCPv6)"}
FAMS = {"4": (4,), "6": (6,), "slaac": (6,), "dual": (4, 6)}
MAX_VLAN = 4094
TEMPLATE_KEYS = ("n", "vlan", "mac")


def _int(prm, k, lo, hi, what):
    try:
        v = int(prm.get(k, DEFAULTS[k]))
    except (TypeError, ValueError):
        raise ValueError("%s must be a whole number" % what)
    if not lo <= v <= hi:
        raise ValueError("%s must be between %s and %s" % (what, format(lo, ","), format(hi, ",")))
    return v


def _bool(prm, k):
    v = prm.get(k, DEFAULTS[k])
    return v not in (False, 0, "0", "false", "no", "off", None, "")


def settings(prm, a_ip=None, a_ip6=None):
    """The test's settings, checked. a_ip / a_ip6: port A's own addresses (the hosts start right after)."""
    test = str(prm.get("test", DEFAULTS["test"]))
    if test not in TESTS:
        raise ValueError("Unknown emulated-client test '%s'" % test)
    ipver = 4 if test == "dhcp" else _int(prm, "ipver", 4, 6, "The IP version")
    if ipver not in (4, 6):
        raise ValueError("The IP version must be 4 or 6")
    g = {"test": test, "ipver": ipver}
    if test == "dhcp":
        g["addr"] = str(prm.get("addr") or DEFAULTS["addr"])
        if g["addr"] not in ADDRS:
            raise ValueError("Unknown address type '%s'" % g["addr"])
        g["fams"] = list(FAMS[g["addr"]])
        g["ipver"] = g["fams"][0] if len(g["fams"]) == 1 else 4
        g["clients"] = _int(prm, "clients", 1, MAX_CLIENTS, "The number of clients")
        g["rate"] = _int(prm, "rate", 0, 100000, "The clients started per second (0: all at once)")
        g["wait"] = _int(prm, "wait", 5, 3600, "The time to wait for addresses (seconds)")
        g["reach"] = _bool(prm, "reach")
        if g["reach"]:
            g["pps"] = _int(prm, "pps", 10, 1000000, "The traffic rate (packets/s)")
            g["trial"] = _int(prm, "trial", 2, 600, "The traffic time (seconds)")
        g["vlans"] = _int(prm, "vlans", 0, MAX_VLAN, "The number of client VLANs")
        if g["vlans"]:
            if g["vlans"] > g["clients"]:
                raise ValueError("More VLANs (%s) than clients (%s): every VLAN needs a client" % (format(g["vlans"], ","), format(g["clients"], ",")))
            g["vlan_first"] = _int(prm, "vlan_first", 1, MAX_VLAN, "The first client VLAN")
            if g["vlan_first"] + g["vlans"] - 1 > MAX_VLAN:
                raise ValueError("%s VLANs from %d go past VLAN %d" % (format(g["vlans"], ","), g["vlan_first"], MAX_VLAN))
            g["svlan"] = _int(prm, "svlan", 0, MAX_VLAN, "The outer VLAN (S-VLAN)")
        if 4 in g["fams"]:
            g["o82"] = _bool(prm, "o82")
            if g["o82"]:
                g["circuit"] = _template(prm, "circuit", "The circuit ID")
                g["remote"] = _template(prm, "remote", "The remote ID")
                if not g["circuit"] and not g["remote"]:
                    raise ValueError("Option 82 needs a circuit ID or a remote ID")
                big = opt82(g, MAX_CLIENTS - 1, MAX_VLAN)
                if len(big) - 2 > 255:
                    raise ValueError("Option 82 gets too long (%d bytes, at most 255): shorten the circuit or remote ID" % (len(big) - 2))
            g["vendor"] = str(prm.get("vendor") or "").strip()
            if len(g["vendor"].encode()) > 255:
                raise ValueError("The vendor class (option 60) is at most 255 bytes")
    elif test == "neigh":
        g["hosts"] = _int(prm, "hosts", 1, MAX_CLIENTS, "The most hosts")
        g["pps"] = _int(prm, "pps", 10, 1000000, "The traffic rate (packets/s)")
        g["warm"] = _int(prm, "warm", 1, 120, "The warm-up time (seconds)")
        g["trial"] = _int(prm, "trial", 2, 600, "The time each step is measured (seconds)")
        own = a_ip6 if ipver == 6 else a_ip
        first = str(prm.get("first") or "").strip()
        if not first:
            if not own:
                raise ValueError("Give port A an IPv%d address under Change port settings, or the first host address" % ipver)
            first = str(ipaddress.ip_address(own) + 1)
        try:
            fa = ipaddress.ip_address(first)
        except ValueError:
            raise ValueError("The first host address is not an address: %s" % first)
        if fa.version != ipver:
            raise ValueError("The first host address must be an IPv%d address" % ipver)
        top = int(fa) + g["hosts"] - 1
        if top >= (1 << (32 if ipver == 4 else 128)) or (ipver == 6 and (int(fa) & 0xFFFFFFFF) + g["hosts"] - 1 > 0xFFFFFFFF):
            raise ValueError("%s hosts from %s go past the end of the address space" % (format(g["hosts"], ","), first))
        if own and int(fa) <= int(ipaddress.ip_address(own)) <= top:
            raise ValueError("The host addresses include port A's own address %s: start after it" % own)
        g["first"] = str(fa)
        g["counts"] = scale_counts(g["hosts"])
    else:
        g["groups"] = _int(prm, "groups", 1, 4000, "The number of groups")
        g["version"] = _int(prm, "version", 1, 3, "The IGMP / MLD version")
        if ipver == 4 and g["version"] not in (2, 3):
            raise ValueError("The IGMP version must be 2 or 3")
        if ipver == 6 and g["version"] not in (1, 2):
            raise ValueError("The MLD version must be 1 or 2")
        g["leave"] = _bool(prm, "leave")
        g["leave_wait"] = _int(prm, "leave_wait", 1, 300, "The time to wait after leaving (seconds)")
        first = str(prm.get("first") or ("239.1.1.1" if ipver == 4 else "ff3e::1:1")).strip()
        try:
            fa = ipaddress.ip_address(first)
        except ValueError:
            raise ValueError("The first group is not an address: %s" % first)
        if fa.version != ipver or not fa.is_multicast:
            raise ValueError("The first group must be an IPv%d multicast address" % ipver)
        if ipver == 4 and int(fa) >> 24 == 224 and int(fa) & 0xFFFF00 == 0:
            raise ValueError("Groups in 224.0.0.x are link-local (never snooped or routed): start elsewhere, e.g. 239.1.1.1")
        g["unjoined"] = min(g["groups"], MC_UNJOINED_MAX)
        last = int(fa) + g["groups"] + g["unjoined"] - 1
        if not ipaddress.ip_address(last).is_multicast or (ipver == 6 and (int(fa) & 0xFFFFFFFF) + g["groups"] + g["unjoined"] > 0xFFFFFFFF):
            raise ValueError("%s groups from %s (and as many after them that nobody joins) leave the multicast range"
                             % (format(g["groups"], ","), first))
        g["first"] = str(fa)
    return g


def _template(prm, k, what):
    v = str(prm.get(k, DEFAULTS[k]) if prm.get(k) is not None else DEFAULTS[k]).strip()
    try:
        v.format(**{x: 1 for x in TEMPLATE_KEYS})
    except (KeyError, IndexError, ValueError):
        raise ValueError("%s may only use {n} (the client's number), {vlan} and {mac}: %s" % (what, v))
    if len(v.format(n=MAX_CLIENTS, vlan=MAX_VLAN, mac="02:45:4d:00:00:00").encode()) > 250:
        raise ValueError("%s is too long (at most 250 bytes)" % what)
    return v


def vlan_of(g, k):
    """Client k's own VLAN (None: the clients use port A's VLAN setting). Round robin over the VLANs."""
    return g["vlan_first"] + k % g["vlans"] if g.get("vlans") else None


def vlan_list(g):
    return [g["vlan_first"] + i for i in range(g["vlans"])] if g.get("vlans") else [None]


def client_tags(g, vlan, port_tags):
    """The VLAN tags of a client namespace, outer first."""
    if vlan is None:
        return list(port_tags)
    return [g["svlan"], vlan] if g.get("svlan") else [vlan]


def opt82(g, k, vlan=None):
    """Option 82 of client k as EMU wants it: [82, sub-options...] (no length). Circuit ID is sub-option 1,
    remote ID sub-option 2."""
    vals = {"n": k + 1, "vlan": vlan if vlan is not None else 0, "mac": mac(k)}
    out = [82]
    for sub, key in ((1, "circuit"), (2, "remote")):
        if g.get(key):
            b = list(g[key].format(**vals).encode()[:255])
            out += [sub, len(b)] + b
    return out


def dhcp_options(g, k, vlan=None):
    """Client k's extra DHCP options (Discover and Request), or None."""
    opts = []
    if g.get("vendor"):
        opts.append([60] + list(g["vendor"].encode()))
    if g.get("o82"):
        opts.append(opt82(g, k, vlan))
    return {"dis": opts, "req": opts} if opts else None


def addr_writes(first, addrs):
    """What the field engine writes to send to each address in addrs (any order: not a range) with a frame built for
    first: [(byte offset in the address, [4-byte value per address])], one entry per 4-byte word that changes (IPv6
    clients in VLANs of their own, or with SLAAC addresses, differ above the last 4 bytes)."""
    size = 4 if ipaddress.ip_address(first).version == 4 else 16
    packed = [ipaddress.ip_address(x).packed for x in [first] + list(addrs)]
    out = []
    for o in range(0, size, 4):
        words = [struct.unpack("!I", p[o:o + 4])[0] for p in packed]
        if o == size - 4 or len(set(words)) > 1:
            out.append((o, words[1:]))
    return out


def comp_list(first, addrs):
    """Payload numbers that keep the UDP checksum of a frame built for first right when the field engine writes each
    address in addrs. The checksum adds 16-bit words, so an address counts as its value modulo 65535."""
    a0 = int(ipaddress.ip_address(first))
    return [(a0 + COMP - int(ipaddress.ip_address(x))) % 0xFFFF for x in addrs]


def scale_counts(top):
    out, n = [], min(SCALE_START, top)
    while True:
        out.append(n)
        if n >= top:
            return out
        n = min(top, n * SCALE_FACTOR)


def nth(first, k):
    return str(ipaddress.ip_address(first) + k)


def mac(k):
    return ":".join("%02x" % b for b in (MAC_BASE + k).to_bytes(6, "big"))


def mac_bytes(k):
    return list((MAC_BASE + k).to_bytes(6, "big"))


def group_mac(group):
    a = ipaddress.ip_address(group).packed
    if len(a) == 4:
        return "01:00:5e:%02x:%02x:%02x" % (a[1] & 0x7F, a[2], a[3])
    return "33:33:" + ":".join("%02x" % b for b in a[12:])


def groups(g, joined=True):
    """The groups the clients join (or, joined=False, the ones sent to that nobody joined: right after them)."""
    if joined:
        return [nth(g["first"], k) for k in range(g["groups"])]
    return [nth(g["first"], g["groups"] + k) for k in range(g["unjoined"])]


def clients(g, n=None, start=0):
    """Clients k = start .. n-1 as {"mac", "ipv4", "ipv6"} (DHCP clients start without an address)."""
    n = g.get("clients", g.get("hosts", 1)) if n is None else n
    out = []
    for k in range(start, n):
        c = {"k": k, "mac": mac(k), "ipv4": "0.0.0.0", "ipv6": None, "vlan": vlan_of(g, k) if g["test"] == "dhcp" else None}
        if g["test"] == "neigh":
            if g["ipver"] == 4:
                c["ipv4"] = nth(g["first"], k)
            else:
                c["ipv6"] = nth(g["first"], k)
        out.append(c)
    return out


def eth(tags, l3, dst_mac=None, src_mac=None):
    f = nat64.eth(tags, l3)
    if dst_mac:
        f = bytes.fromhex(dst_mac.replace(":", "")) + f[6:]
    if src_mac:
        f = f[:6] + bytes.fromhex(src_mac.replace(":", "")) + f[12:]
    return f


def payload(k, size_left):
    body = MARK + struct.pack("!I", (COMP - k) & 0xFFFFFFFF)
    return body + b"\0" * max(0, size_left - len(body))


def host_frame(ipver, src, dst, size, tags=(), k=0):
    """A packet from port B to host k (dst = that host's address): UDP, its payload MARK and COMP - k.
    size: the frame size without the 4-byte FCS."""
    over = 14 + 4 * len(tags) + (40 if ipver == 6 else 20) + 8
    pl = payload(k, size - over)
    seg = nat64.udp(src, dst, SPORT, DPORT, pl)
    if ipver == 4:                                  # IPv4: no UDP checksum, so the field engine only fixes the IP header
        seg = seg[:6] + b"\0\0" + seg[8:]
        l3 = nat64.ip4(src, dst, 17, seg, ttl=64, df=False)
    else:
        l3 = nat64.ip6(src, dst, 17, seg)
    return eth(tags, l3)


def host_offsets(ipver, tags):
    """Byte offsets for the field engine: the counted address (its last 4 bytes) and the number in the payload."""
    o = 14 + 4 * tags
    if ipver == 4:
        return {"l3": o, "addr": o + 16, "dst": o + 16, "comp": o + 28 + 4}
    return {"l3": o, "addr": o + 24 + 12, "dst": o + 24, "comp": o + 48 + 4}


def mc_frame(ipver, src_ip, group, tags=(), k=0, size=128):
    l3sz = size - 14 - 4 * len(tags)
    pl = payload(k, l3sz - (40 if ipver == 6 else 20) - 8)
    seg = nat64.udp(src_ip, group, SPORT, DPORT, pl)
    l3 = nat64.ip4(src_ip, group, 17, seg, ttl=16, df=False) if ipver == 4 else nat64.ip6(src_ip, group, 17, seg, hlim=16)
    return eth(tags, l3, dst_mac=group_mac(group))


def mc_base(ipver, src_ip, first, tags=()):
    """The multicast stream's frame (to the first group; the field engine counts the groups up, see mc_offsets).
    IPv4: no UDP checksum (the address changes); IPv6: the payload number keeps it right, as for the hosts."""
    f = bytearray(mc_frame(ipver, src_ip, first, tags, 0))
    if ipver == 4:
        o = 14 + 4 * len(tags) + 20 + 6
        f[o:o + 2] = b"\0\0"
    return bytes(f)


def mc_offsets(ipver, tags):
    """Field engine offsets in mc_base: the group's last 4 bytes, the MAC's last 4 bytes, the payload number."""
    o = 14 + 4 * tags
    if ipver == 4:
        return {"l3": o, "addr": o + 16, "mac": 2, "comp": o + 28 + 4}
    return {"l3": o, "addr": o + 36, "mac": 2, "comp": o + 48 + 4}


def mc_values(g):
    """Per group in sending order (joined, then unjoined): (address's last 4 bytes, MAC's last 4 bytes, payload number)."""
    out = []
    for k, x in enumerate(groups(g, True) + groups(g, False)):
        a = int(ipaddress.ip_address(x)) & 0xFFFFFFFF
        out.append((a, (0x5E000000 | (a & 0x7FFFFF)) if g["ipver"] == 4 else a, (COMP - k) & 0xFFFFFFFF))
    return out


def dst_of(frame):
    """A captured frame -> (destination address, host/group number in the payload) or None if not a test packet."""
    d = nat64.parse(bytes(frame))
    if not d or d.get("proto") != 17 or not d.get("payload", b"").startswith(MARK) or len(d["payload"]) < 8:
        return None
    return d["dst"], (COMP - struct.unpack("!I", d["payload"][4:8])[0]) & 0xFFFFFFFF


# ------------------------------------------------------------------ verdicts
def has_addr(a):
    return bool(a) and a not in ("0.0.0.0", "::")


def dhcp_result(g, infos, timeline, fam=4):
    """infos: {"mac", "ipv4", "dg"} per client (IPv6, fam=6: {"mac", "ipv6", "router"}; 0.0.0.0 / :: = none yet),
    and "vlan" with per-client VLANs; timeline: [(seconds, leased)]. -> the result for one address family."""
    ak, gk = ("ipv4", "dg") if fam == 4 else ("ipv6", "router")
    got = [x for x in infos if has_addr(x.get(ak))]
    seen, dup = {}, []
    for x in got:
        if x[ak] in seen:
            dup.append(x[ak])
        seen.setdefault(x[ak], []).append(x["mac"])
    addrs = sorted(seen, key=lambda a: int(ipaddress.ip_address(a)))
    gws = sorted({x.get(gk) for x in got if has_addr(x.get(gk))}, key=lambda a: int(ipaddress.ip_address(a)))
    t_all = next((t for t, n in timeline if n >= g["clients"]), None)
    t_half = next((t for t, n in timeline if n >= (g["clients"] + 1) // 2), None)
    last_t = timeline[-1][0] if timeline else 0
    rate = (len(got) / t_all) if t_all else (len(got) / last_t if last_t else 0)
    res = {"fam": fam, "how": "slaac" if g.get("addr") == "slaac" else ("dhcp" if fam == 4 else "dhcpv6"),
           "clients": g["clients"], "leased": len(got), "unique": len(seen), "duplicates": sorted(set(dup)),
           "missing": g["clients"] - len(got), "first": addrs[0] if addrs else None, "last": addrs[-1] if addrs else None,
           "gateways": gws, "t_all": t_all, "t_half": t_half, "rate": round(rate, 1), "timeline": timeline}
    problems = []
    if res["missing"]:
        problems.append("%s of %s clients got no address within %d s" % (format(res["missing"], ","), format(g["clients"], ","), g["wait"]))
    if dup:
        problems.append("%d address%s given to more than one client (%s)" % (len(set(dup)), "" if len(set(dup)) == 1 else "es",
                                                                          ", ".join(sorted(set(dup))[:3])))
    if got and not gws:
        problems.append("no default gateway was given" if fam == 4 else "no router advertisement arrived (the clients have no IPv6 default router)")
    if g.get("vlans"):
        per = {}
        for x in infos:
            v = per.setdefault(x.get("vlan"), [0, 0])
            v[0] += 1
            v[1] += 1 if has_addr(x.get(ak)) else 0
        empty = sorted(v for v, (n, ok) in per.items() if v is not None and not ok)
        part = sorted(v for v, (n, ok) in per.items() if v is not None and 0 < ok < n)
        res["vlans"] = {"count": g["vlans"], "full": sum(1 for v, (n, ok) in per.items() if ok == n), "empty": len(empty),
                        "partial": len(part), "empty_list": empty[:20], "partial_list": part[:20]}
    res["problems"] = problems
    res["passed"] = not problems
    return res


def loss_pct(sent, received):
    return max(0.0, 100.0 * (sent - received) / sent) if sent else 100.0


def neigh_result(g, steps):
    ok = [s["hosts"] for s in steps if s["passed"]]
    bad = [s["hosts"] for s in steps if not s["passed"]]
    res = {"steps": steps, "max": g["hosts"], "max_ok": max(ok) if ok else None, "first_fail": min(bad) if bad else None}
    res["passed"] = bool(steps) and not bad and res["max_ok"] == g["hosts"]
    return res


def mc_tally(g, seen, phase):
    """seen: {group: packets received}. -> what arrived of the joined and of the unjoined groups."""
    j, u = groups(g, True), groups(g, False)
    got_j = [x for x in j if seen.get(x)]
    got_u = [x for x in u if seen.get(x)]
    return {"phase": phase, "joined": len(j), "joined_got": len(got_j), "joined_missing": [x for x in j if not seen.get(x)][:20],
            "unjoined": len(u), "unjoined_got": len(got_u), "unjoined_leaked": got_u[:20],
            "packets": sum(seen.get(x, 0) for x in j + u)}


def mc_result(g, join, leave):
    problems = []
    if join["joined_got"] < join["joined"]:
        problems.append("%d of %d joined groups did not arrive" % (join["joined"] - join["joined_got"], join["joined"]))
    if join["unjoined_got"]:
        problems.append("%d of %d groups nobody joined arrived anyway (flooded)" % (join["unjoined_got"], join["unjoined"]))
    if leave is not None and leave["joined_got"]:
        problems.append("%d of %d groups still arrived %d s after the clients left them" % (leave["joined_got"], leave["joined"], g["leave_wait"]))
    return {"join": join, "leave": leave, "problems": problems, "passed": not problems}


def estimate(g):
    if g["test"] == "dhcp":
        add = g["clients"] / float(g["rate"]) if g["rate"] else 2
        return int(20 + add + g["wait"] / 2.0 + g.get("vlans", 0) / 200.0 + ((g["trial"] + 5) * len(g["fams"]) if g.get("reach") else 0))
    if g["test"] == "neigh":
        return int(20 + sum(g["warm"] + g["trial"] + 4 + n / 2000.0 for n in g["counts"]))
    return int(25 + 2 * (g["groups"] + g["unjoined"]) * MC_PER_GROUP / float(MC_PPS) + (g["leave_wait"] + 6 if g["leave"] else 0))
