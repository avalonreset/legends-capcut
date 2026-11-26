"""Reveal-aware human absorption, typography, and overstay critic for legends-capcut.

Supports both ``timeline_spec.json`` (path or dict) and compiled CapCut Desktop
9.2.8 draft directories / ``draft_content.json`` files.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Sequence

US_PER_SEC = 1_000_000

ABSORPTION_DENSITY_CLASSES = frozenset(
    {"pure_motion", "center_statement", "data_comparison", "live_ui_demo"}
)

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"})

_DRAFTPATH_PLACEHOLDER_RE = re.compile(r"^##_draftpath_placeholder_[^#]+_##[\\/](.+)$")
SAFE_TIMELINE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SCENE_ID_TEXT_RE = re.compile(r"^S\d{2,4}$", re.IGNORECASE)


def resolve_draft_media_path(raw_path: str, base_dir: Path | None) -> Path:
    """Resolve CapCut ``##_draftpath_placeholder_<UUID>_##`` or relative media paths."""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return Path("")
    match = _DRAFTPATH_PLACEHOLDER_RE.match(cleaned)
    if match:
        rel = match.group(1).replace("\\", "/")
        if base_dir is not None:
            base = Path(base_dir).resolve()
            resolved = (base / rel).resolve()
            if not resolved.is_relative_to(base):
                raise ValueError(f"Draft placeholder path {cleaned!r} escapes the draft folder {base}.")
            return resolved
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise ValueError(f"Draft placeholder path {cleaned!r} escapes the draft folder.")
        return rel_path
    p = Path(cleaned)
    if not p.is_absolute() and base_dir is not None:
        return (base_dir / p).resolve()
    return p


def _to_us(
    item: dict[str, Any],
    us_key: str,
    s_key: str,
    *,
    default: int = 0,
) -> int:
    if us_key in item and item[us_key] is not None:
        return int(round(float(item[us_key])))
    if s_key in item and item[s_key] is not None:
        return int(round(float(item[s_key]) * US_PER_SEC))
    return int(default)


def _is_review_burnin_track(track_name: str) -> bool:
    low = (track_name or "").strip().lower()
    if not low:
        return False
    return (
        "scene ids" in low
        or "hide before export" in low
        or "review_tag" in low
        or "review burn-in" in low
    )


def _is_review_burnin_cue(text: str, *, track_name: str = "", x: float | None = None, y: float | None = None, meta: dict[str, Any] | None = None) -> bool:
    if meta:
        if meta.get("is_scene_id") or meta.get("review_only") or meta.get("ignore_readability"):
            return True
        if _is_review_burnin_track(str(meta.get("track_name", ""))):
            return True
    if _is_review_burnin_track(track_name):
        return True
    stripped = (text or "").strip()
    if _SCENE_ID_TEXT_RE.match(stripped):
        if x is not None and y is not None and float(x) >= 0.55 and float(y) >= 0.65:
            return True
    return False


def _count_words_and_numbers(text: str) -> tuple[int, int]:
    """Count readable words and numeric tokens (prices, metrics, counts)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return 0, 0
    tokens = [tok for tok in re.split(r"\s+", cleaned) if tok]
    word_count = 0
    num_count = 0
    for tok in tokens:
        if re.search(r"\d", tok):
            num_count += 1
        if re.search(r"[A-Za-z0-9]", tok):
            word_count += 1
    return word_count, num_count


def _infer_density_class(seg: dict[str, Any], overlapping_texts: Sequence[dict[str, Any]]) -> str:
    """Infer a clip's visual cognitive load class from explicit metadata or path/label."""
    explicit = str(seg.get("density") or seg.get("visual_density") or "").strip().lower()
    if explicit in ABSORPTION_DENSITY_CLASSES:
        return explicit

    ident = f"{seg.get('label', '')} {seg.get('path', '')} {seg.get('studio', '')}".lower()
    if any(
        tok in ident
        for tok in (
            "prod_",
            "eco_",
            "pillar_",
            "studio_c",
            "studio_d",
            "studio_h",
            "live_",
            "website",
            "github",
            "a2ui",
            "pdf_",
            "router_swarm",
            "gambit_page",
        )
    ):
        return "live_ui_demo"

    if any(
        tok in ident
        for tok in (
            "roast_",
            "studio_a",
            "pricing",
            "invoice",
            "compare",
            "vs_",
            "lockin",
            "teardown",
            "algo_05",
            "algo_06",
            "ocr_scan",
        )
    ):
        return "data_comparison"

    if any(
        tok in ident
        for tok in (
            "type_",
            "studio_j",
            "title_",
            "art_04",
            "art_05",
            "art_06",
            "art_07",
            "art_08",
            "slate_",
            "statement",
        )
    ):
        return "center_statement"

    if overlapping_texts:
        return "center_statement"

    return "pure_motion"


def _required_absorption_seconds(
    density: str,
    *,
    word_count: int = 0,
    number_count: int = 0,
    min_pure_motion_s: float = 1.05,
) -> float:
    """Compute minimum human absorption time in seconds for a shot."""
    if density == "pure_motion":
        return float(min_pure_motion_s)
    if density == "center_statement":
        words = max(word_count, 3)
        req = 0.65 + (words / 2.8) + (number_count * 0.25) + 0.45
        return round(max(2.15, req), 3)
    if density == "data_comparison":
        words = max(word_count, 6)
        req = 1.20 + (words / 2.2) + (number_count * 0.35) + 0.60
        return round(max(4.0, req), 3)
    if density == "live_ui_demo":
        req = 1.80 + 2.50 + (word_count / 2.2)
        return round(max(4.3, req), 3)
    return float(min_pure_motion_s)


def _locate_draft_content_json(draft_path: Path) -> tuple[Path, Path]:
    """Return ``(draft_content_json_path, draft_root_dir)`` for a draft directory or file."""
    p = draft_path.resolve()
    if p.is_dir():
        root_dc = p / "draft_content.json"
        if root_dc.is_file():
            return root_dc, p
        timelines_proj = p / "Timelines" / "project.json"
        if timelines_proj.is_file():
            proj = json.loads(timelines_proj.read_text(encoding="utf-8-sig"))
            main_id = proj.get("main_timeline_id") if isinstance(proj, dict) else None
            if main_id and not SAFE_TIMELINE_ID_RE.match(str(main_id)):
                raise ValueError(f"Timelines/project.json main_timeline_id {main_id!r} is not a plain timeline id.")
            if main_id:
                tl_dc = p / "Timelines" / str(main_id) / "draft_content.json"
                if tl_dc.is_file():
                    return tl_dc, p
        raise FileNotFoundError(f"No draft_content.json found inside draft directory: {p}")

    if not p.is_file():
        raise FileNotFoundError(f"Readability input not found: {p}")

    # Handle Timelines/<uuid>/draft_content.json by resolving draft root two levels up
    if p.parent.parent.name.lower() == "timelines":
        return p, p.parent.parent.parent
    return p, p.parent


def _parse_capcut_text_content(raw_content: Any) -> str:
    if isinstance(raw_content, dict):
        return str(raw_content.get("text", ""))
    if not isinstance(raw_content, str):
        return ""
    text = raw_content.strip()
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict) and "text" in parsed:
                return str(parsed.get("text", ""))
        except Exception:
            pass
    return raw_content


def _probe_default_duration_us(path: Path, src_start_us: int, speed: float) -> int:
    """Timeline duration for a clip that omits duration_s (matches compile_draft)."""
    from .draft import probe_media

    try:
        probe = probe_media(path)
    except (OSError, ValueError, RuntimeError):
        return 0
    if probe.get("kind") == "photo":
        return 3_000_000
    return max(0, int(round((int(probe.get("duration_us", 0)) - int(src_start_us)) / (speed or 1.0))))


MEDIA_SOURCE_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | frozenset(
    {".wav", ".mp3", ".aac", ".m4a", ".flac", ".ogg", ".opus"}
)


def _reject_media_source(p: Path) -> None:
    if p.suffix.lower() in MEDIA_SOURCE_EXTENSIONS:
        raise ValueError(
            f"{p.name} is a media file. Pass a CapCut draft folder, draft_content.json, or timeline_spec.json."
        )


def extract_timeline_model(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """Normalize either a ``timeline_spec.json`` or CapCut draft into a unified model."""
    base_dir: Path | None = None
    if isinstance(source, dict):
        data = source
    else:
        p = Path(source)
        _reject_media_source(p)
        if p.is_dir():
            dc_path, base_dir = _locate_draft_content_json(p)
            data = json.loads(dc_path.read_text(encoding="utf-8-sig"))
        else:
            if not p.is_file():
                raise FileNotFoundError(f"Timeline or draft source not found: {p}")
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict) and "tracks" in data and "materials" in data:
                _, base_dir = _locate_draft_content_json(p)
            else:
                base_dir = p.resolve().parent

    if not isinstance(data, dict):
        raise ValueError("Source must be a JSON object (timeline_spec or CapCut draft_content).")

    # Case 1: CapCut Desktop draft_content.json
    if "tracks" in data and "materials" in data:
        materials = data.get("materials") or {}
        videos_by_id = {
            str(m.get("id", "")): m for m in (materials.get("videos") or []) if isinstance(m, dict)
        }
        images_by_id = {
            str(m.get("id", "")): m for m in (materials.get("images") or []) if isinstance(m, dict)
        }
        texts_by_id = {
            str(m.get("id", "")): m for m in (materials.get("texts") or []) if isinstance(m, dict)
        }

        tracks = data.get("tracks") or []
        video_tracks = [t for t in tracks if isinstance(t, dict) and t.get("type") == "video"]
        # Prefer primary main track (flag == 0) if it has segments, else first non-empty visible video track
        chosen_video_tracks = [
            t for t in video_tracks if int(t.get("flag", 0)) == 0 and len(t.get("segments") or []) > 0
        ]
        if not chosen_video_tracks:
            chosen_video_tracks = [
                t for t in video_tracks if not (int(t.get("attribute", 0)) & 2) and len(t.get("segments") or []) > 0
            ]

        video_segments: list[dict[str, Any]] = []
        raw_video_segs: list[dict[str, Any]] = []
        for tr in chosen_video_tracks:
            if int(tr.get("attribute", 0)) & 2:
                continue
            for seg in tr.get("segments") or []:
                if seg.get("visible") is False:
                    continue
                raw_video_segs.append(seg)

        raw_video_segs.sort(key=lambda s: int((s.get("target_timerange") or {}).get("start", 0)))

        for idx, seg in enumerate(raw_video_segs, start=1):
            t_range = seg.get("target_timerange") or {}
            s_range = seg.get("source_timerange") or {}
            start_us = int(t_range.get("start", 0))
            dur_us = int(t_range.get("duration", 0))
            src_start_us = int(s_range.get("start", 0))
            src_dur_us = int(s_range.get("duration", dur_us))
            mat_id = str(seg.get("material_id", ""))
            mat = videos_by_id.get(mat_id) or images_by_id.get(mat_id) or {}
            raw_path = str(mat.get("path", ""))
            try:
                resolved = resolve_draft_media_path(raw_path, base_dir)
            except ValueError:
                raw_path, resolved = "", Path("")
            mat_name = str(mat.get("material_name") or (resolved.stem if str(resolved) else f"shot_{idx}"))
            clip_stem = resolved.stem if str(resolved) else Path(mat_name).stem
            video_segments.append(
                {
                    "index": idx,
                    "scene_id": f"S{idx:02d}",
                    "label": mat_name,
                    "clip_name": clip_stem,
                    "path": str(resolved) if raw_path else "",
                    "raw_path": raw_path,
                    "start_us": start_us,
                    "end_us": start_us + dur_us,
                    "duration_us": dur_us,
                    "src_start_us": src_start_us,
                    "src_duration_us": src_dur_us,
                    "speed": float(seg.get("speed", 1.0) or 1.0),
                    "studio": "",
                    "density": "",
                    "onscreen_text": "",
                    "word_count": None,
                    "number_count": None,
                }
            )

        cues: list[dict[str, Any]] = []
        ignored_review_cues = 0
        cue_counter = 0
        for tr in tracks:
            if not isinstance(tr, dict) or tr.get("type") != "text":
                continue
            track_name = str(tr.get("name", ""))
            track_hidden = bool(int(tr.get("attribute", 0)) & 2)
            if track_hidden or _is_review_burnin_track(track_name):
                ignored_review_cues += len(tr.get("segments") or [])
                continue
            for seg in tr.get("segments") or []:
                if seg.get("visible") is False:
                    ignored_review_cues += 1
                    continue
                mat = texts_by_id.get(str(seg.get("material_id", ""))) or {}
                text_str = _parse_capcut_text_content(mat.get("content", ""))
                transform = (seg.get("clip") or {}).get("transform") or {}
                x_val = transform.get("x")
                y_val = transform.get("y")
                if _is_review_burnin_cue(text_str, track_name=track_name, x=x_val, y=y_val):
                    ignored_review_cues += 1
                    continue
                t_range = seg.get("target_timerange") or {}
                t_start = int(t_range.get("start", 0))
                t_dur = int(t_range.get("duration", 0))
                cue_counter += 1
                style = "lower_third" if (y_val is not None and float(y_val) < -0.50) else "center_statement"
                cues.append(
                    {
                        "cue_id": str(seg.get("id") or f"text_{cue_counter}"),
                        "text": text_str,
                        "start_us": t_start,
                        "duration_us": t_dur,
                        "style": style,
                        "x": float(x_val) if x_val is not None else 0.0,
                        "y": float(y_val) if y_val is not None else 0.0,
                        "track_name": track_name,
                    }
                )

        project_name = str(data.get("name") or (base_dir.name if base_dir else "CapCut Draft"))
        return {
            "source_type": "capcut_draft",
            "project": project_name,
            "base_dir": base_dir,
            "beat_map_path": None,
            "video_segments": video_segments,
            "text_cues": cues,
            "ignored_review_cue_count": ignored_review_cues,
        }

    # Case 2: timeline_spec.json format (legacy per-kind keys or explicit tracks)
    from .draft import STATEMENT_TRACK_NAME, _plan_tracks

    plan = _plan_tracks(data)
    raw_videos: list[Any] = []
    raw_texts: list[tuple[Any, str]] = []
    for tp in plan:
        if tp["hidden"]:
            continue
        if tp["kind"] == "main" and not raw_videos:
            raw_videos = list(tp["clips"])
        elif tp["kind"] == "text":
            if _is_review_burnin_track(tp["name"]):
                continue
            raw_texts.extend((raw_t, tp["name"]) for raw_t in tp["clips"])
    video_segments = []
    statement_cues: list[dict[str, Any]] = []
    cursor_us = 0
    for idx, raw_v in enumerate(raw_videos, start=1):
        if not isinstance(raw_v, dict):
            continue
        raw_path = str(raw_v.get("path", ""))
        try:
            resolved = resolve_draft_media_path(raw_path, base_dir) if raw_path else Path("")
        except ValueError:
            raw_path, resolved = "", Path("")
        speed = float(raw_v.get("speed", 1.0) or 1.0)
        src_start_us = _to_us(raw_v, "source_start_us", "source_start_s", default=0)
        if raw_v.get("trim_in_ms") is not None:
            src_start_us = int(round(float(raw_v["trim_in_ms"]) * 1000.0))
        if raw_v.get("trim_in_s") is not None:
            src_start_us = int(round(float(raw_v["trim_in_s"]) * US_PER_SEC))
        has_duration = any(
            raw_v.get(k) is not None
            for k in ("target_duration_us", "target_duration_s", "duration_us", "duration_s")
        )
        start_us = _to_us(
            raw_v,
            "target_start_us" if "target_start_us" in raw_v else "start_us",
            "target_start_s" if "target_start_s" in raw_v else "start_s",
            default=cursor_us,
        )
        dur_us = _to_us(
            raw_v,
            "target_duration_us" if "target_duration_us" in raw_v else "duration_us",
            "target_duration_s" if "target_duration_s" in raw_v else "duration_s",
            default=0,
        )
        if not has_duration and raw_v.get("source_duration_us") is None and raw_v.get("source_duration_s") is None:
            dur_us = _probe_default_duration_us(resolved, src_start_us, speed) if raw_path else 0
        src_dur_us = _to_us(
            raw_v, "source_duration_us", "source_duration_s", default=int(round(dur_us * speed))
        )
        if not has_duration and dur_us == 0 and src_dur_us > 0:
            dur_us = int(round(src_dur_us / speed))
        end_us = start_us + dur_us
        cursor_us = max(cursor_us, end_us)

        statement = raw_v.get("statement")
        if statement:
            sraw = statement if isinstance(statement, dict) else {"text": str(statement)}
            if str(sraw.get("text", "")).strip():
                statement_cues.append(
                    {
                        "cue_id": f"statement_S{idx:02d}",
                        "text": str(sraw.get("text", "")),
                        "start_us": start_us,
                        "duration_us": dur_us,
                        "style": "center_statement",
                        "x": float(sraw.get("x", 0.0) or 0.0),
                        "y": float(sraw["y"]) if sraw.get("y") is not None else 0.0,
                        "track_name": STATEMENT_TRACK_NAME,
                    }
                )

        label = str(raw_v.get("label") or (resolved.stem if raw_path else f"shot_{idx}"))
        clip_name = resolved.stem if raw_path else label
        video_segments.append(
            {
                "index": idx,
                "scene_id": str(raw_v.get("scene_id") or f"S{idx:02d}"),
                "label": label,
                "clip_name": clip_name,
                "path": str(resolved) if raw_path else "",
                "raw_path": raw_path,
                "start_us": start_us,
                "end_us": end_us,
                "duration_us": dur_us,
                "src_start_us": src_start_us,
                "src_duration_us": src_dur_us,
                "speed": speed,
                "studio": str(raw_v.get("studio", "")).upper(),
                "density": str(raw_v.get("density") or raw_v.get("visual_density") or ""),
                "onscreen_text": str(raw_v.get("onscreen_text", "")),
                "word_count": raw_v.get("word_count"),
                "number_count": raw_v.get("number_count"),
            }
        )

    cues = []
    ignored_review_cues = 0
    for idx, (raw_t, plan_track_name) in enumerate(raw_texts, start=1):
        if not isinstance(raw_t, dict):
            continue
        text_str = str(raw_t.get("text", ""))
        track_name = str(raw_t.get("track_name", "") or plan_track_name)
        x_val = raw_t.get("x")
        y_val = raw_t.get("y")
        if _is_review_burnin_cue(text_str, track_name=track_name, x=x_val, y=y_val, meta=raw_t):
            ignored_review_cues += 1
            continue
        t_start = _to_us(
            raw_t,
            "target_start_us" if "target_start_us" in raw_t else "start_us",
            "target_start_s" if "target_start_s" in raw_t else "start_s",
            default=0,
        )
        if any(k in raw_t for k in ("target_duration_us", "target_duration_s", "duration_us", "duration_s")):
            t_dur = _to_us(
                raw_t,
                "target_duration_us" if "target_duration_us" in raw_t else "duration_us",
                "target_duration_s" if "target_duration_s" in raw_t else "duration_s",
                default=0,
            )
        elif any(k in raw_t for k in ("target_end_us", "target_end_s", "end_us", "end_s")):
            t_end = _to_us(
                raw_t,
                "target_end_us" if "target_end_us" in raw_t else "end_us",
                "target_end_s" if "target_end_s" in raw_t else "end_s",
                default=t_start,
            )
            t_dur = max(0, t_end - t_start)
        else:
            t_dur = 0

        style = str(raw_t.get("style", "")).strip().lower()
        if not style:
            style = "lower_third" if (y_val is not None and float(y_val) < -0.50) else "center_statement"
        cues.append(
            {
                "cue_id": str(raw_t.get("id") or raw_t.get("cue_id") or f"text_{idx}"),
                "text": text_str,
                "start_us": t_start,
                "duration_us": t_dur,
                "style": style,
                "x": float(x_val) if x_val is not None else 0.0,
                "y": float(y_val) if y_val is not None else None,
                "track_name": track_name,
            }
        )

    cues.extend(statement_cues)
    cues.sort(key=lambda c: (int(c["start_us"]), str(c["cue_id"])))
    return {
        "source_type": "timeline_spec",
        "project": str(data.get("name") or "Timeline"),
        "base_dir": base_dir,
        "beat_map_path": data.get("beat_map_path"),
        "video_segments": video_segments,
        "text_cues": cues,
        "ignored_review_cue_count": ignored_review_cues,
    }


def probe_clip_temporal_dynamics(
    media_path: str | Path,
    src_start_s: float,
    duration_s: float,
    *,
    speed: float = 1.0,
    sample_count: int = 10,
    width: int = 160,
    height: int = 90,
    settle_mad_threshold: float = 0.6,
    static_mad_threshold: float = 0.12,
    content_complete_frac: float = 0.85,
) -> dict[str, Any]:
    """Measure reveal and static hold for ``duration_s`` of timeline time.

    ``speed`` is the clip playback speed: the probe reads ``duration_s * speed`` seconds of
    source starting at ``src_start_s`` and reports ``reveal_complete_s``,
    ``trailing_static_s`` and ``timestamps_s`` back in timeline seconds.
    """
    spd = float(speed or 1.0)
    if spd <= 0:
        spd = 1.0
    result = _probe_source_window(
        media_path, src_start_s, max(0.0, float(duration_s)) * spd,
        sample_count=sample_count, width=width, height=height,
        settle_mad_threshold=settle_mad_threshold, static_mad_threshold=static_mad_threshold,
        content_complete_frac=content_complete_frac,
    )
    if spd != 1.0 and result.get("probed") and not result.get("is_static_image"):
        result["reveal_complete_s"] = round(float(result.get("reveal_complete_s", 0.0)) / spd, 3)
        result["trailing_static_s"] = round(float(result.get("trailing_static_s", 0.0)) / spd, 3)
        result["timestamps_s"] = [round(float(t) / spd, 3) for t in result.get("timestamps_s", [])]
    elif spd != 1.0 and result.get("is_static_image"):
        result["trailing_static_s"] = round(max(0.0, float(duration_s)), 3)
    result["speed"] = spd
    return result


def _probe_source_window(
    media_path: str | Path,
    src_start_s: float,
    duration_s: float,
    *,
    sample_count: int = 10,
    width: int = 160,
    height: int = 90,
    settle_mad_threshold: float = 0.6,
    static_mad_threshold: float = 0.12,
    content_complete_frac: float = 0.85,
) -> dict[str, Any]:
    """Sample lightweight grayscale frames via ffmpeg to measure reveal and static hold.

    Returns dict with:
      - ``probed`` (bool)
      - ``is_static_image`` (bool)
      - ``sample_count`` (int)
      - ``timestamps_s`` (list[float])
      - ``frame_mads`` (list[float], length == sample_count - 1)
      - ``mean_mad`` (float)
      - ``max_mad`` (float)
      - ``reveal_complete_s`` (float)
      - ``trailing_static_s`` (float)
    """
    p = Path(media_path) if media_path else Path("")
    dur = max(0.0, float(duration_s))
    if not str(p) or not p.is_file() or dur <= 0.05:
        return {
            "probed": False,
            "is_static_image": False,
            "sample_count": 0,
            "timestamps_s": [],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": 0.0,
        }

    if p.suffix.lower() in IMAGE_EXTENSIONS:
        return {
            "probed": True,
            "is_static_image": True,
            "sample_count": 1,
            "timestamps_s": [0.0],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": round(dur, 3),
        }

    n_samples = max(4, min(20, int(sample_count)))
    # Choose fps so ffmpeg emits ~n_samples evenly across [0, dur] including near end
    fps_val = max(0.25, float(n_samples - 1) / max(dur, 0.2))
    vf = f"fps=fps={fps_val:.6f}:start_time=0,scale={width}:{height}:flags=bilinear,format=gray"
    try:
        import numpy as np
    except ImportError:
        return {
            "probed": False,
            "is_static_image": False,
            "sample_count": 0,
            "timestamps_s": [],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": 0.0,
            "error": "numpy is not installed (pip install legends-capcut[vision])",
        }

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-ss",
        f"{max(0.0, float(src_start_s)):.3f}",
        "-t",
        f"{dur:.3f}",
        "-i",
        str(p),
        "-vf",
        vf,
        "-frames:v",
        str(n_samples + 2),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            shell=False,
            timeout=30,
        )
    except Exception:
        return {
            "probed": False,
            "is_static_image": False,
            "sample_count": 0,
            "timestamps_s": [],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": 0.0,
        }

    frame_bytes = width * height
    raw = proc.stdout or b""
    actual_frames = len(raw) // frame_bytes
    if proc.returncode != 0 or actual_frames < 2:
        return {
            "probed": False,
            "is_static_image": False,
            "sample_count": actual_frames,
            "timestamps_s": [],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": 0.0,
        }

    buf = np.frombuffer(raw[: actual_frames * frame_bytes], dtype=np.uint8)
    frames = buf.reshape((actual_frames, height, width)).astype(np.float32)

    if actual_frames > 1:
        timestamps = [round(min(dur, i / fps_val), 3) for i in range(actual_frames)]
        # Ensure final sample timestamp does not exceed duration
        timestamps[-1] = min(round(dur, 3), timestamps[-1])
    else:
        timestamps = [0.0]

    mads: list[float] = []
    for i in range(1, actual_frames):
        diff = float(np.mean(np.abs(frames[i] - frames[i - 1])))
        mads.append(round(diff, 4))

    mean_mad = round(sum(mads) / len(mads), 4) if mads else 0.0
    max_mad = round(max(mads), 4) if mads else 0.0

    # 1. Measure reveal_complete_s
    final_frame = frames[-1]
    initial_frame = frames[0]
    total_change = float(np.mean(np.abs(final_frame - initial_frame)))

    if total_change < settle_mad_threshold and max_mad < settle_mad_threshold:
        reveal_complete_s = 0.0
    else:
        dists = [float(np.mean(np.abs(frames[i] - final_frame))) for i in range(actual_frames)]
        baseline = max(dists[0], max(dists), 1e-6)
        completions = [1.0 - (d / baseline) for d in dists]

        # First frame where completion >= 85% and stays >= 85% through the end
        content_idx = actual_frames - 1
        for i in range(actual_frames):
            if all(completions[j] >= content_complete_frac for j in range(i, actual_frames)):
                content_idx = i
                break
        t_content = timestamps[content_idx]

        # Last active frame index where MAD >= settle_mad_threshold
        active_indices = [i + 1 for i, m in enumerate(mads) if m >= settle_mad_threshold]
        t_settle = timestamps[active_indices[-1]] if active_indices else 0.0
        active_ratio = len(active_indices) / float(len(mads)) if mads else 0.0

        # Continuous background motion (>= 70% intervals active): trust 85% visual content completion.
        # Discrete / staggered / late reveal (< 70% intervals active): wait for both content AND settle.
        if active_ratio >= 0.70:
            reveal_complete_s = t_content
        else:
            reveal_complete_s = max(t_content, t_settle)

    # 2. Measure trailing_static_s (consecutive frozen tail frames with MAD < static_mad_threshold)
    frozen_tail_intervals = 0
    for m in reversed(mads):
        if m < static_mad_threshold:
            frozen_tail_intervals += 1
        else:
            break

    if frozen_tail_intervals == 0:
        trailing_static_s = 0.0
    elif frozen_tail_intervals >= len(mads):
        trailing_static_s = round(dur, 3)
    else:
        freeze_start_idx = (actual_frames - 1) - frozen_tail_intervals
        trailing_static_s = round(max(0.0, dur - timestamps[freeze_start_idx]), 3)

    return {
        "probed": True,
        "is_static_image": False,
        "sample_count": actual_frames,
        "timestamps_s": timestamps,
        "frame_mads": mads,
        "mean_mad": mean_mad,
        "max_mad": max_mad,
        "reveal_complete_s": round(min(dur, max(0.0, reveal_complete_s)), 3),
        "trailing_static_s": trailing_static_s,
    }


def audit_readability(
    source: str | Path | dict[str, Any],
    *,
    min_ratio: float = 1.0,
    gold_ratio: float = 1.25,
    forbid_bottom_subtitles: bool = True,
    forbid_text_over_ui: bool = True,
    min_avg_shot_s: float = 3.5,
    max_statement_words: int = 10,
    probe_reveal: bool = True,
    max_static_overstay_s: float = 3.5,
) -> dict[str, Any]:
    """Audit reveal-aware human reading time, typography laws, and dead overstay.

    Accepts either a ``timeline_spec.json`` (path or dict) or a CapCut Desktop
    draft directory / ``draft_content.json``. Automatically ignores Track 3
    ``SCENE IDs (HIDE BEFORE EXPORT)`` review burn-in cues.
    """
    model = extract_timeline_model(source)
    video_segments = model["video_segments"]
    cues = model["text_cues"]

    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    shot_reports: list[dict[str, Any]] = []

    def _fail(target_id: str, code: str, message: str, **extra: Any) -> None:
        entry = {"id": target_id, "code": code, "message": message}
        entry.update(extra)
        violations.append(entry)

    def _warn(target_id: str, code: str, message: str, **extra: Any) -> None:
        entry = {"id": target_id, "code": code, "message": message}
        entry.update(extra)
        warnings.append(entry)

    # 1. Audit text cues
    for cue in cues:
        cid = str(cue.get("cue_id", "text"))
        style = str(cue.get("style", "lower_third")).strip().lower()
        y_val = cue.get("y")
        text = str(cue.get("text", "")).strip()
        w_cnt, n_cnt = _count_words_and_numbers(text)

        if forbid_bottom_subtitles and (
            style == "lower_third" or (y_val is not None and float(y_val) < -0.50)
        ):
            _fail(
                cid,
                "BOTTOM_SUBTITLE_FORBIDDEN",
                (
                    f"Bottom subtitle '{style}' (y={y_val}) is forbidden on non-voiced films; "
                    "use front-and-center statements or clean visual proof."
                ),
                text=text,
            )

        if w_cnt > max_statement_words:
            _fail(
                cid,
                "STATEMENT_TOO_WORDY",
                (
                    f"On-screen text has {w_cnt} words "
                    f"(max {max_statement_words} for crisp front-and-center readability)."
                ),
                text=text,
            )

        c_dur_s = int(cue.get("duration_us", 0)) / float(US_PER_SEC)
        if c_dur_s > 0:
            req_s = _required_absorption_seconds(
                "center_statement", word_count=w_cnt, number_count=n_cnt
            )
            ratio = round(c_dur_s / req_s, 3) if req_s > 0 else 9.99
            if ratio + 1e-6 < min_ratio:
                _fail(
                    cid,
                    "UNREADABLE_TEXT_FLASH",
                    (
                        f"Text cue lasts {c_dur_s:.2f}s vs required {req_s:.2f}s "
                        f"(ratio {ratio:.2f} < {min_ratio:.2f})."
                    ),
                    text=text,
                    actual_s=round(c_dur_s, 3),
                    required_s=req_s,
                    absorption_ratio=ratio,
                )

    # 2. Audit every video segment
    total_dur_s = 0.0
    ratios: list[float] = []
    post_reveal_ratios: list[float] = []
    density_counts: dict[str, int] = {k: 0 for k in sorted(ABSORPTION_DENSITY_CLASSES)}

    for seg in video_segments:
        idx = int(seg["index"])
        scene_id = str(seg["scene_id"])
        seg_id = str(seg.get("label") or scene_id)
        start_us = int(seg["start_us"])
        end_us = int(seg["end_us"])
        dur_s = int(seg["duration_us"]) / float(US_PER_SEC)
        src_start_s = int(seg.get("src_start_us", 0)) / float(US_PER_SEC)
        total_dur_s += dur_s

        overlapping = [
            c
            for c in cues
            if int(c.get("duration_us", 0)) > 0
            and int(c.get("start_us", 0)) < end_us
            and (int(c.get("start_us", 0)) + int(c.get("duration_us", 0))) > start_us
        ]

        density = _infer_density_class(seg, overlapping)
        density_counts[density] = density_counts.get(density, 0) + 1

        onscreen_copy = str(seg.get("onscreen_text", ""))
        w_cnt, n_cnt = _count_words_and_numbers(onscreen_copy)
        if seg.get("word_count") is not None:
            w_cnt = int(seg["word_count"])
        if seg.get("number_count") is not None:
            n_cnt = int(seg["number_count"])

        for ov in overlapping:
            ow, on = _count_words_and_numbers(str(ov.get("text", "")))
            w_cnt += ow
            n_cnt += on

        shot_codes: list[str] = []

        if forbid_text_over_ui and overlapping and density in {"live_ui_demo", "data_comparison"}:
            shot_codes.append("TEXT_OVER_BUSY_UI")
            _fail(
                seg_id,
                "TEXT_OVER_BUSY_UI",
                (
                    f"Text cue stacked over {density} clip '{seg_id}'; "
                    "alternate clean visual proof with dedicated center statements."
                ),
                scene_id=scene_id,
                overlapping_cues=[str(ov.get("cue_id", "")) for ov in overlapping],
            )

        req_s = _required_absorption_seconds(density, word_count=w_cnt, number_count=n_cnt)
        ratio = round(dur_s / req_s, 3) if req_s > 0 else 9.99
        ratios.append(ratio)

        # Temporal reveal + overstay probe
        probe = {
            "probed": False,
            "is_static_image": False,
            "sample_count": 0,
            "timestamps_s": [],
            "frame_mads": [],
            "mean_mad": 0.0,
            "max_mad": 0.0,
            "reveal_complete_s": 0.0,
            "trailing_static_s": 0.0,
        }
        media_path = str(seg.get("path", ""))
        if probe_reveal and media_path and Path(media_path).is_file():
            probe = probe_clip_temporal_dynamics(
                media_path, src_start_s, dur_s, speed=float(seg.get("speed", 1.0) or 1.0)
            )

        reveal_complete_s = float(probe["reveal_complete_s"])
        trailing_static_s = float(probe["trailing_static_s"])

        if density in {"center_statement", "data_comparison"} and probe["probed"] and not probe["is_static_image"]:
            effective_read_s = round(max(0.05, dur_s - reveal_complete_s), 3)
            post_reveal_ratio = round(effective_read_s / req_s, 3) if req_s > 0 else 9.99
        else:
            reveal_complete_s = 0.0
            effective_read_s = round(dur_s, 3)
            post_reveal_ratio = ratio
        post_reveal_ratios.append(post_reveal_ratio)

        status = "BREATHABLE"

        if ratio + 1e-6 < min_ratio:
            status = "FAIL"
            shot_codes.append("UNREADABLE_FLASH")
            _fail(
                seg_id,
                "UNREADABLE_FLASH",
                (
                    f"Shot '{seg_id}' ({density}, {w_cnt} words) is {dur_s:.2f}s vs required "
                    f"{req_s:.2f}s (absorption_ratio={ratio:.2f} < {min_ratio:.2f})."
                ),
                scene_id=scene_id,
                density=density,
                actual_s=round(dur_s, 3),
                required_s=req_s,
                absorption_ratio=ratio,
            )

        # Reveal-aware late reveal check
        if (
            probe_reveal
            and density in {"center_statement", "data_comparison"}
            and probe["probed"]
            and not probe["is_static_image"]
            and reveal_complete_s > 0.35 * dur_s
            and post_reveal_ratio + 1e-6 < min_ratio
        ):
            status = "FAIL"
            shot_codes.append("UNREADABLE_LATE_REVEAL")
            _fail(
                seg_id,
                "UNREADABLE_LATE_REVEAL",
                (
                    f"Shot '{seg_id}' ({density}) finishes visual reveal at {reveal_complete_s:.2f}s "
                    f"of {dur_s:.2f}s, leaving only {effective_read_s:.2f}s to read vs required "
                    f"{req_s:.2f}s (post_reveal_ratio={post_reveal_ratio:.2f} < {min_ratio:.2f})."
                ),
                scene_id=scene_id,
                density=density,
                actual_s=round(dur_s, 3),
                reveal_complete_s=reveal_complete_s,
                effective_read_s=effective_read_s,
                required_s=req_s,
                post_reveal_ratio=post_reveal_ratio,
            )

        # Overstay detection (dead-frozen tail)
        if probe_reveal and probe["probed"]:
            if density == "pure_motion" and trailing_static_s > max_static_overstay_s + 1e-6:
                status = "FAIL"
                shot_codes.append("DEAD_OVERSTAY")
                _fail(
                    seg_id,
                    "DEAD_OVERSTAY",
                    (
                        f"Pure-motion shot '{seg_id}' sits dead-frozen for {trailing_static_s:.2f}s "
                        f"(max {max_static_overstay_s:.2f}s)."
                    ),
                    scene_id=scene_id,
                    density=density,
                    actual_s=round(dur_s, 3),
                    trailing_static_s=trailing_static_s,
                    max_static_overstay_s=max_static_overstay_s,
                )
            elif (
                density != "pure_motion"
                and trailing_static_s > max_static_overstay_s + 1e-6
                and effective_read_s > (req_s + max_static_overstay_s)
            ):
                if status == "BREATHABLE":
                    status = "OVERSTAY"
                shot_codes.append("DEAD_OVERSTAY")
                _warn(
                    seg_id,
                    "DEAD_OVERSTAY",
                    (
                        f"Shot '{seg_id}' ({density}) lingers static for {trailing_static_s:.2f}s "
                        f"past reading completion (required {req_s:.2f}s, effective {effective_read_s:.2f}s)."
                    ),
                    scene_id=scene_id,
                    density=density,
                    actual_s=round(dur_s, 3),
                    trailing_static_s=trailing_static_s,
                    required_s=req_s,
                )

        if status == "BREATHABLE" and (post_reveal_ratio + 1e-6 < gold_ratio or ratio + 1e-6 < gold_ratio):
            status = "TIGHT"
            shot_codes.append("TIGHT_ABSORPTION")
            _warn(
                seg_id,
                "TIGHT_ABSORPTION",
                (
                    f"Shot '{seg_id}' ({density}) ratio={min(ratio, post_reveal_ratio):.2f} "
                    f"is tight (target >= {gold_ratio:.2f})."
                ),
                scene_id=scene_id,
                density=density,
                actual_s=round(dur_s, 3),
                required_s=req_s,
                absorption_ratio=ratio,
                post_reveal_ratio=post_reveal_ratio,
            )

        native_texts = [str(ov.get("text", "")) for ov in overlapping if str(ov.get("text", "")).strip()]
        shot_reports.append(
            {
                "index": idx,
                "scene_id": scene_id,
                "id": seg_id,
                "clip_name": str(seg.get("clip_name", seg_id)),
                "path": media_path,
                "start_s": round(start_us / float(US_PER_SEC), 3),
                "end_s": round(end_us / float(US_PER_SEC), 3),
                "src_start_s": round(src_start_s, 3),
                "density": density,
                "word_count": w_cnt,
                "number_count": n_cnt,
                "actual_s": round(dur_s, 3),
                "required_s": req_s,
                "absorption_ratio": ratio,
                "reveal_complete_s": reveal_complete_s,
                "effective_read_s": effective_read_s,
                "post_reveal_ratio": post_reveal_ratio,
                "trailing_static_s": trailing_static_s,
                "mean_mad": float(probe["mean_mad"]),
                "max_mad": float(probe["max_mad"]),
                "frame_mads": list(probe["frame_mads"]),
                "probed": bool(probe["probed"]),
                "status": status,
                "codes": shot_codes,
                "onscreen_text": onscreen_copy,
                "native_text": " / ".join(t.replace("\n", " ") for t in native_texts),
                "raw_native_texts": native_texts,
                "native_cues": overlapping,
            }
        )

    shot_count = len(video_segments)
    avg_shot_s = round(total_dur_s / shot_count, 3) if shot_count else 0.0
    if shot_count > 0 and avg_shot_s + 1e-6 < min_avg_shot_s:
        _warn(
            "timeline",
            "PACING_TOO_FRANTIC",
            (
                f"Average shot length {avg_shot_s:.2f}s across {shot_count} shots "
                f"is below calm target {min_avg_shot_s:.2f}s."
            ),
            avg_shot_s=avg_shot_s,
            shot_count=shot_count,
        )

    min_obs_ratio = round(min(ratios), 3) if ratios else 0.0
    mean_obs_ratio = round(sum(ratios) / len(ratios), 3) if ratios else 0.0
    min_post_ratio = round(min(post_reveal_ratios), 3) if post_reveal_ratios else 0.0

    return {
        "ok": len(violations) == 0,
        "project": model["project"],
        "source_type": model["source_type"],
        "shot_count": shot_count,
        "text_cue_count": len(cues),
        "ignored_review_cue_count": int(model["ignored_review_cue_count"]),
        "total_duration_s": round(total_dur_s, 3),
        "avg_shot_s": avg_shot_s,
        "min_absorption_ratio": min_obs_ratio,
        "mean_absorption_ratio": mean_obs_ratio,
        "min_post_reveal_ratio": min_post_ratio,
        "density_counts": density_counts,
        "violation_count": len(violations),
        "warning_count": len(warnings),
        "rules": {
            "min_ratio": min_ratio,
            "gold_ratio": gold_ratio,
            "forbid_bottom_subtitles": forbid_bottom_subtitles,
            "forbid_text_over_ui": forbid_text_over_ui,
            "min_avg_shot_s": min_avg_shot_s,
            "max_statement_words": max_statement_words,
            "probe_reveal": probe_reveal,
            "max_static_overstay_s": max_static_overstay_s,
        },
        "violations": violations,
        "warnings": warnings,
        "shots": shot_reports,
    }


__all__ = [
    "ABSORPTION_DENSITY_CLASSES",
    "IMAGE_EXTENSIONS",
    "US_PER_SEC",
    "VIDEO_EXTENSIONS",
    "audit_readability",
    "extract_timeline_model",
    "probe_clip_temporal_dynamics",
    "resolve_draft_media_path",
]
