"""Is the focused control a password box? Asked through UI Automation, for the safety check only.
Needs the `comtypes` package."""
_UIA = None
_ERR = None


def available():
    return _load() is not None


def error():
    _load()
    return _ERR


def _load():
    global _UIA, _ERR
    if _UIA is not None or _ERR is not None:
        return _UIA
    try:
        import comtypes
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U
        _UIA = comtypes.client.CreateObject(U.CUIAutomation, interface=U.IUIAutomation)
    except Exception as e:  # comtypes missing, or UIA unavailable
        _ERR = f"{type(e).__name__}: {e}"
    return _UIA


def focused_is_password():
    auto = _load()
    if auto is None:
        return None
    try:
        return bool(auto.GetFocusedElement().CurrentIsPassword)
    except Exception:
        return None
