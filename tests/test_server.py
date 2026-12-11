"""Start the real server on a scratch data folder and check the parts that differ between macOS and Windows."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from _pdf import make_pdf  # noqa: E402

PORT = 8798


def call(path, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"X-SlideMate": "1"},
                                 data=None if body is None else json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())


class Server(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.data = Path(cls.tmp.name) / "data"
        cls.course = Path(cls.tmp.name) / "Slides" / "ECON101 Economics"
        cls.course.mkdir(parents=True)
        make_pdf(cls.course / "Week 1 Supply.pdf", ["Supply and demand", "Elasticity"])
        env = {**os.environ, "SLIDEMATE_DATA": str(cls.data), "SLIDEMATE_PORT": str(PORT), "PYTHONUTF8": "1"}
        cls.log = open(Path(cls.tmp.name) / "server.log", "wb")
        cls.proc = subprocess.Popen([sys.executable, str(ROOT / "server" / "server.py")], env=env,
                                    stdout=cls.log, stderr=subprocess.STDOUT)
        for _ in range(80):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=1)
                break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError("server didn't start: " + (Path(cls.tmp.name) / "server.log").read_text())
        call("/api/config", {"library_roots": [str(cls.course.parent)], "setup_done": False})

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)
        cls.log.close()
        try:
            cls.tmp.cleanup()
        except OSError:
            pass  # Windows: a log still being released

    def test_health_and_ui(self):
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=10) as r:
            self.assertIn(b"<html", r.read().lower())
        self.assertTrue(call("/api/health")["ok"])

    def test_status(self):
        st = call("/api/status")
        self.assertEqual(st["platform"], {"win32": "windows", "darwin": "mac"}.get(sys.platform, "linux"))
        self.assertEqual(Path(st["data_dir"]), self.data)
        self.assertIn("claude", st["providers"])
        if sys.platform == "win32":
            self.assertTrue(st["pdftools"], "pypdf should be installed for the Windows tests")
            self.assertFalse(st["providers"]["grok"]["available"] and not st["providers"]["grok"]["installed"])
        rec = call("/api/tools")["parakeet"]
        self.assertEqual(rec["engine"], "whisper" if sys.platform == "win32" else "parakeet")

    def test_library_and_pdf(self):
        lib = call("/api/library")
        paths = [i["path"] for i in lib["items"]]
        self.assertTrue(any(p.endswith("Week 1 Supply.pdf") for p in paths), paths)
        pdf = next(p for p in paths if p.endswith("Week 1 Supply.pdf"))
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/pdf?path=" + urllib.parse.quote(pdf),
                                     headers={"X-SlideMate": "1"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertTrue(r.read().startswith(b"%PDF"))

    def test_not_recording(self):
        self.assertEqual(call("/api/lectures/active"), {"recording": False})

    def test_api_needs_header(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/status", timeout=10)
        self.assertEqual(e.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
