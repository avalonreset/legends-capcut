from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _media import make_project, write_click_wav  # noqa: E402

from legends_capcut import __version__  # noqa: E402
from legends_capcut import beats as B  # noqa: E402
from legends_capcut.cli import main as cli_main  # noqa: E402
from legends_capcut.draft import compile_draft  # noqa: E402
from legends_capcut.effects import (  # noqa: E402
    CORE_ACTIONS,
    FACTORY_KEYMAP,
    find_local_effect,
    hotkey_for,
    load_active_keymap,
    scan_local_effects,
    split_combo,
    summarize_catalog,
)
from legends_capcut.mcp_server import TOOLS, call_tool, handle_message, serve  # noqa: E402

REPO = Path(__file__).resolve().parents[1]


def _fake_capcut(root: Path) -> tuple[Path, Path, Path]:
    ud = root / "User Data"
    cache = ud / "Cache" / "effect"
    for eid, cfg_name in (("7001", None), ("7002", "star"), ("7003", "Editor_Sticker_Config_TAG_x")):
        payload = cache / eid / "a1b2c3"
        payload.mkdir(parents=True)
        cfg = {"name": cfg_name} if cfg_name else {}
        (payload / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
        (cache / eid / "a1b2c3_tmp").mkdir()
    (cache / "7009").mkdir()  # empty folder (download in progress) is skipped
    app = root / "Apps" / "9.2.8.3974"
    dab = app / "Resources" / "DefaultAdjustBundle"
    for name in ("brightness_v2", "FC"):
        (dab / name).mkdir(parents=True)
        (dab / name / "config.json").write_text("{}", encoding="utf-8")
    mm = app / "Resources" / "MixMode"
    (mm / "hashA").mkdir(parents=True)
    (mm / "hashB").mkdir()
    (mm / "MixMode.json").write_text(
        json.dumps({"resourceList": [{"nameId": "soft_light", "effectId": "871337", "resourceId": "99", "path": "hashA"}]}),
        encoding="utf-8",
    )
    drafts = root / "drafts"
    harvested = drafts / "some draft"
    harvested.mkdir(parents=True)
    (harvested / "draft_content.json").write_text(
        json.dumps({"materials": {
            "transitions": [{"effect_id": "7001", "name": "Pull In", "category_name": "Camera"}],
            "material_animations": [{"animations": [{"id": "7004", "name": "Bounce", "type": "in"}]}],
        }}),
        encoding="utf-8",
    )
    return ud, app, drafts


def test_scan_local_effects_catalog(tmp_path: Path) -> None:
    ud, app, drafts = _fake_capcut(tmp_path)
    cat = scan_local_effects(ud, app, drafts_root=drafts)
    by_id = {e["effect_id"]: e for e in cat}
    assert by_id["7001"]["name"] == "Pull In" and by_id["7001"]["kind"] == "transition"
    assert by_id["7001"]["path"].endswith("7001/a1b2c3")
    assert by_id["7002"]["name"] == "star"
    assert by_id["7003"]["name"] == ""
    assert "7009" not in by_id
    assert by_id["brightness_v2"]["kind"] == "adjustment"
    assert by_id["871337"]["name"] == "soft_light" and by_id["871337"]["kind"] == "mix_mode"
    assert any(e["kind"] == "mix_mode" and e["name"] == "hashB" for e in cat)
    summary = summarize_catalog(cat)
    assert summary["count"] == len(cat) and summary["by_kind"]["adjustment"] == 2
    hit = find_local_effect("pull", kind="transition", catalog=cat)
    assert hit and hit["effect_id"] == "7001"
    assert find_local_effect("7002", catalog=cat)["name"] == "star"
    assert find_local_effect("nothing-like-this", catalog=cat) is None


def test_scan_effects_empty_in_ci(tmp_path: Path) -> None:
    assert scan_local_effects(tmp_path / "nope", tmp_path / "nope-app", drafts_root=tmp_path / "nodrafts") == []


def test_compile_resolves_transition_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ud, app, drafts = _fake_capcut(tmp_path / "capcut")
    import legends_capcut.effects as E

    monkeypatch.setattr(E, "_CATALOG_CACHE", scan_local_effects(ud, app, drafts_root=drafts))
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    spec["video_track"][0]["transition"] = {"name": "Pull In", "duration_ms": 500}
    res = compile_draft(spec, tmp_path / "named")
    c = json.loads((tmp_path / "named" / "draft_content.json").read_text(encoding="utf-8"))
    t = c["materials"]["transitions"][0]
    assert t["effect_id"] == "7001" and t["path"].endswith("7001/a1b2c3")
    assert res["ok"]


def _keymap_dir(root: Path, index: int | None, presets: dict[str, dict]) -> Path:
    ud = root / "User Data"
    cfg = ud / "Config"
    (cfg / "Shortcut").mkdir(parents=True)
    if index is not None:
        (cfg / "keymapSettings").write_text(f"[General]\nconfigVersion=0\ncurrentKeymapIndex={index}\n", encoding="utf-8")
    for name, seq in presets.items():
        (cfg / "Shortcut" / f"{name}.json").write_text(json.dumps({"name": name, "sequence": seq}), encoding="utf-8")
    return ud


def test_keymap_resolves_active_custom(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEGENDS_CAPCUT_KEYMAP", raising=False)
    custom1 = {"cutoff": ["Ctrl+K"], "batchCut": ["Ctrl+Shift+K"], "switchToSelect": ["V"], "switchToCut": ["C"],
               "exportVideo": ["Ctrl+M"], "togglePlay": ["Space"]}
    custom2 = {"cutoff": ["Ctrl+X"]}
    ud = _keymap_dir(tmp_path, 0, {"Custom1": custom1, "Custom2": custom2, "Premiere Pro": {"cutoff": ["Ctrl+K"]}})
    km = load_active_keymap(ud)
    assert km["keymap"] == "Custom1" and km["resolution"].startswith("keymapSettings")
    assert km["core"]["cutoff"] == "Ctrl+K" and km["core"]["exportVideo"] == "Ctrl+M"
    assert km["core"]["returnDraftPage"] == "Ctrl+Alt+Q"
    assert "returnDraftPage" in km["factory_fallback_actions"]
    assert set(km["core"]) == set(CORE_ACTIONS)
    assert km["core_combos"]["batchCut"] == ["ctrl", "shift", "k"]
    monkeypatch.setenv("LEGENDS_CAPCUT_KEYMAP", "Custom2")
    km2 = load_active_keymap(ud)
    assert km2["keymap"] == "Custom2" and km2["core"]["cutoff"] == "Ctrl+X"
    assert hotkey_for("cutoff", km2) == ["ctrl", "x"]


def test_keymap_index_and_factory_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEGENDS_CAPCUT_KEYMAP", raising=False)
    ud = _keymap_dir(tmp_path / "a", 1, {"Custom1": {"cutoff": ["Ctrl+K"]}, "Custom2": {"cutoff": ["Alt+S"]}})
    assert load_active_keymap(ud)["core"]["cutoff"] == "Alt+S"
    km = load_active_keymap(tmp_path / "nothing")
    assert km["resolution"] == "factory_defaults" and km["core"]["cutoff"] == FACTORY_KEYMAP["cutoff"][0]
    assert km["core"]["switchToSelect"] == "A"
    assert split_combo("Ctrl++") == ["ctrl", "+"]
    with pytest.raises(KeyError):
        hotkey_for("noSuchAction", km)


def test_load_beat_markers_formats(tmp_path: Path) -> None:
    assert B.load_beat_markers_us({"beats_s": [0.5, 1.0]}) == [500_000, 1_000_000]
    assert B.load_beat_markers_us({"beats_us": [250_000]}) == [250_000]
    assert B.load_beat_markers_us([{"time_s": 2.0}, {"time_us": 100}]) == [100, 2_000_000]
    p = tmp_path / "bm.json"
    p.write_text(json.dumps({"beats": [{"time_us": 5}, {"time_us": 5}]}), encoding="utf-8")
    assert B.load_beat_markers_us(p) == [5]
    assert B.load_beat_markers_us(None) == []


@pytest.mark.skipif(not B.dsp_available(), reason="numpy/scipy not installed")
def test_beat_sync_click_track(tmp_path: Path) -> None:
    wav = write_click_wav(tmp_path / "click.wav", seconds=16.0, bpm=120.0)
    res = B.beat_sync(wav, tmp_path / "out", png=True)
    assert res["ok"]
    assert 110 <= res["bpm"] <= 130 or 55 <= res["bpm"] <= 65 or 230 <= res["bpm"] <= 250
    assert res["beat_count"] >= 8
    assert Path(res["beat_map_json"]).is_file()
    if res["beat_map_png"]:
        assert Path(res["beat_map_png"]).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    markers = B.load_beat_markers_us(Path(res["beat_map_json"]))
    assert markers == sorted(markers) and len(markers) == res["beat_count"]


def _rpc(method: str, params: dict | None = None, mid: int | None = 1) -> dict:
    msg: dict = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        msg["id"] = mid
    if params is not None:
        msg["params"] = params
    return msg


def test_mcp_handshake_and_tools_list() -> None:
    init = handle_message(_rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))
    assert init["result"]["serverInfo"] == {"name": "legends-capcut", "version": __version__}
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert handle_message(_rpc("notifications/initialized", mid=None)) is None
    assert handle_message(_rpc("ping"))["result"] == {}
    tools = handle_message(_rpc("tools/list"))["result"]["tools"]
    names = {t["name"] for t in tools}
    for required in ("capcut_doctor", "capcut_inspect", "capcut_build", "capcut_validate", "capcut_patch_scene",
                     "capcut_review_burnin", "capcut_track_flags", "capcut_scan_effects", "capcut_keymap",
                     "capcut_beat_sync", "capcut_storyboard", "capcut_audit_readability", "capcut_gui_status",
                     "capcut_gui_launch", "capcut_gui_open", "capcut_gui_home", "capcut_gui_watch",
                     "capcut_gui_scrub", "capcut_gui_action", "capcut_gui_screenshot"):
        assert required in names
    for t in tools:
        assert t["inputSchema"]["type"] == "object"
    assert handle_message(_rpc("bogus/method"))["error"]["code"] == -32601
    assert handle_message(_rpc("tools/call", {"name": "nope", "arguments": {}}))["error"]["code"] == -32602


def test_mcp_build_inspect_patch_roundtrip(tmp_path: Path) -> None:
    spec = make_project(tmp_path, scenes=2)
    out = tmp_path / "mcp draft"
    r = handle_message(_rpc("tools/call", {"name": "capcut_build", "arguments": {"timeline_spec": spec, "out_dir": str(out),
                                                                                  "include_review_burnin": True}}))
    res = r["result"]
    assert res["isError"] is False and res["structuredContent"]["ok"]
    assert json.loads(res["content"][0]["text"])["draft_dir"] == str(out.resolve())
    r = handle_message(_rpc("tools/call", {"name": "capcut_patch_scene", "arguments": {"draft_dir": str(out), "scene_id": "S02", "extend_s": 0.5}}))
    assert r["result"]["structuredContent"]["ok"]
    r = handle_message(_rpc("tools/call", {"name": "capcut_review_burnin", "arguments": {"draft_dir": str(out), "mode": "hide"}}))
    assert r["result"]["structuredContent"]["hidden"] is True
    r = handle_message(_rpc("tools/call", {"name": "capcut_inspect", "arguments": {"draft_dir": str(out)}}))
    scenes = r["result"]["structuredContent"]["scenes"]
    assert scenes[1]["duration_s"] == pytest.approx(3.0)
    bad = handle_message(_rpc("tools/call", {"name": "capcut_patch_scene", "arguments": {"draft_dir": str(tmp_path / "1030"), "scene_id": "S01"}}))
    assert bad["result"]["isError"] is True
    assert bad["result"]["structuredContent"]["error_type"] == "PermissionError"
    unknown = call_tool("capcut_inspect", {"draft_dir": str(out), "zzz": 1})
    assert unknown["error_type"] == "InvalidArguments"


def test_mcp_sibling_modules_degrade_cleanly() -> None:
    # Sibling vision/GUI modules may be absent; the tool must answer with JSON, never crash.
    r = call_tool("capcut_gui_status", {})
    assert isinstance(r, dict) and "ok" in r


def test_mcp_stdio_loop() -> None:
    lines = "\n".join(json.dumps(m) for m in (
        _rpc("initialize", {}, 1), _rpc("notifications/initialized", mid=None), _rpc("tools/list", mid=2),
    )) + "\nnot json\n"
    out = io.StringIO()
    serve(io.StringIO(lines), out)
    responses = [json.loads(l) for l in out.getvalue().splitlines()]
    assert [r.get("id") for r in responses] == [1, 2, None]
    assert responses[2]["error"]["code"] == -32700


def test_mcp_subprocess_stdio(tmp_path: Path) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "legends_capcut", "mcp"],
        input=json.dumps(_rpc("initialize", {})) + "\n" + json.dumps(_rpc("tools/call", {"name": "capcut_keymap",
                                                                                          "arguments": {"capcut_user_data": str(tmp_path)}}, 2)) + "\n",
        capture_output=True, text=True, timeout=60, cwd=str(REPO), encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    resp = [json.loads(l) for l in proc.stdout.splitlines() if l.strip()]
    assert resp[0]["result"]["serverInfo"]["name"] == "legends-capcut"
    assert resp[1]["result"]["structuredContent"]["resolution"] == "factory_defaults"


def test_cli_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    spec = make_project(tmp_path, scenes=2, with_audio=False)
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    out = tmp_path / "cli draft"
    assert cli_main(["build", str(spec_path), str(out), "--review-burnin"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    assert cli_main(["validate", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["error_count"] == 0
    assert cli_main(["patch-scene", str(out), "S01", "--duration", "1.25", "--scale-punch", "1.08"]) == 0
    assert json.loads(capsys.readouterr().out)["new_duration_s"] == pytest.approx(1.25)
    assert cli_main(["track-flags", str(out), "burnin", "--hide"]) == 0
    assert json.loads(capsys.readouterr().out)["attribute"] == 2
    assert cli_main(["review-burnin", str(out), "off"]) == 0
    capsys.readouterr()
    assert cli_main(["inspect", str(out)]) == 0
    info = json.loads(capsys.readouterr().out)
    assert [s["scene_id"] for s in info["scenes"]] == ["S01", "S02"]
    assert cli_main(["keymap", "--user-data", str(tmp_path / "none")]) == 0
    assert json.loads(capsys.readouterr().out)["resolution"] == "factory_defaults"
    assert cli_main(["scan-effects", "--user-data", str(tmp_path / "none"), "--app-dir", str(tmp_path / "none"),
                     "--drafts-root", str(tmp_path / "none")]) == 0
    assert json.loads(capsys.readouterr().out)["summary"]["count"] == 0
    assert cli_main(["doctor"]) == 0
    assert json.loads(capsys.readouterr().out)["version"] == __version__
    assert cli_main(["patch-scene", str(tmp_path / "bleu dott"), "S01", "--extend", "1"]) == 2
    assert json.loads(capsys.readouterr().out)["error_type"] == "PermissionError"
