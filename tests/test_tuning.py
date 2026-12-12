"""NUMA tuning: the installer's CPU isolation (kernel options) and tools/kvm-host-tune.py for a tester VM's host.
Everything runs on pretend files: no kernel options, boot loader or VM is touched."""
import importlib.util
import os
import shutil
import stat
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


inst = load("install_under_test", "install.py")
tune = load("kvm_host_tune_under_test", "tools/kvm-host-tune.py")

CFG = """- version: 2
  interfaces: ["07:00.0", "08:00.0"]
  platform:
    master_thread_id: 0
    latency_thread_id: 1
    dual_if:
      - socket: 0
        threads: [2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,17]
"""

VM = """<domain type='kvm'>
  <name>Tester</name>
  <metadata>
    <libosinfo:libosinfo xmlns:libosinfo="http://libosinfo.org/xmlns/libvirt/domain/1.0">
      <libosinfo:os id="http://ubuntu.com/ubuntu/24.04"/>
    </libosinfo:libosinfo>
  </metadata>
  <memory unit='KiB'>4194304</memory>
  <vcpu placement='static'>%d</vcpu>
  <os><type arch='x86_64'>hvm</type></os>
  <cpu mode='host-passthrough' check='none' migratable='on'/>
  <devices>
    <hostdev mode='subsystem' type='pci' managed='yes'>
      <source><address domain='0x0000' bus='0xaf' slot='0x00' function='0x0'/></source>
    </hostdev>
    <hostdev mode='subsystem' type='pci' managed='yes'>
      <source><address domain='0x0000' bus='0xaf' slot='0x00' function='0x1'/></source>
    </hostdev>
  </devices>
</domain>
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def fake_sys(tmp, nodes=2, cores=4, ht=True, card_node=1):
    """A pretend /sys: `nodes` NUMA nodes of `cores` cores; cpu c's sibling is c + nodes*cores (like real Xeons)."""
    sysd = os.path.join(tmp, "sys")
    per = nodes * cores
    for n in range(nodes):
        cpus = list(range(n * cores, (n + 1) * cores)) + ([c + per for c in range(n * cores, (n + 1) * cores)] if ht else [])
        write(os.path.join(sysd, "devices/system/node/node%d/cpulist" % n), inst.cpus_text(cpus))
        for c in cpus:
            base = c % per
            sib = "%d,%d" % (base, base + per) if ht else str(c)
            write(os.path.join(sysd, "devices/system/cpu/cpu%d/topology/thread_siblings_list" % c), sib)
    for f in ("0000:af:00.0", "0000:af:00.1"):
        write(os.path.join(sysd, "bus/pci/devices", f, "numa_node"), str(card_node))
    return sysd


class Isolation(unittest.TestCase):
    """install.py --isolate-cpus: which CPUs, and how the kernel options are written and removed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved = (inst.GRUB_D_FILE, inst.GRUBBY_STATE, inst.tool, inst.run)
        inst.GRUB_D_FILE = os.path.join(self.tmp, "grub.d", "90-trex-cpus.cfg")
        inst.GRUBBY_STATE = os.path.join(self.tmp, "trex-cpu-isolation")
        self.calls = []
        self.tools = {}

        class R:
            returncode, stdout, stderr = 0, "", ""

        def fake_run(cmd, check=True, **kw):
            self.calls.append(cmd)
            return R()
        inst.tool = lambda name, *more: self.tools.get(name)
        inst.run = fake_run

    def tearDown(self):
        inst.GRUB_D_FILE, inst.GRUBBY_STATE, inst.tool, inst.run = self.saved
        shutil.rmtree(self.tmp)

    def test_cpus_from_cfg(self):
        self.assertEqual(inst.cfg_busy_cpus(CFG), list(range(1, 18)), "latency and traffic threads, not the control thread")
        self.assertEqual(inst.cpus_text([5, 1, 2, 3, 9, 10]), "1-3,5,9-10")
        self.assertEqual(inst.isolation_args([1, 2, 3]), "isolcpus=1-3 rcu_nocbs=1-3")
        two = CFG + "      - socket: 1\n        threads: [20,21]\n"
        self.assertEqual(inst.cfg_busy_cpus(two), list(range(1, 18)) + [20, 21], "every port pair's threads")

    def test_debian_grub_d(self):
        os.makedirs(os.path.dirname(inst.GRUB_D_FILE))
        self.tools = {"update-grub": "/usr/sbin/update-grub"}
        self.assertEqual(inst.boot_method(), "grub.d")
        self.assertIsNone(inst.isolation_now())
        self.assertEqual(inst.set_isolation("isolcpus=1-17 rcu_nocbs=1-17"), "isolcpus=1-17 rcu_nocbs=1-17")
        text = inst.read(inst.GRUB_D_FILE)
        self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT isolcpus=1-17 rcu_nocbs=1-17"', text)
        self.assertEqual(self.calls, [["/usr/sbin/update-grub"]])
        self.assertEqual(inst.isolation_now(), "isolcpus=1-17 rcu_nocbs=1-17")
        self.assertIsNone(inst.set_isolation("isolcpus=1-17 rcu_nocbs=1-17"), "unchanged: nothing to do")
        self.assertEqual(len(self.calls), 1)
        inst.set_isolation("isolcpus=1-9 rcu_nocbs=1-9")
        self.assertIn("isolcpus=1-9 rcu_nocbs=1-9", inst.read(inst.GRUB_D_FILE), "kept in step with the TRex CPUs")
        self.assertEqual(inst.set_isolation(None), "removed")
        self.assertFalse(os.path.exists(inst.GRUB_D_FILE))
        self.assertEqual(len(self.calls), 3)

    def test_file_written_by_hand_is_recognised(self):
        os.makedirs(os.path.dirname(inst.GRUB_D_FILE))
        with open(inst.GRUB_D_FILE, "w") as f:
            f.write('GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT isolcpus=1-17 rcu_nocbs=1-17"\n')
        self.assertEqual(inst.isolation_now(), "isolcpus=1-17 rcu_nocbs=1-17")

    def test_grubby(self):
        self.tools = {"grubby": "/usr/sbin/grubby"}
        self.assertEqual(inst.boot_method(), "grubby")
        inst.set_isolation("isolcpus=2-5 rcu_nocbs=2-5")
        self.assertEqual(self.calls, [["/usr/sbin/grubby", "--update-kernel=ALL", "--args=isolcpus=2-5 rcu_nocbs=2-5"]])
        self.assertEqual(inst.isolation_now(), "isolcpus=2-5 rcu_nocbs=2-5")
        inst.set_isolation("isolcpus=2-7 rcu_nocbs=2-7")
        self.assertEqual(self.calls[1:], [
            ["/usr/sbin/grubby", "--update-kernel=ALL", "--remove-args=isolcpus=2-5 rcu_nocbs=2-5"],
            ["/usr/sbin/grubby", "--update-kernel=ALL", "--args=isolcpus=2-7 rcu_nocbs=2-7"]], "the old value goes first")
        inst.set_isolation(None)
        self.assertFalse(os.path.exists(inst.GRUBBY_STATE))

    def test_someone_elses_isolcpus_is_left_alone(self):
        os.makedirs(os.path.dirname(inst.GRUB_D_FILE))
        self.tools = {"update-grub": "/usr/sbin/update-grub"}
        self.assertIsNone(inst.other_isolation())
        other = os.path.join(os.path.dirname(inst.GRUB_D_FILE), "50-mine.cfg")
        with open(other, "w") as f:
            f.write('# isolcpus=9 in a comment\nGRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT isolcpus=4-7"\n')
        self.assertEqual(inst.other_isolation(), "isolcpus=4-7")
        os.remove(other)
        inst.set_isolation("isolcpus=1-17 rcu_nocbs=1-17")
        self.assertIsNone(inst.other_isolation(), "our own file is not someone else's")

    def test_other_boot_setups_are_left_alone(self):
        self.assertIsNone(inst.boot_method())
        self.assertIsNone(inst.set_isolation("isolcpus=1 rcu_nocbs=1"))
        self.assertEqual(self.calls, [])

    def test_uninstall_removes_it(self):
        text = inst.read(os.path.join(ROOT, "uninstall.sh"))
        self.assertIn("90-trex-cpus.cfg", text)
        self.assertIn("/etc/trex-cpu-isolation", text)
        self.assertEqual(self.saved[0], "/etc/default/grub.d/90-trex-cpus.cfg")


class HostTune(unittest.TestCase):
    """tools/kvm-host-tune.py: the plan for a VM and the VM settings it writes."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.saved_sys = tune.SYS

    def tearDown(self):
        tune.SYS = self.saved_sys
        shutil.rmtree(self.tmp)

    def plan(self, vcpus=8, **kw):
        tune.SYS = fake_sys(self.tmp, **kw)
        return tune.make_plan(VM % vcpus, tune.host_nodes())

    def test_pins_to_the_cards_node_in_hyperthread_pairs(self):
        p = self.plan(8)                     # node 1 = cores 4-7 with siblings 12-15
        self.assertEqual(p["node"], 1)
        self.assertEqual(p["pins"], [4, 12, 5, 13, 6, 14, 7, 15], "vCPU 2k and 2k+1 share a physical core")
        self.assertEqual(p["topology"], (4, 2))
        self.assertEqual(p["other_cpus"], [0, 1, 2, 3, 8, 9, 10, 11])
        self.assertEqual(p["pages"], 0)
        p = self.plan(4)
        self.assertEqual(p["pins"], [4, 12, 5, 13], "a smaller VM takes whole cores first")

    def test_xml(self):
        p = self.plan(8)
        new = tune.tuned_xml(VM % 8, p)
        root = ET.fromstring(new)
        self.assertEqual(root.find("vcpu").get("cpuset"), "4-7,12-15")
        self.assertEqual([(e.get("vcpu"), e.get("cpuset")) for e in root.findall("./cputune/vcpupin")][:3],
                         [("0", "4"), ("1", "12"), ("2", "5")])
        self.assertEqual(root.find("./cputune/emulatorpin").get("cpuset"), "0-3,8-11")
        self.assertEqual(root.find("./numatune/memory").attrib, {"mode": "strict", "nodeset": "1"})
        self.assertEqual(root.find("./cpu/topology").attrib, {"sockets": "1", "dies": "1", "cores": "4", "threads": "2"})
        self.assertEqual(root.find("./cpu").get("mode"), "host-passthrough", "the CPU model is kept")
        self.assertIsNone(root.find("memoryBacking"))
        self.assertIn("<libosinfo:os", new, "the libosinfo prefix is kept")
        self.assertTrue(tune.same_settings(tune.tuned_xml(new, tune.make_plan(new, tune.host_nodes())), new),
                        "running it again changes nothing")
        self.assertFalse(tune.same_settings(new, VM % 8))

    def test_hugepages(self):
        tune.SYS = fake_sys(self.tmp)
        p = tune.make_plan(VM % 8, tune.host_nodes(), hugepages=True)
        self.assertEqual(p["pages"], 2048, "4 GB of 2 MB pages")
        new = tune.tuned_xml(VM % 8, p)
        self.assertEqual(ET.fromstring(new).find("./memoryBacking/hugepages/page").attrib, {"size": "2048", "unit": "KiB"})
        self.assertEqual(tune.make_plan(new, tune.host_nodes())["pages"], 2048, "kept once the VM has them")
        conf = {"Tester": {"node": 1, "pages": 2048}, "Other": {"node": 1, "pages": 1024}, "Third": {"node": 0, "pages": 512}}
        self.assertEqual(tune.per_node(conf), {1: 3072, 0: 512})
        unit = tune.unit_text(conf)
        self.assertIn("echo 3072 > %s" % tune.node_pages_path(1), unit, "one line per node, VMs added up")
        self.assertIn("Before=libvirtd.service", unit)
        big = (VM % 8).replace("<devices>", "<memoryBacking><hugepages><page size='1' unit='G'/></hugepages></memoryBacking><devices>")
        with self.assertRaisesRegex(ValueError, "another size"):
            tune.make_plan(big, tune.host_nodes())

    def test_odd_vcpus_and_no_hyperthreads(self):
        p = self.plan(5)
        self.assertEqual((p["pairs"], p["topology"]), (False, (5, 1)))
        p = self.plan(4, ht=False)
        self.assertEqual((p["pins"], p["topology"]), ([4, 5, 6, 7], (4, 1)))

    def test_refusals(self):
        for kw, vcpus, text in [({"nodes": 1}, 4, "only one NUMA node"), ({}, 9, "Lower the VM to 8 vCPUs"),
                                ({"card_node": -1}, 4, "does not say which NUMA node")]:
            with self.assertRaisesRegex(ValueError, text):
                self.plan(vcpus, **kw)
        tune.SYS = fake_sys(self.tmp)
        nodev = VM % 4
        nodev = nodev[:nodev.index("<hostdev")] + "</devices>\n</domain>\n"
        with self.assertRaisesRegex(ValueError, "no network ports"):
            tune.make_plan(nodev, tune.host_nodes())
        with self.assertRaisesRegex(ValueError, "own NUMA layout"):
            tune.make_plan((VM % 4).replace("migratable='on'/>", "migratable='on'><numa><cell id='0' cpus='0-3' memory='4' unit='GiB'/></numa></cpu>"),
                           tune.host_nodes())

    def test_other_vms(self):
        """Only VMs that may run on the tester's node are moved; VMs with ports on that node stay."""
        tune.SYS = fake_sys(self.tmp)
        p = tune.make_plan(VM % 8, tune.host_nodes())
        vms = {"Tester": VM % 8,
               "Free": "<domain><name>Free</name><vcpu>2</vcpu><devices/></domain>",
               "OnNode0": "<domain><name>OnNode0</name><vcpu cpuset='0-3'>2</vcpu><devices/></domain>",
               "HalfPinned": "<domain><name>HalfPinned</name><vcpu>2</vcpu><cputune><vcpupin vcpu='0' cpuset='0'/></cputune><devices/></domain>",
               "Tester2": VM % 2}
        d = os.path.join(self.tmp, "vms")
        os.makedirs(d)
        for n, x in vms.items():
            write(os.path.join(d, n + ".xml"), x)
        virsh = os.path.join(self.tmp, "virsh")
        write(virsh, "#!/bin/sh\nD=%s\nif [ \"$1\" = list ]; then ls $D | sed 's/.xml$//'; else cat $D/$3.xml; fi\n" % d)
        os.chmod(virsh, os.stat(virsh).st_mode | stat.S_IEXEC)
        saved, tune.VIRSH = tune.VIRSH, virsh
        try:
            self.assertEqual(sorted(tune.others_to_move("Tester", p)), ["Free", "HalfPinned"])
        finally:
            tune.VIRSH = saved


if __name__ == "__main__":
    unittest.main()
