"""What install.py recorded about this machine, in /usr/local/lib/trex-web/config.json (root-owned, readable by all):
the paths of the system tools (they differ between Linux distributions) and the TRex options chosen at install.

    {"setup": 2, "python": "/usr/bin/python3", "systemctl": "/usr/bin/systemctl", "systemd_run": "/usr/bin/systemd-run",
     "trex_root": "/opt/trex", "allow_trex_upload": false, "proxy": ""}

Missing file or keys (older installs, the self-tests) fall back to the usual paths.
"""
import json
import os

HELPER_DIR = "/usr/local/lib/trex-web"
FILE = os.path.join(HELPER_DIR, "config.json")
TREX_ROOT = "/opt/trex"
TREX_LINK = os.path.join(TREX_ROOT, "current")          # the TRex version in use: the services start TRex from here

DEFAULTS = {"setup": 0, "python": "/usr/bin/python3", "systemctl": "/usr/bin/systemctl",
            "systemd_run": "/usr/bin/systemd-run", "trex_root": TREX_ROOT, "allow_trex_upload": False, "proxy": ""}


def load(path=FILE):
    out = dict(DEFAULTS)
    try:
        with open(path) as f:
            got = json.load(f)
        if isinstance(got, dict):
            out.update({k: v for k, v in got.items() if k in DEFAULTS and isinstance(v, type(DEFAULTS[k]))})
    except (OSError, ValueError):
        pass
    return out


def opener(proxy):
    """A urllib opener that uses the proxy chosen at install (or the environment's, when none was chosen)."""
    import urllib.request
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return urllib.request.build_opener()
