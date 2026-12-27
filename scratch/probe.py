"""Throwaway: what does a GitHub-hosted Windows machine offer a pixel agent?"""
import json, os, subprocess, sys, time, traceback
from pathlib import Path
from clickwright.win import DPI_MODE, screen, uia, windows as W, input as I
from clickwright.win.api import kernel32, user32
import ctypes

out = Path("probe-out"); out.mkdir(exist_ok=True)
def shot(name):
    try:
        cap = screen.capture(screen.monitors()[0].rect, max_long_edge=1280)
        (out / f"{name}.png").write_bytes(cap.png())
        return len(set(cap.bgra[i:i+4] for i in range(0, len(cap.bgra), 4 * 97)))
    except Exception as e:
        return repr(e)
sid = ctypes.c_uint32(); kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
print("session", sid.value, "active console", kernel32.WTSGetActiveConsoleSessionId(), "dpi", DPI_MODE)
print("monitors", [m.to_dict() for m in screen.monitors()])
print("uia", uia.available(), uia.error())
print("foreground", W.foreground())
for w in W.list_windows(): print("  window", w.process, w.class_name, repr(w.title), w.rect)
print("colours in first screenshot", shot("00-start"))
work = Path(os.environ["RUNNER_TEMP"]) / "probe"; work.mkdir(exist_ok=True)
(work / "a.txt").write_text("hello\n")
apps = {
 "notepad": ["notepad.exe"], "mspaint": ["mspaint.exe"], "calc": ["calc.exe"], "explorer": ["explorer.exe", str(work)],
 "wordpad": ["write.exe"], "settings": ["cmd", "/c", "start", "", "ms-settings:about"], "charmap": ["charmap.exe"],
 "regedit": ["regedit.exe"], "taskmgr": ["taskmgr.exe"], "control": ["control.exe"], "cmd": ["cmd.exe", "/c", "start", "cmd.exe"],
 "msedge": ["cmd", "/c", "start", "msedge", "about:blank"], "snip": ["snippingtool.exe"], "winver": ["winver.exe"],
 "iexpress": ["iexpress.exe"], "mmc": ["mmc.exe"], "msinfo": ["msinfo32.exe"], "odbc": ["odbcad32.exe"],
}
for name, cmd in apps.items():
    before = {w["hwnd"] for w in W.all_top_level()}
    t = time.time()
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        print(f"== {name}: cannot start: {e}"); continue
    new = []
    while time.time() - t < 12:
        new = [w for w in W.list_windows() if w.hwnd not in before]
        if new: break
        time.sleep(0.1)
    took = time.time() - t
    time.sleep(2)
    new = [w for w in W.list_windows() if w.hwnd not in before]
    print(f"== {name}: {took:.1f}s", [(w.process, w.class_name, w.title, w.rect.to_dict()) for w in new])
    if new:
        els = uia.elements(new[0].hwnd, screen.virtual_screen(), 200)
        print("   focus", W.foreground().hwnd == new[0].hwnd, "elements", len(els), [(e["role"], e["name"]) for e in els][:45])
        if name in ("notepad", "wordpad"):
            I.type_text("Hello from Clickwright 123"); time.sleep(.5)
    print("   colours", shot(name))
    W.close_windows([w["hwnd"] for w in W.all_top_level() if w["hwnd"] not in before and not W.is_shell(w)])
    time.sleep(1)
    left = [w for w in W.list_windows() if w.hwnd not in before]
    if left:
        print("   left after close:", [(w.process, w.title) for w in left]); shot(name + "-after-close")
        I.key("alt+n"); time.sleep(.7)
        for w in W.list_windows():
            if w.hwnd not in before and w.process not in ("explorer.exe",):
                subprocess.run(["taskkill", "/F", "/PID", str(w.pid)], capture_output=True)
        time.sleep(.5)
I.key("win"); time.sleep(3); shot("zz-start-menu"); print("start menu", W.foreground()); I.key("esc")
