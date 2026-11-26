"""Thin JSON-RPC 2.0 stdio MCP server exposing the legends-capcut JSON tools.

Newline-delimited JSON on stdin/stdout. Handles ``initialize``,
``notifications/initialized``, ``ping``, ``tools/list`` and ``tools/call``. The same tool
registry backs the CLI so both surfaces return identical JSON.
"""

from __future__ import annotations

import contextlib
import importlib
import io
import json
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __version__

SERVER_NAME = "legends-capcut"
DEFAULT_PROTOCOL = "2024-11-05"


def _s(desc: str, kind: str = "string", **extra: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"type": kind, "description": desc}
    d.update(extra)
    return d


def _schema(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": required or [], "additionalProperties": False}


def _call(module: str, func: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
    try:
        mod = importlib.import_module(f"legends_capcut.{module}")
    except ImportError as exc:
        return {
            "ok": False,
            "error_type": "MissingModule",
            "error": f"legends_capcut.{module} is not available in this install ({exc}).",
        }
    fn = getattr(mod, func, None)
    if fn is None:
        return {"ok": False, "error_type": "MissingFunction", "error": f"legends_capcut.{module}.{func} not found."}
    result = fn(*args, **kwargs)
    if isinstance(result, dict):
        return result
    return {"ok": True, "result": result}


def _pick(args: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {k: args[k] for k in keys if k in args and args[k] is not None}


# ---------------------------------------------------------------------------
# Handlers
# ---------------------------------------------------------------------------

def _doctor(a: dict[str, Any]) -> dict[str, Any]:
    return _call("doctor", "run_doctor", **_pick(a, "capcut_user_data", "capcut_app_dir"))


def _inspect(a: dict[str, Any]) -> dict[str, Any]:
    return _call("draft", "inspect_draft", a["draft_dir"])


def _build(a: dict[str, Any]) -> dict[str, Any]:
    return _call(
        "draft", "compile_draft", a["timeline_spec"], a["out_dir"],
        **_pick(a, "register_root_meta", "beat_map_path", "root_meta_path", "drafts_root", "font_path", "include_review_burnin"),
    )


def _validate(a: dict[str, Any]) -> dict[str, Any]:
    return _call("draft", "validate_draft", a["draft_dir"], **_pick(a, "reference_schema_path", "require_timelines"))


def _patch(a: dict[str, Any]) -> dict[str, Any]:
    return _call(
        "patcher", "patch_scene", a["draft_dir"], a["scene_id"],
        **_pick(a, "replace_path", "trim_in_s", "duration_s", "extend_s", "ripple", "text", "add_scale_punch", "hidden"),
    )


def _burnin(a: dict[str, Any]) -> dict[str, Any]:
    return _call("patcher", "set_review_burnin", a["draft_dir"], mode=a.get("mode", "on"))


def _flags(a: dict[str, Any]) -> dict[str, Any]:
    return _call("patcher", "set_track_flags", a["draft_dir"], a["track"], **_pick(a, "muted", "hidden"))


def _scan(a: dict[str, Any]) -> dict[str, Any]:
    mod = importlib.import_module("legends_capcut.effects")
    catalog = mod.scan_local_effects(
        **_pick(a, "capcut_user_data", "capcut_app_dir", "drafts_root", "harvest_names")
    )
    summary = mod.summarize_catalog(catalog)
    items = catalog
    if a.get("kind"):
        items = [e for e in items if e.get("kind") == a["kind"]]
    if a.get("name"):
        q = str(a["name"]).lower()
        items = [e for e in items if q in str(e.get("name", "")).lower() or q == str(e.get("effect_id", "")).lower()]
    limit = int(a.get("limit", 100) or 0)
    shown = items[:limit] if limit > 0 else items
    return {"ok": True, "summary": summary, "matched": len(items), "returned": len(shown), "effects": shown}


def _keymap(a: dict[str, Any]) -> dict[str, Any]:
    out = _call("effects", "load_active_keymap", **_pick(a, "capcut_user_data"))
    if not a.get("include_all_bindings", False):
        out = {k: v for k, v in out.items() if k != "bindings"}
    return out


def _beats(a: dict[str, Any]) -> dict[str, Any]:
    return _call(
        "beats", "beat_sync", a["audio_path"],
        **_pick(a, "out_dir", "title", "artist", "png", "run_whisper", "tightness"),
    )


def _source(raw: Any) -> Any:
    """Resolve a bare CapCut project name to its folder; pass paths and dicts through."""
    if isinstance(raw, str):
        from .draft import _is_bare_name, default_drafts_root

        # Judge the raw string: Path("./MyCut").parts drops the "./", but the caller
        # explicitly asked for the working directory.
        if _is_bare_name(raw) and not Path(raw).exists():
            candidate = default_drafts_root() / raw
            if candidate.is_dir():
                return str(candidate)
    return raw


def _storyboard(a: dict[str, Any]) -> dict[str, Any]:
    return _call(
        "storyboard", "generate_perpetual_storyboard", _source(a["source"]), a["out_dir"],
        **_pick(a, "beat_map_path", "font_path", "thumb_width", "frames_per_scene", "act_frames_per_scene",
                "include_per_scene", "include_per_act"),
    )


def _readability(a: dict[str, Any]) -> dict[str, Any]:
    return _call(
        "readability", "audit_readability", _source(a["source"]),
        **_pick(a, "min_ratio", "gold_ratio", "forbid_bottom_subtitles", "forbid_text_over_ui", "min_avg_shot_s",
                "max_statement_words", "probe_reveal", "max_static_overstay_s"),
    )


def _gui(func: str, *keys: str, positional: tuple[str, ...] = ()) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def handler(a: dict[str, Any]) -> dict[str, Any]:
        return _call("gui", func, *[a[k] for k in positional], **_pick(a, *keys))

    return handler


_DRAFT = _s("CapCut draft folder (or a draft_content.json path).")

TOOLS: dict[str, dict[str, Any]] = {
    "capcut_doctor": {
        "description": "Environment readiness: CapCut install, drafts root, keymap, effects cache, ffmpeg, optional DSP deps.",
        "inputSchema": _schema({"capcut_user_data": _s("Override CapCut User Data folder."), "capcut_app_dir": _s("Override CapCut Apps/<version> folder.")}),
        "handler": _doctor,
    },
    "capcut_inspect": {
        "description": "Read-only decode of any draft: scenes S01.., tracks with muted/hidden flags, texts, transitions, animations, keyframes, beat markers, broken refs.",
        "inputSchema": _schema({"draft_dir": _DRAFT}, ["draft_dir"]),
        "handler": _inspect,
    },
    "capcut_build": {
        "description": "Compile a timeline spec (JSON path or object) into a complete CapCut 9.2.8 project with Timelines/ parity.",
        "inputSchema": _schema(
            {
                "timeline_spec": {"description": "Timeline spec JSON path or inline object.", "type": ["string", "object"]},
                "out_dir": _s("Output draft folder (bare name resolves under drafts_root when given)."),
                "register_root_meta": _s("Upsert the draft into CapCut's root_meta_info.json (opt-in).", "boolean"),
                "beat_map_path": _s("Beat map JSON for yellow user_beats markers."),
                "root_meta_path": _s("Explicit root_meta_info.json path."),
                "drafts_root": _s("CapCut drafts folder."),
                "font_path": _s("Bold font for text (Legends-Bold.ttf recommended)."),
                "include_review_burnin": _s("Add the SCENE IDs (HIDE BEFORE EXPORT) review track.", "boolean"),
            },
            ["timeline_spec", "out_dir"],
        ),
        "handler": _build,
    },
    "capcut_validate": {
        "description": "Strict validator: schema, 55 material buckets, refs, overlaps, UTF-16 ranges, keyframes, Timelines parity.",
        "inputSchema": _schema(
            {"draft_dir": _DRAFT, "reference_schema_path": _s("Reference draft_content.json for key parity."),
             "require_timelines": _s("Require Timelines/project.json (default true).", "boolean")},
            ["draft_dir"],
        ),
        "handler": _validate,
    },
    "capcut_patch_scene": {
        "description": "Surgically patch one scene S## of a generated draft (replace media, trim, duration/extend with ripple, statement text, scale punch, hide).",
        "inputSchema": _schema(
            {
                "draft_dir": _DRAFT,
                "scene_id": _s("Scene id such as S03."),
                "replace_path": _s("New media file for the scene."),
                "trim_in_s": _s("New source in-point in seconds.", "number"),
                "duration_s": _s("Absolute scene duration in seconds.", "number"),
                "extend_s": _s("Seconds to add (negative to shorten).", "number"),
                "ripple": _s("Shift later segments on all tracks (default true).", "boolean"),
                "text": _s("Center statement text for the scene."),
                "add_scale_punch": {"description": "true, a start scale number, an object {from,to,duration_ms}, or false to remove.",
                                    "type": ["boolean", "number", "object"]},
                "hidden": _s("Hide (true) or show (false) the scene segment.", "boolean"),
            },
            ["draft_dir", "scene_id"],
        ),
        "handler": _patch,
    },
    "capcut_review_burnin": {
        "description": "Toggle the scene ID review track: on, off (delete), hide (attribute |= 2), show.",
        "inputSchema": _schema({"draft_dir": _DRAFT, "mode": _s("on | off | hide | show", enum=["on", "off", "hide", "show"])}, ["draft_dir", "mode"]),
        "handler": _burnin,
    },
    "capcut_track_flags": {
        "description": "Mute and/or hide one track (attribute bitmask 1 muted, 2 hidden), mirrored to segment.track_attribute.",
        "inputSchema": _schema(
            {"draft_dir": _DRAFT, "track": {"description": "Track index, 'main', 'burnin', track name or id.", "type": ["integer", "string"]},
             "muted": _s("Mute state.", "boolean"), "hidden": _s("Hidden state.", "boolean")},
            ["draft_dir", "track"],
        ),
        "handler": _flags,
    },
    "capcut_scan_effects": {
        "description": "Catalog locally cached CapCut effects, transitions, animations, adjustments and blend modes by name, id and path.",
        "inputSchema": _schema(
            {"capcut_user_data": _s("Override User Data folder."), "capcut_app_dir": _s("Override app folder."),
             "drafts_root": _s("Drafts folder used to harvest display names (read-only)."),
             "harvest_names": _s("Harvest names from existing drafts (default true).", "boolean"),
             "kind": _s("Filter by kind (transition, animation, effect, filter, adjustment, mix_mode...)."),
             "name": _s("Case-insensitive name or exact id filter."), "limit": _s("Max entries returned (0 = all).", "integer")}
        ),
        "handler": _scan,
    },
    "capcut_keymap": {
        "description": "Resolve the active CapCut keyboard shortcut map with factory-default fallback.",
        "inputSchema": _schema({"capcut_user_data": _s("Override User Data folder."),
                                "include_all_bindings": _s("Include every action binding.", "boolean")}),
        "handler": _keymap,
    },
    "capcut_beat_sync": {
        "description": "STFT + Ellis DP beat tracking, 4/4 downbeats, Foote macro sections; writes beat_map.json and a diagnostic PNG.",
        "inputSchema": _schema(
            {"audio_path": _s("Audio file (WAV natively, other formats via ffmpeg)."), "out_dir": _s("Output folder."),
             "title": _s("Track title."), "artist": _s("Artist."), "png": _s("Render the diagnostic PNG (default true).", "boolean"),
             "run_whisper": _s("Optional vocal check with faster-whisper.", "boolean"), "tightness": _s("DP tightness (default 400).", "number")},
            ["audio_path"],
        ),
        "handler": _beats,
    },
    "capcut_storyboard": {
        "description": "Perpetual storyboard contact sheets per scene and act for a CapCut draft or timeline spec.",
        "inputSchema": _schema(
            {"source": _s("CapCut draft folder, draft_content.json, or timeline_spec.json."), "out_dir": _s("Output folder."), "beat_map_path": _s("Beat map JSON."),
             "font_path": _s("Font for labels."), "thumb_width": _s("Thumbnail width px.", "integer"),
             "frames_per_scene": _s("Frames per scene sheet.", "integer"), "act_frames_per_scene": _s("Frames per scene on act sheets.", "integer"),
             "include_per_scene": _s("Write per-scene sheets.", "boolean"), "include_per_act": _s("Write per-act sheets.", "boolean")},
            ["source", "out_dir"],
        ),
        "handler": _storyboard,
    },
    "capcut_audit_readability": {
        "description": "Readability audit: on-screen dwell vs reading time, subtitle placement, text over UI, shot pacing, statement length.",
        "inputSchema": _schema(
            {"source": _s("CapCut draft folder, draft_content.json, or timeline_spec.json."), "min_ratio": _s("Minimum dwell/read ratio.", "number"),
             "gold_ratio": _s("Gold dwell/read ratio.", "number"), "forbid_bottom_subtitles": _s("Flag bottom subtitles.", "boolean"),
             "forbid_text_over_ui": _s("Flag text over UI regions.", "boolean"), "min_avg_shot_s": _s("Minimum average shot length.", "number"),
             "max_statement_words": _s("Max words per statement.", "integer"), "probe_reveal": _s("Probe reveal timing.", "boolean"),
             "max_static_overstay_s": _s("Max static overstay seconds.", "number")},
            ["source"],
        ),
        "handler": _readability,
    },
    "capcut_gui_status": {"description": "CapCut process and window status.", "inputSchema": _schema({}), "handler": _gui("gui_status")},
    "capcut_gui_windows": {"description": "List CapCut windows.", "inputSchema": _schema({}), "handler": _gui("gui_list_windows")},
    "capcut_gui_launch": {
        "description": "Launch CapCut and wait for the Home window.",
        "inputSchema": _schema({"wait_s": _s("Seconds to wait.", "number")}),
        "handler": _gui("gui_launch", "wait_s"),
    },
    "capcut_gui_open": {
        "description": "Open a project card from CapCut Home.",
        "inputSchema": _schema(
            {
                "row_index": _s("Project row (1-based).", "integer"),
                "click_x": _s("Card x.", "integer"),
                "click_y": _s("Card y.", "integer"),
                "allow_maximized_home": _s("Allow matching a solo maximized CapCut Home window.", "boolean"),
            }
        ),
        "handler": _gui("gui_open_project", "row_index", "click_x", "click_y", "allow_maximized_home"),
    },
    "capcut_gui_home": {"description": "Return from the editor to CapCut Home (saves the project).", "inputSchema": _schema({}), "handler": _gui("gui_return_home")},
    "capcut_gui_action": {
        "description": "Trigger a keymap action (togglePlay, cutoff, exportVideo...) in the CapCut editor.",
        "inputSchema": _schema({"action_name": _s("Keymap action name."), "x": _s("Optional click x first.", "integer"), "y": _s("Optional click y first.", "integer")}, ["action_name"]),
        "handler": _gui("gui_action", "x", "y", positional=("action_name",)),
    },
    "capcut_gui_scrub": {
        "description": "Move the playhead to a fraction (0..1) of the timeline.",
        "inputSchema": _schema({"x_frac": _s("Fraction 0..1.", "number")}, ["x_frac"]),
        "handler": _gui("gui_scrub", positional=("x_frac",)),
    },
    "capcut_gui_watch": {
        "description": "Watch playback and write a frame strip PNG.",
        "inputSchema": _schema({"out_png": _s("Output PNG."), "duration_s": _s("Seconds.", "number"), "fps": _s("Capture fps.", "number"),
                                "crop_player": _s("Crop to the player.", "boolean")}, ["out_png"]),
        "handler": _gui("gui_watch_playback", "duration_s", "fps", "crop_player", positional=("out_png",)),
    },
    "capcut_gui_screenshot": {
        "description": "Screenshot the CapCut window.",
        "inputSchema": _schema({"out_png": _s("Output PNG.")}, ["out_png"]),
        "handler": _gui("gui_screenshot", positional=("out_png",)),
    },
}


def call_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run a registry tool and always return a JSON-safe dict (errors included)."""
    tool = TOOLS.get(name)
    if tool is None:
        return {"ok": False, "error_type": "UnknownTool", "error": f"Unknown tool '{name}'"}
    args = dict(arguments or {})
    props = tool["inputSchema"]["properties"]
    unknown = sorted(set(args) - set(props))
    if unknown:
        return {"ok": False, "error_type": "InvalidArguments", "error": f"Unknown arguments for {name}: {unknown}"}
    missing = [k for k in tool["inputSchema"].get("required", []) if k not in args]
    if missing:
        return {"ok": False, "error_type": "InvalidArguments", "error": f"Missing required arguments for {name}: {missing}"}
    try:
        return tool["handler"](args)
    except (
        PermissionError, ValueError, FileNotFoundError, KeyError, RuntimeError, ImportError, OSError,
        subprocess.SubprocessError,
    ) as exc:
        return {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}


def _to_jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str, ensure_ascii=False))


def handle_message(msg: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; returns the response or None for notifications."""
    if (
        not isinstance(msg, dict)
        or msg.get("jsonrpc") != "2.0"
        or not isinstance(msg.get("method"), str)
    ):
        mid = msg.get("id") if isinstance(msg, dict) else None
        if not isinstance(mid, (str, int)) or isinstance(mid, bool):
            mid = None
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32600, "message": "Invalid Request"}}
    method = msg["method"]
    mid = msg.get("id")
    if "id" not in msg:
        # JSON-RPC notifications never get a response (and never run tools).
        return None
    raw_params = msg.get("params")
    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Invalid params: expected an object"}}

    def ok(result: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        proto = params.get("protocolVersion") or DEFAULT_PROTOCOL
        return ok({
            "protocolVersion": proto,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
        })
    if method.startswith("notifications/"):
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{"name": n, "description": t["description"], "inputSchema": t["inputSchema"]} for n, t in TOOLS.items()]})
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "Invalid params: arguments must be an object"}}
        if not isinstance(name, str) or name not in TOOLS:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": f"Unknown tool: {name}"}}
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink):
            try:
                result = call_tool(name, arguments or {})
            except Exception as exc:  # defensive: never kill the server
                # Tracebacks go to stderr only; clients get a clean error.
                sys.stderr.write(traceback.format_exc(limit=8))
                result = {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}
        if sink.getvalue():
            sys.stderr.write(sink.getvalue())
        result = _to_jsonable(result)
        is_error = isinstance(result, dict) and result.get("ok") is False and "error" in result
        return ok({
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}],
            "structuredContent": result,
            "isError": bool(is_error),
        })
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve(stdin: Any = None, stdout: Any = None) -> int:
    """Blocking stdio loop (newline-delimited JSON-RPC 2.0)."""
    inp = stdin or io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8")
    out = stdout or io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n", write_through=True)
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            resp: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            if isinstance(msg, list) and not msg:
                resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
            elif isinstance(msg, list):
                resp = [r for r in (handle_message(m) for m in msg) if r is not None] or None
            else:
                resp = handle_message(msg)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()
    return 0


def main() -> int:
    return serve()


if __name__ == "__main__":
    raise SystemExit(main())
