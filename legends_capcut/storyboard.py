"""Perpetual per-scene and per-act temporal storyboard generator for legends-capcut.

Generates:
  - ``scenes/S01.png`` .. ``scenes/S##.png``: Per-scene 3x2 6-frame timestamped
    mini-storyboards (0%, 20%, 40%, 60%, 80%, 96%) with wall-clock timecodes,
    scene-elapsed time, inter-frame MAD motion deltas, density class, reveal
    readability status, and rendered native/overlaid text.
  - ``acts/act_01_<label>.png`` .. ``acts/act_NN_<label>.png``: Per-act horizontal
    4-frame temporal filmstrips (4%, 35%, 68%, 94%) grouped by beat-map Act.
  - ``director_cue_sheet.md``: Markdown lookup table for director review.
  - ``storyboard_manifest.json`` & ``critic_dossier.json``: Machine-readable dossiers.
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import tempfile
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

from legends_capcut.readability import (
    IMAGE_EXTENSIONS,
    US_PER_SEC,
    audit_readability,
    extract_timeline_model,
)

DEFAULT_SCENE_FRACS = (0.00, 0.20, 0.40, 0.60, 0.80, 0.96)
DEFAULT_ACT_FRACS = (0.04, 0.35, 0.68, 0.94)


def _fmt_mmss(sec: float) -> str:
    s = max(0.0, float(sec))
    m = int(s // 60)
    rem = s - m * 60
    return f"{m:02d}:{rem:04.1f}"


def _default_font_candidates() -> list[Path]:
    local_app = os.environ.get("LOCALAPPDATA", "")
    windir = os.environ.get("WINDIR", r"C:\Windows")
    candidates: list[Path] = []
    if local_app:
        candidates.extend(
            [
                Path(local_app) / "CapCut" / "Apps" / "9.2.8.3974" / "Resources" / "Font" / "SystemFont" / "CapCutSansText-Bold.otf",
                Path(local_app) / "CapCut" / "Apps" / "9.2.8.3974" / "Resources" / "Font" / "SystemFont" / "en.ttf",
            ]
        )
    candidates.extend(
        [
            Path(windir) / "Fonts" / "segoeuib.ttf",
            Path(windir) / "Fonts" / "arialbd.ttf",
            Path(windir) / "Fonts" / "arial.ttf",
            Path(windir) / "Fonts" / "consolab.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ]
    )
    return candidates


def _load_fonts(font_path: str | Path | None) -> tuple[Any, Any, Any, Any]:
    chosen: str | None = None
    if font_path and Path(font_path).is_file():
        chosen = str(Path(font_path))
    else:
        for cand in _default_font_candidates():
            if cand.is_file():
                chosen = str(cand)
                break

    if chosen:
        try:
            return (
                ImageFont.truetype(chosen, 17),
                ImageFont.truetype(chosen, 13),
                ImageFont.truetype(chosen, 11),
                ImageFont.truetype(chosen, 20),
            )
        except Exception:
            pass
    default = ImageFont.load_default()
    return default, default, default, default


def _build_fracs(count: int, defaults: Sequence[float]) -> list[float]:
    n = max(2, min(12, int(count)))
    if n == len(defaults):
        return [float(x) for x in defaults]
    if n == 6:
        return list(DEFAULT_SCENE_FRACS)
    if n == 4:
        return list(DEFAULT_ACT_FRACS)
    return [round(0.96 * i / (n - 1), 3) for i in range(n)]


def _require_vision() -> None:
    missing = [name for name, mod in (("numpy", np), ("Pillow", Image)) if mod is None]
    if missing:
        raise RuntimeError(
            "storyboard needs " + " and ".join(missing)
            + " (pip install legends-capcut[vision])"
        )


def _extract_frame_image(
    src_path: Path,
    sample_s: float,
    tw: int,
    th: int,
    tmp_dir: Path,
    tag: str,
) -> Image.Image:
    """Return one thumbnail tile; ffmpeg or OS failures yield the dark fallback tile."""
    try:
        return _extract_frame_image_raw(src_path, sample_s, tw, th, tmp_dir, tag)
    except (OSError, subprocess.SubprocessError):
        return Image.new("RGB", (tw, th), (18, 18, 22))


def _extract_frame_image_raw(
    src_path: Path,
    sample_s: float,
    tw: int,
    th: int,
    tmp_dir: Path,
    tag: str,
) -> Image.Image:
    if not str(src_path) or not src_path.is_file():
        img = Image.new("RGB", (tw, th), (24, 14, 18))
        d = ImageDraw.Draw(img)
        d.text((12, th // 2 - 8), f"MISSING MEDIA: {src_path.name}", fill=(255, 110, 110))
        return img

    if src_path.suffix.lower() in IMAGE_EXTENSIONS:
        try:
            with Image.open(src_path) as raw:
                rgb = raw.convert("RGB")
                rgb.thumbnail((tw, th), Image.Resampling.LANCZOS)
                canvas = Image.new("RGB", (tw, th), (0, 0, 0))
                canvas.paste(rgb, ((tw - rgb.width) // 2, (th - rgb.height) // 2))
                return canvas
        except Exception:
            return Image.new("RGB", (tw, th), (18, 18, 22))

    out_frame = tmp_dir / f"{tag}.png"
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, float(sample_s)):.3f}",
        "-i",
        str(src_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black",
        str(out_frame),
    ]
    proc = subprocess.run(
        cmd, stdin=subprocess.DEVNULL, capture_output=True, check=False, shell=False, timeout=30
    )
    if proc.returncode == 0 and out_frame.is_file():
        with Image.open(out_frame) as im:
            return im.convert("RGB")

    # Fallback: seek near 0.0 if sample_s landed right past last packet
    fallback_cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(src_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={tw}:{th}:force_original_aspect_ratio=decrease,pad={tw}:{th}:(ow-iw)/2:(oh-ih)/2:black",
        str(out_frame),
    ]
    proc2 = subprocess.run(
        fallback_cmd, stdin=subprocess.DEVNULL, capture_output=True, check=False, shell=False, timeout=30
    )
    if proc2.returncode == 0 and out_frame.is_file():
        with Image.open(out_frame) as im:
            return im.convert("RGB")
    return Image.new("RGB", (tw, th), (18, 18, 22))


def _source_sample_s(rec: dict[str, Any], elapsed_s: float) -> float:
    """Map timeline-elapsed seconds into source seconds for a clip played at rec speed."""
    speed = float(rec.get("speed", 1.0) or 1.0)
    if speed <= 0:
        speed = 1.0
    return float(rec.get("src_start_s", 0.0)) + float(elapsed_s) * speed


def _render_native_text_overlay(
    tile: Image.Image,
    cues: Sequence[dict[str, Any]],
    wall_time_us: int,
    font_big: Any,
) -> Image.Image:
    active_cues = [
        c
        for c in cues
        if int(c.get("duration_us", 0)) > 0
        and int(c.get("start_us", 0)) <= wall_time_us <= (int(c.get("start_us", 0)) + int(c.get("duration_us", 0)))
    ]
    if not active_cues:
        return tile

    out = tile.copy()
    tw, th = out.size
    draw = ImageDraw.Draw(out)
    for cue in active_cues[:2]:
        txt = str(cue.get("text", "")).strip()
        if not txt:
            continue
        y_norm = cue.get("y")
        if y_norm is not None:
            # CapCut normalized Y: +1.0 top, 0.0 center, -1.0 bottom
            cy = int(round((0.5 - float(y_norm) * 0.42) * th))
        elif str(cue.get("style", "")).lower() == "lower_third":
            cy = int(round(th * 0.80))
        else:
            cy = th // 2
        cy = max(28, min(th - 28, cy))
        cx = tw // 2
        draw.multiline_text(
            (cx, cy),
            txt,
            fill=(255, 255, 255),
            font=font_big,
            anchor="mm",
            align="center",
            stroke_width=2,
            stroke_fill=(0, 0, 0),
        )
    return out


def _compute_tile_mad(prev_img: Image.Image, curr_img: Image.Image) -> float:
    a = np.asarray(prev_img.convert("L"), dtype=np.float32)
    b = np.asarray(curr_img.convert("L"), dtype=np.float32)
    return round(float(np.mean(np.abs(b - a))), 2)


def _status_color(status: str) -> tuple[int, int, int]:
    st = (status or "").upper()
    if st == "FAIL":
        return (255, 92, 92)
    if st in {"TIGHT", "OVERSTAY"}:
        return (255, 196, 72)
    return (92, 232, 168)


def _load_beat_sections(
    beat_map_path: str | Path | None,
    model: dict[str, Any],
) -> list[dict[str, Any]]:
    candidates: list[Path] = []
    ref = beat_map_path or model.get("beat_map_path")
    base_dir = model.get("base_dir")
    if ref:
        p = Path(ref)
        if not p.is_absolute() and base_dir is not None:
            p = (Path(base_dir) / p).resolve()
        candidates.append(p)
    if base_dir is not None:
        candidates.append(Path(base_dir) / "beat_map.json")

    for cand in candidates:
        if cand.is_file():
            try:
                bm = json.loads(cand.read_text(encoding="utf-8-sig"))
                secs = bm.get("sections", [])
                if isinstance(secs, list) and secs:
                    return secs
            except Exception:
                pass
    return []


def generate_perpetual_storyboard(
    source: str | Path | dict[str, Any],
    out_dir: str | Path,
    *,
    beat_map_path: str | Path | None = None,
    font_path: str | Path | None = None,
    thumb_width: int = 360,
    frames_per_scene: int = 6,
    act_frames_per_scene: int = 4,
    include_per_scene: bool = True,
    include_per_act: bool = True,
    scenes_per_sheet_fallback: int = 6,
) -> dict[str, Any]:
    """Generate per-scene 3x2 storyboards, per-act filmstrips, cue sheet, and critic dossier.

    Accepts either a ``timeline_spec.json`` (path or dict) or a compiled CapCut
    draft directory / ``draft_content.json``.
    """
    _require_vision()
    model = extract_timeline_model(source)
    readability = audit_readability(source)
    shots_by_idx = {int(s["index"]): s for s in readability.get("shots", [])}

    out_path = Path(out_dir).resolve()
    out_path.mkdir(parents=True, exist_ok=True)
    scenes_dir = out_path / "scenes"
    acts_dir = out_path / "acts"
    if include_per_scene:
        scenes_dir.mkdir(parents=True, exist_ok=True)
    if include_per_act:
        acts_dir.mkdir(parents=True, exist_ok=True)

    sections = _load_beat_sections(beat_map_path, model)
    font_hdr, font_sub, font_micro, font_big = _load_fonts(font_path)

    tw = max(160, int(thumb_width))
    th = int(round(tw * 9 / 16))
    scene_fracs = _build_fracs(frames_per_scene, DEFAULT_SCENE_FRACS)
    act_fracs = _build_fracs(act_frames_per_scene, DEFAULT_ACT_FRACS)

    scene_records: list[dict[str, Any]] = []
    for seg in model["video_segments"]:
        idx = int(seg["index"])
        start_us = int(seg["start_us"])
        end_us = int(seg["end_us"])
        dur_us = int(seg["duration_us"])
        mid_us = start_us + dur_us // 2

        act_id = ((idx - 1) // max(1, int(scenes_per_sheet_fallback))) + 1
        act_label = f"group_{act_id:02d}"
        if sections:
            matched = None
            for s_i, sec in enumerate(sections, start=1):
                s_start = int(sec.get("start_us", round(float(sec.get("start_s", 0.0)) * US_PER_SEC)))
                s_end = int(sec.get("end_us", round(float(sec.get("end_s", 0.0)) * US_PER_SEC)))
                if s_start <= mid_us < s_end:
                    matched = (s_i, str(sec.get("label", f"act_{s_i:02d}")))
                    break
            if matched is None:
                matched = (len(sections), str(sections[-1].get("label", f"act_{len(sections):02d}")))
            act_id, act_label = matched

        ab = shots_by_idx.get(idx, {})
        scene_id = str(ab.get("scene_id") or seg.get("scene_id") or f"S{idx:02d}")
        scene_records.append(
            {
                "scene_id": scene_id,
                "index": idx,
                "act_id": act_id,
                "act_label": act_label,
                "start_s": round(start_us / float(US_PER_SEC), 3),
                "end_s": round(end_us / float(US_PER_SEC), 3),
                "duration_s": round(dur_us / float(US_PER_SEC), 3),
                "src_start_s": round(int(seg.get("src_start_us", 0)) / float(US_PER_SEC), 3),
                "speed": float(seg.get("speed", 1.0) or 1.0),
                "path": str(seg.get("path", "")),
                "clip_name": str(seg.get("clip_name", scene_id)),
                "label": str(seg.get("label", scene_id)),
                "density": str(ab.get("density", seg.get("density") or "unknown")),
                "absorption_ratio": float(ab.get("absorption_ratio", 0.0)),
                "reveal_complete_s": float(ab.get("reveal_complete_s", 0.0)),
                "effective_read_s": float(ab.get("effective_read_s", round(dur_us / float(US_PER_SEC), 3))),
                "post_reveal_ratio": float(ab.get("post_reveal_ratio", ab.get("absorption_ratio", 0.0))),
                "trailing_static_s": float(ab.get("trailing_static_s", 0.0)),
                "mean_mad": float(ab.get("mean_mad", 0.0)),
                "status": str(ab.get("status", "BREATHABLE")),
                "codes": list(ab.get("codes", [])),
                "onscreen_text": str(ab.get("onscreen_text", seg.get("onscreen_text", ""))),
                "native_text": str(ab.get("native_text", "")),
                "raw_native_texts": list(ab.get("raw_native_texts", [])),
                "native_cues": list(ab.get("native_cues", [])),
                "scene_png": None,
                "frame_timestamps_s": [],
                "frame_mads": [],
            }
        )

    per_scene_sheets: list[dict[str, Any]] = []
    act_sheets: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as tmp_str:
        tmp_dir = Path(tmp_str)

        # 1. Per-scene individual 3x2 (6-frame) mini-storyboards
        if include_per_scene:
            cols = 3
            rows_cnt = int(math.ceil(len(scene_fracs) / float(cols)))
            pad = 10
            banner_h = 74
            tile_footer_h = 22
            cell_h = th + tile_footer_h

            for rec in scene_records:
                src_p = Path(rec["path"]) if rec["path"] else Path("")
                canvas_w = pad + cols * (tw + pad)
                canvas_h = banner_h + pad + rows_cnt * (cell_h + pad)
                canvas = Image.new("RGB", (canvas_w, canvas_h), (8, 9, 12))
                draw = ImageDraw.Draw(canvas)

                # Header banner
                draw.rectangle([0, 0, canvas_w, banner_h], fill=(16, 18, 24))
                st_color = _status_color(rec["status"])
                line1 = (
                    f"{rec['scene_id']}  |  ACT {rec['act_id']:02d} // {rec['act_label'].upper()}  |  "
                    f"{_fmt_mmss(rec['start_s'])} -> {_fmt_mmss(rec['end_s'])} ({rec['duration_s']:.2f}s)  |  "
                    f"{rec['clip_name']}"
                )
                line2 = (
                    f"DENSITY: {rec['density']}  |  REVEAL: {rec['reveal_complete_s']:.2f}s  |  "
                    f"POST-REVEAL: {rec['post_reveal_ratio']:.2f}x  |  STATIC HOLD: {rec['trailing_static_s']:.2f}s  |  "
                    f"STATUS: {rec['status']}"
                )
                if rec["codes"]:
                    line2 += f" [{', '.join(rec['codes'])}]"
                copy_line = rec["native_text"] or rec["onscreen_text"] or "(no overlaid copy)"
                draw.text((pad, 8), line1[:135], fill=(255, 215, 106), font=font_hdr)
                draw.text((pad, 31), line2[:150], fill=st_color, font=font_sub)
                draw.text((pad, 51), f"COPY: {copy_line[:130]}", fill=(215, 222, 232), font=font_micro)

                prev_raw_tile: Image.Image | None = None
                tile_mads: list[float] = []
                tile_ts: list[float] = []

                for f_i, frac in enumerate(scene_fracs):
                    elapsed_s = rec["duration_s"] * frac
                    wall_s = rec["start_s"] + elapsed_s
                    sample_s = _source_sample_s(rec, elapsed_s)
                    tile_ts.append(round(wall_s, 3))

                    raw_tile = _extract_frame_image(
                        src_p,
                        sample_s,
                        tw,
                        th,
                        tmp_dir,
                        f"scene_{rec['index']:03d}_{f_i}",
                    )
                    rendered_tile = _render_native_text_overlay(
                        raw_tile,
                        rec["native_cues"],
                        int(round(wall_s * US_PER_SEC)),
                        font_big,
                    )

                    mad_val: float | None = None
                    if prev_raw_tile is not None:
                        mad_val = _compute_tile_mad(prev_raw_tile, rendered_tile)
                        tile_mads.append(mad_val)
                    prev_raw_tile = rendered_tile

                    td = ImageDraw.Draw(rendered_tile)
                    # Top-left timecode + scene-elapsed badge
                    tc_badge = f"{_fmt_mmss(wall_s)} (+{elapsed_s:.1f}s)"
                    td.rectangle([4, 4, 154, 22], fill=(0, 0, 0))
                    td.text((8, 6), tc_badge, fill=(235, 240, 248), font=font_micro)

                    # Top-right S## + percent badge
                    pct_badge = f"{rec['scene_id']} | {int(round(frac * 100))}%"
                    td.rectangle([tw - 92, 4, tw - 4, 22], fill=(0, 0, 0))
                    td.text((tw - 87, 6), pct_badge, fill=(255, 215, 106), font=font_micro)

                    r_idx = f_i // cols
                    c_idx = f_i % cols
                    x0 = pad + c_idx * (tw + pad)
                    y0 = banner_h + pad + r_idx * (cell_h + pad)
                    canvas.paste(rendered_tile, (x0, y0))

                    # Tile footer bar with MAD delta
                    draw.rectangle([x0, y0 + th, x0 + tw, y0 + cell_h], fill=(20, 22, 28))
                    if mad_val is None:
                        mad_txt = f"FRAME 1/{len(scene_fracs)}  |  MAD: -- (anchor)"
                        mad_col = (160, 170, 185)
                    else:
                        if mad_val >= 0.6:
                            mad_col = (0, 235, 235)
                            motion_tag = "ACTIVE"
                        elif mad_val >= 0.12:
                            mad_col = (255, 196, 72)
                            motion_tag = "SUBTLE"
                        else:
                            mad_col = (150, 155, 165)
                            motion_tag = "STATIC"
                        mad_txt = f"FRAME {f_i + 1}/{len(scene_fracs)}  |  MAD: {mad_val:.2f} ({motion_tag})"
                    draw.text((x0 + 8, y0 + th + 4), mad_txt, fill=mad_col, font=font_micro)

                scene_png = scenes_dir / f"{rec['scene_id']}.png"
                canvas.save(scene_png)
                rec["scene_png"] = str(scene_png)
                rec["frame_timestamps_s"] = tile_ts
                rec["frame_mads"] = tile_mads
                per_scene_sheets.append(
                    {
                        "scene_id": rec["scene_id"],
                        "act_id": rec["act_id"],
                        "act_label": rec["act_label"],
                        "path": str(scene_png),
                        "frame_count": len(scene_fracs),
                    }
                )

        # 2. Per-act horizontal 4-frame temporal filmstrips
        if include_per_act:
            acts_map: dict[tuple[int, str], list[dict[str, Any]]] = {}
            for rec in scene_records:
                acts_map.setdefault((rec["act_id"], rec["act_label"]), []).append(rec)

            header_h = 28
            pad = 8
            title_h = 38
            n_act_frames = len(act_fracs)

            for (act_id, act_label), rows in sorted(acts_map.items()):
                safe_lbl = re.sub(r"[^a-z0-9_]+", "_", act_label.lower()).strip("_") or f"act_{act_id:02d}"
                sheet_name = f"act_{act_id:02d}_{safe_lbl}.png"
                sheet_path = acts_dir / sheet_name

                row_h = header_h + th + pad
                sheet_w = pad + n_act_frames * (tw + pad)
                sheet_h = title_h + len(rows) * row_h + pad
                canvas = Image.new("RGB", (sheet_w, sheet_h), (8, 8, 10))
                draw = ImageDraw.Draw(canvas)

                act_start = rows[0]["start_s"]
                act_end = rows[-1]["end_s"]
                draw.rectangle([0, 0, sheet_w, title_h], fill=(16, 16, 22))
                draw.text(
                    (pad, 10),
                    (
                        f"ACT {act_id:02d} // {act_label.upper()}  "
                        f"[{_fmt_mmss(act_start)} -> {_fmt_mmss(act_end)}]  "
                        f"({rows[0]['scene_id']}..{rows[-1]['scene_id']}, {len(rows)} scenes)"
                    ),
                    fill=(255, 215, 106),
                    font=font_hdr,
                )

                for r_i, rec in enumerate(rows):
                    y0 = title_h + r_i * row_h
                    draw.rectangle([pad, y0, sheet_w - pad, y0 + header_h - 2], fill=(20, 22, 26))
                    copy_hint = rec["native_text"] or rec["onscreen_text"]
                    hdr_line = (
                        f"{rec['scene_id']}  {_fmt_mmss(rec['start_s'])}->{_fmt_mmss(rec['end_s'])} "
                        f"({rec['duration_s']:.1f}s) | {rec['density']} | "
                        f"rev:{rec['reveal_complete_s']:.1f}s | {rec['post_reveal_ratio']:.2f}x | "
                        f"hold:{rec['trailing_static_s']:.1f}s | {rec['status']} | {rec['clip_name']}"
                    )
                    if copy_hint:
                        hdr_line += f'  :: "{copy_hint[:36]}"'
                    hdr_color = (
                        _status_color(rec["status"])
                        if rec["status"] != "BREATHABLE"
                        else ((0, 245, 245) if rec["density"] == "pure_motion" else (255, 255, 255))
                    )
                    draw.text((pad + 6, y0 + 6), hdr_line[:150], fill=hdr_color, font=font_sub)

                    src_p = Path(rec["path"]) if rec["path"] else Path("")
                    for f_i, frac in enumerate(act_fracs):
                        x0 = pad + f_i * (tw + pad)
                        ty0 = y0 + header_h
                        elapsed_s = rec["duration_s"] * frac
                        wall_s = rec["start_s"] + elapsed_s
                        sample_s = _source_sample_s(rec, elapsed_s)
                        raw_tile = _extract_frame_image(
                            src_p,
                            sample_s,
                            tw,
                            th,
                            tmp_dir,
                            f"act_{act_id:02d}_s{rec['index']:03d}_{f_i}",
                        )
                        tile = _render_native_text_overlay(
                            raw_tile,
                            rec["native_cues"],
                            int(round(wall_s * US_PER_SEC)),
                            font_big,
                        )
                        td = ImageDraw.Draw(tile)
                        badge_txt = f"{rec['scene_id']} | {int(round(frac * 100))}%"
                        td.rectangle([tw - 92, 4, tw - 4, 22], fill=(0, 0, 0))
                        td.text((tw - 87, 6), badge_txt, fill=(255, 215, 106), font=font_micro)
                        tc_txt = f"{_fmt_mmss(wall_s)}"
                        td.rectangle([4, 4, 64, 22], fill=(0, 0, 0))
                        td.text((8, 6), tc_txt, fill=(235, 240, 248), font=font_micro)
                        canvas.paste(tile, (x0, ty0))

                canvas.save(sheet_path)
                act_sheets.append(
                    {
                        "act_id": act_id,
                        "act_label": act_label,
                        "sheet_path": str(sheet_path),
                        "start_s": act_start,
                        "end_s": act_end,
                        "scenes": [r["scene_id"] for r in rows],
                        "scene_count": len(rows),
                    }
                )

    # 3. Director Cue Sheet Markdown
    cue_lines = [
        f"# Director Scene Cue Sheet ({model['project']})",
        "",
        f"- **Source Type:** `{model['source_type']}`",
        f"- **Scenes:** `{len(scene_records)}` | **Duration:** `{_fmt_mmss(readability['total_duration_s'])}` | **Avg Shot:** `{readability['avg_shot_s']:.2f}s`",
        f"- **Readability Audit:** `{'PASS' if readability['ok'] else 'FAIL'}` (`{readability['violation_count']}` violations, `{readability['warning_count']}` warnings)",
        "",
        "| Scene | Act | Timecode | Dur | Density | Reveal | Post-Reveal | Static Hold | Status | Clip | On-Screen Copy |",
        "|---|---|---|---:|---|---:|---:|---:|---|---|---|",
    ]
    for rec in scene_records:
        copy_txt = (rec["native_text"] or rec["onscreen_text"] or "-").replace("|", "/")
        cue_lines.append(
            f"| `{rec['scene_id']}` | A{rec['act_id']:02d} {rec['act_label']} | "
            f"`{_fmt_mmss(rec['start_s'])}->{_fmt_mmss(rec['end_s'])}` | {rec['duration_s']:.2f}s | "
            f"`{rec['density']}` | {rec['reveal_complete_s']:.2f}s | {rec['post_reveal_ratio']:.2f}x | "
            f"{rec['trailing_static_s']:.2f}s | `{rec['status']}` | `{rec['clip_name']}` | {copy_txt} |"
        )
    cue_sheet_path = out_path / "director_cue_sheet.md"
    cue_sheet_path.write_text("\n".join(cue_lines) + "\n", encoding="utf-8")

    # Strip internal native_cues before JSON serialization
    public_scenes = [
        {k: v for k, v in rec.items() if k != "native_cues"} for rec in scene_records
    ]

    # 4. Critic Dossier JSON (for adversarial AI film critique)
    flagged_scenes = [
        {
            "scene_id": s["scene_id"],
            "status": s["status"],
            "codes": s["codes"],
            "duration_s": s["duration_s"],
            "reveal_complete_s": s["reveal_complete_s"],
            "post_reveal_ratio": s["post_reveal_ratio"],
            "trailing_static_s": s["trailing_static_s"],
            "scene_png": s["scene_png"],
            "clip_name": s["clip_name"],
        }
        for s in public_scenes
        if s["status"] != "BREATHABLE" or s["codes"]
    ]
    critic_dossier = {
        "schema_version": 1,
        "project": model["project"],
        "source_type": model["source_type"],
        "summary": {
            "ok": readability["ok"],
            "scene_count": len(public_scenes),
            "total_duration_s": readability["total_duration_s"],
            "avg_shot_s": readability["avg_shot_s"],
            "min_absorption_ratio": readability["min_absorption_ratio"],
            "min_post_reveal_ratio": readability["min_post_reveal_ratio"],
            "violation_count": readability["violation_count"],
            "warning_count": readability["warning_count"],
            "flagged_scene_count": len(flagged_scenes),
        },
        "acts": act_sheets,
        "flagged_scenes": flagged_scenes,
        "scenes": public_scenes,
        "readability_audit": {
            k: v for k, v in readability.items() if k != "shots"
        },
    }
    critic_dossier_path = out_path / "critic_dossier.json"
    critic_dossier_path.write_text(json.dumps(critic_dossier, indent=2), encoding="utf-8")

    # 5. Storyboard Manifest JSON
    manifest_path = out_path / "storyboard_manifest.json"
    manifest = {
        "ok": True,
        "project": model["project"],
        "source_type": model["source_type"],
        "out_dir": str(out_path),
        "scenes_dir": str(scenes_dir) if include_per_scene else None,
        "acts_dir": str(acts_dir) if include_per_act else None,
        "scene_count": len(public_scenes),
        "per_scene_count": len(per_scene_sheets),
        "act_sheet_count": len(act_sheets),
        "frames_per_scene": len(scene_fracs),
        "act_frames_per_scene": len(act_fracs),
        "cue_sheet_path": str(cue_sheet_path),
        "critic_dossier_path": str(critic_dossier_path),
        "manifest_path": str(manifest_path),
        "per_scene_sheets": per_scene_sheets,
        "act_sheets": act_sheets,
        "scenes": public_scenes,
        "readability_ok": readability["ok"],
        "violation_count": readability["violation_count"],
        "warning_count": readability["warning_count"],
    }
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


__all__ = [
    "DEFAULT_ACT_FRACS",
    "DEFAULT_SCENE_FRACS",
    "generate_perpetual_storyboard",
]
