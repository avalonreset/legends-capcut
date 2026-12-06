"""Live CapCut Desktop 9.2.8 GUI operator via Legends Bridge (cua-driver).

All subprocess calls use strict ``shell=False`` argv lists targeting the Legends Shell Kit
``shell.ps1`` (discovered dynamically, see ``discover_shell_ps1``) with exact ``pid`` +
``window_id`` scoping and dynamic keyboard shortcut resolution from CapCut's local
``User Data/Config/keymapSettings`` + ``Shortcut/*.json`` (via ``effects.load_active_keymap``).
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Sequence

try:  # Optional "vision" extra: import lazily so the package loads without it.
    import numpy as np
except ImportError:  # pragma: no cover - exercised only without numpy
    np = None  # type: ignore[assignment]
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover - exercised only without Pillow
    Image = ImageDraw = ImageFont = None  # type: ignore[assignment]

SHELL_PS1_ENV = "LEGENDS_SHELL_PS1"
HOME_WINDOW_MAX_WIDTH = 1600


def _require_vision() -> None:
    missing = [name for name, mod in (("numpy", np), ("Pillow", Image)) if mod is None]
    if missing:
        raise RuntimeError(
            "this GUI capture needs " + " and ".join(missing)
            + " (pip install legends-capcut[vision])"
        )


def discover_shell_ps1() -> Path | None:
    """Locate the Legends Shell Kit ``shell.ps1`` without any machine-specific path.

    Order: ``LEGENDS_SHELL_PS1`` env, ``legends-shell`` on PATH, a sibling
    ``legends-shell-kit`` checkout next to this repo, then the CTO Legends home.
    """
    cands: list[Path] = []
    env = os.environ.get(SHELL_PS1_ENV, "").strip()
    if env:
        cands.append(Path(env))
    found = shutil.which("legends-shell")
    if found:
        fp = Path(found)
        cands.append(fp if fp.suffix.lower() == ".ps1" else fp.with_name("shell.ps1"))
    cands.append(Path(__file__).resolve().parents[2] / "legends-shell-kit" / "scripts" / "shell.ps1")
    home = Path.home() / ".cto-legends"
    cands.append(home / "legends-shell-kit" / "scripts" / "shell.ps1")
    cands.append(home / "modules" / "legends-shell-kit" / "scripts" / "shell.ps1")
    for cand in cands:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None

# CapCut Desktop 9.2.8 Editor normalized viewport fractions (x0, y0, x1, y1)
PLAYER_PREVIEW_BOX_FRAC = (0.268, 0.082, 0.742, 0.515)
TIMELINE_RULER_X_FRACS = (0.14, 0.96)
TIMELINE_RULER_Y_FRAC = 0.59

# Built-in CapCut Factory Defaults (used when no custom Shortcut/*.json is active)
FACTORY_KEYMAP_SEQUENCE: dict[str, list[str]] = {
    "togglePlay": ["Space"],
    "speedPlayBackward": ["J"],
    "speedPlayPause": ["K"],
    "speedPlayForward": ["L"],
    "prevFrame": ["Left"],
    "nextFrame": ["Right"],
    "largePreFrame": ["Shift+Left"],
    "largeNextFrame": ["Shift+Right"],
    "locateFirstFrame": ["Home"],
    "locateLastFrame": ["End"],
    "prevCutPoint": ["Up"],
    "nextCutPoint": ["Down"],
    "cutoff": ["Ctrl+B"],
    "batchCut": ["Ctrl+Shift+B"],
    "switchToSelect": ["A"],
    "switchToCut": ["B"],
    "cutLeft": ["Q"],
    "cutRight": ["W"],
    "del": ["Backspace", "Del"],
    "undo": ["Ctrl+Z"],
    "redo": ["Ctrl+Shift+Z"],
    "quicklyAdjustZoomFit": ["Shift+Z"],
    "zoomIn": ["+", "="],
    "zoomOut": ["-"],
    "mainTrackAdsorb": ["Shift+Backspace"],
    "adsorb": ["S"],
    "linkage": ["Ctrl+L"],
    "toggleSegmentVisibe": ["Shift+E"],
    "segmentCombination": ["Alt+G"],
    "segmentRemoveCombination": ["Alt+Shift+G"],
    "segmentMakeGroup": ["Ctrl+G"],
    "segmentRemoveGroup": ["Ctrl+Shift+G"],
    "exportVideo": ["Ctrl+E"],
    "returnDraftPage": ["Ctrl+Alt+Q"],
    "mark": ["M"],
    "markBeat": ["Ctrl+J"],
    "markWithAnotherColor": ["Alt+M"],
    "nextTimeMark": ["Shift+M"],
    "prevTimeMark": ["Alt+Shift+M"],
    "toggleFullscreen": ["`"],
    "closeDialog": ["Escape"],
}

ACTION_ALIASES: dict[str, str] = {
    "play": "togglePlay",
    "pause": "togglePlay",
    "play_pause": "togglePlay",
    "toggle_play": "togglePlay",
    "shuttle_back": "speedPlayBackward",
    "shuttle_pause": "speedPlayPause",
    "shuttle_forward": "speedPlayForward",
    "prev_frame": "prevFrame",
    "next_frame": "nextFrame",
    "large_prev_frame": "largePreFrame",
    "large_next_frame": "largeNextFrame",
    "first_frame": "locateFirstFrame",
    "home": "locateFirstFrame",
    "reset_playhead": "locateFirstFrame",
    "last_frame": "locateLastFrame",
    "end": "locateLastFrame",
    "prev_cut": "prevCutPoint",
    "next_cut": "nextCutPoint",
    "split": "cutoff",
    "cut": "cutoff",
    "razor": "cutoff",
    "split_all": "batchCut",
    "batch_cut": "batchCut",
    "select": "switchToSelect",
    "select_tool": "switchToSelect",
    "blade": "switchToCut",
    "blade_tool": "switchToCut",
    "cut_tool": "switchToCut",
    "trim_left": "cutLeft",
    "trim_right": "cutRight",
    "delete": "del",
    "undo": "undo",
    "redo": "redo",
    "zoom_fit": "quicklyAdjustZoomFit",
    "zoom_in": "zoomIn",
    "zoom_out": "zoomOut",
    "toggle_magnet": "mainTrackAdsorb",
    "toggle_snap": "adsorb",
    "toggle_linkage": "linkage",
    "toggle_visible": "toggleSegmentVisibe",
    "compound": "segmentCombination",
    "uncompound": "segmentRemoveCombination",
    "group": "segmentMakeGroup",
    "ungroup": "segmentRemoveGroup",
    "export": "exportVideo",
    "export_video": "exportVideo",
    "return_home": "returnDraftPage",
    "home_page": "returnDraftPage",
    "close_editor": "returnDraftPage",
    "marker": "mark",
    "add_marker": "mark",
    "mark_beat": "markBeat",
    "fullscreen": "toggleFullscreen",
    "escape": "closeDialog",
}

_MODIFIER_TOKENS = {
    "ctrl": "CTRL",
    "control": "CTRL",
    "alt": "ALT",
    "shift": "SHIFT",
    "win": "WIN",
    "meta": "WIN",
}


def default_capcut_config_dir() -> Path:
    local_app = os.environ.get("LOCALAPPDATA", "")
    return Path(local_app) / "CapCut" / "User Data" / "Config"


def default_capcut_exe() -> Path:
    """Return the CapCut launcher, falling back to the newest versioned app folder."""
    local_app = os.environ.get("LOCALAPPDATA", "")
    launcher = Path(local_app) / "CapCut" / "Apps" / "CapCut.exe"
    if launcher.is_file():
        return launcher
    from .draft import default_capcut_app_dir

    app_dir = default_capcut_app_dir()
    if app_dir is not None and (app_dir / "CapCut.exe").is_file():
        return app_dir / "CapCut.exe"
    return launcher


def _find_pwsh() -> str:
    for cand in ("pwsh.exe", "pwsh", "powershell.exe"):
        found = shutil.which(cand)
        if found:
            return found
    return "pwsh.exe"


def _parse_json_stdout(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except Exception:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(text[start : end + 1])
                return parsed if isinstance(parsed, dict) else {"value": parsed}
            except Exception:
                pass
    return {"raw_stdout": text}


def _call_shell_command(
    subcommand: str,
    *,
    tool: str | None = None,
    arguments: dict[str, Any] | None = None,
    control_mode: str = "Standard",
    shell_ps1: Path | None = None,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """Invoke the Legends Shell Kit ``shell.ps1`` via strict ``shell=False`` argv."""
    script_path = Path(shell_ps1) if shell_ps1 else discover_shell_ps1()
    if script_path is None or not script_path.is_file():
        return {
            "ok": False,
            "error": (
                "Local Windows desktop bridge (shell.ps1) not found. Set LEGENDS_SHELL_PS1 to its path "
                "or put legends-shell on PATH. Core compiler, reader, patcher, storyboard, and readability "
                "commands run standalone without a GUI bridge."
            ),
        }
    argv = [
        _find_pwsh(),
        "-NoProfile",
        "-File",
        str(script_path),
        subcommand,
    ]
    if subcommand == "computer-use-call":
        if not tool:
            raise ValueError("computer-use-call requires a tool name")
        argv.extend(["-ComputerUseTool", str(tool)])
        argv.extend(["-ArgumentsJson", json.dumps(arguments or {}, separators=(",", ":"))])
        if control_mode and control_mode != "Standard":
            argv.extend(["-ControlMode", str(control_mode)])

    try:
        proc = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": f"Desktop bridge call failed: {exc}"}
    payload = _parse_json_stdout(proc.stdout)
    payload.setdefault("ok", proc.returncode == 0)
    payload["returncode"] = proc.returncode
    if proc.stderr.strip():
        payload["stderr"] = proc.stderr.strip()
    return payload


def focus_window(hwnd: int) -> bool:
    """Bring target HWND to foreground via Win32 user32 without un-maximizing it."""
    if not hwnd or os.name != "nt":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        h = ctypes.c_void_p(int(hwnd))
        # Only call SW_RESTORE (9) if the window is minimized; calling SW_RESTORE
        # on a maximized window un-maximizes/shrinks it.
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)
        return bool(user32.SetForegroundWindow(h))
    except Exception:
        return False


def resolve_capcut_keymap(
    config_dir: str | Path | None = None,
    *,
    profile_override: str | None = None,
) -> dict[str, Any]:
    """Resolve CapCut's active shortcuts through ``effects.load_active_keymap``.

    Honors ``LEGENDS_CAPCUT_USER_DATA``, ``LEGENDS_CAPCUT_KEYMAP`` and ``currentKeymapIndex``
    0..4, layered over the CapCut Factory Defaults in ``FACTORY_KEYMAP_SEQUENCE``.
    """
    from .effects import load_active_keymap

    cfg_root = Path(config_dir) if config_dir is not None else None
    km = load_active_keymap(config_dir=cfg_root, profile_override=profile_override)
    merged = {k: list(v) for k, v in FACTORY_KEYMAP_SEQUENCE.items()}
    for key, val in (km.get("bindings") or {}).items():
        if isinstance(val, list):
            non_empty = [str(x).strip() for x in val if str(x).strip()]
            if non_empty:
                merged[str(key)] = non_empty
    source_path = km.get("source_path")
    return {
        "profile": str(km.get("keymap")) if source_path else "CapCut Factory Default",
        "keymap_index": km.get("keymap_index"),
        "resolution": km.get("resolution"),
        "source_path": source_path,
        "config_dir": km.get("config_dir"),
        "sequence": merged,
    }


def parse_shortcut_combo(shortcut_str: str) -> tuple[str, dict[str, Any]]:
    """Convert a CapCut shortcut string (e.g. ``Ctrl+K``, ``Space``) into cua-driver args."""
    raw = str(shortcut_str or "").strip()
    if not raw:
        raise ValueError("Empty shortcut string")

    # Handle literal '+' key like 'Alt+Shift++' or '+'
    if raw == "+":
        return "press_key", {"key": "+"}

    parts: list[str] = []
    if raw.endswith("++"):
        prefix = raw[:-2]
        parts = [p for p in prefix.split("+") if p] + ["+"]
    else:
        parts = [p for p in raw.split("+") if p]

    if len(parts) == 1:
        return "press_key", {"key": parts[0]}

    normalized_keys: list[str] = []
    for tok in parts:
        low = tok.lower()
        if low in _MODIFIER_TOKENS:
            normalized_keys.append(_MODIFIER_TOKENS[low])
        else:
            normalized_keys.append(tok.upper() if len(tok) == 1 else tok)
    return "hotkey", {"keys": normalized_keys}


def resolve_action_shortcut(
    action_name: str,
    *,
    config_dir: str | Path | None = None,
    profile_override: str | None = None,
) -> dict[str, Any]:
    """Resolve a friendly action name or CapCut sequence key into a cua-driver command."""
    km = resolve_capcut_keymap(config_dir=config_dir, profile_override=profile_override)
    seq = km["sequence"]
    raw_name = str(action_name or "").strip()
    low_name = raw_name.lower()

    capcut_key = ACTION_ALIASES.get(low_name)
    if capcut_key is None:
        if raw_name in seq:
            capcut_key = raw_name
        else:
            for k in seq:
                if k.lower() == low_name:
                    capcut_key = k
                    break

    if capcut_key is None or capcut_key not in seq:
        raise ValueError(f"Unknown CapCut GUI action: {action_name!r}")

    bindings = seq[capcut_key]
    shortcut_str = bindings[0]
    tool_name, key_payload = parse_shortcut_combo(shortcut_str)
    return {
        "action": raw_name,
        "capcut_key": capcut_key,
        "profile": km["profile"],
        "source_path": km["source_path"],
        "shortcut": shortcut_str,
        "all_bindings": list(bindings),
        "tool": tool_name,
        "key_payload": key_payload,
    }


def _extract_windows_list(resp: dict[str, Any]) -> list[dict[str, Any]]:
    res = resp.get("result")
    if isinstance(res, dict) and isinstance(res.get("windows"), list):
        return [w for w in res["windows"] if isinstance(w, dict)]
    if isinstance(resp.get("windows"), list):
        return [w for w in resp["windows"] if isinstance(w, dict)]
    return []


def _is_capcut_window(win: dict[str, Any]) -> bool:
    app = str(win.get("app_name", "")).lower()
    title = str(win.get("title", "")).lower()
    return ("capcut" in app) or ("capcut" in title)


def _is_environment_testing_dialog(win: dict[str, Any]) -> bool:
    """Detect CapCut's post-update VEDetector 'Environment testing' dialog
    ('Your computer can run CapCut smoothly' with a Confirm button)."""
    app = str(win.get("app_name", "")).lower()
    title = str(win.get("title", "")).lower()
    return ("environment testing" in title) or ("vedetector" in app)


def dismiss_environment_testing_dialog(all_windows: Sequence[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Dismiss CapCut's post-update 'Environment testing' hardware-check popup if present."""
    if all_windows is None:
        resp = _call_shell_command("computer-use-call", tool="list_windows", arguments={})
        all_windows = _extract_windows_list(resp)
    dialogs = [w for w in all_windows if _is_environment_testing_dialog(w)]
    if not dialogs:
        return {"dismissed": False}
    dlg = dialogs[0]
    b = dlg.get("bounds") or {}
    w = int(b.get("width", 410))
    h = int(b.get("height", 308))
    left = int(b.get("x", b.get("left", 0)))
    top = int(b.get("y", b.get("top", 0)))
    cx = int(round(left + w * 0.50))
    cy = int(round(top + h * 0.855))
    hwnd = int(dlg.get("window_id", 0))
    pid = int(dlg.get("pid", 0))
    if hwnd:
        focus_window(hwnd)
        time.sleep(0.25)
    click_resp = _call_shell_command(
        "computer-use-call",
        tool="click",
        arguments={
            "pid": pid,
            "window_id": hwnd,
            "x": cx,
            "y": cy,
            "button": "left",
            "delivery_mode": "foreground",
        },
        control_mode="FullControl",
    )
    time.sleep(0.8)
    return {
        "dismissed": True,
        "window": dlg,
        "confirm_x": cx,
        "confirm_y": cy,
        "click_response": click_resp,
    }


def _window_area(win: dict[str, Any]) -> int:
    b = win.get("bounds") or {}
    return int(b.get("width", 0)) * int(b.get("height", 0))


def _pick_capcut_window(
    windows: Sequence[dict[str, Any]],
    *,
    prefer: str = "editor",
    exclude_window_id: int | None = None,
    allow_maximized_home: bool = False,
) -> dict[str, Any] | None:
    cands = [w for w in windows if _is_capcut_window(w)]
    if exclude_window_id is not None:
        cands = [w for w in cands if int(w.get("window_id", 0)) != int(exclude_window_id)]
    if not cands:
        return None

    on_screen = [w for w in cands if w.get("is_on_screen", True)]
    pool = on_screen or cands

    if prefer == "editor":
        editors = [
            w
            for w in pool
            if int((w.get("bounds") or {}).get("width", 0)) >= 1200
            and int((w.get("bounds") or {}).get("height", 0)) >= 700
        ]
        if editors:
            editors.sort(key=_window_area, reverse=True)
            return editors[0]

    if prefer == "home":
        # The Home window is mid-sized by default; never hand back a full-width Editor
        # window unless allow_maximized_home=True is explicitly requested.
        homes = [
            w
            for w in pool
            if 700 <= int((w.get("bounds") or {}).get("width", 0)) < HOME_WINDOW_MAX_WIDTH
            and int((w.get("bounds") or {}).get("height", 0)) >= 500
        ]
        if homes:
            homes.sort(key=_window_area)
            return homes[0]
        if allow_maximized_home:
            large = [
                w
                for w in pool
                if int((w.get("bounds") or {}).get("width", 0)) >= 700
                and int((w.get("bounds") or {}).get("height", 0)) >= 500
            ]
            if len(large) == 1:
                return large[0]
        return None

    pool.sort(key=_window_area, reverse=True)
    return pool[0]


def _extract_screenshot_bytes(resp: dict[str, Any]) -> bytes:
    res = resp.get("result") if isinstance(resp.get("result"), dict) else resp
    b64 = res.get("screenshot_png_b64")
    if not b64 and isinstance(res.get("screenshot"), dict):
        b64 = res["screenshot"].get("png_base64") or res["screenshot"].get("screenshot_png_b64")
    if not b64:
        raise RuntimeError("get_window_state response did not include screenshot_png_b64")
    return base64.b64decode(b64)


def gui_list_windows() -> dict[str, Any]:
    """List live CapCut windows observed via Legends Bridge ``cua-driver``."""
    resp = _call_shell_command("computer-use-call", tool="list_windows", arguments={})
    all_wins = _extract_windows_list(resp)
    capcut_wins = [w for w in all_wins if _is_capcut_window(w)]
    return {
        "ok": bool(resp.get("ok")),
        "capcut_window_count": len(capcut_wins),
        "all_window_count": len(all_wins),
        "windows": capcut_wins,
        "bridge_response": resp,
    }


def gui_status() -> dict[str, Any]:
    """Report Legends Bridge readiness, CapCut install path, active keymap, and live windows."""
    status_resp = _call_shell_command("computer-use-status")
    km = resolve_capcut_keymap()
    exe = default_capcut_exe()
    wins_resp: dict[str, Any] = {"ok": False, "windows": []}
    if status_resp.get("ok"):
        try:
            wins_resp = gui_list_windows()
        except Exception:
            pass
    windows = wins_resp.get("windows", [])
    return {
        "ok": bool(status_resp.get("ok")),
        "bridge_status": status_resp,
        "capcut_exe": str(exe),
        "capcut_exe_exists": exe.is_file(),
        "keymap_profile": km["profile"],
        "keymap_source": km["source_path"],
        "capcut_windows": windows,
        "editor_window": _pick_capcut_window(windows, prefer="editor"),
        "home_window": _pick_capcut_window(windows, prefer="home"),
    }


def gui_launch(wait_s: float = 25.0) -> dict[str, Any]:
    """Launch CapCut Desktop via Legends Bridge (WinSta0\\Default) and wait for Home window."""
    exe = default_capcut_exe()
    launch_resp = _call_shell_command(
        "computer-use-call",
        tool="launch_app",
        arguments={"path": str(exe)},
        control_mode="FullControl",
    )
    deadline = time.monotonic() + max(1.0, float(wait_s))
    found: dict[str, Any] | None = None
    env_dialogs_dismissed = 0
    while time.monotonic() < deadline:
        wins_info = gui_list_windows()
        all_wins = _extract_windows_list(wins_info.get("bridge_response") or {})
        if dismiss_environment_testing_dialog(all_wins).get("dismissed"):
            env_dialogs_dismissed += 1
            continue
        wins = wins_info.get("windows", [])
        cand = _pick_capcut_window(wins, prefer="home")
        if cand is not None:
            b = cand.get("bounds") or {}
            if int(b.get("width", 0)) >= 700 and int(b.get("height", 0)) >= 500:
                found = cand
                break
        time.sleep(0.8)

    return {
        "ok": found is not None,
        "capcut_exe": str(exe),
        "window": found,
        "env_dialogs_dismissed": env_dialogs_dismissed,
        "launch_response": launch_resp,
    }


def gui_open_project(
    row_index: int = 1,
    click_x: int = 560,
    click_y: int = 1154,
    *,
    wait_s: float = 25.0,
    allow_maximized_home: bool = False,
) -> dict[str, Any]:
    """Double-click a project card on CapCut Home and wait for the Editor window."""
    wins_info = gui_list_windows()
    all_wins = _extract_windows_list(wins_info.get("bridge_response") or {})
    if dismiss_environment_testing_dialog(all_wins).get("dismissed"):
        time.sleep(1.5)
        wins_info = gui_list_windows()
    home_win = _pick_capcut_window(
        wins_info.get("windows", []),
        prefer="home",
        allow_maximized_home=allow_maximized_home,
    )
    if home_win is None:
        return {"ok": False, "error": "CapCut Home window not found"}

    hp = int(home_win["pid"])
    hw = int(home_win["window_id"])
    focus_window(hw)
    time.sleep(0.35)

    target_x = int(click_x)
    target_y = int(click_y)
    if int(row_index) > 1 and click_y == 1154:
        target_y = click_y + (int(row_index) - 1) * 180

    dc_resp = _call_shell_command(
        "computer-use-call",
        tool="double_click",
        arguments={
            "pid": hp,
            "window_id": hw,
            "x": target_x,
            "y": target_y,
            "button": "left",
            "delivery_mode": "foreground",
        },
        control_mode="FullControl",
    )

    deadline = time.monotonic() + max(1.0, float(wait_s))
    ed_win: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        time.sleep(1.0)
        wins = gui_list_windows().get("windows", [])
        cand = _pick_capcut_window(wins, prefer="editor", exclude_window_id=hw)
        if cand is not None:
            b = cand.get("bounds") or {}
            if int(b.get("width", 0)) >= 1200 and int(b.get("height", 0)) >= 700:
                ed_win = cand
                break

    return {
        "ok": ed_win is not None,
        "row_index": int(row_index),
        "click_x": target_x,
        "click_y": target_y,
        "home_window": home_win,
        "editor_window": ed_win,
        "double_click_response": dc_resp,
    }


def gui_action(
    action_name: str,
    *,
    x: int | None = None,
    y: int | None = None,
    config_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Execute a resolved CapCut keyboard shortcut or pointer action on the live window."""
    wins_info = gui_list_windows()
    target = _pick_capcut_window(wins_info.get("windows", []), prefer="editor")
    if target is None:
        return {"ok": False, "action": action_name, "error": "No CapCut window found"}

    pid = int(target["pid"])
    hwnd = int(target["window_id"])
    focus_window(hwnd)
    time.sleep(0.15)

    low = str(action_name or "").strip().lower()
    if low in {"click", "double_click", "right_click"}:
        if x is None or y is None:
            raise ValueError(f"Pointer action '{low}' requires x and y coordinates")
        btn = "right" if low == "right_click" else "left"
        args = {
            "pid": pid,
            "window_id": hwnd,
            "x": int(x),
            "y": int(y),
            "button": btn,
            "delivery_mode": "foreground",
        }
        resp = _call_shell_command(
            "computer-use-call",
            tool=low,
            arguments=args,
            control_mode="FullControl",
        )
        return {
            "ok": bool(resp.get("ok")),
            "action": low,
            "tool": low,
            "target": {"pid": pid, "window_id": hwnd, "title": target.get("title", "")},
            "arguments": args,
            "bridge_response": resp,
        }

    resolved = resolve_action_shortcut(action_name, config_dir=config_dir)
    args = {
        "pid": pid,
        "window_id": hwnd,
        **resolved["key_payload"],
        "delivery_mode": "foreground",
    }
    resp = _call_shell_command(
        "computer-use-call",
        tool=resolved["tool"],
        arguments=args,
        control_mode="FullControl",
    )
    return {
        "ok": bool(resp.get("ok")),
        "action": action_name,
        "capcut_key": resolved["capcut_key"],
        "profile": resolved["profile"],
        "shortcut": resolved["shortcut"],
        "tool": resolved["tool"],
        "target": {"pid": pid, "window_id": hwnd, "title": target.get("title", "")},
        "bridge_response": resp,
    }


def gui_return_home() -> dict[str, Any]:
    """Return CapCut from Editor back to Home cleanly using ``returnDraftPage`` (Ctrl+Alt+Q)."""
    return gui_action("return_home")


def gui_scrub(x_frac: float) -> dict[str, Any]:
    """Click along the CapCut Editor timeline ruler at normalized fraction ``x_frac`` in [0, 1]."""
    frac = max(0.0, min(1.0, float(x_frac)))
    wins_info = gui_list_windows()
    target = _pick_capcut_window(wins_info.get("windows", []), prefer="editor")
    if target is None:
        return {"ok": False, "x_frac": frac, "error": "No CapCut Editor window found"}

    bounds = target.get("bounds") or {}
    w = int(bounds.get("width", 1920))
    h = int(bounds.get("height", 1080))
    x_left = int(round(w * TIMELINE_RULER_X_FRACS[0]))
    x_right = int(round(w * TIMELINE_RULER_X_FRACS[1]))
    click_x = int(round(x_left + frac * (x_right - x_left)))
    click_y = int(round(h * TIMELINE_RULER_Y_FRAC))

    pid = int(target["pid"])
    hwnd = int(target["window_id"])
    focus_window(hwnd)
    time.sleep(0.15)

    resp = _call_shell_command(
        "computer-use-call",
        tool="click",
        arguments={
            "pid": pid,
            "window_id": hwnd,
            "x": click_x,
            "y": click_y,
            "button": "left",
            "delivery_mode": "foreground",
        },
        control_mode="FullControl",
    )
    return {
        "ok": bool(resp.get("ok")),
        "x_frac": frac,
        "click_x": click_x,
        "click_y": click_y,
        "target": {"pid": pid, "window_id": hwnd, "bounds": bounds},
        "bridge_response": resp,
    }


def gui_screenshot(out_png: str | Path) -> dict[str, Any]:
    """Capture full-resolution optical glass PNG of the active CapCut window."""
    _require_vision()
    out_path = Path(out_png).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    _call_shell_command(
        "computer-use-call",
        tool="set_config",
        arguments={"key": "max_image_dimension", "value": 0},
    )
    wins_info = gui_list_windows()
    target = _pick_capcut_window(wins_info.get("windows", []), prefer="editor")
    if target is None:
        return {"ok": False, "path": str(out_path), "error": "No CapCut window found"}

    pid = int(target["pid"])
    hwnd = int(target["window_id"])
    st = _call_shell_command(
        "computer-use-call",
        tool="get_window_state",
        arguments={"pid": pid, "window_id": hwnd, "include_screenshot": True},
    )
    png_bytes = _extract_screenshot_bytes(st)
    out_path.write_bytes(png_bytes)
    with Image.open(io.BytesIO(png_bytes)) as im:
        width, height = im.size
    return {
        "ok": True,
        "path": str(out_path),
        "width": width,
        "height": height,
        "target": {"pid": pid, "window_id": hwnd, "title": target.get("title", "")},
    }


def stitch_playback_filmstrip(
    frames: Sequence[Image.Image],
    timestamps_s: Sequence[float],
    out_png: str | Path,
    *,
    crop_player: bool = True,
    player_box_frac: tuple[float, float, float, float] = PLAYER_PREVIEW_BOX_FRAC,
    tile_width: int = 420,
    cols: int = 4,
    title: str = "CAPCUT LIVE PLAYBACK PROOF",
) -> dict[str, Any]:
    """Crop, timestamp, measure inter-frame MAD, and stitch a burst into one proof PNG."""
    _require_vision()
    if not frames:
        raise ValueError("Cannot stitch playback filmstrip with zero frames")

    out_path = Path(out_png).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)

    processed: list[Image.Image] = []
    tw = max(160, int(tile_width))
    th: int | None = None
    for raw_img in frames:
        rgb = raw_img.convert("RGB")
        if crop_player:
            w, h = rgb.size
            x0 = int(round(w * player_box_frac[0]))
            y0 = int(round(h * player_box_frac[1]))
            x1 = max(x0 + 16, int(round(w * player_box_frac[2])))
            y1 = max(y0 + 16, int(round(h * player_box_frac[3])))
            rgb = rgb.crop((x0, y0, x1, y1))
        if th is None:
            aspect = rgb.height / float(max(1, rgb.width))
            th = max(90, int(round(tw * aspect)))
        processed.append(rgb.resize((tw, th), Image.Resampling.LANCZOS))

    tw, th = processed[0].size
    n = len(processed)
    n_cols = max(1, min(int(cols), n))
    n_rows = int(math.ceil(n / float(n_cols)))
    pad = 10
    banner_h = 44
    footer_h = 22
    cell_h = th + footer_h

    canvas_w = pad + n_cols * (tw + pad)
    canvas_h = banner_h + pad + n_rows * (cell_h + pad)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (8, 9, 12))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()

    frame_mads: list[float] = []
    prev_arr: np.ndarray | None = None
    for idx, tile in enumerate(processed):
        arr = np.asarray(tile.convert("L"), dtype=np.float32)
        mad: float | None = None
        if prev_arr is not None:
            mad = round(float(np.mean(np.abs(arr - prev_arr))), 2)
            frame_mads.append(mad)
        prev_arr = arr

        ts = float(timestamps_s[idx]) if idx < len(timestamps_s) else float(idx)
        tile_copy = tile.copy()
        td = ImageDraw.Draw(tile_copy)
        badge = f"t+{ts:.1f}s"
        td.rectangle([6, 6, 86, 24], fill=(0, 0, 0))
        td.text((10, 10), badge, fill=(255, 215, 106), font=font)

        r_idx = idx // n_cols
        c_idx = idx % n_cols
        x0 = pad + c_idx * (tw + pad)
        y0 = banner_h + pad + r_idx * (cell_h + pad)
        canvas.paste(tile_copy, (x0, y0))

        draw.rectangle([x0, y0 + th, x0 + tw, y0 + cell_h], fill=(20, 22, 28))
        mad_str = "-- (start)" if mad is None else f"{mad:.2f}"
        mad_col = (160, 170, 185) if mad is None else ((0, 235, 235) if mad >= 0.6 else (255, 196, 72))
        draw.text((x0 + 8, y0 + th + 5), f"F{idx + 1:02d}  t+{ts:.2f}s  |  MAD: {mad_str}", fill=mad_col, font=font)

    mean_mad = round(sum(frame_mads) / len(frame_mads), 2) if frame_mads else 0.0
    draw.rectangle([0, 0, canvas_w, banner_h], fill=(16, 18, 24))
    hdr_txt = (
        f"{title}  |  {n} frames  |  "
        f"{'PLAYER CROP' if crop_player else 'FULL WINDOW'}  |  MEAN MAD: {mean_mad:.2f}"
    )
    draw.text((pad, 14), hdr_txt, fill=(255, 215, 106), font=font)
    canvas.save(out_path)

    return {
        "out_png": str(out_path),
        "frame_count": n,
        "width": canvas_w,
        "height": canvas_h,
        "crop_player": crop_player,
        "frame_mads": frame_mads,
        "mean_mad": mean_mad,
    }


def gui_watch_playback(
    out_png: str | Path,
    *,
    duration_s: float = 8.0,
    fps: float = 2.0,
    crop_player: bool = True,
) -> dict[str, Any]:
    """Start live CapCut playback, capture a timed screenshot burst, pause safely, and stitch proof PNG.

    Uses a ``try ... finally`` guard so Space (pause) is ALWAYS sent even if
    capture raises an error.
    """
    _require_vision()
    dur = max(0.2, float(duration_s))
    rate = max(0.25, float(fps))
    interval_s = 1.0 / rate
    max_frames = max(2, int(round(dur * rate)) + 1)

    _call_shell_command(
        "computer-use-call",
        tool="set_config",
        arguments={"key": "max_image_dimension", "value": 0},
    )
    wins_info = gui_list_windows()
    target = _pick_capcut_window(wins_info.get("windows", []), prefer="editor")
    if target is None:
        return {"ok": False, "out_png": str(out_png), "error": "No CapCut Editor window found"}

    pid = int(target["pid"])
    hwnd = int(target["window_id"])
    play_cmd = resolve_action_shortcut("toggle_play")
    play_args = {
        "pid": pid,
        "window_id": hwnd,
        **play_cmd["key_payload"],
        "delivery_mode": "foreground",
    }

    focus_window(hwnd)
    time.sleep(0.15)

    frames: list[Image.Image] = []
    timestamps_s: list[float] = []
    paused_cleanly = False
    started_resp = _call_shell_command(
        "computer-use-call",
        tool=play_cmd["tool"],
        arguments=play_args,
        control_mode="FullControl",
    )
    if not started_resp.get("ok"):
        # Playback never started, so there is nothing to pause; sending the toggle again
        # would START playback and leave CapCut running.
        return {
            "ok": False,
            "out_png": str(out_png),
            "error": "Play shortcut dispatch failed; capture aborted",
            "start_response": started_resp,
        }

    try:
        t0 = time.monotonic()
        for idx in range(max_frames):
            target_t = idx * interval_s
            now_elapsed = time.monotonic() - t0
            if target_t > now_elapsed:
                time.sleep(target_t - now_elapsed)
            elapsed = round(time.monotonic() - t0, 3)
            st = _call_shell_command(
                "computer-use-call",
                tool="get_window_state",
                arguments={"pid": pid, "window_id": hwnd, "include_screenshot": True},
            )
            png_bytes = _extract_screenshot_bytes(st)
            with Image.open(io.BytesIO(png_bytes)) as im:
                frames.append(im.convert("RGB"))
            timestamps_s.append(elapsed)
            if elapsed >= dur:
                break
    finally:
        focus_window(hwnd)
        pause_resp = _call_shell_command(
            "computer-use-call",
            tool=play_cmd["tool"],
            arguments=play_args,
            control_mode="FullControl",
        )
        paused_cleanly = bool(pause_resp.get("ok"))

    filmstrip = stitch_playback_filmstrip(
        frames,
        timestamps_s,
        out_png,
        crop_player=crop_player,
        title=f"CAPCUT LIVE PLAYBACK ({dur:.1f}s @ {rate:.1f}fps)",
    )
    return {
        "ok": True,
        "out_png": filmstrip["out_png"],
        "duration_s": dur,
        "fps": rate,
        "crop_player": crop_player,
        "frame_count": filmstrip["frame_count"],
        "timestamps_s": timestamps_s,
        "frame_mads": filmstrip["frame_mads"],
        "mean_mad": filmstrip["mean_mad"],
        "paused_cleanly": paused_cleanly,
        "playback_started": bool(started_resp.get("ok")),
        "target": {"pid": pid, "window_id": hwnd, "title": target.get("title", "")},
    }


__all__ = [
    "ACTION_ALIASES",
    "FACTORY_KEYMAP_SEQUENCE",
    "PLAYER_PREVIEW_BOX_FRAC",
    "gui_action",
    "gui_launch",
    "gui_list_windows",
    "gui_open_project",
    "gui_return_home",
    "gui_screenshot",
    "gui_scrub",
    "gui_status",
    "gui_watch_playback",
    "parse_shortcut_combo",
    "resolve_action_shortcut",
    "resolve_capcut_keymap",
    "stitch_playback_filmstrip",
]
