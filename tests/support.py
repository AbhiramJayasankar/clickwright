"""Shared fakes for the offline tests: a scripted model and a desktop that only records input.

Neither needs Windows, a network or a screen."""
import base64
import json
import random
import sys
import unittest

from clickwright import png
from clickwright.config import Profile
from clickwright.driver import Driver, Observation
from clickwright.geometry import Frame, Rect
from clickwright.llm import Completion

windows_only = unittest.skipUnless(sys.platform == "win32", "needs the Windows backend")


def profile(**kw):
    kw.setdefault("coords", "pixels")
    return Profile(name="test", model="fake", **kw)


def call(name, args, call_id="c1"):
    """One OpenAI-style tool call. args may be a dict or the raw argument text."""
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": args if isinstance(args, str) else json.dumps(args)}}


class ScriptedClient:
    """Each script entry is a reply text, a list of (name, args) tool calls, a Completion or an
    exception to raise. `sent` keeps a copy of the messages of every request, failed ones too."""

    def __init__(self, *script):
        self.script = list(script)
        self.sent = []
        self.total = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "cost_usd": 0.0,
                      "calls": 0, "latency": 0.0}

    def complete(self, messages, tools=None, **kw):
        self.sent.append(json.loads(json.dumps(messages)))
        self.total["calls"] += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, Completion):
            return item
        if isinstance(item, str):
            return Completion(item, [], "", "stop", {}, 0.0, 1)
        calls = [call(n, a, f"call{i}") for i, (n, a) in enumerate(item)]
        return Completion("", calls, "", "tool_calls", {}, 0.0, 1)


class FakeDesktop(Driver):
    """A desktop made of window dicts, front to back. Every input lands in `inputs`."""
    name = "fake"

    def __init__(self, windows=(), region=Rect(0, 0, 1920, 1200), image=(1280, 800), focused=None,
                 noise_bytes=0, password=False, look=None):
        self.windows = list(windows)
        self.frame = Frame(region, *image)
        self.focused = focused if focused is not None else (self.windows[0] if self.windows else None)
        self.password = password
        self.look = look or len     # what the screen shows, as a function of the inputs so far
        self.inputs = []
        self.zooms = []
        self._png = png.encode_rgb(bytes(12), 2, 2) + random.Random(5).randbytes(noise_bytes)

    def observe(self, max_long_edge):
        return Observation(self._png, self.frame, (5, 5), dict(self.focused) if self.focused else None,
                           look=self.look(self.inputs))

    def zoom(self, region, max_long_edge):
        self.zooms.append(region)
        return self._png, 2, 2

    def window_at(self, x, y):
        return next((w for w in self.windows if w["rect"].contains(x, y)), None)

    def foreground(self):
        return self.focused

    def focused_is_password(self):
        return self.password

    def click(self, x, y, button="left", clicks=1, modifiers=()):
        self.inputs.append(("click", x, y))

    def move(self, x, y):
        self.inputs.append(("move", x, y))

    def drag(self, x1, y1, x2, y2):
        self.inputs.append(("drag", x1, y1, x2, y2))

    def scroll(self, x, y, direction, amount):
        self.inputs.append(("scroll", x, y, direction, amount))

    def type_text(self, text):
        self.inputs.append(("type", text))

    def key(self, keys, repeat=1):
        self.inputs.append(("key", keys, repeat))

    def wait(self, seconds):
        pass

    def settle(self):
        pass


def window(process, title="", rect=Rect(0, 0, 1920, 1200), hwnd=1, occluder=True):
    return {"hwnd": hwnd, "process": process, "title": title, "rect": rect, "occluder": occluder}


def run_agent(driver, client, prof=None, **kw):
    from clickwright.agent import Agent
    agent = Agent(prof or profile(), driver, client, log=False, verbose=False,
                  max_steps=kw.pop("max_steps", 10), **kw)
    return agent, agent.run("test task")


def live_images(messages):
    return [p for m in messages if isinstance(m["content"], list) for p in m["content"]
            if p.get("type") == "image_url"]


def png_of(part):
    return base64.b64decode(part["image_url"]["url"].split(",", 1)[1])


def told(messages):
    """The newest result of the model's tool calls."""
    return next(m["content"] for m in reversed(messages) if m["role"] == "tool")


def texts(messages):
    """All text the model was sent, as one string."""
    out = []
    for m in messages:
        if isinstance(m["content"], str):
            out.append(m["content"])
        else:
            out += [p["text"] for p in m["content"] if p.get("type") == "text"]
    return "\n".join(out)
