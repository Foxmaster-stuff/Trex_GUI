"""
Alerts by e-mail (SMTP) and webhook (Slack, Microsoft Teams or plain JSON). Standard library only.

The settings live in <data>/alerts.json (readable only by the web user). Sending happens in a
background thread so a slow mail server never holds up a test.
"""
import os
import json
import ssl
import time
import smtplib
import threading
import traceback
import urllib.request
from email.message import EmailMessage

DEFAULTS = {
    "email": {"enabled": False, "host": "", "port": 587, "security": "starttls", "user": "", "password": "",
              "sender": "", "to": ""},
    "webhook": {"enabled": False, "url": "", "kind": "slack"},
    "page_url": "",                  # how people reach this page, for links in messages
    "on_problem": True,              # long tests: when a problem starts / ends
    "on_end": True,                  # when a test ends ...
    "end_min_minutes": 30,           # ... if it ran at least this long (long tests: always)
    "on_worse": True,                # any test that is worse than the previous test of the same device
}
ICON = {"pass": "✅", "fail": "❌", "error": "❌", "warn": "⚠️", "info": "ℹ️", "stopped": "⏹", "problem": "🚨", "ok": "✅"}


def _merge(base, new):
    out = json.loads(json.dumps(base))
    for k, v in (new or {}).items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k].update({kk: vv for kk, vv in v.items() if kk in out[k]})
        elif k in out:
            out[k] = v
    return out


class Alerter:
    def __init__(self, data_dir, hostname):
        self.path = os.path.join(data_dir, "alerts.json")
        self.hostname = hostname
        self.lock = threading.Lock()
        self.cfg = self._load()
        self.last_error = ""
        self.last_sent = 0

    # ------------------------------------------------------------------ settings
    def _load(self):
        try:
            with open(self.path) as f:
                return _merge(DEFAULTS, json.load(f))
        except Exception:
            return _merge(DEFAULTS, {})

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.cfg, f, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    def public(self):
        """Settings for the page: the mail password is never sent back."""
        c = json.loads(json.dumps(self.cfg))
        c["email"]["has_password"] = bool(c["email"].pop("password", ""))
        c["active"] = self.active()
        c["last_error"] = self.last_error
        return c

    def active(self):
        e, w = self.cfg["email"], self.cfg["webhook"]
        return bool((e["enabled"] and e["host"] and e["to"]) or (w["enabled"] and w["url"]))

    def update(self, new):
        new = dict(new or {})
        em = dict(new.get("email") or {})
        if not em.get("password"):                       # empty = keep the stored password
            em.pop("password", None)
        if em.get("clear_password"):
            em["password"] = ""
        new["email"] = em
        cfg = _merge(self.cfg, new)
        e, w = cfg["email"], cfg["webhook"]
        try:
            e["port"] = int(e["port"])
            cfg["end_min_minutes"] = max(0, int(float(cfg["end_min_minutes"])))
        except Exception:
            raise ValueError("Port and minutes must be numbers")
        if e["security"] not in ("starttls", "ssl", "none"):
            raise ValueError("Pick how to connect to the mail server")
        if e["enabled"]:
            if not e["host"] or not e["to"]:
                raise ValueError("E-mail needs a mail server and at least one address to send to")
            if not all("@" in a for a in self._recipients(e["to"])):
                raise ValueError("'%s' does not look like e-mail addresses (separate several with commas)" % e["to"])
        if w["enabled"]:
            if not w["url"].startswith(("https://", "http://")):
                raise ValueError("The webhook address must start with https://")
            if w["kind"] not in ("slack", "teams", "json"):
                raise ValueError("Pick the kind of webhook")
        for k in ("on_problem", "on_end", "on_worse"):
            cfg[k] = bool(cfg[k])
        cfg["page_url"] = str(cfg.get("page_url") or "").rstrip("/")
        with self.lock:
            self.cfg = cfg
            self._save()
        return self.public()

    @staticmethod
    def _recipients(s):
        return [a.strip() for a in str(s).replace(";", ",").split(",") if a.strip()]

    # ------------------------------------------------------------------ sending
    def link(self, rid):
        base = self.cfg.get("page_url") or "http://%s" % self.hostname
        return "%s/report?id=%s" % (base, rid) if rid else base

    def send(self, subject, text, status="info", rid=None, wait=False):
        """Send to every enabled channel. Returns a list of errors (only when wait=True)."""
        if not self.active():
            return ["No alert channel is set up"]
        msg = {"subject": subject, "text": text, "status": status, "link": self.link(rid), "host": self.hostname,
               "id": rid, "time": time.strftime("%Y-%m-%d %H:%M:%S")}
        if wait:
            return self._deliver(msg)
        threading.Thread(target=self._deliver, args=(msg,), daemon=True).start()
        return []

    def _deliver(self, msg):
        errors = []
        cfg = self.cfg
        if cfg["email"]["enabled"] and cfg["email"]["host"]:
            for attempt in range(3):
                try:
                    self._email(cfg["email"], msg)
                    break
                except Exception as e:
                    if attempt == 2:
                        errors.append("E-mail: %s" % e)
                    time.sleep(5 * (attempt + 1))
        if cfg["webhook"]["enabled"] and cfg["webhook"]["url"]:
            for attempt in range(3):
                try:
                    self._webhook(cfg["webhook"], msg)
                    break
                except Exception as e:
                    if attempt == 2:
                        errors.append("Webhook: %s" % e)
                    time.sleep(5 * (attempt + 1))
        self.last_sent = time.time()
        self.last_error = "; ".join(errors)
        if errors:
            print("alert delivery failed:", self.last_error, flush=True)
        return errors

    def _email(self, e, msg):
        m = EmailMessage()
        m["Subject"] = "[TRex %s] %s" % (self.hostname, msg["subject"])
        m["From"] = e["sender"] or e["user"] or "trex@%s" % self.hostname
        m["To"] = ", ".join(self._recipients(e["to"]))
        m.set_content("%s\n\n%s\n\nReport: %s\n-- \nTRex Traffic Tester on %s, %s\n"
                      % (msg["subject"], msg["text"], msg["link"], self.hostname, msg["time"]))
        ctx = ssl.create_default_context()
        if e["security"] == "ssl":
            s = smtplib.SMTP_SSL(e["host"], e["port"], timeout=20, context=ctx)
        else:
            s = smtplib.SMTP(e["host"], e["port"], timeout=20)
        try:
            if e["security"] == "starttls":
                s.starttls(context=ctx)
            if e["user"]:
                s.login(e["user"], e["password"])
            s.send_message(m)
        finally:
            try:
                s.quit()
            except Exception:
                pass

    def _teams_card(self, icon, msg):
        return _teams_card_body(icon, msg, self.hostname)

    def _webhook(self, w, msg):
        icon = ICON.get(msg["status"], "")
        line = "%s *%s* (TRex %s)\n%s\n<%s|Open the report>" % (icon, msg["subject"], self.hostname, msg["text"], msg["link"])
        if w["kind"] == "slack":
            body = {"text": line}
        elif w["kind"] == "teams":
            body = self._teams_card(icon, msg)
        else:
            body = msg
        req = urllib.request.Request(w["url"], data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": "trex-traffic-tester"})
        with urllib.request.urlopen(req, timeout=20) as r:
            if r.status >= 300:
                raise RuntimeError("HTTP %s" % r.status)


COLOR = {"pass": "Good", "ok": "Good", "fail": "Attention", "error": "Attention", "problem": "Attention",
         "warn": "Warning", "stopped": "Warning"}


def _teams_card_body(icon, msg, hostname):
    """Adaptive Card: what Teams Workflows (Power Automate "post to a channel when a webhook request is
    received") needs; the old Office 365 connector webhooks accept it too. A plain {"text": ...} is
    accepted with 202 by Workflows but the flow then fails and nothing shows in the channel."""
    body = [{"type": "TextBlock", "text": "%s %s" % (icon, msg["subject"]), "weight": "Bolder", "size": "Medium",
             "wrap": True, "color": COLOR.get(msg["status"], "Default")},
            {"type": "TextBlock", "text": "TRex %s · %s" % (hostname, msg["time"]), "isSubtle": True,
             "spacing": "None", "size": "Small", "wrap": True}]
    for ln in msg["text"].split("\n"):
        if ln.strip():
            body.append({"type": "TextBlock", "text": ln.strip(), "wrap": True, "spacing": "Small",
                         **({"weight": "Bolder"} if ln.rstrip().endswith(":") else {})})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "body": body, "msteams": {"width": "Full"}}
    if str(msg.get("link") or "").startswith(("http://", "https://")):
        card["actions"] = [{"type": "Action.OpenUrl", "title": "Open the report", "url": msg["link"]}]
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                "contentUrl": None, "content": card}]}


class Throttle:
    """Collects problem/recovery events of one test and sends them at most every `gap` seconds."""

    def __init__(self, alerter, rid, title, gap=300):
        self.a, self.rid, self.title, self.gap = alerter, rid, title, gap
        self.pending = []
        self.last = 0
        self.sent_problem = False
        self.lock = threading.Lock()

    def add(self, ev):
        if not (self.a.active() and self.a.cfg["on_problem"]):
            return
        if ev["kind"] in ("ok", "link_up") and not self.sent_problem:
            return                                             # nothing was reported, so no "back to normal"
        with self.lock:
            self.pending.append(ev)
        self.flush()

    def flush(self, force=False):
        with self.lock:
            if not self.pending or (not force and time.time() - self.last < self.gap):
                return
            evs, self.pending = self.pending, []
            self.last = time.time()
        bad = [e for e in evs if e["kind"] not in ("ok", "link_up")]
        if bad:
            self.sent_problem = True
        subject = ("Problem: " + bad[-1]["text"]) if bad else "Back to normal"
        text = "%s\n\n%s" % (self.title, "\n".join("%s  %s" % (time.strftime("%H:%M", time.localtime(e["t"])), e["text"])
                                                   for e in evs))
        self.a.send(subject, text, "problem" if bad else "ok", self.rid)
