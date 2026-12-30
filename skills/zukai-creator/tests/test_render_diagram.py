"""Exercise the preview CLI. Browser integration runs when Chrome is available."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/render-diagram.py"
BROWSER = any(shutil.which(name) for name in (
    "google-chrome", "chromium", "chromium-browser", "msedge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
))


class RenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "説明 図.svg"
        self.source.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-4, 2, 400, 200">'
            '<rect width="200" height="100" fill="blue"/></svg>', encoding="utf-8")
        self.dest = self.source.with_suffix(".svg.preview")

    def invoke(self, *args, **kwargs):
        return subprocess.run([sys.executable, str(SCRIPT), str(self.source), *args],
                              capture_output=True, text=True, **kwargs)

    def test_invalid_xml_and_viewbox(self):
        for content in ['<svg', '<svg/>', *[
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{box}"/>'
            for box in ("", "0 0 0 1", "0 0 nan 1", "0 0 20 -2", "0 0 1 999")
        ]]:
            with self.subTest(content=content):
                self.source.write_text(content)
                self.assertNotEqual(self.invoke().returncode, 0)
                self.assertFalse(self.dest.exists())

    def test_no_mermaid_cli(self):
        self.source = self.source.with_suffix(".mmd")
        self.source.write_text("flowchart LR\nA --> B")
        result = self.invoke(env={**os.environ, "PATH": ""})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mmdc", result.stderr)
        self.assertFalse(self.source.with_suffix(".mmd.preview").exists())

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_both_sizes_and_rerender(self):
        original = self.source.read_bytes()
        for w in (800, 700):
            result = self.invoke("--width", str(w))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"(scale {w / 400:.2f})", result.stdout)
            self.assertIn(f"(scale {w / 800:.2f})", result.stdout)
            for name, size in [("full.png", w), ("small.png", w // 2)]:
                png = (self.dest / name).read_bytes()
                self.assertEqual(struct.unpack(">II", png[16:24]), (size, size // 2))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(set(self.source.parent.iterdir()), {self.source, self.dest})

    @unittest.skipUnless(BROWSER and shutil.which("mmdc"), "Chrome and mmdc required")
    def test_mermaid_export(self):
        self.source = self.source.with_suffix(".mmd")
        self.source.write_text("flowchart TD\nA --> B --> C")
        result = self.invoke("--width", "800")
        self.assertEqual(result.returncode, 0, result.stderr)
        # A narrow diagram keeps the page width instead of being enlarged.
        self.assertIn("full.png 800x", result.stdout)
        self.assertIn("small.png 400x", result.stdout)
        self.assertRegex(result.stdout, r"full\.png 800x\d+ \(scale 1\.0\d, text [\d.]+px\)")  # never enlarged
        dest = self.source.with_suffix(".mmd.preview")
        for name in ("diagram.svg", "full.png", "small.png"):
            self.assertGreater((dest / name).stat().st_size, 0)
