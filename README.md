# Legends CapCut

Agent-native editing for CapCut Desktop. Legends CapCut compiles a plain JSON timeline into a real CapCut project, reads any existing project back into scenes, patches one scene without touching the rest, and gives an agent eyes and hands on the running editor.

It is a Python package with a command line tool and a thin stdio MCP server. The core needs only the standard library.

## What it does

| Plane | What you get |
| --- | --- |
| Draft compiler | Timeline spec in, complete CapCut project folder out: video, overlay, text and audio tracks, transitions, in and out animations, keyframes, beat markers, audio fades and ducking, review burn-in. |
| Draft reader | `inspect` decodes any project (including ones you made by hand) into scenes `S01`, `S02`, ... with source paths, statements, transitions, animations and keyframes. Read only. |
| Scene patcher | Replace, trim, extend or shorten one scene, rewrite its statement, add or remove a scale punch, hide it. Later scenes ripple; untouched tracks stay byte-identical. |
| Track flags | Mute or hide any track the same way the CapCut track header does. |
| Effect scanner | Catalogs the effects, transitions, animations, adjustments and blend modes already cached on this machine, so a spec can ask for `"Pull In"` by name. |
| Keymap reader | Resolves the active CapCut shortcut preset and returns the real combo for each core action, falling back to factory defaults. |
| Beat sync | Tempo, beats, downbeats and song sections from an audio file, plus a diagnostic PNG. |
| Vision | Perpetual storyboard contact sheets and a readability and pacing audit. |
| GUI | Launch CapCut, open a project, scrub, watch playback, take screenshots, fire keymap actions. Windows only. |

## Install

```bash
pip install "legends-capcut @ git+https://github.com/avalonreset/legends-capcut"
```

Optional extras:

```bash
pip install "legends-capcut[beats]"   # numpy, scipy, pillow for beat sync and charts
pip install "legends-capcut[audio]"   # soundfile and faster-whisper for the vocal presence check
pip install "legends-capcut[vision]"  # numpy and pillow for storyboards, readability probes and GUI capture
```

`ffmpeg` and `ffprobe` on `PATH` are used for media probing, cover frames and audio decoding when present.

## Quick start

```bash
legends-capcut doctor
legends-capcut build spec.json "My Cut" --review-burnin --register
legends-capcut inspect "My Cut"
legends-capcut patch-scene "My Cut" S03 --extend 1.5
legends-capcut review-burnin "My Cut" hide
legends-capcut validate "My Cut"
```

A bare project name such as `"My Cut"` lands in CapCut's configured drafts folder (override with `--drafts-root` or `LEGENDS_CAPCUT_DRAFTS_ROOT`); any path with a separator is used as given. Every command prints one JSON object. Exit code `0` means success, `2` means a refused or invalid request, `1` means an unexpected failure.

A minimal spec:

```json
{
  "name": "Launch Teaser",
  "canvas": {"width": 1920, "height": 1080, "fps": 30},
  "video_track": [
    {"path": "media/hook.mp4", "duration_s": 3.0, "statement": "Edit by talking",
     "transition": {"name": "Dissolve", "duration_ms": 400}},
    {"path": "media/proof.png", "duration_s": 4.0, "scale_punch": true,
     "animation_in": {"name": "Fade In", "duration_ms": 300}}
  ],
  "audio_track": [{"path": "media/music.wav", "fade_in_ms": 200, "fade_out_ms": 600,
                   "duck": [{"start_s": 1.0, "end_s": 3.0, "db": -12}]}],
  "beat_map_path": "media/music.beat_map.json"
}
```

The full spec reference, with every clip field and the explicit `tracks` form, is in [docs/AGENT-RECIPE.md](docs/AGENT-RECIPE.md).

## MCP server

```bash
legends-capcut mcp
```

Speaks MCP over stdio (newline-delimited JSON-RPC). Register it with any MCP client:

```json
{"mcpServers": {"legends-capcut": {"command": "legends-capcut", "args": ["mcp"]}}}
```

Tools are named `capcut_*` and mirror the CLI: `capcut_doctor`, `capcut_build`, `capcut_inspect`, `capcut_validate`, `capcut_patch_scene`, `capcut_review_burnin`, `capcut_track_flags`, `capcut_scan_effects`, `capcut_keymap`, `capcut_beat_sync`, `capcut_storyboard`, `capcut_audit_readability` and the `capcut_gui_*` family. Each returns structured JSON; failures come back as `{"ok": false, "error_type": ..., "error": ...}` with `isError` set.

## Python API

```python
from legends_capcut import compile_draft, inspect_draft, patch_scene, set_track_flags

res = compile_draft("spec.json", "My Cut", include_review_burnin=True)
scenes = inspect_draft(res["draft_dir"])["scenes"]
patch_scene(res["draft_dir"], "S02", extend_s=1.0)
set_track_flags(res["draft_dir"], "burnin", hidden=True)
```

## Safety

- `inspect`, `scan-effects`, `keymap` and `doctor` never write anything.
- Writes only go to projects this package generated, which carry a `.legends_capcut_generated.json` marker. Hand-made projects are refused with `PermissionError`.
- A small list of protected project names is refused outright, even if a marker is present.
- Every write goes through a temp file and an atomic rename, updates the root draft, its `.bak`, and the `Timelines` copies together, then re-runs the validator. Patches are validated in memory first, so a change that would not validate writes nothing.
- Draft paths are confined to the project folder: unsafe timeline ids, symlinked or junctioned targets and placeholder paths that climb out of the draft are refused.
- The `capcut_gui_*` tools drive CapCut through Legends Shell Kit. Point `LEGENDS_SHELL_PS1` at its `shell.ps1` if it is not on `PATH` or in a sibling checkout; it runs under your normal PowerShell execution policy.
- Installed CapCut application files are only ever read.

## Development

```bash
pip install -e ".[test,beats]"
python -m pytest
python scripts/check_release.py
```

Format internals (draft layout, timing units, track flags, material buckets) are documented in [docs/CAPCUT-928-INTERNALS.md](docs/CAPCUT-928-INTERNALS.md). The full capability list is in [CAPABILITIES.md](CAPABILITIES.md).

## License

MIT. See [LICENSE](LICENSE).
