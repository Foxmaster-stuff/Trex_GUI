"""The TRex engine itself, from the web page (runs as the web service's own user, never as root): which TRex version is
in use and which are on this tester, what Cisco has released (with its release notes), and installing, switching to
and removing versions through the root helper (updater.py trex, see there).

The version in use is the folder /opt/trex/current points at; the services start TRex from there.
"""
import html.parser
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

import sysconf

RELEASES_URL = "https://trex-tgn.cisco.com/trex/release/"
NOTES_URL = "https://trex-tgn.cisco.com/trex/doc/release_notes.html"
VER = re.compile(r"^v\d{1,2}\.\d{1,3}$")
CACHE_HOURS = 12
MAX_UPLOAD = 2 * 1024 ** 3
# TRex's Python client supports Python 3.12 from TRex 3.08 on (seen on a tester: 3.07 fails to import on 3.12)
OLDEST_OK = (3, 8) if sys.version_info >= (3, 12) else None


def vkey(v):
    m = re.match(r"^v?(\d+)\.(\d+)$", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def release_list(page):
    """Version names from Cisco's release folder listing: only plain releases like v3.08 (no -azure etc.)."""
    return sorted(set(re.findall(r'href="(v\d{1,2}\.\d{1,3})\.tar\.gz"', page)), key=vkey)


class _Notes(html.parser.HTMLParser):
    """Cisco's release notes page: <h2 id="_release_3_08">Release 3.08</h2> followed by headings and bullet lists."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.notes, self.ver, self.depth, self.buf, self.kind = {}, None, 0, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "h2":
            m = re.match(r"^_release_(\d+)_(\d+)", a.get("id") or "")
            self.ver = "v%s.%s" % (m.group(1), m.group(2)) if m else None
            if self.ver:
                self.notes[self.ver] = []
            return
        if not self.ver:
            return
        if tag in ("ul", "ol"):
            self.depth += 1
        elif tag == "li":
            self._flush()
            self.buf, self.kind = [], "li"
        elif tag in ("h3", "h4"):
            self._flush()
            self.buf, self.kind = [], "h"

    def handle_endtag(self, tag):
        if tag in ("ul", "ol") and self.ver:
            self._flush()
            self.depth = max(0, self.depth - 1)
        elif tag in ("h3", "h4", "li"):
            self._flush()

    def handle_data(self, data):
        if self.buf is not None:
            self.buf.append(data)

    def _flush(self):
        if self.buf is not None and self.ver:
            text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
            if text:
                self.notes[self.ver].append({"t": self.kind, "text": text[:600], "level": max(1, self.depth)})
        self.buf = None


def parse_notes(page):
    p = _Notes()
    p.feed(page)
    p._flush()
    return p.notes


def _du(path):
    total = 0
    for d, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
    return total


class TrexManager:
    def __init__(self, data_dir, engine=None, queue=None, updater=None):
        self.dir = os.path.join(data_dir, "update")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        self.cache_file = os.path.join(data_dir, "trex-releases.json")
        self.engine, self.queue, self.updater = engine, queue, updater
        conf = sysconf.load()
        self.conf = conf
        self.root = conf["trex_root"]
        self.link = os.path.join(self.root, "current")
        self.helper = os.path.join(sysconf.HELPER_DIR, "updater.py")
        self.sudo = ["sudo", "-n", conf["systemd_run"], "--unit=trex-web-update", "--collect", "--quiet",
                     conf["python"], self.helper]
        self.helper_args = []                         # tests only
        self.fetch = self._fetch                      # tests replace this: url -> text
        self.lock = threading.Lock()
        self.checking = None
        self.sizes = {}
        self.upload_path = os.path.join(self.dir, "trex-upload.tar.gz")

    # ------------------------------------------------------------------ files
    def _write(self, name, obj, path=None):
        path = path or os.path.join(self.dir, name)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, path)

    def _load(self, name, path=None):
        try:
            with open(path or os.path.join(self.dir, name)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    # ------------------------------------------------------------------ what is here
    def in_use(self):
        """The version name of the TRex the services start (folder /opt/trex/current points at), or None."""
        trex_dir = os.environ.get("TREX_DIR") or self.link
        real = os.path.realpath(self.link if os.path.islink(self.link) else trex_dir)
        return os.path.basename(real) if os.path.isfile(os.path.join(real, "t-rex-64")) else None

    def installed(self):
        out, cur = [], os.path.realpath(self.link)
        try:
            names = os.listdir(self.root)
        except OSError:
            names = []
        for n in names:
            d = os.path.join(self.root, n)
            if not VER.match(n) or os.path.islink(d) or not os.path.isfile(os.path.join(d, "t-rex-64")):
                continue
            mt = os.path.getmtime(d)
            if self.sizes.get(n, (None,))[0] != mt:
                self.sizes[n] = (mt, _du(d))
            out.append({"version": n, "in_use": os.path.realpath(d) == cur, "size": self.sizes[n][1]})
        use = self.in_use()
        if use and not any(x["in_use"] for x in out):         # TRex outside /opt/trex (installed with --trex-dir)
            out.append({"version": use, "in_use": True, "size": None, "outside": os.path.realpath(self.link)})
        return sorted(out, key=lambda x: vkey(x["version"]), reverse=True)

    def can_manage(self):
        if not os.path.isfile(self.helper) or self.conf["setup"] < 2:
            return False, ("Managing TRex from the web page needs the setup that comes with tester version 1.32.0 and later: "
                           "install this tester once with sudo ./install.sh --keep-trex-cfg, after that it works from here.")
        if os.path.lexists(self.link) and not os.path.islink(self.link):
            return False, "%s is not a link: run sudo ./install.sh --keep-trex-cfg once." % self.link
        return True, ""

    # ------------------------------------------------------------------ Cisco's releases
    def _fetch(self, url):
        with sysconf.opener(self.conf["proxy"]).open(url, timeout=30) as r:
            return r.read(4 * 1024 * 1024).decode("utf-8", "replace")

    def releases(self):
        return self._load(None, self.cache_file) or {}

    def check(self, wait=False):
        """Look up Cisco's releases and release notes in the background (or now, with wait)."""
        with self.lock:
            if self.checking and self.checking.is_alive():
                t = self.checking
            else:
                t = self.checking = threading.Thread(target=self._check, daemon=True)
                t.start()
        if wait:
            t.join(90)

    def _check(self):
        old = self.releases()
        try:
            versions = release_list(self.fetch(RELEASES_URL))
            if not versions:
                raise ValueError("no releases found on the page")
            try:
                notes = parse_notes(self.fetch(NOTES_URL))
            except Exception:
                notes = old.get("notes", {})
            self._write(None, {"checked": time.time(), "versions": versions, "notes": notes, "error": None}, self.cache_file)
        except Exception as e:
            reason = getattr(e, "reason", None) or e
            self._write(None, dict(old, error="Could not reach Cisco's TRex site (%s). Is there internet access from the tester%s?"
                                   % (reason, "" if self.conf["proxy"] else ", or a proxy needed (sudo ./install.sh --proxy URL)"),
                                   error_time=time.time()), self.cache_file)

    # ------------------------------------------------------------------ state
    def state(self):
        mine, helper = self._load("trex-status.json"), self._load("trex-helper.json")
        st = max([x for x in (mine, helper) if x], key=lambda x: x.get("time", 0), default=None)
        if not st:
            return None
        age = time.time() - st.get("time", 0)
        if st is mine and st["phase"] == "handed" and age > 120:
            return dict(st, phase="failed", message="The helper did not start. Nothing was changed.")
        if st is helper and st["phase"] == "downloading" and age > 300:
            return dict(st, phase="failed", message="The download stopped without finishing.")
        if st is helper and st["phase"] in ("unpacking", "checking", "starting", "removing") and age > 900:
            return dict(st, phase="failed", message="The helper stopped without finishing. Check which TRex version is in use.")
        return st

    def busy(self):
        return (self.state() or {}).get("phase") in ("handed", "downloading", "unpacking", "checking", "starting", "removing")

    def started(self):
        """Called when the web service starts: report to the helper once the engine is connected (or failed)."""
        if self.engine is None:
            return
        t0 = time.time()

        def watch():
            end = time.time() + 600
            while time.time() < end:
                st = getattr(self.engine, "state", None)
                if st in ("ready", "error", "running", "idle"):
                    self._write("trex-running.json", {"trex": self.in_use(), "state": "error" if st == "error" else "ready",
                                                      "message": getattr(self.engine, "message", ""), "started": t0})
                    return
                time.sleep(1)
        threading.Thread(target=watch, daemon=True).start()

    def info(self, admin=True):
        rel = self.releases()
        if admin and (not rel.get("checked") or time.time() - rel["checked"] > CACHE_HOURS * 3600) \
                and time.time() - rel.get("error_time", 0) > 600:
            self.check()
        use = self.in_use()
        here = self.installed()
        have = {x["version"] for x in here}
        avail = rel.get("versions") or []
        newest = avail[-1] if avail else None
        notes = rel.get("notes") or {}
        newer = [v for v in reversed(avail) if vkey(v) > vkey(use)]
        ok, why = self.can_manage()
        try:
            free = shutil.disk_usage(self.root if os.path.isdir(self.root) else "/").free
        except OSError:
            free = None
        return {"in_use": use, "installed": here, "available": list(reversed(avail)), "newest": newest,
                "newer": [{"version": v, "notes": notes.get(v, []), "here": v in have} for v in newer],
                "notes_in_use": notes.get(use, []), "checked": rel.get("checked"), "error": rel.get("error"),
                "checking": bool(self.checking and self.checking.is_alive()),
                "can_manage": ok, "why_not": why, "allow_upload": bool(self.conf["allow_trex_upload"]),
                "state": self.state(), "busy": self.busy(), "free": free, "max_upload": MAX_UPLOAD,
                "oldest_ok": "v%d.%02d" % OLDEST_OK if OLDEST_OK else None, "python": "%d.%d" % sys.version_info[:2]}

    # ------------------------------------------------------------------ actions
    def _check_idle(self):
        if self.engine is not None and getattr(self.engine, "state", None) in ("running", "stopping", "switching"):
            raise ValueError("A test is running. Change TRex when it has finished.")
        if self.queue is not None and (self.queue.public() or {}).get("items"):
            raise ValueError("Tests are waiting in the queue. Clear or finish the queue first.")
        if self.updater is not None and self.updater.busy():
            raise ValueError("A tester update is running")

    def _can(self):
        ok, why = self.can_manage()
        if not ok:
            raise ValueError(why)

    def _hand(self, req):
        ok, why = self.can_manage()
        if not ok:
            raise ValueError(why)
        with self.lock:
            if self.busy():
                raise ValueError("A TRex change is already running")
            self._check_idle()
            req["time"] = time.time()
            self._write("trex-request.json", req)
            handed = time.time()
            self._write("trex-status.json", dict(req, phase="handed", came_from=self.in_use(), message="Starting"))
            r = subprocess.run(self.sudo + ["trex"] + self.helper_args, capture_output=True, text=True, timeout=600)
            h = self._load("trex-helper.json")
            if r.returncode != 0 and not (h and h.get("time", 0) >= handed):
                self._write("trex-status.json", dict(req, phase="failed", came_from=self.in_use(), log=(r.stdout + r.stderr)[-3000:],
                                                     message="The helper could not be started. Is the tester installed with sudo ./install.sh from version 1.32.0 or later?"))
        return self.info()

    def install(self, version):
        self._can()
        if version == "upload":
            if not self.conf["allow_trex_upload"]:
                raise ValueError("Uploading TRex is switched off on this tester")
            if not os.path.isfile(self.upload_path):
                raise ValueError("Choose the TRex file first")
            return self._hand({"action": "install", "source": "upload", "version": None})
        if not VER.match(version or ""):
            raise ValueError("Pick a TRex version")
        if version not in (self.releases().get("versions") or []):
            raise ValueError("TRex %s is not in Cisco's list of releases (check again for new releases)" % version)
        if any(x["version"] == version for x in self.installed()):
            raise ValueError("TRex %s is already on this tester: use it from the list instead" % version)
        return self._hand({"action": "install", "source": "cisco", "version": version})

    def switch(self, version):
        self._can()
        if not VER.match(version or "") or not any(x["version"] == version and not x.get("outside") for x in self.installed()):
            raise ValueError("TRex %s is not on this tester" % version)
        if version == self.in_use():
            raise ValueError("TRex %s is already in use" % version)
        return self._hand({"action": "switch", "version": version})

    def remove(self, version):
        self._can()
        here = {x["version"]: x for x in self.installed()}
        if not VER.match(version or "") or version not in here or here[version].get("outside"):
            raise ValueError("TRex %s is not on this tester" % version)
        if here[version]["in_use"]:
            raise ValueError("TRex %s is in use: switch to another version first" % version)
        return self._hand({"action": "remove", "version": version})

    def upload(self, rfile, n):
        if not self.conf["allow_trex_upload"]:
            raise ValueError("Uploading TRex is switched off on this tester (sudo ./install.sh --allow-trex-upload switches it on)")
        if self.busy():
            raise ValueError("A TRex change is running")
        if not 0 < n <= MAX_UPLOAD:
            raise ValueError("The file is empty or larger than %d GB" % (MAX_UPLOAD // 1024 ** 3))
        tmp = self.upload_path + ".part"
        with open(tmp, "wb") as f:
            left = n
            while left:
                chunk = rfile.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        if left:
            os.remove(tmp)
            raise ValueError("The upload stopped early")
        with open(tmp, "rb") as f:
            if f.read(2) != b"\x1f\x8b":
                os.remove(tmp)
                raise ValueError("This is not a TRex release file (vX.YY.tar.gz from Cisco)")
        os.replace(tmp, self.upload_path)
        return {"size": n}
