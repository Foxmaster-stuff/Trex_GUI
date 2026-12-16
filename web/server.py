#!/usr/bin/env python3
"""
TRex web UI - a small, dependency-free web server.

    python3 server.py                  # run (port from config, default 80)
    python3 server.py --set-password   # change the shared password
"""
import os
import sys
import json
import hmac
import time
import hashlib
import secrets
import getpass
import mimetypes
import socket
import ssl
import re
import shutil
import threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import backup  # noqa: E402  (same folder, no TRex needed)
import replay  # noqa: E402
import export  # noqa: E402
import branding  # noqa: E402
import selfupdate  # noqa: E402
import trexmgr  # noqa: E402
from access import Tls  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
DATA = os.environ.get("TREX_WEB_DATA", os.path.join(HERE, "data"))
CONF_FILE = os.path.join(DATA, "config.json")
UPLOAD = os.path.join(DATA, ".restore-upload.tar.gz")
APP_VERSION = ""
for _p in (os.path.join(HERE, "VERSION"), os.path.join(HERE, "..", "VERSION")):    # installed, or run from the repository
    try:
        with open(_p) as _f:
            APP_VERSION = _f.read().strip()
        break
    except OSError:
        pass
COOKIE = "trexweb"
SESSION_DAYS = 30


# ----------------------------------------------------------------------------- config / auth
def _hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), 200_000).hex()


def load_conf():
    os.makedirs(DATA, exist_ok=True)
    try:
        with open(CONF_FILE) as f:
            conf = json.load(f)
    except FileNotFoundError:
        conf = {}
    changed = False
    if "secret" not in conf:
        conf["secret"] = secrets.token_hex(32)
        changed = True
    if "pw_hash" not in conf:
        conf["salt"] = secrets.token_hex(16)
        conf["pw_hash"] = _hash("trex", conf["salt"])     # initial password; change it in the UI
        changed = True
    conf.setdefault("listen", "0.0.0.0")
    conf.setdefault("port", 80)
    if changed:
        save_conf(conf)
    return conf


def save_conf(conf):
    tmp = CONF_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(conf, f, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONF_FILE)


def check_password(conf, pw):
    return hmac.compare_digest(_hash(pw, conf["salt"]), conf["pw_hash"])


def login_role(conf, pw):
    """Which access a password gives: admin (everything), viewer (look only), or None."""
    if check_password(conf, pw):
        return "admin"
    v = conf.get("viewer")
    if v and hmac.compare_digest(_hash(pw, v["salt"]), v["hash"]):
        return "viewer"
    return None


def set_viewer_password(conf, pw):
    """None turns the read-only login off. Either way, read-only sessions are signed out."""
    if pw is None:
        conf.pop("viewer", None)
    else:
        salt = secrets.token_hex(16)
        conf["viewer"] = {"salt": salt, "hash": _hash(pw, salt)}
    conf["viewer_secret"] = secrets.token_hex(32)
    save_conf(conf)


def set_password(conf, pw):
    conf["salt"] = secrets.token_hex(16)
    conf["pw_hash"] = _hash(pw, conf["salt"])
    conf["secret"] = secrets.token_hex(32)     # log everyone out
    save_conf(conf)


def _role_secret(conf, role):
    if role == "viewer":
        if "viewer_secret" not in conf:
            conf["viewer_secret"] = secrets.token_hex(32)
            save_conf(conf)
        return conf["viewer_secret"]
    return conf["secret"]


def make_token(conf, role="admin"):
    msg = "%d.%s" % (int(time.time()) + SESSION_DAYS * 86400, role)
    sig = hmac.new(_role_secret(conf, role).encode(), msg.encode(), hashlib.sha256).hexdigest()
    return msg + "." + sig


def token_role(conf, tok):
    """The role of a session cookie, or None. Old cookies (exp.sig) were full access."""
    try:
        parts = tok.split(".")
        if len(parts) == 2:
            exp, role, msg = parts[0], "admin", parts[0]
        else:
            exp, role = parts[0], parts[1]
            msg = exp + "." + role
            if role not in ("admin", "viewer"):
                return None
        if role == "viewer" and not conf.get("viewer"):
            return None
        good = hmac.new(_role_secret(conf, role).encode(), msg.encode(), hashlib.sha256).hexdigest()
        return role if hmac.compare_digest(parts[-1], good) and int(exp) > time.time() else None
    except Exception:
        return None


def session_cookie(conf, role, secure):
    return "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d%s" % (
        COOKIE, make_token(conf, role), SESSION_DAYS * 86400, "; Secure" if secure else "")


# ----------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "TRexWeb/1.0"
    conf = None
    engine = None
    tokens = None
    sched = None
    queue = None
    tls = None
    tls_active = False
    tls_error = None
    tls_port = 443
    https_only = False
    fails = {}                      # ip -> [count, first_ts]  (simple login throttle)
    fails_lock = threading.Lock()

    def log_message(self, fmt, *args):     # keep the journal quiet: log only errors
        pass

    # --- helpers
    def _cookie_role(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                r = token_role(self.conf, v)
                if r:
                    return r
        return None

    def _cookie_authed(self):
        """A browser signed in with the full-access password."""
        return self._cookie_role() == "admin"

    def _role(self):
        """admin | viewer | None: signed-in browser, or a script with an API token (Bearer trex_...)."""
        r = self._cookie_role()
        if r:
            return r
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and self.tokens is not None:
            e = self.tokens.check(auth[7:].strip())
            if e:
                return "viewer" if e.get("scope") == "read" else "admin"
        return None

    def _authed(self):
        return self._role() is not None

    def _tls(self):
        return bool(getattr(self.server, "is_tls", False))

    def _https_redirect(self):
        """HTTPS only: send plain-http visitors to the https address (True if answered)."""
        if not (Handler.tls_active and Handler.https_only) or self._tls():
            return False
        hh = self.headers.get("Host") or "localhost"
        host = hh if hh.endswith("]") else hh.rsplit(":", 1)[0]
        port = Handler.tls_port
        url = "https://%s%s%s" % (host, "" if port == 443 else ":%d" % port, self.path)
        if self.command in ("GET", "HEAD"):
            self.send_response(301)
            self.send_header("Location", url)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self._send(403, {"error": "This tester only accepts https. Use %s" % url})
        return True

    def _base_url(self):
        return "%s://%s" % ("https" if self._tls() else "http", self.headers.get("Host") or "localhost")

    def _run_api(self, body):
        """Start a test (or repeat a saved one); with wait=true, answer only when it has finished."""
        if body.get("template"):
            kind, params, device, version = self.templates.request(str(body["template"]), body.get("device"), body.get("version"))
            params = dict(params, **(body.get("params") or {}))
            body = {k: v for k, v in body.items() if k not in ("device", "version")}
        elif body.get("from_result"):
            kind, params, device, version = self.engine.repeat_request(str(body["from_result"]))
            params = dict(params, **(body.get("params") or {}))
        else:
            kind, params, device, version = body.get("kind"), body.get("params") or {}, "", ""
        device = body.get("device", device) or ""
        version = body.get("version", version) or ""
        rid = self.engine.start(kind, params, device, version)
        out = {"id": rid, "state": "running", "report_url": "%s/report?id=%s" % (self._base_url(), rid)}
        if not body.get("wait"):
            return out
        try:
            timeout = min(float(body.get("timeout") or 3 * 3600), 8 * 86400)
        except Exception:
            raise ValueError("timeout must be a number of seconds")
        end = time.time() + timeout
        while time.time() < end:
            t = self.engine.test or {}
            if t.get("id") != rid or t.get("saved"):
                break
            time.sleep(2)
        t = self.engine.test or {}
        if t.get("id") == rid and not t.get("saved"):
            return dict(out, state="running", note="Still running after the timeout; ask again with GET /api/results/%s later." % rid)
        time.sleep(0.5)
        rec = self.engine.get_result(rid)
        sm = rec.get("summary") or {}
        prev = rec.get("previous") or {}
        tg = rec.get("targets") or []
        missed = [c for c in tg if not c["ok"]]
        return dict(out, state="done", kind=rec["kind"], title=rec.get("title"), device=rec.get("device"),
                    version=rec.get("version"), status=sm.get("status"), headline=sm.get("headline"),
                    ok=sm.get("status") not in ("fail", "error") and not missed, metrics=sm.get("metrics", []),
                    worse_than_last_time=[c for c in prev.get("worse", [])],
                    targets=tg, meets_targets=(not missed) if tg else None, error=rec.get("error"))

    def _send(self, code, body, ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > 100_000:
            raise ValueError("request too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def _static(self, name):
        path = os.path.normpath(os.path.join(STATIC, name))
        if not path.startswith(STATIC + os.sep) or not os.path.isfile(path):
            return self._send(404, {"error": "not found"})
        with open(path, "rb") as f:
            data = f.read()
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, data, ctype)

    # --- routes
    def _access_info(self):
        h = self.conf.get("https") or {}
        return {"viewer": bool(self.conf.get("viewer")),
                "https": {"enabled": bool(h.get("enabled")), "only": bool(h.get("only")), "port": int(h.get("port") or 443),
                          "active": Handler.tls_active, "here": self._tls(), "cert": Handler.tls.info(),
                          "error": Handler.tls_error},
                "http_port": int(os.environ.get("TREX_WEB_PORT") or self.conf["port"]), "ips": Handler.tls.local_ips()}

    def _restart_soon(self):
        threading.Timer(1.5, lambda: os._exit(0)).start()      # systemd starts the service again

    def _access_post(self, what, body):
        if what == "viewer":
            if not check_password(self.conf, str(body.get("current", ""))):
                return self._send(403, {"error": "Your current (full access) password is wrong"})
            if body.get("off"):
                set_viewer_password(self.conf, None)
                return self._send(200, self._access_info())
            pw = str(body.get("password", ""))
            if len(pw) < 4:
                return self._send(400, {"error": "Use at least 4 characters"})
            if check_password(self.conf, pw):
                return self._send(400, {"error": "The read-only password must differ from the full access password"})
            set_viewer_password(self.conf, pw)
            return self._send(200, self._access_info())
        if what == "cert":
            if body.get("generate"):
                Handler.tls.generate()
            else:
                Handler.tls.upload(body.get("cert"), body.get("key"))
            restart = bool((self.conf.get("https") or {}).get("enabled"))
            if restart:
                self._restart_soon()
            return self._send(200, dict(self._access_info(), restarting=restart))
        if what == "https":
            try:
                port = int(body.get("port") or 443)
            except Exception:
                raise ValueError("The https port must be a number")
            http_port = int(os.environ.get("TREX_WEB_PORT") or self.conf["port"])
            if not 1 <= port <= 65535 or port == http_port:
                raise ValueError("Pick a free port for https, not %d (that is the http port)" % http_port)
            on = bool(body.get("enabled"))
            if on and not Handler.tls.have():
                Handler.tls.generate()
            self.conf["https"] = {"enabled": on, "only": on and bool(body.get("only")), "port": port}
            save_conf(self.conf)
            self._restart_soon()
            host = (self.headers.get("Host") or "localhost").rsplit(":", 1)[0]
            go = ("https://%s%s/" % (host, "" if port == 443 else ":%d" % port)) if on else \
                 ("http://%s%s/" % (host, "" if http_port == 80 else ":%d" % http_port))
            return self._send(200, dict(self._access_info(), restarting=True, go=go))
        return self._send(404, {"error": "not found"})

    def do_GET(self):
        if self._https_redirect():
            return
        url = urlparse(self.path)
        p = url.path
        if p in ("/api/backup", "/api/alerts", "/api/access", "/api/update") and self._role() == "viewer":
            return self._send(403, {"error": "Read-only access cannot see this"})
        if p == "/api/me":
            r = self._role()
            if not r:
                return self._send(401, {"error": "login required"})
            return self._send(200, {"role": r, "https": self._tls(), "version": APP_VERSION})
        if p == "/api/access":
            if not self._cookie_authed():
                return self._send(401, {"error": "sign in on the page for this"})
            return self._send(200, self._access_info())
        if p in ("/", "/index.html"):
            return self._static("index.html" if self._authed() else "login.html")
        if p.startswith("/static/"):
            name = p[len("/static/"):]
            if name in ("login.css", "app.css", "favicon.svg", "theme.css", "theme.js") or self._authed():
                return self._static(name)
            return self._send(401, {"error": "login required"})
        if p == "/api/status":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            since = parse_qs(url.query).get("since", ["0"])[0]
            try:
                since = int(since)
            except ValueError:
                since = 0
            return self._send(200, dict(self.engine.status(since), role=self._role(),
                                        queue=self.queue.public() if self.queue else None))
        if p == "/dashboard":
            return self._static("dashboard.html" if self._authed() else "login.html")
        if p == "/report":
            return self._static("report.html" if self._authed() else "login.html")
        if p == "/manual":
            return self._static("manual.html" if self._authed() else "login.html")
        if p == "/whatsnew":
            return self._static("whatsnew.html" if self._authed() else "login.html")
        if p == "/api/changelog":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            text = ""
            for path in (os.path.join(HERE, "CHANGELOG.md"), os.path.join(HERE, "..", "CHANGELOG.md")):
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                    break
                except OSError:
                    pass
            return self._send(200, {"version": APP_VERSION, "text": text})
        if p == "/versions":
            return self._static("versions.html" if self._authed() else "login.html")
        if p == "/api/backup":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send_backup(parse_qs(url.query).get("results", ["1"])[0] != "0")
        if p == "/api/housekeeping":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.house.info())
        if p == "/api/compare":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            q = parse_qs(url.query)
            try:
                return self._send(200, self.engine.compare(",".join(q.get("ids", [])).split(","), (q.get("like") or [None])[0]))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if p in ("/api/targets", "/api/versions"):
            if not self._authed():
                return self._send(401, {"error": "login required"})
            q = parse_qs(url.query)
            one = lambda k: q[k][0] if k in q else None
            try:
                if p == "/api/targets":
                    return self._send(200, {"targets": self.engine.target_list(one("device"))})
                return self._send(200, self.engine.versions(one("device"), one("a") or "", one("b") or ""))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if p == "/api/pcaps":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            lib = self.engine.pcaps
            return self._send(200, {"files": lib.list(), "used": lib.used(), "max_total": replay.MAX_TOTAL,
                                    "max_file": replay.MAX_FILE})
        if p.startswith("/api/capture/"):
            if not self._authed():
                return self._send(401, {"error": "login required"})
            name = p[len("/api/capture/"):]
            path = self.engine.capture_path(name)
            if not path:
                return self._send(404, {"error": "That capture no longer exists"})
            with open(path, "rb") as f:
                data = f.read()
            return self._send(200, data, ctype="application/vnd.tcpdump.pcap",
                              headers={"Content-Disposition": 'attachment; filename="trex-%s"' % name})
        if p.startswith("/api/results/") and p.endswith("/capture.pcap"):
            if not self._authed():
                return self._send(401, {"error": "login required"})
            rid = p[len("/api/results/"):-len("/capture.pcap")]
            try:
                path = self.engine.results.capture_file(rid)
            except ValueError:
                path = None
            if not path:
                return self._send(404, {"error": "This result has no packet capture (any more)"})
            with open(path, "rb") as f:
                data = f.read()
            rec = self.engine.results.get(rid)
            return self._send(200, data, "application/vnd.tcpdump.pcap",
                              headers={"Content-Disposition": 'attachment; filename="%s.pcap"' % export.filename(rec, "capture")[:-4]})
        if p == "/api/results.csv" or (p.startswith("/api/results/") and p.endswith(".csv")):
            if not self._authed():
                return self._send(401, {"error": "login required"})
            try:
                if p == "/api/results.csv":
                    body, name = export.list_csv(self.engine.list_results()), "trex-results-%s.csv" % time.strftime("%Y%m%d-%H%M")
                else:
                    rid, _, part = p[len("/api/results/"):-len(".csv")].rpartition("/")
                    if part not in export.PARTS:
                        return self._send(404, {"error": "Unknown download: use numbers, graph or minutes"})
                    rec = self.engine.get_result(rid)
                    body, name = export.PARTS[part](rec), export.filename(rec, part)
                return self._send(200, body, "text/csv; charset=utf-8",
                                  headers={"Content-Disposition": 'attachment; filename="%s"' % name})
            except ValueError as e:
                return self._send(404, {"error": str(e)})
        if p == "/api/results" or p.startswith("/api/results/"):
            if not self._authed():
                return self._send(401, {"error": "login required"})
            try:
                if p == "/api/results":
                    return self._send(200, self.engine.list_results())
                rid = p[len("/api/results/"):]
                rec = self.engine.get_result(rid)
                if parse_qs(url.query).get("download"):
                    return self._send(200, rec, headers={
                        "Content-Disposition": 'attachment; filename="trex-result-%s.json"' % rid})
                return self._send(200, rec)
            except ValueError as e:
                return self._send(404, {"error": str(e)})
        if p == "/api/plan":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            try:
                return self._send(200, self.engine.suite_preview(parse_qs(url.query)))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if p == "/api/hardware":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.engine.hardware_info())
        if p == "/api/alerts":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.engine.alert_settings())
        if p == "/api/queue":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.queue.public())
        if p == "/api/schedules":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.sched.list())
        if p == "/api/trex":
            if not self._authed():
                return self._send(401, {"error": "not signed in"})
            return self._send(200, self.trexmgr.info(admin=self._cookie_authed() and self._role() == "admin"))
        if p == "/api/update":
            if not self._cookie_authed():
                return self._send(401, {"error": "Sign in on the page to update the tester"})
            return self._send(200, self.updater.info())
        if p == "/api/branding":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.branding.info())
        if p == "/api/branding/logo":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            img = self.branding.logo()
            if not img:
                return self._send(404, {"error": "No logo set"})
            return self._send(200, img[0], img[1], headers={"Content-Security-Policy": "default-src 'none'; sandbox"})
        if p == "/api/templates":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.templates.list())
        if p == "/api/tokens":
            if not self._cookie_authed():
                return self._send(401, {"error": "sign in on the page to manage tokens"})
            return self._send(200, {"tokens": self.tokens.list()})
        if p == "/api/soak":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.engine.soak_series())
        self._send(404, {"error": "not found"})

    def _send_backup(self, with_results):
        path = backup.make_backup(DATA, self.engine.results, with_results, APP_VERSION, self.engine.hostname)
        try:
            name = "trex-backup-%s-%s%s.tar.gz" % (re.sub(r"[^A-Za-z0-9_.-]", "_", self.engine.hostname),
                                                   time.strftime("%Y%m%d-%H%M"), "" if with_results else "-settings")
            self.send_response(200)
            self.send_header("Content-Type", "application/gzip")
            self.send_header("Content-Length", str(os.path.getsize(path)))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1024 * 1024)
        finally:
            os.remove(path)

    def _restore_upload(self):
        """Raw .tar.gz upload (Content-Type application/gzip: browsers cannot send that cross-site
        without CORS, which this server never allows). Checked and kept until it is applied."""
        if self.engine.state in ("running", "stopping", "switching"):
            return self._send(409, {"error": "A test is running. Restore when it has finished."})
        n = int(self.headers.get("Content-Length", 0) or 0)
        if not 0 < n <= backup.MAX_UPLOAD:
            return self._send(400, {"error": "The file is empty or too large"})
        with open(UPLOAD, "wb") as f:
            left = n
            while left:
                chunk = self.rfile.read(min(left, 1024 * 1024))
                if not chunk:
                    break
                f.write(chunk)
                left -= len(chunk)
        try:
            return self._send(200, backup.inspect(UPLOAD, self.engine.results))
        except ValueError as e:
            os.remove(UPLOAD)
            return self._send(400, {"error": str(e)})

    def do_POST(self):
        if self._https_redirect():
            return
        p = urlparse(self.path).path
        if p == "/api/restore/upload":
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/gzip":
                return self._send(415, {"error": "Send the backup file as application/gzip"})
            if not self._cookie_authed():
                return self._send(401, {"error": "Sign in on the page to restore a backup"})
            return self._restore_upload()
        if p == "/api/trex/upload":
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/gzip":
                return self._send(415, {"error": "Send the TRex file as application/gzip"})
            if not self._cookie_authed() or self._role() != "admin":
                return self._send(401, {"error": "Sign in on the page with full access to change TRex"})
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > trexmgr.MAX_UPLOAD:
                self.close_connection = True
                return self._send(400, {"error": "The file is larger than %d GB" % (trexmgr.MAX_UPLOAD // 1024 ** 3)})
            try:
                return self._send(200, self.trexmgr.upload(self.rfile, n))
            except ValueError as e:
                self.close_connection = True
                return self._send(400, {"error": str(e)})
        if p == "/api/update/upload":
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/gzip":
                return self._send(415, {"error": "Send the package as application/gzip"})
            if not self._cookie_authed() or self._role() != "admin":
                return self._send(401, {"error": "Sign in on the page with full access to update the tester"})
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > selfupdate.MAX_PACKAGE:
                self.close_connection = True
                return self._send(400, {"error": "The file is larger than %d MB" % (selfupdate.MAX_PACKAGE // 1024 ** 2)})
            try:
                return self._send(200, self.updater.upload(self.rfile, n))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if p == "/api/branding/logo":
            # raw picture upload; image content types cannot be sent cross-site without CORS, which this server never allows
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, {"error": "cross-origin request refused"})
            if not self.headers.get("Content-Type", "").split(";")[0].strip().startswith("image/"):
                return self._send(415, {"error": "Send the logo as a picture (image/png, image/jpeg ...)"})
            role = self._role()
            if not role:
                return self._send(401, {"error": "login required"})
            if role != "admin":
                return self._send(403, {"error": "Read-only access: you cannot change the logo."})
            n = int(self.headers.get("Content-Length", 0) or 0)
            if n > branding.LOGO_MAX:
                self.close_connection = True
                return self._send(400, {"error": "The picture is too large: at most %d KB" % (branding.LOGO_MAX // 1024)})
            try:
                return self._send(200, self.branding.set_logo(self.rfile.read(n) if n else b""))
            except ValueError as e:
                return self._send(400, {"error": str(e)})
        if p == "/api/pcaps/upload":
            # raw upload; this content type cannot be sent cross-site without CORS, which this server never allows
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
                return self._send(403, {"error": "cross-origin request refused"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() not in ("application/octet-stream",
                                                                                 "application/vnd.tcpdump.pcap"):
                return self._send(415, {"error": "Send the capture file as application/octet-stream"})
            role = self._role()
            if not role:
                return self._send(401, {"error": "login required"})
            if role != "admin":
                return self._send(403, {"error": "Read-only access: you cannot upload files."})
            n = int(self.headers.get("Content-Length", 0) or 0)
            name = (parse_qs(urlparse(self.path).query).get("name") or ["capture.pcap"])[0]
            try:
                return self._send(200, self.engine.pcaps.add(name, self.rfile, n))
            except ValueError as e:
                self.close_connection = True                  # the rest of the body may still be unread
                return self._send(400, {"error": str(e)})
        # basic CSRF protection: require JSON content-type and same-origin requests
        if "application/json" not in self.headers.get("Content-Type", ""):
            return self._send(415, {"error": "JSON required"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host", ""):
            return self._send(403, {"error": "cross-origin request refused"})
        try:
            body = self._json_body()
        except Exception:
            return self._send(400, {"error": "bad request"})

        if p == "/api/login":
            ip = self.client_address[0]
            with self.fails_lock:
                cnt, first = self.fails.get(ip, [0, time.time()])
                if time.time() - first > 300:
                    cnt, first = 0, time.time()
                if cnt >= 10:
                    return self._send(429, {"error": "Too many wrong passwords. Try again in 5 minutes."})
            role = login_role(self.conf, str(body.get("password", "")))
            if role:
                with self.fails_lock:
                    self.fails.pop(ip, None)
                return self._send(200, {"ok": True, "role": role},
                                  headers={"Set-Cookie": session_cookie(self.conf, role, self._tls())})
            with self.fails_lock:
                self.fails[ip] = [cnt + 1, first]
            time.sleep(1)
            return self._send(403, {"error": "Wrong password"})

        if p == "/api/logout":
            # Logging out only clears this browser's cookie; other sessions stay valid.
            return self._send(200, {"ok": True},
                              headers={"Set-Cookie": "%s=; Path=/; Max-Age=0" % COOKIE})

        role = self._role()
        if not role:
            return self._send(401, {"error": "login required"})
        if role != "admin":
            return self._send(403, {"error": "Read-only access: you can watch tests and open results, but not start or change anything."})

        try:
            if p.startswith("/api/access/"):
                if not self._cookie_authed():
                    return self._send(403, {"error": "Sign in on the page for this; API tokens cannot do it"})
                return self._access_post(p[len("/api/access/"):], body)
            if p == "/api/ports":
                warns = self.engine.set_ports(body.get("ports", []))
                return self._send(200, {"ok": True, "warnings": warns})
            if p == "/api/ports/identify":
                return self._send(200, {"ok": True, "seconds": self.engine.identify(body.get("port"))})
            if p == "/api/start":
                self.engine.start(body.get("kind"), body.get("params", {}), body.get("device", ""), body.get("version", ""))
                return self._send(200, {"ok": True})
            if p.startswith("/api/pcaps/") and p.endswith("/delete"):
                self.engine.pcaps.delete(p[len("/api/pcaps/"):-len("/delete")])
                return self._send(200, {"ok": True})
            if p.startswith("/api/results/") and p.endswith("/delete"):
                self.engine.delete_result(p[len("/api/results/"):-len("/delete")])
                return self._send(200, {"ok": True})
            if p.startswith("/api/results/"):
                e = self.engine.update_result(p[len("/api/results/"):], body.get("device"), body.get("notes"), body.get("version"))
                return self._send(200, e)
            if p == "/api/run":
                return self._send(200, self._run_api(body))
            if p == "/api/housekeeping":
                return self._send(200, self.house.update(body))
            if p == "/api/restore/apply":
                if not self._cookie_authed():
                    return self._send(401, {"error": "Sign in on the page to restore a backup"})
                if self.engine.state in ("running", "stopping", "switching"):
                    return self._send(409, {"error": "A test is running. Restore when it has finished."})
                if not os.path.isfile(UPLOAD):
                    return self._send(400, {"error": "Choose the backup file again"})
                out = backup.apply(UPLOAD, DATA, self.engine.results, bool(body.get("results")), body.get("settings") or [])
                os.remove(UPLOAD)
                # restart (systemd brings the service back) so every part reads the restored files
                threading.Timer(1.5, lambda: os._exit(0)).start()
                return self._send(200, dict(out, restarting=True))
            if p == "/api/targets":
                return self._send(200, self.engine.target_save(body))
            if p.startswith("/api/targets/") and p.endswith("/delete"):
                self.engine.target_delete(p[len("/api/targets/"):-len("/delete")])
                return self._send(200, {"ok": True})
            if p == "/api/queue":
                return self._send(200, self.queue.add(body))
            if p == "/api/queue/clear":
                self.queue.clear()
                return self._send(200, self.queue.public())
            if p == "/api/queue/settings":
                return self._send(200, self.queue.settings(body))
            if p == "/api/queue/dismiss":
                self.queue.dismiss()
                return self._send(200, self.queue.public())
            if p.startswith("/api/queue/"):
                qid, _, act = p[len("/api/queue/"):].partition("/")
                if act == "delete":
                    self.queue.remove(qid)
                    return self._send(200, self.queue.public())
                if act == "move":
                    self.queue.move(qid, body.get("by", -1))
                    return self._send(200, self.queue.public())
                return self._send(404, {"error": "not found"})
            if p == "/api/schedules":
                return self._send(200, self.sched.save(body))
            if p.startswith("/api/trex/"):
                if not self._cookie_authed():
                    return self._send(403, {"error": "Sign in on the page for this; API tokens cannot change TRex"})
                act = p[len("/api/trex/"):]
                if act == "check":
                    self.trexmgr.check(wait=bool(body.get("wait")))
                    return self._send(200, self.trexmgr.info())
                if act in ("install", "switch", "remove"):
                    if login_role(self.conf, str(body.get("password", ""))) != "admin":
                        time.sleep(1)
                        return self._send(403, {"error": "Wrong password: type the full access password to confirm"})
                    return self._send(200, getattr(self.trexmgr, act)(str(body.get("version") or "")))
                return self._send(404, {"error": "not found"})
            if p.startswith("/api/update/"):
                if not self._cookie_authed():
                    return self._send(403, {"error": "Sign in on the page for this; API tokens cannot update the tester"})
                act = p[len("/api/update/"):]
                if act == "discard":
                    self.updater.discard()
                    return self._send(200, self.updater.info())
                if act in ("apply", "rollback"):
                    if login_role(self.conf, str(body.get("password", ""))) != "admin":
                        time.sleep(1)
                        return self._send(403, {"error": "Wrong password: type the full access password to confirm"})
                    if act == "apply":
                        return self._send(200, self.updater.apply(bool(body.get("allow_older"))))
                    return self._send(200, self.updater.rollback())
                return self._send(404, {"error": "not found"})
            if p == "/api/branding":
                return self._send(200, self.branding.set_text(body))
            if p == "/api/branding/logo/delete":
                return self._send(200, self.branding.clear_logo())
            if p == "/api/templates":
                return self._send(200, self.templates.save(body))
            if p.startswith("/api/templates/"):
                tid, _, act = p[len("/api/templates/"):].partition("/")
                if act == "delete":
                    self.templates.delete(tid)
                    return self._send(200, {"ok": True})
                if act == "rename":
                    return self._send(200, self.templates.rename(tid, body.get("name"), body.get("note")))
                if act in ("run", "queue"):
                    kind, params, device, version = self.templates.request(tid, body.get("device"), body.get("version"))
                    if act == "queue":
                        return self._send(200, self.queue.add({"kind": kind, "params": params, "device": device, "version": version}))
                    return self._send(200, {"id": self.engine.start(kind, params, device, version), "device": device})
                return self._send(404, {"error": "not found"})
            if p.startswith("/api/schedules/"):
                sid, _, act = p[len("/api/schedules/"):].partition("/")
                if act == "delete":
                    self.sched.delete(sid)
                    return self._send(200, {"ok": True})
                if act == "enable":
                    return self._send(200, self.sched.set_enabled(sid, body.get("on", True)))
                if act == "run":
                    return self._send(200, {"id": self.sched.run_now(sid)})
            if p in ("/api/tokens", "/api/password") or p.startswith("/api/tokens/"):
                if not self._cookie_authed():
                    return self._send(403, {"error": "Sign in on the page for this; API tokens cannot do it"})
            if p == "/api/tokens":
                return self._send(200, self.tokens.create(body.get("name"), body.get("scope") or "full"))
            if p.startswith("/api/tokens/") and p.endswith("/delete"):
                self.tokens.delete(p[len("/api/tokens/"):-len("/delete")])
                return self._send(200, {"ok": True})
            if p == "/api/alerts":
                return self._send(200, self.engine.save_alert_settings(body))
            if p == "/api/alerts/test":
                self.engine.test_alert()
                return self._send(200, {"ok": True})
            if p == "/api/check":
                return self._send(200, {"id": self.engine.start_check(body.get("pairs"))})
            if p == "/api/capture":
                return self._send(200, {"id": self.engine.start_capture_job(body.get("ports"), body.get("seconds", 5),
                                                                            body.get("test_packets"))})
            if p == "/api/stop":
                if body.get("pause_queue") and self.queue:
                    self.queue.settings({"paused": True})
                self.engine.stop()
                return self._send(200, {"ok": True})
            if p == "/api/password":
                if not check_password(self.conf, str(body.get("current", ""))):
                    return self._send(403, {"error": "The current password is wrong"})
                new = str(body.get("new", ""))
                if len(new) < 4:
                    return self._send(400, {"error": "Use at least 4 characters"})
                if login_role(self.conf, new) == "viewer":
                    return self._send(400, {"error": "Use a different password than the read-only one"})
                set_password(self.conf, new)
                return self._send(200, {"ok": True}, headers={"Set-Cookie": session_cookie(self.conf, "admin", self._tls())})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            return self._send(500, {"error": "Unexpected problem: %s" % e})
        self._send(404, {"error": "not found"})


class QuietServer(ThreadingHTTPServer):
    """Browsers that do not trust the self-signed certificate drop the TLS handshake, and clients hang up
    mid-request: both are normal, so they are not logged as tracebacks."""
    def handle_error(self, request, client_address):
        e = sys.exc_info()[1]
        if isinstance(e, (ssl.SSLError, ConnectionError, TimeoutError, socket.timeout)):
            return
        super().handle_error(request, client_address)


def main():
    conf = load_conf()
    if "--set-password" in sys.argv:
        pw = getpass.getpass("New password for the TRex web page: ")
        if len(pw) < 4 or pw != getpass.getpass("Repeat: "):
            sys.exit("Passwords did not match or were shorter than 4 characters.")
        set_password(conf, pw)
        print("Password changed. Apply it with: sudo systemctl restart trex-web")
        return
    from engine import Engine
    Handler.conf = conf
    Handler.engine = Engine(DATA)
    from automation import TokenStore, Scheduler, Queue, TemplateStore
    Handler.tokens = TokenStore(DATA)
    Handler.queue = Queue(Handler.engine, DATA)
    Handler.sched = Scheduler(Handler.engine, DATA, Handler.queue)
    Handler.templates = TemplateStore(Handler.engine, DATA)
    Handler.branding = branding.Branding(DATA)
    Handler.updater = selfupdate.Updater(DATA, APP_VERSION, Handler.engine, Handler.queue)
    Handler.updater.started()
    Handler.trexmgr = trexmgr.TrexManager(DATA, Handler.engine, Handler.queue, Handler.updater)
    Handler.trexmgr.started()
    Handler.house = backup.Housekeeping(DATA, Handler.engine.results)
    Handler.tls = Tls(DATA)
    port = int(os.environ.get("TREX_WEB_PORT") or conf["port"])
    srv = QuietServer((conf["listen"], port), Handler)
    srv.daemon_threads = True
    h = conf.get("https") or {}
    if h.get("enabled"):
        # If https cannot start (bad certificate, port taken), the page stays reachable on plain http.
        try:
            hport = int(h.get("port") or 443)
            ctx = Handler.tls.context()
            tsrv = QuietServer((conf["listen"], hport), Handler)
            tsrv.daemon_threads = True
            # the TLS handshake happens in each request's own thread, so a slow client blocks nobody
            tsrv.socket = ctx.wrap_socket(tsrv.socket, server_side=True, do_handshake_on_connect=False)
            tsrv.is_tls = True
            threading.Thread(target=tsrv.serve_forever, daemon=True).start()
            Handler.tls_active, Handler.tls_port, Handler.https_only = True, hport, bool(h.get("only"))
            print("TRex web UI on https://%s:%s%s" % (conf["listen"], hport, " (http redirects there)" if h.get("only") else ""), flush=True)
        except Exception as e:
            Handler.tls_error = "https could not start: %s" % e
            print(Handler.tls_error, flush=True)
    print("TRex web UI on http://%s:%s" % (conf["listen"], port), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
