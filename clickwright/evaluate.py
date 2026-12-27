"""Eval runner: simulator scenes and real-desktop tasks, with automatic checks.

Results go to runs/eval-<time>/results.json and results.md, one row per task run. Compare two
results.json files with `python -m clickwright.compare`.
"""
import csv
import io
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from datetime import datetime
from pathlib import Path

from . import __version__, png
from .agent import Agent, RunResult
from .config import ROOT, RUNS_DIR
from .llm import ChatClient
from .safety import Safety
from .sim import SCENES, SimDriver

TASKS_FILE = ROOT / "tasks" / "desktop.toml"


def load_desktop_tasks():
    return tomllib.loads(TASKS_FILE.read_text(encoding="utf-8"))["task"]


def _fmt(value, work):
    if isinstance(value, str):
        return value.replace("{work}", str(work))
    if isinstance(value, list):
        return [_fmt(v, work) for v in value]
    if isinstance(value, dict):
        return {k: _fmt(v, work) for k, v in value.items()}
    return value


# --- checks: what a task left behind, never what the agent says it did -------
def content_of(text):
    """File content in a task: the text itself, or `@name` for the file tasks/name."""
    return (TASKS_FILE.parent / text[1:]).read_text(encoding="utf-8") if text.startswith("@") else text


def write_files(files, work):
    for name, text in (files or {}).items():
        path = Path(work) / name
        if name.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content_of(text), encoding="utf-8")


def tree(work):
    """Every file under work as {relative path: text} and every folder as {path/: ""}. Line endings
    and white space at the end of a file don't count."""
    out = {}
    for p in sorted(Path(work).rglob("*")):
        name = p.relative_to(work).as_posix()
        if p.is_dir():
            out[name + "/"] = ""
        else:
            out[name] = p.read_bytes().decode("utf-8-sig", errors="replace").replace("\r\n", "\n").rstrip()
    return out


def _check_tree(c, answer, work):
    want = {name: content_of(text).rstrip() for name, text in c["files"].items()}
    for name in c["files"]:     # the folders a file is in are wanted too
        want.update({p.as_posix() + "/": "" for p in list(Path(name).parents)[:-1]})
    have = tree(work)
    wrong = {n: have[n][:80] if n in have else "missing" for n in want if have.get(n) != want[n]}
    wrong.update({n: "not expected" for n in have if n not in want})
    return not wrong, f"wrong: {wrong}" if wrong else "files as wanted"


def _check_picture(c, answer, work):
    p = Path(work) / c["path"]
    if not p.exists():
        return False, f"{c['path']} does not exist"
    try:
        _, _, channels, px = png.decode(p.read_bytes())
    except (ValueError, IndexError) as e:
        return False, f"{c['path']}: {e}"
    counts = {}
    for i in range(0, len(px), channels):
        colour = px[i:i + 3]
        counts[colour] = counts.get(colour, 0) + 1
    drawn = sum(counts.values()) - max(counts.values())
    return drawn >= c["pixels"], f"{drawn} pixels differ from the background, {p.stat().st_size} bytes"


def _check_answer(c, answer, work):
    return any(x.lower() in answer.lower() for x in c["any"]), f"answer {answer[:80]!r}"


def _check_answer_cmd(c, answer, work):
    out = subprocess.run(c["cmd"], capture_output=True, text=True, timeout=20).stdout
    m = re.search(c["pattern"], out)
    truth = m.group(1) if m else None
    return bool(truth) and truth.lower() in answer.lower(), f"truth {truth!r}, answer {answer[:80]!r}"


def shown(hwnd):
    """[(name, (left, top, right, bottom))] of what a window shows, from UI Automation. Only checks and
    the scripted routes read this: the agent works from pixels."""
    import comtypes.client
    comtypes.client.GetModule("UIAutomationCore.dll")
    from comtypes.gen import UIAutomationClient as U
    auto = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    out = []
    try:
        found = auto.ElementFromHandle(hwnd).FindAll(U.TreeScope_Descendants, auto.ControlViewCondition)
        for i in range(found.Length):
            e = found.GetElement(i)
            r = e.CurrentBoundingRectangle
            if e.CurrentName and not e.CurrentIsOffscreen:
                out.append((e.CurrentName.strip(), (r.left, r.top, r.right, r.bottom)))
    except comtypes.COMError:
        pass        # the window closed or changed while it was read
    return out


def _check_window(c, answer, work):
    """A window with this title shows this text, as UI Automation reads it."""
    from .win import windows
    try:
        seen = [name for w in windows.list_windows() if re.search(c["title"], w.title) for name, _ in shown(w.hwnd)]
    except ImportError as e:
        return False, f"needs UI Automation, pip install -e .[uia]: {e}"
    ok = any(re.search(c["pattern"], name) for name in seen)
    return ok, f"window {c['title']!r} " + ("shows it" if ok else "doesn't show it" if seen else "not found")


CHECKS = {"tree": _check_tree, "picture": _check_picture, "answer_contains": _check_answer,
          "answer_equals_cmd": _check_answer_cmd, "window": _check_window}


def check_desktop(task, answer, work):
    """(passed, details). `check` is one check or a list that must all pass."""
    checks = task["check"] if isinstance(task["check"], list) else [task["check"]]
    done = [CHECKS[c["kind"]](_fmt(c, work), answer or "", work) for c in checks]
    return all(ok for ok, _ in done), "; ".join(text for _, text in done)


# --- running ------------------------------------------------------------------
def _pids(names):
    """PIDs of running processes with these image names."""
    out = {}
    try:
        text = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return out
    wanted = {n.lower() for n in names}
    for row in csv.reader(io.StringIO(text)):
        if len(row) >= 2 and row[0].lower() in wanted:
            out.setdefault(row[0].lower(), set()).add(int(row[1]))
    return out


def _run(agent, prompt):
    """A crash fails the task, not the whole eval."""
    t0 = time.time()
    try:
        return agent.run(prompt)
    except Exception as e:
        return RunResult("error", reason=f"{type(e).__name__}: {e}", totals=dict(agent.client.total),
                         duration_s=round(time.time() - t0, 2))


def run_eval(profile, which="sim", only=None, repeats=1, max_steps=None, seed=0, budget_usd=None,
             safety_factory=None, driver_target="monitor:0", verbose=True, on_start=None, **agent_options):
    """on_start(name, driver, work) is called before each task; the scripted routes in tests/ use it.
    Other settings go to the Agent."""
    jobs = []
    if which in ("sim", "all"):
        jobs += [("sim", name, None) for name in SCENES]
    if which in ("desktop", "all"):
        jobs += [("desktop", t["id"], t) for t in load_desktop_tasks()]
    unknown = set(only or ()) - {name for _, name, _ in jobs}
    if unknown:
        raise ValueError(f"no such task: {', '.join(sorted(unknown))} (there are: {', '.join(j[1] for j in jobs)})")
    jobs = [j for j in jobs if not only or j[1] in only]

    out_dir = RUNS_DIR / f"eval-{datetime.now():%Y%m%d-%H%M%S}-{profile.name}"
    out_dir.mkdir(parents=True, exist_ok=True)
    options = {"budget_usd": budget_usd, "runs_dir": out_dir, "verbose": verbose, **agent_options}
    rows = []
    for rep in range(repeats):
        for kind, name, task in jobs:
            client = ChatClient.from_profile(profile)
            if kind == "sim":
                driver = SimDriver(name, seed=seed + rep)
                agent = Agent(profile, driver, client, Safety(corner_failsafe=False), max_steps=max_steps or 30,
                              platform_name="a simulated desktop", **options)
                if on_start:
                    on_start(name, driver, None)
                res = _run(agent, driver.scene.task)
                passed, details = driver.scene.check(res.answer)
            else:
                res, passed, details = _run_desktop(profile, client, task, out_dir / "work" / f"{name}-{rep}",
                                                    safety_factory, driver_target, max_steps, on_start, options)
            rows.append(_row(kind, name, rep, res, passed, details))
            _save(out_dir, profile, rows)       # after every task, so a stopped eval keeps its results
            if verbose:
                word = "SKIP" if res.status == "skipped" else "PASS" if passed else "FAIL"
                print(f"== {kind}:{name} #{rep}: {word} ({res.status}, {res.steps} steps) {details if not passed else ''}",
                      flush=True)
            if res.status == "stopped":         # the kill switch stops the eval, not only this task
                return out_dir, rows, _summary(rows)
    shutil.rmtree(out_dir / "work", ignore_errors=True)
    return out_dir, rows, _summary(rows)


def _run_desktop(profile, client, task, work, safety_factory, target, max_steps, on_start, options):
    from .driver import WindowsDriver
    from .win import windows as W
    work.mkdir(parents=True, exist_ok=True)
    write_files(task.get("write_files"), work)
    before = _pids(task.get("cleanup") or [])
    # Safety first: --protect-existing must snapshot windows before the task opens its own.
    safety = safety_factory() if safety_factory else Safety()
    existing = {w["hwnd"] for w in W.all_top_level()}
    try:
        busy = _protected_single_instance(task, safety, W)
        if busy:
            return RunResult("skipped", reason=busy), False, busy
        for cmd in task.get("setup") or []:
            subprocess.Popen(_fmt(cmd, work), close_fds=True)
        time.sleep(2.5 if task.get("setup") else 0.5)
        driver = WindowsDriver(target, protect=safety.is_protected)
        agent = Agent(profile, driver, client, safety, max_steps=max_steps or task.get("max_steps", 25), **options)
        if on_start:
            on_start(task["id"], driver, work)
        res = _run(agent, _fmt(task["prompt"], work))
    finally:
        if safety.kill_switch:
            safety.kill_switch.stop()
    passed, details = check_desktop(task, res.answer, work)
    # Close the windows this task opened (so the next task's snapshot doesn't
    # protect them), then any leftover processes it started.
    W.close_windows([w["hwnd"] for w in W.all_top_level() if w["hwnd"] not in existing and not W.is_shell(w)])
    time.sleep(1.0)
    for proc, pids in _pids(task.get("cleanup") or []).items():
        for pid in pids - before.get(proc, set()):
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    return res, passed, details


def _protected_single_instance(task, safety, W):
    """Single-instance apps (Settings) reuse their open window. If that window is
    protected, the agent could never see it, so the task is skipped, not failed.
    `single_instance` lists window-title regexes (UWP windows all belong to
    ApplicationFrameHost.exe, so the process name doesn't say which app it is)."""
    pats = [re.compile(t) for t in task.get("single_instance") or []]
    if not pats:
        return None
    for w in W.all_top_level():
        if any(p.search(w.get("title") or "") for p in pats) and safety.is_protected(w):
            return "the app is already open in a protected window; close it and rerun"
    return None


# --- results --------------------------------------------------------------------
def _row(kind, name, rep, res, passed, details):
    tot = res.totals or {}
    return {"kind": kind, "task": name, "repeat": rep, "passed": bool(passed), "status": res.status,
            "steps": res.steps, "requests": tot.get("calls", 0), "input_tokens": tot.get("prompt_tokens", 0),
            "cached_tokens": tot.get("cached_tokens", 0), "output_tokens": tot.get("completion_tokens", 0),
            "model_seconds": round(tot.get("latency", 0.0), 2), "seconds": res.duration_s,
            "cost_usd": round(tot.get("cost_usd", 0.0), 5), "answer": res.answer, "reason": res.reason,
            "details": details, "run_dir": res.run_dir}


def _summary(rows):
    ran = [r for r in rows if r["status"] != "skipped"]
    total = {k: round(sum(r[k] for r in ran), 4) for k in
             ("steps", "requests", "input_tokens", "cached_tokens", "output_tokens", "model_seconds", "seconds", "cost_usd")}
    return {"tasks": len(ran), "passed": sum(r["passed"] for r in ran), "skipped": len(rows) - len(ran), **total}


def _save(out_dir, profile, rows):
    data = {"clickwright": __version__, "profile": profile.name, "model": profile.model, "rows": rows,
            "summary": _summary(rows)}
    (out_dir / "results.json").write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    (out_dir / "results.md").write_text(_markdown(profile, rows), encoding="utf-8")


def _markdown(profile, rows):
    s = _summary(rows)
    head = ("task", "result", "status", "steps", "requests", "input", "cached", "output", "model s", "total s", "cost", "run")
    lines = [f"# Eval: {profile.name} ({profile.model}), Clickwright {__version__}", "",
             f"Passed {s['passed']}/{s['tasks']}" + (f" ({s['skipped']} skipped)" if s["skipped"] else ""), "",
             "| " + " | ".join(head) + " |", "|---" * len(head) + "|"]

    def numbers(r):
        return [r["steps"], r["requests"], r["input_tokens"], r["cached_tokens"], r["output_tokens"],
                round(r["model_seconds"], 1), round(r["seconds"], 1), f"${r['cost_usd']}"]
    for r in rows:
        word = "SKIP" if r["status"] == "skipped" else "PASS" if r["passed"] else "FAIL"
        cells = [f"{r['kind']}:{r['task']}", word, r["status"], *numbers(r), os.path.basename(r["run_dir"] or "")]
        lines.append("| " + " | ".join(map(str, cells)) + " |")
    lines.append("| " + " | ".join(map(str, ["all", f"{s['passed']}/{s['tasks']}", "", *numbers(s), ""])) + " |")
    return "\n".join(lines) + "\n"
