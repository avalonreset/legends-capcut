"""Owner-safe CapCut window handling (Windows only).

CapCut (Qt 6) keeps several *owned, layered tool windows* alive next to the main
window: the EditPilot bubble, popup/panel hosts, etc. They are titled "CapCut" just
like the main window, but most of their pixels are fully transparent while they
still swallow mouse input.

Never ShowWindow / MoveWindow / SetForegroundWindow every window titled "CapCut".
Doing that stretches an invisible tool window over the whole editor: the owner can
see CapCut but every click lands on glass until CapCut is restarted.

Use :func:`place_capcut_main` to position CapCut and :func:`heal_capcut_input` at the
end of any automation that touched CapCut windows.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from typing import Any

GWL_EXSTYLE = -20
GW_OWNER = 4
WS_EX_LAYERED = 0x00080000
SW_HIDE = 0
SW_RESTORE = 9


def _user32() -> Any:
    u = ctypes.WinDLL("user32", use_last_error=True)
    # Physical pixels regardless of the caller's DPI mode (Canvas B = x 1920..3840).
    try:
        u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        pass
    return u


def _proc_name(pid: int) -> str:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    h = k.OpenProcess(0x1000, False, int(pid))
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        n = wt.DWORD(520)
        k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        return buf.value.rsplit("\\", 1)[-1].lower()
    finally:
        k.CloseHandle(h)


def list_capcut_windows() -> list[dict[str, Any]]:
    """All visible top-level windows owned by CapCut.exe, z-order top to bottom."""
    if os.name != "nt":
        return []
    u = _user32()
    u.GetWindow.restype = wt.HWND
    out: list[dict[str, Any]] = []
    names: dict[int, str] = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(h, _l):  # noqa: ANN001
        if not u.IsWindowVisible(h):
            return True
        pid = wt.DWORD()
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value not in names:
            names[pid.value] = _proc_name(pid.value)
        if names[pid.value] != "capcut.exe":
            return True
        r = wt.RECT()
        u.GetWindowRect(h, ctypes.byref(r))
        cls = ctypes.create_unicode_buffer(128)
        u.GetClassNameW(h, cls, 128)
        n = u.GetWindowTextLengthW(h)
        title = ctypes.create_unicode_buffer(n + 1)
        u.GetWindowTextW(h, title, n + 1)
        out.append({
            "hwnd": int(h or 0),
            "pid": int(pid.value),
            "class": cls.value,
            "title": title.value,
            "rect": (r.left, r.top, r.right - r.left, r.bottom - r.top),
            "owner": int(u.GetWindow(h, GW_OWNER) or 0),
            "layered": bool(u.GetWindowLongW(h, GWL_EXSTYLE) & WS_EX_LAYERED),
            "iconic": bool(u.IsIconic(h)),
        })
        return True

    u.EnumWindows(cb, 0)
    return out


def is_tool_window(w: dict[str, Any]) -> bool:
    """Owned or Qt tool-class windows: never move, resize or foreground these."""
    return bool(w.get("owner")) or "tool" in str(w.get("class", "")).lower()


def capcut_main_window(wins: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The real CapCut Home/Editor window: unowned, non-tool, largest."""
    wins = list_capcut_windows() if wins is None else wins
    mains = [w for w in wins if not is_tool_window(w)]
    if not mains:
        return None
    return max(mains, key=lambda w: (0 if w["iconic"] else 1, w["rect"][2] * w["rect"][3]))


def heal_capcut_input(min_w: int = 500, min_h: int = 500) -> list[dict[str, Any]]:
    """Hide large layered CapCut tool windows that would swallow the owner's clicks.

    Small ones (e.g. the EditPilot bubble) are left alone. CapCut re-shows its own
    popups when it needs them, so hiding is safe once automation is finished.
    """
    if os.name != "nt":
        return []
    u = _user32()
    healed = []
    for w in list_capcut_windows():
        x, y, cw, ch = w["rect"]
        if is_tool_window(w) and w["layered"] and cw >= min_w and ch >= min_h:
            u.ShowWindow(wt.HWND(w["hwnd"]), SW_HIDE)
            healed.append(w)
    return healed


def place_capcut_main(x: int = 1920, y: int = 0, w: int = 1920, h: int = 2088,
                      *, foreground: bool = True) -> dict[str, Any]:
    """Move ONLY the main CapCut window (default: Canvas B), then heal input."""
    if os.name != "nt":
        return {"ok": False, "error": "windows only"}
    u = _user32()
    main = capcut_main_window()
    if main is None:
        return {"ok": False, "error": "CapCut main window not found"}
    hw = wt.HWND(main["hwnd"])
    if main["iconic"]:
        u.ShowWindow(hw, SW_RESTORE)
    u.MoveWindow(hw, int(x), int(y), int(w), int(h), True)
    if foreground:
        u.SetForegroundWindow(hw)
    healed = heal_capcut_input()
    return {"ok": True, "main": main["hwnd"], "healed": [d["hwnd"] for d in healed]}


__all__ = [
    "capcut_main_window",
    "heal_capcut_input",
    "is_tool_window",
    "list_capcut_windows",
    "place_capcut_main",
]
