# TRex Traffic Tester

A web page for testing switches, routers and firewalls with [Cisco TRex](https://trex-tgn.cisco.com), made for people who are not traffic-generator experts.
Pick a question ("Does it forward at line rate?", "How long does a failover take?", "Does the carrier deliver what the contract says?"),
press Start, and get a plain-language verdict and a printable report. Every result is saved per device, compared with the previous run,
and can be checked against targets, so a firmware update that makes things worse is noticed.

Runs on any Linux server with TRex-capable network cards (tested on NVIDIA/Mellanox ConnectX-5; ConnectX-6/7 and Intel cards use the same paths).
The web app is pure Python standard library plus plain HTML/JavaScript: no frameworks, nothing downloaded by the browser.
What changed in each version: [release notes](CHANGELOG.md).

![The tester page: choose a test, watch the results](docs/screenshots/main.png)

## What it tests

| Question | Test |
|---|---|
| Does the device forward at this speed without loss? What is the delay? | **Traffic blast**: any packet size (64 B to 9216 B jumbo) or IMIX, delay percentiles, jitter |
| What is the highest speed without loss for each packet size? | **Packet size sweep** (RFC 2544 throughput) |
| I need the standard acceptance report. | **RFC 2544 report**: throughput, delay, frame loss and back-to-back, with optional strict 60 s steps |
| How big a burst does it take? How big is its buffer? | **Burst / buffer test** (RFC 2544 back-to-back) |
| How many MAC addresses does a switch learn, and how fast? | **Switch MAC address table**: table size and learning rate (RFC 2889), with one port pair |
| Are the VLANs on a switch kept apart? | **VLAN separation**: allowed VLANs get through in the same VLAN, blocked ones don't, nothing leaks; optional native-VLAN and VLAN-hopping checks |
| How fast does a UPF or an N3 / S1-U path forward GTP-U? How many tunnels? | **Mobile user plane (GTP-U)**: highest speed per packet size inside GTP-U tunnels, and tunnel scale (1,000 tunnels up to millions) without loss; through a router/firewall or into a UPF; the traffic blast and the long test can also run inside GTP-U tunnels, through the device or into a UPF |
| Which user packets fit through the GTP-U tunnel? | **GTP-U MTU and fragmentation**: the largest user packet that crosses in one piece, exact to the byte; whether bigger ones are fragmented (outer or inner), dropped with ICMP or silently, and what fragmenting costs in packets per second |
| How many BGP / OSPF routes does a router really forward? How fast does it converge? | **Routing**: TRex's BIRD peers with the router and announces 1,000 up to 2,000,000 prefixes with traffic to every one: routes forwarded, routes installed per second, removal time; and convergence to a backup peer when the primary withdraws, closes its session or goes silent (RFC 7747 style, optionally with BFD); route flapping next to stable routes; IPv4 or IPv6 (BGP over IPv6, OSPFv3) |
| What are the firewall's data sheet numbers, measured to a standard? | **Firewall benchmark (RFC 9411)** on the Realistic traffic tab: throughput with an application mix, TCP/HTTP connections per second and HTTP throughput by object size, delay under load, concurrent connections; each a search with a confirmation run |
| Does the NAT64 / 464XLAT translator work, and how much can it take? | **IPv6 to IPv4 translation** on the Packet size sweep tab: field-by-field translation check both ways (UDP, TCP, ICMP), throughput per RFC 8219 frame size, most sessions, idle mapping timeout |
| Do VXLAN, Geneve, GRE or IPsec tunnels get through whole and at speed? | **Overlay tunnels** on the Packet size sweep tab: device on the path or the tunnel end; MTU check with full-size inner packets, throughput per size, tunnel scale |
| Does the DHCP / DHCPv6 server give every client an address, also with a VLAN per subscriber? How many ARP / IPv6 neighbours can a router hold? Does IGMP / MLD snooping work? | **Emulated clients** on the Packet size sweep tab (TRex EMU): up to 65,536 simulated hosts with their own MAC addresses; DHCP, DHCPv6, SLAAC or dual stack, per-subscriber VLANs (QinQ) and option 82; leases and speed, the neighbour table limit, multicast to exactly the joined groups and nothing after leaving |
| Does voice and video survive a full link? | **Priority traffic (QoS)**: 2–4 DSCP classes, loss and delay per class |
| How long does traffic stop when a link or unit fails? | **Failover**: the outage in milliseconds, per direction |
| Does a carrier or WAN service deliver what was agreed? | **Service test (ITU-T Y.1564)**: per-service CIR/EIR steps, policing, 15 min–24 h performance test with availability |
| Does it pass this particular traffic I recorded? | **Replay a capture file** (pcap / pcapng) |
| How does a firewall handle real users? | **Realistic traffic**: real application sessions (web, HTTPS, enterprise, internet, voice/video, DNS or your own mix), at a rate or in Gbit/s, judged per application; also as mobile subscribers inside GTP-U tunnels, through the device or into a UPF |
| How many connections per second, or open at once? | **Connection limits** |
| Is it stable overnight or over a weekend? | **Long test**: up to 7 days, minute by minute, with alerts |
| Quick check after cabling or a change? | **Test suites**: several tests, one verdict |

Around the tests:

- **Templates**: save any test setup under a name; run it, queue it, schedule it or fill in its form again later (also `{"template": "…"}` in `POST /api/run`).
- **Results and reports**: every run saved with device name and version; printable reports (or PDF), notes, CSV downloads for Excel (key numbers, graph data, every table, the whole results list) and raw JSON, compare up to 20 runs with trends and where it got worse (*History* of a test), *Compare versions* for firmware upgrades. Your own logo, company name and footer line on every report. Light or dark look (🌙 / ☀️), following your computer until you pick one; printouts stay light.
- **Why did it fail?** After a failed packet test the tester sends a few of the test's packets again slowly and captures them: it tells a speed problem from traffic the device drops, changes (VLAN, DSCP, NAT, MTU) or answers with an error, with a pcap for Wireshark.
- **Worse than last time** and **targets** per device, shown in reports, the results list, the dashboard and alerts. While a test runs, the last run of the same test is drawn faded behind the live graph.
- **Is the tester the limit?** Every packet test checks TRex itself (CPU, NIC drops, CRC errors) and says so instead of blaming the device.
- **Check setup** and **packet capture** in the browser: swapped cables, wrong VLAN, missing routes explained in plain words.
- **Queue and schedules**: line tests up to run one after another, or on a timetable, with one summary message at the end.
- **Alerts** by e-mail, Slack/Mattermost, Teams or JSON webhook.
- **API** with tokens: `POST /api/run` with `"wait": true` returns the verdict, for CI pipelines.
- **Dashboard** for a wall screen: live traffic, ports and trends from saved results (no Grafana needed).
- **Access control**: admin and read-only passwords, HTTPS (self-signed or your own certificate), read-only API tokens.
- **Backup / restore** and automatic cleanup of old results.
- **VLAN, QinQ, IPv6 and DSCP** on all packet tests; L2 (switch) or L3 (router/firewall) port modes; several port pairs at once.
- **Built-in manual** (📖 Manual, printable) and help next to every setting.

The full list with all the details is in [docs/FEATURES.md](docs/FEATURES.md).

| Report | Dashboard |
|---|---|
| ![A packet size sweep report](docs/screenshots/report.png) | ![The dashboard with trends](docs/screenshots/dashboard.png) |

<sub>Screenshots use the sample data from `tools/demo_data.py` (devices named DEMO …), not real measurements.</sub>

## How it works

TRex uses network ports in **pairs**: port 0 + 1, port 2 + 3, and so on. Both ports of a pair are cabled to the device under test;
TRex sends out of one and counts what comes back on the other. With several pairs you pick on the page which pairs take part,
and the results are shown per direction plus a total.

```
 TRex port 0 ──cable──▶ ┌────────────────────┐ ──cable──▶ TRex port 1
                        │ device under test  │
 TRex port 0 ◀──cable── └────────────────────┘ ◀──cable── TRex port 1
```

The installer sets up TRex (`/etc/trex_cfg.yaml`, hugepages, CPU cores), and runs three systemd services: `trex-web` (this page)
and `trex-stl` / `trex-astf` / `trex-route` / `trex-emu` (TRex in packet, connection, routing or emulated-clients mode; the page switches between them as needed).

## Install

You need:
- Linux with systemd: Ubuntu 22.04/24.04 (fully tested on 24.04), or another distribution such as Debian, RHEL/Rocky/Alma, Fedora, SUSE or Arch (the installer's checks were tried on Debian 12, Rocky 9, Fedora 41, openSUSE Leap 15.6 and Arch; a full install not yet). The installer finds the system tools wherever the distribution keeps them and tells you the right install command (`apt`, `dnf`, `zypper`, `pacman` ...) for anything missing.
- Python 3.8+ (`install.sh` also tries `python3.8` ... `python3.13` when `python3` is older), `sudo`, `ethtool`, `pciutils`, `iproute2`
- At least 6 GB RAM and 3 free CPU cores
- TRex unpacked in `/opt/trex/<version>`, or internet access (directly or with `--proxy`) so the installer downloads the newest release
- Two free network ports per pair for TRex. Never use the port you log in through.

```sh
git clone https://github.com/Foxmaster-stuff/Trex_GUI.git
cd Trex_GUI
sudo ./install.sh --list           # see the network ports
sudo ./install.sh                  # asks how many pairs, which ports, and a password
```

The installer:

1. Finds TRex: the version in use (`/opt/trex/current`), the newest `/opt/trex/v*`, `--trex-dir PATH` or `--download-trex v3.08`. Without any, it downloads the newest release from Cisco. `/opt/trex/current` then points at the TRex in use; the services start TRex from there, and the web page switches it (see *TRex versions* below).
2. Lists the Ethernet ports and **suggests** which ones to use. If TRex is already set up, it suggests the same ports again. Otherwise it suggests every free port of the fastest kind, with the two ports of each card as one pair. Press Enter to accept, or answer `n` to pick the ports and pairs yourself. Ports with an IP address, the default route or a bridge are refused, unless you add `--force`.
3. Writes `/etc/trex_cfg.yaml` for those ports (the old file is backed up next to it). It sets:
   - the line speed
   - `port_mtu: 9600`, so frames up to 9216 B work
   - CPU cores: 1 control and 1 latency core, plus the same number of traffic cores for every pair (up to 16, TRex requires an equal count), taken from the NUMA node that pair's ports are on
4. Offers to keep Linux off the CPUs TRex uses (kernel options `isolcpus` and `rcu_nocbs`; active after a reboot). This gives steadier results at high rates. It asks when run without `--yes`; `--isolate-cpus` does it without asking and `--no-isolate-cpus` removes it again. Once set, later runs keep it in step with TRex's CPUs. It works on Debian/Ubuntu (`/etc/default/grub.d/90-trex-cpus.cfg` + `update-grub`) and Fedora/RHEL/Rocky (`grubby`); with another boot setup the installer prints the options to add yourself.
5. Reserves hugepages (2–8 GB, depending on RAM).
6. Installs the web app in `/opt/trex-web`, which runs as the `trexweb` user, plus these services:
   - `trex-web`: the web page, started at boot
   - `trex-stl` / `trex-astf` / `trex-route`: TRex in each mode. The web page switches between them. The routing mode is TRex in software mode with BIRD and the Linux-based stack; its config `/etc/trex_cfg_route.yaml` is made from `/etc/trex_cfg.yaml` at every start. The emulated-clients mode is TRex in software mode with TRex's EMU server (`trex_emu/trex-emu`) started next to it, in the same service.
7. Starts TRex once to check that it works. If it fails, it explains why.

Non-interactive example:

```sh
sudo ./install.sh --yes                                                             # take the suggested ports
sudo ./install.sh --ports 0000:3b:00.0,0000:3b:00.1 --yes                            # one pair
sudo ./install.sh --ports 41:00.0,41:00.1,c1:00.0,c1:00.1 --yes                     # two pairs
```

Other options: `--cores N` (traffic cores per pair), `--hugepages N`, `--speed 100` (if the speed can't be detected), `--web-port 8080`, `--keep-trex-cfg`, `--proxy URL`, `--allow-trex-upload`, `--isolate-cpus` / `--no-isolate-cpus`. See `./install.sh --help`.

If firewalld or ufw is active, the installer prints the command that opens the web port (it does not change the firewall itself).

### TRex versions

*⬆ Update → ⚙ TRex engine* (or the Hardware panel; full access, signed in on the page) shows the TRex version in use, the versions on the tester, and Cisco's newer releases with their release notes. **Download and install** fetches a release from Cisco (about 300 MB), unpacks it into `/opt/trex/<version>` next to the one in use, checks that TRex starts in both modes and that the web page connects to it, and goes back to the previous version by itself if not. **Use this version** switches between installed versions the same way; **Remove** deletes one that is not in use.

- Downloads come only from Cisco's release address (`trex-tgn.cisco.com`). Behind a proxy: `sudo ./install.sh --keep-trex-cfg --proxy http://proxy:3128`.
- Without internet: `--allow-trex-upload` lets the page install a `vX.YY.tar.gz` uploaded to it. It is off by default because TRex runs as root: with it on, anyone with the full access password can run their own code as root. Cisco publishes no checksums, so an uploaded file cannot be verified.
- The page never changes ports or `/etc/trex_cfg.yaml`; that stays with `install.sh`.

### Moving to another server, or other ports

- **Which port is which:** on the web page, open *Hardware: which network port is which* under the test setup. It lists every TRex port with its PCI address, Linux name, card, MAC address, firmware and live link state, so you can plug a cable in and see which port lights up. **Identify** (on each port, full access) blinks that port's light on the server for 30 seconds (`ethtool --identify`, through a small root helper with its own sudo rule; it works on cards that keep their Linux interface while TRex runs, such as Mellanox / NVIDIA ConnectX). The ports are changed only through the installer, never from the web page: a wrong pick could cut the server off the network.
- **Other ports on the same server:** run `sudo ./install.sh` again. Saved port settings (L2/L3, IPs) and the password are kept.
- **New server:** clone the repo (or copy a package, see below) and install it. To keep the password and the port settings, also copy `/opt/trex-web/data/` from the old server before installing.
- **Update the web interface:** from the web page (1.31.0 and later): *⬆ Update* in the top bar, choose the package from `./make-package.sh`; it runs the new version's tests on the tester, installs, restarts, and puts the old version back if the new one does not start. Or over SSH: `git pull` (or unpack a new package) and run `sudo ./install.sh --keep-trex-cfg` (needed once to set up the web update, and for versions that change the system setup).

### Uninstall

```sh
sudo ./uninstall.sh            # keeps settings and password in /opt/trex-web/data
sudo ./uninstall.sh --purge    # removes everything except TRex and /etc/trex_cfg.yaml
```

## NIC notes

- **Mellanox / NVIDIA ConnectX (mlx5).** The ports stay on the kernel driver; TRex works alongside it. The installer adds `--no-ofed-check`, so the Mellanox OFED package is not needed.
  - ConnectX-5 needs firmware **16.35 or newer**. Older firmware fails with "Failed to register unique umem for all SQs". To update it:
    ```sh
    sudo apt install mstflint
    sudo mstflint -d <pci> q                              # shows the PSID and current version
    # download the matching .bin for your card and PSID from NVIDIA's firmware page, then:
    sudo mstflint -d <pci> -i fw.bin burn
    sudo mstfwreset -d <pci> -l 3 reset                   # or reboot. In a VM, run this on the host.
    ```
  - ConnectX-6 / ConnectX-7 use the same mlx5 path. Keep their firmware current too. At 100–400G, TRex needs many traffic cores per pair (`--cores`) to reach line rate with small packets, and the card should sit in a PCIe slot wide enough for its speed.
- **Realistic traffic with several pairs:** each pair uses the client/server ranges shifted by 1 in the first number (pair 2: 17.x clients, 49.x servers by default). The page lists the exact ranges, so you can add routes on the device.
- **Intel (ixgbe, i40e, ice) and others.** TRex takes these ports away from Linux while it runs. Turn on the IOMMU first: add `intel_iommu=on iommu=pt` (or `amd_iommu=on`) to the kernel command line.
- **Virtual machines.** Pass the NICs through as PCI devices. Then tune the host (see below).

### Tester in a virtual machine: tune the host

On a server with two CPU sockets, every network card belongs to one socket (NUMA node). If the tester VM's vCPUs or memory are on the other socket, every packet crosses between them, and TRex reaches only part of its speed. The installer runs inside the VM and cannot see or change this, so it prints a reminder; the fix is `tools/kvm-host-tune.py`, run **on the KVM host** (copy it there; it needs only Python 3 and `virsh`):

```sh
sudo python3 kvm-host-tune.py Trex                                # shows what it would change, changes nothing
sudo python3 kvm-host-tune.py Trex --apply --hugepages --restart   # do it (restarts the VM once)
sudo python3 kvm-host-tune.py Trex --undo --restart                # put everything back
```

It finds the node of the ports passed through to the VM and then:
- pins every vCPU to its own host CPU on that node, hyperthread pairs kept together (the VM sees cores with 2 threads), and QEMU's own threads to the other nodes;
- takes the VM's memory only from that node; with `--hugepages`, as 2 MB hugepages reserved there, again at every boot (`trex-hugepages.service`);
- keeps other VMs off that node (CPUs and, while they run, memory; skip with `--leave-others`) and the host's own services and logins too (`systemctl set-property … AllowedCPUs`, no reboot; skip with `--no-host-limit`).

The VM's settings are saved in `/var/lib/trex-host-tune` first. Afterwards run `sudo ./install.sh` in the VM again, so TRex's CPU list matches the new vCPU layout. Running the tool again is harmless: it says when the VM is already set up.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Page says "Engine problem" | `journalctl -u trex-stl -n 50` (or `trex-astf`, `trex-route`, `trex-emu`) |
| "Ports 0 and 1 have no link" | Check the cables and SFP modules. The green dots on the page show link. |
| L3: "Gateway did not answer" | Check the device's IP on that cable, and the TRex port IP / gateway in *Change port settings* |
| Forgot the password | `sudo -u trexweb TREX_WEB_DATA=/opt/trex-web/data python3 /opt/trex-web/server.py --set-password`, then `sudo systemctl restart trex-web` |

## Repository layout

```
install.sh / install.py   installer
uninstall.sh              remove
make-package.sh           run the tests, then build dist/trex-traffic-tester-<version>.tar.gz
                          (a tarball to copy to a tester without git or internet)
tests/                    automated tests of the tester itself (python3 tests/run.py)
web/server.py             web server: login, API, static files (Python standard library only)
web/engine.py             talks to TRex: mode switching, port setup, tests, statistics
web/static/               the page (HTML, CSS, JavaScript, no external downloads)
web/static/manual.html    the built-in user manual (/manual)
docs/                     feature reference and screenshots
CHANGELOG.md              release notes: what changed in each version
VERSION                   the current version
tools/demo_data.py        sample results for trying out reports and the dashboard
tools/kvm-host-tune.py    run on a KVM host: puts a tester VM on its network card's CPU socket
```

## Tests of the tester itself

`python3 tests/run.py` checks the tester without TRex, cables or a device, in about a minute (`--quick`: a few seconds, no browser):

- planning every test type, with good and bad settings, and the port settings
- the pass / fail / warning verdicts and titles for every test type, comparisons with earlier runs, targets, the tester-limit check
- saving results, backup and restore, API tokens and schedule times
- the real web server on a local port: login, the read-only password and read-only tokens, starting a test, results, backup download
- a headless browser (Chrome or Chromium, `CHROME=/path`) that clicks through every tab, mode and dialog, starts each kind of test and opens every report, the dashboard and the version page; any JavaScript error fails it

Tests run in a temporary folder: real results and settings are never touched, no traffic is sent. A finished test is made up instantly. On a tester (TRex in `/opt/trex/v3.08` or `$TREX_DIR`) real packets are also built and checked; elsewhere small stand-ins replace TRex and scapy.

`make-package.sh` runs the tests first and builds no package when one fails (`QUICK_TESTS=1` skips the browser, `SKIP_TESTS=1` skips all). The package contains `tests/`, so they can be run on a new server from the unpacked folder before installing.

## Sample data

`tools/demo_data.py` fills the results list with clearly labelled sample results (devices named `DEMO …`, note "Sample data, not a real measurement") so the reports, trends and comparisons can be seen without a device. On the tester: `sudo systemctl stop trex-web; sudo python3 demo_data.py add` (or `remove`), then `sudo systemctl start trex-web`.

## License

[MIT](LICENSE). Cisco TRex itself is a separate project ([trex-core](https://github.com/cisco-system-traffic-generator/trex-core), Apache 2.0 license): it is not included here; the installer uses an existing TRex or downloads the official release.
