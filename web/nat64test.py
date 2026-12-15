"""
NAT64 / 464XLAT test, the TRex side (see nat64.py for the packets and the checks). Engine mixes this in.

Every exchange of single packets (translation check, learning the pool mappings, the idle timeout) runs in service
mode with a capture on both ports: _nat_exchange and _nat_learn, which the tests replace with a simulated translator.
Throughput reuses the packet size sweep (Engine._run_sweep) with nat64 packets; the session scale is a step search
like the GTP-U tunnel scale.
"""
import ipaddress
import math
import time
import traceback

import health
import nat64

try:
    from trex.stl.api import (STLStream, STLPktBuilder, STLTXSingleBurst, STLScVmRaw, STLVmFlowVar, STLVmWrFlowVar,
                              STLVmFixIpv4)
except ImportError:                    # tests without TRex: harness stubs these
    pass

LISTEN, TAIL = 1.0, 1.5                # seconds of capture before sending and after the last packet


def _stopped():
    import engine
    return engine._Stopped


class Nat64Mixin:
    # ------------------------------------------------------------------ plan
    def _plan_nat64(self, prm):
        import engine as E
        pairs = self._pairs_param(prm)[:1]
        a, b = 2 * pairs[0], 2 * pairs[0] + 1
        g = nat64.settings(prm, self.port_cfg[a].get("ipv6"), self.port_cfg[b].get("ip"))
        if g["setup"] == "stateful":
            g["parts"] = [p for p in g["parts"] if p in nat64.PARTS]
        else:
            g["parts"] = [p for p in g["parts"] if p in ("check", "throughput")]
        direction, dirs = self._directions(prm.get("direction", "both"), pairs)
        if g["setup"] == "stateful" and direction == "ba" and "throughput" in g["parts"]:
            raise ValueError("A stateful translator only answers what its IPv6 side started: choose both directions "
                             "or IPv6 to IPv4 only")
        if not self.port_cfg[b].get("ip"):
            raise ValueError("Port %d (the IPv4 side) needs an IPv4 address. Add one under Change port settings." % b)
        sizes = prm.get("sizes") or nat64.SIZES
        sweep = None
        n_tp = nat64.max_sessions(g, g["sessions"])
        if "throughput" in g["parts"]:
            sweep = self._plan_sweep({"pairs": pairs, "direction": direction, "dscp": prm.get("dscp", 0), "sizes": sizes,
                                      "method": prm.get("method", "search"), "rate": prm.get("rate", 100),
                                      "trial": prm.get("trial", 10), "tolerance": prm.get("tolerance", 0),
                                      "precision": prm.get("precision", 1), "flows": 1, "latency": False})
            sweep["pkt"]["nat64"] = dict(g, n=n_tp, map=None)
            self._check_sizes(sweep["sizes"], sweep["dirs"], sweep["pkt"])
        scale = None
        if "sessions" in g["parts"]:
            try:
                sc = {"rate": float(prm.get("scale_rate", 10)), "size": int(prm.get("scale_size", 148)),
                      "trial": int(prm.get("scale_trial", 20)), "max": int(prm.get("scale_max", 1000000))}
            except (TypeError, ValueError):
                raise ValueError("The session scale settings must be numbers")
            if not 0 < sc["rate"] <= 100:
                raise ValueError("The session scale speed must be between 0 and 100 % of the line")
            if not 2 <= sc["trial"] <= 600:
                raise ValueError("Each session scale step must last between 2 and 600 seconds")
            if not 1000 <= sc["max"] <= nat64.MAX_SESSIONS:
                raise ValueError("The most sessions to try must be between 1,000 and %s" % format(nat64.MAX_SESSIONS, ","))
            if nat64.max_sessions(g, sc["max"]) < sc["max"]:
                raise ValueError("The IPv6 clients from %s leave room for only %s sessions: start lower in the last 32 bits"
                                 % (g["client6"], format(nat64.max_sessions(g, sc["max"]), ",")))
            sc["counts"] = nat64.scale_counts(sc["max"])
            scale = sc
            self._check_sizes([sc["size"]], [(a, b)], {"ipv6": False, "dscp": 0, "nat64": g})
        used = [a, b]
        est = 10
        if "check" in g["parts"]:
            est += 2 * (LISTEN + TAIL + 3)
        if sweep:
            est += sweep["duration"] + (n_tp / float(nat64.LEARN_PPS) + LISTEN + TAIL + 3 if g["setup"] == "stateful" and direction != "ab" else 0)
        if scale:
            est += nat64.scale_steps_max(scale["max"]) * (scale["trial"] + E.SWEEP_GAP + 2)
        if "timeout" in g["parts"]:
            est += g["max_idle"] + 2 * (LISTEN + TAIL + 3) * len(g["idle_times"])
        summary = {"setup": g["setup"], "parts": g["parts"], "prefix": g["prefix"], "server4": g["server4"], "pairs": pairs,
                   "direction": direction, "estimate": int(est)}
        if g["setup"] == "stateful":
            summary.update(client6=g["client6"], pool=g["pool"])
            if "timeout" in g["parts"]:
                summary.update(max_idle=g["max_idle"], idle_times=g["idle_times"])
        else:
            summary.update(v6_prefix=g["v6_prefix"], hosts4=g["hosts4"])
        if sweep:
            s = sweep["summary"]
            summary.update({k: s[k] for k in ("sizes", "method", "rate", "trial", "tolerance", "precision") if k in s}, sessions=n_tp)
        if scale:
            summary.update(scale_rate=scale["rate"], scale_size=scale["size"], scale_trial=scale["trial"], scale_max=scale["max"])
        if g["notes"]:
            summary["notes"] = g["notes"]
        return {"g": g, "pairs": pairs, "a": a, "b": b, "used": used, "dirs": dirs, "direction": direction,
                "sweep": sweep, "scale": scale, "duration": int(est), "summary": summary}

    # ------------------------------------------------------------------ run
    def _run_nat64(self, plan, t):
        g = plan["g"]
        t["phase"] = "running"
        nt = t["nat"] = {"part": None, "steps": [], "current": None, "check": None, "timeout": None}
        res, parts = {"notes": g["notes"]}, []
        try:
            if "check" in g["parts"]:
                nt["part"] = "check"
                res["check"] = nt["check"] = self._nat_check(plan)
            if plan["sweep"]:
                nt["part"] = "throughput"
                sw = plan["sweep"]
                opts = sw["pkt"]["nat64"]
                if g["setup"] == "stateful" and any(tx == plan["b"] for tx, _ in sw["dirs"]):
                    self._set("running", "Learning the translator's mappings for %s sessions" % format(opts["n"], ","))
                    m = self._nat_learn(plan, opts["n"])
                    res["learn"] = {"sessions": opts["n"], "learned": len(m),
                                    "pool_addrs": sorted({x[0] for x in m}, key=lambda s: ipaddress.IPv4Address(s))[:50],
                                    "addrs": len({x[0] for x in m})}
                    if not m:
                        raise _NatError("No test packet got through the translator, so TRex could not learn where to send "
                                        "the answers. Check the routes and the NAT64 prefix (the translation check shows more).")
                    sw["pkt"]["nat64"] = dict(opts, n=len(m), map=m)
                self._run_sweep(sw, t)
                res["throughput"] = t["result"]["rows"]
                parts.append(t["result"].get("tester"))
                t["phase"], t["result"] = "running", None
                if t.get("stopped_by_user"):
                    raise _stopped()()
            if plan["scale"]:
                nt["part"] = "sessions"
                self._nat_scale(plan, t, nt, parts)
                res["sessions"] = nt.get("res")
            if "timeout" in g["parts"]:
                nt["part"] = "timeout"
                res["timeout"] = nt["timeout"] = self._nat_timeout(plan, nt)
        except _NatError as e:
            res["error"] = str(e)
        except _stopped():
            t["stopped_by_user"] = True
            if plan["scale"] and nt.get("res"):
                res["sessions"] = nt["res"]
        nt["part"], nt["current"] = None, None
        res["tester"] = health.merge(parts)
        t["result"] = res
        t["phase"] = "done"

    def _nat_check(self, plan):
        g, a, b = plan["g"], plan["a"], plan["b"]
        self._set("running", "Translation check: UDP, TCP and ICMP echo from the IPv6 side")
        probes = nat64.check_probes(g, self._tags(a), self._tags(b))
        pk = self._nat_exchange(plan, [dict(p, tx=a) for p in probes])
        up = nat64.check_up(g, probes, pk, b)
        self._set("running", "Translation check: the answers from the IPv4 side")
        ans = nat64.answers(g, probes, up, self._tags(b))
        pk2 = self._nat_exchange(plan, [dict(x, tx=b) for x in ans]) if ans else []
        down = nat64.check_down(g, ans, pk2, a)
        ok, problems = nat64.check_verdict(up, down, g)
        return {"up": up, "down": down, "passed": ok, "problems": problems}

    def _nat_scale(self, plan, t, nt, parts):
        """More and more sessions at once, IPv6 to IPv4 only: 1,000, then 4 times more each step; after the first
        step with loss, narrow in between the last good and that count."""
        import engine as E
        sc, g = plan["scale"], plan["g"]
        steps = nt["steps"]
        res = nt["res"] = {"rate": sc["rate"], "size": sc["size"], "trial": sc["trial"], "max": sc["max"], "steps": steps,
                           "max_ok": None, "first_fail": None}
        t0 = time.time()
        up = [(plan["a"], plan["b"])]

        def trial(n):
            if self._stop_req.is_set():
                raise _stopped()()
            time.sleep(self.step_gap)
            opts = {"ipv6": False, "dscp": 0, "nat64": dict(g, n=n, map=None)}
            streams, _ = self._stream_rates(up, [(sc["size"], 1)], "percent", sc["rate"])
            nt["current"] = {"sessions": n, "step": len(steps) + 1}
            self._set("running", "Sessions: %s at once, %d-byte frames at %g %% of the line" % (format(n, ","), sc["size"], sc["rate"]))
            r = self._stl_trial({"mix": [(sc["size"], 1)], "streams": streams, "duration": sc["trial"], "flows": 1,
                                 "latency": False, "pkt": opts}, t, t_offset=time.time() - t0)
            if t.get("stopped_by_user"):
                raise _stopped()()
            d = r["directions"][0]
            ok = d["sent"] > 0 and d["received"] > 0 and d["loss_pct"] <= 1e-9
            th = r.get("tester") or {}
            parts.append(th)
            steps.append({"sessions": n, "loss_pct": d["loss_pct"], "passed": ok, "got": d["received"], "sent": d["sent"],
                          "tester": bool(th.get("limited"))})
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
            mid = nat64.between(res["max_ok"], res["first_fail"])
            if mid is None:
                break
            trial(mid)
        nt["current"] = None
        res["new_per_s"] = None
        return res

    def _nat_timeout(self, plan, nt):
        """One UDP mapping per idle time: open them all, then after each idle time send one answer to its mapping
        (once only: an answer may refresh it) and see whether it reaches the IPv6 side."""
        g, a, b = plan["g"], plan["a"], plan["b"]
        times = g["idle_times"]
        res = {"checks": [{"idle": s, "alive": None} for s in times], "max_idle": g["max_idle"]}
        nt["timeout"] = res
        self._set("running", "Mapping timeout: opening %d UDP mappings" % len(times))
        t0 = self._nat_now() + LISTEN                     # when the probes go out
        pk = self._nat_exchange(plan, [{"tx": a, "bytes": nat64.timeout_probe(g, i, self._tags(a))} for i in range(len(times))])
        maps = {}
        for i in range(len(times)):
            d = nat64.timeout_seen(pk, b, i, True)
            if d:
                maps[i] = {"addr": d["src"], "port": d["l4"]["sport"]}
        if not maps:
            res["error"] = "no mapping was made: nothing got through to the IPv4 side"
            return res
        for i, s in enumerate(times):
            if i not in maps:
                res["checks"][i]["alive"] = None
                continue
            wait = t0 + s - LISTEN - self._nat_now()
            self._set("running", "Mapping timeout: waiting until the mapping has been idle %s" % _secs(s))
            if wait > 0 and not self._nat_wait(wait):
                raise _stopped()()
            pk = self._nat_exchange(plan, [{"tx": b, "bytes": nat64.timeout_answer(g, i, maps[i], self._tags(b))}])
            res["checks"][i]["alive"] = bool(nat64.timeout_seen(pk, a, i, False))
            res["checks"][i]["at"] = round(self._nat_now() - t0, 1)
        res["lasted"], res["gone"] = nat64.timeout_text(res["checks"])
        return res

    # ------------------------------------------------------------------ packets for the sweep and the scale steps
    def _nat_data_pkt(self, tx, rx, size, opts):
        g = opts["nat64"]
        n = g.get("n") or 1
        up = tx % 2 == 0
        tags = self._tags(tx)
        off = nat64.offsets(g, len(tags), up)
        ins = []
        if up:
            buf = nat64.up_frame(g, 0, size, tags, tc=opts.get("dscp", 0) << 2)
            if n > 1:
                low = int.from_bytes(buf[off["addr"]:off["addr"] + 4], "big")
                ins = [STLVmFlowVar(name="ad", min_value=low, max_value=low + n - 1, size=4, op="inc", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="ad", pkt_offset=off["addr"]),
                       STLVmFlowVar(name="cp", min_value=nat64.COMP - n + 1, max_value=nat64.COMP, init_value=nat64.COMP, size=4,
                                    op="dec", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"])]
        else:
            m = g.get("map")
            buf = nat64.down_frame(g, 0, size, tags, tos=opts.get("dscp", 0) << 2, mapping=m)
            if n > 1 and g["setup"] == "stateful":
                ins = [STLVmFlowVar(name="ad", value_list=[int(ipaddress.IPv4Address(x[0])) for x in m[:n]], size=4, op="inc", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="ad", pkt_offset=off["addr"]),
                       STLVmFlowVar(name="dp", value_list=[x[1] for x in m[:n]], size=2, op="inc", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="dp", pkt_offset=off["dport"]),
                       STLVmFlowVar(name="cp", value_list=[nat64.down_comp(x[0], x[1]) for x in m[:n]], size=4, op="inc", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"]),
                       STLVmFixIpv4(offset=off["l3"])]
            elif n > 1:
                low = int(ipaddress.IPv4Address(g["hosts4"]))
                ins = [STLVmFlowVar(name="ad", min_value=low, max_value=low + n - 1, size=4, op="inc", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="ad", pkt_offset=off["addr"]),
                       STLVmFlowVar(name="cp", min_value=nat64.COMP - n + 1, max_value=nat64.COMP, init_value=nat64.COMP, size=4,
                                    op="dec", split_to_cores=False),
                       STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"]),
                       STLVmFixIpv4(offset=off["l3"])]
        return STLPktBuilder(pkt_buffer=buf, vm=STLScVmRaw(ins) if ins else None)

    # ------------------------------------------------------------------ TRex (replaced in tests)
    def _nat_now(self):
        return time.time()

    def _nat_wait(self, secs):
        return self._diag_wait(secs)

    def _nat_exchange(self, plan, frames):
        """Send each frame once ({"tx", "bytes"}), in service mode, and capture what both ports receive."""
        c = self.client
        used = plan["used"]
        pkts, by_tx = [], {}
        for i, f in enumerate(frames):
            by_tx.setdefault(f["tx"], []).append(STLStream(packet=STLPktBuilder(pkt_buffer=f["bytes"]), name="n%d" % i,
                                                           mode=STLTXSingleBurst(total_pkts=1, pps=20)))
        try:
            with self.lock:
                c.reset(ports=used)
                self._apply_ports()
                c.set_service_mode(ports=used, enabled=True)
                for tx, ss in by_tx.items():
                    c.add_streams(ss, ports=[tx])
                cap = c.start_capture(rx_ports=used, limit=len(frames) * 8 + 2000)
            ok = self._diag_wait(LISTEN)
            if ok and by_tx:
                with self.lock:
                    c.start(ports=list(by_tx), force=True)
                ok = self._diag_wait(TAIL)
            with self.lock:
                try:
                    c.stop(ports=list(by_tx))
                except Exception:
                    pass
                c.stop_capture(cap["id"], output=pkts)
        finally:
            with self.lock:
                try:
                    c.set_service_mode(ports=used, enabled=False)
                    c.remove_all_streams(ports=used)
                except Exception:
                    traceback.print_exc()
        if not ok:
            raise _stopped()()
        return pkts

    def _nat_learn(self, plan, n):
        """Send one packet of each of n sessions from the IPv6 side and read the pool address and port each got.
        -> [(address, port)] in session order (only the sessions that got through)."""
        c = self.client
        g, a, b = plan["g"], plan["a"], plan["b"]
        size = 148
        pkt = self._nat_data_pkt(a, b, size, {"ipv6": False, "dscp": 0, "nat64": dict(g, n=n)})
        secs = n / float(nat64.LEARN_PPS)
        pkts = []
        try:
            with self.lock:
                c.reset(ports=plan["used"])
                self._apply_ports()
                c.set_service_mode(ports=plan["used"], enabled=True)
                c.add_streams([STLStream(packet=pkt, mode=STLTXSingleBurst(total_pkts=n, pps=nat64.LEARN_PPS), name="learn")], ports=[a])
                cap = c.start_capture(rx_ports=[b], limit=n * 2 + 2000)
            ok = self._diag_wait(LISTEN)
            if ok:
                with self.lock:
                    c.start(ports=[a], force=True)
                ok = self._diag_wait(secs + TAIL)
            with self.lock:
                try:
                    c.stop(ports=[a])
                except Exception:
                    pass
                c.stop_capture(cap["id"], output=pkts)
        finally:
            with self.lock:
                try:
                    c.set_service_mode(ports=plan["used"], enabled=False)
                    c.remove_all_streams(ports=plan["used"])
                except Exception:
                    traceback.print_exc()
        if not ok:
            raise _stopped()()
        return learned(g, pkts, b, n)


def learned(g, pkts, port4, n):
    got = {}
    for c in pkts:
        if c.get("port") != port4:
            continue
        d = nat64.parse(c["binary"])
        if not d or d["ver"] != 4 or d["proto"] != 17:
            continue
        k = nat64.session_of(d["payload"], g)
        if k is not None and k < n and k not in got:
            got[k] = (d["src"], d["l4"]["sport"])
    return [got[k] for k in sorted(got)]


class _NatError(Exception):
    pass


def _secs(s):
    s = int(round(s))
    return "%d s" % s if s < 120 else "%d min" % (s // 60) if not s % 60 else "%d min %d s" % (s // 60, s % 60)
