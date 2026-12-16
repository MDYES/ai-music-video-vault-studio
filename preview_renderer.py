"""Dual-backend fast preview & local MP4 renderer: FFmpeg CLI (segment-cached) + PyAV fallback."""
from __future__ import annotations

import array
import hashlib
import math
import shutil
import subprocess
import wave
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

import config
from still_motion import STILL_MOTION_PROFILES, build_ffmpeg_still_filter, build_zoompan_args
from timeline_state import TimelineState

try:
    import av
    HAS_PYAV = True
except ImportError:
    av = None  # type: ignore[assignment]
    HAS_PYAV = False


def has_ffmpeg_cli() -> bool:
    return shutil.which("ffmpeg") is not None


def _segment_cache_key(payload: str) -> str:
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def _render_slot_ffmpeg(
    slot: dict[str, Any],
    asset: dict[str, Any],
    out_path: Path,
    w: int,
    h: int,
    fps: float,
    crf: int,
    preset: str,
    vault_dir: Path,
) -> Path:
    # Uniform timescale across all segments so concat -c copy plays/seeks cleanly.
    ts = max(1000, int(round(float(fps) * 1000)))
    raw_slot_src = str(slot.get("v1_source_path") or slot.get("source_path") or "").strip()
    if raw_slot_src and Path(raw_slot_src).exists():
        src_path = Path(raw_slot_src)
    else:
        src_path = vault_dir / asset["rel_path"]
    dur = max(0.08, float(slot["duration_sec"]))
    is_still = slot.get("v1_media_type") == "image"

    if is_still:
        vf = build_ffmpeg_still_filter(
            out_w=w,
            out_h=h,
            duration_sec=dur,
            fps=fps,
            profile_name=slot.get("v1_still_motion") or "drift_push_in",
            subtlety=float(slot.get("v1_still_subtlety") or 1.0),
        )
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-loop", "1", "-i", str(src_path),
            "-vf", vf,
            "-t", f"{dur:.4f}",
            "-r", f"{fps:.4f}",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-an",
            "-video_track_timescale", str(ts),
            str(out_path),
        ]
    else:
        in_sec = max(0.0, float(slot.get("v1_in_sec") or 0.0))
        speed = max(0.5, min(2.0, float(slot.get("v1_speed") or 1.0)))
        vf_parts = [
            f"scale={w}:{h}:force_original_aspect_ratio=increase",
            f"crop={w}:{h}",
            "setsar=1",
        ]
        if abs(speed - 1.0) > 0.005:
            vf_parts.append(f"setpts=PTS/{speed:.4f}")
        vf_parts.append("format=yuv420p")
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{in_sec:.4f}", "-i", str(src_path),
            "-t", f"{dur:.4f}",
            "-vf", ",".join(vf_parts),
            "-r", f"{fps:.4f}",
            "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-an",
            "-video_track_timescale", str(ts),
            str(out_path),
        ]

    subprocess.run(cmd, check=True)
    return out_path


def _render_timeline_ffmpeg(
    slots: list[dict[str, Any]],
    assets_by_id: dict[str, dict[str, Any]],
    audio_path: Path | None,
    output_path: Path,
    start_sec: float,
    end_sec: float | None,
    w: int,
    h: int,
    fps: float,
    crf: int,
    preset: str,
    vault_dir: Path,
    progress_cb: Callable[[float, str], None] | None = None,
) -> Path:
    config.SEGMENTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Filter slots overlapping [start_sec, end_sec]
    end_limit = end_sec if end_sec is not None else float("inf")
    active_slots = [
        s for s in slots
        if float(s["end_sec"]) > start_sec + 1e-4 and float(s["start_sec"]) < end_limit - 1e-4
    ]
    if not active_slots:
        active_slots = slots[:1]

    seg_files: list[Path] = []
    n = len(active_slots)
    for i, s in enumerate(active_slots):
        if progress_cb:
            progress_cb(i / max(1, n + 1), f"Renderen clip {i + 1}/{n}: {s.get('v1_filename', '')}")
        asset = assets_by_id.get(s["v1_file_id"])
        raw_slot_src = str(s.get("v1_source_path") or s.get("source_path") or "").strip()
        if not asset and raw_slot_src and Path(raw_slot_src).exists():
            asset = {"rel_path": raw_slot_src, "media_type": s.get("v1_media_type") or "video"}
        if not asset:
            continue
        key_str = (
            f"{s['v1_file_id']}|{s.get('v1_in_sec',0)}|{s['duration_sec']}|{s.get('v1_speed',1)}|"
            f"{s.get('v1_still_motion','')}|{s.get('v1_still_subtlety',1)}|{w}x{h}@{fps}|{crf}|ts1"
        )
        seg_path = config.SEGMENTS_CACHE_DIR / f"seg_{_segment_cache_key(key_str)}.mp4"
        if not seg_path.exists() or seg_path.stat().st_size == 0:
            _render_slot_ffmpeg(s, asset, seg_path, w, h, fps, crf, preset, vault_dir)
        seg_files.append(seg_path)

    if not seg_files:
        raise RuntimeError("Geen geldige segmenten om te renderen.")

    concat_list = output_path.with_suffix(".concat.txt")
    concat_list.write_text(
        "\n".join(f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in seg_files),
        encoding="utf-8",
    )

    if progress_cb:
        progress_cb(0.88, "Samenvoegen met muziektrack...")

    slice_start = float(active_slots[0]["start_sec"])
    total_dur = sum(float(s["duration_sec"]) for s in active_slots)

    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(concat_list)]
    if audio_path and audio_path.exists():
        cmd += ["-ss", f"{slice_start:.4f}", "-i", str(audio_path), "-t", f"{total_dur:.4f}",
                "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest"]
    else:
        cmd += ["-c:v", "copy"]
    cmd += ["-movflags", "+faststart", str(output_path)]
    subprocess.run(cmd, check=True)
    concat_list.unlink(missing_ok=True)
    if progress_cb:
        progress_cb(1.0, "Preview klaar!")
    return output_path


def _generate_still_pil_frames(
    img_path: Path,
    w: int,
    h: int,
    duration_sec: float,
    fps: float,
    profile_name: str,
    subtlety: float,
) -> list[Image.Image]:
    """Use PyAV libavfilter zoompan (exact same expression as FFmpeg CLI) to render still frames."""
    with Image.open(img_path) as raw:
        rgb = raw.convert("RGB")
        up_img = ImageOps.fit(rgb, (w * 2, h * 2), method=Image.Resampling.BILINEAR)

    zp_args = build_zoompan_args(
        out_w=w,
        out_h=h,
        duration_sec=duration_sec,
        fps=fps,
        profile_name=profile_name,
        subtlety=subtlety,
    )
    g = av.filter.Graph()
    src = g.add_buffer(width=w * 2, height=h * 2, format="rgb24", time_base=f"1/{int(round(fps))}")
    zp = g.add("zoompan", zp_args)
    fmt = g.add("format", "rgb24")
    sink = g.add("buffersink")
    src.link_to(zp)
    zp.link_to(fmt)
    fmt.link_to(sink)
    g.configure()

    vf = av.VideoFrame.from_image(up_img)
    vf.pts = 0
    src.push(vf)
    src.push(None)

    frames: list[Image.Image] = []
    while True:
        try:
            out_f = sink.pull()
            frames.append(out_f.to_image())
        except (av.BlockingIOError, av.EOFError):
            break

    target_n = max(1, int(round(duration_sec * fps)))
    if not frames:
        frames = [ImageOps.fit(up_img, (w, h))]
    while len(frames) < target_n:
        frames.append(frames[-1])
    return frames[:target_n]


def _extract_video_pil_frames(
    vid_path: Path,
    in_sec: float,
    duration_sec: float,
    speed: float,
    w: int,
    h: int,
    fps: float,
) -> list[Image.Image]:
    target_n = max(1, int(round(duration_sec * fps)))
    src_frames: list[tuple[float, Image.Image]] = []

    with av.open(str(vid_path)) as container:
        vstream = next((s for s in container.streams if s.type == "video"), None)
        if vstream is None:
            return [Image.new("RGB", (w, h), (20, 20, 30))] * target_n
        src_fps = float(vstream.average_rate) if vstream.average_rate else fps
        last_t = 0.0
        for frame in container.decode(vstream):
            t = float(frame.time) if frame.time is not None else last_t + (1.0 / max(1.0, src_fps))
            last_t = t
            if t + 0.05 < in_sec:
                continue
            img = ImageOps.fit(frame.to_image().convert("RGB"), (w, h), method=Image.Resampling.BILINEAR)
            src_frames.append((t, img))
            if t >= in_sec + duration_sec * max(0.5, speed) + 0.25:
                break

    if not src_frames:
        return [Image.new("RGB", (w, h), (20, 20, 30))] * target_n

    base_t = src_frames[0][0]
    out: list[Image.Image] = []
    cursor = 0
    for i in range(target_n):
        want_t = base_t + (i / fps) * speed
        while cursor + 1 < len(src_frames) and abs(src_frames[cursor + 1][0] - want_t) <= abs(src_frames[cursor][0] - want_t):
            cursor += 1
        out.append(src_frames[cursor][1])
    return out


def _mux_audio_pyav(
    container: "av.container.OutputContainer",
    astream: Any,
    audio_path: Path,
    start_sec: float,
    duration_sec: float,
    sr: int = 44100,
) -> None:
    samples_l: list[int] = []
    samples_r: list[int] = []

    with av.open(str(audio_path)) as a_in:
        in_st = next((s for s in a_in.streams if s.type == "audio"), None)
        if in_st is None:
            return
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=sr)
        for frame in a_in.decode(in_st):
            for rf in resampler.resample(frame):
                arr = array.array("h")
                arr.frombytes(bytes(rf.planes[0]))
                samples_l.extend(arr[0::2])
                samples_r.extend(arr[1::2])

    s_idx = max(0, int(round(start_sec * sr)))
    need = max(1024, int(round(duration_sec * sr)))
    seg_l = samples_l[s_idx : s_idx + need]
    seg_r = samples_r[s_idx : s_idx + need]
    if len(seg_l) < need:
        pad = need - len(seg_l)
        seg_l.extend([0] * pad)
        seg_r.extend([0] * pad)

    frame_sz = astream.codec_context.frame_size or 1024
    resamp_out = av.AudioResampler(format="fltp", layout="stereo", rate=sr)
    pts = 0
    for i in range(0, len(seg_l), frame_sz):
        cl = seg_l[i : i + frame_sz]
        cr = seg_r[i : i + frame_sz]
        if len(cl) < frame_sz:
            cl = cl + [0] * (frame_sz - len(cl))
            cr = cr + [0] * (frame_sz - len(cr))
        interleaved = array.array("h")
        for lv, rv in zip(cl, cr):
            interleaved.append(lv)
            interleaved.append(rv)
        af = av.AudioFrame(format="s16", layout="stereo", samples=frame_sz)
        af.sample_rate = sr
        af.planes[0].update(interleaved.tobytes())
        for rf in resamp_out.resample(af):
            rf.pts = pts
            pts += rf.samples
            for pkt in astream.encode(rf):
                container.mux(pkt)
    for pkt in astream.encode():
        container.mux(pkt)


def _render_timeline_pyav(
    slots: list[dict[str, Any]],
    assets_by_id: dict[str, dict[str, Any]],
    audio_path: Path | None,
    output_path: Path,
    start_sec: float,
    end_sec: float | None,
    w: int,
    h: int,
    fps: float,
    vault_dir: Path,
    progress_cb: Callable[[float, str], None] | None = None,
) -> Path:
    if not HAS_PYAV:
        raise RuntimeError("Noch ffmpeg CLI noch PyAV beschikbaar om preview te renderen.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    end_limit = end_sec if end_sec is not None else float("inf")
    active_slots = [
        s for s in slots
        if float(s["end_sec"]) > start_sec + 1e-4 and float(s["start_sec"]) < end_limit - 1e-4
    ]
    if not active_slots:
        active_slots = slots[:1]

    fps_int = max(1, int(round(fps)))
    slot_frame_lists: list[tuple[dict[str, Any], list[Image.Image]]] = []
    n = len(active_slots)
    for i, s in enumerate(active_slots):
        if progress_cb:
            progress_cb(i / max(1, n + 1), f"Renderen clip {i + 1}/{n}: {s.get('v1_filename', '')}")
        asset = assets_by_id.get(s["v1_file_id"])
        raw_slot_src = str(s.get("v1_source_path") or s.get("source_path") or "").strip()
        if not asset and raw_slot_src and Path(raw_slot_src).exists():
            asset = {"rel_path": raw_slot_src, "media_type": s.get("v1_media_type") or "video"}
        if not asset:
            continue
        src_path = vault_dir / asset["rel_path"]
        dur = max(0.08, float(s["duration_sec"]))
        if s.get("v1_media_type") == "image":
            frames = _generate_still_pil_frames(
                src_path,
                w,
                h,
                dur,
                fps_int,
                s.get("v1_still_motion") or "drift_push_in",
                float(s.get("v1_still_subtlety") or 1.0),
            )
        else:
            frames = _extract_video_pil_frames(
                src_path,
                float(s.get("v1_in_sec") or 0.0),
                dur,
                float(s.get("v1_speed") or 1.0),
                w,
                h,
                fps_int,
            )
        slot_frame_lists.append((s, frames))

    all_frames: list[Image.Image] = []
    for idx, (s, frames) in enumerate(slot_frame_lists):
        if idx > 0 and s.get("transition_in") == "dissolve" and float(s.get("transition_dur") or 0) > 0:
            fade_n = min(len(all_frames) // 2, len(frames) // 2, max(2, int(round(float(s["transition_dur"]) * fps_int))))
            if fade_n >= 2:
                for k in range(fade_n):
                    alpha = (k + 1) / (fade_n + 1)
                    prev_idx = len(all_frames) - fade_n + k
                    all_frames[prev_idx] = Image.blend(all_frames[prev_idx], frames[k], alpha)
        all_frames.extend(frames)

    has_audio = bool(audio_path and audio_path.exists())
    audio_sr = 44100
    with av.open(str(output_path), mode="w") as container:
        vstream = container.add_stream("libx264", rate=fps_int)
        vstream.width = w
        vstream.height = h
        vstream.pix_fmt = "yuv420p"
        vstream.time_base = Fraction(1, fps_int)
        vstream.options = {"preset": "ultrafast", "crf": "24"}

        astream = None
        if has_audio:
            astream = container.add_stream("aac", rate=audio_sr)
            astream.time_base = Fraction(1, audio_sr)

        for f_idx, pil_img in enumerate(all_frames):
            vf = av.VideoFrame.from_image(pil_img)
            vf.pts = f_idx
            for pkt in vstream.encode(vf):
                container.mux(pkt)
        for pkt in vstream.encode():
            container.mux(pkt)

        if astream is not None and audio_path is not None:
            slice_start = float(active_slots[0]["start_sec"])
            total_dur = len(all_frames) / float(fps_int)
            _mux_audio_pyav(container, astream, audio_path, slice_start, total_dur, sr=audio_sr)

    if progress_cb:
        progress_cb(1.0, "Preview klaar!")
    return output_path


def render_timeline_preview(
    timeline: dict[str, Any],
    track: dict[str, Any] | None,
    assets_by_id: dict[str, dict[str, Any]],
    output_path: Path,
    start_sec: float = 0.0,
    end_sec: float | None = None,
    resolution: tuple[int, int] = (640, 360),
    fps: float = 24.0,
    crf: int = 24,
    preset: str = "ultrafast",
    vault_dir: Path | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
) -> Path:
    """Render a timeline preview (or master MP4) using FFmpeg CLI or PyAV fallback."""
    if isinstance(timeline, TimelineState):
        timeline = timeline.to_director_timeline()
    elif isinstance(timeline, dict) and "segments" in timeline and "slots" not in timeline:
        timeline = TimelineState.from_dict(timeline).to_director_timeline()

    v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
    slots = timeline.get("slots") or []
    audio_path = Path(track["abs_path"]) if (track and track.get("abs_path")) else None
    w, h = resolution

    if has_ffmpeg_cli():
        return _render_timeline_ffmpeg(
            slots=slots,
            assets_by_id=assets_by_id,
            audio_path=audio_path,
            output_path=Path(output_path),
            start_sec=start_sec,
            end_sec=end_sec,
            w=w,
            h=h,
            fps=fps,
            crf=crf,
            preset=preset,
            vault_dir=v_dir,
            progress_cb=progress_cb,
        )
    return _render_timeline_pyav(
        slots=slots,
        assets_by_id=assets_by_id,
        audio_path=audio_path,
        output_path=Path(output_path),
        start_sec=start_sec,
        end_sec=end_sec,
        w=w,
        h=h,
        fps=fps,
        vault_dir=v_dir,
        progress_cb=progress_cb,
    )


def select_assets_for_preview(
    ordered_assets: list[dict[str, Any]],
    stills_weight_pct: int = 0,
    exclude_muted: bool = True,
    max_stills: int | None = None,
) -> list[dict[str, Any]]:
    """Select video clips and optional stills (0% = video-only, 100% = equal weight with video, or exact max_stills)."""
    if exclude_muted:
        ordered_assets = [a for a in ordered_assets if not bool(a.get("preview_muted"))]

    if max_stills is not None:
        limit = max(0, int(max_stills))
        videos = [a for a in ordered_assets if a.get("media_type") != "image"]
        stills = [a for a in ordered_assets if a.get("media_type") == "image"]
        if limit == 0 or not stills:
            return videos
        if limit >= len(stills):
            return list(ordered_assets)
        chosen_ids = {stills[int(i * len(stills) / limit)]["file_id"] for i in range(limit)}
        return [a for a in ordered_assets if a.get("media_type") != "image" or a["file_id"] in chosen_ids]

    pct = max(0, min(100, int(stills_weight_pct)))
    if pct >= 100:
        return list(ordered_assets)

    videos = [a for a in ordered_assets if a.get("media_type") != "image"]
    if pct <= 0:
        return videos

    stills = [a for a in ordered_assets if a.get("media_type") == "image"]
    if not stills:
        return videos

    if not videos:
        k = max(1, min(len(stills), int(round(len(stills) * (pct / 100.0)))))
    else:
        max_eq = min(len(stills), len(videos))
        k = max(1, min(len(stills), int(round(max_eq * (pct / 100.0)))))

    chosen_ids = {stills[int(i * len(stills) / k)]["file_id"] for i in range(k)}
    return [a for a in ordered_assets if a.get("media_type") != "image" or a["file_id"] in chosen_ids]


def render_storyboard_preview(
    ordered_assets: list[dict[str, Any]],
    output_path: Path,
    clip_sec: float = 2.0,
    resolution: tuple[int, int] = (640, 360),
    fps: float = 24.0,
    vault_dir: Path | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
    stills_weight_pct: int | None = None,
    exclude_muted: bool = True,
    still_sec: float | None = None,
    max_stills: int | None = None,
    still_motion_override: str | None = None,
) -> Path:
    """Render a quick reel preview directly from sorted storyboard/scene selection (no music needed)."""
    if exclude_muted:
        ordered_assets = [a for a in ordered_assets if not bool(a.get("preview_muted"))]
    if max_stills is not None or stills_weight_pct is not None:
        ordered_assets = select_assets_for_preview(
            ordered_assets,
            stills_weight_pct=stills_weight_pct if stills_weight_pct is not None else 0,
            exclude_muted=False,
            max_stills=max_stills,
        )
    if not ordered_assets:
        raise ValueError("Geen clips beschikbaar voor preview met huidige stills-instelling (of alles is gemute).")

    override_motion = (
        still_motion_override
        if (still_motion_override and still_motion_override != "auto" and still_motion_override in STILL_MOTION_PROFILES)
        else None
    )

    slots = []
    cur_t = 0.0
    for idx, a in enumerate(ordered_assets):
        is_still = a.get("media_type") == "image"
        if is_still:
            dur = float(still_sec) if still_sec is not None else float(clip_sec)
            in_sec = 0.0
        else:
            total_dur = float(a.get("duration_sec") or 0.0)
            dur = min(float(clip_sec), max(0.5, total_dur)) if total_dur > 0.0 else float(clip_sec)
            raw_in = max(0.0, float(a.get("best_in_sec") or 0.0))
            in_sec = min(raw_in, max(0.0, total_dur - dur)) if total_dur > 0.0 else raw_in

        motion_prof = override_motion or (
            a.get("still_motion_preset")
            if a.get("still_motion_preset") not in (None, "", "auto")
            else "drift_push_in"
        )
        slots.append(
            {
                "slot_idx": idx,
                "start_sec": round(cur_t, 4),
                "end_sec": round(cur_t + dur, 4),
                "duration_sec": round(dur, 4),
                "v1_file_id": a["file_id"],
                "v1_filename": a.get("filename", ""),
                "v1_media_type": a.get("media_type", "video"),
                "v1_in_sec": round(in_sec, 4),
                "v1_speed": 1.0,
                "v1_still_motion": motion_prof,
                "v1_still_subtlety": 1.0,
                "transition_in": "cut",
                "transition_dur": 0.0,
            }
        )
        cur_t += dur

    fake_timeline = {"slots": slots}
    assets_map = {a["file_id"]: a for a in ordered_assets}
    return render_timeline_preview(
        timeline=fake_timeline,
        track=None,
        assets_by_id=assets_map,
        output_path=Path(output_path),
        start_sec=0.0,
        end_sec=None,
        resolution=resolution,
        fps=fps,
        vault_dir=vault_dir,
        progress_cb=progress_cb,
    )
