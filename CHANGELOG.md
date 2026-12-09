# Changelog

## 0.1.2 - 2026-12-09

- `validate_draft` reports a corrupt or truncated `draft_meta_info.json` as a validation issue instead of crashing.
- `doctor --user-data` and effect name harvest now honor the supplied CapCut user-data path instead of falling back to the default location.
- Non-numeric `tm_duration` values are reported as a validation issue instead of raising.
- Hermetic test hardening: new BL-051 regression suite, Linux-safe doctor font test, no reliance on a local CapCut install.

## 0.1.1 - 2026-12-02

- Add canonical `Agent setup (via \`cto-legends\`)` README marker, sync vendored `cto-legends` router skill pin (`ff90a8bd2348`), and standardize release artifact checksums.

## 0.1.0 - 2026-11-26

First release.

- Draft compiler: timeline spec to a complete CapCut Desktop project with main, overlay, text and audio tracks, transitions, animations, keyframes, fades, ducking, beat markers, statements and review burn-in.
- Draft reader and strict validator, including `Timelines` parity and track attribute checks.
- Surgical scene patcher with ripple, clamping, untouched-track verification and atomic multi-copy writes.
- Track mute and hide flags, review burn-in modes.
- Local effect catalog with name lookup, active keymap resolution, readiness doctor.
- Beat sync with downbeats, sections and a diagnostic chart.
- Storyboard contact sheets, readability audit and Windows GUI control.
- Command line tool and stdio MCP server.
- A scene can take replacement media and a new duration in one patch call; the length check uses the requested duration.
- Rejected patches copy no media: replacement files land in `Resources` only after in-memory validation passes, and are removed again if the save fails.
- Release packaging: checks workflow on Ubuntu and Windows, citation, security, contributing, conduct, support and notice files, and a source distribution manifest.
- `routes.json` route map covering every CLI and MCP operation, plus a catalog entry candidate.
- Router skill vendored byte-exact with a pinned source commit and provenance record.
- Banner and social preview art with a Pillow renderer.
