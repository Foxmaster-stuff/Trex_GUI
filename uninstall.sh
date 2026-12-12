#!/bin/sh
# Removes the TRex Traffic Tester web interface and its services.
# Keeps TRex itself and /etc/trex_cfg.yaml. Add --purge to also delete saved settings and the password.
set -e
[ "$(id -u)" = 0 ] || { echo "Run as root: sudo ./uninstall.sh"; exit 1; }
systemctl disable --now trex-web.service 2>/dev/null || true
systemctl stop trex-stl.service trex-astf.service 2>/dev/null || true
rm -f /etc/systemd/system/trex-web.service /etc/systemd/system/trex-stl.service /etc/systemd/system/trex-astf.service \
      /etc/sudoers.d/trex-web /etc/sysctl.d/80-trex-hugepages.conf
rm -rf /usr/local/lib/trex-web /opt/trex-web.prev /opt/trex-web.swap
systemctl daemon-reload
if [ "$1" = "--purge" ]; then
  rm -rf /opt/trex-web
  userdel trexweb 2>/dev/null || true
  echo "Removed the web interface, its settings and the trexweb user."
else
  find /opt/trex-web -mindepth 1 -maxdepth 1 ! -name data -exec rm -rf {} + 2>/dev/null || true
  echo "Removed the web interface. Settings and password are kept in /opt/trex-web/data (use --purge to delete)."
fi
echo "TRex itself and /etc/trex_cfg.yaml were not touched. Hugepages are released at the next reboot."
