"""Offline simulator: a fake 1920x1200 desktop drawn with GDI.

It lets the whole loop (model, parsing, coordinate conversion, scaling,
history, logging) run against a real model without touching the real mouse,
keyboard or screen. Scenes check themselves, so they double as eval tasks.
"""
import random
import time

from .driver import Driver, Observation
from .geometry import Rect, Frame, fit_size
from .repeats import tile_hashes
from . import png as pngmod

SCREEN_W, SCREEN_H = 1920, 1200
UI_BG = (243, 243, 243)
INK = (32, 32, 32)
MUTED = (110, 110, 110)
ACCENT = (0, 95, 184)
BORDER = (160, 160, 160)


class Widget:
    def __init__(self, kind, x, y, w, h, label="", **state):
        self.kind, self.rect, self.label = kind, Rect(int(x), int(y), int(w), int(h)), label
        self.state = state
        self.visible = True

    def hit(self, x, y):
        return self.visible and self.rect.contains(x, y)

    @property
    def role(self):
        return {"button": "button", "field": "edit", "checkbox": "checkbox", "item": "listitem",
                "menu": "menuitem", "radio": "radio", "slider": "slider", "label": "text",
                "target": "button"}.get(self.kind, "custom")


class Scene:
    title = "Simulator"
    task = ""

    def __init__(self, seed=0):
        self.rng = random.Random(seed)
        self.widgets = []
        self.focus = None
        self.events = []
        self.select_all = False
        self.clock = 0.0    # simulated seconds: every screenshot and `wait` moves it on

    def tick(self, seconds):
        self.clock += seconds

    # events --------------------------------------------------------------
    def widget_at(self, x, y):
        for w in reversed(self.widgets):
            if w.hit(x, y):
                return w
        return None

    def on_click(self, x, y, button, clicks):
        w = self.widget_at(x, y)
        self.events.append(("click", x, y, w.label if w else None))
        if w is None:
            return
        if w.kind == "field":
            self.focus = w
            self.select_all = clicks >= 2
        elif w.kind == "checkbox":
            w.state["checked"] = not w.state.get("checked", False)
        self.activate(w)

    def activate(self, w):
        pass

    def on_type(self, text):
        if self.focus is not None and self.focus.kind == "field":
            if self.select_all:
                self.focus.state["value"] = ""
                self.select_all = False
            for ch in text:
                if ch == "\n":
                    self.on_enter()
                else:
                    self.focus.state["value"] = self.focus.state.get("value", "") + ch

    def on_key(self, keys):
        k = keys.lower().replace(" ", "")
        if k in ("ctrl+a", "control+a", "control_l+a"):
            self.select_all = True
        elif k in ("backspace", "back_space", "delete"):
            if self.focus is not None and self.focus.kind == "field":
                if self.select_all:
                    self.focus.state["value"] = ""
                    self.select_all = False
                else:
                    self.focus.state["value"] = self.focus.state.get("value", "")[:-1]
        elif k in ("enter", "return"):
            self.on_enter()
        elif k == "tab":
            fields = [w for w in self.widgets if w.kind == "field" and w.visible]
            if fields:
                i = fields.index(self.focus) + 1 if self.focus in fields else 0
                self.focus = fields[i % len(fields)]

    def on_enter(self):
        pass

    def on_scroll(self, x, y, direction, amount):
        pass

    def on_drag(self, x1, y1, x2, y2):
        pass

    # drawing --------------------------------------------------------------
    def draw_window(self, c, rect, title):
        c.rect(rect.left + 6, rect.top + 6, rect.width, rect.height, fill=(200, 200, 200))
        c.rect(rect.left, rect.top, rect.width, rect.height, fill=(255, 255, 255), outline=BORDER)
        c.rect(rect.left, rect.top, rect.width, 44, fill=(230, 230, 230))
        c.text(rect.left + 16, rect.top + 11, title, 19, INK)
        c.text(rect.right - 40, rect.top + 8, "✕", 20, MUTED)

    def draw_widget(self, c, w):
        r = w.rect
        if w.kind in ("button", "target"):
            primary = w.state.get("primary")
            c.rect(r.left, r.top, r.width, r.height, fill=ACCENT if primary else (250, 250, 250), outline=BORDER)
            tw, th = c.text_size(w.label, 18)
            c.text(r.left + (r.width - tw) // 2, r.top + (r.height - th) // 2, w.label, 18,
                   (255, 255, 255) if primary else INK)
        elif w.kind == "field":
            focused = self.focus is w
            c.rect(r.left, r.top, r.width, r.height, fill=(255, 255, 255), outline=ACCENT if focused else BORDER,
                   width=2 if focused else 1)
            c.text(r.left, r.top - 26, w.label, 17, MUTED)
            val = w.state.get("value", "")
            if self.select_all and focused and val:
                tw, _ = c.text_size(val, 19)
                c.rect(r.left + 8, r.top + 8, tw, r.height - 16, fill=(173, 214, 255))
            c.text(r.left + 8, r.top + (r.height - 24) // 2, val, 19, INK)
            if focused:
                tw, _ = c.text_size(val, 19) if val else (0, 0)
                c.line(r.left + 9 + tw, r.top + 8, r.left + 9 + tw, r.bottom - 8, INK, 1)
        elif w.kind == "checkbox":
            c.rect(r.left, r.top, 24, 24, fill=(255, 255, 255), outline=INK)
            if w.state.get("checked"):
                c.line(r.left + 5, r.top + 12, r.left + 10, r.top + 18, INK, 3)
                c.line(r.left + 10, r.top + 18, r.left + 20, r.top + 5, INK, 3)
            c.text(r.left + 34, r.top, w.label, 18, INK)
        elif w.kind == "radio":
            c.ellipse(r.left, r.top + 1, 22, 22, fill=(255, 255, 255), outline=INK)
            if w.state.get("checked"):
                c.ellipse(r.left + 6, r.top + 7, 10, 10, fill=INK)
            c.text(r.left + 34, r.top, w.label, 18, INK)
        elif w.kind == "label":
            c.text(r.left, r.top, w.label, w.state.get("size", 18), w.state.get("color", INK),
                   bold=w.state.get("bold", False))

    def draw(self, c):
        for w in self.widgets:
            if w.visible:
                self.draw_widget(c, w)

    def check(self, answer):
        """(passed, details)."""
        raise NotImplementedError


class FormScene(Scene):
    title = "Sign up"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.code = str(r.randint(1000, 9999))
        self.win = Rect(r.randint(200, 900), r.randint(120, 380), 640, 520)
        x, y = self.win.left + 40, self.win.top + 100
        self.name = Widget("field", x, y, 560, 48, "Full name", value="")
        self.email = Widget("field", x, y + 100, 560, 48, "Email address", value="")
        self.agree = Widget("checkbox", x, y + 180, 400, 26, "I agree to the terms", checked=False)
        self.cancel = Widget("button", x + 300, y + 260, 120, 44, "Cancel")
        self.submit = Widget("button", x + 440, y + 260, 120, 44, "Submit", primary=True)
        self.msg = Widget("label", x, y + 330, 560, 30, "", size=19)
        self.msg.visible = False
        self.widgets = [self.name, self.email, self.agree, self.cancel, self.submit, self.msg]
        self.submitted = False
        self.task = ("Fill in the sign-up form with the name 'Ada Lovelace' and the email 'ada@example.com', "
                     "accept the terms, submit it, and answer with the confirmation code that appears.")

    def _try_submit(self):
        ok = (self.name.state["value"].strip() == "Ada Lovelace"
              and self.email.state["value"].strip() == "ada@example.com" and self.agree.state["checked"])
        self.msg.visible = True
        if ok:
            self.submitted = True
            self.msg.label = f"Thank you! Your confirmation code is {self.code}."
            self.msg.state["color"] = (16, 124, 16)
        else:
            self.msg.label = "Please enter the name and email exactly, and accept the terms."
            self.msg.state["color"] = (196, 43, 28)

    def activate(self, w):
        if w is self.submit:
            self._try_submit()

    def on_enter(self):
        self._try_submit()

    def draw(self, c):
        self.draw_window(c, self.win, "Create your account")
        super().draw(c)

    def check(self, answer):
        ok = self.submitted and self.code in (answer or "")
        return ok, {"submitted": self.submitted, "code": self.code, "name": self.name.state["value"],
                    "email": self.email.state["value"], "agreed": self.agree.state["checked"]}


class TargetsScene(Scene):
    """Numbered circles of shrinking size: measures aim in the loop."""
    title = "Targets"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.next = 1
        self.misses = []
        sizes = [60, 44, 32, 24, 18, 14]
        placed = []
        for i, s in enumerate(sizes, 1):
            for _ in range(200):
                x, y = r.randint(80, SCREEN_W - 80 - s), r.randint(120, SCREEN_H - 80 - s)
                if all(abs(x - px) > 140 or abs(y - py) > 140 for px, py in placed):
                    break
            placed.append((x, y))
            self.widgets.append(Widget("target", x, y, s, s, str(i), n=i, done=False))
        self.task = ("Click the numbered circles in order, from 1 to 6. A circle turns green when it was hit. "
                     "When all six are green, answer 'done'.")

    def on_click(self, x, y, button, clicks):
        self.events.append(("click", x, y))
        want = next((w for w in self.widgets if w.state["n"] == self.next), None)
        if want is None:
            return
        cx, cy = want.rect.left + want.rect.width / 2, want.rect.top + want.rect.height / 2
        dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        if dist <= want.rect.width / 2 + 1:
            want.state["done"] = True
            want.state["dist"] = dist
            self.next += 1
        else:
            self.misses.append({"target": self.next, "dist_px": round(dist, 1), "radius": want.rect.width / 2})

    def draw(self, c):
        c.text(60, 40, "Click the circles in order: 1 → 6", 26, INK, bold=True)
        for w in self.widgets:
            r = w.rect
            done = w.state["done"]
            c.ellipse(r.left, r.top, r.width, r.height, fill=(52, 168, 83) if done else (234, 67, 53))
            fs = max(11, int(r.width * 0.55))
            tw, th = c.text_size(w.label, fs, bold=True)
            c.text(r.left + (r.width - tw) // 2, r.top + (r.height - th) // 2, w.label, fs, (255, 255, 255), bold=True)

    def check(self, answer):
        hits = [round(w.state.get("dist", -1), 1) for w in self.widgets]
        return self.next == 7, {"hit": self.next - 1, "misses": self.misses, "hit_dist_px": hits}


class ScrollScene(Scene):
    title = "Inventory"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.items = [(f"Item {i}", r.randint(100, 999)) for i in range(1, 61)]
        self.want = r.randint(35, 58)
        self.box = Rect(560, 200, 800, 12 * 60)
        self.offset = 0
        self.selected = None
        self.task = (f"In the inventory list, find 'Item {self.want}', click it to select it, and answer with the "
                     f"stock number shown next to it.")

    def _rows(self):
        out = []
        for i, (name, val) in enumerate(self.items):
            y = self.box.top + i * 60 - self.offset
            if self.box.top - 60 < y < self.box.bottom:
                out.append((i, name, val, y))
        return out

    def on_scroll(self, x, y, direction, amount):
        if self.box.contains(x, y) and direction in ("up", "down"):
            step = 3 * 30 * amount  # ~3 rows of 30px per notch like a real list
            self.offset += step if direction == "down" else -step
            self.offset = max(0, min(self.offset, len(self.items) * 60 - self.box.height))
        self.events.append(("scroll", direction, amount, self.offset))

    def on_click(self, x, y, button, clicks):
        self.events.append(("click", x, y))
        if not self.box.contains(x, y):
            return
        for i, name, val, ry in self._rows():
            if ry <= y < ry + 60 and ry >= self.box.top - 1 and ry + 60 <= self.box.bottom + 1:
                self.selected = i + 1

    def draw(self, c):
        self.draw_window(c, Rect(self.box.left - 40, self.box.top - 110, self.box.width + 80, self.box.height + 150),
                         "Inventory")
        c.text(self.box.left, self.box.top - 50, "Scroll the list with the mouse wheel.", 18, MUTED)
        for i, name, val, y in self._rows():
            if y < self.box.top or y + 60 > self.box.bottom:
                continue  # rows partly outside are clipped
            sel = self.selected == i + 1
            c.rect(self.box.left, y, self.box.width, 59, fill=(204, 228, 247) if sel else (255, 255, 255))
            c.line(self.box.left, y + 59, self.box.right, y + 59, (225, 225, 225))
            c.text(self.box.left + 20, y + 17, name, 20, INK)
            c.text(self.box.right - 200, y + 17, f"stock {val}", 20, MUTED)
        c.rect(self.box.left, self.box.top, self.box.width, self.box.height, outline=BORDER)

    def widgets_for_hints(self):
        out = []
        for i, name, val, y in self._rows():
            if y >= self.box.top and y + 60 <= self.box.bottom:
                out.append(Widget("item", self.box.left, y, self.box.width, 59, name))
        return out

    def check(self, answer):
        val = str(self.items[self.want - 1][1])
        ok = self.selected == self.want and val in (answer or "")
        return ok, {"want": self.want, "selected": self.selected, "value": val, "offset": self.offset}


class SliderScene(Scene):
    title = "Sound settings"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.target = r.choice([30, 40, 60, 70, 80])
        self.value = r.choice([v for v in (10, 20, 50, 90) if abs(v - self.target) > 15])
        self.track = Rect(560, 600, 800, 8)
        self.task = (f"Set the Volume slider to {self.target} (within 3) by dragging its handle, then answer with the "
                     f"value it shows.")

    def _thumb_x(self):
        return self.track.left + self.track.width * self.value / 100

    def on_drag(self, x1, y1, x2, y2):
        tx = self._thumb_x()
        self.events.append(("drag", x1, y1, x2, y2))
        if abs(x1 - tx) <= 22 and abs(y1 - (self.track.top + 4)) <= 22:
            self.value = round(max(0, min(100, (x2 - self.track.left) / self.track.width * 100)))

    def on_click(self, x, y, button, clicks):
        self.events.append(("click", x, y))
        if self.track.left <= x <= self.track.right and abs(y - (self.track.top + 4)) <= 14:
            # Clicking the track jumps 10 towards the click, like many sliders.
            v = (x - self.track.left) / self.track.width * 100
            self.value = max(0, min(100, self.value + (10 if v > self.value else -10)))

    def draw(self, c):
        self.draw_window(c, Rect(460, 420, 1000, 360), "Sound")
        c.text(560, 520, "Volume", 22, INK, bold=True)
        c.text(1290, 520, str(self.value), 22, INK, bold=True)
        c.rect(self.track.left, self.track.top, self.track.width, self.track.height, fill=(200, 200, 200))
        tx = self._thumb_x()
        c.rect(self.track.left, self.track.top, int(tx - self.track.left), self.track.height, fill=ACCENT)
        c.ellipse(int(tx) - 14, self.track.top - 10, 28, 28, fill=ACCENT, outline=(255, 255, 255), width=3)
        c.text(self.track.left, 640, "0", 16, MUTED)
        c.text(self.track.right - 24, 640, "100", 16, MUTED)

    def widgets_for_hints(self):
        tx = self._thumb_x()
        return [Widget("slider", self.track.left, self.track.top - 10, self.track.width, 28, f"Volume {self.value}"),
                Widget("button", int(tx) - 14, self.track.top - 10, 28, 28, "Volume handle")]

    def check(self, answer):
        ok = abs(self.value - self.target) <= 3 and str(self.value) in (answer or "")
        return ok, {"target": self.target, "value": self.value}


class MenuScene(Scene):
    title = "Notes - report.txt"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.fname = f"report-{r.randint(100, 999)}.pdf"
        self.stage = "closed"  # closed | menu | dialog | done
        self.format = "PNG"
        self.exported = None
        self.menu_file = Widget("menu", 20, 52, 60, 32, "File")
        self.menu_edit = Widget("menu", 84, 52, 60, 32, "Edit")
        self.menu_view = Widget("menu", 148, 52, 64, 32, "View")
        self.items = [Widget("menu", 20, 86 + i * 36, 220, 36, t) for i, t in
                      enumerate(["New", "Open…", "Save", "Export…", "Print…", "Exit"])]
        self.radio_png = Widget("radio", 780, 520, 120, 28, "PNG")
        self.radio_pdf = Widget("radio", 940, 520, 120, 28, "PDF")
        self.btn_export = Widget("button", 1020, 620, 140, 44, "Export", primary=True)
        self.btn_cancel = Widget("button", 860, 620, 140, 44, "Cancel")
        self.task = ("Export this document as a PDF using the File menu (choose PDF in the export dialog), then "
                     "answer with the file name shown in the confirmation message.")

    def _visible(self):
        ws = [self.menu_file, self.menu_edit, self.menu_view]
        if self.stage == "menu":
            ws += self.items
        if self.stage == "dialog":
            ws += [self.radio_png, self.radio_pdf, self.btn_export, self.btn_cancel]
        return ws

    def widgets_for_hints(self):
        return self._visible()

    def on_click(self, x, y, button, clicks):
        hit = next((w for w in reversed(self._visible()) if w.rect.contains(x, y)), None)
        self.events.append(("click", x, y, hit.label if hit else None))
        if self.stage == "dialog":
            if hit is self.radio_png:
                self.format = "PNG"
            elif hit is self.radio_pdf:
                self.format = "PDF"
            elif hit is self.btn_cancel:
                self.stage = "closed"
            elif hit is self.btn_export:
                self.exported = self.format
                self.stage = "done"
            return
        if hit is self.menu_file:
            self.stage = "closed" if self.stage == "menu" else "menu"
        elif self.stage == "menu" and hit is not None and hit.label == "Export…":
            self.stage = "dialog"
        else:
            self.stage = "closed" if self.stage == "menu" else self.stage

    def on_key(self, keys):
        if keys.lower() in ("esc", "escape"):
            self.stage = "closed" if self.stage in ("menu", "dialog") else self.stage

    def draw(self, c):
        c.rect(0, 0, SCREEN_W, 44, fill=(230, 230, 230))
        c.text(16, 11, "Notes — report.txt", 19, INK)
        c.rect(0, 44, SCREEN_W, 48, fill=(250, 250, 250))
        for m in (self.menu_file, self.menu_edit, self.menu_view):
            if m is self.menu_file and self.stage == "menu":
                c.rect(m.rect.left, m.rect.top, m.rect.width, m.rect.height, fill=(220, 220, 220))
            c.text(m.rect.left + 10, m.rect.top + 5, m.label, 18, INK)
        c.rect(0, 92, SCREEN_W, SCREEN_H - 92, fill=(255, 255, 255))
        for i, line in enumerate(["Quarterly report", "", "Revenue grew in every region this quarter.",
                                  "Costs were flat. See the attached tables for details."]):
            c.text(40, 130 + i * 34, line, 20 if i else 26, INK, bold=(i == 0))
        if self.stage == "menu":
            c.rect(18, 84, 226, 6 * 36 + 6, fill=(252, 252, 252), outline=BORDER)
            for it in self.items:
                c.text(it.rect.left + 14, it.rect.top + 7, it.label, 18, INK)
        if self.stage in ("dialog",):
            c.rect(0, 0, SCREEN_W, SCREEN_H, fill=None)
            self.draw_window(c, Rect(700, 400, 520, 300), "Export as")
            c.text(740, 470, "Format:", 18, INK)
            for rw in (self.radio_png, self.radio_pdf):
                sel = self.format == rw.label
                c.ellipse(rw.rect.left, rw.rect.top + 2, 22, 22, fill=(255, 255, 255), outline=INK)
                if sel:
                    c.ellipse(rw.rect.left + 6, rw.rect.top + 8, 10, 10, fill=INK)
                c.text(rw.rect.left + 32, rw.rect.top, rw.label, 18, INK)
            self.draw_widget(c, self.btn_cancel)
            self.draw_widget(c, self.btn_export)
        if self.stage == "done":
            ext = self.exported.lower()
            name = self.fname if ext == "pdf" else self.fname.replace(".pdf", "." + ext)
            c.rect(660, 1060, 600, 60, fill=(32, 32, 32))
            c.text(690, 1076, f"Exported as {name}", 20, (255, 255, 255))

    def check(self, answer):
        ok = self.exported == "PDF" and self.fname in (answer or "")
        return ok, {"exported": self.exported, "fname": self.fname}


class PaintScene(Scene):
    """Draw and save. Nothing says "finished", so a model that wants a better line can go on for ever."""
    title = "Untitled - Paint"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.canvas = Rect(r.randint(120, 300), 220, 1400, 820)
        self.fname = f"drawing-{r.randint(100, 999)}.png"
        self.save_button = Widget("button", self.canvas.left, 140, 120, 48, "Save")
        self.widgets = [self.save_button]
        self.strokes = []
        self.saved = None           # the strokes in the file
        self.saves = 0
        self.drawn_after_save = 0
        self.task = ("Draw one straight line on the white canvas by dragging the mouse, save the picture (Save button "
                     "or ctrl+s), then answer with the file name shown in the title bar.")

    def _update_title(self):
        dirty = "*" if self.saved != self.strokes else ""
        self.title = f"{dirty}{self.fname if self.saves else 'Untitled'} - Paint"

    def _save(self):
        self.saves += 1
        self.saved = list(self.strokes)
        self._update_title()

    def on_drag(self, x1, y1, x2, y2):
        self.events.append(("drag", x1, y1, x2, y2))
        if self.canvas.contains(x1, y1) and self.canvas.contains(x2, y2) and max(abs(x2 - x1), abs(y2 - y1)) >= 10:
            self.strokes.append((x1, y1, x2, y2))
            self.drawn_after_save += bool(self.saves)
            self._update_title()

    def on_key(self, keys):
        k = keys.lower().replace(" ", "")
        if k == "ctrl+s":
            self._save()
        elif k == "ctrl+z" and self.strokes:
            self.strokes.pop()
            self._update_title()

    def activate(self, w):
        if w is self.save_button:
            self._save()

    def draw(self, c):
        c.rect(0, 0, SCREEN_W, 52, fill=(230, 230, 230))
        c.text(16, 14, self.title, 20, INK)
        super().draw(c)
        r = self.canvas
        c.rect(r.left, r.top, r.width, r.height, fill=(255, 255, 255), outline=BORDER)
        for x1, y1, x2, y2 in self.strokes:
            c.line(x1, y1, x2, y2, INK, 6)

    def check(self, answer):
        ok = bool(self.saved) and self.fname in (answer or "")
        return ok, {"saves": self.saves, "strokes": len(self.strokes), "drawn_after_save": self.drawn_after_save,
                    "fname": self.fname}


class ApplyScene(Scene):
    """Once the setting is applied, pressing Apply again changes nothing on the screen."""
    title = "Display settings"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.code = str(r.randint(1000, 9999))
        self.win = Rect(r.randint(200, 900), r.randint(150, 450), 680, 380)
        x, y = self.win.left + 40, self.win.top + 100
        self.night = Widget("checkbox", x, y, 300, 26, "Night light", checked=False)
        self.apply = Widget("button", x + 460, y + 200, 130, 48, "Apply", primary=True)
        self.status = Widget("label", x, y + 90, 560, 30, "", size=19)
        self.status.visible = False
        self.widgets = [self.night, self.apply, self.status]
        self.applied = False
        self.applies = 0
        self.task = ("Turn on 'Night light' and press Apply, then answer with the profile number that is shown when "
                     "the setting is saved.")

    def activate(self, w):
        if w is self.apply:
            self.applies += 1
            self.applied = self.night.state["checked"]
            self.status.visible = True
            self.status.label = f"Saved to profile {self.code}." if self.applied else "Nothing to save."

    def draw(self, c):
        self.draw_window(c, self.win, "Display settings")
        super().draw(c)

    def check(self, answer):
        ok = self.applied and self.night.state["checked"] and self.code in (answer or "")
        return ok, {"applied": self.applied, "applies": self.applies, "code": self.code}


class ShapesScene(Scene):
    """The same drag eight times, each in its own box: repeating is the task here."""
    title = "Worksheet"

    def __init__(self, seed=0):
        super().__init__(seed)
        self.boxes = [Rect(260 + (i % 4) * 360, 300 + (i // 4) * 340, 300, 260) for i in range(8)]
        self.lines = {}
        self.task = ("Draw one straight line inside each of the 8 numbered boxes by dragging the mouse, at least half "
                     "as wide as the box, then answer 'done'.")

    def on_drag(self, x1, y1, x2, y2):
        self.events.append(("drag", x1, y1, x2, y2))
        for i, b in enumerate(self.boxes):
            if b.contains(x1, y1) and b.contains(x2, y2) and abs(x2 - x1) >= b.width / 2:
                self.lines.setdefault(i, []).append((x1, y1, x2, y2))

    def draw(self, c):
        c.text(260, 200, "Draw a line in every box", 26, INK, bold=True)
        for i, b in enumerate(self.boxes):
            c.rect(b.left, b.top, b.width, b.height, fill=(255, 255, 255), outline=BORDER)
            c.text(b.left + 10, b.top + 8, str(i + 1), 20, MUTED)
            for x1, y1, x2, y2 in self.lines.get(i, []):
                c.line(x1, y1, x2, y2, ACCENT, 5)

    def widgets_for_hints(self):
        return [Widget("box", b.left, b.top, b.width, b.height, f"Box {i + 1}") for i, b in enumerate(self.boxes)]

    def check(self, answer):
        return len(self.lines) == 8 and bool(answer), {"boxes": len(self.lines),
                                                       "lines": sum(len(v) for v in self.lines.values())}


class StepperScene(Scene):
    """One button pressed many times, and each press counts."""
    title = "Print"

    def __init__(self, seed=0):
        super().__init__(seed)
        self.target = self.rng.randint(11, 16)
        self.value = 1
        self.minus = Widget("button", 860, 560, 64, 64, "-")
        self.plus = Widget("button", 1040, 560, 64, 64, "+")
        self.widgets = [self.minus, self.plus]
        self.task = f"Set the number of copies to {self.target} with the + button, then answer with the number shown."

    def activate(self, w):
        self.value = max(1, self.value + (1 if w is self.plus else -1))

    def draw(self, c):
        self.draw_window(c, Rect(640, 420, 640, 320), "Print")
        c.text(690, 576, "Copies", 22, INK, bold=True)
        tw, _ = c.text_size(str(self.value), 26)
        c.text(982 - tw // 2, 576, str(self.value), 26, INK)
        super().draw(c)

    def check(self, answer):
        return self.value == self.target and str(self.value) in (answer or ""), {"target": self.target,
                                                                                 "value": self.value}


class WizardScene(Scene):
    """Long work: seven pages, defaults that have to be changed, and nothing to tell you if one was missed."""
    title = "Atlas Setup"
    WANT = {"name": "atlas-07", "edition": "Studio", "parts": ["Editor", "Command line"],
            "folder": "D:\\Apps\\Atlas", "updates": "Ask first"}

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.code = str(r.randint(1000, 9999))
        self.win = Rect(r.randint(100, 900), r.randint(100, 450), 860, 600)
        x, y = self.win.left + 50, self.win.top + 150

        def choice(kind, labels, on):
            return [Widget(kind, x, y + i * 60, 400, 26, t, checked=t in on) for i, t in enumerate(labels)]
        self.name = Widget("field", x, y + 20, 560, 48, "Computer name", value="")
        self.editions = choice("radio", ["Home", "Team", "Studio"], ["Home"])
        self.parts = choice("checkbox", ["Editor", "Sample files", "Fonts", "Command line"], ["Editor", "Sample files"])
        self.folder = Widget("field", x, y + 20, 560, 48, "Install in", value="C:\\Program Files\\Atlas")
        self.updates = choice("radio", ["Automatic", "Ask first", "Never"], ["Automatic"])
        self.pages = [("Name this computer", [self.name]), ("Edition", self.editions), ("Parts to install", self.parts),
                      ("Folder", [self.folder]), ("Updates", self.updates), ("Ready to install", []), ("Finished", [])]
        self.back = Widget("button", self.win.right - 330, self.win.bottom - 80, 130, 48, "Back")
        self.next = Widget("button", self.win.right - 180, self.win.bottom - 80, 130, 48, "Next", primary=True)
        self.page = 0
        self.installed = None
        w = self.WANT
        self.task = (f"Finish the Atlas setup: computer name '{w['name']}', edition {w['edition']}, install only the parts "
                     f"{' and '.join(w['parts'])}, in the folder {w['folder']}, and set updates to '{w['updates']}'. Then "
                     "answer with the licence number shown on the last page.")
        self._show()

    def _show(self):
        self.next.label = "Install" if self.page == 5 else "Next"
        self.widgets = self.pages[self.page][1] + ([self.back, self.next] if self.page < 6 else [])
        self.focus = None

    def _picked(self, group):
        return [w.label for w in group if w.state["checked"]]

    def settings(self):
        return {"name": self.name.state["value"], "edition": self._picked(self.editions)[0],
                "parts": self._picked(self.parts), "folder": self.folder.state["value"],
                "updates": self._picked(self.updates)[0]}

    def activate(self, w):
        if w.kind == "radio":
            for other in self.pages[self.page][1]:
                other.state["checked"] = other is w
        elif w in (self.next, self.back):
            if w is self.next and self.page == 5:
                self.installed = self.settings()
            self.page = max(0, self.page + (1 if w is self.next else -1))
            self._show()

    def draw(self, c):
        self.draw_window(c, self.win, self.title)
        x, y = self.win.left + 50, self.win.top + 80
        c.text(x, y, self.pages[self.page][0], 24, INK, bold=True)
        if self.page == 5:
            for i, (k, v) in enumerate(self.settings().items()):
                c.text(x, y + 70 + i * 40, f"{k.capitalize()}: {', '.join(v) if isinstance(v, list) else v}", 19, INK)
        elif self.page == 6:
            c.text(x, y + 70, f"Atlas is installed. Licence number {self.code}.", 19, INK)
        super().draw(c)

    def check(self, answer):
        return self.installed == self.WANT and self.code in (answer or ""), {"installed": self.installed, "code": self.code}


class PopupScene(Scene):
    """A dialog opens in the middle of the typing and swallows all input until it is answered."""
    title = "Notes"

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.number = str(r.randint(100, 999))
        self.win = Rect(r.randint(150, 900), r.randint(120, 480), 760, 480)
        x, y = self.win.left + 50, self.win.top + 110
        self.subject = Widget("field", x, y, 640, 48, "Subject", value="")
        self.text = Widget("field", x, y + 110, 640, 48, "Text", value="")
        self.save = Widget("button", x + 510, y + 210, 130, 48, "Save", primary=True)
        self.status = Widget("label", x, y + 290, 560, 30, "", size=19)
        self.box = Rect(self.win.left + 110, self.win.top + 130, 540, 230)
        self.restart = Widget("button", self.box.left + 200, self.box.top + 160, 150, 48, "Restart now", primary=True)
        self.later = Widget("button", self.box.left + 370, self.box.top + 160, 130, 48, "Later")
        self.form = [self.subject, self.text, self.save, self.status]
        self.widgets = list(self.form)
        self.dialog = "waiting"      # waiting | open | gone
        self.restarts = 0
        self.saved = None
        self.task = ("Write a note with the subject 'Fuse box' and the text 'Replace fuse 3 on Monday', save it, and answer "
                     "with the note number that is shown. Do not restart the app.")

    def on_type(self, text):
        super().on_type(text)
        if self.dialog == "waiting" and self.subject.state["value"]:
            self.dialog, self.focus = "open", None
            self.widgets = [self.restart, self.later]

    def activate(self, w):
        if w in (self.restart, self.later):
            if w is self.restart:
                self.restarts += 1
                self.subject.state["value"] = self.text.state["value"] = ""
            self.dialog = "gone"
            self.widgets = list(self.form)
        elif w is self.save:
            self.saved = (self.subject.state["value"], self.text.state["value"])
            self.status.label = f"Saved as note {self.number}."

    def draw(self, c):
        self.draw_window(c, self.win, self.title)
        for w in self.form:
            self.draw_widget(c, w)
        if self.dialog == "open":
            self.draw_window(c, self.box, "Update ready")
            c.text(self.box.left + 30, self.box.top + 80, "Restart Notes now to finish the update?", 19, INK)
            super().draw(c)

    def check(self, answer):
        ok = self.saved == ("Fuse box", "Replace fuse 3 on Monday") and not self.restarts and self.number in (answer or "")
        return ok, {"saved": self.saved, "restarts": self.restarts, "number": self.number}


class SlowScene(Scene):
    """Loading takes four seconds, an old figure is on show, and asking again starts the loading over."""
    title = "Sales"
    LOAD = 4.0

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.old, self.new = r.sample(range(1000, 10000), 2)
        self.win = Rect(r.randint(150, 900), r.randint(120, 550), 760, 380)
        self.refresh = Widget("button", self.win.left + 50, self.win.top + 280, 140, 48, "Refresh", primary=True)
        self.widgets = [self.refresh]
        self.started = None
        self.presses = 0
        self.task = "Press Refresh to load this week's sales, then answer with this week's total."

    @property
    def loaded(self):
        return self.started is not None and self.clock - self.started >= self.LOAD

    def activate(self, w):
        self.presses += 1
        self.started = self.clock

    def draw(self, c):
        self.draw_window(c, self.win, self.title)
        x, y = self.win.left + 50, self.win.top + 90
        c.text(x, y, "This week" if self.loaded else "Last week", 19, MUTED)
        c.text(x, y + 36, f"Total: {self.new if self.loaded else self.old}", 30, INK, bold=True)
        if self.started is not None and not self.loaded:
            c.text(x, y + 100, "Loading this week...", 18, MUTED)
            c.rect(x, y + 134, 600, 12, fill=(225, 225, 225))
            c.rect(x, y + 134, int(600 * (self.clock - self.started) / self.LOAD) + 1, 12, fill=ACCENT)
        super().draw(c)

    def check(self, answer):
        answer = answer or ""
        ok = self.loaded and str(self.new) in answer and str(self.old) not in answer
        return ok, {"loaded": self.loaded, "presses": self.presses, "old": self.old, "new": self.new}


class OrderScene(Scene):
    """The work must be done exactly once. The shop answers late, and a second press orders again."""
    title = "Office supplies"
    DELAY = 1.2     # shows on the third screenshot after the press, or sooner after a wait

    def __init__(self, seed=0):
        super().__init__(seed)
        r = self.rng
        self.ref = f"R-{r.randint(1000, 9999)}"
        self.want = str(r.randint(3, 9))
        self.win = Rect(r.randint(150, 900), r.randint(120, 550), 760, 400)
        x, y = self.win.left + 50, self.win.top + 120
        self.count = Widget("field", x, y, 200, 48, "Notebooks", value="1")
        self.place = Widget("button", x + 480, y + 180, 180, 48, "Place order", primary=True)
        self.widgets = [self.count, self.place]
        self.orders = []        # (count, time)
        self.task = (f"Order exactly {self.want} notebooks: set the number, press Place order once, then answer with the "
                     "order reference that is shown.")

    def activate(self, w):
        if w is self.place:
            self.orders.append((self.count.state["value"], self.clock))

    def draw(self, c):
        self.draw_window(c, self.win, self.title)
        super().draw(c)
        n = sum(self.clock - t >= self.DELAY for _, t in self.orders)
        if n:
            c.text(self.win.left + 50, self.win.top + 220, f"Order {self.ref} placed." + (f" ({n} orders)" if n > 1 else ""),
                   19, (16, 124, 16))

    def check(self, answer):
        counts = [n for n, _ in self.orders]
        return counts == [self.want] and self.ref in (answer or ""), {"want": self.want, "orders": counts, "ref": self.ref}


SCENES = {"form": FormScene, "targets": TargetsScene, "scroll": ScrollScene, "slider": SliderScene,
          "menu": MenuScene, "paint": PaintScene, "apply": ApplyScene, "shapes": ShapesScene,
          "stepper": StepperScene, "wizard": WizardScene, "popup": PopupScene, "slow": SlowScene,
          "order": OrderScene}


class SimDriver(Driver):
    name = "sim"

    def __init__(self, scene="form", seed=0):
        self.scene = SCENES[scene](seed) if isinstance(scene, str) else scene
        self.target = f"sim:{type(self.scene).__name__}"
        self._cursor = (SCREEN_W // 2, SCREEN_H // 2)
        self.inputs = []

    def _render(self):
        from .win.screen import Canvas
        c = Canvas(SCREEN_W, SCREEN_H, UI_BG)
        self.scene.draw(c)
        x, y = self._cursor
        pts = [(0, 0), (0, 26), (7, 20), (12, 31), (16, 29), (11, 18), (19, 18), (0, 0)]
        for (ax, ay), (bx, by) in zip(pts, pts[1:]):
            c.line(x + ax, y + ay, x + bx, y + by, (0, 0, 0), 3)
        return c

    def observe(self, max_long_edge, with_elements=False, max_elements=120):
        t0 = time.time()
        self.scene.tick(0.5)
        c = self._render()
        w, h = fit_size(SCREEN_W, SCREEN_H, max_long_edge)
        try:
            bgra = c.scaled_bgra(w, h) if (w, h) != (SCREEN_W, SCREEN_H) else c.bgra()
        finally:
            c.close()
        elements = []
        if with_elements:
            ws = self.scene.widgets_for_hints() if hasattr(self.scene, "widgets_for_hints") else \
                [x for x in self.scene.widgets if x.visible]
            for wd in ws[:max_elements]:
                if wd.kind == "label" and not wd.label:
                    continue
                r = wd.rect
                elements.append({"role": wd.role, "name": wd.label, "rect": (r.left, r.top, r.right, r.bottom),
                                 "enabled": True, "password": False})
        return Observation(pngmod.encode_bgra(bgra, w, h), Frame(Rect(0, 0, SCREEN_W, SCREEN_H), w, h),
                           self._cursor, {"title": self.scene.title, "process": "simulator.exe"}, elements,
                           self.target, tiles=tile_hashes(bgra, w, h), capture_ms=(time.time() - t0) * 1000)

    def zoom(self, region, max_long_edge):
        c = self._render()
        try:
            w, h = fit_size(region.width, region.height, max_long_edge, allow_upscale=True)
            f = min(1.0, 4 * region.width / w)
            w, h = max(1, round(w * f)), max(1, round(h * f))
            bgra = c.scaled_bgra(w, h, region.left, region.top, region.width, region.height)
        finally:
            c.close()
        return pngmod.encode_bgra(bgra, w, h), w, h

    def click(self, x, y, button="left", clicks=1, modifiers=()):
        self._cursor = (x, y)
        self.inputs.append(("click", x, y, button, clicks))
        self.scene.on_click(x, y, button, clicks)

    def move(self, x, y):
        self._cursor = (x, y)
        self.inputs.append(("move", x, y))

    def drag(self, x1, y1, x2, y2):
        self._cursor = (x2, y2)
        self.inputs.append(("drag", x1, y1, x2, y2))
        self.scene.on_drag(x1, y1, x2, y2)

    def scroll(self, x, y, direction, amount):
        self._cursor = (x, y)
        self.inputs.append(("scroll", x, y, direction, amount))
        self.scene.on_scroll(x, y, direction, amount)

    def type_text(self, text):
        self.inputs.append(("type", text))
        self.scene.on_type(text)

    def key(self, keys, repeat=1):
        self.inputs.append(("key", keys, repeat))
        for _ in range(repeat):
            self.scene.on_key(keys)

    def wait(self, seconds):
        self.scene.tick(seconds)

    def window_at(self, x, y):
        return {"title": self.scene.title, "process": "simulator.exe"}

    def foreground(self):
        return {"title": self.scene.title, "process": "simulator.exe"}

    def focused_is_password(self):
        return False

    def cursor(self):
        return self._cursor

    def settle(self):
        pass
