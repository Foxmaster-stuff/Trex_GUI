"""
Overlay tunnels, the TRex side (see overlay.py). Engine mixes this in.

Parts: check (single packets of 512, 1400 and 1500 B inside the tunnel, both ways, captured: do they arrive whole,
in pieces or not at all, with the right tunnel number and the inner packet intact), throughput per frame size (the
packet size sweep with tunnel packets), and tunnel scale (more and more tunnels at one speed, as the GTP-U test).
"""
import ipaddress
import struct
import time

import gtpu
import health
import overlay

try:
    from trex.stl.api import STLPktBuilder, STLScVmRaw, STLVmFlowVar, STLVmWrFlowVar, STLVmFixIpv4, Ether
except ImportError:                    # tests without TRex: harness stubs these
    pass

PARTS = ("check", "throughput", "scale")


def _stopped():
    import engine
    return engine._Stopped


class OverlayMixin:
    # ------------------------------------------------------------------ plan
    def _plan_overlay(self, prm):
        import engine as E
        parts = prm.get("parts", overlay.DEFAULTS["parts"])
        parts = [p for p in PARTS if p in (parts if isinstance(parts, (list, tuple)) else str(parts).split(","))]
        if not parts:
            raise ValueError("Choose at least one part of the test")
        try:
            sc = {"rate": float(prm.get("scale_rate", 50)), "size": int(prm.get("scale_size", 512)),
                  "trial": int(prm.get("scale_trial", 20)), "max": int(prm.get("scale_max", 100000))}
        except (TypeError, ValueError):
            raise ValueError("The tunnel scale settings must be numbers")
        g = overlay.settings(prm, sc["max"] if "scale" in parts else None)
        pairs = self._pairs_param(prm)[:1]
        a, b = 2 * pairs[0], 2 * pairs[0] + 1
        for p in (a, b):
            if not self.port_cfg[p].get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % p)
        if g["setup"] == "endpoint":
            l2 = [p for p in (a, b) if self.port_cfg[p]["mode"] != "L3"]
            if l2 and g["type"] not in ("vxlan", "geneve"):
                raise ValueError("With the device as the tunnel end, set both ports to Router (L3) under Change port settings, "
                                 "with the device as gateway: port %d is not" % l2[0])
            if self.port_cfg[a]["mode"] != "L3":
                raise ValueError("Port %d sends the tunnels to the device's tunnel address: set it to Router (L3), with the "
                                 "device as gateway" % a)
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        lat = g["setup"] == "path" and prm.get("latency", True) is not False
        tags = max(len(self._tags(p)) for p in (a, b))
        low = overlay.min_size(g, tags)
        sweep = None
        if "throughput" in parts:
            sizes = prm.get("sizes") or [s for s in overlay.SIZES if s >= low]
            sweep = self._plan_sweep({"pairs": pairs, "direction": direction, "dscp": prm.get("dscp", 0), "sizes": sizes,
                                      "method": prm.get("method", "search"), "rate": prm.get("rate", 100), "trial": prm.get("trial", 10),
                                      "tolerance": prm.get("tolerance", 0), "precision": prm.get("precision", 1), "flows": 1, "latency": lat})
            sweep["pkt"]["ovl"] = dict(g, n=g["tunnels"])
            sweep["pkt"]["ovl_plan"] = {"g": g, "a": a, "b": b}
            self._check_sizes(sweep["sizes"], dirs, sweep["pkt"])
        scale = None
        if "scale" in parts:
            if g["type"] == "ipip":
                raise ValueError("IP-in-IP has no tunnel number to count up: leave out the tunnel scale")
            if not 0 < sc["rate"] <= 100:
                raise ValueError("The tunnel scale speed must be between 0 and 100 % of the line")
            if not 2 <= sc["trial"] <= 600:
                raise ValueError("Each tunnel scale step must last between 2 and 600 seconds")
            if not 1000 <= sc["max"] <= overlay.MAX_TUNNELS:
                raise ValueError("The most tunnels to try must be between 1,000 and %s" % format(overlay.MAX_TUNNELS, ","))
            self._check_sizes([sc["size"]], dirs, {"ipv6": False, "dscp": 0, "ovl": g, "ovl_plan": {"g": g, "a": a, "b": b}})
            sc["counts"] = gtpu.scale_counts(sc["max"])
            scale = sc
        est = 10 + (12 if "check" in parts else 0) + (sweep["duration"] if sweep else 0) + \
            (gtpu.scale_steps_max(sc["max"]) * (sc["trial"] + E.SWEEP_GAP + 2) if scale else 0)
        summary = {"type": g["type"], "setup": g["setup"], "parts": parts, "tunnels": g["tunnels"], "first": g["first"], "host": g["host"],
                   "remote": g["remote"], "server": g["server"] or self.port_cfg[b]["ip"], "spread": g["spread"], "pairs": pairs,
                   "direction": direction, "latency": lat, "estimate": int(est), "ranges": overlay.ranges(g)}
        if sweep:
            s = sweep["summary"]
            summary.update({k: s[k] for k in ("sizes", "method", "rate", "trial", "tolerance", "precision", "max_steps") if k in s})
        if scale:
            summary.update(scale_rate=sc["rate"], scale_size=sc["size"], scale_trial=sc["trial"], scale_max=sc["max"])
        return {"g": g, "parts": parts, "pairs": pairs, "a": a, "b": b, "used": [a, b], "dirs": dirs, "sweep": sweep, "scale": scale,
                "latency": lat, "duration": int(est), "summary": summary}

    # ------------------------------------------------------------------ run
    def _run_overlay(self, plan, t):
        t["phase"] = "running"
        ov = t["ovl"] = {"part": None, "steps": [], "current": None, "check": None}
        res, parts = {}, []
        try:
            if "check" in plan["parts"]:
                ov["part"] = "check"
                res["check"] = ov["check"] = self._ovl_check(plan)
            if plan["sweep"]:
                ov["part"] = "throughput"
                self._run_sweep(plan["sweep"], t)
                res["throughput"] = t["result"]["rows"]
                parts.append(t["result"].get("tester"))
                t["phase"], t["result"] = "running", None
                if t.get("stopped_by_user"):
                    raise _stopped()()
            if plan["scale"]:
                ov["part"] = "scale"
                self._ovl_scale(plan, t, ov, parts)
        except _stopped():
            t["stopped_by_user"] = True
        if ov.get("res"):
            res["scale"] = ov["res"]
        ov["part"], ov["current"] = None, None
        res["tester"] = health.merge(parts)
        t["result"] = res
        t["phase"] = "done"

    def _ovl_ends(self, plan, tx):
        """-> (tunnel?, outer src, outer dst, inner src, inner dst) for frames sent by port tx."""
        g, a, b = plan["g"], plan["a"], plan["b"]
        server = g["server"] or self.port_cfg[b]["ip"]
        if tx == a:
            return True, self.port_cfg[a]["ip"], g["remote"] or self.port_cfg[b]["ip"], g["host"], server
        if g["setup"] == "endpoint":
            return False, None, None, server, g["host"]
        return True, self.port_cfg[b]["ip"], self.port_cfg[a]["ip"], server, g["host"]

    def _ovl_frame(self, plan, tx, size, k=0, mark=b"", inner_size=None, ident=1, inner_df=False, tos=0):
        g = plan["g"]
        tags = self._tags(tx)
        tun, osrc, odst, isrc, idst = self._ovl_ends(plan, tx)
        isrc = isrc if tx != plan["a"] else str(ipaddress.IPv4Address(int(ipaddress.IPv4Address(isrc)) + k))
        idst = idst if tx == plan["a"] else str(ipaddress.IPv4Address(int(ipaddress.IPv4Address(idst)) + k))
        if not tun:                                                 # endpoint setup, port B: the plain packet
            l3 = inner_size or (size - 4 - 14 - 4 * len(tags) - overlay.OVERHEAD[g["type"]])
            inner = overlay.ipv4(isrc, idst, 17, overlay.udp(overlay.INNER_DPORT, overlay.INNER_SPORT,
                                                             (overlay.MARK + mark).ljust(max(0, l3 - 28), b"o")), tos=tos, ident=ident, df=inner_df)
            dst = overlay.host_mac(k) if g["type"] in ("vxlan", "geneve") else b"\0" * 6
            return overlay.eth(tags, inner, dst=dst)
        l3 = inner_size or overlay.inner_len(g, size, len(tags))
        body = (overlay.MARK + mark).ljust(max(0, l3 - 28), b"o")
        inner = overlay.ipv4(isrc, idst, 17, overlay.udp(overlay.INNER_SPORT, overlay.INNER_DPORT, body), tos=tos, ident=ident, df=inner_df)
        b_mac = bytes(int(x, 16) for x in (self.port_info[plan["b"]].get("src_mac") or "02:00:00:00:00:01").split(":"))
        return overlay.eth(tags, overlay.encap(g, osrc, odst, inner, k, tos=tos, inner_dst_mac=b_mac, ident=ident))

    def _ovl_pkt(self, tx, rx, size, opts, payload=None):
        """A scapy packet of tunnel 0 (for the latency stream)."""
        plan = opts["ovl_plan"]
        return Ether(self._ovl_frame(plan, tx, max(size, overlay.min_size(plan["g"], len(self._tags(tx))), 128), tos=opts.get("dscp", 0) << 2))

    def _ovl_data_pkt(self, tx, rx, size, opts):
        plan, g = opts["ovl_plan"], opts["ovl"]
        n = g.get("n") or 1
        tags = self._tags(tx)
        buf = self._ovl_frame(plan, tx, size, tos=opts.get("dscp", 0) << 2)
        tun = self._ovl_ends(plan, tx)[0]
        ins = []
        if not tun:
            o = overlay.plain_offsets(len(tags))
            if n > 1:
                low = int(ipaddress.IPv4Address(g["host"]))
                ins += [STLVmFlowVar(name="ad", min_value=low, max_value=low + n - 1, size=4, op="inc"),
                        STLVmWrFlowVar(fv_name="ad", pkt_offset=o["dst"]), STLVmFixIpv4(offset=o["ip"])]
                if g["type"] in ("vxlan", "geneve"):
                    m0 = int.from_bytes(overlay.host_mac(0)[2:], "big")
                    ins += [STLVmFlowVar(name="mc", min_value=m0, max_value=m0 + n - 1, size=4, op="inc"),
                            STLVmWrFlowVar(fv_name="mc", pkt_offset=2)]
            return STLPktBuilder(pkt_buffer=buf, vm=STLScVmRaw(ins) if ins else None)
        off = overlay.offsets(g, len(tags))
        if n > 1:
            if "id" in off:
                if off["id_size"] == 3:                                  # VNI: 3 bytes, written with the reserved byte after it
                    ins += [STLVmFlowVar(name="id", min_value=g["first"] << 8, max_value=(g["first"] + n - 1) << 8, size=4, step=256, op="inc"),
                            STLVmWrFlowVar(fv_name="id", pkt_offset=off["id"])]
                else:
                    ins += [STLVmFlowVar(name="id", min_value=g["first"], max_value=g["first"] + n - 1, size=4, op="inc"),
                            STLVmWrFlowVar(fv_name="id", pkt_offset=off["id"])]
            if "inner" in off:
                low = int(ipaddress.IPv4Address(g["host"]))
                at = off["inner_src"] if tx == plan["a"] else off["inner_src"] + 4
                ins += [STLVmFlowVar(name="ad", min_value=low, max_value=low + n - 1, size=4, op="inc"),
                        STLVmWrFlowVar(fv_name="ad", pkt_offset=at), STLVmFixIpv4(offset=off["inner"])]
            if "inner_mac" in off:
                m0 = int.from_bytes(overlay.host_mac(0)[2:], "big")
                ins += [STLVmFlowVar(name="mc", min_value=m0, max_value=m0 + n - 1, size=4, op="inc"),
                        STLVmWrFlowVar(fv_name="mc", pkt_offset=off["inner_mac"] - 1)]
        if g["spread"] and "sport" in off:
            ins += [STLVmFlowVar(name="sp", min_value=49152, max_value=65535, size=2, op="inc"),
                    STLVmWrFlowVar(fv_name="sp", pkt_offset=off["sport"])]
        return STLPktBuilder(pkt_buffer=buf, vm=STLScVmRaw(ins) if ins else None)

    def _ovl_stream_kw(self, tx, opts):
        """VXLAN / Geneve tunnel end, port B: send to the inner hosts' MAC addresses written in the frame."""
        plan = opts["ovl_plan"]
        g = plan["g"]
        if g["setup"] == "endpoint" and g["type"] in ("vxlan", "geneve") and tx == plan["b"]:
            import engine as E
            return {"mac_dst_override_mode": E.VLAN_DST_MAC_PKT}
        return {}

    # ------------------------------------------------------------------ parts
    def _ovl_check(self, plan):
        g, a, b = plan["g"], plan["a"], plan["b"]
        self._set("running", "Check: single packets of %s B inside the tunnel, both ways" % ", ".join(str(x) for x in overlay.CHECK_SIZES))
        frames, sent = [], []
        for tx in (a, b):
            for i, sz in enumerate(overlay.CHECK_SIZES):
                ident = 0x4000 + 16 * tx + i
                mark = struct.pack("!BBH", ord("c"), tx, sz)
                f = self._ovl_frame(plan, tx, 0, mark=mark, inner_size=sz, ident=ident, inner_df=True)
                frames.append({"tx": tx, "bytes": f})
                sent.append({"tx": tx, "rx": b if tx == a else a, "size": sz, "mark": mark, "ident": ident, "frame": len(f) + 4,
                             "tunnel": self._ovl_ends(plan, tx)[0]})
        pkts = self._ovl_exchange(plan, frames)
        return check_result(g, plan, sent, pkts, {p: self.port_cfg[p]["ip"] for p in (a, b)})

    def _ovl_scale(self, plan, t, ov, parts):
        import engine as E
        sc, g = plan["scale"], plan["g"]
        steps = ov["steps"]
        res = ov["res"] = {"rate": sc["rate"], "size": sc["size"], "trial": sc["trial"], "max": sc["max"], "steps": steps,
                           "max_ok": None, "first_fail": None}
        t0 = time.time()

        def trial(n):
            if self._stop_req.is_set():
                raise _stopped()()
            time.sleep(self.step_gap)
            opts = {"ipv6": False, "dscp": 0, "ovl": dict(g, n=n), "ovl_plan": {"g": g, "a": plan["a"], "b": plan["b"]}}
            streams, _ = self._stream_rates(plan["dirs"], [(sc["size"], 1)], "percent", sc["rate"])
            ov["current"] = {"tunnels": n, "step": len(steps) + 1}
            self._set("running", "Tunnel scale: %s tunnels, %d-byte frames at %g %% of the line" % (format(n, ","), sc["size"], sc["rate"]))
            r = self._stl_trial({"mix": [(sc["size"], 1)], "streams": streams, "duration": sc["trial"], "flows": 1,
                                 "latency": plan["latency"], "pkt": opts}, t, t_offset=time.time() - t0)
            if t.get("stopped_by_user"):
                raise _stopped()()
            ds = r["directions"]
            worst = max(d["loss_pct"] for d in ds)
            ok = all(d["sent"] > 0 and d["received"] > 0 for d in ds) and worst <= 1e-9
            th = r.get("tester") or {}
            parts.append(th)
            lat = [d["latency"] for d in ds if d.get("latency")]
            steps.append({"tunnels": n, "loss_pct": worst, "passed": ok, "tester": bool(th.get("limited")),
                          "lat_avg": max(x["avg"] for x in lat) if lat else None})
            if ok:
                res["max_ok"] = n if res["max_ok"] is None else max(res["max_ok"], n)
            elif res["first_fail"] is None or n < res["first_fail"]:
                res["first_fail"] = n
            return ok

        for n in sc["counts"]:
            if not trial(n):
                break
        for _ in range(4):
            if res["first_fail"] is None:
                break
            mid = gtpu.between(res["max_ok"], res["first_fail"])
            if mid is None:
                break
            trial(mid)
        ov["current"] = None
        return res

    # ------------------------------------------------------------------ TRex (replaced in tests)
    def _ovl_exchange(self, plan, frames):
        return self._nat_exchange(plan, frames)


def check_result(g, plan, sent, pkts, port_ip):
    """What became of each check packet: whole (and right), in pieces, or lost. -> {"rows", "passed", "problems", "mtu_note"}"""
    parsed = [(c.get("port"), overlay.parse(c["binary"])) for c in pkts]
    rows, problems = [], []
    for s in sent:
        r = {"from": s["tx"], "to": s["rx"], "size": s["size"], "frame": s["frame"], "outcome": "lost", "items": []}
        exp_tunnel = (g["setup"] == "path") or s["tx"] == plan["b"]
        hit = None
        for port, d in parsed:
            if port != s["rx"] or not d:
                continue
            if overlay.marked(d) == s["mark"]:
                hit = d
                break
            o = d["outer"]
            if o["frag"] and o["id"] == s["ident"] and o["src"] == (port_ip[s["tx"]] if s["tunnel"] else o["src"]):
                r["outcome"] = "pieces"
            inner = d.get("inner")
            if inner and inner["frag"] and inner["id"] == s["ident"]:
                r["outcome"] = "pieces"
        if hit:
            r["outcome"] = "whole"
            it = r["items"]
            if exp_tunnel:
                tun = hit.get("tunnel")
                it.append(("Arrived inside a %s tunnel" % overlay.NAME[g["type"]], bool(tun and tun["type"] == g["type"]),
                           overlay.NAME.get((tun or {}).get("type"), "plain") if tun else "without a tunnel"))
                lo, hi, name = overlay.id_range(g["type"])
                if name and tun:
                    it.append(("%s %s" % (name, format(g["first"], ",")), tun.get("id") == g["first"], format(tun.get("id") or 0, ",")))
                it.append(("Outer destination is port %d" % s["rx"], hit["outer"]["dst"] == port_ip[s["rx"]], hit["outer"]["dst"]))
                if g["setup"] == "endpoint":
                    it.append(("Outer source is the tunnel end", hit["outer"]["src"] == g["remote"], hit["outer"]["src"]))
                it.append(("Outer header checksum", hit["outer"]["ok"], "right" if hit["outer"]["ok"] else "wrong"))
            inner = hit.get("inner") if exp_tunnel else hit["outer"]
            if inner and g["type"] not in ("esp", "natt"):
                it.append(("Inner packet intact (%d B)" % s["size"], inner["len"] == s["size"] and inner["ok"], "%d B" % inner["len"]))
        r["ok"] = r["outcome"] == "whole" and all(x[1] for x in r["items"])
        rows.append(r)
        if r["outcome"] == "lost":
            problems.append("%d B, port %d → %d: lost" % (s["size"], s["tx"], s["rx"]))
        elif r["outcome"] == "pieces":
            problems.append("%d B, port %d → %d: arrived in pieces" % (s["size"], s["tx"], s["rx"]))
        else:
            problems += ["%d B, port %d → %d: %s (%s)" % (s["size"], s["tx"], s["rx"], x[0].lower(), x[2]) for x in r["items"] if not x[1]]
    full = [r for r in rows if r["size"] == max(overlay.CHECK_SIZES)]
    note = None
    if any(r["outcome"] != "whole" for r in full) and all(r["outcome"] == "whole" for r in rows if r["size"] == min(overlay.CHECK_SIZES)):
        need = max(overlay.CHECK_SIZES) + overlay.OVERHEAD[g["type"]] + (overlay.ESP_TAIL - 20 if g["type"] in ("esp", "natt") else 0)
        note = ("Full 1,500-byte packets do not cross whole: inside %s they need an IP MTU of at least %d B on the path "
                "(%d B of tunnel headers). Raise the MTU, or lower the hosts' MTU." % (overlay.NAME[g["type"]], need, need - 1500))
    return {"rows": rows, "passed": not problems, "problems": problems, "mtu_note": note}
