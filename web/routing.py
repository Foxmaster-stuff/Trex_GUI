"""
Routing tests with TRex's built-in BIRD: the tester talks BGP or OSPF to the router under test, announces many
prefixes, and sends traffic to one address in every prefix. What arrives says which routes the router really
forwards (installed in its forwarding table, not only learned), and how fast.

  scale      announce 1,000, 10,000, ... prefixes, one step at a time: how long until traffic reaches every
             prefix, and the most the router forwards. A step that never gets there shows how many it took
             (the share of traffic that arrives x the prefixes).
  converge   a primary and a backup BIRD peer announce the same prefixes; the router prefers the primary.
             Then the primary withdraws its routes, closes the session, or goes silent (the router only notices
             when its hold / dead timer runs out); traffic lost until the backup carries everything = the
             convergence time. Then the primary comes back.

Topology: the first port of the pair sends the traffic (L3, the router as gateway); on the second port BIRD gets its
own address(es) next to the port's own one, in a namespace TRex keeps for it ("bird node").

This module is pure: settings, the BIRD configuration text, prefix arithmetic and reading the measurements.
The TRex / BIRD side is in routetest.py.
"""
import ipaddress
import re

PROTOCOLS = ("bgp", "ospf")
TESTS = ("scale", "converge")
EVENTS = ("withdraw", "close", "silent")
EVENT_TEXT = {"withdraw": "the primary withdraws its routes", "close": "the primary closes its session",
              "silent": "the primary goes silent (only the hold / dead timer notices)"}
SCALE_STEPS = (1000, 10000, 50000, 100000, 200000, 500000, 1000000, 2000000)
MAX_ROUTES = 2000000
FULL = 0.9999                 # share of traffic that counts as "every prefix reached"
EMPTY = 0.0001                # ... and as "no prefix left"
STEADY = 3                    # seconds the share must stay there
NODE_MACS = ("02:00:00:52:54:01", "02:00:00:52:54:02")       # primary, backup
DEFAULTS = {"protocol": "bgp", "test": "scale", "prefix": "20.0.0.0/24", "max_routes": 100000, "routes": 10000,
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


def _ip(v, what):
    try:
        return ipaddress.IPv4Address(str(v).strip())
    except ValueError:
        raise ValueError("%s must be an IPv4 address (got \"%s\")" % (what, v))


def settings(prm, side_ip, side_gw, src_ip, src_gw=None):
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
    try:
        pf = ipaddress.IPv4Network(str(prm.get("prefix", DEFAULTS["prefix"])).strip(), strict=True)
    except ValueError:
        raise ValueError("The first prefix must look like 20.0.0.0/24, with nothing set after the prefix length")
    if not 8 <= pf.prefixlen <= 30:
        raise ValueError("The prefixes must be /8 to /30")
    g["prefix"], g["plen"] = str(pf.network_address), pf.prefixlen
    if g["test"] == "scale":
        g["max_routes"] = _int(prm, "max_routes", 1000, MAX_ROUTES, "The most routes to announce")
        g["steps"] = scale_steps(g["max_routes"])
        n = g["max_routes"]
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
        raise ValueError("%s prefixes of /%d from %s run past 223.255.255.255: choose a lower first prefix or a longer prefix length"
                         % ("{:,}".format(n), g["plen"], g["prefix"]))
    span = ipaddress.IPv4Network("%s/%d" % (g["prefix"], g["plen"]))
    first, end = int(span.network_address), int(ipaddress.IPv4Address(last)) + span.num_addresses - 1
    for a, what in ((side_ip, "the routing port"), (src_ip, "the traffic port"), (g["neighbor"], "the router")):
        if a and first <= int(ipaddress.IPv4Address(a)) <= end:
            raise ValueError("The announced prefixes (%s/%d to %s/%d) include %s's address %s" % (g["prefix"], g["plen"], last, g["plen"], what, a))
    g["wait"] = _int(prm, "wait", 10, 3600, "The longest wait per step")
    g["size"] = _int(prm, "size", 64, 1518, "The packet size")
    g["pps"] = _int(prm, "pps", 0, 20000000, "Packets per second")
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


def _host(addr, net, used, what, side):
    a = ipaddress.IPv4Address(addr)
    if a not in net or a in (net.network_address, net.broadcast_address):
        raise ValueError("%s %s is not a host address in the %s port's network %s" % (what, a, side, net))
    if addr in used:
        raise ValueError("%s %s is already %s" % (what, a, used[addr]))


def scale_steps(top):
    return [s for s in SCALE_STEPS if s < top] + [top]


def last_prefix(g, n):
    """The n-th prefix's network address, or None if it would pass 223.255.255.255."""
    step = 1 << (32 - g["plen"])
    v = int(ipaddress.IPv4Address(g["prefix"])) + (n - 1) * step
    return str(ipaddress.IPv4Address(v)) if v + step - 1 <= int(ipaddress.IPv4Address("223.255.255.255")) else None


def targets(g, n):
    """The traffic's destination range: one address in every prefix (.1 of a /24). -> (first, last, step) as ints"""
    step = 1 << (32 - g["plen"])
    first = int(ipaddress.IPv4Address(g["prefix"])) + 1
    return first, first + (n - 1) * step, step


def routes_text(g, n, via="blackhole"):
    """BIRD static routes for the first n prefixes."""
    step, base, out = 1 << (32 - g["plen"]), int(ipaddress.IPv4Address(g["prefix"])), []
    for i in range(n):
        out.append("    route %s/%d %s;" % (ipaddress.IPv4Address(base + i * step), g["plen"], via))
    return "\n".join(out)


def bird_config(g, n, primary="up", backup=None):
    """The whole BIRD configuration. n: prefixes announced; primary / backup: "up" (announcing), "withdrawn"
    (session up, nothing announced), "closed" (protocol removed: BGP sends a Cease, OSPF flushes its LSAs)
    or None (not configured)."""
    out = ["router id %s;" % g["node"], "protocol device { scan time 1; }", ""]
    out += ["protocol static tester_routes {", "    ipv4;", routes_text(g, n) if n else "", "}", ""]
    for who, state, addr, nb in (("primary", primary, g["node"], g["neighbor"]), ("backup", backup, g.get("backup"), g.get("backup_neighbor"))):
        if state in (None, "closed"):
            continue
        if state == "withdrawn":
            export = "none"
        elif who == "backup":                                    # the router must prefer the primary
            export = ('filter { if proto != "tester_routes" then reject; %s accept; }'
                      % ("bgp_path.prepend(%d); bgp_path.prepend(%d); bgp_path.prepend(%d);" % ((g.get("local_as"),) * 3)
                         if g["protocol"] == "bgp" else "ospf_metric2 = 20000;"))
        else:
            export = ('filter { if proto != "tester_routes" then reject; %s accept; }'
                      % ("" if g["protocol"] == "bgp" else "ospf_metric2 = 10000;"))
        if g["protocol"] == "bgp":
            out += ["protocol bgp trex_%s {" % who,
                    "    local %s as %d;" % (addr, g["local_as"]),
                    "    neighbor %s as %d;" % (nb, g["peer_as"]),
                    "    hold time %d; keepalive time %d; connect retry time 5; error wait time 1, 10;" % (g["hold"], max(1, g["hold"] // 3)),
                    ("    password \"%s\";" % g["password"]) if g.get("password") else "",
                    "    ipv4 { import none; export %s; next hop self; };" % export, "}", ""]
        else:
            out += ["protocol ospf v2 trex_%s {" % who,
                    "    router id %s;" % addr,
                    "    ipv4 { import none; export %s; };" % export,
                    "    area %s {" % g["area"],
                    "        interface %s/32 { type %s; hello %d; dead %d; cost %d; };" % (
                        addr, "pointopoint" if g["net_type"] == "ptp" else "broadcast", g["hello"], g["dead"], g["cost"]),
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


def default_pps(n):
    """Enough packets per second to reach every prefix about once a second, at least 10,000."""
    return max(10000, min(2000000, n))
