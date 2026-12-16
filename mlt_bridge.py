"""Kdenlive / MLT XML bidirectional bridge and macOS `melt` CLI preview/render integration."""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
import wave
import xml.etree.ElementTree as ET

import config
from timeline_state import (
    ClipEffect,
    EffectScope,
    OverlaySegment,
    TimelineSegment,
    TimelineState,
    ensure_timeline_state,
)

MLT_VERSION = "7.22.0"
_STILL_MEDIA_TYPES = frozenset({"image", "still", "photo"})

_MACOS_KDENLIVE_APP_CANDIDATES: tuple[Path, ...] = (
    Path("/Applications/kdenlive.app"),
    Path("/Applications/Kdenlive.app"),
)
_MACOS_MELT_CANDIDATES: tuple[Path, ...] = (
    Path("/Applications/kdenlive.app/Contents/MacOS/melt"),
    Path("/Applications/Kdenlive.app/Contents/MacOS/melt"),
)

# Reverse mapping when importing Kdenlive-edited MLT files without vault:* properties
_MLT_SERVICE_TO_EFFECT_TYPE: dict[str, str] = {
    "frei0r.glow": "golden_hour_glow",
    "avfilter.colorbalance": "golden_hour_glow",
    "avfilter.hue": "rainbow_psychedelic",
    "avfilter.rgbashift": "rainbow_psychedelic",
    "frei0r.oldfilm": "strobe_vhs_70s",
    "avfilter.noise": "strobe_vhs_70s",
    "brightness": "strobe_vhs_70s",
}


# ---------------------------------------------------------------------------
# macOS Kdenlive / `melt` detection
# ---------------------------------------------------------------------------

def detect_kdenlive_melt() -> dict[str, Any]:
    """Detect macOS Kdenlive bundled `melt` binary with fallback to `shutil.which('melt')`."""
    kdenlive_app: str | None = None
    for app_cand in _MACOS_KDENLIVE_APP_CANDIDATES:
        if app_cand.exists():
            kdenlive_app = str(app_cand)
            break

    for melt_cand in _MACOS_MELT_CANDIDATES:
        if melt_cand.exists() and melt_cand.is_file():
            return {
                "available": True,
                "melt_path": str(melt_cand),
                "kdenlive_app": kdenlive_app or str(melt_cand.parents[2]),
                "source": "kdenlive_app",
                "message": f"Kdenlive & `melt` gevonden in `{melt_cand}`.",
            }

    which_melt = shutil.which("melt")
    if which_melt:
        return {
            "available": True,
            "melt_path": which_melt,
            "kdenlive_app": kdenlive_app,
            "source": "path",
            "message": f"`melt` gevonden via PATH (`{which_melt}`)."
            + ("" if kdenlive_app else " Let op: Kdenlive.app staat nog niet in `/Applications`."),
        }

    return {
        "available": False,
        "melt_path": None,
        "kdenlive_app": kdenlive_app,
        "source": "missing",
        "message": (
            "Kdenlive / `melt` niet gevonden in `/Applications/kdenlive.app` of in PATH. "
            "Installeer Kdenlive voor macOS in `/Applications` (https://kdenlive.org/download/) "
            "om direct vanuit de app te openen en headless 480p/1080p renders te draaien. "
            "Je kunt wel alvast `.mlt`-bestanden genereren en downloaden."
        ),
    }


# ---------------------------------------------------------------------------
# Frame / MLT clock helpers
# ---------------------------------------------------------------------------

def seconds_to_frames(seconds: float, fps: float) -> int:
    eff_fps = max(1.0, float(fps or 24.0))
    return max(0, int(round(float(seconds or 0.0) * eff_fps)))


def frames_to_seconds(frames: int, fps: float) -> float:
    eff_fps = max(1.0, float(fps or 24.0))
    return round(max(0, int(frames)) / eff_fps, 4)


def frames_to_mlt_clock(frames: int, fps: float) -> str:
    """Convert non-negative integer frames to MLT clock string `HH:MM:SS.mmm`."""
    eff_fps = max(1.0, float(fps or 24.0))
    total_sec = max(0.0, int(frames) / eff_fps)
    hours = int(total_sec // 3600)
    rem = total_sec - hours * 3600
    minutes = int(rem // 60)
    secs = rem - minutes * 60
    return f"{hours:02d}:{minutes:02d}:{secs:06.3f}"


def seconds_to_mlt_clock(seconds: float, fps: float) -> str:
    return frames_to_mlt_clock(seconds_to_frames(seconds, fps), fps)


def parse_mlt_time_to_frames(raw_val: str | int | float | None, fps: float) -> int:
    """Parse MLT time value (`HH:MM:SS.mmm`, `HH:MM:SS:FF`, integer frames, or seconds) into integer frames."""
    eff_fps = max(1.0, float(fps or 24.0))
    if raw_val is None:
        return 0
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        if isinstance(raw_val, int):
            return max(0, int(raw_val))
        return max(0, int(round(float(raw_val) * eff_fps)))

    s = str(raw_val).strip()
    if not s:
        return 0

    # Pure integer -> MLT frame number
    if re.fullmatch(r"\d+", s):
        return max(0, int(s))

    # SMPTE HH:MM:SS:FF or HH:MM:SS;FF
    m_smpte = re.fullmatch(r"(\d+):(\d{1,2}):(\d{1,2})[:;](\d{1,3})", s)
    if m_smpte:
        hh, mm, ss, ff = (int(g) for g in m_smpte.groups())
        total_secs = hh * 3600 + mm * 60 + ss
        return max(0, int(round(total_secs * eff_fps)) + ff)

    # Clock HH:MM:SS.mmm or MM:SS.mmm
    m_clock = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{1,2}(?:[.,]\d+)?)", s)
    if m_clock:
        hh = int(m_clock.group(1) or 0)
        mm = int(m_clock.group(2) or 0)
        ss = float(m_clock.group(3).replace(",", "."))
        total_secs = hh * 3600.0 + mm * 60.0 + ss
        return max(0, int(round(total_secs * eff_fps)))

    # Float seconds fallback
    try:
        return max(0, int(round(float(s.replace(",", ".")) * eff_fps)))
    except ValueError:
        return 0


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    i = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + "  "
        for child in elem:
            _indent_xml(child, level + 1)
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = i
    if level and (not elem.tail or not elem.tail.strip()):
        elem.tail = i


def _add_prop(parent: ET.Element, name: str, value: Any) -> ET.Element:
    el = ET.SubElement(parent, "property", name=str(name))
    el.text = str(value)
    return el


def _fps_num_den(fps: float) -> tuple[int, int]:
    f = float(fps or 24.0)
    if abs(f - 23.976) < 0.01:
        return 24000, 1001
    if abs(f - 29.97) < 0.01:
        return 30000, 1001
    if abs(f - 59.94) < 0.01:
        return 60000, 1001
    return max(1, int(round(f))), 1


def _aspect_ratio(width: int, height: int) -> tuple[int, int]:
    w = max(1, int(width))
    h = max(1, int(height))
    g = math.gcd(w, h)
    return w // g, h // g


# ---------------------------------------------------------------------------
# ClipEffect -> MLT Filter translation
# ---------------------------------------------------------------------------

def _collect_local_beat_frames(
    seg: TimelineSegment,
    state: TimelineState,
    fx_start_f: int,
    fx_end_f: int,
    entry_in_f: int,
) -> list[int]:
    """Return sorted MLT source frame positions for musical beats falling inside `[fx_start_f, fx_end_f]`."""
    fps = state.fps
    seg_tl_start = float(seg.timeline_start)
    seg_tl_end = float(seg.timeline_end)
    speed = max(0.25, float(seg.speed or 1.0))

    beat_times = [b for b in (state.beats or []) if seg_tl_start - 0.02 <= b <= seg_tl_end + 0.02]
    if not beat_times:
        beat_step = 60.0 / max(40.0, float(state.bpm or 120.0))
        t = seg_tl_start
        while t <= seg_tl_end + 1e-4:
            beat_times.append(t)
            t += beat_step

    local_frames: list[int] = []
    for bt in beat_times:
        rel_tl = max(0.0, bt - seg_tl_start)
        src_f = entry_in_f + seconds_to_frames(rel_tl * speed, fps)
        if fx_start_f <= src_f <= fx_end_f:
            if not local_frames or src_f > local_frames[-1] + 1:
                local_frames.append(src_f)
    if not local_frames:
        local_frames.append(fx_start_f)
    return local_frames


def _build_brightness_strobe_keyframes(
    beat_frames: list[int],
    fx_start_f: int,
    fx_end_f: int,
    intensity: float,
    fps: float,
) -> str:
    """Build MLT keyframe animation string for beat-synchronized 70s strobe brightness pulses."""
    peak_lvl = round(1.0 + 0.85 * max(0.1, min(1.0, intensity)), 3)
    pulse_w = max(1, int(round(fps * 0.08)))  # ~2 frames at 24fps
    kf_map: dict[int, float] = {fx_start_f: 1.0, fx_end_f: 1.0}
    for bf in beat_frames:
        pre_f = max(fx_start_f, bf - 1)
        post_f = min(fx_end_f, bf + pulse_w)
        if pre_f < bf:
            kf_map.setdefault(pre_f, 1.0)
        kf_map[bf] = peak_lvl
        if post_f > bf:
            kf_map[post_f] = 1.0
    ordered = sorted(kf_map.items())
    return ";".join(f"{frames_to_mlt_clock(fr, fps)}={val:.3f}" for fr, val in ordered)


def _build_hue_cycle_keyframes(
    fx_start_f: int,
    fx_end_f: int,
    intensity: float,
    beat_sync: bool,
    beat_frames: list[int],
    fps: float,
) -> str:
    """Build MLT keyframe string animating `avfilter.hue` `av.h` (degrees) across clip or beats."""
    max_deg = round(120.0 + 240.0 * max(0.1, min(1.0, intensity)), 1)
    if beat_sync and len(beat_frames) >= 2:
        pts: list[tuple[int, float]] = []
        n = len(beat_frames)
        for i, bf in enumerate(beat_frames):
            deg = round((i / max(1, n - 1)) * max_deg, 1)
            pts.append((bf, deg))
        if pts[-1][0] < fx_end_f:
            pts.append((fx_end_f, max_deg))
        return ";".join(f"{frames_to_mlt_clock(fr, fps)}={val:.1f}" for fr, val in pts)

    mid_f = (fx_start_f + fx_end_f) // 2
    pts_lin = [(fx_start_f, 0.0)]
    if mid_f > fx_start_f and mid_f < fx_end_f:
        pts_lin.append((mid_f, round(max_deg * 0.5, 1)))
    if fx_end_f > fx_start_f:
        pts_lin.append((fx_end_f, max_deg))
    return ";".join(f"{frames_to_mlt_clock(fr, fps)}={val:.1f}" for fr, val in pts_lin)


def _extract_audio_rms_curve(
    audio_path: str,
    start_sec: float,
    duration_sec: float,
    step_sec: float = 0.1,
) -> list[dict[str, float]]:
    """Compute a normalized 0..10 RMS energy curve from an audio file via stdlib wave or ffmpeg PCM."""
    if not audio_path or not os.path.isfile(audio_path) or duration_sec <= 0.0:
        return []
    sample_rate = 8000
    pcm_bytes = b""
    ext = Path(audio_path).suffix.lower()

    if ext == ".wav":
        try:
            with wave.open(audio_path, "rb") as wf:
                sr = max(1, int(wf.getframerate()))
                nch = max(1, int(wf.getnchannels()))
                sw = int(wf.getsampwidth())
                if sw == 2:
                    total_f = int(wf.getnframes())
                    s_f = max(0, min(total_f, int(round(start_sec * sr))))
                    n_f = max(0, min(total_f - s_f, int(round(duration_sec * sr))))
                    if n_f > 0:
                        wf.setpos(s_f)
                        raw = wf.readframes(n_f)
                        samples = array.array("h")
                        samples.frombytes(raw)
                        if nch > 1:
                            mono = samples[0::nch]
                        else:
                            mono = samples
                        win = max(1, int(round(sr * step_sec)))
                        rms_vals: list[tuple[float, float]] = []
                        for off in range(0, len(mono), win):
                            chunk = mono[off : off + win]
                            if not chunk:
                                continue
                            sq = sum(int(v) * int(v) for v in chunk) / float(len(chunk))
                            t_abs = round(start_sec + (off / float(sr)), 3)
                            rms_vals.append((t_abs, math.sqrt(sq)))
                        if rms_vals:
                            peak = max((v for _, v in rms_vals), default=1.0) or 1.0
                            return [{"t": t, "v": round(10.0 * (v / peak), 3)} for t, v in rms_vals]
        except Exception:
            pass

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if Path(cand).exists():
                ffmpeg_bin = cand
                break
    if not ffmpeg_bin:
        return []

    try:
        proc = subprocess.run(
            [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel",
                "error",
                "-ss",
                f"{max(0.0, start_sec):.3f}",
                "-t",
                f"{max(0.2, duration_sec):.3f}",
                "-i",
                audio_path,
                "-ac",
                "1",
                "-ar",
                str(sample_rate),
                "-f",
                "s16le",
                "pipe:1",
            ],
            capture_output=True,
            timeout=15,
            check=False,
        )
        pcm_bytes = proc.stdout or b""
    except Exception:
        return []

    if len(pcm_bytes) < 4:
        return []
    even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:even_len])
    win = max(1, int(round(sample_rate * step_sec)))
    rms_vals = []
    for off in range(0, len(samples), win):
        chunk = samples[off : off + win]
        if not chunk:
            continue
        sq = sum(int(v) * int(v) for v in chunk) / float(len(chunk))
        t_abs = round(start_sec + (off / float(sample_rate)), 3)
        rms_vals.append((t_abs, math.sqrt(sq)))
    if not rms_vals:
        return []
    peak = max((v for _, v in rms_vals), default=1.0) or 1.0
    return [{"t": t, "v": round(10.0 * (v / peak), 3)} for t, v in rms_vals]


def _sample_energy_norm(curve: list[dict[str, float]], t_sec: float) -> float:
    """Sample a 0..10 energy curve at ``t_sec`` and return normalized intensity in 0.0..1.0."""
    if not curve:
        return 0.6
    best_v = float(curve[0].get("v", 5.0))
    best_dt = abs(float(curve[0].get("t", 0.0)) - t_sec)
    for pt in curve:
        dt = abs(float(pt.get("t", 0.0)) - t_sec)
        if dt < best_dt:
            best_dt = dt
            best_v = float(pt.get("v", 5.0))
    if best_v > 1.0:
        return max(0.0, min(1.0, best_v / 10.0))
    return max(0.0, min(1.0, best_v))


def compute_audio_reactive_keyframes(
    state: TimelineState,
    *,
    start_frame: int,
    end_frame: int,
    fps: float,
    threshold: float = 0.45,
    max_intensity: float = 0.80,
    base_value: float = 0.0,
    peak_scale: float = 1.0,
    integer_values: bool = False,
) -> str:
    """Generate a valid MLT frame-based keyframe string (`f=v;f2=v2;...`) driven by beats & audio RMS energy."""
    eff_fps = max(1.0, float(fps or state.fps or 25.0))
    s_f = max(0, int(start_frame))
    e_f = max(s_f + 1, int(end_frame))
    span_sec = max(0.2, (e_f - s_f + 1) / eff_fps)
    base_audio_t = float(state.audio_start_sec or 0.0)
    end_audio_t = base_audio_t + span_sec
    thr = max(0.0, min(0.95, float(threshold)))
    cap = max(0.05, min(1.0, float(max_intensity)))

    curve = list(state.energy_curve or [])
    if not curve and state.audio_path:
        curve = _extract_audio_rms_curve(state.audio_path, base_audio_t, span_sec, step_sec=0.1)

    beat_times = [
        float(b) for b in (state.beats or [])
        if base_audio_t - 0.02 <= float(b) <= end_audio_t + 0.02
    ]
    if not beat_times:
        beat_step = 60.0 / max(40.0, float(state.bpm or 120.0))
        t = base_audio_t
        while t <= end_audio_t + 1e-4:
            beat_times.append(round(t, 4))
            t += beat_step

    # Merge onset peaks from RMS curve when present
    if len(curve) >= 3:
        for i in range(1, len(curve) - 1):
            v_prev = float(curve[i - 1].get("v", 0.0))
            v_cur = float(curve[i].get("v", 0.0))
            v_next = float(curve[i + 1].get("v", 0.0))
            t_cur = float(curve[i].get("t", 0.0))
            if v_cur > v_prev and v_cur >= v_next and v_cur >= 5.5 and base_audio_t <= t_cur <= end_audio_t:
                if not any(abs(t_cur - bt) < 0.12 for bt in beat_times):
                    beat_times.append(round(t_cur, 4))
        beat_times.sort()

    decay_f = max(2, int(round(eff_fps * 0.14)))
    kf_map: dict[int, float] = {s_f: base_value, e_f: base_value}
    has_peak = False

    for b_idx, bt in enumerate(beat_times):
        rel_t = max(0.0, bt - base_audio_t)
        bf = min(e_f, s_f + seconds_to_frames(rel_t, eff_fps))
        if curve:
            e_norm = _sample_energy_norm(curve, bt)
        else:
            # Musical downbeat/upbeat emphasis pattern when no audio energy curve is present
            e_norm = (1.0, 0.58, 0.82, 0.52)[b_idx % 4]

        eff_thr = thr * 0.85
        if e_norm < eff_thr:
            continue

        norm_above = (e_norm - eff_thr) / max(0.15, 1.0 - eff_thr)
        peak_val = base_value + (peak_scale * cap * max(0.2, min(1.0, norm_above)))
        pre_f = max(s_f, bf - 1)
        post_f = min(e_f, bf + decay_f)
        if pre_f < bf:
            kf_map.setdefault(pre_f, base_value)
        prev_val = kf_map.get(bf, base_value)
        if peak_scale >= 0:
            kf_map[bf] = max(prev_val, peak_val)
        else:
            kf_map[bf] = min(prev_val, peak_val)
        if post_f > bf:
            kf_map.setdefault(post_f, base_value)
        has_peak = True

    # Guarantee at least one visible midpoint modulation even with very high threshold on short clips
    if not has_peak:
        mid_f = (s_f + e_f) // 2
        kf_map[mid_f] = base_value + (peak_scale * cap * 0.5)

    ordered = sorted(kf_map.items())
    if integer_values:
        return ";".join(f"{fr}={int(round(val))}" for fr, val in ordered)
    return ";".join(f"{fr}={val:.3f}" for fr, val in ordered)


def apply_scoped_effect_to_timeline(
    state: TimelineState,
    effect: ClipEffect,
    *,
    segment_indices: list[int] | None = None,
) -> int:
    """Apply a ClipEffect to ``state`` honoring its ``EffectScope``; returns count of affected targets."""
    scope = str(effect.scope or EffectScope.CLIP_OR_RANGE.value)
    if scope in (EffectScope.GLOBAL.value, EffectScope.AUDIO_REACTIVE.value):
        state.global_effects.append(ClipEffect.from_dict(effect))
        return 1

    if scope == EffectScope.SCENE.value:
        target_sc = str(effect.scene_label or "").strip()
        if not target_sc:
            return 0
        count = 0
        for seg in state.segments:
            if seg.is_gap_placeholder:
                continue
            seg_sc = str(seg.scene_label or seg.scene_target or "").strip()
            if seg_sc == target_sc:
                seg.effects.append(ClipEffect.from_dict(effect))
                count += 1
        return count

    # EffectScope.CLIP_OR_RANGE: either explicit segment indices OR timeline range [timeline_start, timeline_end]
    if segment_indices:
        count = 0
        for raw_i in segment_indices:
            i = int(raw_i)
            if 0 <= i < len(state.segments) and not state.segments[i].is_gap_placeholder:
                state.segments[i].effects.append(ClipEffect.from_dict(effect))
                count += 1
        return count

    if effect.timeline_start is not None and effect.timeline_end is not None and effect.timeline_end > effect.timeline_start:
        base_off = float(state.audio_start_sec or 0.0)
        rng_s = float(effect.timeline_start)
        rng_e = float(effect.timeline_end)
        count = 0
        for seg in state.segments:
            if seg.is_gap_placeholder:
                continue
            seg_s = max(0.0, float(seg.timeline_start) - base_off)
            seg_e = max(seg_s, float(seg.timeline_end) - base_off)
            ov_s = max(seg_s, rng_s)
            ov_e = min(seg_e, rng_e)
            if ov_e <= ov_s + 0.01:
                continue
            local_fx = ClipEffect.from_dict(effect)
            local_fx.start_offset = round(max(0.0, ov_s - seg_s), 4)
            local_fx.end_offset = round(max(local_fx.start_offset + 0.04, ov_e - seg_s), 4)
            seg.effects.append(local_fx)
            count += 1
        return count

    return 0


def _attach_track_effect_filters(
    parent_el: ET.Element,
    fx: ClipEffect,
    fx_idx: int,
    total_frames: int,
    state: TimelineState,
) -> None:
    """Attach a track-wide (`global` or `audio_reactive`) MLT `<filter>` group onto `playlist_video_v1`."""
    fps = state.fps
    end_f = max(1, int(total_frames) - 1)
    in_clk = frames_to_mlt_clock(0, fps)
    out_clk = frames_to_mlt_clock(end_f, fps)
    grp_id = f"track_v1_fx{fx_idx}"
    is_reactive = fx.scope == EffectScope.AUDIO_REACTIVE.value
    cap_inten = max(0.05, min(1.0, float(fx.max_intensity if fx.max_intensity is not None else fx.intensity)))
    thr = max(0.0, min(0.95, float(fx.threshold)))

    def _new_filter(sub_idx: int, mlt_service: str) -> ET.Element:
        flt = ET.SubElement(
            parent_el,
            "filter",
            id=f"filter_{grp_id}_{sub_idx}",
            **{"in": in_clk, "out": out_clk},
        )
        _add_prop(flt, "mlt_service", mlt_service)
        _add_prop(flt, "vault:effect_group", grp_id)
        _add_prop(flt, "vault:effect_type", fx.effect_type)
        _add_prop(flt, "vault:effect_scope", fx.scope)
        _add_prop(flt, "vault:intensity", f"{fx.intensity:.4f}")
        _add_prop(flt, "vault:max_intensity", f"{cap_inten:.4f}")
        _add_prop(flt, "vault:threshold", f"{thr:.4f}")
        _add_prop(flt, "vault:beat_sync", "1" if (fx.beat_sync or is_reactive) else "0")
        if fx.scene_label:
            _add_prop(flt, "vault:scene_label", fx.scene_label)
        return flt

    if fx.effect_type == "golden_hour_glow":
        flt_glow = _new_filter(0, "frei0r.glow")
        if is_reactive:
            kf_blur = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=round(0.05 * cap_inten, 3),
                peak_scale=0.75,
            )
            _add_prop(flt_glow, "0", kf_blur)
            _add_prop(flt_glow, "blur", kf_blur)
        else:
            blur_val = round(0.15 + 0.65 * cap_inten, 4)
            _add_prop(flt_glow, "0", f"{blur_val:.4f}")
            _add_prop(flt_glow, "blur", f"{blur_val:.4f}")

        flt_warm = _new_filter(1, "avfilter.colorbalance")
        _add_prop(flt_warm, "av.rh", f"{round(0.32 * cap_inten, 4):.4f}")
        _add_prop(flt_warm, "av.gh", f"{round(0.14 * cap_inten, 4):.4f}")
        _add_prop(flt_warm, "av.bh", f"{round(-0.22 * cap_inten, 4):.4f}")
        _add_prop(flt_warm, "av.rm", f"{round(0.18 * cap_inten, 4):.4f}")
        _add_prop(flt_warm, "av.bm", f"{round(-0.14 * cap_inten, 4):.4f}")

    elif fx.effect_type == "rainbow_psychedelic":
        flt_hue = _new_filter(0, "avfilter.hue")
        if is_reactive:
            kf_hue = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=0.0,
                peak_scale=300.0,
            )
            kf_sat = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=1.0,
                peak_scale=0.9,
            )
            _add_prop(flt_hue, "av.h", kf_hue)
            _add_prop(flt_hue, "av.s", kf_sat)
        else:
            _add_prop(flt_hue, "av.h", f"0=0.0;{end_f}={round(120.0 + 240.0 * cap_inten, 1):.1f}")
            _add_prop(flt_hue, "av.s", f"{round(1.0 + 0.9 * cap_inten, 4):.4f}")

        flt_rgb = _new_filter(1, "avfilter.rgbashift")
        if is_reactive:
            kf_pos = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=0.0,
                peak_scale=16.0,
                integer_values=True,
            )
            kf_neg = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=0.0,
                peak_scale=-16.0,
                integer_values=True,
            )
            _add_prop(flt_rgb, "av.rh", kf_pos)
            _add_prop(flt_rgb, "av.bh", kf_neg)
        else:
            shift_px = max(2, int(round(14.0 * cap_inten)))
            _add_prop(flt_rgb, "av.rh", str(shift_px))
            _add_prop(flt_rgb, "av.bh", str(-shift_px))
            _add_prop(flt_rgb, "av.gv", str(max(1, shift_px // 2)))

    elif fx.effect_type == "strobe_vhs_70s":
        flt_old = _new_filter(0, "frei0r.oldfilm")
        _add_prop(flt_old, "delta", str(max(4, int(round(22 * cap_inten)))))
        _add_prop(flt_old, "every", str(max(2, int(round(18 - 12 * cap_inten)))))
        _add_prop(flt_old, "brightnessdelta_up", str(max(5, int(round(35 * cap_inten)))))
        _add_prop(flt_old, "brightnessdelta_down", str(max(5, int(round(30 * cap_inten)))))
        _add_prop(flt_old, "unevendevelop_up", str(max(4, int(round(25 * cap_inten)))))

        flt_noise = _new_filter(1, "avfilter.noise")
        _add_prop(flt_noise, "av.alls", str(max(6, int(round(12 + 36 * cap_inten)))))
        _add_prop(flt_noise, "av.allf", "t+u")

        flt_strobe = _new_filter(2, "brightness")
        if is_reactive or fx.beat_sync:
            kf_lvl = compute_audio_reactive_keyframes(
                state,
                start_frame=0,
                end_frame=end_f,
                fps=fps,
                threshold=thr,
                max_intensity=cap_inten,
                base_value=1.0,
                peak_scale=0.85,
            )
            _add_prop(flt_strobe, "level", kf_lvl)
        else:
            _add_prop(flt_strobe, "level", f"{round(1.0 + 0.25 * cap_inten, 3):.3f}")

    else:
        svc = str(fx.params.get("mlt_service") or fx.effect_type or "brightness").strip()
        flt_custom = _new_filter(0, svc)
        for pk, pv in (fx.params or {}).items():
            if pk == "mlt_service" or str(pk).startswith("vault:"):
                continue
            _add_prop(flt_custom, str(pk), pv)


def _attach_clip_effect_filters(
    entry_el: ET.Element,
    seg: TimelineSegment,
    fx: ClipEffect,
    fx_idx: int,
    entry_in_f: int,
    entry_out_f: int,
    state: TimelineState,
) -> None:
    """Translate a single ClipEffect into one or more real MLT/Frei0r/FFmpeg `<filter>` elements on `<entry>`."""
    fps = state.fps
    speed = max(0.25, float(seg.speed or 1.0))
    fx_start_f = min(entry_out_f, entry_in_f + seconds_to_frames(fx.start_offset * speed, fps))
    if fx.end_offset is not None and fx.end_offset > fx.start_offset:
        fx_end_f = min(entry_out_f, max(fx_start_f, entry_in_f + seconds_to_frames(fx.end_offset * speed, fps) - 1))
    else:
        fx_end_f = entry_out_f

    in_clk = frames_to_mlt_clock(fx_start_f, fps)
    out_clk = frames_to_mlt_clock(fx_end_f, fps)
    grp_id = f"{seg.segment_id}_fx{fx_idx}"
    inten = max(0.05, min(1.0, float(fx.intensity)))
    cap_inten = max(0.05, min(1.0, float(fx.max_intensity if fx.max_intensity is not None else inten)))
    beat_frames = _collect_local_beat_frames(seg, state, fx_start_f, fx_end_f, entry_in_f)

    def _new_filter(sub_idx: int, mlt_service: str) -> ET.Element:
        flt = ET.SubElement(
            entry_el,
            "filter",
            id=f"filter_{grp_id}_{sub_idx}",
            **{"in": in_clk, "out": out_clk},
        )
        _add_prop(flt, "mlt_service", mlt_service)
        _add_prop(flt, "vault:effect_group", grp_id)
        _add_prop(flt, "vault:effect_type", fx.effect_type)
        _add_prop(flt, "vault:effect_scope", fx.scope or EffectScope.CLIP_OR_RANGE.value)
        _add_prop(flt, "vault:intensity", f"{inten:.4f}")
        _add_prop(flt, "vault:max_intensity", f"{cap_inten:.4f}")
        _add_prop(flt, "vault:threshold", f"{fx.threshold:.4f}")
        _add_prop(flt, "vault:start_offset", f"{fx.start_offset:.4f}")
        if fx.end_offset is not None:
            _add_prop(flt, "vault:end_offset", f"{fx.end_offset:.4f}")
        if fx.scene_label:
            _add_prop(flt, "vault:scene_label", fx.scene_label)
        if fx.timeline_start is not None:
            _add_prop(flt, "vault:timeline_start", f"{fx.timeline_start:.4f}")
        if fx.timeline_end is not None:
            _add_prop(flt, "vault:timeline_end", f"{fx.timeline_end:.4f}")
        _add_prop(flt, "vault:beat_sync", "1" if fx.beat_sync else "0")
        return flt

    if fx.effect_type == "golden_hour_glow":
        # 1. Frei0r Glow (soft golden halation/bloom)
        blur_val = round(0.15 + 0.65 * inten, 4)
        flt_glow = _new_filter(0, "frei0r.glow")
        if fx.beat_sync and len(beat_frames) >= 2:
            lo = round(blur_val * 0.55, 4)
            kf_blur = ";".join(
                f"{frames_to_mlt_clock(bf, fps)}={blur_val if i % 2 == 0 else lo:.4f}"
                for i, bf in enumerate(beat_frames)
            )
            _add_prop(flt_glow, "0", kf_blur)
            _add_prop(flt_glow, "blur", kf_blur)
        else:
            _add_prop(flt_glow, "0", f"{blur_val:.4f}")
            _add_prop(flt_glow, "blur", f"{blur_val:.4f}")

        # 2. FFmpeg Color Balance (warm golden highlights & midtones)
        flt_warm = _new_filter(1, "avfilter.colorbalance")
        _add_prop(flt_warm, "av.rh", f"{round(0.32 * inten, 4):.4f}")
        _add_prop(flt_warm, "av.gh", f"{round(0.14 * inten, 4):.4f}")
        _add_prop(flt_warm, "av.bh", f"{round(-0.22 * inten, 4):.4f}")
        _add_prop(flt_warm, "av.rm", f"{round(0.18 * inten, 4):.4f}")
        _add_prop(flt_warm, "av.bm", f"{round(-0.14 * inten, 4):.4f}")

    elif fx.effect_type == "rainbow_psychedelic":
        # 1. FFmpeg Hue rotation + saturation boost (keyframed)
        flt_hue = _new_filter(0, "avfilter.hue")
        hue_kf = _build_hue_cycle_keyframes(fx_start_f, fx_end_f, inten, fx.beat_sync, beat_frames, fps)
        _add_prop(flt_hue, "av.h", hue_kf)
        _add_prop(flt_hue, "av.s", f"{round(1.0 + 0.9 * inten, 4):.4f}")

        # 2. FFmpeg RGBA Shift (chromatic split)
        shift_px = max(2, int(round(14.0 * inten)))
        flt_rgb = _new_filter(1, "avfilter.rgbashift")
        _add_prop(flt_rgb, "av.rh", str(shift_px))
        _add_prop(flt_rgb, "av.bh", str(-shift_px))
        _add_prop(flt_rgb, "av.gv", str(max(1, shift_px // 2)))

    elif fx.effect_type == "strobe_vhs_70s":
        # 1. Frei0r Oldfilm (70s analog flicker & dust)
        flt_old = _new_filter(0, "frei0r.oldfilm")
        _add_prop(flt_old, "delta", str(max(4, int(round(22 * inten)))))
        _add_prop(flt_old, "every", str(max(2, int(round(18 - 12 * inten)))))
        _add_prop(flt_old, "brightnessdelta_up", str(max(5, int(round(35 * inten)))))
        _add_prop(flt_old, "brightnessdelta_down", str(max(5, int(round(30 * inten)))))
        _add_prop(flt_old, "unevendevelop_up", str(max(4, int(round(25 * inten)))))

        # 2. FFmpeg Noise (analog VHS / 35mm grain)
        flt_noise = _new_filter(1, "avfilter.noise")
        _add_prop(flt_noise, "av.alls", str(max(6, int(round(12 + 36 * inten)))))
        _add_prop(flt_noise, "av.allf", "t+u")

        # 3. Beat-synchronized strobe brightness keyframes
        flt_strobe = _new_filter(2, "brightness")
        if fx.beat_sync:
            lvl_kf = _build_brightness_strobe_keyframes(beat_frames, fx_start_f, fx_end_f, inten, fps)
            _add_prop(flt_strobe, "level", lvl_kf)
        else:
            _add_prop(flt_strobe, "level", f"{round(1.0 + 0.25 * inten, 3):.3f}")

    else:
        # Custom or Kdenlive-imported MLT filter preserved losslessly
        svc = str(fx.params.get("mlt_service") or fx.effect_type or "brightness").strip()
        flt_custom = _new_filter(0, svc)
        for pk, pv in (fx.params or {}).items():
            if pk == "mlt_service" or str(pk).startswith("vault:"):
                continue
            _add_prop(flt_custom, str(pk), pv)


# ---------------------------------------------------------------------------
# Export TimelineState -> Kdenlive MLT XML
# ---------------------------------------------------------------------------

def _to_absolute_resource_path(source_path: str, vault_dir: Path | None = None) -> str:
    """Resolve any relative or tilde media path to a guaranteed absolute path for MLT/Kdenlive."""
    raw = str(source_path or "").strip()
    if not raw:
        return ""
    expanded = os.path.expanduser(raw)
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    base_dir = (
        Path(vault_dir).expanduser().resolve()
        if vault_dir is not None
        else config.VAULT_DIR.expanduser().resolve()
    )
    return os.path.abspath(str(base_dir / expanded.lstrip("/")))


def _probe_av_stream_indices(abs_path: str) -> tuple[str, str]:
    """Return (video_index, audio_index) for an existing media file via ffprobe, keeping streams intact."""
    default_v, default_a = "0", "1"
    if not abs_path or not os.path.isfile(abs_path):
        return default_v, default_a
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        for cand in ("/opt/homebrew/bin/ffprobe", "/usr/local/bin/ffprobe"):
            if Path(cand).exists():
                ffprobe = cand
                break
    if not ffprobe:
        return default_v, default_a
    try:
        out = subprocess.check_output(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=index,codec_type",
                "-of",
                "json",
                abs_path,
            ],
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        streams = (json.loads(out.decode("utf-8")) or {}).get("streams") or []
        v_idx: str | None = None
        a_idx: str | None = None
        for st_info in streams:
            ctype = str(st_info.get("codec_type") or "").lower()
            idx_val = st_info.get("index")
            if idx_val is None:
                continue
            if ctype == "video" and v_idx is None:
                v_idx = str(int(idx_val))
            elif ctype == "audio" and a_idx is None:
                a_idx = str(int(idx_val))
        return (v_idx if v_idx is not None else default_v), (a_idx if a_idx is not None else "-1")
    except Exception:
        return default_v, default_a


def export_timeline_to_mlt(
    timeline_or_state: TimelineState | dict[str, Any],
    output_path: Path | str,
    *,
    include_overlays: bool = True,
    extra_overlays: list[OverlaySegment | dict[str, Any]] | None = None,
    track: dict[str, Any] | None = None,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    vault_dir: Path | None = None,
    project_name: str | None = None,
    take_key: str | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: float | None = None,
) -> Path:
    """Export a non-destructive TimelineState to a valid Kdenlive/melt `.mlt` XML document."""
    state = ensure_timeline_state(
        timeline_or_state,
        track=track,
        assets_by_id=assets_by_id,
        vault_dir=vault_dir,
        project_name=project_name or "AI_Music_Video_01",
        take_key=take_key or "A",
        width=width or 1920,
        height=height or 1080,
        fps=fps,
    )
    if project_name:
        state.project_name = str(project_name)
    if take_key:
        state.take_key = str(take_key)
    if width:
        state.width = int(width)
    if height:
        state.height = int(height)
    if fps:
        state.fps = float(fps)

    if extra_overlays:
        for raw_ov in extra_overlays:
            ov_obj = OverlaySegment.from_dict(raw_ov)
            if not any(existing.overlay_id == ov_obj.overlay_id for existing in state.overlays):
                state.overlays.append(ov_obj)

    valid_segments = [s for s in state.segments if not s.is_gap_placeholder and s.source_path]
    if not valid_segments:
        raise ValueError("Kan geen lege tijdlijn (zonder bronpaden) naar Kdenlive MLT-XML exporteren.")

    eff_fps = state.fps
    fps_num, fps_den = _fps_num_den(eff_fps)
    dar_num, dar_den = _aspect_ratio(state.width, state.height)

    root = ET.Element(
        "mlt",
        LC_NUMERIC="C",
        version=MLT_VERSION,
        root="/",
        title=state.project_name,
        producer="main_bin",
    )

    ET.SubElement(
        root,
        "profile",
        description=f"Custom {state.width}x{state.height} {eff_fps:g}fps",
        width=str(state.width),
        height=str(state.height),
        progressive="1",
        sample_aspect_num="1",
        sample_aspect_den="1",
        display_aspect_num=str(dar_num),
        display_aspect_den=str(dar_den),
        frame_rate_num=str(fps_num),
        frame_rate_den=str(fps_den),
        colorspace="709",
    )

    # Pre-compute max required source duration per (abs_path, role) so producer length never truncates entries
    max_dur_by_key: dict[tuple[str, str], float] = {}
    for seg in valid_segments:
        abs_s = _to_absolute_resource_path(seg.source_path, vault_dir=vault_dir)
        req_d = max(float(seg.source_duration or 0.0), float(seg.out_point or 0.0), float(seg.duration_sec or 0.0))
        k = (abs_s, "v")
        max_dur_by_key[k] = max(max_dur_by_key.get(k, 0.0), req_d)

    active_overlays = [o for o in state.overlays if o.source_path] if include_overlays else []
    for ov in active_overlays:
        abs_o = _to_absolute_resource_path(ov.source_path, vault_dir=vault_dir)
        req_d = max(float(ov.source_duration or 0.0), float(ov.out_point or 0.0), float(ov.duration_sec or 0.0))
        k = (abs_o, "ov")
        max_dur_by_key[k] = max(max_dur_by_key.get(k, 0.0), req_d)

    # 1. Register unique full-length <producer> elements for every original media file
    producer_id_by_key: dict[tuple[str, str], str] = {}
    ordered_producer_ids: list[str] = []
    prod_counter = 0

    def _register_media_producer(
        *,
        source_path: str,
        file_id: str,
        filename: str,
        media_type: str,
        source_duration: float,
        is_plot_clip: bool = False,
        story_order: int = 999,
        role: str = "video",
    ) -> str:
        nonlocal prod_counter
        norm_path = _to_absolute_resource_path(source_path, vault_dir=vault_dir)
        key = (norm_path, role)
        if key in producer_id_by_key:
            return producer_id_by_key[key]

        pid = f"producer_{role}_{prod_counter}"
        prod_counter += 1
        producer_id_by_key[key] = pid
        ordered_producer_ids.append(pid)

        is_still = media_type in _STILL_MEDIA_TYPES
        min_needed = max_dur_by_key.get(key, 0.0)
        full_dur = (
            max(10.0, float(source_duration or 0.0), min_needed)
            if is_still
            else max(0.08, float(source_duration or 0.0), min_needed, 1.0)
        )
        total_frames = max(1, seconds_to_frames(full_dur, eff_fps))
        out_frame_incl = max(0, total_frames - 1)

        p_el = ET.SubElement(
            root,
            "producer",
            id=pid,
            **{"in": frames_to_mlt_clock(0, eff_fps), "out": frames_to_mlt_clock(out_frame_incl, eff_fps)},
        )
        _add_prop(p_el, "length", str(total_frames))
        _add_prop(p_el, "eof", "pause")
        _add_prop(p_el, "resource", norm_path)
        if role == "audio":
            _add_prop(p_el, "mlt_service", "avformat")
            _add_prop(p_el, "audio_index", "0")
            _add_prop(p_el, "video_index", "-1")
            _add_prop(p_el, "vault:role", "master_audio")
            _add_prop(p_el, "vault:audio_duration", f"{full_dur:.4f}")
        elif is_still:
            _add_prop(p_el, "mlt_service", "qimage")
            _add_prop(p_el, "ttl", "25")
            _add_prop(p_el, "aspect_ratio", "1")
            _add_prop(p_el, "kdenlive:clipname", filename or Path(norm_path).name)
        else:
            v_idx, a_idx = _probe_av_stream_indices(norm_path)
            _add_prop(p_el, "mlt_service", "avformat")
            _add_prop(p_el, "video_index", v_idx)
            _add_prop(p_el, "audio_index", a_idx)
            _add_prop(p_el, "kdenlive:clipname", filename or Path(norm_path).name)

        _add_prop(p_el, "vault:file_id", file_id)
        _add_prop(p_el, "vault:filename", filename or Path(norm_path).name)
        _add_prop(p_el, "vault:media_type", media_type)
        _add_prop(p_el, "vault:source_duration", f"{full_dur:.4f}")
        _add_prop(p_el, "vault:is_plot_clip", "1" if is_plot_clip else "0")
        _add_prop(p_el, "vault:story_order", str(int(story_order)))
        return pid

    seg_producer_ids: list[str] = []
    for seg in valid_segments:
        pid = _register_media_producer(
            source_path=seg.source_path,
            file_id=seg.file_id,
            filename=seg.filename,
            media_type=seg.media_type,
            source_duration=seg.source_duration,
            is_plot_clip=seg.is_plot_clip,
            story_order=seg.story_order,
            role="v",
        )
        seg_producer_ids.append(pid)

    ov_producer_ids: list[str] = []
    for ov in active_overlays:
        ov_pid = _register_media_producer(
            source_path=ov.source_path,
            file_id=ov.file_id,
            filename=ov.filename,
            media_type=ov.media_type,
            source_duration=max(ov.source_duration, ov.out_point, ov.duration_sec),
            is_plot_clip=False,
            story_order=999,
            role="ov",
        )
        ov_producer_ids.append(ov_pid)

    audio_pid: str | None = None
    if state.audio_path:
        audio_full_dur = max(
            float(state.audio_duration or 0.0),
            float(state.audio_end_sec or 0.0),
            state.total_duration_sec + float(state.audio_start_sec or 0.0),
            1.0,
        )
        audio_pid = _register_media_producer(
            source_path=state.audio_path,
            file_id=state.track_id or "master_audio",
            filename=state.audio_filename or Path(state.audio_path).name,
            media_type="audio",
            source_duration=audio_full_dur,
            role="audio",
        )

    # 2. Project Bin playlist (`main_bin`) so Kdenlive displays all full source clips
    main_bin = ET.SubElement(root, "playlist", id="main_bin")
    _add_prop(main_bin, "kdenlive:docproperties.version", "1.1")
    _add_prop(main_bin, "kdenlive:docproperties.decimalPoint", ".")
    _add_prop(main_bin, "xml_retain", "1")
    _add_prop(main_bin, "vault:project_name", state.project_name)
    _add_prop(main_bin, "vault:take_key", state.take_key)
    _add_prop(main_bin, "vault:track_id", state.track_id)
    _add_prop(main_bin, "vault:bpm", f"{state.bpm:.2f}")
    _add_prop(main_bin, "vault:strict_story_lock", "1" if state.strict_story_lock else "0")
    _add_prop(main_bin, "vault:audio_start_sec", f"{state.audio_start_sec:.4f}")
    _add_prop(main_bin, "vault:audio_end_sec", f"{state.audio_end_sec:.4f}")
    if state.beats:
        _add_prop(main_bin, "vault:beats_json", json.dumps(state.beats))
    for pid in ordered_producer_ids:
        ET.SubElement(main_bin, "entry", producer=pid)

    # 3. Video Track V1 (`playlist_video_v1`) with non-destructive in/out & ClipEffect filters
    pl_v1 = ET.SubElement(root, "playlist", id="playlist_video_v1")
    _add_prop(pl_v1, "kdenlive:track_name", "V1 Montage")
    total_v1_frames = 0
    for seg_i, (seg, pid) in enumerate(zip(valid_segments, seg_producer_ids)):
        in_f = seconds_to_frames(seg.in_point, eff_fps)
        # Preserve exact non-destructive source span [in_point, out_point)
        out_exclusive_f = seconds_to_frames(seg.out_point, eff_fps)
        if out_exclusive_f <= in_f:
            out_exclusive_f = in_f + max(1, seconds_to_frames(seg.duration_sec * seg.speed, eff_fps))
        out_incl_f = max(in_f, out_exclusive_f - 1)
        seg_frames = max(1, out_incl_f - in_f + 1)
        total_v1_frames += seg_frames

        entry_el = ET.SubElement(
            pl_v1,
            "entry",
            producer=pid,
            **{"in": frames_to_mlt_clock(in_f, eff_fps), "out": frames_to_mlt_clock(out_incl_f, eff_fps)},
        )
        _add_prop(entry_el, "vault:segment_id", seg.segment_id or f"seg_{seg_i:03d}")
        _add_prop(entry_el, "vault:file_id", seg.file_id)
        _add_prop(entry_el, "vault:is_plot_clip", "1" if seg.is_plot_clip else "0")
        _add_prop(entry_el, "vault:story_order", str(int(seg.story_order)))
        _add_prop(entry_el, "vault:section_name", seg.section_name or "Main")
        if seg.scene_label or seg.scene_target:
            _add_prop(entry_el, "vault:scene_label", seg.scene_label or seg.scene_target)
        _add_prop(entry_el, "vault:speed", f"{seg.speed:.4f}")
        _add_prop(entry_el, "vault:still_motion", seg.still_motion or "static_breath")
        _add_prop(entry_el, "vault:transition_in", seg.transition_in or "cut")
        _add_prop(entry_el, "vault:transition_dur", f"{seg.transition_dur:.4f}")

        # Collect per-entry effects plus any scene/range-scoped global_effects matching this segment
        seg_fx_list = list(seg.effects)
        seg_sc_lbl = str(seg.scene_label or seg.scene_target or "").strip()
        for g_fx in state.global_effects:
            if g_fx.scope == EffectScope.SCENE.value and g_fx.scene_label and g_fx.scene_label == seg_sc_lbl:
                seg_fx_list.append(g_fx)

        for fx_i, fx in enumerate(seg_fx_list):
            _attach_clip_effect_filters(entry_el, seg, fx, fx_i, in_f, out_incl_f, state)

    total_v1_frames = max(1, total_v1_frames)
    total_out_incl_f = max(0, total_v1_frames - 1)
    total_out_clk = frames_to_mlt_clock(total_out_incl_f, eff_fps)

    # Track-wide filters on V1 (`global` and `audio_reactive` scopes)
    track_fx_idx = 0
    for g_fx in state.global_effects:
        if g_fx.scope in (EffectScope.GLOBAL.value, EffectScope.AUDIO_REACTIVE.value):
            _attach_track_effect_filters(pl_v1, g_fx, track_fx_idx, total_v1_frames, state)
            track_fx_idx += 1

    # 4. Black background track (ALWAYS track index 0 at the bottom of <multitrack>)
    black_prod = ET.SubElement(
        root,
        "producer",
        id="black_track",
        **{"in": frames_to_mlt_clock(0, eff_fps), "out": total_out_clk},
    )
    _add_prop(black_prod, "length", str(total_v1_frames))
    _add_prop(black_prod, "eof", "pause")
    _add_prop(black_prod, "resource", "black")
    _add_prop(black_prod, "mlt_service", "color")
    _add_prop(black_prod, "mlt_image_format", "rgba")

    # 5. Audio Track A1 (`playlist_audio_a1`)
    pl_a1 = ET.SubElement(root, "playlist", id="playlist_audio_a1")
    _add_prop(pl_a1, "kdenlive:audio_track", "1")
    _add_prop(pl_a1, "kdenlive:track_name", "A1 Muziek")
    if audio_pid is not None:
        a_in_f = seconds_to_frames(state.audio_start_sec, eff_fps)
        a_out_incl_f = a_in_f + total_v1_frames - 1
        ET.SubElement(
            pl_a1,
            "entry",
            producer=audio_pid,
            **{"in": frames_to_mlt_clock(a_in_f, eff_fps), "out": frames_to_mlt_clock(a_out_incl_f, eff_fps)},
        )

    # 6. Optional Overlay Track V2 (`playlist_overlay_v2`) for transparent HyperFrames overlays / V3 flashes
    has_overlay_track = bool(active_overlays)
    if has_overlay_track:
        pl_ov = ET.SubElement(root, "playlist", id="playlist_overlay_v2")
        _add_prop(pl_ov, "kdenlive:track_name", "V2 Overlays")
        base_tl_offset = float(state.audio_start_sec or 0.0)
        sorted_ov = sorted(
            zip(active_overlays, ov_producer_ids),
            key=lambda pair: float(pair[0].timeline_start),
        )
        ov_cursor_f = 0
        for ov, ov_pid in sorted_ov:
            rel_start = max(0.0, float(ov.timeline_start) - base_tl_offset)
            target_start_f = seconds_to_frames(rel_start, eff_fps)
            if target_start_f > ov_cursor_f:
                gap_f = target_start_f - ov_cursor_f
                ET.SubElement(pl_ov, "blank", length=frames_to_mlt_clock(gap_f, eff_fps))
                ov_cursor_f = target_start_f

            ov_in_f = seconds_to_frames(ov.in_point, eff_fps)
            ov_dur_f = max(1, seconds_to_frames(ov.duration_sec, eff_fps))
            ov_out_incl_f = ov_in_f + ov_dur_f - 1
            ov_entry = ET.SubElement(
                pl_ov,
                "entry",
                producer=ov_pid,
                **{"in": frames_to_mlt_clock(ov_in_f, eff_fps), "out": frames_to_mlt_clock(ov_out_incl_f, eff_fps)},
            )
            _add_prop(ov_entry, "vault:overlay_id", ov.overlay_id)
            _add_prop(ov_entry, "vault:file_id", ov.file_id)
            _add_prop(ov_entry, "vault:kind", ov.kind or "overlay")
            _add_prop(ov_entry, "vault:opacity", f"{ov.opacity:.4f}")
            _add_prop(ov_entry, "vault:blend_mode", ov.blend_mode or "over")
            if ov.opacity < 0.995:
                ov_flt = ET.SubElement(
                    ov_entry,
                    "filter",
                    id=f"filter_ov_op_{ov.overlay_id}",
                    **{"in": frames_to_mlt_clock(ov_in_f, eff_fps), "out": frames_to_mlt_clock(ov_out_incl_f, eff_fps)},
                )
                _add_prop(ov_flt, "mlt_service", "brightness")
                _add_prop(ov_flt, "alpha", f"{ov.opacity:.4f}")
            ov_cursor_f += ov_dur_f

    # 7. Main Tractor combining Black (track 0) + A1 (track 1) + V1 (track 2) (+ V2 Overlays track 3)
    tractor = ET.SubElement(
        root,
        "tractor",
        id="main_tractor",
        **{"in": frames_to_mlt_clock(0, eff_fps), "out": total_out_clk},
    )
    _add_prop(tractor, "kdenlive:projectTractor", "1")
    multitrack = ET.SubElement(tractor, "multitrack")
    ET.SubElement(multitrack, "track", producer="black_track")
    ET.SubElement(multitrack, "track", hide="video", producer="playlist_audio_a1")
    ET.SubElement(multitrack, "track", hide="audio", producer="playlist_video_v1")
    if has_overlay_track:
        ET.SubElement(multitrack, "track", hide="audio", producer="playlist_overlay_v2")

    # Audio mix transition: A1 (track 1) -> base (track 0)
    tr_mix = ET.SubElement(tractor, "transition", id="transition_mix_audio")
    _add_prop(tr_mix, "a_track", "0")
    _add_prop(tr_mix, "b_track", "1")
    _add_prop(tr_mix, "mlt_service", "mix")
    _add_prop(tr_mix, "always_active", "1")
    _add_prop(tr_mix, "sum", "1")

    # V1 composite over black_track using headless-safe frei0r.cairoblend (no Qt GUI required)
    tr_v1 = ET.SubElement(tractor, "transition", id="transition_comp_v1")
    _add_prop(tr_v1, "a_track", "0")
    _add_prop(tr_v1, "b_track", "2")
    _add_prop(tr_v1, "mlt_service", "frei0r.cairoblend")
    _add_prop(tr_v1, "always_active", "1")
    _add_prop(tr_v1, "disable", "0")

    # V2 Overlay composite over V1 (supports alpha transparency)
    if has_overlay_track:
        tr_v2 = ET.SubElement(tractor, "transition", id="transition_comp_v2")
        _add_prop(tr_v2, "a_track", "2")
        _add_prop(tr_v2, "b_track", "3")
        _add_prop(tr_v2, "mlt_service", "frei0r.cairoblend")
        _add_prop(tr_v2, "always_active", "1")
        _add_prop(tr_v2, "disable", "0")

    _indent_xml(root)
    xml_text = '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(root, encoding="unicode") + "\n"

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml_text, encoding="utf-8")
    return out


# ---------------------------------------------------------------------------
# Bidirectional Import: Kdenlive `.mlt` XML -> TimelineState
# ---------------------------------------------------------------------------

def _elem_props(el: ET.Element) -> dict[str, str]:
    return {
        str(p.get("name") or ""): (p.text or "").strip()
        for p in el.findall("property")
        if p.get("name")
    }


def _infer_intensity_from_mlt_filter(svc: str, props: dict[str, str]) -> float:
    """Infer normalized 0.0..1.0 intensity from native Kdenlive/MLT filter params if vault:intensity is absent."""
    if "vault:intensity" in props:
        try:
            return max(0.0, min(1.0, float(props["vault:intensity"])))
        except ValueError:
            pass
    if svc == "frei0r.glow":
        raw = props.get("0") or props.get("blur") or "0.45"
        first_val = raw.split(";")[0].split("=")[-1]
        try:
            return round(max(0.05, min(1.0, (float(first_val) - 0.15) / 0.65)), 4)
        except ValueError:
            return 0.65
    if svc == "avfilter.hue":
        raw = props.get("av.s") or "1.5"
        try:
            return round(max(0.05, min(1.0, (float(raw) - 1.0) / 0.9)), 4)
        except ValueError:
            return 0.70
    if svc == "avfilter.noise":
        raw = props.get("av.alls") or "35"
        try:
            return round(max(0.05, min(1.0, (float(raw) - 12.0) / 36.0)), 4)
        except ValueError:
            return 0.70
    return 0.65


def _parse_entry_filters(
    entry_el: ET.Element,
    entry_in_f: int,
    entry_out_f: int,
    fps: float,
    speed: float = 1.0,
) -> list[ClipEffect]:
    """Parse MLT `<filter>` children of an `<entry>` back into deduplicated `ClipEffect` objects."""
    grouped: dict[str, ClipEffect] = {}
    ungrouped: list[ClipEffect] = []
    eff_speed = max(0.25, float(speed or 1.0))

    for flt in entry_el.findall("filter"):
        props = _elem_props(flt)
        svc = props.get("mlt_service") or props.get("kdenlive_id") or ""
        if not svc:
            continue
        # Skip internal Kdenlive utility filters that aren't visual director effects
        if svc in ("volume", "panner", "audiolevel", "avfilter.avf_showvolume"):
            continue

        grp = props.get("vault:effect_group") or ""
        fx_type = props.get("vault:effect_type") or _MLT_SERVICE_TO_EFFECT_TYPE.get(svc, svc)
        inten = _infer_intensity_from_mlt_filter(svc, props)

        flt_in_attr = flt.get("in")
        flt_out_attr = flt.get("out")
        if "vault:start_offset" in props:
            try:
                start_off = max(0.0, float(props["vault:start_offset"]))
            except ValueError:
                start_off = 0.0
        elif flt_in_attr is not None:
            f_in = parse_mlt_time_to_frames(flt_in_attr, fps)
            start_off = round(max(0.0, frames_to_seconds(max(0, f_in - entry_in_f), fps) / eff_speed), 4)
        else:
            start_off = 0.0

        end_off: float | None = None
        if "vault:end_offset" in props and props["vault:end_offset"]:
            try:
                end_off = float(props["vault:end_offset"])
            except ValueError:
                end_off = None
        elif flt_out_attr is not None:
            f_out = parse_mlt_time_to_frames(flt_out_attr, fps)
            if f_out < entry_out_f:
                end_off = round(max(start_off + 0.04, frames_to_seconds(max(1, f_out - entry_in_f + 1), fps) / eff_speed), 4)

        if "vault:beat_sync" in props:
            beat_sync = props["vault:beat_sync"] in ("1", "true", "True")
        else:
            # Detect keyframe animations (`;` in MLT params) as beat/animated sync
            beat_sync = any(";" in v for k, v in props.items() if not k.startswith("vault:"))

        raw_params = {
            k: v for k, v in props.items() if not k.startswith("vault:")
        }
        raw_params["mlt_service"] = svc

        fx_scope = props.get("vault:effect_scope") or EffectScope.CLIP_OR_RANGE.value
        fx_scene = props.get("vault:scene_label") or ""
        try:
            fx_thr = float(props["vault:threshold"]) if "vault:threshold" in props else 0.45
        except ValueError:
            fx_thr = 0.45
        try:
            fx_max_i = float(props["vault:max_intensity"]) if "vault:max_intensity" in props else inten
        except ValueError:
            fx_max_i = inten
        try:
            fx_tl_s = float(props["vault:timeline_start"]) if props.get("vault:timeline_start") else None
        except ValueError:
            fx_tl_s = None
        try:
            fx_tl_e = float(props["vault:timeline_end"]) if props.get("vault:timeline_end") else None
        except ValueError:
            fx_tl_e = None

        if grp:
            if grp not in grouped:
                grouped[grp] = ClipEffect(
                    effect_type=fx_type,
                    intensity=inten,
                    start_offset=start_off,
                    end_offset=end_off,
                    beat_sync=beat_sync,
                    params=raw_params,
                    scope=fx_scope,
                    scene_label=fx_scene,
                    timeline_start=fx_tl_s,
                    timeline_end=fx_tl_e,
                    threshold=fx_thr,
                    max_intensity=fx_max_i,
                )
            else:
                # Merge additional filter service metadata into params without duplicating the logical ClipEffect
                grouped[grp].params.setdefault("sub_filters", []).append(raw_params)
        else:
            ungrouped.append(
                ClipEffect(
                    effect_type=fx_type,
                    intensity=inten,
                    start_offset=start_off,
                    end_offset=end_off,
                    beat_sync=beat_sync,
                    params=raw_params,
                    scope=fx_scope,
                    scene_label=fx_scene,
                    timeline_start=fx_tl_s,
                    timeline_end=fx_tl_e,
                    threshold=fx_thr,
                    max_intensity=fx_max_i,
                )
            )

    return [*grouped.values(), *ungrouped]


def import_mlt_to_timeline(
    mlt_path: Path | str,
    *,
    base_state: TimelineState | dict[str, Any] | None = None,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
) -> TimelineState:
    """Parse a (Kdenlive-edited) `.mlt` XML file back into a non-destructive `TimelineState`."""
    path_obj = Path(mlt_path)
    if not path_obj.exists():
        raise FileNotFoundError(f"MLT-bestand niet gevonden: {path_obj}")

    tree = ET.parse(str(path_obj))
    root = tree.getroot()
    if root.tag != "mlt":
        raise ValueError(f"Ongeldig MLT-bestand (root tag is '{root.tag}', verwacht 'mlt').")

    base = (
        TimelineState.from_dict(base_state)
        if isinstance(base_state, (TimelineState, dict)) and base_state
        else None
    )

    # 1. Profile (resolution & fps)
    profile_el = root.find("profile")
    width = int(profile_el.get("width")) if (profile_el is not None and profile_el.get("width")) else (base.width if base else 1920)
    height = int(profile_el.get("height")) if (profile_el is not None and profile_el.get("height")) else (base.height if base else 1080)
    if profile_el is not None and profile_el.get("frame_rate_num"):
        fr_num = float(profile_el.get("frame_rate_num") or 24.0)
        fr_den = max(1.0, float(profile_el.get("frame_rate_den") or 1.0))
        fps = round(fr_num / fr_den, 4)
    else:
        fps = base.fps if base else 24.0

    # 2. Index all <producer> and <chain> elements (Kdenlive 23+ uses <chain> for media files)
    producers: dict[str, dict[str, Any]] = {}
    for tag in ("producer", "chain"):
        for el in root.findall(tag):
            pid = str(el.get("id") or "").strip()
            if not pid:
                continue
            props = _elem_props(el)
            res = props.get("resource") or props.get("kdenlive:originalurl") or ""
            p_in_f = parse_mlt_time_to_frames(el.get("in"), fps)
            p_out_f = parse_mlt_time_to_frames(el.get("out"), fps)
            p_len_f = parse_mlt_time_to_frames(props.get("length"), fps) if props.get("length") else max(0, p_out_f - p_in_f + 1)
            src_dur = 0.0
            if "vault:source_duration" in props:
                try:
                    src_dur = float(props["vault:source_duration"])
                except ValueError:
                    src_dur = 0.0
            if src_dur <= 0.0 and "vault:audio_duration" in props:
                try:
                    src_dur = float(props["vault:audio_duration"])
                except ValueError:
                    src_dur = 0.0
            if src_dur <= 0.0 and p_len_f > 0:
                src_dur = frames_to_seconds(p_len_f, fps)

            svc = props.get("mlt_service") or ""
            mtype = props.get("vault:media_type") or ""
            if not mtype:
                ext = Path(res).suffix.lower() if res else ""
                if svc in ("qimage", "pixbuf") or ext in (".png", ".jpg", ".jpeg", ".webp"):
                    mtype = "image"
                elif props.get("video_index") == "-1" or props.get("vault:role") == "master_audio" or ext in (".mp3", ".wav", ".m4a", ".flac", ".ogg"):
                    mtype = "audio"
                else:
                    mtype = "video"

            producers[pid] = {
                "id": pid,
                "resource": res,
                "service": svc,
                "props": props,
                "media_type": mtype,
                "source_duration": round(src_dur, 4),
                "file_id": props.get("vault:file_id") or "",
                "filename": props.get("vault:filename") or props.get("kdenlive:clipname") or (Path(res).name if res else pid),
                "is_plot_clip": props.get("vault:is_plot_clip") in ("1", "true", "True"),
                "story_order": int(props["vault:story_order"]) if props.get("vault:story_order", "").isdigit() else 999,
            }

    # Build lookup from assets_by_id & base_state for matching clips edited/added in Kdenlive
    asset_by_path: dict[str, dict[str, Any]] = {}
    asset_by_name: dict[str, dict[str, Any]] = {}
    for a in (assets_by_id or {}).values():
        if not isinstance(a, dict):
            continue
        for k in ("source_path", "abs_path", "path"):
            p = str(a.get(k) or "").strip()
            if p:
                asset_by_path[p] = a
                try:
                    asset_by_path[str(Path(p).expanduser().resolve())] = a
                except OSError:
                    pass
        nm = str(a.get("filename") or "").strip()
        if nm:
            asset_by_name[nm] = a

    base_seg_by_fid: dict[str, TimelineSegment] = {}
    base_seg_by_path: dict[str, TimelineSegment] = {}
    if base:
        for bs in base.segments:
            if bs.file_id and bs.file_id not in base_seg_by_fid:
                base_seg_by_fid[bs.file_id] = bs
            if bs.source_path and bs.source_path not in base_seg_by_path:
                base_seg_by_path[bs.source_path] = bs

    # 3. Index playlists & tractors
    playlists: dict[str, ET.Element] = {
        str(pl.get("id")): pl for pl in root.findall("playlist") if pl.get("id")
    }
    tractors: dict[str, ET.Element] = {
        str(tr.get("id")): tr for tr in root.findall("tractor") if tr.get("id")
    }

    main_bin_props = _elem_props(playlists["main_bin"]) if "main_bin" in playlists else {}
    project_name = main_bin_props.get("vault:project_name") or str(root.get("title") or (base.project_name if base else path_obj.stem))
    take_key = main_bin_props.get("vault:take_key") or (base.take_key if base else "A")
    track_id = main_bin_props.get("vault:track_id") or (base.track_id if base else "")
    bpm = float(main_bin_props.get("vault:bpm") or (base.bpm if base else 120.0))
    strict_story_lock = (
        main_bin_props.get("vault:strict_story_lock") in ("1", "true", "True")
        if "vault:strict_story_lock" in main_bin_props
        else (base.strict_story_lock if base else False)
    )
    beats: list[float] = list(base.beats) if base else []
    if main_bin_props.get("vault:beats_json"):
        try:
            parsed_beats = json.loads(main_bin_props["vault:beats_json"])
            if isinstance(parsed_beats, list):
                beats = [float(b) for b in parsed_beats]
        except Exception:
            pass

    # 4. Resolve video playlists (V1 primary + V2 optional overlay) & audio playlist (A1)
    def _collect_track_playlists(tr_el: ET.Element, video_out: list[ET.Element], audio_out: list[ET.Element]) -> None:
        tr_props = _elem_props(tr_el)
        tr_is_audio = tr_props.get("kdenlive:audio_track") == "1"
        track_els = list(tr_el.findall("track"))
        for mt in tr_el.findall("multitrack"):
            track_els.extend(mt.findall("track"))
        for tk in track_els:
            prod_ref = str(tk.get("producer") or "").strip()
            if not prod_ref or prod_ref in ("black_track", "main_bin"):
                continue
            hide = str(tk.get("hide") or "").strip().lower()
            if prod_ref in tractors:
                _collect_track_playlists(tractors[prod_ref], video_out, audio_out)
                continue
            pl_el = playlists.get(prod_ref)
            if pl_el is None:
                continue
            pl_props = _elem_props(pl_el)
            is_audio_pl = tr_is_audio or (pl_props.get("kdenlive:audio_track") == "1") or (hide == "video")
            if is_audio_pl:
                if pl_el not in audio_out:
                    audio_out.append(pl_el)
            else:
                if pl_el not in video_out:
                    video_out.append(pl_el)

    video_playlists: list[ET.Element] = []
    audio_playlists: list[ET.Element] = []

    if "playlist_video_v1" in playlists:
        video_playlists.append(playlists["playlist_video_v1"])
        if "playlist_overlay_v2" in playlists:
            video_playlists.append(playlists["playlist_overlay_v2"])
        if "playlist_audio_a1" in playlists:
            audio_playlists.append(playlists["playlist_audio_a1"])
    else:
        # Kdenlive-resaved project: find projectTractor or last tractor
        main_tr: ET.Element | None = None
        for tr_el in tractors.values():
            if _elem_props(tr_el).get("kdenlive:projectTractor") == "1":
                main_tr = tr_el
                break
        if main_tr is None and tractors:
            main_tr = list(tractors.values())[-1]
        if main_tr is not None:
            _collect_track_playlists(main_tr, video_playlists, audio_playlists)
        else:
            for pid_k, pl_el in playlists.items():
                if pid_k == "main_bin":
                    continue
                if _elem_props(pl_el).get("kdenlive:audio_track") == "1":
                    audio_playlists.append(pl_el)
                else:
                    video_playlists.append(pl_el)

    # Filter out completely empty playlists when Kdenlive creates spare blank tracks
    non_empty_video_pls = [pl for pl in video_playlists if pl.findall("entry")]
    primary_v_pl = non_empty_video_pls[0] if non_empty_video_pls else (video_playlists[0] if video_playlists else None)
    overlay_v_pls = non_empty_video_pls[1:] if len(non_empty_video_pls) > 1 else []

    # 5. Parse Audio track A1
    audio_path = base.audio_path if base else ""
    audio_filename = base.audio_filename if base else ""
    audio_duration = base.audio_duration if base else 0.0
    audio_start_sec = float(main_bin_props.get("vault:audio_start_sec") or (base.audio_start_sec if base else 0.0))
    audio_end_sec = float(main_bin_props.get("vault:audio_end_sec") or (base.audio_end_sec if base else 0.0))

    for apl in audio_playlists:
        a_entries = apl.findall("entry")
        if not a_entries:
            continue
        ae = a_entries[0]
        ap = producers.get(str(ae.get("producer") or ""))
        if ap and ap.get("resource"):
            audio_path = ap["resource"]
            audio_filename = ap.get("filename") or Path(audio_path).name
            audio_duration = max(audio_duration, float(ap.get("source_duration") or 0.0))
            a_in_f = parse_mlt_time_to_frames(ae.get("in"), fps)
            a_out_f = parse_mlt_time_to_frames(ae.get("out"), fps)
            audio_start_sec = frames_to_seconds(a_in_f, fps)
            if a_out_f >= a_in_f:
                audio_end_sec = frames_to_seconds(a_out_f + 1, fps)
            break

    # 6. Parse Primary Video Track (V1) -> TimelineSegment list
    segments: list[TimelineSegment] = []
    cursor_sec = audio_start_sec
    if primary_v_pl is not None:
        seg_idx = 0
        for child in list(primary_v_pl):
            if child.tag == "blank":
                blank_f = parse_mlt_time_to_frames(child.get("length"), fps)
                cursor_sec = round(cursor_sec + frames_to_seconds(blank_f, fps), 4)
                continue
            if child.tag != "entry":
                continue
            prod_ref = str(child.get("producer") or "").strip()
            prod = producers.get(prod_ref)
            if not prod:
                continue
            e_props = _elem_props(child)
            src_path = str(prod.get("resource") or "").strip()
            if not src_path or src_path == "black":
                continue

            in_f = parse_mlt_time_to_frames(child.get("in"), fps)
            out_f = parse_mlt_time_to_frames(child.get("out"), fps)
            if out_f < in_f:
                out_f = in_f
            span_frames = max(1, out_f - in_f + 1)
            in_sec = frames_to_seconds(in_f, fps)
            out_sec = frames_to_seconds(out_f + 1, fps)

            speed = float(e_props.get("vault:speed") or 1.0)
            dur_sec = round(max(0.04, frames_to_seconds(span_frames, fps) / max(0.25, speed)), 4)

            matched_asset = asset_by_path.get(src_path) or asset_by_name.get(Path(src_path).name)
            fid = (
                e_props.get("vault:file_id")
                or prod.get("file_id")
                or (str(matched_asset["file_id"]) if matched_asset else "")
            )
            if not fid:
                fid = "mlt_" + hashlib.sha1(src_path.encode("utf-8")).hexdigest()[:10]

            prev_seg = base_seg_by_fid.get(fid) or base_seg_by_path.get(src_path)
            src_dur = float(prod.get("source_duration") or 0.0)
            if src_dur <= 0.0 and matched_asset:
                src_dur = float(matched_asset.get("duration_sec") or 0.0)
            if src_dur <= 0.0 and prev_seg:
                src_dur = float(prev_seg.source_duration or 0.0)
            if src_dur < out_sec:
                src_dur = out_sec

            is_plot = (
                e_props.get("vault:is_plot_clip") in ("1", "true", "True")
                if "vault:is_plot_clip" in e_props
                else bool(prod.get("is_plot_clip") or (matched_asset or {}).get("is_plot_clip") or (prev_seg.is_plot_clip if prev_seg else False))
            )
            story_ord_raw = e_props.get("vault:story_order")
            if story_ord_raw and story_ord_raw.isdigit():
                story_order = int(story_ord_raw)
            elif prod.get("story_order", 999) != 999:
                story_order = int(prod["story_order"])
            elif prev_seg:
                story_order = int(prev_seg.story_order)
            else:
                story_order = seg_idx + 1

            parsed_fx = _parse_entry_filters(child, in_f, out_f, fps, speed=speed)
            t_start = round(cursor_sec, 4)
            t_end = round(t_start + dur_sec, 4)
            cursor_sec = t_end

            segments.append(
                TimelineSegment(
                    segment_id=e_props.get("vault:segment_id") or f"seg_{seg_idx:03d}",
                    slot_idx=seg_idx,
                    file_id=fid,
                    filename=prod.get("filename") or Path(src_path).name,
                    media_type=prod.get("media_type") or (prev_seg.media_type if prev_seg else "video"),
                    source_path=src_path,
                    rel_path=str((matched_asset or {}).get("rel_path") or (prev_seg.rel_path if prev_seg else "")),
                    source_duration=round(src_dur, 4),
                    in_point=in_sec,
                    out_point=out_sec,
                    timeline_start=t_start,
                    timeline_end=t_end,
                    duration_sec=dur_sec,
                    speed=speed,
                    story_order=story_order,
                    is_plot_clip=is_plot,
                    locked=True,  # Preserve manual Kdenlive edits
                    section_name=e_props.get("vault:section_name") or (prev_seg.section_name if prev_seg else "Main"),
                    scene_label=(
                        e_props.get("vault:scene_label")
                        or str((matched_asset or {}).get("scene_label") or "")
                        or (prev_seg.scene_label if prev_seg else "")
                    ),
                    energy=float(prev_seg.energy if prev_seg else 5.0),
                    color=str(prev_seg.color if prev_seg else "#6d28d9"),
                    transition_in=e_props.get("vault:transition_in") or (prev_seg.transition_in if prev_seg else "cut"),
                    transition_dur=float(e_props.get("vault:transition_dur") or (prev_seg.transition_dur if prev_seg else 0.0)),
                    still_motion=e_props.get("vault:still_motion") or (prev_seg.still_motion if prev_seg else "static_breath"),
                    effects=parsed_fx,
                    v2_file_id=prev_seg.v2_file_id if prev_seg else None,
                    v2_filename=prev_seg.v2_filename if prev_seg else None,
                    v2_media_type=prev_seg.v2_media_type if prev_seg else None,
                    v2_source_path=prev_seg.v2_source_path if prev_seg else "",
                    v2_source_duration=prev_seg.v2_source_duration if prev_seg else 0.0,
                    v2_in_point=prev_seg.v2_in_point if prev_seg else 0.0,
                    v2_out_point=prev_seg.v2_out_point if prev_seg else 0.0,
                    v2_speed=prev_seg.v2_speed if prev_seg else 1.0,
                    v2_still_motion=prev_seg.v2_still_motion if prev_seg else "drift_pull_out",
                )
            )
            seg_idx += 1

    # 7. Parse Overlay Tracks (V2+) -> OverlaySegment list
    overlays: list[OverlaySegment] = []
    ov_idx = 0
    for opl in overlay_v_pls:
        ov_cursor_f = 0
        for child in list(opl):
            if child.tag == "blank":
                ov_cursor_f += parse_mlt_time_to_frames(child.get("length"), fps)
                continue
            if child.tag != "entry":
                continue
            prod = producers.get(str(child.get("producer") or "").strip())
            if not prod or not prod.get("resource"):
                continue
            o_props = _elem_props(child)
            o_in_f = parse_mlt_time_to_frames(child.get("in"), fps)
            o_out_f = parse_mlt_time_to_frames(child.get("out"), fps)
            o_span_f = max(1, o_out_f - o_in_f + 1)
            ov_start = round(audio_start_sec + frames_to_seconds(ov_cursor_f, fps), 4)
            ov_dur = frames_to_seconds(o_span_f, fps)
            overlays.append(
                OverlaySegment(
                    overlay_id=o_props.get("vault:overlay_id") or f"ov_{ov_idx:03d}",
                    file_id=o_props.get("vault:file_id") or prod.get("file_id") or f"ov_file_{ov_idx}",
                    filename=prod.get("filename") or Path(prod["resource"]).name,
                    source_path=prod["resource"],
                    media_type=prod.get("media_type") or "image",
                    source_duration=float(prod.get("source_duration") or ov_dur),
                    in_point=frames_to_seconds(o_in_f, fps),
                    out_point=frames_to_seconds(o_out_f + 1, fps),
                    timeline_start=ov_start,
                    duration_sec=ov_dur,
                    opacity=float(o_props.get("vault:opacity") or 1.0),
                    blend_mode=o_props.get("vault:blend_mode") or "over",
                    kind=o_props.get("vault:kind") or "overlay",
                )
            )
            ov_cursor_f += o_span_f
            ov_idx += 1

    # 7b. Parse track-wide `<filter>` elements on primary V1 playlist (`global` & `audio_reactive` scopes)
    total_parsed_frames = max(1, seconds_to_frames(max(0.1, cursor_sec - audio_start_sec), fps))
    global_effects: list[ClipEffect] = []
    if primary_v_pl is not None:
        raw_track_fx = _parse_entry_filters(primary_v_pl, 0, max(0, total_parsed_frames - 1), fps, speed=1.0)
        for tfx in raw_track_fx:
            if tfx.scope == EffectScope.CLIP_OR_RANGE.value:
                tfx.scope = EffectScope.AUDIO_REACTIVE.value if tfx.beat_sync else EffectScope.GLOBAL.value
            global_effects.append(tfx)

    final_end_sec = round(cursor_sec, 4) if segments else audio_end_sec

    return TimelineState(
        project_name=project_name,
        take_key=take_key,
        fps=fps,
        width=width,
        height=height,
        bpm=bpm,
        beats=beats,
        energy_curve=list(base.energy_curve) if base else [],
        audio_path=audio_path,
        audio_filename=audio_filename,
        audio_duration=max(audio_duration, final_end_sec),
        audio_start_sec=audio_start_sec,
        audio_end_sec=final_end_sec,
        track_id=track_id,
        strict_story_lock=strict_story_lock,
        segments=segments,
        overlays=overlays,
        global_effects=global_effects,
        markers=list(base.markers) if base else [],
        meta={
            **(base.meta if base else {}),
            "imported_from_mlt": str(path_obj.resolve()),
        },
    )


# ---------------------------------------------------------------------------
# macOS Kdenlive Launcher & Headless `melt` Preview / 1080p Render
# ---------------------------------------------------------------------------

def open_mlt_in_kdenlive(mlt_path: Path | str) -> tuple[bool, str]:
    """Open a generated `.mlt` project file directly in Kdenlive on macOS (spaces-safe argv list)."""
    target = Path(mlt_path).expanduser().resolve()
    if not target.exists():
        return False, f"MLT-bestand bestaat niet: `{target}`"

    det = detect_kdenlive_melt()
    kdenlive_app = det.get("kdenlive_app")
    try:
        if kdenlive_app:
            subprocess.Popen(["open", "-a", str(kdenlive_app), str(target)])
            return True, f"Geopend in Kdenlive (`{target.name}`)."
        subprocess.Popen(["open", str(target)])
        return True, f"Geopend via macOS standaard-app (`{target.name}`)."
    except OSError as exc:
        return False, f"Kon Kdenlive niet openen: {exc}"


def compute_clip_selection_time_range(
    state: TimelineState,
    selected_indices: list[int],
) -> tuple[float, float] | None:
    """Compute relative `[start_sec, end_sec]` within the MLT timeline for a subset of segment indices."""
    if not selected_indices or not state.segments:
        return None
    valid = [i for i in selected_indices if 0 <= int(i) < len(state.segments)]
    if not valid:
        return None
    base_start = float(state.audio_start_sec or 0.0)
    lo = min(float(state.segments[i].timeline_start) for i in valid) - base_start
    hi = max(float(state.segments[i].timeline_end) for i in valid) - base_start
    lo = max(0.0, round(lo, 4))
    hi = max(lo + 0.04, round(hi, 4))
    return lo, hi


def _ensure_mp4_output_path(output_path: Path | str) -> Path:
    """Guarantee `.mp4` output container (never `.mpg`) for `melt` avformat renders."""
    out_p = Path(output_path).expanduser().resolve()
    if out_p.suffix.lower() != ".mp4":
        out_p = out_p.with_suffix(".mp4")
    return out_p


def build_melt_render_command(
    mlt_path: Path | str,
    output_mp4: Path | str,
    *,
    melt_bin: str | Path | None = None,
    width: int = 854,
    height: int = 480,
    fps: float | None = 25.0,
    crf: int = 23,
    preset: str = "veryfast",
    audio_bitrate: str = "128k",
    in_frame: int | None = None,
    out_frame: int | None = None,
) -> list[str]:
    """Build a shell-free argv command list for headless `melt` `.mp4` rendering (safe for spaces in paths)."""
    bin_path = str(melt_bin) if melt_bin else (detect_kdenlive_melt().get("melt_path") or "melt")
    cmd: list[str] = [bin_path, str(Path(mlt_path).expanduser().resolve())]
    if in_frame is not None and int(in_frame) >= 0:
        cmd.append(f"in={int(in_frame)}")
    if out_frame is not None and int(out_frame) >= 0:
        cmd.append(f"out={int(out_frame)}")
    out_resolved = str(_ensure_mp4_output_path(output_mp4))
    eff_fps = float(fps) if (fps is not None and float(fps) > 0) else 25.0
    r_str = str(int(round(eff_fps))) if abs(eff_fps - round(eff_fps)) < 1e-3 else f"{eff_fps:g}"
    cmd.extend(
        [
            "-consumer",
            f"avformat:{out_resolved}",
            "vcodec=libx264",
            "pix_fmt=yuv420p",
            f"crf={int(crf)}",
            f"preset={preset}",
            f"s={int(width)}x{int(height)}",
            f"r={r_str}",
            "acodec=aac",
            f"ab={audio_bitrate}",
            "ar=48000",
            "progressive=1",
            "movflags=+faststart",
            "threads=0",
        ]
    )
    return cmd


def _build_melt_env(melt_bin: str) -> dict[str, str]:
    """Build subprocess env so macOS Kdenlive.app bundled `melt` finds Qt/MLT/Frei0r plugins headlessly."""
    run_env = dict(os.environ)
    run_env.setdefault("QT_QPA_PLATFORM", "offscreen")
    try:
        bin_p = Path(melt_bin).expanduser().resolve()
        if bin_p.parent.name == "MacOS" and bin_p.parent.parent.name == "Contents":
            contents = bin_p.parent.parent
            plugins_dir = contents / "PlugIns"
            platforms_dir = plugins_dir / "platforms"
            frei0r_dir = plugins_dir / "frei0r-1"
            mlt_repo_dir = plugins_dir / "mlt"
            mlt_data_dir = contents / "Resources" / "mlt"
            mlt_profiles_dir = mlt_data_dir / "profiles"
            if plugins_dir.is_dir():
                run_env.setdefault("QT_PLUGIN_PATH", str(plugins_dir))
            if platforms_dir.is_dir():
                run_env.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", str(platforms_dir))
            if frei0r_dir.is_dir():
                run_env.setdefault("FREI0R_PATH", str(frei0r_dir))
            if mlt_repo_dir.is_dir():
                run_env.setdefault("MLT_REPOSITORY", str(mlt_repo_dir))
            if mlt_data_dir.is_dir():
                run_env.setdefault("MLT_DATA", str(mlt_data_dir))
            if mlt_profiles_dir.is_dir():
                run_env.setdefault("MLT_PROFILES_PATH", str(mlt_profiles_dir))
    except OSError:
        pass
    return run_env


def _run_melt_render(
    mlt_path: Path | str,
    output_mp4: Path | str,
    *,
    width: int,
    height: int,
    fps: float = 25.0,
    crf: int = 23,
    preset: str = "veryfast",
    audio_bitrate: str = "128k",
    start_sec: float | None = None,
    end_sec: float | None = None,
    melt_bin: str | Path | None = None,
    timeout_sec: int = 600,
) -> dict[str, Any]:
    det = detect_kdenlive_melt()
    eff_melt = str(melt_bin) if melt_bin else det.get("melt_path")
    if not eff_melt:
        return {
            "ok": False,
            "output_mp4": "",
            "command": [],
            "message": det["message"],
        }

    out_p = _ensure_mp4_output_path(output_mp4)
    out_p.parent.mkdir(parents=True, exist_ok=True)

    in_f = seconds_to_frames(start_sec, fps) if (start_sec is not None and float(start_sec) > 0.0) else None
    out_f = max(0, seconds_to_frames(end_sec, fps) - 1) if (end_sec is not None and float(end_sec) > 0.0) else None
    if in_f is not None and out_f is not None and out_f < in_f:
        out_f = in_f

    cmd = build_melt_render_command(
        mlt_path=mlt_path,
        output_mp4=out_p,
        melt_bin=eff_melt,
        width=width,
        height=height,
        fps=fps,
        crf=crf,
        preset=preset,
        audio_bitrate=audio_bitrate,
        in_frame=in_f,
        out_frame=out_f,
    )
    run_env = _build_melt_env(eff_melt)
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=int(timeout_sec),
            check=False,
            env=run_env,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "output_mp4": str(out_p),
            "command": cmd,
            "message": f"`melt` render time-out na {timeout_sec}s.",
        }
    except OSError as exc:
        return {
            "ok": False,
            "output_mp4": str(out_p),
            "command": cmd,
            "message": f"Kon `melt` niet starten: {exc}",
        }

    if proc.returncode != 0 or not out_p.exists() or out_p.stat().st_size <= 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-600:]
        return {
            "ok": False,
            "output_mp4": str(out_p),
            "command": cmd,
            "returncode": proc.returncode,
            "message": f"`melt` render mislukt (exit {proc.returncode}): {err_tail or 'onbekende fout'}",
        }

    return {
        "ok": True,
        "output_mp4": str(out_p),
        "command": cmd,
        "returncode": 0,
        "message": f"MP4 succesvol gerenderd ({width}×{height}): `{out_p.name}`",
    }


def render_mlt_proxy_preview(
    mlt_path: Path | str,
    output_mp4: Path | str,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
    fps: float = 25.0,
    width: int = 854,
    height: int = 480,
    melt_bin: str | Path | None = None,
    timeout_sec: int = 600,
) -> dict[str, Any]:
    """Render a fast 480p proxy preview MP4 via `melt` (full timeline or selected range)."""
    return _run_melt_render(
        mlt_path=mlt_path,
        output_mp4=output_mp4,
        width=width,
        height=height,
        fps=fps,
        crf=23,
        preset="veryfast",
        audio_bitrate="128k",
        start_sec=start_sec,
        end_sec=end_sec,
        melt_bin=melt_bin,
        timeout_sec=timeout_sec,
    )


def render_mlt_full_hd(
    mlt_path: Path | str,
    output_mp4: Path | str,
    *,
    fps: float = 24.0,
    width: int = 1920,
    height: int = 1080,
    melt_bin: str | Path | None = None,
    timeout_sec: int = 1800,
) -> dict[str, Any]:
    """Render a full 1080p high-quality MP4 master via `melt`."""
    return _run_melt_render(
        mlt_path=mlt_path,
        output_mp4=output_mp4,
        width=width,
        height=height,
        fps=fps,
        crf=18,
        preset="medium",
        audio_bitrate="256k",
        melt_bin=melt_bin,
        timeout_sec=timeout_sec,
    )
