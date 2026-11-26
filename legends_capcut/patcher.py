"""Surgical, atomic patching of generated CapCut drafts.

Every mutation:
  * refuses protected or non-generated drafts (``PermissionError``),
  * edits only the targeted scene / track and proves untouched tracks are byte-identical,
  * validates overlaps in memory before anything is written (``ValueError`` on conflict),
  * writes root ``draft_content.json`` + ``.bak`` and ``Timelines/<id>/`` + ``.bak`` atomically.

Close the project in CapCut first (return to Home): an open editor overwrites disk edits on save.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .draft import (
    BURNIN_TRACK_NAME,
    PRECISION_NOIR_PRESETS,
    STATEMENT_TRACK_NAME,
    TRACK_ATTR_HIDDEN,
    TRACK_ATTR_MUTED,
    TRACK_FLAG_TEXT,
    US_PER_SEC,
    _compute_cover_scale,
    _copy_asset_into_resources,
    _fwd_path,
    _new_track,
    _pick_font,
    _seg_dur,
    _seg_start,
    apply_track_attribute,
    decode_track_attribute,
    find_main_track,
    guard_generated_draft,
    keyframe_window,
    load_draft_content,
    main_scene_segments,
    make_text_segment,
    material_index,
    probe_media,
    read_generated_marker,
    rebase_out_animations,
    recompute_duration,
    save_draft_content,
    scale_punch_track,
    scene_badge_text,
    set_text_material_text,
    validate_content,
    validate_draft,
)


def _track_digest(track: dict[str, Any]) -> str:
    return json.dumps(track, sort_keys=True, ensure_ascii=False)


def parse_scene_id(scene_id: str | int) -> int:
    """``"S03"``, ``"s3"``, ``"3"`` or ``3`` to zero-based index 2."""
    if isinstance(scene_id, int):
        n = scene_id
    else:
        m = re.fullmatch(r"\s*[sS]?0*(\d+)\s*", str(scene_id))
        if not m:
            raise ValueError(f"Invalid scene id '{scene_id}' (expected S01, S02, ...)")
        n = int(m.group(1))
    if n < 1:
        raise ValueError(f"Scene ids start at S01, got '{scene_id}'")
    return n - 1


def _check_overlaps(content: dict[str, Any]) -> list[str]:
    problems = []
    for ti, tr in enumerate(content.get("tracks", [])):
        prev_end = None
        for seg in sorted(tr.get("segments", []), key=_seg_start):
            if prev_end is not None and _seg_start(seg) < prev_end:
                problems.append(f"track[{ti}] segment {seg.get('id')} starts at {_seg_start(seg)}us before previous end {prev_end}us")
            prev_end = max(prev_end or 0, _seg_start(seg) + _seg_dur(seg))
    return problems


def _clamp_keyframes(seg: dict[str, Any], new_dur: int | None = None) -> None:
    """Clamp keyframes into the segment's CapCut keyframe window.

    Media segments use the source window [src.start, src.start + src.duration]; free
    (text) segments use [0, target duration].
    """
    lo, hi = keyframe_window(seg)
    if seg.get("source_timerange") is None and new_dur is not None:
        lo, hi = 0, int(new_dur)
    for kf in seg.get("common_keyframes", []) or []:
        pts: dict[int, dict[str, Any]] = {}
        for p in kf.get("keyframe_list", []):
            t = max(lo, min(int(p.get("time_offset", 0)), hi))
            p["time_offset"] = t
            pts[t] = p
        kf["keyframe_list"] = [pts[t] for t in sorted(pts)]


def _shift_keyframes(seg: dict[str, Any], delta_us: int) -> None:
    """Move every keyframe by delta_us (source in-point moved, keep animation on the same frames of the cut)."""
    if not delta_us:
        return
    for kf in seg.get("common_keyframes", []) or []:
        for p in kf.get("keyframe_list", []):
            p["time_offset"] = int(p.get("time_offset", 0)) + int(delta_us)


def _set_duration(seg: dict[str, Any], new_dur: int, content: dict[str, Any]) -> None:
    seg["target_timerange"]["duration"] = int(new_dur)
    src = seg.get("source_timerange")
    if src is not None:
        speed = float(seg.get("speed", 1.0) or 1.0)
        src["duration"] = max(1, int(round(new_dur * speed)))
    _clamp_keyframes(seg, new_dur)
    rebase_out_animations(content, seg)


def _reindex_tracks(content: dict[str, Any]) -> None:
    """Keep segment.track_render_index equal to the track's position after inserts/removals."""
    for ti, tr in enumerate(content.get("tracks", [])):
        for s in tr.get("segments", []):
            if "track_render_index" in s:
                s["track_render_index"] = ti


def _remove_segment(content: dict[str, Any], track: dict[str, Any], seg: dict[str, Any]) -> int:
    """Remove seg from track plus any material no other segment references."""
    mine = {str(seg.get("material_id"))} | {str(r) for r in seg.get("extra_material_refs", [])}
    track["segments"] = [s for s in track.get("segments", []) if s is not seg]
    others: set[str] = set()
    for tr in content.get("tracks", []):
        for s in tr.get("segments", []):
            others.add(str(s.get("material_id")))
            others.update(str(r) for r in s.get("extra_material_refs", []))
    drop = mine - others
    removed = 0
    for bucket, arr in (content.get("materials") or {}).items():
        if isinstance(arr, list):
            keep = [m for m in arr if not (isinstance(m, dict) and str(m.get("id")) in drop)]
            removed += len(arr) - len(keep)
            content["materials"][bucket] = keep
    return removed


def _validate_before_write(content: dict[str, Any], d_dir: Path) -> None:
    """Validate the mutated content in memory; refuse to write anything that would fail."""
    report = validate_content(content, d_dir, strict_keyframes=True)
    if not report["ok"]:
        raise ValueError("Patch rejected, the result would not validate (nothing written): " + "; ".join(report["errors"][:5]))


def _clamp_transitions(content: dict[str, Any], main: dict[str, Any]) -> None:
    idx = material_index(content)
    segs = sorted(main.get("segments", []), key=_seg_start)
    for i, seg in enumerate(segs):
        for ref in seg.get("extra_material_refs", []):
            bucket, mat = idx.get(ref, (None, None))
            if bucket == "transitions" and mat is not None and i + 1 < len(segs):
                mat["duration"] = max(1, min(int(mat.get("duration", 0)), _seg_dur(seg), _seg_dur(segs[i + 1])))


def _find_track(content: dict[str, Any], name: str) -> tuple[int, dict[str, Any]] | tuple[None, None]:
    for i, tr in enumerate(content.get("tracks", [])):
        if tr.get("name") == name:
            return i, tr
    return None, None


def _register_meta_media(draft_dir: Path, local_file: Path, probe: dict[str, Any]) -> None:
    meta_path = draft_dir / "draft_meta_info.json"
    if not meta_path.is_file():
        return
    import time
    import uuid

    from .draft import _atomic_write_text, _read_json

    meta = _read_json(meta_path)
    fwd = _fwd_path(local_file)
    groups = meta.get("draft_materials") or []
    bucket = next((g for g in groups if g.get("type") == 0), None)
    if bucket is None:
        return
    if any(v.get("file_Path") == fwd for v in bucket.get("value", [])):
        return
    now = int(time.time())
    bucket.setdefault("value", []).append(
        {
            "ai_group_type": "", "create_time": now,
            "duration": 5_000_000 if probe["kind"] == "photo" else int(probe["duration_us"]),
            "enter_from": 0, "extra_info": local_file.name, "file_Path": fwd, "height": int(probe["height"]),
            "id": str(uuid.uuid4()), "import_time": now, "import_time_ms": int(time.time() * US_PER_SEC),
            "item_source": 1, "material_color_tag": "", "md5": "",
            "metetype": "photo" if probe["kind"] == "photo" else "video",
            "roughcut_time_range": {"duration": -1, "start": -1}, "sub_time_range": {"duration": -1, "start": -1},
            "type": 0, "width": int(probe["width"]),
        }
    )
    _atomic_write_text(meta_path, json.dumps(meta, ensure_ascii=False, separators=(",", ":")))


def patch_scene(
    draft_dir: str | Path,
    scene_id: str | int,
    *,
    replace_path: str | Path | None = None,
    trim_in_s: float | None = None,
    duration_s: float | None = None,
    extend_s: float | None = None,
    ripple: bool = True,
    text: str | None = None,
    add_scale_punch: Any = None,
    hidden: bool | None = None,
) -> dict[str, Any]:
    """Modify exactly one main-track scene (``S##``) and keep every other track intact.

    ``duration_s`` sets an absolute length, ``extend_s`` adds (or with a negative value
    removes) time. With ``ripple`` later segments on every track shift by the delta and the
    scene's companion segments (center statement, review badge) are resized with it.
    """
    if duration_s is not None and extend_s is not None:
        raise ValueError("Pass either duration_s or extend_s, not both.")
    d_dir = guard_generated_draft(draft_dir)
    content, _info = load_draft_content(d_dir)
    marker = read_generated_marker(d_dir)
    idx = parse_scene_id(scene_id)
    sid = f"S{idx + 1:02d}"
    scenes = main_scene_segments(content)
    if idx >= len(scenes):
        raise ValueError(f"Scene {sid} does not exist (draft has {len(scenes)} scenes).")
    seg = scenes[idx]
    main_i, main = find_main_track(content)
    before = [_track_digest(t) for t in content.get("tracks", [])]
    touched: set[int] = {int(main_i)}
    changes: list[str] = []
    warnings: list[str] = []
    mats = material_index(content)
    _, vmat = mats.get(seg.get("material_id"), (None, None))
    if vmat is None:
        raise ValueError(f"Scene {sid} has a broken material reference; refusing to patch.")

    old_start, old_dur = _seg_start(seg), _seg_dur(seg)
    old_end = old_start + old_dur
    canvas = content.get("canvas_config") or {}
    cw, ch = int(canvas.get("width", 1920)), int(canvas.get("height", 1080))

    orig_src_start = int((seg.get("source_timerange") or {}).get("start", 0) or 0)
    # The requested length is known up front so a single call can swap in a shorter clip
    # and shorten the scene to fit it.
    new_dur = old_dur
    if duration_s is not None:
        new_dur = int(round(float(duration_s) * US_PER_SEC))
    elif extend_s is not None:
        new_dur = old_dur + int(round(float(extend_s) * US_PER_SEC))
    if new_dur <= 0:
        raise ValueError(f"Scene {sid} duration would become {new_dur / US_PER_SEC:.3f}s; must stay positive.")
    speed = float(seg.get("speed", 1.0) or 1.0)

    replace_src: Path | None = None
    replace_probe: dict[str, Any] | None = None
    if replace_path is not None:
        src = Path(replace_path).resolve()
        probe = probe_media(src)
        if probe.get("kind") not in ("video", "photo"):
            raise ValueError(
                f"Replacement {src.name} is {probe.get('kind')!r} media; main scenes need a video or photo."
            )
        # Nothing is copied into Resources/ until the patch has validated in memory; until
        # then the material points at the source file so validation sees real media.
        replace_src, replace_probe = src, probe
        old_cover = _compute_cover_scale(int(vmat.get("width", cw) or cw), int(vmat.get("height", ch) or ch), cw, ch)
        new_cover = _compute_cover_scale(probe["width"], probe["height"], cw, ch)
        clip = seg.get("clip") or {}
        old_scale = float(((clip.get("scale") or {}).get("x")) or old_cover)
        mult = old_scale / old_cover if old_cover else 1.0
        new_scale = round(new_cover * mult, 6)
        ratio = new_scale / old_scale if old_scale else 1.0
        vmat.update(
            {
                "path": _fwd_path(src),
                "material_name": src.name,
                "type": probe["kind"],
                "width": int(probe["width"]),
                "height": int(probe["height"]),
                "duration": int(probe["duration_us"]),
                "has_audio": bool(probe["has_audio"]) if probe["kind"] == "video" else False,
            }
        )
        if clip:
            clip.setdefault("scale", {})["x"] = new_scale
            clip["scale"]["y"] = new_scale
        if seg.get("uniform_scale"):
            seg["uniform_scale"]["value"] = new_scale
        for kf in seg.get("common_keyframes", []) or []:
            if kf.get("property_type") in ("KFTypeScaleX", "KFTypeScaleY"):
                for p in kf.get("keyframe_list", []):
                    p["values"] = [round(float(v) * ratio, 6) for v in p.get("values", [])]
        src_range = seg.get("source_timerange") or {}
        needed_src = max(1, int(round(new_dur * speed)))
        if probe["kind"] == "video" and int(src_range.get("start", 0)) + needed_src > probe["duration_us"]:
            src_range["start"] = 0
            if needed_src > probe["duration_us"]:
                raise ValueError(
                    f"Replacement media is {probe['duration_us'] / US_PER_SEC:.2f}s, shorter than scene {sid} "
                    f"({new_dur / US_PER_SEC:.2f}s); pass duration_s to shorten the scene too."
                )
        replace_scale_note = f"(scale {old_scale:.4f} to {new_scale:.4f})"

    media_dur = int(vmat.get("duration", 0) or 0)
    is_video = vmat.get("type") == "video"
    if trim_in_s is not None:
        t_us = int(round(float(trim_in_s) * US_PER_SEC))
        if t_us < 0:
            raise ValueError("trim_in_s must be >= 0")
        if vmat.get("type") == "video" and t_us >= int(vmat.get("duration", 0) or 0):
            raise ValueError(
                f"trim_in_s {trim_in_s:.3f}s is at or past the end of the {int(vmat.get('duration', 0)) / US_PER_SEC:.3f}s clip."
            )
        seg["source_timerange"]["start"] = t_us
        changes.append(f"trim_in set to {trim_in_s:.3f}s")

    if seg.get("source_timerange") is not None:
        _shift_keyframes(seg, int(seg["source_timerange"].get("start", 0)) - orig_src_start)

    if is_video:
        src_start = int(seg["source_timerange"]["start"])
        if src_start + int(round(new_dur * speed)) > media_dur:
            raise ValueError(
                f"Scene {sid} needs {(src_start + new_dur * speed) / US_PER_SEC:.3f}s of source but the clip is "
                f"{media_dur / US_PER_SEC:.3f}s long; lower trim_in_s or the duration."
            )
    delta = new_dur - old_dur
    rippled = 0
    resized: list[str] = []
    if delta != 0 or duration_s is not None or extend_s is not None:
        _set_duration(seg, new_dur, content)
        changes.append(f"duration {old_dur / US_PER_SEC:.3f}s to {new_dur / US_PER_SEC:.3f}s")
    elif trim_in_s is not None:
        _set_duration(seg, new_dur, content)

    clamped: list[str] = []
    if delta != 0:
        new_end = old_end + delta
        for ti, tr in enumerate(content.get("tracks", [])):
            is_companion_track = tr.get("type") == "text" and tr.get("name") in (STATEMENT_TRACK_NAME, BURNIN_TRACK_NAME)
            for other in tr.get("segments", []):
                if other is seg:
                    continue
                o_start, o_dur = _seg_start(other), _seg_dur(other)
                o_end = o_start + o_dur
                if is_companion_track and o_start == old_start and o_dur == old_dur:
                    _set_duration(other, new_dur, content)
                    resized.append(str(other.get("id")))
                    touched.add(ti)
                elif ripple and o_start >= old_end:
                    other["target_timerange"]["start"] = o_start + delta
                    rippled += 1
                    touched.add(ti)
                elif ripple and delta < 0 and ti != main_i and o_start < old_end and o_end > new_end:
                    # Straddles the removed time: cues ending inside it stop at the new scene end,
                    # longer segments (music beds) lose exactly the removed span.
                    target_end = new_end if o_end <= old_end else o_end + delta
                    _set_duration(other, max(1, target_end - o_start), content)
                    clamped.append(str(other.get("id")))
                    touched.add(ti)
                    if o_start >= new_end:
                        warnings.append(f"Segment {other.get('id')} started inside the removed time and was shortened to 1us.")
        if ripple:
            changes.append(f"rippled {rippled} later segments by {delta / US_PER_SEC:+.3f}s")

    if text is not None:
        st_i, st_track = _find_track(content, STATEMENT_TRACK_NAME)
        target = None
        search = [(st_i, st_track)] if st_track is not None else []
        search += [
            (i, t) for i, t in enumerate(content.get("tracks", []))
            if t.get("type") == "text" and t.get("name") not in (BURNIN_TRACK_NAME, STATEMENT_TRACK_NAME)
        ]
        for ti, tr in search:
            for s in tr.get("segments", []):
                if _seg_start(s) == old_start and _seg_dur(s) in (old_dur, new_dur):
                    target = (ti, s)
                    break
            if target:
                break
        if text == "":
            if target:
                t_ti, t_seg = target
                _remove_segment(content, content["tracks"][t_ti], t_seg)
                touched.add(t_ti)
                changes.append("statement text removed")
            else:
                changes.append("no statement to remove")
        elif target:
            _, tmat = material_index(content).get(target[1].get("material_id"), (None, None))
            if tmat is None:
                raise ValueError(f"Statement for {sid} has a broken material reference.")
            set_text_material_text(tmat, text)
            touched.add(target[0])
            changes.append("statement text updated")
        else:
            if st_track is None:
                st_track = _new_track("text", TRACK_FLAG_TEXT, name=STATEMENT_TRACK_NAME)
                content["tracks"].append(st_track)
                st_i = len(content["tracks"]) - 1
                before.append("")
            font = _pick_font(marker.get("font_path") or None)
            new_seg = make_text_segment(
                content["materials"], text, dict(PRECISION_NOIR_PRESETS["center_statement"]),
                font_path=font, start_us=old_start, duration_us=new_dur,
                render_index=14000, track_render_index=int(st_i), attribute=int(st_track.get("attribute", 0)),
            )
            st_track["segments"].append(new_seg)
            st_track["segments"].sort(key=_seg_start)
            touched.add(int(st_i))
            changes.append("statement text created")

    if add_scale_punch is not None:
        kfs = [k for k in (seg.get("common_keyframes") or []) if k.get("property_type") != "KFTypeScaleX"]
        if add_scale_punch is not False:
            base = float(((seg.get("clip") or {}).get("scale") or {}).get("x", 1.0))
            src_rng = seg.get("source_timerange")
            trk = scale_punch_track(
                add_scale_punch, base, _seg_dur(seg),
                source_start_us=int(src_rng["start"]) if src_rng is not None else None,
                source_duration_us=int(src_rng["duration"]) if src_rng is not None else None,
                speed=float(seg.get("speed", 1.0) or 1.0),
            )
            if trk:
                kfs.append(trk)
                if seg.get("uniform_scale"):
                    seg["uniform_scale"]["on"] = not any(k.get("property_type") == "KFTypeScaleY" for k in kfs)
            changes.append("scale punch applied")
        else:
            changes.append("scale punch removed")
        seg["common_keyframes"] = kfs

    if hidden is not None:
        seg["visible"] = not bool(hidden)
        changes.append(f"segment {'hidden' if hidden else 'shown'}")

    b_i, b_track = _find_track(content, BURNIN_TRACK_NAME)
    if b_track is not None:
        for s in b_track.get("segments", []):
            if _seg_start(s) == old_start:
                _, bmat = material_index(content).get(s.get("material_id"), (None, None))
                if bmat is not None:
                    set_text_material_text(bmat, scene_badge_text(idx, _seg_dur(seg)))
                    touched.add(int(b_i))
                break

    _clamp_transitions(content, main)
    problems = _check_overlaps(content)
    if problems:
        raise ValueError("Patch rejected, it would overlap segments: " + "; ".join(problems[:5]))
    recompute_duration(content)
    after = [_track_digest(t) for t in content.get("tracks", [])]
    unexpected = [i for i, (b, a) in enumerate(zip(before, after)) if b != a and i not in touched]
    if unexpected:
        raise RuntimeError(f"Internal guard: tracks {unexpected} changed unexpectedly; nothing written.")
    _validate_before_write(content, d_dir)
    copied: Path | None = None
    if replace_src is not None and replace_probe is not None:
        copied = _copy_asset_into_resources(replace_src, d_dir / "Resources" / "video", {})
        vmat["path"] = _fwd_path(copied)
        vmat["material_name"] = copied.name
        changes.insert(0, f"replaced media with {copied.name} {replace_scale_note}")
    try:
        written = save_draft_content(d_dir, content)
    except BaseException:
        if copied is not None:
            copied.unlink(missing_ok=True)
        raise
    if copied is not None and replace_probe is not None:
        _register_meta_media(d_dir, copied, replace_probe)
    validation = validate_draft(d_dir)
    return {
        "ok": bool(validation["ok"]),
        "draft_dir": str(d_dir),
        "scene_id": sid,
        "segment_id": seg.get("id"),
        "changes": changes,
        "start_s": round(old_start / US_PER_SEC, 6),
        "old_duration_s": round(old_dur / US_PER_SEC, 6),
        "new_duration_s": round(_seg_dur(seg) / US_PER_SEC, 6),
        "delta_s": round(delta / US_PER_SEC, 6),
        "rippled_segments": rippled,
        "resized_companions": resized,
        "clamped_segments": clamped,
        "touched_tracks": sorted(touched),
        "untouched_tracks_preserved": True,
        "duration_s": round(int(content.get("duration", 0)) / US_PER_SEC, 6),
        "written": written,
        "validation": {k: validation[k] for k in ("ok", "error_count", "warning_count", "errors")},
        "warnings": warnings,
    }


def _remove_track_materials(content: dict[str, Any], track: dict[str, Any]) -> int:
    """Drop materials referenced only by ``track``'s segments."""
    mine: set[str] = set()
    for s in track.get("segments", []):
        mine.add(str(s.get("material_id")))
        mine.update(str(r) for r in s.get("extra_material_refs", []))
    others: set[str] = set()
    for tr in content.get("tracks", []):
        if tr is track:
            continue
        for s in tr.get("segments", []):
            others.add(str(s.get("material_id")))
            others.update(str(r) for r in s.get("extra_material_refs", []))
    drop = mine - others
    removed = 0
    for bucket, arr in (content.get("materials") or {}).items():
        if isinstance(arr, list):
            keep = [m for m in arr if not (isinstance(m, dict) and str(m.get("id")) in drop)]
            removed += len(arr) - len(keep)
            content["materials"][bucket] = keep
    return removed


def _build_burnin_track(content: dict[str, Any], font_path: str) -> dict[str, Any]:
    tr = _new_track("text", TRACK_FLAG_TEXT, name=BURNIN_TRACK_NAME)
    tri = len(content.get("tracks", []))
    style = dict(PRECISION_NOIR_PRESETS["review_badge"])
    for i, seg in enumerate(main_scene_segments(content)):
        tr["segments"].append(
            make_text_segment(
                content["materials"], scene_badge_text(i, _seg_dur(seg)), style, font_path=font_path,
                start_us=_seg_start(seg), duration_us=_seg_dur(seg), render_index=15000, track_render_index=tri,
            )
        )
    return tr


def set_review_burnin(draft_dir: str | Path, *, mode: str = "on") -> dict[str, Any]:
    """Toggle the ``SCENE IDs (HIDE BEFORE EXPORT)`` review track.

    ``on``: create it if missing (or unhide). ``show``: unhide (creating if missing).
    ``hide``: set the hidden bit (``attribute |= 2``) and mirror it to every segment without
    deleting anything. ``off``: delete the track and its private materials.
    """
    mode = str(mode).strip().lower()
    if mode not in ("on", "off", "hide", "show"):
        raise ValueError("mode must be one of: on, off, hide, show")
    d_dir = guard_generated_draft(draft_dir)
    content, _ = load_draft_content(d_dir)
    marker = read_generated_marker(d_dir)
    b_i, track = _find_track(content, BURNIN_TRACK_NAME)
    action = "unchanged"
    removed = 0
    if mode in ("on", "show"):
        if track is None:
            track = _build_burnin_track(content, _pick_font(marker.get("font_path") or None))
            content["tracks"].append(track)
            action = "created"
        elif int(track.get("attribute", 0)) & TRACK_ATTR_HIDDEN:
            apply_track_attribute(track, int(track.get("attribute", 0)) & ~TRACK_ATTR_HIDDEN)
            action = "shown"
    elif mode == "hide":
        if track is None:
            raise ValueError("No review burn-in track exists; use mode 'on' first.")
        apply_track_attribute(track, int(track.get("attribute", 0)) | TRACK_ATTR_HIDDEN)
        action = "hidden"
    elif mode == "off":
        if track is not None:
            removed = _remove_track_materials(content, track)
            content["tracks"].remove(track)
            action = "deleted"
    if action != "unchanged":
        _reindex_tracks(content)
        recompute_duration(content)
        _validate_before_write(content, d_dir)
        save_draft_content(d_dir, content)
    _, track = _find_track(content, BURNIN_TRACK_NAME)
    state = decode_track_attribute(track.get("attribute", 0)) if track is not None else None
    validation = validate_draft(d_dir)
    return {
        "ok": bool(validation["ok"]),
        "draft_dir": str(d_dir),
        "mode": mode,
        "action": action,
        "present": track is not None,
        "hidden": bool(state and state["hidden"]),
        "attribute": state["attribute"] if state else None,
        "segments": len(track.get("segments", [])) if track is not None else 0,
        "materials_removed": removed,
        "validation": {k: validation[k] for k in ("ok", "error_count", "errors")},
    }


def resolve_track_index(content: dict[str, Any], track: int | str) -> int:
    tracks = content.get("tracks", [])
    if isinstance(track, int) or (isinstance(track, str) and track.strip().lstrip("-").isdigit()):
        i = int(track)
        if not 0 <= i < len(tracks):
            raise ValueError(f"Track index {i} out of range (0..{len(tracks) - 1}).")
        return i
    key = str(track).strip().lower()
    aliases = {"burnin": BURNIN_TRACK_NAME.lower(), "review": BURNIN_TRACK_NAME.lower(), "statements": STATEMENT_TRACK_NAME.lower()}
    if key == "main":
        mi, _ = find_main_track(content)
        if mi is None:
            raise ValueError("Draft has no main video track.")
        return int(mi)
    key = aliases.get(key, key)
    for i, tr in enumerate(tracks):
        if str(tr.get("name", "")).lower() == key or str(tr.get("id", "")).lower() == key:
            return i
    kinds = [i for i, tr in enumerate(tracks) if tr.get("type") == key]
    if len(kinds) == 1:
        return kinds[0]
    raise ValueError(f"Could not resolve track '{track}' (use an index, 'main', 'burnin', a name or an id).")


def set_track_flags(
    draft_dir: str | Path,
    track_index: int | str,
    *,
    muted: bool | None = None,
    hidden: bool | None = None,
) -> dict[str, Any]:
    """Set the mute / hide bits of one track and mirror them to ``segment.track_attribute``."""
    d_dir = guard_generated_draft(draft_dir)
    content, _ = load_draft_content(d_dir)
    ti = resolve_track_index(content, track_index)
    track = content["tracks"][ti]
    old = int(track.get("attribute", 0) or 0)
    new = old
    if muted is not None:
        new = (new | TRACK_ATTR_MUTED) if muted else (new & ~TRACK_ATTR_MUTED)
    if hidden is not None:
        new = (new | TRACK_ATTR_HIDDEN) if hidden else (new & ~TRACK_ATTR_HIDDEN)
    mirrored = all(int(s.get("track_attribute", 0) or 0) == new for s in track.get("segments", []))
    if new != old or not mirrored:
        apply_track_attribute(track, new)
        _validate_before_write(content, d_dir)
        save_draft_content(d_dir, content)
    state = decode_track_attribute(new)
    validation = validate_draft(d_dir)
    return {
        "ok": bool(validation["ok"]),
        "draft_dir": str(d_dir),
        "track_index": ti,
        "track_id": track.get("id"),
        "track_type": track.get("type"),
        "track_name": track.get("name", ""),
        "old_attribute": old,
        "attribute": new,
        "muted": state["muted"],
        "hidden": state["hidden"],
        "changed": new != old,
        "validation": {k: validation[k] for k in ("ok", "error_count", "errors")},
    }
