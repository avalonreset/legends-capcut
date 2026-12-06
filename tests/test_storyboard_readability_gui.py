"""Hermetic tests for legends_capcut.readability, storyboard, and gui."""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from legends_capcut import gui, readability, storyboard

_requires_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def _make_ffmpeg_video(out_path: Path, filter_expr: str, duration_s: float) -> Path:
    """Create a small deterministic synthetic MP4 via ffmpeg (shell=False)."""
    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        filter_expr,
        "-t",
        f"{duration_s:.3f}",
        "-r",
        "24",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        "ultrafast",
        str(out_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, shell=False)
    assert proc.returncode == 0, f"ffmpeg synthetic clip failed: {proc.stderr}"
    return out_path


def _make_late_reveal_video(out_path: Path, total_s: float = 3.0, reveal_at_s: float = 2.5) -> Path:
    """Black screen for [0, reveal_at_s), bright white text-like block for [reveal_at_s, total_s]."""
    flt = (
        f"color=c=black:s=320x180:r=24:d={total_s:.2f},"
        f"drawbox=x=40:y=55:w=240:h=70:color=white@1.0:t=fill:enable='gte(t,{reveal_at_s:.2f})'"
    )
    return _make_ffmpeg_video(out_path, flt, total_s)


def _make_static_frozen_video(out_path: Path, total_s: float = 6.0) -> Path:
    """Completely frozen solid frame for total_s seconds."""
    flt = f"color=c=0x182030:s=320x180:r=24:d={total_s:.2f}"
    return _make_ffmpeg_video(out_path, flt, total_s)


def _make_active_motion_video(out_path: Path, total_s: float = 4.0) -> Path:
    """Continuously moving white bar across a dark background (active motion)."""
    flt = (
        f"color=c=0x10141c:s=320x180:r=24:d={total_s:.2f},"
        "drawbox=x='mod(t*140,260)':y=40:w=56:h=100:color=0x00ffff@1.0:t=fill"
    )
    return _make_ffmpeg_video(out_path, flt, total_s)


def _make_png_b64(width: int, height: int, fill_rgb: tuple[int, int, int], box_x: int = 0) -> str:
    img = Image.new("RGB", (width, height), (14, 16, 22))
    draw = ImageDraw.Draw(img)
    # Draw distinct visual content inside the CapCut Player Preview region
    px0 = int(width * 0.30) + box_x
    py0 = int(height * 0.14)
    draw.rectangle([px0, py0, px0 + 180, py0 + 140], fill=fill_rgb)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


# ---------------------------------------------------------------------------
# 1. Readability: Late Reveal, Dead Overstay, Cognitive Absorption, CapCut Draft
# ---------------------------------------------------------------------------


@_requires_ffmpeg
def test_readability_catches_late_reveal(tmp_path: Path) -> None:
    """Black for 2.5s then bright block in final 0.5s must trigger UNREADABLE_LATE_REVEAL."""
    late_vid = _make_late_reveal_video(tmp_path / "type_late_pricing.mp4", total_s=3.0, reveal_at_s=2.5)
    spec = {
        "name": "LateRevealTest",
        "video_track": [
            {
                "label": "S01_late_pricing",
                "path": str(late_vid),
                "duration_s": 3.0,
                "density": "center_statement",
                "onscreen_text": "Zero API fees forever",
            }
        ],
        "text_track": [],
    }
    report = readability.audit_readability(spec, probe_reveal=True, min_avg_shot_s=2.0)
    assert report["ok"] is False
    codes = {v["code"] for v in report["violations"]}
    assert "UNREADABLE_LATE_REVEAL" in codes

    shot = report["shots"][0]
    assert shot["reveal_complete_s"] >= 2.1
    assert shot["effective_read_s"] <= 0.95
    assert shot["post_reveal_ratio"] < 1.0
    assert shot["status"] == "FAIL"


@_requires_ffmpeg
def test_readability_catches_dead_overstay(tmp_path: Path) -> None:
    """A 6.0s completely static solid pure_motion clip must trigger DEAD_OVERSTAY."""
    frozen_vid = _make_static_frozen_video(tmp_path / "motion_frozen.mp4", total_s=6.0)
    spec = {
        "name": "FrozenOverstayTest",
        "video_track": [
            {
                "label": "S01_frozen_motion",
                "path": str(frozen_vid),
                "duration_s": 6.0,
                "density": "pure_motion",
            }
        ],
        "text_track": [],
    }
    report = readability.audit_readability(spec, probe_reveal=True, max_static_overstay_s=3.5)
    assert report["ok"] is False
    all_codes = {x["code"] for x in report["violations"] + report["warnings"]}
    assert "DEAD_OVERSTAY" in all_codes
    shot = report["shots"][0]
    assert shot["trailing_static_s"] >= 5.5
    assert "DEAD_OVERSTAY" in shot["codes"]


@_requires_ffmpeg
def test_readability_enforces_cognitive_laws_and_ignores_scene_id_track(tmp_path: Path) -> None:
    """Verify cognitive laws fire on bad cues while Track 3 SCENE IDs in a CapCut draft are ignored."""
    active_vid = _make_active_motion_video(tmp_path / "active_demo.mp4", total_s=5.0)

    # A. Timeline spec with forbidden bottom subtitle, wordy text, and text over live UI
    bad_spec = {
        "name": "CognitiveLawsBad",
        "video_track": [
            {
                "label": "prod_live_ui_tour",
                "path": str(active_vid),
                "start_s": 0.0,
                "duration_s": 2.0,  # Too short for live_ui_demo (req >= 4.3s)
                "density": "live_ui_demo",
            }
        ],
        "text_track": [
            {
                "id": "sub_1",
                "text": "This bottom subtitle has way too many words stacked over a busy live product interface",
                "start_s": 0.0,
                "duration_s": 1.0,
                "style": "lower_third",
                "y": -0.78,
            }
        ],
    }
    bad_report = readability.audit_readability(bad_spec, probe_reveal=False)
    assert bad_report["ok"] is False
    bad_codes = {v["code"] for v in bad_report["violations"]}
    warn_codes = {w["code"] for w in bad_report["warnings"]}
    assert "BOTTOM_SUBTITLE_FORBIDDEN" in bad_codes
    assert "STATEMENT_TOO_WORDY" in bad_codes
    assert "UNREADABLE_TEXT_FLASH" in bad_codes
    assert "TEXT_OVER_BUSY_UI" in bad_codes
    assert "UNREADABLE_FLASH" in bad_codes
    assert "PACING_TOO_FRANTIC" in warn_codes

    # B. Compiled CapCut draft folder with ##_draftpath_placeholder_<UUID>_## + Track 3 SCENE IDs
    draft_dir = tmp_path / "Draft_Good"
    res_dir = draft_dir / "Resources" / "video"
    res_dir.mkdir(parents=True)
    copied_vid = res_dir / "prod_live_ui_tour.mp4"
    copied_vid.write_bytes(active_vid.read_bytes())

    draft_content = {
        "name": "Draft_Good",
        "version": 360000,
        "new_version": "183.0.0",
        "duration": 5_000_000,
        "tracks": [
            {
                "id": "track-v0",
                "type": "video",
                "flag": 0,
                "attribute": 0,
                "name": "",
                "segments": [
                    {
                        "id": "seg-v1",
                        "material_id": "mat-v1",
                        "visible": True,
                        "source_timerange": {"start": 0, "duration": 5_000_000},
                        "target_timerange": {"start": 0, "duration": 5_000_000},
                    }
                ],
            },
            {
                "id": "track-scene-ids",
                "type": "text",
                "flag": 1,
                "attribute": 0,
                "name": "SCENE IDs (HIDE BEFORE EXPORT)",
                "segments": [
                    {
                        "id": "seg-sid-1",
                        "material_id": "mat-sid-1",
                        "visible": True,
                        "target_timerange": {"start": 0, "duration": 5_000_000},
                        "clip": {"transform": {"x": 0.85, "y": -0.80}},
                    }
                ],
            },
        ],
        "materials": {
            "videos": [
                {
                    "id": "mat-v1",
                    "material_name": "prod_live_ui_tour.mp4",
                    "path": "##_draftpath_placeholder_12345678-ABCD_##/Resources/video/prod_live_ui_tour.mp4",
                    "duration": 5_000_000,
                }
            ],
            "images": [],
            "texts": [
                {
                    "id": "mat-sid-1",
                    "content": json.dumps({"text": "S01", "styles": [{"range": [0, 3]}]}),
                }
            ],
        },
    }
    (draft_dir / "draft_content.json").write_text(json.dumps(draft_content), encoding="utf-8")

    draft_report = readability.audit_readability(draft_dir, probe_reveal=True)
    assert draft_report["source_type"] == "capcut_draft"
    assert draft_report["ignored_review_cue_count"] == 1
    assert draft_report["text_cue_count"] == 0
    assert draft_report["ok"] is True
    assert Path(draft_report["shots"][0]["path"]).is_file()


# ---------------------------------------------------------------------------
# 2. Perpetual Storyboard: scenes/S01.png (3x2), acts/act_01_*.png, cue sheet, dossier
# ---------------------------------------------------------------------------


@_requires_ffmpeg
def test_generate_perpetual_storyboard_outputs_all_artifacts(tmp_path: Path) -> None:
    """Verify scenes/S01.png (6-frame 3x2), acts/act_01_*.png, cue sheet, and critic dossier."""
    vid1 = _make_active_motion_video(tmp_path / "motion_intro.mp4", total_s=4.0)
    vid2 = _make_late_reveal_video(tmp_path / "type_hero_claim.mp4", total_s=3.0, reveal_at_s=2.5)

    beat_map_path = tmp_path / "beat_map.json"
    beat_map_path.write_text(
        json.dumps(
            {
                "bpm": 110.0,
                "sections": [
                    {"label": "intro_hook", "start_us": 0, "end_us": 4_000_000},
                    {"label": "drop_claim", "start_us": 4_000_000, "end_us": 7_000_000},
                ],
            }
        ),
        encoding="utf-8",
    )

    spec = {
        "name": "LegendsStoryboardTest",
        "video_track": [
            {
                "label": "motion_intro",
                "path": str(vid1),
                "start_s": 0.0,
                "duration_s": 4.0,
                "density": "pure_motion",
            },
            {
                "label": "type_hero_claim",
                "path": str(vid2),
                "start_s": 4.0,
                "duration_s": 3.0,
                "density": "center_statement",
                "onscreen_text": "Local first video engine",
            },
        ],
        "text_track": [
            {
                "id": "center_1",
                "text": "LOCAL FIRST\nVIDEO ENGINE",
                "start_s": 4.0,
                "duration_s": 3.0,
                "style": "center_statement",
                "y": 0.0,
            }
        ],
    }

    out_dir = tmp_path / "storyboard_out"
    manifest = storyboard.generate_perpetual_storyboard(
        spec,
        out_dir,
        beat_map_path=beat_map_path,
        thumb_width=240,
        frames_per_scene=6,
        act_frames_per_scene=4,
    )

    assert manifest["ok"] is True
    assert manifest["scene_count"] == 2
    assert manifest["per_scene_count"] == 2
    assert manifest["act_sheet_count"] == 2

    # Per-scene 3x2 grids exist and have 3-column x 2-row dimensions
    s01_png = out_dir / "scenes" / "S01.png"
    s02_png = out_dir / "scenes" / "S02.png"
    assert s01_png.is_file()
    assert s02_png.is_file()
    with Image.open(s01_png) as im:
        w, h = im.size
        # 3 columns * 240 + 4 * 10 pad = 760
        assert w == 760
        assert h > 300

    # Per-act filmstrips exist under acts/
    act1_png = out_dir / "acts" / "act_01_intro_hook.png"
    act2_png = out_dir / "acts" / "act_02_drop_claim.png"
    assert act1_png.is_file()
    assert act2_png.is_file()

    # Director cue sheet & JSON dossiers exist and contain reveal + status telemetry
    cue_md = out_dir / "director_cue_sheet.md"
    dossier_json = out_dir / "critic_dossier.json"
    manifest_json = out_dir / "storyboard_manifest.json"
    assert cue_md.is_file()
    assert dossier_json.is_file()
    assert manifest_json.is_file()

    cue_text = cue_md.read_text(encoding="utf-8")
    assert "`S01`" in cue_text
    assert "`S02`" in cue_text
    assert "Post-Reveal" in cue_text
    assert "Static Hold" in cue_text

    dossier = json.loads(dossier_json.read_text(encoding="utf-8"))
    assert dossier["schema_version"] == 1
    assert dossier["summary"]["scene_count"] == 2
    assert dossier["summary"]["flagged_scene_count"] >= 1
    assert any(fs["scene_id"] == "S02" for fs in dossier["flagged_scenes"])
    assert len(dossier["scenes"][0]["frame_mads"]) == 5


# ---------------------------------------------------------------------------
# 3. GUI: Keymap Resolution (Premiere Custom1.json vs Factory) & Watch Playback
# ---------------------------------------------------------------------------


def test_gui_keymap_resolution_premiere_vs_factory(tmp_path: Path) -> None:
    """Verify Custom1.json Premiere shortcuts override CapCut Factory defaults cleanly."""
    # A. Empty config_dir -> CapCut Factory Default
    empty_cfg = tmp_path / "factory_cfg"
    empty_cfg.mkdir()
    factory_split = gui.resolve_action_shortcut("split", config_dir=empty_cfg)
    factory_export = gui.resolve_action_shortcut("export", config_dir=empty_cfg)
    factory_home = gui.resolve_action_shortcut("return_home", config_dir=empty_cfg)
    assert factory_split["profile"] == "CapCut Factory Default"
    assert factory_split["shortcut"] == "Ctrl+B"
    assert factory_split["tool"] == "hotkey"
    assert factory_split["key_payload"] == {"keys": ["CTRL", "B"]}
    assert factory_export["shortcut"] == "Ctrl+E"
    assert factory_home["shortcut"] == "Ctrl+Alt+Q"
    assert factory_home["key_payload"] == {"keys": ["CTRL", "ALT", "Q"]}

    # B. NERV Premiere Custom1.json + keymapSettings
    nerv_cfg = tmp_path / "nerv_cfg"
    sc_dir = nerv_cfg / "Shortcut"
    sc_dir.mkdir(parents=True)
    (nerv_cfg / "keymapSettings").write_text(
        "[General]\nconfigVersion=0\ncurrentKeymapIndex=0\n",
        encoding="utf-8",
    )
    (sc_dir / "Custom1.json").write_text(
        json.dumps(
            {
                "name": "Custom1",
                "sequence": {
                    "cutoff": ["Ctrl+K"],
                    "exportVideo": ["Ctrl+M"],
                    "switchToSelect": ["V"],
                    "switchToCut": ["C"],
                    "returnDraftPage": ["Ctrl+Alt+Q"],
                    "togglePlay": ["Space"],
                },
            }
        ),
        encoding="utf-8",
    )
    nerv_split = gui.resolve_action_shortcut("split", config_dir=nerv_cfg)
    nerv_export = gui.resolve_action_shortcut("export", config_dir=nerv_cfg)
    nerv_select = gui.resolve_action_shortcut("select_tool", config_dir=nerv_cfg)
    assert nerv_split["profile"] == "Custom1"
    assert nerv_split["shortcut"] == "Ctrl+K"
    assert nerv_split["key_payload"] == {"keys": ["CTRL", "K"]}
    assert nerv_export["shortcut"] == "Ctrl+M"
    assert nerv_select["tool"] == "press_key"
    assert nerv_select["key_payload"] == {"key": "V"}


def test_gui_watch_playback_stitches_and_always_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify mocked gui_watch_playback stitches Player Preview filmstrip and pauses in finally."""
    calls: list[tuple[str, str | None, dict[str, Any] | None, str]] = []
    frame_seq = [
        _make_png_b64(1280, 720, (255, 60, 60), box_x=0),
        _make_png_b64(1280, 720, (60, 255, 120), box_x=40),
        _make_png_b64(1280, 720, (60, 140, 255), box_x=80),
        _make_png_b64(1280, 720, (255, 220, 60), box_x=120),
    ]
    state_idx = {"i": 0}

    def fake_shell(
        subcommand: str,
        *,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        control_mode: str = "Standard",
        shell_ps1: Path | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        calls.append((subcommand, tool, arguments, control_mode))
        if tool == "list_windows":
            return {
                "ok": True,
                "result": {
                    "windows": [
                        {
                            "pid": 4242,
                            "window_id": 99001,
                            "app_name": "CapCut.exe",
                            "title": "CapCut",
                            "is_on_screen": True,
                            "bounds": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                        }
                    ]
                },
            }
        if tool == "get_window_state":
            b64 = frame_seq[min(state_idx["i"], len(frame_seq) - 1)]
            state_idx["i"] += 1
            return {"ok": True, "result": {"screenshot_png_b64": b64}}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(gui, "_call_shell_command", fake_shell)
    monkeypatch.setattr(gui, "focus_window", lambda hwnd: True)
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)

    out_png = tmp_path / "live_playback_proof.png"
    res = gui.gui_watch_playback(out_png, duration_s=0.6, fps=4.0, crop_player=True)
    assert res["ok"] is True
    assert res["paused_cleanly"] is True
    assert res["frame_count"] >= 3
    assert res["mean_mad"] > 0.5
    assert out_png.is_file()

    # Verify Space was pressed TWICE (start + finally pause) with FullControl + foreground
    space_calls = [
        c for c in calls if c[1] == "press_key" and (c[2] or {}).get("key") == "Space"
    ]
    assert len(space_calls) == 2
    assert all(c[3] == "FullControl" for c in space_calls)
    assert all((c[2] or {}).get("delivery_mode") == "foreground" for c in space_calls)

    # Also verify finally-pause safety when get_window_state raises mid-burst!
    err_calls: list[tuple[str | None, dict[str, Any] | None]] = []

    def failing_shell(
        subcommand: str,
        *,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        control_mode: str = "Standard",
        shell_ps1: Path | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        err_calls.append((tool, arguments))
        if tool == "list_windows":
            return {
                "ok": True,
                "result": {
                    "windows": [
                        {
                            "pid": 4242,
                            "window_id": 99001,
                            "app_name": "CapCut.exe",
                            "title": "CapCut",
                            "is_on_screen": True,
                            "bounds": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                        }
                    ]
                },
            }
        if tool == "get_window_state":
            raise RuntimeError("simulated capture glitch")
        return {"ok": True, "result": {}}

    monkeypatch.setattr(gui, "_call_shell_command", failing_shell)
    with pytest.raises(RuntimeError, match="simulated capture glitch"):
        gui.gui_watch_playback(tmp_path / "fail_proof.png", duration_s=0.5, fps=2.0)

    err_space_calls = [
        c for c in err_calls if c[0] == "press_key" and (c[1] or {}).get("key") == "Space"
    ]
    assert len(err_space_calls) == 2, "Space MUST be sent in finally even when capture raises"


@_requires_ffmpeg
def test_storyboard_from_capcut_draft_directory(tmp_path: Path) -> None:
    """Verify generate_perpetual_storyboard works directly on a CapCut draft folder."""
    vid = _make_active_motion_video(tmp_path / "src_motion.mp4", total_s=4.5)
    draft_dir = tmp_path / "Draft_Storyboard"
    res_dir = draft_dir / "Resources" / "video"
    res_dir.mkdir(parents=True)
    (res_dir / "art_04_center_claim.mp4").write_bytes(vid.read_bytes())

    draft_content = {
        "name": "Draft_Storyboard",
        "version": 360000,
        "new_version": "183.0.0",
        "duration": 4_500_000,
        "tracks": [
            {
                "id": "t-v0",
                "type": "video",
                "flag": 0,
                "attribute": 0,
                "name": "",
                "segments": [
                    {
                        "id": "seg-1",
                        "material_id": "mat-v1",
                        "visible": True,
                        "source_timerange": {"start": 0, "duration": 4_500_000},
                        "target_timerange": {"start": 0, "duration": 4_500_000},
                    }
                ],
            },
            {
                "id": "t-txt",
                "type": "text",
                "flag": 1,
                "attribute": 0,
                "name": "",
                "segments": [
                    {
                        "id": "seg-t1",
                        "material_id": "mat-t1",
                        "visible": True,
                        "target_timerange": {"start": 0, "duration": 4_500_000},
                        "clip": {"transform": {"x": 0.0, "y": 0.0}},
                    }
                ],
            },
            {
                "id": "t-sid",
                "type": "text",
                "flag": 1,
                "attribute": 0,
                "name": "SCENE IDs (HIDE BEFORE EXPORT)",
                "segments": [
                    {
                        "id": "seg-sid",
                        "material_id": "mat-sid",
                        "visible": True,
                        "target_timerange": {"start": 0, "duration": 4_500_000},
                        "clip": {"transform": {"x": 0.85, "y": 0.85}},
                    }
                ],
            },
        ],
        "materials": {
            "videos": [
                {
                    "id": "mat-v1",
                    "material_name": "art_04_center_claim.mp4",
                    "path": "##_draftpath_placeholder_ABCD1234_##/Resources/video/art_04_center_claim.mp4",
                    "duration": 4_500_000,
                }
            ],
            "images": [],
            "texts": [
                {
                    "id": "mat-t1",
                    "content": json.dumps({"text": "OWN YOUR TIMELINE", "styles": [{"range": [0, 17]}]}),
                },
                {
                    "id": "mat-sid",
                    "content": json.dumps({"text": "S01", "styles": [{"range": [0, 3]}]}),
                },
            ],
        },
    }
    (draft_dir / "draft_content.json").write_text(json.dumps(draft_content), encoding="utf-8")

    out_dir = tmp_path / "draft_sb"
    manifest = storyboard.generate_perpetual_storyboard(draft_dir, out_dir, thumb_width=240)
    assert manifest["ok"] is True
    assert manifest["source_type"] == "capcut_draft"
    assert manifest["readability_ok"] is True
    assert manifest["scenes"][0]["native_text"] == "OWN YOUR TIMELINE"
    assert (out_dir / "scenes" / "S01.png").is_file()
    assert (out_dir / "acts" / "act_01_group_01.png").is_file()


def test_gui_scrub_return_home_open_project_and_screenshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify gui_scrub, gui_return_home, gui_open_project, gui_screenshot, and gui_status."""
    recorded: list[tuple[str, str | None, dict[str, Any] | None, str]] = []
    phase = {"opened": False}
    sample_b64 = _make_png_b64(1920, 1080, (40, 200, 255))

    def fake_shell(
        subcommand: str,
        *,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        control_mode: str = "Standard",
        shell_ps1: Path | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        recorded.append((subcommand, tool, arguments, control_mode))
        if subcommand == "computer-use-status":
            return {"ok": True, "status": "running"}
        if tool == "double_click":
            phase["opened"] = True
            return {"ok": True}
        if tool == "list_windows":
            wins = [
                {
                    "pid": 1001,
                    "window_id": 50001,
                    "app_name": "CapCut.exe",
                    "title": "CapCut Home",
                    "is_on_screen": True,
                    "bounds": {"x": 0, "y": 0, "width": 1000, "height": 700},
                }
            ]
            if phase["opened"]:
                wins.append(
                    {
                        "pid": 1001,
                        "window_id": 50002,
                        "app_name": "CapCut.exe",
                        "title": "CapCut Editor",
                        "is_on_screen": True,
                        "bounds": {"x": 0, "y": 0, "width": 1920, "height": 1080},
                    }
                )
            return {"ok": True, "result": {"windows": wins}}
        if tool == "get_window_state":
            return {"ok": True, "result": {"screenshot_png_b64": sample_b64}}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(gui, "_call_shell_command", fake_shell)
    monkeypatch.setattr(gui, "focus_window", lambda hwnd: True)
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)

    opened = gui.gui_open_project(row_index=1, click_x=560, click_y=1154, wait_s=3.0)
    assert opened["ok"] is True
    assert opened["editor_window"]["window_id"] == 50002

    scrub = gui.gui_scrub(0.5)
    assert scrub["ok"] is True
    assert 900 <= scrub["click_x"] <= 1150
    assert 600 <= scrub["click_y"] <= 660

    shot_png = tmp_path / "capcut_editor.png"
    shot = gui.gui_screenshot(shot_png)
    assert shot["ok"] is True
    assert shot["width"] == 1920 and shot["height"] == 1080
    assert shot_png.is_file()

    home_res = gui.gui_return_home()
    assert home_res["ok"] is True
    assert home_res["shortcut"] == "Ctrl+Alt+Q"

    st = gui.gui_status()
    assert st["ok"] is True
    assert st["editor_window"]["window_id"] == 50002


def test_pick_capcut_window_accepts_single_maximized_home_window() -> None:
    """A solo maximized CapCut Home window (e.g. 2160x1440) is accepted only when opted in."""
    solo_max = [
        {
            "pid": 2001,
            "window_id": 60001,
            "app_name": "CapCut.exe",
            "title": "CapCut",
            "is_on_screen": True,
            "bounds": {"x": -3000, "y": -3, "width": 2160, "height": 1440},
        }
    ]
    assert gui._pick_capcut_window(solo_max, prefer="home") is None
    picked = gui._pick_capcut_window(solo_max, prefer="home", allow_maximized_home=True)
    assert picked is not None
    assert picked["window_id"] == 60001

    # When two large windows are present (e.g. Editor + another large window), still refuse.
    two_large = solo_max + [
        {
            "pid": 2001,
            "window_id": 60002,
            "app_name": "CapCut.exe",
            "title": "CapCut",
            "is_on_screen": True,
            "bounds": {"x": 0, "y": 0, "width": 2560, "height": 1380},
        }
    ]
    assert gui._pick_capcut_window(two_large, prefer="home", allow_maximized_home=True) is None


def test_cli_open_forwards_allow_maximized_home_and_running_capcut_warns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI `gui open --allow-maximized-home` forwards to MCP, and --register warns if CapCut runs."""
    from legends_capcut import cli, draft
    from _media import write_png

    ns = cli.build_parser().parse_args(["gui", "open", "--row", "1", "--allow-maximized-home"])
    tool_name, tool_args = cli.to_tool_call(ns)
    assert tool_name == "capcut_gui_open"
    assert tool_args["allow_maximized_home"] is True

    img = tmp_path / "shot.png"
    write_png(img, 64, 64, (20, 40, 80))
    root_meta = tmp_path / "root_meta_info.json"
    root_meta.write_text(json.dumps({"all_draft_store": []}), encoding="utf-8")
    monkeypatch.setattr(draft, "_is_capcut_running", lambda: True)
    res = draft.compile_draft(
        {"name": "WarnTest", "video_track": [{"path": str(img), "duration_s": 2.0}]},
        tmp_path / "WarnTest",
        register_root_meta=True,
        root_meta_path=root_meta,
    )
    assert res["ok"] is True
    assert any("CapCut Desktop is currently running" in w for w in res["warnings"])


def test_stitch_playback_filmstrip_handles_mixed_frame_dimensions(tmp_path: Path) -> None:
    """Mixed 2560x1440 and 2558x1378 frames must never fail NumPy MAD."""
    f1 = Image.new("RGB", (2560, 1440), (15, 20, 30))
    f2 = Image.new("RGB", (2558, 1378), (40, 120, 160))
    f3 = Image.new("RGB", (2560, 1440), (80, 30, 50))
    out_png = tmp_path / "mixed_watch.png"
    res = gui.stitch_playback_filmstrip(
        [f1, f2, f3],
        [0.0, 0.5, 1.0],
        out_png,
        crop_player=True,
    )
    assert res["frame_count"] == 3
    assert len(res["frame_mads"]) == 2
    assert res["mean_mad"] > 0.0
    assert out_png.is_file()




class _FakeUser32:
    def __init__(self, iconic: int) -> None:
        self.iconic = iconic
        self.calls: list[tuple[str, Any]] = []

    def IsIconic(self, h: Any) -> int:
        self.calls.append(("IsIconic", h.value))
        return self.iconic

    def ShowWindow(self, h: Any, cmd: int) -> int:
        self.calls.append(("ShowWindow", (h.value, cmd)))
        return 1

    def SetForegroundWindow(self, h: Any) -> int:
        self.calls.append(("SetForegroundWindow", h.value))
        return 1


@pytest.mark.parametrize("iconic", [0, 1])
def test_focus_window_restores_only_minimized_windows(monkeypatch: pytest.MonkeyPatch, iconic: int) -> None:
    fake = _FakeUser32(iconic)
    loaded: list[tuple[Any, ...]] = []

    def fake_windll(name: str, *args: Any, **kwargs: Any) -> _FakeUser32:
        loaded.append((name, kwargs.get("use_last_error")))
        return fake

    monkeypatch.setattr(gui.os, "name", "nt")
    monkeypatch.setattr(gui.ctypes, "WinDLL", fake_windll, raising=False)

    assert gui.focus_window(0x1234) is True
    assert loaded == [("user32", True)]
    names = [c[0] for c in fake.calls]
    if iconic:
        assert names == ["IsIconic", "ShowWindow", "SetForegroundWindow"]
        assert fake.calls[1][1] == (0x1234, 9)
    else:
        # A maximized editor must never receive SW_RESTORE, which would un-maximize it.
        assert names == ["IsIconic", "SetForegroundWindow"]
        assert all(c[0] != "ShowWindow" for c in fake.calls)
    assert fake.calls[-1] == ("SetForegroundWindow", 0x1234)


def test_gui_launch_dismisses_post_update_environment_testing_dialog(monkeypatch: pytest.MonkeyPatch) -> None:
    """CapCut auto-updates show a VEDetector 'Environment testing' dialog ('Your computer can run CapCut smoothly').
    gui_launch must detect it, click Confirm, and keep waiting until CapCut Home opens."""
    calls: list[tuple[str, dict[str, Any] | None]] = []
    state = {"dismissed": False}

    def fake_shell(
        subcommand: str,
        *,
        tool: str | None = None,
        arguments: dict[str, Any] | None = None,
        control_mode: str = "Standard",
        shell_ps1: Path | None = None,
        timeout_s: float = 30.0,
    ) -> dict[str, Any]:
        calls.append((str(tool), arguments))
        if tool == "launch_app":
            return {"ok": True}
        if tool == "click":
            state["dismissed"] = True
            return {"ok": True}
        if tool == "list_windows":
            if not state["dismissed"]:
                return {
                    "ok": True,
                    "result": {
                        "windows": [
                            {
                                "pid": 4444,
                                "window_id": 9001,
                                "app_name": "VEDetector",
                                "title": "Environment testing",
                                "is_on_screen": True,
                                "bounds": {"x": 1075, "y": 554, "width": 410, "height": 308},
                            }
                        ]
                    },
                }
            return {
                "ok": True,
                "result": {
                    "windows": [
                        {
                            "pid": 5555,
                            "window_id": 9002,
                            "app_name": "CapCut",
                            "title": "CapCut",
                            "is_on_screen": True,
                            "bounds": {"x": 560, "y": 217, "width": 1440, "height": 960},
                        }
                    ]
                },
            }
        return {"ok": True}

    monkeypatch.setattr(gui, "_call_shell_command", fake_shell)
    monkeypatch.setattr(gui, "focus_window", lambda hwnd: True)
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)

    res = gui.gui_launch(wait_s=5.0)
    assert res["ok"] is True
    assert res["env_dialogs_dismissed"] == 1
    assert res["window"]["window_id"] == 9002
    click_calls = [args for t, args in calls if t == "click"]
    assert len(click_calls) == 1
    assert click_calls[0]["window_id"] == 9001
    assert click_calls[0]["x"] == 1280
    assert click_calls[0]["y"] == 817
