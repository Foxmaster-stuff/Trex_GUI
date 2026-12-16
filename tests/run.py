#!/usr/bin/env python3
"""
Run all tests of the TRex Traffic Tester:  python3 tests/run.py [--quick]

  --quick   skip the browser test (about 40 seconds); the rest takes a few seconds.

Works on any machine with Python 3; nothing is installed and no real data is touched. On a tester (TRex in
/opt/trex/v3.08 or $TREX_DIR) it also builds real packets. The browser test needs Chrome or Chromium ($CHROME).
"""
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    quick = "--quick" in sys.argv
    import harness
    names = ["test_results", "test_engine", "test_y1564", "test_mac", "test_vlan", "test_gtpu", "test_gtpblast", "test_gtpastf", "test_identify", "test_gtpmtu", "test_routing", "test_rfc9411", "test_nat64", "test_overlay", "test_emu", "test_compare", "test_templates", "test_branding", "test_realtraffic", "test_selfupdate", "test_trexmgr", "test_tuning", "test_replay", "test_storage", "test_api", "test_queue", "test_export", "test_capture", "test_manual"] + ([] if quick else ["test_ui"])
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    t0 = time.time()
    print("TRex Traffic Tester tests (%s, %s)" % ("real TRex libraries" if harness.REAL_TREX else "without TRex",
                                                 "no browser" if quick else "with browser"), flush=True)
    res = unittest.TextTestRunner(verbosity=1, stream=sys.stdout).run(suite)
    harness.cleanup()
    skipped = {}
    for _, why in res.skipped:
        skipped[why] = skipped.get(why, 0) + 1
    for why, n in skipped.items():
        print("  skipped %d: %s" % (n, why))
    ok = res.wasSuccessful()
    print("%s: %d tests in %.0f s" % ("ALL PASSED" if ok else "FAILED", res.testsRun, time.time() - t0))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
