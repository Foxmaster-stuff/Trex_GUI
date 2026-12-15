"""
Emulated clients (TRex EMU), the TRex side. See emu.py for what the tests measure.

TRex runs in its "emulated clients" mode for these (trex-emu.service: stateless TRex in software mode with the EMU
channel, and the EMU server next to it). Port A, where the clients are, stays in filtered service mode: ARP, IPv6
neighbour discovery, ICMP, IGMP / MLD and DHCP go to the EMU server, the test traffic (UDP) stays on the fast path and
is counted there. Port A is promiscuous: traffic arrives for the clients' MAC addresses, not the port's.

Everything that touches TRex or the EMU server is in the _emu_* methods below the line, so the tests can put a
simulated device in their place.
"""
import ipaddress
import time
import traceback

import emu

try:
    from trex.stl.api import STLStream, STLPktBuilder, STLTXCont, STLTXSingleBurst, STLFlowStats, STLScVmRaw, STLVmFlowVar, STLVmWrFlowVar, STLVmFixIpv4
except ImportError:                    # tests without TRex: harness stubs these
    pass

EMU_PG = 920                           # pg_id of the emulated-client tests' traffic
EMU_PORT = 4510                        # the EMU server's RPC port
MASK_NO_TCP_UDP, MASK_DHCP = 1, 4      # TRex service filter masks (trex_client.py)
FRAME = 124                            # traffic frame size without FCS (128 B on the wire)
LISTEN, TAIL = 1.0, 1.5                # capture: seconds before sending and after the last packet
REACH_WARM = 3                         # DHCP reachability: seconds of warm-up (the device finds the clients) before counting
SETTLE = 3                             # multicast: seconds between the joins and the first packet


class _EmuError(Exception):
    pass


def _stopped():
    import engine
    return engine._Stopped


def asked(ipver, before, after):
    """How many address questions (ARP requests / neighbour solicitations) the clients got between two counter readings."""
    k = "pktRxArpQuery" if ipver == 4 else "pktRxNeighborSolicitation"
    return max(0, int(after.get(k, 0)) - int(before.get(k, 0)))


class EmuMixin:
    # ------------------------------------------------------------------ plan
    def _plan_emu(self, prm):
        pair = self._pairs_param(prm)[:1][0]
        a, b = 2 * pair, 2 * pair + 1                       # a: the clients, b: the far side
        ca, cb = self.port_cfg[a], self.port_cfg[b]
        g = emu.settings(prm, ca.get("ip"), ca.get("ipv6"))
        traffic = g["test"] == "neigh" or (g["test"] == "dhcp" and g.get("reach"))
        if g.get("vlans") and self._tags(a):
            raise ValueError("Port %d has a VLAN of its own, and the clients get VLANs of their own: clear the port's VLAN "
                             "under Change port settings (for QinQ, give the outer VLAN here)" % a)
        if traffic:
            if cb["mode"] != "L3":
                raise ValueError("Set port %d to Router (L3) under Change port settings, with the device under test as "
                                 "gateway: it sends the traffic to the clients through the device" % b)
            if (g["ipver"] == 6 or 6 in g.get("fams", ())) and not cb.get("ipv6"):
                raise ValueError("Give port %d an IPv6 address under Change port settings: it sends the IPv6 traffic" % b)
            if not cb.get("ip"):
                raise ValueError("Port %d has no IPv4 address. Add one under Change port settings." % b)
        if g["test"] == "mcast":
            if not cb.get("ipv6" if g["ipver"] == 6 else "ip"):
                raise ValueError("Give port %d an IPv%d address under Change port settings: it sends to the groups" % (b, g["ipver"]))
            if g["ipver"] == 4 and not ca.get("ip"):
                raise ValueError("Give port %d an IPv4 address under Change port settings: the joining client takes the next one" % a)
            g["client_ip"] = emu.nth(ca["ip"], 1) if ca.get("ip") else "0.0.0.0"
        g["gateway"] = ca.get("gw") or "0.0.0.0"
        est = emu.estimate(g)
        summary = dict((k, v) for k, v in g.items() if k not in ("counts", "fams"))
        summary.update(pairs=[pair], estimate=est, client_port=a, traffic_port=b, tags=self._tags(a))
        if g["test"] == "neigh":
            summary["steps"] = g["counts"]
        return {"g": g, "a": a, "b": b, "pairs": [pair], "used": [a, b], "duration": est, "summary": summary}

    # ------------------------------------------------------------------ run
    def _run_emu(self, plan, t):
        t["phase"] = "running"
        g = plan["g"]
        st = t["emu"] = {"stage": "start", "test": g["test"], "steps": [], "current": None}
        res = {"test": g["test"], "ipver": g["ipver"]}
        try:
            self._set("running", "Starting the emulated clients")
            self._emu_open(plan)
            try:
                {"dhcp": self._emu_dhcp, "neigh": self._emu_neigh, "mcast": self._emu_mcast}[g["test"]](plan, st, res)
            except (_EmuError, _stopped()):
                raise
            except Exception as e:                       # TRex or the EMU server stopped answering: keep what was measured
                traceback.print_exc()
                if ":%d" % EMU_PORT in str(e):              # the EMU server, not TRex itself
                    self._emu_hung = True                # restarted before the next test
                    raise _EmuError("TRex's EMU server stopped answering %s (%s). What was measured before is kept. The "
                                    "emulated-clients mode is restarted before the next test." % (self._emu_where(st), e))
                raise _EmuError("TRex stopped answering %s (%s). What was measured before is kept. In software mode, a device "
                                "that keeps asking for thousands of addresses at once can overload the tester." % (self._emu_where(st), e))
            finally:
                self._emu_close(plan)
        except _EmuError as e:
            res["error"] = str(e)
        except _stopped():
            t["stopped_by_user"] = True
            res["stopped"] = True
        st["stage"], st["current"] = "done", None
        t["result"] = res
        t["phase"] = "done"

    @staticmethod
    def _emu_where(st):
        return {"dhcp": "while the clients got their addresses", "reach": "while sending to the clients",
                "neigh": "in the step with %s hosts" % format((st.get("current") or {}).get("hosts", 0), ","),
                "join": "while sending to the groups", "leave": "after leaving the groups"}.get(st.get("stage"), "")

    def _emu_dhcp(self, plan, st, res):
        g = plan["g"]
        n, fams = g["clients"], g["fams"]
        cl = emu.clients(g)
        how = emu.ADDRS[g["addr"]]
        st.update(stage="dhcp", clients=n, leased=0)
        self._set("running", "%s: starting %s clients%s" % (how, format(n, ","), " in %s VLANs" % format(g["vlans"], ",") if g.get("vlans") else ""))
        t0 = self._emu_now()
        self._emu_add(plan, cl, rate=g["rate"])
        deadline = t0 + (n / float(g["rate"]) if g["rate"] else 0) + g["wait"]
        every = max(1.0, n / 5000.0)                          # reading 65,536 clients takes a moment
        tl, infos = {f: [] for f in fams}, []
        while True:
            infos = self._emu_info(plan, cl)
            el = self._emu_now() - t0
            got = {f: sum(1 for x in infos if emu.has_addr(x.get("ipv4" if f == 4 else "ipv6"))) for f in fams}
            for f in fams:
                tl[f].append((round(el, 1), got[f]))
            leased = min(got.values())
            st["leased"], st["elapsed"] = leased, round(el, 1)
            # IPv6: the router comes from the router advertisements, which may arrive after the addresses
            router = 6 not in fams or any(emu.has_addr(x.get("router")) for x in infos)
            self._set("running", "%s: %s of %s clients have an address (%d s)%s" % (
                how, " / ".join(format(got[f], ",") for f in fams), format(n, ","), el,
                "" if router or leased < n else ", waiting for a router advertisement"))
            if (leased >= n and router) or self._emu_now() >= deadline:
                break
            self._emu_sleep(every)
        for f in fams:
            timeline = tl[f]
            if len(timeline) > 400:                            # keep the curve small
                step = len(timeline) / 400.0
                timeline = [timeline[int(i * step)] for i in range(400)] + [timeline[-1]]
            d = res["dhcp" if f == 4 else "dhcp6"] = emu.dhcp_result(g, infos, timeline, f)
            d["counters"] = self._emu_client_counters(plan, cl[:20], "dhcp" if f == 4 else ("dhcpv6" if g["addr"] != "slaac" else "ipv6"))
        for f in fams:
            d = res["dhcp" if f == 4 else "dhcp6"]
            if not (g.get("reach") and d["leased"]):
                continue
            ak = "ipv4" if f == 4 else "ipv6"
            addrs = [x[ak] for x in infos if emu.has_addr(x.get(ak))]
            st["stage"] = "reach"
            self._set("running", "Sending to the %s leased IPv%d addresses through the device" % (format(len(addrs), ","), f))
            self._emu_traffic(plan, addrs, REACH_WARM, f)
            sent, got = self._emu_traffic(plan, addrs, g["trial"], f)
            lp = emu.loss_pct(sent, got)
            d["reach"] = {"hosts": len(addrs), "sent": sent, "received": got, "loss_pct": lp, "passed": got > 0 and lp <= 1e-9}
            if not d["reach"]["passed"]:
                d["problems"].append("traffic to the clients' addresses: %.2f %% lost" % lp)
                d["passed"] = False

    def _emu_neigh(self, plan, st, res):
        g = plan["g"]
        st["stage"] = "neigh"
        steps, have = st["steps"], 0
        plug = "arp" if g["ipver"] == 4 else "ipv6"
        res["neigh"] = emu.neigh_result(g, steps)
        for n in g["counts"]:
            st["current"] = {"hosts": n, "step": len(steps) + 1}
            self._set("running", "Neighbour table: %s hosts (adding them)" % format(n, ","))
            self._emu_add(plan, emu.clients(g, n, have))
            have = n
            before = self._emu_counters(plan, plug)
            self._set("running", "Neighbour table: %s hosts, warm-up (the device finds them)" % format(n, ","))
            self._emu_traffic(plan, (g["first"], n), g["warm"])
            self._set("running", "Neighbour table: %s hosts, measuring for %d s" % (format(n, ","), g["trial"]))
            sent, got = self._emu_traffic(plan, (g["first"], n), g["trial"])
            after = self._emu_counters(plan, plug)
            lp = emu.loss_pct(sent, got)
            steps.append({"hosts": n, "sent": sent, "received": got, "loss_pct": lp, "passed": got > 0 and lp <= 1e-9,
                          "asked": asked(g["ipver"], before, after)})
            res["neigh"] = emu.neigh_result(g, steps)
            if not steps[-1]["passed"]:
                break
        st["current"] = None

    def _emu_mcast(self, plan, st, res):
        g = plan["g"]
        b = plan["b"]
        st["stage"] = "join"
        self._emu_add(plan, [{"k": 0, "mac": emu.mac(0), "ipv4": g["client_ip"], "ipv6": None}])
        self._set("running", "Multicast: joining %s groups" % format(g["groups"], ","))
        self._emu_groups(plan, True)
        self._emu_sleep(SETTLE)
        self._set("running", "Multicast: sending to the %s joined and %s unjoined groups" % (format(g["groups"], ","), format(g["unjoined"], ",")))
        join = emu.mc_tally(g, self._emu_mc_seen(plan), "join")
        res["mcast"] = emu.mc_result(g, join, None)
        leave = None
        if g["leave"]:
            st["stage"] = "leave"
            self._set("running", "Multicast: leaving the groups, then sending again after %d s" % g["leave_wait"])
            self._emu_groups(plan, False)
            self._emu_sleep(g["leave_wait"])
            leave = emu.mc_tally(g, self._emu_mc_seen(plan), "leave")
        res["mcast"] = emu.mc_result(g, join, leave)
        res["mcast"]["counters"] = self._emu_counters(plan, "igmp" if g["ipver"] == 4 else "ipv6")

    def _emu_mc_seen(self, plan):
        seen = {}
        for f in self._emu_capture(plan):
            d = emu.dst_of(f)
            if d:
                seen[d[0]] = seen.get(d[0], 0) + 1
        return seen

    # ------------------------------------------------------------------ TRex and EMU (replaced in tests)
    def _emu_now(self):
        return time.time()

    def _emu_sleep(self, secs):
        if not self._diag_wait(secs):
            raise _stopped()()

    def _emu_key(self, plan, vlan=None):
        from trex.emu.api import EMUNamespaceKey
        tags = emu.client_tags(plan["g"], vlan, self._tags(plan["a"]))
        if not tags:
            return EMUNamespaceKey(vport=plan["a"])
        return EMUNamespaceKey(vport=plan["a"], tci=tags, tpid=[0x88A8, 0x8100] if len(tags) == 2 else [0x8100])

    def _emu_open(self, plan):
        from trex.emu.api import EMUClient, EMUNamespaceObj
        c, a, b, g = self.client, plan["a"], plan["b"], plan["g"]
        with self.lock:
            c.reset(ports=[a, b])
            self._apply_ports()
            c.set_port_attr(ports=[a], promiscuous=True)
            c.set_service_mode(ports=[a], enabled=False, filtered=True, mask=MASK_NO_TCP_UDP | MASK_DHCP)
        e, last, end = None, None, time.time() + 40
        while time.time() < end:                            # the EMU server starts next to TRex: give it a moment
            try:
                e = EMUClient(server="127.0.0.1", sync_port=EMU_PORT, verbose_level="error", sync_timeout=60)
                e.connect()
                break
            except Exception as ex:
                last, e = ex, None
                self._emu_sleep(1)
        if e is None:
            self._emu_hung = True
            raise _EmuError("TRex's EMU server does not answer (%s). The emulated-clients mode is restarted before the next test; "
                            "if it keeps happening, run sudo ./install.sh once more." % last)
        self._emu = e
        self._emu_clear()
        plugs = {}
        if g["test"] == "mcast":
            plugs = {("igmp" if g["ipver"] == 4 else "ipv6"): {"dmac": emu.mac_bytes(0), "version": g["version"], "mtu": 1500}}
        self._emu_nss = {v: self._emu_key(plan, v) for v in emu.vlan_list(g)}       # one namespace per client VLAN
        self._emu_ns = self._emu_nss[emu.vlan_list(g)[0]]
        objs = [EMUNamespaceObj(ns_key=k, plugs=plugs) for k in self._emu_nss.values()]
        for i in range(0, len(objs), emu.BATCH):
            e.add_ns(objs[i:i + emu.BATCH])

    def _emu_clear(self):
        e = self._emu
        for chunk in e._get_n_ns():                         # remove_profile() asks for a method this server lacks
            for k in chunk:
                ck = e.get_all_clients_for_ns(k)
                if ck:
                    e.remove_clients(ck, None)
            if chunk:
                e.remove_ns(chunk)

    def _emu_add(self, plan, cl, rate=None):
        from trex.emu.api import EMUClientObj, Mac, Ipv4, Ipv6
        g = plan["g"]
        dg = Ipv4(g.get("gateway") or "0.0.0.0").V()
        if g["test"] == "dhcp":
            plugs = {"arp": {}, "icmp": {}}
            if 4 in g["fams"]:
                plugs["dhcp"] = {}
            if 6 in g["fams"]:
                plugs["ipv6"] = {}
                if g["addr"] != "slaac":
                    plugs["dhcpv6"] = {}
        elif g["ipver"] == 6:
            plugs = {"ipv6": {}, "icmp": {}}
        else:
            plugs = {"arp": {}, "icmp": {}}
        if g["test"] == "mcast" and g["ipver"] == 4:
            plugs["igmp"] = {}
        objs = []
        for x in cl:
            p = plugs
            opts = emu.dhcp_options(g, x["k"], x.get("vlan")) if "dhcp" in plugs else None
            if opts:                                             # option 82 / 60: every client its own
                p = dict(plugs, dhcp={"options": opts})
            kw = dict(mac=Mac(x["mac"]).V(), ipv4=Ipv4(x["ipv4"]).V(), ipv4_dg=dg if g["test"] != "dhcp" else Ipv4("0.0.0.0").V(), plugs=p)
            if x.get("ipv6"):
                kw["ipv6"] = Ipv6(x["ipv6"]).V()
            objs.append((x.get("vlan"), EMUClientObj(**kw)))
        for i in range(0, len(objs), emu.BATCH):
            if self._stop_req.is_set():
                raise _stopped()()
            per = {}
            for v, o in objs[i:i + emu.BATCH]:
                per.setdefault(v, []).append(o)
            for v, os_ in per.items():
                self._emu.add_clients(self._emu_nss[v], os_, max_rate=rate or None)

    def _emu_info(self, plan, cl):
        """cl: the clients (emu.clients). -> per client {"mac", "vlan", "ipv4", "dg", "ipv6", "router"}.
        EMU answers for one namespace at a time."""
        from trex.emu.api import EMUClientKey, Mac
        v6 = "ipv6_slaac" if plan["g"].get("addr") == "slaac" else "dhcp_ipv6"
        per = {}
        for c in cl:
            per.setdefault(c.get("vlan"), []).append(c["mac"])
        out = []
        for v, macs in per.items():
            for i in range(0, len(macs), emu.INFO_BATCH):
                keys = [EMUClientKey(self._emu_nss[v], Mac(m).V()) for m in macs[i:i + emu.INFO_BATCH]]
                for x in self._emu.get_info_clients(keys):
                    out.append({"mac": x.get("mac"), "vlan": v, "ipv4": x.get("ipv4"), "dg": x.get("ipv4_dg"),
                                "ipv6": x.get(v6), "router": (x.get("ipv6_router") or {}).get("ipv6")})
        return out

    def _emu_counters(self, plan, plug):
        try:
            r = getattr(self._emu, plug).get_counters(self._emu_ns, zero=False, verbose=False) or {}
        except Exception:
            traceback.print_exc()
            return {}
        flat = {}
        for v in r.values():
            if isinstance(v, dict):
                flat.update({k: x for k, x in v.items() if isinstance(x, (int, float))})
        return flat

    def _emu_client_counters(self, plan, cl, plug):
        """The counters of one plugin, added up over some clients (cl: emu.clients). The ipv6 plugin counts per namespace."""
        from trex.emu.api import EMUClientKey, Mac
        if plug == "ipv6":
            return self._emu_counters(plan, plug)
        tot = {}
        for c in cl:
            try:
                r = getattr(self._emu, plug).get_counters(EMUClientKey(self._emu_nss[c.get("vlan")], Mac(c["mac"]).V()), zero=False, verbose=False) or {}
            except Exception:
                continue
            for v in r.values():
                for k, x in (v.items() if isinstance(v, dict) else []):
                    if isinstance(x, (int, float)):
                        tot[k] = tot.get(k, 0) + x
        return tot

    def _emu_groups(self, plan, join):
        from trex.emu.api import Ipv4, Ipv6
        g, e, ns = plan["g"], self._emu, self._emu_ns
        if g["ipver"] == 4:
            (e.igmp.add_gen_mc if join else e.igmp.remove_gen_mc)(ns, ipv4_start=Ipv4(g["first"]).V(), ipv4_count=g["groups"])
        else:
            (e.ipv6.add_gen_mld if join else e.ipv6.remove_gen_mld)(ns, ipv6_start=Ipv6(g["first"]).V(), ipv6_count=g["groups"])

    def _emu_traffic(self, plan, dst, secs, ipver=None):
        """Send from port b to the clients for secs seconds: dst is (first address, count) or a list of addresses.
        -> (sent, received at port a) of this test's traffic."""
        c, g, a, b = self.client, plan["g"], plan["a"], plan["b"]
        ipver = ipver or g["ipver"]
        tags = self._tags(b)
        src = self.port_cfg[b]["ipv6"] if ipver == 6 else self.port_cfg[b]["ip"]
        first, n = (dst[0], len(dst)) if isinstance(dst, list) else dst
        buf = emu.host_frame(ipver, src, first, FRAME, tags, 0)
        off = emu.host_offsets(ipver, len(tags))
        ins = []
        if isinstance(dst, list) and n > 1:
            for o, vals in emu.addr_writes(first, dst):            # every 4 bytes of the address that change, in step
                ins += [STLVmFlowVar(name="ad%d" % o, value_list=vals, size=4, op="inc", split_to_cores=False),
                        STLVmWrFlowVar(fv_name="ad%d" % o, pkt_offset=off["dst"] + o)]
            if ipver == 6:                                         # any order: a payload number per address keeps the checksum
                ins += [STLVmFlowVar(name="cp", value_list=emu.comp_list(first, dst), size=4, op="inc", split_to_cores=False),
                        STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"])]
        elif n > 1:
            low = int(ipaddress.ip_address(first)) & 0xFFFFFFFF
            ins = [STLVmFlowVar(name="ad", min_value=low, max_value=low + n - 1, size=4, op="inc", split_to_cores=False),
                   STLVmWrFlowVar(fv_name="ad", pkt_offset=off["addr"]),
                   STLVmFlowVar(name="cp", min_value=emu.COMP - n + 1, max_value=emu.COMP, init_value=emu.COMP, size=4, op="dec",
                                split_to_cores=False),
                   STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"])]
        if ipver == 4:
            ins.append(STLVmFixIpv4(offset=off["l3"]))
        pps = g.get("pps") or 10000
        stream = STLStream(packet=STLPktBuilder(pkt_buffer=buf, vm=STLScVmRaw(ins) if ins else None), mode=STLTXCont(pps=pps),
                           flow_stats=STLFlowStats(pg_id=EMU_PG), name="emu")
        with self.lock:
            try:
                c.stop(ports=[b])
            except Exception:
                pass
            c.remove_all_streams(ports=[b])
            c.add_streams([stream], ports=[b])
            fs = c.get_pgid_stats([EMU_PG]).get("flow_stats", {}).get(EMU_PG, {})
            tx0 = int((fs.get("tx_pkts") or {}).get("total", 0) or 0)
            rx0 = int((fs.get("rx_pkts") or {}).get(a, (fs.get("rx_pkts") or {}).get(str(a), 0)) or 0)
            c.start(ports=[b], duration=secs, force=True)
        ok = self._diag_wait(secs + 1.0)
        with self.lock:
            try:
                c.stop(ports=[b])
            except Exception:
                pass
            time.sleep(0.5)                                    # the last packets arrive
            fs = c.get_pgid_stats([EMU_PG]).get("flow_stats", {}).get(EMU_PG, {})
            c.remove_all_streams(ports=[b])
        if not ok:
            raise _stopped()()
        tx = int((fs.get("tx_pkts") or {}).get("total", 0) or 0) - tx0
        rx = int((fs.get("rx_pkts") or {}).get(a, (fs.get("rx_pkts") or {}).get(str(a), 0)) or 0) - rx0
        return tx, rx

    def _emu_capture(self, plan):
        """Send MC_PER_GROUP packets to every group (joined, then unjoined) from port b and capture the test packets
        port a gets. One stream: the field engine steps through the groups (address, group MAC, payload number), and
        the destination MAC comes from the packet (TRex would put the port's next hop in otherwise). Port a is in full
        service mode meanwhile (the filtered mode keeps UDP away from the capture); EMU keeps working."""
        import engine as E
        c, g, a, b = self.client, plan["g"], plan["a"], plan["b"]
        tags = self._tags(b)
        src = self.port_cfg[b]["ipv6"] if g["ipver"] == 6 else self.port_cfg[b]["ip"]
        vals = emu.mc_values(g)
        off = emu.mc_offsets(g["ipver"], len(tags))
        ins = []
        if len(vals) > 1:
            ins = [STLVmFlowVar(name="ad", value_list=[v[0] for v in vals], size=4, op="inc", split_to_cores=False),
                   STLVmWrFlowVar(fv_name="ad", pkt_offset=off["addr"]),
                   STLVmFlowVar(name="mc", value_list=[v[1] for v in vals], size=4, op="inc", split_to_cores=False),
                   STLVmWrFlowVar(fv_name="mc", pkt_offset=off["mac"])]
            if g["ipver"] == 6:
                ins += [STLVmFlowVar(name="cp", value_list=[v[2] for v in vals], size=4, op="inc", split_to_cores=False),
                        STLVmWrFlowVar(fv_name="cp", pkt_offset=off["comp"])]
        if g["ipver"] == 4:
            ins.append(STLVmFixIpv4(offset=off["l3"]))
        n = len(vals) * emu.MC_PER_GROUP
        stream = STLStream(packet=STLPktBuilder(pkt_buffer=emu.mc_base(g["ipver"], src, g["first"], tags), vm=STLScVmRaw(ins)),
                           mode=STLTXSingleBurst(total_pkts=n, pps=emu.MC_PPS), mac_dst_override_mode=E.VLAN_DST_MAC_PKT, name="emu-mc")
        out = []
        with self.lock:
            c.remove_all_streams(ports=[b])
            c.add_streams([stream], ports=[b])
            c.set_service_mode(ports=[a], enabled=True)
            cap = c.start_capture(rx_ports=[a], limit=n + 2000, bpf_filter="udp")
        try:
            ok = self._diag_wait(LISTEN)
            if ok:
                with self.lock:
                    c.start(ports=[b], force=True)
                ok = self._diag_wait(n / float(emu.MC_PPS) + TAIL)
        finally:
            with self.lock:
                try:
                    c.stop(ports=[b])
                    c.remove_all_streams(ports=[b])
                    c.stop_capture(cap["id"], output=out)
                finally:
                    c.set_service_mode(ports=[a], enabled=False, filtered=True, mask=MASK_NO_TCP_UDP | MASK_DHCP)
        if not ok:
            raise _stopped()()
        return [bytes(x["binary"]) for x in out]

    def _emu_close(self, plan):
        c, a, b = self.client, plan["a"], plan["b"]
        e = getattr(self, "_emu", None)
        if e is not None:
            try:
                self._emu_clear()
            except Exception:
                traceback.print_exc()
            try:
                e.disconnect()
            except Exception:
                pass
        self._emu = None
        with self.lock:
            try:
                c.stop(ports=[a, b])
                c.remove_all_streams(ports=[a, b])
                c.set_service_mode(ports=[a, b], enabled=False)
                c.set_port_attr(ports=[a], promiscuous=False)
            except Exception:
                traceback.print_exc()
