"""Render the Precision Noir banner and social preview for legends-capcut.

Usage:
    python scripts/render_banner.py --font path/to/Legends-Bold.ttf

The font is located from ``--font``, then ``LEGENDS_FONT``, then ``LEGENDS_FONT_DIR``
(which must hold ``Legends-Bold.ttf``). A ``Legends-Regular.ttf`` next to the bold face is
used for the subtitle when present. The font itself is never copied into the repository.

Writes ``assets/banner.png`` (1280x360), ``assets/social-preview.png`` (1280x640) and
``assets/manifest.json`` with byte counts and SHA-256 digests. Every text block is measured
and the render fails if anything would clip or collide.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"

OBSIDIAN = (0, 0, 0)
SIGNAL = (255, 0, 0)
WHITE = (255, 255, 255)
SILVER = (196, 196, 196)
ASH = (110, 110, 110)

PRODUCT = "legends-capcut"
SUBTITLE = "agent-native capcut desktop editing: compile, patch, watch and review every scene"
FOOTER = "github.com/avalonreset/legends-capcut"


def find_font(cli_font: str | None) -> Path:
    candidates: list[Path] = []
    if cli_font:
        candidates.append(Path(cli_font))
    if os.environ.get("LEGENDS_FONT"):
        candidates.append(Path(os.environ["LEGENDS_FONT"]))
    if os.environ.get("LEGENDS_FONT_DIR"):
        candidates.append(Path(os.environ["LEGENDS_FONT_DIR"]) / "Legends-Bold.ttf")
    for cand in candidates:
        if cand.is_file():
            return cand.resolve()
    raise SystemExit("Legends-Bold.ttf not found: pass --font, or set LEGENDS_FONT or LEGENDS_FONT_DIR.")


def pixel_matrix(img: Image.Image, *, pitch: int, clear_right_of: int, seed: int) -> None:
    """Subtle dot grid that fades in toward the right edge, leaving the type area clean."""
    draw = ImageDraw.Draw(img)
    w, h = img.size
    rng = random.Random(seed)
    span = max(1, w - clear_right_of)
    for y in range(pitch // 2, h, pitch):
        for x in range(pitch // 2, w, pitch):
            if x < clear_right_of:
                continue
            t = (x - clear_right_of) / span
            level = int(10 + 22 * t * t)
            if rng.random() < 0.035 * t:
                color = (min(255, 70 + int(80 * t)), 0, 0)
            else:
                color = (level, level, level)
            draw.rectangle([x, y, x + 1, y + 1], fill=color)


def wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def draw_lockup(draw: ImageDraw.ImageDraw, x: int, y: int, font: ImageFont.FreeTypeFont) -> tuple[int, int, int, int]:
    """``legends-`` in white, ``capcut`` in signal red, set as one baseline-aligned word."""
    head, tail = "legends-", "capcut"
    draw.text((x, y), head, font=font, fill=WHITE, anchor="ls")
    tail_x = x + int(round(draw.textlength(head, font=font)))
    draw.text((tail_x, y), tail, font=font, fill=SIGNAL, anchor="ls")
    return draw.textbbox((x, y), head + tail, font=font, anchor="ls")


def _fits(box: tuple[int, int, int, int], w: int, h: int, margin: int, label: str) -> None:
    l, t, r, b = box
    if l < margin - 2 or t < 8 or r > w - margin + 2 or b > h - 8:
        raise SystemExit(f"{label} would clip: box {box} on {w}x{h} with margin {margin}")


def render(size: tuple[int, int], bold: Path, regular: Path, *, title_px: int, sub_px: int,
           margin: int, baseline: int, footer: bool, seed: int) -> Image.Image:
    w, h = size
    img = Image.new("RGB", size, OBSIDIAN)
    pixel_matrix(img, pitch=12, clear_right_of=int(w * 0.55), seed=seed)
    draw = ImageDraw.Draw(img)
    title_font = ImageFont.truetype(str(bold), title_px)
    sub_font = ImageFont.truetype(str(regular), sub_px)

    title_box = draw_lockup(draw, margin, baseline, title_font)
    _fits(title_box, w, h, margin, "title")

    rule_y = title_box[3] + int(sub_px * 1.1)
    draw.rectangle([margin, rule_y, w - margin, rule_y + 1], fill=SIGNAL)

    lines = wrap(draw, SUBTITLE, sub_font, w - 2 * margin)
    line_h = int(sub_px * 1.45)
    y = rule_y + 2 + int(sub_px * 1.0) + sub_px
    last_box = title_box
    for line in lines:
        draw.text((margin, y), line, font=sub_font, fill=SILVER, anchor="ls")
        last_box = draw.textbbox((margin, y), line, font=sub_font, anchor="ls")
        _fits(last_box, w, h, margin, "subtitle")
        y += line_h

    if footer:
        foot_font = ImageFont.truetype(str(regular), int(sub_px * 0.7))
        fy = h - margin + int(sub_px * 0.3)
        foot_box = draw.textbbox((margin, fy), FOOTER, font=foot_font, anchor="ls")
        if foot_box[1] <= last_box[3] + 12:
            raise SystemExit("footer would collide with the subtitle")
        draw.text((margin, fy), FOOTER, font=foot_font, fill=ASH, anchor="ls")
        _fits(foot_box, w, h, margin, "footer")
    return img


def _save(img: Image.Image, path: Path) -> dict[str, object]:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG", optimize=True)
    raw = path.read_bytes()
    return {"name": path.name, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--font", help="Path to Legends-Bold.ttf")
    opts = parser.parse_args(argv)
    bold = find_font(opts.font)
    regular = bold.with_name("Legends-Regular.ttf")
    if not regular.is_file():
        regular = bold

    banner = render((1280, 360), bold, regular, title_px=84, sub_px=26, margin=72, baseline=146, footer=False, seed=928)
    social = render((1280, 640), bold, regular, title_px=104, sub_px=32, margin=80, baseline=248, footer=True, seed=929)
    files = [_save(banner, ASSETS / "banner.png"), _save(social, ASSETS / "social-preview.png")]
    manifest = {
        "product": PRODUCT,
        "banner_template": "precision-noir-matrix",
        "social_template": "precision-noir-matrix-social",
        "subtitle": SUBTITLE,
        "font": "Legends Bold",
        "font_sha256": hashlib.sha256(bold.read_bytes()).hexdigest(),
        "font_redistributed": False,
        "renderer": "scripts/render_banner.py",
        "files": files,
    }
    (ASSETS / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    for f in files:
        print(f"wrote assets/{f['name']} ({f['bytes']} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
