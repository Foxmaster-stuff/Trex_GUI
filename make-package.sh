#!/bin/sh
# Builds dist/trex-traffic-tester-<version>.tar.gz to copy to another server.
set -e
cd "$(dirname "$0")"
V=$(cat VERSION)
# Run the tests first; a package is only built when they pass. SKIP_TESTS=1 skips them, QUICK_TESTS=1 skips the browser.
if [ "${SKIP_TESTS:-}" != 1 ]; then
    python3 tests/run.py ${QUICK_TESTS:+--quick} >&2 || { echo "Tests failed: no package built (SKIP_TESTS=1 to force)." >&2; exit 1; }
fi
mkdir -p dist
tar czf "dist/trex-traffic-tester-$V.tar.gz" --transform "s,^,trex-traffic-tester-$V/," \
    --exclude='__pycache__' --exclude='web/data' \
    README.md CHANGELOG.md LICENSE docs/FEATURES.md VERSION install.sh install.py uninstall.sh make-package.sh tools/kvm-host-tune.py web tests
echo "dist/trex-traffic-tester-$V.tar.gz"
