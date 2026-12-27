"""The action set, how models express it, and turning replies into actions.

The model gets two function tools, `act` (a list of mouse and keyboard actions)
and `finish`, or the same as JSON in the reply if it has no tool calling. Parsing is deliberately tolerant: models mix spellings
("left_click", "coordinate": [x, y], "keys" vs "text"), so aliases are folded
into one canonical form before anything runs.
"""
import json
import math
import re
from dataclasses import dataclass

ACTION_NAMES = ("click", "move", "drag", "scroll", "type", "key", "wait", "zoom", "screenshot", "answer")
POINTER_ACTIONS = {"click", "move", "drag", "scroll"}
INPUT_ACTIONS = {"click", "move", "drag", "scroll", "type", "key"}


@dataclass
class Action:
    name: str
    args: dict
    call_id: str | None = None
    raw: object = None
    error: str | None = None  # set when the reply could not be turned into a valid action

    def to_dict(self):
        return {"name": self.name, "args": self.args, "call_id": self.call_id, "error": self.error}


_NAMES = ["click", "double_click", "right_click", "move", "drag", "scroll", "type", "key", "wait", "zoom"]
_HELP = ("drag: from x,y to x2,y2. scroll: n notches down at x,y, up if negative. key: text is ctrl+s, win, enter..., "
         "pressed n times. wait: n seconds. zoom: a closer look at x,y to x2,y2; coordinates stay those of the "
         "screenshot. On a click, text is a key to hold.")


def tool_schemas(convention):
    """Two tools: act on the screen, and finish."""
    num, text = {"type": "number" if convention == "norm1" else "integer"}, {"type": "string"}

    def fn(name, desc, props, required):
        return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
            "type": "object", "properties": props, "required": required}}}

    return [
        fn("act", "Act in this order, then see the screen. " + _HELP,
           {"actions": {"type": "array", "items": {"type": "object", "properties": {
               "action": {"type": "string", "enum": _NAMES}, "x": num, "y": num, "x2": num, "y2": num,
               "text": text, "n": {"type": "integer"}}, "required": ["action"]}}}, ["actions"]),
        fn("finish", "End the task.", {"answer": text, "success": {"type": "boolean"}}, ["answer"]),
    ]


# For models without tool calling: the same actions as JSON in the reply.
JSON_HELP = (f"Reply with one JSON object: {{\"actions\": [{{\"action\": \"click\", \"x\": 412, \"y\": 230}}, "
             f"{{\"action\": \"type\", \"text\": \"hello\"}}]}}. Actions: {', '.join(_NAMES)}. {_HELP} "
             "To end the task: {\"action\": \"finish\", \"answer\": \"...\", \"success\": true}")


# --- normalisation ----------------------------------------------------------
_ALIASES = {
    "left_click": ("click", {}), "leftclick": ("click", {}), "tap": ("click", {}),
    "double_click": ("click", {"clicks": 2}), "doubleclick": ("click", {"clicks": 2}),
    "triple_click": ("click", {"clicks": 3}),
    "right_click": ("click", {"button": "right"}), "rightclick": ("click", {"button": "right"}),
    "middle_click": ("click", {"button": "middle"}),
    "mouse_move": ("move", {}), "hover": ("move", {}), "move_mouse": ("move", {}), "mousemove": ("move", {}),
    "left_click_drag": ("drag", {}), "drag_and_drop": ("drag", {}),
    "type_text": ("type", {}), "write": ("type", {}), "input_text": ("type", {}), "typing": ("type", {}),
    "keypress": ("key", {}), "key_press": ("key", {}), "press": ("key", {}), "hotkey": ("key", {}),
    "press_key": ("key", {}), "keys": ("key", {}),
    "sleep": ("wait", {}), "pause": ("wait", {}),
    "look": ("screenshot", {}), "observe": ("screenshot", {}),
    "done": ("answer", {}), "finish": ("answer", {}), "finished": ("answer", {}), "terminate": ("answer", {}),
    "final_answer": ("answer", {}), "complete": ("answer", {}), "stop": ("answer", {}),
    "fail": ("answer", {"success": False}),
}


_HOLD = re.compile(r"((ctrl|control|shift|alt|win)[+\s,]*)+", re.I)


def _num(v):
    if isinstance(v, bool):
        raise ValueError("boolean is not a number")
    if isinstance(v, str):
        v = float(v.strip()) if "." in v else int(v.strip())
    if isinstance(v, int) or isinstance(v, float) and math.isfinite(v):  # JSON as Python reads it has NaN, 1e999
        return v
    raise ValueError(f"not a number: {v!r}")


def _pair(v):
    if isinstance(v, (list, tuple)) and len(v) >= 2:
        return _num(v[0]), _num(v[1])
    if isinstance(v, str):
        nums = re.findall(r"-?\d+(?:\.\d+)?", v)
        if len(nums) >= 2:
            return _num(nums[0]), _num(nums[1])
    if isinstance(v, dict) and "x" in v and "y" in v:
        return _num(v["x"]), _num(v["y"])
    raise ValueError(f"not a coordinate pair: {v!r}")


def _clean_name(name):
    return name.strip().lower().replace("-", "_").replace(" ", "_")


def normalise(name, args):
    """Fold aliases into (canonical name, clean args) or raise ValueError."""
    if not isinstance(name, str | None):
        raise ValueError("the action must be a name, with its arguments beside it")
    name = _clean_name(name or "")
    args = dict(args or {})
    if name in ("computer", "computer_use", "gui", "mouse", "keyboard", "action", "act") and "action" in args:
        name = _clean_name(str(args.pop("action")))
    if name in _ALIASES:
        name, implied = _ALIASES[name]
        for k, v in implied.items():
            args.setdefault(k, v)
    if name not in ACTION_NAMES:
        raise ValueError(f"unknown action {name!r}; use one of {', '.join(ACTION_NAMES)}")

    out = {}
    if name in ("click", "move", "scroll"):
        if "x" in args and "y" in args:
            out["x"], out["y"] = _num(args["x"]), _num(args["y"])
        else:
            for k in ("coordinate", "coordinates", "point", "position", "start_box", "pos", "xy"):
                if k in args:
                    out["x"], out["y"] = _pair(args[k])
                    break
            else:
                raise ValueError(f"{name} needs x and y")
    if name == "click":
        button = str(args.get("button", "left")).lower()
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        out["button"] = button
        clicks = int(_num(args.get("clicks", args.get("count", args.get("num_clicks", 1)))))
        if clicks not in (1, 2, 3):
            raise ValueError("clicks must be 1, 2 or 3")
        out["clicks"] = clicks
        mods = args.get("modifiers", args.get("modifier"))
        if mods is None and _HOLD.fullmatch(str(args.get("text"))):   # any other text only names the target
            mods = args["text"]
        if isinstance(mods, str):
            mods = [m for m in re.split(r"[+\s,]+", mods) if m]
        out["modifiers"] = [str(m) for m in (mods or [])]
    elif name in ("drag", "zoom"):
        if all(k in args for k in ("x1", "y1", "x2", "y2")):
            out.update({k: _num(args[k]) for k in ("x1", "y1", "x2", "y2")})
        elif all(k in args for k in ("x", "y", "x2", "y2")):
            out.update({k: _num(args[a]) for k, a in (("x1", "x"), ("y1", "y"), ("x2", "x2"), ("y2", "y2"))})
        elif "region" in args and isinstance(args["region"], (list, tuple)) and len(args["region"]) == 4:
            out.update(dict(zip(("x1", "y1", "x2", "y2"), (_num(v) for v in args["region"]))))
        else:
            start = args.get("start_coordinate", args.get("start", args.get("from")))
            end = args.get("coordinate", args.get("end_coordinate", args.get("end", args.get("to"))))
            if start is None or end is None:
                raise ValueError(f"{name} needs x1, y1, x2, y2")
            (out["x1"], out["y1"]), (out["x2"], out["y2"]) = _pair(start), _pair(end)
        if name == "zoom" and (out["x2"] <= out["x1"] or out["y2"] <= out["y1"]):
            raise ValueError("zoom region needs x2 > x1 and y2 > y1")
    elif name == "scroll":
        direction = str(args.get("direction", args.get("scroll_direction", "down"))).lower()
        if direction not in ("up", "down", "left", "right"):
            raise ValueError("direction must be up, down, left or right")
        out["direction"] = direction
        amount = int(_num(args.get("n", args.get("amount", args.get("scroll_amount", args.get("clicks", 3))))))
        if amount < 0:
            out["direction"] = {"down": "up", "right": "left"}.get(direction, direction)
        out["amount"] = max(1, min(15, abs(amount)))
    elif name == "type":
        text = args.get("text", args.get("content", args.get("value")))
        if not isinstance(text, str) or text == "":
            raise ValueError("type needs non-empty text")
        out["text"] = text
    elif name == "key":
        keys = args.get("keys", args.get("key", args.get("text", args.get("combo"))))
        if isinstance(keys, list):
            keys = "+".join(str(k) for k in keys)
        if not isinstance(keys, str) or not keys.strip():
            raise ValueError("key needs keys, e.g. \"ctrl+s\"")
        out["keys"] = keys.strip()
        out["repeat"] = max(1, min(50, int(_num(args.get("n", args.get("repeat", 1))))))
    elif name == "wait":
        out["seconds"] = max(0.0, min(30.0, float(_num(args.get("n", args.get("seconds", args.get("duration", 1.0)))))))
    elif name == "answer":
        text = args.get("text", args.get("content", args.get("answer", args.get("result", ""))))
        out["text"] = text if isinstance(text, str) else json.dumps(text)
        success = args.get("success", True)
        if isinstance(success, str):
            success = success.strip().lower() not in ("false", "no", "0")
        out["success"] = bool(success)
    return name, out


def _listed(args):
    """The entries of an {"actions": [...]} object, or None if it isn't one."""
    items = args.get("actions")
    if isinstance(items, str):      # some models write the list as text
        items = json.loads(items)
    if isinstance(items, dict):
        items = [items]
    return items if isinstance(items, list) else None


def _from_item(item, call_id=None):
    """One entry of an actions list, or an OpenAI-style {"name", "arguments"} object."""
    if not isinstance(item, dict):
        return Action("?", {}, call_id, item, error="each action must be an object")
    args = dict(item)
    if "name" in args and "arguments" in args:
        name, args = args["name"], args["arguments"]
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {}
    else:
        name = args.pop("action", None) or args.pop("name", None) or args.pop("type", None)
    try:
        return Action(*normalise(name, args), call_id, item)
    except (ValueError, TypeError) as e:
        return Action(str(name), {}, call_id, item, error=str(e))


def from_tool_calls(tool_calls):
    actions = []
    for tc in tool_calls or []:
        fnc = tc.get("function") or {}
        name, call_id = fnc.get("name") or "", tc.get("id")
        raw_args = fnc.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
            items = _listed(args)
            if items:
                actions += [_from_item(it, call_id) for it in items]
            elif _clean_name(name) == "act" and "action" not in args:
                raise ValueError("actions must be a list with at least one action")
            else:
                actions.append(Action(*normalise(name, args), call_id, tc))
        except (ValueError, TypeError) as e:
            actions.append(Action(name or "?", {}, call_id, tc, error=str(e)))
    return actions


def _json_objects(text):
    """Yield top-level {...} substrings (string-aware brace matching).

    Quotes only count inside braces: prose has stray ones (a 15" monitor)."""
    depth, start, in_str, esc = 0, None, False, False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"' and depth:
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                yield text[start:i + 1]


_FUNC_RX = re.compile(r"\b([a-z_]+)\s*\(([^()]*)\)", re.I)


def from_text(text):
    """Actions from a text reply: JSON first, then function-call syntax."""
    actions = []
    text = text or ""
    for blob in _json_objects(text):
        try:
            obj = json.loads(blob)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        items = obj["actions"] if isinstance(obj.get("actions"), list) else [obj]
        if items == [obj] and not {"action", "name", "type"} & set(obj):
            continue
        actions = [_from_item(it) for it in items if isinstance(it, dict)]
        if actions:
            return actions
    # Function-call style: click(412, 230) / click(x=412, y=230) / type("hi")
    for m in _FUNC_RX.finditer(text):
        fname, body = m.group(1), m.group(2)
        try:
            normalise(fname, {})
        except ValueError as e:
            if "unknown action" in str(e):
                continue
        args = {}
        if re.match(r"\s*\w+\s*=", body):
            kw = re.findall(r"(\w+)\s*=\s*('[^']*'|\"[^\"]*\"|\[[^\]]*\]|[^,]+)", body)
            for k, v in kw:
                v = v.strip()
                if v[:1] in "'\"":
                    args[k] = v[1:-1]
                else:
                    try:
                        args[k] = json.loads(v)
                    except json.JSONDecodeError:
                        args[k] = v
        else:
            strs = re.findall(r"'([^']*)'|\"([^\"]*)\"", body)
            nums = re.findall(r"-?\d+(?:\.\d+)?", body)
            if strs:
                s = next(a or b for a, b in strs)
                args = {"text": s, "keys": s}
            elif len(nums) >= 4:
                args = dict(zip(("x1", "y1", "x2", "y2"), nums[:4]))
                if fname.lower() in ("click", "move", "scroll", "left_click", "double_click", "right_click"):
                    args = {"x": nums[0], "y": nums[1]}
            elif len(nums) >= 2:
                args = {"x": nums[0], "y": nums[1]}
            elif nums:
                args = {"seconds": nums[0]}  # wait(2)
        try:
            cname, cargs = normalise(fname, args)
            if cname == "answer" and body.strip() and not cargs["text"]:
                continue  # prose such as "we are done (almost)" must not end the run
            actions.append(Action(cname, cargs, None, m.group(0)))
        except (ValueError, TypeError):
            # Prose like "I will click (the blue one)" also matches; only keep
            # function-style calls that form a valid action.
            continue
    return actions
