"""Realistic traffic: applications, ready-made mixes and per-application results (pure Python, no TRex needed).

Each application is replayed from TRex's own captures (the avl folder) by TRex's real TCP/UDP stack, so every
connection does a real handshake through the device. Every application is its own TRex "template group", so the
result says, per application, how many connections were tried, how many worked and how much data went through.

TRex tells applications apart by their destination port: two captures with the same port in one profile would clash,
so a mix moves the later ones to free ports (as TRex's own mixes do, e.g. HTTP GET on 8080).
"""

# capture -> (application, destination port in the capture, bytes per connection both ways incl. Ethernet, protocol)
# measured from TRex v3.08's avl folder
CAPS = {
    "delay_10_http_browsing_0.pcap": ("web", 80, 34573, "tcp"),
    "delay_10_http_get_0.pcap": ("webapp", 80, 38006, "tcp"),
    "delay_10_http_post_0.pcap": ("webapp", 80, 48684, "tcp"),
    "delay_10_https_0.pcap": ("https", 443, 92003, "tcp"),
    "delay_10_exchange_0.pcap": ("exchange", 5003, 10020, "tcp"),
    "delay_10_mail_pop_0.pcap": ("mail", 110, 5683, "tcp"),
    "delay_10_mail_pop_1.pcap": ("mail", 110, 101973, "tcp"),
    "delay_10_mail_pop_2.pcap": ("mail", 110, 15750, "tcp"),
    "delay_10_smtp_0.pcap": ("mail", 25, 5706, "tcp"),
    "delay_10_smtp_1.pcap": ("mail", 25, 18484, "tcp"),
    "delay_10_smtp_2.pcap": ("mail", 25, 96984, "tcp"),
    "delay_10_oracle_0.pcap": ("oracle", 1521, 57339, "tcp"),
    "delay_10_citrix_0.pcap": ("citrix", 1494, 85641, "tcp"),
    "delay_10_dns_0.pcap": ("dns", 53, 170, "udp"),
    "delay_10_sip_0.pcap": ("voice", 5060, 2695, "udp"),
    "delay_10_rtp_160k_0.pcap": ("voice", 10002, 98406, "udp"),
    "delay_10_rtp_160k_1.pcap": ("voice", 10004, 1135325, "udp"),
    "delay_10_video_call_0.pcap": ("video", 16476, 2541877, "udp"),
    "delay_10_video_call_rtp_0.pcap": ("video", 10078, 106412, "udp"),
    "delay_10_rtp_250k_0_0.pcap": ("video", 1024, 166496, "udp"),
    "delay_10_rtp_250k_1_0.pcap": ("video", 1026, 1759338, "udp"),
    "delay_10_rtsp_0.pcap": ("streaming", 554, 4382, "tcp"),
}

# application -> name, what it is, and its captures with their share of the application's connections
APPS = {
    "web": {"name": "Web browsing (HTTP)", "what": "Web pages with their pictures and scripts, TCP port 80",
            "caps": [("delay_10_http_browsing_0.pcap", 1)]},
    "webapp": {"name": "Web downloads and uploads", "what": "HTTP GET and POST of larger files",
               "caps": [("delay_10_http_get_0.pcap", 1), ("delay_10_http_post_0.pcap", 1)]},
    "https": {"name": "Encrypted web (HTTPS)", "what": "TLS sessions on TCP port 443",
              "caps": [("delay_10_https_0.pcap", 1)]},
    "mail": {"name": "E-mail (SMTP, POP3)", "what": "Sending and fetching mail of different sizes",
             "caps": [("delay_10_smtp_0.pcap", 1.85), ("delay_10_smtp_1.pcap", 1.85), ("delay_10_smtp_2.pcap", 1.85),
                      ("delay_10_mail_pop_0.pcap", 1.2), ("delay_10_mail_pop_1.pcap", 1.2), ("delay_10_mail_pop_2.pcap", 1.2)]},
    "exchange": {"name": "Microsoft Exchange", "what": "Outlook to Exchange server",
                 "caps": [("delay_10_exchange_0.pcap", 1)]},
    "oracle": {"name": "Oracle database", "what": "SQL client to database, TCP port 1521",
               "caps": [("delay_10_oracle_0.pcap", 1)]},
    "citrix": {"name": "Citrix remote desktop", "what": "Long-lived interactive session, TCP port 1494",
               "caps": [("delay_10_citrix_0.pcap", 1)]},
    "dns": {"name": "DNS lookups", "what": "One UDP question and answer, port 53",
            "caps": [("delay_10_dns_0.pcap", 1)]},
    "voice": {"name": "Voice calls (SIP and RTP)", "what": "Call set-up on UDP 5060 and about 40 s of voice per call",
              "caps": [("delay_10_sip_0.pcap", 7.4), ("delay_10_rtp_160k_0.pcap", 0.7), ("delay_10_rtp_160k_1.pcap", 0.7)]},
    "video": {"name": "Video calls", "what": "Video and voice RTP streams, about a minute per call",
              "caps": [("delay_10_video_call_0.pcap", 3), ("delay_10_video_call_rtp_0.pcap", 7.4),
                       ("delay_10_rtp_250k_0_0.pcap", 0.5), ("delay_10_rtp_250k_1_0.pcap", 0.5)]},
    "streaming": {"name": "Video streaming control (RTSP)", "what": "RTSP sessions on TCP port 554",
                  "caps": [("delay_10_rtsp_0.pcap", 1)]},
}

# ready-made mixes: (capture, connections per second relative to the others, destination port or None)
MIXES = {
    "http": {"name": "Web browsing (HTTP)", "caps": [("delay_10_http_browsing_0.pcap", 1.0, None)]},
    "https": {"name": "Encrypted web (HTTPS)", "caps": [("delay_10_https_0.pcap", 1.0, None)]},
    "mix": {"name": "Enterprise mix (HTTP, HTTPS, mail, Exchange, Oracle, Citrix)", "caps": [
        ("delay_10_http_browsing_0.pcap", 709.89, None),
        ("delay_10_http_get_0.pcap", 404.52, 8080),
        ("delay_10_http_post_0.pcap", 404.52, 8081),
        ("delay_10_https_0.pcap", 130.87, None),
        ("delay_10_exchange_0.pcap", 253.81, None),
        ("delay_10_mail_pop_0.pcap", 4.759, None),
        ("delay_10_oracle_0.pcap", 79.3178, None),
        ("delay_10_smtp_0.pcap", 7.3369, None),
        ("delay_10_citrix_0.pcap", 43.6248, None),
    ]},
    "internet": {"name": "Internet mix (web, video, voice, DNS, e-mail, business apps)", "caps": [   # TRex's sfr_full
        ("delay_10_http_get_0.pcap", 102.0, 8080),
        ("delay_10_http_post_0.pcap", 102.0, 8081),
        ("delay_10_https_0.pcap", 33.0, None),
        ("delay_10_http_browsing_0.pcap", 179.0, None),
        ("delay_10_exchange_0.pcap", 64.0, None),
        ("delay_10_mail_pop_0.pcap", 1.2, None),
        ("delay_10_mail_pop_1.pcap", 1.2, 111),
        ("delay_10_mail_pop_2.pcap", 1.2, 112),
        ("delay_10_oracle_0.pcap", 20.0, None),
        ("delay_10_rtp_160k_0.pcap", 0.7, None),
        ("delay_10_rtp_160k_1.pcap", 0.7, None),
        ("delay_10_rtp_250k_0_0.pcap", 0.5, None),
        ("delay_10_rtp_250k_1_0.pcap", 0.5, None),
        ("delay_10_smtp_0.pcap", 1.85, None),
        ("delay_10_smtp_1.pcap", 1.85, 26),
        ("delay_10_smtp_2.pcap", 1.85, 27),
        ("delay_10_video_call_0.pcap", 3, None),
        ("delay_10_video_call_rtp_0.pcap", 7.4, None),
        ("delay_10_citrix_0.pcap", 11.0, None),
        ("delay_10_dns_0.pcap", 498.0, None),
        ("delay_10_sip_0.pcap", 7.4, None),
        ("delay_10_rtsp_0.pcap", 1.2, None),
    ]},
    "voice": {"name": "Voice and video calls (SIP, RTP)", "caps": [
        ("delay_10_sip_0.pcap", 7.4, None),
        ("delay_10_rtp_160k_0.pcap", 0.7, None),
        ("delay_10_rtp_160k_1.pcap", 0.7, None),
        ("delay_10_video_call_0.pcap", 3, None),
        ("delay_10_video_call_rtp_0.pcap", 7.4, None),
        ("delay_10_rtp_250k_0_0.pcap", 0.5, None),
        ("delay_10_rtp_250k_1_0.pcap", 0.5, None),
    ]},
    "dns": {"name": "DNS lookups", "caps": [("delay_10_dns_0.pcap", 1.0, None)]},
}
CUSTOM = "custom"
FREE_PORT = 20000            # moved captures get ports from here up


def _app_names(apps):
    return ", ".join(APPS[a]["name"] for a in apps)


def custom_caps(shares):
    """{app: % of connections} -> [(capture, relative cps, port or None)] with every destination port unique."""
    if not isinstance(shares, dict):
        raise ValueError("Pick the applications for the custom mix")
    clean = {}
    for a, v in shares.items():
        if a not in APPS:
            raise ValueError("Unknown application: %s" % a)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError("The share of %s must be a number" % APPS[a]["name"])
        if v < 0 or v > 100:
            raise ValueError("The share of %s must be between 0 and 100 %%" % APPS[a]["name"])
        if v > 0:
            clean[a] = v
    if not clean:
        raise ValueError("Give at least one application a share of the connections")
    total = sum(clean.values())
    if abs(total - 100) > 0.5:
        raise ValueError("The shares add up to %g %%: make them add up to 100 %%" % round(total, 2))
    out, used, nxt = [], set(), FREE_PORT
    for a in APPS:                                # fixed order, so the same shares always give the same ports
        if a not in clean:
            continue
        caps = APPS[a]["caps"]
        wsum = sum(w for _, w in caps)
        for f, w in caps:
            port = CAPS[f][1]
            moved = None
            if port in used:
                while nxt in used:
                    nxt += 1
                moved, port = nxt, nxt
            used.add(port)
            out.append((f, clean[a] * w / wsum, moved))
    return out


def mix_caps(profile, shares=None):
    if profile == CUSTOM:
        return custom_caps(shares)
    if profile not in MIXES:
        raise ValueError("Pick a traffic type")
    return MIXES[profile]["caps"]


def bytes_per_conn(caps):
    tot = sum(c for _, c, _ in caps)
    return sum(c * CAPS[f][2] for f, c, _ in caps) / tot if tot else 0


def apps_of(caps):
    seen = []
    for f, _, _ in caps:
        a = CAPS[f][0]
        if a not in seen:
            seen.append(a)
    return seen


def app_shares(caps):
    """% of connections per application."""
    tot = sum(c for _, c, _ in caps)
    out = {}
    for f, c, _ in caps:
        a = CAPS[f][0]
        out[a] = out.get(a, 0) + 100.0 * c / tot
    return out


def long_flows(caps):
    """True when some captures last long (voice, video, Citrix): throughput builds up over the first minute."""
    return any(CAPS[f][0] in ("voice", "video", "citrix", "oracle", "streaming") for f, _, _ in caps)


def profile_name(profile, caps):
    if profile == CUSTOM:
        sh = app_shares(caps)
        return "Custom mix: " + ", ".join("%s %g %%" % (APPS[a]["name"], round(v, 1)) for a, v in sh.items())
    return MIXES[profile]["name"]


def plan(prm):
    """The traffic part of a realistic-traffic plan: mix, rate in connections/s (from Gbit/s if asked), names."""
    profile = prm.get("profile", "http")
    caps = mix_caps(profile, prm.get("apps"))
    bpc = bytes_per_conn(caps)
    unit = prm.get("rate_unit", "cps")
    if unit == "gbps":
        try:
            g = float(prm.get("gbps", 1))
        except (TypeError, ValueError):
            raise ValueError("Gbit/s must be a number")
        if not 0.001 <= g <= 1600:
            raise ValueError("Gbit/s must be between 0.001 and 1600")
        cps = max(1.0, round(g * 1e9 / 8 / bpc, 1))
    elif unit == "cps":
        g = None
        try:
            cps = float(prm.get("cps", 1000))
        except (TypeError, ValueError):
            raise ValueError("Connections per second must be a number")
    else:
        raise ValueError("Set the speed in connections per second or Gbit/s")
    if not 1 <= cps <= 20_000_000:
        raise ValueError("That is %s new connections per second: it must be between 1 and 20,000,000"
                         % format(int(cps), ","))
    try:
        ok = float(prm.get("success_pct", 99.9))
    except (TypeError, ValueError):
        raise ValueError("The share of connections that must work must be a number")
    if not 50 <= ok <= 100:
        raise ValueError("The share of connections that must work must be between 50 and 100 %")
    apps = apps_of(caps)
    return {"profile": profile, "caps": caps, "cps": cps, "rate_unit": unit, "gbps": g, "success_pct": ok,
            "apps": apps, "bytes_per_conn": round(bpc), "est_gbps": cps * bpc * 8 / 1e9,
            "profile_name": profile_name(profile, caps), "long_flows": long_flows(caps),
            "shares": {a: round(v, 2) for a, v in app_shares(caps).items()}}


def per_app(tg_stats, apps, duration):
    """TRex get_traffic_tg_stats() {app: {"client": {...}, "server": {...}}} -> one row per application.
    TCP: tried = connection attempts, worked = connections made. UDP: tried = flows the clients opened,
    worked = flows that reached a server (the first packet passed the device)."""
    rows = []
    for a in apps:
        s = tg_stats.get(a) or {}
        cl, sv = s.get("client") or {}, s.get("server") or {}
        tcp_try, udp_try = cl.get("tcps_connattempt", 0), cl.get("udps_connects", 0)
        tried = tcp_try + udp_try
        worked = cl.get("tcps_connects", 0) + sv.get("udps_accepts", 0)
        worked = min(worked, tried) if tried else worked
        up = cl.get("tcps_sndbyte", 0) + cl.get("udps_sndbyte", 0)
        down = sv.get("tcps_sndbyte", 0) + sv.get("udps_sndbyte", 0)
        got_up = sv.get("tcps_rcvbyte", 0) + sv.get("udps_rcvbyte", 0)
        got_down = cl.get("tcps_rcvbyte", 0) + cl.get("udps_rcvbyte", 0)
        rows.append({
            "app": a, "name": APPS[a]["name"] if a in APPS else a,
            "tried": tried, "worked": worked, "failed": max(0, tried - worked),
            "success_pct": round(100.0 * worked / tried, 4) if tried else None,
            "dropped": cl.get("tcps_conndrops", 0) + sv.get("tcps_conndrops", 0),
            "retransmits": cl.get("tcps_sndrexmitpack", 0) + sv.get("tcps_sndrexmitpack", 0),
            "bytes_up": up, "bytes_down": down,
            "lost_bytes": max(0, up - got_up) + max(0, down - got_down),
            "gbps": (up + down) * 8 / 1e9 / duration if duration else 0,
        })
    return rows


def app_verdict(rows, success_pct):
    """Applications that did not reach the required share of working connections, worst first."""
    bad = [r for r in rows if r["tried"] and r["success_pct"] is not None and r["success_pct"] < success_pct]
    none = [r for r in rows if not r["tried"]]
    return sorted(bad, key=lambda r: r["success_pct"]), none
