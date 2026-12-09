"""legends-capcut: an agent-native compiler, patcher and inspector for CapCut Desktop drafts."""

from __future__ import annotations

from typing import Any

__version__ = "0.1.2"

_EXPORTS = {
    "compile_draft": "draft",
    "inspect_draft": "draft",
    "validate_draft": "draft",
    "probe_media": "draft",
    "patch_scene": "patcher",
    "set_review_burnin": "patcher",
    "set_track_flags": "patcher",
    "scan_local_effects": "effects",
    "find_local_effect": "effects",
    "load_active_keymap": "effects",
    "analyze_beats": "beats",
    "beat_sync": "beats",
    "load_beat_markers_us": "beats",
    "run_doctor": "doctor",
}

__all__ = ["__version__", *sorted(_EXPORTS)]


def __getattr__(name: str) -> Any:
    mod = _EXPORTS.get(name)
    if mod is None:
        raise AttributeError(f"module 'legends_capcut' has no attribute '{name}'")
    import importlib

    return getattr(importlib.import_module(f".{mod}", __name__), name)
