"""Your own logo, company name and footer line on the reports."""
import struct
import unittest
import zlib

import harness
from harness import Client


def png(w=40, h=10):
    """A small, valid PNG (dark grey) without any picture library."""
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\x30\x30\x30" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class Branding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        s = harness.start_server()
        cls.H = s["H"]
        cls.c = Client(s["url"])
        cls.c.login()

    def tearDown(self):
        self.H.branding.clear_logo()
        self.H.branding.set_text({})

    def upload(self, data, ctype="image/png", client=None):
        return (client or self.c).req("POST", "/api/branding/logo", data, ctype=ctype)

    def test_text_and_logo(self):
        code, b = self.c.get("/api/branding")
        self.assertEqual((code, b["logo"], b["company"]), (200, False, ""))
        self.assertEqual(self.c.get("/api/branding/logo")[0], 404)
        code, b = self.c.post("/api/branding", {"company": "  Test   lab ", "footer": "Internal only"})
        self.assertEqual((code, b["company"], b["footer"]), (200, "Test lab", "Internal only"))
        pic = png()
        code, b = self.upload(pic)
        self.assertEqual((code, b["logo"]), (200, True), b)
        self.assertGreater(b["rev"], 0)
        code, got = self.c.get("/api/branding/logo", raw=True)
        self.assertEqual((code, got), (200, pic))
        code, b = self.c.post("/api/branding/logo/delete")
        self.assertEqual((code, b["logo"], b["company"]), (200, False, "Test lab"), "removing the logo keeps the text")

    def test_refuses_what_is_not_a_small_picture(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
        for data, ctype, why in ((svg, "image/svg+xml", "SVG is not taken"), (b"GIF8" + b"x" * 20, "image/gif", "PNG, JPEG"),
                                 (b"", "image/png", "empty"), (b"\x89PNG\r\n\x1a\n" + b"\0" * (300 * 1024), "image/png", "too large")):
            code, out = self.upload(data, ctype)
            self.assertEqual(code, 400, why)
            self.assertIn(why, out["error"])
        self.assertEqual(self.upload(png(), "text/plain")[0], 415)
        code, out = self.c.post("/api/branding", {"footer": "x" * 201})
        self.assertEqual(code, 400)
        self.assertIn("too long", out["error"])
        self.assertFalse(self.c.get("/api/branding")[1]["logo"])

    def test_read_only_can_see_but_not_change(self):
        self.upload(png())
        code, tok = self.c.post("/api/tokens", {"name": "read branding", "scope": "read"})
        self.assertEqual(code, 200, tok)
        try:
            ro = Client(self.c.base, token=tok["token"])
            self.assertEqual(ro.get("/api/branding/logo", raw=True)[0], 200)
            self.assertEqual(self.upload(png(), client=ro)[0], 403)
            self.assertEqual(ro.post("/api/branding", {"company": "x"})[0], 403)
            self.assertEqual(ro.post("/api/branding/logo/delete")[0], 403)
            self.assertEqual(Client(self.c.base).get("/api/branding")[0], 401)
        finally:
            self.c.post("/api/tokens/%s/delete" % tok["id"])

    def test_in_the_settings_backup(self):
        import backup
        self.assertIn("branding.json", backup.SETTINGS)
        self.upload(png())
        code, body = self.c.get("/api/backup?results=0", raw=True)
        self.assertEqual(code, 200)
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as t:
            self.assertIn("branding.json", t.getnames())


if __name__ == "__main__":
    unittest.main()
