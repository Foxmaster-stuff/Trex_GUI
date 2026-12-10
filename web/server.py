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
import re
import shutil
import threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

import backup  # noqa: E402  (same folder, no TRex needed)

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
DATA = os.environ.get("TREX_WEB_DATA", os.path.join(HERE, "data"))
CONF_FILE = os.path.join(DATA, "config.json")
UPLOAD = os.path.join(DATA, ".restore-upload.tar.gz")
try:
    with open(os.path.join(HERE, "VERSION")) as _f:
        APP_VERSION = _f.read().strip()
except OSError:
    APP_VERSION = ""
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


def set_password(conf, pw):
    conf["salt"] = secrets.token_hex(16)
    conf["pw_hash"] = _hash(pw, conf["salt"])
    conf["secret"] = secrets.token_hex(32)     # log everyone out
    save_conf(conf)


def make_token(conf):
    exp = str(int(time.time()) + SESSION_DAYS * 86400)
    sig = hmac.new(conf["secret"].encode(), exp.encode(), hashlib.sha256).hexdigest()
    return exp + "." + sig


def token_ok(conf, tok):
    try:
        exp, sig = tok.split(".", 1)
        good = hmac.new(conf["secret"].encode(), exp.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, good) and int(exp) > time.time()
    except Exception:
        return False


# ----------------------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "TRexWeb/1.0"
    conf = None
    engine = None
    tokens = None
    sched = None
    fails = {}                      # ip -> [count, first_ts]  (simple login throttle)
    fails_lock = threading.Lock()

    def log_message(self, fmt, *args):     # keep the journal quiet: log only errors
        pass

    # --- helpers
    def _cookie_authed(self):
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE and token_ok(self.conf, v):
                return True
        return False

    def _authed(self):
        """Signed-in browser, or a script with an API token (Authorization: Bearer trex_...)."""
        if self._cookie_authed():
            return True
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and self.tokens is not None:
            return self.tokens.check(auth[7:].strip()) is not None
        return False

    def _base_url(self):
        return "http://%s" % (self.headers.get("Host") or "localhost")

    def _run_api(self, body):
        """Start a test (or repeat a saved one); with wait=true, answer only when it has finished."""
        if body.get("from_result"):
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
    def do_GET(self):
        url = urlparse(self.path)
        p = url.path
        if p in ("/", "/index.html"):
            return self._static("index.html" if self._authed() else "login.html")
        if p.startswith("/static/"):
            name = p[len("/static/"):]
            if name in ("login.css", "app.css", "favicon.svg") or self._authed():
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
            return self._send(200, self.engine.status(since))
        if p == "/dashboard":
            return self._static("dashboard.html" if self._authed() else "login.html")
        if p == "/report":
            return self._static("report.html" if self._authed() else "login.html")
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
        if p == "/api/schedules":
            if not self._authed():
                return self._send(401, {"error": "login required"})
            return self._send(200, self.sched.list())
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
            if check_password(self.conf, str(body.get("password", ""))):
                with self.fails_lock:
                    self.fails.pop(ip, None)
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (
                    COOKIE, make_token(self.conf), SESSION_DAYS * 86400)
                return self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
            with self.fails_lock:
                self.fails[ip] = [cnt + 1, first]
            time.sleep(1)
            return self._send(403, {"error": "Wrong password"})

        if p == "/api/logout":
            # Logging out only clears this browser's cookie; other sessions stay valid.
            return self._send(200, {"ok": True},
                              headers={"Set-Cookie": "%s=; Path=/; Max-Age=0" % COOKIE})

        if not self._authed():
            return self._send(401, {"error": "login required"})

        try:
            if p == "/api/ports":
                warns = self.engine.set_ports(body.get("ports", []))
                return self._send(200, {"ok": True, "warnings": warns})
            if p == "/api/start":
                self.engine.start(body.get("kind"), body.get("params", {}), body.get("device", ""), body.get("version", ""))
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
            if p == "/api/schedules":
                return self._send(200, self.sched.save(body))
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
                return self._send(200, self.tokens.create(body.get("name")))
            if p.startswith("/api/tokens/") and p.endswith("/delete"):
                self.tokens.delete(p[len("/api/tokens/"):-len("/delete")])
                return self._send(200, {"ok": True})
            if p == "/api/alerts":
                return self._send(200, self.engine.save_alert_settings(body))
            if p == "/api/alerts/test":
                self.engine.test_alert()
                return self._send(200, {"ok": True})
            if p == "/api/stop":
                self.engine.stop()
                return self._send(200, {"ok": True})
            if p == "/api/password":
                if not check_password(self.conf, str(body.get("current", ""))):
                    return self._send(403, {"error": "The current password is wrong"})
                new = str(body.get("new", ""))
                if len(new) < 4:
                    return self._send(400, {"error": "Use at least 4 characters"})
                set_password(self.conf, new)
                cookie = "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=%d" % (
                    COOKIE, make_token(self.conf), SESSION_DAYS * 86400)
                return self._send(200, {"ok": True}, headers={"Set-Cookie": cookie})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            return self._send(500, {"error": "Unexpected problem: %s" % e})
        self._send(404, {"error": "not found"})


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
    from automation import TokenStore, Scheduler
    Handler.tokens = TokenStore(DATA)
    Handler.sched = Scheduler(Handler.engine, DATA)
    Handler.house = backup.Housekeeping(DATA, Handler.engine.results)
    port = int(os.environ.get("TREX_WEB_PORT") or conf["port"])
    srv = ThreadingHTTPServer((conf["listen"], port), Handler)
    srv.daemon_threads = True
    print("TRex web UI on http://%s:%s" % (conf["listen"], port), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
