# TODO

Everything below v1.4.0 has only been run with the cables unplugged (links faked as up).
These need checking once cables or a device under test are connected.

## On hold: needs physical access
- [ ] **Self-test:** cable port 0 directly to port 1 and record a baseline, so later results can show what TRex itself can do.

## Verify with real traffic
- [ ] **Y.1564:** run it through a device with a policer (or a shaper) and check: the CIR steps pass, the policing step passes only where the excess is really dropped, and the received rates match the device's own counters. Check availability with a cable pulled for 15+ s during the performance test.
- [ ] **Queue:** queue a test that switches the engine mode (e.g. traffic blast, then realistic traffic) and check the next one starts cleanly after each switch; check the "Queue done" e-mail arrives.
- [ ] **Traffic blast, packet size sweep, realistic traffic:** check the numbers against a known device.
- [ ] **Test suites:** run Quick health check, Switch and Firewall end to end, including the engine switching between modes.
- [ ] **Realistic traffic:** find out whether the connections-per-second setting is per pair or the total across pairs.
- [ ] **Realistic traffic mixes (1.30.0):** run the internet mix and the voice/video mix through a firewall: check the per-application counts look right (DNS and SIP/RTP as UDP), that a Gbit/s setting lands near the asked speed after the first minute, and that blocking one application (e.g. a DNS rule) fails just that application.
- [ ] **Most new connections per second (cpsmax):** check that the search finds a believable limit, and that "TRex limit" is shown when TRex runs out of CPU.
- [ ] **Most open connections (concmax):** find where TRex itself runs out of memory (4 GB hugepages on this VM). This is probably around 1 million open connections, but it is unconfirmed.
- [ ] **Long test, packets:** check that packets still on their way are never counted as loss at full speed. If they are, tune the noise floor in `web/soak.py`.
- [ ] **Long test, packets:** pull a cable during a run and check that the link drop and recovery events and alerts appear.
- [ ] **Long test, connections:** run overnight against a firewall.
- [ ] **Packets per second:** check that the charts, tiles and reports match the speed that was set. For example, 64-byte packets at 10 % of a 25G line should show about 3.72 million packets/s per sending port.
- [ ] **Delay percentiles:** check the TRex histogram with real traffic. Confirm that the 99 % and 99.9 % values look right next to the average and the highest delay, and that the spread chart is readable.
- [ ] **Worse than last time:** run the same test twice on a named device (for example at two speeds, or with a changed device setting) and check the result, the list, the dashboard and the alert.

- [ ] **Burst / buffer test:** run it against a firewall or router that is slower than line rate. Check that the longest burst repeats within a few %, and that TRex really sends at full line rate at 64 B (the result warns if not).
- [ ] **Burst test against a switch:** it should pass every burst at one port to one port. Measuring a switch's real buffer needs a two-into-one setup with a second port pair; build that if it is wanted.

- [ ] **Schedules:** let a nightly schedule run against a real device for a few days. Check the runs, skips while another test is running, and alerts.

- [ ] **Targets and version comparison:** set targets for a real device from its spec sheet, upgrade its firmware, rerun the same tests and check the Compare versions page. (Device-wide targets don't apply to suite steps, whose numbers are named after the step.)

- [ ] **Backup:** restore a backup on the ConnectX-7 server when it is set up, and set up a nightly `GET /api/backup` from another machine.

- [ ] **VLAN / QinQ:** run a blast through a trunk port with one tag and with QinQ. Check that ARP resolves through the tag and that delay is still measured (TRex flow stats on tagged packets).
- [ ] **IPv6:** run a blast and a sweep with IPv6 through a dual-stack router. Check that the device forwards it, that the latency packets are counted (UDP checksum), and that 78 B works at line rate.
- [ ] **QoS / priority test:** run against a device with a priority queue on a slower egress (or a shaper). Expect voice and video to have no loss while normal traffic drops; then turn the QoS policy off and check that the test fails. Check that 10,000 timestamped packets/s per class is light enough at 25G and on the ConnectX-7 server.

- [ ] **Check setup:** run it with a working device, then with a pulled cable, swapped cables, a missing VLAN on the trunk and a blocking firewall rule; check that each gives the right sentence. Check that ping through a router answers (TRex service mode on both ports) and that IPv6 test packets get through a dual-stack router.
- [ ] **Packet capture:** check that received packets show up in service mode on this NIC, and that the pcap opens in Wireshark with the right times.
- [ ] **Failover test:** pull a cable on a device with a redundant path (or fail over a firewall pair) and compare the gap with the device's own logs. Check that background packets from the device (LLDP, STP) do not hide small losses, and that the gap windows show the right second.

- [ ] **Tester limit detection:** run 64 B at 100 % both ways on this VM and check that the notes appear when TRex cannot keep up (CPU, sent < requested, `rx_out_of_buffer` on the ConnectX-5). Make sure a normal run shows no false warnings (TRex's `tx_expected_pps` vs `tx_pps`, first/last second skipped).
- [ ] **Replay:** replay a real capture (e.g. TRex's `cap2/http_get.pcap`) through a switch and a router: check the loss counts per direction, that "both ways" keeps requests before replies, that L3 address rewriting gets routed, and how fast one port can replay (it runs on one core per port; the result warns when TRex falls behind the requested speed). TRex accepted the prepared files with the links down (timing, rate and time limit worked), but no packet has gone through a device yet.
- [ ] **MAC address table (RFC 2889):** run the table size and the learning rate against a switch with a known table size (set its aging time to 10 s for the test). Check: the flooding check passes; probe frames are counted at the receiving port in promiscuous mode (TRex flow stats on frames not addressed to the port); one-core bursts send every address exactly once (`CORE_MASK_SINGLE`, `split_to_cores=False`); the forgetting check ends soon after the aging time; the size found is close to the data sheet. Also try a switch with storm control on, to see the warning.
- [ ] **VLAN separation:** cable both ports to trunks on a switch with VLANs 10, 20 allowed and 30 not. Check: 10 and 20 pass in the same VLAN, 30 is blocked; remove 20 from one trunk (fails, "does not get through"); set the native VLAN to 10 on one port (warning, arrives untagged); the hopping check with native VLAN 1; the frames go out with broadcast and the other port's MAC (not the port's configured destination); the pcap opens in Wireshark.
- [ ] **Capture after a failed test:** make a blast fail on purpose three ways and check the findings: too fast (expect "every packet got through, unchanged"), a firewall rule or ACL that rejects the UDP traffic (expect "none arrived" plus the ICMP prohibited message), and DSCP re-marking on the device (expect "DSCP changed"). Check that the capture holds both the sent (TX) and received copies, that service mode is off again afterwards (the next test runs at full speed), and that the pcap opens in Wireshark.
- [ ] **RFC 2544:** run the full report once against a known device and compare with its data sheet; check the delay steps use the right rates and the frame-loss steps stop after two clean steps.

## Alerts
- [ ] **E-mail:** send through a real mail server (STARTTLS and SSL); so far only webhooks were tested, against a local test receiver.
- [x] **Teams:** verified 2026-12-10, the Adaptive Card shows in the channel (Workflows webhook).
- [ ] **Slack:** check that the messages look right.
