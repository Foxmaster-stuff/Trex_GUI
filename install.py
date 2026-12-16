#!/usr/bin/env python3
"""
TRex Traffic Tester - installer.

Installs the web interface on a Linux server that has TRex, picks the two network ports TRex
will use, writes /etc/trex_cfg.yaml for them and sets up the services.

    sudo ./install.sh                       # interactive: shows the ports and asks which two to use
    sudo ./install.sh --list                # only list the network ports
    sudo ./install.sh --ports 07:00.0,08:00.0 --yes
    sudo ./install.sh --download-trex v3.08 # also download TRex into /opt/trex/v3.08 (without TRex: the newest is downloaded)
    sudo ./install.sh --proxy http://proxy:3128 --allow-trex-upload

Run it again at any time to move TRex to other ports or to update the web interface.
Settings and the password in /opt/trex-web/data are kept.
"""
import argparse
import glob
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
APP_SRC = os.path.join(HERE, "web")
APP_DIR = "/opt/trex-web"
DATA_DIR = os.path.join(APP_DIR, "data")
TREX_CFG = "/etc/trex_cfg.yaml"
SYSCTL_FILE = "/etc/sysctl.d/80-trex-hugepages.conf"
# Keeping Linux off TRex's CPUs (kernel options isolcpus/rcu_nocbs; active after a reboot):
GRUB_D_FILE = "/etc/default/grub.d/90-trex-cpus.cfg"     # Debian/Ubuntu: update-grub reads /etc/default/grub.d
GRUBBY_STATE = "/etc/trex-cpu-isolation"                 # Fedora/RHEL/Rocky (grubby): the options we added, for removal
SUDOERS_FILE = "/etc/sudoers.d/trex-web"
UNIT_DIR = "/etc/systemd/system"
TREX_URL = "https://trex-tgn.cisco.com/trex/release/{ver}.tar.gz"
HELPER_DIR = "/usr/local/lib/trex-web"           # the update helper: outside the app folder, so web updates cannot change it
# Raise when a version changes what only this installer sets up (services, sudo rules, web/updater.py):
# the web page then refuses to install that version and asks for sudo ./install.sh instead.
SYSTEM_SETUP = 6          # 3: the routing mode (trex-route.service, its sudo rule); 4: the emulated-clients mode (trex-emu.service);
                          # 5: realistic traffic in GTP-U (trex-astfgtp.service); 6: blinking a port's light (identify.py, its sudo rule)
TREX_ROOT = "/opt/trex"
TREX_LINK = os.path.join(TREX_ROOT, "current")      # the TRex version in use; the web page switches it (through the helper)
TREX_RELEASES = "https://trex-tgn.cisco.com/trex/release/"

# Lowest ConnectX firmware known to work with the DPDK in TRex 3.x (older CX-5 firmware fails with
# "Failed to register unique umem for all SQs").
MLX_MIN_FW = {"ConnectX-5": (16, 35)}
DPDK_DRIVERS = ("vfio-pci", "igb_uio", "uio_pci_generic")

B, R, G, Y, D, N = "\033[1m", "\033[31m", "\033[32m", "\033[33m", "\033[2m", "\033[0m"
if not sys.stdout.isatty():
    B = R = G = Y = D = N = ""


def step(msg):
    print("\n%s==> %s%s" % (B, msg, N))


def info(msg):
    print("    " + msg)


def warn(msg):
    print("    %sWARNING:%s %s" % (Y, N, msg))


def die(msg):
    print("\n%sERROR:%s %s" % (R, N, msg), file=sys.stderr)
    sys.exit(1)


def run(cmd, check=True, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if check and r.returncode != 0:
        die("command failed: %s\n%s" % (" ".join(cmd), (r.stderr or r.stdout).strip()))
    return r


PKG_TOOLS = (("apt-get", "apt install"), ("dnf", "dnf install"), ("yum", "yum install"), ("zypper", "zypper install"),
             ("pacman", "pacman -S"), ("apk", "apk add"))
PKG_NAMES = {"systemctl": "systemd", "ip": "iproute2", "lspci": "pciutils", "ethtool": "ethtool", "sudo": "sudo",
             "useradd": "shadow-utils" if shutil.which("dnf") or shutil.which("yum") else "passwd"}


def install_hint(*tools):
    """'apt install pciutils' (or dnf, zypper, pacman ...) for this distribution."""
    cmd = next((c for exe, c in PKG_TOOLS if shutil.which(exe)), "install")
    names = []
    for t in tools:
        n = PKG_NAMES.get(t, t)
        if t == "ip" and cmd.split()[0] in ("dnf", "yum"):
            n = "iproute"
        names.append(n)
    return "%s %s" % (cmd, " ".join(names))


def distro():
    txt = read("/etc/os-release")
    m = re.search(r'^PRETTY_NAME="?([^"\n]*)', txt, re.M)
    return m.group(1) if m else "Linux"


def tool(name, *more):
    """Full path of a system tool (they live in different places on different distributions)."""
    for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        for n in (name,) + more:
            p = os.path.join(d, n)
            if os.access(p, os.X_OK):
                return p
    return shutil.which(name)


def url_opener(proxy):
    return urllib.request.build_opener(*([urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []))


def newest_trex(proxy):
    with url_opener(proxy).open(TREX_RELEASES, timeout=30) as r:
        page = r.read().decode("utf-8", "replace")
    vers = sorted(set(re.findall(r'href="(v\d{1,2}\.\d{1,3})\.tar\.gz"', page)),
                  key=lambda v: tuple(int(x) for x in v[1:].split(".")))
    if not vers:
        raise RuntimeError("no releases listed")
    return vers[-1]


def download_trex(ver, proxy):
    dest = os.path.join(TREX_ROOT, ver)
    if os.path.exists(os.path.join(dest, "t-rex-64")):
        return dest
    url = TREX_URL.format(ver=ver)
    step("Downloading TRex %s from Cisco (about 300 MB)" % ver)
    os.makedirs(TREX_ROOT, exist_ok=True)
    tgz = os.path.join(TREX_ROOT, ".download-%s.tar.gz" % ver)
    try:
        with url_opener(proxy).open(url, timeout=60) as r, open(tgz, "wb") as f:
            total, done, last = int(r.headers.get("Content-Length") or 0), 0, 0
            while True:
                chunk = r.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if sys.stdout.isatty() and time.time() - last > 1:
                    last = time.time()
                    print("\r    %d of %d MB" % (done >> 20, total >> 20), end="", flush=True)
        if sys.stdout.isatty():
            print()
    except Exception as e:
        try:
            os.remove(tgz)
        except OSError:
            pass
        die("Download failed (%s). Download %s yourself (with a proxy: --proxy URL), unpack it in %s and run the "
            "installer with --trex-dir." % (getattr(e, "reason", e), url, TREX_ROOT))
    run(["tar", "xzf", tgz, "-C", TREX_ROOT, "--no-same-owner"])
    os.remove(tgz)
    if not os.path.isfile(os.path.join(dest, "t-rex-64")):
        die("The download did not contain %s/t-rex-64." % dest)
    return dest


def read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def write(path, text, mode=0o644):
    tmp = path + ".tmp-install"
    with open(tmp, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


# ----------------------------------------------------------------------------- hardware discovery
def cpulist(text):
    cpus = []
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-")
            cpus.extend(range(int(a), int(b) + 1))
        else:
            cpus.append(int(part))
    return cpus


def short_pci(addr):
    return addr[5:] if addr.startswith("0000:") else addr


def default_route_devs():
    devs = set()
    for line in read("/proc/net/route").splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000":
            devs.add(f[0])
    return devs


def max_link_gbps(ifname):
    out = run(["ethtool", ifname], check=False).stdout if shutil.which("ethtool") else ""
    m = re.search(r"Supported link modes:(.*?)(?:\n\s*[A-Z][\w ]+:)", out, re.S)
    speeds = [int(x) for x in re.findall(r"(\d+)base", m.group(1))] if m else []
    if speeds:
        return max(speeds) / 1000.0
    sp = read("/sys/class/net/%s/speed" % ifname)
    return int(sp) / 1000.0 if sp.lstrip("-").isdigit() and int(sp) > 0 else None


def nic_list():
    """All Ethernet PCI functions with what we know about them."""
    routed = default_route_devs()
    ipv4 = {}
    for line in run(["ip", "-4", "-o", "addr"], check=False).stdout.splitlines():
        f = line.split()
        if len(f) > 3:
            ipv4.setdefault(f[1], []).append(f[3])
    masters = {}
    for line in run(["ip", "-o", "link"], check=False).stdout.splitlines():
        m = re.search(r"^\d+: ([^:@]+).*? master (\S+)", line)
        if m:
            masters[m.group(1)] = m.group(2)
    lspci = {}
    for line in run(["lspci", "-D", "-mm"], check=False).stdout.splitlines():
        f = re.findall(r'"([^"]*)"', line)
        if len(f) >= 3:
            lspci[line.split()[0]] = f[2]
    # map PCI address -> interface names, also for NICs whose netdev sits below a child device (virtio)
    pci_names = {}
    for net in glob.glob("/sys/class/net/*"):
        real = os.path.realpath(net + "/device") if os.path.exists(net + "/device") else ""
        pcis = re.findall(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]", real)
        if pcis:
            pci_names.setdefault(pcis[-1], []).append(os.path.basename(net))
    nics = []
    for dev in sorted(glob.glob("/sys/bus/pci/devices/*")):
        if not read(dev + "/class").startswith("0x0200"):
            continue
        pci = os.path.basename(dev)
        drv = os.path.basename(os.path.realpath(dev + "/driver")) if os.path.exists(dev + "/driver") else ""
        names = sorted(pci_names.get(pci, []))
        name = names[0] if names else ""
        numa = read(dev + "/numa_node", "-1")
        n = {"pci": pci, "short": short_pci(pci), "driver": drv, "name": name,
             "model": lspci.get(pci, read(dev + "/device")), "numa": max(0, int(numa)) if numa.lstrip("-").isdigit() else 0,
             "mac": read("/sys/class/net/%s/address" % name) if name else "",
             "link": read("/sys/class/net/%s/carrier" % name) == "1" if name else None,
             "gbps": max_link_gbps(name) if name else None, "fw": "", "in_use": ""}
        if name:
            reasons = []
            if name in routed:
                reasons.append("default route")
            if ipv4.get(name):
                reasons.append("has IP " + ipv4[name][0])
            if name in masters:
                reasons.append("member of " + masters[name])
            n["in_use"] = ", ".join(reasons)
            if shutil.which("ethtool"):
                m = re.search(r"firmware-version:\s*(\S+)", run(["ethtool", "-i", name], check=False).stdout)
                n["fw"] = m.group(1) if m else ""
        elif drv in DPDK_DRIVERS:
            n["in_use"] = ""                 # already bound for DPDK - fine for TRex
        nics.append(n)
    return nics


def print_nics(nics):
    print("\n    %s#   PCI           Interface      Driver       Speed   Link  NUMA  Model%s" % (B, N))
    for i, n in enumerate(nics, 1):
        speed = ("%gG" % n["gbps"]) if n["gbps"] else "?"
        link = "-" if n["link"] is None else ("up" if n["link"] else "down")
        line = "    %-3d %-13s %-14s %-12s %-7s %-5s %-5s %s" % (
            i, n["short"], n["name"] or ("(DPDK)" if n["driver"] in DPDK_DRIVERS else "(none)"), n["driver"] or "-",
            speed, link, n["numa"], n["model"][:46])
        if n["in_use"]:
            line = D + line + "   <- in use: " + n["in_use"] + N
        print(line)


def mlx_family(model):
    m = re.search(r"ConnectX-\d+( Dx| Lx)?", model)
    return m.group(0) if m else ""


def check_firmware(n):
    fam = mlx_family(n["model"])
    need = MLX_MIN_FW.get(fam)
    m = re.match(r"(\d+)\.(\d+)", n["fw"] or "")
    if need and m and (int(m.group(1)), int(m.group(2))) < need:
        warn("%s (%s) runs firmware %s. TRex needs %d.%d or newer on %s cards, otherwise it fails with\n"
             "             'Failed to register unique umem for all SQs'. Update it with mstflint first (see README)."
             % (n["short"], fam, n["fw"], need[0], need[1], fam))
        return False
    return True


# ----------------------------------------------------------------------------- CPU / memory planning
def node_cpus_ordered(numa):
    """CPUs of a NUMA node, one hyperthread per physical core first, then the siblings."""
    cpus = cpulist(read("/sys/devices/system/node/node%d/cpulist" % numa)) or \
        cpulist(read("/sys/devices/system/cpu/online"))
    seen, primary, secondary = set(), [], []
    for c in cpus:
        sib = cpulist(read("/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list" % c)) or [c]
        key = tuple(sorted(sib))
        (secondary if key in seen else primary).append(c)
        seen.add(key)
    return primary + secondary


def plan_cores(pair_nodes, want):
    """
    pair_nodes: NUMA node of every port pair. Returns (master, latency, [threads of pair 0], [pair 1] ...).
    TRex needs the same number of traffic threads for every pair; each pair gets CPUs on its own node.
    """
    pools = {n: node_cpus_ordered(n) for n in set(pair_nodes)}
    first = pools[pair_nodes[0]]
    if len(first) < 3:
        die("NUMA node %d has only %d CPUs. TRex needs at least 3." % (pair_nodes[0], len(first)))
    master, latency = first[0], first[1]
    pools[pair_nodes[0]] = first[2:]
    per_pair = []
    for n, pool in pools.items():
        users = pair_nodes.count(n)
        spare = 2 if len(pool) > 4 * users else 0          # leave a little for the OS on big machines
        per_pair.append((len(pool) - spare) // users)
    n = min(per_pair)
    if want:
        n = min(n, want)
    else:
        n = min(n, 16)
    if n < 1:
        die("Not enough CPUs for %d port pairs. Use fewer pairs." % len(pair_nodes))
    out = []
    for node in pair_nodes:
        out.append(sorted(pools[node][:n]))
        pools[node] = pools[node][n:]
    return master, latency, out


def plan_hugepages(want):
    if want:
        return want
    mem_gb = int(re.search(r"MemTotal:\s+(\d+)", read("/proc/meminfo")).group(1)) / 1024 / 1024
    if mem_gb >= 64:
        return 4096          # 8 GB
    if mem_gb >= 10:
        return 2048          # 4 GB
    if mem_gb >= 6:
        return 1024          # 2 GB
    die("This machine has %.1f GB RAM. TRex needs at least 6 GB." % mem_gb)


# ----------------------------------------------------------------------------- CPU isolation
def cpus_text(cpus):
    """[1,2,3,5] -> '1-3,5'"""
    out, cpus = [], sorted(set(cpus))
    i = 0
    while i < len(cpus):
        j = i
        while j + 1 < len(cpus) and cpus[j + 1] == cpus[j] + 1:
            j += 1
        out.append(str(cpus[i]) if i == j else "%d-%d" % (cpus[i], cpus[j]))
        i = j + 1
    return ",".join(out)


def cfg_busy_cpus(cfg):
    """The CPUs TRex keeps busy (latency thread and traffic threads) in a trex_cfg.yaml text. The control
    thread is left out: it is mostly idle and Linux needs somewhere to run."""
    cpus = set()
    m = re.search(r"latency_thread_id:\s*(\d+)", cfg)
    if m:
        cpus.add(int(m.group(1)))
    for m in re.finditer(r"threads:\s*\[([^\]]*)\]", cfg):
        cpus.update(int(x) for x in m.group(1).split(",") if x.strip().isdigit())
    return sorted(cpus)


def isolation_args(cpus):
    c = cpus_text(cpus)
    return "isolcpus=%s rcu_nocbs=%s" % (c, c)


def boot_method():
    """How this machine's kernel options can be changed: 'grub.d' (Debian, Ubuntu), 'grubby' (Fedora, RHEL,
    Rocky, Alma) or None (another boot loader setup: the installer only says what to add)."""
    if tool("update-grub") and os.path.isdir(os.path.dirname(GRUB_D_FILE)):
        return "grub.d"
    if tool("grubby"):
        return "grubby"
    return None


def isolation_now():
    """The isolation options this installer set before (None if none)."""
    m = re.search(r'(isolcpus=\S+ rcu_nocbs=[^"\s]+)', read(GRUB_D_FILE))
    if m:
        return m.group(1)
    return read(GRUBBY_STATE) or None


def set_isolation(want):
    """Sets (want = 'isolcpus=... rcu_nocbs=...') or removes (want = None) the kernel options. Returns a message."""
    have, method = isolation_now(), boot_method()
    if have == want:
        return None
    if method == "grub.d" or os.path.exists(GRUB_D_FILE):
        if want:
            write(GRUB_D_FILE, "# Written by the TRex Traffic Tester installer: keeps Linux off the CPUs TRex uses.\n"
                               "# Remove with: sudo ./install.sh --no-isolate-cpus (or delete this file and run update-grub)\n"
                               'GRUB_CMDLINE_LINUX_DEFAULT="$GRUB_CMDLINE_LINUX_DEFAULT %s"\n' % want)
        else:
            os.remove(GRUB_D_FILE)
        if run([tool("update-grub")], check=False).returncode != 0:
            warn("update-grub failed: check %s" % GRUB_D_FILE)
    elif method == "grubby":
        grubby = tool("grubby")
        if have:
            run([grubby, "--update-kernel=ALL", "--remove-args=" + have], check=False)
        if want:
            run([grubby, "--update-kernel=ALL", "--args=" + want])
            write(GRUBBY_STATE, want + "\n")
        elif os.path.exists(GRUBBY_STATE):
            os.remove(GRUBBY_STATE)
    else:
        return None
    return want or "removed"


def other_isolation():
    """isolcpus set by someone else in the boot configuration, which the installer leaves alone. (The running
    kernel's options are not looked at: they still show our own old value until the next reboot.)"""
    ours = isolation_now() or ""
    texts = [read("/etc/default/grub")] + [read(f) for f in sorted(glob.glob(os.path.join(os.path.dirname(GRUB_D_FILE), "*.cfg")))
                                            if f != GRUB_D_FILE]
    if tool("grubby") and not tool("update-grub"):
        texts.append(run([tool("grubby"), "--info=DEFAULT"], check=False).stdout)
    for text in texts:
        for line in text.splitlines():
            if line.lstrip().startswith("#"):
                continue
            m = re.search(r"isolcpus=[^\s\"']+", line)
            if m and m.group(0) not in ours:
                return m.group(0)
    return None


def virtual_machine():
    """The hypervisor's name when this runs in a virtual machine, else ''."""
    t = tool("systemd-detect-virt")
    if not t:
        return ""
    r = run([t, "--vm"], check=False)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() != "none" else ""


def cpu_isolation_step(args):
    step("Keeping Linux off the CPUs TRex uses")
    busy = cfg_busy_cpus(read(TREX_CFG))
    online = cpulist(read("/sys/devices/system/cpu/online"))
    have = isolation_now()
    if args.isolate_cpus is False:
        if have and set_isolation(None):
            info("Removed (%s). Back to normal after the next reboot." % have)
        else:
            info("Not used (--no-isolate-cpus).")
        return
    if not busy:
        info("Skipped: no TRex CPUs found in " + TREX_CFG)
        return
    if len(online) - len(busy) < 2:
        info("Skipped: TRex uses almost every CPU, so Linux needs to share them.")
        return
    other = other_isolation()
    if other:
        info("Skipped: the kernel already has %s, set outside this installer." % other)
        return
    want = isolation_args(busy)
    method = boot_method()
    if not have and not args.isolate_cpus:
        if args.yes or not sys.stdin.isatty() or not method:
            info("Tip: add --isolate-cpus for steadier results at high rates. It keeps Linux's own work off "
                 "CPUs %s (takes effect after a reboot)." % cpus_text(busy))
            return
        print("    TRex keeps CPUs %s busy. Linux can be kept off them for steadier results at high rates" % cpus_text(busy))
        print("    (kernel options %s; takes effect after a reboot)." % want)
        if input("    Do this? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            info("Not changed. Add --isolate-cpus later to do it.")
            return
    if not method:
        warn("This machine's boot setup is not GRUB with update-grub or grubby. Add these kernel options yourself, "
             "then reboot: " + want)
        return
    msg = set_isolation(want)
    active = want in read("/proc/cmdline")
    if msg is None and active:
        info("Already active: " + want)
    elif msg is None:
        info("Already set: %s. %sReboot to make it active.%s" % (want, B, N))
    elif active:
        info("Set (%s): %s. The running kernel already has it." % (method, want))
    else:
        info("Set (%s): %s. %sReboot to make it active.%s" % (method, want, B, N))
        if have:
            info("It was %s before: the TRex CPUs changed." % have)


# ----------------------------------------------------------------------------- steps
def find_trex(args):
    """The TRex folder to use: --download-trex, --trex-dir, the one in use (/opt/trex/current), the newest in
    /opt/trex, or else the newest release downloaded from Cisco."""
    if args.download_trex:
        ver = args.download_trex if args.download_trex.startswith("v") else "v" + args.download_trex
        if not re.match(r"^v\d{1,2}\.\d{1,3}$", ver):
            die("--download-trex wants a version like v3.08")
        return download_trex(ver, args.proxy)
    if args.trex_dir:
        return os.path.abspath(args.trex_dir)
    if os.path.isfile(os.path.join(TREX_LINK, "t-rex-64")):
        return os.path.realpath(TREX_LINK)                    # keep the version chosen on the web page
    found = sorted(glob.glob("/opt/trex/v*/t-rex-64") + glob.glob("/opt/trex*/t-rex-64") +
                   glob.glob("/opt/trex/*/t-rex-64"), key=os.path.getmtime)
    found = [f for f in found if not f.startswith(TREX_LINK + "/")]
    if found:
        return os.path.dirname(found[-1])
    step("TRex was not found in %s: looking up the newest release at Cisco" % TREX_ROOT)
    try:
        ver = newest_trex(args.proxy)
    except Exception as e:
        die("TRex is not installed and Cisco's release list could not be read (%s). Use --proxy URL, or download "
            "TRex yourself, unpack it in %s and run the installer with --trex-dir." % (getattr(e, "reason", e), TREX_ROOT))
    info("Newest TRex: %s" % ver)
    if sys.stdin.isatty() and not args.yes:
        if input("    Download it now? [Y/n] ").strip().lower() not in ("", "y", "yes"):
            die("TRex is needed. Use --trex-dir PATH or --download-trex VERSION.")
    return download_trex(ver, args.proxy)


def current_ports(nics):
    """The ports the existing /etc/trex_cfg.yaml uses, if they are all still on this machine."""
    m = re.search(r"interfaces\s*:\s*\[([^\]]*)\]", read(TREX_CFG))
    if not m:
        return None
    want = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()]
    by = {}
    for n in nics:
        by[n["pci"]] = by[n["short"]] = n
    got = [by.get(w) for w in want]
    if len(got) < 2 or len(got) % 2 or not all(got):
        return None
    return got


def suggest_ports(nics):
    """
    Suggest TRex ports, in pair order. Returns (ports, reason) or (None, why not).
    1. Keep what /etc/trex_cfg.yaml uses now, when all those ports still exist.
    2. Otherwise use every free port of the fastest kind and pair the two ports of each card
       (same PCI slot, or MAC addresses that differ only in the last byte, which is how
       passed-through ports of one card show up in a VM).
    Ports Linux uses (IP address, default route, bridge) are never suggested.
    """
    cur = current_ports(nics)
    if cur and not any(n["in_use"] for n in cur):
        return cur, "the same ports as the current TRex setup"
    free = [n for n in nics if not n["in_use"] and n["driver"] not in ("virtio-pci", "virtio_net")]
    known = [n["gbps"] for n in free if n["gbps"]]
    if known:
        top = max(known)
        free = [n for n in free if not n["gbps"] or n["gbps"] == top]
    if len(free) < 2:
        return None, "fewer than two free fast ports were found"

    slot = lambda n: n["pci"].rsplit(".", 1)[0]                 # domain:bus:device
    per_slot = {}
    for n in free:
        per_slot[slot(n)] = per_slot.get(slot(n), 0) + 1

    def card(n):
        if per_slot[slot(n)] >= 2 or not re.match(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$", n["mac"].lower()):
            return ("slot", slot(n))
        return ("mac", int(n["mac"].replace(":", ""), 16) >> 1)  # dual-port cards use MAC n and n+1

    groups = {}
    for n in free:
        groups.setdefault(card(n), []).append(n)
    pairs, single = [], []
    for key in sorted(groups, key=lambda k: min(x["pci"] for x in groups[k])):
        g = sorted(groups[key], key=lambda x: x["pci"])
        while len(g) >= 2:
            pairs.append((g.pop(0), g.pop(0)))
        single += g
    single.sort(key=lambda x: (x["model"], x["pci"]))
    mixed = False
    while len(single) >= 2:                                     # left-over ports of different cards
        pairs.append((single.pop(0), single.pop(0)))
        mixed = True
    ports = [p for ab in pairs for p in ab]
    reason = "all free %sports, the two ports of each card as one pair" % (
        "%gG " % max(known) if known else "")
    if mixed:
        reason += " (some pairs use ports of two different cards)"
    if single:
        reason += "; %s is left over (no partner)" % single[0]["short"]
    return ports, reason


def print_plan(ports):
    for i, p in enumerate(ports):
        if i % 2 == 0:
            print("    %sPair %d%s" % (B, i // 2 + 1, N))
        print("      TRex port %d = %-13s %-14s %-6s %s" % (i, p["short"], p["name"] or "(DPDK)",
                                                         ("%gG" % p["gbps"]) if p["gbps"] else "?", p["model"][:40]))


def choose_ports(args, nics):
    by_pci = {}
    for n in nics:
        by_pci[n["pci"]] = by_pci[n["short"]] = n
        if n["name"]:
            by_pci[n["name"]] = n
    if args.ports and args.ports.strip().lower() != "auto":
        picked = []
        for p in args.ports.split(","):
            p = p.strip()
            if p not in by_pci:
                die("'%s' is not an Ethernet port on this machine. Run with --list to see them." % p)
            picked.append(by_pci[p])
    else:
        sugg, why = suggest_ports(nics)
        auto = bool(args.ports) or args.yes or not sys.stdin.isatty()
        if auto:
            if not sugg:
                die("Could not pick ports by myself: %s. Use --ports A,B[,C,D...] (see --list)." % why)
            info("Ports picked automatically: " + why)
            print_plan(sugg)
            picked = sugg
        else:
            print_nics(nics)
            picked = None
            if sugg:
                print("\n    %sSuggested%s (%s):" % (B, N, why))
                print_plan(sugg)
                a = input("\n    Use these ports? [Y/n] ").strip().lower()
                if a in ("", "y", "yes"):
                    picked = sugg
    if picked is None:
        print("\n    TRex uses ports in pairs: port 0 + 1, port 2 + 3, ... Both ports of a pair are cabled to the")
        print("    device you want to test. The ports are taken away from Linux while TRex runs, so never pick")
        print("    the one you log in through.")
        free = len([n for n in nics if not n["in_use"]])
        while True:
            a = input("    How many port pairs? [1-%d] " % max(1, free // 2)).strip() or "1"
            if a.isdigit() and 1 <= int(a) <= max(1, len(nics) // 2):
                npairs = int(a)
                break
            print("    Please type a number.")
        picked = []
        for i in range(2 * npairs):
            while True:
                a = input("    Number of the port to use as TRex port %d (pair %d): " % (i, i // 2 + 1)).strip()
                if a.isdigit() and 1 <= int(a) <= len(nics) and nics[int(a) - 1] not in picked:
                    picked.append(nics[int(a) - 1])
                    break
                print("    Please type one of the numbers in the list (each port only once).")
    if len(picked) < 2 or len(picked) % 2:
        die("TRex needs an even number of ports (pairs): got %d." % len(picked))
    if len(set(p["pci"] for p in picked)) != len(picked):
        die("The same port was given twice.")
    for n in picked:
        if n["in_use"] and not args.force:
            die("%s (%s) looks in use by this server (%s). Using it for TRex would cut that connection.\n"
                "       Pick another port, or add --force if you are sure." % (n["short"], n["name"], n["in_use"]))
    return picked


def write_trex_cfg(trex_dir, ports, master, latency, pair_threads, gbps):
    ifs = ", ".join('"%s"' % p["short"] for p in ports)
    lines = [
        "### Generated by the TRex Traffic Tester installer on %s (%s)" % (socket.gethostname(), time.strftime("%Y-%m-%d")),
    ] + ["### Port %d: %s %s %s" % (i, p["short"], p["name"] or "", p["model"]) for i, p in enumerate(ports)] + [
        "- version: 2",
        "  interfaces: [%s]" % ifs,
        "  port_limit: %d" % len(ports),
        "  port_bandwidth_gb: %g" % gbps,
        "  port_mtu: 9600            # allows test frames up to 9216 bytes (jumbo)",
    ]
    if all(p["mac"] for p in ports):
        lines.append("  port_info:")
        for i, p in enumerate(ports):
            lines += ["    - src_mac: %s" % p["mac"], "      dest_mac: %s" % ports[i ^ 1]["mac"]]
    lines += ["  platform:",
              "    master_thread_id: %d" % master,
              "    latency_thread_id: %d" % latency,
              "    dual_if:"]
    for k, threads in enumerate(pair_threads):
        lines += ["      - socket: %d" % ports[2 * k]["numa"],
                  "        threads: [%s]" % ",".join(str(t) for t in threads)]
    lines.append("")
    if os.path.exists(TREX_CFG):
        shutil.copy2(TREX_CFG, TREX_CFG + ".bak-" + time.strftime("%Y%m%d-%H%M%S"))
    write(TREX_CFG, "\n".join(lines))


ROUTE_CFG = "/etc/trex_cfg_route.yaml"
TREX_MODES = ("stl", "astf", "route", "emu", "astfgtp")


def unit_text(mode, trex_dir, cores, extra):
    others = " ".join("trex-%s.service" % m for m in TREX_MODES if m != mode)
    desc = {"stl": "stateless: traffic blast", "astf": "advanced stateful: realistic traffic",
            "route": "stateless with BIRD: routing tests", "emu": "stateless with the EMU server: emulated clients",
            "astfgtp": "advanced stateful in software mode: realistic traffic in GTP-U tunnels"}[mode]
    args = {"stl": "-i --no-scapy-server", "astf": "--astf -i", "route": "-i --no-scapy-server --bird-server --software",
            "emu": "-i --no-scapy-server --software --emu-zmq",
            "astfgtp": "--astf -i --software --tso-disable --lro-disable"}[mode]   # TRex tunnels GTP-U only in software mode, without TSO
    cfg = TREX_CFG
    pre = post = ""
    if mode == "route":
        # the routing mode's config is the main one plus the Linux-based stack (which BIRD needs), made fresh at every
        # start so port changes carry over
        cfg = ROUTE_CFG
        pre = "ExecStartPre=/bin/sh -c \"awk '{print} /^  interfaces:/{print \\\"  stack: linux_based\\\"}' %s > %s\"\n" % (TREX_CFG, ROUTE_CFG)
        # TRex leaves the Linux-based stack's namespaces behind when it stops (it only clears them at its next start)
        post = "ExecStopPost=/bin/sh -c \"for n in $$(ip netns list | awk '/^trex-a-/{print $$1}'); do ip netns del $$n; done; true\"\n"
    start = "{dir}/t-rex-64 {args} -c {cores} {extra}--no-key --iom 0 --cfg {cfg}".format(dir=trex_dir, args=args, cores=cores, extra=extra, cfg=cfg)
    if mode == "emu":
        # the EMU server (emulated clients) runs next to TRex and talks to it over ZMQ; it stops with the service
        start = "/bin/sh -c 'LD_LIBRARY_PATH={dir}/so/x86_64 {dir}/trex_emu/trex-emu & exec {start}'".format(dir=trex_dir, start=start)
    return """[Unit]
Description=TRex traffic engine ({desc})
Conflicts={others}
After=network-online.target

[Service]
Type=simple
WorkingDirectory={dir}
{pre}ExecStart={start}
{post}LimitMEMLOCK=infinity
TimeoutStopSec=30
Restart=no

[Install]
WantedBy=multi-user.target
""".format(desc=desc, others=others, dir=trex_dir, start=start, pre=pre, post=post)


def web_unit_text(user, trex_dir, port, python="/usr/bin/python3"):
    return """[Unit]
Description=TRex Traffic Tester web interface
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={user}
Group={user}
WorkingDirectory={app}
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONWARNINGS=ignore
Environment=HOME={data}
Environment=TREX_DIR={trex}
Environment=TREX_CFG={cfg}
Environment=TREX_WEB_DATA={data}
Environment=TREX_WEB_PORT={port}
ExecStart={python} {app}/server.py
AmbientCapabilities=CAP_NET_BIND_SERVICE
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
""".format(user=user, app=APP_DIR, data=DATA_DIR, trex=trex_dir, cfg=TREX_CFG, port=port, python=python)


def firewall_hint(port):
    """A sentence when a running host firewall may block the web page, else ''."""
    if tool("firewall-cmd") and run([tool("firewall-cmd"), "--state"], check=False).stdout.strip() == "running":
        if str(port) not in run([tool("firewall-cmd"), "--list-all"], check=False).stdout:
            return ("firewalld is running and may block the web page. Open it with: firewall-cmd --permanent --add-port=%d/tcp "
                    "&& firewall-cmd --reload (and 443/tcp if you turn on https)" % port)
    if tool("ufw") and "Status: active" in run([tool("ufw"), "status"], check=False).stdout:
        return "ufw is active and may block the web page. Open it with: ufw allow %d/tcp (and 443/tcp for https)" % port
    return ""


def main():
    if sys.version_info < (3, 8):
        sys.exit("Python 3.8 or newer is needed (this is %d.%d). Install a newer python3 and run the installer again."
                 % sys.version_info[:2])
    sys.stdout.reconfigure(line_buffering=True)
    ap = argparse.ArgumentParser(description="Install the TRex Traffic Tester web interface.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--list", action="store_true", help="only list the network ports and exit")
    ap.add_argument("--ports", help="ports for TRex in pairs, as PCI addresses or interface names: A,B[,C,D...], "
                                     "or 'auto' to take the suggested ports (also the default with --yes)")
    ap.add_argument("--trex-dir", help="where TRex is unpacked (default: newest /opt/trex/v*)")
    ap.add_argument("--download-trex", metavar="VERSION", help="download TRex VERSION (e.g. v3.08) into /opt/trex")
    ap.add_argument("--cores", type=int, help="traffic CPU threads per port pair (default: automatic, up to 16)")
    ap.add_argument("--hugepages", type=int, help="number of 2 MB hugepages (default: automatic)")
    ap.add_argument("--speed", type=float, help="port speed in Gbit/s if it cannot be detected")
    ap.add_argument("--web-port", type=int, default=80, help="port for the web page (default 80)")
    ap.add_argument("--user", default="trexweb", help="system user that runs the web interface")
    ap.add_argument("--keep-trex-cfg", action="store_true", help="do not touch an existing /etc/trex_cfg.yaml")
    ap.add_argument("--force", action="store_true", help="allow ports that look in use")
    ap.add_argument("--yes", action="store_true", help="do not ask questions")
    ap.add_argument("--proxy", default="", help="HTTP(S) proxy for downloading TRex and reading its releases, e.g. http://proxy:3128")
    ap.add_argument("--allow-trex-upload", action="store_true",
                    help="let the web page install a TRex file uploaded to it (for testers without internet). "
                         "TRex runs as root, so anyone with the full access password can then run code as root")
    iso = ap.add_mutually_exclusive_group()
    iso.add_argument("--isolate-cpus", dest="isolate_cpus", action="store_true", default=None,
                     help="keep Linux off the CPUs TRex uses (kernel options isolcpus/rcu_nocbs, active after a reboot). "
                          "Asked when run without --yes; once set, it is kept in step with the TRex CPUs")
    iso.add_argument("--no-isolate-cpus", dest="isolate_cpus", action="store_false",
                     help="remove that again")
    args = ap.parse_args()

    if os.geteuid() != 0:
        die("Run the installer as root: sudo ./install.sh")
    missing = [t for t in ("systemctl", "ip", "lspci", "sudo", "useradd") if not tool(t)]
    if missing:
        die("Missing on this %s: %s. Install with: %s" % (distro(), ", ".join(missing), install_hint(*missing)))
    if not os.path.isdir("/run/systemd/system"):
        die("This machine does not run systemd, which the tester's services need.")
    if not tool("ethtool"):
        warn("'ethtool' is not installed, so port speeds cannot be detected (%s)." % install_hint("ethtool"))
    if not re.search(r"^\s*[@#]includedir\s+/etc/sudoers\.d", read("/etc/sudoers"), re.M):
        warn("/etc/sudoers does not include /etc/sudoers.d: add the line '@includedir /etc/sudoers.d' (with visudo), "
             "or the web page cannot start TRex.")
    paths = {"python": sys.executable,                  # as started (/usr/bin/python3), not its target: survives upgrades
             "systemctl": tool("systemctl"), "systemd_run": tool("systemd-run")}
    if not paths["systemd_run"]:
        die("'systemd-run' is missing (it comes with systemd).")

    nics = nic_list()
    if not nics:
        die("No Ethernet ports found.")
    if args.list:
        print_nics(nics)
        sugg, why = suggest_ports(nics)
        if sugg:
            print("\n    %sSuggested for TRex%s (%s):" % (B, N, why))
            print_plan(sugg)
        else:
            print("\n    No suggestion: %s." % why)
        return

    print("%sTRex Traffic Tester installer%s  (%s, %s)" % (B, N, socket.gethostname(), distro()))
    trex_dir = find_trex(args)
    if not os.path.exists(os.path.join(trex_dir, "t-rex-64")):
        die("%s does not look like a TRex folder (no t-rex-64 in it)." % trex_dir)
    if os.path.lexists(TREX_LINK) and not os.path.islink(TREX_LINK):
        die("%s is a folder, but the installer needs that name for a link to the TRex in use: rename it." % TREX_LINK)
    os.makedirs(TREX_ROOT, exist_ok=True)
    if os.path.realpath(TREX_LINK) != os.path.realpath(trex_dir):
        tmp = TREX_LINK + ".new"
        if os.path.lexists(tmp):
            os.remove(tmp)
        os.symlink(trex_dir, tmp)
        os.replace(tmp, TREX_LINK)
    step("Using TRex in %s (%s points to it)" % (trex_dir, TREX_LINK))

    mlx = False
    if args.keep_trex_cfg and os.path.exists(TREX_CFG):
        step("Keeping the existing " + TREX_CFG)
        cfg = read(TREX_CFG)
        m = re.search(r"threads:\s*\[([^\]]*)\]", cfg)                 # same count for every pair
        n_threads = len(m.group(1).split(",")) if m else 1
        mlx = "mlx5" in "".join(n["driver"] for n in nics if n["short"] in cfg or n["pci"] in cfg)
    else:
        step("Choosing the TRex ports")
        ports = choose_ports(args, nics)
        for i, p in enumerate(ports):
            info("TRex port %d (pair %d) = %s %s (%s, %s, NUMA %d)" % (i, i // 2 + 1, p["short"], p["name"] or "",
                                                                    p["model"], p["driver"], p["numa"]))
        mlx = all(p["driver"] == "mlx5_core" for p in ports)
        for k in range(len(ports) // 2):
            a, b = ports[2 * k], ports[2 * k + 1]
            if a["numa"] != b["numa"]:
                warn("Pair %d: the ports are on different NUMA nodes (%d and %d). Performance will be lower."
                     % (k + 1, a["numa"], b["numa"]))
            if a["gbps"] and b["gbps"] and a["gbps"] != b["gbps"]:
                warn("Pair %d: the ports have different speeds (%gG and %gG)." % (k + 1, a["gbps"], b["gbps"]))
        fw_ok = all(check_firmware(p) for p in ports)
        if not mlx:
            if any(p["driver"] == "mlx5_core" for p in ports):
                warn("Mixing Mellanox and other NICs in one TRex pair is not supported well.")
            info("These ports will be taken away from Linux (bound to a DPDK driver) whenever TRex runs.")
            if not glob.glob("/sys/kernel/iommu_groups/*"):
                warn("IOMMU is off. For Intel/Broadcom NICs add intel_iommu=on (or amd_iommu=on) iommu=pt "
                     "to the kernel command line, or TRex may fail to take over the ports.")
        speeds = [p["gbps"] for p in ports if p["gbps"]]
        gbps = args.speed or (max(speeds) if speeds else None)
        if not gbps:
            die("Could not detect the port speed. Add --speed 25 (or 10, 40, 100 ...).")
        master, latency, pair_threads = plan_cores([ports[2 * k]["numa"] for k in range(len(ports) // 2)], args.cores)
        n_threads = len(pair_threads[0])
        info("Line speed %gG · CPUs: control %d, latency %d" % (gbps, master, latency))
        for k, t in enumerate(pair_threads):
            info("    pair %d traffic CPUs: %s" % (k + 1, t))
        if gbps >= 100 and n_threads < 8:
            warn("Only %d traffic CPUs per pair. At %gG and above TRex needs many CPUs per pair to reach line "
                 "rate with small packets." % (n_threads, gbps))
        write_trex_cfg(trex_dir, ports, master, latency, pair_threads, gbps)
        info("Wrote " + TREX_CFG + " (old one backed up next to it)")
        if not fw_ok and not args.force:
            die("Fix the firmware first (or add --force to install anyway).")

    cpu_isolation_step(args)

    step("Reserving memory for TRex (hugepages)")
    pages = plan_hugepages(args.hugepages)
    write(SYSCTL_FILE, "vm.nr_hugepages=%d\n" % pages)
    run(["sysctl", "-q", "-p", SYSCTL_FILE], check=False)
    got = int(re.search(r"HugePages_Total:\s+(\d+)", read("/proc/meminfo")).group(1))
    info("%d x 2 MB = %d GB (now active: %d pages)" % (pages, pages * 2 // 1024, got))
    if got < pages:
        warn("Only %d hugepages could be reserved right now (memory is fragmented). A reboot fixes this." % got)

    step("Installing the web interface in " + APP_DIR)
    user = args.user
    try:
        pwd.getpwnam(user)
    except KeyError:
        nologin = tool("nologin") or "/bin/false"
        run([tool("useradd"), "--system", "--home-dir", DATA_DIR, "--no-create-home", "--shell", nologin, user])
        info("Created system user '%s'" % user)
    for name in ("trex-web",):
        run(["systemctl", "stop", name + ".service"], check=False)
    os.makedirs(os.path.join(APP_DIR, "static"), exist_ok=True)
    os.makedirs(DATA_DIR, exist_ok=True)
    for f in glob.glob(os.path.join(APP_SRC, "*.py")):          # every module of the web app
        shutil.copy2(f, os.path.join(APP_DIR, os.path.basename(f)))
    for f in ("VERSION", "CHANGELOG.md"):                          # the version and its release notes (/whatsnew)
        if os.path.isfile(os.path.join(APP_SRC, "..", f)):
            shutil.copy2(os.path.join(APP_SRC, "..", f), os.path.join(APP_DIR, f))
    for f in glob.glob(os.path.join(APP_SRC, "static", "*")):
        shutil.copy2(f, os.path.join(APP_DIR, "static"))
    shutil.rmtree(os.path.join(APP_DIR, "__pycache__"), ignore_errors=True)
    run(["chown", "-R", "root:root", APP_DIR])
    run(["chown", "-R", "%s:%s" % (user, user), DATA_DIR])
    os.chmod(DATA_DIR, 0o700)

    step("Setting up the services")
    extra = "--no-ofed-check " if mlx else ""
    for mode in TREX_MODES:
        write(os.path.join(UNIT_DIR, "trex-%s.service" % mode), unit_text(mode, TREX_LINK, n_threads, extra))
    write(os.path.join(UNIT_DIR, "trex-web.service"), web_unit_text(user, TREX_LINK, args.web_port, paths["python"]))
    cmds = ", ".join("%s %s trex-%s.service" % (paths["systemctl"], a, m)
                     for a in ("start", "stop", "restart") for m in TREX_MODES)
    os.makedirs(HELPER_DIR, exist_ok=True)
    for f in ("updater.py", "identify.py"):
        shutil.copy2(os.path.join(APP_SRC, f), os.path.join(HELPER_DIR, f))
    write(os.path.join(HELPER_DIR, "SETUP"), "%d\n" % SYSTEM_SETUP)
    write(os.path.join(HELPER_DIR, "config.json"), json.dumps(dict(
        paths, setup=SYSTEM_SETUP, trex_root=TREX_ROOT, allow_trex_upload=bool(args.allow_trex_upload), proxy=args.proxy), indent=2) + "\n")
    run(["chown", "-R", "root:root", HELPER_DIR])
    os.chmod(HELPER_DIR, 0o755)
    os.chmod(os.path.join(HELPER_DIR, "updater.py"), 0o755)
    os.chmod(os.path.join(HELPER_DIR, "identify.py"), 0o755)
    helper = ", ".join("%s --unit=trex-web-update --collect --quiet %s %s/updater.py %s"
                       % (paths["systemd_run"], paths["python"], HELPER_DIR, a) for a in ("apply", "rollback", "trex"))
    sudo = "# Lets the TRex web interface switch the traffic engine mode, and nothing else.\n" \
           "%s ALL=(root) NOPASSWD: %s\n" % (user, cmds) + \
           "# Lets it install a tested version of its own files, and install or switch TRex versions, from the web page\n" \
           "# (the fixed helper in %s; it takes no arguments from the page).\n" \
           "%s ALL=(root) NOPASSWD: %s\n" % (HELPER_DIR, user, helper) + \
           "# Lets it blink one TRex port's light for 30 seconds (ethtool --identify), to find the port on the server.\n" \
           "%s ALL=(root) NOPASSWD: %s\n" % (user, ", ".join("%s %s/identify.py %d" % (paths["python"], HELPER_DIR, n)
                                                         for n in range(16)))
    write(SUDOERS_FILE + ".new", sudo, 0o440)
    if run(["visudo", "-cf", SUDOERS_FILE + ".new"], check=False).returncode != 0:
        os.remove(SUDOERS_FILE + ".new")
        die("The generated sudoers rule did not validate.")
    os.replace(SUDOERS_FILE + ".new", SUDOERS_FILE)
    run(["systemctl", "stop"] + ["trex-%s.service" % m for m in TREX_MODES], check=False)
    run(["systemctl", "daemon-reload"])
    run(["systemctl", "disable"] + ["trex-%s.service" % m for m in TREX_MODES], check=False)
    run(["systemctl", "enable", "trex-web.service"], check=False)

    if not os.path.exists(os.path.join(DATA_DIR, "config.json")):
        step("Choosing the shared password for the web page")
        env = dict(os.environ, TREX_WEB_DATA=DATA_DIR)
        if sys.stdin.isatty() and not args.yes:
            subprocess.run(["/usr/bin/python3", os.path.join(APP_DIR, "server.py"), "--set-password"], env=env)
        else:
            subprocess.run(["/usr/bin/python3", "-c", "import sys; sys.path.insert(0, %r); import server; server.load_conf()"
                            % APP_DIR], env=env)
            warn("No password was set, so it is 'trex'. Change it on the web page (Change password).")
        run(["chown", "-R", "%s:%s" % (user, user), DATA_DIR])
        for f in glob.glob(os.path.join(DATA_DIR, "*")):
            os.chmod(f, 0o600)

    run(["systemctl", "restart", "trex-web.service"])

    step("Starting TRex to check that everything works (up to 2 minutes)")
    ok = False
    for _ in range(120):
        time.sleep(1)
        try:
            with socket.create_connection(("127.0.0.1", 4501), timeout=1):
                ok = True
                break
        except OSError:
            pass
        if run(["systemctl", "is-failed", "trex-stl.service"], check=False).stdout.strip() == "failed":
            break
    if not ok:
        log = run(["journalctl", "-u", "trex-stl.service", "-n", "25", "--no-pager"], check=False).stdout
        print(D + log + N)
        hints = []
        if "OFED" in log:
            hints.append("TRex wants Mellanox OFED: re-run the installer (it adds --no-ofed-check for Mellanox ports).")
        if "MTU" in log:
            hints.append("The NIC refused the MTU: lower port_mtu in %s." % TREX_CFG)
        if "umem" in log:
            hints.append("Mellanox firmware is too old: update it (see README).")
        if "huge" in log.lower():
            hints.append("Not enough hugepages: reboot, or use --hugepages with a lower number.")
        die("TRex did not start.%s\n       Full log: journalctl -u trex-stl" %
            ("".join("\n       - " + h for h in hints)))

    ips = [a.split("/")[0] for line in run(["ip", "-4", "-o", "addr"], check=False).stdout.splitlines()
           for a in line.split()[3:4] if not a.startswith("127.")]
    url_port = "" if args.web_port == 80 else ":%d" % args.web_port
    print("\n%s%sDone.%s TRex is running and the web page is at:" % (B, G, N))
    for ip in ips[:3]:
        print("    http://%s%s" % (ip, url_port))
    fw = firewall_hint(args.web_port)
    if fw:
        warn(fw)
    vm = virtual_machine()
    if vm:
        print("\n    This tester is a virtual machine (%s). For full speed its CPUs and memory must be on the same\n"
              "    CPU socket as its network ports on the host. If not done yet: run tools/kvm-host-tune.py on the host (see README)." % vm)
    print("\n    Change ports later:  sudo ./install.sh            (asks again)")
    print("    Uninstall:           sudo ./uninstall.sh")


if __name__ == "__main__":
    main()
