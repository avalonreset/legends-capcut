"""Regression tests for the hardening pass: path safety, keyframe time space, patch
integrity, subprocess hygiene, readability/storyboard input forms, GUI discovery, optional
dependencies, trims and rebuilds, and validator coverage."""

from __future__ import annotations

import ast
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _media import make_project, write_click_wav, write_png  # noqa: E402

from legends_capcut import cli, doctor, effects, gui, mcp_server, readability, storyboard  # noqa: E402
from legends_capcut import draft as D  # noqa: E402
from legends_capcut.draft import GENERATED_MARKER, compile_draft, validate_draft  # noqa: E402
from legends_capcut.patcher import patch_scene, set_review_burnin  # noqa: E402

PKG = Path(D.__file__).resolve().parent
ROOT = PKG.parent


def _content(d: Path) -> dict:
    return json.loads((d / "draft_content.json").read_text(encoding="utf-8"))


def _main_tid(d: Path) -> str:
    return json.loads((d / "Timelines" / "project.json").read_text(encoding="utf-8"))["main_timeline_id"]


def _fake_video(tmp: Path, name: str = "clip.mp4") -> Path:
    p = tmp / "media" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x00\x00\x00\x18ftypmp42not-a-real-video")
    return p


def _video_clip(path: Path, **extra: Any) -> dict:
    clip = {"path": str(path), "width": 1920, "height": 1080, "media_duration_s": 10.0, "has_audio": False}
    clip.update(extra)
    return clip


@pytest.fixture()
def no_ffprobe(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep fake media deterministic: use the spec hints instead of a real ffprobe."""
    real_which = D.shutil.which
    monkeypatch.setattr(D.shutil, "which", lambda name, *a, **k: None if name in ("ffprobe", "ffmpeg") else real_which(name, *a, **k))


def _try_link(link: Path, target: Path) -> None:
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
    except (OSError, AttributeError) as exc:  # pragma: no cover - platform without links
        pytest.skip(f"cannot create a directory link here: {exc}")


# ---------------------------------------------------------------------------
# F-01 path safety
# ---------------------------------------------------------------------------


def test_unsafe_main_timeline_id_is_refused(tmp_path: Path) -> None:
    out = tmp_path / "draft"
    compile_draft(make_project(tmp_path, scenes=2, with_audio=False), out)
    proj = out / "Timelines" / "project.json"
    data = json.loads(proj.read_text(encoding="utf-8"))
    data["main_timeline_id"] = "../../escape"
    proj.write_text(json.dumps(data), encoding="utf-8")

    info = D.resolve_draft_paths(out)
    assert info["main_timeline_id"] == "" and info["invalid_main_timeline_id"] == "../../escape"
    assert info["timeline_content"] is None
    report = validate_draft(out)
    assert not report["ok"]
    assert any("main_timeline_id" in e for e in report["errors"])
    with pytest.raises(ValueError):
        D.save_draft_content(out, _content(out))
    assert not (tmp_path / "escape").exists()
    assert not D.is_safe_timeline_id("C:evil") and not D.is_safe_timeline_id("a.b") and D.is_safe_timeline_id("A1_b-2")

    tl_only = tmp_path / "tl_only"
    (tl_only / "Timelines").mkdir(parents=True)
    (tl_only / "Timelines" / "project.json").write_text(json.dumps({"main_timeline_id": "../x"}), encoding="utf-8")
    with pytest.raises(ValueError):
        readability._locate_draft_content_json(tl_only)


def test_save_refuses_link_inside_draft(tmp_path: Path) -> None:
    out = tmp_path / "draft"
    compile_draft(make_project(tmp_path, scenes=2, with_audio=False), out)
    tid = _main_tid(out)
    outside = tmp_path / "outside"
    outside.mkdir()
    tl = out / "Timelines" / tid
    shutil.rmtree(tl)
    _try_link(tl, outside)
    with pytest.raises(PermissionError):
        D.save_draft_content(out, _content(out))
    assert list(outside.iterdir()) == []


def test_root_meta_guard_rejects_foreign_files(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=1, with_audio=False)
    other = tmp_path / "notes.json"
    other.write_text(json.dumps({"all_draft_store": []}), encoding="utf-8")
    with pytest.raises(PermissionError):
        compile_draft(spec, tmp_path / "a", register_root_meta=True, root_meta_path=other)
    bad = tmp_path / "x" / "root_meta_info.json"
    bad.parent.mkdir()
    bad.write_text(json.dumps({"something": "else"}), encoding="utf-8")
    with pytest.raises(ValueError):
        compile_draft(spec, tmp_path / "b", register_root_meta=True, root_meta_path=bad)
    assert bad.read_text(encoding="utf-8") == json.dumps({"something": "else"})
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()

    good = tmp_path / "y" / "root_meta_info.json"
    good.parent.mkdir()
    good.write_bytes(b"\xef\xbb\xbf" + json.dumps({"all_draft_store": []}).encode("utf-8"))
    res = compile_draft(spec, tmp_path / "c", register_root_meta=True, root_meta_path=good)
    assert res["ok"]
    store = json.loads(good.read_text(encoding="utf-8-sig"))["all_draft_store"]
    assert len(store) == 1


def test_placeholder_escape_is_refused(tmp_path: Path) -> None:
    d = tmp_path / "draft"
    d.mkdir()
    evil = "##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/../../secret.png"
    with pytest.raises(ValueError):
        D.resolve_media_path(evil, d)
    with pytest.raises(ValueError):
        readability.resolve_draft_media_path(evil, d)
    ok = D.resolve_media_path("##_draftpath_placeholder_0E685133-18CE-45ED-8CB8-2904A212EC80_##/Resources/a.png", d)
    assert ok.resolve().is_relative_to(d.resolve())


# ---------------------------------------------------------------------------
# F-02 keyframes live in source time for media segments
# ---------------------------------------------------------------------------


def test_keyframe_time_space_helpers() -> None:
    assert D.target_to_keyframe_us(0) == 0
    assert D.target_to_keyframe_us(500_000, source_start_us=3_000_000, source_duration_us=4_000_000, speed=2.0) == 4_000_000
    # clamped into the source window
    assert D.target_to_keyframe_us(9_000_000, source_start_us=3_000_000, source_duration_us=4_000_000) == 7_000_000
    seg_media = {"source_timerange": {"start": 3_000_000, "duration": 2_000_000}, "target_timerange": {"start": 0, "duration": 2_000_000}}
    seg_text = {"source_timerange": None, "target_timerange": {"start": 0, "duration": 1_500_000}}
    assert D.keyframe_window(seg_media) == (3_000_000, 5_000_000)
    assert D.keyframe_window(seg_text) == (0, 1_500_000)
    punch = D.scale_punch_track(True, 1.0, 2_000_000, source_start_us=3_000_000, source_duration_us=2_000_000)
    offs = [k["time_offset"] for k in punch["keyframe_list"]]
    assert offs[0] == 3_000_000 and all(3_000_000 <= o <= 5_000_000 for o in offs)


def test_compiled_trimmed_video_keyframes_inside_source_window(tmp_path: Path, no_ffprobe: None) -> None:
    vid = _fake_video(tmp_path)
    spec = {
        "name": "kf",
        "canvas": {"width": 1920, "height": 1080, "fps": 30},
        "video_track": [
            _video_clip(vid, duration_s=2.0, trim_in_s=3.0, scale_punch=True,
                        keyframes=[{"property": "alpha", "points": [[0, 0.0], [0.5, 1.0], [1.9, 1.0]]}]),
            _video_clip(vid, duration_s=1.0, trim_in_s=1.0, speed=2.0, keyframes={"KFTypeAlpha": [[0, 0.2], [0.9, 1.0]]}),
        ],
    }
    out = tmp_path / "kf"
    res = compile_draft(spec, out)
    assert res["ok"], res["validation"]
    main = next(t for t in _content(out)["tracks"] if t["type"] == "video")
    for seg in main["segments"]:
        lo, hi = D.keyframe_window(seg)
        offs = [k["time_offset"] for kf in seg.get("common_keyframes", []) for k in kf["keyframe_list"]]
        assert offs, "expected keyframes"
        assert all(lo <= o <= hi for o in offs), (lo, hi, offs)
    first = main["segments"][0]
    assert first["source_timerange"]["start"] == 3_000_000


def test_validator_keyframe_window_strict_for_generated_warning_for_gui(tmp_path: Path, no_ffprobe: None) -> None:
    vid = _fake_video(tmp_path)
    spec = {"name": "kfv", "video_track": [_video_clip(vid, duration_s=2.0, trim_in_s=3.0, scale_punch=True)]}
    out = tmp_path / "kfv"
    compile_draft(spec, out)
    c = _content(out)
    seg = next(t for t in c["tracks"] if t["type"] == "video")["segments"][0]
    # Write keyframes in target space (the old bug): offset 0 is before the source in-point.
    for kf in seg["common_keyframes"]:
        for i, k in enumerate(kf["keyframe_list"]):
            k["time_offset"] = i * 1000
    report = D.validate_content(c, out, strict_keyframes=True)
    assert not report["ok"] and any("keyframe" in e.lower() for e in report["errors"])
    soft = D.validate_content(c, out, strict_keyframes=False)
    assert soft["ok"] and any("keyframe" in w.lower() for w in soft["warnings"])

    # GUI-authored draft (no generated marker): same data is a warning on disk.
    for name in ("draft_content.json", "draft_content.json.bak"):
        (out / name).write_text(json.dumps(c), encoding="utf-8")
    tl = out / "Timelines" / _main_tid(out)
    for name in ("draft_content.json", "draft_content.json.bak"):
        (tl / name).write_text(json.dumps(c), encoding="utf-8")
    assert not validate_draft(out)["ok"]
    (out / GENERATED_MARKER).unlink()
    gui_report = validate_draft(out)
    assert gui_report["ok"], gui_report["errors"]
    assert any("keyframe" in w.lower() for w in gui_report["warnings"])


def test_patch_trim_rebases_keyframes(tmp_path: Path, no_ffprobe: None) -> None:
    vid = _fake_video(tmp_path)
    spec = {"name": "kfp", "video_track": [_video_clip(vid, duration_s=2.0, trim_in_s=1.0, scale_punch=True), _video_clip(vid, duration_s=2.0)]}
    out = tmp_path / "kfp"
    compile_draft(spec, out)
    before = next(t for t in _content(out)["tracks"] if t["type"] == "video")["segments"][0]
    b_offs = [k["time_offset"] for kf in before["common_keyframes"] for k in kf["keyframe_list"]]
    res = patch_scene(out, "S01", trim_in_s=4.0)
    assert res["ok"], res["validation"]
    seg = next(t for t in _content(out)["tracks"] if t["type"] == "video")["segments"][0]
    offs = [k["time_offset"] for kf in seg["common_keyframes"] for k in kf["keyframe_list"]]
    assert offs == [o + 3_000_000 for o in b_offs]
    lo, hi = D.keyframe_window(seg)
    assert all(lo <= o <= hi for o in offs)
    with pytest.raises(ValueError):
        patch_scene(out, "S01", trim_in_s=10.0)


# ---------------------------------------------------------------------------
# F-03 shell bridge discovery and release checks
# ---------------------------------------------------------------------------


def test_shell_bridge_has_no_policy_bypass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ps1 = tmp_path / "shell.ps1"
    ps1.write_text("# stub\n", encoding="utf-8")
    monkeypatch.setenv("LEGENDS_SHELL_PS1", str(ps1))
    assert gui.discover_shell_ps1() == ps1
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess:
        seen["argv"], seen["kw"] = argv, kw
        return subprocess.CompletedProcess(argv, 0, '{"ok": true}', "")

    monkeypatch.setattr(gui.subprocess, "run", fake_run)
    out = gui._call_shell_command("list-windows")
    assert out["ok"] is True
    lowered = [a.lower() for a in seen["argv"]]
    assert "-executionpolicy" not in lowered and "bypass" not in lowered
    assert str(ps1) in seen["argv"] and seen["kw"]["stdin"] is subprocess.DEVNULL and seen["kw"]["shell"] is False

    monkeypatch.setattr(gui, "discover_shell_ps1", lambda: None)
    missing = gui._call_shell_command("list-windows")
    assert missing["ok"] is False and "shell.ps1" in missing["error"]


def test_release_check_catches_split_argv_and_drive_paths() -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import check_release as cr

    split = '["pwsh", "-NoProfile", "-ExecutionPolicy",\n "Bypass", "-File"]'
    hidden = "argv = ['-WindowStyle', 'Hidden']"
    assert any(__import__("re").search(p, split) for p in cr.FORBIDDEN)
    assert any(__import__("re").search(p, hidden) for p in cr.FORBIDDEN)
    assert cr.DRIVE_PATH_RE.search('X = Path(r"E:\\legends-shell-kit\\scripts\\shell.ps1")')
    assert cr.DRIVE_PATH_RE.search('"F:\\\\capcut\\\\drafts"')
    assert not cr.DRIVE_PATH_RE.search('print("Timeline:\\n")')
    assert not cr.DRIVE_PATH_RE.search('url = "https://example.com/x"')
    for py in PKG.glob("*.py"):
        text = py.read_text(encoding="utf-8")
        assert not [ln for ln in text.splitlines() if cr.DRIVE_PATH_RE.search(ln)], py.name


# ---------------------------------------------------------------------------
# F-04 patch integrity
# ---------------------------------------------------------------------------


def test_empty_text_removes_statement_and_material(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    spec["video_track"][0]["statement"] = "remove me"
    out = tmp_path / "st"
    compile_draft(spec, out)
    c = _content(out)
    st_track = next(t for t in c["tracks"] if t.get("name") == D.STATEMENT_TRACK_NAME)
    mat_id = st_track["segments"][0]["material_id"]
    res = patch_scene(out, "S01", text="")
    assert res["ok"], res["validation"]
    c2 = _content(out)
    st2 = [t for t in c2["tracks"] if t.get("name") == D.STATEMENT_TRACK_NAME]
    assert not st2 or not st2[0]["segments"]
    assert all(m.get("id") != mat_id for m in c2["materials"]["texts"])


def test_ripple_shrink_clamps_straddlers(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=3, with_audio=True)
    spec["texts"] = [{"text": "straddle", "start_s": 0.5, "duration_s": 1.2}]
    out = tmp_path / "rip"
    compile_draft(spec, out)
    res = patch_scene(out, "S01", duration_s=1.0)
    assert res["ok"], res["validation"]
    assert res["clamped_segments"], res
    c = _content(out)
    txt = next(t for t in c["tracks"] if t["type"] == "text" and t.get("name") != D.STATEMENT_TRACK_NAME and t["segments"]
               and t["segments"][0]["target_timerange"]["start"] == 500_000)
    tr = txt["segments"][0]["target_timerange"]
    assert tr["start"] + tr["duration"] == 1_000_000
    assert validate_draft(out)["ok"]


def test_replace_path_rejects_audio(tmp_path: Path) -> None:
    out = tmp_path / "rp"
    compile_draft(make_project(tmp_path, scenes=2, with_audio=False), out)
    snapshot = (out / "draft_content.json").read_bytes()
    wav = write_click_wav(tmp_path / "x.wav", seconds=2.0)
    with pytest.raises(ValueError):
        patch_scene(out, "S01", replace_path=wav)
    assert (out / "draft_content.json").read_bytes() == snapshot


def test_patch_validates_in_memory_before_writing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import legends_capcut.patcher as P

    out = tmp_path / "vm"
    compile_draft(make_project(tmp_path, scenes=2, with_audio=False), out)
    snapshot = (out / "draft_content.json").read_bytes()
    monkeypatch.setattr(P, "validate_content", lambda *a, **k: {"ok": False, "errors": ["forced"], "warnings": []})
    with pytest.raises(ValueError, match="nothing written"):
        patch_scene(out, "S01", extend_s=0.5)
    assert (out / "draft_content.json").read_bytes() == snapshot


# ---------------------------------------------------------------------------
# F-05 subprocess hygiene and MCP / CLI robustness
# ---------------------------------------------------------------------------


def _subprocess_calls(tree: ast.AST) -> list[ast.Call]:
    return [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "run"
        and isinstance(n.func.value, ast.Name) and n.func.value.id == "subprocess"
    ]


def test_every_subprocess_run_closes_stdin_and_ffmpeg_uses_nostdin() -> None:
    for py in sorted(PKG.glob("*.py")):
        src = py.read_text(encoding="utf-8")
        tree = ast.parse(src)
        for call in _subprocess_calls(tree):
            kws = {k.arg: k.value for k in call.keywords}
            assert "stdin" in kws, f"{py.name}:{call.lineno} subprocess.run without stdin"
            assert ast.unparse(kws["stdin"]) == "subprocess.DEVNULL", f"{py.name}:{call.lineno}"
        for node in ast.walk(tree):
            if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) and node.elts[0].value == "ffmpeg":
                vals = [e.value for e in node.elts if isinstance(e, ast.Constant)]
                assert "-nostdin" in vals, f"{py.name}:{node.lineno} ffmpeg argv without -nostdin"


def test_extract_frame_image_survives_ffmpeg_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vid = _fake_video(tmp_path)

    def boom(*a: Any, **k: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=30)

    monkeypatch.setattr(storyboard.subprocess, "run", boom)
    tile = storyboard._extract_frame_image(vid, 1.0, 64, 36, tmp_path, "t")
    assert tile.size == (64, 36)


def test_mcp_rejects_malformed_messages(capsys: pytest.CaptureFixture[str]) -> None:
    h = mcp_server.handle_message
    assert h({"jsonrpc": "2.0", "id": 1, "method": 5})["error"]["code"] == -32600
    assert h({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": [1]})["error"]["code"] == -32602
    assert h({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "capcut_doctor", "arguments": "x"}})["error"]["code"] == -32602
    assert h({"jsonrpc": "2.0", "method": "tools/list"}) is None
    assert h({"jsonrpc": "2.0", "method": "initialize", "params": {}}) is None
    assert h({"jsonrpc": "2.0", "method": "no/such"}) is None
    assert h("nope")["error"]["code"] == -32600

    out = io.StringIO()
    mcp_server.serve(io.StringIO("[]\n"), out)
    resp = json.loads(out.getvalue())
    assert resp["error"]["code"] == -32600 and resp["id"] is None

    def explode(name: str, arguments: Any = None) -> Any:
        raise TypeError("kaboom")

    orig = mcp_server.call_tool
    mcp_server.call_tool = explode  # type: ignore[assignment]
    try:
        r = h({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "capcut_doctor"}})
    finally:
        mcp_server.call_tool = orig  # type: ignore[assignment]
    payload = r["result"]["structuredContent"]
    assert payload["ok"] is False and "traceback" not in payload
    assert "Traceback" in capsys.readouterr().err


def test_call_tool_catches_subprocess_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(a: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=1)

    monkeypatch.setitem(mcp_server.TOOLS["capcut_doctor"], "handler", slow)
    out = mcp_server.call_tool("capcut_doctor", {})
    assert out["ok"] is False and out["error_type"] == "TimeoutExpired"


def test_cli_invalid_scale_punch_is_structured(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.main(["patch-scene", str(tmp_path), "S01", "--scale-punch", "big"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 2 and data["ok"] is False and data["error_type"] == "InvalidArguments"
    assert "--scale-punch" in data["error"]


# ---------------------------------------------------------------------------
# F-06 readability / storyboard inputs and speed
# ---------------------------------------------------------------------------


def test_timeline_model_explicit_tracks_statement_and_probe(tmp_path: Path) -> None:
    a = write_png(tmp_path / "a.png")
    b = write_png(tmp_path / "b.png")
    spec = {
        "tracks": [
            {"kind": "main", "clips": [
                {"path": str(a), "duration_s": 2.0, "statement": "first point"},
                {"path": str(b), "statement": {"text": "second point", "y": 0.1}},
            ]},
            {"kind": "text", "name": "Captions", "clips": [{"text": "caption", "start_s": 0.5, "duration_s": 1.0}]},
        ]
    }
    model = readability.extract_timeline_model(spec)
    segs = model["video_segments"]
    assert len(segs) == 2
    assert segs[1]["duration_us"] == 3_000_000  # photo default when duration is omitted
    texts = [c["text"] for c in model["text_cues"]]
    assert "first point" in texts and "second point" in texts and "caption" in texts
    st = next(c for c in model["text_cues"] if c["text"] == "second point")
    assert st["start_us"] == 2_000_000 and st["style"] == "center_statement"
    starts = [c["start_us"] for c in model["text_cues"]]
    assert starts == sorted(starts)


def test_readability_rejects_binary_media_source(tmp_path: Path) -> None:
    vid = _fake_video(tmp_path)
    with pytest.raises(ValueError, match="timeline_spec"):
        readability.extract_timeline_model(vid)
    out = mcp_server.call_tool("capcut_audit_readability", {"source": str(vid)})
    assert out["ok"] is False and out["error_type"] == "ValueError"
    desc = mcp_server.TOOLS["capcut_storyboard"]["inputSchema"]["properties"]["source"]["description"]
    assert desc == "CapCut draft folder, draft_content.json, or timeline_spec.json."


def test_probe_scales_source_window_by_speed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_window(path: Any, start: float, dur: float, **kw: Any) -> dict:
        seen["start"], seen["dur"] = start, dur
        return {"probed": True, "is_static_image": False, "sample_count": 3, "timestamps_s": [0.0, 2.0, 4.0],
                "frame_mads": [], "mean_mad": 1.0, "max_mad": 1.0, "reveal_complete_s": 2.0, "trailing_static_s": 1.0}

    monkeypatch.setattr(readability, "_probe_source_window", fake_window)
    out = readability.probe_clip_temporal_dynamics(tmp_path / "x.mp4", 1.0, 2.0, speed=2.0)
    assert seen == {"start": 1.0, "dur": 4.0}
    assert out["reveal_complete_s"] == 1.0 and out["trailing_static_s"] == 0.5
    assert out["timestamps_s"] == [0.0, 1.0, 2.0]
    assert storyboard._source_sample_s({"src_start_s": 1.0, "speed": 2.0}, 1.5) == 4.0
    assert storyboard._source_sample_s({"src_start_s": 1.0}, 1.5) == 2.5


# ---------------------------------------------------------------------------
# F-07 GUI keymap, launcher, window choice, playback abort
# ---------------------------------------------------------------------------


def test_gui_keymap_delegates_to_effects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ud = tmp_path / "User Data"
    sc = ud / "Config" / "Shortcut"
    sc.mkdir(parents=True)
    (ud / "Config" / "keymapSettings").write_text("[General]\ncurrentKeymapIndex=3\n", encoding="utf-8")
    (sc / "Final Cut Pro X.json").write_text(json.dumps({"name": "Final Cut Pro X", "sequence": {"cutoff": ["Ctrl+X"]}}), encoding="utf-8")
    (sc / "Custom1.json").write_text(json.dumps({"name": "Custom1", "sequence": {"cutoff": ["Ctrl+K"]}}), encoding="utf-8")
    monkeypatch.setenv("LEGENDS_CAPCUT_USER_DATA", str(ud))
    monkeypatch.delenv("LEGENDS_CAPCUT_KEYMAP", raising=False)
    km = gui.resolve_capcut_keymap()
    assert km["profile"] == "Final Cut Pro X" and km["sequence"]["cutoff"] == ["Ctrl+X"]
    assert km["sequence"]["togglePlay"] == ["Space"]  # factory layer
    monkeypatch.setenv("LEGENDS_CAPCUT_KEYMAP", "Custom1")
    assert gui.resolve_capcut_keymap()["sequence"]["cutoff"] == ["Ctrl+K"]


def test_default_capcut_exe_falls_back_to_versioned_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = tmp_path / "CapCut" / "Apps" / "9.2.8.1234"
    app.mkdir(parents=True)
    (app / "CapCut.exe").write_bytes(b"MZ")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("LEGENDS_CAPCUT_APP_DIR", str(app))
    assert gui.default_capcut_exe() == app / "CapCut.exe"
    (tmp_path / "CapCut" / "Apps" / "CapCut.exe").write_bytes(b"MZ")
    assert gui.default_capcut_exe() == tmp_path / "CapCut" / "Apps" / "CapCut.exe"


def test_home_window_never_picks_full_width_editor() -> None:
    editor = {"app_name": "CapCut", "window_id": 1, "pid": 9, "bounds": {"width": 1920, "height": 1080}}
    home = {"app_name": "CapCut", "window_id": 2, "pid": 9, "bounds": {"width": 1100, "height": 720}}
    assert gui._pick_capcut_window([editor], prefer="home") is None
    assert gui._pick_capcut_window([editor, home], prefer="home")["window_id"] == 2
    assert gui._pick_capcut_window([editor, home], prefer="editor")["window_id"] == 1


def test_open_project_refuses_editor_as_home(monkeypatch: pytest.MonkeyPatch) -> None:
    editor = {"app_name": "CapCut", "window_id": 1, "pid": 9, "bounds": {"width": 1920, "height": 1080}}
    monkeypatch.setattr(gui, "gui_list_windows", lambda: {"ok": True, "windows": [editor]})
    calls: list[Any] = []
    monkeypatch.setattr(gui, "_call_shell_command", lambda *a, **k: calls.append((a, k)) or {"ok": True})
    out = gui.gui_open_project()
    assert out["ok"] is False and calls == []


def test_watch_playback_aborts_when_play_dispatch_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    editor = {"app_name": "CapCut", "window_id": 1, "pid": 9, "bounds": {"width": 1920, "height": 1080}}
    monkeypatch.setattr(gui, "gui_list_windows", lambda: {"ok": True, "windows": [editor]})
    monkeypatch.setattr(gui, "focus_window", lambda h: True)
    monkeypatch.setattr(gui.time, "sleep", lambda s: None)
    calls: list[str] = []

    def fake_call(sub: str, *, tool: str | None = None, **kw: Any) -> dict:
        calls.append(str(tool))
        if tool == "set_config":
            return {"ok": True}
        return {"ok": False, "error": "bridge down"}

    monkeypatch.setattr(gui, "_call_shell_command", fake_call)
    out = gui.gui_watch_playback(tmp_path / "w.png", duration_s=1.0)
    assert out["ok"] is False and "dispatch failed" in out["error"]
    assert calls.count("get_window_state") == 0
    assert len([c for c in calls if c != "set_config"]) == 1  # no second toggle that would start playback


# ---------------------------------------------------------------------------
# F-08 optional dependency gating
# ---------------------------------------------------------------------------


def test_doctor_gates_vision_features(monkeypatch: pytest.MonkeyPatch) -> None:
    real = doctor._has
    monkeypatch.setattr(doctor, "_has", lambda m: False if m in ("numpy", "PIL") else real(m))
    rep = doctor.run_doctor()
    assert rep["ready"]["storyboard"] is False and rep["ready"]["readability"] is False
    assert any("vision" in n for n in rep["notes"])
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'vision = ["numpy>=1.24", "Pillow>=10"]' in text and '"faster-whisper>=1.0"' in text
    src = (PKG / "readability.py").read_text(encoding="utf-8")
    assert "\nimport numpy" not in src


# ---------------------------------------------------------------------------
# F-09 audio trims, bare names, rebuild identity
# ---------------------------------------------------------------------------


def test_audio_trim_in_and_eof_guard(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=True)
    spec["audio_track"][0]["trim_in_s"] = 2.0
    out = tmp_path / "au"
    res = compile_draft(spec, out)
    assert res["ok"], res["validation"]
    a_seg = next(t for t in _content(out)["tracks"] if t["type"] == "audio")["segments"][0]
    assert a_seg["source_timerange"]["start"] == 2_000_000
    spec["audio_track"][0]["trim_in_s"] = 12.0
    with pytest.raises(ValueError):
        compile_draft(spec, tmp_path / "au2")
    spec["audio_track"][0].pop("trim_in_s")
    spec["audio_track"][0]["trim_in_ms"] = 500
    res3 = compile_draft(spec, tmp_path / "au3")
    a3 = next(t for t in _content(tmp_path / "au3")["tracks"] if t["type"] == "audio")["segments"][0]
    assert res3["ok"] and a3["source_timerange"]["start"] == 500_000


def test_dot_slash_name_stays_in_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    drafts = tmp_path / "drafts"
    drafts.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv("LEGENDS_CAPCUT_DRAFTS_ROOT", str(drafts))
    monkeypatch.setattr(D, "default_drafts_root", lambda: drafts)
    spec = make_project(tmp_path, scenes=1, with_audio=False)
    res = compile_draft(spec, "./MyCut")
    assert Path(res["draft_dir"]).resolve() == (work / "MyCut").resolve()
    assert not (drafts / "MyCut").exists()
    assert D._is_bare_name("MyCut") and not D._is_bare_name("./MyCut") and not D._is_bare_name("..")
    (drafts / "Other").mkdir()
    assert mcp_server._source("Other") == str(drafts / "Other")
    assert mcp_server._source("./Other") == "./Other"


def test_rebuild_reuses_ids_and_prunes_stale_timelines(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    out = tmp_path / "rb"
    compile_draft(spec, out)
    first_id = _content(out)["id"]
    tid = _main_tid(out)
    stale = out / "Timelines" / "STALE-0000"
    stale.mkdir()
    (stale / "draft_content.json").write_text("{}", encoding="utf-8")
    res = compile_draft(spec, out)
    assert res["ok"]
    assert _content(out)["id"] == first_id and _main_tid(out) == tid
    assert not stale.exists()
    assert (out / "Timelines" / tid / "draft_content.json").is_file()


# ---------------------------------------------------------------------------
# F-10 catalog cache, validator coverage, render index
# ---------------------------------------------------------------------------


def test_scan_local_effects_refreshes_catalog_cache(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(effects, "_CATALOG_CACHE", [{"effect_id": "old", "name": "Old", "kind": "filter"}])
    monkeypatch.setenv("LEGENDS_CAPCUT_USER_DATA", str(tmp_path / "none"))
    monkeypatch.setenv("LEGENDS_CAPCUT_APP_DIR", str(tmp_path / "none-app"))
    monkeypatch.setattr(effects, "default_drafts_root", lambda user_data=None: tmp_path / "no-drafts")
    fresh = effects.scan_local_effects()
    assert effects._CATALOG_CACHE is fresh
    assert effects.find_local_effect("Old") is None


def test_validator_flags_duplicate_animation_ids_and_missing_images(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    spec["video_track"][0]["animation_in"] = {"name": "Fade In", "effect_id": "8001", "duration_ms": 300, "lookup": False}
    spec["video_track"][1]["animation_in"] = {"name": "Fade In", "effect_id": "8001", "duration_ms": 300, "lookup": False}
    out = tmp_path / "va"
    compile_draft(spec, out)
    c = _content(out)
    anims = c["materials"]["material_animations"]
    assert len(anims) >= 2
    anims[1]["id"] = anims[0]["id"]
    rep = D.validate_content(c, out)
    assert not rep["ok"] and any("duplicate" in e.lower() for e in rep["errors"])

    c2 = _content(out)
    c2["materials"].setdefault("images", []).append({"id": "IMGX", "type": "photo", "path": str(tmp_path / "gone.png")})
    rep2 = D.validate_content(c2, out)
    assert any("gone.png" in e for e in rep2["errors"]), rep2["errors"]


def test_review_burnin_reindexes_render_order(tmp_path: Path) -> None:
    out = tmp_path / "ri"
    compile_draft(make_project(tmp_path, scenes=2, with_audio=True), out)
    for mode in ("on", "off", "on"):
        res = set_review_burnin(out, mode=mode)
        assert res["ok"], res
        for i, t in enumerate(_content(out)["tracks"]):
            for seg in t["segments"]:
                assert seg["track_render_index"] == i, (mode, t.get("name"), i)


# ---------------------------------------------------------------------------
# F-13 single-call replace_path + duration_s, and zero orphan copies on rejection
# ---------------------------------------------------------------------------


def _replace_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, short_s: float = 2.5) -> tuple[Path, Path]:
    import legends_capcut.patcher as P

    vid = _fake_video(tmp_path)
    spec = {"name": "rpl", "video_track": [_video_clip(vid, duration_s=5.0), _video_clip(vid, duration_s=3.0)]}
    out = tmp_path / "rpl"
    res = compile_draft(spec, out)
    assert res["ok"], res["validation"]
    short = _fake_video(tmp_path, "short.mp4")
    probe = {"kind": "video", "width": 1280, "height": 720, "duration_us": int(short_s * 1_000_000),
             "has_audio": False, "fps": 30.0}
    monkeypatch.setattr(P, "probe_media", lambda *a, **k: dict(probe))
    return out, short


def _resource_files(out: Path) -> set[str]:
    res = out / "Resources"
    return {str(p.relative_to(res)) for p in res.rglob("*") if p.is_file()} if res.is_dir() else set()


def test_single_call_replace_with_shorter_clip_and_duration(
    tmp_path: Path, no_ffprobe: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, short = _replace_fixture(tmp_path, monkeypatch)
    before_files = _resource_files(out)
    res = patch_scene(out, "S01", replace_path=short, duration_s=2.0)
    assert res["ok"], res["validation"]
    assert res["new_duration_s"] == 2.0
    seg = next(t for t in _content(out)["tracks"] if t["type"] == "video")["segments"][0]
    assert seg["target_timerange"]["duration"] == 2_000_000
    assert seg["source_timerange"]["start"] + seg["source_timerange"]["duration"] <= 2_500_000
    added = _resource_files(out) - before_files
    assert added == {str(Path("video") / "short.mp4")}, added
    vmat = next(m for m in _content(out)["materials"]["videos"] if m["id"] == seg["material_id"])
    assert vmat["path"].endswith("/Resources/video/short.mp4"), vmat["path"]
    assert any("replaced media with short.mp4" in c for c in res["changes"]), res["changes"]
    assert validate_draft(out)["ok"]


def test_rejected_replace_copies_zero_files(
    tmp_path: Path, no_ffprobe: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    import legends_capcut.patcher as P

    out, short = _replace_fixture(tmp_path, monkeypatch)
    snapshot = (out / "draft_content.json").read_bytes()
    meta_snapshot = (out / "draft_meta_info.json").read_bytes()
    before_files = _resource_files(out)

    # Too short for the unchanged 5s scene: refused before anything is copied.
    with pytest.raises(ValueError, match="shorter than scene"):
        patch_scene(out, "S01", replace_path=short)
    # Still too short for the requested length.
    with pytest.raises(ValueError):
        patch_scene(out, "S01", replace_path=short, duration_s=3.0)
    # Fits, but in-memory validation refuses the result.
    monkeypatch.setattr(P, "validate_content", lambda *a, **k: {"ok": False, "errors": ["forced"], "warnings": []})
    with pytest.raises(ValueError, match="nothing written"):
        patch_scene(out, "S01", replace_path=short, duration_s=2.0)

    assert _resource_files(out) == before_files
    assert (out / "draft_content.json").read_bytes() == snapshot
    assert (out / "draft_meta_info.json").read_bytes() == meta_snapshot
