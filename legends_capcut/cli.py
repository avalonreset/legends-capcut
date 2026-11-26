"""``legends-capcut`` command line. Every command prints one JSON document to stdout.

Exit codes: 0 ok, 1 completed with ``ok: false``, 2 refused or invalid input.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any, Sequence

from . import __version__


def _emit(result: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(result, indent=2, ensure_ascii=False, default=str) + "\n")
    sys.stdout.flush()
    if result.get("ok") is False:
        return 2 if result.get("error_type") in ("PermissionError", "InvalidArguments", "UnknownTool", "ValueError", "FileNotFoundError") else 1
    return 0


def _tri(on: bool, off: bool) -> bool | None:
    if on and off:
        raise SystemExit("Conflicting flags.")
    return True if on else False if off else None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="legends-capcut", description="Agent-native CapCut Desktop draft compiler, patcher and inspector.")
    p.add_argument("--version", action="version", version=f"legends-capcut {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("doctor", help="Environment readiness report.")
    d.add_argument("--user-data")
    d.add_argument("--app-dir")

    b = sub.add_parser("beat-sync", help="Beat map (STFT + Ellis DP + downbeats + sections) with diagnostic PNG.")
    b.add_argument("audio")
    b.add_argument("--out-dir")
    b.add_argument("--title")
    b.add_argument("--artist")
    b.add_argument("--no-png", action="store_true")
    b.add_argument("--whisper", action="store_true", help="Optional vocal presence check (faster-whisper).")
    b.add_argument("--tightness", type=float)

    s = sub.add_parser("scan-effects", help="Catalog locally cached effects, transitions and animations.")
    s.add_argument("--user-data")
    s.add_argument("--app-dir")
    s.add_argument("--drafts-root")
    s.add_argument("--no-harvest", action="store_true", help="Skip reading names from existing drafts.")
    s.add_argument("--kind")
    s.add_argument("--name")
    s.add_argument("--limit", type=int, default=100)

    k = sub.add_parser("keymap", help="Active CapCut shortcut map.")
    k.add_argument("--user-data")
    k.add_argument("--all", action="store_true", help="Include every action binding.")

    i = sub.add_parser("inspect", help="Read-only draft decode (works on any draft).")
    i.add_argument("draft")

    c = sub.add_parser("build", help="Compile a timeline spec into a CapCut project.")
    c.add_argument("spec")
    c.add_argument("out")
    c.add_argument("--register", action="store_true", help="Register in CapCut Home (root_meta_info.json).")
    c.add_argument("--beat-map")
    c.add_argument("--root-meta")
    c.add_argument("--drafts-root")
    c.add_argument("--font")
    c.add_argument("--review-burnin", action="store_true")
    c.add_argument("--validate", action="store_true", help="Validate after build (always runs by default).")

    v = sub.add_parser("validate", help="Strict validator.")
    v.add_argument("draft")
    v.add_argument("--reference")
    v.add_argument("--no-timelines", action="store_true")

    ps = sub.add_parser("patch-scene", help="Surgically patch one scene S##.")
    ps.add_argument("draft")
    ps.add_argument("scene")
    ps.add_argument("--replace")
    ps.add_argument("--trim-in", type=float)
    ps.add_argument("--duration", type=float)
    ps.add_argument("--extend", type=float)
    ps.add_argument("--ripple", action="store_true", help="Ripple later segments (enabled by default).")
    ps.add_argument("--no-ripple", action="store_true")
    ps.add_argument("--text")
    ps.add_argument("--scale-punch", nargs="?", const="true", help="Add a scale punch (optional start scale, e.g. 1.08).")
    ps.add_argument("--no-scale-punch", action="store_true")
    ps.add_argument("--hide", action="store_true")
    ps.add_argument("--show", action="store_true")

    rb = sub.add_parser("review-burnin", help="Toggle the scene ID review track.")
    rb.add_argument("draft")
    rb.add_argument("mode", choices=["on", "off", "hide", "show"])

    tf = sub.add_parser("track-flags", help="Mute / hide one track.")
    tf.add_argument("draft")
    tf.add_argument("track", help="Index, main, burnin, track name or id.")
    tf.add_argument("--mute", action="store_true")
    tf.add_argument("--unmute", action="store_true")
    tf.add_argument("--hide", action="store_true")
    tf.add_argument("--show", action="store_true")

    sb = sub.add_parser("storyboard", help="Perpetual storyboard contact sheets.")
    sb.add_argument("source")
    sb.add_argument("out_dir")
    sb.add_argument("--beat-map")
    sb.add_argument("--font")
    sb.add_argument("--thumb-width", type=int)
    sb.add_argument("--frames-per-scene", type=int)
    sb.add_argument("--act-frames-per-scene", type=int)
    sb.add_argument("--no-per-scene", action="store_true")
    sb.add_argument("--no-per-act", action="store_true")

    ar = sub.add_parser("audit-readability", help="Readability and pacing audit.")
    ar.add_argument("source")
    ar.add_argument("--min-ratio", type=float)
    ar.add_argument("--gold-ratio", type=float)
    ar.add_argument("--allow-bottom-subtitles", action="store_true")
    ar.add_argument("--allow-text-over-ui", action="store_true")
    ar.add_argument("--min-avg-shot", type=float)
    ar.add_argument("--max-statement-words", type=int)
    ar.add_argument("--no-probe-reveal", action="store_true")
    ar.add_argument("--max-static-overstay", type=float)
    ar.add_argument("--out", help="Optional JSON file path to write the readability report.")

    g = sub.add_parser("gui", help="Drive the CapCut Desktop window.")
    gs = g.add_subparsers(dest="gui_command", required=True)
    gs.add_parser("status")
    gs.add_parser("windows", aliases=["list-windows"])
    gl = gs.add_parser("launch")
    gl.add_argument("--wait", type=float)
    go = gs.add_parser("open")
    go.add_argument("--row", type=int)
    go.add_argument("--x", type=int)
    go.add_argument("--y", type=int)
    go.add_argument(
        "--allow-maximized-home",
        action="store_true",
        help="Allow matching a solo maximized CapCut Home window.",
    )
    gs.add_parser("home")
    gw = gs.add_parser("watch")
    gw.add_argument("out_png")
    gw.add_argument("--duration", type=float)
    gw.add_argument("--fps", type=float)
    gw.add_argument("--no-crop", action="store_true")
    gsc = gs.add_parser("scrub")
    gsc.add_argument("x_frac", type=float)
    ga = gs.add_parser("action")
    ga.add_argument("name")
    ga.add_argument("--x", type=int)
    ga.add_argument("--y", type=int)
    gsh = gs.add_parser("screenshot")
    gsh.add_argument("out_png")

    sub.add_parser("mcp", help="Run the stdio MCP server.")
    return p


def _punch(raw: str | None, off: bool) -> Any:
    if off:
        return False
    if raw is None:
        return None
    if raw.lower() == "true":
        return True
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"--scale-punch expects a number such as 1.08, got {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"--scale-punch expects a positive finite number, got {raw!r}")
    return value


def to_tool_call(ns: argparse.Namespace) -> tuple[str, dict[str, Any]]:
    cmd = ns.command
    if cmd == "doctor":
        return "capcut_doctor", {"capcut_user_data": ns.user_data, "capcut_app_dir": ns.app_dir}
    if cmd == "beat-sync":
        return "capcut_beat_sync", {"audio_path": ns.audio, "out_dir": ns.out_dir, "title": ns.title, "artist": ns.artist,
                                    "png": False if ns.no_png else None, "run_whisper": ns.whisper or None, "tightness": ns.tightness}
    if cmd == "scan-effects":
        return "capcut_scan_effects", {"capcut_user_data": ns.user_data, "capcut_app_dir": ns.app_dir, "drafts_root": ns.drafts_root,
                                       "harvest_names": False if ns.no_harvest else None, "kind": ns.kind, "name": ns.name, "limit": ns.limit}
    if cmd == "keymap":
        return "capcut_keymap", {"capcut_user_data": ns.user_data, "include_all_bindings": ns.all}
    if cmd == "inspect":
        return "capcut_inspect", {"draft_dir": ns.draft}
    if cmd == "build":
        return "capcut_build", {"timeline_spec": ns.spec, "out_dir": ns.out, "register_root_meta": ns.register,
                                "beat_map_path": ns.beat_map, "root_meta_path": ns.root_meta, "drafts_root": ns.drafts_root,
                                "font_path": ns.font, "include_review_burnin": ns.review_burnin}
    if cmd == "validate":
        return "capcut_validate", {"draft_dir": ns.draft, "reference_schema_path": ns.reference,
                                   "require_timelines": False if ns.no_timelines else None}
    if cmd == "patch-scene":
        return "capcut_patch_scene", {"draft_dir": ns.draft, "scene_id": ns.scene, "replace_path": ns.replace,
                                      "trim_in_s": ns.trim_in, "duration_s": ns.duration, "extend_s": ns.extend,
                                      "ripple": False if ns.no_ripple else None, "text": ns.text,
                                      "add_scale_punch": _punch(ns.scale_punch, ns.no_scale_punch), "hidden": _tri(ns.hide, ns.show)}
    if cmd == "review-burnin":
        return "capcut_review_burnin", {"draft_dir": ns.draft, "mode": ns.mode}
    if cmd == "track-flags":
        track: Any = int(ns.track) if ns.track.lstrip("-").isdigit() else ns.track
        return "capcut_track_flags", {"draft_dir": ns.draft, "track": track, "muted": _tri(ns.mute, ns.unmute), "hidden": _tri(ns.hide, ns.show)}
    if cmd == "storyboard":
        return "capcut_storyboard", {"source": ns.source, "out_dir": ns.out_dir, "beat_map_path": ns.beat_map, "font_path": ns.font,
                                     "thumb_width": ns.thumb_width, "frames_per_scene": ns.frames_per_scene,
                                     "act_frames_per_scene": ns.act_frames_per_scene,
                                     "include_per_scene": False if ns.no_per_scene else None,
                                     "include_per_act": False if ns.no_per_act else None}
    if cmd == "audit-readability":
        return "capcut_audit_readability", {"source": ns.source, "min_ratio": ns.min_ratio, "gold_ratio": ns.gold_ratio,
                                            "forbid_bottom_subtitles": False if ns.allow_bottom_subtitles else None,
                                            "forbid_text_over_ui": False if ns.allow_text_over_ui else None,
                                            "min_avg_shot_s": ns.min_avg_shot, "max_statement_words": ns.max_statement_words,
                                            "probe_reveal": False if ns.no_probe_reveal else None,
                                            "max_static_overstay_s": ns.max_static_overstay}
    if cmd == "gui":
        gc = ns.gui_command
        table = {
            "status": ("capcut_gui_status", {}),
            "windows": ("capcut_gui_windows", {}),
            "list-windows": ("capcut_gui_windows", {}),
            "launch": ("capcut_gui_launch", {"wait_s": getattr(ns, "wait", None)}),
            "open": (
                "capcut_gui_open",
                {
                    "row_index": getattr(ns, "row", None),
                    "click_x": getattr(ns, "x", None),
                    "click_y": getattr(ns, "y", None),
                    "allow_maximized_home": True if getattr(ns, "allow_maximized_home", False) else None,
                },
            ),
            "home": ("capcut_gui_home", {}),
            "watch": ("capcut_gui_watch", {"out_png": getattr(ns, "out_png", None), "duration_s": getattr(ns, "duration", None),
                                           "fps": getattr(ns, "fps", None), "crop_player": False if getattr(ns, "no_crop", False) else None}),
            "scrub": ("capcut_gui_scrub", {"x_frac": getattr(ns, "x_frac", None)}),
            "action": ("capcut_gui_action", {"action_name": getattr(ns, "name", None), "x": getattr(ns, "x", None), "y": getattr(ns, "y", None)}),
            "screenshot": ("capcut_gui_screenshot", {"out_png": getattr(ns, "out_png", None)}),
        }
        return table[gc]
    raise SystemExit(f"Unknown command {cmd}")


def main(argv: Sequence[str] | None = None) -> int:
    ns = build_parser().parse_args(argv)
    if ns.command == "mcp":
        from .mcp_server import serve

        return serve()
    from .mcp_server import call_tool

    try:
        name, args = to_tool_call(ns)
    except ValueError as exc:
        return _emit({"ok": False, "error_type": "InvalidArguments", "error": str(exc)})
    args = {k: v for k, v in args.items() if v is not None}
    result = call_tool(name, args)
    out_file = getattr(ns, "out", None) if ns.command == "audit-readability" else None
    if out_file:
        from pathlib import Path
        out_p = Path(out_file)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return _emit(result)


if __name__ == "__main__":
    raise SystemExit(main())
