#!/usr/bin/env python3
"""Blink one TRex port's light, so it can be found on the back of the server (a small root helper).

install.py puts it in /usr/local/lib/trex-web and adds a sudo rule that allows exactly

    sudo <python> /usr/local/lib/trex-web/identify.py <port number>

for the port numbers 0 to 15 and nothing else. It reads that port's PCI address from the TRex config,
finds the Linux interface on that PCI function and runs `ethtool --identify` on it for 30 seconds.
It takes nothing else from the web page. Exit codes: 0 done, 2 bad port number, 3 the port is not in
the TRex config, 4 Linux has no interface for the port, 5 ethtool failed or the card cannot blink.
"""
import os
import re
import shutil
import subprocess
import sys

CFG = "/etc/trex_cfg.yaml"
SECONDS = 30
MAX_PORTS = 16


def pci_of(port, path=CFG):
    """The PCI address of TRex port <port> in the TRex config, as written there, or ''."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return ""
    m = re.search(r"^\s*-?\s*interfaces\s*:\s*\[([^\]]*)\]", text, re.M)
    ifs = [x.strip().strip("'\"") for x in m.group(1).split(",") if x.strip()] if m else []
    return ifs[port] if port < len(ifs) else ""


def netdev_of(pci, sysfs="/sys/bus/pci/devices"):
    """(Linux interface name or '', driver name or '') of a PCI function."""
    full = pci if pci.count(":") == 2 else "0000:" + pci
    dev = os.path.join(sysfs, full)
    drv = os.path.basename(os.path.realpath(dev + "/driver")) if os.path.exists(dev + "/driver") else ""
    try:
        names = sorted(os.listdir(dev + "/net"))
    except OSError:
        names = []
    return (names[0] if names else ""), drv


def main(argv, cfg=CFG, sysfs="/sys/bus/pci/devices", ethtool=None):
    if len(argv) != 2 or not argv[1].isdigit() or int(argv[1]) >= MAX_PORTS:
        print("usage: identify.py <port number 0-%d>" % (MAX_PORTS - 1))
        return 2
    port = int(argv[1])
    pci = pci_of(port, cfg)
    if not pci:
        print("TRex port %d is not in the TRex config (%s)." % (port, cfg))
        return 3
    name, drv = netdev_of(pci, sysfs)
    if not name:
        print("Linux has no network interface for TRex port %d (PCI %s%s), so its light cannot be blinked from "
              "software: TRex has taken the card over (DPDK). Cards that keep their Linux interface while TRex "
              "runs, such as Mellanox / NVIDIA ConnectX, can blink." % (port, pci, ", driver " + drv if drv else ""))
        return 4
    tool = ethtool or shutil.which("ethtool") or "/usr/sbin/ethtool"
    if not os.path.exists(tool):
        print("ethtool is not installed on the tester.")
        return 5
    r = subprocess.run([tool, "--identify", name, str(SECONDS)], capture_output=True, text=True)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()
        print("The card did not blink %s: %s" % (name, err[-1] if err else "ethtool failed (code %d)" % r.returncode))
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
