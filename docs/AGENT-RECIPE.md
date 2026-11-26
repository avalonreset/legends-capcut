# Agent Recipe

How an agent should drive Legends CapCut. Every command prints one JSON object; read `ok` first, then `warnings`.

This repository registers no skill of its own. The single `cto-legends` router skill (`skills/cto-legends/SKILL.md`) sends CapCut requests here; this file is the operator recipe it hands off to. `routes.json` maps every CLI command to its MCP tool, required arguments, access level and platforms.

## Use it when

The user wants to assemble a video edit in CapCut, turn clips and music into a timeline, inspect an existing CapCut project as scenes, extend, trim or replace one scene, add transitions, animations, keyframes, ducking or beat markers, mute or hide tracks, toggle scene ID burn-in, find which CapCut effects are cached locally, read the active CapCut shortcuts, beat-sync music, make storyboard contact sheets, audit readability and pacing, or drive the CapCut window (launch, open project, scrub, watch playback, screenshot).

## Operator rules

- `inspect`, `validate`, `scan-effects`, `keymap` and `doctor` are read only. Use them freely on any project.
- Writes are refused (`PermissionError`, exit code `2`) on projects this tool did not generate and on protected project names. Do not try to work around the guard; build a new project instead.
- Patch one scene at a time and re-run `inspect` after each patch. Scene ids are stable and follow timeline order.
- A video scene cannot be extended past its media. Use `--replace` or a longer source.
- A rejected patch writes nothing and copies no media into `Resources/`.
- With `--no-ripple`, an overlapping change is refused and nothing is written.
- CapCut renders the export. This tool prepares, inspects and reviews.
- Close the project in CapCut (`gui home`) before patching it, then reopen it to see the change. An open editor overwrites disk edits when it saves.

## 1. Check readiness

```bash
legends-capcut doctor
```

Look at `ready`, `checks`, `external_tools` (ffmpeg, ffprobe) and `optional_python` (numpy, scipy, pillow). Missing optional pieces only disable the matching capability.

## 2. Learn the machine

```bash
legends-capcut scan-effects --kind transition --limit 50
legends-capcut keymap
```

`scan-effects` lists what CapCut has already cached locally, so names in a spec resolve to real effect ids and resource paths. `keymap` returns the active preset and the combo for each core action (`cutoff`, `batchCut`, `switchToSelect`, `switchToCut`, `exportVideo`, ...). Set `LEGENDS_CAPCUT_KEYMAP` to force a preset by name.

## 3. Map the music (optional)

```bash
legends-capcut beat-sync media/music.wav --out-dir media
```

Writes `music.beat_map.json` and `music.beat_map.png`. Pass the JSON to `build --beat-map` or as `beat_map_path` in the spec to drop beat markers on the timeline. Use beat times to choose scene durations.

## 4. Write the spec

```json
{
  "name": "Launch Teaser",
  "canvas": {"width": 1920, "height": 1080, "fps": 30},
  "video_track": [
    {"path": "media/hook.mp4", "trim_in_s": 1.2, "duration_s": 3.0,
     "statement": "Edit by talking",
     "transition": {"name": "Dissolve", "duration_ms": 400},
     "animation_in": {"name": "Fade In", "duration_ms": 300}},
    {"path": "media/proof.png", "duration_s": 4.0, "scale_punch": 1.08,
     "keyframes": [{"property": "position_x", "points": [{"t_ms": 0, "value": -0.2}, {"t_ms": 800, "value": 0.0, "curve": "Ease"}]}]}
  ],
  "overlay_track": [{"path": "media/logo.png", "target_start_s": 0.5, "duration_s": 2.0, "scale": 0.4, "x": 0.7, "y": -0.7}],
  "texts": [{"text": "Legends CapCut", "start_s": 0.2, "duration_s": 1.5, "style": "kicker"}],
  "audio_track": [{"path": "media/music.wav", "volume_db": -3, "fade_in_ms": 200, "fade_out_ms": 600,
                   "duck": [{"start_s": 1.0, "end_s": 3.0, "db": -12}]}],
  "beat_map_path": "media/music.beat_map.json",
  "track_flags": {"audio": {"muted": false}}
}
```

Relative media paths resolve against the spec file's folder.

### Visual clip fields (main and overlay)

| Field | Meaning |
| --- | --- |
| `path` | Media file (video or image). |
| `duration_s` | Length on the timeline. Images default to a few seconds; videos default to the remaining media. |
| `trim_in_s` / `source_start_s` | Where to start reading the source. |
| `target_start_s` | Explicit timeline start (overlays). Main track clips are laid end to end. |
| `speed` | Playback speed multiplier. |
| `scale`, `x`, `y`, `rotation`, `alpha` | Static transform. `x` and `y` are normalized, center is `0`. |
| `fit` | `cover` or `contain` against the canvas. |
| `volume` / `volume_db` | Clip audio level. |
| `statement` | Short center statement shown over this scene. |
| `transition` | `{"name" or "effect_id", "duration_ms"}`. Applied between this clip and the next. |
| `animation_in`, `animation_out`, `animation_combo` | `{"name" or "effect_id", "duration_ms"}`. |
| `keyframes` | List of `{"property", "points", "curve"}`. Properties: `scale`, `scale_x`, `scale_y`, `x`, `y`, `rotation`, `alpha`, `volume`, `volume_db`. Points are `[t_s, value]` pairs or `{"t_ms", "value", "curve"}`. Times are relative to the clip start. Scale values are multipliers of the clip's base scale unless `"absolute": true`. |
| `scale_punch` | `true`, a start scale such as `1.08`, or `{"from", "to", "duration_ms"}`. |
| `hidden`, `label` | Hide this clip; free label kept in the inspect output. |

Effects given by `name` are looked up in the local catalog. Give `effect_id` to skip the lookup; add `"lookup": false` to use exactly what you wrote.

### Text clip fields

`text`, `start_s`, `duration_s`, `style` (`headline`, `crimson_accent`, `center_statement`, `review_badge`, `lower_third`, `kicker`) and optional overrides: `color`, `font_size`, `bold`, `alignment`, `x`, `y`, `border_color`, `border_width`, `background_color`, `background_alpha`, `line_max_width`, shadow fields.

### Audio clip fields

`path`, `target_start_s`, `duration_s`, `trim_in_s`, `volume` or `volume_db`, `fade_in_ms`, `fade_out_ms`, `duck` (list of `{"start_s", "end_s", "db"}` in timeline seconds), `keyframes` with `volume_db`.

### Explicit tracks form

Instead of the per-kind keys, give an ordered `tracks` list:

```json
{"tracks": [
  {"kind": "main", "clips": [...]},
  {"kind": "overlay", "name": "B-roll", "hidden": true, "clips": [...]},
  {"kind": "text", "clips": [...]},
  {"kind": "audio", "name": "VO", "clips": [...]},
  {"kind": "audio", "name": "Music", "muted": true, "clips": [...]}
]}
```

Exactly one `main` track. Kinds `video`, `broll`, `pip` and `subtitle` are accepted aliases.

## 5. Build, then look

```bash
legends-capcut build spec.json "Launch Teaser" --review-burnin --register
legends-capcut validate "Launch Teaser"
legends-capcut storyboard "Launch Teaser" boards
legends-capcut audit-readability "Launch Teaser"
```

`--register` adds the project to CapCut Home. `--review-burnin` labels every scene with its id and length so screenshots and storyboards map back to `S01`, `S02`, ...

## 6. Iterate one scene at a time

```bash
legends-capcut inspect "Launch Teaser"
legends-capcut patch-scene "Launch Teaser" S02 --extend 0.5
legends-capcut patch-scene "Launch Teaser" S03 --replace media/better.mp4 --trim-in 2.0
legends-capcut patch-scene "Launch Teaser" S05 --replace media/short.mp4 --duration 2.0
legends-capcut patch-scene "Launch Teaser" S01 --text "A sharper point"
legends-capcut patch-scene "Launch Teaser" S04 --no-scale-punch --hide
```

Rules the patcher enforces:

- Later scenes and companion clips ripple. With `--no-ripple`, a change that would overlap the next scene is refused and nothing is written.
- A video scene cannot be extended past the end of its media. When the replacement clip is shorter than the scene, pass `--duration` in the same call; the length check uses the new duration.
- Replacement media is copied into `Resources/video/` only after the patched project validates in memory, so a refused patch leaves no orphan files.
- Transitions, animations and keyframes are clamped to the new length.
- Every track not involved in the patch is verified unchanged.
- Only projects carrying the generated marker are writable.

## 7. Watch it in CapCut (Windows)

```bash
legends-capcut gui launch
legends-capcut gui open --row 1
legends-capcut gui watch boards/playback.png --duration 8
legends-capcut gui screenshot boards/editor.png
legends-capcut gui home
```

## 8. Finish

```bash
legends-capcut review-burnin "Launch Teaser" off
legends-capcut track-flags "Launch Teaser" Music --unmute
legends-capcut validate "Launch Teaser"
```

Export inside CapCut. The package prepares and inspects projects; CapCut renders them.

## MCP equivalents

Every command above has a `capcut_*` tool with the same arguments in snake case (`draft_dir`, `scene_id`, `extend_s`, `replace_path`, `timeline_spec`, `out_dir`, ...). Call `tools/list` for the exact schemas, or read `routes.json` for the command to tool map.

Register the server with any MCP client:

```json
{"mcpServers": {"legends-capcut": {"command": "legends-capcut", "args": ["mcp"]}}}
```

Failures return `{"ok": false, "error_type": ..., "error": ...}` with `isError` set.
