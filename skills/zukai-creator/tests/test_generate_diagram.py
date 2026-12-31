"""Exercise the lightweight runner with a fake model and renderer."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/generate-diagram.py"
SPEC = importlib.util.spec_from_file_location("generate_diagram", SCRIPT)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

try:
    runner.require_browser()
    CAN_EXPORT = bool(shutil.which("mmdc"))
except ValueError:
    CAN_EXPORT = False

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2">'
       "<title>t</title><desc>d</desc></svg>")
DRAWN = "SVG 800\n" + SVG


def fake_render(path, width):
    preview = path.with_suffix(path.suffix + ".preview")
    preview.mkdir(exist_ok=True)
    for name in ("full.png", "small.png", "notext.png"):
        (preview / name).write_bytes(name.encode())
    return "ok"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.request = self.root / "request.md"
        self.request.write_text("依頼", encoding="utf-8")
        self.out = self.root / "out"

    def run_main(self, replies, render=fake_render, browser=lambda: None):
        calls = []

        def fake_call(cwd, model, system, prompt, usage, images=()):
            calls.append((system, prompt, [image.read_bytes().decode() for image in images]))
            usage.append(dict.fromkeys(runner.USAGE_KEYS, 1))
            reply = replies[len(calls) - 1]
            if isinstance(reply, Exception):
                raise reply
            return reply

        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(runner, "call", fake_call), \
                mock.patch.object(runner, "render", render), \
                mock.patch.object(runner, "require_browser", browser), \
                mock.patch.object(runner.shutil, "which", return_value="x"), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = runner.main([str(self.request), "--out", str(self.out)])
        return status, calls, stdout.getvalue(), stderr.getvalue()

    def test_answer_carries_embedded_description_and_measured_facts(self):
        summary = ("Google Chrome: /a/full.png 800x400 (scale 1.00, smallest text 14.000px, at least 12px), "
                   "/a/small.png 400x200 (scale 0.50, smallest text 7.000px, below 12px), "
                   "/a/notext.png 400x200 (text hidden)")

        def render(path, width):
            fake_render(path, width)
            return summary

        status, _, stdout, _ = self.run_main([DRAWN, "APPROVED\n納品します"], render=render)
        answer = (self.out / "answer.md").read_text(encoding="utf-8")
        self.assertEqual((status, answer), (0, stdout))
        for text in ("納品します", "diagram.svg", "```text\nd\n```", "Google Chrome", "幅800pxで14px、幅400pxで7px",
                     "幅400pxでは12px未満", "人による確認と、掲載先での表示確認はしていない"):
            self.assertIn(text, answer)

    def test_delivery_notes_match_the_measurement(self):
        path = self.root / "diagram.mmd"
        path.write_text("accDescr: 説明\n")
        summary = ("Chrome: /a/full.png 800x400 (scale 1.00, smallest text 11.960px, below 12px), /a/small.png 400x200 "
                   "(scale 0.50, no text measured, text copied by use/pattern/marker not measured)")
        notes = runner.delivery_notes(path, summary, 800)
        for text in ("幅800pxで11.96px、", "幅400pxで計測できる文字なし（図の中で複製した", "Mermaid に対応した場所",
                     "幅800pxでは12px未満"):
            self.assertIn(text, notes)

    def test_text_alternative_comes_from_the_drawing_and_stays_inert(self):
        path = self.root / "diagram.mmd"
        path.write_text("accDescr: ソース")
        (self.root / "diagram.mmd.preview").mkdir()
        (self.root / "diagram.mmd.preview/diagram.svg").write_text(
            SVG.replace("<desc>d</desc>", "<desc>![x](http://e.com)\n```\n&lt;!--&#x9b;</desc>"), encoding="utf-8")
        self.assertIn("````text\n![x](http://e.com)\n```\n<!--\n````\n", runner.delivery_notes(path, "", 800))

    def test_empty_description_is_redrawn(self):
        empty = DRAWN.replace("<desc>d</desc>", "<desc> </desc>")
        status, calls, _, _ = self.run_main([empty, DRAWN, "APPROVED\n納品します"])
        self.assertEqual((status, [len(c[2]) for c in calls]), (0, [0, 0, 3]))

    def test_mermaid_description_is_read_from_both_syntaxes(self):
        for source, expected in (("accDescr: 一行\nA-->B", "一行"),
                                 ("accDescr {\n    一行目\n    二行目\n  }\n  A-->B", "一行目\n二行目"),
                                 ("accDescr: {\n 中\n }", "中"), ("A-->B", ""),
                                 ("%% accDescr: 偽\naccDescr: 真\x1b[2J\x9b", "真[2J")):
            path = self.root / "diagram.mmd"
            path.write_text("flowchart TD\n  " + source, encoding="utf-8")
            with self.subTest(source=source):
                self.assertEqual(runner.description(path), expected)

    def test_no_diagram(self):
        status, calls, stdout, _ = self.run_main(["NO_DIAGRAM\n箇条書きが適しています"])
        self.assertEqual((status, len(calls)), (0, 1))
        self.assertIn("箇条書き", stdout)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"answer.md", "usage.json"})

    def test_reviewed_diagram(self):
        status, calls, _, _ = self.run_main([DRAWN, "APPROVED\n納品します"])
        self.assertEqual(status, 0)
        self.assertEqual([c[2] for c in calls], [[], ["full.png", "small.png", "notext.png"]])
        self.assertIn("3枚の画像", calls[1][0])
        self.assertIn(SVG, calls[1][1])
        self.assertTrue((self.out / "diagram.svg.preview/small.png").exists())
        self.assertEqual(json.loads((self.out / "usage.json").read_text())["total_tokens"], 8)

    def test_review_revision_is_reviewed_again(self):
        revised = DRAWN.replace(">t<", ">new<")
        status, calls, _, _ = self.run_main([DRAWN, revised, "APPROVED\n納品します"])
        self.assertEqual((status, len(calls)), (0, 3))
        self.assertIn(">new<", (self.out / "diagram.svg").read_text())

    def test_unusable_output_is_redrawn(self):
        status, calls, _, _ = self.run_main(["説明だけ", "SVG 800\n<svg", DRAWN, "APPROVED\n納品します"])
        self.assertEqual((status, len(calls)), (0, 4))
        self.assertIn("前回の出力は使えなかった", calls[1][1])

    def test_no_diagram_after_broken_diagram_is_not_success(self):
        status, _, _, _ = self.run_main(["SVG 800\n<svg"] + ["NO_DIAGRAM\n作成しました"] * 3)
        self.assertEqual(status, 1)
        self.assertFalse((self.out / "answer.md").exists())

    def test_success_without_diagram_requires_no_diagram_status(self):
        for first in ("flowchart TD\n A --> B", "図です\n" + DRAWN):
            for reply in ("TEXT\n作成しました", "APPROVED\n作成しました", "作成しました"):
                with self.subTest(first=first, reply=reply):
                    self.out = Path(tempfile.mkdtemp(dir=self.root))
                    status, calls, _, _ = self.run_main([first] + [reply] * 3)
                    self.assertEqual((status, len(calls)), (1, 4))
                    self.assertFalse((self.out / "answer.md").exists())

    def test_mermaid_is_an_alias_of_mmd(self):
        self.assertIn("MMD 800", runner.REVIEW)
        for name in ("MMD", "MERMAID"):
            self.assertEqual(runner.parse(name + " 800\nflowchart TD", ()), ("mmd", 800, "flowchart TD\n"))

    def test_mermaid_sample_in_guide_is_accepted(self):
        guide = (SCRIPT.parents[1] / "references/rendering-guide.md").read_text(encoding="utf-8")
        sample = guide.split("```mermaid\n", 1)[1].split("\n```", 1)[0]
        init = sample.splitlines()[0]
        self.assertIn("wrappingWidth", init)
        self.assertIn(init, runner.rules())
        runner.check_source("mmd", sample)

    def test_question_is_not_completion(self):
        status, calls, stdout, stderr = self.run_main(["NEEDS_INPUT\nどの工程を図にしますか？"])
        self.assertEqual((status, len(calls)), (runner.EXIT_NEEDS_INPUT, 1))
        self.assertIn("どの工程", stdout)
        self.assertIn("回答待ち", stderr)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"usage.json"})

    def test_rejected_source_is_not_saved(self):
        bad = DRAWN.replace("</svg>", "<script/></svg>")
        status, _, _, _ = self.run_main([bad] * 4)
        self.assertEqual(status, 1)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"usage.json"})

    def test_rejected_revision_keeps_checked_source(self):
        bad = DRAWN.replace("</svg>", "<script/></svg>")
        status, _, _, _ = self.run_main([DRAWN, bad, bad, bad])
        self.assertEqual(status, 1)
        self.assertEqual((self.out / "diagram.svg").read_text(), SVG + "\n")

    def test_review_note_appears_only_after_unusable_review(self):
        _, calls, _, _ = self.run_main([DRAWN, "修正が必要です", DRAWN, "APPROVED\n納品します"])
        noted = ["前回の回答は使えなかった" in c[1] for c in calls]
        self.assertEqual(noted, [False, False, True, False])
        self.assertNotIn("上限", "".join(c[1] for c in calls))

    def test_no_diagram_after_malformed_reply_is_not_success(self):
        for first in ("flowchart TD\n A --> B", "図です\n" + DRAWN, "```svg\n" + SVG + "\n```", "図は不要です"):
            with self.subTest(first=first):
                self.out = Path(tempfile.mkdtemp(dir=self.root))
                status, calls, _, stderr = self.run_main([first, "NO_DIAGRAM\n作成しました"])
                self.assertEqual((status, len(calls)), (1, 2))
                self.assertIn("作成しました", stderr)
                self.assertNotIn("最初の行は NO_DIAGRAM", calls[1][1])
                self.assertIn("NO_DIAGRAM は使えない", calls[1][1])
                self.assertFalse((self.out / "answer.md").exists())

    def test_redraw_receives_latest_reply_and_earlier_source(self):
        bad = DRAWN.replace("</svg>", "<script/></svg>")
        fixed = "直しました\n" + DRAWN.replace(">t<", ">fixed<")
        _, calls, _, _ = self.run_main([bad, fixed, DRAWN, "APPROVED\n納品します"])
        self.assertIn(">fixed<", calls[2][1])
        self.assertIn("<script/>", calls[2][1])
        self.assertEqual(calls[1][1].count("<script/>"), 1)

    def test_question_after_drawing_marks_diagram_unreviewed(self):
        status, _, _, stderr = self.run_main([DRAWN, "SVG 800\n<svg", "NEEDS_INPUT\nどれ？"])
        self.assertEqual(status, runner.EXIT_NEEDS_INPUT)
        self.assertIn("検品に合格していません", stderr)

    def test_no_diagram_after_broken_revision_is_not_success(self):
        status, calls, _, _ = self.run_main([DRAWN, "SVG 800\n<svg"] + ["NO_DIAGRAM\n作成しました"] * 2)
        self.assertEqual((status, len(calls)), (1, 4))
        self.assertEqual((self.out / "diagram.svg").read_text(), SVG + "\n")

    def test_malformed_review_is_reviewed_again_with_images(self):
        status, calls, _, _ = self.run_main([DRAWN, "修正が必要です", "APPROVED\n納品します"])
        self.assertEqual(status, 0)
        self.assertEqual([len(c[2]) for c in calls], [0, 3, 3])

    def test_incomplete_verdict(self):
        status, _, _, stderr = self.run_main([DRAWN, "INCOMPLETE\n根拠が足りない"])
        self.assertEqual(status, 1)
        self.assertIn("根拠が足りない", stderr)
        self.assertIn("検品に合格していません", stderr)

    def test_failed_review_call_keeps_rendered_diagram(self):
        status, _, _, _ = self.run_main([DRAWN, runner.Failure("rate limit")])
        self.assertEqual(status, 1)
        self.assertTrue((self.out / "diagram.svg.preview/full.png").exists())

    def test_saved_source_matches_saved_preview(self):
        def render(path, width):
            if "broken" in path.read_text():
                raise ValueError("render failed")
            return fake_render(path, width)

        broken = DRAWN.replace(">t<", ">broken<")
        status, _, _, _ = self.run_main([DRAWN, broken, broken, broken], render=render)
        self.assertEqual(status, 1)
        self.assertNotIn("broken", (self.out / "diagram.svg").read_text())

    def test_active_content_is_rejected(self):
        for bad in ('<script/>', '<foreignObject/>', '<rect onload="x()"/>',
                    '<a href="javascript:x()"/>', '<image href="https://example.com/a.png"/>',
                    '<iframe xmlns="http://www.w3.org/1999/xhtml" srcdoc="x"/>', '<SCRIPT/>',
                    '<set attributeName="href" to="java&#10;script:x()"/>',
                    '<style>a{fill:image-set("https://example.com/a")}</style>',
                    '<style>a{fill:u\\72l(https://example.com/a)}</style>',
                    '<style>@import "a.css";</style>', '<rect fill="url(https://example.com/a)"/>'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.check_source("svg", SVG.replace("</svg>", bad + "</svg>"))
        runner.check_source("svg", SVG.replace("</svg>", '<rect fill="url(#g)"/></svg>'))
        head = "accTitle: t\naccDescr: d\n"
        for bad in ('click A "https://example.com"', 'A["<img src=x>"]', 'A@{ img: "https://e.com/a" }'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.check_source("mmd", head + bad)

    def test_disguised_active_content_is_rejected(self):
        for bad in ("<?xml version='1.0' encoding='shift_jis'?>" + SVG,
                    SVG.replace("</svg>", '<style>@im<desc>x</desc>port "a.css";</style></svg>'),
                    SVG.replace("</svg>", "<style>/*url(#*/@import url(http://e.com/a);</style></svg>"),
                    SVG.replace("viewBox", 'style="/*url(#*/background-image:url(//e.com/a)" viewBox'),
                    SVG.replace("</svg>", '<rect fill="url(//example.com/a)"/></svg>')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.check_source("svg", bad)
        head = "accTitle: t\naccDescr: d\n"
        for bad in ('A@{ "img": "file:///etc/x.png" }', 'A@{ label: "}", img: "x" }',
                    'A@{ "\\u0069mg": "x" }', '%%{init: {"theme\\u0043SS": "x"}}%%'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                runner.check_source("mmd", head + bad)

    def test_leading_xml_declaration_is_dropped(self):
        reply = DRAWN.replace("<svg", '<?xml version="1.0" encoding="UTF-8"?>\n<svg', 1)
        self.assertEqual(runner.parse(reply, ())[2], SVG + "\n")

    def test_exported_mermaid_must_not_reference_anything(self):
        path = self.root / "diagram.svg"
        for body, valid in (('<a href="https://example.com"/>', False), ('<image href="//e.com/a"/>', False),
                            ('<style>a{fill:url(//e.com/a)}</style>', False),
                            ('<rect style="fill:url(https://e.com/a)"/>', False), ('<g onclick="x()"/>', False),
                            ('<image width="9"/>', False),
                            ('<rect style="/*url(#*/fill:url(//e.com/a)"/>', False),
                            ('<use href="#a"/><path marker-end="url(#m)" data-id="url(x)"/>', True),
                            ('<image href="data:image/png;base64,AA"/>', True),
                            ('<style>@font-face{src:url("data:font/woff2;base64,AA=")}</style>', True)):
            path.write_text(SVG.replace("</svg>", body + "</svg>"))
            with self.subTest(body=body):
                if valid:
                    runner.check_export(path)
                else:
                    self.assertRaises(ValueError, runner.check_export, path)

    @unittest.skipUnless(CAN_EXPORT, "Chrome and mmdc required")
    def test_real_mermaid_exports_are_accepted(self):
        for name, source in (("flow", "flowchart TD\nA -->|x| B{y}"), ("icon", "flowchart TD\nA[fa:fa-car car] --> B"),
                             ("sequence", "sequenceDiagram\nactor A\nA->>B: x")):
            with self.subTest(name=name):
                path = self.root / f"{name}.mmd"
                path.write_text(source)
                self.assertIn("smallest text", runner.render(path, 400))

    def test_unrendered_source_is_not_published(self):
        def render(path, width):
            raise ValueError("render failed")

        status, _, _, _ = self.run_main([DRAWN] * 4, render=render)
        self.assertEqual(status, 1)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"usage.json"})

    def test_browser_failure_spends_no_more_calls(self):
        failed = subprocess.CompletedProcess([], runner.EXIT_BROWSER, "", "Browser failed: x")
        with mock.patch.object(runner.subprocess, "run", return_value=failed):
            status, calls, _, stderr = self.run_main([DRAWN], render=runner.render)
        self.assertEqual((status, len(calls)), (1, 1))
        self.assertIn("ブラウザの不調", stderr)

    def test_usage_covers_every_model(self):
        result = {"type": "result", "subtype": "success", "result": "a", "usage": {"input_tokens": 2},
                  "modelUsage": {"opus": {"inputTokens": 2, "outputTokens": 3},
                                 "haiku": {"cacheReadInputTokens": 5, "contextWindow": 9}}}
        done = subprocess.CompletedProcess([], 0, json.dumps(result), "")
        usage = []
        with mock.patch.object(runner.subprocess, "run", return_value=done):
            runner.call(self.root, "opus", "s", "p", usage)
        self.assertEqual(sum(usage[0].values()), 10)

    def test_render_error_hides_home_directory(self):
        failed = subprocess.CompletedProcess([], 1, "", f"failed at {Path.home()}/x")
        with mock.patch.object(runner.subprocess, "run", return_value=failed), \
                self.assertRaisesRegex(ValueError, "failed at ~/x"):
            runner.render(self.root / "diagram.svg", 800)

    def test_technical_labels_are_allowed(self):
        for label in ("CSSの@importの流れ", "url(パス)", "https://example.com へ接続", "javascript: とは"):
            with self.subTest(label=label):
                runner.check_source("svg", SVG.replace("</svg>", f"<text>{label}</text></svg>"))
        runner.check_source("mmd", 'accTitle: t\naccDescr: d\nA["Data: 顧客情報"] --> B["https://example.com へ接続 C:\\xampp"]')

    def test_missing_title_is_rejected(self):
        bare = DRAWN.replace("<title>t</title>", "")
        status, calls, _, _ = self.run_main([bare, DRAWN, "APPROVED\n納品します"])
        self.assertEqual(status, 0)
        self.assertIn("<title>", calls[1][1])

    def test_unreviewed_revision_is_incomplete(self):
        status, calls, _, stderr = self.run_main([DRAWN] * 4)
        self.assertEqual((status, len(calls)), (1, 4))
        self.assertIn("上限", stderr)
        self.assertFalse((self.out / "answer.md").exists())
        self.assertTrue((self.out / "diagram.svg").exists())

    def test_stops_at_call_limit(self):
        status, calls, _, _ = self.run_main(["説明だけ"] * 4)
        self.assertEqual((status, len(calls)), (1, 4))

    def test_no_browser_spends_no_call(self):
        def no_browser():
            raise ValueError("Chrome/Chromium not found.")

        status, calls, _, stderr = self.run_main([], browser=no_browser)
        self.assertEqual((status, calls), (1, []))
        self.assertIn("Chrome", stderr)

    def test_keeps_existing_output(self):
        self.out.mkdir()
        (self.out / "diagram.svg").write_text("keep")
        status, calls, _, stderr = self.run_main([])
        self.assertEqual((status, calls), (1, []))
        self.assertNotIn("合格していません", stderr)
        self.assertEqual((self.out / "diagram.svg").read_text(), "keep")

    def test_rules_stop_before_delivery_steps(self):
        rules = runner.rules()
        self.assertIn("一図一問", rules)
        self.assertNotIn(runner.RULES_END, rules)
        self.assertNotIn("generate-diagram.py", rules)

    def test_call_is_isolated(self):
        result = {"type": "result", "subtype": "success", "result": "APPROVED\na",
                  "usage": {"input_tokens": 2, "output_tokens": 3}}
        done = subprocess.CompletedProcess([], 0, json.dumps(result), "")
        usage = []
        with mock.patch.object(runner.subprocess, "run", return_value=done) as run:
            self.assertEqual(runner.call(self.root, "opus", "s", "p", usage), "APPROVED\na")
        command = run.call_args.args[0]
        self.assertIn("--safe-mode", command)
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertNotIn("CLAUDECODE", run.call_args.kwargs["env"])
        self.assertEqual(sum(usage[0].values()), 5)


if __name__ == "__main__":
    unittest.main()
