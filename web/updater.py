#!/usr/bin/env python3
"""TRex Traffic Tester: the update helper. Runs as root, started by the web page through one sudo rule:

    sudo systemd-run --unit=trex-web-update --collect --quiet /usr/bin/python3 /usr/local/lib/trex-web/updater.py apply|rollback

install.py puts this file in /usr/local/lib/trex-web, outside the app folder, so a web update can never change it.
It does one fixed job and takes no paths from outside:

  apply     copy the web app files of the package the web page unpacked and tested (DATA/update/staging) into the
            app folder, keeping the old ones in APP.prev; restart the web service; if the new version has not
            reported back within a minute, put the old files back and restart again.
  rollback  swap the app folder with APP.prev (go back to the previous version), with the same check.
  trex      install, switch to or remove a TRex version, as asked in DATA/update/trex-request.json (written by the
            web page): only a version name like v3.08 is taken from it. Downloads come only from Cisco's release
            address; an uploaded TRex file is used only when install.sh was run with --allow-trex-upload. A version
            is unpacked into /opt/trex/<version> (plain files, folders and links that stay inside it); switching
            points /opt/trex/current at it, checks that TRex starts in both modes and that the web page connects,
            and points it back if not.

For apply, only regular files are copied, only these: web/*.py, web/static/*, VERSION, CHANGELOG.md. Services, sudo
rules, /etc/trex_cfg.yaml and this helper change only with sudo ./install.sh. This file imports nothing from the app
folder, which a web update can change.
"""
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import time

APP = "/opt/trex-web"
DATA = os.path.join(APP, "data")
RESTART = ["systemctl", "restart", "trex-web.service"]
WAIT = 60
PREV = UPD = None
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
KEEP = ("data",)                         # never copied, never replaced
CONFIG = "/usr/local/lib/trex-web/config.json"      # written by install.py (root-owned)
TROOT = "/opt/trex"
SYSTEMCTL = None                         # from CONFIG, else /usr/bin/systemctl
TREX_URL = "https://trex-tgn.cisco.com/trex/release/{ver}.tar.gz"
TREX_VER = re.compile(r"^v\d{1,2}\.\d{1,3}$")
TREX_WAIT = 180                          # TRex must answer within this many seconds after starting
WEB_WAIT = 300                           # the web page must come back connected to TRex within this
RPC_PORT = 4501
RPC_CHECK = None                         # tests only: python code that exits 0 when "TRex answers"
MAX_TREX = 2 * 1024 ** 3                 # download / upload size limit
MAX_TREX_UNPACKED = 6 * 1024 ** 3
MIN_FREE = 3 * 1024 ** 3                 # free disk needed before a download


def setup(args):
    """Tests only: options after the action (--app DIR, --data DIR, --restart PYTHON-CODE, --wait SECONDS, --config FILE,
    --trex-root DIR, --systemctl PROGRAM, --url TEMPLATE, --rpc-check PYTHON-CODE, --trex-wait SECONDS). The sudo rule
    allows exactly 'updater.py apply', 'updater.py rollback' and 'updater.py trex' with nothing after them, so through
    sudo these never apply."""
    global APP, DATA, RESTART, WAIT, PREV, UPD, CONFIG, TROOT, SYSTEMCTL, TREX_URL, RPC_CHECK, TREX_WAIT, WEB_WAIT, CONF
    it = iter(args)
    for a in it:
        v = next(it)
        if a == "--app":
            APP, DATA = v, os.path.join(v, "data")
        elif a == "--data":
            DATA = v
        elif a == "--restart":
            RESTART = [sys.executable, "-c", v]
        elif a == "--wait":
            WAIT = WEB_WAIT = float(v)
        elif a == "--config":
            CONFIG = v
        elif a == "--trex-root":
            TROOT = v
        elif a == "--systemctl":
            SYSTEMCTL = v
        elif a == "--url":
            TREX_URL = v
        elif a == "--rpc-check":
            RPC_CHECK = v
        elif a == "--trex-wait":
            TREX_WAIT = float(v)
        else:
            sys.exit("unknown option " + a)
    PREV = APP.rstrip("/") + ".prev"
    UPD = os.path.join(DATA, "update")
    try:
        with open(CONFIG) as f:
            CONF = json.load(f)
    except (OSError, ValueError):
        CONF = {}
    if not isinstance(CONF, dict):
        CONF = {}
    if SYSTEMCTL is None:
        SYSTEMCTL = CONF.get("systemctl") if isinstance(CONF.get("systemctl"), str) else "/usr/bin/systemctl"
    if RESTART == ["systemctl", "restart", "trex-web.service"]:
        RESTART = [SYSTEMCTL, "restart", "trex-web.service"]


CONF = {}


UPD_FD = None                            # data/update, opened once without following links: every file in it goes through this


def open_upd():
    global UPD_FD
    try:
        os.mkdir(UPD, 0o700)
    except FileExistsError:
        pass
    UPD_FD = os.open(UPD, os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))


def upd_open(name, flags, mode=0o600):
    return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0), mode, dir_fd=UPD_FD)


STATUS_FILE = "helper.json"              # trex-helper.json for the trex job


def status(phase, **kw):
    kw.update(phase=phase, time=time.time())
    try:
        os.unlink(".helper.tmp", dir_fd=UPD_FD)
    except OSError:
        pass
    fd = upd_open(".helper.tmp", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w") as f:
        json.dump(kw, f)
        try:
            st = os.stat(DATA)
            os.fchown(f.fileno(), st.st_uid, st.st_gid)
        except OSError:
            pass
    os.replace(".helper.tmp", STATUS_FILE, src_dir_fd=UPD_FD, dst_dir_fd=UPD_FD)


def read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def regular(path):
    st = os.lstat(path)
    return stat.S_ISREG(st.st_mode)


MEMBER = re.compile(r"^([^/]+)/(?:web/([A-Za-z0-9][A-Za-z0-9._-]{0,99}\.py)|web/static/([A-Za-z0-9][A-Za-z0-9._-]{0,99})|(VERSION|CHANGELOG\.md))$")


def package_files():
    """{target name in the app folder: bytes}, read by root straight from the uploaded package (opened without
    following links): never from the folder the web page unpacked, which root does not own."""
    fd = upd_open("upload.tar.gz", os.O_RDONLY)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise RuntimeError("the uploaded package is not a file")
    out, tops, total = {}, set(), 0
    with tarfile.open(fileobj=os.fdopen(fd, "rb"), mode="r:gz") as tar:
        for m in tar:
            if m.name.startswith("/") or ".." in m.name.split("/"):
                raise RuntimeError("unsafe name in the package: %s" % m.name)
            tops.add(m.name.split("/")[0])
            hit = MEMBER.match(m.name)
            if not hit:
                continue
            if not m.isreg():
                raise RuntimeError("not a plain file in the package: %s" % m.name)
            total += m.size
            if m.size > 32 * 1024 ** 2 or total > 128 * 1024 ** 2:
                raise RuntimeError("the package is too large")
            name = hit.group(2) or (hit.group(3) and "static/" + hit.group(3)) or hit.group(4)
            out[name] = tar.extractfile(m).read()
    if len(tops) != 1:
        raise RuntimeError("the package is not one folder")
    if "server.py" not in out or "VERSION" not in out:
        raise RuntimeError("the package has no web/server.py or VERSION")
    return out


def copy_app(src, dst):
    """The app folder without its data, as a fresh copy."""
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, symlinks=True, ignore=lambda d, names: [n for n in names
                    if (d == src and n in KEEP) or n == "__pycache__"])


def clear_app():
    for n in os.listdir(APP):
        if n in KEEP:
            continue
        p = os.path.join(APP, n)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.remove(p)


def restore(src):
    clear_app()
    for n in os.listdir(src):
        if n in KEEP:
            continue
        s, d = os.path.join(src, n), os.path.join(APP, n)
        if os.path.isdir(s) and not os.path.islink(s):
            shutil.copytree(s, d, symlinks=True)
        else:
            shutil.copy2(s, d, follow_symlinks=False)


def restart_and_wait(version, t0):
    """True when the web service came back running `version`."""
    subprocess.run(RESTART, check=False, timeout=60)
    end = time.time() + WAIT
    while time.time() < end:
        try:
            with os.fdopen(upd_open("running.json", os.O_RDONLY), "r") as f:
                r = json.load(f)
            if r.get("version") == version and r.get("started", 0) >= t0:
                return True
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return False


def journal():
    try:
        return subprocess.run(["journalctl", "-u", "trex-web.service", "-n", "30", "--no-pager"],
                              capture_output=True, text=True, timeout=20).stdout[-4000:]
    except Exception:
        return ""


def apply():
    old = read(os.path.join(APP, "VERSION"))
    status("installing", came_from=old)
    files = package_files()
    new = files["VERSION"].decode("utf-8", "replace").strip()
    copy_app(APP, PREV)
    try:
        for name, data in files.items():
            d = os.path.join(APP, name)
            os.makedirs(os.path.dirname(d), exist_ok=True)
            if os.path.lexists(d) and not regular(d):
                os.remove(d)
            tmp = d + ".new"
            with open(tmp, "wb") as f:
                f.write(data)
            os.chmod(tmp, 0o644)
            if os.geteuid() == 0:
                os.chown(tmp, 0, 0)
            os.replace(tmp, d)
        shutil.rmtree(os.path.join(APP, "__pycache__"), ignore_errors=True)
    except Exception:
        restore(PREV)
        raise
    status("restarting", came_from=old, version=new)
    t0 = time.time() - 1
    if restart_and_wait(new, t0):
        status("done", came_from=old, version=new, message="Version %s is installed and running." % new)
        return 0
    log = journal()
    restore(PREV)
    back = restart_and_wait(old, time.time() - 1)
    status("rolled_back" if back else "failed", came_from=old, version=new, log=log,
           message=("Version %s did not start, so version %s was put back." % (new, old)) if back else
                   "Version %s did not start, and version %s did not come back either: install it with sudo ./install.sh." % (new, old))
    return 1


def rollback():
    if not os.path.isdir(PREV):
        status("failed", message="There is no previous version to go back to.")
        return 1
    cur, prev = read(os.path.join(APP, "VERSION")), read(os.path.join(PREV, "VERSION"))
    status("installing", came_from=cur, version=prev, rollback=True)
    hold = APP.rstrip("/") + ".swap"
    copy_app(APP, hold)
    restore(PREV)
    status("restarting", came_from=cur, version=prev, rollback=True)
    if restart_and_wait(prev, time.time() - 1):
        shutil.rmtree(PREV, ignore_errors=True)
        os.rename(hold, PREV)                       # going back again returns to where we came from
        status("done", came_from=cur, version=prev, rollback=True, message="Back on version %s." % prev)
        return 0
    log = journal()
    restore(hold)
    shutil.rmtree(hold, ignore_errors=True)
    back = restart_and_wait(cur, time.time() - 1)
    status("rolled_back" if back else "failed", came_from=cur, version=prev, rollback=True, log=log,
           message="Version %s did not start, so version %s stays." % (prev, cur) if back else
                   "Neither version started: install with sudo ./install.sh.")
    return 1


# ============================================================================ TRex versions
def upd_json(name):
    with os.fdopen(upd_open(name, os.O_RDONLY), "r") as f:
        return json.load(f)


def trex_link():
    return os.path.join(TROOT, "current")


def trex_in_use():
    """(version name, link target) of /opt/trex/current, or (None, None)."""
    link = trex_link()
    if not os.path.islink(link):
        return None, None
    tgt = os.readlink(link)
    return os.path.basename(os.path.realpath(link)), tgt


def set_link(target):
    tmp = trex_link() + ".new"
    try:
        os.unlink(tmp)
    except OSError:
        pass
    os.symlink(target, tmp)
    os.replace(tmp, trex_link())


def sysctl(*args):
    return subprocess.run([SYSTEMCTL] + list(args), capture_output=True, text=True, timeout=120)


def unit_active(unit):
    return sysctl("is-active", unit).stdout.strip() == "active"


def rpc_open():
    if RPC_CHECK:
        return subprocess.run([sys.executable, "-c", RPC_CHECK], timeout=30).returncode == 0
    try:
        with socket.create_connection(("127.0.0.1", RPC_PORT), timeout=1):
            return True
    except OSError:
        return False


def unit_log(unit, n=30):
    try:
        out = subprocess.run(["journalctl", "-u", unit, "-n", str(n), "--no-pager"],
                             capture_output=True, text=True, timeout=20).stdout[-4000:]
        return "" if out.strip() in ("", "-- No entries --") else out
    except Exception:
        return ""


def stop_trex():
    sysctl("stop", "trex-stl.service", "trex-astf.service", "trex-route.service", "trex-emu.service", "trex-astfgtp.service")
    end = time.time() + 40
    while rpc_open() and time.time() < end:
        time.sleep(0.5)


def try_mode(mode):
    """Start TRex in one mode from /opt/trex/current; True when it answers. Always stops it again."""
    unit = "trex-%s.service" % mode
    sysctl("start", unit)
    ok, end = False, time.time() + TREX_WAIT
    while time.time() < end:
        if rpc_open():
            ok = True
            break
        if not unit_active(unit):
            time.sleep(2)
            if not unit_active(unit) and not rpc_open():
                break
        time.sleep(1)
    log = "" if ok else unit_log(unit)
    stop_trex()
    return ok, log


def web_restarts():
    try:
        return int(sysctl("show", "trex-web.service", "-p", "NRestarts", "--value").stdout.strip() or 0)
    except (ValueError, subprocess.SubprocessError):
        return 0


def restart_web():
    """Restart the web page -> (start time, systemd's restart count before) for web_ready."""
    first, t0 = web_restarts(), time.time() - 1
    sysctl("restart", "trex-web.service")
    return t0, first


def web_ready(version, since):
    """(True, '') when the restarted web page reports it is connected to TRex `version`. Gives up early when the
    web page keeps stopping (systemd restarts it every few seconds)."""
    (t0, first), end = since, time.time() + WEB_WAIT
    while time.time() < end:
        if web_restarts() - first >= 3:
            return False, "the web page stopped right after starting, three times in a row (see Details)"
        try:
            r = upd_json("trex-running.json")
            if r.get("started", 0) >= t0 and r.get("trex") == version:
                if r.get("state") == "ready":
                    return True, ""
                if r.get("state") == "error":
                    return False, r.get("message", "")
        except (OSError, ValueError):
            pass
        time.sleep(1)
    return False, "the web page did not report back within %d seconds" % WEB_WAIT


def trex_switch(ver, action, came_from, old_target):
    """Point /opt/trex/current at TROOT/ver and check it; point it back if the check fails."""
    new_dir = os.path.join(TROOT, ver)
    kw = dict(action=action, version=ver, came_from=came_from)
    status("checking", step="checking", message="Checking that TRex %s starts (realistic traffic mode)" % ver, **kw)
    sysctl("stop", "trex-web.service")
    stop_trex()
    set_link(new_dir)
    ok, log = try_mode("astf")
    why = "TRex %s did not start in realistic traffic mode" % ver
    if ok:
        status("starting", step="starting", message="Starting the web page on TRex %s (traffic blast mode)" % ver, **kw)
        ok, why2 = web_ready(ver, restart_web())
        if not ok:
            why = "The web page could not use TRex %s: %s" % (ver, why2)
            log = unit_log("trex-stl.service") + unit_log("trex-web.service", 15)
    if ok:
        status("done", step="done", message="TRex %s is in use." % ver, **kw)
        return 0
    sysctl("stop", "trex-web.service")
    stop_trex()
    back = False
    if old_target:
        set_link(old_target)
        back = web_ready(came_from, restart_web())[0]
    else:
        sysctl("restart", "trex-web.service")
    keep = " It stays on this tester, so you can remove it." if action == "install" else ""
    status("rolled_back" if back else "failed", step="checking", log=log, **dict(kw, message=(
        "%s, so TRex %s is in use again.%s" % (why, came_from, keep)) if back else
        "%s, and TRex %s did not come back either. Check with: journalctl -u trex-stl" % (why, came_from)))
    return 1


def download(url, dst, kw):
    import urllib.request
    proxy = CONF.get("proxy") if isinstance(CONF.get("proxy"), str) else ""
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
    opener = urllib.request.build_opener(*handlers)
    with opener.open(url, timeout=60) as r, open(dst, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        if total > MAX_TREX:
            raise RuntimeError("the download is larger than %d GB" % (MAX_TREX // 1024 ** 3))
        done, last = 0, 0
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if done > MAX_TREX:
                raise RuntimeError("the download is too large")
            if time.time() - last > 2:
                last = time.time()
                status("downloading", step="downloading", done=done, total=total, **kw)
        if total and done != total:
            raise RuntimeError("the download stopped early (%d of %d bytes)" % (done, total))


def copy_upload(dst, kw):
    fd = upd_open("trex-upload.tar.gz", os.O_RDONLY)
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_TREX:
        os.close(fd)
        raise RuntimeError("the uploaded TRex file is not a plain file or is too large")
    with os.fdopen(fd, "rb") as src, open(dst, "wb") as out:
        shutil.copyfileobj(src, out, 1024 * 1024)
    status("unpacking", step="unpacking", **kw)


def inside(path, root):
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root + os.sep)


def extract_trex(tgz, into):
    """Unpack a TRex release into `into` -> the name of its one top folder. Takes plain files, folders and links that
    stay inside that folder; refuses anything else. No set-user-ID bits, nothing writable by others."""
    os.makedirs(into, mode=0o755)
    top, total = None, 0
    with tarfile.open(tgz, "r:gz") as tar:
        for m in tar:
            n = os.path.normpath(m.name)
            if n in (".", "") and m.isdir():
                continue
            if n.startswith("/") or n == ".." or n.startswith("../"):
                raise RuntimeError("unsafe name in the TRex file: %s" % m.name)
            t = n.split("/")[0]
            if top is None:
                top = t
                if not TREX_VER.match(top):
                    raise RuntimeError("the TRex file should hold one folder named like v3.08, not %s" % top)
                os.makedirs(os.path.join(into, top), mode=0o755)
            if t != top:
                raise RuntimeError("the TRex file holds more than one folder")
            root = os.path.join(into, top)
            dst = os.path.join(into, n)
            if n == top:
                continue
            parent = os.path.dirname(dst)
            os.makedirs(parent, mode=0o755, exist_ok=True)
            if not inside(parent, root):
                raise RuntimeError("a link in the TRex file points outside it: %s" % m.name)
            if m.isdir():
                if os.path.lexists(dst) and not os.path.isdir(dst):
                    raise RuntimeError("unsafe entry in the TRex file: %s" % m.name)
                os.makedirs(dst, mode=0o755, exist_ok=True)
            elif m.isreg():
                total += m.size
                if total > MAX_TREX_UNPACKED:
                    raise RuntimeError("the TRex file is too large when unpacked")
                fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), m.mode & 0o755 | 0o400)
                with os.fdopen(fd, "wb") as out, tar.extractfile(m) as src:
                    shutil.copyfileobj(src, out, 1024 * 1024)
            elif m.issym():
                if os.path.isabs(m.linkname) or not inside(os.path.join(os.path.realpath(parent), m.linkname), root):
                    raise RuntimeError("a link in the TRex file points outside it: %s -> %s" % (m.name, m.linkname))
                os.symlink(m.linkname, dst)
            elif m.islnk():
                src = os.path.join(into, os.path.normpath(m.linkname))
                if not inside(src, root) or not os.path.isfile(src) or os.path.islink(src):
                    raise RuntimeError("unsafe link in the TRex file: %s" % m.name)
                shutil.copy2(src, dst)
            else:
                raise RuntimeError("unsafe entry in the TRex file: %s" % m.name)
    if not top or not os.path.isfile(os.path.join(into, top, "t-rex-64")):
        raise RuntimeError("this is not a TRex release (no t-rex-64 in it)")
    return top


def own_root(path):
    if os.geteuid() != 0:
        return
    for d, dirs, files in os.walk(path):
        for n in [d] + [os.path.join(d, x) for x in dirs + files]:
            os.lchown(n, 0, 0)


def trex_install(req, came_from, old_target):
    source = req.get("source")
    ver = req.get("version") if source == "cisco" else None
    kw = dict(action="install", version=ver or "", came_from=came_from)
    if source == "upload" and CONF.get("allow_trex_upload") is not True:
        raise RuntimeError("installing an uploaded TRex file is switched off (sudo ./install.sh --allow-trex-upload switches it on)")
    if source not in ("cisco", "upload"):
        raise RuntimeError("unknown source")
    if ver and os.path.exists(os.path.join(TROOT, ver)):
        raise RuntimeError("TRex %s is already on this tester" % ver)
    os.makedirs(TROOT, mode=0o755, exist_ok=True)
    if shutil.disk_usage(TROOT).free < MIN_FREE:
        raise RuntimeError("less than %d GB free disk in %s" % (MIN_FREE // 1024 ** 3, TROOT))
    tag = ver or "upload"
    tgz, tmp = os.path.join(TROOT, ".download-%s.tar.gz" % tag), os.path.join(TROOT, ".unpack-%s" % tag)
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        if source == "cisco":
            status("downloading", step="downloading", done=0, total=0, **kw)
            download(TREX_URL.format(ver=ver), tgz, kw)
        else:
            status("unpacking", step="unpacking", **kw)
            copy_upload(tgz, kw)
        status("unpacking", step="unpacking", **kw)
        top = extract_trex(tgz, tmp)
        if ver and top != ver:
            raise RuntimeError("the download holds %s, not %s" % (top, ver))
        ver = top
        dest = os.path.join(TROOT, ver)
        if os.path.exists(dest):
            raise RuntimeError("TRex %s is already on this tester" % ver)
        own_root(os.path.join(tmp, top))
        os.rename(os.path.join(tmp, top), dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        try:
            os.remove(tgz)
        except OSError:
            pass
        if source == "upload":
            try:
                os.unlink("trex-upload.tar.gz", dir_fd=UPD_FD)
            except OSError:
                pass
    return trex_switch(ver, "install", came_from, old_target)


def trex_remove(ver, came_from):
    d = os.path.join(TROOT, ver)
    if os.path.islink(d) or not os.path.isfile(os.path.join(d, "t-rex-64")):
        raise RuntimeError("TRex %s is not on this tester" % ver)
    if os.path.realpath(d) == os.path.realpath(trex_link()):
        raise RuntimeError("TRex %s is in use: switch to another version first" % ver)
    status("removing", step="removing", action="remove", version=ver, came_from=came_from, message="Removing TRex %s" % ver)
    shutil.rmtree(d)
    status("done", step="done", action="remove", version=ver, came_from=came_from, message="TRex %s was removed." % ver)
    return 0


def trex():
    """The trex job: what the web page asked for in trex-request.json (read once, then deleted)."""
    try:
        req = upd_json("trex-request.json")
    finally:
        try:
            os.unlink("trex-request.json", dir_fd=UPD_FD)
        except OSError:
            pass
    if not isinstance(req, dict) or abs(time.time() - float(req.get("time", 0))) > 300:
        raise RuntimeError("no recent request from the web page")
    action, ver = req.get("action"), req.get("version")
    if action not in ("install", "switch", "remove"):
        raise RuntimeError("unknown action")
    if not (action == "install" and req.get("source") == "upload") and not (isinstance(ver, str) and TREX_VER.match(ver)):
        raise RuntimeError("not a TRex version name: %r" % (ver,))
    link = trex_link()
    if os.path.lexists(link) and not os.path.islink(link):
        raise RuntimeError("%s is not a link: run sudo ./install.sh once" % link)
    came_from, old_target = trex_in_use()
    if action == "remove":
        return trex_remove(ver, came_from)
    if action == "switch":
        if os.path.islink(os.path.join(TROOT, ver)) or not os.path.isfile(os.path.join(TROOT, ver, "t-rex-64")):
            raise RuntimeError("TRex %s is not on this tester" % ver)
        if ver == came_from:
            raise RuntimeError("TRex %s is already in use" % ver)
        return trex_switch(ver, "switch", came_from, old_target)
    return trex_install(req, came_from, old_target)


def main():
    global STATUS_FILE
    if len(sys.argv) < 2 or sys.argv[1] not in ("apply", "rollback", "trex"):
        sys.exit("usage: updater.py apply|rollback|trex")
    setup(sys.argv[2:])
    open_upd()
    if sys.argv[1] == "trex":
        STATUS_FILE = "trex-helper.json"
        try:
            sys.exit(trex())
        except Exception as e:
            cur = trex_in_use()[0]
            status("failed", message="Stopped: %s. TRex %s is still in use." % (e, cur or "(none)"), came_from=cur)
            sys.exit(1)
    try:
        sys.exit(apply() if sys.argv[1] == "apply" else rollback())
    except Exception as e:
        status("failed", message="The update stopped: %s. The version that was running is still installed." % e)
        sys.exit(1)


if __name__ == "__main__":
    main()
