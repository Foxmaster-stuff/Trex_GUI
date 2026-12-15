"""
Routing tests with TRex's built-in BIRD: the tester talks BGP or OSPF to the router under test, announces many
prefixes, and sends traffic to one address in every prefix. What arrives says which routes the router really
forwards (installed in its forwarding table, not only learned), and how fast.

  scale      announce 1,000, 10,000, ... prefixes, one step at a time: how long until traffic reaches every
             prefix, and the most the router forwards. A step that never gets there shows how many it took
             (the share of traffic that arrives x the prefixes).
  converge   a primary and a backup BIRD peer announce the same prefixes; the router prefers the primary.
             Then the primary withdraws its routes, closes the session, or goes silent (the router only notices
             when its hold / dead timer runs out, or BFD if it is on); traffic lost until the backup carries
             everything = the convergence time. Then the primary comes back.
  flap       stable prefixes with traffic, plus a block of other prefixes announced and withdrawn again and again:
             does the churn cost the stable routes anything, and does the session stay up?

IPv4 or IPv6 (BGP over IPv6, OSPFv3). BIRD's router ID and the bird nodes' IPv4 addresses are needed either way.

Topology: the first port of the pair sends the traffic (L3, the router as gateway); on the second port BIRD gets its
own address(es) next to the port's own one, in a namespace TRex keeps for it ("bird node").

This module is pure: settings, the BIRD configuration text, prefix arithmetic and reading the measurements.
The TRex / BIRD side is in routetest.py.
"""
import ipaddress
import re

PROTOCOLS = ("bgp", "ospf")
TESTS = ("scale", "converge", "flap")
EVENTS = ("withdraw", "close", "silent")
EVENT_TEXT = {"withdraw": "the primary withdraws its routes", "close": "the primary closes its session",
              "silent": "the primary goes silent (only the hold / dead timer notices)"}
SCALE_STEPS = (1000, 10000, 50000, 100000, 200000, 500000, 1000000, 2000000)
MAX_ROUTES = 2000000
FULL = 0.9999                 # share of traffic that counts as "every prefix reached"
EMPTY = 0.0001                # ... and as "no prefix left"
STEADY = 3                    # seconds the share must stay there
NODE_MACS = ("02:00:00:52:54:01", "02:00:00:52:54:02")       # primary, backup
PREFIX6 = "2001:db8:1000::/64"
BFD_PPS = 100000              # with BFD the ports stay in full service mode: every received packet also goes to software
DEFAULTS = {"protocol": "bgp", "test": "scale", "prefix": "20.0.0.0/24", "subnet6": 64, "bfd_ms": 100, "bfd_mult": 3,
            "flap_routes": 1000, "flap_period": 10, "duration": 120, "max_routes": 100000, "routes": 10000,
            "local_as": 65001, "peer_as": 65000, "hold": 9, "area": "0.0.0.0", "hello": 10, "dead": 40, "cost": 10,
            "net_type": "broadcast", "subnet": 24, "wait": 120, "size": 128, "pps": 0, "events": list(EVENTS),
            "steady": 10}


def _int(prm, k, lo, hi, what):
    try:
        v = int(prm.get(k, DEFAULTS.get(k)))
    except (TypeError, ValueError):
        raise ValueError("%s must be a whole number" % what)
    if not lo <= v <= hi:
        raise ValueError("%s must be between %s and %s" % (what, "{:,}".format(lo), "{:,}".format(hi)))
    return v


def _ip(v, what, ver=4):
    try:
        return (ipaddress.IPv4Address if ver == 4 else ipaddress.IPv6Address)(str(v).strip())
    except ValueError:
        raise ValueError("%s must be an IPv%d address (got \"%s\")" % (what, ver, v))


def settings(prm, side_ip, side_gw, src_ip, src_gw=None, side_ip6=None, src_ip6=None):
    """Check and complete the routing parameters. side_ip / side_gw: the routing port's own address and gateway (the
    router); src_ip / src_gw: the traffic port's. The backup peer of the convergence test sits on the traffic port's
    network: two BIRD addresses in one network would answer each other's ARP, and the router's packets for one
    could arrive at the other."""
    g = {}
    g["protocol"] = str(prm.get("protocol", "bgp")).lower()
    if g["protocol"] not in PROTOCOLS:
        raise ValueError("Protocol must be BGP or OSPF")
    g["test"] = str(prm.get("test", "scale"))
    if g["test"] not in TESTS:
        raise ValueError("Unknown routing test \"%s\"" % g["test"])
    g["ipver"] = 6 if str(prm.get("ipver", 4)) == "6" else 4
    if not side_ip:
        raise ValueError("The routing port has no IPv4 address. Add one under Change port settings.")
    g["subnet"] = _int(prm, "subnet", 8, 30, "The routing port's prefix length")
    net = ipaddress.IPv4Network("%s/%d" % (side_ip, g["subnet"]), strict=False)
    own = ipaddress.IPv4Address(side_ip)
    g["node"] = str(_ip(prm.get("node") or (own + 1), "BIRD's address"))
    g["neighbor"] = str(_ip(prm.get("neighbor") or side_gw, "The router's address"))
    _host(g["node"], net, {str(own): "the port's own address", g["neighbor"]: "the router's address"}, "BIRD's address", "routing")
    if ipaddress.IPv4Address(g["neighbor"]) not in net:
        raise ValueError("The router's address %s is not in the routing port's network %s" % (g["neighbor"], net))
    if g.get("test") == "converge":
        if not src_ip:
            raise ValueError("The traffic port has no IPv4 address. Add one under Change port settings.")
        bnet = ipaddress.IPv4Network("%s/%d" % (src_ip, g["subnet"]), strict=False)
        if bnet.overlaps(net):
            raise ValueError("The two ports' networks %s and %s overlap: the backup peer needs its own network" % (bnet, net))
        g["backup"] = str(_ip(prm.get("backup") or (ipaddress.IPv4Address(src_ip) + 1), "The backup peer's address"))
        g["backup_neighbor"] = str(_ip(prm.get("backup_neighbor") or src_gw, "The router's address on the traffic port's side"))
        if ipaddress.IPv4Address(g["backup_neighbor"]) not in bnet:
            raise ValueError("The router's address %s is not in the traffic port's network %s" % (g["backup_neighbor"], bnet))
        _host(g["backup"], bnet, {src_ip: "the traffic port's own address", g["backup_neighbor"]: "the router's address"},
              "The backup peer's address", "traffic")
    g["node4"], g["backup4"] = g["node"], g.get("backup")       # BIRD's nodes always get IPv4 (and its router IDs)
    if g["ipver"] == 6:
        _v6(g, prm, side_ip6, src_ip6)
    v6 = g["ipver"] == 6
    try:
        pf = ipaddress.ip_network(str(prm.get("prefix") or (PREFIX6 if v6 else DEFAULTS["prefix"])).strip(), strict=True)
        assert pf.version == g["ipver"]
    except (ValueError, AssertionError):
        raise ValueError("The first prefix must look like %s, with nothing set after the prefix length" % (PREFIX6 if v6 else "20.0.0.0/24"))
    if v6 and not (16 <= pf.prefixlen <= 64 and pf.subnet_of(ipaddress.IPv6Network("2000::/3"))):
        raise ValueError("The IPv6 prefixes must be /16 to /64, in the global unicast range 2000::/3")
    if not v6 and not 8 <= pf.prefixlen <= 30:
        raise ValueError("The prefixes must be /8 to /30")
    g["prefix"], g["plen"] = str(pf.network_address), pf.prefixlen
    if g["test"] == "scale":
        g["max_routes"] = _int(prm, "max_routes", 1000, MAX_ROUTES, "The most routes to announce")
        g["steps"] = scale_steps(g["max_routes"])
        n = g["max_routes"]
    elif g["test"] == "flap":
        g["routes"] = _int(prm, "routes", 1, 200000, "The number of stable routes")
        g["flap_routes"] = _int(prm, "flap_routes", 1, 200000, "The number of flapping routes")
        g["flap_period"] = _int(prm, "flap_period", 2, 3600, "The flap period")
        g["duration"] = _int(prm, "duration", 10, 86400, "The test time")
        if g["duration"] < g["flap_period"]:
            raise ValueError("The test time must be at least one flap period")
        n = g["routes"] + g["flap_routes"]
    else:
        g["routes"] = _int(prm, "routes", 1, MAX_ROUTES, "The number of routes")
        ev = prm.get("events", DEFAULTS["events"])
        ev = [e for e in EVENTS if e in (ev if isinstance(ev, (list, tuple)) else [ev])]
        if not ev:
            raise ValueError("Choose at least one failure to test")
        g["events"] = ev
        g["steady"] = _int(prm, "steady", 3, 600, "The time before each failure")
        n = g["routes"]
    last = last_prefix(g, n)
    if last is None:
        raise ValueError("%s prefixes of /%d from %s run past %s: choose a lower first prefix or a longer prefix length"
                         % ("{:,}".format(n), g["plen"], g["prefix"], "3fff:ffff:ffff:ffff::" if v6 else "223.255.255.255"))
    span = ipaddress.ip_network("%s/%d" % (g["prefix"], g["plen"]))
    first, end = int(span.network_address), int(ipaddress.ip_address(last)) + span.num_addresses - 1
    own = ((side_ip6, "the routing port"), (src_ip6, "the traffic port")) if v6 else ((side_ip, "the routing port"), (src_ip, "the traffic port"))
    for a, what in own + ((g["neighbor"], "the router"),):
        if a and first <= int(ipaddress.ip_address(a)) <= end:
            raise ValueError("The announced prefixes (%s/%d to %s/%d) include %s's address %s" % (g["prefix"], g["plen"], last, g["plen"], what, a))
    g["wait"] = _int(prm, "wait", 10, 3600, "The longest wait per step")
    g["size"] = _int(prm, "size", 64, 1518, "The packet size")
    g["pps"] = _int(prm, "pps", 0, 20000000, "Packets per second")
    g["bfd"] = g["test"] == "converge" and prm.get("bfd") in (True, 1, "1", "true", "on")
    if g["bfd"]:
        g["bfd_ms"] = _int(prm, "bfd_ms", 10, 10000, "The BFD interval")
        g["bfd_mult"] = _int(prm, "bfd_mult", 2, 255, "The BFD multiplier")
        if g["pps"] > BFD_PPS:
            raise ValueError("With BFD the traffic can be at most %s packets per second: every packet the tester receives then "
                             "also goes through software, so that BFD's packets reach BIRD" % "{:,}".format(BFD_PPS))
    if g["protocol"] == "bgp":
        g["local_as"] = _int(prm, "local_as", 1, 4294967295, "The tester's AS number")
        g["peer_as"] = _int(prm, "peer_as", 1, 4294967295, "The router's AS number")
        g["hold"] = _int(prm, "hold", 3, 65535, "The hold time")
        g["password"] = str(prm.get("password") or "")
        if re.search(r'["\\\n]', g["password"]):
            raise ValueError("The BGP password cannot contain quotes, backslashes or line breaks")
    else:
        try:
            area = prm.get("area", "0")
            g["area"] = str(ipaddress.IPv4Address(int(area))) if str(area).strip().isdigit() else str(_ip(area, "The OSPF area"))
        except ValueError:
            raise ValueError("The OSPF area must be a number or look like 0.0.0.0")
        g["hello"] = _int(prm, "hello", 1, 65535, "The hello interval")
        g["dead"] = _int(prm, "dead", 2, 65535, "The dead interval")
        if g["dead"] <= g["hello"]:
            raise ValueError("The dead interval must be longer than the hello interval")
        g["cost"] = _int(prm, "cost", 1, 65535, "The OSPF cost")
        g["net_type"] = "ptp" if prm.get("net_type") == "ptp" else "broadcast"
    return g


def _v6(g, prm, side_ip6, src_ip6):
    """IPv6: the peers' addresses (BIRD's, the router's, and for the convergence test the backup's) become IPv6;
    the IPv4 ones stay in node4 / backup4."""
    if not side_ip6:
        raise ValueError("The routing port has no IPv6 address. Add one under Change port settings.")
    g["subnet6"] = _int(prm, "subnet6", 16, 126, "The routing port's IPv6 prefix length")
    net = ipaddress.IPv6Network("%s/%d" % (side_ip6, g["subnet6"]), strict=False)
    own = ipaddress.IPv6Address(side_ip6)
    g["neighbor"] = str(_ip(prm.get("neighbor6") or (net.network_address + 1), "The router's IPv6 address", 6))
    g["node"] = str(_ip(prm.get("node6") or (own + 1), "BIRD's IPv6 address", 6))
    if ipaddress.IPv6Address(g["neighbor"]) not in net:
        raise ValueError("The router's address %s is not in the routing port's network %s" % (g["neighbor"], net))
    _host(g["node"], net, {str(own): "the port's own address", g["neighbor"]: "the router's address"}, "BIRD's address", "routing")
    if g["test"] == "converge":
        if not src_ip6:
            raise ValueError("The traffic port has no IPv6 address. Add one under Change port settings.")
        bnet = ipaddress.IPv6Network("%s/%d" % (src_ip6, g["subnet6"]), strict=False)
        if bnet.overlaps(net):
            raise ValueError("The two ports' IPv6 networks %s and %s overlap: the backup peer needs its own network" % (bnet, net))
        g["backup_neighbor"] = str(_ip(prm.get("backup_neighbor6") or (bnet.network_address + 1), "The router's IPv6 address on the traffic port's side", 6))
        g["backup"] = str(_ip(prm.get("backup6") or (ipaddress.IPv6Address(src_ip6) + 1), "The backup peer's IPv6 address", 6))
        if ipaddress.IPv6Address(g["backup_neighbor"]) not in bnet:
            raise ValueError("The router's address %s is not in the traffic port's network %s" % (g["backup_neighbor"], bnet))
        _host(g["backup"], bnet, {str(ipaddress.IPv6Address(src_ip6)): "the traffic port's own address", g["backup_neighbor"]: "the router's address"},
              "The backup peer's address", "traffic")


def _host(addr, net, used, what, side):
    a = ipaddress.ip_address(addr)
    if a not in net or (a.version == 4 and a in (net.network_address, net.broadcast_address)):
        raise ValueError("%s %s is not a host address in the %s port's network %s" % (what, a, side, net))
    if addr in used:
        raise ValueError("%s %s is already %s" % (what, a, used[addr]))


def scale_steps(top):
    return [s for s in SCALE_STEPS if s < top] + [top]


def _bits(g):
    return 128 if g.get("ipver") == 6 else 32


def last_prefix(g, n):
    """The n-th prefix's network address, or None if it would pass 223.255.255.255 (IPv6: leave 2000::/3)."""
    step = 1 << (_bits(g) - g["plen"])
    v = int(ipaddress.ip_address(g["prefix"])) + (n - 1) * step
    top = int(ipaddress.ip_address("3fff:ffff:ffff:ffff:ffff:ffff:ffff:ffff" if g.get("ipver") == 6 else "223.255.255.255"))
    return str((ipaddress.IPv6Address if g.get("ipver") == 6 else ipaddress.IPv4Address)(v)) if v + step - 1 <= top else None


def targets(g, n, skip=0):
    """The traffic's destination range: one address in each of the prefixes skip .. skip+n-1 (.1 of a /24, ::1 of an
    IPv6 prefix). -> (first, last, step) as ints. IPv6: of the address's upper 64 bits (the lower ones are 1)."""
    if g.get("ipver") == 6:
        step = 1 << (64 - g["plen"])
        first = (int(ipaddress.IPv6Address(g["prefix"])) >> 64) + skip * step
        return first, first + (n - 1) * step, step
    step = 1 << (32 - g["plen"])
    first = int(ipaddress.IPv4Address(g["prefix"])) + 1 + skip * step
    return first, first + (n - 1) * step, step


def routes_text(g, n, via="blackhole", skip=0):
    """BIRD static routes for the prefixes skip .. skip+n-1."""
    step, base, out = 1 << (_bits(g) - g["plen"]), int(ipaddress.ip_address(g["prefix"])), []
    mk = ipaddress.IPv6Address if g.get("ipver") == 6 else ipaddress.IPv4Address
    for i in range(skip, skip + n):
        out.append("    route %s/%d %s;" % (mk(base + i * step), g["plen"], via))
    return "\n".join(out)


def bird_config(g, n, primary="up", backup=None, flap=0):
    """The whole BIRD configuration. n: prefixes announced; primary / backup: "up" (announcing), "withdrawn"
    (session up, nothing announced), "closed" (protocol removed: BGP sends a Cease, OSPF flushes its LSAs)
    or None (not configured). flap: the flap test's extra prefixes, announced after the n stable ones."""
    fam = "ipv6" if g.get("ipver") == 6 else "ipv4"
    out = ["router id %s;" % g.get("node4", g["node"]), "protocol device { scan time 1; }", ""]
    out += ["protocol static tester_routes {", "    %s;" % fam, routes_text(g, n) if n else "", "}", ""]
    if flap:
        out += ["protocol static tester_flap {", "    %s;" % fam, routes_text(g, flap, skip=n), "}", ""]
    if g.get("bfd"):
        out += ["protocol bfd {", "    interface \"*\" { min rx interval %d ms; min tx interval %d ms; idle tx interval 1000 ms; multiplier %d; };"
                % (g["bfd_ms"], g["bfd_ms"], g["bfd_mult"]), "}", ""]
    ours = 'if proto != "tester_routes" && proto != "tester_flap" then reject;'
    for who, state, addr, nb, rid in (("primary", primary, g["node"], g["neighbor"], g.get("node4", g["node"])),
                                      ("backup", backup, g.get("backup"), g.get("backup_neighbor"), g.get("backup4", g.get("backup")))):
        if state in (None, "closed"):
            continue
        if state == "withdrawn":
            export = "none"
        elif who == "backup":                                    # the router must prefer the primary
            export = ('filter { %s %s accept; }'
                      % (ours, "bgp_path.prepend(%d); bgp_path.prepend(%d); bgp_path.prepend(%d);" % ((g.get("local_as"),) * 3)
                         if g["protocol"] == "bgp" else "ospf_metric2 = 20000;"))
        else:
            export = ('filter { %s %s accept; }' % (ours, "" if g["protocol"] == "bgp" else "ospf_metric2 = 10000;"))
        bfd = " bfd on;" if g.get("bfd") else ""
        if g["protocol"] == "bgp":
            out += ["protocol bgp trex_%s {" % who,
                    "    local %s as %d;" % (addr, g["local_as"]),
                    "    neighbor %s as %d;" % (nb, g["peer_as"]),
                    "    hold time %d; keepalive time %d; connect retry time 5; error wait time 1, 10;" % (g["hold"], max(1, g["hold"] // 3)),
                    ("    password \"%s\";" % g["password"]) if g.get("password") else "",
                    ("   " + bfd) if bfd else "",
                    "    %s { import none; export %s; next hop self; };" % (fam, export), "}", ""]
        else:
            out += ["protocol ospf %s trex_%s {" % ("v3" if fam == "ipv6" else "v2", who),
                    "    router id %s;" % rid,
                    "    %s { import none; export %s; };" % (fam, export),
                    "    area %s {" % g["area"],
                    # BIRD 2.0 picks interfaces by IPv4 prefix or by name only: OSPFv3 uses the node's interface name
                    "        interface %s { type %s; hello %d; dead %d; cost %d;%s };" % (
                        '"%s"' % g.get("if_" + who, "bird-*") if fam == "ipv6" else "%s/32" % addr,
                        "pointopoint" if g["net_type"] == "ptp" else "broadcast", g["hello"], g["dead"], g["cost"], bfd),
                    "    };", "}", ""]
    return "\n".join(x for x in out if x != "") + "\n"


def bgp_states(text):
    """{protocol name: (state, info)} from BIRD's "show protocols"."""
    out = {}
    for line in (text or "").splitlines():
        p = line.split()
        if len(p) >= 4 and p[1] in ("BGP", "OSPF"):
            out[p[0]] = (p[3], " ".join(p[5:]) if len(p) > 5 else "")
    return out


def share(prev, cur):
    """Share of the traffic that arrived between two (tx, rx) counter readings, or None without traffic."""
    dtx, drx = cur[0] - prev[0], cur[1] - prev[1]
    if dtx <= 0:
        return None
    return max(0.0, min(1.0, drx / float(dtx)))


def settled(samples, want, steady=STEADY):
    """samples: [(t, share)], t in seconds since the event. -> t of the first sample of the first run of `steady`
    seconds whose shares all meet `want` ("full" or "empty"), or None."""
    ok = (lambda s: s >= FULL) if want == "full" else (lambda s: s <= EMPTY)
    start = None
    for t, s in samples:
        if s is None:
            continue
        if ok(s):
            if start is None:
                start = t
            if t - start >= steady - 1e-9:
                return start
        else:
            start = None
    return None


def outage(samples, pps):
    """samples: [(t, tx, rx)] cumulative counters. -> {"lost", "ms", "full_at"}: packets lost, the same as time
    at pps (the average outage of a prefix) and when the last prefix was back (first second of steady full traffic)."""
    if len(samples) < 2:
        return {"lost": 0, "ms": 0.0, "full_at": None}
    lost = max(0, (samples[-1][1] - samples[0][1]) - (samples[-1][2] - samples[0][2]))
    sh = [(samples[i - 1][0], share(samples[i - 1][1:], samples[i][1:])) for i in range(1, len(samples))]   # from each interval's start
    first_bad = next((t for t, s in sh if s is not None and s < FULL), None)
    full = settled([(t, s) for t, s in sh if first_bad is not None and t >= first_bad], "full") if first_bad is not None else None
    return {"lost": lost, "ms": round(1000.0 * lost / pps, 1) if pps else None, "full_at": full, "hit": first_bad is not None}


def default_pps(n, bfd=False):
    """Enough packets per second to reach every prefix about once a second, at least 10,000."""
    return max(10000, min(BFD_PPS if bfd else 2000000, n))


def windows(samples, secs=1.0):
    """samples: [(t, tx, rx)] cumulative. -> [(t, share)] over consecutive windows of at least `secs`."""
    out, i = [], 0
    for j in range(1, len(samples)):
        if samples[j][0] - samples[i][0] >= secs - 1e-9 or j == len(samples) - 1:
            sh = share(samples[i][1:], samples[j][1:])
            if sh is not None:
                out.append((samples[i][0], sh))
            i = j
    return out
