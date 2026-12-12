#!/usr/bin/env python3
"""
TRex Traffic Tester - tune the KVM host for a tester virtual machine.

Run this on the host (not in the tester VM). It puts the VM on the same CPU socket (NUMA node) as the
network ports passed through to it, so packets never cross between sockets:

  - every vCPU gets its own host CPU on that node, hyperthread pairs kept together (the VM sees them as pairs)
  - the VM's memory comes only from that node; QEMU's own threads run on the other nodes
  - with --hugepages: the VM's memory is backed by 2 MB hugepages reserved on that node, again at every boot
  - other VMs are kept off that node, and so are the host's own services (unless --leave-others / --no-host-limit)

    sudo python3 kvm-host-tune.py Trex                       # only show what would change
    sudo python3 kvm-host-tune.py Trex --apply --hugepages   # do it (the VM must be shut off, or add --restart)
    sudo python3 kvm-host-tune.py Trex --undo                # put everything back as it was

The VM's settings are saved before every change in /var/lib/trex-host-tune. Afterwards, run the tester's
installer again inside the VM (sudo ./install.sh) so TRex's CPU plan matches the new vCPU layout.
"""
import argparse
import glob
import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

STATE_DIR = "/var/lib/trex-host-tune"
HUGE_UNIT = "/etc/systemd/system/trex-hugepages.service"
HOST_UNITS = ("system.slice", "user.slice", "init.scope")
SYS = "/sys"                                   # tests point this at a pretend /sys
VIRSH = "virsh"
SYSTEMCTL = "systemctl"


def say(msg=""):
    print(msg, flush=True)


def die(msg):
    sys.exit("ERROR: " + msg)


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def cpulist(text):
    out = []
    for part in text.split(","):
        part = part.strip()
        if "-" in part:
            a, b = part.split("-")
            out.extend(range(int(a), int(b) + 1))
        elif part:
            out.append(int(part))
    return out


def cpus_text(cpus):
    out, cpus, i = [], sorted(set(cpus)), 0
    while i < len(cpus):
        j = i
        while j + 1 < len(cpus) and cpus[j + 1] == cpus[j] + 1:
            j += 1
        out.append(str(cpus[i]) if i == j else "%d-%d" % (cpus[i], cpus[j]))
        i = j + 1
    return ",".join(out)


def run(cmd, check=True):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    if check and r.returncode != 0:
        die("%s failed: %s" % (" ".join(cmd), (r.stderr or r.stdout).strip()))
    return r


def virsh(*a, check=True):
    return run([VIRSH] + list(a), check=check)


# ----------------------------------------------------------------------------- host layout
def host_nodes():
    """{node: [[cpu, sibling], ...]} - the physical cores of every NUMA node, each as its hyperthreads."""
    nodes = {}
    for d in sorted(glob.glob(os.path.join(SYS, "devices/system/node/node[0-9]*"))):
        n = int(re.search(r"(\d+)$", d).group(1))
        cores, seen = [], set()
        for c in cpulist(read(os.path.join(d, "cpulist"))):
            sib = tuple(sorted(cpulist(read(os.path.join(SYS, "devices/system/cpu/cpu%d/topology/thread_siblings_list" % c)))
                               or [c]))
            if sib not in seen:
                seen.add(sib)
                cores.append(list(sib))
        if cores:
            nodes[n] = cores
    return nodes


def pci_node(addr):
    v = read(os.path.join(SYS, "bus/pci/devices", addr, "numa_node"), "-1")
    return int(v) if v.lstrip("-").isdigit() else -1


def vm_devices(root):
    """PCI addresses passed through to the VM (hostdev)."""
    out = []
    for hd in root.findall("./devices/hostdev[@type='pci']"):
        a = hd.find("./source/address")
        if a is not None:
            out.append("%04x:%02x:%02x.%x" % tuple(int(a.get(k, "0"), 16) for k in ("domain", "bus", "slot", "function")))
    return out


def mem_kib(root):
    m = root.find("memory")
    unit = (m.get("unit") or "KiB").lower()
    mult = {"b": 1 / 1024, "bytes": 1 / 1024, "k": 1, "kib": 1, "m": 1024, "mib": 1024, "g": 1 << 20, "gib": 1 << 20}.get(unit)
    if mult is None:
        die("Unknown memory unit %s in the VM's settings." % unit)
    return int(int(m.text) * mult)


# ----------------------------------------------------------------------------- the plan
def make_plan(xml, nodes, hugepages=False):
    """What to change for the VM in xml. Returns a dict, or raises ValueError with a message for the user."""
    root = ET.fromstring(xml)
    devs = vm_devices(root)
    if not devs:
        raise ValueError("The VM has no network ports passed through to it (hostdev), so there is no node to align to.")
    if len(nodes) < 2:
        raise ValueError("This host has only one NUMA node: every CPU is already next to the ports. Nothing to do.")
    by = {}
    for d in devs:
        by.setdefault(pci_node(d), []).append(d)
    known = {n: v for n, v in by.items() if n in nodes}
    if not known:
        raise ValueError("The host does not say which NUMA node the passed-through ports are on.")
    node = max(known, key=lambda n: len(known[n]))
    warnings = []
    if len(by) > 1:
        warnings.append("The VM's ports are on different nodes (%s). Using node %d, where most of them are; "
                        "the others will cross between sockets." % (", ".join("%s: node %d" % (",".join(v), n)
                                                                              for n, v in sorted(by.items())), node))
    if root.find("./cpu/numa") is not None:
        raise ValueError("The VM has its own NUMA layout (cpu/numa). Tune it by hand.")
    if root.find("./numatune/memnode") is not None:
        raise ValueError("The VM has per-node memory settings (numatune/memnode). Tune it by hand.")
    for pg in root.findall("./memoryBacking/hugepages/page"):
        size, unit = int(pg.get("size", "0")), (pg.get("unit") or "KiB").lower()
        if size * {"k": 1, "kib": 1, "m": 1024, "mib": 1024, "g": 1 << 20, "gib": 1 << 20}.get(unit, 0) != 2048:
            raise ValueError("The VM uses hugepages of another size (%s %s). Tune it by hand." % (size, pg.get("unit")))
    vc = root.find("vcpu")
    nvcpu = int(vc.text)
    if root.find("./vcpus") is not None or (vc.get("current") and int(vc.get("current")) != nvcpu):
        raise ValueError("The VM can add vCPUs while running (vcpu current=...). Give it a fixed number of vCPUs first.")
    cores = nodes[node]
    threads = len(cores[0])
    total = sum(len(c) for c in cores)
    if nvcpu > total:
        raise ValueError("The VM has %d vCPUs, but node %d has only %d CPUs. Lower the VM to %d vCPUs "
                         "(virsh setvcpus %s %d --config --maximum, then --config)." % (nvcpu, node, total, total, root.findtext("name"), total))
    pins = []
    for c in cores:
        for cpu in c:
            if len(pins) < nvcpu:
                pins.append(cpu)
    pairs = threads == 2 and all(len(c) == 2 for c in cores) and nvcpu % 2 == 0
    other = sorted(c for n, cs in nodes.items() if n != node for core in cs for c in core)
    plan = {"node": node, "devices": devs, "vcpus": nvcpu, "pins": pins, "pairs": pairs,
            "topology": (nvcpu // 2, 2) if pairs else (nvcpu, 1),
            "node_cpus": sorted(c for core in cores for c in core), "other_cpus": other,
            "mem_kib": mem_kib(root), "pages": 0, "warnings": warnings}
    if hugepages or root.find("./memoryBacking/hugepages") is not None:      # keeps them once the VM has them
        plan["pages"] = -(-plan["mem_kib"] // 2048)
    if nvcpu == total:
        plan["warnings"].append("The VM uses every CPU of node %d, so the host's own work on that node competes with it "
                                "(kept away by the host limit)." % node)
    return plan


def tuned_xml(xml, plan):
    """xml with the pinning, memory node and (optionally) hugepages of plan."""
    for prefix, uri in re.findall(r"""xmlns:(\w+)=['"]([^'"]+)['"]""", xml):
        ET.register_namespace(prefix, uri)                 # keep libosinfo:... as it was
    root = ET.fromstring(xml)
    vc = root.find("vcpu")
    vc.set("placement", "static")
    vc.set("cpuset", cpus_text(plan["pins"]))
    children = list(root)
    pos = children.index(vc) + 1

    ct = root.find("cputune")
    if ct is None:
        ct = ET.Element("cputune")
        root.insert(pos, ct)
    for e in list(ct):
        if e.tag in ("vcpupin", "emulatorpin"):
            ct.remove(e)
    for i, cpu in enumerate(plan["pins"]):
        ct.insert(i, ET.Element("vcpupin", {"vcpu": str(i), "cpuset": str(cpu)}))
    ct.insert(len(plan["pins"]), ET.Element("emulatorpin", {"cpuset": cpus_text(plan["other_cpus"])}))

    nt = root.find("numatune")
    if nt is None:
        nt = ET.Element("numatune")
        root.insert(list(root).index(ct) + 1, nt)
    m = nt.find("memory")
    if m is None:
        m = ET.SubElement(nt, "memory")
    m.attrib.clear()
    m.set("mode", "strict")
    m.set("nodeset", str(plan["node"]))

    mb = root.find("memoryBacking")
    if plan["pages"]:
        if mb is None:
            mb = ET.Element("memoryBacking")
            root.insert(list(root).index(vc), mb)
        hp = mb.find("hugepages")
        if hp is not None:
            mb.remove(hp)
        hp = ET.Element("hugepages")
        ET.SubElement(hp, "page", {"size": "2048", "unit": "KiB"})
        mb.insert(0, hp)

    cpu = root.find("cpu")
    if cpu is None:
        cpu = ET.Element("cpu", {"mode": "host-passthrough", "check": "none"})
        root.insert(list(root).index(nt) + 1, cpu)
    topo = cpu.find("topology")
    if topo is None:
        topo = ET.Element("topology")
        cpu.insert(0, topo)
    cores, threads = plan["topology"]
    topo.attrib.clear()
    topo.attrib.update({"sockets": "1", "dies": "1", "cores": str(cores), "threads": str(threads)})
    _indent(root)
    return ET.tostring(root, encoding="unicode") + "\n"


def _indent(e, level=0):
    pad = "\n" + "  " * level
    if len(e):
        if not (e.text or "").strip():
            e.text = pad + "  "
        for c in e:
            _indent(c, level + 1)
            if not (c.tail or "").strip():
                c.tail = pad + "  "
        if not (e[-1].tail or "").strip():
            e[-1].tail = pad
    elif level and not (e.tail or "").strip():
        e.tail = pad


def same_settings(a, b):
    """True when two domain XMLs differ only in whitespace."""
    def norm(x):
        root = ET.fromstring(x)
        for e in root.iter():
            e.text = (e.text or "").strip()
            e.tail = ""
        return ET.tostring(root)
    return norm(a) == norm(b)


# ----------------------------------------------------------------------------- hugepages
def load_conf():
    try:
        with open(os.path.join(STATE_DIR, "hugepages.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_conf(conf):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, "hugepages.json"), "w") as f:
        json.dump(conf, f, indent=2)


def per_node(conf):
    out = {}
    for v in conf.values():
        out[v["node"]] = out.get(v["node"], 0) + v["pages"]
    return out


def node_pages_path(node):
    return os.path.join(SYS, "devices/system/node/node%d/hugepages/hugepages-2048kB/nr_hugepages" % node)


def unit_text(conf):
    lines = ["[Unit]", "Description=2 MB hugepages for tester VMs (written by kvm-host-tune.py)", "DefaultDependencies=no",
             "After=local-fs.target", "Before=libvirtd.service virtqemud.service", "", "[Service]", "Type=oneshot",
             "RemainAfterExit=yes"]
    for node, pages in sorted(per_node(conf).items()):
        lines.append("ExecStart=/bin/sh -c 'echo %d > %s'" % (pages, node_pages_path(node)))
    lines += ["", "[Install]", "WantedBy=multi-user.target", ""]
    return "\n".join(lines)


def set_node_pages(node, pages):
    """Reserves pages on node; returns how many the kernel gave."""
    p = node_pages_path(node)
    run(["sync"], check=False)
    try:
        with open("/proc/sys/vm/drop_caches", "w") as f:
            f.write("3")
        with open(os.path.join(SYS, "devices/system/node/node%d/compact" % node), "w") as f:
            f.write("1")
    except OSError:
        pass
    with open(p, "w") as f:
        f.write(str(pages))
    return int(read(p, "0"))


def write_unit(conf):
    if per_node(conf):
        with open(HUGE_UNIT, "w") as f:
            f.write(unit_text(conf))
        run([SYSTEMCTL, "daemon-reload"], check=False)
        run([SYSTEMCTL, "enable", "trex-hugepages.service"], check=False)
    else:
        run([SYSTEMCTL, "disable", "trex-hugepages.service"], check=False)
        if os.path.exists(HUGE_UNIT):
            os.remove(HUGE_UNIT)
        run([SYSTEMCTL, "daemon-reload"], check=False)


# ----------------------------------------------------------------------------- other VMs and the host
def vm_names():
    return [n for n in virsh("list", "--all", "--name").stdout.split() if n]


def vm_state(name):
    return virsh("domstate", name).stdout.strip()


def others_to_move(name, plan):
    """Other VMs that may use the tuned node's CPUs: [(name, reason)]. VMs with ports on that node stay."""
    out = []
    for n in vm_names():
        if n == name:
            continue
        root = ET.fromstring(virsh("dumpxml", "--inactive", n).stdout)
        if any(pci_node(d) == plan["node"] for d in vm_devices(root)):
            continue
        vc = root.find("vcpu")
        default = cpulist(vc.get("cpuset")) if vc.get("cpuset") else plan["node_cpus"]    # unpinned: may run anywhere
        pins = {int(p.get("vcpu")): cpulist(p.get("cpuset")) for p in root.findall("./cputune/vcpupin")}
        if any(set(pins.get(i, default)) & set(plan["node_cpus"]) for i in range(int(vc.text))):
            out.append(n)
    return out


def move_other(n, plan):
    other = cpus_text(plan["other_cpus"])
    nodes = ",".join(str(x) for x in sorted({x for x in host_nodes() if x != plan["node"]}))
    running = vm_state(n) == "running"
    flags = ["--config"] + (["--live"] if running else [])
    nv = int(ET.fromstring(virsh("dumpxml", "--inactive", n).stdout).find("vcpu").text)
    for v in range(nv):
        virsh("vcpupin", n, str(v), other, *flags)
    virsh("emulatorpin", n, other, *flags)
    virsh("numatune", n, "--mode", "strict", "--nodeset", nodes, "--config")
    if running:
        virsh("numatune", n, "--nodeset", nodes, "--live", check=False)   # moves its memory over


def host_limit(cpus):
    for u in HOST_UNITS:
        run([SYSTEMCTL, "set-property", u, "AllowedCPUs=" + cpus], check=False)


def host_unlimit():
    allcpus = read("/sys/devices/system/cpu/online")
    for u in HOST_UNITS:
        run([SYSTEMCTL, "set-property", u, "AllowedCPUs=" + allcpus], check=False)
        for f in glob.glob("/etc/systemd/system.control/%s.d/*AllowedCPUs*.conf" % u):
            os.remove(f)
    run([SYSTEMCTL, "daemon-reload"], check=False)


# ----------------------------------------------------------------------------- actions
def shutdown(name):
    virsh("shutdown", name)
    for _ in range(90):
        time.sleep(2)
        if vm_state(name) == "shut off":
            return
    die("%s did not shut down within 3 minutes. Shut it down yourself and run this again." % name)


def backup(name, xml):
    os.makedirs(os.path.join(STATE_DIR, "backup"), exist_ok=True)
    p = os.path.join(STATE_DIR, "backup", "%s-%s.xml" % (name, time.strftime("%Y%m%d-%H%M%S")))
    with open(p, "w") as f:
        f.write(xml)
    return p


def show_plan(name, plan, others, host):
    say("VM %s: %d vCPUs, %d MB memory, ports %s on NUMA node %d." % (
        name, plan["vcpus"], plan["mem_kib"] // 1024, ", ".join(plan["devices"]), plan["node"]))
    say("  vCPUs      -> host CPUs %s (node %d)%s" % (cpus_text(plan["pins"]), plan["node"],
        ", hyperthread pairs kept together: the VM sees %d cores x 2 threads" % plan["topology"][0] if plan["pairs"] else ""))
    say("  memory     -> node %d only%s" % (plan["node"], ", as %d x 2 MB hugepages reserved there (also at every boot)"
                                            % plan["pages"] if plan["pages"] else ""))
    say("  QEMU's own threads -> CPUs %s" % cpus_text(plan["other_cpus"]))
    if others is None:
        pass
    elif others:
        say("  other VMs %s -> CPUs %s and memory on the other nodes (while running)" % (", ".join(others),
                                                                                       cpus_text(plan["other_cpus"])))
    else:
        say("  other VMs  -> none use node %d" % plan["node"])
    if host:
        say("  the host's own services and logins -> CPUs %s" % cpus_text(plan["other_cpus"]))
    for w in plan["warnings"]:
        say("  NOTE: " + w)


def apply(name, a):
    xml = virsh("dumpxml", "--inactive", name).stdout
    try:
        plan = make_plan(xml, host_nodes(), a.hugepages)
    except ValueError as e:
        die(str(e))
    others = None if a.leave_others else others_to_move(name, plan)
    show_plan(name, plan, others, not a.no_host_limit)
    new = tuned_xml(xml, plan)
    conf = load_conf()
    if not a.apply:
        if same_settings(xml, new):
            say("\nThe VM is already set up like this.")
        say("\nNothing was changed. Add --apply to do it%s." % ("" if a.hugepages else " (--hugepages to also use hugepages)"))
        return
    state = vm_state(name)
    vm_changes = not same_settings(xml, new)        # hugepages already in use by this VM can be recorded while it runs
    if vm_changes and state != "shut off" and not a.restart:
        die("%s is %s. Shut it down first, or add --restart to let this tool shut it down and start it again." % (name, state))
    say("")
    old = {}
    if os.path.exists(os.path.join(STATE_DIR, "%s.json" % name)):
        with open(os.path.join(STATE_DIR, "%s.json" % name)) as f:
            old = json.load(f)
    saved = old.get("backup") or backup(name, xml)
    say("Saved the VM's settings: " + saved)
    stopped = bool(vm_changes and state != "shut off")
    if stopped:
        say("Shutting down %s ..." % name)
        shutdown(name)
    moved = old.get("moved", {})
    for n in others or []:
        if n not in moved:
            moved[n] = backup(n, virsh("dumpxml", "--inactive", n).stdout)
        move_other(n, plan)
        say("Moved %s off node %d." % (n, plan["node"]))
    if plan["pages"]:
        conf[name] = {"node": plan["node"], "pages": plan["pages"]}
        want = per_node(conf)[plan["node"]]
        got = set_node_pages(plan["node"], want)
        if got < want:
            conf.pop(name)
            set_node_pages(plan["node"], per_node(conf).get(plan["node"], 0))
            die("Only %d of %d hugepages could be reserved on node %d: its memory is too full or fragmented. Free some "
                "memory (or reboot the host) and run this again, or run without --hugepages. The VM was not changed."
                % (got, want, plan["node"]))
        save_conf(conf)
        write_unit(conf)
        say("Reserved %d x 2 MB hugepages on node %d (also at every boot: trex-hugepages.service)." % (want, plan["node"]))
    elif name in conf:
        conf.pop(name)
        save_conf(conf)
        set_node_pages(plan["node"], per_node(conf).get(plan["node"], 0))
        write_unit(conf)
    if not same_settings(xml, new):
        p = os.path.join(STATE_DIR, "%s-new.xml" % name)
        with open(p, "w") as f:
            f.write(new)
        virsh("define", p)
        say("Changed the VM's settings.")
    if not a.no_host_limit:
        host_limit(cpus_text(plan["other_cpus"]))
        say("Host services and logins now use CPUs %s." % cpus_text(plan["other_cpus"]))
    with open(os.path.join(STATE_DIR, "%s.json" % name), "w") as f:
        json.dump({"backup": saved, "moved": moved, "node": plan["node"], "host_limit": not a.no_host_limit,
                   "time": time.strftime("%Y-%m-%d %H:%M")}, f, indent=2)
    if stopped:
        say("Starting %s ..." % name)
        virsh("start", name)
        check(name, plan)
    if vm_changes:
        say("\nDone. Inside the VM, run the tester's installer again (sudo ./install.sh) so TRex's CPU plan "
            "matches the new vCPU layout.")
    else:
        say("\nDone. The VM's own settings were already right, so it kept running.")


def check(name, plan):
    time.sleep(3)
    got = set()
    for line in virsh("vcpuinfo", name).stdout.splitlines():
        m = re.match(r"CPU:\s+(\d+)", line)
        if m:
            got.add(int(m.group(1)))
    ok = got <= set(plan["node_cpus"])
    say("Check: vCPUs run on host CPUs %s (%s)." % (cpus_text(got), "all on node %d" % plan["node"] if ok else "NOT all on the node"))


def undo(name, a):
    p = os.path.join(STATE_DIR, "%s.json" % name)
    if not os.path.exists(p):
        die("This tool has not changed %s (no %s)." % (name, p))
    with open(p) as f:
        st = json.load(f)
    state = vm_state(name)
    if state != "shut off" and not a.restart:
        die("%s is %s. Shut it down first, or add --restart." % (name, state))
    if state != "shut off":
        shutdown(name)
    virsh("define", st["backup"])
    say("Put back the VM's settings from " + st["backup"])
    conf = load_conf()
    if name in conf:
        node = conf.pop(name)["node"]
        save_conf(conf)
        set_node_pages(node, per_node(conf).get(node, 0))
        write_unit(conf)
        say("Released its hugepages on node %d." % node)
    os.remove(p)
    left = [f for f in glob.glob(os.path.join(STATE_DIR, "*.json")) if not f.endswith("hugepages.json")]
    for n, bk in st.get("moved", {}).items():
        if n in vm_names():
            virsh("define", bk)
            if vm_state(n) == "running":
                allc = read("/sys/devices/system/cpu/online")
                nv = int(ET.fromstring(virsh("dumpxml", n).stdout).find("vcpu").text)
                for v in range(nv):
                    virsh("vcpupin", n, str(v), allc, "--live", check=False)
                virsh("emulatorpin", n, allc, "--live", check=False)
            say("Put back %s's settings (fully at its next start)." % n)
    if st.get("host_limit") and not left:
        host_unlimit()
        say("Host services may use every CPU again.")
    if state == "running":
        virsh("start", name)
        say("Started %s again." % name)


def main():
    ap = argparse.ArgumentParser(description="Tune a KVM host for a TRex tester VM (CPU pinning, memory node, hugepages).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("vm", help="the tester VM's name (virsh list --all)")
    ap.add_argument("--apply", action="store_true", help="make the changes (without it: only show them)")
    ap.add_argument("--hugepages", action="store_true", help="back the VM's memory with 2 MB hugepages on its node")
    ap.add_argument("--restart", action="store_true", help="shut the VM down and start it again if needed")
    ap.add_argument("--leave-others", action="store_true", help="do not move other VMs off the node")
    ap.add_argument("--no-host-limit", action="store_true", help="do not keep the host's own services off the node")
    ap.add_argument("--undo", action="store_true", help="put back the settings from before the first --apply")
    a = ap.parse_args()
    if os.geteuid() != 0:
        die("Run as root: sudo python3 %s ..." % sys.argv[0])
    if run([VIRSH, "--version"], check=False).returncode != 0:
        die("virsh is not installed: run this on the KVM host, not in the tester VM.")
    if a.vm not in vm_names():
        die("No VM called %s. Names: %s" % (a.vm, ", ".join(vm_names())))
    (undo if a.undo else apply)(a.vm, a)


if __name__ == "__main__":
    main()
