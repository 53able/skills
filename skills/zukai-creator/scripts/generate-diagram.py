"""Draw and review a diagram with small, tool-less `claude` CLI calls."""
import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


SKILL_DIR = Path(__file__).resolve().parents[1]
RENDERER = Path(__file__).with_name("render-diagram.py")
RULES_END = "## 描画と納品"
MAX_CALLS = 4
USAGE_KEYS = ("input_tokens", "cache_creation_input_tokens",
              "cache_read_input_tokens", "output_tokens")

DRAW = """
外部の実行プログラムが保存・描画し、次の呼び出しで画像を検品する。ツールは使えない。
一度図を返した後の描き直しでは TEXT を使わない。
図が不要、または答えがないと描けない質問があるなら、最初の行に TEXT とだけ書き、次の行から利用者への完成回答を書く。
図なら最初の行に SVG 800 または MMD 800 のように形式と掲載幅(px)を書き、次の行から完全なソースだけを返す。コードフェンスと説明は不要。自己完結する静的な図を簡潔に書く。
"""

REVIEW = """
描画済みの図を検品して納品する。ツールは使えない。2枚の画像は掲載幅と半幅。
入力と照合し、条件・例外の欠落、根拠のない因果・数量・優劣、矢印の向き、文字切れや重なりを確認する。
依頼の結論を支える根拠がないなど、直しても納品できない場合は最初の行に INCOMPLETE とだけ書き、理由を書く。根拠がないことを図に明示できていれば納品できる。
修正が必要なら最初の行に SVG 800 のように形式と掲載幅を書き、次の行から修正版の完全なソースだけを返す。
問題がなければ最初の行に TEXT とだけ書き、次の行から利用者への簡潔な回答を書く。ファイル名、図が答える問い、型の理由、読み方、代替テキスト、意味の照合と描画確認の方法・両サイズ、根拠不足や必要な追加情報を伝える。確認していないことは確認済みと書かない。
"""


SVG_NS = "{http://www.w3.org/2000/svg}"
SVG_ELEMENTS = set("""
    svg g defs title desc style rect circle ellipse line polyline polygon path
    text tspan textPath marker symbol use linearGradient radialGradient stop
    pattern clipPath mask filter feBlend feColorMatrix feComponentTransfer
    feComposite feDropShadow feFlood feFuncA feFuncB feFuncG feFuncR
    feGaussianBlur feMerge feMergeNode feMorphology feOffset
""".split())
MERMAID_ACTIVE = re.compile(
    r"^\s*(click|callback|links?)\s|<(script|img|iframe|object|embed|link|style|svg|a|video|audio)\b"
    r"|!\[|@\{[^}]*\bimg\s*:|themeCSS|url\(\s*['\"]?https?:", re.I | re.M)

NO_MERMAID = ("この環境では Mermaid を描画できないので SVG を使う。"
              "ただし利用者が Mermaid を指定している場合は、最初の行に INCOMPLETE とだけ書き、理由を書く。\n")


class Failure(Exception):
    pass


def require_browser():
    """Fail before spending a model call when nothing can render the diagram."""
    spec = importlib.util.spec_from_file_location("render_diagram", RENDERER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.chrome()


def rules():
    """Return the drawing rules of SKILL.md, without frontmatter and delivery steps."""
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    body = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    head, marker, _ = body.partition("\n" + RULES_END + "\n")
    if not marker:
        raise Failure(f"SKILL.md has no '{RULES_END}' heading")
    return head.strip() + "\n"


def call(cwd, model, system, prompt, usage, images=()):
    """Run one isolated, tool-less model call and record its token usage."""
    content = [{"type": "text", "text": prompt}]
    for image in images:
        data = base64.b64encode(image.read_bytes()).decode("ascii")
        content.append({"type": "image", "source": {
            "type": "base64", "media_type": "image/png", "data": data}})
    command = [shutil.which("claude") or "claude", "-p", "--model", model, "--safe-mode", "--tools", "",
               "--no-session-persistence", "--verbose", "--permission-mode", "dontAsk",
               "--input-format", "stream-json", "--output-format", "stream-json",
               "--system-prompt", system]
    request = json.dumps({"type": "user", "message": {"role": "user", "content": content}})
    env = {key: value for key, value in os.environ.items() if key != "CLAUDECODE"}
    process = subprocess.run(command, input=request + "\n", cwd=cwd, env=env,
                             capture_output=True, text=True, encoding="utf-8", timeout=300)
    result = None
    for line in process.stdout.splitlines():
        if line.startswith("{"):
            event = json.loads(line)
            if event.get("type") == "result":
                result = event
    if result is None:
        raise Failure(f"claude returned no result: {process.stderr[:400]}")
    usage.append({key: result.get("usage", {}).get(key, 0) for key in USAGE_KEYS})
    if result.get("is_error") or result.get("subtype") != "success":
        raise Failure(f"claude failed: {str(result.get('result') or result.get('subtype'))[:400]}")
    return result.get("result", "")


def parse(answer):
    """Split a reply into (kind, width, body)."""
    first, _, body = answer.strip().partition("\n")
    first, body = first.strip(), body.strip()
    if first in ("TEXT", "INCOMPLETE") and body:
        return first.lower(), None, body
    match = re.fullmatch(r"(SVG|MMD) (\d+)", first)
    if not match:
        raise ValueError("最初の行は TEXT、INCOMPLETE、SVG 幅、MMD 幅 のいずれかにする")
    body = re.sub(r"\A```\w*\n|\n```\Z", "", body)
    return match[1].lower(), int(match[2]), body + "\n"


def check_source(kind, source):
    """Require accessible text and reject scripts and external references."""
    if kind == "mmd":
        if "accTitle" not in source or "accDescr" not in source:
            raise ValueError("accTitle と accDescr が必要")
        if MERMAID_ACTIVE.search(source):
            raise ValueError("リンク、画像、HTML要素、外部参照の構文は使わない")
        return
    if re.search(r"(?i)<!DOCTYPE|<\?xml-stylesheet", source):
        raise ValueError("DOCTYPE と外部スタイルシートは使わない")
    root = ET.fromstring(source)
    for name in ("title", "desc"):
        if root.find(SVG_NS + name) is None:
            raise ValueError(f"SVG直下に <{name}> と xmlns が必要")
    for element in root.iter():
        name = element.tag.removeprefix(SVG_NS)
        if name not in SVG_ELEMENTS:
            raise ValueError(f"静的な図に使えない要素: {name}")
        if name == "style":
            check_css("".join(element.itertext()))
        for key, value in element.attrib.items():
            key = key.split("}")[-1].lower()
            if key.startswith("on") or key == "base" or (key == "href" and not value.startswith("#")):
                raise ValueError("イベント属性と外部参照は使わない")
            # Accessible names are plain text, not CSS.
            if not key.startswith("aria-"):
                check_css(value)


def check_css(text):
    """Allow only references to elements of the same document."""
    text = re.sub(r"""url\(\s*(['"]?)#[^'")]*\1\s*\)""", "", text)
    if re.search(r"(?i)(url|image|image-set|src)\(|@import|\\", text):
        raise ValueError("CSS の外部参照とエスケープは使わない")


def render(path, width):
    process = subprocess.run(
        [sys.executable, str(RENDERER), str(path), "--width", str(width)],
        capture_output=True, text=True, timeout=150)
    if process.returncode:
        raise ValueError(process.stderr.strip()[:400])
    return process.stdout.strip()


def publish(source, out):
    """Copy the latest source and its preview into the output directory."""
    for old in ("diagram.svg", "diagram.mmd"):
        if old != source.name:
            (out / old).unlink(missing_ok=True)
    shutil.copy2(source, out / source.name)
    preview = source.with_suffix(source.suffix + ".preview")
    if preview.is_dir():
        shutil.copytree(preview, out / preview.name, dirs_exist_ok=True)


def generate(request, out, model, usage):
    """Return the final answer; raise Failure when no reviewed result exists."""
    draw_system, review_system = rules() + DRAW, rules() + REVIEW
    if not shutil.which("mmdc"):
        draw_system += NO_MERMAID
        review_system += NO_MERMAID
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = None    # newest source received
        drawn = False    # a diagram was attempted, so TEXT no longer means "not needed"
        broken = ""      # newest unusable source and why it failed
        pending = None   # newest rendered (source, render summary, body)
        reviewing = False  # whether `answer` comes from a call that saw `pending`
        problem = ""
        try:
            answer = call(work, model, draw_system, request, usage)
            for used in range(1, MAX_CALLS + 1):
                redraw = None
                try:
                    kind, width, body = parse(answer)
                except ValueError as error:
                    problem = str(error)
                    if not reviewing:
                        redraw = problem
                        if re.search(r"<svg|accTitle|\b(SVG|MMD) \d", answer):
                            drawn = True
                            broken = f"{problem}\n{answer}"
                else:
                    if kind == "incomplete":
                        raise Failure(f"納品できないと判定: {body}")
                    if kind == "text":
                        if reviewing:
                            publish(pending[0], out)
                            return body
                        if not drawn:
                            return body
                        redraw = problem = "TEXT ではなく直した図の全体を返す"
                    else:
                        # A directory per round keeps each source with its own preview.
                        drawn = True
                        source = work / str(used) / f"diagram.{kind}"
                        source.parent.mkdir()
                        source.write_text(body, encoding="utf-8")
                        try:
                            check_source(kind, body)
                            pending = (source, render(source, width), body)
                            problem = "検品を終える前に呼び出し回数の上限に達した"
                        except (ValueError, ET.ParseError) as error:
                            redraw = problem = str(error)
                            broken = f"{problem}\n{body}"
                if used == MAX_CALLS:
                    break
                if redraw:
                    reviewing = False
                    answer = call(work, model, draw_system,
                                  f"{request}\n\n前回の出力は使えなかった。理由: {redraw}\n"
                                  f"前回の出力:\n{broken or answer}\n直した全体を返す。", usage)
                    continue
                rendered, summary, rendered_body = pending
                note = f"\n前回の回答は使えなかった。理由: {problem}" if reviewing else ""
                preview = rendered.with_suffix(rendered.suffix + ".preview")
                reviewing = True
                answer = call(
                    work, model, review_system,
                    f"{request}\n\n納品ファイル: {rendered.name}\n描画結果: {summary}\n"
                    f"図のソース:\n{rendered_body}{note}",
                    usage, [preview / "full.png", preview / "small.png"])
            raise Failure(problem)
        except Exception:
            # Keep what exists for inspection; the non-zero exit marks it as unreviewed.
            if pending or source:
                publish(pending[0] if pending else source, out)
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path, help="依頼と本文を書いたUTF-8のテキストファイル")
    parser.add_argument("attachments", type=Path, nargs="*", help="添付資料（UTF-8のテキスト）")
    parser.add_argument("--out", type=Path, default=Path("diagram-output"),
                        help="存在しないか空の出力先")
    parser.add_argument("--model", default="opus")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    usage = []
    try:
        if not shutil.which("claude"):
            raise Failure("claude CLI が見つかりません。SKILL.md の通常の手順を使ってください")
        request = args.request.read_text(encoding="utf-8")
        for path in args.attachments:
            request += f"\n\n添付資料 {path.name}\n{path.read_text(encoding='utf-8')}"
        if args.out.is_symlink() or (args.out.exists() and any(args.out.iterdir())):
            raise Failure(f"出力先が空ではありません。別の --out を指定してください: {args.out}")
        require_browser()
        args.out.mkdir(parents=True, exist_ok=True)
        answer = generate(request, args.out, args.model, usage)
        (args.out / "answer.md").write_text(answer + "\n", encoding="utf-8")
        print(answer)
        status = 0
    except (Failure, OSError, ValueError, subprocess.TimeoutExpired) as error:
        if isinstance(error, UnicodeError):
            error = "依頼と添付はUTF-8のテキストにしてください"
        print(f"未完成: {error}", file=sys.stderr)
        if usage and any(args.out.glob("diagram.*")) and not (args.out / "answer.md").exists():
            print(f"{args.out} の図は検品に合格していません。再実行には別の --out を指定してください",
                  file=sys.stderr)
        status = 1
    if usage:
        total = sum(sum(item.values()) for item in usage)
        (args.out / "usage.json").write_text(
            json.dumps({"calls": usage, "total_tokens": total}, indent=2), encoding="utf-8")
        print(f"子の呼び出し {len(usage)}回 / {total}トークン", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
