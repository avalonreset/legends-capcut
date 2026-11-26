# CapCut Desktop Draft Internals

Reference for the draft format Legends CapCut reads and writes, as observed in CapCut Desktop 9.2.8 for Windows. Everything here was learned by reading project files and installed resources; nothing is patched or injected into the application.

## Locations

| What | Where |
| --- | --- |
| User data | `%LOCALAPPDATA%\CapCut\User Data` |
| Drafts folder | `User Data\Projects\com.lveditor.draft` unless `Config\globalSetting` sets `currentCustomDraftPath` |
| Home registry | `<drafts folder>\root_meta_info.json` |
| Effect cache | `User Data\Cache\effect\<effect_id>\<payload hash>\` |
| Shortcut presets | `User Data\Config\keymapSettings` and `User Data\Config\Shortcut\*.json` |
| Built-in adjustments | `<app>\Resources\DefaultAdjustBundle\<name>\config.json` |
| Blend modes | `<app>\Resources\MixMode\MixMode.json` plus one hash folder per mode |

Legends CapCut honors `LEGENDS_CAPCUT_DRAFTS_ROOT` and `LEGENDS_CAPCUT_KEYMAP` overrides.

## Project folder

```
<project>/
  draft_content.json          main timeline (root copy)
  draft_content.json.bak      byte-identical backup
  draft_meta_info.json        name, id, tm_duration, materials summary, cover
  draft_virtual_store.json    material ownership tree
  draft_cover.jpg             cover frame
  Timelines/
    project.json              {"main_timeline_id": <draft_content.id>, "timelines": [...]}
    <timeline id>/
      draft_content.json      byte-identical to the root copy
      draft_content.json.bak
  .legends_capcut_generated.json   written by Legends CapCut only
```

CapCut 9.2.8 prefers the `Timelines` copy when it opens a project. Legends CapCut always writes all four `draft_content` copies together through temp files and atomic renames, and the validator reports `out of sync` when they diverge.

## draft_content.json

Header fields: `version` `360000`, `new_version` `"183.0.0"`, `platform.app_id` `359289`, `canvas_config` (width, height, ratio), `fps`, `duration`, `tracks`, `materials`, `keyframes`, `config`.

Every time is an integer number of microseconds.

### Materials

`materials` holds 55 buckets (videos, audios, texts, transitions, material_animations, speeds, canvases, sound_channel_mappings, vocal_separations, placeholder_infos, beats, audio_fades, and more). Every bucket is present even when empty; a missing bucket can make CapCut reject the file. Segments refer to materials by id through `material_id` and `extra_material_refs`.

Media paths may be absolute or use the placeholder form `##_draftpath_placeholder_<uuid>_##/relative/path`, which resolves against the project folder.

### Tracks

Each track has `type` (`video`, `text`, `audio`, `effect`, `filter`), a `flag`, an `attribute` bitmask and `segments`.

| Track | `flag` |
| --- | --- |
| Main video | `0` |
| Overlay video | `2` |
| Text | `1` |
| Audio | `0` |

`attribute` bits: `1` muted, `2` hidden. The value is mirrored into every segment's `track_attribute`. A single clip is hidden with `segment.visible = false`.

### Segments

`target_timerange` places the clip on the timeline, `source_timerange` selects the media range, `speed` scales between them. `clip` holds the static transform (`scale`, `transform`, `rotation`, `alpha`); `uniform_scale.on` must be `false` when separate X and Y scale keyframes are used. `render_index` and `track_render_index` order drawing.

Main track segments must not overlap and are laid end to end. Overlay, text and audio segments must not overlap within their own track.

### Transitions

A transition lives in `materials.transitions` (`effect_id`, `resource_id`, `path`, `duration`, `is_overlap`) and its id goes into the **outgoing** segment's `extra_material_refs`. Its duration must fit inside both neighboring clips.

### Animations

`materials.material_animations` entries have `type` `"sticker_animation"` and an `animations` list. Each animation has `type` `in`, `out` or `group`, plus `start` and `duration`. An `out` animation starts at `segment duration - animation duration`, so it must be rebased whenever the segment length changes.

### Keyframes

`segment.common_keyframes` is a list of property tracks. Each track has a `property_type` (`KFTypePositionX`, `KFTypePositionY`, `KFTypeScaleX`, `KFTypeScaleY`, `KFTypeRotation`, `KFTypeAlpha`, `KFTypeGlobalAlpha`, `KFTypeVolume`, ...) and `keyframe_list` entries with `time_offset`, `values`, and `curveType` (`Line`, `Ease`, `FreeCurveInOut`, `FreeCurveLine`). Offsets must be increasing. For video, photo and audio segments `time_offset` is in source media time: it runs from `source_timerange.start` to `source_timerange.start + source_timerange.duration`, so a clip trimmed to start at 3 s keys its first frame at 3000000, and a 2x speed clip advances two source microseconds per timeline microsecond. Text and sticker segments have no source range and key from 0 to `target_timerange.duration`.

Volume is linear: `10 ** (dB / 20)`.

### Text

Text materials store a JSON string in `content` with `text` and `styles`. Style ranges are counted in UTF-16 code units, so an emoji counts as two. Legends CapCut computes ranges that way and the validator checks them.

### Beats

Beat markers live in `materials.beats` and are referenced from the audio segment. Times are microseconds from the start of the audio.

## draft_meta_info.json

Carries `draft_id`, `draft_name`, `tm_duration` (must equal the timeline duration), `draft_materials` (type `0` lists imported media), `draft_cover`, and timestamps in seconds and microseconds. Legends CapCut updates `tm_duration` on every patch.

## root_meta_info.json

The CapCut Home list. `all_draft_store` holds one entry per project with its folder path, name, cover, duration and timestamps. Legends CapCut only writes it when asked (`--register`) and merges by folder path.

## Effect cache

`Cache\effect\<effect_id>\<hash>\` holds a downloaded effect. Folders ending `_tmp` and empty folders are incomplete downloads and are ignored. `config.json` sometimes has a human name; internal tag names such as `Editor_Sticker_Config_TAG_*` are discarded. Better names are harvested read-only from existing projects, which store `effect_id`, `name` and `category_name` for every transition and animation they use.

## Shortcuts

`keymapSettings` is INI with `[General] currentKeymapIndex`. Indexes `0` to `2` select `Custom1` to `Custom3`; the next indexes select the `Final Cut Pro X` and `Premiere Pro` presets. Each `Shortcut\<name>.json` is `{"name": ..., "sequence": {"<action>": ["<combo>", ...]}}`. Actions missing from the active preset fall back to factory defaults, for example `cutoff` `Ctrl+B`, `batchCut` `Ctrl+Shift+B`, `switchToSelect` `A`, `switchToCut` `B`, `exportVideo` `Ctrl+E`.

## Editing while CapCut is open

CapCut keeps the open project in memory and writes it back when you leave the editor or it autosaves. A disk edit made while the project is open is overwritten. Return to Home first (`legends-capcut gui home`, which saves), patch, then reopen the card. Because CapCut prefers the `Timelines` copy on open, a write that updates only the root `draft_content.json` is ignored, so every Legends CapCut write updates all four copies together.

## Media in Resources

Generated projects copy their media into `Resources/video`, `Resources/overlays` and `Resources/audio` and reference it with forward-slash paths. A name collision gets a short hash suffix instead of overwriting. Replacement media from `patch-scene --replace` is copied only after the patched project validates in memory, so a refused patch leaves the folder untouched.
