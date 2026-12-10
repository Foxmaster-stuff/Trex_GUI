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


if __name__ == "__main__":
    unittest.main()
