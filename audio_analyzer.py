"""Multi-backend music analyzer: librosa/soundfile primary, pure-Python 8..64-bit WAV + PyAV + ffmpeg fallback."""
from __future__ import annotations

import array
import hashlib
import math
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import wave
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import numpy as np
    import librosa
    HAS_LIBROSA = True
except ImportError:
    np = None  # type: ignore[assignment]
    librosa = None  # type: ignore[assignment]
    HAS_LIBROSA = False

try:
    import soundfile as sf
    HAS_SOUNDFILE = True
except ImportError:
    sf = None  # type: ignore[assignment]
    HAS_SOUNDFILE = False

try:
    import av
    HAS_PYAV = True
except ImportError:
    av = None  # type: ignore[assignment]
    HAS_PYAV = False


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * max(0.0, min(1.0, p / 100.0))
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _normalize_to_0_10(vals: list[float], step_sec: float = 0.25) -> list[dict[str, float]]:
    if not vals:
        return []
    s = sorted(vals)
    lo = _percentile(s, 5.0)
    hi = _percentile(s, 95.0)
    span = hi - lo
    if span <= 1e-8:
        max_v = max(vals)
        if max_v <= 1e-8:
            return [{"t": round(i * step_sec, 3), "v": 0.0} for i in range(len(vals))]
        lo = min(vals)
        span = max(1e-8, max_v - lo)
    out = []
    for i, val in enumerate(vals):
        norm = max(0.0, min(10.0, ((val - lo) / span) * 10.0))
        out.append({"t": round(i * step_sec, 3), "v": round(norm, 3)})
    return out


def _detect_phrases(
    duration_sec: float,
    energy_curve: list[dict[str, float]],
    harmonic_curve: list[dict[str, float]],
) -> list[float]:
    """Detect organic 4–14s structural phrase boundaries for cinematic/ambient projections."""
    if duration_sec <= 4.0 or not energy_curve:
        return [0.0]

    vals = [
        0.55 * energy_curve[i]["v"] + 0.45 * (harmonic_curve[i]["v"] if i < len(harmonic_curve) else energy_curve[i]["v"])
        for i in range(len(energy_curve))
    ]
    # Compute smoothed novelty (change between 1.5s before and 1.5s after)
    win = 6  # 6 * 0.25s = 1.5s
    scores: list[tuple[float, float]] = []
    for i in range(win, max(win, len(vals) - win)):
        before = sum(vals[i - win : i]) / win
        after = sum(vals[i : i + win]) / win
        novelty = abs(after - before)
        scores.append((energy_curve[i]["t"], novelty))

    phrases = [0.0]
    min_gap = 4.0
    max_gap = 12.0

    # Greedy peak selection + max_gap fill
    candidates = sorted(scores, key=lambda x: x[1], reverse=True)
    chosen: list[float] = []
    for t, nov in candidates:
        if t < 3.0 or t > duration_sec - 2.5:
            continue
        if nov < 0.75:
            continue
        if all(abs(t - c) >= min_gap for c in chosen) and all(abs(t - p) >= min_gap for p in phrases):
            chosen.append(t)

    phrases.extend(sorted(chosen))
    # Fill any gaps longer than max_gap evenly so long cinematic drones still breathe gracefully
    filled = [phrases[0]]
    for nxt in phrases[1:] + [duration_sec]:
        cur = filled[-1]
        while nxt - cur > max_gap + 1.0:
            step = min(9.0, (nxt - cur) / max(2, math.ceil((nxt - cur) / 8.5)))
            cur += step
            if cur < duration_sec - 1.5:
                filled.append(round(cur, 3))
        if nxt < duration_sec - 1.0 and nxt not in filled:
            filled.append(round(nxt, 3))
    return sorted(set(filled))


def _build_sections(
    duration_sec: float,
    energy_curve: list[dict[str, float]],
    is_beat_driven: bool,
) -> list[dict[str, Any]]:
    """Build editable musical sections (Intro, Verse, Build-up, Drop/Peak, Bridge, Outro)."""
    if duration_sec <= 0.1:
        return []
    if not energy_curve or duration_sec < 6.0:
        avg_e = round(
            sum(p["v"] for p in energy_curve) / len(energy_curve), 2
        ) if energy_curve else 5.0
        return [
            {
                "name": "Intro" if duration_sec < 6.0 else "Main",
                "start": 0.0,
                "end": round(duration_sec, 3),
                "avg_energy": avg_e,
                "scene_target": "",
            }
        ]

    # Segment into ~4s to ~18s windows depending on total track duration
    target_seg = max(3.5, min(18.0, duration_sec / max(4, min(10, int(round(duration_sec / 4.0))))))
    n_bins = max(3, min(12, int(round(duration_sec / target_seg))))
    bin_dur = duration_sec / n_bins

    raw_bins: list[dict[str, Any]] = []
    for i in range(n_bins):
        s_t = i * bin_dur
        e_t = duration_sec if i == n_bins - 1 else (i + 1) * bin_dur
        pts = [p["v"] for p in energy_curve if s_t - 1e-6 <= p["t"] <= e_t + 1e-6]
        avg_e = sum(pts) / len(pts) if pts else 5.0
        raw_bins.append({"start": s_t, "end": e_t, "avg_energy": avg_e})

    # Merge consecutive bins with very similar energy (< 1.1 diff) unless track is short
    merged: list[dict[str, Any]] = [raw_bins[0]]
    for b in raw_bins[1:]:
        prev = merged[-1]
        if len(raw_bins) > 5 and abs(b["avg_energy"] - prev["avg_energy"]) < 1.05 and (b["end"] - prev["start"]) < duration_sec * 0.45:
            d1 = prev["end"] - prev["start"]
            d2 = b["end"] - b["start"]
            prev["avg_energy"] = (prev["avg_energy"] * d1 + b["avg_energy"] * d2) / max(1e-6, d1 + d2)
            prev["end"] = b["end"]
        else:
            merged.append(b)

    max_e = max(b["avg_energy"] for b in merged)
    min_e = min(b["avg_energy"] for b in merged)
    span = max(0.5, max_e - min_e)

    # Label musically based on position & relative energy
    n = len(merged)
    for idx, b in enumerate(merged):
        rel = (b["avg_energy"] - min_e) / span
        nxt_rel = ((merged[idx + 1]["avg_energy"] - min_e) / span) if idx + 1 < n else rel
        if idx == 0 and rel < 0.65:
            name = "Intro"
        elif idx == n - 1 and rel < 0.65 and n >= 3:
            name = "Outro"
        elif rel >= 0.72:
            name = "Drop / Climax" if is_beat_driven else "Peak / Swell"
        elif idx + 1 < n and nxt_rel - rel >= 0.25 and nxt_rel >= 0.65:
            name = "Build-up"
        elif rel <= 0.35 and idx > 0:
            name = "Bridge / Breath"
        else:
            name = "Verse / Groove" if is_beat_driven else "Drift / Passage"

        b["name"] = name
        b["start"] = round(b["start"], 3)
        b["end"] = round(b["end"], 3)
        b["avg_energy"] = round(b["avg_energy"], 2)
        b["scene_target"] = ""

    return merged


def _analyze_with_librosa(audio_path: Path) -> dict[str, Any]:
    y, sr = librosa.load(str(audio_path), sr=22050, mono=True)
    duration_sec = float(librosa.get_duration(y=y, sr=sr))

    y_harm, y_perc = librosa.effects.hpss(y, margin=2.0)

    hop_length = 512
    frame_times = librosa.frames_to_time(
        range(1 + len(y) // hop_length), sr=sr, hop_length=hop_length
    )

    rms_total = librosa.feature.rms(y=y, hop_length=hop_length)[0]
    rms_perc = librosa.feature.rms(y=y_perc, hop_length=hop_length)[0]
    rms_harm = librosa.feature.rms(y=y_harm, hop_length=hop_length)[0]

    step = 0.25
    n_steps = max(1, int(math.ceil(duration_sec / step)))
    tot_bins, perc_bins, harm_bins = [], [], []
    for i in range(n_steps):
        t0, t1 = i * step, (i + 1) * step
        mask = (frame_times[: len(rms_total)] >= t0) & (frame_times[: len(rms_total)] < t1)
        if np.any(mask):
            tot_bins.append(float(np.mean(rms_total[mask])))
            perc_bins.append(float(np.mean(rms_perc[mask])))
            harm_bins.append(float(np.mean(rms_harm[mask])))
        else:
            tot_bins.append(tot_bins[-1] if tot_bins else 0.0)
            perc_bins.append(perc_bins[-1] if perc_bins else 0.0)
            harm_bins.append(harm_bins[-1] if harm_bins else 0.0)

    energy_curve = _normalize_to_0_10(tot_bins, step)
    percussive_curve = _normalize_to_0_10(perc_bins, step)
    harmonic_curve = _normalize_to_0_10(harm_bins, step)

    onset_env = librosa.onset.onset_strength(y=y_perc, sr=sr, hop_length=hop_length)
    tempo_raw, beat_frames = librosa.beat.beat_track(
        onset_envelope=onset_env, sr=sr, hop_length=hop_length, trim=False
    )
    tempo = float(np.atleast_1d(tempo_raw)[0]) if tempo_raw is not None else 90.0
    if not math.isfinite(tempo) or tempo <= 20.0:
        tempo = 90.0

    # Measure beat clarity from percussive energy fraction + onset peakiness
    perc_sum = float(np.sum(rms_perc ** 2))
    tot_sum = float(np.sum(rms_total ** 2)) + 1e-9
    perc_ratio = min(1.0, perc_sum / tot_sum)
    onset_mean = float(np.mean(onset_env)) + 1e-6
    onset_p95 = float(np.percentile(onset_env, 95))
    peakiness = min(1.0, max(0.0, (onset_p95 / onset_mean - 1.5) / 5.0))
    beat_clarity = round(min(1.0, 0.55 * min(1.0, perc_ratio * 2.2) + 0.45 * peakiness), 3)
    is_beat_driven = beat_clarity >= 0.30

    beats = [
        round(float(t), 4)
        for t in librosa.frames_to_time(beat_frames, sr=sr, hop_length=hop_length)
        if 0.0 <= t <= duration_sec
    ]

    downbeats: list[float] = []
    if len(beats) >= 4:
        best_phase = 0
        best_score = -1.0
        for phase in range(4):
            idxs = [int(beat_frames[i]) for i in range(phase, len(beat_frames), 4) if int(beat_frames[i]) < len(onset_env)]
            sc = float(sum(onset_env[j] for j in idxs))
            if sc > best_score:
                best_score = sc
                best_phase = phase
        downbeats = [beats[i] for i in range(best_phase, len(beats), 4)]
    elif beats:
        downbeats = beats[::4]

    phrases = _detect_phrases(duration_sec, energy_curve, harmonic_curve)
    sections = _build_sections(duration_sec, energy_curve, is_beat_driven)

    return {
        "duration_sec": round(duration_sec, 4),
        "bpm": round(tempo, 2),
        "is_beat_driven": is_beat_driven,
        "beat_clarity": beat_clarity,
        "beats": beats,
        "downbeats": downbeats,
        "phrases": phrases,
        "energy_curve": energy_curve,
        "percussive_curve": percussive_curve,
        "harmonic_curve": harmonic_curve,
        "sections": sections,
    }


def _find_ffmpeg() -> str:
    found = shutil.which("ffmpeg")
    if found:
        return found
    for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if Path(cand).exists():
            return cand
    return ""


def _downsample_mono(mono: list[float], sr: int, target_sr: int) -> tuple[list[float], int]:
    decim = max(1, int(sr) // max(1, int(target_sr)))
    if decim > 1:
        return mono[::decim], max(1, int(sr) // decim)
    return mono, int(sr)


def _decode_wav_stdlib(audio_path: Path, target_sr: int = 11025) -> tuple[list[float], int] | None:
    """Decode uncompressed RIFF/WAVE (8/16/24/32-bit PCM & 32/64-bit IEEE float, incl. EXTENSIBLE) in pure Python."""
    try:
        with audio_path.open("rb") as fp:
            hdr = fp.read(12)
            if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
                return None

            w_format: int | None = None
            n_ch = 0
            sr = 0
            block_align = 0
            bits_per_sample = 0
            data_offset = -1
            data_size = 0

            while True:
                ck_hdr = fp.read(8)
                if len(ck_hdr) < 8:
                    break
                ck_id = ck_hdr[:4]
                ck_size = struct.unpack("<I", ck_hdr[4:8])[0]
                if ck_id == b"fmt ":
                    fmt_raw = fp.read(ck_size)
                    if len(fmt_raw) >= 16:
                        w_format, n_ch, sr, _byte_rate, block_align, bits_per_sample = struct.unpack(
                            "<HHIIHH", fmt_raw[:16]
                        )
                        if w_format == 0xFFFE and len(fmt_raw) >= 40:
                            w_format = struct.unpack("<H", fmt_raw[24:26])[0]
                    if ck_size & 1:
                        fp.seek(1, 1)
                elif ck_id == b"data":
                    data_offset = fp.tell()
                    data_size = ck_size
                    if w_format is not None:
                        break
                    fp.seek(ck_size + (ck_size & 1), 1)
                else:
                    fp.seek(ck_size + (ck_size & 1), 1)

            if w_format not in (1, 3) or n_ch <= 0 or sr <= 0 or data_offset < 0 or data_size <= 0:
                return None
            if (w_format, bits_per_sample) not in ((1, 8), (1, 16), (1, 24), (1, 32), (3, 32), (3, 64)):
                return None

            bytes_per_sample = bits_per_sample // 8
            frame_bytes = max(block_align, n_ch * bytes_per_sample)
            if frame_bytes <= 0:
                return None

            fp.seek(data_offset)
            raw = fp.read(data_size)
    except Exception:
        return None

    n_frames = len(raw) // frame_bytes
    if n_frames <= 0:
        return None

    decim = max(1, sr // max(1, int(target_sr)))
    out_sr = max(1, sr // decim)
    mono: list[float] = []

    if w_format == 1 and bits_per_sample == 16:
        arr = array.array("h")
        usable = (n_frames * n_ch) * 2
        if frame_bytes == n_ch * 2 and sys.byteorder == "little":
            arr.frombytes(raw[:usable])
            if n_ch == 1:
                mono = [v / 32768.0 for v in arr[::decim]]
            else:
                step = n_ch * decim
                inv_scale = 1.0 / (n_ch * 32768.0)
                mono = [sum(arr[i + c] for c in range(n_ch)) * inv_scale for i in range(0, len(arr) - n_ch + 1, step)]
        else:
            unpack_16 = struct.Struct(f"<{n_ch}h").unpack_from
            inv_scale = 1.0 / (n_ch * 32768.0)
            mono = [sum(unpack_16(raw, idx * frame_bytes)) * inv_scale for idx in range(0, n_frames, decim)]
    elif w_format == 3 and bits_per_sample == 32:
        if frame_bytes == n_ch * 4 and sys.byteorder == "little":
            arr_f = array.array("f")
            arr_f.frombytes(raw[: (n_frames * n_ch) * 4])
            if n_ch == 1:
                mono = [float(v) if math.isfinite(v) else 0.0 for v in arr_f[::decim]]
            else:
                step = n_ch * decim
                inv_ch = 1.0 / n_ch
                for i in range(0, len(arr_f) - n_ch + 1, step):
                    acc = 0.0
                    for c in range(n_ch):
                        val = float(arr_f[i + c])
                        if math.isfinite(val):
                            acc += val
                    mono.append(acc * inv_ch)
        else:
            unpack_f32 = struct.Struct(f"<{n_ch}f").unpack_from
            inv_ch = 1.0 / n_ch
            for idx in range(0, n_frames, decim):
                vals = unpack_f32(raw, idx * frame_bytes)
                mono.append(sum(val if math.isfinite(val) else 0.0 for val in vals) * inv_ch)
    elif w_format == 1 and bits_per_sample == 24:
        inv_24 = 1.0 / (n_ch * 8388608.0)
        for idx in range(0, n_frames, decim):
            base = idx * frame_bytes
            acc = 0
            for c in range(n_ch):
                o = base + c * 3
                val = raw[o] | (raw[o + 1] << 8) | (raw[o + 2] << 16)
                if val & 0x800000:
                    val -= 0x1000000
                acc += val
            mono.append(acc * inv_24)
    elif w_format == 1 and bits_per_sample == 32:
        unpack_i32 = struct.Struct(f"<{n_ch}i").unpack_from
        inv_32 = 1.0 / (n_ch * 2147483648.0)
        mono = [sum(unpack_i32(raw, idx * frame_bytes)) * inv_32 for idx in range(0, n_frames, decim)]
    elif w_format == 1 and bits_per_sample == 8:
        inv_8 = 1.0 / (n_ch * 128.0)
        for idx in range(0, n_frames, decim):
            base = idx * frame_bytes
            mono.append(sum(raw[base + c] - 128 for c in range(n_ch)) * inv_8)
    elif w_format == 3 and bits_per_sample == 64:
        unpack_f64 = struct.Struct(f"<{n_ch}d").unpack_from
        inv_ch = 1.0 / n_ch
        for idx in range(0, n_frames, decim):
            vals = unpack_f64(raw, idx * frame_bytes)
            mono.append(sum(val if math.isfinite(val) else 0.0 for val in vals) * inv_ch)

    return (mono, out_sr) if mono else None


def _decode_with_soundfile(audio_path: Path, target_sr: int = 11025) -> tuple[list[float], int] | None:
    if not HAS_SOUNDFILE or sf is None:
        return None
    try:
        data, sr = sf.read(str(audio_path), dtype="float32", always_2d=True)
        if data is None or len(data) == 0 or int(sr) <= 0:
            return None
        decim = max(1, int(sr) // max(1, int(target_sr)))
        out_sr = max(1, int(sr) // decim)
        sub = data[::decim]
        if np is not None and hasattr(sub, "mean"):
            mono = [float(x) if math.isfinite(float(x)) else 0.0 for x in sub.mean(axis=1).tolist()]
        else:
            mono = [
                sum(float(v) if math.isfinite(float(v)) else 0.0 for v in row) / max(1, len(row))
                for row in sub
            ]
        return (mono, out_sr) if mono else None
    except Exception:
        return None


def _decode_with_pyav(audio_path: Path, target_sr: int = 11025) -> tuple[list[float], int] | None:
    if not HAS_PYAV or av is None:
        return None
    samples: list[float] = []
    try:
        with av.open(str(audio_path)) as container:
            astream = next((s for s in container.streams if s.type == "audio"), None)
            if astream is None:
                return None
            resampler = av.AudioResampler(format="s16", layout="mono", rate=target_sr)

            def _drain(out_frames: Any) -> None:
                for out_f in (out_frames or ()):
                    n_valid = int(getattr(out_f, "samples", 0) or 0)
                    raw_buf = bytes(out_f.planes[0])
                    buf = raw_buf[: n_valid * 2] if n_valid > 0 else raw_buf
                    arr = array.array("h")
                    arr.frombytes(buf)
                    samples.extend(v / 32768.0 for v in arr)

            for frame in container.decode(astream):
                _drain(resampler.resample(frame))
            _drain(resampler.resample(None))
    except Exception:
        return None
    return (samples, target_sr) if samples else None


def _decode_with_ffmpeg(audio_path: Path, target_sr: int = 11025) -> tuple[list[float], int] | None:
    ffmpeg_bin = _find_ffmpeg()
    if not ffmpeg_bin:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="vault_audio_ff_") as td:
            tmp_wav = Path(td) / "decoded_mono.wav"
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(audio_path),
                    "-vn",
                    "-ac",
                    "1",
                    "-ar",
                    str(max(1, int(target_sr))),
                    "-c:a",
                    "pcm_s16le",
                    str(tmp_wav),
                ],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            if proc.returncode != 0 or not tmp_wav.exists() or tmp_wav.stat().st_size == 0:
                return None
            with wave.open(str(tmp_wav), "rb") as wf:
                sr = wf.getframerate()
                raw = wf.readframes(wf.getnframes())
                if wf.getsampwidth() != 2 or not raw:
                    return None
                arr = array.array("h")
                arr.frombytes(raw)
                mono = [v / 32768.0 for v in arr]
                return (mono, sr) if mono else None
    except Exception:
        return None


def _decode_pcm_mono(audio_path: Path, target_sr: int = 11025) -> tuple[list[float], int]:
    """Decode any audio file to normalized [-1, 1] mono samples (soundfile -> stdlib WAV -> PyAV -> ffmpeg)."""
    decoded = _decode_with_soundfile(audio_path, target_sr=target_sr)
    if decoded:
        return decoded
    if audio_path.suffix.lower() == ".wav":
        decoded = _decode_wav_stdlib(audio_path, target_sr=target_sr)
        if decoded:
            return decoded
    decoded = _decode_with_pyav(audio_path, target_sr=target_sr)
    if decoded:
        return decoded
    decoded = _decode_with_ffmpeg(audio_path, target_sr=target_sr)
    if decoded:
        return decoded
    raise RuntimeError(
        f"Kan audiobestand '{audio_path.name}' niet openen via librosa, soundfile, WAV, av of ffmpeg. "
        "Start de app via Open_Video-Vault.command (in .venv) of installeer ffmpeg."
    )


def _analyze_with_pure_python(audio_path: Path) -> dict[str, Any]:
    """Zero-numpy DSP fallback using soundfile/WAV/PyAV/ffmpeg + pure Python RMS/HP-transient/autocorrelation."""
    samples, sr = _decode_pcm_mono(audio_path, target_sr=11025)
    if not samples:
        raise RuntimeError(f"Lege audiostroom in '{audio_path.name}'.")

    duration_sec = len(samples) / float(sr)

    # 40ms Hann-windowed frames at 10ms hop (100 Hz) eliminate sub-cycle sine window ripple
    hop = max(1, int(round(sr * 0.01)))
    wlen = max(hop * 2, int(round(sr * 0.04)))
    hann = [0.5 * (1.0 - math.cos(2.0 * math.pi * k / max(1, wlen - 1))) for k in range(wlen)]
    hnorm = sum(h * h for h in hann) or 1.0
    n_frames = max(1, (len(samples) - wlen) // hop)
    rms_100hz: list[float] = []
    hf_100hz: list[float] = []
    lf_100hz: list[float] = []

    # Precompute sample first-diff & low-pass for clean percussive/harmonic separation
    n_s = len(samples)
    diff_s = [0.0] * n_s
    lp_s = [0.0] * n_s
    prev_s = 0.0
    lp = 0.0
    for idx_s, x in enumerate(samples):
        diff_s[idx_s] = x - prev_s
        prev_s = x
        lp = 0.90 * lp + 0.10 * x
        lp_s[idx_s] = lp

    for f in range(n_frames):
        off = f * hop
        sum_sq = 0.0
        hf_sq = 0.0
        lf_sq = 0.0
        for k in range(wlen):
            hw = hann[k]
            xv = samples[off + k] * hw
            hv = diff_s[off + k] * hw
            lv = lp_s[off + k] * hw
            sum_sq += xv * xv
            hf_sq += hv * hv
            lf_sq += lv * lv
        rms_100hz.append(math.sqrt(sum_sq / hnorm))
        hf_100hz.append(math.sqrt(hf_sq / hnorm))
        lf_100hz.append(math.sqrt(lf_sq / hnorm))

    # Downsample to 0.25s bins (25 x 10ms frames per bin)
    frames_per_bin = 25
    n_bins = max(1, int(math.ceil(n_frames / frames_per_bin)))
    tot_bins, perc_bins, harm_bins = [], [], []
    for b in range(n_bins):
        i0 = b * frames_per_bin
        i1 = min(n_frames, i0 + frames_per_bin)
        seg_r = rms_100hz[i0:i1]
        seg_h = hf_100hz[i0:i1]
        seg_l = lf_100hz[i0:i1]
        if seg_r:
            tot_bins.append(sum(seg_r) / len(seg_r))
            perc_bins.append(sum(seg_h) / len(seg_h))
            harm_bins.append(sum(seg_l) / len(seg_l))
        else:
            tot_bins.append(0.0)
            perc_bins.append(0.0)
            harm_bins.append(0.0)

    energy_curve = _normalize_to_0_10(tot_bins, 0.25)
    percussive_curve = _normalize_to_0_10(perc_bins, 0.25)
    harmonic_curve = _normalize_to_0_10(harm_bins, 0.25)

    # Log-compressed onset flux + high-frequency transient flux at 100 Hz
    log_e = [math.log1p(25.0 * r) for r in rms_100hz]
    log_hf = [math.log1p(25.0 * h) for h in hf_100hz]
    raw_onset = [0.0] * n_frames
    for i in range(1, n_frames):
        de = max(0.0, log_e[i] - log_e[i - 1])
        dh = max(0.0, log_hf[i] - log_hf[i - 1])
        raw_onset[i] = 0.65 * de + 0.35 * dh

    # Subtract adaptive neighborhood baseline (1.2x) so slow swells drop out while drums spike
    win = 15
    onset_env = [0.0] * n_frames
    for i in range(n_frames):
        w0 = max(0, i - win)
        w1 = min(n_frames, i + win + 1)
        local_avg = sum(raw_onset[w0:w1]) / (w1 - w0)
        onset_env[i] = max(0.0, raw_onset[i] - 1.2 * local_avg)

    mean_on = sum(onset_env) / max(1, len(onset_env))
    sorted_on = sorted(onset_env)
    p95_on = _percentile(sorted_on, 95.0)
    p99_on = _percentile(sorted_on, 99.0)
    max_on = max(onset_env) if onset_env else 0.0

    # Autocorrelation across 70..170 BPM (lags in 10ms frames: 35..86)
    min_lag = 35
    max_lag = min(86, n_frames // 3)
    best_lag = 50
    best_corr = 0.0
    corrs: dict[int, float] = {}

    centered = [v - mean_on for v in onset_env]
    norm_denom = sum(v * v for v in centered) + 1e-12

    if max_lag > min_lag and max_on > 1e-4:
        for lag in range(min_lag, max_lag + 1):
            c_sum = 0.0
            limit = n_frames - lag
            for i in range(limit):
                c_sum += centered[i] * centered[i + lag]
            bpm_cand = 6000.0 / lag
            prior = math.exp(-0.5 * ((math.log2(bpm_cand / 118.0)) / 0.65) ** 2)
            score = (c_sum / norm_denom) * (0.85 + 0.15 * prior)
            corrs[lag] = score
            if score > best_corr:
                best_corr = score
                best_lag = lag

    refined_lag = float(best_lag)
    if best_lag - 1 in corrs and best_lag + 1 in corrs:
        y0, y1, y2 = corrs[best_lag - 1], corrs[best_lag], corrs[best_lag + 1]
        denom = 2.0 * (y0 - 2.0 * y1 + y2)
        if abs(denom) > 1e-9:
            delta = max(-0.5, min(0.5, (y0 - y2) / denom))
            refined_lag += delta

    bpm = 6000.0 / max(1.0, refined_lag)

    # Combine spike magnitude (separates sharp transients from smooth swells), periodicity & crest
    spike_strength = min(1.0, max(0.0, p99_on / 0.22))
    crest = min(1.0, max(0.0, (p95_on / (mean_on + 1e-8) - 1.5) / 6.0)) if max_on > 1e-4 else 0.0
    periodicity = max(0.0, min(1.0, best_corr * 2.2)) if best_corr > 0 else 0.0
    raw_clarity = 0.45 * periodicity + 0.25 * crest + 0.30 * spike_strength
    # Gate by spike_strength so slow drones without percussive attacks stay clearly below 0.30
    beat_clarity = round(min(1.0, raw_clarity * (0.25 + 0.75 * spike_strength)), 3)
    if p99_on < 0.08:
        beat_clarity = min(beat_clarity, 0.18)
    is_beat_driven = beat_clarity >= 0.30
    if not is_beat_driven:
        bpm = 80.0

    # Find best phase offset [0, int(round(refined_lag))) maximizing summed onset hits
    period_f = max(10, int(round(refined_lag)))
    best_phase = 0
    best_phase_score = -1.0
    for ph in range(period_f):
        sc = 0.0
        idx = ph
        while idx < n_frames:
            w0 = max(0, idx - 1)
            w1 = min(n_frames, idx + 2)
            sc += max(onset_env[w0:w1])
            idx = int(round(idx + refined_lag))
        if sc > best_phase_score:
            best_phase_score = sc
            best_phase = ph

    # Generate beat timestamps & gently snap within +/- 20ms to strongest local transient
    beats: list[float] = []
    pos = float(best_phase)
    while pos < n_frames:
        c_idx = int(round(pos))
        if is_beat_driven:
            w0 = max(0, c_idx - 2)
            w1 = min(n_frames, c_idx + 3)
            snap_idx = max(range(w0, w1), key=lambda k: onset_env[k])
            t_sec = snap_idx * 0.01
        else:
            t_sec = c_idx * 0.01
        if 0.0 <= t_sec <= duration_sec:
            beats.append(round(t_sec, 4))
        pos += refined_lag

    # Downbeats every 4 beats aligned to strongest mod-4 onset sum
    downbeats: list[float] = []
    if len(beats) >= 4:
        best_bar_phase = 0
        best_bar_sc = -1.0
        for bp in range(4):
            sc = sum(
                onset_env[min(n_frames - 1, max(0, int(round(beats[i] * 100))))]
                for i in range(bp, len(beats), 4)
            )
            if sc > best_bar_sc:
                best_bar_sc = sc
                best_bar_phase = bp
        downbeats = [beats[i] for i in range(best_bar_phase, len(beats), 4)]
    elif beats:
        downbeats = beats[::4]

    phrases = _detect_phrases(duration_sec, energy_curve, harmonic_curve)
    sections = _build_sections(duration_sec, energy_curve, is_beat_driven)

    return {
        "duration_sec": round(duration_sec, 4),
        "bpm": round(bpm, 2),
        "is_beat_driven": is_beat_driven,
        "beat_clarity": beat_clarity,
        "beats": beats,
        "downbeats": downbeats,
        "phrases": phrases,
        "energy_curve": energy_curve,
        "percussive_curve": percussive_curve,
        "harmonic_curve": harmonic_curve,
        "sections": sections,
    }


def analyze_music_track(audio_path: Path, track_id: str | None = None) -> dict[str, Any]:
    """Analyze a music file and return a dict ready for db.save_music_track()."""
    p = Path(audio_path).expanduser().resolve()
    if not p.exists():
        raise FileNotFoundError(f"Muziekbestand niet gevonden: {p}")

    if not track_id:
        h = hashlib.sha1(f"{p.name}:{p.stat().st_size}".encode("utf-8")).hexdigest()[:12]
        track_id = f"trk_{h}"

    if HAS_LIBROSA:
        try:
            result = _analyze_with_librosa(p)
        except Exception:
            result = _analyze_with_pure_python(p)
    else:
        result = _analyze_with_pure_python(p)

    result["track_id"] = track_id
    result["filename"] = p.name
    result["abs_path"] = str(p)
    result["analyzed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return result


def sample_curve_at(curve: list[dict[str, float]], t_sec: float, default: float = 5.0) -> float:
    """Linearly interpolate a 0.25s time-value curve at arbitrary t_sec."""
    if not curve:
        return default
    if t_sec <= curve[0]["t"]:
        return float(curve[0]["v"])
    if t_sec >= curve[-1]["t"]:
        return float(curve[-1]["v"])
    step = curve[1]["t"] - curve[0]["t"] if len(curve) > 1 else 0.25
    if step <= 0:
        step = 0.25
    idx = int(t_sec / step)
    idx = max(0, min(len(curve) - 2, idx))
    p0, p1 = curve[idx], curve[idx + 1]
    span = max(1e-6, p1["t"] - p0["t"])
    alpha = max(0.0, min(1.0, (t_sec - p0["t"]) / span))
    return float(p0["v"]) * (1.0 - alpha) + float(p1["v"]) * alpha


def get_section_at(sections: list[dict[str, Any]], t_sec: float) -> dict[str, Any] | None:
    for sec in sections:
        if sec.get("start", 0.0) - 1e-6 <= t_sec <= sec.get("end", 0.0) + 1e-6:
            return sec
    return sections[-1] if sections else None
