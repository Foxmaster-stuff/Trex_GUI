"""
Security device benchmark after RFC 9411 ("Benchmarking Methodology for Network Security Device Performance",
2023, which replaces RFC 3511): the firewall's key numbers with real TCP/HTTP connections, in TRex's
realistic-traffic (ASTF) mode. Each part is a search for the highest rate at which the device still completes
the required share of connections (RFC 9411: at most 0.001 % may fail), then a longer run at that rate to confirm it.

  mix       throughput with an application traffic mix (RFC 9411 7.1)
  cps       TCP/HTTP connections per second: one GET of an object of 1, 4, 64 ... KB per connection, then close (7.2)
  http      HTTP throughput: persistent connections with 10 GETs each, objects of 64, 256 ... KB (7.3)
  latency   delay through the device at half the highest connection rate, with TRex's latency probes (7.4 asks for
            time to first / last byte; TRex's per-connection timing is in 10 ms steps, too coarse for that)
  conc      concurrent TCP connections: open them and keep them open until the device runs out of room (7.5)

This module is pure: settings, the HTTP messages and the search; the TRex side is in SecBenchMixin below,
whose _sb_* methods the tests replace with a simulated firewall.
"""
import math
import time
import traceback

PARTS = ("mix", "cps", "http", "latency", "conc")
PART_NAME = {"mix": "Throughput with an application mix", "cps": "TCP/HTTP connections per second",
             "http": "HTTP throughput", "latency": "Delay under load", "conc": "Concurrent TCP connections"}
SIZES = (1, 2, 4, 8, 16, 32, 64, 128, 256, 512, 1024)          # KB objects offered
DEFAULTS = {"parts": list(PARTS), "mix": "mix", "cps_sizes": [1, 4, 64], "http_sizes": [64, 256], "trans": 10,
            "start_cps": 1000, "max_cps": 10000000, "trial": 10, "precision": 5, "success_pct": 99.999,
            "confirm": 60, "lat_load": 50, "lat_secs": 60, "lat_pps": 1000, "conc_target": 100000,
            "conc_ramp": 60, "conc_hold": 30}
GAP = 4                      # seconds between trials, so the last trial's connections end
LINE_SHARE = 0.95            # at this share of the link the link is the limit, not the device
TCP_OVERHEAD = 700           # bytes per connection besides the HTTP messages: handshake, close, ACKs, headers


def _num(prm, k, lo, hi, what, cast=float):
    v = prm.get(k, DEFAULTS.get(k))
    try:
        v = cast(float(v))
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % what)
    if not lo <= v <= hi:
        raise ValueError("%s must be between %s and %s" % (what, format(lo, ","), format(hi, ",")))
    return v


def _sizes(prm, k, what):
    v = prm.get(k, DEFAULTS[k])
    try:
        v = sorted({int(x) for x in (v if isinstance(v, (list, tuple)) else str(v).split(","))})
    except (TypeError, ValueError):
        raise ValueError("%s must be a list of sizes in KB" % what)
    if not v or any(x not in SIZES for x in v):
        raise ValueError("%s: choose from %s KB" % (what, ", ".join(str(x) for x in SIZES)))
    return v


def settings(prm, mixes):
    """Check and complete the parameters. mixes: the names of the realistic traffic mixes."""
    g = {}
    parts = prm.get("parts", DEFAULTS["parts"])
    parts = [p for p in PARTS if p in (parts if isinstance(parts, (list, tuple)) else str(parts).split(","))]
    if not parts:
        raise ValueError("Choose at least one part of the benchmark")
    g["parts"] = parts
    if "mix" in parts:
        g["mix"] = str(prm.get("mix") or DEFAULTS["mix"])
        if g["mix"] not in mixes or g["mix"] == "custom":
            raise ValueError("Choose one of the traffic mixes for the application mix part")
    if "cps" in parts or "latency" in parts:
        g["cps_sizes"] = _sizes(prm, "cps_sizes", "Object sizes for connections per second")
    if "http" in parts:
        g["http_sizes"] = _sizes(prm, "http_sizes", "Object sizes for HTTP throughput")
        g["trans"] = _num(prm, "trans", 2, 1000, "Requests per connection", int)
    g["start_cps"] = _num(prm, "start_cps", 10, 10000000, "The first rate to try")
    g["max_cps"] = _num(prm, "max_cps", 100, 50000000, "The highest rate to try")
    if g["max_cps"] <= g["start_cps"]:
        raise ValueError("The highest rate to try must be above the first one")
    g["trial"] = _num(prm, "trial", 3, 300, "Each step", int)
    g["precision"] = _num(prm, "precision", 1, 50, "The accuracy")
    g["success_pct"] = _num(prm, "success_pct", 90, 100, "The connections that must succeed")
    g["confirm"] = _num(prm, "confirm", 0, 3600, "The confirmation run", int)
    if "latency" in parts:
        g["lat_load"] = _num(prm, "lat_load", 1, 100, "The load for the delay", int)
        g["lat_secs"] = _num(prm, "lat_secs", 10, 3600, "The delay run", int)
        g["lat_pps"] = _num(prm, "lat_pps", 10, 100000, "The delay probes per second", int)
    if "conc" in parts:
        g["conc_target"] = _num(prm, "conc_target", 100, 50000000, "Open connections to try", int)
        g["conc_ramp"] = _num(prm, "conc_ramp", 5, 3600, "The ramp-up time", int)
        g["conc_hold"] = _num(prm, "conc_hold", 5, 3600, "The hold time", int)
    return g


# ------------------------------------------------------------------ the HTTP messages
def request(kb):
    return ("GET /trex-%dk HTTP/1.1\r\nHost: trex\r\nUser-Agent: trex-rfc9411\r\n\r\n" % kb).encode()


def response_head(kb):
    return ("HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: %d\r\n\r\n" % (kb * 1024)).encode()


def conn_bytes(kb, trans=1):
    """About how many bytes one connection moves on the wire (both ways)."""
    return trans * (len(request(kb)) + len(response_head(kb)) + kb * 1024 * 1.04) + TCP_OVERHEAD


def specs(g):
    """Every search the benchmark runs, in order: [(part, key, spec)]. spec: what the profile does."""
    out = []
    for p in g["parts"]:
        if p == "mix":
            out.append(("mix", "mix", {"type": "mix", "mix": g["mix"]}))
        elif p == "cps":
            out += [("cps", "cps-%d" % kb, {"type": "http", "kb": kb, "trans": 1}) for kb in g["cps_sizes"]]
        elif p == "http":
            out += [("http", "http-%d" % kb, {"type": "http", "kb": kb, "trans": g["trans"]}) for kb in g["http_sizes"]]
    return out


def start_rate(spec, g, line_gbps, bpc):
    """The first rate of a search: the user's for connections per second, about 2 % of the link for throughput."""
    if spec["type"] == "http" and spec["trans"] > 1 or spec["type"] == "mix":
        return max(10.0, min(g["max_cps"] / 2, 0.02 * line_gbps * 1e9 / 8 / bpc))
    return g["start_cps"]


def search_steps(g):
    """Trials of one search, at most about: doubling (from 2 % of the link about 6; more for connections) and narrowing."""
    return 10 + max(1, math.ceil(math.log2(100.0 / g["precision"])))


def estimate(g):
    """Seconds, at most about."""
    per = search_steps(g) * (g["trial"] + GAP + 2) + (g["confirm"] + GAP if g["confirm"] else 0)
    n = len(specs(g))
    t = 20 + n * per
    if "latency" in g["parts"]:
        t += g["lat_secs"] + GAP + (0 if "cps" in g["parts"] else per)
    if "conc" in g["parts"]:
        t += g["conc_ramp"] + g["conc_hold"] + 15
    return int(t)


def passed(row, g):
    return (not row["tester_limited"]) and row["att"] > 0 and row["success_pct"] >= g["success_pct"]


class _Stop(Exception):
    pass


class SecBenchMixin:
    # ------------------------------------------------------------------ plan
    def _plan_rfc9411(self, prm):
        import realtraffic
        pairs, crange, srange, per_pair = self._conn_common(prm)
        g = settings(prm, realtraffic.MIXES)
        if "conc" in g["parts"]:
            import ipaddress
            n_cl = (int(ipaddress.IPv4Address(crange[1])) - int(ipaddress.IPv4Address(crange[0])) + 1) * len(pairs)
            if g["conc_target"] > n_cl * 60000:
                raise ValueError("%s open connections need more client addresses: each address can hold about 60,000. "
                                 "Widen the client range." % format(g["conc_target"], ","))
        est = estimate(g)
        summary = dict(g, pairs=pairs, client_range="-".join(crange), server_range="-".join(srange), per_pair=per_pair,
                       estimate=est, searches=[k for _, k, _ in specs(g)])
        return {"g": g, "pairs": pairs, "crange": crange, "srange": srange, "duration": est, "summary": summary}

    # ------------------------------------------------------------------ run
    def _run_rfc9411(self, plan, t):
        g = plan["g"]
        t["phase"] = "running"
        res = {"parts": {}, "line_gbps": self._sb_line(plan)}
        b = t["bench"] = {"part": None, "search": None, "done": [], "results": res["parts"]}
        try:
            self._sb_open(plan)
            for part, key, spec in specs(g):
                b["part"], b["search"] = part, key
                res["parts"][key] = self._sb_search(plan, t, key, spec)
                b["done"].append(key)
            if "latency" in g["parts"]:
                b["part"], b["search"] = "latency", "latency"
                res["parts"]["latency"] = self._sb_latency_part(plan, t, res["parts"])
                b["done"].append("latency")
            if "conc" in g["parts"]:
                b["part"], b["search"] = "conc", "conc"
                self._set("running", "Concurrent connections: opening %s and keeping them open" % format(g["conc_target"], ","))
                res["parts"]["conc"] = self._sb_conc(plan, t)
                b["done"].append("conc")
        except _Stop:
            t["stopped_by_user"] = True
            res["stopped"] = True
        finally:
            b["part"] = b["search"] = None
            b["current"] = None
            try:
                self._sb_close(plan)
            except Exception:
                traceback.print_exc()
        t["result"] = res
        t["phase"] = "done"

    def _sb_search(self, plan, t, key, spec):
        """Double the rate until the device fails, narrow in to `precision`, then confirm the best rate for longer."""
        g = plan["g"]
        line = self._sb_line(plan)
        bpc = conn_bytes(spec["kb"], spec["trans"]) if spec["type"] == "http" else self._sb_mix_bytes(spec)
        rows = []
        out = {"spec": spec, "rows": rows, "bytes_per_conn": int(bpc)}
        t["bench"]["current"] = {"key": key, "rows": rows}

        def trial(rate, secs=None, confirm=False):
            if self._stop_req.is_set():
                raise _Stop()
            what = PART_NAME["cps" if key.startswith("cps") else "http" if key.startswith("http") else "mix"]
            self._set("running", "%s%s: %s %s new connections per second" % (
                what, "" if spec["type"] == "mix" else ", %d KB" % spec["kb"], "confirming" if confirm else "trying",
                format(int(rate), ",")))
            r = self._sb_trial(plan, t, spec, rate, secs or g["trial"])
            r.update(rate=round(rate), confirm=confirm)
            r["line"] = line and r["down_gbps"] >= LINE_SHARE * line
            r["passed"] = passed(r, g)
            rows.append(r)
            return r

        rate, lo, hi, limit = start_rate(spec, g, line, bpc), None, None, None
        while True:
            r = trial(rate)
            if r["tester_limited"]:
                limit = "tester"
                break
            if not r["passed"]:
                hi = rate
                break
            lo = rate
            if r["line"]:
                limit = "line"
                break
            if rate >= g["max_cps"]:
                limit = "max"
                break
            rate = min(g["max_cps"], rate * 2)
        if lo is not None and hi is not None:
            while (hi - lo) / hi * 100 > g["precision"]:
                rate = (lo + hi) / 2.0
                r = trial(rate)
                if r["tester_limited"]:
                    limit = "tester"
                    break
                if r["passed"]:
                    lo = rate
                else:
                    hi = rate
        if hi is not None and limit is None:
            limit = "device"
        top = None
        if lo and g["confirm"]:
            c = trial(lo, g["confirm"], confirm=True)
            if not c["passed"] and not c["tester_limited"]:       # one step down, as RFC 9411 does after a failed sustain
                c = trial(lo * 0.9, g["confirm"], confirm=True)
            out["confirmed"] = c["passed"]
            top = c if c["passed"] else None
            if top is None:
                out["note"] = "the best rate found did not hold up for %s, nor 10 %% below it" % _dur(g["confirm"])
        elif lo:
            top = max((r for r in rows if r["passed"]), key=lambda r: r["rate"])
        out.update(best_cps=top["rate"] if top else None, limited_by=limit,
                   first_fail=round(hi) if hi else None,
                   gbps=round(top["down_gbps"] + top["up_gbps"], 3) if top else None,
                   down_gbps=top["down_gbps"] if top else None,
                   trans_s=round(top["conn"] * spec.get("trans", 1) / top["secs"]) if top and top.get("secs") else None)
        t["bench"]["current"] = None
        return out

    def _sb_latency_part(self, plan, t, done):
        """Delay through the device at lat_load % of the highest connection rate with the smallest object."""
        g = plan["g"]
        kb = g["cps_sizes"][0]
        key = "cps-%d" % kb
        if key not in done:                                  # the connection rate was not measured: find it first
            done[key] = self._sb_search(plan, t, key, {"type": "http", "kb": kb, "trans": 1})
        best = done[key].get("best_cps")
        if not best:
            return {"error": "no connection rate to load the device with: the connections-per-second search found none"}
        rate = best * g["lat_load"] / 100.0
        self._set("running", "Delay under load: %s connections per second (%d %% of the most) with %d probes per second"
                  % (format(int(rate), ","), g["lat_load"], g["lat_pps"]))
        r = self._sb_trial(plan, t, {"type": "http", "kb": kb, "trans": 1}, rate, g["lat_secs"], latency=g["lat_pps"])
        r.update(rate=round(rate), kb=kb, load=g["lat_load"], passed=passed(r, g))
        return r

    # ------------------------------------------------------------------ TRex (replaced in tests)
    def _sb_line(self, plan):
        """Gbit/s of the links in the server-to-client direction, all pairs together."""
        try:
            return float(sum(self.port_info[2 * k].get("speed") or 0 for k in plan["pairs"]))
        except Exception:
            return 0.0

    def _sb_mix_bytes(self, spec):
        import realtraffic
        return realtraffic.bytes_per_conn(realtraffic.mix_caps(spec["mix"], None))

    def _sb_open(self, plan):
        with self.lock:
            self.client.reset()
            self._apply_ports()
        self._sb_loaded, self._sb_t0 = None, time.time()

    def _sb_profile(self, plan, spec, rate):
        """-> (profile, mult) for spec at `rate` connections per second."""
        from trex.astf.api import (ASTFProgram, ASTFIPGen, ASTFIPGenGlobal, ASTFIPGenDist, ASTFTemplate,
                                   ASTFTCPClientTemplate, ASTFTCPServerTemplate, ASTFProfile)
        if spec["type"] == "mix":
            profile, mult, _ = self._astf_profile({"profile": spec["mix"], "crange": plan["crange"], "srange": plan["srange"], "cps": rate})
            return profile, mult
        req, head, n = request(spec["kb"]), response_head(spec["kb"]), spec["trans"]
        body = head + b"x" * (spec["kb"] * 1024)
        pc, ps = ASTFProgram(), ASTFProgram()
        if n > 1:
            pc.set_var("n", n)
            pc.set_label("again:")
            ps.set_var("n", n)
            ps.set_label("again:")
        pc.send(req)
        pc.recv(len(body), clear=n > 1)
        ps.recv(len(req), clear=n > 1)
        ps.send(body)
        if n > 1:
            pc.jmp_nz("n", "again:")
            ps.jmp_nz("n", "again:")
        ps.wait_for_peer_close()
        ip_gen = ASTFIPGen(glob=ASTFIPGenGlobal(ip_offset="1.0.0.0"),
                           dist_client=ASTFIPGenDist(ip_range=plan["crange"], distribution="seq"),
                           dist_server=ASTFIPGenDist(ip_range=plan["srange"], distribution="seq"))
        tmpl = ASTFTemplate(client_template=ASTFTCPClientTemplate(program=pc, ip_gen=ip_gen, cps=1),
                            server_template=ASTFTCPServerTemplate(program=ps))
        return ASTFProfile(default_ip_gen=ip_gen, templates=tmpl), rate

    def _sb_trial(self, plan, t, spec, rate, secs, latency=0):
        """Run spec at `rate` for `secs` seconds. -> the counters of that run."""
        c = self.client
        mask = sum(1 << (2 * k) for k in plan["pairs"])
        used = [p for k in plan["pairs"] for p in (2 * k, 2 * k + 1)]
        key = repr(sorted(spec.items()))
        profile, mult = self._sb_profile(plan, spec, rate)
        if getattr(self, "_sb_ran", False):
            time.sleep(GAP)
        self._sb_ran = True
        with self.lock:
            if self._sb_loaded != key:
                c.reset()
                self._apply_ports()
                c.load_profile(profile)
                self._sb_loaded = key
            c.clear_stats()
            t0 = time.time()
            c.start(mult=mult, duration=secs, nc=True, block=False, client_mask=mask)
            if latency:
                c.start_latency(mult=latency, src_ipv4=plan["crange"][0], dst_ipv4=plan["srange"][0],
                                ports_mask=sum(1 << p for p in used))
        try:
            self._sample_loop(t, lambda: any(v not in ("STATE_IDLE", "STATE_LOADED") for v in c.get_profiles_state().values()),
                              secs, self._conn_extra(), t_offset=time.time() - getattr(self, "_sb_t0", time.time()))
        finally:
            with self.lock:
                try:
                    c.stop(block=True)
                except Exception:
                    pass
            took = max(0.1, time.time() - t0)
        if t.get("stopped_by_user"):
            raise _Stop()
        time.sleep(1.0)
        with self.lock:
            st = c.get_stats(skip_zero=False)
            lat = None
            if latency:
                try:
                    ls = c.get_latency_stats(skip_zero=False)
                    lat = _latency(ls, used)
                finally:
                    try:
                        c.stop_latency()
                    except Exception:
                        traceback.print_exc()
        k = self._conn_counters(st)
        secs_run = min(took, secs + 1.0)
        rx = lambda ports: sum(st[p].get("ibytes", 0) for p in ports) * 8 / secs_run / 1e9
        clients, servers = [2 * kk for kk in plan["pairs"]], [2 * kk + 1 for kk in plan["pairs"]]
        out = {"secs": round(secs_run, 1), "att": k["att"], "conn": k["conn"],
               "success_pct": round(100.0 * k["conn"] / k["att"], 4) if k["att"] else 0.0,
               "reached_cps": round(k["att"] / float(secs)), "drops": k["drops"], "timeouts": k["rexmit"], "errors": k["errs"],
               "down_gbps": round(rx(clients), 3), "up_gbps": round(rx(servers), 3),
               "tester_limited": k["att"] < 0.9 * rate * secs or self._tester_limited(k["errs"])}
        if lat is not None:
            out["latency"] = lat
        return out

    def _sb_conc(self, plan, t):
        g = plan["g"]
        cplan = {"pairs": plan["pairs"], "crange": plan["crange"], "srange": plan["srange"], "target": g["conc_target"],
                 "ramp": g["conc_ramp"], "hold": g["conc_hold"], "rate": g["conc_target"] / float(g["conc_ramp"])}
        sub = {}
        if getattr(self, "_sb_ran", False):
            time.sleep(GAP)
        self._sb_loaded = None
        self._run_concmax(cplan, sub)
        if sub.get("stopped_by_user"):
            raise _Stop()
        return sub.get("result") or {}

    def _sb_close(self, plan):
        self._sb_ran = False
        self._sb_loaded = None
        with self.lock:
            try:
                self.client.stop(block=False)
                self.client.reset()
            except Exception:
                traceback.print_exc()


def _latency(ls, ports):
    """TRex ASTF latency stats -> {avg, max, jitter} in µs (the worst port) and the probes sent / received."""
    rows = [ls[p] for p in ports if p in ls] or list(ls.values())
    if not rows:
        return None
    h = lambda r, k: (r.get("hist") or {}).get(k) or 0
    s = lambda r, k: (r.get("stats") or {}).get(k) or 0
    return {"avg": round(max(h(r, "s_avg") for r in rows), 1), "max": max(h(r, "max_usec") for r in rows),
            "jitter": max(s(r, "m_jitter") for r in rows), "sent": sum(s(r, "m_tx_pkt_ok") for r in rows),
            "received": sum(s(r, "m_pkt_ok") for r in rows)}


def _dur(s):
    s = int(round(s))
    return "%d s" % s if s < 120 else "%d min" % (s // 60) if not s % 60 else "%d min %d s" % (s // 60, s % 60)
