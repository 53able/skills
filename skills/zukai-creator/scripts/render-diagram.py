"""Render a local SVG or Mermaid diagram at publication and half width, and at half width without its text."""
import argparse
import base64
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import struct
import subprocess
import tempfile
import time
from xml.dom import minidom
import xml.etree.ElementTree as ET


MAX_WIDTH, MAX_HEIGHT = 4096, 8000
# Chrome needs a 500x100 viewport and shrinks its output to half at most.
MIN_IMAGE = 250, 50
MIN_TEXT = 12
EXIT_BROWSER = 4  # the browser failed, not the diagram
# Diagrams are untrusted, so send every request, loopback included, to a closed port.
OFFLINE = ["--proxy-server=127.0.0.1:9", "--proxy-bypass-list=<-loopback>"]
MMDC_BROWSER_ERROR = re.compile(
    r"^(Error: )?(Failed to launch|Protocol error|Connection closed|Attempted to use detached)"
    r"|^(TargetCloseError|ProtocolError|ConnectionClosedError|TimeoutError)\b|^\[object Object\]$", re.M)
# Hidden text keeps its place. HTML labels keep their boxes, and `color` may also paint borders.
HIDE_TEXT = {
    "text": "visibility:hidden!important",
    "foreignObject": "-webkit-text-fill-color:transparent!important;-webkit-text-stroke-color:transparent!important;"
                     "text-decoration:none!important;text-emphasis:none!important;text-shadow:none!important",
}
MEASURE = """
const bytes = Uint8Array.from(atob("@IMAGE@"), c => c.charCodeAt(0));
const source = new DOMParser().parseFromString(new TextDecoder().decode(bytes), "image/svg+xml");
for (const e of [...source.querySelectorAll("*")])
  if (/^(script|meta|link|base|i?frame|object|embed)$/i.test(e.localName)) e.remove();
const results = @SIZES@.map(([width, height]) => {
  // Like an image, the diagram is the root of a viewport of its displayed size.
  const frame = document.createElement("iframe");
  frame.sandbox = "allow-same-origin";
  frame.style.cssText = `border:0;width:${width}px;height:${height}px`;
  document.body.append(frame);
  const view = frame.contentWindow, page = frame.contentDocument;
  page.open(); page.write("<!doctype html>"); page.close();  // standards mode, like an SVG file
  const svg = page.importNode(source.documentElement, true);
  page.replaceChild(svg, page.documentElement);
  for (const [key, value] of [["max-width", "none"], ["width", `${width}px`], ["height", `${height}px`]])
    svg.style.setProperty(key, value, "important");
  let least = Infinity;
  const walker = page.createTreeWalker(svg, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const parent = walker.currentNode.parentElement, range = page.createRange();
    if (!walker.currentNode.data.trim()
        || parent.closest("title, desc, style, defs, symbol, clipPath, mask, pattern, marker")
        || !parent.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
    const style = view.getComputedStyle(parent), box = parent.closest("foreignObject");
    const clear = paint => /^(none|transparent)$|^rgba\\(.*, 0\\)$/.test(paint);
    if (!box && (clear(style.fill) || style.fillOpacity === "0")
        && (clear(style.stroke) || style.strokeOpacity === "0")) continue;
    range.selectNodeContents(walker.currentNode);
    if (![...range.getClientRects()].some(r => r.width && r.height
        && r.right > 0 && r.bottom > 0 && r.left < width && r.top < height)) continue;
    const m = (box || parent).getScreenCTM();
    least = Math.min(least, parseFloat(style.fontSize) * Math.min(Math.hypot(m.a, m.b), Math.hypot(m.c, m.d)));
  }
  // Copies made by <use>, patterns and markers have no measurable text nodes.
  const copied = !!svg.querySelector("pattern text, marker text") || [...svg.querySelectorAll("use")].some(use => {
    let id = (use.getAttribute("href") || use.getAttribute("xlink:href") || "").slice(1);
    try { id = decodeURIComponent(id); } catch {}
    const target = id && svg.querySelector(`[id="${CSS.escape(id)}"]`);
    return target && (target.matches("text") || target.querySelector("text"));
  });
  return `${least === Infinity ? "none" : least.toFixed(4)}:${copied}`;
});
document.body.textContent = `@NONCE@=${results.join(",")}=`;
"""


class BrowserError(Exception):
    """The browser failed for a reason other than the diagram."""


def run(command):
    """Run a command that needs the browser, trying again when the browser breaks down."""
    for attempt in range(3):
        try:
            return run_once(command)
        except BrowserError:
            if attempt == 2:
                raise
            time.sleep(1 + attempt)


def run_once(command):
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            out, err = process.communicate(timeout=45)
        except subprocess.TimeoutExpired as error:
            # Let mmdc close the browser it started before killing it.
            process.terminate()
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            raise BrowserError(f"{command[0]} timed out") from error
    if process.returncode:
        detail = (err or out).decode(errors="replace").replace(str(Path.home()), "~")
        if command[0] == "mmdc":
            # Match only whole error lines, because mmdc also quotes the diagram.
            broken = "UnknownDiagramError" not in detail and MMDC_BROWSER_ERROR.search(detail)
            detail = re.sub(r"(?m)^(\s+at |Parser\.).*\n?", "", detail).strip()[:400]
        else:
            broken = True
            detail = detail.strip()[-400:]  # the cause follows start-up noise
        raise (BrowserError if broken else ValueError)(
            f"{command[0]} failed ({process.returncode}): {detail}")
    return out.decode("utf-8", errors="replace")


def view_box(svg):
    root = ET.parse(svg).getroot()
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("Expected an SVG with xmlns=http://www.w3.org/2000/svg")
    box = re.split(r"[\s,]+", root.get("viewBox", "").strip())
    if len(box) != 4:
        raise ValueError("Expected viewBox='x y width height'")
    x, y, w, h = map(float, box)
    # Browsers misplace shapes at very large coordinates. NaN fails this check too.
    if not all(abs(value) <= 1e6 for value in (x, y, w, h)) or min(w, h) < 1e-3:
        raise ValueError("Use a viewBox with a positive size and values up to 1000000")
    return w, h


def dimensions(svg, width):
    w, h = view_box(svg)
    height = max(1, round(width * h / w))
    if height > MAX_HEIGHT:
        raise ValueError(f"The diagram would be {height}px tall at {width}px wide (limit {MAX_HEIGHT}px). "
                         "Lower the width or split the diagram")
    return width, height, width / w


def chrome():
    for name in ("google-chrome", "chromium", "chromium-browser", "msedge",
                 "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"):
        if shutil.which(name):
            return name
    raise ValueError("Chrome/Chromium not found. Open the SVG in an existing viewer.")


def headless(browser, work, page, *options):
    return run([browser, "--headless", "--no-first-run", "--disable-background-networking",
                *OFFLINE, "--hide-scrollbars", f"--user-data-dir={work / 'profile'}",
                *options, page.as_uri()])


def smallest_texts(browser, work, image, sizes):
    """Return (smallest visible text size or None, whether copied text was skipped) for each size."""
    nonce = secrets.token_hex(16)
    page = work / "measure.html"
    script = MEASURE
    for key, value in (("IMAGE", image), ("SIZES", json.dumps(sizes)), ("NONCE", nonce)):
        script = script.replace(f"@{key}@", value)
    # Only the nonce script runs: the policy and the sandbox block the diagram's scripts and loads.
    page.write_text(
        '<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
        f"content=\"default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-{nonce}'\">"
        f'<body><script nonce="{nonce}">{script}</script>', encoding="utf-8")
    match = re.search(nonce + r"=([\w.:,]+)=", headless(browser, work, page, "--dump-dom"))
    if not match:
        raise BrowserError("Could not measure the text size")
    results = [item.split(":") for item in match[1].split(",")]
    return [(None if size == "none" else float(size), copied == "true") for size, copied in results]


def describe_text(size, copied):
    if size is None:
        text = "no text measured"
    else:
        # Tolerate the rounding of browser transforms, not a visible shortfall.
        verdict = "below" if size < MIN_TEXT - 0.01 else "at least"
        text = f"smallest text {size:.3f}px, {verdict} {MIN_TEXT}px"
    return text + (", text copied by use/pattern/marker not measured" if copied else "")


def without_text(svg):
    """Return a copy of the SVG that draws everything but its text."""
    # Inline !important styles beat the diagram's own rules without adding elements that could shift them.
    try:
        with minidom.parse(str(svg)) as document:
            for name, hide in HIDE_TEXT.items():
                for box in document.getElementsByTagNameNS("*", name):
                    for element in (box, *box.getElementsByTagName("*")):
                        element.setAttribute("style", f"{element.getAttribute('style')};{hide}")
            return document.toxml().encode("utf-8")
    except RecursionError:  # minidom walks the tree recursively
        raise ValueError("The diagram is nested too deeply. Use fewer nested groups") from None


def screenshot(browser, work, image, target, page_width, drawn):
    """Draw the diagram at its size, centered on the page, and return the image size."""
    # Render as an image (no SVG scripts), padding what Chrome cannot make small enough.
    width, height = max(page_width, MIN_IMAGE[0]), max(drawn[1], MIN_IMAGE[1])
    scale = 1 if width >= 500 and height >= 100 else 2
    page = work / "index.html"
    page.write_text(
        # Scale the finished layout, so that media queries see the displayed size.
        '<!doctype html><style>body{margin:0;overflow:hidden}img{display:block;margin:0 auto;'
        f'width:{drawn[0]}px;height:{drawn[1]}px;transform:scale({scale});transform-origin:top}}</style>'
        f'<img src="data:image/svg+xml;base64,{image}">', encoding="utf-8")
    headless(browser, work, page, f"--window-size={width * scale},{height * scale}",
             f"--force-device-scale-factor={1 / scale}", f"--screenshot={target}")
    with target.open("rb") as stream:
        header = stream.read(24)
    if header[:8] != b"\x89PNG\r\n\x1a\n" or header[16:] != struct.pack(">II", width, height):
        raise ValueError(f"Unexpected PNG dimensions for {target.name}")
    return width, height


def render(source, width):
    # Bound the page itself before Mermaid caps the diagram at its natural width.
    if not 2 <= width <= MAX_WIDTH:
        raise ValueError(f"Choose a publication width of 2–{MAX_WIDTH} pixels")
    dest = source.with_suffix(source.suffix + ".preview")
    with tempfile.TemporaryDirectory(dir=source.absolute().parent) as tmp:
        work = Path(tmp)
        svg = source
        if source.suffix.lower() == ".mmd":
            if not shutil.which("mmdc"):
                raise ValueError("mmdc not found. Use an existing Mermaid viewer.")
            svg = work / "diagram.svg"
            config = work / "puppeteer.json"
            config.write_text(json.dumps(
                {"executablePath": shutil.which(chrome()), "args": OFFLINE}))
            run(["mmdc", "-p", str(config), "-i", str(source.absolute()), "-o", str(svg)])
        elif source.suffix.lower() != ".svg":
            raise ValueError("Expected .svg or .mmd")
        declared = re.match(rb"""\s*<\?xml[^>]*encoding=['"]([^'"]+)""", svg.read_bytes().lstrip(b"\xef\xbb\xbf"))
        if svg.read_bytes()[:2] in (b"\xff\xfe", b"\xfe\xff") or (
                declared and declared[1].lower() not in (b"utf-8", b"us-ascii")):
            raise ValueError("Save the SVG as UTF-8")
        # Pages shrink Mermaid diagrams to fit but never enlarge them.
        limit = math.ceil(view_box(svg)[0]) if svg != source else width
        views = [(name, page, dimensions(svg, min(page, limit)))
                 for name, page in (("full.png", width), ("small.png", width // 2))]
        image = base64.b64encode(svg.read_bytes()).decode("ascii")
        browser = chrome()
        sizes = []
        w, h = view_box(svg)
        texts = smallest_texts(browser, work, image, [(size[0], size[0] * h / w) for _, _, size in views])
        for (name, page, (*drawn, scale)), measured in zip(views, texts):
            text = describe_text(*measured)
            size = screenshot(browser, work, image, work / name, page, drawn)
            sizes.append(f"{dest}/{name} {size[0]}x{size[1]} (scale {scale:.2f}, {text})")
        # The last view is the half width one.
        hidden = base64.b64encode(without_text(svg)).decode("ascii")
        size = screenshot(browser, work, hidden, work / "notext.png", page, drawn)
        sizes.append(f"{dest}/notext.png {size[0]}x{size[1]} (text hidden)")
        if dest.is_symlink():
            raise ValueError("Preview directory must not be a symlink")
        dest.mkdir(exist_ok=True)
        if svg != source:
            svg.replace(dest / "diagram.svg")
        for name in ("full.png", "small.png", "notext.png"):
            (work / name).replace(dest / name)
        print(f"{Path(browser).name}: " + ", ".join(sizes))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--width", type=int, default=1280)
    args = parser.parse_args()
    try:
        render(args.source, args.width)
    except BrowserError as error:
        parser.exit(EXIT_BROWSER, f"Browser failed: {error}\n")
    except (OSError, ValueError, ET.ParseError) as error:
        parser.exit(1, f"Render failed: {error}\n")
