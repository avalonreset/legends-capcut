from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _media import make_project, write_png  # noqa: E402

from legends_capcut import draft as D  # noqa: E402
from legends_capcut.draft import (  # noqa: E402
    BURNIN_TRACK_NAME,
    CAPCUT_928_MATERIAL_BUCKETS,
    GENERATED_MARKER,
    compile_draft,
    inspect_draft,
    validate_draft,
)
from legends_capcut.patcher import patch_scene, set_review_burnin, set_track_flags  # noqa: E402


@pytest.fixture()
def rich_spec(tmp_path: Path) -> dict:
    spec = make_project(tmp_path, scenes=3)
    v = spec["video_track"]
    v[0]["transition"] = {"name": "Dissolve", "effect_id": "7001", "duration_ms": 400, "lookup": False}
    v[0]["animation_in"] = {"name": "Fade In", "effect_id": "8001", "duration_ms": 300, "lookup": False}
    v[0]["statement"] = "the point lands here"
    v[1]["animation_out"] = {"name": "Fade Out", "effect_id": "8002", "duration_ms": 300, "lookup": False}
    v[1]["scale_punch"] = True
    v[2]["keyframes"] = [
        {"property": "alpha", "points": [[0, 0.0], [0.5, 1.0]]},
        {"property": "position_x", "points": [{"t_ms": 0, "value": -0.2}, {"t_ms": 800, "value": 0.0, "curve": "Ease"}]},
    ]
    spec["audio_track"][0]["duck"] = [{"start_s": 1.0, "end_s": 2.0, "db": -12}]
    spec["beats_s"] = [0.5, 1.0, 1.5, 2.0]
    spec["texts"] = [{"text": "café \U0001F600 mix", "start_s": 0.2, "duration_s": 1.5}]
    return spec


def _content(draft_dir: Path) -> dict:
    return json.loads((draft_dir / "draft_content.json").read_text(encoding="utf-8"))


def _assert_parity(draft_dir: Path) -> None:
    root = (draft_dir / "draft_content.json").read_bytes()
    tid = json.loads((draft_dir / "Timelines" / "project.json").read_text(encoding="utf-8"))["main_timeline_id"]
    tl = draft_dir / "Timelines" / tid
    assert (draft_dir / "draft_content.json.bak").read_bytes() == root
    assert (tl / "draft_content.json").read_bytes() == root
    assert (tl / "draft_content.json.bak").read_bytes() == root


def test_compile_produces_valid_928_project(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "Legends Draft"
    res = compile_draft(rich_spec, out, include_review_burnin=True)
    assert res["ok"], res["validation"]
    assert res["validation"]["error_count"] == 0
    assert (out / GENERATED_MARKER).is_file()
    _assert_parity(out)
    c = _content(out)
    assert c["version"] == D.CAPCUT_SCHEMA_VERSION and c["new_version"] == D.CAPCUT_NEW_VERSION
    assert set(CAPCUT_928_MATERIAL_BUCKETS) <= set(c["materials"])
    assert len(CAPCUT_928_MATERIAL_BUCKETS) == 55
    proj = json.loads((out / "Timelines" / "project.json").read_text(encoding="utf-8"))
    assert proj["main_timeline_id"] == c["id"]
    assert res["counts"]["transitions"] == 1 and res["counts"]["animations"] == 2
    assert res["counts"]["user_beat_markers"] == 4
    for t in c["materials"]["texts"]:
        assert t["force_apply_line_max_width"] is True
        assert t["font_path"].endswith("Legends-Bold.ttf")
    names = [t.get("name") for t in c["tracks"]]
    assert BURNIN_TRACK_NAME in names and D.STATEMENT_TRACK_NAME in names


def test_transition_animation_keyframe_wiring(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "wiring"
    compile_draft(rich_spec, out)
    c = _content(out)
    main = D.main_scene_segments(c)
    trans = c["materials"]["transitions"][0]
    assert trans["is_overlap"] is True and trans["effect_id"] == "7001" and trans["type"] == "transition"
    assert trans["duration"] == 400_000
    assert trans["id"] in main[0]["extra_material_refs"]
    assert trans["id"] not in main[1]["extra_material_refs"]
    anims = {a["type"]: a for m in c["materials"]["material_animations"] for a in m["animations"]}
    assert anims["in"]["start"] == 0 and anims["in"]["duration"] == 300_000
    seg1_dur = main[1]["target_timerange"]["duration"]
    assert anims["out"]["start"] == seg1_dur - 300_000
    kf1 = {k["property_type"]: k for k in main[1]["common_keyframes"]}
    base = main[1]["clip"]["scale"]["x"]
    pts = kf1["KFTypeScaleX"]["keyframe_list"]
    assert pts[0]["time_offset"] == 0 and pts[0]["values"][0] == pytest.approx(base * 1.06, rel=1e-4)
    assert pts[-1]["time_offset"] == 180_000
    kf2 = {k["property_type"]: k for k in main[2]["common_keyframes"]}
    assert set(kf2) == {"KFTypeAlpha", "KFTypePositionX"}
    assert kf2["KFTypePositionX"]["keyframe_list"][1]["curveType"] == "Ease"
    audio = next(t for t in c["tracks"] if t["type"] == "audio")["segments"][0]
    vol = next(k for k in audio["common_keyframes"] if k["property_type"] == "KFTypeVolume")
    low = min(p["values"][0] for p in vol["keyframe_list"])
    assert low == pytest.approx(10 ** (-12 / 20), rel=1e-3)


def test_track_flags_in_spec_and_bitmask(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2)
    spec["track_flags"] = {"audio": {"muted": True}, "main": {"hidden": True}}
    out = tmp_path / "flags"
    assert compile_draft(spec, out)["ok"]
    c = _content(out)
    main = c["tracks"][0]
    audio = next(t for t in c["tracks"] if t["type"] == "audio")
    assert main["attribute"] == 2 and all(s["track_attribute"] == 2 for s in main["segments"])
    assert audio["attribute"] == 1 and all(s["track_attribute"] == 1 for s in audio["segments"])
    assert D.track_attribute(muted=True, hidden=True) == 3
    assert D.decode_track_attribute(3) == {"attribute": 3, "muted": True, "hidden": True, "unknown_bits": 0}


def test_explicit_tracks_form(tmp_path: Path) -> None:
    base = make_project(tmp_path, scenes=2)
    spec = {
        "name": "explicit",
        "font_path": base["font_path"],
        "tracks": [
            {"kind": "main", "clips": base["video_track"]},
            {"kind": "overlay", "name": "broll", "hidden": True,
             "clips": [{"path": base["video_track"][0]["path"], "target_start_s": 0.5, "duration_s": 1.0}]},
            {"kind": "audio", "muted": True, "clips": base["audio_track"]},
        ],
    }
    res = compile_draft(spec, tmp_path / "explicit")
    assert res["ok"]
    info = inspect_draft(tmp_path / "explicit")
    roles = {t["role"]: t for t in info["tracks"]}
    assert roles["overlay"]["hidden"] and roles["overlay"]["name"] == "broll"
    assert roles["audio"]["muted"]


def test_inspect_reports_scenes_and_placeholder_paths(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "insp"
    compile_draft(rich_spec, out, include_review_burnin=True)
    c = _content(out)
    # Simulate a CapCut GUI save rewriting material paths to the placeholder form.
    for m in c["materials"]["videos"]:
        m["path"] = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/Resources/video/" + Path(m["path"]).name
    D.save_draft_content(out, c)
    info = inspect_draft(out)
    assert [s["scene_id"] for s in info["scenes"]] == ["S01", "S02", "S03"]
    assert info["scenes"][0]["statement"] == "the point lands here"
    assert info["scenes"][0]["transition_out"] == "Dissolve"
    assert "in" in info["scenes"][0]["animations"]
    assert info["missing_media"] == [] and info["broken_refs"] == []
    assert Path(info["scenes"][0]["path"]).is_file()
    assert info["timelines"]["root_timeline_parity"] is True
    assert info["beat_markers"]["count"] == 4
    assert any(t["role"] == "review_burnin" for t in info["tracks"])
    assert validate_draft(out)["ok"]


def test_validator_catches_breakage(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    out = tmp_path / "broken"
    compile_draft(spec, out)
    c = _content(out)
    c["tracks"][0]["segments"][1]["target_timerange"]["start"] = 0
    c["tracks"][0]["segments"][0]["extra_material_refs"].append("missing-ref")
    c["materials"]["texts"] = []
    (out / "draft_content.json").write_text(json.dumps(c), encoding="utf-8")
    v = validate_draft(out)
    assert not v["ok"]
    joined = " | ".join(v["errors"])
    assert "overlap" in joined and "missing-ref" in joined and "out of sync" in joined


def test_protected_and_foreign_guard(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1, with_audio=False)
    for name in ("1030", "1027", "1019", "bleu dott"):
        with pytest.raises(PermissionError):
            compile_draft(spec, tmp_path / name)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "draft_content.json").write_text("{}", encoding="utf-8")
    with pytest.raises(PermissionError):
        compile_draft(spec, foreign)
    with pytest.raises(PermissionError):
        patch_scene(foreign, "S01", text="x")
    with pytest.raises(PermissionError):
        set_review_burnin(foreign, mode="hide")
    with pytest.raises(PermissionError):
        set_track_flags(foreign, 0, muted=True)


def test_rebuild_same_generated_dir_is_allowed(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1, with_audio=False)
    out = tmp_path / "again"
    assert compile_draft(spec, out)["ok"]
    assert compile_draft(spec, out)["ok"]


def test_patch_scene_extend_ripples_and_preserves_tracks(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "patch"
    compile_draft(rich_spec, out, include_review_burnin=True)
    before = _content(out)
    audio_before = json.dumps(next(t for t in before["tracks"] if t["type"] == "audio"), sort_keys=True)
    text_before = json.dumps(next(t for t in before["tracks"] if t["type"] == "text" and not t["name"]), sort_keys=True)
    s2_start = D.main_scene_segments(before)[1]["target_timerange"]["start"]
    res = patch_scene(out, "S01", extend_s=1.0, text="a sharper point")
    assert res["ok"], res["validation"]
    assert res["delta_s"] == pytest.approx(1.0)
    after = _content(out)
    _assert_parity(out)
    segs = D.main_scene_segments(after)
    assert segs[0]["target_timerange"]["duration"] == 3_000_000
    assert segs[1]["target_timerange"]["start"] == s2_start + 1_000_000
    assert json.dumps(next(t for t in after["tracks"] if t["type"] == "audio"), sort_keys=True) == audio_before
    assert json.dumps(next(t for t in after["tracks"] if t["type"] == "text" and not t["name"]), sort_keys=True) == text_before
    info = inspect_draft(out)
    assert info["scenes"][0]["statement"] == "a sharper point"
    badge = next(t for t in info["texts"] if t["track_name"] == BURNIN_TRACK_NAME)
    assert badge["text"].startswith("S01") and "3.0s" in badge["text"] and badge["duration_s"] == pytest.approx(3.0)
    assert after["duration"] == res["duration_s"] * 1_000_000 or validate_draft(out)["ok"]


def test_patch_scene_replace_trim_punch_hide(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "patch2"
    compile_draft(rich_spec, out)
    new_img = write_png(tmp_path / "media" / "replacement.png", width=36, height=64, rgb=(1, 2, 3))
    old = _content(out)
    old_mat_id = D.main_scene_segments(old)[2]["material_id"]
    res = patch_scene(out, "S03", replace_path=new_img, add_scale_punch=1.1, hidden=True, duration_s=1.5)
    assert res["ok"], res["validation"]
    c = _content(out)
    seg = D.main_scene_segments(c)[2]
    assert seg["material_id"] == old_mat_id
    mat = D.material_index(c)[old_mat_id][1]
    assert mat["path"].endswith("replacement.png") and mat["width"] == 36
    assert seg["visible"] is False
    assert seg["clip"]["scale"]["x"] == pytest.approx(D._compute_cover_scale(36, 64, 1920, 1080), rel=1e-4)
    assert any(k["property_type"] == "KFTypeScaleX" for k in seg["common_keyframes"])
    for kf in seg["common_keyframes"]:
        assert all(p["time_offset"] <= 1_500_000 for p in kf["keyframe_list"])


def test_patch_scene_no_ripple_overlap_rejected(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "patch3"
    compile_draft(rich_spec, out)
    before = (out / "draft_content.json").read_bytes()
    with pytest.raises(ValueError):
        patch_scene(out, "S01", extend_s=1.0, ripple=False)
    assert (out / "draft_content.json").read_bytes() == before
    with pytest.raises(ValueError):
        patch_scene(out, "S09", extend_s=1.0)


def test_review_burnin_modes(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "burn"
    compile_draft(rich_spec, out)
    r = set_review_burnin(out, mode="on")
    assert r["action"] == "created" and r["present"] and r["ok"]
    r = set_review_burnin(out, mode="hide")
    assert r["hidden"] and r["attribute"] & 2
    c = _content(out)
    tr = next(t for t in c["tracks"] if t["name"] == BURNIN_TRACK_NAME)
    assert all(s["track_attribute"] == tr["attribute"] for s in tr["segments"])
    r = set_review_burnin(out, mode="show")
    assert r["action"] == "shown" and not r["hidden"]
    r = set_review_burnin(out, mode="off")
    assert r["action"] == "deleted" and not r["present"] and r["ok"]
    _assert_parity(out)
    with pytest.raises(ValueError):
        set_review_burnin(out, mode="sideways")


def test_set_track_flags(tmp_path: Path, rich_spec: dict) -> None:
    out = tmp_path / "tflags"
    compile_draft(rich_spec, out)
    r = set_track_flags(out, "main", hidden=True)
    assert r["attribute"] == 2 and r["changed"] and r["ok"]
    r = set_track_flags(out, 0, muted=True)
    assert r["attribute"] == 3
    r = set_track_flags(out, 0, hidden=False, muted=False)
    assert r["attribute"] == 0
    c = _content(out)
    assert all(s["track_attribute"] == 0 for s in c["tracks"][0]["segments"])
    with pytest.raises(ValueError):
        set_track_flags(out, 99, muted=True)


def test_root_meta_registration_is_opt_in(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1, with_audio=False)
    meta = tmp_path / "root_meta_info.json"
    meta.write_text(json.dumps({"all_draft_store": [], "draft_ids": 0, "root_path": str(tmp_path)}), encoding="utf-8")
    compile_draft(spec, tmp_path / "noreg")
    assert json.loads(meta.read_text(encoding="utf-8"))["all_draft_store"] == []
    res = compile_draft(spec, tmp_path / "reg", register_root_meta=True, root_meta_path=meta)
    store = json.loads(meta.read_text(encoding="utf-8"))["all_draft_store"]
    assert len(store) == 1 and store[0]["draft_id"] == res["draft_id"]


def test_utf16_and_db_helpers() -> None:
    assert D.utf16_len("a\U0001F600") == 3
    assert D.db_to_linear(0) == pytest.approx(1.0)
    assert D.linear_to_db(D.db_to_linear(-6)) == pytest.approx(-6)
