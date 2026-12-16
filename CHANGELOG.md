# Release notes

What changed in each version of the TRex Traffic Tester, newest first.
The version running on a tester is in `/opt/trex-web/VERSION`; the newest is in [`VERSION`](VERSION).

Each version says what was **added**, **changed** or **fixed**. Features marked
*not yet run with real traffic* were tested against simulated devices and TRex's own libraries;
the checks still to do with cables are in [TODO.md](TODO.md).

---

## 1.45.0 (2026-12-16): find a port on the server

**Added**
- **Identify** on each port (under *Your test setup* and in the Hardware panel): blinks that port's light on the
  server for 30 seconds, so you can see which socket to cable. The button counts down while it blinks. It works on
  cards that keep their Linux interface while TRex runs (Mellanox / NVIDIA ConnectX); on cards TRex takes over
  completely the page says why it cannot. Full access only.

**Note:** this needs `sudo ./install.sh` once more (a small root helper, `identify.py`, with its own sudo rule that
allows only a port number); the web page's updater says so.

---

## 1.44.0 (2026-12-15): subscriber traffic inside GTP-U

**Added**
- **Realistic traffic inside GTP-U tunnels**: the application mixes (web, HTTPS, enterprise, internet, voice, DNS,
  your own) run as mobile subscribers, one GTP-U tunnel per UE address. Through a device on the path (TRex is both
  tunnel ends) or into a UPF (uplink tunnels to its N3 address, plain packets to the servers on N6, answers back in
  the tunnels). The long test can run connections inside GTP-U too.
- An inner TCP MSS setting (default 1400), so the tunnelled packets fit a 1500 B link.
- A new traffic-engine mode for it: TRex's tunnel mode works only in software mode with TSO off
  (`trex-astfgtp.service`, made by the installer; the tester switches to it by itself).

**Note:** inside GTP-U TRex cannot answer ARP: the device needs static ARP entries for the tester's tunnel-side ports.
The form and the report say which (address and MAC). Checked in the virtual lab through a Linux router and a small
user-space UPF: 24,001 of 24,001 connections in both setups. *Not yet run against a real UPF.*

**Fixed**
- Realistic traffic: TRex's "client pkt without flow" counter (late resends after a connection closed) was shown as
  "no free source port" and failed the test even when every connection worked. It is now listed as harmless.

---

## 1.43.0 (2026-12-15): GTP-U in the traffic blast and the long test

**Added**
- **Inside GTP-U tunnels** on the traffic blast and the long test: every packet travels in a GTP-U tunnel, spread
  evenly over as many tunnels as you choose (each with its own TEID and UE address). Through a device on the path
  (both ports speak GTP-U, delay measured), or into a UPF (uplink tunnels to its N3 address out on N6, downlink back
  into tunnels; delay not measured). A UPF or N3 transport path can now run for hours with tunnels, with alerts.
- Titles and reports name the tunnels ("inside GTP-U, 2,000 tunnels"), so such runs are only compared with each other.

**Note:** the packets are the GTP-U test's (1.34.0), checked again with the real TRex libraries on the tester.
*Not yet run with real traffic.*

---

## 1.42.0 (2026-12-15): IPv6 clients, per-subscriber VLANs and option 82

**Added**
- **Emulated clients** get their addresses four ways: **IPv4 (DHCP)**, **IPv6 (DHCPv6)**, **IPv6 (SLAAC)** from the
  router advertisements, or **dual stack** (DHCP and DHCPv6 side by side, each measured on its own). For IPv6 the
  result shows the router the clients learned, and the traffic check sends to every IPv6 address.
- **Per-subscriber VLANs:** the clients can sit in VLANs of their own, one each or spread over a range, optionally
  inside an outer S-VLAN (QinQ). The result shows how many VLANs had every client served and lists the VLANs where
  nobody got an address.
- **Option 82:** for IPv4, the clients can put option 82 in their DHCP requests, as an access node in front of them
  would: a circuit ID and a remote ID per client, made from a pattern with the client's number, VLAN and MAC
  address. Option 60 (vendor class) can be added too.

**Fixed**
- When TRex's EMU server stops answering, the emulated-clients mode is restarted before the next test (the server
  does not recover by itself). In the lab this happened in about 3 of 10 runs with SLAAC clients in VLANs, while the
  clients were being added; the error says so, and what was measured before is kept.
- The report-logo check in the tests no longer reads the logo before it has loaded.

**Note:** tried on a virtual lab with TRex 3.08's EMU server against a Linux router with a small DHCP / DHCPv6 /
router-advertisement server: 800 DHCP clients with option 82 over 4 VLANs, 400 DHCPv6 and 400 SLAAC clients over
4 VLANs, and dual stack, all leased and reached without loss. Prefix delegation is not offered: TRex's DHCPv6 client
cannot ask for it. *Not yet run with real traffic.*

---

## 1.41.0 (2026-12-15): emulated clients

**Added**
- **Emulated clients** on the Packet size sweep tab, using TRex's EMU server. Up to 65,536 simulated hosts sit
  behind one port, each with its own MAC address, and answer ARP, IPv6 neighbour discovery and ping like real ones.
  Three tests:
  - **DHCP:** every client asks for an IPv4 address. It reports how many got one, how fast, whether any address was
    given twice, and the gateway. Then, if ticked, traffic goes to every leased address through the device.
  - **Neighbour table (ARP / ND):** more and more hosts with fixed addresses behind a router (500, then twice as
    many each step), with traffic to all of them. Finds how many neighbours the device keeps, and counts its ARP
    requests or neighbour solicitations.
  - **Multicast joins (IGMPv2/v3, MLDv1/v2):** the clients join groups. Every joined group must arrive, groups
    nobody joined must not, and nothing may arrive after the clients leave.
- A fourth TRex mode, **emulated clients** (`trex-emu.service`: TRex in software mode with the EMU server next to
  it). The page switches to it by itself. Run `sudo ./install.sh` once more to add it; updating from the web page
  asks for that.

**Note:** tried on a virtual lab with TRex 3.08's EMU server: 500 DHCP leases in about a second, the 1,024-entry
limit of a Linux router's neighbour table found, IPv6 neighbour discovery for 300 hosts, and IGMP joins honoured by
a snooping bridge (joined groups arrived, the others did not). *Not yet run against real devices.*

## 1.40.0 (2026-12-15): overlay tunnels

**Added**
- **Overlay tunnels** on the Packet size sweep tab: VXLAN, Geneve, GRE and IP-in-IP. IPsec ESP and ESP in UDP 4500
  are also supported, for checking that a firewall or NAT lets them through. The device can be on the tunnels' path
  (with delay measured), or be the tunnel end itself (a VTEP or GRE router). The test has three parts:
  - **Check:** single 512, 1,400 and 1,500 B inner packets, both ways. It reports whether each arrived whole, in
    pieces or not at all, with the right tunnel number. If full-size packets don't fit, it says how big the MTU on
    the path must be.
  - **Throughput** per packet size.
  - **Tunnel scale:** 1,000 tunnels, then 4 times more each step, until packets are lost.
- Each tunnel has its own VNI, key or SPI and inner host address. The outer UDP source port is varied for load
  sharing, as real tunnel ends do.

**Fixed**
- On the Packet size sweep tab, the GTP-U "where is the device" cards showed in every test mode (an HTML wrapper went
  missing in 1.39.0). A new test checks that every page's blocks open and close in order.

**Note:** TRex's packet generator was checked offline (stl-sim) against the expected packets for every tunnel type
and setup. The test has been run against a simulated device only.

## 1.39.0 (2026-12-15): NAT64 / 464XLAT

**Added**
- **IPv6 to IPv4 translation (NAT64 / 464XLAT)** on the Packet size sweep tab, for a stateful NAT64 (the PLAT) or a
  stateless SIIT / CLAT. Port 0 is on the IPv6 side, port 1 on the IPv4 side. The test has four parts:
  - **Translation check:** UDP, TCP and ICMP echo, both ways. It checks the addresses (RFC 6052), the ports going back
    to the client, the checksums and the ICMP types (RFC 7915). Unasked IPv4 traffic to the pool must be blocked.
  - **Throughput** per frame size, using RFC 8219's sizes. For a stateful translator, TRex first learns the pool
    address and port each session got, so the IPv4 side can answer.
  - **Most sessions at once.**
  - **How long an idle UDP mapping lasts.** RFC 6146 asks for at least 2 minutes.

**Note:** TRex's packet generator was checked offline (stl-sim) to produce exactly these packets, with valid
checksums. The test has been run against a simulated translator only.

## 1.38.0 (2026-12-15): firewall benchmark (RFC 9411)

**Added**
- **Firewall benchmark (RFC 9411)** on the Realistic traffic tab. It measures the numbers a firewall data sheet gives,
  the way RFC 9411 (2023, which replaces RFC 3511) describes, in one run:
  - throughput with an application mix (enterprise, internet or web);
  - TCP/HTTP connections per second, by object size (default 1, 4 and 64 KB);
  - HTTP throughput with persistent connections, by object size (default 64 and 256 KB), and GETs per second;
  - delay through the device at half the highest connection rate;
  - concurrent TCP connections.
- Each part raises the rate until more than 0.001 % of the connections fail, narrows in, and then runs the best rate
  again for longer to confirm it. A search stops when the link is full or TRex itself is the limit, and says so.
  The report lists every step.

**Note:** TLS benchmarks and time to first byte are not included: TRex replays recorded TLS sessions instead of
running real handshakes, and times connections only in 10 ms steps. Checked against a simulated firewall only.

## 1.37.0 (2026-12-15): routing over IPv6, BFD and route flapping

**Added**
- **IPv6 routing tests.** Choose IPv6 next to the protocol: BGP over IPv6 or OSPFv3, IPv6 prefixes (from 2001:db8:1000::/64)
  and IPv6 traffic to every prefix. Both ports need an IPv6 address under *Change port settings*.
- **BFD in the convergence test.** The peers run BFD (default every 100 ms, down after 3 missed), so a silent primary
  is noticed in a fraction of a second instead of after the hold or dead time. To let BFD through to the routing
  software, everything the tester receives then also goes through software, so the traffic is limited to
  100,000 packets per second.
- **Route flapping test.** Stable routes with traffic, and a block of other routes withdrawn and announced again and
  again. It shows whether the churn costs the stable routes any traffic (per second, with the worst second) and
  whether the BGP session stays up.

**Note:** checked with a second BIRD acting as the router: BGP over IPv6 and OSPFv3 come up, withdrawing and flapping
work, and BFD noticed a silent peer in 0.3 to 0.7 seconds instead of 5 to 8. TRex's offline simulator confirmed the
IPv6 traffic. Still not run against a real router.

## 1.36.0 (2026-12-13): routing tests (BGP and OSPF)

**Added**
- **Routing** tab. The tester talks BGP or OSPF to the router under test through the BIRD daemon that comes with TRex.
  It announces many prefixes and sends traffic to every one of them, so the results show which routes the router
  really forwards, not only which it has learned.
  - **Route scale:** 1,000, 10,000, 50,000 … up to 2,000,000 prefixes, step by step. For each step: how long until
    traffic reaches every prefix, and how many routes per second the router installs. Also how many it forwards at
    most, including when a maximum-prefix limit takes the session down, and how fast it removes them all again.
  - **Convergence:** a primary and a backup peer announce the same prefixes. The primary withdraws its routes,
    closes its session or goes silent (a dead peer, noticed only by the hold or dead timer). Measured: how long
    until all traffic takes the backup, the average outage per prefix (counted as in RFC 7747), and whether the way
    back loses anything.
  - The page shows what to configure on the router: neighbours and AS numbers, or the OSPF area and timers.
- A third traffic engine mode, **Routing**, which the page switches to by itself (about 20 seconds). It is TRex in
  software mode with BIRD, so keep the traffic to a few million packets per second.

**Note:** this version adds a service and a sudo rule, so install it with `sudo ./install.sh`, not from the web page.
IPv4 only for now. *Not yet run against a real router*: the BIRD configurations were checked against a second BIRD
acting as the router, the TRex calls on the tester, and the whole test against a simulated router.

## 1.35.0 (2026-12-12): GTP-U MTU and fragmentation

**Added**
- **GTP-U MTU and fragmentation**: on the GTP-U card, choose *MTU and fragmentation*. User packets of growing size
  go through the tunnel, a few of each and slowly, and every port captures what arrives. The result is the largest
  user packet that crosses in one piece, exact to the byte, and what happens to bigger ones:
  - the tunnel packet is fragmented, or the user packet is fragmented before it goes into the tunnel
    (with the number of pieces);
  - it is dropped with ICMP "fragmentation needed" (with the MTU the device reports);
  - it is dropped without a word. That is a black hole for full-size packets, and the test fails.
  - Optional *Don't fragment*, as phones set it for TCP.
  - If the device fragments, the test also measures **what fragmenting costs**: the highest speed without loss for
    the largest whole size and the first fragmented one.
  - Works through a router or firewall, or into a UPF (downlink, where the UPF adds the 36 B). The capture is kept
    with the result. IPv4 only for now. *Not yet run with real traffic*: checked against simulated devices that
    fragment either way, answer with ICMP, or drop.

## 1.34.0 (2026-12-12): mobile user plane (GTP-U)

**Added**
- **Mobile user plane (GTP-U)** on the Packet size sweep tab: every test packet travels inside a GTP-U tunnel, as
  between the radio side and the core (N3 / S1-U), spread evenly over many tunnels, each with its own TEID and UE
  address. Two parts, either or both: the **highest speed without loss per packet size**, and **tunnel scale**: 1,000
  tunnels, then 4 times more each step up to millions, narrowing in on the most the device carries without loss.
  - **On the path of the tunnels** (router, firewall, transport): both ports send and receive GTP-U, and the delay is measured.
  - **Into a UPF:** uplink tunnels to its N3 address, plain packets on N6, downlink the other way. Loss and speed are
    measured; delay is not, because TRex times the outermost header, which the UPF changes. The UPF needs its sessions
    set up beforehand: the tester speaks no PFCP.
  - Optional: vary the outer UDP source port, to see whether a device spreads tunnels over its cores.
  - IPv4 tunnels for now. *Not yet run with real traffic*: checked with TRex's own packet libraries and a simulated device.

## 1.33.0 (2026-12-12): full speed on two-socket servers

**Added**
- **Keep Linux off TRex's CPUs**: the installer offers to add the kernel options `isolcpus` and `rcu_nocbs` for the CPUs
  TRex uses (active after a reboot), for steadier results at high rates. `--isolate-cpus` does it without asking,
  `--no-isolate-cpus` removes it. Later runs keep it in step with TRex's CPUs. Works with Debian/Ubuntu (`update-grub`) and
  Fedora/RHEL/Rocky (`grubby`); otherwise it shows what to add. `uninstall.sh` removes it.
- **`tools/kvm-host-tune.py`** for a tester in a virtual machine, run on the KVM host. It puts the VM on the CPU socket
  of its network ports: every vCPU pinned to its own CPU there (hyperthread pairs kept together), its memory only from
  that socket, optionally as hugepages reserved there at every boot (`--hugepages`). Other VMs and the host's own
  services are kept off those CPUs. Shows the plan first, saves the VM's settings, and `--undo` puts everything back.
- The installer says so when the tester is a virtual machine, and points to the host tool.

## 1.32.1 (2026-12-12): easier to find the updates

**Changed**
- **⬆ Update** in the bar at the top of the page opens the tester update (it was only on the What's new page, behind
  the version number). The update dialog links to the TRex engine dialog. Hidden for read-only users.

**Fixed**
- The top bar no longer runs off the right edge on narrower screens (Sign out was cut off): it stays on one line down
  to about 1366 px wide and wraps onto a second line below that.

## 1.32.0 (2026-12-12): TRex versions from the web page, any Linux

**Added**
- **TRex engine** (*What's new → ⚙ TRex engine…*, also linked from the Hardware panel): shows the TRex version in
  use, the versions on the tester, and Cisco's newer releases with their release notes. *Download and install*
  fetches a release from Cisco, checks that TRex starts in both modes and that the web page connects to it, and
  goes back to the previous version by itself if not. *Use this version* switches between installed versions;
  *Remove* deletes old ones. Full access only, password asked again; not while tests run or wait in the queue.
- For testers without internet, `install.sh --allow-trex-upload` lets the page install an uploaded TRex file
  (off by default: TRex runs as root), and `--proxy URL` sets a proxy for the downloads.
- The installer downloads the newest TRex from Cisco when none is found.
- Tried on the tester: installing TRex 3.07 from Cisco downloads, unpacks and starts, but its Python client does not
  work with Python 3.12 (Ubuntu 24.04), so the page switched back to 3.08 by itself. The dialog says that TRex
  older than 3.08 needs an older Python.

**Changed**
- Works on other Linux distributions with systemd, not only Ubuntu: the installer finds the system tools wherever
  the distribution keeps them, names the right install command (`apt`, `dnf`, `zypper`, `pacman` ...) for anything
  missing, picks a new enough Python, and warns when a firewall may block the web page. A full install has only been
  run on Ubuntu 24.04; the installer's checks (distribution, tool paths, install commands, Python choice) were tried
  on Debian 12, Rocky Linux 9, Fedora 41, openSUSE Leap 15.6 and Arch.
- The services now start TRex from `/opt/trex/current`, a link to the version in use. Run
  `sudo ./install.sh --keep-trex-cfg` once to install this version: it sets that up (the web page cannot).

## 1.31.0 (2026-12-12): update from the web page

**Added**
- **Update the tester from the web page.** *What's new → ⬆ Update the tester…*: choose the package file made by
  `make-package.sh`, see its version and what changes, confirm with the full access password. The new version's own
  tests run on the tester first; only if they pass is it installed and the page restarted, and if the new version
  does not start within a minute the old one is put back by itself. *Go back to …* returns to the previous version.
  Settings, results and the password are kept. Not while tests run or wait in the queue; not for read-only users or
  API tokens.
- A small fixed update helper, set up by `install.sh` outside the web page's folder, does the installing as root; it
  only copies the web page's own files and never runs code from the package as root. Versions that change the system
  setup are refused by the page and must be installed with `sudo ./install.sh`.

**Changed**
- Install this version once with `sudo ./install.sh --keep-trex-cfg`: it sets up the update helper. After that,
  updates work from the web page.

## 1.30.0 (2026-12-12): real application traffic

**Added**
- **More realistic traffic.** New mixes on the *Realistic traffic* tab: **Encrypted web** (HTTPS), **Internet mix** (web, video,
  voice, DNS, e-mail and business apps), **Voice and video calls** (SIP and RTP) and **DNS lookups**, plus a **custom mix**
  where you give each of 11 applications its share of the connections. The long test offers HTTPS and the internet mix too.
- **Speed in Gbit/s.** Set realistic traffic in Gbit/s as well as in new connections per second; the page shows what one
  means in the other for the chosen mix.
- **Results per application.** Every application is counted on its own: connections tried, worked and failed, resent
  packets, data lost and speed. The test fails when any one application falls below the required share (99.9 % by
  default, adjustable), even if the total looks fine, and the headline names it. Each application's success rate is a
  key number, so trends, targets and "worse than last time" work per application.

**Fixed**
- UDP connections (DNS, voice, video) only count as completed when they actually reached the server side.

*Not yet run with real traffic: the mixes were built and checked with TRex's own libraries on the tester.*

## 1.29.0 (2026-12-12): dark mode

**Added**
- **Dark mode.** A 🌙 / ☀️ button at the top of the tester page, reports, the manual, what's new and version
  comparisons switches between a light and a dark look. Until you press it, the page follows your computer's setting;
  then your choice is remembered in this browser and every open tab follows. The live graphs and report charts change
  with it. Printouts and PDFs always stay light. The dashboard stays dark as before.

## 1.28.0 (2026-12-12): your logo on reports

**Added**
- **Logo and footer on reports.** *🖼 Logo and footer* at the top of a report sets your logo (PNG, JPEG, GIF or WebP, at
  most 300 KB), a company or team name above the title and a footer line such as "Internal – do not distribute". They
  show on every report and comparison, on screen and in the PDF, are part of backups, and only full access can change them.
- Scripts: `GET/POST /api/branding`, `POST /api/branding/logo` (the raw picture) and `/api/branding/logo/delete`.

## 1.27.0 (2026-12-11): test templates

**Added**
- **Test templates.** *📋 Save as template…* next to every Start button keeps the test's settings under a name, with an
  optional note and, if ticked, the device it is always for. *📋 Templates* at the top lists them: **fill in the form**
  again (every choice, including packet sizes, QoS classes, Y.1564 services and port pairs) to check or change it,
  **run** it now, add it to the **queue**, **schedule** it, rename or delete it. Templates are checked when saved and are
  part of backups.
- Scripts: `POST /api/run` with `{"template": "<name or id>"}`, and `/api/templates` to list, save, run, queue, rename and delete.

**Changed**
- The header menu stays on one line on narrower screens (1280–1500 px).

---

## 1.26.0 (2026-12-11): compare many runs

**Added**
- **Compare up to 20 runs** at once (was 2). Tick them under *Saved results*; the box at the top ticks the newest 20 shown.
  One report, oldest first: every key number per run, red or green where it is worse or better than run 1 (same rules
  as "worse than last time"), the best and worst run, *Where it got worse* (the first run worse than run 1 and the version
  change before it, so slow drift shows), a trend chart per key number, and for sweeps and RFC 2544 the highest speed per
  packet size per run.
- **History** link next to a result: the latest 20 runs of the same test of the same device side by side. Reports link to
  it as *all runs of this test*.
- `GET /api/compare?ids=…` and `GET /api/compare?like=<id>`.

**Changed**
- Comparing two results uses the same rules as "worse than last time" for its change column.

---

## 1.25.0 (2026-12-11): are the VLANs kept apart?

**Added**
- **VLAN separation test** (Packet size sweep tab → *VLAN separation*, API kind `vlan`). List the VLANs that should get
  through a switch and those that must not; each TRex port sends 20 broadcasts and 20 frames to the other port in every
  VLAN, slowly, and both ports capture what arrives. Allowed VLANs must arrive in the same VLAN, blocked VLANs nowhere,
  and a frame that comes out in another VLAN is a **leak**. Optional checks: untagged frames (native VLAN) and
  **VLAN hopping** with double-tagged frames. About 15 seconds; a row per VLAN and direction, the capture as a pcap,
  key numbers you can set targets on, and a manual chapter. *Not yet run with real traffic.*

**Changed**
- Capture finding descriptions name VLAN test frames.

---

## 1.24.0 (2026-12-11): what's new

**Added**
- **What's new** page (`/whatsnew`) with these release notes. The running version is shown next to the tester's
  name at the top of the page and links to it; a red dot means this browser has not seen the notes of the
  running version yet. The page marks the running version and the versions added since you last looked.
- Release notes (`CHANGELOG.md`) in the repository and the package, installed with the web app.
- `/api/changelog`; `/api/me` also returns the running version.

## 1.23.0 (2026-12-11): why did the test fail?

**Added**
- **Packet capture after a failed test.** When a traffic blast, priority (QoS), Y.1564, packet size sweep,
  RFC 2544, burst or long packet test fails, the tester sends about 100 of the test's own packets per
  direction again, slowly (100 per second), and captures everything on the test's ports. It then says in
  plain words what it saw:
  - every packet got through unchanged, so the loss is a speed problem;
  - none got through even slowly, so the device drops this traffic;
  - packets arrived at the wrong port, came back, or arrived twice;
  - packets were changed on the way: VLAN, DSCP re-marking, NAT, size, fragments (MTU);
  - what else the device sent: ICMP errors (no route, blocked by a firewall rule or ACL, packet too big,
    routing loop), ARP or IPv6 neighbour requests for addresses no TRex port has, redirects.
- Shown under the result and in the report, with the capture to download for Wireshark
  (`GET /api/results/<id>/capture.pcap`). Takes about 5 seconds; `"capture": false` in the API turns it off.

**Fixed**
- A wide results table (long loss numbers) no longer makes the whole page scroll sideways.

*Not yet run with real traffic.*

## 1.22.0 (2026-12-11): downloads for Excel

**Added**
- A **Download** menu in every report: the report as PDF, key numbers (CSV), graph data (CSV, one row per
  second), the minute log of long tests (CSV) and the raw data (JSON).
- A small **CSV** button on every table in a report.
- **List as CSV** on *Saved results*: every result in one sheet, each key number in its own column.
- API: `GET /api/results.csv` and `/api/results/<id>/numbers.csv`, `graph.csv`, `minutes.csv`.

**Changed**
- *Save as PDF* names the file after the device, test and date.
- Device names starting with `=`, `+`, `-` or `@` are saved as text, so Excel never runs them as formulas.

**Fixed**
- The installer now copies every program file of the web app (it used a fixed list, so a new file could be
  left out without a warning).

## 1.21.0 (2026-12-11): last run in the live graph

**Added**
- While a test runs, the **last run of the same test** on the same device is drawn as a wide faded line behind
  the live lines, so a drop shows during the test. For traffic blast, QoS, failover, Y.1564, replay and
  realistic-traffic tests. Click its legend entry to hide or show it.

## 1.20.0 (2026-12-11): switch MAC address table

**Added**
- **Switch MAC address table test (RFC 2889)** on the *Packet size sweep* tab: how many addresses the switch
  learns (table size) or how many new addresses per second it learns (learning rate), with one port pair.
  Checks first that the switch floods unknown addresses, waits for it to forget between steps, and cleans up
  at the end. Tip: set the switch's aging time to 10 s to make the test much faster.
- The project is on GitHub: README with screenshots, the detailed feature list in
  [docs/FEATURES.md](docs/FEATURES.md), MIT license.

*Not yet run with real traffic.*

## 1.19.1 (2026-12-11)

**Changed**
- Manual: Y.1564 presets and steps, queue troubleshooting, new glossary terms.

## 1.19.0 (2026-12-10): ITU-T Y.1564

**Added**
- **Y.1564 service activation test** on the *Traffic blast* tab: up to 8 services, each with DSCP, packet
  size, CIR and EIR, and limits for loss, delay and delay variation.
  - Configuration test: each service alone at 25/50/75/100 % of CIR, CIR + EIR, and a policing step.
  - Performance test: all services together for 15 min, 2 h or 24 h, with availability.
  - Pass/fail per step and service, report section and manual chapter.

## 1.18.0 (2026-12-10): test queue

**Added**
- **＋ Add to queue** next to every Start button, also while a test runs. Tests run one after another; the
  queue can be reordered, paused and cleared, and survives a restart. One alert for the whole batch.

**Fixed**
- Schedules refused QoS, failover, replay and RFC 2544 tests.
- A test started from the API without a packet size had "None B" in its title.

## 1.17.0 (2026-12-10): user manual

**Added**
- A built-in, printable **manual** at `/manual`: getting started, every test type, results, schedules,
  alerts, API, access, backup, troubleshooting and a glossary.

**Fixed**
- The strict RFC 2544 fields were unlocked again by the page's refresh.

## 1.16.0 (2026-12-10)

**Added**
- RFC 2544: every throughput found is checked for a full 60 s and stepped down until a minute passes without
  loss. *Strict RFC 2544 times* uses the RFC's step lengths throughout.

## 1.15.0 (2026-12-10): replay a capture

**Added**
- **Replay a capture file** (pcap/pcapng from Wireshark or tcpdump) through the device at the recorded timing,
  faster, at a fixed rate or a share of the line, with loss counted per direction. "Both ways" sends the
  replies from the other port.

## 1.14.0 (2026-12-10)

**Added**
- Automated tests of the tester itself (`tests/run.py`), including a headless browser walking every tab.
  The package is not built when a test fails.

**Fixed**
- Failover results were compared as exact packet counts, so every rerun was flagged as worse.

## 1.13.0 (2026-12-10): RFC 2544

**Added**
- **RFC 2544 in one run**: throughput, delay, frame loss and back-to-back per packet size, in one report.
- Every packet test checks whether TRex itself kept up (sending rate, CPU, receive drops, CRC errors) and says
  so in the verdict.

## 1.12.0 (2026-12-10)

**Added**
- **Check setup**: links, ARP, ping and test packets per direction, with a plain-language diagnosis.
- **Capture packets** on chosen ports for 1 to 60 seconds, download as pcap.
- **Failover test**: how many milliseconds traffic stops while a link or unit fails over.

## 1.11.0 (2026-12-10)

**Added**
- **Priority (QoS) test**: 2 to 4 DSCP classes next to normal traffic, loss and delay per class.
- VLAN, QinQ and IPv6 addresses on the ports; IPv4/IPv6 and DSCP options for packet tests.

## 1.10.0 (2026-12-10)

**Added**
- **Read-only password** for colleagues, **HTTPS** (self-signed or your own certificate) and read-only API
  tokens.

## 1.9.0 (2026-12-10)

**Added**
- **Backup and restore** of results and settings, and automatic cleanup of old results.

## 1.8.0 (2026-12-10)

**Added**
- **Targets** per device ("throughput at least 10 Gbit/s"), checked on every result.
- **Compare versions**: every test two firmware versions both ran, side by side.

**Changed**
- Teams alerts are sent as Adaptive Cards (they work with Teams Workflows webhooks).
- Dashboard trends: one line per device and test.

## 1.7.0 (2026-12-10)

**Added**
- **Schedules** (once, daily, on weekdays, every few hours) and the **automation API** with tokens
  (`POST /api/run`).

**Changed**
- The highest delay and the 99.9 % delay no longer decide "worse than last time" (they jump between identical
  runs).

## 1.6.0 (2026-12-10)

**Added**
- **Burst / buffer test**: the longest burst at line rate without loss, and an estimate of the buffer size.

## 1.5.0 (2026-12-10)

**Added**
- **Worse than last time**: every result is compared with the previous run of the same test on the same
  device, with an optional alert. New *Version* field.
- Delay for 99 % and 99.9 % of packets.

## 1.4.1 (2026-12-10)

**Added**
- Packets per second next to Gbit/s, with a Gbit/s | Packets/s switch on every chart.

## 1.4.0 (2026-12-10)

**Added**
- **Long tests** (overnight, up to 7 days) checked minute by minute, with **alerts** by e-mail, Slack, Teams
  or webhook.

## 1.3.0 (2026-12-10)

**Added**
- **Connection limit tests**: the most new connections per second, and the most open connections at once.

## 1.2.0 (2026-12-10)

**Added**
- **Dashboard** with the running test and trends over time, and a wall-screen mode.

## 1.1.0 (2026-12-10)

**Added**
- **Test suites** (quick health check, switch line-rate, firewall/router acceptance).
- **Saved results** and printable **reports**, with notes and a side-by-side comparison of two runs.

**Fixed**
- The packet size sweep's Stop button did nothing.

## 1.0.0 (2026-12-10): first version

**Added**
- Web page for TRex: traffic blast, packet size sweep and realistic (TCP) traffic, on any number of port pairs.
- Installer that suggests the TRex ports and pairs the two ports of each card.
- Hardware panel: which network port is which.
