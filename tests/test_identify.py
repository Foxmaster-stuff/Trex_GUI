"""Blinking a port's light ("Identify"): the root helper (port number -> PCI -> Linux interface -> ethtool), the
engine's handling of a light that blinks and of helper errors, the API, and the installer's sudo rule."""
import os
import stat
import sys
import time
import unittest

import harness
from harness import Client
import identify

sys.path.insert(0, os.path.dirname(harness.WEB))
import install  # noqa: E402


def script(path, body):
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path


class Helper(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(harness.TMP, "ident-%s" % self._testMethodName)
        os.makedirs(self.d, exist_ok=True)
        self.cfg = os.path.join(self.d, "trex_cfg.yaml")
        with open(self.cfg, "w") as f:
            f.write("- version: 2\n  interfaces: ['07:00.0', '0000:08:00.0']\n  port_info:\n")
        self.sysfs = os.path.join(self.d, "sys")
        os.makedirs(os.path.join(self.sysfs, "0000:07:00.0", "net", "enp7s0np0"), exist_ok=True)   # mlx5: has a netdev
        os.makedirs(os.path.join(self.sysfs, "0000:08:00.0"), exist_ok=True)                       # taken over by DPDK
        self.log = os.path.join(self.d, "ethtool.log")
        self.ethtool = script(os.path.join(self.d, "ethtool"), 'echo "$@" > %s' % self.log)

    def run_main(self, *args, ethtool=None):
        return identify.main(["identify.py"] + list(args), self.cfg, self.sysfs, ethtool or self.ethtool)

    def test_blinks_the_port_on_its_linux_interface(self):
        self.assertEqual(self.run_main("0"), 0)
        with open(self.log) as f:
            self.assertEqual(f.read().split(), ["--identify", "enp7s0np0", "30"])

    def test_refuses_anything_but_a_port_number(self):
        for bad in ([], ["x"], ["-1"], ["16"], ["0", "1"], ["0; reboot"]):
            with self.subTest(bad=bad):
                self.assertEqual(identify.main(["identify.py"] + bad, self.cfg, self.sysfs, self.ethtool), 2)
        self.assertFalse(os.path.exists(self.log))

    def test_port_not_in_the_config(self):
        self.assertEqual(self.run_main("5"), 3)

    def test_port_without_a_linux_interface(self):
        self.assertEqual(self.run_main("1"), 4)
        self.assertFalse(os.path.exists(self.log))

    def test_card_that_cannot_blink(self):
        bad = script(os.path.join(self.d, "ethtool-bad"), 'echo "Cannot identify NIC: Operation not supported" >&2; exit 95')
        self.assertEqual(self.run_main("0", ethtool=bad), 5)


class EngineAndApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.url, cls.engine = s["url"], s["H"].engine
        cls.admin = Client(cls.url)
        assert cls.admin.login()[0] == 200
        cls.d = os.path.join(harness.TMP, "ident-engine")
        os.makedirs(cls.d, exist_ok=True)

    def tearDown(self):
        self.engine._blink.clear()

    def test_a_blinking_port_counts_down_in_the_status(self):
        self.engine.identify_cmd = [script(os.path.join(self.d, "slow"), "sleep 4")]
        code, out = self.admin.post("/api/ports/identify", {"port": 1})
        self.assertEqual((code, out["seconds"]), (200, 30))
        st = self.admin.get("/api/status")[1]
        self.assertGreater(st["ports"][1]["blink"], 25)
        self.assertEqual(st["ports"][0]["blink"], 0)
        self.assertEqual(self.admin.post("/api/ports/identify", {"port": 1})[1]["seconds"], st["ports"][1]["blink"])
        for _ in range(40):                         # the light is off again when the helper ends
            if not self.engine._blink:
                break
            time.sleep(0.2)
        self.assertEqual(self.admin.get("/api/status")[1]["ports"][1]["blink"], 0)

    def test_helper_errors_reach_the_page(self):
        self.engine.identify_cmd = [script(os.path.join(self.d, "nolinux"),
                                           'echo "Linux has no network interface for TRex port 0"; exit 4')]
        code, out = self.admin.post("/api/ports/identify", {"port": 0})
        self.assertEqual(code, 400)
        self.assertIn("no network interface", out["error"])
        self.engine.identify_cmd = [script(os.path.join(self.d, "nosudo"), 'echo "sudo: a password is required"; exit 1')]
        self.assertIn("install.sh", self.admin.post("/api/ports/identify", {"port": 0})[1]["error"])

    def test_only_real_ports(self):
        self.engine.identify_cmd = [script(os.path.join(self.d, "never"), "exit 9")]
        for bad in (2, -1, "0", None, True, 0.5):
            with self.subTest(bad=bad):
                self.assertEqual(self.admin.post("/api/ports/identify", {"port": bad})[0], 400)

    def test_read_only_users_cannot_blink(self):
        self.assertEqual(Client(self.url).post("/api/ports/identify", {"port": 0})[0], 401)


class Installer(unittest.TestCase):
    def test_setup_version_and_helper(self):
        self.assertGreaterEqual(install.SYSTEM_SETUP, 6)
        with open(install.__file__) as f:
            src = f.read()
        self.assertIn('for f in ("updater.py", "identify.py")', src)
        self.assertIn('"%s %s/identify.py %d" % (paths["python"], HELPER_DIR, n)', src)


if __name__ == "__main__":
    unittest.main()
