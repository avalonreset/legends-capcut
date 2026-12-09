"""BL-051 hermetic hardening: synthetic CapCut draft fixtures only.

Every test runs with the CapCut host paths (user data, app dir, drafts root, font,
LOCALAPPDATA) redirected into ``tmp_path`` so no real CapCut project or install is read
or written.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _media import make_project, write_dummy_font, write_png  # noqa: E402

from legends_capcut import doctor  # noqa: E402
from legends_capcut import draft as D  # noqa: E402
from legends_capcut.draft import (  # noqa: E402
    CAPCUT_NEW_VERSION,
    CAPCUT_SCHEMA_VERSION,
    GENERATED_MARKER,
    US_PER_SEC,
    compile_draft,
    inspect_draft,
    load_draft_content,
    save_draft_content,
    validate_content,
    validate_draft,
)
from legends_capcut.patcher import parse_scene_id, patch_scene, set_track_flags  # noqa: E402


# ---------------------------------------------------------------------------
# Sandbox + helpers
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def sandbox_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    box = tmp_path / "_host"
    ud = box / "CapCut" / "User Data"
    ud.mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(box))
    monkeypatch.setenv("LEGENDS_CAPCUT_USER_DATA", str(ud))
    monkeypatch.setenv("LEGENDS_CAPCUT_APP_DIR", str(box / "CapCut" / "Apps" / "9.2.8"))
    monkeypatch.setenv("LEGENDS_CAPCUT_DRAFTS_ROOT", str(box / "drafts"))
    monkeypatch.setenv("LEGENDS_FONT_PATH", str(write_dummy_font(box / "fonts" / "Legends-Bold.ttf")))
    monkeypatch.setenv("WINDIR", str(box / "Windows"))
    return box


def _files(draft_dir: Path) -> dict[str, Path]:
    tid = json.loads((draft_dir / "Timelines" / "project.json").read_text(encoding="utf-8"))["main_timeline_id"]
    tl = draft_dir / "Timelines" / tid
    return {
        "root": draft_dir / "draft_content.json",
        "root_bak": draft_dir / "draft_content.json.bak",
        "tl": tl / "draft_content.json",
        "tl_bak": tl / "draft_content.json.bak",
        "meta": draft_dir / "draft_meta_info.json",
    }


def _snapshot(draft_dir: Path) -> dict[str, bytes]:
    return {k: p.read_bytes() for k, p in _files(draft_dir).items()}


def _rewrite_content(draft_dir: Path, mutate) -> None:
    """Simulate an external edit (CapCut or a hand edit) to all four content copies."""
    f = _files(draft_dir)
    c = json.loads(f["root"].read_text(encoding="utf-8"))
    mutate(c)
    text = json.dumps(c, ensure_ascii=False)
    for k in ("root", "root_bak", "tl", "tl_bak"):
        f[k].write_text(text, encoding="utf-8")


@pytest.fixture()
def built(tmp_path: Path) -> Path:
    spec = make_project(tmp_path, scenes=3)
    out = tmp_path / "out" / "BL051 Draft"
    res = compile_draft(spec, out, include_review_burnin=True)
    assert res["ok"], res["validation"]
    return out


# ---------------------------------------------------------------------------
# Draft / project JSON read-write round-trips
# ---------------------------------------------------------------------------

def test_load_save_roundtrip_is_byte_stable(built: Path) -> None:
    before = _snapshot(built)
    content, info = load_draft_content(built)
    assert info["source"] == _files(built)["tl"]
    written = save_draft_content(built, content, touch_meta=False)
    assert len(written) == 4
    after = _snapshot(built)
    for k in ("root", "root_bak", "tl", "tl_bak", "meta"):
        assert after[k] == before[k], k
    assert validate_draft(built)["ok"]


def test_save_syncs_all_copies_and_meta_duration(built: Path) -> None:
    content, _ = load_draft_content(built)
    content["name"] = "renamed"
    written = save_draft_content(built, content)
    f = _files(built)
    assert str(f["meta"]) in written
    blobs = {f[k].read_bytes() for k in ("root", "root_bak", "tl", "tl_bak")}
    assert len(blobs) == 1
    meta = json.loads(f["meta"].read_text(encoding="utf-8"))
    assert meta["tm_duration"] == content["duration"]
    assert not [p for p in built.rglob("*.tmp")]


def test_load_prefers_timeline_copy_then_root(built: Path) -> None:
    f = _files(built)
    tl = json.loads(f["tl"].read_text(encoding="utf-8"))
    tl["name"] = "from-timeline"
    f["tl"].write_text(json.dumps(tl), encoding="utf-8")
    c, info = load_draft_content(built)
    assert c["name"] == "from-timeline" and info["source"] == f["tl"]
    f["tl"].unlink()
    c, info = load_draft_content(built)
    assert info["source"] == f["root"] and c["name"] != "from-timeline"


def test_load_accepts_explicit_file_and_utf8_bom(built: Path) -> None:
    f = _files(built)
    raw = f["root"].read_text(encoding="utf-8")
    f["root"].write_bytes(b"\xef\xbb\xbf" + raw.encode("utf-8"))
    c, info = load_draft_content(f["root"])
    assert info["source"] == f["root"] and c["version"] == CAPCUT_SCHEMA_VERSION
    _, info2 = load_draft_content(f["tl"])
    assert info2["draft_dir"] == built.resolve()


def test_load_missing_content_raises(tmp_path: Path) -> None:
    empty = tmp_path / "empty_draft"
    empty.mkdir()
    with pytest.raises(FileNotFoundError):
        load_draft_content(empty)


def test_save_refuses_unsafe_timeline_ids(built: Path) -> None:
    content, _ = load_draft_content(built)
    proj = built / "Timelines" / "project.json"
    original = proj.read_text(encoding="utf-8")
    proj.write_text(json.dumps({"main_timeline_id": "../escape"}), encoding="utf-8")
    info = D.resolve_draft_paths(built)
    assert info["invalid_main_timeline_id"] == "../escape" and info["timeline_content"] is None
    with pytest.raises(ValueError, match="SAFETY GUARD"):
        save_draft_content(built, content)
    proj.write_text(original, encoding="utf-8")
    bad = dict(content, id="C:evil")
    (built / "Timelines" / "project.json").unlink()
    with pytest.raises(ValueError, match="SAFETY GUARD"):
        save_draft_content(built, bad)


def test_save_refuses_protected_draft_name(tmp_path: Path, built: Path) -> None:
    content, _ = load_draft_content(built)
    protected = tmp_path / "Bleu Dott"
    protected.mkdir()
    with pytest.raises(PermissionError, match="protected"):
        save_draft_content(protected, content)
    assert not any(protected.iterdir())


def test_compile_refuses_foreign_nonempty_folder(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1)
    foreign = tmp_path / "Bens Real Project"
    foreign.mkdir()
    (foreign / "draft_content.json").write_text("{}", encoding="utf-8")
    with pytest.raises(PermissionError, match=GENERATED_MARKER):
        compile_draft(spec, foreign)
    assert (foreign / "draft_content.json").read_text(encoding="utf-8") == "{}"


def test_rebuild_keeps_timeline_id_and_prunes_stale(tmp_path: Path, built: Path) -> None:
    tid = _files(built)["tl"].parent.name
    stale = built / "Timelines" / "STALE_TIMELINE_1"
    stale.mkdir()
    (stale / "draft_content.json").write_text("{}", encoding="utf-8")
    spec = make_project(tmp_path / "again", scenes=2)
    res = compile_draft(spec, built)
    assert res["ok"], res["validation"]
    assert _files(built)["tl"].parent.name == tid
    assert not stale.exists()


def test_compile_bare_name_lands_in_drafts_root(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1)
    root = tmp_path / "custom_drafts"
    res = compile_draft(spec, "BareNameCut", drafts_root=root)
    assert res["ok"]
    assert (root / "BareNameCut" / GENERATED_MARKER).is_file()


def test_compile_from_spec_file_resolves_relative_media(tmp_path: Path) -> None:
    proj = tmp_path / "specdir"
    write_png(proj / "media" / "a.png")
    write_dummy_font(proj / "media" / "f.ttf")
    spec_path = proj / "timeline.json"
    spec_path.write_text(json.dumps({
        "name": "rel", "font_path": "media/f.ttf",
        "video_track": [{"path": "media/a.png", "duration_s": 1.5}],
    }), encoding="utf-8")
    out = tmp_path / "rel_out"
    res = compile_draft(spec_path, out)
    assert res["ok"], res["validation"]
    assert inspect_draft(out)["duration_us"] == 1_500_000


# ---------------------------------------------------------------------------
# Timeline track and segment math
# ---------------------------------------------------------------------------

def test_main_segments_are_contiguous_and_duration_matches(built: Path) -> None:
    c, _ = load_draft_content(built)
    segs = D.main_scene_segments(c)
    assert [D._seg_dur(s) for s in segs] == [2_000_000, 2_500_000, 3_000_000]
    cursor = 0
    for s in segs:
        assert D._seg_start(s) == cursor
        cursor += D._seg_dur(s)
    assert c["duration"] == D.recompute_duration(dict(c)) == 7_500_000
    for ti, tr in enumerate(c["tracks"]):
        for s in tr["segments"]:
            if "track_render_index" in s:
                assert s["track_render_index"] == ti


def test_recompute_duration_spans_all_tracks() -> None:
    c = {"tracks": [
        {"segments": [{"target_timerange": {"start": 0, "duration": 5}}]},
        {"segments": [{"target_timerange": {"start": 10, "duration": 7}}, {}]},
    ]}
    assert D.recompute_duration(c) == 17 and c["duration"] == 17
    assert D.recompute_duration({"tracks": []}) == 0


def test_find_main_track_fallbacks() -> None:
    assert D.find_main_track({"tracks": []}) == (None, None)
    overlay = {"type": "video", "flag": 2}
    i, tr = D.find_main_track({"tracks": [{"type": "audio"}, overlay]})
    assert i == 1 and tr is overlay
    main = {"type": "video", "flag": 0}
    assert D.find_main_track({"tracks": [overlay, main]}) == (1, main)
    assert D.main_scene_segments({"tracks": [{"type": "audio"}]}) == []


@pytest.mark.parametrize(
    "item,expected",
    [
        ({"start_us": 1234.6}, 1235),
        ({"start_s": 1.5}, 1_500_000),
        ({"start_ms": 250}, 250_000),
        ({"start_us": None, "start_s": 0.000001}, 1),
    ],
)
def test_to_us_unit_precedence(item: dict, expected: int) -> None:
    assert D._to_us(item, "start_us", "start_s", "start_ms") == expected


def test_to_us_default_and_missing() -> None:
    assert D._to_us({}, "a_us", "a_s", default=7) == 7
    with pytest.raises(ValueError, match="Missing time field"):
        D._to_us({}, "a_us", "a_s")


def test_track_attribute_bits_and_unknown() -> None:
    assert D.track_attribute() == 0
    assert D.decode_track_attribute(None)["attribute"] == 0
    dec = D.decode_track_attribute(6)
    assert dec["hidden"] is True and dec["muted"] is False and dec["unknown_bits"] == 4
    tr = {"segments": [{}, {}]}
    D.apply_track_attribute(tr, 3)
    assert tr["attribute"] == 3 and all(s["track_attribute"] == 3 for s in tr["segments"])


def test_scene_ids_and_badges() -> None:
    assert D.scene_id(0) == "S01" and D.scene_id(11) == "S12"
    assert D.scene_badge_text(2, 2_500_000) == "S03 · 2.5s"
    assert D.scene_badge_text(0, 12_340_000) == "S01 · 12.3s"
    for raw, idx in (("S03", 2), ("s3", 2), (" 003 ", 2), (1, 0)):
        assert parse_scene_id(raw) == idx
    for bad in ("S00", 0, "scene-1", ""):
        with pytest.raises(ValueError):
            parse_scene_id(bad)


def test_patch_extend_ripples_every_later_segment(built: Path) -> None:
    c0, _ = load_draft_content(built)
    starts0 = [D._seg_start(s) for s in D.main_scene_segments(c0)]
    res = patch_scene(built, "S01", extend_s=0.5)
    assert res["ok"], res["validation"]
    assert res["delta_s"] == pytest.approx(0.5)
    c1, _ = load_draft_content(built)
    segs = D.main_scene_segments(c1)
    assert D._seg_dur(segs[0]) == 2_500_000
    assert [D._seg_start(s) for s in segs] == [starts0[0], starts0[1] + 500_000, starts0[2] + 500_000]
    assert c1["duration"] == c0["duration"] + 500_000
    meta = json.loads(_files(built)["meta"].read_text(encoding="utf-8"))
    assert meta["tm_duration"] == c1["duration"]


def test_patch_shrink_then_validate(built: Path) -> None:
    res = patch_scene(built, "S02", duration_s=1.0)
    assert res["ok"] and res["delta_s"] == pytest.approx(-1.5)
    v = validate_draft(built)
    assert v["ok"] and v["overlaps"] == 0 and v["duration_us"] == 6_000_000


def test_patch_without_ripple_overlap_is_rejected_and_nothing_written(built: Path) -> None:
    before = _snapshot(built)
    with pytest.raises(ValueError, match="overlap"):
        patch_scene(built, "S01", extend_s=1.0, ripple=False)
    assert _snapshot(built) == before


@pytest.mark.parametrize("kwargs", [{"duration_s": -1.0}, {"extend_s": -5.0}, {"duration_s": 1, "extend_s": 1}])
def test_patch_rejects_bad_durations(built: Path, kwargs: dict) -> None:
    before = _snapshot(built)
    with pytest.raises(ValueError):
        patch_scene(built, "S01", **kwargs)
    assert _snapshot(built) == before


def test_patch_unknown_scene(built: Path) -> None:
    with pytest.raises(ValueError, match="does not exist"):
        patch_scene(built, "S09", extend_s=1.0)


def test_validator_flags_overlap_and_duration_drift(built: Path) -> None:
    c, _ = load_draft_content(built)
    segs = D.main_scene_segments(c)
    segs[1]["target_timerange"]["start"] -= 100_000
    rep = validate_content(c, built)
    assert not rep["ok"] and rep["overlaps"] >= 1
    assert any("overlap" in e for e in rep["errors"])
    c2, _ = load_draft_content(built)
    c2["duration"] += 1
    assert any("computed max segment end" in e for e in validate_content(c2, built)["errors"])


def test_validator_flags_track_attribute_mismatch_and_bad_ranges(built: Path) -> None:
    c, _ = load_draft_content(built)
    main = D.find_main_track(c)[1]
    main["segments"][0]["track_attribute"] = 2
    main["segments"][1]["target_timerange"]["duration"] = 0
    main["segments"][2]["source_timerange"] = "nope"
    errs = validate_content(c, built)["errors"]
    assert any("track_attribute=2" in e for e in errs)
    assert any("invalid target_timerange" in e for e in errs)
    assert any("invalid source_timerange" in e for e in errs)


# ---------------------------------------------------------------------------
# Unicode and long paths
# ---------------------------------------------------------------------------

def test_unicode_paths_names_and_text(tmp_path: Path) -> None:
    media = tmp_path / "médias 草稿 🎬"
    img = write_png(media / "plan_é_一.png")
    font = write_dummy_font(media / "Fönt.ttf")
    text = "naïve 東京 \U0001F600\U0001F44D\U0001F3FD"
    spec = {"name": "Légende 草稿", "font_path": str(font),
            "video_track": [{"path": str(img), "duration_s": 2.0}],
            "texts": [{"text": text, "start_s": 0.0, "duration_s": 1.0}]}
    out = tmp_path / "Brouillon 编辑 ✂"
    res = compile_draft(spec, out)
    assert res["ok"], res["validation"]
    rep = inspect_draft(out)
    assert rep["name"] == "Légende 草稿" and rep["missing_media"] == []
    c, _ = load_draft_content(out)
    tmat = c["materials"]["texts"][0]
    assert D.text_of_material(tmat) == text
    styles = json.loads(tmat["content"])["styles"]
    assert styles[-1]["range"][1] == D.utf16_len(text) != len(text)
    raw = _files(out)["root"].read_bytes()
    assert "東京".encode("utf-8") in raw  # ensure_ascii=False keeps CapCut-readable UTF-8
    assert validate_draft(out)["ok"]


def test_set_text_material_rebases_utf16_ranges() -> None:
    mat = {"content": json.dumps({"text": "a", "styles": [{"range": [0, 1], "size": 9}]})}
    D.set_text_material_text(mat, "\U0001F600x")
    parsed = json.loads(mat["content"])
    assert parsed["styles"] == [{"range": [0, 3], "size": 9}]
    broken = {"content": "{not json"}
    D.set_text_material_text(broken, "ok")
    assert D.text_of_material(broken) == "ok"
    assert D.text_of_material({"content": "]["}) == ""


def test_long_path_draft(tmp_path: Path) -> None:
    deep = tmp_path
    for i in range(6):
        deep = deep / (f"segment_{i:02d}_" + "x" * 40)
    try:
        deep.mkdir(parents=True)
        (deep / "probe.txt").write_text("ok", encoding="utf-8")
    except OSError:
        pytest.skip("host does not allow long paths")
    assert len(str(deep)) > 260
    spec = make_project(deep, scenes=1, with_audio=False)
    out = deep / "LongDraft"
    try:
        res = compile_draft(spec, out)
    except OSError as exc:  # pragma: no cover - host dependent
        pytest.skip(f"long path not supported by host APIs: {exc}")
    assert res["ok"], res["validation"]
    content, _ = load_draft_content(out)
    save_draft_content(out, content)
    assert validate_draft(out)["ok"]


def test_fwd_path_has_no_backslashes(tmp_path: Path) -> None:
    p = tmp_path / "a b" / "c"
    assert "\\" not in D._fwd_path(p)
    assert D._fwd_path(p).endswith("a b/c")


# ---------------------------------------------------------------------------
# Version-schema detection and refusal on unknown schema
# ---------------------------------------------------------------------------

def test_inspect_reports_schema_versions(built: Path) -> None:
    rep = inspect_draft(built)
    assert rep["schema_version"] == CAPCUT_SCHEMA_VERSION
    assert rep["new_version"] == CAPCUT_NEW_VERSION
    assert rep["app_version"] == D.CAPCUT_APP_VERSION
    assert rep["generated"] is True and rep["protected"] is False
    assert rep["timelines"]["root_timeline_parity"] is True


@pytest.mark.parametrize(
    "field,value",
    [("version", 999999), ("version", None), ("version", "360000"), ("new_version", "999.0.0")],
)
def test_validate_detects_unknown_schema(built: Path, field: str, value) -> None:
    def mutate(c: dict) -> None:
        if value is None:
            c.pop(field, None)
        else:
            c[field] = value
    _rewrite_content(built, mutate)
    v = validate_draft(built)
    assert not v["ok"]
    assert any(e.startswith(f"{field}=") for e in v["errors"])
    rep = inspect_draft(built)  # read-only inspection still works on unknown schemas
    assert rep["ok"]


def test_validate_content_requires_schema_version(built: Path) -> None:
    c, _ = load_draft_content(built)
    assert validate_content(c, built)["ok"]
    c["version"] = 1
    rep = validate_content(c, built)
    assert not rep["ok"] and "version=1" in rep["errors"][0]


def test_patch_refuses_unknown_schema_and_writes_nothing(built: Path) -> None:
    _rewrite_content(built, lambda c: c.__setitem__("version", 999999))
    before = _snapshot(built)
    with pytest.raises(ValueError, match="version=999999"):
        patch_scene(built, "S01", extend_s=0.25)
    with pytest.raises(ValueError, match="nothing written"):
        set_track_flags(built, "main", hidden=True)
    assert _snapshot(built) == before


def test_validate_missing_buckets_and_reference_schema(tmp_path: Path, built: Path) -> None:
    def drop(c: dict) -> None:
        c["materials"].pop("speeds", None)
    _rewrite_content(built, drop)
    v = validate_draft(built)
    assert any("Missing required CapCut 9.2.8 material buckets" in e for e in v["errors"])
    ref = tmp_path / "ref.json"
    ref.write_text(json.dumps({"future_top_key": 1, "materials": {"future_bucket": []},
                               "tracks": [{"segments": [{"future_seg_key": 1}]}]}), encoding="utf-8")
    v2 = validate_draft(built, reference_schema_path=ref)
    errs = "\n".join(v2["errors"])
    assert "future_top_key" in errs and "future_bucket" in errs and "future_seg_key" in errs


def test_validate_structural_failures(tmp_path: Path, built: Path) -> None:
    nothing = tmp_path / "nothing"
    nothing.mkdir()
    v = validate_draft(nothing)
    assert not v["ok"] and "Missing draft_content.json" in v["errors"][0]
    f = _files(built)
    f["root"].write_text("{broken", encoding="utf-8")
    v = validate_draft(built)
    assert not v["ok"] and "not valid JSON" in v["errors"][0]


def test_validate_timeline_desync_and_bad_project(built: Path) -> None:
    f = _files(built)
    tl = json.loads(f["tl"].read_text(encoding="utf-8"))
    tl["name"] = "drifted"
    f["tl"].write_text(json.dumps(tl), encoding="utf-8")
    assert any("out of sync" in e for e in validate_draft(built)["errors"])
    proj = built / "Timelines" / "project.json"
    proj.write_text(json.dumps({"main_timeline_id": "..\\x"}), encoding="utf-8")
    assert any("not a plain timeline id" in e for e in validate_draft(built)["errors"])
    proj.write_text(json.dumps({}), encoding="utf-8")
    assert any("missing main_timeline_id" in e for e in validate_draft(built)["errors"])
    proj.unlink()
    assert any("Timelines/project.json" in e for e in validate_draft(built)["errors"])
    assert validate_draft(built, require_timelines=False)["timelines_verified"] is False


def test_validate_reports_corrupt_meta_instead_of_crashing(built: Path) -> None:
    # BL051-1 regression: a corrupt meta file is a reported error, not a JSONDecodeError.
    _files(built)["meta"].write_text("{corrupt", encoding="utf-8")
    v = validate_draft(built)
    assert not v["ok"] and any("draft_meta_info.json is not valid JSON" in e for e in v["errors"])
    assert v["error_count"] == len(v["errors"])


def test_validate_reports_non_object_meta(built: Path) -> None:
    _files(built)["meta"].write_text("[1, 2]", encoding="utf-8")
    v = validate_draft(built)
    assert not v["ok"] and any("must be a JSON object" in e for e in v["errors"])


def test_validate_reports_non_numeric_meta_duration(built: Path) -> None:
    meta = _files(built)["meta"]
    dm = json.loads(meta.read_text(encoding="utf-8"))
    dm["tm_duration"] = "abc"
    meta.write_text(json.dumps(dm), encoding="utf-8")
    v = validate_draft(built)
    assert not v["ok"] and any("tm_duration ('abc') is not an integer" in e for e in v["errors"])
    assert v["error_count"] == len(v["errors"])


def test_scan_effects_harvests_names_from_user_data_drafts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # scan_local_effects(capcut_user_data=X) with no drafts_root must harvest names from X's drafts.
    from legends_capcut import effects as E

    monkeypatch.delenv("LEGENDS_CAPCUT_DRAFTS_ROOT")
    ud = tmp_path / "alt_ud3"
    dc = {"materials": {"effects": [{"effect_id": "777", "name": "Alt Glow"}]}}
    draft_dir = ud / "Projects" / "com.lveditor.draft" / "d1"
    draft_dir.mkdir(parents=True)
    (draft_dir / "draft_content.json").write_text(json.dumps(dc), encoding="utf-8")
    assert E.harvest_effect_names(user_data=ud)["777"]["name"] == "Alt Glow"
    assert E.harvest_effect_names() == {}
    payload = ud / "Cache" / "effect" / "777" / "h1"
    payload.mkdir(parents=True)
    (payload / "config.json").write_text("{}", encoding="utf-8")
    cat = E.scan_local_effects(ud, tmp_path / "no_app")
    assert any(c["effect_id"] == "777" and c["name"] == "Alt Glow" for c in cat)


# ---------------------------------------------------------------------------
# Doctor / readiness
# ---------------------------------------------------------------------------

def test_doctor_on_bare_sandbox(sandbox_host: Path) -> None:
    rep = doctor.run_doctor()
    assert rep["ok"] is True and rep["version"]
    assert rep["checks"]["capcut_installed"] is False
    assert rep["checks"]["capcut_user_data"] is True
    assert rep["checks"]["drafts_root"] is False
    assert rep["cached_effect_folders"] == 0 and rep["checks"]["effects_cache"] is False
    assert rep["ready"]["compile"] and rep["ready"]["inspect_validate_patch"]
    assert rep["ready"]["gui"] is False
    assert any("CapCut Desktop not found" in n for n in rep["notes"])
    assert rep["paths"]["font"].endswith("Legends-Bold.ttf")
    for key in ("capcut_user_data", "drafts_root", "root_meta_info"):
        assert str(sandbox_host) in rep["paths"][key]


def test_doctor_with_install_cache_and_version_mismatch(sandbox_host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = sandbox_host / "CapCut" / "Apps" / "9.9.1"
    app.mkdir(parents=True)
    monkeypatch.setenv("LEGENDS_CAPCUT_APP_DIR", str(app))
    ud = Path(os.environ["LEGENDS_CAPCUT_USER_DATA"])
    for n in ("111", "222"):
        (ud / "Cache" / "effect" / n).mkdir(parents=True)
    (ud / "Cache" / "effect" / "stray.txt").write_text("x", encoding="utf-8")
    (sandbox_host / "drafts").mkdir()
    rep = doctor.run_doctor()
    assert rep["checks"]["capcut_installed"] and rep["checks"]["drafts_root"]
    assert rep["cached_effect_folders"] == 2 and rep["checks"]["effects_cache"]
    assert rep["installed_capcut_version"] == "9.9.1"
    assert any("9.9.1" in n and D.CAPCUT_APP_VERSION in n for n in rep["notes"])


def test_doctor_explicit_args_and_missing_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ud = tmp_path / "alt_ud"
    ud.mkdir()
    app = tmp_path / "alt_app" / "9.2.8.1"
    app.mkdir(parents=True)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr(doctor, "_has", lambda m: False)
    monkeypatch.delenv("LEGENDS_FONT_PATH")
    # Drop host font candidates outside the sandbox (e.g. DejaVu on Linux runners).
    real_candidates = D.default_capcut_font_candidates
    monkeypatch.setattr(
        D, "default_capcut_font_candidates",
        lambda: tuple(c for c in real_candidates() if str(c).startswith(str(tmp_path))),
    )
    rep = doctor.run_doctor(capcut_user_data=ud, capcut_app_dir=app)
    assert rep["paths"]["capcut_user_data"] == str(ud)
    assert rep["installed_capcut_version"] == "9.2.8.1"
    assert not any("drafts target" in n for n in rep["notes"])
    assert rep["checks"]["ffmpeg"] is False and rep["checks"]["beat_sync_dsp"] is False
    assert rep["ready"]["beat_sync"] is False and rep["ready"]["storyboard"] is False
    joined = " ".join(rep["notes"])
    assert "ffprobe missing" in joined and "numpy and scipy" in joined and "No bold font" in joined
    json.dumps(rep)  # report is JSON-serialisable for the CLI / MCP surfaces


def test_doctor_user_data_arg_drives_derived_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEGENDS_CAPCUT_DRAFTS_ROOT")
    ud = tmp_path / "alt_ud"
    (ud / "Projects" / "com.lveditor.draft").mkdir(parents=True)
    rep = doctor.run_doctor(capcut_user_data=ud)
    assert rep["paths"]["drafts_root"].startswith(str(ud))
    assert rep["paths"]["root_meta_info"].startswith(str(ud))
    assert rep["checks"]["drafts_root"] is True


def test_drafts_root_user_data_arg_precedence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # BL051-2: explicit user_data feeds globalSetting + defaults; LEGENDS_CAPCUT_DRAFTS_ROOT still wins.
    ud = tmp_path / "alt_ud2"
    custom = tmp_path / "custom drafts"
    (ud / "Config").mkdir(parents=True)
    (ud / "Config" / "globalSetting").write_text(f"currentCustomDraftPath={custom}\n", encoding="utf-8")
    env_root = Path(os.environ["LEGENDS_CAPCUT_DRAFTS_ROOT"])
    assert D.default_drafts_root(ud) == env_root
    monkeypatch.delenv("LEGENDS_CAPCUT_DRAFTS_ROOT")
    assert D.default_drafts_root(ud) == custom
    assert D.default_drafts_root(tmp_path / "bare_ud") == tmp_path / "bare_ud" / "Projects" / "com.lveditor.draft"
    assert D.default_root_meta_path(ud) == ud / "Projects" / "com.lveditor.draft" / "root_meta_info.json"
    default_ud = Path(os.environ["LEGENDS_CAPCUT_USER_DATA"])
    assert D.default_root_meta_path() == default_ud / "Projects" / "com.lveditor.draft" / "root_meta_info.json"


def test_default_drafts_root_from_global_setting(sandbox_host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEGENDS_CAPCUT_DRAFTS_ROOT")
    ud = Path(os.environ["LEGENDS_CAPCUT_USER_DATA"])
    assert D.default_drafts_root() == ud / "Projects" / "com.lveditor.draft"
    gs = ud / "Config" / "globalSetting"
    gs.parent.mkdir(parents=True)
    custom = sandbox_host / "My Drafts"
    gs.write_text(f"foo=1\ncurrentCustomDraftPath={custom}\n", encoding="utf-8")
    assert D.default_drafts_root() == custom
    gs.write_text("currentCustomDraftPath=\n", encoding="utf-8")
    assert D.default_drafts_root() == ud / "Projects" / "com.lveditor.draft"


def test_default_app_dir_picks_newest_numeric(sandbox_host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEGENDS_CAPCUT_APP_DIR")
    apps = sandbox_host / "CapCut" / "Apps"
    assert D.default_capcut_app_dir() is None
    for v in ("9.2.8", "9.10.0", "10.0", "beta", "9.3.0.1"):
        (apps / v).mkdir(parents=True)
    (apps / "11.0.txt").write_text("not a dir", encoding="utf-8")
    assert D.default_capcut_app_dir() == apps / "10.0"


def test_cli_doctor_is_hermetic(sandbox_host: Path, capsys: pytest.CaptureFixture) -> None:
    from legends_capcut.cli import main as cli_main

    assert cli_main(["doctor"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert str(sandbox_host) in out["paths"]["capcut_user_data"]
