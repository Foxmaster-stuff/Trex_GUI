#!/usr/bin/env python3
"""TRex Traffic Tester: the update helper. Runs as root, started by the web page through one sudo rule:

    sudo systemd-run --unit=trex-web-update --collect --quiet /usr/bin/python3 /usr/local/lib/trex-web/updater.py apply|rollback

install.py puts this file in /usr/local/lib/trex-web, outside the app folder, so a web update can never change it.
It does one fixed job and takes no paths from outside:

  apply     copy the web app files of the package the web page unpacked and tested (DATA/update/staging) into the
            app folder, keeping the old ones in APP.prev; restart the web service; if the new version has not
            reported back within a minute, put the old files back and restart again.
  rollback  swap the app folder with APP.prev (go back to the previous version), with the same check.

Only regular files are copied, only these: web/*.py, web/static/*, VERSION, CHANGELOG.md. Nothing outside the app
folder is touched: services, sudo rules, /etc/trex_cfg.yaml and this helper change only with sudo ./install.sh.
"""
import json
import os
import re
import shutil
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


def setup(args):
    """Tests only: --app DIR --data DIR --restart PYTHON-CODE --wait SECONDS after the action. The sudo rule allows
    exactly 'updater.py apply' and 'updater.py rollback' with nothing after them, so through sudo these never apply."""
    global APP, DATA, RESTART, WAIT, PREV, UPD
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
            WAIT = float(v)
        else:
            sys.exit("unknown option " + a)
    PREV = APP.rstrip("/") + ".prev"
    UPD = os.path.join(DATA, "update")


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
    os.replace(".helper.tmp", "helper.json", src_dir_fd=UPD_FD, dst_dir_fd=UPD_FD)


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


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("apply", "rollback"):
        sys.exit("usage: updater.py apply|rollback")
    setup(sys.argv[2:])
    open_upd()
    try:
        sys.exit(apply() if sys.argv[1] == "apply" else rollback())
    except Exception as e:
        status("failed", message="The update stopped: %s. The version that was running is still installed." % e)
        sys.exit(1)


if __name__ == "__main__":
    main()
