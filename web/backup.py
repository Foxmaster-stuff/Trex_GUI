"""Backup, restore and cleanup of the tester's data (results and settings).

A backup is a .tar.gz with manifest.json, the settings files and results/<id>.json.
The login password (config.json) is never included: a restored tester keeps its own."""
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import time

SETTINGS = {                     # file -> what it is (shown in the restore dialog)
    "targets.json": "Targets",
    "schedules.json": "Schedules",
    "templates.json": "Test templates",
    "branding.json": "Report logo and footer",
    "alerts.json": "Alert settings (e-mail and chat)",
    "tokens.json": "API tokens",
    "ports.json": "Port settings (IP addresses, device type)",
    "housekeeping.json": "Cleanup settings",
}
RESULT_RE = re.compile(r"^results/(\d{8}-\d{6}(?:-\d+)?)\.json$")
MAX_UPLOAD = 4 * 1024 ** 3
MAX_MEMBER = 512 * 1024 ** 2
MONTH = 30.44 * 86400


def _valid_json(raw):
    try:
        json.loads(raw)
        return True
    except Exception:
        return False


class Housekeeping:
    """housekeeping.json: {keep_months: 0 = forever, max_results}. Cleans up once an hour."""

    DEFAULTS = {"keep_months": 0, "max_results": 5000}

    def __init__(self, data_dir, results):
        self.dir = data_dir
        self.file = os.path.join(data_dir, "housekeeping.json")
        self.results = results
        self.cfg = dict(self.DEFAULTS)
        try:
            with open(self.file) as f:
                self.cfg.update({k: int(v) for k, v in json.load(f).items() if k in self.DEFAULTS})
        except Exception:
            pass
        self.results.max_results = self.cfg["max_results"]
        self.last = {"time": None, "deleted": 0}
        threading.Thread(target=self._loop, daemon=True).start()

    def info(self):
        idx = self.results.index
        cut = time.time() - self.cfg["keep_months"] * MONTH if self.cfg["keep_months"] else None
        size = 0
        for name in os.listdir(self.results.dir):
            try:
                size += os.path.getsize(os.path.join(self.results.dir, name))
            except OSError:
                pass
        du = shutil.disk_usage(self.dir)
        return dict(self.cfg, results=len(idx), oldest=idx[0].get("started") if idx else None,
                    would_delete=len([e for e in idx if cut and (e.get("started") or 0) < cut]),
                    results_bytes=size, disk_free=du.free, disk_total=du.total, last=self.last)

    def update(self, body):
        try:
            km = int(body.get("keep_months", self.cfg["keep_months"]))
            mx = int(body.get("max_results", self.cfg["max_results"]))
        except Exception:
            raise ValueError("Numbers only, please")
        if not 0 <= km <= 240:
            raise ValueError("Keep results for 0 (forever) to 240 months")
        if not 100 <= mx <= 100000:
            raise ValueError("Keep between 100 and 100,000 results")
        self.cfg.update(keep_months=km, max_results=mx)
        self.results.max_results = mx
        tmp = self.file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.cfg, f)
        os.replace(tmp, self.file)
        return self.clean()

    def clean(self):
        n = 0
        if self.cfg["keep_months"]:
            cut = time.time() - self.cfg["keep_months"] * MONTH
            for e in list(self.results.index):
                if (e.get("started") or 0) < cut:
                    self.results.delete(e["id"])
                    n += 1
        n += self.results.trim()
        self.last = {"time": time.time(), "deleted": n}
        return self.info()

    def _loop(self):
        time.sleep(60)
        while True:
            try:
                self.clean()
            except Exception:
                pass
            time.sleep(3600)


def make_backup(data_dir, results, include_results=True, app_version="", host=""):
    """Write a backup to a temporary file in data_dir and return its path (the caller deletes it)."""
    fd, path = tempfile.mkstemp(prefix=".backup-", suffix=".tar.gz", dir=data_dir)
    os.close(fd)
    ids = [e["id"] for e in results.index] if include_results else []
    settings = [f for f in SETTINGS if os.path.isfile(os.path.join(data_dir, f))]
    manifest = {"app": "trex-traffic-tester", "format": 1, "version": app_version, "host": host,
                "created": time.time(), "settings": settings, "results": len(ids)}
    with tarfile.open(path, "w:gz", compresslevel=6) as tar:
        raw = json.dumps(manifest, indent=1).encode()
        ti = tarfile.TarInfo("manifest.json")
        ti.size, ti.mtime = len(raw), int(time.time())
        tar.addfile(ti, io.BytesIO(raw))
        for f in settings:
            tar.add(os.path.join(data_dir, f), arcname=f, recursive=False)
        for rid in ids:
            p = os.path.join(results.dir, rid + ".json")
            if os.path.isfile(p):
                tar.add(p, arcname="results/%s.json" % rid, recursive=False)
    return path


def inspect(path, results):
    """Check an uploaded backup and say what is in it. Raises ValueError if it is not a usable backup."""
    try:
        tar = tarfile.open(path, "r:gz")
    except Exception:
        raise ValueError("This is not a backup file from the TRex Traffic Tester (.tar.gz)")
    manifest, settings, ids = None, [], []
    with tar:
        for m in tar:
            if not m.isfile() or m.size > MAX_MEMBER:
                raise ValueError("The backup contains something unexpected (%s)" % m.name[:80])
            if m.name == "manifest.json":
                try:
                    manifest = json.load(tar.extractfile(m))
                except Exception:
                    raise ValueError("The backup's description (manifest.json) is damaged")
            elif m.name in SETTINGS:
                settings.append(m.name)
            elif RESULT_RE.match(m.name):
                ids.append(RESULT_RE.match(m.name).group(1))
            else:
                raise ValueError("The backup contains an unexpected file (%s)" % m.name[:80])
    if not manifest or manifest.get("app") != "trex-traffic-tester":
        raise ValueError("This is not a backup file from the TRex Traffic Tester")
    have = {e["id"] for e in results.index}
    new = [i for i in ids if i not in have]
    return {"created": manifest.get("created"), "host": manifest.get("host"), "version": manifest.get("version"),
            "settings": [{"file": f, "name": SETTINGS[f]} for f in SETTINGS if f in settings],
            "results": len(ids), "results_new": len(new), "results_here": len(ids) - len(new),
            "first": min(ids) if ids else None, "last": max(ids) if ids else None}


def apply(path, data_dir, results, take_results=True, take_settings=()):
    """Add the backup's results that are not here yet, and replace the chosen settings files."""
    take_settings = [f for f in take_settings if f in SETTINGS]
    have = {e["id"] for e in results.index}
    added, replaced = 0, []
    with tarfile.open(path, "r:gz") as tar:
        for m in tar:
            if not m.isfile() or m.size > MAX_MEMBER:
                continue
            mr = RESULT_RE.match(m.name)
            if mr and take_results and mr.group(1) not in have:
                raw = tar.extractfile(m).read()
                if _valid_json(raw):
                    _write(os.path.join(results.dir, mr.group(1) + ".json"), raw, 0o644)
                    added += 1
            elif m.name in take_settings:
                raw = tar.extractfile(m).read()
                if _valid_json(raw):
                    _write(os.path.join(data_dir, m.name), raw, 0o600)
                    replaced.append(SETTINGS[m.name])
    if added:                                   # the index is rebuilt from the files when the tester restarts
        try:
            os.remove(results.index_file)
        except OSError:
            pass
    return {"added": added, "replaced": replaced}


def _write(path, raw, mode):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(raw)
    os.chmod(tmp, mode)
    os.replace(tmp, path)
