"""
Is the tester itself the bottleneck?

A test result is only about the device if TRex could send what it was asked to and take in everything that came
back. This looks at, for one run:
  - TRex's own numbers: how many packets per second it should have sent vs. what it sent, and how busy its
    sending cores and its receive core were (once a second, collected by the sample loop);
  - the network card's own drop counters (packets that arrived but the tester could not take in) and damage
    counters (CRC / symbol errors: a cable or optic problem, not the device and not TRex).
The verdict is a list of notes, each "limit" (the result does not show the device) or "warn".
"""

# Network card counters (DPDK xstats; names differ per driver, missing ones are skipped)
XS_DROP = ("rx_out_of_buffer", "rx_missed_errors", "rx_phy_discard_packets", "rx_mbuf_allocation_errors",
           "rx_no_buffer_count", "rx_discards_phy")
XS_DAMAGE = ("rx_phy_crc_errors", "rx_phy_symbol_errors", "rx_crc_errors", "rx_symbol_err_phy", "rx_crc_errors_phy")
CPU_LIMIT = 95.0       # % busy: the cores are maxed out
TX_SHORT = 0.97        # sent less than 97 % of what was asked


def snapshot(client, ports):
    """Card counters per port; {} when the driver or TRex cannot tell."""
    out = {}
    for p in ports:
        try:
            x = client.get_xstats(p)
            out[p] = {k: int(x[k]) for k in XS_DROP + XS_DAMAGE if k in x}
        except Exception:
            out[p] = {}
    return out


def _delta(before, after, port, keys):
    a, b = after.get(port) or {}, before.get(port) or {}
    return sum(max(0, a.get(k, 0) - b.get(k, 0)) for k in keys if k in a)


def assess(before, after, samples, tx_ports, rx_ports, lost=0):
    """-> {"cpu_peak", "rxcpu_peak", "tx_ratio", "tester_drops", "damaged", "notes": [{"level", "text"}], "limited"}"""
    notes = []
    body = samples[1:-1] if len(samples) > 3 else samples        # the first and last second are ramps
    cpu = [s["cpu"] for s in body if s.get("cpu") is not None]
    rxcpu = [s["rxcpu"] for s in body if s.get("rxcpu") is not None]
    ratios = sorted(s["txa"] / s["txe"] for s in body if s.get("txe") and s.get("txa") is not None and s["txe"] > 100)
    ratio = ratios[len(ratios) // 2] if ratios else None
    cpu_peak = max(cpu) if cpu else None
    rx_peak = max(rxcpu) if rxcpu else None
    short = ratio is not None and ratio < TX_SHORT
    if short:
        notes.append({"level": "limit", "short": "TRex sent only %.1f %% of the requested packets" % (100 * ratio),
                      "text": "TRex sent only %.1f %% of the packets it was asked to send%s. The speed in "
                      "this result is what TRex managed, not what the device can do."
                      % (100 * ratio, " (its sending cores were at %.0f %%)" % cpu_peak if cpu_peak and cpu_peak >= CPU_LIMIT else "")})
    elif cpu_peak is not None and cpu_peak >= CPU_LIMIT:
        notes.append({"level": "warn", "text": "TRex's sending cores were at %.0f %%. It still sent everything, but it "
                      "cannot go faster on this server." % cpu_peak})
    if rx_peak is not None and rx_peak >= CPU_LIMIT:
        notes.append({"level": "warn", "text": "TRex's receive core was at %.0f %%, so the delay numbers may be higher "
                      "than the device's real delay." % rx_peak})
    drops = {p: _delta(before, after, p, XS_DROP) for p in rx_ports}
    drops = {p: n for p, n in drops.items() if n}
    if drops:
        tot = sum(drops.values())
        big = lost <= 0 or tot >= 0.1 * lost
        notes.append({"level": "limit" if big else "warn",
                      "short": "the tester's own network card dropped %s received packets" % format(tot, ","),
                      "text": "The tester's own network card dropped %s received packet%s (%s): they reached the tester "
                              "but it could not take them in fast enough. %s"
                              % (format(tot, ","), "" if tot == 1 else "s", ", ".join("port %d: %s" % (p, format(n, ","))
                                                                                  for p, n in sorted(drops.items())),
                                 "Most of the loss in this result is the tester's, not the device's." if big and lost
                                 else "They are counted as lost.")})
    dmg = {p: _delta(before, after, p, XS_DAMAGE) for p in set(tx_ports) | set(rx_ports)}
    dmg = {p: n for p, n in dmg.items() if n}
    if dmg:
        notes.append({"level": "warn", "text": "%s damaged packet%s arrived (CRC or symbol errors, %s). That points to a "
                      "bad cable, optic or connector, not the device or TRex."
                      % (format(sum(dmg.values()), ","), "" if sum(dmg.values()) == 1 else "s",
                         ", ".join("port %d: %s" % (p, format(n, ",")) for p, n in sorted(dmg.items())))})
    return {"cpu_peak": round(cpu_peak, 1) if cpu_peak is not None else None,
            "rxcpu_peak": round(rx_peak, 1) if rx_peak is not None else None,
            "tx_ratio": round(ratio, 4) if ratio is not None else None,
            "tester_drops": {str(p): n for p, n in drops.items()}, "damaged": {str(p): n for p, n in dmg.items()},
            "notes": notes, "limited": any(n["level"] == "limit" for n in notes)}


def merge(parts):
    """One verdict for several runs (sweep or RFC 2544 steps): worst of each."""
    parts = [p for p in parts if p]
    if not parts:
        return None
    seen, notes = set(), []
    for p in parts:
        for n in p.get("notes", []):
            key = (n["level"], n["text"].split(".")[0][:40])
            if key not in seen:
                seen.add(key)
                notes.append(n)
    mx = lambda k: max((p[k] for p in parts if p.get(k) is not None), default=None)
    return {"cpu_peak": mx("cpu_peak"), "rxcpu_peak": mx("rxcpu_peak"),
            "tx_ratio": min((p["tx_ratio"] for p in parts if p.get("tx_ratio") is not None), default=None),
            "notes": notes[:6], "limited": any(p.get("limited") for p in parts)}
