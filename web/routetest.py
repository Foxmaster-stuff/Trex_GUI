"""
Routing tests (BGP / OSPF): the TRex side. See routing.py for what they measure.

TRex runs in its "routing" mode for these (trex-route.service: stateless TRex in software mode, with the Linux-based
stack and the BIRD server). Software mode is what lets the ports pass BGP and OSPF to BIRD while the test traffic
runs ("filtered" service mode); it counts packets in software, which is plenty for the rates these tests use. BIRD gets its own address on the routing port, and for the convergence test a backup address on the
traffic port, as "bird nodes" in TRex's BIRD namespace. While the traffic runs the ports stay in filtered service
mode: BGP (TCP 179), OSPF, ARP and ICMP go to BIRD and the Linux stack, the test traffic (UDP) stays on the fast path.

Everything that touches TRex or BIRD is in the _rt_* methods, so the tests can put a simulated router in their place.
"""
import ipaddress
import time
import traceback

import routing

try:
    from trex.stl.api import (STLStream, STLPktBuilder, STLTXCont, STLFlowStats, STLScVmRaw, STLVmFlowVar,
                              STLVmWrFlowVar, STLVmFixIpv4)
    from scapy.layers.l2 import Ether, Dot1Q
    from scapy.layers.inet import IP, UDP
except ImportError:                    # tests without TRex: harness stubs these
    pass

ROUTE_PG = 910                         # pg_id of the routing tests' traffic
POLL = 0.25                            # seconds between counter readings
CONNECT_WAIT = 120                     # seconds to wait for a BGP session
MASK_NO_TCP_UDP, MASK_BGP = 1, 2       # TRex service filter masks (trex_client.py)
TIMELINE_MAX = 1200                    # samples kept per phase


class _RouteError(Exception):
    pass


def _stopped():
    """engine._Stopped (engine.py imports this module, so it is looked up when needed)."""
    import engine
    return engine._Stopped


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
        g = routing.settings(prm, cb.get("ip"), cb.get("gw"), ca.get("ip"), ca.get("gw"))
        n = g["max_routes"] if g["test"] == "scale" else g["routes"]
        g["pps"] = g["pps"] or routing.default_pps(n)
        if g["test"] == "scale":
            est = 60 + sum(min(g["wait"], 10 + s / 2000.0) + 8 for s in g["steps"]) + min(g["wait"], 30)
        else:
            per = g["steady"] + 2 * min(g["wait"], (g.get("hold", g.get("dead", 40)) + 30)) + 10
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
                        "its own AS %d%s, and that it can reach %s."
                        % ("s" if len(bad) > 1 else "", CONNECT_WAIT,
                           "; ".join("%s: %s" % (w.replace("trex_", ""), " ".join(st.get(w, ("not running", ""))).strip()) for w in bad),
                           " and ".join(g[k] for k in ("node", "backup") if k in g), g["local_as"], g["peer_as"],
                           ", the password" if g.get("password") else "", g["neighbor"]))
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
                "(many routers need an import policy for eBGP), that port %d's gateway is the router, and that nothing filters UDP."
                % ("The BGP session is up, but" if g["protocol"] == "bgp" else "No traffic after %d s:" % g["wait"],
                   g["prefix"], g["plen"], plan["a"]))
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
        limit = g["wait"] + (hold or 0)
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
        with self.lock:
            c.set_service_mode(ports=[a, b], enabled=False, filtered=True, mask=MASK_NO_TCP_UDP | MASK_BGP)
            c.set_port_attr(ports=[a, b], promiscuous=True)       # traffic arrives for BIRD's MAC addresses
        self._rt_filtered, self._rt_n = True, 0

    def _rt_node(self, plan, who, present):
        """Add or remove a BIRD node. TRex only does that in full service mode, which would send all the test traffic to
        software: the traffic pauses meanwhile (well under a second; the clock of a measurement starts after)."""
        c, g, a, b = self.client, plan["g"], plan["a"], plan["b"]
        port, mac, ip = (b, routing.NODE_MACS[0], g["node"]) if who == "primary" else (a, routing.NODE_MACS[1], g["backup"])
        busy = getattr(self, "_rt_filtered", False)
        running = busy and getattr(self, "_rt_n", 0)
        if running:
            self._rt_stop_traffic(plan)
        with self.lock:
            if busy:
                c.set_service_mode(ports=[a, b], enabled=True)
            if present:
                tags = self._tags(port)
                c.set_bird_node(node_port=port, mac=mac, ipv4=ip, ipv4_subnet=g["subnet"],
                                vlans=tags or None, tpids=([0x88A8, 0x8100] if len(tags) == 2 else [0x8100]) if tags else None)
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
        first, last, step = routing.targets(g, n)
        tags = self._tags(a)
        l2 = Ether(type=0x88A8) if len(tags) == 2 else Ether()
        for v in tags:
            l2 = l2 / Dot1Q(vlan=v)
        base = l2 / IP(src=self.port_cfg[a]["ip"], dst=str(ipaddress.IPv4Address(first))) / UDP(sport=1025, dport=5001, chksum=0)
        pkt = base / ("x" * max(0, g["size"] - 4 - len(base)))
        vm = None
        if n > 1:
            vm = STLScVmRaw([STLVmFlowVar(name="d", min_value=first, max_value=last, size=4, op="inc", step=step),
                             STLVmWrFlowVar(fv_name="d", pkt_offset="IP.dst"), STLVmFixIpv4(offset="IP")])
        with self.lock:
            try:
                c.stop(ports=[a])
            except Exception:
                pass
            c.remove_all_streams(ports=[a])
            c.add_streams(STLStream(packet=STLPktBuilder(pkt=pkt, vm=vm), mode=STLTXCont(pps=g["pps"]),
                                    flow_stats=STLFlowStats(pg_id=ROUTE_PG)), ports=[a])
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

