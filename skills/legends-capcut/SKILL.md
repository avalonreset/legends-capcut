---
name: legends-capcut
description: Build, read and surgically edit CapCut Desktop projects from plain JSON. Use when the user wants to assemble a video edit in CapCut, turn clips and music into a timeline, inspect an existing CapCut project as scenes, extend/trim/replace one scene, add transitions, animations, keyframes, ducking or beat markers, mute or hide tracks, toggle scene ID burn-in, find which CapCut effects are cached locally, read the active CapCut shortcuts, beat-sync music, make storyboard contact sheets, audit readability and pacing, or drive the CapCut window (launch, open project, scrub, watch playback, screenshot).
---

# legends-capcut

Agent-native editing for CapCut Desktop through the `legends-capcut` command or the `legends-capcut mcp` stdio server. Every command prints one JSON object. Read `ok`, then `warnings`.

## Before acting

1. `legends-capcut doctor` shows readiness, missing optional tools and the drafts folder.
2. `legends-capcut scan-effects --kind transition` lists effects CapCut has cached on this machine. Prefer these names in specs.
3. `legends-capcut keymap` returns the active shortcut combos before any GUI action.

## Core loop

```bash
legends-capcut beat-sync music.wav --out-dir media            # optional
legends-capcut build spec.json "Project Name" --review-burnin --register
legends-capcut inspect "Project Name"                         # scenes S01, S02, ...
legends-capcut patch-scene "Project Name" S02 --extend 0.5
legends-capcut storyboard "Project Name" boards
legends-capcut audit-readability "Project Name"
legends-capcut review-burnin "Project Name" off
legends-capcut validate "Project Name"
```

Spec format, clip fields, the explicit `tracks` form and the GUI commands are in `docs/AGENT-RECIPE.md`. Format details are in `docs/CAPCUT-928-INTERNALS.md`.

## Rules

- `inspect`, `scan-effects`, `keymap` and `doctor` are read only. Use them freely on any project.
- Writes are refused (`PermissionError`, exit code `2`) on projects this tool did not generate and on protected project names. Do not try to work around the guard; build a new project instead.
- Patch one scene at a time and re-run `inspect` after each patch. Scene ids are stable and follow timeline order.
- A video scene cannot be extended past its media. Use `--replace` or a longer source.
- With `--no-ripple`, an overlapping change is refused and nothing is written.
- CapCut renders the export. This tool prepares, inspects and reviews.
- Close the project in CapCut (`gui home`) before patching it, then reopen it to see the change.

## MCP

Tools are named `capcut_*` and take the same arguments in snake case (`timeline_spec`, `out_dir`, `draft_dir`, `scene_id`, `extend_s`, `replace_path`, `mode`, `track`). Failures return `{"ok": false, "error_type", "error"}` with `isError` set.
