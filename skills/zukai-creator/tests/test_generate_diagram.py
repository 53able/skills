"""Exercise the lightweight runner with a fake model and renderer."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/generate-diagram.py"
SPEC = importlib.util.spec_from_file_location("generate_diagram", SCRIPT)
runner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runner)

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 4 2">'
       "<title>t</title><desc>d</desc></svg>")
DRAWN = "SVG 800\n" + SVG


def fake_render(path, width):
    preview = path.with_suffix(path.suffix + ".preview")
    preview.mkdir(exist_ok=True)
    for name in ("full.png", "small.png"):
        (preview / name).write_bytes(b"png")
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
            calls.append((system, prompt, len(images)))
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

    def test_no_diagram(self):
        status, calls, stdout, _ = self.run_main(["NO_DIAGRAM\n箇条書きが適しています"])
        self.assertEqual((status, len(calls)), (0, 1))
        self.assertIn("箇条書き", stdout)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"answer.md", "usage.json"})

    def test_reviewed_diagram(self):
        status, calls, _, _ = self.run_main([DRAWN, "APPROVED\n納品します"])
        self.assertEqual(status, 0)
        self.assertEqual([c[2] for c in calls], [0, 2])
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
        self.assertEqual([c[2] for c in calls], [0, 2, 2])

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

    def test_technical_labels_are_allowed(self):
        for label in ("CSSの@importの流れ", "url(パス)", "https://example.com へ接続", "javascript: とは"):
            with self.subTest(label=label):
                runner.check_source("svg", SVG.replace("</svg>", f"<text>{label}</text></svg>"))
        runner.check_source("mmd", 'accTitle: t\naccDescr: d\nA["Data: 顧客情報"] --> B["https://example.com へ接続"]')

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
