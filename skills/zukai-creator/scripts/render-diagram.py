"""Render a local SVG or Mermaid diagram at publication and half width."""
import argparse
import base64
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET


def run(command):
    result = subprocess.run(command, capture_output=True, timeout=45)
    if result.returncode:
        detail = (result.stderr or result.stdout).decode(errors="replace")
        raise ValueError(f"{command[0]} failed: {detail[:400]}")


def dimensions(svg, width):
    root = ET.parse(svg).getroot()
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("Expected an SVG with xmlns=http://www.w3.org/2000/svg")
    box = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    if len(box) != 4:
        raise ValueError("Expected viewBox='x y width height'")
    x, y, w, h = map(float, box)
    if not all(map(math.isfinite, (x, y, w, h))) or min(w, h) <= 0:
        raise ValueError("Invalid viewBox")
    if not 2 <= width <= 4096 or not 2 <= width * h / w <= 8192:
        raise ValueError("Choose a width giving 2–4096 × 2–8192 pixels")
    return width, round(width * h / w), width / w


def natural_width(svg):
    return math.ceil(float(re.split(r"[\s,]+", ET.parse(svg).getroot().get("viewBox").strip())[2]))


def mermaid_text(svg, scale):
    """Describe the displayed size of Mermaid's base text, which varies by version."""
    match = re.search(r"<style>#[\w-]+\{[^}]*font-size:([\d.]+)px", svg.read_text(encoding="utf-8"))
    return f", text {float(match[1]) * scale:.1f}px" if match else ""


def chrome():
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if shutil.which(name):
            return name
    raise ValueError("Chrome/Chromium not found. Open the SVG in an existing viewer.")


def screenshot(browser, work, image, target, width, height, across=1, down=1):
    # Render as an image (no SVG scripts). Scale the viewport past Chrome's minimum.
    scale = 1
    while width * scale < 500 or height * scale < 100:
        if scale >= 8:
            raise ValueError("Choose a larger preview width or split the diagram")
        scale *= 2
    page = work / "index.html"
    page.write_text(
        '<!doctype html><style>body{margin:0}img{display:block;margin:0 auto;'
        f'width:{across * 100}vw;height:{down * 100}vh}}</style>'
        f'<img src="data:image/svg+xml;base64,{image}">', encoding="utf-8")
    run([browser, "--headless", "--no-first-run", "--disable-background-networking",
         "--hide-scrollbars", f"--user-data-dir={work / 'profile'}",
         f"--window-size={width * scale},{height * scale}",
         f"--force-device-scale-factor={1 / scale}",
         f"--screenshot={target}", page.as_uri()])
    with target.open("rb") as stream:
        header = stream.read(24)
    if header[:8] != b"\x89PNG\r\n\x1a\n" or header[16:] != struct.pack(">II", width, height):
        raise ValueError(f"Unexpected PNG dimensions for {target.name}")


def render(source, width):
    dest = source.with_suffix(source.suffix + ".preview")
    with tempfile.TemporaryDirectory(dir=source.absolute().parent) as tmp:
        work = Path(tmp)
        svg = source
        if source.suffix.lower() == ".mmd":
            if not shutil.which("mmdc"):
                raise ValueError("mmdc not found. Use an existing Mermaid viewer.")
            svg = work / "diagram.svg"
            config = work / "puppeteer.json"
            config.write_text(json.dumps({"executablePath": shutil.which(chrome())}))
            run(["mmdc", "-p", str(config), "-i", str(source.absolute()), "-o", str(svg)])
        elif source.suffix.lower() != ".svg":
            raise ValueError("Expected .svg or .mmd")
        # Pages shrink Mermaid diagrams to fit but never enlarge them.
        limit = natural_width(svg) if svg != source else None
        w, h, scale = dimensions(svg, min(width, limit or width))
        image = base64.b64encode(svg.read_bytes()).decode("ascii")
        browser = chrome()
        sizes = []
        for name, page in (("full.png", width), ("small.png", width // 2)):
            if limit:
                # Keep the page width and show the diagram at its own size.
                a, b, shown = dimensions(svg, min(page, limit))
                size = page, max(b, 100)
                text = mermaid_text(svg, shown)
            else:
                a, b = (w, h) if name == "full.png" else (w // 2, h // 2)
                size = a, b
                shown, text = scale * a / w, ""
            screenshot(browser, work, image, work / name, *size, a / size[0], b / size[1])
            sizes.append(f"{dest}/{name} {size[0]}x{size[1]} (scale {shown:.2f}{text})")
        if dest.is_symlink():
            raise ValueError("Preview directory must not be a symlink")
        dest.mkdir(exist_ok=True)
        if svg != source:
            svg.replace(dest / "diagram.svg")
        for name in ("full.png", "small.png"):
            (work / name).replace(dest / name)
        print(f"{Path(browser).name}: " + ", ".join(sizes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    try:
        render(args.source, args.width)
    except (OSError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Render failed: {error}\n")
