#!/bin/sh
# TRex Traffic Tester installer - see README.md.  Usage: sudo ./install.sh [--help]
# Uses python3, or the first python3.x that is 3.8+ (some distributions ship an old python3 next to newer ones).
cd "$(dirname "$0")" || exit 1
for p in python3 python3.13 python3.12 python3.11 python3.10 python3.9 python3.8; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
    exec "$p" ./install.py "$@"
  fi
done
if command -v apt-get >/dev/null 2>&1; then hint="apt install python3"
elif command -v dnf >/dev/null 2>&1; then hint="dnf install python3 (on RHEL/Rocky/Alma 8: dnf install python3.11)"
elif command -v zypper >/dev/null 2>&1; then hint="zypper install python311"
elif command -v pacman >/dev/null 2>&1; then hint="pacman -S python"
else hint="install python3 3.8 or newer with your package manager"; fi
echo "Python 3.8 or newer is needed. Install it with: $hint, then run the installer again." >&2
exit 1
