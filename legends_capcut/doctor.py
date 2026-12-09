"""Readiness report: what this machine can do with legends-capcut right now."""

from __future__ import annotations

import importlib
import importlib.util
import platform
import shutil
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .draft import (
    CAPCUT_APP_VERSION,
    _pick_font,
    default_capcut_app_dir,
    default_capcut_user_data,
    default_drafts_root,
    default_root_meta_path,
)


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def run_doctor(capcut_user_data: str | Path | None = None, capcut_app_dir: str | Path | None = None) -> dict[str, Any]:
    ud = Path(capcut_user_data) if capcut_user_data else default_capcut_user_data()
    app = Path(capcut_app_dir) if capcut_app_dir else default_capcut_app_dir()
    drafts = default_drafts_root(ud)
    cache = ud / "Cache" / "effect"
    try:
        cached_effects = sum(1 for p in cache.iterdir() if p.is_dir()) if cache.is_dir() else 0
    except OSError:
        cached_effects = 0
    try:
        from .effects import load_active_keymap

        km = load_active_keymap(ud)
        keymap = {"keymap": km["keymap"], "resolution": km["resolution"], "fallback_actions": km["factory_fallback_actions"]}
    except Exception as exc:  # pragma: no cover - defensive
        keymap = {"error": str(exc)}

    deps = {name: _has(name) for name in ("numpy", "scipy", "PIL", "soundfile", "faster_whisper")}
    tools = {name: bool(shutil.which(name)) for name in ("ffmpeg", "ffprobe")}
    siblings = {name: _has(f"legends_capcut.{name}") for name in ("storyboard", "readability", "gui")}
    font = _pick_font(None)
    installed_version = app.name if app else None
    checks = {
        "capcut_installed": bool(app and app.is_dir()),
        "capcut_user_data": ud.is_dir(),
        "drafts_root": drafts.is_dir(),
        "effects_cache": cached_effects > 0,
        "beat_sync_dsp": deps["numpy"] and deps["scipy"],
        "beat_png": deps["PIL"],
        "ffprobe": tools["ffprobe"],
        "ffmpeg": tools["ffmpeg"],
        "bold_font": bool(font),
    }
    notes: list[str] = []
    if installed_version and not installed_version.startswith(CAPCUT_APP_VERSION):
        notes.append(f"Installed CapCut {installed_version}; drafts target the {CAPCUT_APP_VERSION} schema. Validate after opening once.")
    if not checks["capcut_installed"]:
        notes.append("CapCut Desktop not found: compile, inspect, validate and patch still work on any folder.")
    if not checks["beat_sync_dsp"]:
        notes.append('Beat sync needs numpy and scipy: pip install "legends-capcut[beats]".')
    if not (deps["numpy"] and deps["PIL"]):
        notes.append('Storyboard, readability probes and GUI capture need numpy and Pillow: pip install "legends-capcut[vision]".')
    if not checks["ffprobe"]:
        notes.append("ffprobe missing: video clips need width/height/media_duration_s hints in the spec; images and WAV are probed natively.")
    if not checks["bold_font"]:
        notes.append("No bold font found: set LEGENDS_FONT_PATH or pass --font (Legends-Bold.ttf recommended).")
    return {
        "ok": True,
        "version": __version__,
        "python": sys.version.split()[0],
        "platform": platform.system(),
        "target_capcut_version": CAPCUT_APP_VERSION,
        "installed_capcut_version": installed_version,
        "paths": {
            "capcut_user_data": str(ud),
            "capcut_app_dir": str(app) if app else None,
            "drafts_root": str(drafts),
            "root_meta_info": str(default_root_meta_path(ud)),
            "font": font or None,
        },
        "cached_effect_folders": cached_effects,
        "keymap": keymap,
        "optional_python": deps,
        "external_tools": tools,
        "sibling_modules": siblings,
        "checks": checks,
        "ready": {
            "compile": True,
            "inspect_validate_patch": True,
            "beat_sync": checks["beat_sync_dsp"],
            "storyboard": siblings["storyboard"] and deps["numpy"] and deps["PIL"],
            "readability": siblings["readability"] and deps["numpy"],
            "gui": siblings["gui"] and checks["capcut_installed"] and deps["numpy"] and deps["PIL"],
        },
        "notes": notes,
    }
