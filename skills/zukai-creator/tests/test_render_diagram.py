"""Exercise the preview CLI. Browser integration runs when Chrome is available."""
from concurrent.futures import ThreadPoolExecutor
import http.server
import importlib.util
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/render-diagram.py"
SPEC = importlib.util.spec_from_file_location("render_diagram", SCRIPT)
renderer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renderer)

BROWSER = any(shutil.which(name) for name in (
    "google-chrome", "chromium", "chromium-browser", "msedge",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
))


def pixels(path):
    """Decode Chrome's 8-bit RGB or RGBA screenshot into rows of RGB tuples."""
    data, at, packed = path.read_bytes(), 8, b""
    while at < len(data):
        size, kind = struct.unpack(">I4s", data[at:at + 8])
        if kind == b"IHDR":
            width, height, _, color = struct.unpack(">IIBB", data[at + 8:at + 18])
        elif kind == b"IDAT":
            packed += data[at + 8:at + 8 + size]
        at += size + 12
    step = {2: 3, 6: 4}[color]
    raw, stride, before, rows = zlib.decompress(packed), width * step, bytes(width * step), []
    for start in range(0, height * (stride + 1), stride + 1):
        mode, line = raw[start], bytearray(raw[start + 1:start + 1 + stride])
        for i in range(stride):
            a, b, c = line[i - step] if i >= step else 0, before[i], before[i - step] if i >= step else 0
            p = a + b - c
            line[i] = (line[i] + (0, a, b, (a + b) // 2,
                                  min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2])[mode]) % 256
        rows.append([tuple(line[i:i + 3]) for i in range(0, stride, step)])
        before = line
    return rows


def render_all(folder, sources, width):
    """Render each source in its own folder, a few at a time, and return (path, result) pairs."""
    def one(item):
        path = Path(folder) / str(item[0]) / "diagram.svg"
        path.parent.mkdir()
        path.write_text(item[1], encoding="utf-8")
        return path, subprocess.run([sys.executable, str(SCRIPT), str(path), "--width", str(width)],
                                    capture_output=True, text=True)

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, enumerate(sources)))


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

    def test_mermaid_width_checked_before_export(self):
        self.source = self.source.with_suffix(".mmd")
        self.source.write_text("flowchart TD\nA --> B")
        result = self.invoke("--width", "4097", env={**os.environ, "PATH": ""})
        self.assertEqual(result.returncode, 1)
        self.assertIn("4096", result.stderr)
        self.assertFalse(self.source.with_suffix(".mmd.preview").exists())

    def test_text_threshold_before_rounding(self):
        self.assertIn("below 12px", renderer.describe_text(11.966, False))
        self.assertIn("at least 12px", renderer.describe_text(11.997, False))
        self.assertIn("not measured", renderer.describe_text(None, True))

    def test_size_limits(self):
        def size(box, width):
            self.source.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box}"/>')
            return renderer.dimensions(self.source, width)[:2]

        self.assertEqual(size("10 100", 800), (800, 8000))
        with self.assertRaisesRegex(ValueError, "8001px tall"):
            size("800 8001", 800)
        for box in ("1e308 1e308", "1e-300 1e300", "1e9 1e9", "inf 1", "nan 1"):
            with self.subTest(box=box), self.assertRaises(ValueError):
                size(box, 800)

    def test_other_encodings_are_explained(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2"/>'
        for encoding in ("utf-16", "shift_jis"):
            self.source.write_bytes(f'<?xml version="1.0" encoding="{encoding}"?>{svg}'.encode(encoding))
            with self.subTest(encoding=encoding):
                self.assertIn("UTF-8", self.invoke().stderr)

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_padded_images_center_the_diagram(self):
        self.source.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 400">'
                               '<style>rect{fill:#f00}@media(max-width:100px){rect{fill:#00f}}</style>'
                               '<rect width="40" height="400"/><text y="50" font-size="8">a</text></svg>')
        result = self.invoke("--width", "100")
        self.assertIn("smallest text 20.000px", result.stdout)
        self.assertIn("smallest text 10.000px", result.stdout)
        for name, left, right, bottom in (("full.png", 75, 175, 1000), ("small.png", 100, 150, 500)):
            rows = pixels(self.dest / name)
            with self.subTest(name=name):
                self.assertEqual(len(rows), bottom)
                for y in (2, bottom - 3):
                    self.assertEqual([rows[y][x] for x in (left - 2, left + 2, right - 3, right + 1)],
                                     [(255, 255, 255), (0, 0, 255), (0, 0, 255), (255, 255, 255)])

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_width_boundaries(self):
        self.assertEqual(self.invoke("--width", "1").returncode, 1)
        for width, full in ((2, (250, 50)), (499, (499, 250)), (500, (500, 250))):
            with self.subTest(width=width):
                result = self.invoke("--width", str(width))
                self.assertEqual(result.returncode, 0, result.stderr)
                rows = pixels(self.dest / "full.png")
                self.assertEqual((len(rows[0]), len(rows)), full)
                if width > 2:  # the blue rectangle ends at (204, 98) of the 400x200 view
                    x, y = round(width * 204 / 400), round(width * 98 / 400)
                    self.assertEqual([rows[y - 3][x - 3], rows[y - 3][x + 2], rows[y + 2][x - 3]],
                                     [(0, 0, 255), (255, 255, 255), (255, 255, 255)])

    def test_only_browser_failures_are_retried(self):
        def attempts(message, name):
            count = self.source.with_name("count")
            count.write_text("")
            tool = self.source.with_name(name)
            tool.write_text(f"#!/bin/sh\nprintf x >> '{count}'\ncat >&2 <<'END'\n{message}\nEND\nexit 1\n")
            tool.chmod(0o755)
            path = f"{tool.parent}{os.pathsep}{os.environ['PATH']}"
            with mock.patch.dict(os.environ, PATH=path), mock.patch.object(renderer.time, "sleep"), \
                    self.assertRaises((ValueError, renderer.BrowserError)) as caught:
                renderer.run([name])
            self.assertIn(message.splitlines()[0], str(caught.exception))
            return type(caught.exception), len(count.read_text())

        quoted = "Error: Parse error on line 2:\n...n1[Protocol error (x)]\n---^\n" + "    at Page.f (a.js:1)\n" * 40
        self.assertEqual(attempts(quoted, "mmdc"), (ValueError, 1))
        self.assertEqual(attempts("UnknownDiagramError: x\nProtocol error\nn1-->n2", "mmdc"), (ValueError, 1))
        self.assertEqual(attempts("[object Object]", "mmdc"), (renderer.BrowserError, 3))
        self.assertEqual(attempts("Failed to launch the browser process", "mmdc"), (renderer.BrowserError, 3))
        self.assertEqual(attempts("crashed", "chrome"), (renderer.BrowserError, 3))

    def test_timeout_stops_the_process(self):
        pid = self.source.with_name("pid")
        code = f"import os,time;open({str(pid)!r},'w').write(str(os.getpid()));time.sleep(60)"
        communicate = subprocess.Popen.communicate

        def short(process, input=None, timeout=None):
            return communicate(process, input, 2 if timeout == 45 else timeout)

        with mock.patch.object(subprocess.Popen, "communicate", short), \
                self.assertRaisesRegex(renderer.BrowserError, "timed out"):
            renderer.run_once([sys.executable, "-c", code])
        with self.assertRaises(ProcessLookupError):
            os.kill(int(pid.read_text()), 0)

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_smallest_visible_text_is_measured(self):
        cases = [
            ('<text y="50" font-size="24">a<tspan font-size="0.5em">b</tspan></text>', "12.000px, at least"),
            ('<g transform="scale(.5)"><text y="50" font-size="20">a</text></g>', "10.000px, below"),
            ('<style>text{font-size:1rem}</style><text y="50">a</text>', "16.000px, at least"),
            ('<text y="50" font-size="20">a</text><text y="50" font-size="5" display="none">b</text>',
             "20.000px, at least"),
            ('<foreignObject width="90" height="90"><p xmlns="http://www.w3.org/1999/xhtml" '
             'style="font-size:9px">a</p></foreignObject>', "9.000px, below"),
            ('<defs><text id="t" font-size="5">a</text></defs><use href="#t" y="9"/>', "not measured"),
            ('<g id="i"><text y="30" font-size="20">a</text></g><use href="#i" transform="scale(.4)"/>',
             "not measured"),
            ('<text y="50" font-size="20">a</text><g font-size="5"><text y="50" opacity="0">b</text>'
             '<text y="50" visibility="hidden">c</text><text y="50" fill="none">d</text><text y="900">e</text>'
             '<clipPath id="c"><text y="50">f</text></clipPath></g>', "20.000px, at least"),
            ('<style>text{font-size:20px}@media(max-width:500px){text{font-size:10px}}</style>'
             '<text y="50">a</text>', "10.000px, below"),
            ('<style>:root{font-size:8px}text{font-size:1rem}</style><text y="50">a</text>', "8.000px, below"),
            ('<text y="50" style="font-size:5vw">a</text>', "20.000px, at least"),
            ('<style>.a{font-size:8px}.A{font-size:30px}</style><text class="a" y="50">a</text>', "8.000px, below"),
            ('<text y="50" font-size="20">a</text><text y="50" font-size="5" fill="transparent">b</text>'
             '<text y="50" font-size="5" fill-opacity="0">c</text>',
             "20.000px, at least"),
            ('<g id="受付"><text y="30" font-size="20">a</text></g>'
             '<use href="#%E5%8F%97%E4%BB%98" transform="scale(.4)"/>', "not measured"),
            ('<style>body{display:none}</style><text y="50" font-size="20">a</text>', "20.000px, at least"),
            ('<meta xmlns="http://www.w3.org/1999/xhtml" http-equiv="refresh" content="0;url=../x.svg"/>'
             '<text y="50" font-size="20">a</text>', "20.000px, at least"),
            ('<script>document.body.textContent="x"</script><rect width="9" height="9"/>', "no text measured"),
        ]
        results = render_all(self.source.parent, [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200">{body}</svg>' for body, _ in cases], 400)
        for (body, expected), (_, result) in zip(cases, results):
            with self.subTest(body=body):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout.split("small.png")[0])

    @unittest.skipUnless(BROWSER and shutil.which("mmdc"), "Chrome and mmdc required")
    def test_mermaid_rendering_stays_offline(self):
        hits = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append(self.path)
                self.send_error(404)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        with socket.create_connection(server.server_address) as client:
            client.sendall(b"GET /control HTTP/1.0\r\n\r\n")
            while client.recv(4096):
                pass
        self.assertEqual(hits, ["/control"])
        self.source = self.source.with_suffix(".mmd")
        self.source.write_text(
            f'flowchart TD\nA["<img src=\'{url}/label\'>"] --> B\n'
            f'C@{{ img: "{url}/node", label: "c", w: 60, h: 60 }}\n')
        self.invoke("--width", "400")
        self.assertEqual(hits, ["/control"])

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
            self.assertIn(f"(scale {w / 400:.2f}, no text measured)", result.stdout)
            self.assertIn(f"(scale {w / 800:.2f}, no text measured)", result.stdout)
            for name, size in [("full.png", w), ("small.png", w // 2), ("notext.png", w // 2)]:
                png = (self.dest / name).read_bytes()
                self.assertEqual(struct.unpack(">II", png[16:24]), (size, size // 2))
        self.assertEqual(self.source.read_bytes(), original)
        self.assertEqual(set(self.source.parent.iterdir()), {self.source, self.dest})

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_flat_narrow_and_tall_diagrams(self):
        cases = [("800 40", 800, (800, 50), (400, 50)), ("400 200", 400, (400, 200), (250, 100)),
                 ("40 400", 100, (250, 1000), (250, 500)), ("9000 3", 800, (800, 50), (400, 50))]
        for box, width, full, small in cases:
            with self.subTest(box=box, width=width):
                self.source.write_text(
                    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {box}"/>', encoding="utf-8")
                result = self.invoke("--width", str(width))
                self.assertEqual(result.returncode, 0, result.stderr)
                for name, size in (("full.png", full), ("small.png", small), ("notext.png", small)):
                    png = (self.dest / name).read_bytes()
                    self.assertEqual(struct.unpack(">II", png[16:24]), size)
                    self.assertIn(f"{name} {size[0]}x{size[1]} ", result.stdout)

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_only_text_is_hidden(self):
        shapes = '<{0}rect x="9" y="9" width="150" height="80" fill="#fc0" stroke="#00f"/>'
        label = ('<foreignObject x="200" y="20" width="150" height="80"><div xmlns="http://www.w3.org/1999/xhtml" '
                 'style="height:60px;border:4px solid;color:#c00;background:#cfc">{}</div></foreignObject>')
        styled = ('<style>text,tspan{visibility:visible!important;fill:#f00!important}'
                  'rect:last-child{fill:#0f0}</style>')
        cases = [  # (drawing with text, the same drawing without it, namespace prefix, after the root)
            (shapes + '<text x="20" y="60" font-size="40">文字</text>', shapes, "", ""),
            (shapes + '<text x="20" y="60" font-size="40" style="visibility:visible!important;fill:red">a'
             '<tspan visibility="visible" style="visibility:visible!important">b</tspan></text>', shapes, "", ""),
            (styled + '<g><text x="200" y="60" font-size="40">a<tspan>b</tspan></text></g>' + shapes,
             styled + "<g/>" + shapes, "", ""),
            (shapes + '<{0}text x="20" y="60" font-size="40">a</{0}text>', shapes, "s:", "<!-- </s:svg> -->"),
            (shapes + label.format('<p style="margin:0;font-size:30px;color:#00f!important;'
                                   '-webkit-text-fill-color:#00f!important"><u>文字</u></p>'),
             shapes + label.format(""), "", ""),
            (shapes + '<defs><text id="t" font-size="40">a</text></defs><use href="#t" x="20" y="60"/>',
             shapes, "", ""),
        ]
        sources = []
        for drawing, bare, prefix, after in cases:
            colon = ":" + prefix[:-1] if prefix else ""
            sources += [f'<{prefix}svg xmlns{colon}="http://www.w3.org/2000/svg" viewBox="0 0 400 200">'
                        f"{body.replace('{0}', prefix)}</{prefix}svg>{after}" for body in (drawing, bare)]
        results = render_all(self.source.parent, sources, 800)
        for at, case in enumerate(cases):
            with self.subTest(drawing=case[0]):
                images = []
                for source, (path, result) in zip(sources[2 * at:2 * at + 2], results[2 * at:2 * at + 2]):
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("notext.png 400x200 (text hidden)", result.stdout)
                    self.assertEqual(path.read_text(encoding="utf-8"), source)
                    preview = path.with_suffix(".svg.preview")
                    images.append([pixels(preview / name) for name in ("small.png", "notext.png")])
                (small, notext), (expected, _) = images
                self.assertTrue(notext == expected, "shapes changed or text remains")
                self.assertTrue(small != notext, "the text was never drawn")

    def test_deep_nesting_is_explained(self):
        self.source.write_text('<svg xmlns="http://www.w3.org/2000/svg">' + "<g>" * 5000 + "</g>" * 5000 + "</svg>",
                               encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "nested too deeply"):
            renderer.without_text(self.source)

    @unittest.skipUnless(BROWSER, "Chrome or Chromium required")
    def test_failed_text_free_image_keeps_the_previous_set(self):
        self.assertEqual(self.invoke("--width", "800").returncode, 0)
        before = {path.name: path.read_bytes() for path in self.dest.iterdir()}
        self.assertEqual(set(before), {"full.png", "small.png", "notext.png"})
        draw = renderer.screenshot

        def fail(browser, work, image, target, *args):
            if target.name == "notext.png":
                raise renderer.BrowserError("x")
            return draw(browser, work, image, target, *args)

        with mock.patch.object(renderer, "screenshot", fail), self.assertRaises(renderer.BrowserError):
            renderer.render(self.source, 600)
        self.assertEqual({path.name: path.read_bytes() for path in self.dest.iterdir()}, before)

    def test_too_tall_says_what_to_do(self):
        self.source.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 700"/>')
        result = self.invoke("--width", "1280")
        self.assertEqual(result.returncode, 1)
        self.assertIn("8960px tall", result.stderr)
        self.assertIn("split the diagram", result.stderr)

    @unittest.skipUnless(BROWSER and shutil.which("mmdc"), "Chrome and mmdc required")
    def test_mermaid_export(self):
        self.source = self.source.with_suffix(".mmd")
        self.source.write_text("flowchart TD\nA --> B --> C")
        result = self.invoke("--width", "800")
        self.assertEqual(result.returncode, 0, result.stderr)
        # A narrow diagram keeps the page width instead of being enlarged.
        self.assertIn("full.png 800x", result.stdout)
        self.assertIn("small.png 400x", result.stdout)
        self.assertRegex(result.stdout, r"full\.png 800x\d+ \(scale 1\.0\d, smallest text [\d.]+px, at least 12px\)")  # never enlarged
        dest = self.source.with_suffix(".mmd.preview")
        for name in ("diagram.svg", "full.png", "small.png", "notext.png"):
            self.assertGreater((dest / name).stat().st_size, 0)
        result = self.invoke("--width", "4096")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("full.png 4096x", result.stdout)
