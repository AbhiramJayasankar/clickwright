"""The agent loop: what the model is sent, and when a run ends by itself. Every model here is a script,
so this says nothing about how a real one behaves."""
import types
import unittest
from unittest import mock

from clickwright import cli, driver
from clickwright.driver import WindowsDriver
from clickwright.llm import Completion
from support import FakeDesktop, ScriptedClient, call, live_images, profile, run_agent, told, window, windows_only

STILL = lambda inputs: 0        # nothing the agent does shows
FINISH = [("finish", {"answer": "ok"})]


def act(*actions):
    return [("act", {"actions": [{"action": n, **args} for n, args in actions]})]


def click(x=100, y=100):
    return "click", {"x": x, "y": y}


class ForEver(ScriptedClient):
    """Repeats its replies for ever. Finishes when the newest message holds `until`."""

    def __init__(self, *replies, until=None):
        super().__init__()
        self.replies, self.until, self.turn = replies, until, 0

    def complete(self, messages, tools=None, **kw):
        stop = self.until and any(self.until in str(m["content"]) for m in messages[-2:])
        self.script = [FINISH if stop else self.replies[self.turn % len(self.replies)]]
        self.turn += 1
        return super().complete(messages, tools, **kw)


def go(client, look=None, prof=None, **kw):
    d = FakeDesktop([window("a.exe")], look=look)
    agent, res = run_agent(d, client, prof, **kw)
    return res, d, agent


class WhatIsSent(unittest.TestCase):
    def test_only_the_newest_screenshot_and_nothing_the_picture_shows(self):
        client = ScriptedClient(act(click()), act(click(), ("type", {"text": "x"})), FINISH)
        go(client)
        for sent in client.sent:
            self.assertEqual(len(live_images(sent)), 1)
        self.assertEqual([m["role"] for m in client.sent[2]],
                         ["system", "user", "assistant", "tool", "assistant", "tool", "user"])
        self.assertEqual(client.sent[2][1]["content"], "Task: test task")
        self.assertEqual(told(client.sent[2]), "ok")
        self.assertEqual([p["type"] for p in client.sent[2][-1]["content"]], ["image_url"])

    def test_earlier_messages_never_change_so_the_cache_keeps_working(self):
        client = ScriptedClient(*[act(click(i, i)) for i in range(1, 8)], FINISH)
        go(client)
        for old, new in zip(client.sent[1:], client.sent[2:]):
            self.assertEqual(old[:-1], new[:len(old) - 1])      # all but the screenshot that was replaced

    def test_an_unchanged_screen_is_not_sent_again(self):
        client = ScriptedClient(act(click()), act(("wait", {"n": 1})), FINISH)
        go(client, STILL)
        self.assertEqual(client.sent[2][-1], {"role": "tool", "tool_call_id": "call0",
                                              "content": "ok. The screen did not change."})
        self.assertEqual(len(live_images(client.sent[2])), 1)

    def test_a_zoom_is_sent_for_one_reply_and_the_screenshot_stays(self):
        look = act(("zoom", {"x": 10, "y": 10, "x2": 200, "y2": 100}))
        client = ScriptedClient(look, look, act(click()), FINISH)
        go(client)
        self.assertEqual([len(live_images(m)) for m in client.sent], [1, 2, 2, 1])
        self.assertEqual(client.sent[1][-1]["content"][0]["text"], "Zoom:")

    def test_text_mode(self):
        import json
        say = lambda *a: json.dumps({"actions": [{"action": n, **args} for n, args in a]})
        client = ScriptedClient(say(click()), say(click(9999, 1), click()), say(("wait", {})),
                                '{"action": "finish", "answer": "ok"}')
        res, d, _ = go(client, prof=profile(output="json_text"))
        self.assertEqual((res.status, len(d.inputs)), ("done", 1))
        self.assertIn("outside the screenshot", client.sent[2][-1]["content"])
        self.assertIn("(1 after it not run)", client.sent[2][-1]["content"])
        self.assertIn("did not change", client.sent[3][-1]["content"])

    def test_a_cut_off_call_is_not_sent_back_broken(self):
        # Some providers refuse every later request over it.
        cut = Completion("", [call("act", '{"actions": [{"action": "type", "text": "long')], "", "length", {}, 0, 1)
        client = ScriptedClient(cut, FINISH)
        res, d, _ = go(client)
        self.assertEqual((res.status, d.inputs), ("done", []))
        self.assertEqual(client.sent[1][-2]["tool_calls"][0]["function"]["arguments"], "{}")
        self.assertIn("act:", told(client.sent[1]))

    def test_several_calls_in_one_reply_each_get_their_result(self):
        client = ScriptedClient(act(click()) + act(click(9999, 1)) + act(click()), FINISH)
        _, d, _ = go(client)
        results = [m["content"] for m in client.sent[1] if m["role"] == "tool"]
        self.assertEqual((len(d.inputs), len(results), results[0]), (1, 3, "ok"))
        self.assertIn("outside", results[1])
        self.assertIn("not run", results[2])

    def test_old_steps_leave_a_long_run(self):
        client = ForEver(act(click()))
        res, d, agent = go(client, max_steps=130)
        self.assertEqual((res.status, len(d.inputs)), ("max_steps", 130))
        replies = [sum(m["role"] == "assistant" for m in sent) for sent in client.sent]
        self.assertEqual(max(replies), 40)
        self.assertEqual(sum(b < a for a, b in zip(replies, replies[1:])), 5)     # rarely, 21 at a time
        last = client.sent[-1]
        self.assertEqual(last[1]["content"], "Task: test task")
        self.assertEqual(sum(m["content"] == "[earlier steps left out]" for m in last), 1)
        self.assertEqual(len(live_images(last)), 1)
        for a, b in zip(last, last[1:]):        # every call is still followed by its result
            self.assertEqual("tool_calls" in a, b["role"] == "tool")


class Stopping(unittest.TestCase):
    """Models that finish the work but don't stop."""

    def test_the_task_comes_up_again_every_ten_steps(self):
        client = ForEver(act(click()), until="If the screen shows this done, finish now: test task")
        res, _, _ = go(client, max_steps=40)
        self.assertEqual((res.status, res.steps), ("done", 10))

    def test_the_last_step(self):
        client = ForEver(act(click()), until="This is your last step")
        res, _, _ = go(client, max_steps=7)
        self.assertEqual((res.status, res.steps), ("done", 7))

    def test_a_run_that_changes_nothing_gets_a_hint_and_then_ends(self):
        client = ForEver(act(click()))
        res, d, _ = go(client, STILL, max_steps=40)
        self.assertEqual((res.status, len(d.inputs)), ("stuck", 6))
        self.assertIn("3 replies in a row changed nothing", told(client.sent[3]))
        res, _, _ = go(ForEver(act(click()), until="changed nothing"), STILL)
        self.assertEqual((res.status, res.steps), ("done", 4))

    def test_waiting_looking_and_dry_runs_are_not_idle(self):
        poll = [act(("key", {"text": "f5"})), act(("wait", {"n": 5}))]
        for replies in (poll, [act(("zoom", {"x": 1, "y": 1, "x2": 90, "y2": 90}))]):
            self.assertEqual(go(ForEver(*replies), STILL, max_steps=30)[0].status, "max_steps")
        self.assertEqual(go(ForEver(act(click())), STILL, max_steps=30, dry_run=True)[0].status, "max_steps")

    def test_one_change_starts_the_count_again(self):
        res, _, _ = go(ForEver(act(click())), lambda inputs: len(inputs) // 5, max_steps=30)
        self.assertEqual(res.status, "max_steps")


@windows_only
class Scenes(unittest.TestCase):
    """The Paint run of 0.1.0 in the simulator, and work that repeats for a good reason."""

    def simulate(self, scene, model, max_steps=40):
        from clickwright.agent import Agent
        from clickwright.sim import SimDriver
        d = SimDriver(scene)
        res = Agent(profile(), d, model, max_steps=max_steps, log=False, verbose=False).run(scene.task)
        return res, *scene.check(res.answer)

    def at(self, widget):
        r = widget.rect
        return click(round((r.left + r.width / 2) / 1.5), round((r.top + r.height / 2) / 1.5))

    def test_paint_ends_at_the_reminder(self):
        from clickwright.sim import PaintScene
        sc = PaintScene(0)
        line = "drag", {"x": 300, "y": 300, "x2": 700, "y2": 300}
        model = ForEver(act(line), act(("key", {"text": "ctrl+s"})), until="If the screen shows this done")
        res, _, details = self.simulate(sc, model)
        self.assertEqual((res.status, res.steps), ("done", 10), details)
        self.assertGreater(details["saves"], 0)

    def test_pressing_a_dead_button_ends(self):
        from clickwright.sim import ApplyScene
        sc = ApplyScene(0)
        res, _, details = self.simulate(sc, ForEver(act(self.at(sc.apply))))
        self.assertEqual((res.status, details["applies"]), ("stuck", 7))

    def test_one_button_many_times(self):
        from clickwright.sim import StepperScene
        sc = StepperScene(0)
        model = ScriptedClient(*[act(self.at(sc.plus))] * (sc.target - 1), [("finish", {"answer": str(sc.target)})])
        self.assertTrue(self.simulate(sc, model)[1])


class Settle(unittest.TestCase):
    """Waiting for the screen, on a made-up clock."""

    def settle(self, screen):
        clock = types.SimpleNamespace(t=0.0)
        fake = types.SimpleNamespace(monotonic=lambda: clock.t, sleep=lambda s: setattr(clock, "t", clock.t + s))
        d = WindowsDriver.__new__(WindowsDriver)
        d._before, d._glance = screen(0), lambda: screen(clock.t)
        with mock.patch.object(driver, "time", fake):
            d.settle()
        return clock.t

    def test_how_long_it_waits(self):
        for name, screen, low, high in (
                ("no effect", lambda t: 0, 0.6, 0.7),
                ("at once", lambda t: t > 0, 0.2, 0.35),
                ("a menu after 0.4 s", lambda t: t > 0.4, 0.6, 0.75),
                ("an animation of 1 s", lambda t: int(min(t, 1) * 20), 1.2, 1.35),
                ("a video", lambda t: t, 3.0, 3.1),
                ("the window closed", lambda t: 1 if t < 0.1 else None, 0.3, 0.45)):
            with self.subTest(name):
                t = self.settle(screen)
                self.assertGreaterEqual(t, low - 1e-6)
                self.assertLessEqual(t, high)

    def test_every_action_of_a_reply_is_waited_for(self):
        d = FakeDesktop([window("a.exe")])
        d.settle = lambda: d.inputs.append("settle")
        run_agent(d, ScriptedClient(act(click(), ("type", {"text": "x"}), ("wait", {})), FINISH))
        self.assertEqual([i if i == "settle" else i[0] for i in d.inputs], ["click", "settle", "type", "settle"])


@windows_only
class RealScreen(unittest.TestCase):
    def test_looking_and_waiting(self):
        # Reads the real screen and moves the pointer a little, but presses nothing.
        import time
        d = WindowsDriver("monitor:0", protect=lambda w: False)
        a = d.observe(1260)
        self.assertLessEqual(max(a.frame.image_w, a.frame.image_h), 1260)
        self.assertTrue(a.same_screen(a))
        left, top = a.frame.region.left, a.frame.region.top
        for x in (200, 300):
            t0 = time.monotonic()
            d.move(left + x, top + 200)
            d.settle()
            self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(d.observe(1260).cursor, (left + 300, top + 200))


class CommandLine(unittest.TestCase):
    def test_a_task_needs_no_command(self):
        for argv, task in ((["open notepad"], ["open notepad"]), (["open", "notepad"], ["open", "notepad"]),
                           (["--deny", "slack", "open notepad", "--max-steps", "5"], ["open notepad"]),
                           (["run", "check"], ["check"]), ([], []), (["--protect-existing"], [])):
            with self.subTest(argv):
                args = cli.parse(argv)
                self.assertEqual((args.fn, args.task), (cli.cmd_run, task))
        self.assertIs(cli.parse(["sim", "--scene", "menu"]).fn, cli.cmd_sim)

    def test_a_mistyped_command_is_not_a_task(self):
        with mock.patch("sys.stderr"), self.assertRaises(SystemExit):
            cli.parse(["calibrat"])

    @windows_only
    def test_asks_for_tasks_one_after_the_other(self):
        from clickwright.agent import Agent, RunResult
        from clickwright.win import windows
        ran, shown = [], []

        def run(agent, task):
            ran.append(task)
            agent.safety.kill_switch.event.set()        # stopped by the user: the next one still starts
            return RunResult("stopped")
        switch = types.SimpleNamespace(event=mock.Mock(), registered=True, stop=lambda: shown.append("switch off"))
        safety = types.SimpleNamespace(kill_switch=switch, is_protected=lambda w: False)
        with mock.patch.object(cli, "_ask_task", side_effect=["one", "two", ""]), \
                mock.patch.object(cli, "_safety", return_value=safety), \
                mock.patch.object(cli, "_finish"), mock.patch.object(Agent, "run", run), \
                mock.patch.object(Agent, "__init__", lambda self, *a, safety, **k: setattr(self, "safety", safety)), \
                mock.patch.object(driver, "WindowsDriver"), \
                mock.patch.object(windows, "minimise_terminal", lambda: 7), \
                mock.patch.object(windows, "restore", shown.append):
            cli.main([])
        self.assertEqual((ran, shown), (["one", "two"], [7, 7, "switch off"]))
        self.assertEqual(switch.event.clear.call_count, 2)


if __name__ == "__main__":
    unittest.main()
