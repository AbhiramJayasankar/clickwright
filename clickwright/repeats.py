"""Notices a model that goes round in circles, so the loop can ask it to check its goal.

Two signs, both read from what the agent did and what the screen showed afterwards:

* idle: replies that repeat recent actions while the screen stays as it was. After `limit`
  of them the model gets a goal check, after twice as many the same action is refused.
* loop: the same round of actions again and again, such as draw, save, draw, save, or one
  drag redrawn in place, or drag after drag once a drawing was saved. The screen may change each time and the work may be real, so this
  only ever leads to a goal check, never to a refusal.

Work that repeats for a good reason gets through: scrolling to new rows, a "+" button that
counts up and a handful of drags in different places are neither. Nothing here calls a model.
"""
from .actions import INPUT_ACTIONS
from .png import bgra_to_rgb

TILE = 16            # screenshots are compared in tiles of this many pixels
SMALL = 6            # tiles: a blinking caret or a clock changes no more than this
RECENT = 12          # actions looked back on to call one a repeat
MAX_PERIOD = 6       # longest round of actions recognised as a loop
MAX_REFUSALS = 5     # refused replies before the run ends as stuck
NEAR = 0.01          # clicks closer than this share of the long edge are the same click
POLL_SECONDS = 2.0   # a wait this long means the model is waiting for something, not stuck
LOOKS = ("zoom", "screenshot")


def tile_hashes(bgra, width, height):
    """One hash per TILE x TILE square of a screenshot, row by row."""
    rgb = bgra_to_rgb(bgra, width, height)
    stride, n = width * 3, TILE * 3
    out = []
    for top in range(0, height, TILE):
        rows = [rgb[y * stride:(y + 1) * stride] for y in range(top, min(height, top + TILE))]
        for x in range(0, stride, n):
            out.append(hash(b"".join([r[x:x + n] for r in rows])))
    return out


def _same(a, b, tol, any_place=False):
    """Do two action records do the same thing? any_place ignores where a drag goes."""
    if a["name"] != b["name"]:
        return False
    x, y = a["args"], b["args"]
    if a["name"] == "type":
        return x["text"] == y["text"]
    if a["name"] == "key":
        return x["keys"].lower() == y["keys"].lower() and x["repeat"] == y["repeat"]
    if a["name"] == "click" and any(x[k] != y[k] for k in ("button", "clicks", "modifiers")):
        return False
    if a["name"] == "scroll" and x["direction"] != y["direction"]:
        return False
    if a["name"] == "drag" and any_place:
        return True
    return all(abs(p - q) <= tol for p, q in zip(a.get("image_xy") or (), b.get("image_xy") or ()))


def _names(records):
    out = []
    for r in records:
        n = f"key {r['args']['keys']}" if r["name"] == "key" else r["name"]
        if n not in out:
            out.append(n)
    return ", ".join(out)


class RepeatWatch:
    def __init__(self, limit=3):
        self.limit = limit          # 0 turns everything off
        self.idle = 0               # replies in a row that repeated something and changed nothing
        self.refusals = 0           # replies refused during this idle stretch
        self.checks = 0             # goal checks sent in all
        self._stretch = 0           # goal checks sent since the last progress
        self._quiet = 0             # replies to stay quiet for before the next check
        self._idle_acts = []        # what was repeated during the idle stretch
        self._acts = []             # recent input actions and looks, oldest first
        self._tol = 0.0
        self._tiles = self._png = self._frame = self._pointer = None
        self._seen = []             # per tile, every hash it ever had

    # --- the screen ----------------------------------------------------------
    def _pointer_tiles(self, *pointers):
        """Tiles the mouse pointer may cover, so moving it doesn't count as a change."""
        w, h = self._frame.image_w, self._frame.image_h
        cols = -(-w // TILE)
        out = set()
        for p in pointers:
            if not p:
                continue
            x, y = self._frame.screen_to_image(*p)
            for ty in range(max(0, int(y - 16)) // TILE, min(h - 1, int(y + 32)) // TILE + 1):
                out.update(range(ty * cols + max(0, int(x - 16)) // TILE,
                                 ty * cols + min(w - 1, int(x + 32)) // TILE + 1))
        return out

    def _look(self, obs):
        """What changed since the last screenshot: none | small | seen (back to an earlier look) | new."""
        old, old_png, old_frame, old_pointer = self._tiles, self._png, self._frame, self._pointer
        self._tiles, self._png, self._frame, self._pointer = obs.tiles, obs.png, obs.frame, obs.cursor
        self._tol = max(obs.frame.image_w, obs.frame.image_h) * NEAR
        if obs.tiles is None:   # a driver without tiles: only identical pictures count as unchanged
            return "none" if old_png == obs.png else "new"
        if old is None or old_frame != obs.frame:
            self._seen = [{t} for t in obs.tiles]
            return "new"
        skip = self._pointer_tiles(old_pointer, obs.cursor) if old_pointer != obs.cursor else ()
        changed = [i for i, (a, b) in enumerate(zip(old, obs.tiles)) if a != b and i not in skip]
        new = [i for i in changed if obs.tiles[i] not in self._seen[i]]
        for i in new:
            self._seen[i].add(obs.tiles[i])
        if new:
            return "new" if len(new) > SMALL else "small"
        return "seen" if len(changed) > SMALL else "none"

    # --- the loop calls these ---------------------------------------------------
    def start(self, obs):
        self._look(obs)

    def refuses(self, rec):
        """True when this action was already repeated many times without any effect."""
        return bool(self.limit) and self.idle >= 2 * self.limit and any(
            _same(rec, a, self._tol) for a in self._idle_acts)

    def after(self, records, obs, task):
        """Take in one reply's actions and the screenshot after them. Returns a note for the
        model, or "" when there is nothing to say."""
        if not self.limit:
            return ""
        change = self._look(obs)
        done = [r for r in records if r["ok"]]
        if sum(r["args"]["seconds"] for r in done if r["name"] == "wait") >= POLL_SECONDS:
            self.idle = min(self.idle, self.limit)
        acts = [r for r in done if r["name"] in INPUT_ACTIONS or r["name"] in LOOKS]
        recent = self._acts[-RECENT:]
        repeated = bool(acts) and all(any(_same(r, a, self._tol) for a in recent) for r in acts)
        looked = all(r["name"] in LOOKS for r in acts)
        if change in ("new", "seen") or not (repeated or looked):
            self.idle, self.refusals, self._idle_acts = 0, 0, []
        elif repeated and change == "none":
            self.idle += 1
            self._idle_acts += acts
        for r in acts:
            self._acts.append({**r, "change": change})
        del self._acts[:-3 * MAX_PERIOD * max(1, self.limit)]
        return self._goal_check(self._reason(), task) if acts else ""

    def _reason(self):
        if self.idle >= self.limit:
            return (f"your last {self.idle} replies repeated earlier actions ({_names(self._idle_acts)}) "
                    "and nothing changed on the screen")
        done = [a for a in self._acts if a["name"] not in LOOKS]
        for period in range(1, MAX_PERIOD + 1):
            rounds = max(2, self.limit) * (2 if period == 1 else 1)     # once is never a round
            part = done[-period * rounds:]
            if len(part) < period * rounds:
                break
            if all(_same(a, b, self._tol, any_place=period > 1) for a, b in zip(part, part[period:])):
                if period > 1 and all(_same(part[0], a, self._tol, True) for a in part[:period]):
                    continue    # one action, not a round of several: drags in different places
                if period == 1 and part[0]["name"] != "drag" and (
                        part[0]["name"] == "scroll" or any(a["change"] in ("new", "small") for a in part)):
                    continue    # still getting somewhere: a counter, a list, a "next" button
                return f"you have done the same thing ({_names(part[:period])}) {rounds} times or more in a row"
        return self._drawing_on(done)

    def _drawing_on(self, done):
        """Drag after drag in ever new places: a drawing that is never good enough, or a task with
        many shapes. Suspected sooner once a picture was drawn and saved with ctrl+s."""
        n = next((i for i, a in enumerate(reversed(done)) if a["name"] != "drag"), len(done))
        before = done[:len(done) - n]
        saved = (bool(before) and before[-1]["name"] == "key" and before[-1]["args"]["keys"].lower() == "ctrl+s"
                 and any(a["name"] == "drag" for a in before))
        if n >= self.limit * (2 if saved else 4):
            return f"you have made {n} drags in a row" + (" since you saved" if saved else "")
        return ""

    def _goal_check(self, reason, task):
        if not reason:
            self._stretch = self._quiet = 0
            return ""
        if self._quiet > 0:
            self._quiet -= 1
            return ""
        self._quiet = self.limit * 2 ** self._stretch - 1   # ask again, but less and less often
        self._stretch += 1
        self.checks += 1
        task = task if len(task) <= 400 else task[:400] + "..."
        return (f"Goal check: {reason}. Compare the screenshot with the task: \"{task}\" "
                "If everything it asks for is done, call answer now; don't redo or improve finished work. "
                "If something is missing, do only that, in another way if the last one had no effect. "
                "Carry on repeating only if each repeat adds something the task asks for.")


REFUSED = ("not run: this was repeated {n} times and nothing changed on the screen. If the task is done, call answer "
           "now. If it isn't, do something different, or call answer with success=false and say what is in the way. "
           "To wait for something slow, use wait.")
