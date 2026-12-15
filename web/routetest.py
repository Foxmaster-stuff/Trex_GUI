"""
Routing tests (BGP / OSPF): the TRex side. See routing.py for what they measure.

TRex runs in its "routing" mode for these (trex-route.service: stateless TRex in software mode, with the Linux-based
stack and the BIRD server). Software mode is what lets the ports pass BGP and OSPF to BIRD while the test traffic
runs ("filtered" service mode); it counts packets in software, which is plenty for the rates these tests use. BIRD gets its own address on the routing port, and for the convergence test a backup address on the
traffic port, as "bird nodes" in TRex's BIRD namespace. While the traffic runs the ports stay in filtered service
mode: BGP (TCP 179), OSPF, ARP and ICMP go to BIRD and the Linux stack, the test traffic (UDP) stays on the fast path.

With BFD the ports stay in full service mode instead: TRex's filter has no way to let BFD (UDP 3784) through, so every
packet received also goes to software (the traffic is still counted), and the traffic rate is capped (routing.BFD_PPS).

Everything that touches TRex or BIRD is in the _rt_* methods, so the tests can put a simulated router in their place.
"""
import ipaddress
import struct
import time
import traceback

import routing

try:
    from trex.stl.api import (STLStream, STLPktBuilder, STLTXCont, STLFlowStats, STLScVmRaw, STLVmFlowVar,
                              STLVmWrFlowVar, STLVmFixIpv4)
    from scapy.layers.l2 import Ether, Dot1Q
    from scapy.layers.inet import IP, UDP
    from scapy.layers.inet6 import IPv6
except ImportError:                    # tests without TRex: harness stubs these
    pass

ROUTE_PG = 910                         # pg_id of the routing tests' traffic
POLL = 0.25                            # seconds between counter readings
CONNECT_WAIT = 120                     # seconds to wait for a BGP session
MASK_NO_TCP_UDP, MASK_BGP = 1, 2       # TRex service filter masks (trex_client.py)
TIMELINE_MAX = 1200                    # samples kept per phase


class _RouteError(Exception):
    pass


def _dur(s):
    s = int(round(s))
    return "%d s" % s if s < 120 else "%d min %d s" % (s // 60, s % 60) if s % 60 else "%d min" % (s // 60)


def _stopped():
    """engine._Stopped (engine.py imports this module, so it is looked up when needed)."""
    import engine
    return engine._Stopped


def route_stream(g, n, src_ip, src_ip6, tags):
    """The routing tests' traffic: one stream to one address in each of the first n prefixes, at g["pps"]."""
    first, last, step = routing.targets(g, n)
    l2 = Ether(type=0x88A8) if len(tags) == 2 else Ether()
    for v in tags:
        l2 = l2 / Dot1Q(vlan=v)
    vm = None
    if g["ipver"] == 6:
        # The upper 64 bits of the destination step through the prefixes (the lower ones are ::1). IPv6 needs a valid
        # UDP checksum, so the payload starts with the same 64 bits inverted: the two always add up to the same sum.
        m64 = (1 << 64) - 1
        hdr = l2 / IPv6(src=src_ip6, dst=str(ipaddress.IPv6Address((first << 64) | 1))) / UDP(sport=1025, dport=5001)
        pkt = hdr / (struct.pack("!Q", ~first & m64) + b"x" * max(0, g["size"] - 4 - len(hdr) - 8))
        if n > 1:
            vm = STLScVmRaw([STLVmFlowVar(name="d", min_value=first, max_value=last, size=8, op="inc", step=step, split_to_cores=False),
                             STLVmFlowVar(name="nd", min_value=~last & m64, max_value=~first & m64, size=8, op="dec", step=step,
                                          split_to_cores=False),
                             STLVmWrFlowVar(fv_name="d", pkt_offset="IPv6.dst"), STLVmWrFlowVar(fv_name="nd", pkt_offset=len(hdr))])
    else:
        base = l2 / IP(src=src_ip, dst=str(ipaddress.IPv4Address(first))) / UDP(sport=1025, dport=5001, chksum=0)
        pkt = base / ("x" * max(0, g["size"] - 4 - len(base)))
        if n > 1:
            vm = STLScVmRaw([STLVmFlowVar(name="d", min_value=first, max_value=last, size=4, op="inc", step=step),
                             STLVmWrFlowVar(fv_name="d", pkt_offset="IP.dst"), STLVmFixIpv4(offset="IP")])
    return STLStream(packet=STLPktBuilder(pkt=pkt, vm=vm), mode=STLTXCont(pps=g["pps"]), flow_stats=STLFlowStats(pg_id=ROUTE_PG))


class RoutingMixin:
    # ------------------------------------------------------------------ plan
    def _plan_routing(self, prm):
        pair = self._pairs_param(prm)[:1][0]
        a, b = 2 * pair, 2 * pair + 1                       # a sends the traffic, b talks to the router
        ca, cb = self.port_cfg[a], self.port_cfg[b]
        for p, cfg in ((a, ca), (b, cb)):
            if cfg["mode"] != "L3":
                raise ValueError("Set port %d to Router (L3) under Change port settings, with the router under test as "
                                 "gateway: the routing tests send traffic to routes, not to the other port" % p)
        g = routing.settings(prm, cb.get("ip"), cb.get("gw"), ca.get("ip"), ca.get("gw"), cb.get("ipv6"), ca.get("ipv6"))
        g["if_primary"], g["if_backup"] = "bird-%d-0-L" % b, "bird-%d-0-L" % a      # TRex's names (read back once made)
        n = g["max_routes"] if g["test"] == "scale" else g["routes"]
        if g["ipver"] == 6 and not cb.get("ipv6") and not ca.get("ipv6"):
            raise ValueError("Give both ports an IPv6 address under Change port settings for the IPv6 test")
        if g["ipver"] == 6 and not ca.get("ipv6"):
            raise ValueError("Port %d sends the IPv6 traffic: give it an IPv6 address under Change port settings" % a)
        n = g["routes"] if g["test"] == "flap" else n
        g["pps"] = g["pps"] or routing.default_pps(n, g.get("bfd"))
        if g["test"] == "scale":
            est = 60 + sum(min(g["wait"], 10 + s / 2000.0) + 8 for s in g["steps"]) + min(g["wait"], 30)
        elif g["test"] == "flap":
            est = 60 + min(g["wait"], 60) + g["duration"] + 10
        else:
            det = g["bfd_ms"] * g["bfd_mult"] / 1000.0 if g.get("bfd") else g.get("hold", g.get("dead", 40))
            per = g["steady"] + 2 * min(g["wait"], det + 30) + 10
            est = 60 + min(g["wait"], 60) + per * len(g["events"])
        summary = {k: g[k] for k in g if k not in ("password",)}
        summary.update(pairs=[pair], estimate=int(est), traffic_port=a, routing_port=b)
        if g.get("password"):
            summary["password"] = "set"
        return {"g": g, "a": a, "b": b, "pairs": [pair], "duration": int(est), "summary": summary}

    # ------------------------------------------------------------------ run
    def _run_routing(self, plan, t):
        t["phase"] = "running"
        g = plan["g"]
        rt = t["route"] = {"stage": "connect", "test": g["test"], "protocol": g["protocol"], "timeline": [], "steps": [], "events": []}
        res = {"protocol": g["protocol"], "test": g["test"], "pps": g["pps"]}
        try:
            self._rt_open(plan)
            try:
                res["connect"] = self._rt_connect(plan, rt)
                if g["test"] == "scale":
                    self._rt_scale(plan, rt, res)
                elif g["test"] == "flap":
                    self._rt_flap(plan, rt, res)
                else:
                    self._rt_converge(plan, rt, res)
            finally:
                self._rt_close(plan)
        except _RouteError as e:
            res["error"] = str(e)
        except _stopped():
            t["stopped_by_user"] = True
            res["stopped"] = True
        rt["stage"] = "done"
        t["result"] = res
        t["phase"] = "done"

    def _rt_connect(self, plan, rt):
        """Sessions up (BGP), then one announced prefix must get traffic through: proves the whole path."""
        g = plan["g"]
        self._set("running", "Starting %s towards the router at %s" % (g["protocol"].upper(), g["neighbor"]))
        two = g["test"] == "converge"
        self._rt_config(routing.bird_config(g, 0, "up", "up" if two else None))
        if g.get("bfd"):
            rt["bfd"] = True
        t0 = self._rt_now()
        want = ["trex_primary"] + (["trex_backup"] if two else [])
        if g["protocol"] == "bgp":
            while True:
                st = routing.bgp_states(self._rt_states())
                if all(st.get(w, ("", ""))[1].startswith("Established") for w in want):
                    break
                if self._rt_now() - t0 > CONNECT_WAIT:
                    bad = [w for w in want if not st.get(w, ("", ""))[1].startswith("Established")]
                    raise _RouteError(
                        "The BGP session%s did not come up within %d s (%s). Check on the router: neighbour %s, AS %d, "
                        "its own AS %d%s, and that it can reach %s.%s"
                        % ("s" if len(bad) > 1 else "", CONNECT_WAIT,
                           "; ".join("%s: %s" % (w.replace("trex_", ""), " ".join(st.get(w, ("not running", ""))).strip()) for w in bad),
                           " and ".join(g[k] for k in ("node", "backup") if k in g), g["local_as"], g["peer_as"],
                           ", the password" if g.get("password") else "", g["neighbor"],
                           " With BFD on, the router must run BFD towards the tester too." if g.get("bfd") else ""))
                self._rt_sleep(1)
        connected = self._rt_now() - t0
        self._set("running", "Checking that traffic to an announced prefix gets through")
        self._rt_config(routing.bird_config(g, 1, "up", "up" if two else None))
        self._rt_traffic(plan, 1)
        try:
            ok = self._rt_watch(plan, rt, "full", g["wait"], "connect")
        finally:
            self._rt_stop_traffic(plan)
        if ok is None:
            raise _RouteError(
                "%s Traffic to the first announced prefix (%s/%d) does not arrive. Check that the router accepts the route "
                "(many routers need an import policy for eBGP), that port %d's gateway is the router, and that nothing filters UDP.%s"
                % ("The BGP session is up, but" if g["protocol"] == "bgp" else "No traffic after %d s:" % g["wait"],
                   g["prefix"], g["plen"], plan["a"],
                   " With OSPF, check that the area, timers and network type match, or the neighbours never become full." if g["protocol"] == "ospf" else ""))
        return {"secs": round(connected, 1), "first_route_s": round(ok, 1)}

    def _rt_watch(self, plan, rt, want, limit, label, via=None):
        """Read the counters every POLL seconds until the traffic share is steadily `want` ("full" / "empty"),
        or `limit` seconds pass. via: a port; count only what arrives there. -> seconds until it was, or None."""
        t0, prev, samples, last = self._rt_now(), self._rt_counts(plan), [], 0.0
        rt["timeline"] = tl = []
        while True:
            self._rt_sleep(POLL)
            cur, now = self._rt_counts(plan), self._rt_now() - t0
            sh = routing.share((prev[0], self._rt_rx(prev, via)), (cur[0], self._rt_rx(cur, via)))
            prev = cur
            samples.append((last, sh))                       # an interval counts from its start
            last = now
            if len(tl) < TIMELINE_MAX:
                tl.append([round(now, 1), None if sh is None else round(sh, 4), label])
            done = routing.settled(samples, want)
            if done is not None:
                return done
            if now >= limit:
                return None

    @staticmethod
    def _rt_rx(c, via):
        return c[1] if via is None else c[2].get(via, 0)

    # ------------------------------------------------------------------ route scale
    def _rt_scale(self, plan, rt, res):
        g, steps, prev = plan["g"], [], 1
        res["steps"] = rt["steps"] = steps
        rt["stage"] = "scale"
        for n in g["steps"]:
            self._set("running", "Announcing %s routes (%d of %d steps)" % ("{:,}".format(n), len(steps) + 1, len(g["steps"])))
            self._rt_traffic(plan, n)
            base = self._rt_measure(plan, 2)                 # before: only the routes of the step before reach
            t0 = self._rt_now()
            self._rt_config(routing.bird_config(g, n))
            took = self._rt_now() - t0
            rec = {"routes": n, "added": n - prev, "before": None if base is None else round(base, 4), "config_s": round(took, 1)}
            steps.append(rec)
            secs = self._rt_watch(plan, rt, "full", g["wait"], "scale")     # counted from when BIRD has the routes
            best = max([s for _, s, _ in rt["timeline"] if s is not None] or [0.0])
            st = routing.bgp_states(self._rt_states()).get("trex_primary") if g["protocol"] == "bgp" else None
            rec.update(full=secs is not None, secs=None if secs is None else round(secs, 1), best=round(best, 4),
                       est=int(round(best * n)), session=" ".join(st).strip() if st else None)
            if secs is not None:
                rec["rate"] = int(rec["added"] / max(0.1, secs))
            if g["protocol"] == "bgp" and st and not st[1].startswith("Established"):
                rec["dropped"] = True                       # e.g. the router's maximum-prefix limit
            if secs is None:
                break
            prev = n
        ok = [s for s in steps if s["full"]]
        res["max_ok"] = ok[-1]["routes"] if ok else 0
        bad = next((s for s in steps if not s["full"]), None)
        if bad:
            res["first_fail"] = bad["routes"]
            res["est_fib"] = max(res["max_ok"], bad["est"])
        # how fast does the router remove them again?
        if ok and bad is None:                               # only a clean run: after a failed step the router holds a mix
            last = ok[-1]["routes"]
            self._set("running", "Withdrawing all %s routes" % "{:,}".format(last))
            self._rt_traffic(plan, last)
            self._rt_measure(plan, 1)
            t0 = self._rt_now()
            self._rt_config(routing.bird_config(g, 0))
            took = self._rt_now() - t0
            rt["stage"] = "withdraw"
            secs = self._rt_watch(plan, rt, "empty", min(g["wait"], 60 + last / 5000.0), "withdraw")
            res["removal"] = {"routes": last, "secs": None if secs is None else round(secs, 1), "config_s": round(took, 1)}
        self._rt_stop_traffic(plan)

    def _rt_measure(self, plan, secs):
        """The traffic share over the next `secs` seconds."""
        a = self._rt_counts(plan)
        self._rt_sleep(secs)
        return routing.share(a[:2], self._rt_counts(plan)[:2])

    # ------------------------------------------------------------------ route flapping
    def _rt_flap(self, plan, rt, res):
        """Traffic to the stable prefixes only, while the flapping block is withdrawn and announced again every half
        period. Anything lost is what the churn cost routes that never changed."""
        g = plan["g"]
        n, f, half = g["routes"], g["flap_routes"], g["flap_period"] / 2.0
        rt["stage"] = "flap"
        self._set("running", "Announcing %s stable and %s flapping routes" % ("{:,}".format(n), "{:,}".format(f)))
        self._rt_config(routing.bird_config(g, n, "up", None, f))
        self._rt_traffic(plan, n)
        try:
            if self._rt_watch(plan, rt, "full", g["wait"], "start") is None:
                raise _RouteError("Traffic to the %s stable prefixes did not all arrive within %d s: check that the router "
                                  "accepts and has room for %s routes." % ("{:,}".format(n), g["wait"], "{:,}".format(n + f)))
            t0, c0 = self._rt_now(), self._rt_counts(plan)
            samples, tl, flaps, on, drops, upd = [(0.0, c0[0], c0[1])], [], 0, True, [], []
            rt["timeline"] = tl
            nxt = half
            self._set("running", "Flapping %s routes every %s s for %s" % ("{:,}".format(f), "{:g}".format(half), _dur(g["duration"])))
            prev = c0
            while True:
                self._rt_sleep(POLL)
                now = self._rt_now() - t0
                cur = self._rt_counts(plan)
                samples.append((now, cur[0], cur[1]))
                sh = routing.share(prev[:2], cur[:2])
                prev = cur
                if len(tl) < TIMELINE_MAX * 3:
                    tl.append([round(now, 1), None if sh is None else round(sh, 4), "flap", 1 if on else 0])
                if now >= g["duration"]:
                    break
                if now >= nxt:
                    on = not on
                    a0 = self._rt_now()
                    self._rt_config(routing.bird_config(g, n, "up", None, f if on else 0))
                    upd.append(round(self._rt_now() - a0, 2))
                    flaps += 0 if on else 1
                    nxt += half
                    if g["protocol"] == "bgp":
                        st = routing.bgp_states(self._rt_states()).get("trex_primary")
                        if st and not st[1].startswith("Established"):
                            drops.append({"at": round(now, 1), "state": " ".join(st).strip()})
                    self._set("running", "Flapping: %d withdrawn and announced again, %s of %s" % (flaps, _dur(now), _dur(g["duration"])))
            lost = max(0, (samples[-1][1] - samples[0][1]) - (samples[-1][2] - samples[0][2]))
            sent = samples[-1][1] - samples[0][1]
            win = routing.windows(samples)
            bad = [w for w in win if w[1] < routing.FULL]
            res["flap"] = {"routes": n, "flap_routes": f, "period": g["flap_period"], "secs": round(samples[-1][0], 1),
                           "flaps": flaps, "updates": flaps * 2 * f, "sent": sent, "lost": lost,
                           "loss_pct": round(100.0 * lost / sent, 4) if sent else None,
                           "worst": round(min([w[1] for w in win] or [1.0]), 4), "bad_secs": len(bad),
                           "drops": drops, "config_s": round(max(upd), 2) if upd else None}
            k = max(1, len(tl) // 600)
            res["flap_timeline"] = [x[:2] for x in tl[::k]]
        finally:
            self._rt_stop_traffic(plan)

    # ------------------------------------------------------------------ convergence
    def _rt_converge(self, plan, rt, res):
        g, b, n = plan["g"], plan["b"], plan["g"]["routes"]
        rt["stage"] = "converge"
        res["events"] = rt["events"] = evs = []
        self._set("running", "Announcing %s routes from both peers" % "{:,}".format(n))
        self._rt_config(routing.bird_config(g, n, "up", "up"))
        self._rt_traffic(plan, n)
        try:
            if self._rt_watch(plan, rt, "full", g["wait"], "start", via=b) is None:
                raise _RouteError("Traffic to the %s prefixes did not all go the primary way (port %d) within %d s: check that the router "
                                  "prefers the primary peer %s (the backup's AS path is 3 longer / its OSPF metric higher) and has room for the routes."
                                  % ("{:,}".format(n), b, g["wait"], g["node"]))
            for ev in g["events"]:
                rec = {"event": ev}
                evs.append(rec)
                self._set("running", "Steady traffic before the failure: %s" % routing.EVENT_TEXT[ev])
                self._rt_sleep(g["steady"])
                rec["fail"] = self._rt_event(plan, rt, ev, "fail")
                self._set("running", "Bringing the primary back after: %s" % routing.EVENT_TEXT[ev])
                rec["restore"] = self._rt_event(plan, rt, ev, "restore")
                if not rec["restore"].get("back"):
                    rec["restore"]["note"] = "traffic did not all return to the primary"
                    break                                    # the next failure would start from the wrong state
        finally:
            self._rt_stop_traffic(plan)

    def _rt_event(self, plan, rt, ev, phase):
        """Fail (or restore) the primary while the traffic runs. -> what it cost"""
        g, a, b = plan["g"], plan["a"], plan["b"]
        t_act = self._rt_now()
        if phase == "fail":
            if ev == "silent":
                self._rt_node(plan, "primary", False)
            else:
                self._rt_config(routing.bird_config(g, g["routes"], "withdrawn" if ev == "withdraw" else "closed", "up"))
        else:
            if ev == "silent":
                self._rt_node(plan, "primary", True)
            else:
                self._rt_config(routing.bird_config(g, g["routes"], "up", "up"))
        # the clock starts once BIRD has acted (reloading a big configuration takes seconds, and nothing changes before)
        t0, c0 = self._rt_now(), self._rt_counts(plan)
        hold = g.get("hold") if g["protocol"] == "bgp" else g.get("dead")
        limit = g["wait"] + (hold or 0)              # (with BFD the router notices sooner; the limit stays generous)
        # Failing: the old path still delivers (the tester receives whatever the router sends it), but in a real failure
        # it would be gone, so only what arrives the backup's way counts, as in RFC 7747. Restoring: both ways work.
        rxw = (lambda c: c[2].get(a, 0)) if phase == "fail" else (lambda c: c[1])
        samples, now = [(0.0, c0[0], rxw(c0))], 0.0
        rt["timeline"] = tl = []
        way = b if phase == "restore" else a                # done = everything arrives the backup's / primary's way again
        moved, prev, shs = None, c0, []
        prev_way = (c0[0], c0[2].get(way, 0))
        while now < limit:
            self._rt_sleep(POLL)
            cur, start = self._rt_counts(plan), now
            now = self._rt_now() - t0
            samples.append((now, cur[0], rxw(cur)))
            sh = routing.share((prev[0], rxw(prev)), (cur[0], rxw(cur)))          # what counts: failing, the backup way only
            shp = routing.share((prev[0], prev[2].get(b, 0)), (cur[0], cur[2].get(b, 0)))
            prev = cur
            if len(tl) < TIMELINE_MAX:
                tl.append([round(now, 1), None if sh is None else round(sh, 4), "%s-%s" % (ev, phase),
                           None if shp is None else round(shp, 4)])
            shs.append((start, routing.share((prev_way[0], prev_way[1]), (cur[0], cur[2].get(way, 0)))))
            prev_way = (cur[0], cur[2].get(way, 0))
            moved = routing.settled(shs, "full")
            if moved is not None and now - moved >= routing.STEADY:
                break
        o = routing.outage(samples, g["pps"])
        o.update(moved=None if moved is None else round(moved, 2), back=moved is not None, secs=round(now, 1),
                 action_s=round(t0 - t_act, 1))
        o["timeline"] = tl
        return o

    # ------------------------------------------------------------------ TRex / BIRD (replaced in tests)
    def _rt_now(self):
        return time.time()

    def _rt_sleep(self, secs):
        end = time.time() + secs
        while time.time() < end:
            if self._stop_req.is_set():
                raise _stopped()()
            time.sleep(min(0.1, max(0.0, end - time.time())))

    def _rt_open(self, plan):
        from trex.pybird.pybird_zmq_client import PyBirdClient
        c, a, b, g = self.client, plan["a"], plan["b"], plan["g"]
        with self.lock:
            c.reset(ports=[a, b])
            self._apply_ports()
            c.set_service_mode(ports=[a, b], enabled=True)
        self._bird = PyBirdClient(ip="127.0.0.1", port=4509)
        self._bird.connect()
        self._bird.acquire(force=True)
        self._rt_config(routing.bird_config(g, 0, None, None))
        self._rt_node(plan, "primary", True)
        if g["test"] == "converge":
            self._rt_node(plan, "backup", True)
        self._rt_full = bool(g.get("bfd"))                   # BFD: stay in full service mode (see the top)
        with self.lock:
            if not self._rt_full:
                c.set_service_mode(ports=[a, b], enabled=False, filtered=True, mask=MASK_NO_TCP_UDP | MASK_BGP)
            c.set_port_attr(ports=[a, b], promiscuous=True)       # traffic arrives for BIRD's MAC addresses
        self._rt_filtered, self._rt_n = True, 0

    def _rt_node(self, plan, who, present):
        """Add or remove a BIRD node. TRex only does that in full service mode, which would send all the test traffic to
        software: the traffic pauses meanwhile (well under a second; the clock of a measurement starts after)."""
        c, g, a, b = self.client, plan["g"], plan["a"], plan["b"]
        port, mac, ip = (b, routing.NODE_MACS[0], g["node4"]) if who == "primary" else (a, routing.NODE_MACS[1], g["backup4"])
        ip6 = None if g["ipver"] != 6 else g["node"] if who == "primary" else g["backup"]
        busy = getattr(self, "_rt_filtered", False) and not getattr(self, "_rt_full", False)
        running = busy and getattr(self, "_rt_n", 0)
        if running:
            self._rt_stop_traffic(plan)
        with self.lock:
            if busy:
                c.set_service_mode(ports=[a, b], enabled=True)
            if present:
                tags = self._tags(port)
                extra = dict(ipv6_enabled=True, ipv6=ip6, ipv6_subnet=g["subnet6"]) if ip6 else {}
                c.set_bird_node(node_port=port, mac=mac, ipv4=ip, ipv4_subnet=g["subnet"],
                                vlans=tags or None, tpids=([0x88A8, 0x8100] if len(tags) == 2 else [0x8100]) if tags else None, **extra)
                try:                                         # OSPFv3 names the interface: take TRex's name for it
                    info = c.set_namespace(port, method="get_nodes_info", macs_list=[mac])["result"]["nodes"][0]
                    g["if_" + who] = info.get("linux-veth-internal") or g.get("if_" + who)
                except Exception:
                    pass
            else:
                c.set_namespace(port, method="remove_node", mac=mac)
            if busy:
                c.set_service_mode(ports=[a, b], enabled=False, filtered=True, mask=MASK_NO_TCP_UDP | MASK_BGP)
        if running:
            self._rt_traffic(plan, running)

    def _rt_config(self, text):
        r = self._bird.set_config(new_cfg=text)
        if "error" in str(r).lower() and "success" not in str(r).lower():
            raise _RouteError("BIRD did not take its configuration: %s" % str(r)[:300])

    def _rt_states(self):
        return self._bird.get_protocols_info()

    def _rt_traffic(self, plan, n):
        """Continuous traffic from port a to one address in each of the first n prefixes, at the plan's rate."""
        c, a, g = self.client, plan["a"], plan["g"]
        stream = route_stream(g, n, self.port_cfg[a].get("ip"), self.port_cfg[a].get("ipv6"), self._tags(a))
        with self.lock:
            try:
                c.stop(ports=[a])
            except Exception:
                pass
            c.remove_all_streams(ports=[a])
            c.add_streams(stream, ports=[a])
            c.start(ports=[a], force=True)
        self._rt_n = n

    def _rt_stop_traffic(self, plan):
        self._rt_n = 0
        with self.lock:
            try:
                self.client.stop(ports=[plan["a"]])
                self.client.remove_all_streams(ports=[plan["a"]])
            except Exception:
                traceback.print_exc()

    def _rt_counts(self, plan):
        """(sent, received, {port: received}) so far, of this test's traffic."""
        with self.lock:
            fs = self.client.get_pgid_stats([ROUTE_PG]).get("flow_stats", {}).get(ROUTE_PG, {})
        rx = {int(k): int(v or 0) for k, v in (fs.get("rx_pkts") or {}).items() if str(k).isdigit()}
        return int((fs.get("tx_pkts") or {}).get("total", 0) or 0), sum(rx.values()), rx

    def _rt_close(self, plan):
        c, a, b = self.client, plan["a"], plan["b"]
        self._rt_filtered = False
        try:
            self._rt_stop_traffic(plan)
            with self.lock:
                c.set_service_mode(ports=[a, b], enabled=True)
                for port, mac in ((b, routing.NODE_MACS[0]), (a, routing.NODE_MACS[1])):
                    try:
                        c.set_namespace(port, method="remove_node", mac=mac)
                    except Exception:
                        pass
                c.set_port_attr(ports=[a, b], promiscuous=False)
                c.set_service_mode(ports=[a, b], enabled=False)
            if getattr(self, "_bird", None):
                try:
                    self._bird.set_empty_config()
                finally:
                    self._bird.release()
                    self._bird.disconnect()
        except Exception:
            traceback.print_exc()
        finally:
            self._bird = None

