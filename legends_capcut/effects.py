"""Dynamic local discovery of CapCut effects and the active keyboard shortcut map.

Nothing here is hardcoded to one machine: effects are scanned from the live CapCut cache
and install folders, and shortcuts are read from the keymap the user actually selected.
Every function degrades gracefully (empty catalog, factory keymap) when CapCut is absent,
for example in CI.
"""

from __future__ import annotations

import configparser
import json
import os
from pathlib import Path
from typing import Any, Iterable

from .draft import default_capcut_app_dir, default_capcut_user_data, default_drafts_root

# Material buckets whose entries carry an effect id + display name, mapped to a catalog kind.
_HARVEST_BUCKETS = {
    "transitions": "transition",
    "video_effects": "video_effect",
    "effects": "effect",
    "filters": "filter",
    "stickers": "sticker",
    "text_templates": "text_template",
    "flowers": "text_effect",
    "material_animations": "animation",
}

_TAG_NAME_MARKERS = ("_TAG_", "Editor_Sticker_Config", "Editor_")


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError):
        return None


def _fwd(p: Path | str) -> str:
    return str(p).replace("\\", "/")


def _human_name(raw: Any) -> str:
    name = str(raw or "").strip()
    if not name or any(m in name for m in _TAG_NAME_MARKERS):
        return ""
    return name


def _iter_draft_contents(drafts_root: Path, max_drafts: int) -> Iterable[Path]:
    if not drafts_root.is_dir():
        return
    seen = 0
    try:
        children = sorted(drafts_root.iterdir(), key=lambda p: p.name)
    except OSError:
        return
    for d in children:
        if seen >= max_drafts or not d.is_dir():
            continue
        seen += 1
        root = d / "draft_content.json"
        if root.is_file():
            yield root
        tl = d / "Timelines"
        if tl.is_dir():
            try:
                for sub in tl.iterdir():
                    cand = sub / "draft_content.json"
                    if cand.is_file():
                        yield cand
            except OSError:
                continue


def harvest_effect_names(
    drafts_root: str | Path | None = None,
    *,
    max_drafts: int = 200,
    user_data: str | Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Read-only harvest of ``effect_id -> {name, kind, category, path}`` from existing drafts."""
    root = Path(drafts_root) if drafts_root else default_drafts_root(user_data)
    out: dict[str, dict[str, Any]] = {}
    for dc_path in _iter_draft_contents(root, max_drafts):
        dc = _read_json(dc_path)
        if not isinstance(dc, dict):
            continue
        mats = dc.get("materials") or {}
        for bucket, kind in _HARVEST_BUCKETS.items():
            for m in mats.get(bucket, []) or []:
                if not isinstance(m, dict):
                    continue
                entries = m.get("animations", []) if bucket == "material_animations" else [m]
                for e in entries or []:
                    if not isinstance(e, dict):
                        continue
                    eid = str(e.get("effect_id") or (e.get("id") if bucket == "material_animations" else "") or "")
                    name = _human_name(e.get("name"))
                    if not eid or not name or eid in out:
                        continue
                    sub = str(e.get("type", "")) if bucket == "material_animations" else ""
                    out[eid] = {
                        "name": name,
                        "kind": kind,
                        "subtype": sub,
                        "category": str(e.get("category_name", "")),
                        "resource_id": str(e.get("resource_id", "")),
                        "path": str(e.get("path", "")),
                    }
    return out


def _cache_payload_dir(effect_dir: Path) -> Path | None:
    try:
        dirs = [p for p in effect_dir.iterdir() if p.is_dir() and not p.name.endswith("_tmp")]
        dirs = [p for p in dirs if any(True for _ in p.iterdir())]
        if not dirs:
            return None
        return max(dirs, key=lambda p: p.stat().st_mtime)
    except OSError:
        return None


def scan_local_effects(
    capcut_user_data: str | Path | None = None,
    capcut_app_dir: str | Path | None = None,
    *,
    drafts_root: str | Path | None = None,
    harvest_names: bool = True,
) -> list[dict[str, Any]]:
    """Catalog locally available effects by name, id and on-disk path.

    Sources:
      * ``<User Data>/Cache/effect/<effect_id>/<hash>/`` downloaded effects, transitions,
        animations and filters (names harvested from existing drafts, read-only).
      * ``<App>/Resources/DefaultAdjustBundle/<name>/`` built-in adjustment bundles.
      * ``<App>/Resources/MixMode/`` blend modes listed in ``MixMode.json``.
    Returns an empty list when CapCut is not installed.
    """
    ud = Path(capcut_user_data) if capcut_user_data else default_capcut_user_data()
    names = harvest_effect_names(drafts_root, user_data=ud) if harvest_names else {}
    catalog: list[dict[str, Any]] = []

    cache = ud / "Cache" / "effect"
    if cache.is_dir():
        try:
            effect_dirs = sorted(p for p in cache.iterdir() if p.is_dir())
        except OSError:
            effect_dirs = []
        for ed in effect_dirs:
            payload = _cache_payload_dir(ed)
            if payload is None:
                continue
            eid = ed.name
            known = names.get(eid, {})
            cfg = _read_json(payload / "config.json")
            cfg_name = _human_name(cfg.get("name")) if isinstance(cfg, dict) else ""
            catalog.append(
                {
                    "effect_id": eid,
                    "id": eid,
                    "name": known.get("name") or cfg_name or "",
                    "kind": known.get("kind", "effect"),
                    "subtype": known.get("subtype", ""),
                    "category": known.get("category", ""),
                    "resource_id": known.get("resource_id", ""),
                    "path": _fwd(payload),
                    "source": "cache",
                    "named_from": "draft" if known.get("name") else ("config" if cfg_name else ""),
                }
            )

    app_dirs: list[Path] = []
    if capcut_app_dir:
        base = Path(capcut_app_dir)
        if (base / "Resources").is_dir():
            app_dirs = [base]
        elif base.is_dir():
            app_dirs = sorted(p for p in base.iterdir() if (p / "Resources").is_dir())[-1:]
    else:
        found = default_capcut_app_dir()
        app_dirs = [found] if found else []

    for app in app_dirs:
        dab = app / "Resources" / "DefaultAdjustBundle"
        if dab.is_dir():
            for sub in sorted(p for p in dab.iterdir() if p.is_dir()):
                catalog.append(
                    {
                        "effect_id": sub.name,
                        "id": sub.name,
                        "name": sub.name,
                        "kind": "adjustment",
                        "subtype": "",
                        "category": "DefaultAdjustBundle",
                        "resource_id": "",
                        "path": _fwd(sub),
                        "source": "app",
                        "named_from": "folder",
                    }
                )
        mm = app / "Resources" / "MixMode"
        if mm.is_dir():
            listed: set[str] = set()
            data = _read_json(mm / "MixMode.json")
            for item in (data or {}).get("resourceList", []) if isinstance(data, dict) else []:
                if not isinstance(item, dict):
                    continue
                folder = mm / str(item.get("path", ""))
                listed.add(folder.name)
                catalog.append(
                    {
                        "effect_id": str(item.get("effectId", "")),
                        "id": str(item.get("effectId", "")),
                        "name": str(item.get("nameId", folder.name)),
                        "kind": "mix_mode",
                        "subtype": "",
                        "category": "MixMode",
                        "resource_id": str(item.get("resourceId", "")),
                        "path": _fwd(folder),
                        "source": "app",
                        "named_from": "MixMode.json",
                    }
                )
            for sub in sorted(p for p in mm.iterdir() if p.is_dir() and p.name not in listed):
                catalog.append(
                    {
                        "effect_id": sub.name, "id": sub.name, "name": sub.name, "kind": "mix_mode",
                        "subtype": "", "category": "MixMode", "resource_id": "", "path": _fwd(sub),
                        "source": "app", "named_from": "folder",
                    }
                )
    if capcut_user_data is None and capcut_app_dir is None and drafts_root is None and harvest_names:
        # A fresh default scan replaces the cached catalog so find_local_effect sees
        # effects downloaded since the first lookup.
        global _CATALOG_CACHE
        _CATALOG_CACHE = catalog
    return catalog


def summarize_catalog(catalog: list[dict[str, Any]]) -> dict[str, Any]:
    kinds: dict[str, int] = {}
    for e in catalog:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    return {
        "count": len(catalog),
        "named": sum(1 for e in catalog if e.get("name")),
        "by_kind": dict(sorted(kinds.items())),
    }


_CATALOG_CACHE: list[dict[str, Any]] | None = None


def find_local_effect(
    name_or_id: str,
    *,
    kind: str | None = None,
    catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Resolve a human name (case-insensitive) or effect id to a catalog entry.

    ``kind`` narrows the search (``transition``, ``animation``, ``filter``...). Exact name
    beats prefix beats substring; entries with a cache path win ties.
    """
    global _CATALOG_CACHE
    if catalog is None:
        if _CATALOG_CACHE is None:
            _CATALOG_CACHE = scan_local_effects()
        catalog = _CATALOG_CACHE
    q = str(name_or_id or "").strip().lower()
    if not q:
        return None
    pool = [e for e in catalog if not kind or e.get("kind") == kind] or ([] if kind else catalog)
    for e in pool:
        if str(e.get("effect_id", "")).lower() == q:
            return e
    ranked: list[tuple[int, int, dict[str, Any]]] = []
    for e in pool:
        n = str(e.get("name", "")).lower()
        if not n:
            continue
        score = 0 if n == q else 1 if n.startswith(q) else 2 if q in n else None
        if score is not None:
            ranked.append((score, 0 if e.get("path") else 1, e))
    if not ranked:
        return None
    ranked.sort(key=lambda r: (r[0], r[1]))
    return ranked[0][2]


# ---------------------------------------------------------------------------
# Keymap
# ---------------------------------------------------------------------------

CORE_ACTIONS = (
    "togglePlay",
    "cutoff",
    "batchCut",
    "switchToSelect",
    "switchToCut",
    "exportVideo",
    "returnDraftPage",
    "locateFirstFrame",
    "locateLastFrame",
    "prevCutPoint",
    "nextCutPoint",
    "quicklyAdjustZoomFit",
    "undo",
    "redo",
)

FACTORY_KEYMAP: dict[str, list[str]] = {
    "togglePlay": ["Space"],
    "cutoff": ["Ctrl+B"],
    "batchCut": ["Ctrl+Shift+B"],
    "switchToSelect": ["A"],
    "switchToCut": ["B"],
    "exportVideo": ["Ctrl+E"],
    "returnDraftPage": ["Ctrl+Alt+Q"],
    "locateFirstFrame": ["Home"],
    "locateLastFrame": ["End"],
    "prevCutPoint": ["Up"],
    "nextCutPoint": ["Down"],
    "quicklyAdjustZoomFit": ["Shift+Z"],
    "undo": ["Ctrl+Z"],
    "redo": ["Ctrl+Shift+Z"],
}

KEYMAP_PRESET_ORDER = ("Custom1", "Custom2", "Custom3", "Final Cut Pro X", "Premiere Pro")


def _read_keymap_index(config_dir: Path) -> int | None:
    p = config_dir / "keymapSettings"
    if not p.is_file():
        return None
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read_string(p.read_text(encoding="utf-8-sig", errors="replace"))
    except (configparser.Error, OSError):
        return None
    for section in parser.sections():
        for key, val in parser.items(section):
            if key.lower() == "currentkeymapindex":
                try:
                    return int(val.strip())
                except ValueError:
                    return None
    return None


def split_combo(combo: str) -> list[str]:
    """``"Ctrl+Shift+K"`` to ``["ctrl", "shift", "k"]`` (a lone ``+`` key is preserved)."""
    combo = combo.strip()
    if combo == "+":
        return ["+"]
    parts = [p for p in combo.split("+") if p]
    if combo.endswith("++"):
        parts.append("+")
    return [p.strip().lower() for p in parts]


def load_active_keymap(
    capcut_user_data: str | Path | None = None,
    *,
    config_dir: str | Path | None = None,
    profile_override: str | None = None,
) -> dict[str, Any]:
    """Resolve the shortcut map CapCut is actually using.

    Order: ``LEGENDS_CAPCUT_KEYMAP`` env (preset name), then ``Config/keymapSettings``
    ``currentKeymapIndex`` (0..2 map to Custom1..Custom3, 3 and 4 to the Final Cut Pro X and
    Premiere Pro presets), then ``Custom1``, then built-in factory defaults. Missing actions
    always fall back per action to the factory binding. ``config_dir`` points straight at a
    ``Config`` folder; ``profile_override`` names a preset and wins over the env var.
    """
    if config_dir is not None:
        cfg_dir = Path(config_dir)
    else:
        ud = Path(capcut_user_data) if capcut_user_data else default_capcut_user_data()
        cfg_dir = ud / "Config"
    shortcut_dir = cfg_dir / "Shortcut"
    presets: dict[str, Path] = {}
    if shortcut_dir.is_dir():
        for p in sorted(shortcut_dir.glob("*.json")):
            presets[p.stem] = p

    index = _read_keymap_index(cfg_dir)
    env_name = os.environ.get("LEGENDS_CAPCUT_KEYMAP", "").strip()
    override = str(profile_override or "").strip()
    if override.lower().endswith(".json"):
        override = override[:-5]
    chosen: str | None = None
    resolution = "factory_defaults"
    if override and override in presets:
        chosen, resolution = override, "profile_override"
    elif env_name and env_name in presets:
        chosen, resolution = env_name, "env:LEGENDS_CAPCUT_KEYMAP"
    elif index is not None and 0 <= index < len(KEYMAP_PRESET_ORDER) and KEYMAP_PRESET_ORDER[index] in presets:
        chosen, resolution = KEYMAP_PRESET_ORDER[index], f"keymapSettings:currentKeymapIndex={index}"
    elif "Custom1" in presets:
        chosen, resolution = "Custom1", "fallback:Custom1"

    sequence: dict[str, list[str]] = {}
    display_name = chosen or "factory"
    if chosen:
        data = _read_json(presets[chosen])
        if isinstance(data, dict):
            display_name = str(data.get("name") or chosen)
            for action, keys in (data.get("sequence") or {}).items():
                if isinstance(keys, list):
                    sequence[str(action)] = [str(k) for k in keys if str(k).strip()]
                elif isinstance(keys, str) and keys.strip():
                    sequence[str(action)] = [keys]
        else:
            resolution += " (unreadable, factory defaults used)"

    core: dict[str, str] = {}
    fallback_actions: list[str] = []
    for action in CORE_ACTIONS:
        keys = sequence.get(action) or []
        if not keys:
            keys = FACTORY_KEYMAP[action]
            fallback_actions.append(action)
            sequence.setdefault(action, list(keys))
        core[action] = keys[0]
    return {
        "ok": True,
        "keymap": display_name,
        "keymap_index": index,
        "resolution": resolution,
        "config_dir": _fwd(cfg_dir),
        "source_path": _fwd(presets[chosen]) if chosen else None,
        "available_presets": sorted(presets),
        "core": core,
        "core_combos": {a: split_combo(k) for a, k in core.items()},
        "factory_fallback_actions": fallback_actions,
        "action_count": len(sequence),
        "bindings": dict(sorted(sequence.items())),
    }


def hotkey_for(action: str, keymap: dict[str, Any] | None = None) -> list[str]:
    """Return the lowercase key combo for an action from the active (or given) keymap."""
    km = keymap or load_active_keymap()
    keys = (km.get("bindings") or {}).get(action) or FACTORY_KEYMAP.get(action)
    if not keys:
        raise KeyError(f"Unknown CapCut shortcut action '{action}'")
    return split_combo(keys[0])
