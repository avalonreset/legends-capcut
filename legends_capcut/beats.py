"""Beat-sync DSP: multi-band STFT onset envelope, Ellis (2007) dynamic programming beat
tracker, 4/4 downbeat phase, Foote self-similarity macro segmentation and cut slots.

numpy and scipy are optional dependencies (``pip install legends-capcut[beats]``); they are
imported lazily so the rest of the package works in a bare stdlib environment.
``load_beat_markers_us`` is pure stdlib and normalizes any beat map into CapCut microseconds.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path
from typing import Any, Sequence

from .draft import US_PER_SEC, _windir

ENGINE_NAME = "legends-capcut beats (STFT + Ellis-2007 DP + Foote SSM)"


def dsp_available() -> bool:
    try:
        import numpy  # noqa: F401
        import scipy  # noqa: F401
    except ImportError:
        return False
    return True


def _probe_audio_ffprobe_optional(path: Path) -> dict[str, Any]:
    if shutil.which("ffprobe") is None:
        return {"path": str(path)}
    try:
        proc = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        data = json.loads(proc.stdout)
        fmt = data.get("format", {})
        stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
        return {
            "path": str(path),
            "format_name": fmt.get("format_name"),
            "codec_name": stream.get("codec_name"),
            "sample_rate": int(stream["sample_rate"]) if stream.get("sample_rate") else None,
            "channels": int(stream["channels"]) if stream.get("channels") else None,
            "bit_rate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
            "duration_s": float(fmt["duration"]) if fmt.get("duration") else None,
            "size_bytes": int(fmt["size"]) if fmt.get("size") else None,
        }
    except Exception:
        return {"path": str(path)}


# ---------------------------------------------------------------------------
# 1. Pure-Python STFT + Ellis (2007) DP Beat & Structure Engine
# ---------------------------------------------------------------------------

def _require_dsp_deps() -> tuple[Any, Any, Any, Any]:
    try:
        import numpy as np
        from scipy import ndimage, signal
    except ImportError as exc:
        raise ImportError(
            "Beat-sync DSP requires numpy and scipy. Install with: pip install \"legends-capcut[beats]\""
        ) from exc
    try:
        import soundfile as sf
    except ImportError:
        sf = None
    return np, ndimage, signal, sf


def _load_audio_pcm_numpy(audio_path: Path) -> tuple[Any, Any, int]:
    """Load audio as (raw_2d_float64, mono_float64, sr) via soundfile, wave, or ffmpeg."""
    np, _, _, sf = _require_dsp_deps()
    if sf is not None:
        try:
            data, sr = sf.read(str(audio_path), dtype="float64", always_2d=True)
            mono = data.mean(axis=1)
            return data, mono, int(sr)
        except Exception:
            pass

    # Fallback: decode via ffmpeg into a temporary 48kHz PCM WAV and read with stdlib wave
    import wave

    def _read_wav_stdlib(wav_file: Path) -> tuple[Any, Any, int]:
        with wave.open(str(wav_file), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr_w = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        if sw == 2:
            arr = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
        elif sw == 4:
            arr = np.frombuffer(raw, dtype="<i4").astype(np.float64) / 2147483648.0
        else:
            raise ValueError(f"Unsupported WAV sample width: {sw}")
        arr = arr.reshape(-1, ch)
        return arr, arr.mean(axis=1), int(sr_w)

    if audio_path.suffix.lower() == ".wav":
        try:
            return _read_wav_stdlib(audio_path)
        except Exception:
            pass

    if shutil.which("ffmpeg") is None:
        raise RuntimeError(f"Decoding {audio_path.suffix} needs ffmpeg on PATH; pass a .wav file instead.")
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_wav = Path(tmpdir) / "decoded.wav"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-y",
                "-v",
                "error",
                "-i",
                str(audio_path),
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(tmp_wav),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=120,
            check=True,
        )
        return _read_wav_stdlib(tmp_wav)


def _compute_multiband_features(mono: Any, sr: int) -> dict[str, Any]:
    np, ndimage, signal, _ = _require_dsp_deps()

    hop_coarse = max(1, int(round(sr * 0.010)))
    n_fft_coarse = min(2048, max(256, len(mono)))
    fps_coarse = sr / hop_coarse

    freqs, times, zxx = signal.stft(
        mono,
        fs=sr,
        window="hann",
        nperseg=n_fft_coarse,
        noverlap=max(0, n_fft_coarse - hop_coarse),
        boundary="zeros",
        padded=True,
    )
    mag = np.abs(zxx)
    log_mag = np.log1p(10.0 * mag)

    def _band_flux(f_lo: float, f_hi: float) -> Any:
        mask = (freqs >= f_lo) & (freqs <= f_hi)
        if not np.any(mask):
            return np.zeros(log_mag.shape[1], dtype=np.float64)
        band = log_mag[mask, :]
        diff = np.diff(band, axis=1, prepend=band[:, :1])
        return np.maximum(0.0, diff).mean(axis=0)

    def _band_energy(f_lo: float, f_hi: float) -> Any:
        mask = (freqs >= f_lo) & (freqs <= f_hi)
        if not np.any(mask):
            return np.zeros(mag.shape[1], dtype=np.float64)
        return np.sqrt(np.mean(mag[mask, :] ** 2, axis=0) + 1e-12)

    sub_flux = _band_flux(20.0, 120.0)
    mid_flux = _band_flux(150.0, 2500.0)
    high_flux = _band_flux(3000.0, min(12000.0, sr * 0.48))

    def _norm_pos(x: Any) -> Any:
        med = np.median(x)
        std = np.std(x) + 1e-9
        return np.maximum(0.0, (x - med) / std)

    sub_n = _norm_pos(sub_flux)
    mid_n = _norm_pos(mid_flux)
    high_n = _norm_pos(high_flux)

    onset_env = 0.50 * sub_n + 0.35 * mid_n + 0.15 * high_n
    win_med = max(5, int(round(0.30 * fps_coarse)) | 1)
    onset_env = np.maximum(0.0, onset_env - ndimage.median_filter(onset_env, size=win_med))

    hop_fine = max(1, int(round(sr * 0.002)))
    n_fft_fine = min(1024, max(128, len(mono)))
    fps_fine = sr / hop_fine
    f_fine, t_fine, z_fine = signal.stft(
        mono,
        fs=sr,
        window="hann",
        nperseg=n_fft_fine,
        noverlap=max(0, n_fft_fine - hop_fine),
        boundary="zeros",
        padded=True,
    )
    lm_fine = np.log1p(10.0 * np.abs(z_fine))

    def _fine_flux(f_lo: float, f_hi: float) -> Any:
        m = (f_fine >= f_lo) & (f_fine <= f_hi)
        if not np.any(m):
            return np.zeros(lm_fine.shape[1], dtype=np.float64)
        b = lm_fine[m, :]
        d = np.diff(b, axis=1, prepend=b[:, :1])
        return np.maximum(0.0, d).mean(axis=0)

    sub_flux_fine = _fine_flux(20.0, 120.0)
    mid_flux_fine = _fine_flux(150.0, 2500.0)
    high_flux_fine = _fine_flux(3000.0, min(12000.0, sr * 0.48))
    onset_fine = (
        0.55 * _norm_pos(sub_flux_fine)
        + 0.30 * _norm_pos(mid_flux_fine)
        + 0.15 * _norm_pos(high_flux_fine)
    )

    nyq = sr * 0.49
    sos_sub = signal.butter(4, [min(20.0, nyq * 0.2), min(120.0, nyq * 0.8)], btype="bandpass", fs=sr, output="sos")
    sos_mid = signal.butter(4, [min(150.0, nyq * 0.3), min(2500.0, nyq * 0.9)], btype="bandpass", fs=sr, output="sos")
    sos_hi = signal.butter(4, [min(3000.0, nyq * 0.5), min(12000.0, nyq * 0.95)], btype="bandpass", fs=sr, output="sos")
    sub_wave = signal.sosfilt(sos_sub, mono)
    mid_wave = signal.sosfilt(sos_mid, mono)
    hi_wave = signal.sosfilt(sos_hi, mono)

    band_edges = np.geomspace(30.0, max(60.0, min(14000.0, sr * 0.48)), 13)
    spec_12 = np.zeros((12, log_mag.shape[1]), dtype=np.float64)
    for k in range(12):
        m = (freqs >= band_edges[k]) & (freqs < band_edges[k + 1])
        if np.any(m):
            spec_12[k] = log_mag[m].mean(axis=0)

    return {
        "times_coarse": times,
        "fps_coarse": fps_coarse,
        "sub_flux": sub_flux,
        "mid_flux": mid_flux,
        "high_flux": high_flux,
        "sub_norm": sub_n,
        "mid_norm": mid_n,
        "high_norm": high_n,
        "onset_env": onset_env,
        "sub_spec_energy": _band_energy(20.0, 120.0),
        "mid_spec_energy": _band_energy(150.0, 2500.0),
        "high_spec_energy": _band_energy(3000.0, min(12000.0, sr * 0.48)),
        "spec_12": spec_12,
        "times_fine": t_fine,
        "fps_fine": fps_fine,
        "sub_flux_fine": sub_flux_fine,
        "mid_flux_fine": mid_flux_fine,
        "onset_fine": onset_fine,
        "sub_wave": sub_wave,
        "mid_wave": mid_wave,
        "hi_wave": hi_wave,
    }


def _estimate_bpm_and_phase(feats: dict[str, Any], duration_s: float) -> dict[str, Any]:
    np, _, signal, _ = _require_dsp_deps()
    onset = feats["onset_env"]
    fps = feats["fps_coarse"]
    sub_fine = feats["sub_flux_fine"]
    onset_fine = feats["onset_fine"]
    fps_fine = feats["fps_fine"]

    x = onset - np.mean(onset)
    ac = signal.correlate(x, x, mode="full")[len(x) - 1 :]
    if len(ac) > 0 and ac[0] > 0:
        ac = ac / ac[0]

    bpms = np.linspace(60.0, 200.0, 1401)
    comb_scores = np.zeros_like(bpms)
    prior_center = 118.0
    prior_sigma = 0.38

    ac_x = np.arange(len(ac), dtype=np.float64)
    for i, bpm in enumerate(bpms):
        lag = fps * 60.0 / bpm
        val = 0.0
        for mult, w in ((1.0, 1.00), (2.0, 0.70), (3.0, 0.25), (4.0, 0.50), (0.5, 0.20)):
            pos = lag * mult
            if 1.0 <= pos < len(ac) - 1:
                val += w * float(np.interp(pos, ac_x, ac))
        prior = math.exp(-0.5 * (math.log(bpm / prior_center) / prior_sigma) ** 2)
        comb_scores[i] = val * (0.70 + 0.30 * prior)

    order = np.argsort(comb_scores)[::-1]
    raw_candidates: list[float] = []
    for idx in order:
        b = float(bpms[idx])
        if all(abs(b - c) > 3.0 for c in raw_candidates):
            raw_candidates.append(b)
            if len(raw_candidates) >= 6:
                break

    candidate_set: list[float] = []
    for b in raw_candidates:
        for mult in (0.5, 1.0, 2.0):
            cand = b * mult
            if 70.0 <= cand <= 175.0 and all(abs(cand - c) > 2.5 for c in candidate_set):
                candidate_set.append(cand)
    if not candidate_set:
        candidate_set = [120.0]

    win_fine = max(1, int(round(fps_fine)))
    n_sec = max(1, int(len(sub_fine) // win_fine))
    sec_energy = np.array(
        [float(np.mean(sub_fine[s * win_fine : (s + 1) * win_fine])) for s in range(n_sec)]
    )
    active_thresh = float(np.percentile(sec_energy, 45)) if n_sec >= 4 else 0.0
    active_mask = np.zeros(len(sub_fine), dtype=bool)
    for s in range(n_sec):
        if sec_energy[s] >= active_thresh:
            active_mask[s * win_fine : (s + 1) * win_fine] = True
    if not np.any(active_mask):
        active_mask[:] = True

    min_hits = 8 if duration_s >= 10.0 else 3

    def _phase_kick_score(bpm_val: float, n_phases: int = 60) -> tuple[float, float, float]:
        period = 60.0 / bpm_val
        phases = np.linspace(0.0, period, n_phases, endpoint=False)
        best_sc = -1.0
        best_ph = 0.0
        best_kick = 0.0
        win = np.arange(-3, 4)
        for ph in phases:
            bt = np.arange(ph, max(ph + period, duration_s - 0.05), period)
            idx = np.round(bt * fps_fine).astype(int)
            idx = idx[(idx >= 3) & (idx < len(sub_fine) - 3)]
            idx = idx[active_mask[idx]]
            if len(idx) < min_hits:
                continue
            k_hits = np.max(sub_fine[idx[:, None] + win[None, :]], axis=1)
            o_hits = np.max(onset_fine[idx[:, None] + win[None, :]], axis=1)
            half_idx = np.round((bt + 0.5 * period) * fps_fine).astype(int)
            half_idx = half_idx[(half_idx >= 3) & (half_idx < len(sub_fine) - 3)]
            half_idx = half_idx[active_mask[half_idx]]
            off_k = np.max(sub_fine[half_idx[:, None] + win[None, :]], axis=1) if len(half_idx) else np.zeros(1)

            mean_k = float(np.mean(k_hits))
            mean_o = float(np.mean(o_hits))
            contrast = max(0.0, mean_k - 0.65 * float(np.mean(off_k)))
            tempo_pref = math.exp(-0.5 * (math.log(bpm_val / 115.0) / 0.34) ** 2)
            lag_c = fps * 60.0 / bpm_val
            ac1_slice = ac[max(1, int(round(lag_c)) - 1) : min(len(ac), int(round(lag_c)) + 2)]
            ac2_slice = ac[max(1, int(round(2 * lag_c)) - 1) : min(len(ac), int(round(2 * lag_c)) + 2)]
            ac1 = float(np.max(ac1_slice)) if len(ac1_slice) else 0.0
            ac2 = float(np.max(ac2_slice)) if len(ac2_slice) else 0.0
            sc = (
                (1.10 * mean_k + 0.25 * mean_o + 0.90 * contrast)
                * (0.65 + 0.35 * max(0.0, ac1 + 0.5 * ac2))
                * (0.75 + 0.25 * tempo_pref)
            )
            if sc > best_sc:
                best_sc = sc
                best_ph = float(ph)
                best_kick = mean_k
        return best_sc, best_ph, best_kick

    evaluated = []
    for cand in candidate_set:
        sc, ph, k_mean = _phase_kick_score(cand, n_phases=60)
        evaluated.append(
            {
                "bpm": round(cand, 2),
                "combined_score": round(sc, 5),
                "kick_alignment": round(k_mean, 5),
                "phase_s": round(ph, 4),
            }
        )
    evaluated.sort(key=lambda d: d["combined_score"], reverse=True)
    coarse_bpm = evaluated[0]["bpm"]

    win2 = np.arange(-2, 3)
    best_stage_a = (-1.0, coarse_bpm, evaluated[0]["phase_s"])
    for b in np.linspace(max(60.0, coarse_bpm - 2.50), min(200.0, coarse_bpm + 2.50), 101):
        period = 60.0 / b
        for ph in np.linspace(0.0, period, 60, endpoint=False):
            bt = np.arange(ph, max(ph + period, duration_s - 0.05), period)
            idx = np.round(bt * fps_fine).astype(int)
            idx = idx[(idx >= 2) & (idx < len(sub_fine) - 2)]
            idx = idx[active_mask[idx]]
            if len(idx) < min_hits:
                continue
            sc = float(np.mean(np.max(sub_fine[idx[:, None] + win2[None, :]], axis=1)))
            if sc > best_stage_a[0]:
                best_stage_a = (sc, float(b), float(ph))

    best_fine = best_stage_a
    for b in np.linspace(max(60.0, best_stage_a[1] - 0.20), min(200.0, best_stage_a[1] + 0.20), 81):
        period = 60.0 / b
        for ph in np.linspace(0.0, period, 120, endpoint=False):
            bt = np.arange(ph, max(ph + period, duration_s - 0.05), period)
            idx = np.round(bt * fps_fine).astype(int)
            idx = idx[(idx >= 2) & (idx < len(sub_fine) - 2)]
            idx = idx[active_mask[idx]]
            if len(idx) < min_hits:
                continue
            sc = float(np.mean(np.max(sub_fine[idx[:, None] + win2[None, :]], axis=1)))
            if sc > best_fine[0]:
                best_fine = (sc, float(b), float(ph))

    bpm_raw = best_fine[1]
    phase_s = best_fine[2]

    bpm_snapped = round(bpm_raw * 2.0) / 2.0
    if abs(bpm_raw - bpm_snapped) <= 0.15 and best_fine[0] > 0:
        period = 60.0 / bpm_snapped
        best_snap_sc = -1.0
        best_snap_ph = phase_s
        for ph in np.linspace(0.0, period, 250, endpoint=False):
            bt = np.arange(ph, max(ph + period, duration_s - 0.05), period)
            idx = np.round(bt * fps_fine).astype(int)
            idx = idx[(idx >= 2) & (idx < len(sub_fine) - 2)]
            idx = idx[active_mask[idx]]
            if len(idx) < min_hits:
                continue
            sc = float(np.mean(np.max(sub_fine[idx[:, None] + win2[None, :]], axis=1)))
            if sc > best_snap_sc:
                best_snap_sc = sc
                best_snap_ph = float(ph)
        if best_snap_sc >= 0.985 * best_fine[0]:
            bpm_final = float(bpm_snapped)
            phase_s = best_snap_ph
        else:
            bpm_final = round(bpm_raw, 3)
    else:
        bpm_final = round(bpm_raw, 3)

    return {
        "bpm": bpm_final,
        "bpm_raw": round(bpm_raw, 4),
        "beat_period_s": 60.0 / bpm_final,
        "bar_period_s": 240.0 / bpm_final,
        "anchor_phase_s": round(phase_s, 5),
        "candidates": evaluated[:6],
    }


def _track_beats_dp(
    feats: dict[str, Any],
    tempo_info: dict[str, Any],
    duration_s: float,
    tightness: float = 400.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    np, ndimage, _, _ = _require_dsp_deps()
    onset = feats["onset_env"]
    fps = feats["fps_coarse"]
    onset_fine = feats["onset_fine"]
    sub_fine = feats["sub_flux_fine"]
    mid_fine = feats["mid_flux_fine"]
    fps_fine = feats["fps_fine"]

    bpm = tempo_info["bpm"]
    period_s = 60.0 / bpm
    period_frames = period_s * fps
    anchor_phase = tempo_info["anchor_phase_s"]

    n = len(onset)
    sigma_frames = max(1.0, period_frames / 32.0)
    local_score = ndimage.gaussian_filter1d(onset, sigma=sigma_frames)
    t_coarse = np.arange(n) / fps
    grid_phase = np.cos(2.0 * np.pi * (t_coarse - anchor_phase) / period_s)
    grid_prior = np.maximum(0.0, grid_phase) ** 8
    scale = float(np.percentile(local_score[local_score > 0], 75)) if np.any(local_score > 0) else 1.0
    local_score_guided = local_score + 0.18 * scale * grid_prior

    min_tau = max(1, int(round(0.55 * period_frames)))
    max_tau = max(min_tau + 1, int(round(1.90 * period_frames)))
    taus = np.arange(min_tau, max_tau + 1)
    tx_penalty = -tightness * (np.log(taus / period_frames) ** 2)

    cum_score = np.zeros(n, dtype=np.float64)
    backlink = np.full(n, -1, dtype=np.int32)

    for t in range(n):
        if t < min_tau:
            cum_score[t] = local_score_guided[t]
            continue
        hi = min(max_tau, t)
        k_len = hi - min_tau + 1
        prev_idx = t - taus[:k_len]
        candidates = cum_score[prev_idx] + tx_penalty[:k_len]
        best_rel = int(np.argmax(candidates))
        if candidates[best_rel] > 0.0:
            cum_score[t] = local_score_guided[t] + candidates[best_rel]
            backlink[t] = int(prev_idx[best_rel])
        else:
            cum_score[t] = local_score_guided[t]

    tail_start = max(0, n - int(round(1.8 * period_frames)))
    best_end = tail_start + int(np.argmax(cum_score[tail_start:]))
    dp_frames: list[int] = []
    cur = best_end
    while cur >= 0:
        dp_frames.append(cur)
        cur = int(backlink[cur])
    dp_frames.reverse()
    dp_times = np.array(dp_frames, dtype=np.float64) / fps

    while len(dp_times) > 0 and dp_times[0] - period_s >= 0.015:
        dp_times = np.insert(dp_times, 0, dp_times[0] - period_s)
    while len(dp_times) > 0 and dp_times[-1] + period_s <= duration_s - 0.015:
        dp_times = np.append(dp_times, dp_times[-1] + period_s)

    snap_radius_s = 0.010
    onset_fine_thresh = float(np.percentile(onset_fine, 65))
    anchor_exact = anchor_phase % period_s

    snapped_times = np.zeros_like(dp_times)
    deviations_ms = np.zeros_like(dp_times)
    sub_strengths = np.zeros_like(dp_times)
    mid_strengths = np.zeros_like(dp_times)
    onset_strengths = np.zeros_like(dp_times)

    for i, bt in enumerate(dp_times):
        n_idx = round((bt - anchor_exact) / period_s)
        ideal_t = anchor_exact + n_idx * period_s
        if ideal_t < 0.0:
            ideal_t += period_s
        elif ideal_t > duration_s:
            ideal_t -= period_s

        lo = max(0, int(round((ideal_t - snap_radius_s) * fps_fine)))
        hi = min(len(onset_fine), int(round((ideal_t + snap_radius_s) * fps_fine)) + 1)
        seg = onset_fine[lo:hi]
        if len(seg) > 0 and float(np.max(seg)) >= onset_fine_thresh:
            t_snap = (lo + int(np.argmax(seg))) / fps_fine
        else:
            t_snap = ideal_t

        t_snap = max(0.0, min(duration_s, t_snap))
        snapped_times[i] = t_snap
        deviations_ms[i] = (t_snap - ideal_t) * 1000.0

        f_idx = int(round(t_snap * fps_fine))
        f_lo = max(0, f_idx - 3)
        f_hi = min(len(sub_fine), f_idx + 4)
        sub_strengths[i] = float(np.max(sub_fine[f_lo:f_hi])) if f_hi > f_lo else 0.0
        mid_strengths[i] = float(np.max(mid_fine[f_lo:f_hi])) if f_hi > f_lo else 0.0
        onset_strengths[i] = float(np.max(onset_fine[f_lo:f_hi])) if f_hi > f_lo else 0.0

    sub_wave = feats["sub_wave"]
    sr = max(1, int(round(len(sub_wave) / max(1e-6, duration_s))))
    beat_rms_jump = np.zeros(len(snapped_times), dtype=np.float64)
    half_win = int(round(2.0 * period_s * sr))
    for i, bt in enumerate(snapped_times):
        c = int(round(bt * sr))
        pre = sub_wave[max(0, c - half_win) : c]
        post = sub_wave[c : min(len(sub_wave), c + half_win)]
        r_pre = float(np.sqrt(np.mean(pre ** 2))) if len(pre) > 100 else 0.0
        r_post = float(np.sqrt(np.mean(post ** 2))) if len(post) > 100 else 0.0
        beat_rms_jump[i] = max(0.0, r_post - r_pre)

    top_jump_thresh = float(np.percentile(beat_rms_jump, 94)) if len(beat_rms_jump) else 0.0
    phase_scores = np.zeros(4, dtype=np.float64)
    for ph in range(4):
        idx_1 = np.arange(ph, len(snapped_times), 4)
        idx_2 = np.arange((ph + 1) % 4, len(snapped_times), 4)
        idx_3 = np.arange((ph + 2) % 4, len(snapped_times), 4)
        idx_4 = np.arange((ph + 3) % 4, len(snapped_times), 4)
        jump_on_1 = float(np.sum(beat_rms_jump[idx_1][beat_rms_jump[idx_1] >= top_jump_thresh])) if len(idx_1) else 0.0
        kick_13 = (float(np.mean(sub_strengths[idx_1])) if len(idx_1) else 0.0) + 0.8 * (
            float(np.mean(sub_strengths[idx_3])) if len(idx_3) else 0.0
        )
        snare_24 = (float(np.mean(mid_strengths[idx_2])) if len(idx_2) else 0.0) + (
            float(np.mean(mid_strengths[idx_4])) if len(idx_4) else 0.0
        )
        phase_scores[ph] = 4.0 * jump_on_1 + 1.0 * kick_13 + 0.5 * snare_24

    downbeat_offset = int(np.argmax(phase_scores))

    max_o = (float(np.percentile(onset_strengths, 98)) if len(onset_strengths) else 0.0) + 1e-9
    max_s = (float(np.percentile(sub_strengths, 98)) if len(sub_strengths) else 0.0) + 1e-9
    max_m = (float(np.percentile(mid_strengths, 98)) if len(mid_strengths) else 0.0) + 1e-9

    beats: list[dict[str, Any]] = []
    for i, bt in enumerate(snapped_times):
        rel = i - downbeat_offset
        bar_idx = rel // 4 if rel >= 0 else -((-rel + 3) // 4)
        beat_in_bar = (rel % 4) + 1
        t_ms = int(round(bt * 1000.0))
        t_us = int(round(bt * US_PER_SEC))
        beats.append(
            {
                "beat_index": i,
                "bar_index": int(bar_idx),
                "beat_in_bar": int(beat_in_bar),
                "time_s": round(float(bt), 4),
                "time_ms": t_ms,
                "time_us": t_us,
                "onset_strength": round(min(1.0, float(onset_strengths[i] / max_o)), 4),
                "sub_strength": round(min(1.0, float(sub_strengths[i] / max_s)), 4),
                "snare_strength": round(min(1.0, float(mid_strengths[i] / max_m)), 4),
                "grid_deviation_ms": round(float(deviations_ms[i]), 2),
            }
        )

    min_nonneg = min((b["bar_index"] for b in beats if b["beat_in_bar"] == 1), default=0)
    if min_nonneg != 0:
        for b in beats:
            b["bar_index"] -= min_nonneg

    stats = {
        "total_beats": len(beats),
        "total_bars": int(max((b["bar_index"] for b in beats), default=0) + 1),
        "downbeat_phase_index": downbeat_offset,
        "downbeat_phase_scores": [round(float(x), 4) for x in phase_scores],
        "mean_abs_grid_deviation_ms": round(float(np.mean(np.abs(deviations_ms))), 2) if len(deviations_ms) else 0.0,
        "max_abs_grid_deviation_ms": round(float(np.max(np.abs(deviations_ms))), 2) if len(deviations_ms) else 0.0,
    }
    return beats, stats


def _segment_macro_sections(
    mono: Any,
    sr: int,
    feats: dict[str, Any],
    beats: list[dict[str, Any]],
    duration_ms: int,
    duration_us: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    np, _, _, _ = _require_dsp_deps()
    duration_s = len(mono) / sr
    downbeats = [b for b in beats if b["beat_in_bar"] == 1 and b["bar_index"] >= 0]
    if len(downbeats) < 4:
        return [
            {
                "section_id": 1,
                "label": "drop_1",
                "start_ms": 0,
                "end_ms": duration_ms,
                "start_us": 0,
                "end_us": duration_us,
                "start_bar": 0,
                "end_bar": max(1, len(downbeats)),
                "bar_count": max(1, len(downbeats)),
                "avg_energy": 0.5,
                "avg_sub_energy": 0.5,
                "peak_energy": 1.0,
                "character": "Continuous track energy",
            }
        ], []

    sub_wave = feats["sub_wave"]
    mid_wave = feats["mid_wave"]
    hi_wave = feats["hi_wave"]
    spec_12 = feats["spec_12"]
    fps_coarse = feats["fps_coarse"]

    n_bars = len(downbeats)
    bar_starts = [b["time_s"] for b in downbeats]
    bar_ends = bar_starts[1:] + [duration_s]

    bar_records: list[dict[str, Any]] = []
    feat_matrix = np.zeros((n_bars, 16), dtype=np.float64)

    for i in range(n_bars):
        t0, t1 = bar_starts[i], bar_ends[i]
        s0, s1 = int(round(t0 * sr)), min(len(mono), int(round(t1 * sr)))
        if s1 <= s0:
            s1 = min(len(mono), s0 + 1)
        rms = float(np.sqrt(np.mean(mono[s0:s1] ** 2)))
        sub_r = float(np.sqrt(np.mean(sub_wave[s0:s1] ** 2)))
        mid_r = float(np.sqrt(np.mean(mid_wave[s0:s1] ** 2)))
        hi_r = float(np.sqrt(np.mean(hi_wave[s0:s1] ** 2)))

        c0 = max(0, int(round(t0 * fps_coarse)))
        c1 = min(spec_12.shape[1], max(c0 + 1, int(round(t1 * fps_coarse))))
        sp = spec_12[:, c0:c1].mean(axis=1)

        feat_matrix[i, :12] = sp
        feat_matrix[i, 12] = rms * 4.0
        feat_matrix[i, 13] = sub_r * 5.0
        feat_matrix[i, 14] = mid_r * 4.0
        feat_matrix[i, 15] = hi_r * 6.0

        bar_records.append(
            {
                "bar_index": downbeats[i]["bar_index"],
                "start_s": t0,
                "end_s": t1,
                "start_ms": downbeats[i]["time_ms"],
                "rms": rms,
                "sub_rms": sub_r,
                "mid_rms": mid_r,
                "hi_rms": hi_r,
            }
        )

    rms_arr = np.array([b["rms"] for b in bar_records])
    sub_arr = np.array([b["sub_rms"] for b in bar_records])
    rms_scale = float(np.percentile(rms_arr, 98)) + 1e-9
    sub_scale = float(np.percentile(sub_arr, 98)) + 1e-9
    rms_norm = np.clip(rms_arr / rms_scale, 0.0, 1.0)
    sub_norm = np.clip(sub_arr / sub_scale, 0.0, 1.0)
    for i, b in enumerate(bar_records):
        b["energy_norm"] = float(rms_norm[i])
        b["sub_norm"] = float(sub_norm[i])

    norms = np.linalg.norm(feat_matrix, axis=1, keepdims=True) + 1e-9
    f_unit = feat_matrix / norms
    ssm = np.clip(f_unit @ f_unit.T, -1.0, 1.0)

    def _foote_novelty(mat: Any, L: int) -> Any:
        n_rows = mat.shape[0]
        if n_rows < 2 * L + 1:
            return np.zeros(n_rows, dtype=np.float64)
        g = np.exp(-0.5 * (np.linspace(-1.0, 1.0, 2 * L) / 0.55) ** 2)
        ker = np.outer(g, g)
        sign = np.ones((2 * L, 2 * L))
        sign[:L, L:] = -1.0
        sign[L:, :L] = -1.0
        ker *= sign
        nov = np.zeros(n_rows, dtype=np.float64)
        for idx in range(L, n_rows - L):
            patch = mat[idx - L : idx + L, idx - L : idx + L]
            nov[idx] = float(np.sum(patch * ker))
        nov = np.maximum(0.0, nov)
        if nov.max() > 0:
            nov /= nov.max()
        return nov

    ssm_novelty = 0.60 * _foote_novelty(ssm, 4) + 0.40 * _foote_novelty(ssm, 8)

    is_drop_bar = (rms_norm >= 0.72) & (sub_norm >= 0.65)
    drop_contiguous = is_drop_bar.copy()
    turnaround_bars: list[int] = []
    for i in range(1, n_bars - 1):
        if (not is_drop_bar[i]) and is_drop_bar[i - 1] and is_drop_bar[i + 1]:
            drop_contiguous[i] = True
            turnaround_bars.append(i)

    drop_spans: list[tuple[int, int]] = []
    i = 0
    while i < n_bars:
        if drop_contiguous[i]:
            j = i
            while j < n_bars and drop_contiguous[j]:
                j += 1
            if j - i >= 4:
                drop_spans.append((i, j))
            i = j
        else:
            i += 1

    boundaries: set[int] = {0, n_bars}
    for d_start, d_end in drop_spans:
        boundaries.add(d_start)
        actual_end = d_end
        if actual_end < n_bars and rms_norm[actual_end] >= 0.50 and sub_norm[actual_end] < 0.35:
            actual_end += 1
        boundaries.add(actual_end)

        if len(drop_spans) >= 2 and (d_start, d_end) == drop_spans[-1] and (actual_end - d_start) >= 12:
            mid_turns = [tb for tb in turnaround_bars if d_start + 4 <= tb <= actual_end - 5]
            if mid_turns:
                boundaries.add(mid_turns[0] + 1)

        search_lo = max(4, d_start - 14)
        search_hi = max(search_lo + 1, d_start - 5)
        if search_hi < d_start:
            best_b = None
            best_b_score = -1.0
            for cand in range(search_lo, min(search_hi + 1, n_bars)):
                pre_rms = float(np.mean(rms_norm[max(0, cand - 4) : cand]))
                post_rms = float(np.mean(rms_norm[cand : min(d_start, cand + 4)]))
                jump = max(0.0, rms_norm[cand] - rms_norm[cand - 1])
                dip = max(0.0, pre_rms - rms_norm[cand]) if cand > 40 else 0.0
                four_bar_bonus = 0.25 if (cand % 4 == 0 or (d_start - cand) in (8, 12)) else 0.0
                sc = (
                    0.90 * ssm_novelty[cand]
                    + 1.20 * jump
                    + 0.80 * dip
                    + 0.35 * max(0.0, post_rms - pre_rms)
                    + four_bar_bonus
                )
                if any(prev_s <= cand < prev_e for prev_s, prev_e in drop_spans if prev_e <= d_start):
                    continue
                if sc > best_b_score:
                    best_b_score = sc
                    best_b = cand
            if best_b is not None:
                boundaries.add(best_b)

    if len(drop_spans) >= 2:
        prev_drop_end = min(b for b in boundaries if b >= drop_spans[0][1])
        next_candidates = [b for b in boundaries if b < drop_spans[1][0] and b > prev_drop_end]
        if next_candidates:
            next_build_start = max(next_candidates)
            if next_build_start - prev_drop_end >= 12:
                best_g = None
                best_g_score = -1.0
                for cand in range(prev_drop_end + 4, next_build_start - 4):
                    pre_e = float(np.mean(rms_norm[prev_drop_end:cand]))
                    post_e = float(np.mean(rms_norm[cand:next_build_start]))
                    local_jump = float(np.mean(rms_norm[cand : cand + 4]) - np.mean(rms_norm[cand - 4 : cand]))
                    four_bar_bonus = 0.20 if cand % 4 == 0 else 0.0
                    sc = (
                        0.90 * ssm_novelty[cand]
                        + 1.40 * max(0.0, local_jump)
                        + 0.60 * max(0.0, post_e - pre_e)
                        + four_bar_bonus
                    )
                    if sc > best_g_score:
                        best_g_score = sc
                        best_g = cand
                if best_g is not None:
                    boundaries.add(best_g)

    sorted_bounds = sorted(boundaries)
    cleaned_bounds = [sorted_bounds[0]]
    for b in sorted_bounds[1:-1]:
        if b - cleaned_bounds[-1] >= 4 and (n_bars - b) >= 4:
            cleaned_bounds.append(b)
    cleaned_bounds.append(n_bars)

    raw_sections: list[dict[str, Any]] = []
    for idx in range(len(cleaned_bounds) - 1):
        b0, b1 = cleaned_bounds[idx], cleaned_bounds[idx + 1]
        seg_rms = rms_norm[b0:b1]
        seg_sub = sub_norm[b0:b1]
        avg_e = float(np.mean(seg_rms))
        avg_sub = float(np.mean(seg_sub))
        peak_e = float(np.max(seg_rms))

        start_ms = 0 if idx == 0 else int(bar_records[b0]["start_ms"])
        end_ms = duration_ms if idx == len(cleaned_bounds) - 2 else int(bar_records[b1]["start_ms"])
        start_us = 0 if idx == 0 else start_ms * 1000
        end_us = duration_us if idx == len(cleaned_bounds) - 2 else end_ms * 1000

        raw_sections.append(
            {
                "section_id": idx + 1,
                "start_bar": b0,
                "end_bar": b1,
                "bar_count": b1 - b0,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "start_us": start_us,
                "end_us": end_us,
                "avg_energy": round(avg_e, 4),
                "avg_sub_energy": round(avg_sub, 4),
                "peak_energy": round(peak_e, 4),
                "is_drop": (avg_e >= 0.72 and avg_sub >= 0.60),
            }
        )

    drop_counter = 0
    build_counter = 0
    n_sec = len(raw_sections)
    for idx, sec in enumerate(raw_sections):
        nxt = raw_sections[idx + 1] if idx + 1 < n_sec else None
        prv = raw_sections[idx - 1] if idx > 0 else None

        if idx == 0 and not sec["is_drop"]:
            label = "intro"
            char = "Atmospheric intro swell establishing pulse and tension"
        elif idx == n_sec - 1 and not sec["is_drop"]:
            label = "outro"
            char = "Post-climax cooldown and closing sub-bass motif"
        elif sec["is_drop"]:
            drop_counter += 1
            if prv is not None and prv["is_drop"]:
                label = "climax"
                char = "Full-throttle final drop climax after turnaround fill"
            elif drop_counter == 1:
                label = "drop_1"
                char = "Primary bass drop with driving sub-kick energy"
            else:
                label = f"drop_{drop_counter}"
                char = "Peak-energy drop with maximum sub-bass density"
        elif nxt is not None and nxt["is_drop"]:
            build_counter += 1
            label = f"build_{build_counter}"
            char = "Rising rhythmic tension accelerating into drop impact"
        elif prv is not None and prv["is_drop"]:
            label = "breakdown"
            char = "Low-energy atmospheric decompression valley after bass drop"
        else:
            label = "verse_or_groove"
            char = "Driving midtempo groove with periodic bass accents"

        sec["label"] = label
        sec["character"] = char

    for sec in raw_sections:
        sec.pop("is_drop", None)

    return raw_sections, bar_records


def _generate_cut_slots(
    sections: list[dict[str, Any]],
    beats: list[dict[str, Any]],
    bar_records: list[dict[str, Any]],
    duration_ms: int,
    duration_us: int,
) -> list[dict[str, Any]]:
    np, _, _, _ = _require_dsp_deps()
    beat_by_pos: dict[tuple[int, int], dict[str, Any]] = {
        (b["bar_index"], b["beat_in_bar"]): b for b in beats
    }

    def _beat_ms(bar_i: int, beat_in_bar: int = 1) -> int | None:
        b = beat_by_pos.get((bar_i, beat_in_bar))
        return b["time_ms"] if b else None

    cut_events: list[tuple[int, str, str]] = [(0, "phrase_change", sections[0]["label"])]

    for s_idx, sec in enumerate(sections):
        lbl = sec["label"]
        b0 = sec["start_bar"]
        b1 = sec["end_bar"]
        sec_start_ms = sec["start_ms"]
        sec_end_ms = sec["end_ms"]

        if s_idx > 0:
            if lbl.startswith("drop") or lbl == "climax":
                trig = "bass_drop"
            elif lbl.startswith("build"):
                trig = "riser_cut"
            else:
                trig = "phrase_change"
            cut_events.append((sec_start_ms, trig, lbl))

        if lbl in ("intro", "breakdown"):
            cur = b0
            while cur < b1:
                rem = b1 - cur
                step = 4 if rem >= 6 else (2 if rem >= 3 else rem)
                cur += step
                if cur < b1:
                    ms = _beat_ms(cur, 1)
                    if ms and sec_start_ms + 500 < ms < sec_end_ms - 500:
                        cut_events.append((ms, "downbeat", lbl))

        elif lbl == "outro":
            cur = b0
            steps = [2, 2, 4]
            idx_st = 0
            while cur < b1:
                step = steps[idx_st] if idx_st < len(steps) else 4
                idx_st += 1
                if cur + step >= b1 - 1:
                    break
                cur += step
                ms = _beat_ms(cur, 1)
                if ms and sec_start_ms + 500 < ms < sec_end_ms - 1500:
                    cut_events.append((ms, "downbeat", lbl))

        elif lbl == "verse_or_groove":
            cur = b0
            while cur < b1:
                rem = b1 - cur
                if rem <= 2:
                    break
                next_sub = bar_records[cur + 1]["sub_norm"] if cur + 1 < len(bar_records) else 0.0
                cur_sub = bar_records[cur]["sub_norm"] if cur < len(bar_records) else 0.0
                if cur_sub >= 0.45 and rem >= 3:
                    step, trig = 1, "snare_hit"
                elif next_sub >= 0.45:
                    step, trig = 1, "downbeat"
                else:
                    step, trig = 2, "downbeat"
                cur += step
                if cur < b1:
                    ms = _beat_ms(cur, 1)
                    if ms and sec_start_ms + 450 < ms < sec_end_ms - 450:
                        cut_events.append((ms, trig, lbl))

        elif lbl.startswith("build"):
            cur = b0
            while cur < b1:
                rem = b1 - cur
                if rem > 4:
                    cur += 2
                    ms = _beat_ms(cur, 1)
                    if ms and sec_start_ms + 450 < ms < sec_end_ms - 450:
                        cut_events.append((ms, "riser_cut", lbl))
                elif rem > 2:
                    cur += 1
                    ms = _beat_ms(cur, 1)
                    if ms and sec_start_ms + 450 < ms < sec_end_ms - 450:
                        cut_events.append((ms, "riser_cut", lbl))
                elif rem == 2:
                    cur += 1
                    ms1 = _beat_ms(cur, 1)
                    ms3 = _beat_ms(cur, 3)
                    if ms1 and sec_start_ms + 400 < ms1 < sec_end_ms - 400:
                        cut_events.append((ms1, "riser_cut", lbl))
                    if ms3 and sec_start_ms + 400 < ms3 < sec_end_ms - 400:
                        cut_events.append((ms3, "snare_hit", lbl))
                    break
                else:
                    ms3 = _beat_ms(cur, 3)
                    if ms3 and sec_start_ms + 400 < ms3 < sec_end_ms - 400:
                        cut_events.append((ms3, "snare_hit", lbl))
                    break

        elif lbl.startswith("drop") or lbl == "climax":
            cur = b0
            while cur < b1:
                rel = cur - b0
                rem = b1 - cur
                bar_sub = bar_records[cur]["sub_norm"] if cur < len(bar_records) else 0.8

                if rel == 0:
                    if lbl in ("drop_2", "climax"):
                        for beat_pos, trig in ((2, "bass_drop"), (3, "snare_hit")):
                            ms = _beat_ms(cur, beat_pos)
                            if ms and sec_start_ms + 350 < ms < sec_end_ms - 350:
                                cut_events.append((ms, trig, lbl))
                    else:
                        ms = _beat_ms(cur, 3)
                        if ms and sec_start_ms + 350 < ms < sec_end_ms - 350:
                            cut_events.append((ms, "snare_hit", lbl))
                    cur += 1
                    if cur < b1:
                        ms = _beat_ms(cur, 1)
                        if ms and sec_start_ms + 350 < ms < sec_end_ms - 350:
                            cut_events.append((ms, "downbeat", lbl))

                elif bar_sub < 0.30 and rem >= 2:
                    for beat_pos, trig in ((3, "riser_cut"), (4, "snare_hit")):
                        ms = _beat_ms(cur, beat_pos)
                        if ms and sec_start_ms + 350 < ms < sec_end_ms - 350:
                            cut_events.append((ms, trig, lbl))
                    cur += 1
                    if cur < b1:
                        ms = _beat_ms(cur, 1)
                        if ms and sec_start_ms + 350 < ms < sec_end_ms - 350:
                            cut_events.append((ms, "bass_drop", lbl))

                else:
                    if rem == 1:
                        break
                    if (rel % 3 == 1) and rem >= 3:
                        ms_mid = _beat_ms(cur + 1, 3)
                        if ms_mid and sec_start_ms + 400 < ms_mid < sec_end_ms - 400:
                            cut_events.append((ms_mid, "snare_hit", lbl))
                        cur += 2
                        if cur < b1:
                            ms = _beat_ms(cur, 1)
                            if ms and sec_start_ms + 400 < ms < sec_end_ms - 400:
                                cut_events.append((ms, "downbeat", lbl))
                    else:
                        cur += 1
                        if cur < b1:
                            ms = _beat_ms(cur, 1)
                            if ms and sec_start_ms + 400 < ms < sec_end_ms - 400:
                                cut_events.append((ms, "downbeat", lbl))

    trig_priority = {
        "bass_drop": 5,
        "phrase_change": 4,
        "riser_cut": 3,
        "snare_hit": 2,
        "downbeat": 1,
    }
    cut_events.sort(key=lambda x: x[0])
    deduped: list[tuple[int, str, str]] = []
    for ms, trig, lbl in cut_events:
        ms = max(0, min(duration_ms, int(ms)))
        if not deduped:
            deduped.append((ms, trig, lbl))
        elif ms - deduped[-1][0] < 380:
            prev_ms, prev_trig, _ = deduped[-1]
            if trig_priority[trig] > trig_priority[prev_trig]:
                deduped[-1] = (prev_ms if prev_ms == 0 else ms, trig, lbl)
        else:
            deduped.append((ms, trig, lbl))

    while len(deduped) > 1 and duration_ms - deduped[-1][0] < 450:
        deduped.pop()

    def _section_for(mid_ms: int) -> dict[str, Any]:
        for sec in sections:
            if sec["start_ms"] <= mid_ms < sec["end_ms"]:
                return sec
        return sections[-1]

    def _slot_energy(s_ms: int, e_ms: int) -> float:
        s_s, e_s = s_ms / 1000.0, e_ms / 1000.0
        vals = [b["energy_norm"] for b in bar_records if b["end_s"] > s_s and b["start_s"] < e_s]
        if vals:
            return round(float(np.mean(vals)), 4)
        return _section_for((s_ms + e_ms) // 2)["avg_energy"]

    cut_slots: list[dict[str, Any]] = []
    n_slots = len(deduped)
    role_cycle_drop = ["map_reveal", "feature_hit", "stat_flash", "feature_hit", "wildcard"]
    role_cycle_groove = ["problem", "map_reveal", "feature_hit", "stat_flash"]
    drop_slot_idx = 0
    groove_slot_idx = 0

    for i in range(n_slots):
        s_ms, trig, _ = deduped[i]
        e_ms = duration_ms if i == n_slots - 1 else deduped[i + 1][0]
        s_us = s_ms * 1000
        e_us = duration_us if i == n_slots - 1 else e_ms * 1000
        dur_us = e_us - s_us
        dur_s = dur_us / float(US_PER_SEC)

        sec = _section_for((s_ms + e_ms) // 2)
        sec_lbl = sec["label"]
        energy = _slot_energy(s_ms, e_ms)

        if dur_s <= 1.20:
            pacing = "impact_flash"
        elif dur_s <= 2.35:
            pacing = "fast"
        elif dur_s <= 4.10:
            pacing = "medium"
        else:
            pacing = "slow"

        if i == 0:
            role = "hook"
        elif i >= n_slots - 2 and sec_lbl == "outro":
            role = "cta"
        elif sec_lbl == "intro":
            role = "hook" if i <= 1 else ("problem" if i <= 3 else "map_reveal")
        elif sec_lbl.startswith("build"):
            if pacing == "impact_flash":
                role = "stat_flash"
            elif dur_s <= 2.5:
                role = "feature_hit"
            else:
                role = "problem" if sec_lbl == "build_1" else "map_reveal"
        elif sec_lbl.startswith("drop") or sec_lbl == "climax":
            if trig == "bass_drop":
                role = "map_reveal" if sec_lbl == "drop_1" else "wildcard"
            elif pacing == "impact_flash":
                role = "stat_flash"
            else:
                role = role_cycle_drop[drop_slot_idx % len(role_cycle_drop)]
                drop_slot_idx += 1
        elif sec_lbl == "breakdown":
            role = "problem" if energy < 0.25 else "map_reveal"
        elif sec_lbl == "verse_or_groove":
            role = role_cycle_groove[groove_slot_idx % len(role_cycle_groove)]
            groove_slot_idx += 1
        else:
            role = "cta"

        cut_slots.append(
            {
                "slot_id": i + 1,
                "start_ms": s_ms,
                "end_ms": e_ms,
                "start_us": s_us,
                "duration_us": dur_us,
                "duration_s": round(dur_s, 3),
                "section": sec_lbl,
                "energy": energy,
                "cut_trigger": trig,
                "pacing": pacing,
                "recommended_role": role,
            }
        )

    return cut_slots


def _check_vocal_presence(audio_path: Path, mono: Any, sr: int, run_whisper: bool = False) -> dict[str, Any]:
    np, _, signal, _ = _require_dsp_deps()
    nyq = sr * 0.49
    sos_vox = signal.butter(4, [min(300.0, nyq * 0.3), min(3400.0, nyq * 0.9)], btype="bandpass", fs=sr, output="sos")
    vox = signal.sosfilt(sos_vox, mono)
    total_rms = float(np.sqrt(np.mean(mono ** 2))) + 1e-9
    vox_rms = float(np.sqrt(np.mean(vox ** 2)))
    vox_ratio = round(vox_rms / total_rms, 4)

    result: dict[str, Any] = {
        "vocal_band_rms_ratio": vox_ratio,
        "whisper_checked": False,
        "classification": "instrumental_electronic",
        "transcript_segments": [],
    }

    if run_whisper:
        try:
            from faster_whisper import WhisperModel

            try:
                model = WhisperModel("tiny.en", device="cpu", compute_type="int8", local_files_only=True)
                w_label = "tiny.en (int8, cpu, local, vad_filter=True)"
            except Exception:
                model = WhisperModel("base", device="cpu", compute_type="int8", local_files_only=True)
                w_label = "base (int8, cpu, local, vad_filter=True)"
            segments, info = model.transcribe(
                str(audio_path),
                beam_size=1,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 500},
                condition_on_previous_text=False,
            )
            segs = []
            for seg in segments:
                txt = seg.text.strip()
                if txt and seg.no_speech_prob < 0.70 and seg.avg_logprob > -1.2:
                    segs.append(
                        {
                            "start_s": round(seg.start, 2),
                            "end_s": round(seg.end, 2),
                            "text": txt,
                            "no_speech_prob": round(seg.no_speech_prob, 3),
                            "avg_logprob": round(seg.avg_logprob, 3),
                        }
                    )
            result["whisper_checked"] = True
            result["whisper_model"] = w_label
            result["detected_language"] = getattr(info, "language", None)
            result["language_probability"] = round(float(getattr(info, "language_probability", 0.0)), 3)
            result["transcript_segments"] = segs
            if len(segs) == 0:
                result["classification"] = "instrumental_pure"
            elif len(segs) <= 4:
                result["classification"] = "instrumental_with_sparse_vocal_chops"
            else:
                result["classification"] = "vocal_track"
        except Exception as exc:
            result["whisper_error"] = str(exc)

    return result


def _load_pil_font(size: int, bold: bool = False, mono: bool = False) -> Any:
    from PIL import ImageFont

    win_fonts = _windir() / "Fonts"
    if mono:
        candidates = [
            win_fonts / ("consolab.ttf" if bold else "consola.ttf"),
            win_fonts / "lucon.ttf",
            Path(
                "/usr/share/fonts/truetype/dejavu/"
                + ("DejaVuSansMono-Bold.ttf" if bold else "DejaVuSansMono.ttf")
            ),
        ]
    else:
        candidates = [
            win_fonts / ("segoeuib.ttf" if bold else "segoeui.ttf"),
            win_fonts / ("arialbd.ttf" if bold else "arial.ttf"),
            Path(
                "/usr/share/fonts/truetype/dejavu/"
                + ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")
            ),
        ]
    for path in candidates:
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _render_beat_map_chart(
    mono: Any,
    feats: dict[str, Any],
    beat_map: dict[str, Any],
    out_png: Path,
    width: int = 2400,
    height: int = 900,
) -> None:
    np, ndimage, _, _ = _require_dsp_deps()
    from PIL import Image, ImageDraw

    bg = (9, 10, 15)
    panel = (15, 18, 27)
    grid = (30, 36, 52)
    border = (46, 55, 78)
    white = (244, 246, 250)
    muted = (142, 154, 178)
    crimson = (239, 35, 60)
    wave_color = (176, 192, 214)
    wave_core = (224, 232, 244)
    sub_color = (56, 189, 248)
    rms_color = (251, 191, 36)

    section_palette: dict[str, tuple[int, int, int]] = {
        "intro": (56, 112, 168),
        "build_1": (217, 119, 6),
        "build_2": (234, 88, 12),
        "drop_1": (225, 29, 72),
        "drop_2": (244, 63, 94),
        "climax": (190, 18, 60),
        "breakdown": (79, 70, 229),
        "verse_or_groove": (16, 185, 129),
        "outro": (100, 116, 139),
    }
    pacing_palette: dict[str, tuple[int, int, int]] = {
        "slow": (71, 85, 105),
        "medium": (14, 165, 233),
        "fast": (245, 158, 11),
        "impact_flash": (244, 63, 94),
    }

    def blend(base: tuple[int, int, int], tint: tuple[int, int, int], alpha: float) -> tuple[int, int, int]:
        return (
            int(round(base[0] * (1.0 - alpha) + tint[0] * alpha)),
            int(round(base[1] * (1.0 - alpha) + tint[1] * alpha)),
            int(round(base[2] * (1.0 - alpha) + tint[2] * alpha)),
        )

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img, "RGBA")

    f_title = _load_pil_font(28, bold=True)
    f_sub = _load_pil_font(16, bold=False, mono=True)
    f_kpi = _load_pil_font(20, bold=True, mono=True)
    f_sec = _load_pil_font(14, bold=True, mono=True)
    f_slot = _load_pil_font(11, bold=True, mono=True)
    f_tick = _load_pil_font(13, bold=False, mono=True)

    pad_l, pad_r = 70, 50
    plot_w = width - pad_l - pad_r
    hdr_h = 104
    ribbon_y0, ribbon_y1 = 116, 158
    slot_lbl_y0, slot_lbl_y1 = 162, 224
    wave_y0, wave_y1 = 228, 600
    sub_y0, sub_y1 = 612, 742
    pace_y0, pace_y1 = 754, 796
    axis_y0 = 802

    dur_ms = max(1, beat_map["audio"]["duration_ms"])
    dur_s = beat_map["audio"]["duration_s"]
    bpm = beat_map["tempo"]["bpm"]
    sections = beat_map["sections"]
    slots = beat_map["cut_slots"]
    beat_stats = beat_map["beat_tracking"]

    def x_of_ms(ms: float) -> int:
        return pad_l + int(round((ms / dur_ms) * plot_w))

    draw.rectangle([0, 0, width, hdr_h], fill=(13, 16, 24))
    draw.line([0, hdr_h, width, hdr_h], fill=crimson, width=2)
    track_title = beat_map["track"]["title"].upper()
    draw.text((pad_l, 22), f"LEGENDS-CAPCUT // BEAT & CUT-SLOT MAP | {track_title}", fill=white, font=f_title)
    draw.text(
        (pad_l, 62),
        f"ELLIS DP BEAT TRACKER (+-{beat_stats['max_abs_grid_deviation_ms']}ms MAX DRIFT, {beat_stats['mean_abs_grid_deviation_ms']}ms MEAN)",
        fill=muted,
        font=f_sub,
    )

    mins = int(dur_s // 60)
    secs = dur_s % 60
    kpis = [
        ("BPM", f"{bpm:.1f}"),
        ("DURATION", f"{mins}:{secs:05.2f}"),
        ("SECTIONS", str(len(sections))),
        ("CUT SLOTS", str(len(slots))),
    ]
    kx = width - pad_r
    for label, val in reversed(kpis):
        bw = 148
        kx -= bw
        draw.rounded_rectangle([kx, 22, kx + bw - 10, 82], radius=6, fill=(22, 27, 40), outline=border, width=1)
        draw.text((kx + 12, 29), label, fill=muted, font=f_slot)
        draw.text((kx + 12, 49), val, fill=crimson if label in ("BPM", "CUT SLOTS") else white, font=f_kpi)
        kx -= 8

    for y0, y1 in ((wave_y0, wave_y1), (sub_y0, sub_y1), (pace_y0, pace_y1)):
        draw.rectangle([pad_l, y0, pad_l + plot_w, y1], fill=panel, outline=border, width=1)

    for sec in sections:
        x0 = x_of_ms(sec["start_ms"])
        x1 = x_of_ms(sec["end_ms"])
        col = section_palette.get(sec["label"], (100, 116, 139))
        draw.rectangle([x0, wave_y0 + 1, x1, wave_y1 - 1], fill=blend(panel, col, 0.14))
        draw.rectangle([x0, sub_y0 + 1, x1, sub_y1 - 1], fill=blend(panel, col, 0.10))
        draw.rectangle([x0, ribbon_y0, x1, ribbon_y1], fill=blend(bg, col, 0.72), outline=bg, width=2)
        if x1 - x0 >= 80:
            draw.text((x0 + 8, ribbon_y0 + 10), sec["label"].upper().replace("_", " "), fill=white, font=f_sec)

    step_s = 15 if dur_s >= 30 else 2
    for t_sec in range(0, int(dur_s) + 1, step_s):
        tx = x_of_ms(t_sec * 1000)
        draw.line([tx, wave_y0, tx, axis_y0], fill=grid + (180,), width=1)
        draw.text((tx - 14, axis_y0 + 10), f"{t_sec // 60}:{t_sec % 60:02d}", fill=muted, font=f_tick)

    n_samples = len(mono)
    wave_mid = (wave_y0 + wave_y1) // 2
    wave_amp = (wave_y1 - wave_y0) * 0.44
    bins = np.linspace(0, n_samples, plot_w + 1, dtype=np.int64)
    sub_wave = feats["sub_wave"]
    w_peak = max(1e-6, float(np.max(np.abs(mono))))
    sub_env_px = np.zeros(plot_w, dtype=np.float64)
    rms_env_px = np.zeros(plot_w, dtype=np.float64)

    for px in range(plot_w):
        i0, i1 = int(bins[px]), int(bins[px + 1])
        if i1 <= i0:
            continue
        seg = mono[i0:i1]
        lo = float(np.min(seg)) / w_peak
        hi = float(np.max(seg)) / w_peak
        rms = float(np.sqrt(np.mean(seg ** 2)))
        sub_env_px[px] = float(np.sqrt(np.mean(sub_wave[i0:i1] ** 2)))
        rms_env_px[px] = rms
        x = pad_l + px
        draw.line([x, int(round(wave_mid - hi * wave_amp)), x, int(round(wave_mid - lo * wave_amp))], fill=wave_color + (165,), width=1)
        core_h = int(round(min(1.0, rms * 2.2) * wave_amp * 0.65))
        draw.line([x, wave_mid - core_h, x, wave_mid + core_h], fill=wave_core + (195,), width=1)

    sub_env_s = ndimage.gaussian_filter1d(sub_env_px, sigma=3.0)
    rms_env_s = ndimage.gaussian_filter1d(rms_env_px, sigma=3.0)
    env_max = max(1e-6, float(np.percentile(rms_env_s, 99.5)))
    sub_max = max(1e-6, float(np.percentile(sub_env_s, 99.5)))
    sub_pts = [(pad_l + px, sub_y1 - 8 - int(round(min(1.0, sub_env_s[px] / sub_max) * (sub_y1 - sub_y0 - 22)))) for px in range(plot_w)]
    rms_pts = [(pad_l + px, sub_y1 - 8 - int(round(min(1.0, rms_env_s[px] / env_max) * (sub_y1 - sub_y0 - 22)))) for px in range(plot_w)]
    draw.polygon([(pad_l, sub_y1 - 4)] + sub_pts + [(pad_l + plot_w - 1, sub_y1 - 4)], fill=sub_color + (58,))
    draw.line(rms_pts, fill=rms_color + (210,), width=2)
    draw.line(sub_pts, fill=sub_color + (245,), width=2)

    for slot in slots:
        x0 = x_of_ms(slot["start_ms"])
        x1 = x_of_ms(slot["end_ms"])
        pcol = pacing_palette.get(slot["pacing"], (100, 116, 139))
        draw.rectangle([x0 + 1, pace_y0 + 4, max(x0 + 2, x1 - 1), pace_y1 - 4], fill=pcol + (215,))
        is_drop = slot["cut_trigger"] == "bass_drop"
        draw.line([x0, slot_lbl_y1, x0, pace_y1], fill=crimson + (245 if is_drop else 145,), width=2 if is_drop else 1)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(str(out_png), format="PNG", optimize=True)


def analyze_beats(
    audio_path: str | Path,
    *,
    out_json: str | Path | None = None,
    out_png: str | Path | None = None,
    title: str | None = None,
    artist: str = "Unknown Artist",
    source_path: str | Path | None = None,
    mp3_path: str | Path | None = None,
    run_whisper: bool = False,
    tightness: float = 400.0,
) -> dict[str, Any]:
    """Run multi-band STFT + Ellis (2007) DP beat tracking and cut-slot segmentation."""
    a_path = Path(audio_path).resolve()
    if not a_path.is_file():
        raise FileNotFoundError(f"Audio file not found: {a_path}")

    raw_data, mono, sr = _load_audio_pcm_numpy(a_path)
    num_samples = len(mono)
    duration_s = num_samples / float(sr)
    duration_ms = int(round(duration_s * 1000.0))
    duration_us = int(round(duration_s * US_PER_SEC))

    feats = _compute_multiband_features(mono, sr)
    tempo_info = _estimate_bpm_and_phase(feats, duration_s)
    beats, beat_stats = _track_beats_dp(feats, tempo_info, duration_s, tightness=tightness)
    sections, bar_records = _segment_macro_sections(mono, sr, feats, beats, duration_ms, duration_us)
    cut_slots = _generate_cut_slots(sections, beats, bar_records, duration_ms, duration_us)
    vocal_info = _check_vocal_presence(a_path, mono, sr, run_whisper=run_whisper)

    s_path = Path(source_path).resolve() if source_path else None
    m_path = Path(mp3_path).resolve() if mp3_path else None

    beat_map: dict[str, Any] = {
        "ok": True,
        "schema_version": "1.0.0",
        "engine": ENGINE_NAME,
        "track": {
            "title": title or a_path.stem,
            "artist": artist,
            "source_file": str(s_path or a_path),
            "wav_file": str(a_path),
            "mp3_file": str(m_path) if m_path else None,
        },
        "audio": {
            "sample_rate": sr,
            "channels": int(raw_data.shape[1]),
            "num_samples": num_samples,
            "duration_s": round(duration_s, 6),
            "duration_ms": duration_ms,
            "duration_ms_exact": round(duration_s * 1000.0, 3),
            "duration_us": duration_us,
            "wav_probe": _probe_audio_ffprobe_optional(a_path),
            "source_probe": _probe_audio_ffprobe_optional(s_path) if s_path else None,
            "mp3_probe": _probe_audio_ffprobe_optional(m_path) if m_path else None,
        },
        "tempo": tempo_info,
        "beat_tracking": beat_stats,
        "vocal_check": vocal_info,
        "summary": {
            "bpm": tempo_info["bpm"],
            "duration_s": round(duration_s, 3),
            "duration_ms": duration_ms,
            "duration_us": duration_us,
            "section_count": len(sections),
            "cut_slot_count": len(cut_slots),
            "sum_slot_duration_us": sum(s["duration_us"] for s in cut_slots),
            "pacing_breakdown": {
                p: sum(1 for s in cut_slots if s["pacing"] == p)
                for p in ("slow", "medium", "fast", "impact_flash")
            },
            "trigger_breakdown": {
                t: sum(1 for s in cut_slots if s["cut_trigger"] == t)
                for t in ("downbeat", "bass_drop", "riser_cut", "snare_hit", "phrase_change")
            },
        },
        "sections": sections,
        "cut_slots": cut_slots,
        "beats": beats,
    }

    if out_json is not None:
        j_path = Path(out_json)
        j_path.parent.mkdir(parents=True, exist_ok=True)
        j_path.write_text(json.dumps(beat_map, indent=2), encoding="utf-8")

    if out_png is not None:
        _render_beat_map_chart(mono, feats, beat_map, Path(out_png))

    return beat_map


# ---------------------------------------------------------------------------
# 2. Native CapCut Desktop 9.2.8.3974 Compiler & Validator
# ---------------------------------------------------------------------------

def load_beat_markers_us(beat_source: str | Path | list[Any] | dict[str, Any] | None) -> list[int]:
    """Normalize any beat map file, dict, or timestamp list into sorted microsecond ints."""
    if beat_source is None:
        return []
    data: Any = beat_source
    if isinstance(beat_source, (str, Path)):
        p = Path(beat_source)
        if not p.is_file():
            raise FileNotFoundError(f"Beat map not found: {p}")
        data = json.loads(p.read_text(encoding="utf-8"))

    raw_items: list[Any] = []
    explicit_unit: str | None = None
    if isinstance(data, dict):
        for key, unit in (
            ("user_beats_us", "us"),
            ("beats_us", "us"),
            ("beat_times_us", "us"),
            ("beats_s", "s"),
            ("beat_times_s", "s"),
            ("beat_times", "s"),
            ("beats", None),
            ("markers", None),
            ("onsets_s", "s"),
        ):
            if key in data and isinstance(data[key], list) and len(data[key]) > 0:
                raw_items = data[key]
                explicit_unit = unit
                break
    elif isinstance(data, list):
        raw_items = data

    out: list[int] = []
    for item in raw_items:
        if isinstance(item, dict):
            if "time_us" in item:
                out.append(int(round(float(item["time_us"]))))
            elif "timestamp_us" in item:
                out.append(int(round(float(item["timestamp_us"]))))
            elif "time_s" in item:
                out.append(int(round(float(item["time_s"]) * US_PER_SEC)))
            elif "time" in item:
                out.append(int(round(float(item["time"]) * US_PER_SEC)))
            elif "t" in item:
                out.append(int(round(float(item["t"]) * US_PER_SEC)))
        elif isinstance(item, (int, float)):
            val = float(item)
            if explicit_unit == "us":
                out.append(int(round(val)))
            elif explicit_unit == "s":
                out.append(int(round(val * US_PER_SEC)))
            else:
                out.append(int(round(val)) if val > 10_000 else int(round(val * US_PER_SEC)))

    return sorted({t for t in out if t >= 0})



def beat_sync(
    audio_path: str | Path,
    out_dir: str | Path | None = None,
    *,
    title: str | None = None,
    artist: str = "Unknown Artist",
    png: bool = True,
    run_whisper: bool = False,
    tightness: float = 400.0,
) -> dict[str, Any]:
    """Analyze a track and write ``beat_map.json`` (+ ``beat_map.png``) for ``compile_draft``.

    Returns a compact receipt (the full map stays on disk) with BPM, beat count, sections,
    cut slots and the first beat timestamps.
    """
    a_path = Path(audio_path).resolve()
    o_dir = Path(out_dir).resolve() if out_dir else a_path.parent
    o_dir.mkdir(parents=True, exist_ok=True)
    out_json = o_dir / f"{a_path.stem}.beat_map.json"
    out_png = o_dir / f"{a_path.stem}.beat_map.png" if png else None
    png_error = None
    try:
        beat_map = analyze_beats(
            a_path, out_json=out_json, out_png=out_png, title=title, artist=artist,
            run_whisper=run_whisper, tightness=tightness,
        )
    except ImportError as exc:
        if out_png is None or "PIL" not in str(exc):
            raise
        png_error = str(exc)
        out_png = None
        beat_map = analyze_beats(
            a_path, out_json=out_json, out_png=None, title=title, artist=artist,
            run_whisper=run_whisper, tightness=tightness,
        )
    markers = load_beat_markers_us(beat_map)
    beats = beat_map.get("beats", [])
    downbeats = [b for b in beats if isinstance(b, dict) and b.get("beat_in_bar") == 1 and b.get("bar_index", 0) >= 0]
    return {
        "ok": True,
        "engine": ENGINE_NAME,
        "audio": str(a_path),
        "beat_map_json": str(out_json),
        "beat_map_png": str(out_png) if out_png else None,
        "png_error": png_error,
        "bpm": beat_map["summary"]["bpm"],
        "duration_s": beat_map["summary"]["duration_s"],
        "beat_count": len(markers),
        "downbeat_count": len(downbeats),
        "section_count": beat_map["summary"]["section_count"],
        "cut_slot_count": beat_map["summary"]["cut_slot_count"],
        "first_beats_s": [round(t / US_PER_SEC, 4) for t in markers[:16]],
        "sections": [
            {k: s.get(k) for k in ("label", "start_s", "end_s", "start_ms", "end_ms") if k in s}
            for s in beat_map.get("sections", [])
        ],
    }
