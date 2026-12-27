"""Turning model replies into actions: spellings, bad values, text replies."""
import json
import unittest

from clickwright import actions as A
from clickwright.llm import Completion
from support import FakeDesktop, ScriptedClient, call, profile, run_agent, window


def one(name, args):
    acts = A.from_tool_calls([call(name, args)])
    assert len(acts) == 1
    return acts[0]


class ToolCalls(unittest.TestCase):
    def test_every_alias_gives_a_known_action(self):
        args = {"x": 1, "y": 2, "x1": 1, "y1": 2, "x2": 3, "y2": 4, "text": "a", "keys": "a", "direction": "up"}
        for alias, (name, implied) in A._ALIASES.items():
            with self.subTest(alias):
                # click reads "text" as held keys, as Anthropic's tool does
                act = one(alias, args)
                self.assertIsNone(act.error)
                self.assertEqual(act.name, name)
                for k, v in implied.items():
                    self.assertEqual(act.args[k], v)

    def test_names_ignore_case_dashes_and_spaces(self):
        for name in ("Left-Click", "LEFT CLICK", " left_click "):
            self.assertEqual(one(name, {"x": 1, "y": 2}).name, "click", name)
            wrapped = one("computer", {"action": name, "coordinate": [1, 2]})
            self.assertEqual((wrapped.name, wrapped.error), ("click", None), name)

    def test_coordinate_spellings(self):
        for args in ({"x": 7, "y": 9}, {"x": "7", "y": " 9 "}, {"coordinate": [7, 9]}, {"point": "(7, 9)"},
                     {"position": {"x": 7, "y": 9}}, {"start_box": "[7, 9, 30, 40]"}):
            with self.subTest(args):
                act = one("click", args)
                self.assertEqual((act.args["x"], act.args["y"]), (7, 9))
        self.assertEqual(one("click", {"x": "0.25", "y": 0.5}).args["x"], 0.25)

    def test_drag_and_zoom_spellings(self):
        want = {"x1": 1, "y1": 2, "x2": 30, "y2": 40}
        self.assertEqual(one("drag", want).args, want)
        self.assertEqual(one("drag", {"from": [1, 2], "to": [30, 40]}).args, want)
        self.assertEqual(one("zoom", {"region": [1, 2, 30, 40]}).args, want)
        self.assertIn("x2 > x1", one("zoom", {"x1": 30, "y1": 2, "x2": 1, "y2": 40}).error)

    def test_values_are_limited(self):
        at = {"x": 1, "y": 1}
        self.assertEqual(one("scroll", {**at, "direction": "DOWN", "amount": 99}).args["amount"], 15)
        self.assertEqual(one("scroll", {**at, "amount": 0}).args, {**at, "direction": "down", "amount": 1})
        self.assertEqual(one("key", {"keys": ["ctrl", "s"], "repeat": 999}).args, {"keys": "ctrl+s", "repeat": 50})
        self.assertEqual(one("wait", {"seconds": 600}).args["seconds"], 30.0)
        self.assertEqual(one("wait", {}).args["seconds"], 1.0)

    def test_bad_values_become_errors_not_crashes(self):
        bad = [("click", {"x": 1}), ("click", {"x": True, "y": 1}), ("click", {"x": None, "y": 1}),
               ("click", {"x": "left", "y": 1}), ("click", {"x": 1, "y": 1, "clicks": 4}),
               ("click", {"x": 1, "y": 1, "button": "side"}), ("type", {"text": ""}), ("type", {"text": 5}),
               ("key", {"keys": " "}), ("scroll", {"x": 1, "y": 1, "direction": "sideways"}),
               ("launch_missiles", {}), ("", {}),
               ("click", '{"x": 1, "y": '), ("click", "[1, 2]"), ("click", "null"), ("click", '"x"')]
        for name, args in bad:
            with self.subTest(name=name, args=args):
                act = one(name, args)
                self.assertTrue(act.error)
                self.assertEqual(act.args, {})
                self.assertEqual(act.call_id, "c1")

    def test_infinite_and_nan_numbers_are_errors(self):
        # Python's JSON reader accepts all of these.
        for raw in ('{"x": NaN, "y": 1}', '{"x": 1, "y": Infinity}', '{"x": 1e999, "y": 1}',
                    '{"x": 1, "y": 1, "clicks": Infinity}'):
            with self.subTest(raw):
                self.assertTrue(one("click", raw).error)
        self.assertTrue(one("scroll", '{"x": 1, "y": 1, "amount": Infinity}').error)
        self.assertTrue(one("key", '{"keys": "a", "repeat": -Infinity}').error)

    def test_arguments_sent_as_an_object(self):
        # Some local servers send an object where OpenAI sends a string.
        tc = {"id": "a", "function": {"name": "click", "arguments": {"x": 3, "y": 4}}}
        self.assertEqual(A.from_tool_calls([tc])[0].args["x"], 3)

    def test_calls_without_an_id_still_get_their_result(self):
        reply = Completion("", [call("click", {"x": 10, "y": 10}, None), call("screenshot", {}, "")], "",
                           "tool_calls", {}, 0.0, 1)
        client = ScriptedClient(reply, [("answer", {"text": "ok"})])
        _, res = run_agent(FakeDesktop([window("a.exe")]), client)
        self.assertEqual(res.status, "done")
        asked = [tc["id"] for m in client.sent[1] for tc in m.get("tool_calls", [])]
        told = [m["tool_call_id"] for m in client.sent[1] if m["role"] == "tool"]
        self.assertTrue(all(asked))
        self.assertEqual(len(set(asked)), 2)
        self.assertEqual(told, asked)


class TwoTools(unittest.TestCase):
    """What the model is offered: act with a list of actions, and finish."""

    def test_what_is_offered_is_understood(self):
        tools = {t["function"]["name"]: t["function"]["parameters"] for t in A.tool_schemas("pixels")}
        self.assertEqual(list(tools), ["act", "finish"])
        names = tools["act"]["properties"]["actions"]["items"]["properties"]["action"]["enum"]
        at = {"x": 1, "y": 2, "x2": 30, "y2": 40, "text": "a", "n": 2}
        acts = A.from_tool_calls([call("act", {"actions": [{"action": n, **at} for n in names]})])
        self.assertEqual([a.error for a in acts], [None] * len(names))
        got = {n: a.args for n, a in zip(names, acts)}
        self.assertEqual(got["click"], {"x": 1, "y": 2, "button": "left", "clicks": 1, "modifiers": []})
        self.assertEqual((got["double_click"]["clicks"], got["right_click"]["button"]), (2, "right"))
        for n in ("drag", "zoom"):
            self.assertEqual(got[n], {"x1": 1, "y1": 2, "x2": 30, "y2": 40})
        self.assertEqual(got["scroll"], {"x": 1, "y": 2, "direction": "down", "amount": 2})
        self.assertEqual((got["type"], got["key"], got["wait"]),
                         ({"text": "a"}, {"keys": "a", "repeat": 2}, {"seconds": 2.0}))
        self.assertEqual(one("finish", {"answer": "42", "success": False}).args, {"text": "42", "success": False})

    def test_scroll_up_and_held_keys(self):
        up = one("act", {"actions": [{"action": "scroll", "x": 1, "y": 2, "n": -4}]})
        self.assertEqual((up.args["direction"], up.args["amount"]), ("up", 4))
        for text, held in (("ctrl", ["ctrl"]), ("Ctrl+Shift", ["Ctrl", "Shift"]), ("Save button", []), ("", [])):
            got = one("act", {"actions": [{"action": "click", "x": 1, "y": 2, "text": text}]})
            self.assertEqual(got.args["modifiers"], held, text)

    def test_other_ways_to_write_the_list(self):
        click = {"action": "click", "x": 1, "y": 2}
        for args in ({"actions": json.dumps([click])}, {"actions": click}, click):
            self.assertEqual((one("act", args).name, one("act", args).error), ("click", None), args)
        for args in ({}, {"actions": []}, {"actions": "click"}, {"actions": [5]}, {"actions": [{"x": 1}]}):
            self.assertTrue(one("act", args).error, args)

    def test_json_replies(self):
        acts = A.from_text('{"actions": [{"action": "key", "text": "win"}, {"action": "finish", "answer": "ok"}]}')
        self.assertEqual([(a.name, a.args.get("text")) for a in acts], [("key", None), ("answer", "ok")])


class TextReplies(unittest.TestCase):
    def names(self, text):
        return [(a.name, a.args.get("text")) for a in A.from_text(text)]

    def test_openai_style_object_in_text(self):
        acts = A.from_text('{"name": "click", "arguments": "{\\"x\\": 5, \\"y\\": 6}"}')
        self.assertEqual((acts[0].name, acts[0].args["x"], acts[0].args["y"]), ("click", 5, 6))

    def test_one_bad_action_keeps_the_others(self):
        acts = A.from_text('{"actions": [{"action": "click", "x": 1, "y": 2}, {"action": "fly"}, 7, '
                           '{"action": "key", "keys": "enter"}]}')
        self.assertEqual([(a.name, bool(a.error)) for a in acts], [("click", False), ("fly", True), ("key", False)])

    def test_a_quote_mark_in_the_prose_does_not_hide_the_json(self):
        text = 'The 15" monitor is selected. {"action": "type", "text": "say \\"hi\\" {now}"}'
        self.assertEqual(self.names(text), [("type", 'say "hi" {now}')])

    def test_code_fences_inside_typed_text_are_kept(self):
        text = "```json\n" + json.dumps({"action": "type", "text": "```python\nprint(1)\n```"}) + "\n```"
        self.assertEqual(self.names(text), [("type", "```python\nprint(1)\n```")])

    def test_an_action_that_is_an_object_is_an_error(self):
        for text in ('{"action": {"type": "click", "x": 1, "y": 2}}', '{"actions": [{"action": 5}]}',
                     '{"name": ["click"], "arguments": {}}'):
            with self.subTest(text):
                acts = A.from_text(text)
                self.assertEqual(len(acts), 1)
                self.assertTrue(acts[0].error)

    def test_other_json_is_skipped(self):
        self.assertEqual(self.names('Seen: {"rows": 3} and {broken}. {"action": "type", "text": "a"}'),
                         [("type", "a")])
        self.assertEqual(self.names('{"actions": [{"action": "type", "text": "cut o'), [])
        for empty in ("", None, "{}", '{"actions": []}'):
            self.assertEqual(A.from_text(empty), [])

    def test_only_the_first_object_with_actions_runs(self):
        self.assertEqual(self.names('{"action": "type", "text": "a"}\n{"action": "type", "text": "b"}'),
                         [("type", "a")])

    def test_function_style(self):
        acts = A.from_text("drag(1, 2, 30, 40) scroll(x=5, y=6, direction='up', amount=2) key('ctrl+s') wait(3)")
        self.assertEqual([(a.name, a.args) for a in acts], [
            ("drag", {"x1": 1, "y1": 2, "x2": 30, "y2": 40}),
            ("scroll", {"x": 5, "y": 6, "direction": "up", "amount": 2}),
            ("key", {"keys": "ctrl+s", "repeat": 1}),
            ("wait", {"seconds": 3.0})])

    def test_an_equals_sign_inside_quotes_is_text(self):
        self.assertEqual(self.names("type('a=1')"), [("type", "a=1")])
        self.assertEqual(self.names('answer("The result is x = 5")'), [("answer", "The result is x = 5")])


    def test_prose_with_brackets_does_not_end_the_run(self):
        for text in ("We are nearly done (one field left).", "The answer (B) looks right", "I will stop (for now)"):
            with self.subTest(text):
                self.assertEqual(self.names(text), [])
        self.assertEqual(self.names("done()"), [("answer", "")])
        self.assertEqual(self.names("answer(text='42')"), [("answer", "42")])


class NoAction(unittest.TestCase):
    """What the loop does with replies that hold no action."""

    def run_with(self, *script, **kw):
        client = ScriptedClient(*script)
        return client, run_agent(FakeDesktop([window("a.exe")]), client, profile(**kw))[1]

    def test_three_empty_replies_end_the_run(self):
        client, res = self.run_with("hmm", "", "let me think")
        self.assertEqual((res.status, len(client.sent)), ("stuck", 3))

    def test_the_count_starts_again_after_an_action(self):
        _, res = self.run_with("hmm", "hmm", [("screenshot", {})], "hmm", "hmm", [("answer", {"text": "x"})])
        self.assertEqual(res.status, "done")

    def test_a_cut_off_reply_is_named_as_such(self):
        cut = Completion("I am thinking", [], "", "length", {}, 0.0, 1)
        client, _ = self.run_with(cut, [("answer", {"text": "x"})])
        self.assertIn("cut off", client.sent[1][-1]["content"])

    def test_text_can_be_the_answer_when_the_profile_says_so(self):
        _, res = self.run_with("The code is 42.", end_mode="no_tool_call")
        self.assertEqual((res.status, res.answer), ("done", "The code is 42."))

    def test_five_failing_replies_end_the_run(self):
        client, res = self.run_with(*[[("click", {"x": 9999, "y": 1})]] * 5)
        self.assertEqual((res.status, len(client.sent)), ("stuck", 5))


if __name__ == "__main__":
    unittest.main()
