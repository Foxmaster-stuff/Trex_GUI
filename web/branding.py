"""Your own logo and footer line on every report (branding.json in the data folder).

The logo is kept inside branding.json (base64), so a settings backup carries it along.
Only PNG, JPEG, GIF and WebP are taken, recognised by their first bytes: no SVG, which
could carry scripts."""
import base64
import json
import os
import threading
import time

LOGO_MAX = 300 * 1024
TEXT_MAX = 200
TYPES = (                                   # (first bytes, content type)
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def image_type(data):
    for magic, ctype in TYPES:
        if data.startswith(magic):
            return ctype
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _text(v, what):
    v = " ".join(str(v or "").split())
    if len(v) > TEXT_MAX:
        raise ValueError("The %s is too long: at most %d characters" % (what, TEXT_MAX))
    return v


class Branding:
    def __init__(self, data_dir):
        self.path = os.path.join(data_dir, "branding.json")
        self.lock = threading.Lock()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, self.path)

    def info(self):
        d = self._load()
        logo = d.get("logo") or {}
        return {"company": d.get("company", ""), "footer": d.get("footer", ""),
                "logo": bool(logo.get("data")), "rev": logo.get("rev", 0), "max_logo": LOGO_MAX}

    def logo(self):
        """(bytes, content type) or None."""
        logo = self._load().get("logo") or {}
        if not logo.get("data") or logo.get("type") not in [t for _, t in TYPES] + ["image/webp"]:
            return None
        try:
            return base64.b64decode(logo["data"]), logo["type"]
        except ValueError:
            return None

    def set_text(self, body):
        company, footer = _text(body.get("company"), "company name"), _text(body.get("footer"), "footer line")
        with self.lock:
            d = self._load()
            d["company"], d["footer"] = company, footer
            self._save(d)
        return self.info()

    def set_logo(self, data):
        if not data:
            raise ValueError("The picture is empty")
        if len(data) > LOGO_MAX:
            raise ValueError("The picture is too large: at most %d KB. Make it smaller (600 pixels wide is plenty)." % (LOGO_MAX // 1024))
        ctype = image_type(data)
        if not ctype:
            raise ValueError("Use a PNG, JPEG, GIF or WebP picture (SVG is not taken)")
        with self.lock:
            d = self._load()
            d["logo"] = {"type": ctype, "data": base64.b64encode(data).decode(), "rev": int(time.time() * 1000)}
            self._save(d)
        return self.info()

    def clear_logo(self):
        with self.lock:
            d = self._load()
            d.pop("logo", None)
            self._save(d)
        return self.info()
