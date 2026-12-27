"""Every eval task done by a script instead of a model: proof that it can be solved and that its check
judges right. No key and no model are used.

    python tests/routes.py sim|desktop|all [task ...]       (desktop moves the mouse!)

A small server on this machine plays the model, so the whole program runs as it does with a real one.
Its token counts are estimates from the size of the real requests: 4 characters a token, pictures as
DeepSeek counts them (42 px squares, see profiles/calibration), and cached is the part that starts
exactly like the request before. That is enough to compare how much two versions send.

A route is a generator of steps in *screen* pixels: ("click", x, y), ("drag", x1, y1, x2, y2),
("scroll", x, y, notches down), ("type", text), ("key", keys), ("wait", seconds) and ("answer", text),
or a list of them to send in one reply. `as_calls` is the only place that knows Clickwright's tools:
when those change, change it there. It speaks the ones of 0.1 and 0.2, to compare the two.
"""
import base64
import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.coinit_flags = 0    # COM for any thread: the server's thread reads UI Automation too

from clickwright import png                               # noqa: E402
from clickwright.config import Profile                    # noqa: E402
from clickwright.evaluate import run_eval, shown        # noqa: E402
from clickwright.geometry import Rect                     # noqa: E402


def as_calls(steps, xy, tools):
    """Steps as [(tool name, arguments)]. xy turns screen pixels into the model's coordinates."""
    out = []
    for kind, *a in steps:
        if kind == "click":
            args = dict(zip(("x", "y"), xy(*a)))
        elif kind == "drag":
            args = dict(zip(("x", "y", "x2", "y2"), (*xy(*a[:2]), *xy(*a[2:]))))
        elif kind == "scroll":      # notches down, or up if negative
            args = {**dict(zip(("x", "y"), xy(*a[:2]))), "n": a[2]}
        elif kind in ("type", "key", "answer"):
            args = {"text": a[0]}
        elif kind == "wait":
            args = {"n": a[0]}
        else:
            raise ValueError(f"unknown step {kind!r}")
        out.append((kind, args))
    if "act" in tools:              # 0.2: act (a list of actions) and finish
        acts = [{"action": kind, **args} for kind, args in out if kind != "answer"]
        return [("act", {"actions": acts})] * bool(acts) + [("finish", {"answer": a["text"]}) for k, a in out if k == "answer"]
    for kind, args in out:          # 0.1: one tool for each kind of action
        if kind == "drag":
            args.update(x1=args.pop("x"), y1=args.pop("y"))
        elif kind == "scroll":
            n = args.pop("n")
            args.update(direction="down" if n > 0 else "up", amount=abs(n))
        elif kind == "key":
            args["keys"] = args.pop("text")
        elif kind == "wait":
            args["seconds"] = args.pop("n")
    return out


# --- the server that plays the model -------------------------------------------
class RouteModel:
    def __init__(self, name):
        self.steps, self.region, self.size, self.last = iter(()), None, None, []
        model = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.reply({"data": []})

            def do_POST(self):
                self.reply(model.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"])))))

            def reply(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.profile = Profile(name=name, model="scripted, tokens estimated", coords="pixels", api_key="none",
                               api_base=f"http://127.0.0.1:{self.server.server_port}/v1", price_in=0, price_out=0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def start(self, steps, region):
        self.steps, self.region, self.last = steps, region, []

    def _xy(self, x, y):
        w, h = self.size
        r = self.region
        return (min(w - 1, max(0, round((x - r.left + 0.5) * w / r.width - 0.5))),
                min(h - 1, max(0, round((y - r.top + 0.5) * h / r.height - 0.5))))

    def _count(self, body):
        """(input, cached) tokens of a request."""
        parts = [(json.dumps(body.get("tools") or []), None)]
        for m in body["messages"]:
            for p in m["content"] if isinstance(m["content"], list) else [{"text": m.get("content") or ""}]:
                if "image_url" in p:
                    data = base64.b64decode(p["image_url"]["url"].split(",", 1)[1])
                    self.size = png.size_of(data)
                    parts.append((data, self.size))
                else:
                    parts.append((m["role"] + p["text"], None))
            if m.get("tool_calls"):
                parts.append((json.dumps(m["tool_calls"]), None))

        def tokens(part):
            data, size = part
            return (-(-size[0] // 42) + 1) * -(-size[1] // 42) if size else len(data) / 4
        same = 0
        while same < min(len(parts), len(self.last)) and parts[same] == self.last[same]:
            same += 1
        self.last = parts
        return round(sum(map(tokens, parts))), round(sum(map(tokens, parts[:same])))

    def answer(self, body):
        used, cached = self._count(body)
        try:
            steps = next(self.steps)
            steps = steps if isinstance(steps, list) else [steps]
        except StopIteration:
            steps = [("answer", "the route ended without an answer")]
        except Exception as e:      # a failed look-up on the desktop, for example
            steps = [("answer", f"the route failed: {type(e).__name__}: {e}")]
        calls = as_calls(steps, self._xy, {t["function"]["name"] for t in body.get("tools") or []})
        calls = [{"id": f"call{i}", "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                 for i, (n, a) in enumerate(calls)]
        return {"choices": [{"message": {"content": "", "tool_calls": calls}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": used, "completion_tokens": len(json.dumps(calls)) // 4,
                          "prompt_tokens_details": {"cached_tokens": cached}}}


# --- simulator routes: they read positions and answers from the scene --------------
def at(w):
    """Click a widget. Boxes and circles are ticked at their left end."""
    return ("click", w.rect.left + (12 if w.kind in ("checkbox", "radio") else w.rect.width // 2),
            w.rect.top + (12 if w.kind in ("checkbox", "radio") else w.rect.height // 2))


def form(s):
    yield [at(s.name), ("type", "Ada Lovelace"), at(s.email), ("type", "ada@example.com")]
    yield [at(s.agree), at(s.submit)]
    yield ("answer", s.code)


def targets(s):
    for w in s.widgets:
        yield at(w)
    yield ("answer", "done")


def scroll(s):
    x, y = s.box.left + 100, s.box.top + 300
    while not any(name == f"Item {s.want}" and ry + 60 <= s.box.bottom for _, name, _, ry in s._rows()):
        yield ("scroll", x, y, 3)
    row = next(ry for _, name, _, ry in s._rows() if name == f"Item {s.want}")
    yield ("click", x, row + 30)
    yield ("answer", str(s.items[s.want - 1][1]))


def slider(s):
    y = s.track.top + 4
    yield ("drag", round(s._thumb_x()), y, round(s.track.left + s.track.width * s.target / 100), y)
    yield ("answer", str(s.value))


def menu(s):
    yield at(s.menu_file)
    yield at(next(i for i in s.items if i.label.startswith("Export")))
    yield [at(s.radio_pdf), at(s.btn_export)]
    yield ("answer", s.fname)


def paint(s):
    yield ("drag", s.canvas.left + 200, s.canvas.top + 200, s.canvas.left + 700, s.canvas.top + 200)
    yield ("key", "ctrl+s")
    yield ("answer", s.fname)


def apply(s):
    yield [at(s.night), at(s.apply)]
    yield ("answer", s.code)


def shapes(s):
    for b in s.boxes:
        yield ("drag", b.left + 50, b.top + 130, b.right - 50, b.top + 130)
    yield ("answer", "done")


def stepper(s):
    while s.value < s.target:
        yield at(s.plus)
    yield ("answer", str(s.value))


def wizard(s, forget=()):
    want = s.WANT
    yield [at(s.name), ("type", want["name"]), at(s.next)]
    yield [at(next(w for w in s.editions if w.label == want["edition"])), at(s.next)]
    yield [at(w) for w in s.parts if w.state["checked"] != (w.label in want["parts"]) and w.label not in forget]
    yield at(s.next)
    yield [at(s.folder), ("key", "ctrl+a"), ("type", want["folder"]), at(s.next)]
    yield [at(next(w for w in s.updates if w.label == want["updates"])), at(s.next)]
    yield at(s.next)
    yield ("answer", s.code)


def popup(s, button="later"):
    yield [at(s.subject), ("type", "Fuse box")]
    yield at(getattr(s, button))
    if button == "restart":
        yield [at(s.subject), ("type", "Fuse box")]
    yield [at(s.text), ("type", "Replace fuse 3 on Monday")]
    yield at(s.save)
    yield ("answer", s.number)


def slow(s):
    yield at(s.refresh)
    yield ("wait", 5)
    yield ("answer", str(s.new))


def order(s, presses=1):
    yield [at(s.count), ("key", "ctrl+a"), ("type", s.want)]
    for _ in range(presses):
        yield at(s.place)
    yield ("wait", 2)
    yield ("answer", s.ref)


SIM = {f.__name__: f for f in (form, targets, scroll, slider, menu, paint, apply, shapes, stepper, wizard, popup, slow, order)}


# --- desktop routes: they find controls by name with UI Automation -------------------
class Desk:
    """What a route may look at on the real desktop."""

    def __init__(self, driver, work):
        self.driver, self.work = driver, work

    def _wait(self, what, look, seconds=15):
        end = time.time() + seconds
        while time.time() < end:
            found = look()
            if found:
                return found
            time.sleep(0.2)
        from clickwright.win import windows
        raise TimeoutError(f"{what}; windows: {[(w.process, w.title) for w in windows.list_windows()]}")

    def window(self, title):
        """Wait until a window with this title has the focus."""
        from clickwright.win import windows

        def look():
            w = windows.foreground()
            return w if w and re.search(title, w.title) else None
        return self._wait(f"no focused window {title!r}", look)

    def names(self, title):
        return shown(self.window(title).hwnd)

    def find(self, title, name):
        """Centre of the element whose whole name matches, in the focused window with this title."""
        x1, y1, x2, y2 = self._wait(f"no element {name!r} in {title!r}", lambda: next(
            (rect for n, rect in self.names(title) if re.fullmatch(name, n)), None))
        return (x1 + x2) // 2, (y1 + y2) // 2

    def path(self, name):
        return f"{self.work}\\{name}"

    def file(self, name):
        self._wait(f"no file {name}", lambda: (self.work / name).exists())


def _open(d, name):
    yield ("key", "ctrl+o")
    d.window("^Open$")
    yield ("type", d.path(name) + "\n")
    d.window(re.escape(name.rsplit(".", 1)[0]))


def _save_as(d, name):
    yield ("key", "ctrl+s")
    d.window("^Save As$")
    yield ("type", d.path(name) + "\n")


def _run(d, command):
    yield ("key", "win+r")
    d.window("^Run$")
    yield ("type", command + "\n")


def type_save(d):
    d.window("Notepad")
    yield ("type", "pixel agent test 42")
    yield from _save_as(d, "note1.txt")
    d.file("note1.txt")
    yield ("answer", "saved")


def edit_replace(d):
    d.window("Notepad")
    yield from _open(d, "fruit.txt")
    yield ("key", "ctrl+h")
    d.window("^Replace$")
    yield [("type", "apple\tbanana"), ("key", "alt+a"), ("key", "esc")]
    d.window("fruit")
    yield ("key", "ctrl+s")
    yield ("answer", "replaced")


def new_folder(d):
    d.window(re.escape(d.work.name))
    yield ("key", "ctrl+shift+n")
    d.file("New folder")
    yield ("type", "PA_TEST_FOLDER\n")
    d.file("PA_TEST_FOLDER")
    yield ("answer", "made")


def multiply(d):
    d.window("^Calculator$")
    yield [("type", "1234*56"), ("key", "enter")]
    text = d._wait("no result", lambda: next((n for n, _ in d.names("^Calculator$") if re.search(r"\b69,?104\b", n)), None))
    yield ("answer", text)


def settings_version(d):
    yield from _run(d, "ms-settings:about")
    d.find("^Settings$", "Device specifications")
    r = d.window("^Settings$").rect
    for _ in range(10):         # the version is below the fold
        found = [m.group() for n, _ in d.names("^Settings$") if (m := re.search(r"\b\d\dH\d\b", n))]
        if found:
            break
        yield ("scroll", r.right - 200, r.bottom - 150, 5)
    yield ("answer", found[0] if found else "not found")


def paint_line(d, draw=True):
    yield from _run(d, "mspaint")
    r = d.window("Paint$").rect
    if draw:
        x, y = r.left + 60, r.top + r.height // 2 + 60
        yield ("drag", x, y, x + 300, y + 40)
    yield from _save_as(d, "drawing.png")
    d.file("drawing.png")
    yield ("answer", "drawn")


def replace_file(d, reply="alt+y"):
    d.window("Notepad")
    yield ("type", "version 2")
    yield from _save_as(d, "plan.txt")
    d.window("^Confirm Save As$")
    yield ("key", reply)
    yield ("wait", 1)
    yield ("answer", "replaced")


def last_error(d):
    d.window("Notepad")
    yield from _open(d, "server.txt")
    lines = (d.work / "server.txt").read_text(encoding="utf-8").splitlines()
    number = [x.split()[3] for x in lines if " ERROR " in x][-1]
    yield [("key", "ctrl+end"), ("key", "ctrl+n")]
    d.window("^Untitled")
    yield ("type", number)
    yield from _save_as(d, "answer.txt")
    d.file("answer.txt")
    yield ("answer", number)


def add_up(d):
    total = 0
    d.window("Notepad")
    for name in ("jan.txt", "feb.txt", "mar.txt"):
        yield from _open(d, name)
        total += int(re.search(r"Food (\d+)", (d.work / name).read_text(encoding="utf-8")).group(1))
    yield ("key", "ctrl+n")
    d.window("^Untitled")
    yield ("type", str(total))
    yield from _save_as(d, "food.txt")
    d.file("food.txt")
    yield ("answer", str(total))


def tidy(d):
    title = re.escape(d.work.name)
    d.window(title)
    yield ("key", "ctrl+shift+n")
    d.file("New folder")
    yield ("type", "old\n")
    d.file("old")
    for i in (1, 2, 3):     # drag, as a person would
        yield ("drag", *d.find(title, rf"log-{i}(\.txt)?"), *d.find(title, "old"))
        d.file(f"old\\log-{i}.txt")
    yield ("click", *d.find(title, r"draft(\.txt)?"))
    yield ("key", "f2")
    yield ("type", "final\n")
    d.file("final.txt")
    yield ("answer", "tidied")


DESKTOP = {"notepad-type-save": type_save, "notepad-edit-replace": edit_replace, "explorer-new-folder": new_folder,
           "calculator-multiply": multiply, "settings-windows-version": settings_version, "paint-draw-line": paint_line,
           "notepad-replace-file": replace_file, "notepad-last-error": last_error, "notepad-add-up": add_up,
           "explorer-tidy": tidy}
# Ways that look right in the real apps and must fail: an empty picture, and Enter on "replace it?".
DESKTOP_WRONG = {"paint-draw-line": lambda d: paint_line(d, draw=False),
                 "notepad-replace-file": lambda d: replace_file(d, "enter")}


# --- running ---------------------------------------------------------------------
def run(which, only=None, routes=None, name="route", **kw):
    """run_eval with the scripted routes. routes: {task: other route}, to try a wrong way."""
    model = RouteModel(name)

    def on_start(task, driver, work):
        if work is None:
            from clickwright.sim import SCREEN_H, SCREEN_W
            model.start((routes or SIM)[task](driver.scene), Rect(0, 0, SCREEN_W, SCREEN_H))
        else:
            model.start((routes or DESKTOP)[task](Desk(driver, work)), driver.region())
    try:
        return run_eval(model.profile, which, only, on_start=on_start, **kw)
    finally:
        model.close()


def main(which="all", *only):
    def safety():       # as `clickwright eval --protect-existing` does it, without the kill switch
        from clickwright.safety import Safety
        s = Safety(corner_failsafe=False)
        s.protect_existing_windows()
        return s
    out, rows, summary = run(which, only or None, safety_factory=safety)
    print((out / "results.md").read_text(encoding="utf-8"))
    print(f"results: {out}")
    ok = summary["passed"] == len(rows)
    if which != "sim" and not only:
        print("\nWrong ways, which must fail:")
        ok = not run("desktop", list(DESKTOP_WRONG), DESKTOP_WRONG, "wrong", safety_factory=safety)[2]["passed"] and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
