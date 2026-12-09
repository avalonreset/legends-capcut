"""Bidirectional CapCut Desktop 9.2.8 draft engine.

Public entry points:

- ``compile_draft(timeline_spec, out_dir, ...)``: compile a timeline spec (dict or JSON
  path) into a complete CapCut Desktop project folder with every material bucket,
  ``Timelines/project.json`` plus ``Timelines/<id>/`` dual-sync, transitions, in/out/combo
  animations, full ``common_keyframes``, track mute/hide flags, center statements and a
  toggleable scene ID review track.
- ``inspect_draft(draft_dir)``: read any draft (generated or GUI-saved, root or
  ``Timelines/<id>/``) back into structured scenes ``S01..S##``, tracks with decoded
  ``attribute`` flags, texts, transitions, animations, keyframes, beat markers and
  broken references. Read-only, safe on protected drafts.
- ``validate_draft(draft_dir, ...)``: strict schema, reference, overlap, UTF-16 range,
  keyframe and ``Timelines`` parity validator.

All times on disk are integer microseconds. Writes are atomic (temp file plus
``os.replace``) and always mirror root ``draft_content.json`` (+ ``.bak``) to
``Timelines/<main_timeline_id>/draft_content.json`` (+ ``.bak``).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform as _platform
import re
import shutil
import struct
import subprocess
import tempfile
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Iterable, Sequence

US_PER_SEC = 1_000_000

CAPCUT_SCHEMA_VERSION = 360000
CAPCUT_NEW_VERSION = "183.0.0"
CAPCUT_APP_VERSION = "9.2.8"
CAPCUT_APP_ID = 359289

GENERATED_MARKER = ".legends_capcut_generated.json"
PROTECTED_DRAFT_NAMES = frozenset({"1030", "1027", "1019", "bleu dott"})
BURNIN_TRACK_NAME = "SCENE IDs (HIDE BEFORE EXPORT)"
STATEMENT_TRACK_NAME = "CENTER STATEMENTS"
PLACEHOLDER_RE = re.compile(r"^##_draftpath_placeholder_[^#]*_##[\\/](.+)$")
SAFE_TIMELINE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
ROOT_META_FILENAME = "root_meta_info.json"

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"})
AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".aac", ".m4a", ".flac", ".ogg", ".opus"})
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"})

# Track attribute bitmask (track.attribute mirrored to segment.track_attribute).
TRACK_ATTR_MUTED = 1
TRACK_ATTR_HIDDEN = 2

# Track flag roles observed in CapCut 9.2.8 drafts.
TRACK_FLAG_MAIN = 0
TRACK_FLAG_TEXT = 1
TRACK_FLAG_OVERLAY = 2

# Core keyframe property types (subset of the KFType* enum shipped in vecreator.dll).
KEYFRAME_PROPERTY_TYPES = frozenset(
    {
        "KFTypePositionX",
        "KFTypePositionY",
        "KFTypeScale",
        "KFTypeScaleX",
        "KFTypeScaleY",
        "KFTypeRotation",
        "KFTypeAlpha",
        "KFTypeGlobalAlpha",
        "KFTypeVolume",
        "KFTypeLastVolume",
        "KFTypeAudioPanning",
        "KFTypeCommonMaskPositionX",
        "KFTypeCommonMaskPositionY",
        "KFTypeCommonMaskSizeWidth",
        "KFTypeCommonMaskSizeHeight",
        "KFTypeCommonMaskRotation",
        "KFTypeCommonMaskFeather",
        "KFTypeCommonMaskExpansion",
        "KFTypeCommonMaskRoundCorner",
        "KFTypeChromaIntensity",
        "KFTypeChromaShadow",
        "KFTypeChromaEdgeSmooth",
        "KFTypeChromaSpill",
        "KFTypeBrightness",
        "KFTypeContrast",
        "KFTypeSaturation",
        "KFTypeTemperature",
        "KFTypeHue",
        "KFTypeSharpen",
        "KFTypeVignetting",
        "KFTypeLUT",
        "KFTypeFilter",
        "KFTypeColorCorrect",
        "KFTypeSmartColorAdjust",
        "KFTypePrimaryColorWheelIntensity",
        "KFTypeLogColorWheelIntensity",
    }
)

KEYFRAME_ALIASES = {
    "scale": "KFTypeScaleX",
    "scale_x": "KFTypeScaleX",
    "scale_y": "KFTypeScaleY",
    "x": "KFTypePositionX",
    "position_x": "KFTypePositionX",
    "y": "KFTypePositionY",
    "position_y": "KFTypePositionY",
    "rotation": "KFTypeRotation",
    "alpha": "KFTypeAlpha",
    "opacity": "KFTypeAlpha",
    "global_alpha": "KFTypeGlobalAlpha",
    "volume": "KFTypeVolume",
    "volume_db": "KFTypeVolume",
}

KEYFRAME_CURVES = frozenset({"Line", "FreeCurveInOut", "FreeCurveLine", "Ease"})


PRECISION_NOIR_PRESETS: dict[str, dict[str, Any]] = {
    "headline": {
        "color": "#FFFFFF",
        "font_size": 12.0,
        "bold": True,
        "alignment": 1,
        "has_shadow": True,
        "shadow_color": "#000000",
        "shadow_alpha": 0.85,
        "shadow_distance": 6.0,
        "border_color": "#08090C",
        "border_width": 0.08,
        "background_color": "",
        "background_alpha": 0.0,
        "x": 0.0,
        "y": 0.0,
    },
    "crimson_accent": {
        "color": "#E11D48",
        "font_size": 11.0,
        "bold": True,
        "alignment": 1,
        "has_shadow": True,
        "shadow_color": "#000000",
        "shadow_alpha": 0.9,
        "shadow_distance": 6.0,
        "border_color": "#08090C",
        "border_width": 0.08,
        "background_color": "",
        "background_alpha": 0.0,
        "x": 0.0,
        "y": -0.22,
    },
    "center_statement": {
        "color": "#FFFFFF",
        "font_size": 9.5,
        "bold": True,
        "alignment": 1,
        "has_shadow": False,
        "shadow_color": "",
        "shadow_alpha": 0.0,
        "shadow_distance": 0.0,
        "border_color": "#000000",
        "border_width": 0.05,
        "background_color": "",
        "background_alpha": 0.0,
        "x": 0.0,
        "y": 0.0,
    },
    "review_badge": {
        "color": "#FFD76A",
        "font_size": 4.8,
        "bold": True,
        "alignment": 1,
        "has_shadow": False,
        "shadow_color": "",
        "shadow_alpha": 0.0,
        "shadow_distance": 0.0,
        "border_color": "#000000",
        "border_width": 0.06,
        "background_color": "#000000",
        "background_alpha": 0.80,
        "x": 0.78,
        "y": 0.86,
        "line_max_width": 0.42,
    },
    "lower_third": {
        "color": "#FFFFFF",
        "font_size": 5.2,
        "bold": True,
        "alignment": 1,
        "has_shadow": False,
        "shadow_color": "",
        "shadow_alpha": 0.0,
        "shadow_distance": 0.0,
        "border_color": "#000000",
        "border_width": 0.04,
        "background_color": "",
        "background_alpha": 0.0,
        "x": 0.0,
        "y": -0.78,
    },
    "kicker": {
        "color": "#E11D48",
        "font_size": 6.5,
        "bold": True,
        "alignment": 1,
        "has_shadow": True,
        "shadow_color": "#000000",
        "shadow_alpha": 0.85,
        "shadow_distance": 4.0,
        "border_color": "",
        "border_width": 0.0,
        "background_color": "",
        "background_alpha": 0.0,
        "x": 0.0,
        "y": 0.24,
    },
}

# Exact 55 material buckets required by CapCut Desktop 9.2.8.3974
CAPCUT_928_MATERIAL_BUCKETS = (
    "flowers",
    "videos",
    "tail_leaders",
    "audios",
    "images",
    "texts",
    "effects",
    "stickers",
    "canvases",
    "transitions",
    "audio_effects",
    "audio_fades",
    "beats",
    "material_animations",
    "placeholders",
    "placeholder_infos",
    "speeds",
    "common_mask",
    "chromas",
    "text_templates",
    "realtime_denoises",
    "audio_pannings",
    "audio_pitch_shifts",
    "video_trackings",
    "hsl",
    "drafts",
    "color_curves",
    "hsl_curves",
    "primary_color_wheels",
    "log_color_wheels",
    "video_effects",
    "ai_text_effects",
    "audio_balances",
    "handwrites",
    "manual_deformations",
    "manual_beautys",
    "plugin_effects",
    "sound_channel_mappings",
    "green_screens",
    "shapes",
    "material_colors",
    "digital_humans",
    "digital_human_model_dressing",
    "smart_crops",
    "ai_translates",
    "audio_track_indexes",
    "loudnesses",
    "vocal_beautifys",
    "vocal_separations",
    "smart_relights",
    "time_marks",
    "multi_language_refs",
    "video_shadows",
    "video_strokes",
    "video_radius",
)


# ---------------------------------------------------------------------------
# Host paths (no hardcoded user names; everything derives from the environment)
# ---------------------------------------------------------------------------

def _local_app_data() -> Path:
    env = os.environ.get("LOCALAPPDATA")
    if env:
        return Path(env)
    return Path.home() / "AppData" / "Local"


def _windir() -> Path:
    return Path(os.environ.get("WINDIR", r"C:\Windows"))


def default_capcut_user_data() -> Path:
    env = os.environ.get("LEGENDS_CAPCUT_USER_DATA")
    if env:
        return Path(env)
    return _local_app_data() / "CapCut" / "User Data"


def default_capcut_app_dir() -> Path | None:
    """Return the newest installed ``CapCut\\Apps\\<version>`` folder, if any."""
    env = os.environ.get("LEGENDS_CAPCUT_APP_DIR")
    if env:
        return Path(env)
    apps = _local_app_data() / "CapCut" / "Apps"
    if not apps.is_dir():
        return None

    def _ver_key(p: Path) -> tuple[int, ...]:
        try:
            return tuple(int(x) for x in p.name.split("."))
        except ValueError:
            return (-1,)

    versions = [p for p in apps.iterdir() if p.is_dir() and re.match(r"^\d+(\.\d+)+$", p.name)]
    if not versions:
        return None
    return sorted(versions, key=_ver_key)[-1]


def default_root_meta_path(user_data: str | Path | None = None) -> Path:
    """Return ``root_meta_info.json`` under ``user_data`` (default: the resolved CapCut user data)."""
    base = Path(user_data) if user_data else default_capcut_user_data()
    return base / "Projects" / "com.lveditor.draft" / "root_meta_info.json"


def default_drafts_root(user_data: str | Path | None = None) -> Path:
    """Resolve the CapCut drafts folder: env override, then ``globalSetting``, then default.

    ``user_data`` selects which CapCut ``User Data`` folder supplies ``globalSetting`` and the
    default location; ``LEGENDS_CAPCUT_DRAFTS_ROOT`` still wins when set.
    """
    env = os.environ.get("LEGENDS_CAPCUT_DRAFTS_ROOT")
    if env:
        return Path(env)
    base = Path(user_data) if user_data else default_capcut_user_data()
    gs = base / "Config" / "globalSetting"
    if gs.is_file():
        try:
            for line in gs.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("currentCustomDraftPath="):
                    raw = line.split("=", 1)[1].strip().replace("\\\\", "\\")
                    if raw:
                        return Path(raw)
        except OSError:
            pass
    return base / "Projects" / "com.lveditor.draft"


def default_capcut_font_candidates() -> tuple[Path, ...]:
    local_app = _local_app_data()
    win_fonts = _windir() / "Fonts"
    candidates: list[Path] = []
    env_font = os.environ.get("LEGENDS_FONT_PATH")
    if env_font:
        candidates.append(Path(env_font))
    candidates.append(local_app / "Microsoft" / "Windows" / "Fonts" / "Legends-Bold.ttf")
    candidates.append(win_fonts / "Legends-Bold.ttf")
    app_dir = default_capcut_app_dir()
    if app_dir is not None:
        sys_fonts = app_dir / "Resources" / "Font" / "SystemFont"
        candidates.extend([sys_fonts / "CapCutSansText-Bold.otf", sys_fonts / "en.ttf"])
    candidates.extend(
        [
            win_fonts / "Montserrat-Black.ttf",
            win_fonts / "Montserrat-Bold.ttf",
            win_fonts / "Roboto-Bold.ttf",
            win_fonts / "arialbd.ttf",
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ]
    )
    return tuple(candidates)


def _capcut_uuid() -> str:
    return str(uuid.uuid4()).upper()


def _fwd_path(p: str | Path) -> str:
    return str(Path(p).resolve()).replace("\\", "/")


def _to_us(
    item: dict[str, Any],
    us_key: str,
    s_key: str,
    ms_key: str | None = None,
    default: int | None = None,
) -> int:
    if us_key in item and item[us_key] is not None:
        return int(round(float(item[us_key])))
    if s_key in item and item[s_key] is not None:
        return int(round(float(item[s_key]) * US_PER_SEC))
    if ms_key and ms_key in item and item[ms_key] is not None:
        return int(round(float(item[ms_key]) * 1000.0))
    if default is not None:
        return int(default)
    raise ValueError(f"Missing time field ({us_key} / {s_key}) in item: {item}")


def _hex_to_rgb01(hex_color: str) -> list[float]:
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return [1.0, 1.0, 1.0]
    return [
        round(int(h[0:2], 16) / 255.0, 6),
        round(int(h[2:4], 16) / 255.0, 6),
        round(int(h[4:6], 16) / 255.0, 6),
    ]


def _pick_font(explicit: str | Path | None = None) -> str:
    """Return the first existing font (explicit first), or "" so CapCut uses its default."""
    if explicit:
        p = Path(explicit)
        if p.is_file():
            return _fwd_path(p)
    for c in default_capcut_font_candidates():
        if c.is_file():
            return _fwd_path(c)
    return ""


def utf16_len(text: str) -> int:
    """CapCut text style ranges count UTF-16 code units (not bytes, not code points)."""
    return len(text.encode("utf-16-le")) // 2


def db_to_linear(db: float) -> float:
    return float(10.0 ** (float(db) / 20.0))


def linear_to_db(value: float) -> float:
    return float(20.0 * math.log10(max(float(value), 1e-9)))


# ---------------------------------------------------------------------------
# Media probing: ffprobe when present, stdlib header parsing otherwise
# ---------------------------------------------------------------------------

def _stdlib_image_size(p: Path) -> tuple[int, int]:
    raw = p.read_bytes()[:65536]
    if raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        w, h = struct.unpack(">II", raw[16:24])
        return int(w), int(h)
    if raw[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                i += 1
                continue
            marker = raw[i + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                h, w = struct.unpack(">HH", raw[i + 5 : i + 9])
                return int(w), int(h)
            seg_len = struct.unpack(">H", raw[i + 2 : i + 4])[0]
            i += 2 + seg_len
    if raw[:2] == b"BM":
        w, h = struct.unpack("<ii", raw[18:26])
        return int(w), abs(int(h))
    return 0, 0


def probe_media(path: str | Path, hints: dict[str, Any] | None = None) -> dict[str, Any]:
    """Probe dimensions, duration_us, fps and audio presence.

    Uses ``ffprobe`` (argv list, ``shell=False``) when on PATH. Without ffprobe it falls
    back to stdlib parsing for PNG/JPEG/BMP images and PCM WAV audio. ``hints`` (clip
    keys ``width``, ``height``, ``media_duration_s``, ``has_audio``) override or fill
    gaps, which keeps hermetic tests and offline builds deterministic.
    """
    p = Path(path).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Media file not found: {p}")
    hints = hints or {}
    ext = p.suffix.lower()
    is_image = ext in IMAGE_EXTENSIONS
    is_audio_only = ext in AUDIO_EXTENSIONS
    width = height = 0
    dur_sec = 0.0
    fps = 0.0
    has_audio = False
    has_video = not is_audio_only

    ffprobe = shutil.which("ffprobe")
    probed = False
    if ffprobe:
        try:
            proc = subprocess.run(
                [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(p)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=True,
                timeout=60,
            )
            info = json.loads(proc.stdout or "{}")
            streams = info.get("streams", [])
            fmt = info.get("format", {})
            v_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
            a_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
            width = int(v_stream.get("width", 0)) if v_stream else 0
            height = int(v_stream.get("height", 0)) if v_stream else 0
            for src in (fmt, v_stream or {}, a_stream or {}):
                if src.get("duration") not in (None, "N/A"):
                    dur_sec = float(src["duration"])
                    break
            if v_stream and not is_image:
                r_rate = v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/1"
                if "/" in str(r_rate):
                    num, den = str(r_rate).split("/", 1)
                    if float(den) > 0:
                        fps = float(num) / float(den)
            has_audio = a_stream is not None
            has_video = v_stream is not None
            probed = True
        except (subprocess.SubprocessError, ValueError, OSError):
            probed = False

    if not probed:
        if is_image:
            width, height = _stdlib_image_size(p)
        elif ext == ".wav":
            try:
                with wave.open(str(p), "rb") as wf:
                    dur_sec = wf.getnframes() / float(wf.getframerate() or 1)
                has_audio = True
            except (wave.Error, EOFError):
                pass

    width = int(hints.get("width", width) or width)
    height = int(hints.get("height", height) or height)
    if hints.get("media_duration_s") is not None:
        dur_sec = float(hints["media_duration_s"])
    if "has_audio" in hints:
        has_audio = bool(hints["has_audio"])

    if is_image:
        kind = "photo"
        duration_us = 10_800_000_000
    elif is_audio_only or (has_audio and not has_video):
        kind = "audio"
        duration_us = max(1, int(round(dur_sec * US_PER_SEC)))
    else:
        kind = "video"
        duration_us = max(1, int(round(dur_sec * US_PER_SEC)))
    if kind != "photo" and dur_sec <= 0:
        raise ValueError(
            f"Could not determine media duration for {p}; install ffprobe or pass media_duration_s."
        )
    return {
        "path": str(p),
        "kind": kind,
        "width": width,
        "height": height,
        "duration_us": duration_us,
        "has_audio": has_audio,
        "fps": round(fps, 3),
        "size_bytes": p.stat().st_size,
    }


# ---------------------------------------------------------------------------
# CapCut 9.2.8 material factories
# ---------------------------------------------------------------------------

def _compute_cover_scale(src_w: int, src_h: int, canvas_w: int, canvas_h: int) -> float:
    if src_w <= 0 or src_h <= 0 or canvas_w <= 0 or canvas_h <= 0:
        return 1.0
    src_ar = src_w / src_h
    canvas_ar = canvas_w / canvas_h
    if abs(src_ar - canvas_ar) < 0.005:
        return 1.0
    return round(max(src_ar / canvas_ar, canvas_ar / src_ar), 4)


def _make_empty_materials() -> dict[str, list[Any]]:
    return {k: [] for k in CAPCUT_928_MATERIAL_BUCKETS}


def _make_platform_block() -> dict[str, Any]:
    return {
        "os": "windows",
        "os_version": (_platform.version() if _platform.system() == "Windows" else "10.0.26200"),
        "app_id": CAPCUT_APP_ID,
        "app_version": CAPCUT_APP_VERSION,
        "app_source": "cc",
        "device_id": uuid.uuid4().hex,
        "hard_disk_id": "",
        "mac_address": "",
    }


def _make_base_draft_content(
    draft_uuid: str,
    name: str,
    width: int,
    height: int,
    fps: float,
    ratio: str,
) -> dict[str, Any]:
    return {
        "id": draft_uuid,
        "version": CAPCUT_SCHEMA_VERSION,
        "new_version": CAPCUT_NEW_VERSION,
        "name": name,
        "duration": 0,
        "create_time": 0,
        "update_time": 0,
        "fps": float(fps),
        "is_drop_frame_timecode": False,
        "color_space": 0,
        "config": {
            "video_mute": False,
            "record_audio_last_index": 1,
            "extract_audio_last_index": 1,
            "original_sound_last_index": 1,
            "subtitle_recognition_id": "",
            "subtitle_taskinfo": [],
            "lyrics_recognition_id": "",
            "lyrics_taskinfo": [],
            "subtitle_sync": True,
            "lyrics_sync": True,
            "voice_change_sync": False,
            "sticker_max_index": 1,
            "adjust_max_index": 1,
            "material_save_mode": 0,
            "export_range": None,
            "maintrack_adsorb": True,
            "combination_max_index": 1,
            "attachment_info": [],
            "zoom_info_params": None,
            "system_font_list": [],
            "multi_language_mode": "none",
            "multi_language_main": "none",
            "multi_language_current": "none",
            "multi_language_list": [],
            "subtitle_keywords_config": None,
            "use_float_render": False,
        },
        "canvas_config": {
            "ratio": ratio,
            "width": int(width),
            "height": int(height),
            "background": None,
        },
        "tracks": [],
        "group_container": None,
        "materials": _make_empty_materials(),
        "keyframes": {
            "videos": [],
            "audios": [],
            "texts": [],
            "stickers": [],
            "filters": [],
            "adjusts": [],
            "handwrites": [],
            "effects": [],
        },
        "keyframe_graph_list": [],
        "platform": _make_platform_block(),
        "last_modified_platform": _make_platform_block(),
        "mutable_config": None,
        "cover": None,
        "retouch_cover": None,
        "extra_info": None,
        "relationships": [],
        "mixed_track_mode_on": False,
        "render_index_track_mode_on": True,
        "free_render_index_mode_on": False,
        "static_cover_image_path": "",
        "source": "default",
        "time_marks": None,
        "path": "",
        "lyrics_effects": [],
        "uneven_animation_template_info": {
            "composition": "",
            "content": "",
            "order": "",
            "sub_template_info_list": [],
        },
        "draft_type": "video",
        "smart_ads_info": {"page_from": "", "routine": "", "draft_url": ""},
        "function_assistant_info": {
            "smart_rec_applied": False,
            "fixed_rec_applied": False,
            "auto_adjust": False,
            "auto_adjust_segid_list": [],
            "color_correction": False,
            "color_correction_segid_list": [],
            "enhance_quality": False,
            "smooth_slow_motion": False,
            "deflicker_segid_list": [],
            "video_noise_segid_list": [],
            "enhance_quality_segid_list": [],
            "smart_segid_list": [],
            "retouch": False,
            "retouch_segid_list": [],
            "enhande_voice": False,
            "enhance_voice_segid_list": [],
            "audio_noise_segid_list": [],
            "auto_caption": False,
            "auto_caption_segid_list": [],
            "auto_caption_template_id": "",
            "caption_opt": False,
            "caption_opt_segid_list": [],
            "eye_correction": False,
            "eye_correction_segid_list": [],
            "normalize_loudness": False,
            "normalize_loudness_segid_list": [],
            "normalize_loudness_audio_denoise_segid_list": [],
            "auto_adjust_fixed": False,
            "auto_adjust_fixed_value": 50.0,
            "color_correction_fixed": False,
            "color_correction_fixed_value": 50.0,
            "normalize_loudness_fixed": False,
            "enhande_voice_fixed": False,
            "retouch_fixed": False,
            "enhance_quality_fixed": False,
            "smooth_slow_motion_fixed": False,
            "fps": {"num": 0, "den": 1},
        },
    }


def _make_video_material(
    mat_id: str,
    local_path: str,
    filename: str,
    kind: str,
    width: int,
    height: int,
    duration_us: int,
    has_audio: bool,
) -> dict[str, Any]:
    return {
        "id": mat_id,
        "unique_id": "",
        "type": kind,
        "duration": int(duration_us),
        "path": local_path,
        "media_path": "",
        "local_id": "",
        "has_audio": bool(has_audio) if kind == "video" else False,
        "reverse_path": "",
        "intensifies_path": "",
        "reverse_intensifies_path": "",
        "intensifies_audio_path": "",
        "cartoon_path": "",
        "width": int(width),
        "height": int(height),
        "category_id": "",
        "category_name": "local",
        "material_id": "",
        "material_name": filename,
        "material_url": "",
        "crop": {
            "upper_left_x": 0.0,
            "upper_left_y": 0.0,
            "upper_right_x": 1.0,
            "upper_right_y": 0.0,
            "lower_left_x": 0.0,
            "lower_left_y": 1.0,
            "lower_right_x": 1.0,
            "lower_right_y": 1.0,
        },
        "crop_ratio": "free",
        "audio_fade": None,
        "crop_scale": 1.0,
        "extra_type_option": 0,
        "stable": {"stable_level": 0, "matrix_path": "", "time_range": {"start": 0, "duration": 0}},
        "matting": {
            "flag": 0,
            "path": "",
            "interactiveTime": [],
            "has_use_quick_brush": False,
            "strokes": [],
            "has_use_quick_eraser": False,
            "expansion": 0,
            "feather": 0,
            "reverse": False,
            "custom_matting_id": "",
            "enable_matting_stroke": False,
            "is_clould": False,
            "mask_video_path": "",
            "cloud_product_fps": 0.0,
        },
        "source": 0,
        "source_platform": 0,
        "formula_id": "",
        "check_flag": 62978047,
        "video_algorithm": {
            "algorithms": [],
            "time_range": None,
            "path": "",
            "gameplay_configs": [],
            "ai_in_painting_config": [],
            "complement_frame_config": None,
            "motion_blur_config": None,
            "deflicker": None,
            "noise_reduction": None,
            "quality_enhance": None,
            "super_resolution": None,
            "ai_background_configs": [],
            "smart_complement_frame": None,
            "aigc_generate": None,
            "aigc_generate_list": [],
            "mouth_shape_driver": None,
            "ai_expression_driven": None,
            "ai_motion_driven": None,
            "image_interpretation": None,
            "story_video_modify_video_config": {
                "task_id": "",
                "is_overwrite_last_video": False,
                "tracker_task_id": "",
                "generate_id": "",
                "generate_card_id": "",
            },
            "skip_algorithm_index": [],
        },
        "is_unified_beauty_mode": False,
        "is_set_beauty_mode": False,
        "object_locked": None,
        "smart_motion": None,
        "multi_camera_info": None,
        "freeze": None,
        "picture_from": "none",
        "picture_set_category_id": "",
        "picture_set_category_name": "",
        "team_id": "",
        "local_material_id": "",
        "origin_material_id": "",
        "request_id": "",
        "has_sound_separated": False,
        "is_text_edit_overdub": False,
        "is_ai_generate_content": False,
        "aigc_type": "none",
        "is_copyright": False,
        "aigc_history_id": "",
        "aigc_item_id": "",
        "local_material_from": "",
        "smart_match_info": None,
        "beauty_face_preset_infos": [],
        "beauty_body_preset_id": "",
        "beauty_face_auto_preset": {"preset_id": "", "name": "", "rate_map": "", "scene": ""},
        "beauty_face_auto_preset_infos": [],
        "beauty_body_auto_preset": None,
        "live_photo_timestamp": -1,
        "live_photo_cover_path": "",
        "content_feature_info": None,
        "corner_pin": None,
        "surface_trackings": [],
        "video_mask_stroke": {
            "resource_id": "",
            "path": "",
            "type": "",
            "color": "",
            "size": 0.0,
            "alpha": 0.0,
            "distance": 0.0,
            "texture": 0.0,
            "horizontal_shift": 0.0,
            "vertical_shift": 0.0,
        },
        "video_mask_shadow": {
            "resource_id": "",
            "path": "",
            "color": "",
            "alpha": 0.0,
            "blur": 0.0,
            "distance": 0.0,
            "angle": 0.0,
        },
        "pre_applied_vip_materials": [],
        "workflow_node_id": "",
    }


def _make_audio_material(
    mat_id: str,
    local_path: str,
    filename: str,
    duration_us: int,
    local_material_id: str,
) -> dict[str, Any]:
    return {
        "id": mat_id,
        "unique_id": "",
        "type": "extract_music",
        "name": filename,
        "duration": int(duration_us),
        "path": local_path,
        "category_name": "local",
        "wave_points": [],
        "music_id": str(uuid.uuid4()),
        "app_id": 0,
        "text_id": "",
        "tone_type": "",
        "source_platform": 0,
        "video_id": "",
        "effect_id": "",
        "resource_id": "",
        "third_resource_id": "",
        "category_id": "",
        "intensifies_path": "",
        "formula_id": "",
        "check_flag": 1,
        "team_id": "",
        "local_material_id": local_material_id,
        "tone_speaker": "",
        "mock_tone_speaker": "",
        "tone_effect_id": "",
        "tone_effect_name": "",
        "tone_platform": "",
        "cloned_model_type": "",
        "tone_category_id": "",
        "tone_category_name": "",
        "tone_second_category_id": "",
        "tone_second_category_name": "",
        "tone_emotion_name_key": "",
        "tone_emotion_style": "",
        "tone_emotion_role": "",
        "tone_emotion_selection": "",
        "tone_emotion_scale": 0.0,
        "moyin_emotion": "",
        "request_id": "",
        "query": "",
        "search_id": "",
        "sound_separate_type": "",
        "is_text_edit_overdub": False,
        "is_ugc": False,
        "is_ai_clone_tone": False,
        "is_ai_clone_tone_post": False,
        "source_from": "",
        "copyright_limit_type": "none",
        "aigc_history_id": "",
        "aigc_item_id": "",
        "music_source": "",
        "pgc_id": "",
        "pgc_name": "",
        "similiar_music_info": {"original_song_id": "", "original_song_name": ""},
        "ai_music_type": 0,
        "ai_music_enter_from": "",
        "lyric_type": 0,
        "tts_task_id": "",
        "tts_generate_scene": "",
        "ai_music_generate_scene": 0,
        "tts_benefit_info": {
            "benefit_type": "none",
            "benefit_log_id": "",
            "benefit_log_extra": "",
            "benefit_amount": -1,
        },
    }


def _make_text_material(
    mat_id: str,
    text: str,
    *,
    font_path: str,
    font_size: float = 12.0,
    color: str = "#FFFFFF",
    bold: bool = True,
    alignment: int = 1,
    has_shadow: bool = True,
    shadow_color: str = "#000000",
    shadow_alpha: float = 0.85,
    shadow_distance: float = 6.0,
    border_color: str = "#08090C",
    border_width: float = 0.08,
    background_color: str = "",
    background_alpha: float = 0.0,
    line_max_width: float = 0.78,
) -> dict[str, Any]:
    rgb = _hex_to_rgb01(color)
    utf16_units = len(text.encode("utf-16-le")) // 2
    style_entry: dict[str, Any] = {
        "fill": {
            "alpha": 1.0,
            "content": {
                "render_type": "solid",
                "solid": {"alpha": 1.0, "color": rgb},
            },
        },
        "font": {"path": font_path, "id": ""},
        "size": float(font_size),
        "bold": bool(bold),
        "italic": False,
        "underline": False,
        "range": [0, utf16_units],
    }
    if border_color and border_width > 0:
        style_entry["strokes"] = [
            {
                "content": {"solid": {"color": _hex_to_rgb01(border_color)}},
                "width": float(border_width),
            }
        ]
    content_str = json.dumps({"text": text, "styles": [style_entry]}, ensure_ascii=False, separators=(",", ":"))

    return {
        "id": mat_id,
        "name": "",
        "type": "text",
        "content": content_str,
        "base_content": "",
        "recognize_task_id": "",
        "recognize_text": "",
        "recognize_model": "",
        "punc_model": "",
        "words": {"start_time": [], "end_time": [], "text": []},
        "current_words": {"start_time": [], "end_time": [], "text": []},
        "global_alpha": 1.0,
        "combo_info": {"text_templates": []},
        "caption_template_info": {
            "resource_id": "",
            "third_resource_id": "",
            "resource_name": "",
            "category_id": "",
            "category_name": "",
            "effect_id": "",
            "request_id": "",
            "path": "",
            "is_new": False,
            "source_platform": 0,
        },
        "layer_weight": 1,
        "letter_spacing": 0.04,
        "text_curve": None,
        "text_loop_on_path": False,
        "offset_on_path": 0.0,
        "enable_path_typesetting": False,
        "text_exceeds_path_process_type": 0,
        "text_typesetting_paths": None,
        "text_typesetting_paths_file": "",
        "text_typesetting_path_index": 0,
        "line_spacing": 0.04,
        "has_shadow": bool(has_shadow),
        "shadow_color": shadow_color if has_shadow else "",
        "shadow_alpha": float(shadow_alpha),
        "shadow_smoothing": 0.45,
        "shadow_distance": float(shadow_distance),
        "shadow_point": {"x": 0.6363961030678928, "y": -0.6363961030678928},
        "shadow_angle": -45.0,
        "shadow_thickness_projection_enable": False,
        "shadow_thickness_projection_angle": 0.0,
        "shadow_thickness_projection_distance": 0.0,
        "border_alpha": 1.0,
        "border_color": border_color,
        "border_width": float(border_width),
        "border_mode": 0,
        "style_name": "",
        "text_color": color.upper(),
        "text_alpha": 1.0,
        "font_name": "",
        "font_title": "none",
        "font_size": float(font_size),
        "font_path": font_path,
        "font_id": "",
        "font_resource_id": "",
        "initial_scale": 1.0,
        "font_url": "",
        "typesetting": 0,
        "alignment": int(alignment),
        "line_feed": 1,
        "line_max_width": float(line_max_width),
        "force_apply_line_max_width": True,
        "use_effect_default_color": False,
        "is_rich_text": False,
        "shape_clip_x": False,
        "shape_clip_y": False,
        "ktv_color": "",
        "text_to_audio_ids": [],
        "bold_width": 0.008 if bold else 0.0,
        "italic_degree": 0,
        "underline": False,
        "underline_width": 0.05,
        "underline_offset": 0.22,
        "sub_type": 0,
        "check_flag": 7,
        "text_size": 30,
        "font_category_name": "",
        "font_source_platform": 0,
        "font_third_resource_id": "",
        "font_category_id": "",
        "add_type": 0,
        "operation_type": 0,
        "recognize_type": 0,
        "fonts": [],
        "background_color": background_color,
        "background_alpha": float(background_alpha) if background_color else 1.0,
        "background_style": 1 if background_color else 0,
        "background_round_radius": 0.12 if background_color else 0.0,
        "background_width": 0.18,
        "background_height": 0.14,
        "background_vertical_offset": 0.0,
        "background_horizontal_offset": 0.0,
        "background_fill": "",
        "single_char_bg_enable": False,
        "single_char_bg_color": "",
        "single_char_bg_alpha": 1.0,
        "single_char_bg_round_radius": 0.0,
        "single_char_bg_width": 0.0,
        "single_char_bg_height": 0.0,
        "single_char_bg_vertical_offset": 0.0,
        "single_char_bg_horizontal_offset": 0.0,
        "fixed_width": -1.0,
        "fixed_height": -1.0,
        "group_id": "",
        "inner_padding": -1.0,
        "is_batch_replace": False,
        "is_lyric_effect": False,
        "is_words_linear": False,
        "language": "",
        "lyric_group_id": "",
        "lyrics_template": {"panel": "", "path": "", "request_id": "", "resource_id": "", "resource_name": ""},
        "multi_language_current": "none",
        "oneline_cutoff": False,
        "cutoff_postfix": "",
        "original_size": [],
        "preset_category": "",
        "preset_category_id": "",
        "preset_has_set_alignment": False,
        "preset_id": "",
        "preset_index": 0,
        "preset_name": "",
        "relevance_segment": [],
        "source_from": "",
        "ssml_content": "",
        "sub_template_id": -1,
        "subtitle_keywords": None,
        "subtitle_keywords_config": None,
        "subtitle_template_original_fontsize": 0.0,
        "text_preset_resource_id": "",
        "translate_original_text": "",
        "tts_auto_update": False,
        "autoAdaptCanvasEnabled": False,
        "font_team_id": "",
    }


def _add_video_companions(materials: dict[str, list[Any]], speed: float = 1.0) -> list[str]:
    speed_id = _capcut_uuid()
    placeholder_id = _capcut_uuid()
    canvas_id = _capcut_uuid()
    scm_id = _capcut_uuid()
    mat_color_id = _capcut_uuid()
    vocal_id = _capcut_uuid()

    materials["speeds"].append(
        {"id": speed_id, "type": "speed", "mode": 0, "speed": float(speed), "curve_speed": None}
    )
    materials["placeholder_infos"].append(
        {
            "id": placeholder_id,
            "type": "placeholder_info",
            "meta_type": "none",
            "res_path": "",
            "res_text": "",
            "error_path": "",
            "error_text": "",
        }
    )
    materials["canvases"].append(
        {
            "id": canvas_id,
            "type": "canvas_color",
            "color": "",
            "blur": 0.0,
            "image": "",
            "album_image": "",
            "image_id": "",
            "image_name": "",
            "source_platform": 0,
            "team_id": "",
        }
    )
    materials["sound_channel_mappings"].append(
        {"id": scm_id, "type": "", "audio_channel_mapping": 0, "is_config_open": False}
    )
    materials["material_colors"].append(
        {
            "id": mat_color_id,
            "is_color_clip": False,
            "is_gradient": False,
            "solid_color": "",
            "gradient_colors": [],
            "gradient_percents": [],
            "gradient_angle": 90.0,
            "width": 0.0,
            "height": 0.0,
        }
    )
    materials["vocal_separations"].append(
        {
            "id": vocal_id,
            "type": "vocal_separation",
            "choice": 0,
            "removed_sounds": [],
            "time_range": None,
            "production_path": "",
            "final_algorithm": "",
            "enter_from": "",
        }
    )
    return [speed_id, placeholder_id, canvas_id, scm_id, mat_color_id, vocal_id]


def _add_audio_companions(
    materials: dict[str, list[Any]],
    *,
    speed: float = 1.0,
    user_beats_us: list[int] | None = None,
    fade_in_us: int = 0,
    fade_out_us: int = 0,
) -> list[str]:
    speed_id = _capcut_uuid()
    placeholder_id = _capcut_uuid()
    beat_id = _capcut_uuid()
    scm_id = _capcut_uuid()
    vocal_id = _capcut_uuid()

    materials["speeds"].append(
        {"id": speed_id, "type": "speed", "mode": 0, "speed": float(speed), "curve_speed": None}
    )
    materials["placeholder_infos"].append(
        {
            "id": placeholder_id,
            "type": "placeholder_info",
            "meta_type": "none",
            "res_path": "",
            "res_text": "",
            "error_path": "",
            "error_text": "",
        }
    )
    materials["beats"].append(
        {
            "id": beat_id,
            "type": "beats",
            "enable_ai_beats": False,
            "gear": 404,
            "gear_count": 0,
            "mode": 404,
            "user_beats": [int(t) for t in (user_beats_us or [])],
            "user_delete_ai_beats": None,
            "ai_beats": {
                "melody_url": "",
                "melody_path": "",
                "beats_url": "",
                "beats_path": "",
                "melody_percents": [0.0],
                "beat_speed_infos": [],
            },
        }
    )
    materials["sound_channel_mappings"].append(
        {"id": scm_id, "type": "", "audio_channel_mapping": 0, "is_config_open": False}
    )
    materials["vocal_separations"].append(
        {
            "id": vocal_id,
            "type": "vocal_separation",
            "choice": 0,
            "removed_sounds": [],
            "time_range": None,
            "production_path": "",
            "final_algorithm": "",
            "enter_from": "",
        }
    )
    refs = [speed_id, placeholder_id, beat_id, scm_id, vocal_id]
    if fade_in_us > 0 or fade_out_us > 0:
        fade_id = _capcut_uuid()
        materials["audio_fades"].append(
            {
                "id": fade_id,
                "type": "audio_fade",
                "fade_in_duration": int(fade_in_us),
                "fade_out_duration": int(fade_out_us),
                "fade_type": 0,
            }
        )
        refs.append(fade_id)
    return refs


def _add_text_companions(materials: dict[str, list[Any]]) -> list[str]:
    anim_id = _capcut_uuid()
    materials["material_animations"].append(
        {
            "id": anim_id,
            "type": "sticker_animation",
            "animations": [],
            "multi_language_current": "none",
        }
    )
    return [anim_id]


def _make_segment(
    *,
    material_id: str,
    source_start_us: int,
    source_duration_us: int,
    target_start_us: int,
    target_duration_us: int,
    extra_material_refs: list[str],
    render_index: int,
    track_render_index: int,
    is_audio: bool = False,
    is_text: bool = False,
    speed: float = 1.0,
    volume: float = 1.0,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    x: float = 0.0,
    y: float = 0.0,
    alpha: float = 1.0,
    rotation: float = 0.0,
    common_keyframes: list[dict[str, Any]] | None = None,
    track_attribute: int = 0,
    visible: bool = True,
    uniform_scale_on: bool = True,
) -> dict[str, Any]:
    clip_obj = None
    uniform_scale_obj = None
    hdr_settings = None
    if not is_audio:
        clip_obj = {
            "scale": {"x": float(scale_x), "y": float(scale_y)},
            "rotation": float(rotation),
            "transform": {"x": float(x), "y": float(y)},
            "flip": {"vertical": False, "horizontal": False},
            "alpha": float(alpha),
        }
        uniform_scale_obj = {"on": bool(uniform_scale_on), "value": float(scale_x)}
        if not is_text:
            hdr_settings = {"mode": 1, "intensity": 1.0, "nits": 1000}

    return {
        "id": _capcut_uuid(),
        "source_timerange": {"start": int(source_start_us), "duration": int(source_duration_us)},
        "target_timerange": {"start": int(target_start_us), "duration": int(target_duration_us)},
        "render_timerange": {"start": 0, "duration": 0},
        "desc": "",
        "state": 0,
        "speed": float(speed),
        "is_loop": False,
        "is_tone_modify": False,
        "reverse": False,
        "intensifies_audio": False,
        "cartoon": False,
        "volume": float(volume),
        "last_nonzero_volume": float(volume if volume > 0 else 1.0),
        "clip": clip_obj,
        "uniform_scale": uniform_scale_obj,
        "material_id": material_id,
        "extra_material_refs": list(extra_material_refs),
        "render_index": int(render_index),
        "keyframe_refs": [],
        "enable_lut": not (is_audio or is_text),
        "enable_adjust": not (is_audio or is_text),
        "enable_hsl": False,
        "visible": bool(visible),
        "group_id": "",
        "enable_color_curves": True,
        "enable_hsl_curves": True,
        "track_render_index": int(track_render_index),
        "hdr_settings": hdr_settings,
        "enable_color_wheels": True,
        "track_attribute": int(track_attribute),
        "is_placeholder": False,
        "template_id": "",
        "enable_smart_color_adjust": False,
        "template_scene": "default",
        "common_keyframes": list(common_keyframes or []),
        "caption_info": None,
        "responsive_layout": {
            "enable": False,
            "target_follow": "",
            "size_layout": 0,
            "horizontal_pos_layout": 0,
            "vertical_pos_layout": 0,
        },
        "enable_color_match_adjust": False,
        "enable_color_correct_adjust": False,
        "enable_adjust_mask": False,
        "raw_segment_id": "",
        "lyric_keyframes": None,
        "enable_video_mask": True,
        "digital_human_template_group_id": "",
        "color_correct_alg_result": "",
        "source": "segmentsourcenormal",
        "enable_mask_stroke": False,
        "enable_mask_shadow": False,
        "enable_color_adjust_pro": False,
        "segment_color_tag": "",
    }


def _copy_asset_into_resources(src: Path, resources_subdir: Path, cache: dict[str, Path]) -> Path:
    src_resolved = src.resolve()
    key = str(src_resolved).lower()
    if key in cache:
        return cache[key]
    resources_subdir.mkdir(parents=True, exist_ok=True)
    dest = resources_subdir / src_resolved.name
    if dest.exists():
        h = hashlib.sha1(str(src_resolved).encode("utf-8")).hexdigest()[:8]
        dest = resources_subdir / f"{src_resolved.stem}_{h}{src_resolved.suffix}"
    shutil.copy2(src_resolved, dest)
    cache[key] = dest
    return dest


def _extract_cover_jpg(first_visual_path: Path | None, cover_out: Path) -> bool:
    if not first_visual_path or not first_visual_path.is_file():
        return False
    if shutil.which("ffmpeg") is None:
        return False
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        str(first_visual_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=640:-2",
        "-q:v",
        "4",
        str(cover_out),
    ]
    try:
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0 and cover_out.is_file()


def _register_in_root_meta(
    root_meta_path: Path,
    *,
    draft_id: str,
    draft_name: str,
    draft_dir: Path,
    duration_us: int,
    materials_size_bytes: int,
    now_us: int,
) -> dict[str, Any]:
    root_meta_path = Path(root_meta_path)
    data = _guard_root_meta_path(root_meta_path)
    bak_path = root_meta_path.with_suffix(".json.legends-backup")
    if not bak_path.exists():
        shutil.copy2(root_meta_path, bak_path)
    return _upsert_root_meta_entry(
        root_meta_path, data, bak_path, draft_id=draft_id, draft_name=draft_name, draft_dir=draft_dir,
        duration_us=duration_us, materials_size_bytes=materials_size_bytes, now_us=now_us,
    )


def _guard_root_meta_path(root_meta_path: Path) -> dict[str, Any]:
    """Refuse anything but a real, non-protected CapCut root_meta_info.json; return its JSON."""
    root_meta_path = Path(root_meta_path)
    if root_meta_path.name.lower() != ROOT_META_FILENAME:
        raise PermissionError(
            f"SAFETY GUARD: root_meta_path must point at {ROOT_META_FILENAME}, got '{root_meta_path.name}'."
        )
    if _is_link(root_meta_path) or _is_link(root_meta_path.parent):
        raise PermissionError(f"SAFETY GUARD: {root_meta_path} is a symlink or junction; refusing to write.")
    hit = _protected_ancestor(root_meta_path)
    if hit is not None:
        raise PermissionError(f"SAFETY GUARD: refusing to write into protected CapCut draft '{hit}' ({root_meta_path}).")
    if not root_meta_path.is_file():
        raise FileNotFoundError(f"CapCut root_meta_info.json not found at {root_meta_path}")

    try:
        data = json.loads(root_meta_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        raise ValueError(f"{root_meta_path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("all_draft_store"), list):
        raise ValueError(
            f"SAFETY GUARD: {root_meta_path} is not a CapCut root_meta_info.json (missing list 'all_draft_store')."
        )
    return data


def _upsert_root_meta_entry(
    root_meta_path: Path,
    data: dict[str, Any],
    bak_path: Path,
    *,
    draft_id: str,
    draft_name: str,
    draft_dir: Path,
    duration_us: int,
    materials_size_bytes: int,
    now_us: int,
) -> dict[str, Any]:

    fold_path_fwd = _fwd_path(draft_dir)
    root_path_fwd = _fwd_path(draft_dir.parent)
    entry = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "draft_cloud_last_action_download": False,
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": f"{fold_path_fwd}\\draft_cover.jpg",
        "draft_fold_path": fold_path_fwd,
        "draft_id": draft_id,
        "draft_is_ai_shorts": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_json_file": f"{fold_path_fwd}\\draft_content.json",
        "draft_name": draft_name,
        "draft_new_version": "",
        "draft_root_path": root_path_fwd,
        "draft_timeline_materials_size": int(materials_size_bytes),
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "streaming_edit_draft_ready": True,
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": int(now_us),
        "tm_draft_modified": int(now_us),
        "tm_draft_removed": 0,
        "tm_duration": int(duration_us),
    }

    store: list[dict[str, Any]] = data.setdefault("all_draft_store", [])
    replaced = False
    for idx, existing in enumerate(store):
        if (
            str(existing.get("draft_fold_path", "")).replace("\\", "/").lower() == fold_path_fwd.lower()
            or existing.get("draft_id") == draft_id
        ):
            store[idx] = entry
            replaced = True
            break
    if not replaced:
        store.insert(0, entry)
        data["draft_ids"] = int(data.get("draft_ids", len(store))) + 1

    _atomic_write_text(root_meta_path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return {
        "registered": True,
        "replaced": replaced,
        "root_meta_path": str(root_meta_path),
        "backup_path": str(bak_path),
    }


def _write_companion_files(
    out_dir: Path,
    *,
    draft: dict[str, Any],
    draft_id: str,
    timeline_id: str,
    project_name: str,
    meta_materials_type0: list[dict[str, Any]],
    meta_virtual_children: list[dict[str, str]],
    total_materials_bytes: int,
    max_end_us: int,
    now_sec: int,
    now_us: int,
    first_visual_file: Path | None,
) -> bool:
    """Write draft_meta_info, companion configs, cover and the Timelines/ project scaffold."""
    fold_path_fwd = _fwd_path(out_dir)
    root_path_win = str(out_dir.parent.resolve())
    drive_letter = f"{out_dir.drive}" if out_dir.drive else ""

    draft_meta = {
        "cloud_draft_cover": False,
        "cloud_draft_sync": False,
        "cloud_package_completed_time": "",
        "draft_cloud_capcut_purchase_info": "",
        "draft_cloud_last_action_download": False,
        "draft_cloud_package_type": "",
        "draft_cloud_purchase_info": "",
        "draft_cloud_template_id": "",
        "draft_cloud_tutorial_info": "",
        "draft_cloud_videocut_purchase_info": "",
        "draft_cover": "draft_cover.jpg",
        "draft_deeplink_url": "",
        "draft_enterprise_info": {
            "draft_enterprise_extra": "",
            "draft_enterprise_id": "",
            "draft_enterprise_name": "",
            "enterprise_material": [],
        },
        "draft_fold_path": fold_path_fwd,
        "draft_id": draft_id,
        "draft_is_ae_produce": False,
        "draft_is_ai_packaging_used": False,
        "draft_is_ai_shorts": False,
        "draft_is_ai_translate": False,
        "draft_is_article_video_draft": False,
        "draft_is_cloud_temp_draft": False,
        "draft_is_from_deeplink": "false",
        "draft_is_infinite_canvas_draft": False,
        "draft_is_invisible": False,
        "draft_is_pippit_draft": False,
        "draft_is_web_article_video": False,
        "draft_materials": [
            {"type": 0, "value": meta_materials_type0},
            {"type": 1, "value": []},
            {"type": 2, "value": []},
            {"type": 3, "value": []},
            {"type": 6, "value": []},
            {"type": 7, "value": []},
            {"type": 8, "value": []},
        ],
        "draft_materials_copied_info": [],
        "draft_name": project_name,
        "draft_need_rename_folder": False,
        "draft_new_version": "",
        "draft_removable_storage_device": drive_letter,
        "draft_root_path": root_path_win,
        "draft_segment_extra_info": [],
        "draft_timeline_materials_size_": int(total_materials_bytes),
        "draft_type": "",
        "draft_web_article_video_enter_from": "",
        "pippit_avatar_url": "",
        "pippit_extra_info": "",
        "pippit_id": "",
        "pippit_user_name": "",
        "tm_draft_cloud_completed": "",
        "tm_draft_cloud_entry_id": -1,
        "tm_draft_cloud_modified": 0,
        "tm_draft_cloud_parent_entry_id": -1,
        "tm_draft_cloud_space_id": -1,
        "tm_draft_cloud_user_id": -1,
        "tm_draft_create": now_us,
        "tm_draft_modified": now_us,
        "tm_draft_removed": 0,
        "tm_duration": int(max_end_us),
    }
    (out_dir / "draft_meta_info.json").write_text(
        json.dumps(draft_meta, ensure_ascii=False, separators=(",", ":")), encoding="utf-8"
    )
    (out_dir / "draft_agency_config.json").write_text(
        json.dumps(
            {
                "is_auto_agency_enabled": False,
                "is_auto_agency_popup": False,
                "is_single_agency_mode": False,
                "marterials": None,
                "use_converter": False,
                "video_resolution": 720,
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    (out_dir / "draft_biz_config.json").write_text(
        json.dumps({"timeline_settings": {timeline_id: {"linkage_enabled": False}}}, indent=4),
        encoding="utf-8",
    )
    (out_dir / "draft_settings").write_text(
        f"[General]\ndraft_create_time={now_sec}\ndraft_last_edit_time={now_sec}\nreal_edit_seconds=1\nreal_edit_keys=1\n",
        encoding="utf-8",
    )
    (out_dir / "draft_virtual_store.json").write_text(
        json.dumps(
            {
                "draft_materials": [],
                "draft_virtual_store": [
                    {
                        "type": 0,
                        "value": [
                            {
                                "creation_time": 0,
                                "display_name": "",
                                "filter_type": 0,
                                "id": "",
                                "import_time": 0,
                                "import_time_us": 0,
                                "material_color_tag": "",
                                "sort_sub_type": 0,
                                "sort_type": 0,
                                "subdraft_filter_type": 0,
                            }
                        ],
                    },
                    {"type": 1, "value": meta_virtual_children},
                    {"type": 2, "value": []},
                ],
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    (out_dir / "attachment_pc_common.json").write_text(
        json.dumps(
            {
                "ai_packaging_infos": [],
                "ai_packaging_report_info": {
                    "caption_id_list": [],
                    "commercial_material": "",
                    "material_source": "",
                    "method": "",
                    "page_from": "",
                    "style": "",
                    "task_id": "",
                    "text_style": "",
                    "tos_id": "",
                    "video_category": "",
                },
                "broll": {
                    "ai_packaging_infos": [],
                    "ai_packaging_report_info": {
                        "caption_id_list": [],
                        "commercial_material": "",
                        "material_source": "",
                        "method": "",
                        "page_from": "",
                        "style": "",
                        "task_id": "",
                        "text_style": "",
                        "tos_id": "",
                        "video_category": "",
                    },
                },
                "commercial_music_category_ids": [],
                "pc_feature_flag": 0,
                "recognize_tasks": [],
                "reference_lines_config": {
                    "horizontal_lines": [],
                    "is_lock": False,
                    "is_visible": False,
                    "vertical_lines": [],
                },
                "safe_area_type": 0,
                "template_item_infos": [],
                "unlock_template_ids": [],
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    (out_dir / "performance_opt_info.json").write_text(
        json.dumps(
            {"manual_cancle_precombine_segs": None, "need_auto_precombine_segs": None},
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )
    (out_dir / "timeline_layout.json").write_text(
        json.dumps(
            {
                "dockItems": [
                    {
                        "dockIndex": 0,
                        "ratio": 1,
                        "timelineIds": [timeline_id],
                        "timelineNames": ["Timeline 01"],
                    }
                ],
                "layoutOrientation": 1,
            },
            separators=(",", ":"),
        ),
        encoding="utf-8",
    )

    cover_ok = _extract_cover_jpg(first_visual_file, out_dir / "draft_cover.jpg")

    # Mandatory CapCut 9.2.8.3974 Timelines/project.json + Timelines/<timeline_id>/
    tl_root = out_dir / "Timelines"
    tl_dir = tl_root / timeline_id
    tl_common = tl_dir / "common_attachment"
    tl_common.mkdir(parents=True, exist_ok=True)
    tl_project_str = json.dumps(
        {
            "config": {
                "color_space": -1,
                "mixed_track_mode_on": False,
                "render_index_track_mode_on": False,
                "use_float_render": False,
            },
            "create_time": now_us,
            "id": _capcut_uuid(),
            "main_timeline_id": timeline_id,
            "timelines": [
                {
                    "create_time": now_us,
                    "id": timeline_id,
                    "is_marked_delete": False,
                    "name": "Timeline 01",
                    "update_time": now_us,
                }
            ],
            "update_time": now_us,
            "version": 0,
        },
        separators=(",", ":"),
    )
    (tl_root / "project.json").write_text(tl_project_str, encoding="utf-8")
    (tl_root / "project.json.bak").write_text(tl_project_str, encoding="utf-8")
    if (out_dir / "draft_cover.jpg").exists():
        shutil.copy2(out_dir / "draft_cover.jpg", tl_dir / "draft_cover.jpg")
    shutil.copy2(out_dir / "attachment_pc_common.json", tl_dir / "attachment_pc_common.json")
    (tl_dir / "attachment_editing.json").write_text(
        json.dumps({"editing_draft": {"edit_type": 0, "version": "1.0.0"}}, separators=(",", ":")),
        encoding="utf-8",
    )
    (tl_common / "attachment_action_scene.json").write_text(
        '{"action_scene":{"removed_segments":[],"segment_infos":[]}}', encoding="utf-8"
    )
    (tl_common / "attachment_gen_ai_info.json").write_text(
        '{"gen_ai":{"id":"","scene":"","version":"1.0.0"}}', encoding="utf-8"
    )
    (tl_common / "attachment_id_mapping.json").write_text(
        '{"id_mapping":{"mapping":[],"next_index":1000,"version":"1.0.0"}}', encoding="utf-8"
    )
    (tl_common / "attachment_pc_timeline.json").write_text(
        '{"reference_lines_config":{"horizontal_lines":[],"is_lock":false,"is_visible":false,"vertical_lines":[]},"safe_area_type":0}',
        encoding="utf-8",
    )
    (tl_common / "attachment_plugin_draft.json").write_text(
        '{"plugin_draft":{"plugin_segments":[],"version":"1.0.0"}}', encoding="utf-8"
    )
    (tl_common / "attachment_script_video.json").write_text(
        '{"script_video":{"attachment_valid":false,"language":"","overdub_recover":[],"overdub_sentence_ids":[],"parts":[],"sync_subtitle":false,"translate_segments":[],"translate_type":"","version":"1.0.0"}}',
        encoding="utf-8",
    )
    (out_dir / "key_value.json").write_text("{}", encoding="utf-8")
    for sub in ("adjust_mask", "common_attachment", "matting", "qr_upload", "smart_crop", "subdraft"):
        (out_dir / sub).mkdir(exist_ok=True)
    return cover_ok


def _make_keyframe_track(
    property_type: str,
    points: Sequence[tuple[int, float]],
    curve: str = "Line",
) -> dict[str, Any]:
    return {
        "id": _capcut_uuid(),
        "material_id": "",
        "property_type": property_type,
        "keyframe_list": [
            {
                "curveType": curve,
                "graphID": "",
                "id": _capcut_uuid(),
                "left_control": {"x": 0.0, "y": 0.0},
                "right_control": {"x": 0.0, "y": 0.0},
                "string_value": "",
                "time_offset": int(t_us),
                "values": [float(val)],
            }
            for t_us, val in points
        ],
    }


# ---------------------------------------------------------------------------
# Track attribute bitmask helpers (0 normal, 1 muted, 2 hidden, 3 muted + hidden)
# ---------------------------------------------------------------------------

def track_attribute(*, muted: bool = False, hidden: bool = False) -> int:
    return (TRACK_ATTR_MUTED if muted else 0) | (TRACK_ATTR_HIDDEN if hidden else 0)


def decode_track_attribute(attribute: Any) -> dict[str, Any]:
    attr = int(attribute or 0)
    return {
        "attribute": attr,
        "muted": bool(attr & TRACK_ATTR_MUTED),
        "hidden": bool(attr & TRACK_ATTR_HIDDEN),
        "unknown_bits": attr & ~(TRACK_ATTR_MUTED | TRACK_ATTR_HIDDEN),
    }


def apply_track_attribute(track: dict[str, Any], attribute: int) -> None:
    """Set ``track.attribute`` and mirror it onto every child ``segment.track_attribute``."""
    track["attribute"] = int(attribute)
    for seg in track.get("segments", []):
        seg["track_attribute"] = int(attribute)


def _new_track(kind: str, flag: int, *, name: str = "", muted: bool = False, hidden: bool = False) -> dict[str, Any]:
    return {
        "id": _capcut_uuid(),
        "type": kind,
        "segments": [],
        "flag": int(flag),
        "attribute": track_attribute(muted=muted, hidden=hidden),
        "name": name,
        "is_default_name": not bool(name),
    }


def scene_id(index_zero_based: int) -> str:
    return f"S{index_zero_based + 1:02d}"


def scene_badge_text(index_zero_based: int, duration_us: int) -> str:
    return f"{scene_id(index_zero_based)} · {duration_us / float(US_PER_SEC):.1f}s"


def find_main_track(content: dict[str, Any]) -> tuple[int, dict[str, Any]] | tuple[None, None]:
    tracks = content.get("tracks", [])
    for i, tr in enumerate(tracks):
        if tr.get("type") == "video" and int(tr.get("flag", 0)) == TRACK_FLAG_MAIN:
            return i, tr
    for i, tr in enumerate(tracks):
        if tr.get("type") == "video":
            return i, tr
    return None, None


def _seg_start(seg: dict[str, Any]) -> int:
    return int((seg.get("target_timerange") or {}).get("start", 0))


def _seg_dur(seg: dict[str, Any]) -> int:
    return int((seg.get("target_timerange") or {}).get("duration", 0))


def main_scene_segments(content: dict[str, Any]) -> list[dict[str, Any]]:
    _, main = find_main_track(content)
    if main is None:
        return []
    return sorted(main.get("segments", []), key=_seg_start)


def material_index(content: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    idx: dict[str, tuple[str, dict[str, Any]]] = {}
    for bucket, arr in (content.get("materials") or {}).items():
        if isinstance(arr, list):
            for item in arr:
                if isinstance(item, dict) and "id" in item:
                    idx[str(item["id"])] = (bucket, item)
    return idx


def recompute_duration(content: dict[str, Any]) -> int:
    end = 0
    for tr in content.get("tracks", []):
        for seg in tr.get("segments", []):
            end = max(end, _seg_start(seg) + _seg_dur(seg))
    content["duration"] = int(end)
    return int(end)


def text_of_material(mat: dict[str, Any]) -> str:
    try:
        return str(json.loads(mat.get("content", "") or "{}").get("text", ""))
    except ValueError:
        return ""


def set_text_material_text(mat: dict[str, Any], text: str) -> None:
    """Replace text while keeping styling; every style range is rebased to UTF-16 units."""
    try:
        parsed = json.loads(mat.get("content", "") or "{}")
    except ValueError:
        parsed = {}
    styles = parsed.get("styles") or [{}]
    first = dict(styles[0])
    first["range"] = [0, utf16_len(text)]
    parsed["text"] = text
    parsed["styles"] = [first]
    mat["content"] = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Draft folder IO with atomic root + Timelines/<id>/ dual sync
# ---------------------------------------------------------------------------

def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def is_safe_timeline_id(tid: Any) -> bool:
    """True when ``tid`` is a plain CapCut timeline id (no separators, dots or drive prefixes)."""
    return isinstance(tid, str) and bool(SAFE_TIMELINE_ID_RE.match(tid))


def _is_link(p: Path) -> bool:
    """True for symlinks and (on Windows) directory junctions."""
    try:
        if p.is_symlink():
            return True
        is_junction = getattr(p, "is_junction", None)
        if is_junction is not None:
            return bool(is_junction())
        isjunction = getattr(os.path, "isjunction", None)
        return bool(isjunction(str(p))) if isjunction is not None else False
    except OSError:
        return False


def _assert_safe_write_target(d_dir: Path, target: Path) -> None:
    """Refuse writes that leave ``d_dir``, traverse a link, or touch a protected draft."""
    root = d_dir.resolve()
    if _is_link(d_dir):
        raise PermissionError(f"SAFETY GUARD: draft folder {d_dir} is a symlink or junction; refusing to write.")
    try:
        rel = target.relative_to(d_dir)
    except ValueError:
        raise PermissionError(f"SAFETY GUARD: write target {target} is outside the draft folder {d_dir}.")
    cur = d_dir
    for part in rel.parts:
        if part in ("", ".", ".."):
            raise PermissionError(f"SAFETY GUARD: write target {target} contains a relative traversal segment.")
        cur = cur / part
        if _is_link(cur):
            raise PermissionError(f"SAFETY GUARD: {cur} is a symlink or junction; refusing to write through it.")
    resolved = target.resolve()
    if not resolved.is_relative_to(root) or resolved == root:
        raise PermissionError(f"SAFETY GUARD: write target {resolved} does not resolve under {root}.")
    hit = _protected_ancestor(resolved)
    if hit is not None:
        raise PermissionError(f"SAFETY GUARD: refusing to write into protected CapCut draft '{hit}' ({resolved}).")


def _is_bare_name(raw: str | Path) -> bool:
    """True for a bare project name such as ``MyCut`` (no separators, not ``.``/``..``)."""
    s = str(raw)
    if not s or "/" in s or "\\" in s or s in (".", ".."):
        return False
    p = Path(s)
    return not p.is_absolute() and not p.drive and len(p.parts) == 1


def resolve_draft_paths(draft: str | Path) -> dict[str, Any]:
    """Locate root and ``Timelines/<main_timeline_id>/`` draft_content.json for a draft.

    A bare project name that does not exist in the working directory is looked up in the
    CapCut drafts folder.
    """
    raw = Path(draft)
    if _is_bare_name(draft) and not raw.exists():
        candidate = default_drafts_root() / raw
        if candidate.is_dir():
            raw = candidate
    p = raw.resolve()
    if p.is_file():
        if p.parent.parent.name == "Timelines":
            draft_dir = p.parent.parent.parent
        else:
            draft_dir = p.parent
    else:
        draft_dir = p
    root_content = draft_dir / "draft_content.json"
    project = draft_dir / "Timelines" / "project.json"
    main_tid = ""
    invalid_tid: str | None = None
    if project.is_file():
        try:
            proj = _read_json(project)
            raw_tid = proj.get("main_timeline_id") if isinstance(proj, dict) else None
            main_tid = str(raw_tid or "")
        except (ValueError, OSError):
            main_tid = ""
    if main_tid and not is_safe_timeline_id(main_tid):
        invalid_tid = main_tid
        main_tid = ""
    tl_content = draft_dir / "Timelines" / main_tid / "draft_content.json" if main_tid else None
    return {
        "draft_dir": draft_dir,
        "root_content": root_content,
        "timelines_project": project,
        "main_timeline_id": main_tid,
        "invalid_main_timeline_id": invalid_tid,
        "timeline_content": tl_content,
    }


def load_draft_content(draft: str | Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Load draft content, preferring ``Timelines/<id>/draft_content.json`` (what 9.2.8 opens)."""
    info = resolve_draft_paths(draft)
    p = Path(draft).resolve()
    if p.is_file():
        source = p
    elif info["timeline_content"] is not None and info["timeline_content"].is_file():
        source = info["timeline_content"]
    elif info["root_content"].is_file():
        source = info["root_content"]
    else:
        raise FileNotFoundError(f"No draft_content.json found under {info['draft_dir']}")
    info["source"] = source
    return _read_json(source), info


def save_draft_content(draft_dir: str | Path, content: dict[str, Any], *, touch_meta: bool = True) -> list[str]:
    """Atomically write root + ``.bak`` + ``Timelines/<id>/`` + ``.bak`` and sync draft_meta_info."""
    info = resolve_draft_paths(draft_dir)
    d_dir: Path = info["draft_dir"]
    if info.get("invalid_main_timeline_id") is not None:
        raise ValueError(
            f"SAFETY GUARD: Timelines/project.json main_timeline_id {info['invalid_main_timeline_id']!r} "
            "is not a plain timeline id; refusing to write."
        )
    tid = info["main_timeline_id"] or str(content.get("id") or "")
    if tid and not is_safe_timeline_id(tid):
        raise ValueError(f"SAFETY GUARD: timeline id {tid!r} is not a plain timeline id; refusing to write.")
    hit = _protected_ancestor(d_dir)
    if hit is not None:
        raise PermissionError(f"SAFETY GUARD: refusing to write into protected CapCut draft '{hit}' ({d_dir}).")
    text = json.dumps(content, ensure_ascii=False, separators=(",", ":"))
    targets = [d_dir / "draft_content.json", d_dir / "draft_content.json.bak"]
    if tid:
        tl_dir = d_dir / "Timelines" / tid
        targets += [tl_dir / "draft_content.json", tl_dir / "draft_content.json.bak"]
    meta_path = d_dir / "draft_meta_info.json"
    for t in targets + [meta_path]:
        _assert_safe_write_target(d_dir, t)
    for t in targets:
        _atomic_write_text(t, text)
    if touch_meta:
        if meta_path.is_file():
            try:
                meta = _read_json(meta_path)
                meta["tm_duration"] = int(content.get("duration", 0))
                meta["tm_draft_modified"] = int(time.time() * US_PER_SEC)
                _atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))
                targets.append(meta_path)
            except (ValueError, OSError):
                pass
    return [str(t) for t in targets]


# ---------------------------------------------------------------------------
# Safety guards
# ---------------------------------------------------------------------------

def is_protected_draft(path: str | Path) -> bool:
    return Path(path).resolve().name.strip().lower() in {n.lower() for n in PROTECTED_DRAFT_NAMES}


def _protected_ancestor(path: Path) -> str | None:
    for part in Path(path).resolve().parts:
        if part.strip().lower() in {n.lower() for n in PROTECTED_DRAFT_NAMES}:
            return part
    return None


def guard_output_draft_dir(output_dir: str | Path) -> None:
    """Refuse protected drafts and any existing non-empty folder lacking the generated marker."""
    resolved = Path(output_dir).resolve()
    hit = _protected_ancestor(resolved)
    if hit is not None:
        raise PermissionError(f"SAFETY GUARD: refusing to write into protected CapCut draft '{hit}' ({resolved}).")
    if resolved.exists() and resolved.is_dir() and any(resolved.iterdir()):
        if not (resolved / GENERATED_MARKER).is_file():
            raise PermissionError(
                f"SAFETY GUARD: '{resolved}' already exists and lacks {GENERATED_MARKER}; refusing to overwrite."
            )


def guard_generated_draft(draft_dir: str | Path) -> Path:
    """Mutation guard: only legends-capcut generated, non-protected drafts may be patched."""
    info = resolve_draft_paths(draft_dir)
    d_dir: Path = info["draft_dir"]
    hit = _protected_ancestor(d_dir)
    if hit is not None:
        raise PermissionError(f"SAFETY GUARD: refusing to mutate protected CapCut draft '{hit}' ({d_dir}).")
    if not (d_dir / GENERATED_MARKER).is_file():
        raise PermissionError(f"SAFETY GUARD: '{d_dir}' lacks {GENERATED_MARKER}; only generated drafts can be patched.")
    return d_dir


def read_generated_marker(draft_dir: str | Path) -> dict[str, Any]:
    p = Path(draft_dir) / GENERATED_MARKER
    if not p.is_file():
        return {}
    try:
        return _read_json(p)
    except (ValueError, OSError):
        return {}


def _prune_stale_timelines(draft_dir: Path, *, keep: str) -> list[str]:
    """Remove Timelines/<other_id>/ folders left by a previous build of a generated draft."""
    tl_root = Path(draft_dir) / "Timelines"
    removed: list[str] = []
    if not tl_root.is_dir() or _is_link(tl_root):
        return removed
    for child in tl_root.iterdir():
        if child.name == keep or not is_safe_timeline_id(child.name):
            continue
        if _is_link(child):
            continue
        if child.is_dir():
            shutil.rmtree(child)
            removed.append(child.name)
    return removed


def write_generated_marker(draft_dir: str | Path, data: dict[str, Any]) -> None:
    _atomic_write_text(Path(draft_dir) / GENERATED_MARKER, json.dumps(data, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------------------
# Transitions, animations and keyframes
# ---------------------------------------------------------------------------

def _lookup_local_effect(name: str, kind: str) -> dict[str, Any] | None:
    try:
        from .effects import find_local_effect
    except ImportError:  # pragma: no cover
        return None
    try:
        return find_local_effect(name, kind=kind)
    except Exception:
        return None


def _effect_fields(cfg: dict[str, Any], kind: str, warnings: list[str]) -> dict[str, Any]:
    name = str(cfg.get("name", ""))
    effect_id = str(cfg.get("effect_id") or cfg.get("id") or "")
    path = str(cfg.get("path") or "")
    resource_id = str(cfg.get("resource_id") or "")
    if (not effect_id or not path) and name and cfg.get("lookup", True):
        found = _lookup_local_effect(name, kind)
        if found:
            effect_id = effect_id or str(found.get("effect_id", ""))
            path = path or str(found.get("path", "")).replace("\\", "/")
    if not effect_id:
        warnings.append(f"{kind} '{name}' has no effect_id; CapCut may show it as unavailable until downloaded.")
    elif not path:
        warnings.append(f"{kind} '{name}' ({effect_id}) has no local cache path; run scan-effects to find one.")
    return {
        "name": name,
        "effect_id": effect_id,
        "resource_id": resource_id or effect_id,
        "path": path,
        "category_id": str(cfg.get("category_id", "")),
        "category_name": str(cfg.get("category_name", "")),
    }


def make_transition_material(cfg: dict[str, Any], duration_us: int, warnings: list[str]) -> dict[str, Any]:
    f = _effect_fields(cfg, "transition", warnings)
    return {
        "category_id": f["category_id"],
        "category_name": f["category_name"] or "Transitions",
        "duration": int(duration_us),
        "effect_id": f["effect_id"],
        "id": _capcut_uuid(),
        "is_overlap": bool(cfg.get("is_overlap", True)),
        "name": f["name"],
        "path": f["path"],
        "platform": "all",
        "request_id": "",
        "resource_id": f["resource_id"],
        "source_platform": 0,
        "third_resource_id": "0",
        "type": "transition",
    }


def _cfg_duration_us(cfg: dict[str, Any], default_ms: float) -> int:
    if cfg.get("duration_us") is not None:
        return int(cfg["duration_us"])
    if cfg.get("duration_s") is not None:
        return int(round(float(cfg["duration_s"]) * US_PER_SEC))
    return int(round(float(cfg.get("duration_ms", default_ms)) * 1000.0))


ANIMATION_SLOTS = (("animation_in", "in", "In"), ("animation_out", "out", "Out"), ("animation_combo", "group", "Combo"))


def make_animation_entry(
    cfg: dict[str, Any],
    anim_type: str,
    seg_duration_us: int,
    *,
    panel: str,
    material_type: str,
    warnings: list[str],
) -> dict[str, Any]:
    f = _effect_fields(cfg, "animation", warnings)
    default_ms = seg_duration_us / 1000.0 if anim_type == "group" else 500.0
    dur = max(1, min(_cfg_duration_us(cfg, default_ms), int(seg_duration_us)))
    start = int(seg_duration_us) - dur if anim_type == "out" else 0
    return {
        "anim_adjust_params": None,
        "category_id": f["category_id"],
        "category_name": f["category_name"] or {"in": "In", "out": "Out", "group": "Combo"}.get(anim_type, ""),
        "duration": int(dur),
        "id": f["effect_id"],
        "material_type": material_type,
        "name": f["name"],
        "panel": panel,
        "path": f["path"],
        "platform": "all",
        "request_id": "",
        "resource_id": f["resource_id"],
        "start": int(start),
        "type": anim_type,
    }


def ensure_animation_material(materials: dict[str, list[Any]], seg: dict[str, Any]) -> dict[str, Any]:
    by_id = {m.get("id"): m for m in materials.get("material_animations", [])}
    for ref in seg.get("extra_material_refs", []):
        if ref in by_id:
            return by_id[ref]
    anim = {"id": _capcut_uuid(), "type": "sticker_animation", "animations": [], "multi_language_current": "none"}
    materials.setdefault("material_animations", []).append(anim)
    seg.setdefault("extra_material_refs", []).append(anim["id"])
    return anim


def apply_animations(
    materials: dict[str, list[Any]],
    seg: dict[str, Any],
    clip: dict[str, Any],
    *,
    panel: str,
    material_type: str,
    warnings: list[str],
) -> int:
    added = 0
    for key, anim_type, _label in ANIMATION_SLOTS:
        cfg = clip.get(key)
        if not cfg:
            continue
        if isinstance(cfg, str):
            cfg = {"name": cfg}
        anim = ensure_animation_material(materials, seg)
        anim["animations"] = [a for a in anim["animations"] if a.get("type") != anim_type]
        if anim_type == "group":
            anim["animations"] = [a for a in anim["animations"] if a.get("type") not in ("in", "out")]
        anim["animations"].append(
            make_animation_entry(cfg, anim_type, _seg_dur(seg), panel=panel, material_type=material_type, warnings=warnings)
        )
        added += 1
    return added


def rebase_out_animations(content: dict[str, Any], seg: dict[str, Any]) -> None:
    """After a duration change keep ``out`` animations pinned to the segment tail."""
    idx = material_index(content)
    dur = _seg_dur(seg)
    for ref in seg.get("extra_material_refs", []):
        bucket, mat = idx.get(ref, (None, None))
        if bucket != "material_animations" or mat is None:
            continue
        for a in mat.get("animations", []):
            a["duration"] = max(1, min(int(a.get("duration", 0)), dur))
            if a.get("type") == "out":
                a["start"] = dur - int(a["duration"])
            elif a.get("type") == "group":
                a["start"] = 0


def _kf_time_us(pt: Any) -> tuple[int, float, str | None]:
    if isinstance(pt, (list, tuple)) and len(pt) >= 2:
        return int(round(float(pt[0]) * US_PER_SEC)), float(pt[1]), (str(pt[2]) if len(pt) > 2 else None)
    if isinstance(pt, dict):
        if pt.get("t_us") is not None:
            t = int(pt["t_us"])
        elif pt.get("t_ms") is not None:
            t = int(round(float(pt["t_ms"]) * 1000.0))
        else:
            t = int(round(float(pt.get("t_s", pt.get("t", 0.0))) * US_PER_SEC))
        if "db" in pt:
            val = db_to_linear(float(pt["db"]))
        else:
            val = float(pt.get("value", pt.get("v", 0.0)))
        return t, val, pt.get("curve")
    raise ValueError(f"Unsupported keyframe point: {pt!r}")


def keyframe_window(seg: dict[str, Any]) -> tuple[int, int]:
    """Valid time_offset window for a segment's common_keyframes.

    CapCut 9.2.8 stores keyframes on media segments (those with source_timerange) in
    source microseconds [src.start, src.start + src.duration]; free segments (text) use
    [0, target_timerange.duration].
    """
    src = seg.get("source_timerange")
    if isinstance(src, dict):
        lo = int(src.get("start", 0) or 0)
        return lo, lo + int(src.get("duration", 0) or 0)
    return 0, _seg_dur(seg)


def target_to_keyframe_us(
    t_target_us: int,
    *,
    source_start_us: int | None = None,
    source_duration_us: int | None = None,
    speed: float = 1.0,
) -> int:
    """Map a segment-relative target time to CapCut's keyframe time_offset space."""
    if source_start_us is None:
        return int(t_target_us)
    off = int(source_start_us) + int(round(float(t_target_us) * float(speed or 1.0)))
    hi = int(source_start_us) + int(source_duration_us) if source_duration_us is not None else off
    return max(int(source_start_us), min(hi, off))


def _remap_keyframe_track(
    track: dict[str, Any] | None,
    *,
    source_start_us: int | None,
    source_duration_us: int | None,
    speed: float,
) -> dict[str, Any] | None:
    if track is None or source_start_us is None:
        return track
    out: list[dict[str, Any]] = []
    for kf in track["keyframe_list"]:
        kf["time_offset"] = target_to_keyframe_us(
            int(kf["time_offset"]), source_start_us=source_start_us,
            source_duration_us=source_duration_us, speed=speed,
        )
        if out and out[-1]["time_offset"] == kf["time_offset"]:
            out[-1] = kf
        else:
            out.append(kf)
    track["keyframe_list"] = out
    return track


def scale_punch_track(
    punch: Any,
    base_scale: float,
    seg_duration_us: int,
    default_ms: float = 180.0,
    *,
    source_start_us: int | None = None,
    source_duration_us: int | None = None,
    speed: float = 1.0,
) -> dict[str, Any] | None:
    """Scale punch-in over the first duration_ms of the segment.

    Pass source_start_us (and speed) for media segments so the keyframes land in
    CapCut's source time space.
    """
    if not punch:
        return None
    if isinstance(punch, bool):
        cfg: dict[str, Any] = {"from": 1.06, "to": 1.0, "duration_ms": default_ms}
    elif isinstance(punch, (int, float)):
        cfg = {"from": float(punch), "to": 1.0, "duration_ms": default_ms}
    else:
        cfg = dict(punch)
    dur = min(int(seg_duration_us), int(round(float(cfg.get("duration_ms", default_ms)) * 1000.0)))
    if dur <= 0:
        return None
    track = _make_keyframe_track(
        "KFTypeScaleX",
        [(0, round(base_scale * float(cfg.get("from", 1.06)), 6)), (dur, round(base_scale * float(cfg.get("to", 1.0)), 6))],
        curve=str(cfg.get("curve", "Line")),
    )
    return _remap_keyframe_track(
        track, source_start_us=source_start_us, source_duration_us=source_duration_us, speed=speed
    )


def build_keyframes(
    spec: Any,
    *,
    seg_duration_us: int,
    base_scale: float = 1.0,
    warnings: list[str] | None = None,
    source_start_us: int | None = None,
    source_duration_us: int | None = None,
    speed: float = 1.0,
) -> tuple[list[dict[str, Any]], bool]:
    """Build ``common_keyframes`` from a spec; returns (tracks, uniform_scale_on).

    Accepted forms: ``{"KFTypeAlpha": [[0, 0.0], [0.5, 1.0]]}`` or a list of
    ``{"property": "scale", "points": [...], "curve": "Line", "absolute": false}``.
    Pair points are ``[t_seconds, value]`` relative to segment start. Dict points accept
    ``t_us``/``t_ms``/``t_s`` plus ``value`` (or ``db`` for volume). Scale values are
    multipliers of the clip base scale unless ``absolute`` is true; ``volume_db`` values are
    converted from decibels to CapCut linear amplitude. When source_start_us is given
    (media segments) the times are mapped into CapCut's source keyframe space
    source_start_us + t * speed.
    """
    warnings = warnings if warnings is not None else []
    if not spec:
        return [], True
    entries: list[dict[str, Any]] = []
    if isinstance(spec, dict):
        for prop, points in spec.items():
            entries.append({"property": prop, "points": points})
    else:
        entries = [dict(e) for e in spec]

    out: list[dict[str, Any]] = []
    props: set[str] = set()
    for e in entries:
        raw_prop = str(e.get("property") or e.get("type") or "")
        prop = KEYFRAME_ALIASES.get(raw_prop, raw_prop)
        if prop not in KEYFRAME_PROPERTY_TYPES and not prop.startswith("KFType"):
            raise ValueError(f"Unknown keyframe property '{raw_prop}'")
        is_db = raw_prop == "volume_db" or bool(e.get("db"))
        curve_default = str(e.get("curve", "Line"))
        pts: dict[int, float] = {}
        curves: dict[int, str] = {}
        for raw_pt in e.get("points", []):
            t, v, c = _kf_time_us(raw_pt)
            if is_db and not (isinstance(raw_pt, dict) and "db" in raw_pt):
                v = db_to_linear(v)
            if prop in ("KFTypeScaleX", "KFTypeScaleY", "KFTypeScale") and not e.get("absolute", False):
                v = v * float(base_scale)
            if t < 0 or t > seg_duration_us:
                warnings.append(f"Keyframe {prop} time {t}us clamped into [0, {seg_duration_us}]")
                t = max(0, min(int(seg_duration_us), t))
            pts[t] = round(v, 6)
            curves[t] = c or curve_default
        if not pts:
            continue
        track = _make_keyframe_track(prop, sorted(pts.items()), curve=curve_default)
        for kf in track["keyframe_list"]:
            curve = curves.get(int(kf["time_offset"]), curve_default)
            kf["curveType"] = curve if curve in KEYFRAME_CURVES else "Line"
        _remap_keyframe_track(track, source_start_us=source_start_us, source_duration_us=source_duration_us, speed=speed)
        out.append(track)
        props.add(prop)
    uniform = not ("KFTypeScaleY" in props)
    return out, uniform


def ducking_keyframes(
    ducks: Sequence[dict[str, Any]],
    *,
    seg_start_us: int,
    seg_duration_us: int,
    base_volume: float,
    source_start_us: int | None = None,
    source_duration_us: int | None = None,
    speed: float = 1.0,
) -> dict[str, Any] | None:
    """KFTypeVolume ramps that dip the segment under voiceover windows (timeline seconds)."""
    if not ducks:
        return None
    pts: dict[int, float] = {0: base_volume}
    for d in ducks:
        s = int(round(float(d.get("start_s", 0.0)) * US_PER_SEC)) - seg_start_us
        e = int(round(float(d.get("end_s", 0.0)) * US_PER_SEC)) - seg_start_us
        ramp = int(round(float(d.get("ramp_ms", 200.0)) * 1000.0))
        low = base_volume * db_to_linear(float(d.get("db", -12.0)))
        for t, v in ((s - ramp, base_volume), (s, low), (e, low), (e + ramp, base_volume)):
            t = max(0, min(int(seg_duration_us), t))
            if t in pts and v > pts[t]:
                continue
            pts[t] = v
    pts.setdefault(int(seg_duration_us), base_volume)
    track = _make_keyframe_track("KFTypeVolume", [(t, round(v, 6)) for t, v in sorted(pts.items())])
    return _remap_keyframe_track(
        track, source_start_us=source_start_us, source_duration_us=source_duration_us, speed=speed
    )


def wire_transitions(
    segments: list[dict[str, Any]],
    clips: list[dict[str, Any]],
    materials: dict[str, list[Any]],
    warnings: list[str],
) -> int:
    """Attach ``clip['transition']`` to the OUTGOING segment's ``extra_material_refs``."""
    wired = 0
    for i, clip in enumerate(clips):
        cfg = clip.get("transition")
        if not cfg:
            continue
        if isinstance(cfg, str):
            cfg = {"name": cfg}
        if i >= len(segments) - 1:
            warnings.append(f"Transition on last clip {i} ignored (no incoming segment).")
            continue
        out_seg, in_seg = segments[i], segments[i + 1]
        dur = _cfg_duration_us(cfg, 500.0)
        dur = max(1, min(dur, _seg_dur(out_seg), _seg_dur(in_seg)))
        mat = make_transition_material(cfg, dur, warnings)
        materials["transitions"].append(mat)
        out_seg["extra_material_refs"].append(mat["id"])
        wired += 1
    return wired


# ---------------------------------------------------------------------------
# Timeline spec normalization
# ---------------------------------------------------------------------------

def _load_timeline_spec(timeline_spec: str | Path | dict[str, Any]) -> tuple[dict[str, Any], Path]:
    if isinstance(timeline_spec, dict):
        return timeline_spec, Path.cwd()
    p = Path(timeline_spec).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Timeline spec not found: {p}")
    return json.loads(p.read_text(encoding="utf-8-sig")), p.parent


def _resolve_media_path(raw: str, base_dir: Path) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    cand = (base_dir / p).resolve()
    if cand.exists():
        return cand
    return p.resolve()


def _first_present(raw: dict[str, Any], *keys: str) -> str | None:
    for k in keys:
        if k in raw and raw[k] is not None:
            return k
    return None


def _source_start_from_raw(raw: dict[str, Any]) -> int:
    """Source in-point from source_start_us/source_start_s/trim_in_ms/trim_in_s."""
    source_start_us = _to_us(raw, "source_start_us", "source_start_s", "trim_in_ms", default=0)
    if raw.get("trim_in_s") is not None:
        source_start_us = int(round(float(raw["trim_in_s"]) * US_PER_SEC))
    if source_start_us < 0:
        raise ValueError(f"Negative source in-point {source_start_us}us on clip {raw.get('path')!r}")
    return source_start_us


def _normalize_visual_clips(
    clips: list[dict[str, Any]],
    *,
    base_dir: Path,
    default_fit: str,
    warnings: list[str] | None = None,
) -> list[dict[str, Any]]:
    warnings = warnings if warnings is not None else []
    normalized: list[dict[str, Any]] = []
    cursor_us = 0
    for idx, raw in enumerate(clips):
        src_path = _resolve_media_path(str(raw["path"]), base_dir)
        probe = probe_media(src_path, raw)
        if probe.get("kind") not in ("video", "photo"):
            raise ValueError(
                f"Clip {idx} ({src_path.name}) is {probe.get('kind')!r} media; visual tracks need a video or photo."
            )
        source_start_us = _source_start_from_raw(raw)
        if probe["kind"] == "video" and source_start_us >= int(probe["duration_us"]):
            raise ValueError(
                f"Clip {idx} ({src_path.name}) in-point {source_start_us}us is at or past media end {probe['duration_us']}us."
            )
        dkey_us = _first_present(raw, "target_duration_us", "duration_us")
        dkey_s = _first_present(raw, "target_duration_s", "duration_s")
        if dkey_us or dkey_s:
            dur_us = _to_us(raw, dkey_us or "target_duration_us", dkey_s or "target_duration_s")
        elif _first_present(raw, "source_end_us", "source_end_s"):
            dur_us = max(1, _to_us(raw, "source_end_us", "source_end_s") - source_start_us)
        elif _first_present(raw, "target_end_us", "target_end_s"):
            t0 = _to_us(raw, "target_start_us", "target_start_s", default=cursor_us)
            dur_us = max(1, _to_us(raw, "target_end_us", "target_end_s") - t0)
        else:
            dur_us = probe["duration_us"] - source_start_us if probe["kind"] != "photo" else 3_000_000
        speed = float(raw.get("speed", 1.0))
        if speed <= 0:
            raise ValueError(f"Invalid speed {speed} on clip {idx}")
        source_dur_us = _to_us(raw, "source_duration_us", "source_duration_s", default=int(round(dur_us * speed)))
        if probe["kind"] == "video" and source_start_us + source_dur_us > probe["duration_us"]:
            source_dur_us = max(1, probe["duration_us"] - source_start_us)
            new_dur = max(1, int(round(source_dur_us / speed)))
            if new_dur != dur_us:
                warnings.append(
                    f"Clip {idx} ({src_path.name}) duration clamped from {dur_us}us to {new_dur}us at media end."
                )
            dur_us = new_dur
        skey_us = _first_present(raw, "target_start_us", "start_us")
        skey_s = _first_present(raw, "target_start_s", "start_s")
        if skey_us or skey_s:
            target_start_us = _to_us(raw, skey_us or "target_start_us", skey_s or "target_start_s")
        else:
            target_start_us = cursor_us
        cursor_us = max(cursor_us, target_start_us + dur_us)
        volume = raw.get("volume")
        if raw.get("volume_db") is not None:
            volume = db_to_linear(float(raw["volume_db"]))
        if volume is None:
            volume = 0.0 if raw.get("mute", False) else 1.0
        normalized.append(
            {
                "index": idx,
                "raw": raw,
                "src_path": src_path,
                "probe": probe,
                "source_start_us": source_start_us,
                "source_duration_us": source_dur_us,
                "target_start_us": target_start_us,
                "target_duration_us": dur_us,
                "speed": speed,
                "volume": float(volume),
                "fit": str(raw.get("fit", default_fit)),
                "scale": raw.get("scale"),
                "x": float(raw.get("x", 0.0)),
                "y": float(raw.get("y", 0.0)),
                "alpha": float(raw.get("alpha", 1.0)),
                "rotation": float(raw.get("rotation", 0.0)),
                "label": str(raw.get("label", src_path.stem)),
            }
        )
    normalized.sort(key=lambda c: c["target_start_us"])
    return normalized


def _pack_lanes(items: list[dict[str, Any]], start_key: str, dur_key: str) -> list[list[dict[str, Any]]]:
    lanes: list[list[dict[str, Any]]] = []
    for item in sorted(items, key=lambda x: x[start_key]):
        for lane in lanes:
            last = lane[-1]
            if last[start_key] + last[dur_key] <= item[start_key]:
                lane.append(item)
                break
        else:
            lanes.append([item])
    return lanes


def _style_from_preset(raw: dict[str, Any], default_style: str = "headline") -> dict[str, Any]:
    name = str(raw.get("style", default_style))
    preset = dict(PRECISION_NOIR_PRESETS.get(name, PRECISION_NOIR_PRESETS[default_style]))
    for k in (
        "color", "font_size", "bold", "alignment", "has_shadow", "shadow_color", "shadow_alpha",
        "shadow_distance", "border_color", "border_width", "background_color", "background_alpha",
        "x", "y", "line_max_width",
    ):
        if k in raw and raw[k] is not None:
            preset[k] = raw[k]
    return preset


def make_text_material_from_style(text: str, style: dict[str, Any], font_path: str) -> dict[str, Any]:
    return _make_text_material(
        _capcut_uuid(),
        text,
        font_path=font_path,
        font_size=float(style["font_size"]),
        color=str(style["color"]),
        bold=bool(style["bold"]),
        alignment=int(style["alignment"]),
        has_shadow=bool(style["has_shadow"]),
        shadow_color=str(style["shadow_color"]),
        shadow_alpha=float(style["shadow_alpha"]),
        shadow_distance=float(style["shadow_distance"]),
        border_color=str(style["border_color"]),
        border_width=float(style["border_width"]),
        background_color=str(style["background_color"]),
        background_alpha=float(style["background_alpha"]),
        line_max_width=float(style.get("line_max_width", 0.78)),
    )


def make_text_segment(
    materials: dict[str, list[Any]],
    text: str,
    style: dict[str, Any],
    *,
    font_path: str,
    start_us: int,
    duration_us: int,
    render_index: int,
    track_render_index: int,
    attribute: int = 0,
) -> dict[str, Any]:
    mat = make_text_material_from_style(text, style, font_path)
    materials["texts"].append(mat)
    companions = _add_text_companions(materials)
    return _make_segment(
        material_id=mat["id"],
        source_start_us=0,
        source_duration_us=duration_us,
        target_start_us=start_us,
        target_duration_us=duration_us,
        extra_material_refs=companions,
        render_index=render_index,
        track_render_index=track_render_index,
        is_text=True,
        x=float(style["x"]),
        y=float(style["y"]),
        track_attribute=attribute,
    )


def _flags(cfg: dict[str, Any] | None) -> tuple[bool, bool]:
    cfg = cfg or {}
    return bool(cfg.get("muted", False)), bool(cfg.get("hidden", False))


def _plan_tracks(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """Normalize either the explicit ``tracks`` list or the legacy per-kind keys."""
    if isinstance(spec.get("tracks"), list):
        plan = []
        for t in spec["tracks"]:
            kind = str(t.get("kind") or t.get("type") or "")
            kind = {"video": "main", "broll": "overlay", "pip": "overlay", "subtitle": "text"}.get(kind, kind)
            if kind not in ("main", "overlay", "text", "audio"):
                raise ValueError(f"Unknown track kind '{kind}'")
            plan.append(
                {
                    "kind": kind,
                    "name": str(t.get("name", "")),
                    "muted": bool(t.get("muted", False)),
                    "hidden": bool(t.get("hidden", False)),
                    "clips": list(t.get("clips", t.get("segments", []))),
                }
            )
        if sum(1 for t in plan if t["kind"] == "main") > 1:
            raise ValueError("Only one main video track is allowed.")
        return plan
    flags = spec.get("track_flags", {}) or {}
    plan = []
    for kind, keys in (
        ("main", ("video_track", "videos")),
        ("overlay", ("overlay_track", "overlays")),
        ("text", ("text_track", "texts")),
        ("audio", ("audio_track", "audios")),
    ):
        clips = spec.get(keys[0], spec.get(keys[1], []))
        if isinstance(clips, dict):
            clips = [clips]
        muted, hidden = _flags(flags.get(kind))
        if clips or kind == "main":
            plan.append({"kind": kind, "name": "", "muted": muted, "hidden": hidden, "clips": list(clips or [])})
    return plan


# ---------------------------------------------------------------------------
# compile_draft
# ---------------------------------------------------------------------------

def _is_capcut_running() -> bool:
    """Best-effort check whether CapCut.exe is running on Windows (never raises)."""
    if os.name != "nt":
        return False
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq CapCut.exe", "/NH"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            shell=False,
        )
        return "capcut.exe" in (proc.stdout or "").lower()
    except Exception:
        return False


def compile_draft(
    timeline_spec: str | Path | dict[str, Any],
    out_dir: str | Path,
    *,
    register_root_meta: bool = False,
    beat_map_path: str | Path | None = None,
    root_meta_path: str | Path | None = None,
    drafts_root: str | Path | None = None,
    font_path: str | Path | None = None,
    include_review_burnin: bool = False,
) -> dict[str, Any]:
    """Compile a timeline spec into a complete CapCut Desktop 9.2.8 project folder.

    ``drafts_root``: when ``out_dir`` is a bare name (no separators) it is created under
    this folder (default: CapCut's configured drafts folder).
    """
    from .beats import load_beat_markers_us

    spec, base_dir = _load_timeline_spec(timeline_spec)
    out_path = Path(out_dir)
    if _is_bare_name(out_dir):
        out_path = Path(drafts_root if drafts_root is not None else default_drafts_root()) / out_path
    out_path = out_path.resolve()
    guard_output_draft_dir(out_path)
    if register_root_meta:
        _guard_root_meta_path(Path(root_meta_path) if root_meta_path else default_root_meta_path())
    warnings: list[str] = []
    prior_marker = read_generated_marker(out_path) if (out_path / GENERATED_MARKER).is_file() else {}

    project_name = str(spec.get("name") or out_path.name)
    canvas = spec.get("canvas", {}) or {}
    width = int(canvas.get("width", spec.get("width", 1920)))
    height = int(canvas.get("height", spec.get("height", 1080)))
    fps = float(canvas.get("fps", spec.get("fps", 30.0)))
    ratio = str(canvas.get("ratio", "16:9" if width >= height else "9:16"))

    beat_src: Any = beat_map_path or spec.get("beat_map_path")
    if beat_src is None and isinstance(spec.get("beats_us"), list):
        beat_src = {"beats_us": spec["beats_us"]}
    elif beat_src is None and isinstance(spec.get("beats_s"), list):
        beat_src = {"beats_s": spec["beats_s"]}
    elif beat_src is None and isinstance(spec.get("beats"), list):
        beat_src = spec["beats"]
    if isinstance(beat_src, str) and not Path(beat_src).is_absolute():
        beat_src = _resolve_media_path(beat_src, base_dir)
    global_beats_us = load_beat_markers_us(beat_src)

    out_path.mkdir(parents=True, exist_ok=True)
    resources_dir = out_path / "Resources"
    for sub in ("video", "overlays", "audio"):
        (resources_dir / sub).mkdir(parents=True, exist_ok=True)
    (out_path / "Timelines").mkdir(parents=True, exist_ok=True)

    # Rebuilds of a generated draft keep their ids so CapCut's root_meta entry and any
    # open project references stay valid.
    prior_draft_id = str(prior_marker.get("draft_id") or "")
    prior_timeline_id = str(prior_marker.get("timeline_id") or "")
    draft_id = prior_draft_id if is_safe_timeline_id(prior_draft_id) else _capcut_uuid()
    timeline_id = prior_timeline_id if is_safe_timeline_id(prior_timeline_id) else _capcut_uuid()
    draft = _make_base_draft_content(timeline_id, project_name, width, height, fps, ratio)
    materials = draft["materials"]

    copied_cache: dict[str, Path] = {}
    meta_materials_type0: list[dict[str, Any]] = []
    meta_virtual_children: list[dict[str, str]] = []
    meta_ids_by_path: dict[str, str] = {}
    total_bytes = 0
    now_sec = int(time.time())
    now_us = int(time.time() * US_PER_SEC)

    def register_meta_file(local_file: Path, metetype: str, duration_us: int, w: int, h: int) -> str:
        nonlocal total_bytes
        fwd = _fwd_path(local_file)
        if fwd in meta_ids_by_path:
            return meta_ids_by_path[fwd]
        local_id = str(uuid.uuid4())
        meta_ids_by_path[fwd] = local_id
        total_bytes += local_file.stat().st_size if local_file.is_file() else 0
        meta_materials_type0.append(
            {
                "ai_group_type": "",
                "create_time": now_sec,
                "duration": int(duration_us),
                "enter_from": 0,
                "extra_info": local_file.name,
                "file_Path": fwd,
                "height": int(h),
                "id": local_id,
                "import_time": now_sec,
                "import_time_ms": now_us,
                "item_source": 1,
                "material_color_tag": "",
                "md5": "",
                "metetype": metetype,
                "roughcut_time_range": {"duration": -1, "start": -1},
                "sub_time_range": {"duration": -1, "start": -1},
                "type": 0,
                "width": int(w),
            }
        )
        meta_virtual_children.append({"child_id": local_id, "parent_id": ""})
        return local_id

    resolved_font = _pick_font(font_path or spec.get("font_path"))
    if not resolved_font:
        warnings.append("No bold font found; text uses CapCut's default font. Pass --font for Legends-Bold.ttf.")
    first_visual: Path | None = None
    tri = 0  # track_render_index counter
    scenes: list[dict[str, Any]] = []
    counts = {"transitions": 0, "animations": 0, "keyframe_tracks": 0}

    def build_visual_segment(clip: dict[str, Any], sub: str, render_index: int, attr: int) -> dict[str, Any]:
        nonlocal first_visual
        local_file = _copy_asset_into_resources(clip["src_path"], resources_dir / sub, copied_cache)
        if first_visual is None:
            first_visual = local_file
        probe = clip["probe"]
        register_meta_file(
            local_file,
            "photo" if probe["kind"] == "photo" else "video",
            5_000_000 if probe["kind"] == "photo" else probe["duration_us"],
            probe["width"],
            probe["height"],
        )
        mat_id = _capcut_uuid()
        materials["videos"].append(
            _make_video_material(
                mat_id, _fwd_path(local_file), local_file.name, probe["kind"], probe["width"],
                probe["height"], probe["duration_us"], probe["has_audio"],
            )
        )
        companions = _add_video_companions(materials, speed=clip["speed"])
        if clip["scale"] is not None:
            base_scale = float(clip["scale"])
        elif clip["fit"] == "cover":
            base_scale = _compute_cover_scale(probe["width"], probe["height"], width, height)
        else:
            base_scale = 1.0
        raw = clip["raw"]
        kf_space = {
            "source_start_us": clip["source_start_us"],
            "source_duration_us": clip["source_duration_us"],
            "speed": clip["speed"],
        }
        kfs, uniform = build_keyframes(
            raw.get("keyframes"), seg_duration_us=clip["target_duration_us"], base_scale=base_scale,
            warnings=warnings, **kf_space,
        )
        punch = raw.get("scale_punch")
        if punch:
            if any(k["property_type"] == "KFTypeScaleX" for k in kfs):
                warnings.append(f"Clip {clip['index']}: explicit KFTypeScaleX keyframes override scale_punch.")
            else:
                trk = scale_punch_track(punch, base_scale, clip["target_duration_us"], **kf_space)
                if trk:
                    kfs.append(trk)
        counts["keyframe_tracks"] += len(kfs)
        seg = _make_segment(
            material_id=mat_id,
            source_start_us=clip["source_start_us"],
            source_duration_us=clip["source_duration_us"],
            target_start_us=clip["target_start_us"],
            target_duration_us=clip["target_duration_us"],
            extra_material_refs=companions,
            render_index=render_index,
            track_render_index=tri,
            speed=clip["speed"],
            volume=clip["volume"],
            scale_x=base_scale,
            scale_y=base_scale,
            x=clip["x"],
            y=clip["y"],
            alpha=clip["alpha"],
            rotation=clip["rotation"],
            common_keyframes=kfs,
            track_attribute=attr,
            visible=not bool(raw.get("hidden", False)),
            uniform_scale_on=uniform,
        )
        counts["animations"] += apply_animations(
            materials, seg, raw, panel="video", material_type="video", warnings=warnings
        )
        return seg

    plan = _plan_tracks(spec)
    main_plan = next((t for t in plan if t["kind"] == "main"), {"clips": [], "muted": False, "hidden": False, "name": ""})
    main_clips = _normalize_visual_clips(main_plan["clips"], base_dir=base_dir, default_fit="cover", warnings=warnings)
    main_attr = track_attribute(muted=main_plan["muted"], hidden=main_plan["hidden"])
    main_track = _new_track("video", TRACK_FLAG_MAIN, name=main_plan["name"], muted=main_plan["muted"], hidden=main_plan["hidden"])
    for clip in main_clips:
        main_track["segments"].append(build_visual_segment(clip, "video", 0, main_attr))
    counts["transitions"] += wire_transitions(main_track["segments"], [c["raw"] for c in main_clips], materials, warnings)
    draft["tracks"].append(main_track)
    tri += 1
    for i, (clip, seg) in enumerate(zip(main_clips, main_track["segments"])):
        scenes.append(
            {
                "scene_id": scene_id(i),
                "segment_id": seg["id"],
                "label": clip["label"],
                "start_s": round(clip["target_start_us"] / US_PER_SEC, 6),
                "duration_s": round(clip["target_duration_us"] / US_PER_SEC, 6),
            }
        )

    # Overlay / B-roll lanes (flag=2)
    for tp in [t for t in plan if t["kind"] == "overlay"]:
        ov_clips = _normalize_visual_clips(tp["clips"], base_dir=base_dir, default_fit="contain", warnings=warnings)
        attr = track_attribute(muted=tp["muted"], hidden=tp["hidden"])
        for lane_idx, lane in enumerate(_pack_lanes(ov_clips, "target_start_us", "target_duration_us")):
            tr = _new_track("video", TRACK_FLAG_OVERLAY, name=tp["name"], muted=tp["muted"], hidden=tp["hidden"])
            for clip in lane:
                tr["segments"].append(build_visual_segment(clip, "overlays", lane_idx + 1, attr))
            counts["transitions"] += wire_transitions(tr["segments"], [c["raw"] for c in lane], materials, warnings)
            draft["tracks"].append(tr)
            tri += 1

    # Center statements carried by main clips (clip["statement"]) on their own text track
    statement_track_id = ""
    statement_items = [(c, c["raw"].get("statement")) for c in main_clips if c["raw"].get("statement")]
    if statement_items:
        st_flags = (spec.get("track_flags", {}) or {}).get("statements")
        st_muted, st_hidden = _flags(st_flags)
        st_attr = track_attribute(muted=st_muted, hidden=st_hidden)
        st_track = _new_track("text", TRACK_FLAG_TEXT, name=STATEMENT_TRACK_NAME, muted=st_muted, hidden=st_hidden)
        for clip, statement in statement_items:
            sraw = statement if isinstance(statement, dict) else {"text": str(statement)}
            style = _style_from_preset(sraw, "center_statement")
            seg = make_text_segment(
                materials, str(sraw["text"]), style,
                font_path=_pick_font(sraw.get("font_path")) if sraw.get("font_path") else resolved_font,
                start_us=clip["target_start_us"], duration_us=clip["target_duration_us"],
                render_index=14000, track_render_index=tri, attribute=st_attr,
            )
            counts["animations"] += apply_animations(materials, seg, sraw, panel="text", material_type="", warnings=warnings)
            st_track["segments"].append(seg)
        statement_track_id = st_track["id"]
        draft["tracks"].append(st_track)
        tri += 1

    # Free text tracks (flag=1), auto-laned
    for tp in [t for t in plan if t["kind"] == "text"]:
        norm_texts: list[dict[str, Any]] = []
        for raw in tp["clips"]:
            t_start = _to_us(
                raw,
                "target_start_us" if "target_start_us" in raw else "start_us",
                "target_start_s" if "target_start_s" in raw else "start_s",
            )
            if _first_present(raw, "target_duration_us", "target_duration_s", "duration_us", "duration_s"):
                t_dur = _to_us(
                    raw,
                    "target_duration_us" if "target_duration_us" in raw else "duration_us",
                    "target_duration_s" if "target_duration_s" in raw else "duration_s",
                )
            else:
                t_end = _to_us(
                    raw,
                    "target_end_us" if "target_end_us" in raw else "end_us",
                    "target_end_s" if "target_end_s" in raw else "end_s",
                )
                t_dur = max(1, t_end - t_start)
            norm_texts.append({"raw": raw, "start": t_start, "dur": t_dur})
        attr = track_attribute(muted=tp["muted"], hidden=tp["hidden"])
        for lane_idx, lane in enumerate(_pack_lanes(norm_texts, "start", "dur")):
            tr = _new_track("text", TRACK_FLAG_TEXT, name=tp["name"], muted=tp["muted"], hidden=tp["hidden"])
            for item in lane:
                raw = item["raw"]
                style = _style_from_preset(raw)
                seg = make_text_segment(
                    materials, str(raw["text"]), style,
                    font_path=_pick_font(raw.get("font_path")) if raw.get("font_path") else resolved_font,
                    start_us=item["start"], duration_us=item["dur"],
                    render_index=14000 + lane_idx, track_render_index=tri, attribute=attr,
                )
                kfs, uniform = build_keyframes(raw.get("keyframes"), seg_duration_us=item["dur"], warnings=warnings)
                seg["common_keyframes"] = kfs
                seg["uniform_scale"]["on"] = uniform
                counts["keyframe_tracks"] += len(kfs)
                counts["animations"] += apply_animations(materials, seg, raw, panel="text", material_type="", warnings=warnings)
                tr["segments"].append(seg)
            draft["tracks"].append(tr)
            tri += 1

    # Toggleable scene ID review burn-in track
    burnin_track_id = ""
    if (include_review_burnin or bool(spec.get("review_burnin", False))) and main_clips:
        b_flags = (spec.get("track_flags", {}) or {}).get("burnin")
        b_muted, b_hidden = _flags(b_flags)
        b_attr = track_attribute(muted=b_muted, hidden=b_hidden)
        b_track = _new_track("text", TRACK_FLAG_TEXT, name=BURNIN_TRACK_NAME, muted=b_muted, hidden=b_hidden)
        style = dict(PRECISION_NOIR_PRESETS["review_badge"])
        for i, clip in enumerate(main_clips):
            b_track["segments"].append(
                make_text_segment(
                    materials, scene_badge_text(i, clip["target_duration_us"]), style,
                    font_path=resolved_font, start_us=clip["target_start_us"],
                    duration_us=clip["target_duration_us"], render_index=15000,
                    track_render_index=tri, attribute=b_attr,
                )
            )
        burnin_track_id = b_track["id"]
        draft["tracks"].append(b_track)
        tri += 1

    # Audio lanes with native yellow user_beats markers, fades and ducking
    visual_end = recompute_duration(draft)
    audio_plans = [t for t in plan if t["kind"] == "audio"]
    first_audio = True
    for tp in audio_plans:
        norm_audios: list[dict[str, Any]] = []
        for raw in tp["clips"]:
            src_path = _resolve_media_path(str(raw["path"]), base_dir)
            probe = probe_media(src_path, raw)
            src_start = _source_start_from_raw(raw)
            if src_start >= int(probe["duration_us"]):
                raise ValueError(
                    f"Audio clip {src_path.name} in-point {src_start}us is at or past media end {probe['duration_us']}us."
                )
            t_start = _to_us(
                raw,
                "target_start_us" if "target_start_us" in raw else "start_us",
                "target_start_s" if "target_start_s" in raw else "start_s",
                default=0,
            )
            if _first_present(raw, "target_duration_us", "target_duration_s", "duration_us", "duration_s"):
                dur = _to_us(
                    raw,
                    "target_duration_us" if "target_duration_us" in raw else "duration_us",
                    "target_duration_s" if "target_duration_s" in raw else "duration_s",
                )
            elif visual_end > t_start:
                dur = min(probe["duration_us"] - src_start, visual_end - t_start)
            else:
                dur = probe["duration_us"] - src_start
            if dur > probe["duration_us"] - src_start:
                warnings.append(
                    f"Audio clip {src_path.name} duration clamped from {dur}us to {probe['duration_us'] - src_start}us at media end."
                )
            dur = max(1, min(dur, probe["duration_us"] - src_start))
            seg_beats_src = raw.get("beat_map_path") or raw.get("user_beats_us") or raw.get("beats_us")
            if raw.get("beats_s") is not None:
                seg_beats_src = {"beats_s": raw["beats_s"]}
            if isinstance(seg_beats_src, list):
                seg_beats_src = {"beats_us": seg_beats_src}
            if isinstance(seg_beats_src, str) and not Path(seg_beats_src).is_absolute():
                seg_beats_src = _resolve_media_path(seg_beats_src, base_dir)
            if seg_beats_src is not None:
                beats_us = load_beat_markers_us(seg_beats_src)
            else:
                beats_us = global_beats_us if first_audio else []
            first_audio = False
            beats_us = [b for b in beats_us if 0 <= b <= probe["duration_us"]]
            volume = raw.get("volume", 1.0)
            if raw.get("volume_db") is not None:
                volume = db_to_linear(float(raw["volume_db"]))
            norm_audios.append(
                {
                    "raw": raw, "src_path": src_path, "probe": probe, "source_start_us": src_start,
                    "target_start_us": t_start, "duration_us": dur, "volume": float(volume),
                    "fade_in_us": int(round(float(raw.get("fade_in_ms", 0)) * 1000.0)),
                    "fade_out_us": int(round(float(raw.get("fade_out_ms", 0)) * 1000.0)),
                    "user_beats_us": beats_us,
                }
            )
        attr = track_attribute(muted=tp["muted"], hidden=tp["hidden"])
        for lane in _pack_lanes(norm_audios, "target_start_us", "duration_us"):
            tr = _new_track("audio", TRACK_FLAG_MAIN, name=tp["name"], muted=tp["muted"], hidden=tp["hidden"])
            for item in lane:
                local_file = _copy_asset_into_resources(item["src_path"], resources_dir / "audio", copied_cache)
                probe = item["probe"]
                meta_id = register_meta_file(local_file, "music", probe["duration_us"], 0, 0)
                mat_id = _capcut_uuid()
                materials["audios"].append(
                    _make_audio_material(mat_id, _fwd_path(local_file), local_file.name, probe["duration_us"], meta_id)
                )
                companions = _add_audio_companions(
                    materials, user_beats_us=item["user_beats_us"],
                    fade_in_us=item["fade_in_us"], fade_out_us=item["fade_out_us"],
                )
                kf_space = {
                    "source_start_us": item["source_start_us"],
                    "source_duration_us": item["duration_us"],
                    "speed": 1.0,
                }
                kfs, _ = build_keyframes(
                    item["raw"].get("keyframes"), seg_duration_us=item["duration_us"], warnings=warnings, **kf_space
                )
                duck = ducking_keyframes(
                    item["raw"].get("duck") or [], seg_start_us=item["target_start_us"],
                    seg_duration_us=item["duration_us"], base_volume=item["volume"], **kf_space,
                )
                if duck is not None:
                    kfs = [k for k in kfs if k["property_type"] != "KFTypeVolume"] + [duck]
                counts["keyframe_tracks"] += len(kfs)
                seg = _make_segment(
                    material_id=mat_id,
                    source_start_us=item["source_start_us"],
                    source_duration_us=item["duration_us"],
                    target_start_us=item["target_start_us"],
                    target_duration_us=item["duration_us"],
                    extra_material_refs=companions,
                    render_index=0,
                    track_render_index=tri,
                    is_audio=True,
                    volume=item["volume"],
                    common_keyframes=kfs,
                    track_attribute=attr,
                )
                tr["segments"].append(seg)
            draft["tracks"].append(tr)
            tri += 1

    max_end_us = recompute_duration(draft)
    cover_ok = _write_companion_files(
        out_path,
        draft=draft,
        draft_id=draft_id,
        timeline_id=timeline_id,
        project_name=project_name,
        meta_materials_type0=meta_materials_type0,
        meta_virtual_children=meta_virtual_children,
        total_materials_bytes=total_bytes,
        max_end_us=max_end_us,
        now_sec=now_sec,
        now_us=now_us,
        first_visual_file=first_visual,
    )
    save_draft_content(out_path, draft, touch_meta=False)
    pruned = _prune_stale_timelines(out_path, keep=timeline_id) if prior_marker else []
    if pruned:
        warnings.append(f"Removed stale timeline folders from a previous build: {pruned}")
    write_generated_marker(
        out_path,
        {
            "generator": "legends-capcut",
            "capcut_version": CAPCUT_APP_VERSION,
            "schema_version": CAPCUT_SCHEMA_VERSION,
            "new_version": CAPCUT_NEW_VERSION,
            "draft_id": draft_id,
            "timeline_id": timeline_id,
            "created_unix": now_sec,
            "font_path": resolved_font,
            "canvas": {"width": width, "height": height, "fps": fps, "ratio": ratio},
            "main_track_id": main_track["id"],
            "statement_track_id": statement_track_id,
            "burnin_track_id": burnin_track_id,
            "scenes": [{"scene_id": s["scene_id"], "segment_id": s["segment_id"], "label": s["label"]} for s in scenes],
        },
    )

    root_meta_receipt = None
    if register_root_meta:
        if _is_capcut_running():
            warnings.append(
                "CapCut Desktop is currently running and caches root_meta_info.json in memory; "
                "close CapCut before --register or restart CapCut so the new project appears in Home."
            )
        target = Path(root_meta_path) if root_meta_path else default_root_meta_path()
        root_meta_receipt = _register_in_root_meta(
            target, draft_id=draft_id, draft_name=project_name, draft_dir=out_path,
            duration_us=max_end_us, materials_size_bytes=total_bytes, now_us=now_us,
        )

    validation = validate_draft(out_path)
    return {
        "ok": bool(validation["ok"]),
        "draft_dir": str(out_path),
        "draft_id": draft_id,
        "timeline_id": timeline_id,
        "name": project_name,
        "capcut_version": CAPCUT_APP_VERSION,
        "schema_version": CAPCUT_SCHEMA_VERSION,
        "new_version": CAPCUT_NEW_VERSION,
        "canvas": {"width": width, "height": height, "fps": fps, "ratio": ratio},
        "duration_us": max_end_us,
        "duration_s": round(max_end_us / float(US_PER_SEC), 6),
        "track_count": len(draft["tracks"]),
        "scenes": scenes,
        "counts": {
            "videos": len(materials["videos"]),
            "audios": len(materials["audios"]),
            "texts": len(materials["texts"]),
            "transitions": counts["transitions"],
            "animations": counts["animations"],
            "keyframe_tracks": counts["keyframe_tracks"],
            "user_beat_markers": sum(len(b.get("user_beats", [])) for b in materials["beats"]),
        },
        "font_path": resolved_font,
        "cover_generated": cover_ok,
        "root_meta_registration": root_meta_receipt,
        "validation": {k: validation[k] for k in ("ok", "error_count", "warning_count", "errors")},
        "warnings": warnings,
    }


build_draft = compile_draft


# ---------------------------------------------------------------------------
# inspect_draft (read-only, works on any draft including protected ones)
# ---------------------------------------------------------------------------

def resolve_media_path(raw_path: str, draft_dir: Path) -> Path:
    """Expand ``##_draftpath_placeholder_*_##`` paths; raise ``ValueError`` if they escape ``draft_dir``."""
    m = PLACEHOLDER_RE.match(raw_path or "")
    if m:
        base = Path(draft_dir).resolve()
        resolved = (base / m.group(1)).resolve()
        if not resolved.is_relative_to(base):
            raise ValueError(f"Draft placeholder path {raw_path!r} escapes the draft folder {base}.")
        return resolved
    return Path(raw_path)


def _display_media_path(raw_path: str, draft_dir: Path) -> str:
    try:
        return str(resolve_media_path(raw_path, draft_dir))
    except ValueError:
        return ""


def _media_exists(raw_path: str, draft_dir: Path) -> bool:
    try:
        return resolve_media_path(raw_path, draft_dir).is_file()
    except (ValueError, OSError):
        return False


def _track_role(tr: dict[str, Any], is_main: bool) -> str:
    if tr.get("name") == BURNIN_TRACK_NAME:
        return "review_burnin"
    if tr.get("name") == STATEMENT_TRACK_NAME:
        return "statements"
    kind = tr.get("type")
    if kind == "video":
        return "main" if is_main else "overlay"
    return str(kind or "unknown")


def inspect_draft(draft_dir: str | Path) -> dict[str, Any]:
    content, info = load_draft_content(draft_dir)
    d_dir: Path = info["draft_dir"]
    idx = material_index(content)
    main_i, main = find_main_track(content)
    marker = read_generated_marker(d_dir)

    tracks_out: list[dict[str, Any]] = []
    texts: list[dict[str, Any]] = []
    transitions: list[dict[str, Any]] = []
    animations: list[dict[str, Any]] = []
    keyframes: list[dict[str, Any]] = []
    broken: list[dict[str, Any]] = []
    missing_media: list[str] = []

    for ti, tr in enumerate(content.get("tracks", [])):
        dec = decode_track_attribute(tr.get("attribute", 0))
        tracks_out.append(
            {
                "index": ti,
                "id": tr.get("id"),
                "type": tr.get("type"),
                "flag": tr.get("flag", 0),
                "role": _track_role(tr, ti == main_i),
                "name": tr.get("name", ""),
                "attribute": dec["attribute"],
                "muted": dec["muted"],
                "hidden": dec["hidden"],
                "segment_count": len(tr.get("segments", [])),
            }
        )
        for seg in tr.get("segments", []):
            sid = seg.get("id")
            if seg.get("material_id") not in idx:
                broken.append({"track_index": ti, "segment_id": sid, "ref": seg.get("material_id"), "field": "material_id"})
            for ref in seg.get("extra_material_refs", []):
                bucket, mat = idx.get(ref, (None, None))
                if mat is None:
                    broken.append({"track_index": ti, "segment_id": sid, "ref": ref, "field": "extra_material_refs"})
                elif bucket == "transitions":
                    transitions.append(
                        {"track_index": ti, "segment_id": sid, "name": mat.get("name"), "effect_id": mat.get("effect_id"),
                         "duration_s": round(int(mat.get("duration", 0)) / US_PER_SEC, 6), "is_overlap": mat.get("is_overlap")}
                    )
                elif bucket == "material_animations":
                    for a in mat.get("animations", []):
                        animations.append(
                            {"track_index": ti, "segment_id": sid, "type": a.get("type"), "name": a.get("name"),
                             "effect_id": a.get("id"), "start_s": round(int(a.get("start", 0)) / US_PER_SEC, 6),
                             "duration_s": round(int(a.get("duration", 0)) / US_PER_SEC, 6)}
                        )
            for kf in seg.get("common_keyframes", []) or []:
                klist = kf.get("keyframe_list", [])
                keyframes.append(
                    {"track_index": ti, "segment_id": sid, "property": kf.get("property_type"), "count": len(klist),
                     "values": [((p.get("values") or [None])[0]) for p in klist][:8]}
                )
            if tr.get("type") == "text":
                _, mat = idx.get(seg.get("material_id"), (None, None))
                texts.append(
                    {"track_index": ti, "segment_id": sid, "track_name": tr.get("name", ""),
                     "text": text_of_material(mat) if mat else "",
                     "start_s": round(_seg_start(seg) / US_PER_SEC, 6), "duration_s": round(_seg_dur(seg) / US_PER_SEC, 6)}
                )

    for bucket in ("videos", "audios", "images"):
        for m in (content.get("materials") or {}).get(bucket, []):
            p = m.get("path", "")
            if p and not _media_exists(p, d_dir):
                missing_media.append(p)

    statements_by_range: dict[tuple[int, int], str] = {}
    for tr in content.get("tracks", []):
        if tr.get("type") != "text" or tr.get("name") == BURNIN_TRACK_NAME:
            continue
        for seg in tr.get("segments", []):
            _, mat = idx.get(seg.get("material_id"), (None, None))
            key = (_seg_start(seg), _seg_dur(seg))
            if mat and key not in statements_by_range:
                statements_by_range[key] = text_of_material(mat)

    scenes: list[dict[str, Any]] = []
    for i, seg in enumerate(main_scene_segments(content)):
        _, mat = idx.get(seg.get("material_id"), (None, None))
        scale = ((seg.get("clip") or {}).get("scale") or {}).get("x")
        scenes.append(
            {
                "scene_id": scene_id(i),
                "segment_id": seg.get("id"),
                "material_id": seg.get("material_id"),
                "path": _display_media_path(mat.get("path", ""), d_dir) if mat else "",
                "kind": mat.get("type") if mat else None,
                "start_s": round(_seg_start(seg) / US_PER_SEC, 6),
                "duration_s": round(_seg_dur(seg) / US_PER_SEC, 6),
                "source_start_s": round(int((seg.get("source_timerange") or {}).get("start", 0)) / US_PER_SEC, 6),
                "speed": seg.get("speed", 1.0),
                "scale": scale,
                "visible": seg.get("visible", True),
                "statement": statements_by_range.get((_seg_start(seg), _seg_dur(seg)), ""),
                "transition_out": next((t["name"] for t in transitions if t["segment_id"] == seg.get("id")), None),
                "animations": [a["type"] for a in animations if a["segment_id"] == seg.get("id")],
                "keyframes": [k["property"] for k in keyframes if k["segment_id"] == seg.get("id")],
            }
        )

    beats = (content.get("materials") or {}).get("beats", [])
    beat_us = sorted({int(b) for bm in beats for b in (bm.get("user_beats") or [])})
    parity = None
    if info["timeline_content"] is not None and info["timeline_content"].is_file() and info["root_content"].is_file():
        try:
            parity = _read_json(info["timeline_content"]) == _read_json(info["root_content"])
        except (ValueError, OSError):
            parity = False
    canvas = content.get("canvas_config") or {}
    return {
        "ok": True,
        "draft_dir": str(d_dir),
        "source": str(info["source"]),
        "name": content.get("name", ""),
        "generated": bool(marker),
        "protected": _protected_ancestor(d_dir) is not None,
        "schema_version": content.get("version"),
        "new_version": content.get("new_version"),
        "app_version": (content.get("platform") or {}).get("app_version"),
        "canvas": {"width": canvas.get("width"), "height": canvas.get("height"), "ratio": canvas.get("ratio"), "fps": content.get("fps")},
        "duration_us": int(content.get("duration", 0)),
        "duration_s": round(int(content.get("duration", 0)) / US_PER_SEC, 6),
        "timelines": {"main_timeline_id": info["main_timeline_id"], "root_timeline_parity": parity},
        "tracks": tracks_out,
        "scenes": scenes,
        "texts": texts,
        "transitions": transitions,
        "animations": animations,
        "keyframes": keyframes,
        "beat_markers": {
            "count": len(beat_us),
            "first_s": [round(b / US_PER_SEC, 4) for b in beat_us[:16]],
        },
        "broken_refs": broken,
        "missing_media": missing_media,
    }


# ---------------------------------------------------------------------------
# validate_draft
# ---------------------------------------------------------------------------

def _validate_content_body(
    dc: dict[str, Any],
    d_dir: Path,
    errors: list[str],
    warnings: list[str],
    *,
    strict_keyframes: bool,
) -> dict[str, Any]:
    """Content-level checks shared by validate_draft and in-memory validate_content."""
    materials = dc.get("materials", {}) or {}
    missing_buckets = sorted(set(CAPCUT_928_MATERIAL_BUCKETS) - set(materials.keys()))
    if missing_buckets:
        errors.append(f"Missing required CapCut 9.2.8 material buckets: {missing_buckets}")

    mat_index: dict[str, tuple[str, dict[str, Any]]] = {}
    for bucket, arr in materials.items():
        if not isinstance(arr, list):
            errors.append(f"materials.{bucket} is not a list")
            continue
        for item in arr:
            if isinstance(item, dict) and "id" in item:
                mid = item["id"]
                if mid in mat_index:
                    errors.append(f"Duplicate material id {mid} in {bucket} and {mat_index[mid][0]}")
                mat_index[mid] = (bucket, item)

    for bucket in ("videos", "audios", "images"):
        for item in materials.get(bucket, []):
            if not isinstance(item, dict):
                continue
            p = item.get("path", "")
            if not p:
                if bucket == "videos" and item.get("type") in ("video", "photo"):
                    errors.append(f"Empty path in materials.{bucket} id={item.get('id')}")
            elif not _media_exists(p, d_dir):
                errors.append(f"Missing media file on disk ({bucket}): {p}")
            if "\\" in p:
                warnings.append(f"Backslash in CapCut material path ({bucket}): {p}")

    for txt in materials.get("texts", []):
        fp = txt.get("font_path", "")
        if fp and not _media_exists(fp, d_dir):
            errors.append(f"Missing font_path on text material {txt.get('id')}: {fp}")
        if not txt.get("force_apply_line_max_width", False):
            warnings.append(f"Text material {txt.get('id')} does not enable force_apply_line_max_width")
        try:
            parsed = json.loads(txt.get("content", ""))
            n = utf16_len(parsed.get("text", ""))
            styles = parsed.get("styles", [])
            if not styles:
                errors.append(f"Text material {txt.get('id')} has no styles")
            else:
                ends = []
                for st in styles:
                    rng = st.get("range")
                    if not (isinstance(rng, list) and len(rng) == 2 and 0 <= int(rng[0]) < int(rng[1]) <= n):
                        errors.append(f"Text material {txt.get('id')} has invalid UTF-16 range {rng} (len {n})")
                        break
                    ends.append(int(rng[1]))
                else:
                    if max(ends) != n:
                        errors.append(f"Text material {txt.get('id')} styles end at {max(ends)} != UTF-16 length {n}")
        except (ValueError, TypeError, AttributeError) as exc:
            errors.append(f"Invalid text content JSON on {txt.get('id')}: {exc}")

    total_user_beats = 0
    for b in materials.get("beats", []):
        ub = b.get("user_beats", [])
        if not isinstance(ub, list) or not all(isinstance(x, int) and x >= 0 for x in ub):
            errors.append(f"Invalid user_beats array on beats material {b.get('id')}")
        else:
            total_user_beats += len(ub)

    for tm in materials.get("transitions", []):
        if int(tm.get("duration", 0)) <= 0:
            errors.append(f"Transition {tm.get('id')} has non-positive duration")
        if tm.get("path") and not Path(tm["path"]).exists():
            warnings.append(f"Transition '{tm.get('name')}' cache path not found locally: {tm.get('path')}")

    computed_max_end = 0
    total_segments = 0
    broken_refs = 0
    overlaps = 0
    for ti, tr in enumerate(dc.get("tracks", [])):
        attr = int(tr.get("attribute", 0) or 0)
        if attr < 0 or attr > 3:
            warnings.append(f"Track[{ti}] attribute={attr} has unverified bits (expected 0..3)")
        segs = tr.get("segments", [])
        sorted_segs = sorted(segs, key=_seg_start)
        prev_end = 0
        for si, seg in enumerate(sorted_segs):
            total_segments += 1
            sid = seg.get("id")
            if int(seg.get("track_attribute", 0) or 0) != attr:
                errors.append(f"Track[{ti}] seg {sid} track_attribute={seg.get('track_attribute')} != track.attribute={attr}")
            t_range = seg.get("target_timerange") or {}
            t_start = int(t_range.get("start", -1))
            t_dur = int(t_range.get("duration", -1))
            if t_start < 0 or t_dur <= 0:
                errors.append(f"Track[{ti}] seg {sid} invalid target_timerange {t_range}")
            s_range = seg.get("source_timerange")
            if s_range is not None:
                if not isinstance(s_range, dict):
                    errors.append(f"Track[{ti}] seg {sid} invalid source_timerange {s_range}")
                    s_range = None
                elif int(s_range.get("start", -1)) < 0 or int(s_range.get("duration", -1)) <= 0:
                    errors.append(f"Track[{ti}] seg {sid} invalid source_timerange {s_range}")
            elif tr.get("type") != "text":
                errors.append(f"Track[{ti}] seg {sid} missing source_timerange on non-text track")
            if si > 0 and t_start < prev_end:
                overlaps += 1
                errors.append(f"Track[{ti}] ({tr.get('type')}) overlap: seg {sid} starts at {t_start} < prev_end {prev_end}")
            prev_end = max(prev_end, t_start + max(0, t_dur))
            computed_max_end = max(computed_max_end, prev_end)

            if seg.get("material_id") not in mat_index:
                broken_refs += 1
                errors.append(f"Track[{ti}] seg {sid} broken material_id {seg.get('material_id')}")
            for ref in seg.get("extra_material_refs", []):
                bucket, mat = mat_index.get(ref, (None, None))
                if mat is None:
                    broken_refs += 1
                    errors.append(f"Track[{ti}] seg {sid} broken extra_material_ref {ref}")
                elif bucket == "transitions" and si == len(sorted_segs) - 1:
                    warnings.append(f"Track[{ti}] seg {sid} carries a transition but is the last segment")
                elif bucket == "material_animations":
                    for a in mat.get("animations", []):
                        a_s, a_d = int(a.get("start", 0)), int(a.get("duration", 0))
                        if a_s < 0 or a_d <= 0 or a_s + a_d > t_dur:
                            errors.append(
                                f"Track[{ti}] seg {sid} animation '{a.get('name')}' ({a.get('type')}) out of bounds "
                                f"start={a_s} dur={a_d} seg_dur={t_dur}"
                            )
            for kf in seg.get("common_keyframes", []) or []:
                prop = str(kf.get("property_type", ""))
                if not prop.startswith("KFType"):
                    errors.append(f"Track[{ti}] seg {sid} keyframe has invalid property_type '{prop}'")
                elif prop not in KEYFRAME_PROPERTY_TYPES:
                    warnings.append(f"Track[{ti}] seg {sid} keyframe property {prop} is outside the verified core set")
                kf_lo, kf_hi = keyframe_window(seg)
                last_t = -1
                for pt in kf.get("keyframe_list", []):
                    off = int(pt.get("time_offset", -1))
                    if off < 0 or off <= last_t:
                        errors.append(
                            f"Track[{ti}] seg {sid} keyframe {prop} out-of-range/non-monotonic time_offset={off} "
                            f"(window={kf_lo}..{kf_hi})"
                        )
                    elif off < kf_lo or off > kf_hi:
                        msg = (
                            f"Track[{ti}] seg {sid} keyframe {prop} time_offset={off} outside the "
                            f"{'source' if s_range is not None else 'segment'} window {kf_lo}..{kf_hi}"
                        )
                        (errors if strict_keyframes else warnings).append(msg)
                    vals = pt.get("values")
                    if not isinstance(vals, list) or not vals or not all(isinstance(v, (int, float)) for v in vals):
                        errors.append(f"Track[{ti}] seg {sid} keyframe {prop} has non-numeric values {vals}")
                    last_t = off

    if int(dc.get("duration", -1)) != computed_max_end:
        errors.append(f"draft_content.duration ({dc.get('duration')}) != computed max segment end ({computed_max_end})")
    return {"duration_us": computed_max_end, "segments": total_segments, "broken_refs": broken_refs,
            "overlaps": overlaps, "user_beat_markers": total_user_beats}


def validate_content(content: dict[str, Any], draft_dir: str | Path, *, strict_keyframes: bool = True) -> dict[str, Any]:
    """Validate an in-memory draft_content (used before any write so failed edits never touch disk)."""
    errors: list[str] = []
    warnings: list[str] = []
    if content.get("version") != CAPCUT_SCHEMA_VERSION:
        errors.append(f"version={content.get('version')} != expected {CAPCUT_SCHEMA_VERSION}")
    stats = _validate_content_body(content, Path(draft_dir), errors, warnings, strict_keyframes=strict_keyframes)
    return {"ok": not errors, "error_count": len(errors), "warning_count": len(warnings),
            "errors": errors, "warnings": warnings, **stats}


def validate_draft(
    draft_dir: str | Path,
    *,
    reference_schema_path: str | Path | None = None,
    require_timelines: bool = True,
) -> dict[str, Any]:
    """Strict validator; a compiled draft must report ``error_count == 0``."""
    d_dir = resolve_draft_paths(draft_dir)["draft_dir"]
    dc_path = d_dir / "draft_content.json"
    dm_path = d_dir / "draft_meta_info.json"
    errors: list[str] = []
    warnings: list[str] = []
    if not dc_path.is_file():
        return {"ok": False, "draft_dir": str(d_dir), "error_count": 1, "warning_count": 0,
                "errors": [f"Missing draft_content.json at {dc_path}"], "warnings": []}
    if not dm_path.is_file():
        errors.append(f"Missing draft_meta_info.json at {dm_path}")
    try:
        dc = _read_json(dc_path)
    except ValueError as exc:
        return {"ok": False, "draft_dir": str(d_dir), "error_count": 1, "warning_count": 0,
                "errors": [f"draft_content.json is not valid JSON: {exc}"], "warnings": []}
    dm: dict[str, Any] = {}
    if dm_path.is_file():
        try:
            raw_dm = _read_json(dm_path)
        except ValueError as exc:
            errors.append(f"draft_meta_info.json is not valid JSON: {exc}")
        else:
            if isinstance(raw_dm, dict):
                dm = raw_dm
            else:
                errors.append(f"draft_meta_info.json must be a JSON object, got {type(raw_dm).__name__}")

    if dc.get("version") != CAPCUT_SCHEMA_VERSION:
        errors.append(f"version={dc.get('version')} != expected {CAPCUT_SCHEMA_VERSION}")
    if dc.get("new_version") != CAPCUT_NEW_VERSION:
        errors.append(f"new_version={dc.get('new_version')} != expected {CAPCUT_NEW_VERSION}")
    if not (dc_path.with_name("draft_content.json.bak")).is_file():
        warnings.append("Missing root draft_content.json.bak")

    timelines_ok = False
    tl_project_path = d_dir / "Timelines" / "project.json"
    if require_timelines:
        if not tl_project_path.is_file():
            errors.append(f"Missing CapCut 9.2.8 Timelines/project.json at {tl_project_path}")
        else:
            try:
                tl_proj = _read_json(tl_project_path)
                main_tid = str(tl_proj.get("main_timeline_id") or "")
                tl_dc_path = d_dir / "Timelines" / (main_tid if is_safe_timeline_id(main_tid) else "_") / "draft_content.json"
                if main_tid and not is_safe_timeline_id(main_tid):
                    errors.append(f"Timelines/project.json main_timeline_id {main_tid!r} is not a plain timeline id")
                elif not main_tid:
                    errors.append("Timelines/project.json missing main_timeline_id")
                elif not tl_dc_path.is_file():
                    errors.append(f"Missing Timelines/{main_tid}/draft_content.json")
                elif dc.get("id") and main_tid != dc.get("id"):
                    errors.append(f"Timelines main_timeline_id ({main_tid}) != draft_content.id ({dc.get('id')})")
                elif _read_json(tl_dc_path) != dc:
                    errors.append(f"Timelines/{main_tid}/draft_content.json is out of sync with root draft_content.json")
                else:
                    timelines_ok = True
                    if not tl_dc_path.with_name("draft_content.json.bak").is_file():
                        warnings.append(f"Missing Timelines/{main_tid}/draft_content.json.bak")
            except ValueError as exc:
                errors.append(f"Invalid Timelines JSON: {exc}")

    if reference_schema_path:
        ref = _read_json(Path(reference_schema_path))
        missing_top = sorted(set(ref.keys()) - set(dc.keys()))
        if missing_top:
            errors.append(f"Missing top-level keys vs reference: {missing_top}")
        missing_b = sorted(set((ref.get("materials") or {}).keys()) - set((dc.get("materials") or {}).keys()))
        if missing_b:
            errors.append(f"Missing materials.* buckets vs reference: {missing_b}")
        ref_seg = next((rt["segments"][0] for rt in ref.get("tracks", []) if rt.get("segments")), None)
        if ref_seg:
            ref_keys = set(ref_seg.keys())
            for ti, tr in enumerate(dc.get("tracks", [])):
                for si, seg in enumerate(tr.get("segments", [])):
                    miss = sorted(ref_keys - set(seg.keys()))
                    if miss:
                        errors.append(f"Track[{ti}].seg[{si}] missing segment keys vs reference: {miss}")
                        break

    generated = (d_dir / GENERATED_MARKER).is_file()
    stats = _validate_content_body(dc, d_dir, errors, warnings, strict_keyframes=generated)
    computed_max_end = stats["duration_us"]
    total_segments, broken_refs, overlaps = stats["segments"], stats["broken_refs"], stats["overlaps"]
    total_user_beats = stats["user_beat_markers"]
    if dm:
        try:
            meta_duration = int(dm.get("tm_duration", -1))
        except (TypeError, ValueError):
            errors.append(f"draft_meta_info.tm_duration ({dm.get('tm_duration')!r}) is not an integer")
        else:
            if meta_duration != computed_max_end:
                errors.append(f"draft_meta_info.tm_duration ({dm.get('tm_duration')}) != computed max segment end ({computed_max_end})")

    return {
        "ok": len(errors) == 0,
        "draft_dir": str(d_dir),
        "capcut_version": (dc.get("platform") or {}).get("app_version"),
        "schema_version": dc.get("version"),
        "new_version": dc.get("new_version"),
        "timelines_verified": timelines_ok,
        "duration_us": computed_max_end,
        "tracks": len(dc.get("tracks", [])),
        "segments": total_segments,
        "broken_refs": broken_refs,
        "overlaps": overlaps,
        "user_beat_markers": total_user_beats,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
    }
