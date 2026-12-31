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
EXIT_INCOMPLETE = 1
EXIT_NEEDS_INPUT = 3  # argparse uses 2
EXIT_BROWSER = 4  # from the renderer: the browser failed, not the diagram
DRAW_STATUSES = ("NO_DIAGRAM", "NEEDS_INPUT", "INCOMPLETE")
REVIEW_STATUSES = ("APPROVED", "INCOMPLETE")
USAGE_KEYS = {"input_tokens": "inputTokens", "cache_creation_input_tokens": "cacheCreationInputTokens",
              "cache_read_input_tokens": "cacheReadInputTokens", "output_tokens": "outputTokens"}

DRAW = """
外部の実行プログラムが保存・描画し、次の呼び出しで画像を検品する。ツールは使えない。
最初の行で次のどれかを示す。
図が不要なら NO_DIAGRAM とだけ書き、次の行から利用者への完成回答を書く。一度図を返した後の描き直しでは使わない。
答えがないと描けない質問があるなら NEEDS_INPUT とだけ書き、次の行から質問を書く。
図なら SVG 800 または MMD 800 のように形式と掲載幅(px)を書き、次の行から完全なソースだけを返す。コードフェンスと説明は不要。自己完結する静的な図を簡潔に書く。
"""

REVIEW = """
描画済みの図を検品して納品する。ツールは使えない。3枚の画像は順に、掲載幅、半幅、半幅で文字を隠したもの（250×50pxに満たない分は余白）。
入力と照合し、起点から終わりまでの段階と条件・例外の欠落、根拠のない因果・数量・優劣、矢印の向き、言い換えで条件の範囲が変わっていないか、文字切れや重なりを確認する。描画結果の scale は縮小率、smallest text は図中で実際に表示される最小の文字サイズ。掲載幅（full.png）で `below 12px` なら直す。`not measured` の文字は画像で確認する。利用者指定の Mermaid で設定を変えても直せない小さい文字は、画像で読めれば回答に明記して納品できる。Mermaid で幅が足りなければ、利用者が形式を指定していない限り SVG で描き直す。図中の説明（desc、accDescr）に起点・分岐の条件・例外がなければ直す。
文字を隠した画像で、問いへの答えの核（違い・変化・重なり・包含・分かれ目）が見えるか確かめる。同じ形の箱の列にしか見えず、構図で表せる内容なら、構図を選び直して描き直す。経路が答えの図は分かれ目・合流・終点が追えればよい。Mermaid で線ラベルの跡が途切れて見えるのは断線ではない。頼まれて描く列挙の最小図、表、関係の根拠がない併記は対象外。構図を理由に描き直すのは答えの核が見えないときだけで、好みや見栄えでは描き直さない。
依頼の結論を支える根拠がないなど、直しても納品できない場合は最初の行に INCOMPLETE とだけ書き、理由を書く。根拠がないことを図に明示できていれば納品できる。
修正が必要なら最初の行に SVG 800 または MMD 800（Mermaid）のように形式と掲載幅を書き、次の行から修正版の完全なソースだけを返す。
問題がなければ最初の行に APPROVED とだけ書き、次の行から利用者への簡潔な回答を書く。利用者は下書きも検品も見ていないので、修正の有無には触れず、図を作成した報告として書く。図が答える問い、構図の理由と読み方（合わせて2文まで）、図から省いた内容、根拠不足や必要な追加情報を短く伝え、同じ内容を繰り返さず、残る課題は1項目1文にする。ファイル名、代替テキスト（図の desc、accDescr をそのまま使う）、描画と照合の確認方法、表示幅、最小文字の大きさ、人や掲載先では未確認であることは、実行プログラムが回答の末尾に付けるので書かない。人が確認したと読める「目視」は使わず、確認していないことは確認済みと書かない。条件の境界や重なりなど、結論が変わるのに入力に定めのない場合の扱いは、推測で決めず未定義と書く。
依頼の主張を支える根拠が足りない場合は、何がそろえば示せるかも書く。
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
    r"|!\[|@\{[\s\S]*?\bimg['\"]?\s*:|themeCSS|url\(\s*['\"]?(https?:|file:|//)"
    r"|\\u([0-9a-f]{4}|\{)|\\x[0-9a-f]{2}", re.I | re.M)
EXPORT_ACTIVE = set("""
    a script img input button form iframe object embed link base meta video audio source feimage
""".split())
CSS_ATTRIBUTES = set("""
    style fill stroke filter mask clip-path marker marker-start marker-mid marker-end cursor
""".split())

NO_MERMAID = ("この環境では Mermaid を描画できないので SVG を使う。"
              "ただし利用者が Mermaid を指定している場合は、最初の行に INCOMPLETE とだけ書き、理由を書く。\n")


class Failure(Exception):
    pass


class NeedsInput(Exception):
    """The model needs an answer from the user before it can draw."""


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
    env["CLAUDE_CODE_DISABLE_TERMINAL_TITLE"] = "1"  # titles cost an extra model call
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
    # modelUsage also covers the calls that the CLI makes to other models.
    models = result.get("modelUsage") or {"": result.get("usage", {})}
    usage.append({key: sum(item.get(key, item.get(camel, 0)) for item in models.values())
                  for key, camel in USAGE_KEYS.items()})
    if result.get("is_error") or result.get("subtype") != "success":
        raise Failure(f"claude failed: {printable(str(result.get('result') or result.get('subtype')))[:400]}")
    return printable(result.get("result", ""))


def parse(answer, statuses):
    """Split a reply into (kind, width, body), accepting only this stage's statuses."""
    first, _, body = answer.strip().partition("\n")
    first, body = first.strip(), body.strip()
    if first in statuses and body:
        return first.lower(), None, body
    match = re.fullmatch(r"(SVG|MMD|MERMAID) (\d+)", first)
    if not match:
        raise ValueError(f"最初の行は {'、'.join(statuses)}、SVG 幅、MMD 幅 のいずれかにし、次の行から本文を書く")
    body = re.sub(r"\A```\w*\n|\n```\Z", "", body)
    body = re.sub(r"\A<\?xml\s[^>]*\?>\s*", "", body)  # the file is always UTF-8
    return "svg" if match[1] == "SVG" else "mmd", int(match[2]), body + "\n"


def check_source(kind, source):
    """Require accessible text and reject scripts and external references."""
    if kind == "mmd":
        if "accTitle" not in source or "accDescr" not in source:
            raise ValueError("accTitle と accDescr が必要")
        if MERMAID_ACTIVE.search(source):
            raise ValueError("リンク、画像、HTML要素、外部参照の構文は使わない")
        return
    # An encoding declaration could make the browser read other markup than checked here.
    if re.search(r"(?i)<!DOCTYPE|<\?", source):
        raise ValueError("XML宣言、処理命令、DOCTYPE は使わない")
    root = ET.fromstring(source)
    for name in ("title", "desc"):
        if root.find(SVG_NS + name) is None:
            raise ValueError(f"SVG直下に <{name}> と xmlns が必要")
    for element in root.iter():
        name = element.tag.removeprefix(SVG_NS)
        if name not in SVG_ELEMENTS:
            raise ValueError(f"静的な図に使えない要素: {name}")
        if name == "style":
            # Browsers ignore child elements here, so they could split a forbidden keyword.
            if len(element):
                raise ValueError("style に子要素は使わない")
            check_css(element.text or "")
        for key, value in element.attrib.items():
            key = key.split("}")[-1].lower()
            if key.startswith("on") or key == "base" or (key == "href" and not value.startswith("#")):
                raise ValueError("イベント属性と外部参照は使わない")
            # Accessible names are plain text, not CSS.
            if not key.startswith("aria-"):
                check_css(value)


def check_export(path):
    """Reject exported Mermaid that would load or link to anything when opened."""
    for element in ET.parse(path).iter():
        name = element.tag.split("}")[-1].lower()
        if name in EXPORT_ACTIVE:
            raise ValueError(f"Mermaid の図に使えない要素: {name}")
        if name == "style":
            # Mermaid embeds its fonts and the codes of its icons.
            check_css(re.sub(r'url\("?data:font/[\w.+-]+;base64,[\w+/=]*"?\)|"\\([0-9a-f]{1,6} ?|[^\w\s"\\])"', "",
                             "".join(element.itertext())))
        if name == "image" and not any(key.split("}")[-1] == "href" for key in element.attrib):
            raise ValueError("Mermaid の図に画像ファイルは使わない")
        for key, value in element.attrib.items():
            key = key.split("}")[-1].lower()
            if key.startswith("on") or (key in ("href", "src", "srcset", "background")
                                        and not value.startswith(("#", "data:image/"))):
                raise ValueError("Mermaid の図にイベント属性と外部参照は使わない")
            if key in CSS_ATTRIBUTES:
                check_css(value)


def check_css(text):
    """Allow only references to elements of the same document."""
    text = re.sub(r"""url\(\s*(['"]?)#[\w.:-]+\1\s*\)""", "", text)
    if re.search(r"(?i)(url|image|image-set|src)\(|@import|\\", text):
        raise ValueError("CSS の外部参照とエスケープは使わない")


def render(path, width):
    # Outlast the renderer: up to 5 browser runs of 3 tries, 153 seconds each.
    process = subprocess.run(
        [sys.executable, str(RENDERER), str(path), "--width", str(width)],
        capture_output=True, text=True, timeout=800)
    if process.returncode:
        # The reason goes back to the model, so leave out the home directory.
        reason = process.stderr.strip().replace(str(Path.home()), "~")[:600]
        if process.returncode == EXIT_BROWSER:
            # Redrawing cannot fix the browser, so do not spend more calls.
            raise Failure(f"ブラウザの不調で描画できない。時間をおいて再実行してください: {reason}")
        raise ValueError(reason)
    if path.suffix == ".mmd":
        check_export(path.with_suffix(".mmd.preview") / "diagram.svg")
    return process.stdout.strip()


def printable(text):
    """Drop the control characters that could drive the user's terminal."""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", "", text)


def description(source):
    """Return the text alternative embedded in the diagram."""
    drawn = source
    if source.suffix == ".mmd":
        drawn = source.with_suffix(".mmd.preview") / "diagram.svg"
    text = ""
    if drawn.exists():
        desc = ET.parse(drawn).getroot().find(SVG_NS + "desc")
        text = "" if desc is None else "".join(desc.itertext())
    if not text.strip() and source.suffix == ".mmd":
        # Not rendered yet, or a diagram type that leaves the description out of its SVG.
        found = re.search(r"(?m)^[ \t]*accDescr\s*(?::(?![ \t]*\{)[ \t]*(.+)|:?\s*\{([^}]*)\})",
                          source.read_text(encoding="utf-8"))
        text = (found[1] or found[2]) if found else ""
    return "\n".join(line.strip() for line in printable(text).splitlines() if line.strip())


def delivery_notes(source, summary, width):
    """State the delivery facts this program knows, without judging the diagram."""
    sizes = []
    half = ""
    for name, page in (("full", width), ("small", width // 2)):
        found = re.search(name + r"\.png \d+x\d+ \(scale [\d.]+, ([^)]*)\)", summary)
        report = found[1] if found else ""
        smallest = re.search(r"smallest text ([\d.]+)px", report)
        size = f"{int(float(smallest[1]) * 100) / 100:g}px" if smallest else "計測できる文字なし"
        if "not measured" in report:
            size += "（図の中で複製した文字は計測の対象外）"
        sizes.append(f"幅{page}pxで{size}")
        if "below" in report:
            half += f"幅{page}pxでは12px未満の文字があり、読みにくい。"
    # A code block keeps the diagram's text from acting as Markdown or HTML.
    text = description(source)
    fence = "`" * max([3] + [len(run) + 1 for run in re.findall("`+", text)])
    quoted = f"{fence}text\n{text}\n{fence}"
    usage = ""
    if source.suffix == ".mmd":
        usage = ("（Mermaid に対応した場所へ貼り付ける。Markdown なら mermaid のコードブロックに入れる。対応していない場所では "
                 f"{source.name}.preview の diagram.svg か full.png を使う）")
    return (f"**ファイル**: {source.name}{usage}\n\n**代替テキスト**\n{quoted}\n\n"
            f"**確認方法**\n- {summary.partition(':')[0]} で描画した画像3枚（幅{width}px、縮小時を見るための{width // 2}px、構図を見るため文字を隠した{width // 2}px）と図のソースをモデルに渡し、"
            "依頼（添付があれば添付も）と照合する検品で合格の回答を得た。人による確認と、掲載先での表示確認はしていない。\n"
            f"- 図中の最小の文字: {'、'.join(sizes)}。{half}")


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
        drawn = False    # a diagram was returned, so NO_DIAGRAM is no longer valid
        broken = None    # newest unusable (reason, source)
        pending = None   # newest rendered (source, render summary, body)
        reviewing = False  # whether `answer` comes from a call that saw `pending`
        problem = ""
        try:
            answer = call(work, model, draw_system, request, usage)
            for used in range(1, MAX_CALLS + 1):
                redraw = None
                try:
                    kind, width, body = parse(
                        answer, REVIEW_STATUSES if reviewing else DRAW_STATUSES)
                except ValueError as error:
                    # NO_DIAGRAM is valid only as the first reply, so do not offer it again.
                    problem = str(error).replace("NO_DIAGRAM、", "")
                    if not reviewing:
                        redraw = problem
                else:
                    if kind == "incomplete":
                        raise Failure(f"納品できないと判定: {body}")
                    if kind == "needs_input":
                        raise NeedsInput(body)
                    if kind == "approved":
                        publish(pending[0], out)
                        return f"{body}\n\n{delivery_notes(*pending[:2], pending[3])}"
                    if kind == "no_diagram":
                        if used == 1:
                            return body
                        if not drawn:
                            # The malformed reply may have been a diagram, so do not guess.
                            raise Failure(f"図が不要かどうか確定できない: {body}")
                        redraw = problem = "NO_DIAGRAM ではなく直した図の全体を返す"
                    else:
                        # A directory per round keeps each source with its own preview.
                        drawn = True
                        source = work / str(used) / f"diagram.{kind}"
                        source.parent.mkdir()
                        source.write_text(body, encoding="utf-8")
                        try:
                            check_source(kind, body)
                            if not description(source):
                                raise ValueError("desc、accDescr に図の説明を書く")
                            pending = (source, render(source, width), body, width)
                            problem, broken = "", None
                        except (ValueError, ET.ParseError) as error:
                            redraw = problem = str(error)
                            broken = (problem, body)
                if used == MAX_CALLS:
                    break
                if redraw:
                    reviewing = False
                    earlier = ""
                    if broken and broken[1].strip() not in answer:
                        earlier = f"\nそれより前に使えなかった図（理由: {broken[0]}）:\n{broken[1]}"
                    answer = call(work, model, draw_system,
                                  f"{request}\n\n前回の出力は使えなかった。理由: {redraw}\n"
                                  f"前回の出力:\n{answer}{earlier}\n直した図の全体を返す。"
                                  "NO_DIAGRAM は使えない。図が不要なら INCOMPLETE と理由を返す。", usage)
                    continue
                rendered, summary, rendered_body, _ = pending
                note = f"\n前回の回答は使えなかった。理由: {problem}" if problem else ""
                preview = rendered.with_suffix(rendered.suffix + ".preview")
                reviewing = True
                answer = call(
                    work, model, review_system,
                    f"{request}\n\n納品ファイル: {rendered.name}\n描画結果: {summary}\n"
                    f"図のソース:\n{rendered_body}{note}",
                    usage, [preview / name for name in ("full.png", "small.png", "notext.png")])
            raise Failure(problem or "検品を終える前に呼び出し回数の上限に達した")
        except Exception:
            # Keep a rendered diagram for inspection; the non-zero exit marks it as unreviewed.
            if pending:
                publish(pending[0], out)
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
    except NeedsInput as question:
        print(question)
        print("回答待ち: 質問への回答を依頼に書き足し、別の --out で再実行してください", file=sys.stderr)
        status = EXIT_NEEDS_INPUT
    except (Failure, OSError, ValueError, subprocess.TimeoutExpired) as error:
        if isinstance(error, UnicodeError):
            error = "依頼と添付はUTF-8のテキストにしてください"
        print(f"未完成: {error}", file=sys.stderr)
        status = EXIT_INCOMPLETE
    if usage:
        if status and any(args.out.glob("diagram.*")):
            print(f"{args.out} の図は検品に合格していません。再実行には別の --out を指定してください",
                  file=sys.stderr)
        total = sum(sum(item.values()) for item in usage)
        (args.out / "usage.json").write_text(
            json.dumps({"calls": usage, "total_tokens": total}, indent=2), encoding="utf-8")
        print(f"子の呼び出し {len(usage)}回 / {total}トークン", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
