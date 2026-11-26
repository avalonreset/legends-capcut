"""Offline release checks for links, private residue, EDR hygiene, versions, and required artifacts."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SKIP = {".git", ".venv", "venv", "dist", "build", ".build", "__pycache__", ".pytest_cache", ".ruff_cache", "node_modules"}
REQUIRED = [
    ".legends-module",
    ".gitattributes",
    ".gitignore",
    "VERSION",
    "README.md",
    "CAPABILITIES.md",
    "CHANGELOG.md",
    "LICENSE",
    "NOTICE",
    "THIRD_PARTY_NOTICES.md",
    "CITATION.cff",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SUPPORT.md",
    "MANIFEST.in",
    "routes.json",
    ".legends-router-pin",
    ".github/workflows/checks.yml",
    "pyproject.toml",
    "assets/banner.png",
    "assets/social-preview.png",
    "assets/manifest.json",
    "docs/AGENT-RECIPE.md",
    "docs/CAPCUT-928-INTERNALS.md",
    "docs/catalog-entry.candidate.json",
    "docs/router-provenance.json",
    "skills/cto-legends/SKILL.md",
    "scripts/check_release.py",
    "scripts/render_banner.py",
    "legends_capcut/__init__.py",
    "legends_capcut/__main__.py",
    "legends_capcut/draft.py",
    "legends_capcut/patcher.py",
    "legends_capcut/effects.py",
    "legends_capcut/beats.py",
    "legends_capcut/doctor.py",
    "legends_capcut/cli.py",
    "legends_capcut/mcp_server.py",
    "legends_capcut/storyboard.py",
    "legends_capcut/readability.py",
    "legends_capcut/gui.py",
    "tests/test_draft_and_patcher.py",
    "tests/test_effects_keymap_and_mcp.py",
    "tests/test_storyboard_readability_gui.py",
    "tests/test_hardening_regressions.py",
]
# Evergreen copy never pins a release number or a tool/module count. The vendored router
# skill is byte-exact upstream text, so it is verified by hash instead.
EVERGREEN = ["README.md", "docs/AGENT-RECIPE.md", "assets/manifest.json"]
TEXT_SUFFIXES = {".md", ".py", ".json", ".toml", ".yml", ".yaml", ".in", ".txt", ".cfg", ".ini", ".cff", ".svg"}
TEXT_NAMES = {"LICENSE", "NOTICE", "VERSION", ".legends-module", ".legends-router-pin", ".gitattributes", ".gitignore"}
# Router skill pin: the single registered skill is the cto-legends router, vendored byte-exact.
ROUTER_SKILL = "skills/cto-legends/SKILL.md"
ROUTER_CANONICAL_REPO = "https://github.com/avalonreset/cto-legends"
ROUTER_CANONICAL_PATH = "cto_legends/SKILL.md"
ROUTER_PIN_RE = re.compile(r"[0-9a-f]{40}")
ROUTES_SCHEMA = "legends.routes/v1"
ROUTE_FIELDS = ("id", "intent", "cli", "mcp_tool", "required", "access", "platforms")
ASSET_SIZES = {"banner.png": (1280, 360), "social-preview.png": (1280, 640)}
WORKFLOW_NEEDS = ("ubuntu-latest", "windows-latest", "python -m pytest", "scripts/check_release.py")
ACTION_PIN_RE = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)", re.M)
FORBIDDEN = [
    r"(?i)[a-z]:\\users\\",
    r"(?i)\.tail[a-z0-9]+\.ts\.net",
    r"(?i)sk_live_[a-z0-9]{12,}",
    r"(?i)rk_live_[a-z0-9]{12,}",
    r"gh[pousr]_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{22,}",
    r"sk-proj-[A-Za-z0-9_-]{20,}",
    r"sk-svcacct-[A-Za-z0-9_-]{20,}",
    r"sk-ant-[A-Za-z0-9_-]{20,}",
    r"\bASIA[0-9A-Z]{16}\b",
    r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b",
    r"\bAIza[0-9A-Za-z_-]{35}\b",
    r"-----BEGIN (?:RSA |OPENSSH |EC |DSA |ENCRYPTED |PGP )?PRIVATE KEY-----",
    r"CREATE_NO_WINDOW",
    r"0x08000000",
    r"(?i)windowsHide\s*:\s*true",
    # Separators cover both command strings and split argv lists ("-ExecutionPolicy", "Bypass").
    r"(?i)-WindowStyle[\s\"',]+Hidden",
    r"(?i)-ExecutionPolicy[\s\"',]+Bypass",
    r"ctypes\.windll",
    r"(?i)CryptUnprotectData",
    r"(?i)GetAsyncKeyState",
    r"(?i)IndexedDB",
    r"(?i)ctolegends\.com",
    r"(?i)rccol",
]
INTERNAL_MARKERS = [
    r"(?i)\bStage\s+[0-9][a-z]?\b",
    r"\bBT-[0-9]{2,}\b",
    r"\bC[1-9]-[0-9]{2,}\b",
    r"\bCN-[0-9]{2,}\b",
    r"(?i)\bCarbon\s+Pass\b",
    r"(?i)\bbattle-test\b",
]
AI_ATTRIBUTION = [
    r"(?i)co-authored-by:\s*(claude|gpt|chatgpt|copilot|gemini|codex)",
    r"(?i)generated (with|by) (claude|chatgpt|copilot|gemini|an ai)",
    r"(?i)\bwritten by (claude|chatgpt|copilot|gemini)\b",
    r"noreply@anthropic\.com",
]
FORBIDDEN_FILES = {".pem", ".key", ".p12", ".pfx", ".ps1", ".bat", ".cmd", ".vbs", ".ahk"}
PNG_METADATA_CHUNKS = {"tEXt", "iTXt", "zTXt", "eXIf"}
WEBP_METADATA_CHUNKS = {b"EXIF", b"XMP "}
# Machine-specific drive paths (D: and up) must not be hardcoded in package code; CapCut and
# sibling tools are discovered dynamically (globalSetting, env vars, PATH).
DRIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[d-zD-Z]:(?:\\{1,2}|/)[A-Za-z0-9_.$-]")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
SEMVER_RE = re.compile(r"\b\d+\.\d+\.\d+\b")
MODULE_COUNT_RE = re.compile(r"(?i)\b\d+\s+(modules|tools|capabilities|commands)\b")



def image_metadata_issues(path: Path) -> list[str]:
    """Flag raster metadata chunks that can carry authoring residue."""
    try:
        raw = path.read_bytes()
    except OSError:
        return [f"Cannot read image: {path}"]
    issues: list[str] = []
    suffix = path.suffix.lower()
    if suffix == ".png":
        if raw[:8] != b"\x89PNG\r\n\x1a\n":
            return [f"Not a PNG file: {path}"]
        offset = 8
        while offset + 8 <= len(raw):
            length = struct.unpack(">I", raw[offset : offset + 4])[0]
            chunk = raw[offset + 4 : offset + 8]
            try:
                name = chunk.decode("latin1")
            except UnicodeError:
                break
            if name in PNG_METADATA_CHUNKS:
                issues.append(f"Image metadata chunk {name} in {path.name}; strip authoring residue.")
            if name == "IEND":
                break
            offset += 12 + length
    elif suffix == ".webp":
        if raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
            return [f"Not a WebP file: {path}"]
        offset = 12
        while offset + 8 <= len(raw):
            tag = raw[offset : offset + 4]
            length = struct.unpack("<I", raw[offset + 4 : offset + 8])[0]
            if tag in WEBP_METADATA_CHUNKS:
                issues.append(f"Image metadata chunk {tag!r} in {path.name}; strip authoring residue.")
                break
            offset += 8 + length + (length % 2)
    return issues


def check_links(md_path: Path, root: Path) -> list[str]:
    errors: list[str] = []
    text = md_path.read_text(encoding="utf-8-sig")
    stripped = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    stripped = re.sub(r"`[^`\n]+`", "", stripped)
    rel = md_path.relative_to(root)
    for target_link in MARKDOWN_LINK_RE.findall(stripped):
        if target_link.startswith(("https://", "http://", "mailto:", "#")):
            continue
        cleaned = unquote(target_link.split("#", 1)[0].split("?", 1)[0]).strip()
        if not cleaned or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", cleaned):
            continue
        resolved = (md_path.parent / cleaned).resolve()
        if not resolved.is_relative_to(root.resolve()) or not resolved.exists():
            errors.append(f"Broken or external local link: {rel}: {target_link}")
    return errors


def _pyproject_version(text: str) -> str:
    in_project = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            m = re.match(r'version\s*=\s*"([^"]+)"', stripped)
            if m:
                return m.group(1)
    return ""


def _init_version(path: Path) -> str:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    except (OSError, SyntaxError):
        return ""
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
            if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                return node.value.value
    return ""


def check_versions(root: Path) -> list[str]:
    errors: list[str] = []
    version_file = root / "VERSION"
    if not version_file.is_file():
        return errors
    version = version_file.read_text(encoding="utf-8-sig").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        errors.append(f"VERSION is not semantic: {version!r}")
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        py_version = _pyproject_version(pyproject.read_text(encoding="utf-8-sig"))
        if py_version != version:
            errors.append(f"pyproject.toml version {py_version!r} != VERSION {version!r}")
    init_version = _init_version(root / "legends_capcut" / "__init__.py")
    if init_version != version:
        errors.append(f"legends_capcut.__version__ {init_version!r} != VERSION {version!r}")
    changelog = root / "CHANGELOG.md"
    if changelog.is_file():
        headings = re.findall(r"^##\s+\[?(\d+\.\d+\.\d+)\]?", changelog.read_text(encoding="utf-8-sig"), re.M)
        if not headings or headings[0] != version:
            errors.append(f"CHANGELOG.md top entry {headings[:1]} != VERSION {version!r}")
    for rel_path, pattern in (
        ("CITATION.cff", rf"^version:\s*{re.escape(version)}\s*$"),
        ("docs/catalog-entry.candidate.json", rf'"version"\s*:\s*"{re.escape(version)}"'),
    ):
        p = root / rel_path
        if p.is_file() and not re.search(pattern, p.read_text(encoding="utf-8-sig"), re.M):
            errors.append(f"{rel_path} version does not match VERSION {version!r}")
    module_file = root / ".legends-module"
    if module_file.is_file():
        name = module_file.read_text(encoding="utf-8-sig").strip()
        if name != "legends-capcut":
            errors.append(f".legends-module names {name!r}, expected 'legends-capcut'")
    return errors


def check_evergreen(root: Path) -> list[str]:
    errors: list[str] = []
    for rel in EVERGREEN:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8-sig")
        for m in SEMVER_RE.finditer(text):
            errors.append(f"Evergreen file pins a version number ({m.group(0)}): {rel}")
        for m in MODULE_COUNT_RE.finditer(text):
            errors.append(f"Evergreen file pins a count ({m.group(0)}): {rel}")
    return errors


def check_skill(root: Path) -> list[str]:
    """One registered skill: the cto-legends router, byte-exact and pinned to its source commit."""
    errors: list[str] = []
    skills_dir = root / "skills"
    skill_files = sorted(
        p.relative_to(skills_dir).as_posix()
        for p in skills_dir.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    ) if skills_dir.is_dir() else []
    if skill_files != ["cto-legends/SKILL.md"]:
        errors.append(f"One-skill rule violation under skills/: {skill_files}")
        return errors
    raw = (root / ROUTER_SKILL).read_bytes()
    m = re.match(r"---\n(.*?)\n---\n", raw.decode("utf-8", errors="replace"), re.S)
    if not m or not re.search(r"^name:\s*cto-legends\s*$", m.group(1), re.M):
        errors.append(f"{ROUTER_SKILL} front matter must name the cto-legends router")
    if b"\r\n" in raw:
        errors.append(f"{ROUTER_SKILL} must keep upstream LF line endings")
    pin_path = root / ".legends-router-pin"
    prov_path = root / "docs" / "router-provenance.json"
    if not (pin_path.is_file() and prov_path.is_file()):
        return errors
    pin = pin_path.read_text(encoding="utf-8-sig").strip()
    if not ROUTER_PIN_RE.fullmatch(pin):
        errors.append(f".legends-router-pin is not a full commit sha: {pin!r}")
    try:
        prov = json.loads(prov_path.read_text(encoding="utf-8-sig"))
    except ValueError:
        return errors + ["docs/router-provenance.json is not valid JSON"]
    expected = {
        "canonical_repo": ROUTER_CANONICAL_REPO,
        "canonical_path": ROUTER_CANONICAL_PATH,
        "vendored_path": ROUTER_SKILL,
        "source_commit": pin,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    for key, want in expected.items():
        if prov.get(key) != want:
            errors.append(f"docs/router-provenance.json {key} {prov.get(key)!r} != {want!r}")
    return errors


def _registered_tools(root: Path) -> set[str]:
    server = root / "legends_capcut" / "mcp_server.py"
    if not server.is_file():
        return set()
    return set(re.findall(r'^\s{4}"(capcut_[a-z_]+)":\s*\{', server.read_text(encoding="utf-8-sig"), re.M))


def check_routes(root: Path) -> list[str]:
    """routes.json maps every registered MCP tool exactly once to a CLI command."""
    errors: list[str] = []
    path = root / "routes.json"
    if not path.is_file():
        return errors
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        return ["routes.json is not valid JSON"]
    if doc.get("schema") != ROUTES_SCHEMA:
        errors.append(f"routes.json schema must be {ROUTES_SCHEMA}")
    if doc.get("module") != "legends-capcut":
        errors.append("routes.json module must be legends-capcut")
    levels = doc.get("access_levels") or {}
    routes = doc.get("routes") or []
    seen_ids: set[str] = set()
    tools: list[str] = []
    for i, route in enumerate(routes):
        missing = [f for f in ROUTE_FIELDS if f not in route]
        if missing:
            errors.append(f"routes.json route {i} lacks {missing}")
            continue
        if route["id"] in seen_ids:
            errors.append(f"routes.json duplicate id {route['id']}")
        seen_ids.add(route["id"])
        tools.append(route["mcp_tool"])
        if not str(route["cli"]).startswith("legends-capcut "):
            errors.append(f"routes.json {route['id']} cli must start with legends-capcut")
        if route["access"] not in levels:
            errors.append(f"routes.json {route['id']} access {route['access']!r} is not a declared access level")
    registered = _registered_tools(root)
    dupes = sorted({t for t in tools if tools.count(t) > 1})
    if dupes:
        errors.append(f"routes.json maps tools more than once: {dupes}")
    for name in sorted(registered - set(tools)):
        errors.append(f"routes.json is missing registered MCP tool: {name}")
    for name in sorted(set(tools) - registered):
        errors.append(f"routes.json names unregistered MCP tool: {name}")
    return errors


def _png_size(raw: bytes) -> tuple[int, int] | None:
    if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", raw[16:24])


def check_assets(root: Path) -> list[str]:
    """Banner and social preview match the manifest digests and their fixed canvas sizes."""
    errors: list[str] = []
    manifest = root / "assets" / "manifest.json"
    if not manifest.is_file():
        return errors
    try:
        mdata = json.loads(manifest.read_text(encoding="utf-8-sig"))
        entries = list(mdata["files"])
    except (ValueError, KeyError, TypeError):
        return ["assets/manifest.json is not a manifest with files"]
    if mdata.get("product") != "legends-capcut":
        errors.append("assets/manifest.json product must be legends-capcut")
    if mdata.get("font_redistributed") is not False:
        errors.append("assets/manifest.json must set font_redistributed: false")
    names = set()
    for entry in entries:
        name = str(entry.get("name", ""))
        names.add(name)
        try:
            raw = (root / "assets" / name).read_bytes()
        except OSError:
            errors.append(f"Manifest asset missing: {name}")
            continue
        if len(raw) != entry.get("bytes"):
            errors.append(f"Manifest byte mismatch: {name}")
        if hashlib.sha256(raw).hexdigest() != entry.get("sha256"):
            errors.append(f"Manifest hash mismatch: {name}")
        want = ASSET_SIZES.get(name)
        if want and _png_size(raw) != want:
            errors.append(f"assets/{name} must be {want[0]}x{want[1]}, found {_png_size(raw)}")
    for name in sorted(set(ASSET_SIZES) - names):
        errors.append(f"assets/manifest.json missing expected asset: {name}")
    return errors


def check_workflow(root: Path) -> list[str]:
    errors: list[str] = []
    path = root / ".github" / "workflows" / "checks.yml"
    if not path.is_file():
        return errors
    text = path.read_text(encoding="utf-8-sig")
    for need in WORKFLOW_NEEDS:
        if need not in text:
            errors.append(f"checks.yml must include {need!r}")
    for ref in ACTION_PIN_RE.findall(text):
        if not re.search(r"@[0-9a-f]{40}$", ref):
            errors.append(f"checks.yml action is not pinned to a full commit sha: {ref}")
    if not re.search(r"(?m)^permissions:\s*\n\s+contents:\s*read\s*$", text):
        errors.append("checks.yml must declare read-only contents permissions")
    return errors


def check_manifest_in(root: Path) -> list[str]:
    errors: list[str] = []
    path = root / "MANIFEST.in"
    if not path.is_file():
        return errors
    lines = {ln.strip() for ln in path.read_text(encoding="utf-8-sig").splitlines()}
    for name in ("LICENSE", "NOTICE", "VERSION", ".legends-module", ".legends-router-pin", "routes.json",
                 "CITATION.cff", "SECURITY.md", "THIRD_PARTY_NOTICES.md"):
        if f"include {name}" not in lines:
            errors.append(f"MANIFEST.in must include {name}")
    for rule in ("recursive-include skills *.md", "recursive-include docs *.md *.json"):
        if rule not in lines:
            errors.append(f"MANIFEST.in must contain: {rule}")
    return errors


def check_tool_registry(root: Path) -> list[str]:
    """Every CLI command must reach a registered MCP tool, checked without importing the package."""
    errors: list[str] = []
    server = root / "legends_capcut" / "mcp_server.py"
    cli = root / "legends_capcut" / "cli.py"
    if not (server.is_file() and cli.is_file()):
        return errors
    registered = _registered_tools(root)
    referenced = set(re.findall(r'return "(capcut_[a-z_]+)"', cli.read_text(encoding="utf-8-sig")))
    for name in sorted(referenced - registered):
        errors.append(f"cli.py routes to unregistered MCP tool: {name}")
    if not registered:
        errors.append("mcp_server.py registers no capcut_* tools")
    return errors


def check(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for rel in REQUIRED:
        if not (root / rel).is_file():
            errors.append(f"Missing required file: {rel}")
    errors.extend(check_versions(root))
    errors.extend(check_evergreen(root))
    errors.extend(check_skill(root))
    errors.extend(check_tool_registry(root))
    errors.extend(check_routes(root))
    errors.extend(check_assets(root))
    errors.extend(check_workflow(root))
    errors.extend(check_manifest_in(root))
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        text = pyproject.read_text(encoding="utf-8-sig")
        if 'legends-capcut = "legends_capcut.cli:main"' not in text:
            errors.append("pyproject.toml must expose the legends-capcut console script")
        if not re.search(r'(?m)^license\s*=\s*(\{\s*text\s*=\s*)?"MIT"', text):
            errors.append("pyproject.toml must declare the MIT license")
    license_file = root / "LICENSE"
    if license_file.is_file() and "MIT License" not in license_file.read_text(encoding="utf-8-sig"):
        errors.append("LICENSE must be the MIT license text")
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if not path.is_file() or any(p in SKIP or p.endswith(".egg-info") for p in rel.parts):
            continue
        if path.suffix.lower() in FORBIDDEN_FILES:
            errors.append(f"Forbidden file extension must not ship: {rel}")
            continue
        if path.suffix.lower() in {".png", ".webp"}:
            errors.extend(f"{rel}: {issue}" for issue in image_metadata_issues(path))
            continue
        if path.suffix not in TEXT_SUFFIXES and path.name not in TEXT_NAMES:
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]", text):
            errors.append(f"Control character or replacement character in text file: {rel}")
        is_self = path.name == "check_release.py"
        if not is_self and not rel.as_posix().startswith("tests/"):
            for pattern in FORBIDDEN:
                if re.search(pattern, text):
                    errors.append(f"Possible private or EDR-sensitive residue ({pattern}): {rel}")
        if not is_self:
            for marker in INTERNAL_MARKERS + AI_ATTRIBUTION:
                if re.search(marker, text):
                    errors.append(f"Internal marker or attribution ({marker}) must not ship: {rel}")
        if path.suffix == ".py" and not is_self and (rel.parts[0] == "legends_capcut" or rel.parts[0] == "scripts"):
            for lineno, line in enumerate(text.splitlines(), 1):
                if DRIVE_PATH_RE.search(line):
                    errors.append(f"Hardcoded drive path in package code: {rel}:{lineno}")
        if "\u2014" in text or "\u2013" in text:
            errors.append(f"Disallowed em/en-dash: {rel}")
        if path.suffix == ".md":
            errors.extend(check_links(path, root))
    if (root / ".git").exists():
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "log", "--format=%H%x20%B"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    for marker in INTERNAL_MARKERS + AI_ATTRIBUTION:
                        if re.search(marker, line):
                            errors.append(f"Internal marker or attribution ({marker}) in git log: {line}")
        except (OSError, subprocess.SubprocessError):
            pass
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Offline release checks.")
    parser.add_argument("--root", type=Path, default=ROOT)
    options = parser.parse_args()
    failures = check(options.root)
    for failure in failures:
        print(failure)
    print(f"Release checks: {'FAIL' if failures else 'PASS'} ({len(failures)} issues)")
    sys.exit(bool(failures))
