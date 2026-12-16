"""Update the tester from the web page (runs as the web service's own user, never as root).

1. upload   the package (trex-traffic-tester-<version>.tar.gz from make-package.sh) is checked and unpacked into
            data/update/staging: one folder, plain files only, no absolute names or "..".
2. apply    its own tests run there (as on any install), then the root helper (updater.py, put in place by
            install.py outside the app folder) copies the web app files in and restarts the service; it puts the
            old version back by itself if the new one does not come up.
3. rollback the helper swaps back to the previous version.

A package that changes the system setup (services, sudo rules, the helper itself: install.py's SYSTEM_SETUP or a
different updater.py) is refused: it has to be installed with sudo ./install.sh.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time

import sysconf

HELPER_DIR = sysconf.HELPER_DIR
HELPER = os.path.join(HELPER_DIR, "updater.py")
SETUP_FILE = os.path.join(HELPER_DIR, "SETUP")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
_SYS = sysconf.load()
SUDO = ["sudo", "-n", _SYS["systemd_run"], "--unit=trex-web-update", "--collect", "--quiet", _SYS["python"], HELPER]
MAX_PACKAGE = 64 * 1024 ** 2
MAX_FILE = 32 * 1024 ** 2
TEST_TIMEOUT = 900
SETUP_RE = re.compile(r"^SYSTEM_SETUP\s*=\s*(\d+)", re.M)
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def vkey(v):
    return tuple(int(x) for x in v.split(".")) if VERSION_RE.match(v or "") else (0, 0, 0)


def changes_between(changelog, old, new):
    """The release notes of the versions after `old` up to `new` (newest first), as Markdown."""
    out, keep = [], False
    for line in changelog.splitlines():
        m = re.match(r"^## (\d+\.\d+\.\d+) ", line)
        if m:
            v = vkey(m.group(1))
            keep = vkey(old) < v <= vkey(new)
        if keep:
            out.append(line)
    return "\n".join(out).strip()


def _read(path, limit=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit) if limit else f.read()
    except OSError:
        return ""


def _sha(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


class Updater:
    def __init__(self, data_dir, version, engine=None, queue=None):
        self.dir = os.path.join(data_dir, "update")
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        self.version, self.engine, self.queue = version, engine, queue
        self.upload_path = os.path.join(self.dir, "upload.tar.gz")
        self.stage = os.path.join(self.dir, "staging")
        self.lock = threading.Lock()
        self.thread = None
        self.helper, self.setup_file, self.sudo = HELPER, SETUP_FILE, SUDO          # tests point these elsewhere
        self.helper_args = []                       # tests only: the helper's --app/--data/... options
        self.prev_dir = APP_DIR.rstrip("/") + ".prev"

    # ------------------------------------------------------------------ state
    def started(self):
        """Called once when the web service starts: tells the helper which version came up."""
        self._write("running.json", {"version": self.version, "started": time.time(), "pid": os.getpid()})

    def _write(self, name, obj):
        tmp = os.path.join(self.dir, "." + name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(obj, f)
        os.replace(tmp, os.path.join(self.dir, name))

    def _load(self, name):
        try:
            with open(os.path.join(self.dir, name)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _set(self, phase, **kw):
        kw.update(phase=phase, time=time.time())
        self._write("status.json", kw)

    def state(self):
        """The latest of the web page's steps (testing, handed) and the helper's (installing ... done)."""
        mine, helper = self._load("status.json"), self._load("helper.json")
        st = max([x for x in (mine, helper) if x], key=lambda x: x.get("time", 0), default=None)
        if not st:
            return None
        age = time.time() - st.get("time", 0)
        alive = bool(self.thread and self.thread.is_alive())
        if st is mine and st["phase"] == "testing" and not alive:
            return dict(st, phase="failed", message="The check stopped because the web service restarted. Try again.")
        if st is mine and st["phase"] == "handed" and age > 120:
            return dict(st, phase="failed", message="The update helper did not start. Nothing was installed.")
        if st is helper and mine and mine.get("tests") and mine.get("version") == st.get("version") and not st.get("rollback"):
            st = dict(st, tests=mine["tests"], test_secs=mine.get("test_secs"))     # the helper does not know how the tests went
        if st.get("phase") in ("installing", "restarting") and helper and age > 600:
            return dict(st, phase="failed", message="The update helper stopped without finishing. Check which version runs (top of the page).")
        return st

    def can_update(self):
        """(True, '') or (False, why)."""
        if not os.path.isfile(self.helper):
            return False, ("Updating from the web page needs the update helper, which comes with version 1.31.0 and later: "
                           "install this tester once with sudo ./install.sh, after that updates work from here.")
        return True, ""

    def installed_setup(self):
        try:
            return int(_read(self.setup_file).strip() or 0)
        except ValueError:
            return 0

    def info(self):
        ok, why = self.can_update()
        prev = _read(os.path.join(self.prev_dir, "VERSION")).strip()
        st, staged = self.state(), self._load("staged.json")
        if st and st.get("phase") == "done" and staged and staged.get("version") == st.get("version") and not self.busy():
            self.discard()                                   # installed: the package is not needed any more
        return {"installed": self.version, "can_update": ok, "why_not": why, "previous": prev or None,
                "staged": self._load("staged.json") if os.path.isdir(self.stage) else None,
                "state": self.state(), "busy": self.busy(), "max_package": MAX_PACKAGE}

    def busy(self):
        return bool(self.thread and self.thread.is_alive()) or (self.state() or {}).get("phase") in ("handed", "installing", "restarting")

    # ------------------------------------------------------------------ 1. upload and check
    def upload(self, rfile, n):
        if self.busy():
            raise ValueError("An update is already running")
        if not 0 < n <= MAX_PACKAGE:
            raise ValueError("The file is empty or larger than %d MB" % (MAX_PACKAGE // 1024 ** 2))
        self.discard()
        tmp = self.upload_path + ".part"
        with open(tmp, "wb") as f:
            left = n
            while left:
                chunk = rfile.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        os.replace(tmp, self.upload_path)
        try:
            info = self._unpack()
        except Exception as e:
            self.discard()
            raise ValueError(str(e) if isinstance(e, ValueError) else "This is not a tester package (%s)" % e)
        self._write("staged.json", info)
        return info

    def _unpack(self):
        try:
            tar = tarfile.open(self.upload_path, "r:gz")
        except (tarfile.TarError, OSError):
            raise ValueError("This is not a tester package: choose the trex-traffic-tester-<version>.tar.gz file made by make-package.sh")
        tops, total = set(), 0
        with tar:
            members = tar.getmembers()
            for m in members:
                parts = m.name.split("/")
                if m.name.startswith("/") or ".." in parts or not (m.isreg() or m.isdir()):
                    raise ValueError("The package contains something unsafe (%s): it was not made by make-package.sh" % m.name)
                if m.size > MAX_FILE:
                    raise ValueError("The package contains a file that is too large (%s)" % m.name)
                total += m.size
                tops.add(parts[0])
            if total > 4 * MAX_PACKAGE:
                raise ValueError("The package is too large when unpacked")
            if len(tops) != 1:
                raise ValueError("The package should be one folder (trex-traffic-tester-<version>)")
            top = tops.pop()
            names = {m.name for m in members}
            for need in ("VERSION", "install.py", "web/server.py", "web/updater.py", "tests/run.py"):
                if "%s/%s" % (top, need) not in names:
                    raise ValueError("This is not a tester package: %s is missing" % need)
            os.makedirs(self.stage, mode=0o700)
            for m in members:
                dst = os.path.join(self.stage, m.name)
                if m.isdir():
                    os.makedirs(dst, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with tar.extractfile(m) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.chmod(dst, 0o755 if m.mode & 0o100 else 0o644)
        root = os.path.join(self.stage, top)
        new = _read(os.path.join(root, "VERSION")).strip()
        if not VERSION_RE.match(new):
            raise ValueError("The package's VERSION is not a version number")
        need_setup = SETUP_RE.search(_read(os.path.join(root, "install.py")))
        need_setup = int(need_setup.group(1)) if need_setup else 0
        reasons = []
        if need_setup > self.installed_setup():
            reasons.append("it changes the system setup (services, sudo rules or the update helper)")
        elif _sha(os.path.join(root, "web", "updater.py")) != _sha(self.helper):
            reasons.append("it comes with a different update helper")
        elif _sha(os.path.join(root, "web", "identify.py")) != _sha(os.path.join(os.path.dirname(self.helper), "identify.py")):
            reasons.append("it comes with a different port-light helper")
        cur = self.version
        return {"version": new, "folder": top, "installed": cur,
                "direction": "newer" if vkey(new) > vkey(cur) else "same" if vkey(new) == vkey(cur) else "older",
                "changes": changes_between(_read(os.path.join(root, "CHANGELOG.md")), cur, new),
                "needs_install_sh": bool(reasons), "why": "; ".join(reasons),
                "size": os.path.getsize(self.upload_path), "uploaded": time.time()}

    def discard(self):
        if self.busy():
            raise ValueError("An update is running")
        shutil.rmtree(self.stage, ignore_errors=True)
        for n in ("upload.tar.gz", "upload.tar.gz.part", "staged.json"):
            try:
                os.remove(os.path.join(self.dir, n))
            except OSError:
                pass

    def _helper_since(self, t):
        """True when the helper has written its state after time t (it started and reports for itself)."""
        h = self._load("helper.json")
        return bool(h and h.get("time", 0) >= t)

    # ------------------------------------------------------------------ 2. test and install
    def _check_idle(self):
        if self.engine is not None and self.engine.state in ("running", "stopping", "switching"):
            raise ValueError("A test is running. Update when it has finished.")
        if self.queue is not None and (self.queue.public() or {}).get("items"):
            raise ValueError("Tests are waiting in the queue. Clear or finish the queue first.")

    def apply(self, allow_older=False):
        ok, why = self.can_update()
        if not ok:
            raise ValueError(why)
        with self.lock:
            if self.busy():
                raise ValueError("An update is already running")
            info = self._load("staged.json")
            if not info or not os.path.isdir(self.stage):
                raise ValueError("Choose the package file first")
            if info["needs_install_sh"]:
                raise ValueError("This version must be installed with sudo ./install.sh: %s" % info["why"])
            if info["direction"] == "older" and not allow_older:
                raise ValueError("Version %s is older than the installed %s: confirm that you want to go back" % (info["version"], self.version))
            self._check_idle()
            self._set("testing", version=info["version"], came_from=self.version, message="Running the new version's own tests")
            self.thread = threading.Thread(target=self._run, args=(info,), daemon=True)
            self.thread.start()
        return self.info()

    def _run(self, info):
        root = os.path.join(self.stage, info["folder"])
        t0 = time.time()
        try:
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            env.pop("TREX_WEB_DATA", None)
            p = subprocess.run([sys.executable, os.path.join(root, "tests", "run.py"), "--quick"], cwd=root, env=env,
                               capture_output=True, text=True, timeout=TEST_TIMEOUT)
            out = (p.stdout + p.stderr)[-6000:]
            if p.returncode != 0:
                self._set("failed", step="testing", version=info["version"], came_from=self.version, log=out,
                          message="The new version's own tests failed on this tester, so nothing was installed.")
                return
            lines = [l.strip() for l in out.splitlines() if l.strip()]
            last = [l for l in lines if l.startswith("ALL PASSED")][-1:] or lines[-1:] or [""]
            self._check_idle()
            handed = time.time()
            self._set("handed", version=info["version"], came_from=self.version, tests=last[0], test_secs=round(time.time() - t0),
                      message="Tests passed. Installing")
            r = subprocess.run(self.sudo + ["apply"] + self.helper_args, capture_output=True, text=True, timeout=300)
            if r.returncode != 0 and not self._helper_since(handed):
                self._set("failed", version=info["version"], came_from=self.version, log=(r.stdout + r.stderr)[-3000:],
                          message="The update helper could not be started. Is the tester installed with sudo ./install.sh from version 1.31.0 or later?")
        except subprocess.TimeoutExpired:
            self._set("failed", step="testing", version=info["version"], came_from=self.version,
                      message="The new version's tests did not finish within %d minutes, so nothing was installed." % (TEST_TIMEOUT // 60))
        except ValueError as e:
            self._set("failed", step="testing", version=info["version"], came_from=self.version, message="%s Nothing was installed." % e)
        except Exception as e:
            self._set("failed", version=info["version"], came_from=self.version, message="The update stopped: %s" % e)

    def rollback(self):
        ok, why = self.can_update()
        if not ok:
            raise ValueError(why)
        with self.lock:
            if self.busy():
                raise ValueError("An update is running")
            prev = _read(os.path.join(self.prev_dir, "VERSION")).strip()
            if not prev:
                raise ValueError("There is no previous version to go back to")
            self._check_idle()
            handed = time.time()
            self._set("handed", version=prev, came_from=self.version, rollback=True, message="Going back")
            r = subprocess.run(self.sudo + ["rollback"] + self.helper_args, capture_output=True, text=True, timeout=300)
            if r.returncode != 0 and not self._helper_since(handed):
                self._set("failed", version=prev, came_from=self.version, rollback=True, log=(r.stdout + r.stderr)[-3000:],
                          message="The update helper could not be started.")
        return self.info()
