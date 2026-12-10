#!/bin/sh
# Builds dist/trex-traffic-tester-<version>.tar.gz to copy to another server.
set -e
cd "$(dirname "$0")"
V=$(cat VERSION)
mkdir -p dist
tar czf "dist/trex-traffic-tester-$V.tar.gz" --transform "s,^,trex-traffic-tester-$V/," \
    --exclude='__pycache__' --exclude='web/data' \
    README.md VERSION install.sh install.py uninstall.sh make-package.sh web
echo "dist/trex-traffic-tester-$V.tar.gz"
