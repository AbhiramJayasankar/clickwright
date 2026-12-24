"""Agents that finish the work but don't stop: the simulator scenes that reproduce it, and work that
repeats for a good reason. Every model here is a script, so this says nothing about real models."""
import json
import tempfile
import unittest
from pathlib import Path

from clickwright.config import Profile
from clickwright.geometry import Rect
from clickwright.repeats import TILE, RepeatWatch, tile_hashes
from support import FakeDesktop, ScriptedClient, profile, run_agent, texts, windows_only

GOAL = "Goal check"


def latest(messages):
    """Text of the newest message only."""
    return texts(messages[-1:])


class RepeatingModel(ScriptedClient):
    """Does the work, then repeats `again` for ever. Answers at a goal check if it `listens`."""

    def __init__(self, work, again, answer, listens=True, as_json=False):
        super().__init__()
        self.as_json = as_json
        self.work, self.again, self.answer, self.listens = list(work), list(again), answer, listens
        self.turn = 0

    def complete(self, messages, tools=None, **kw):
        if self.listens and GOAL in latest(messages):
            reply = [("answer", {"text": self.answer})]
        else:
            n = self.turn - len(self.work)
            reply = self.work[self.turn] if n < 0 else self.again[n % len(self.again)]
            self.turn += 1
        if self.as_json:
            reply = json.dumps({"actions": [{"action": name, **args} for name, args in reply]})
        self.script = [reply]
        return super().complete(messages, tools, **kw)

    def goal_checks(self):
        return sum(GOAL in latest(m) for m in self.sent)


def drag(x1, y1, x2, y2):
    return ("drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2})


def click(x, y):
    return ("click", {"x": x, "y": y})


SAVE = ("key", {"keys": "ctrl+s"})


def simulate(scene, model, limit=3, max_steps=40, **kw):
    from clickwright.agent import Agent
    from clickwright.sim import SimDriver
    d = SimDriver(scene, seed=kw.pop("seed", 0)) if isinstance(scene, str) else SimDriver(scene)
    agent = Agent(profile(repeat_limit=limit, **kw), d, model, max_steps=max_steps, log=False, verbose=False)
    res = agent.run(d.scene.task)
    return res, d.scene.check(res.answer), d


def at(widget):
    r = widget.rect   # the 1920x1200 simulator is shown at 1280x800
    return click(round((r.left + r.width / 2) / 1.5), round((r.top + r.height / 2) / 1.5))


@windows_only
class SimulatorLoops(unittest.TestCase):
    """The Paint run of 0.1.0 and its variations, each without the check first."""

    def paint(self, again, listens=True, **kw):
        from clickwright.sim import PaintScene
        sc = PaintScene(0)
        model = RepeatingModel([[drag(300, 300, 700, 300)], [SAVE]], again, sc.fname, listens)
        res, (passed, details), _ = simulate(sc, model, **kw)
        return res, passed, details, model

    def test_redraws_other_lines_and_saves_again(self):
        # Every new line changes the picture, so only the pattern gives it away.
        again = [r for i in range(20) for r in ([drag(300, 330 + 15 * i, 700, 340 + 15 * i)], [SAVE])]
        res, passed, details, _ = self.paint(again, limit=0)
        self.assertEqual((res.status, res.steps, passed), ("max_steps", 40, False))
        res, passed, details, model = self.paint(again)
        self.assertEqual((res.status, res.steps, passed), ("done", 7, True), details)
        self.assertEqual(details["drawn_after_save"], 2)
        self.assertEqual((model.goal_checks(), res.goal_checks), (1, 1))

    def test_draws_ever_new_lines_after_saving(self):
        again = [[drag(300, 330 + 15 * i, 700, 340 + 15 * i)] for i in range(25)]
        self.assertEqual(self.paint(again, limit=0)[0].steps, 40)
        res, passed, details, _ = self.paint(again)
        self.assertEqual((res.status, res.steps, passed), ("done", 9, True), details)

    def test_redraws_the_same_line(self):
        again = [[drag(300 + i % 3, 300, 700, 300 + i % 2)] for i in range(6)]
        self.assertEqual(self.paint(again, limit=0)[0].steps, 40)
        res, passed, details, _ = self.paint(again)
        self.assertEqual((res.status, passed), ("done", True), details)
        self.assertLessEqual(res.steps, 9)

    def test_draws_and_undoes(self):
        again = [[drag(300, 500, 700, 500)], [("key", {"keys": "ctrl+z"})]]
        self.assertEqual(self.paint(again, limit=0)[0].steps, 40)
        res, passed, details, _ = self.paint(again)
        self.assertEqual((res.status, passed), ("done", True), details)
        self.assertLessEqual(res.steps, 9)

    def test_a_model_that_ignores_the_check_still_runs_on_when_the_screen_changes(self):
        # Known limit: real progress can look the same, so nothing is refused here.
        again = [r for i in range(20) for r in ([drag(300, 330 + 15 * i, 700, 340 + 15 * i)], [SAVE])]
        res, _, _, model = self.paint(again, listens=False)
        self.assertEqual((res.status, res.steps), ("max_steps", 40))
        self.assertEqual(model.goal_checks(), 4)      # asked less and less often
        self.assertIn("last reply", latest(model.sent[-1]))

    def test_apply_again_and_again(self):
        from clickwright.sim import ApplyScene
        for listens, limit, want in ((True, 0, ("max_steps", 40, False)), (True, 3, ("done", 6, True)),
                                     (False, 3, ("stuck", 13, False))):
            with self.subTest(listens=listens, limit=limit):
                sc = ApplyScene(0)
                box = click(round((sc.night.rect.left + 12) / 1.5), round((sc.night.rect.top + 12) / 1.5))
                model = RepeatingModel([[box]], [[at(sc.apply)]], f"profile {sc.code}", listens)
                res, (passed, details), _ = simulate(sc, model, limit=limit)
                self.assertEqual((res.status, res.steps, passed), want, details)
                self.assertTrue(details["applied"])
                if not listens:
                    self.assertEqual(details["applies"], 7)     # the rest was refused
                    self.assertIn("changes nothing", res.reason)

    def test_json_replies(self):
        from clickwright.sim import ApplyScene
        sc = ApplyScene(1)
        box = click(round((sc.night.rect.left + 12) / 1.5), round((sc.night.rect.top + 12) / 1.5))
        model = RepeatingModel([[box]], [[at(sc.apply)]], sc.code, as_json=True)
        res, (passed, details), _ = simulate(sc, model, output="json_text")
        self.assertEqual((res.status, passed), ("done", True), details)


@windows_only
class SimulatorWork(unittest.TestCase):
    """Repeating that the task asks for: no goal check, nothing refused."""

    def work(self, scene, replies, answer, **kw):
        model = RepeatingModel(replies, [[("answer", {"text": answer})]], answer, listens=False)
        res, (passed, details), d = simulate(scene, model, **kw)
        self.assertEqual((res.status, passed, model.goal_checks()), ("done", True, 0), details)
        self.assertNotIn("not run", texts(model.sent[-1]))
        return d

    def test_similar_shapes(self):
        from clickwright.sim import ShapesScene
        sc = ShapesScene(0)
        lines = [[drag(*(round(v / 1.5) for v in (b.left + 50, b.top + 130, b.right - 50, b.top + 130)))]
                 for b in sc.boxes]
        self.work(sc, lines, "done")

    def test_one_button_many_times(self):
        from clickwright.sim import StepperScene
        sc = StepperScene(0)
        self.work(sc, [[at(sc.plus)]] * (sc.target - 1), str(sc.target))

    def test_long_list_one_notch_at_a_time(self):
        from clickwright.sim import ScrollScene
        for back in (0, 9):   # also past the row and back up over rows already seen
            with self.subTest(back=back):
                sc = ScrollScene(6)
                scroll = {"x": 640, "y": 400, "amount": 1}
                down = (sc.want - 6) * 60 // 90      # one notch is 90 px, a row 60
                self.assertGreater(down, 15)
                replies = [[("scroll", {**scroll, "direction": "down"})]] * (down + back)
                replies += [[("scroll", {**scroll, "direction": "up"})]] * back
                y = sc.box.top + (sc.want - 1) * 60 - down * 90 + 30
                replies.append([click(500, round(y / 1.5))])
                self.work(sc, replies, str(sc.items[sc.want - 1][1]), max_steps=60)


class MovingDesktop(FakeDesktop):
    """A desktop whose picture is `look(inputs)`, a list of numbers standing for tiles."""

    def __init__(self, look):
        super().__init__()
        self.look = look

    def observe(self, max_long_edge, with_elements=False, max_elements=120):
        obs = super().observe(max_long_edge)
        obs.tiles = list(self.look(self.inputs)) + [0] * 100
        return obs


STILL = lambda inputs: [0]                                   # nothing ever changes
MOVING = lambda inputs: [len(inputs)] * 50                   # every action shows something new


class Loop(unittest.TestCase):
    """The agent loop on a made-up desktop; needs no Windows."""

    def go(self, look, again, work=(), listens=False, max_steps=40, prof=None, **kw):
        model = RepeatingModel(work, again, "finished", listens)
        d = MovingDesktop(look)
        _, res = run_agent(d, model, prof, max_steps=max_steps, **kw)
        return res, model, d

    def test_no_effect_check_then_refusal_then_stop(self):
        res, model, d = self.go(STILL, [[click(100, 100)]])
        self.assertEqual((res.status, res.steps, len(d.inputs)), ("stuck", 12, 7))
        first = next(i for i, m in enumerate(model.sent) if GOAL in latest(m))
        self.assertEqual(first, 4)
        note = latest(model.sent[first])
        self.assertIn("last 3 replies repeated earlier actions (click)", note)
        self.assertIn('"test task"', note)
        self.assertIn("nothing changed", texts(model.sent[-1]))
        self.assertIn("not run: this was repeated 6 times", texts(model.sent[-1]))

    def test_a_different_action_is_never_refused(self):
        work = [[click(100, 100)]] * 8 + [[click(500, 500)], [("type", {"text": "x"})]]
        res, model, d = self.go(STILL, [[("answer", {"text": "ok"})]], work)
        self.assertEqual(res.status, "done")
        self.assertEqual(d.inputs[-2:], [("click", 750, 750), ("type", "x")])

    def test_looking_in_between_does_not_hide_it(self):
        res, _, d = self.go(STILL, [[click(100, 100)], [("screenshot", {})]])
        self.assertEqual(res.status, "stuck")
        self.assertLess(res.steps, 20)

    def test_waiting_for_something_slow_is_not_refused(self):
        poll = [[("key", {"keys": "f5"})], [("wait", {"seconds": 5})]]
        res, model, d = self.go(STILL, poll)
        self.assertEqual((res.status, len(d.inputs)), ("max_steps", 20))
        self.assertGreater(model.goal_checks(), 0)

    def test_caret_and_clock_do_not_hide_it(self):
        blink = lambda inputs: [len(inputs) % 2, len(inputs) % 2]
        self.assertEqual(self.go(blink, [[click(100, 100)]])[0].status, "stuck")
        clock = lambda inputs: [len(inputs) // 3] * 4
        self.assertEqual(self.go(clock, [[click(100, 100)]])[0].status, "stuck")

    def test_small_but_real_changes_are_work(self):
        # Backspace in a long text, or a counter: a tile or two with something new each time.
        counter = lambda inputs: [len(inputs)]
        for again in ([[("key", {"keys": "backspace"})]], [[click(100, 100)]]):
            res, model, d = self.go(counter, again, max_steps=30)
            self.assertEqual((len(d.inputs), model.goal_checks()), (30, 0))

    def test_work_that_changes_the_screen_is_never_refused(self):
        for name, again in {
            "scroll": [[("scroll", {"x": 5, "y": 5, "direction": "down"})]],
            "next": [[click(100, 100)]],
            "next and save": [[click(100, 100)], [SAVE]],
            "drag in place": [[drag(1, 1, 200, 200)]],
        }.items():
            with self.subTest(name):
                res, model, d = self.go(MOVING, again)
                self.assertEqual((res.status, len(d.inputs)), ("max_steps", 40))
                self.assertLessEqual(model.goal_checks(), 4)
                if name in ("scroll", "next"):
                    self.assertEqual(model.goal_checks(), 0)

    def test_rows_and_shapes_are_not_a_loop(self):
        rows = [r for i in range(12) for r in ([click(100, 100 + 40 * i)], [("key", {"keys": "ctrl+c"})])]
        shapes = [[drag(100 * i, 100, 100 * i + 60, 160)] for i in range(11)]
        for work in (rows, shapes):
            res, model, _ = self.go(MOVING, [[("answer", {"text": "ok"})]], work)
            self.assertEqual((res.status, model.goal_checks()), ("done", 0))

    def test_many_shapes_get_advice_but_are_all_drawn(self):
        shapes = [[drag(30 * i, 100, 30 * i + 20, 160)] for i in range(30)]
        res, model, d = self.go(MOVING, [[("answer", {"text": "ok"})]], shapes)
        self.assertEqual((res.status, len(d.inputs), model.goal_checks()), ("done", 30, 3))
        self.assertIn("12 drags in a row", texts(model.sent[-1]))

    def test_open_and_close_the_same_menu(self):
        menu = lambda inputs: [len(inputs) % 2] * 50
        res, model, _ = self.go(menu, [[click(100, 100)]], listens=True)
        self.assertEqual(res.status, "done")
        self.assertLessEqual(res.steps, 10)

    def test_several_actions_in_one_reply(self):
        res, _, _ = self.go(MOVING, [[drag(1, 1, 200, 200), SAVE]], listens=True)
        self.assertEqual((res.status, res.steps), ("done", 4))

    def test_off_and_dry_run(self):
        res, model, d = self.go(STILL, [[click(100, 100)]], prof=profile(repeat_limit=0))
        self.assertEqual((res.status, len(d.inputs), model.goal_checks()), ("max_steps", 40, 0))
        res, model, _ = self.go(STILL, [[click(100, 100)]], dry_run=True)
        self.assertEqual((res.status, model.goal_checks()), ("max_steps", 0))

    def test_lowest_limit(self):
        work = [[click(100, 100)], [("key", {"keys": "down"})], [click(500, 500)], [("type", {"text": "x"})]]
        done = [[("answer", {"text": "ok"})]]
        res, model, _ = self.go(MOVING, done, work, prof=profile(repeat_limit=1))
        self.assertEqual((res.status, model.goal_checks()), ("done", 0))
        res, _, d = self.go(STILL, [[click(100, 100)]], prof=profile(repeat_limit=1))
        self.assertEqual((res.status, len(d.inputs)), ("stuck", 3))

    def test_steps_left(self):
        res, model, _ = self.go(MOVING, [[click(100, 100)]], max_steps=12)
        notes = [i + 1 for i, m in enumerate(model.sent) if "replies are left" in latest(m)]
        last = [i + 1 for i, m in enumerate(model.sent) if "your last reply" in latest(m)]
        self.assertEqual((notes, last), ([10], [12]))
        _, model, _ = self.go(MOVING, [[click(100, 100)]], max_steps=5)
        self.assertNotIn("replies are left", texts(model.sent[-1]))

    def test_log_has_the_check(self):
        from clickwright.agent import Agent
        with tempfile.TemporaryDirectory() as tmp:
            res = Agent(profile(), MovingDesktop(STILL), RepeatingModel([], [[click(1, 1)]], "ok"), runs_dir=tmp,
                        verbose=False).run("t")
            run = Path(res.run_dir)
            steps = [json.loads(x) for x in (run / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([s["step"] for s in steps if s.get("goal_check")], [5])
            self.assertEqual(json.loads((run / "summary.json").read_text(encoding="utf-8"))["goal_checks"], 1)


class Tiles(unittest.TestCase):
    W, H = 100, 50     # not a multiple of the tile size

    def shot(self, *dots):
        buf = bytearray(b"\xff" * (self.W * self.H * 4))
        for x, y in dots:
            buf[(y * self.W + x) * 4] = 0
        return tile_hashes(bytes(buf), self.W, self.H)

    def test_one_pixel_changes_one_tile(self):
        a = self.shot()
        self.assertEqual(len(a), 7 * 4)
        for x, y in ((0, 0), (17, 40), (99, 49)):
            diff = [i for i, (p, q) in enumerate(zip(a, self.shot((x, y)))) if p != q]
            self.assertEqual(diff, [y // TILE * 7 + x // TILE])

    def test_the_pointer_does_not_count(self):
        d = FakeDesktop(region=Rect(0, 0, 1280, 800))

        def obs(pointer, *drawn):
            o = d.observe(1280)
            o.cursor = pointer
            o.tiles = [0] * (80 * 50)
            for x, y in (pointer, *drawn):
                o.tiles[y // TILE * 80 + x // TILE] = 1
            return o
        w = RepeatWatch()
        w.start(obs((100, 100)))
        self.assertEqual(w._look(obs((900, 700))), "none")
        self.assertEqual(w._look(obs((900, 700), (400, 400))), "small")
        self.assertEqual(w._look(obs((900, 700))), "none")      # back to a look it had
        big = [(x, 32) for x in range(0, 1280, 16)]
        self.assertEqual(w._look(obs((900, 700), *big)), "new")
        self.assertEqual(w._look(obs((900, 700))), "seen")

    def test_profile_setting(self):
        from clickwright.config import load_profile
        self.assertEqual(Profile(name="x", model="m").repeat_limit, 3)
        with tempfile.TemporaryDirectory() as tmp:
            for value, ok in (("0", True), ("5", True), ("-1", False), ("2.5", False), ("true", False)):
                f = Path(tmp) / "p.toml"
                f.write_text(f'model = "m"\nrepeat_limit = {value}\n', encoding="utf-8")
                if ok:
                    self.assertEqual(load_profile(f).repeat_limit, int(value))
                else:
                    with self.assertRaisesRegex(ValueError, "repeat_limit"):
                        load_profile(f)


if __name__ == "__main__":
    unittest.main()
