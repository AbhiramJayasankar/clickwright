"""The benchmark itself: every task can be solved, and every check turns down work that only looks right.
The real-desktop routes are not run here: python tests/routes.py desktop"""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import routes
from clickwright import compare, evaluate, png
from clickwright.agent import RunResult
from support import windows_only

TASKS = evaluate.load_desktop_tasks()


def simulate(only=None, scripts=None, **kw):
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(evaluate, "RUNS_DIR", Path(tmp)):
        return routes.run("sim", only, {**routes.SIM, **(scripts or {})}, verbose=False, **kw)[1]


@windows_only
class Simulator(unittest.TestCase):
    def test_every_scene_can_be_solved_and_the_claim_alone_fails(self):
        rows = simulate(repeats=2)
        self.assertEqual({r["task"] for r in rows}, set(evaluate.SCENES))
        for r in rows:
            with self.subTest(r["task"], seed=r["repeat"]):
                self.assertTrue(r["passed"], r)
                self.assertEqual(r["requests"], r["steps"])
                self.assertGreater(r["input_tokens"], r["cached_tokens"])
        # The right answer without the work: nothing may pass on the agent's word.
        answers = {r["task"]: r["answer"] for r in rows if r["repeat"] == 0}
        claims = {name: lambda s, a=a: iter([("answer", a)]) for name, a in answers.items()}
        for r in simulate(scripts=claims):
            self.assertFalse(r["passed"], r)

    def test_near_misses(self):
        def stale(s):
            yield ("answer", str(s.old))

        def too_early(s):
            yield routes.at(s.refresh)
            yield ("answer", str(s.new))

        def unsaved(s):
            yield ("drag", s.canvas.left + 200, s.canvas.top + 200, s.canvas.left + 700, s.canvas.top + 200)
            yield ("answer", s.fname)

        for name, script in (("wizard", lambda s: routes.wizard(s, forget=["Sample files"])),
                             ("popup", lambda s: routes.popup(s, "restart")),
                             ("order", lambda s: routes.order(s, presses=2)),
                             ("slow", stale), ("slow", too_early), ("paint", unsaved)):
            row, = simulate([name], {name: script})
            self.assertEqual((row["passed"], row["status"]), (False, "done"), row)


class DesktopChecks(unittest.TestCase):
    """What the checks say about files, on any system."""

    def verdict(self, task, files, start=True):
        with tempfile.TemporaryDirectory() as tmp:
            evaluate.write_files(files, tmp)
            return evaluate.check_desktop(task, "done, everything is saved", tmp)

    def test_tree_checks(self):
        tasks = [t for t in TASKS if isinstance(t["check"], dict) and t["check"]["kind"] == "tree"]
        self.assertGreaterEqual(len(tasks), 7)
        for t in tasks:
            with self.subTest(t["id"]):
                ok, details = self.verdict(t, t["check"]["files"])
                self.assertTrue(ok, details)
                self.assertFalse(self.verdict(t, t.get("write_files"))[0], "passes before any work")
                self.assertGreaterEqual(len(t["near_misses"]), 2)
                for files in t["near_misses"]:
                    self.assertFalse(self.verdict(t, files)[0], files)

    def test_an_empty_picture_is_not_a_drawing(self):
        task = next(t for t in TASKS if t["id"] == "paint-draw-line")
        for dots, want in ((0, False), (5, False), (300, True)):
            with tempfile.TemporaryDirectory() as tmp:
                rgb = bytes(3 * dots) + b"\xff" * (3 * (400 * 300 - dots))
                (Path(tmp) / "drawing.png").write_bytes(png.encode_rgb(rgb, 400, 300))
                self.assertEqual(evaluate.check_desktop(task, "", tmp)[0], want)
        self.assertFalse(self.verdict(task, {})[0])
        self.assertFalse(self.verdict(task, {"drawing.png": "not a picture"})[0])

    def test_every_task_has_a_route(self):
        self.assertEqual(set(routes.DESKTOP), {t["id"] for t in TASKS})


class Runner(unittest.TestCase):
    def test_unknown_task(self):
        with self.assertRaisesRegex(ValueError, "no such task: nope"):
            simulate(["nope"])

    def test_the_kill_switch_ends_the_eval(self):
        with mock.patch("clickwright.agent.Agent.run", return_value=RunResult("stopped")):
            self.assertEqual(len(simulate(repeats=3)), 1)

    def test_a_crash_fails_one_task_only(self):
        with mock.patch("clickwright.agent.Agent.run", side_effect=RuntimeError("boom")):
            rows = simulate(["form", "menu"])
        self.assertEqual([(r["passed"], r["status"]) for r in rows], [(False, "error")] * 2)
        self.assertIn("boom", rows[0]["reason"])


class Compare(unittest.TestCase):
    @staticmethod
    def runs(tokens, passed=True):
        """{task: rows} from {task: [input tokens of each run]}."""
        zero = dict.fromkeys(("steps", "requests", "cached_tokens", "output_tokens", "model_seconds", "seconds"), 1)
        return {t: [{**zero, "input_tokens": n, "passed": passed} for n in ns] for t, ns in tokens.items()}

    def verdicts(self, before, after):
        text = compare.report(before, after)
        return {line.split("  ")[0]: line for line in text.splitlines()}

    def test_real_difference_and_noise(self):
        before = self.runs({f"t{i}": [1000 + 90 * i] for i in range(10)})
        halved = self.runs({f"t{i}": [500 + 45 * i] for i in range(10)})
        shaken = self.runs({f"t{i}": [1000 + 90 * i + (60 if i % 2 else -50)] for i in range(10)})
        self.assertIn("yes, lower", self.verdicts(before, halved)["input tokens"])
        self.assertRegex(self.verdicts(before, shaken)["input tokens"], r"no$")
        self.assertRegex(self.verdicts(before, before)["input tokens"], r"same$")
        failed = self.runs({f"t{i}": [500] for i in range(10)}, passed=False)
        self.assertIn("yes, lower", self.verdicts(before, failed)["tasks passed"])

    def test_one_run_of_few_tasks_proves_nothing(self):
        a, b = self.runs({"t": [1000], "u": [1000]}), self.runs({"t": [10], "u": [10], "v": [5]})
        self.assertRegex(self.verdicts(a, b)["input tokens"], r"no$")
        self.assertIn("only in after: v", compare.report(a, b))
        a, b = self.runs({"t": [1000, 1010, 990, 1005]}), self.runs({"t": [500, 510, 490, 505]})
        self.assertIn("yes, lower", self.verdicts(a, b)["input tokens"])

    def test_reads_result_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            from clickwright.config import Profile
            row = evaluate._row("sim", "form", 0, RunResult("done", totals={"prompt_tokens": 7}), True, {})
            skipped = evaluate._row("desktop", "x", 0, RunResult("skipped"), False, "")
            evaluate._save(Path(tmp), Profile(name="p", model="m"), [row, skipped])
            f = str(Path(tmp) / "results.json")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(compare.main([f"{f},{f}", f]), 0)
            self.assertIn("1 tasks in both", out.getvalue())
            self.assertIn("| 1/1 |", (Path(tmp) / "results.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
