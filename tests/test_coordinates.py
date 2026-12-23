"""Model numbers -> screenshot pixels -> physical screen pixels."""
import unittest

from clickwright.driver import Observation
from clickwright.geometry import CONVENTIONS, Frame, Rect, describe_convention, fit_size, image_to_model, \
    model_to_image
from clickwright.prompt import observation_text
from support import FakeDesktop, ScriptedClient, profile, run_agent, window

# (what it is, screen region, screenshot size)
SCREENS = [
    ("1:1", Rect(0, 0, 1280, 800), (1280, 800)),
    ("laptop at 150%", Rect(0, 0, 2880, 1800), (1280, 800)),
    ("4K, left of the primary", Rect(-3840, -200, 3840, 2160), (1280, 720)),
    ("portrait, right of the primary", Rect(1920, 0, 1080, 1920), (720, 1280)),
    ("one small window", Rect(301, 77, 640, 480), (640, 480)),
    ("zoomed in", Rect(100, 100, 200, 100), (800, 400)),
]


class Frames(unittest.TestCase):
    def test_every_screenshot_pixel_lands_inside_the_region(self):
        for name, region, (w, h) in SCREENS:
            with self.subTest(name):
                f = Frame(region, w, h)
                xs = [f.image_to_screen(x, 0)[0] for x in range(w)]
                ys = [f.image_to_screen(0, y)[1] for y in range(h)]
                self.assertTrue(region.contains(xs[0], ys[0]))
                self.assertTrue(region.contains(xs[-1], ys[-1]))
                self.assertEqual(xs, sorted(xs))
                self.assertEqual(ys, sorted(ys))

    def test_there_and_back_is_within_one_screenshot_pixel(self):
        for name, region, (w, h) in SCREENS:
            f = Frame(region, w, h)
            for ix, iy in ((0, 0), (w - 1, h - 1), (w // 2, h // 3)):
                with self.subTest(name, at=(ix, iy)):
                    bx, by = f.screen_to_image(*f.image_to_screen(ix, iy))
                    # half a screen pixel of rounding, measured in screenshot pixels
                    self.assertLessEqual(abs(bx - ix), 0.5 / f.sx + 1e-9)
                    self.assertLessEqual(abs(by - iy), 0.5 / f.sy + 1e-9)

    def test_screenshot_size(self):
        for w, h in ((1920, 1080), (3840, 2160), (1080, 1920), (5120, 1440), (1281, 3), (30000, 1), (1, 1)):
            with self.subTest((w, h)):
                iw, ih = fit_size(w, h, 1280)
                self.assertLessEqual(max(iw, ih), 1280)
                self.assertGreaterEqual(min(iw, ih), 1)
                if min(iw, ih) > 50:
                    self.assertAlmostEqual(iw / ih, w / h, delta=0.01 * w / h)
        self.assertEqual(fit_size(800, 600, 1280), (800, 600))


class Conventions(unittest.TestCase):
    def test_corners(self):
        w, h = 1280, 720
        self.assertEqual(model_to_image(1000, 1000, "norm1000", w, h), (w, h))
        self.assertEqual(model_to_image(999, 999, "norm999", w, h), (w - 1, h - 1))
        self.assertEqual(model_to_image(1, 1, "norm1", w, h), (w, h))
        for conv in CONVENTIONS:
            self.assertEqual(model_to_image(0, 0, conv, w, h), (0, 0))

    def test_written_and_read_back(self):
        # Loss is at most half a step of the coarser grid.
        for conv, step in (("pixels", 1), ("norm1000", 1.28), ("norm999", 1.2803), ("norm1", 0.128)):
            for x in range(0, 1280, 7):
                mx, my = image_to_model(x, 100, conv, 1280, 720)
                self.assertAlmostEqual(model_to_image(mx, my, conv, 1280, 720)[0], x, delta=step / 2 + 1e-6)

    def test_unknown_convention(self):
        for fn in (lambda: model_to_image(1, 1, "percent", 10, 10), lambda: image_to_model(1, 1, "percent", 10, 10),
                   lambda: describe_convention("percent", 10, 10)):
            self.assertRaises(ValueError, fn)


class InTheLoop(unittest.TestCase):
    """The same conversion as the agent uses it: a click goes where the model meant."""

    def click(self, x, y, coords="pixels", region=Rect(-2880, 100, 2880, 1800), image=(1280, 800)):
        d = FakeDesktop([window("a.exe", rect=region)], region=region, image=image)
        client = ScriptedClient([("click", {"x": x, "y": y})], [("answer", {"text": "x"})])
        run_agent(d, client, profile(coords=coords))
        return d.inputs, client.sent[-1][-2]["content"]

    def test_all_conventions_hit_the_same_point(self):
        for conv, x, y in (("pixels", 640, 200), ("norm1000", 500, 250), ("norm1", 0.5, 0.25)):
            with self.subTest(conv):
                self.assertEqual(self.click(x, y, conv)[0], [("click", -2880 + 1441, 100 + 451)])
        (_, sx, sy), = self.click(500, 250, "norm999")[0]
        self.assertAlmostEqual(sx, -2880 + 1441, delta=2)
        self.assertAlmostEqual(sy, 100 + 451, delta=2)

    def test_the_far_edge_stays_on_the_screen(self):
        for conv, far in (("pixels", (1280, 800)), ("norm1000", (1000, 1000)), ("norm999", (999, 999)),
                          ("norm1", (1, 1))):
            with self.subTest(conv):
                (_, sx, sy), = self.click(*far, conv)[0]
                self.assertTrue(Rect(-2880, 100, 2880, 1800).contains(sx, sy))

    def test_a_point_outside_the_screenshot_is_refused(self):
        for x, y in ((1400, 10), (10, 900), (-60, 10), (10, -60)):
            with self.subTest((x, y)):
                inputs, told = self.click(x, y)
                self.assertEqual(inputs, [])
                self.assertIn("outside the screenshot", told)

    def test_zoom_shows_the_region_and_later_clicks_use_the_full_screenshot(self):
        d = FakeDesktop([window("a.exe")], region=Rect(0, 0, 2560, 1600), image=(1280, 800))
        client = ScriptedClient([("zoom", {"x1": 100, "y1": 200, "x2": 300, "y2": 400})],
                                [("click", {"x": 100, "y": 200})], [("answer", {"text": "x"})])
        run_agent(d, client)
        r = d.zooms[0]
        self.assertAlmostEqual(r.left, 200, delta=1)
        self.assertAlmostEqual(r.top, 400, delta=1)
        self.assertEqual((r.width, r.height), (400, 400))
        self.assertEqual(d.inputs, [("click", r.left, r.top)])

    def test_pointer_and_hints_use_the_models_convention(self):
        obs = Observation(b"", Frame(Rect(-1920, 0, 1920, 1200), 1280, 800), cursor=(-960, 600), elements=[
            {"role": "button", "name": 'Save "as"', "rect": (-1920, 0, -960, 600), "enabled": False}])
        text = observation_text(obs, "norm1000", 1, 5)
        self.assertIn("Mouse pointer at (500, 500).", text)
        self.assertIn("- button \"Save 'as'\" [0,0,500,500] (disabled)", text)
        self.assertIn("Mouse pointer at (640, 400).", observation_text(obs, "pixels", 1, 5))


if __name__ == "__main__":
    unittest.main()
