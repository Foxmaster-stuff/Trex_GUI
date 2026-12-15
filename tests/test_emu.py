"""Emulated clients (TRex EMU: DHCP, ARP / ND neighbour table, IGMP / MLD): settings, packets, and whole runs of the
real runner against a simulated device (harness.FAKE_EMU)."""
import ipaddress
import os
import struct
import unittest

import harness
import results
import emu as M
import emutest
import nat64

F = harness.FAKE_EMU


def l4_ok(frame):
    """The UDP checksum of a frame is right (IPv4 with checksum 0 counts as right)."""
    o = 14
    while struct.unpack("!H", frame[o - 2:o])[0] in (0x8100, 0x88A8):
        o += 4
    b = frame[o:]
    if b[0] >> 4 == 4:
        seg = b[20:struct.unpack("!H", b[2:4])[0]]
        if seg[6:8] == b"\0\0":
            return nat64.csum(b[:20]) == 0
        ph = b[12:20] + struct.pack("!xBH", 17, len(seg))
    else:
        seg = b[40:40 + struct.unpack("!H", b[4:6])[0]]
        ph = b[8:40] + struct.pack("!IxxxB", len(seg), 17)
    return nat64.csum(ph + seg) == 0


class Packets(unittest.TestCase):
    def test_settings(self):
        g = M.settings({})
        self.assertEqual((g["test"], g["clients"], g["rate"], g["reach"]), ("dhcp", 100, 200, True))
        g = M.settings({"test": "neigh", "hosts": 4000}, "192.168.10.2")
        self.assertEqual((g["first"], g["counts"]), ("192.168.10.3", [500, 1000, 2000, 4000]))
        g = M.settings({"test": "mcast", "ipver": 6})
        self.assertEqual((g["first"], g["unjoined"], g["version"]), ("ff3e::1:1", 50, 2))
        for prm, words in [({"test": "x"}, "Unknown"), ({"test": "neigh"}, "Give port A an IPv4 address"),
                           ({"test": "neigh", "first": "2001:db8::1"}, "must be an IPv4"),
                           ({"test": "neigh", "first": "255.255.255.250", "hosts": 10}, "past the end"),
                           ({"test": "neigh", "first": "192.168.10.1", "hosts": 5}, "port A's own address"),
                           ({"test": "mcast", "first": "10.0.0.1"}, "multicast address"),
                           ({"test": "mcast", "first": "224.0.0.5"}, "link-local"),
                           ({"test": "mcast", "version": 1}, "IGMP version must be 2 or 3"),
                           ({"clients": 0}, "between 1 and 65,536")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                M.settings(prm, "192.168.10.1" if prm.get("first") == "192.168.10.1" else None)

    def test_addresses(self):
        self.assertEqual(M.mac(0), "02:45:4d:00:00:00")
        self.assertEqual(M.mac(70000), "02:45:4d:01:11:70")
        self.assertEqual(M.group_mac("239.129.2.3"), "01:00:5e:01:02:03")
        self.assertEqual(M.group_mac("ff3e::1:1"), "33:33:00:01:00:01")
        g = M.settings({"test": "mcast", "groups": 3})
        self.assertEqual(M.groups(g), ["239.1.1.1", "239.1.1.2", "239.1.1.3"])
        self.assertEqual(M.groups(g, False), ["239.1.1.4", "239.1.1.5", "239.1.1.6"])
        cl = M.clients(M.settings({"test": "neigh", "ipver": 6, "hosts": 3}, None, "2001:db8::1"), 3, 1)
        self.assertEqual([(c["k"], c["ipv6"], c["ipv4"]) for c in cl], [(1, "2001:db8::3", "0.0.0.0"), (2, "2001:db8::4", "0.0.0.0")])

    def test_field_engine_keeps_checksum(self):
        """What the field engine does to the traffic frame: count the address's last 4 bytes up and COMP down."""
        for ver, src, first in ((4, "192.168.20.2", "192.168.10.3"), (6, "2001:db8:20::2", "2001:db8:10::ff:fffe")):
            for tags in ((), (100,), (10, 20)):
                f = M.host_frame(ver, src, first, 124, tags)
                self.assertEqual(len(f), 124)
                off = M.host_offsets(ver, len(tags))
                low = struct.unpack("!I", f[off["addr"]:off["addr"] + 4])[0]
                self.assertEqual(low, int(ipaddress.ip_address(first)) & 0xFFFFFFFF)
                for k in (0, 1, 5, 1000):
                    b = bytearray(f)
                    b[off["addr"]:off["addr"] + 4] = struct.pack("!I", (low + k) & 0xFFFFFFFF)
                    b[off["comp"]:off["comp"] + 4] = struct.pack("!I", M.COMP - k)
                    if ver == 4:                                # STLVmFixIpv4
                        o = off["l3"]
                        b[o + 10:o + 12] = b"\0\0"
                        b[o + 10:o + 12] = struct.pack("!H", nat64.csum(bytes(b[o:o + 20])))
                    with self.subTest(ver=ver, tags=tags, k=k):
                        self.assertTrue(l4_ok(bytes(b)))
                        dst, kk = M.dst_of(bytes(b))
                        self.assertEqual(dst, str(ipaddress.ip_address(first) + k))
                        self.assertEqual(kk, k)

    def test_multicast_frames(self):
        for ver, src, grp in ((4, "192.168.20.2", "239.1.1.9"), (6, "2001:db8:20::2", "ff3e::1:9")):
            f = M.mc_frame(ver, src, grp, (7,), 3)
            self.assertEqual(f[:6], bytes.fromhex(M.group_mac(grp).replace(":", "")))
            self.assertEqual(M.dst_of(f), (grp, 3))
            self.assertTrue(l4_ok(f))
            self.assertEqual(len(f), 128)

    def test_multicast_stream(self):
        """The multicast stream's field engine: every group gets its address, its group MAC and a right checksum."""
        for ver, src in ((4, "192.168.20.2"), (6, "2001:db8:20::2")):
            for tags in ((), (30,)):
                g = M.settings({"test": "mcast", "ipver": ver, "groups": 300, "first": "239.1.255.200" if ver == 4 else "ff3e::1:fff0"})
                base, off = M.mc_base(ver, src, g["first"], tags), M.mc_offsets(ver, len(tags))
                allg = M.groups(g) + M.groups(g, False)
                for k, (ad, mc, cp) in enumerate(M.mc_values(g)):
                    b = bytearray(base)
                    b[off["addr"]:off["addr"] + 4] = struct.pack("!I", ad)
                    b[off["mac"]:off["mac"] + 4] = struct.pack("!I", mc)
                    if ver == 6:
                        b[off["comp"]:off["comp"] + 4] = struct.pack("!I", cp)
                    else:
                        o = off["l3"]
                        b[o + 10:o + 12] = b"\0\0"
                        b[o + 10:o + 12] = struct.pack("!H", nat64.csum(bytes(b[o:o + 20])))
                    f = bytes(b)
                    if k in (0, 1, 55, 299, 300, len(allg) - 1):
                        with self.subTest(ver=ver, tags=tags, k=k):
                            self.assertEqual(M.dst_of(f)[0], allg[k])
                            self.assertEqual(f[:6], bytes.fromhex(M.group_mac(allg[k]).replace(":", "")))
                            self.assertTrue(l4_ok(f))

    def test_address_types_vlans_option82(self):
        g = M.settings({"addr": "dual", "clients": 10, "vlans": 4, "vlan_first": 200, "svlan": 30, "o82": True, "remote": "olt1-{mac}",
                        "vendor": "MSFT 5.0"})
        self.assertEqual((g["fams"], g["vlans"], g["circuit"]), ([4, 6], 4, "trex/{vlan}/{n}"))
        self.assertEqual([M.vlan_of(g, k) for k in range(6)], [200, 201, 202, 203, 200, 201])
        self.assertEqual(M.vlan_list(g), [200, 201, 202, 203])
        self.assertEqual(M.client_tags(g, 202, [5]), [30, 202])
        self.assertEqual(M.client_tags(M.settings({}), None, [5]), [5])
        self.assertEqual([c["vlan"] for c in M.clients(g, 3)], [200, 201, 202])
        o = M.opt82(g, 6, 202)
        circuit, remote = b"trex/202/7", ("olt1-" + M.mac(6)).encode()
        self.assertEqual(bytes(o), bytes([82, 1, len(circuit)]) + circuit + bytes([2, len(remote)]) + remote)
        opts = M.dhcp_options(g, 6, 202)
        self.assertEqual(opts["dis"], [[60] + list(b"MSFT 5.0"), o])
        self.assertEqual(opts["dis"], opts["req"])
        self.assertIsNone(M.dhcp_options(M.settings({}), 0))
        self.assertEqual(M.settings({"addr": "slaac"})["ipver"], 6)
        self.assertNotIn("o82", M.settings({"addr": "6", "o82": True}))          # option 82 is DHCPv4's
        for prm, words in [({"addr": "x"}, "Unknown address type"), ({"vlans": 5, "clients": 4}, "More VLANs"),
                           ({"vlans": 10, "vlan_first": 4090}, "past VLAN 4094"), ({"o82": True, "circuit": "{port}"}, "may only use"),
                           ({"o82": True, "circuit": "", "remote": ""}, "circuit ID or a remote ID"),
                           ({"o82": True, "circuit": "x" * 140, "remote": "y" * 140}, "too long"),
                           ({"svlan": 5000, "vlans": 2}, "between 0 and 4,094")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                M.settings(prm)

    def test_ipv6_list_keeps_checksum(self):
        """Traffic to leased IPv6 addresses (any order, not a range): a payload number per address keeps the checksum."""
        src, first = "2001:db8:20::2", "2001:db8:1::1000"
        addrs = [first, "2001:db8:1::45:4dff:fe00:7", "2001:db8:1::ffff:ffff", "2001:db8:1::1", "2001:db8:1::1:0", "fd00:101::1000"]
        self.assertEqual([o for o, v in M.addr_writes(first, addrs)], [0, 4, 8, 12])
        self.assertEqual([o for o, v in M.addr_writes(first, addrs[2:5])], [12])
        self.assertEqual(M.addr_writes("10.0.0.1", ["10.0.0.9", "10.1.0.1"]), [(0, [0x0A000009, 0x0A010001])])
        for tags in ((), (100,)):
            f = M.host_frame(6, src, first, 124, tags)
            off = M.host_offsets(6, len(tags))
            writes = M.addr_writes(first, addrs)
            for i, (a, cp) in enumerate(zip(addrs, M.comp_list(first, addrs))):
                b = bytearray(f)
                for o, vals in writes:
                    b[off["dst"] + o:off["dst"] + o + 4] = struct.pack("!I", vals[i])
                b[off["comp"]:off["comp"] + 4] = struct.pack("!I", cp)
                with self.subTest(tags=tags, a=a):
                    self.assertTrue(l4_ok(bytes(b)))
                    self.assertEqual(ipaddress.ip_address(M.dst_of(bytes(b))[0]), ipaddress.ip_address(a))

    def test_dhcp_result(self):
        g = M.settings({"clients": 4})
        infos = [{"mac": M.mac(k), "ipv4": a, "dg": "10.0.0.1"} for k, a in enumerate(["10.0.0.5", "10.0.0.6", "10.0.0.6", "0.0.0.0"])]
        r = M.dhcp_result(g, infos, [(1.0, 2), (2.0, 3)])
        self.assertEqual((r["leased"], r["unique"], r["missing"], r["duplicates"], r["t_all"], r["t_half"]), (3, 2, 1, ["10.0.0.6"], None, 1.0))
        self.assertFalse(r["passed"])
        self.assertEqual(len(r["problems"]), 2)
        g = M.settings({"addr": "6", "clients": 4, "vlans": 2})
        infos = [{"mac": M.mac(k), "vlan": M.vlan_of(g, k), "ipv6": a, "router": None}
                 for k, a in enumerate(["2001:db8::5", "::", "2001:db8::6", "::"])]
        r = M.dhcp_result(g, infos, [(1.0, 2)], 6)
        self.assertEqual((r["fam"], r["how"], r["leased"], r["first"]), (6, "dhcpv6", 2, "2001:db8::5"))
        self.assertEqual(r["vlans"], {"count": 2, "full": 1, "empty": 1, "partial": 0, "empty_list": [101], "partial_list": []})
        self.assertIn("no router advertisement arrived", r["problems"][-1])


class RealEmuCalls(unittest.TestCase):
    """The real _emu_add / _emu_info against a recording EMU client: namespaces per VLAN, options per client."""

    class Emu:
        def __init__(self):
            self.added, self.asked = [], []

        def add_clients(self, ns, objs, max_rate=None):
            self.added.append((ns, objs))

        def get_info_clients(self, keys):
            assert len({repr(sorted(k.ns_key.kw.items())) for k in keys}) == 1, "one namespace per call"
            self.asked.append(len(keys))
            return [{"mac": k.mac, "ipv4": "10.0.0.1", "ipv4_dg": "10.0.0.254", "dhcp_ipv6": "2001:db8::9", "ipv6_slaac": "::",
                     "ipv6_router": {"ipv6": "fe80::1"}} for k in keys]

    @unittest.skipIf(harness.REAL_TREX, "uses the TRex stand-ins")
    def test_add_and_info(self):
        e = harness.make_engine(os.path.join(harness.TMP, "emu-real"))
        e.port_cfg[1].update(mode="L3")
        plan = e._plan_emu({"addr": "dual", "clients": 7, "vlans": 3, "svlan": 40, "o82": True})
        e._emu = self.Emu()
        X = emutest.EmuMixin
        e._emu_nss = {v: X._emu_key(e, plan, v) for v in M.vlan_list(plan["g"])}
        cl = M.clients(plan["g"])
        X._emu_add(e, plan, cl)
        by_ns = {}
        for ns, objs in e._emu.added:
            by_ns.setdefault(tuple(ns.kw["tci"]), []).extend(objs)
        self.assertEqual(sorted(by_ns), [(40, 100), (40, 101), (40, 102)])
        self.assertEqual([len(by_ns[k]) for k in sorted(by_ns)], [3, 2, 2])
        one = by_ns[(40, 101)][0].kw
        self.assertEqual(sorted(one["plugs"]), ["arp", "dhcp", "dhcpv6", "icmp", "ipv6"])
        self.assertEqual(bytes(one["plugs"]["dhcp"]["options"]["dis"][0][3:13]), b"trex/101/2")
        info = X._emu_info(e, plan, cl)
        self.assertEqual(e._emu.asked, [3, 2, 2])
        self.assertEqual({(x["vlan"], x["ipv6"], x["router"]) for x in info}, {(v, "2001:db8::9", "fe80::1") for v in (100, 101, 102)})


class Simulated(unittest.TestCase):
    def setUp(self):
        F.update(harness.FAKE_EMU_DEFAULT)
        self.e = harness.make_engine(os.path.join(harness.TMP, "emu-%s" % self._testMethodName))
        self.e.port_cfg[1].update(mode="L3")

    def tearDown(self):
        F.update(harness.FAKE_EMU_DEFAULT)

    def run_test(self, **prm):
        prm.setdefault("trial", 2)
        prm.setdefault("warm", 1)
        self.e.start("emu", prm, "BNG-01")
        rec = harness.wait_saved(self.e, timeout=30)
        self.assertFalse(rec.get("error"), rec.get("error"))
        self.assertFalse(rec["result"].get("error"), rec["result"].get("error"))
        return rec, results.summarize("emu", rec["params"], rec["result"])

    def test_dhcp(self):
        rec, sm = self.run_test(test="dhcp", clients=300)
        d = rec["result"]["dhcp"]
        self.assertEqual((d["leased"], d["unique"], d["gateways"], d["first"], d["last"]), (300, 300, ["10.1.0.1"], "10.1.0.10", "10.1.1.53"))
        self.assertTrue(d["reach"]["passed"])
        self.assertEqual(sm["status"], "pass", sm["headline"])
        self.assertIn("All 300 clients got an address", sm["headline"])
        self.assertIn("Clients with an address", [x[0] for x in sm["metrics"]])
        self.assertEqual(results.title_of("emu", rec["params"]), "Emulated clients: DHCP, 300 clients")

    def test_dhcp_problems(self):
        F.update(pool=250, dup=True, gateway="")
        rec, sm = self.run_test(test="dhcp", clients=300, wait=10, reach=False)
        d = rec["result"]["dhcp"]
        self.assertEqual((d["leased"], d["missing"], d["duplicates"]), (250, 50, ["10.1.0.14"]))
        self.assertNotIn("reach", d)
        self.assertEqual(sm["status"], "fail")
        for words in ("50 of 300 clients got no address within 10 s", "given to more than one client", "no default gateway"):
            self.assertIn(words, sm["headline"])

    def test_ipv6_and_dual_stack(self):
        rec, sm = self.run_test(test="dhcp", addr="6", clients=200)
        r = rec["result"]
        self.assertNotIn("dhcp", r)
        d = r["dhcp6"]
        self.assertEqual((d["leased"], d["how"], d["gateways"], d["first"]), (200, "dhcpv6", ["fe80::1"], "2001:db8:1::1000"))
        self.assertTrue(d["reach"]["passed"])
        self.assertEqual(self.e.fake_emu_st["traffic"][-1], (6, 200))
        self.assertEqual(sm["status"], "pass", sm["headline"])
        self.assertIn("All 200 clients got an IPv6 address by DHCPv6", sm["headline"])
        self.assertEqual(results.title_of("emu", rec["params"]), "Emulated clients: DHCPv6, 200 clients")
        rec, sm = self.run_test(test="dhcp", addr="slaac", clients=50, reach=False)
        self.assertEqual(rec["result"]["dhcp6"]["first"], "2001:db8:1:0:45:4dff:fe00:0")
        self.assertIn("by SLAAC", sm["headline"])
        F.update(v6_lost=0.5)
        rec, sm = self.run_test(test="dhcp", addr="dual", clients=40, vlans=8, o82=True)
        r = rec["result"]
        self.assertEqual((r["dhcp"]["leased"], r["dhcp6"]["leased"], r["dhcp"]["vlans"]["full"]), (40, 40, 8))
        self.assertTrue(r["dhcp"]["reach"]["passed"])
        self.assertFalse(r["dhcp6"]["reach"]["passed"])
        self.assertEqual(sm["status"], "fail")
        self.assertIn("IPv6: traffic to the clients' addresses: 50.00 % lost", sm["headline"])
        self.assertEqual(results.title_of("emu", rec["params"]), "Emulated clients: dual stack, 40 clients in 8 VLANs")

    def test_vlans_without_answer(self):
        F.update(dead_vlans=(102, 105), router="")
        rec, sm = self.run_test(test="dhcp", addr="dual", clients=60, vlans=6, vlan_first=100, wait=5, reach=False)
        d4, d6 = rec["result"]["dhcp"], rec["result"]["dhcp6"]
        self.assertEqual((d4["leased"], d4["vlans"]["empty"], d4["vlans"]["empty_list"]), (40, 2, [102, 105]))
        self.assertIn("no router advertisement", " ".join(d6["problems"]))
        self.assertEqual(sm["status"], "fail")
        self.assertIn("no client got an address in 2 of 6 VLANs (102, 105)", sm["headline"])

    def test_neighbour_table(self):
        rec, sm = self.run_test(test="neigh", hosts=5000)
        n = rec["result"]["neigh"]
        self.assertEqual([x["hosts"] for x in n["steps"]], [500, 1000, 2000, 4000])      # stops at the first loss
        self.assertEqual((n["max_ok"], n["first_fail"]), (2000, 4000))
        self.assertEqual(n["steps"][0]["asked"], 1000)                                     # warm-up and measurement: 500 each
        self.assertEqual(sm["status"], "fail")
        self.assertIn("Up to 2,000 hosts without loss; loss with 4,000 (ARP entries)", sm["headline"])
        rec, sm = self.run_test(test="neigh", ipver=6, hosts=1500)
        self.assertEqual(rec["result"]["neigh"]["max_ok"], 1500)
        self.assertEqual(rec["params"]["first"], "2001:db8:10::3")
        self.assertEqual(sm["status"], "pass", sm["headline"])
        self.assertIn("IPv6 neighbours", sm["headline"])

    def test_multicast(self):
        rec, sm = self.run_test(test="mcast", groups=20)
        m = rec["result"]["mcast"]
        self.assertEqual((m["join"]["joined_got"], m["join"]["unjoined_got"], m["leave"]["joined_got"]), (20, 0, 0))
        self.assertEqual(m["join"]["packets"], 20 * M.MC_PER_GROUP)
        self.assertEqual(sm["status"], "pass", sm["headline"])
        self.assertEqual(rec["params"]["client_ip"], "192.168.10.3")
        F.update(snoop=False, leave=False)
        rec, sm = self.run_test(test="mcast", groups=20, ipver=6, version=1)
        m = rec["result"]["mcast"]
        self.assertEqual((m["join"]["unjoined_got"], m["leave"]["joined_got"]), (20, 20))
        self.assertEqual(sm["status"], "fail")
        self.assertIn("20 of 20 groups nobody joined arrived anyway", sm["headline"])
        self.assertIn("still arrived 5 s after", sm["headline"])
        self.assertTrue(results.title_of("emu", rec["params"]).startswith("Emulated clients: multicast (MLDv1)"))

    def test_tester_lost(self):
        """TRex stops answering in the third step: the error says where, the steps before are kept."""
        real = self.e._emu_traffic
        calls = []

        def traffic(plan, dst, secs):
            calls.append(dst)
            if len(calls) == 5:
                raise RuntimeError("'get_pgid_stats' - is not valid while disconnected")
            return real(plan, dst, secs)
        self.e._emu_traffic = traffic
        self.e.start("emu", {"test": "neigh", "hosts": 4000, "trial": 2, "warm": 1}, "R1")
        rec = harness.wait_saved(self.e, timeout=30)
        r = rec["result"]
        self.assertIn("TRex stopped answering in the step with 2,000 hosts", r["error"])
        self.assertEqual([x["hosts"] for x in r["neigh"]["steps"]], [500, 1000])
        sm = results.summarize("emu", rec["params"], r)
        self.assertEqual(sm["status"], "warn")
        self.assertIn("Up to 1,000 hosts without loss. Then: TRex stopped", sm["headline"])

    def test_emu_server_hangs(self):
        """TRex's EMU server stops answering (seen with SLAAC clients in VLANs): the error says so, and the engine
        restarts the emulated-clients mode before the next test."""
        def add(plan, cl, rate=None):
            raise RuntimeError("*** [RPC] - Failed to get server response from tcp://127.0.0.1:4510")
        self.e._emu_add = add
        self.assertFalse(self.e._emu_hung)
        self.e.start("emu", {"test": "dhcp", "addr": "slaac", "clients": 40, "vlans": 4}, "R1")
        r = harness.wait_saved(self.e, timeout=30)["result"]
        self.assertIn("TRex's EMU server stopped answering while the clients got their addresses", r["error"])
        self.assertIn("restarted before the next test", r["error"])
        self.assertTrue(self.e._emu_hung)

    def test_switch_restarts_hung_emu(self):
        import tempfile
        import engine as E
        e, calls, active = self.e, [], {"trex-emu.service": True}

        class Conn:
            def is_connected(self):
                return True

            def disconnect(self):
                calls.append("disconnect")
        e.mode, e.client, e._emu_hung = "emu", Conn(), True

        def ctl(*a):
            calls.append(a)
            if a[0] == "stop":
                active[a[1]] = False
        e._systemctl, e._unit_active, e._rpc_open = ctl, lambda u: active.get(u, False), lambda: False
        e._start_unit = lambda mode: calls.append(("start", mode))
        e._connect = lambda mode: calls.append(("connect", mode))
        with tempfile.NamedTemporaryFile() as unit:
            old, E.EMU_UNIT_FILE = E.EMU_UNIT_FILE, unit.name
            try:
                e._switch("emu")
            finally:
                E.EMU_UNIT_FILE = old
        self.assertEqual(calls, ["disconnect", ("stop", "trex-emu.service"), ("start", "emu"), ("connect", "emu")])
        self.assertFalse(e._emu_hung)

    def test_plan_refusals(self):
        self.e.port_cfg[1].update(mode="L2")
        for prm, words in [({"test": "neigh"}, "Set port 1 to Router"), ({"test": "dhcp"}, "Set port 1 to Router")]:
            with self.subTest(prm=prm), self.assertRaisesRegex(ValueError, words):
                self.e._plan_emu(dict(prm))
        self.e._plan_emu({"test": "dhcp", "reach": False})          # no traffic: port 1 may be anything
        self.e._plan_emu({"test": "mcast"})
        self.e.port_cfg[1].update(mode="L3", ipv6="")
        with self.assertRaisesRegex(ValueError, "IPv6 address"):
            self.e._plan_emu({"test": "neigh", "ipver": 6})
        with self.assertRaisesRegex(ValueError, "IPv6 address"):
            self.e._plan_emu({"test": "dhcp", "addr": "dual"})
        self.e.port_cfg[0].update(vlan="77")
        with self.assertRaisesRegex(ValueError, "Port 0 has a VLAN of its own"):
            self.e._plan_emu({"test": "dhcp", "vlans": 4, "reach": False})


if __name__ == "__main__":
    unittest.main()
