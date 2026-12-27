"""What the model provider can see, and which windows the agent may touch."""
import types
import unittest
from unittest import mock

from clickwright import png
from clickwright.driver import WindowsDriver
from clickwright.geometry import Frame, Rect, fit_size
from clickwright.safety import Safety, StopRun
from support import FakeDesktop, ScriptedClient, run_agent, texts, told, window, windows_only

SECRET, PLAIN = (255, 0, 0), (0, 160, 0)   # no plain pixel has any red, so any red left is a leak


class PaintedScreen:
    """Stands in for win.screen: a desktop painted from window rects, scaled by averaging."""

    def __init__(self, stack, size=(360, 240), origin=(0, 0)):
        self.area = Rect(*origin, *size)
        self.stack = stack

    def colour(self, x, y):
        for w in self.stack:
            if w["rect"].contains(x, y) and w.get("occluder", True):
                return SECRET if w["process"] == "secret.exe" else PLAIN
        return PLAIN

    def pixels(self, region, w, h):
        rows = [[self.colour(x, y) for x in range(region.left, region.right)]
                for y in range(region.top, region.bottom)]
        sx, sy = region.width / w, region.height / h
        out = bytearray()
        for iy in range(h):
            ys = range(int(iy * sy), max(int(iy * sy) + 1, min(region.height, int((iy + 1) * sy + 0.999))))
            for ix in range(w):
                xs = range(int(ix * sx), max(int(ix * sx) + 1, min(region.width, int((ix + 1) * sx + 0.999))))
                box = [rows[y][x] for y in ys for x in xs]
                # round up, so a single secret pixel in the box shows
                r, g, b = (-(-sum(c[i] for c in box) // len(box)) for i in range(3))
                out += bytes((b, g, r, 255))
        return bytes(out)

    def capture(self, region, image_w=None, image_h=None, max_long_edge=None, draw_cursor=True):
        if image_w is None:
            image_w, image_h = fit_size(region.width, region.height, max_long_edge)
        cap = types.SimpleNamespace(frame=Frame(region, image_w, image_h), cursor=None,
                                    bgra=self.pixels(region, image_w, image_h))
        cap.png = lambda: png.encode_bgra(cap.bgra, image_w, image_h)
        return cap

    def virtual_screen(self):
        return self.area


class GdiScreen(PaintedScreen):
    """The same desktop drawn and scaled by GDI, with the filter real captures use."""

    def pixels(self, region, w, h):
        from clickwright.win.screen import Canvas
        with Canvas(self.area.width, self.area.height, PLAIN) as c:
            for win in reversed(self.stack):
                if win.get("occluder", True):
                    r = win["rect"]
                    c.rect(r.left - self.area.left, r.top - self.area.top, r.width, r.height,
                           fill=SECRET if win["process"] == "secret.exe" else PLAIN)
            return c.scaled_bgra(w, h, region.left - self.area.left, region.top - self.area.top,
                                 region.width, region.height)


class Win(dict):
    """A window dict that also answers like win.windows.WindowInfo."""
    @property
    def hwnd(self):
        return self["hwnd"]

    def to_dict(self):
        return dict(self)


def driver_for(stack, screen):
    """A WindowsDriver with its Windows modules replaced."""
    d = WindowsDriver.__new__(WindowsDriver)
    d._screen = screen
    d._windows = types.SimpleNamespace(visible_stack=lambda: stack, foreground=lambda: Win(stack[0]),
                                       info=lambda h: next(Win(w) for w in stack if w["hwnd"] == h))
    d.target, d.draw_cursor, d._hwnd = "screen", False, None
    d.protect = Safety(deny_apps=["secret"], corner_failsafe=False).is_protected
    return d


def red_left(data):
    w, h, ch, px = png.decode(data)
    return sum(1 for i in range(0, len(px), ch) if px[i])


def plain_left(data):
    w, h, ch, px = png.decode(data)
    return sum(1 for i in range(0, len(px), ch) if px[i + 1]) / (w * h)


class Redaction(unittest.TestCase):
    screen = PaintedScreen

    def test_no_secret_pixel_survives_any_scaling(self):
        rects = [Rect(37, 41, 101, 67), Rect(0, 0, 90, 60), Rect(200, 150, 160, 90), Rect(-50, -30, 130, 80),
                 Rect(120, 80, 1, 1), Rect(-100, -100, 900, 900)]
        for r in rects:
            stack = [window("secret.exe", rect=r, hwnd=1), window("notepad.exe", rect=Rect(0, 0, 360, 240), hwnd=2)]
            for long_edge in (360, 240, 160, 97):
                with self.subTest(rect=r, long_edge=long_edge):
                    screen = self.screen(stack)
                    self.assertGreater(red_left(screen.capture(screen.area, max_long_edge=long_edge).png()), 0)
                    obs = driver_for(stack, screen).observe(long_edge)
                    self.assertEqual(red_left(obs.png), 0)
                    self.assertEqual(obs.redacted, 1)

    def test_only_the_private_area_is_blacked_out(self):
        stack = [window("secret.exe", rect=Rect(90, 60, 180, 120)),   # a quarter of the screen
                 window("notepad.exe", rect=Rect(0, 0, 360, 240), hwnd=2)]
        obs = driver_for(stack, self.screen(stack)).observe(360)
        self.assertAlmostEqual(plain_left(obs.png), 0.75, delta=0.02)

    def test_monitor_with_negative_coordinates(self):
        stack = [window("secret.exe", rect=Rect(-300, -100, 77, 55)),
                 window("notepad.exe", rect=Rect(-360, -120, 360, 240), hwnd=2)]
        obs = driver_for(stack, self.screen(stack, origin=(-360, -120))).observe(150)
        self.assertEqual(red_left(obs.png), 0)
        self.assertGreater(plain_left(obs.png), 0.9)

    def test_zoom_is_redacted_too(self):
        stack = [window("secret.exe", rect=Rect(110, 90, 40, 30)),
                 window("notepad.exe", rect=Rect(0, 0, 360, 240), hwnd=2)]
        d = driver_for(stack, self.screen(stack))
        for region in (Rect(100, 80, 60, 50), Rect(0, 0, 360, 240), Rect(145, 115, 30, 20)):
            with self.subTest(region):
                data, w, h = d.zoom(region, 200)
                self.assertEqual(png.size_of(data), (w, h))
                self.assertEqual(red_left(data), 0)
                self.assertGreater(plain_left(data), 0)

    def test_a_see_through_window_in_front_does_not_count_as_cover(self):
        front = Rect(0, 0, 360, 240)
        stack = [window("overlay.exe", rect=front, hwnd=1, occluder=False),
                 window("secret.exe", rect=Rect(50, 50, 100, 100), hwnd=2)]
        self.assertEqual(red_left(driver_for(stack, self.screen(stack)).observe(360).png), 0)

    def test_a_covered_private_window_leaves_the_front_window_visible(self):
        stack = [window("notepad.exe", rect=Rect(40, 40, 200, 150), hwnd=1),
                 window("secret.exe", rect=Rect(60, 60, 50, 50), hwnd=2)]
        obs = driver_for(stack, self.screen(stack)).observe(360)
        self.assertEqual((obs.redacted, plain_left(obs.png)), (0, 1.0))


@windows_only
class RedactionWithGdi(Redaction):
    """The same checks with the scaling Windows really does (drawn off screen)."""
    screen = GdiScreen


class PrivateWindowRules(unittest.TestCase):
    def test_app_names(self):
        s = Safety(deny_apps=["Slack", "Signal.EXE "], corner_failsafe=False)
        for proc in ("slack.exe", "SLACK.EXE", "signal.exe", "KeePassXC.exe", "consent.exe"):
            self.assertTrue(s.is_protected(window(proc)), proc)
        self.assertFalse(s.is_protected(window("notslack.exe")))
        self.assertFalse(s.is_protected(None))

    def test_titles(self):
        s = Safety(deny_titles=[r"payroll"], corner_failsafe=False)
        for title in (".env", "*.env - Notepad", ".env.local - Code", r"C:\app\.env - Notepad", "April PAYROLL.xlsx",
                      "Bitwarden Password Manager", "KeePass - db.kdbx"):
            self.assertTrue(s.is_protected(window("x.exe", title)), title)
        for title in ("", "environment.md", "my.environment", "How to pick a password", ".envelope - Notepad"):
            self.assertFalse(s.is_protected(window("x.exe", title)), title)

    def test_defaults_can_be_switched_off(self):
        s = Safety(use_default_deny=False, corner_failsafe=False)
        self.assertFalse(s.is_protected(window("keepass.exe", ".env")))


class ProtectedWindowsInTheLoop(unittest.TestCase):
    """Left half: the agent's own window. Right half: a window that was open before the run."""
    TITLE = "Offer letter for Priya - Word"

    def setUp(self):
        self.mine = window("notepad.exe", "notes", Rect(0, 0, 960, 1200), hwnd=1)
        self.theirs = window("winword.exe", self.TITLE, Rect(960, 0, 960, 1200), hwnd=2)
        self.safety = Safety(corner_failsafe=False)
        self.safety.protected_hwnds.add(2)

    def run_calls(self, *calls, focused=None, safety=None, **kw):
        d = FakeDesktop([self.mine, self.theirs], focused=focused or self.mine, **kw)
        client = ScriptedClient(*calls, [("answer", {"text": "x"})])
        run_agent(d, client, safety=safety or self.safety)
        return d.inputs, client

    def test_pointer_actions_on_it_are_refused(self):
        for name, args in (("click", {"x": 900, "y": 100}), ("scroll", {"x": 900, "y": 100, "direction": "down"}),
                           ("drag", {"x1": 900, "y1": 100, "x2": 100, "y2": 100})):
            with self.subTest(name):
                inputs, client = self.run_calls([(name, args)])
                self.assertEqual(inputs, [])
                self.assertIn("refused", told(client.sent[1]))

    def test_dropping_something_on_it_is_refused(self):
        inputs, client = self.run_calls([("drag", {"x1": 100, "y1": 100, "x2": 900, "y2": 100})])
        self.assertEqual(inputs, [])
        self.assertIn("refused", told(client.sent[1]))

    def test_dragging_inside_the_agents_window_works(self):
        inputs, _ = self.run_calls([("drag", {"x1": 100, "y1": 100, "x2": 300, "y2": 100})])
        self.assertEqual([i[0] for i in inputs], ["drag"])

    def test_keys_go_nowhere_while_it_has_focus(self):
        for name, args in (("type", {"text": "hello"}), ("key", {"keys": "ctrl+s"}), ("key", {"keys": "alt+f4"})):
            with self.subTest(name):
                inputs, _ = self.run_calls([(name, args)], focused=self.theirs)
                self.assertEqual(inputs, [])

    @windows_only
    def test_window_switching_works_while_it_has_focus(self):
        inputs, _ = self.run_calls([("key", {"keys": "alt+tab"})], focused=self.theirs)
        self.assertEqual(inputs, [("key", "alt+tab", 1)])

    def test_the_rest_of_the_reply_is_dropped_after_a_refusal(self):
        inputs, client = self.run_calls([("click", {"x": 900, "y": 100}), ("type", {"text": "hello"})])
        self.assertEqual(inputs, [])
        self.assertIn("1 after it not run", self.run_calls([("act", {"actions": [
            {"action": "click", "x": 900, "y": 100}, {"action": "type", "text": "hello"}]})])[1].sent[1][-1]["content"])

    def test_its_title_is_never_sent(self):
        by_title = Safety(deny_titles=["offer letter"], corner_failsafe=False)
        for safety in (self.safety, by_title):
            for focused in (self.mine, self.theirs):
                _, client = self.run_calls([("click", {"x": 900, "y": 100})], [("type", {"text": "a"})],
                                           focused=focused, safety=safety)
                for request in client.sent:
                    self.assertNotIn("Priya", texts(request))
        self.assertIn("private", texts(client.sent[0]))

    def test_the_model_is_told_once_that_the_focused_window_is_private(self):
        _, client = self.run_calls([("wait", {})], [("wait", {})], focused=self.theirs)
        self.assertEqual(texts(client.sent[-1]).count("The focused window is private"), 1)

    def test_every_guard_holds_inside_a_list_of_actions(self):
        click = {"action": "click", "x": 100, "y": 100}
        for refused in ({"action": "click", "x": 900, "y": 100}, {"action": "double_click", "x": 900, "y": 100},
                        {"action": "right_click", "x": 900, "y": 100}, {"action": "scroll", "x": 900, "y": 100, "n": 3},
                        {"action": "drag", "x": 100, "y": 100, "x2": 900, "y2": 100},
                        {"action": "drag", "x": 900, "y": 100, "x2": 100, "y2": 100}):
            with self.subTest(refused):
                inputs, client = self.run_calls([("act", {"actions": [click, refused, click]})])
                self.assertEqual(inputs, [("click", 150, 150)])
                self.assertIn("refused", told(client.sent[1]))
                self.assertIn("1 before it done", told(client.sent[1]))

    def test_the_guard_looks_again_before_each_action(self):
        # The first click brings the private window to the front: the text after it must not land there.
        d = FakeDesktop([self.mine, self.theirs], focused=self.mine)
        d.click = lambda *a, **k: (d.inputs.append("click"), setattr(d, "focused", self.theirs))
        client = ScriptedClient([("act", {"actions": [{"action": "click", "x": 100, "y": 100},
                                                      {"action": "type", "text": "hello"}]})],
                                [("finish", {"answer": "x"})])
        run_agent(d, client, safety=self.safety)
        self.assertEqual(d.inputs, ["click"])

    def test_password_box(self):
        inputs, client = self.run_calls([("type", {"text": "hunter2"})], password=True)
        self.assertEqual(inputs, [])
        self.assertIn("password box", told(client.sent[1]))
        allowed = Safety(allow_passwords=True, corner_failsafe=False)
        self.assertEqual(self.run_calls([("type", {"text": "a"})], password=True, safety=allowed)[0], [("type", "a")])

    def test_allow_list(self):
        only = Safety(allow_apps=["notepad"], corner_failsafe=False)
        inputs, _ = self.run_calls([("click", {"x": 100, "y": 100})], [("click", {"x": 900, "y": 100})], safety=only)
        self.assertEqual(inputs, [("click", 150, 150)])

    def test_kill_switch_stops_before_the_next_action(self):
        switch = types.SimpleNamespace(fired=False, combo="ctrl+alt+q")
        d = FakeDesktop([self.mine])
        d.click = lambda *a, **k: (d.inputs.append("click"), setattr(switch, "fired", True))
        client = ScriptedClient([("click", {"x": 10, "y": 10}), ("type", {"text": "no"})])
        _, res = run_agent(d, client, safety=Safety(kill_switch=switch, corner_failsafe=False))
        self.assertEqual((res.status, d.inputs), ("stopped", ["click"]))

    def test_confirm_mode(self):
        def quit_(_):
            raise StopRun("stopped at confirmation prompt")
        for reply, status, done in ((lambda _: True, "done", 1), (lambda _: False, "done", 0), (quit_, "stopped", 0)):
            d = FakeDesktop([self.mine])
            client = ScriptedClient([("click", {"x": 10, "y": 10})], [("answer", {"text": "x"})])
            _, res = run_agent(d, client, safety=Safety(confirm=True, confirm_fn=reply, corner_failsafe=False))
            self.assertEqual((res.status, len(d.inputs)), (status, done))


@windows_only
class ProtectExisting(unittest.TestCase):
    def test_every_open_window_but_the_shell(self):
        from clickwright.win import windows
        found = [{"hwnd": 1, "process": "chrome.exe", "class": "Chrome_WidgetWin_1", "title": "Mail"},
                 {"hwnd": 2, "process": "explorer.exe", "class": "Shell_TrayWnd", "title": ""},
                 {"hwnd": 3, "process": "explorer.exe", "class": "CabinetWClass", "title": "Documents"},
                 {"hwnd": 4, "process": "SearchHost.exe", "class": "x", "title": "Search"}]
        s = Safety(corner_failsafe=False)
        with mock.patch.object(windows, "all_top_level", return_value=found):
            self.assertEqual(s.protect_existing_windows(), 2)
        self.assertEqual([s.is_protected(w) for w in found], [True, False, True, False])
        self.assertFalse(s.is_protected({**found[0], "hwnd": 9}), "a window opened later is the agent's")


if __name__ == "__main__":
    unittest.main()
