"""The manual: its links work, and it describes every test type the tester has."""
import os
import re
import unittest

import harness
import engine

MANUAL = os.path.join(harness.WEB, "static", "manual.html")


class Manual(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(MANUAL) as f:
            cls.html = f.read()

    def test_every_link_inside_the_manual_leads_somewhere(self):
        ids = set(re.findall(r'id="([^"]+)"', self.html))
        for target in re.findall(r'href="#([^"]+)"', self.html):
            self.assertIn(target, ids, "the manual links to #%s, which does not exist" % target)

    def test_every_test_kind_is_documented(self):
        listed = re.search(r'<span id="kinds">(.*?)</span>', self.html, re.S).group(1)
        kinds = set(re.findall(r"<code>([a-z0-9]+)</code>", listed))
        self.assertEqual(kinds, set(engine.KIND_MODE) | {"suite"},
                         "a test type was added or removed: update the manual (the API list in the automation chapter, and a chapter for it)")

    def test_the_page_links_to_it(self):
        with open(os.path.join(harness.WEB, "static", "index.html")) as f:
            self.assertIn('href="/manual"', f.read())



class ReleaseNotes(unittest.TestCase):
    """CHANGELOG.md has an entry for the current version, and the versions are newest first."""

    def test_current_version_is_described(self):
        root = os.path.dirname(harness.WEB)
        if not os.path.isfile(os.path.join(root, "CHANGELOG.md")):
            self.skipTest("no CHANGELOG.md next to the web app (an installed copy)")
        with open(os.path.join(root, "VERSION")) as f:
            version = f.read().strip()
        with open(os.path.join(root, "CHANGELOG.md")) as f:
            notes = f.read()
        found = re.findall(r"^## (\d+\.\d+\.\d+) \((\d{4}-\d\d-\d\d)\)", notes, re.M)
        self.assertTrue(found, "no '## x.y.z (date)' headings")
        self.assertEqual(found[0][0], version, "CHANGELOG.md has no entry for version %s at the top" % version)
        key = lambda v: tuple(int(x) for x in v.split("."))
        vs = [v for v, _ in found]
        self.assertEqual(vs, sorted(vs, key=key, reverse=True), "versions are not newest first")
        self.assertEqual(len(vs), len(set(vs)), "a version is listed twice")



class PageStructure(unittest.TestCase):
    """Every page's blocks open and close in order: a browser forgives a missing <div>, so the page still looks
    right while a field escapes its section and shows in every mode."""
    def test_nesting(self):
        from html.parser import HTMLParser
        blocks = ("div", "form", "details", "section", "table", "ul", "ol", "label", "select")

        class P(HTMLParser):
            def __init__(self):
                super().__init__()
                self.stack, self.bad = [], []

            def handle_starttag(self, tag, attrs):
                if tag in blocks:
                    self.stack.append((tag, self.getpos()[0]))

            def handle_endtag(self, tag):
                if tag in blocks:
                    if self.stack and self.stack[-1][0] == tag:
                        self.stack.pop()
                    else:
                        self.bad.append((tag, self.getpos()[0], self.stack[-1] if self.stack else None))

        for name in ("index.html", "manual.html", "report.html", "dashboard.html", "login.html"):
            path = os.path.join(harness.WEB, "static", name)
            if not os.path.exists(path):
                continue
            with self.subTest(page=name):
                p = P()
                with open(path, encoding="utf-8") as f:
                    p.feed(f.read())
                self.assertEqual(p.bad, [], "closing tag without its opening one (tag, line, open block)")
                self.assertEqual(p.stack, [], "blocks left open (tag, line)")

    def test_no_name_declared_twice(self):
        """The page scripts are plain scripts: a second top-level function (or const) of the same name silently
        replaces the first, so one form would send another form's settings."""
        for name in sorted(os.listdir(os.path.join(harness.WEB, "static"))):
            if not name.endswith(".js"):
                continue
            with open(os.path.join(harness.WEB, "static", name), encoding="utf-8") as f:
                src = f.read()
            names = re.findall(r"^(?:async )?function (\w+)|^(?:const|let|var) (\w+)", src, re.M)
            seen = {}
            for fn, var in names:
                seen[fn or var] = seen.get(fn or var, 0) + 1
            with self.subTest(script=name):
                self.assertEqual([k for k, n in seen.items() if n > 1], [], "declared more than once at the top level")

if __name__ == "__main__":
    unittest.main()
