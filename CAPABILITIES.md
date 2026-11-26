# Capabilities

Each capability is reachable three ways: the `legends-capcut` command, the `capcut_*` MCP tool, and the Python function. Everything returns JSON-safe dictionaries.

## Draft compiler and reader

| Capability | CLI | MCP tool | Python |
| --- | --- | --- | --- |
| Compile a timeline spec into a CapCut project | `build` | `capcut_build` | `compile_draft` |
| Decode any project into scenes, tracks, texts, transitions, animations, keyframes, beat markers | `inspect` | `capcut_inspect` | `inspect_draft` |
| Strict structural validation (references, overlaps, Timelines parity, attribute mirror, UTF-16 ranges, animation bounds, keyframe order, duration) | `validate` | `capcut_validate` | `validate_draft` |

Compiler coverage:

- Main video track, overlay tracks, text tracks and audio tracks, from legacy keys (`video_track`, `overlay_track`, `texts`, `audio_track`) or an explicit `tracks` list.
- Track mute and hide flags at build time (`track_flags` or per-track `muted` / `hidden`).
- Transitions on the outgoing clip, `animation_in`, `animation_out` and `animation_combo` slots.
- Keyframes for alpha, scale, position, rotation and volume, with curves; scale punch presets.
- Audio fades and ducking windows in dB.
- Beat markers from a beat map, `beats_s` or `beats_us`.
- Center statements per scene and an optional review burn-in track that labels every scene `S01 · 2.0s`.
- Opt-in registration in CapCut Home (`root_meta_info.json`).
- Effects requested by name resolve against the local cache when the id is not given.

## Scene patcher

| Capability | CLI | MCP tool | Python |
| --- | --- | --- | --- |
| Replace, trim, set or extend duration, rewrite statement, scale punch, hide one scene | `patch-scene` | `capcut_patch_scene` | `patch_scene` |
| Review burn-in on, off, hide, show | `review-burnin` | `capcut_review_burnin` | `set_review_burnin` |
| Mute or hide one track | `track-flags` | `capcut_track_flags` | `set_track_flags` |

Patch guarantees: later scenes ripple (or the patch is refused on overlap when ripple is off), transitions and keyframes are clamped to the new length, untouched tracks are verified byte-identical, the root draft, `.bak` and `Timelines` copies are written together, and the validator runs after every write. Only generated projects are writable.

## Local machine discovery

| Capability | CLI | MCP tool | Python |
| --- | --- | --- | --- |
| Catalog cached effects, transitions, animations, adjustments and blend modes | `scan-effects` | `capcut_scan_effects` | `scan_local_effects`, `find_local_effect` |
| Resolve the active shortcut preset and core action combos | `keymap` | `capcut_keymap` | `load_active_keymap` |
| Readiness report (paths, optional dependencies, external tools) | `doctor` | `capcut_doctor` | `run_doctor` |

## Audio

| Capability | CLI | MCP tool | Python |
| --- | --- | --- | --- |
| Tempo, beats, downbeats, sections, diagnostic chart | `beat-sync` | `capcut_beat_sync` | `beat_sync`, `analyze_beats` |

Needs the `beats` extra. The optional vocal presence check needs the `audio` extra.

## Vision

| Capability | CLI | MCP tool | Python |
| --- | --- | --- | --- |
| Perpetual storyboard contact sheets, per scene and per act | `storyboard` | `capcut_storyboard` | `storyboard.generate_perpetual_storyboard` |
| Readability and pacing audit | `audit-readability` | `capcut_audit_readability` | `readability.audit_readability` |

## GUI (Windows)

| Capability | CLI | MCP tool |
| --- | --- | --- |
| Status, window list | `gui status`, `gui windows` | `capcut_gui_status`, `capcut_gui_windows` |
| Launch, open project, return home | `gui launch`, `gui open`, `gui home` | `capcut_gui_launch`, `capcut_gui_open`, `capcut_gui_home` |
| Fire a keymap action, scrub the playhead | `gui action`, `gui scrub` | `capcut_gui_action`, `capcut_gui_scrub` |
| Watch playback, screenshot | `gui watch`, `gui screenshot` | `capcut_gui_watch`, `capcut_gui_screenshot` |

## Not included

- No cloud upload, no account login, no export rendering. CapCut renders; this package prepares and inspects.
- No writes to projects it did not generate.
- No downloading of effects; only effects already cached by CapCut are cataloged.
