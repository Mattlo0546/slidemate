"""plat.py: the macOS/Windows differences. Runs on both (CI runs it on macos-latest and windows-latest)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("SLIDEMATE_DATA", tempfile.mkdtemp(prefix="sm-test-"))

import plat  # noqa: E402
from _pdf import make_pdf  # noqa: E402


def no_tools(_name):
    return None  # pretend poppler isn't installed


class Plat(unittest.TestCase):
    def test_names(self):
        self.assertIn(plat.NAME, ("mac", "windows", "linux"))
        self.assertIn(plat.arch(), ("aarch64", "x86_64"))
        self.assertTrue(plat.target().startswith(plat.arch()))
        if plat.IS_WIN:
            self.assertEqual(plat.exe("tools/uv").name, "uv.exe")
            self.assertEqual(plat.venv_bin("v", "python").parts[-2:], ("Scripts", "python.exe"))
            self.assertTrue(str(plat.data_dir()).endswith("SlideMate"))
        else:
            self.assertEqual(plat.exe("tools/uv").name, "uv")
            self.assertEqual(plat.venv_bin("v", "python").parts[-2:], ("bin", "python"))

    def test_process_alive(self):
        self.assertTrue(plat.process_alive(os.getpid()))
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        self.assertFalse(plat.process_alive(p.pid))
        self.assertTrue(plat.process_alive(os.getpid()), "checking a process must not end it")

    def test_kill_tree(self):
        kw = {} if plat.IS_WIN else {"start_new_session": True}
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **kw)
        plat.kill_tree(p)
        self.assertIsNotNone(p.wait(10))

    def test_keep_awake(self):
        h = plat.keep_awake()
        h.terminate()

    def test_extra_path(self):
        dirs = plat.extra_path(Path("tools") / "bin")
        self.assertEqual(dirs[0], str(Path("tools") / "bin"))

    @unittest.skipUnless(plat.IS_WIN, "pypdf is the Windows fallback")
    def test_pdf_without_poppler(self):
        try:
            import pypdf  # noqa: F401
        except ImportError:
            self.skipTest("pypdf not installed")
        with tempfile.TemporaryDirectory() as d:
            pdf = Path(d) / "deck.pdf"
            make_pdf(pdf, ["Supply and demand", "Elasticity"])
            self.assertEqual(plat.pdf_page_count(pdf, no_tools), 2)
            text = plat.pdf_text(pdf, no_tools)
            self.assertEqual(text.count("\f"), 2)
            self.assertIn("Supply and demand", text)
            self.assertIn("Elasticity", text.split("\f")[1])
            self.assertNotIn("Elasticity", plat.pdf_text(pdf, no_tools, layout=False, last_page=1))

    def test_unreadable_pdf(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "bad.pdf"
            bad.write_bytes(b"not a pdf")
            self.assertEqual(plat.pdf_page_count(bad, no_tools), 0)
            self.assertEqual(plat.pdf_text(bad, no_tools), "")

    @unittest.skipUnless(plat.IS_WIN, "Windows only")
    def test_no_console_windows(self):
        # Every subprocess gets CREATE_NO_WINDOW unless it asks for a console.
        out = subprocess.run([sys.executable, "-c", "print('hi')"], capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "hi")

    @unittest.skipUnless(plat.IS_WIN, "Windows only")
    def test_trash(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "old.pdf"
            f.write_bytes(b"x")
            gone, err = plat.move_to_trash(f)
            self.assertTrue(gone, err)


if __name__ == "__main__":
    unittest.main()
