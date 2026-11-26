"""Hermetic stdlib media fixtures (PNG, WAV, dummy font) for the test suite."""

from __future__ import annotations

import math
import struct
import wave
import zlib
from pathlib import Path


def write_png(path: Path, width: int = 64, height: int = 36, rgb: tuple[int, int, int] = (200, 30, 40)) -> Path:
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return path


def write_click_wav(path: Path, *, seconds: float = 8.0, bpm: float = 120.0, sr: int = 22050) -> Path:
    """Mono 16-bit click track: a short decaying burst on every beat, accented downbeats."""
    n = int(seconds * sr)
    period = 60.0 / bpm
    frames = bytearray()
    for i in range(n):
        t = i / sr
        beat_idx = int(t / period)
        dt = t - beat_idx * period
        amp = 0.0
        if dt < 0.03:
            accent = 1.0 if beat_idx % 4 == 0 else 0.55
            amp = accent * math.exp(-dt * 120.0) * math.sin(2 * math.pi * (90.0 if beat_idx % 4 == 0 else 1800.0) * t)
        frames += struct.pack("<h", int(max(-1.0, min(1.0, amp)) * 30000))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    return path


def write_dummy_font(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x01\x00\x00" + b"\x00" * 60)
    return path


def make_project(tmp: Path, *, scenes: int = 3, with_audio: bool = True) -> dict:
    media = tmp / "media"
    colors = [(200, 30, 40), (20, 120, 220), (240, 200, 40), (30, 200, 90), (120, 40, 200)]
    videos = []
    for i in range(scenes):
        p = write_png(media / f"shot{i + 1}.png", rgb=colors[i % len(colors)])
        videos.append({"path": str(p), "duration_s": 2.0 + i * 0.5, "label": f"shot {i + 1}"})
    spec: dict = {"name": "Legends Test", "canvas": {"width": 1920, "height": 1080, "fps": 30}, "video_track": videos}
    if with_audio:
        wav = write_click_wav(media / "music.wav", seconds=12.0)
        spec["audio_track"] = [{"path": str(wav), "fade_in_ms": 200, "fade_out_ms": 400}]
    spec["font_path"] = str(write_dummy_font(media / "Legends-Bold.ttf"))
    return spec
