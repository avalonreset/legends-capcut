# Security

Do not include credentials, live tokens, private host inventories, private media, or proprietary project files in public issues. Report suspected vulnerabilities privately through the repository's GitHub security reporting feature when available; otherwise contact the maintainer through a private channel.

## Supported versions

The latest published release is supported. Older releases are not.

## Response timeline

- Initial acknowledgment target: within 72 hours of a private report.
- Triage and remediation plan target: within 7 days for confirmed security issues in the latest release line.

## Execution boundaries

`legends-capcut` is a local CapCut Desktop draft compiler, reader, validator, scene patcher, review toolkit and GUI operator. The core uses the Python standard library only.

- Zero network requests. No command talks to a CapCut service, an account, or any remote host.
- `doctor`, `inspect`, `validate`, `scan-effects` and `keymap` are read only.
- Writes land only in projects this package generated (they carry a `.legends_capcut_generated.json` marker). Hand-made projects and protected project names are refused with `PermissionError`.
- Every write is atomic (temp file plus rename), confined to the draft folder (unsafe timeline ids, symlinks, junctions and placeholder paths that escape the draft are refused), and validated in memory first, so a failed patch writes nothing and copies no media.
- Installed CapCut application files are only ever read.
- `ffmpeg` and `ffprobe` are invoked with argument lists (never a shell string), closed stdin and bounded timeouts.
- The `gui` commands drive the visible CapCut window through Legends Shell Kit under your normal PowerShell execution policy. They never hide windows and never bypass execution policy.
