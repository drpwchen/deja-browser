"""upload action (2026-12-24: Snapp manuscript upload had to go around deja through raw Playwright).
Playwright is faked; nothing launches. run: python -m pytest -q tests/test_upload.py"""
import os
import tempfile
import unittest
from unittest import mock

from deja_browser import browser as ec


class _Chooser:
    def __init__(self, page):
        self.page = page

    def set_files(self, files, timeout=None):
        self.page.set.append(("chooser", files))


class _Expect:
    def __init__(self, page):
        self.page, self.value = page, _Chooser(page)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Loc:
    def __init__(self, page, sel):
        self.page, self.sel, self.first = page, sel, self

    def count(self):
        return 1 if self.sel in self.page.dom else 0

    def evaluate(self, js, *a, **k):
        return self.page.dom[self.sel] == "file"

    def set_input_files(self, files, timeout=None):
        self.page.set.append(("input", files))

    def click(self, timeout=None):
        self.page.set.append(("click", self.sel))


class _Page:
    def __init__(self, dom):
        self.dom, self.set = dom, []

    def locator(self, sel):
        return _Loc(self, sel)

    def expect_file_chooser(self, timeout=None):
        return _Expect(self)


def _run(page, a):
    with mock.patch.object(ec, "_fsel", lambda p, a, g: g), \
         mock.patch.object(ec, "_multi_match", lambda p, s, g: {}):
        return ec._upload(page, a)


class UploadTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.f1 = os.path.join(self.dir.name, "a.docx")
        self.f2 = os.path.join(self.dir.name, "b.tif")
        for f in (self.f1, self.f2):
            open(f, "w").close()

    def tearDown(self):
        self.dir.cleanup()

    def test_a_file_input_gets_the_files(self):
        page = _Page({"#m": "file"})
        r = _run(page, {"selector": "#m", "files": [self.f1, self.f2]})
        self.assertEqual(r["files"], ["a.docx", "b.tif"])
        self.assertEqual(r["via"], "input")
        self.assertEqual(page.set, [("input", [self.f1, self.f2])])

    def test_one_path_as_a_string(self):
        page = _Page({"#m": "file"})
        self.assertEqual(_run(page, {"selector": "#m", "files": self.f1})["files"], ["a.docx"])

    def test_a_button_opens_the_chooser(self):
        page = _Page({"#btn": "button"})
        r = _run(page, {"selector": "#btn", "files": self.f1})
        self.assertEqual(r["via"], "chooser")
        self.assertEqual(page.set, [("click", "#btn"), ("chooser", [self.f1])])

    def test_a_missing_file_is_refused_before_touching_the_page(self):
        page = _Page({"#m": "file"})
        with self.assertRaisesRegex(ec.WbError, "no such file"):
            _run(page, {"selector": "#m", "files": [self.f1, self.f1 + ".nope"]})
        self.assertEqual(page.set, [])

    def test_no_files_or_no_selector(self):
        with self.assertRaisesRegex(ec.WbError, "files required"):
            _run(_Page({"#m": "file"}), {"selector": "#m", "files": []})
        with self.assertRaisesRegex(ec.WbError, "selector required"):
            _run(_Page({}), {"files": self.f1})

    def test_no_element(self):
        with self.assertRaisesRegex(ec.WbError, "no element"):
            _run(_Page({}), {"selector": "#x", "files": self.f1})

    def test_registered(self):
        self.assertIs(ec.PAGE_ACTIONS["upload"], ec._upload)


if __name__ == "__main__":
    unittest.main()
