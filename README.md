# TRex Traffic Tester

A simple web page for running network tests with [Cisco TRex](https://trex-tgn.cisco.com). The full user manual is built in: **📖 Manual** at the top of the page, or `/manual` (printable; source `web/static/manual.html`, checked by `tests/test_manual.py`).

- **Traffic blast**: send packets of any size (64 B to 9216 B jumbo) or a packet mix (IMIX) at a chosen speed. Shows throughput, packet loss and delay.
- **Packet size sweep**: finds the highest speed without packet loss for each packet size (RFC 2544 throughput).
- **Realistic traffic**: real TCP connections (web browsing or an enterprise mix) between simulated clients and servers.
- **Connection limits** (on the Realistic traffic tab): *most new connections per second* doubles the rate until connections fail, then narrows in on the limit (within 5 % by default). *Most open connections at once* opens connections at a steady rate, keeps every one open, and reports how many the device held. If TRex itself runs out of CPU or memory first, the result says so instead of blaming the device.
- **Gbit/s or packets/s**: every throughput chart (tester, dashboard) has a Gbit/s | Packets/s switch; the choice is remembered. Reports show both, and "Packets per second received" is saved as a key number for trends and compare.
- **Worse than last time**: give the device a name (and optionally a version, e.g. firmware). Each result is compared with the previous run of the same test (same settings and port pairs) on the same device. Results that got worse are marked in the result, the saved results list and the dashboard; the report has a "Compared with the previous test" table, and an alert can be sent. Worse means: throughput or rates down 10 % or more; average delay up 20 % and at least 2 µs (99 % delay: 30 % and 3 µs; the 99.9 % and highest delay are shown but never decide); any new packet loss; or more problem minutes or link drops.
- **Delay percentiles**: traffic blast results show the delay that 99 % and 99.9 % of packets stayed within (from TRex's delay histogram, accurate to about one histogram bucket), and the report shows how the delay was spread.
- **Burst / buffer test** (Packet size sweep tab → "Longest burst without loss", RFC 2544 back-to-back): sends bursts at full line rate, doubles the burst until packets are lost, then narrows in (each length repeated, default 3×). A final long burst shows how fast the overloaded device forwards, which gives an estimated buffer size. A device that forwards at full line rate (a switch, one port to one port) needs no buffer and passes every burst; the result says so instead of inventing a buffer size.
- **Priority under load (QoS)** (Traffic blast tab → "Does priority traffic survive congestion?"): 2 to 4 traffic classes, each with a DSCP value, packet size and share of the line (default: Voice EF 46 at 2 %, Video AF41 34 at 18 %, normal IMIX at 80 %). Each class carries up to 10,000 timestamped packets/s per sending port, so loss and delay are measured per class. Passes when the priority classes lose at most the allowed % (default 0) and, optionally, 99 % of their packets arrive within a delay limit, while normal traffic was dropped. If nothing was lost at all, the result says the device was not congested, so priority was not really tested. Use it where the device is slower than the line (firewall, router, shaper, a slower egress port).
- **VLAN, QinQ, IPv6, DSCP** (packet tests: blast, sweep, burst, long test with packets): set a VLAN, and optionally an outer VLAN for QinQ (0x88a8), per port under *Change port settings*; TRex's own ARP and neighbour packets are tagged too. Each port also has an IPv6 address (default `2001:db8:<10·(port+1)>::2`); choose IPv4/IPv6 and a DSCP value under *More options*. IPv6 packets must be at least 66 B (78 B is the usual minimum), and in packet mixes the 64 B packets become 78 B. In L3 mode, IPv6 is sent to the MAC address of the IPv4 gateway, so the device interface needs both. Realistic-traffic (connection) tests stay untagged IPv4. IPv6, DSCP and VLAN appear in the test title, so results are only compared with the same kind of test.
- **Failover / convergence** (Traffic blast tab → "How long does traffic stop during a failover?"): steady traffic at a fixed packet rate (default 512 B at 100,000 packets/s per direction). After a quiet time (default 10 s, any loss there is reported as overload), the page says *Now trigger the failover*: pull a cable, shut a port, reboot the active unit of a pair. Every lost packet is 1/rate seconds without traffic, so the result is the gap in ms per direction (to the packet), the separate gaps with their time (to about a second), duplicates/flooding, and "never came back" if traffic was still gone at the end. Optional limit in ms for pass/fail.
- **Check setup** (🔍 next to *Change port settings*, about 10 s, nothing saved): links and speeds, gateway ARP and ping, ping through the device (L3), then 50 marked test packets per direction (IPv4, and IPv6 when both ports have an address) captured on every port. Reports in plain words: got through, partly lost, arrived at the wrong port (swapped cables) or back at the sender, nothing arrived (with the likely cause: VLAN not allowed, routing, firewall rule, IPv6 forwarding), wrong VLAN tag on arrival, and what else the device sends (STP, LLDP, CDP). The capture can be downloaded as pcap.
- **Capture packets** (same dialog): listen on chosen ports for 1–60 s, optionally sending a few test packets to the partner port; shows the first 300 packets and downloads all (up to 5,000) as pcap for Wireshark. The last 20 captures are kept in `data/captures`. Not while a test runs (it uses TRex service mode).
- **RFC 2544 report** (Packet size sweep tab → "Full RFC 2544 report"): the four standard tests in one run and one printable report, per packet size (default 64–1518 B, 7 sizes): 1. throughput (binary search, no loss), 2. delay at loads relative to each size's throughput (default 10/50/90/100 %, with 99 % values), 3. frame loss from 100 % down in 10 % steps until two loss-free steps (table + curve), 4. back-to-back bursts. Step lengths (RFC 2544 section 24 asks for 60 s steps): by default the throughput search uses 10 s steps and each throughput it finds is then sent for 60 s (`confirm`, 0 = off); if anything is lost, the speed steps down by 1, 2, 4, 8 × the accuracy until a full minute passes cleanly, so every reported throughput held for 60 s (a size where nothing held is a warning). **Strict RFC 2544 times** (`strict: true`) use 60 s for every throughput and frame-loss step, 120 s per delay step, 50 repeats of every burst length and bursts up to at least 2 s: about 7 hours for 7 sizes with all four parts (untick back-to-back to save 4–5 hours). The report states which step lengths were used. API kind `rfc2544`.
- **Replay a capture file** (Traffic blast tab → "Replay a capture file"): upload a pcap or pcapng from Wireshark or tcpdump (up to 1 GB per file, 4 GB together; Ethernet, Linux cooked and raw-IP captures; PPPoE is unwrapped). The page shows what is in it: packets, recorded time, average rate, IPv4/IPv6, TCP/UDP, sizes, busiest conversations. TRex replays its IP packets at the recorded timing (optionally faster), at a fixed packet rate, or at a share of the line, once or repeated, with an optional time limit, and counts the loss per direction. "Both ways" puts each conversation's first sender on port 0 and the replies on port 1, keeping their order in time; the other directions send everything from one port. Each port's own MAC address and VLAN setting are used; on routed (L3) ports the IP addresses become the tester's port addresses with corrected checksums (automatic, or chosen). Pauses over 1 s are shortened by default. Packets cut short when captured are filled up to their real length; ARP, STP, LLDP and other non-IP packets are left out. Delay is not measured. Captures from the setup check can be replayed too. Files are kept in `data/pcaps`; the API has `GET /api/pcaps`, `POST /api/pcaps/upload?name=…` (raw file, `Content-Type: application/octet-stream`) and `POST /api/pcaps/<id>/delete`.
- **Is the tester the bottleneck?** Every packet test (blast, QoS, failover, sweep steps, bursts, RFC 2544) checks TRex itself: sent vs. requested packets, how busy its sending and receive cores were, the network card's own receive drops (`rx_out_of_buffer`, `rx_missed_errors`, …) and CRC/symbol errors (cable or optic). If TRex could not keep up, the verdict becomes a warning starting with "Tester limit: …", and the result and report explain which numbers describe the tester instead of the device.
- **Targets per device**: in any report, press *Set target* next to a key number (e.g. "Throughput received at least 10 Gbit/s"), for that test only or for every test of the device with that number. Every result of the device is then checked: reports show met / missed (and by how much), the results list and dashboard show *meets targets* / *misses N targets*, trend charts draw the target as a dotted line, alerts and schedules treat a missed target like "worse than last time", and `POST /api/run` returns `targets` and `meets_targets` (`ok` is false when a target is missed). Stored in `data/targets.json`.
- **Compare versions** (Saved results → *Compare versions…*, or `/versions`): pick a device and two versions; one printable page lines up every test both versions ran (latest run of each), marks better / worse per key number with the same rules as "worse than last time", shows targets, and lists tests that only ran on one version.
- **Backup and cleanup** (💾 Backup at the top): download everything as one `.tar.gz` (results, targets, schedules, alert settings, API tokens, port settings; never the login password). Restore on this or another tester: results already there are kept and new ones added; you tick which settings to replace (port settings are unticked when the backup comes from another tester); the tester restarts afterwards. Scripts can fetch a backup with `GET /api/backup` and an API token (`?results=0` for settings only). Cleanup: keep results forever or for N months, and at most N results (default 5,000, was a fixed 1,000); checked once an hour.
- **Access** (🔒 Access at the top):
  - *Read-only password* for colleagues: they can watch tests and open results, reports, the dashboard and version comparisons, but cannot start/stop tests or change anything (enforced by the server). Turning it off or changing it signs those users out.
  - *HTTPS*: on with a self-signed certificate made on the tester (10 years, for its name and addresses) or your own PEM certificate + key; optionally *https only* (http page visits redirect, http API calls are refused). If https cannot start, the page stays on plain http, so you cannot lock yourself out. Scripts: `curl -k` for the self-signed certificate.
  - *API tokens* can be *read-only* (status, results, reports; no starting tests, no backups).
- **Y.1564 service test** (Traffic blast tab, kind `y1564`): up to 8 services (DSCP, size, CIR/EIR in Mbit/s, limits for loss %, delay µs, delay variation µs). Service configuration test: each service alone at 25/50/75/100 % of CIR (60 s steps), CIR+EIR, policing at CIR+125 % EIR (or 125 % CIR); then the performance test: all at CIR for 15 min / 2 h / 24 h with availability (Y.1563: 10 s of >50 % loss starts unavailable time). Config-step loss from port counters (one service on the wire), performance-test loss/delay from each service's timestamped sample stream; FDV = 99.9 % delay − min (Y.1541). Rates count layer 2 (default) or layer 1.
- **Queue** (＋ Add to queue next to every Start button, also while a test runs): tests run one after another; the Queue card shows done / running / waiting with estimated start times, reorder, remove, pause. A due schedule goes first. Queued tests send no alert of their own; one message lists the whole batch when the queue runs empty (always / only on failure or worse / never). Stored in `data/queue.json`, kept over restarts. API: `POST /api/queue`, `GET /api/queue`, `POST /api/queue/settings|clear|dismiss`, `POST /api/queue/<id>/delete|move`, `POST /api/stop {"pause_queue": true}`.
- **Schedules** (🕑 Schedule… next to every Start button; manage under 🕑 Automation): run a test once, every day, on chosen weekdays or every few hours, using the settings on the page. Times are the tester's local clock. A due test waits up to an hour if another test is running, then it is skipped (recorded). Per schedule: alert on failure or worse-than-last-time (default), after every run, or never. Missed runs while the service was down are not caught up.
- **Automation API**: create tokens under 🕑 Automation (shown once, stored hashed, can be revoked). Send `Authorization: Bearer <token>`. `POST /api/run` with `{"kind":…,"params":…,"device":…,"wait":true}` or `{"from_result":"<id>","wait":true}` returns `ok`, `status`, `headline`, `metrics`, `worse_than_last_time` and `report_url` when the test ends. Tokens can use every API call except changing the password and managing tokens. Examples are in the Automation dialog.
- **Long test** (hours to 7 days): steady packets or real connections. Every minute is checked for packet loss (allowing for packets still in flight), delay above a limit, link drops and failing connections. Problems and recoveries are listed with the time, and the report shows one bar per minute with problem minutes in red.
- **Alerts** (Long test tab → Alert settings): e-mail over SMTP and/or a Slack, Teams or plain JSON webhook. Sent when a long-test problem starts, when it is back to normal (at most one message every 5 minutes), and when a test ends. Settings are stored in `<data>/alerts.json`, readable only by the web service.
- **Test suites**: several tests in a row with one pass/fail verdict. *Quick health check* (about 2 min), *Switch line-rate test*, and *Firewall / router acceptance*, which can check against the throughput and connections per second from the device's datasheet.
- **Dashboard** (`/dashboard`, link in the page header): a dark live view for a wall screen showing what is running, live speeds, loss, delay and every port, plus trends from saved results: any key number over time, per device, with failed runs marked. *Wall screen mode* hides the trends and makes everything bigger. To open a screen straight in that mode, use `http://<server>/dashboard?tv=1`. Nothing extra to install; Grafana is not needed.
- **Saved results**: every test is saved with the device name you enter on the page. Open a printable report (print it or save it as PDF), add notes, download the raw data, or compare two runs side by side (for example before and after a firmware update). Results are kept in `/opt/trex-web/data/results/` (the newest 1000).

TRex uses network ports in **pairs**: port 0 + 1, port 2 + 3, and so on. Each pair is one link: both ports are cabled to a device under test. With several pairs you pick on the page which pairs take part in a test; they send at the same time and the results are shown per direction plus a total. The page has a shared password.

## Install on a server

You need:
- Linux with systemd, Ubuntu 22.04/24.04 or similar
- Python 3.8+, `ethtool`, `pciutils`
- At least 6 GB RAM and 3 free CPU cores
- TRex unpacked in `/opt/trex/<version>`, or internet access so the installer can download it
- Two free network ports per pair for TRex. Never use the port you log in through.

```sh
tar xzf trex-traffic-tester-1.0.0.tar.gz
cd trex-traffic-tester-1.0.0
sudo ./install.sh --list           # see the network ports
sudo ./install.sh                  # asks how many pairs, which ports, and a password
```

The installer:

1. Finds TRex: the newest `/opt/trex/v*`, `--trex-dir PATH`, or `--download-trex v3.08`.
2. Lists the Ethernet ports and **suggests** which ones to use. If TRex is already set up, it suggests the same ports again. Otherwise it suggests every free port of the fastest kind, with the two ports of each card as one pair. Press Enter to accept, or answer `n` to pick the ports and pairs yourself. Ports with an IP address, the default route or a bridge are refused, unless you add `--force`.
3. Writes `/etc/trex_cfg.yaml` for those ports (the old file is backed up next to it). It sets:
   - the line speed
   - `port_mtu: 9600`, so frames up to 9216 B work
   - CPU cores: 1 control and 1 latency core, plus the same number of traffic cores for every pair (up to 16, TRex requires an equal count), taken from the NUMA node that pair's ports are on
4. Reserves hugepages (2–8 GB, depending on RAM).
5. Installs the web app in `/opt/trex-web`, which runs as the `trexweb` user, plus these services:
   - `trex-web`: the web page, started at boot
   - `trex-stl` / `trex-astf`: TRex in each mode. The web page switches between them.
6. Starts TRex once to check that it works. If it fails, it explains why.

Non-interactive example:

```sh
sudo ./install.sh --yes                                                             # take the suggested ports
sudo ./install.sh --ports 0000:3b:00.0,0000:3b:00.1 --yes                            # one pair
sudo ./install.sh --ports 41:00.0,41:00.1,c1:00.0,c1:00.1 --yes                     # two pairs
```

Other options: `--cores N` (traffic cores per pair), `--hugepages N`, `--speed 100` (if the speed can't be detected), `--web-port 8080`, `--keep-trex-cfg`. See `./install.sh --help`.

### Moving to another server, or other ports

- **Which port is which:** on the web page, open *Hardware: which network port is which* under the test setup. It lists every TRex port with its PCI address, Linux name, card, MAC address, firmware and live link state, so you can plug a cable in and see which port lights up. The ports are changed only through the installer, never from the web page: a wrong pick could cut the server off the network.
- **Other ports on the same server:** run `sudo ./install.sh` again. Saved port settings (L2/L3, IPs) and the password are kept.
- **New server:** copy the package there and install it. To keep the password and the port settings, also copy `/opt/trex-web/data/` from the old server before installing.
- **Update the web interface:** unpack the new package and run `sudo ./install.sh --keep-trex-cfg`.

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
- **Virtual machines.** Pass the NICs through as PCI devices. Pinning the VM's CPUs and using 1 GB hugepages on the host helps reach full speed.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Page says "Engine problem" | `journalctl -u trex-stl -n 50` (or `trex-astf`) |
| "Ports 0 and 1 have no link" | Check the cables and SFP modules. The green dots on the page show link. |
| L3: "Gateway did not answer" | Check the device's IP on that cable, and the TRex port IP / gateway in *Change port settings* |
| Forgot the password | `sudo -u trexweb TREX_WEB_DATA=/opt/trex-web/data python3 /opt/trex-web/server.py --set-password`, then `sudo systemctl restart trex-web` |

## Files

```
install.sh / install.py   installer
uninstall.sh              remove
make-package.sh           run the tests, then build dist/trex-traffic-tester-<version>.tar.gz
tests/                    automated tests of the tester itself (python3 tests/run.py)
web/server.py             web server: login, API, static files (Python standard library only)
web/engine.py             talks to TRex: mode switching, port setup, tests, statistics
web/static/               the page (HTML, CSS, JavaScript, no external downloads)
```

## Tests of the tester itself

`python3 tests/run.py` checks the tester without TRex, cables or a device, in about 45 seconds (`--quick`: a few seconds, no browser):

- planning every test type, with good and bad settings, and the port settings
- the pass / fail / warning verdicts and titles for every test type, comparisons with earlier runs, targets, the tester-limit check
- saving results, backup and restore, API tokens and schedule times
- the real web server on a local port: login, the read-only password and read-only tokens, starting a test, results, backup download
- a headless browser (Chrome or Chromium, `CHROME=/path`) that clicks through every tab, mode and dialog, starts each kind of test and opens every report, the dashboard and the version page; any JavaScript error fails it

Tests run in a temporary folder: real results and settings are never touched, no traffic is sent. A finished test is made up instantly. On a tester (TRex in `/opt/trex/v3.08` or `$TREX_DIR`) real packets are also built and checked; elsewhere small stand-ins replace TRex and scapy.

`make-package.sh` runs the tests first and builds no package when one fails (`QUICK_TESTS=1` skips the browser, `SKIP_TESTS=1` skips all). The package contains `tests/`, so they can be run on a new server from the unpacked folder before installing.

## Sample data

`tools/demo_data.py` fills the results list with clearly labelled sample results (devices named `DEMO …`, note "Sample data, not a real measurement") so the reports, trends and comparisons can be seen without a device. On the tester: `sudo systemctl stop trex-web; sudo python3 demo_data.py add` (or `remove`), then `sudo systemctl start trex-web`.
