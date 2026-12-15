"""
GTP-U test (mobile user plane): test packets inside GTP-U tunnels, as between the radio side (gNB / eNB) and
the core (UPF / S-GW / P-GW) on the N3 or S1-U interface.

The first port of a pair plays the radio side ("uplink" is from it), the second the core side.

- setup "transport": both ports speak GTP-U. The device under test sits on the path between them (a router,
  firewall, transport network, SecGW without crypto ...) and forwards the tunnels as they are. Uplink packets
  go from the first port's address to the second's, downlink back; TRex measures delay as usual.
- setup "upf": the device under test is the UPF. Uplink: GTP-U from the first port to the UPF's N3 address; the
  UPF takes the tunnel header off and sends the inner packet to the second port (N6). Downlink: plain packets
  from the second port to the UE addresses; the UPF puts them into tunnels to the first port. The UPF needs a
  session for every tunnel (set up on the core or the UPF beforehand): TRex speaks no PFCP. Delay cannot be
  measured, because TRex marks the outermost header, which the UPF adds or removes.

Every tunnel has its own TEID and UE address (TEID n <-> UE address n); the TRex field engine counts both up
in step, packet by packet, so the traffic spreads evenly over all tunnels.
"""
import ipaddress
import math
import struct

GTP_PORT = 2152
OVERHEAD = 36                 # outer IPv4 (20) + UDP (8) + GTP-U header (8)
SETUPS = ("transport", "upf")
SIZES = [128, 256, 512, 1024, 1518]
MAX_TUNNELS = 16000000
SCALE_START = 1000
SCALE_FACTOR = 4
SCALE_CLOSE = 1.25            # the narrowing-in stops when the last good and first bad count are this close
SCALE_NARROW = 4              # at most this many narrowing steps
DEFAULTS = {"setup": "transport", "tunnels": 1000, "teid": 1, "dl_teid": 0x80000001, "ue": "10.45.0.1",
            "upf": "", "server": "", "spread": False}


def header(teid, inner_len):
    """The 8-byte GTP-U header of a G-PDU: version 1, protocol type GTP, no optional fields."""
    return struct.pack("!BBHI", 0x30, 0xFF, inner_len, teid)


def offsets(ntags):
    """Byte offsets in a GTP-U frame with ntags VLAN tags."""
    o = 14 + 4 * ntags
    return {"outer": o, "outer_sport": o + 20, "teid": o + 32, "inner": o + 36, "inner_src": o + 48, "inner_dst": o + 52,
            "plain_dst": o + 16}


def _int(v, what, lo, hi):
    try:
        n = int(str(v).strip(), 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        raise ValueError("%s must be a whole number" % what)
    if not lo <= n <= hi:
        raise ValueError("%s must be between %s and %s" % (what, format(lo, ","), format(hi, ",")))
    return n


def _ipv4(v, what, required=False):
    v = str(v or "").strip()
    if not v:
        if required:
            raise ValueError("Fill in %s" % what)
        return ""
    try:
        a = ipaddress.IPv4Address(v)
    except ValueError:
        raise ValueError("%s must be an IPv4 address (got %s)" % (what, v))
    if a.is_multicast or a.is_unspecified or str(a) == "255.255.255.255":
        raise ValueError("%s cannot be %s" % (what, v))
    return str(a)


def settings(prm, max_tunnels=None):
    """The tunnel settings of a GTP-U test from the request; raises ValueError with a message for the user."""
    g = dict(DEFAULTS)
    setup = prm.get("setup", g["setup"])
    if setup not in SETUPS:
        raise ValueError("Choose where the device under test sits (transport or UPF)")
    tunnels = _int(prm.get("tunnels", g["tunnels"]), "Number of tunnels", 1, MAX_TUNNELS)
    top = max(tunnels, max_tunnels or 0)
    teid = _int(prm.get("teid", g["teid"]), "First uplink TEID", 1, 0xFFFFFFFF)
    if teid + top - 1 > 0xFFFFFFFF:
        raise ValueError("The uplink TEIDs run past 4294967295: lower the first TEID or the number of tunnels")
    dl = _int(prm.get("dl_teid", g["dl_teid"]), "First downlink TEID", 1, 0xFFFFFFFF)
    if setup == "transport" and dl + top - 1 > 0xFFFFFFFF:
        raise ValueError("The downlink TEIDs run past 4294967295: lower the first downlink TEID")
    if setup == "transport" and dl < teid + top and teid < dl + top:
        raise ValueError("The uplink and downlink TEIDs overlap: move the first downlink TEID")
    ue = _ipv4(prm.get("ue", g["ue"]), "The first UE address", required=True)
    if int(ipaddress.IPv4Address(ue)) + top - 1 > 0xFFFFFFFF:
        raise ValueError("The UE addresses run past 255.255.255.255")
    upf = _ipv4(prm.get("upf"), "The UPF's N3 address", required=setup == "upf")
    server = _ipv4(prm.get("server"), "The server address")
    return {"setup": setup, "tunnels": tunnels, "teid": teid, "dl_teid": dl, "ue": ue,
            "upf": upf if setup == "upf" else "", "server": server, "spread": bool(prm.get("spread"))}


def ue_range(g, n=None):
    n = g["tunnels"] if n is None else n
    first = ipaddress.IPv4Address(g["ue"])
    return "%s–%s" % (first, first + (n - 1))


def teid_range(first, n):
    return "%d–%d (0x%08X–0x%08X)" % (first, first + n - 1, first, first + n - 1)


def scale_counts(top, start=SCALE_START):
    """Tunnel counts to try: start, then 4 times more each step, up to top."""
    out, n = [], min(start, top)
    while True:
        out.append(n)
        if n >= top:
            return out
        n = min(top, n * SCALE_FACTOR)


def round_count(x):
    """A tunnel count rounded to 2 significant digits (75,000 rather than 74,833)."""
    x = int(x)
    if x < 100:
        return max(1, x)
    p = 10 ** (len(str(x)) - 2)
    return int(round(x / p) * p)


def between(lo, hi):
    """The next count to try between a good one (lo) and a bad one (hi), or None when they are close enough."""
    if not lo or hi / float(lo) <= SCALE_CLOSE:
        return None
    mid = round_count(math.sqrt(lo * hi))
    return mid if lo < mid < hi else None


def scale_steps_max(top):
    return len(scale_counts(top)) + SCALE_NARROW


# ------------------------------------------------------------------ realistic traffic (TCP / UDP connections) inside GTP-U
# TRex's ASTF tunnel mode: every client address is a subscriber (UE) with its own uplink tunnel. "transport": TRex is both
# tunnel ends (loopback), the device on the path only sees GTP-U; "upf": uplink tunnels to the UPF's N3 address, the server
# side sees plain packets (N6). Needs TRex in software mode with TSO off (its own engine mode, "astfgtp").
CONN_MAX_TUNNELS = 1000000
CONN_MSS = (536, 1460, 1400)           # inner TCP MSS: lowest, highest, default (1400: inner 1440 B, 1476 B on the N3 link)


def conn_settings(prm):
    """The tunnel settings of realistic traffic inside GTP-U; raises ValueError with a message for the user."""
    setup = prm.get("setup", DEFAULTS["setup"])
    if setup not in SETUPS:
        raise ValueError("Choose where the device under test sits (transport or UPF)")
    tunnels = _int(prm.get("tunnels", DEFAULTS["tunnels"]), "Number of subscribers", 1, CONN_MAX_TUNNELS)
    teid = _int(prm.get("teid", DEFAULTS["teid"]), "First uplink TEID", 1, 0xFFFFFFFF)
    if teid + tunnels - 1 > 0xFFFFFFFF:
        raise ValueError("The uplink TEIDs run past 4294967295: lower the first TEID or the number of subscribers")
    ue = _ipv4(prm.get("ue", DEFAULTS["ue"]), "The first UE address", required=True)
    if int(ipaddress.IPv4Address(ue)) + tunnels - 1 > 0xFFFFFFFF:
        raise ValueError("The UE addresses run past 255.255.255.255")
    upf = _ipv4(prm.get("upf"), "The UPF's N3 address", required=setup == "upf")
    mss = _int(prm.get("mss", CONN_MSS[2]), "Inner TCP MSS", CONN_MSS[0], CONN_MSS[1])
    return {"setup": setup, "tunnels": tunnels, "teid": teid, "ue": ue, "upf": upf if setup == "upf" else "", "mss": mss}


def conn_contexts(g, pairs, addr_of):
    """TRex tunnel contexts, one per pair: the pair's UE range (shifted by 1.0.0.0 per pair, as TRex shifts the client
    range), TEIDs continuing from pair to pair. addr_of(port) -> the port's IPv4 address."""
    out = []
    first = int(ipaddress.IPv4Address(g["ue"]))
    for i, k in enumerate(pairs):
        lo = first + (k << 24)
        if lo + g["tunnels"] - 1 > 0xFFFFFFFF:
            raise ValueError("Pair %d's UE addresses run past 255.255.255.255: use a lower first UE address" % k)
        teid = g["teid"] + i * g["tunnels"]
        if teid + g["tunnels"] - 1 > 0xFFFFFFFF:
            raise ValueError("The uplink TEIDs of pair %d run past 4294967295: lower the first TEID" % k)
        out.append({"pair": k, "src_start": str(ipaddress.IPv4Address(lo)), "src_end": str(ipaddress.IPv4Address(lo + g["tunnels"] - 1)),
                    "initial_teid": teid, "teid_jump": 1, "sport": GTP_PORT, "version": 4, "tunnel_type": 1,
                    "src_ip": addr_of(2 * k), "dst_ip": g["upf"] or addr_of(2 * k + 1), "activate": True})
    return out
