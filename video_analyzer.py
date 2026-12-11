"""Dual-backend video & photo analyzer: OpenCV primary, PyAV + Pillow fallback."""
from __future__ import annotations

import json
import subprocess
import shutil
from pathlib import Path
from typing import Any

from PIL import Image, ImageFilter

try:
    import cv2
    import numpy as np
    HAS_CV2 = True
except ImportError:
    cv2 = None  # type: ignore[assignment]
    np = None  # type: ignore[assignment]
    HAS_CV2 = False

try:
    import av
    HAS_PYAV = True
except ImportError:
    av = None  # type: ignore[assignment]
    HAS_PYAV = False


def _rgb_to_hex(r: float, g: float, b: float) -> str:
    ri = max(0, min(255, int(round(r))))
    gi = max(0, min(255, int(round(g))))
    bi = max(0, min(255, int(round(b))))
    return f"#{ri:02x}{gi:02x}{bi:02x}"


def _color_and_brightness_from_pil(img: Image.Image) -> tuple[float, str]:
    small = img.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR)
    raw = small.tobytes()
    n = max(1, len(raw) // 3)
    sr = sum(raw[0::3]) / n
    sg = sum(raw[1::3]) / n
    sb = sum(raw[2::3]) / n
    # Rec. 709 perceived luminance normalized to 0..1
    luma = (0.2126 * sr + 0.7152 * sg + 0.0722 * sb) / 255.0
    return round(max(0.0, min(1.0, luma)), 4), _rgb_to_hex(sr, sg, sb)


def _best_in_point(motion_curve: list[dict[str, float]], duration_sec: float, window_sec: float = 2.0) -> float:
    if not motion_curve or duration_sec <= 0.5:
        return 0.0
    guard = min(0.35, duration_sec * 0.12)
    max_start = max(0.0, duration_sec - min(window_sec, duration_sec * 0.6))
    best_t = guard
    best_score = -1.0
    for pt in motion_curve:
        t0 = pt["t"]
        if t0 < guard or t0 > max_start:
            continue
        win_pts = [p["v"] for p in motion_curve if t0 <= p["t"] <= t0 + window_sec]
        if not win_pts:
            continue
        sc = sum(win_pts) / len(win_pts)
        if sc > best_score:
            best_score = sc
            best_t = t0
    return round(max(0.0, min(duration_sec * 0.75, best_t)), 3)


def _ffprobe_video_meta(abs_path: Path) -> tuple[float, float, str]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0, 24.0, ""
    try:
        out = subprocess.check_output(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate,duration",
                "-show_entries", "format=duration", "-of", "json", str(abs_path),
            ],
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        data = json.loads(out.decode("utf-8"))
        st0 = (data.get("streams") or [{}])[0]
        fmt = data.get("format") or {}
        dur = float(st0.get("duration") or fmt.get("duration") or 0.0)
        fps_str = st0.get("r_frame_rate") or "24/1"
        if "/" in fps_str:
            num, den = fps_str.split("/", 1)
            fps = float(num) / max(1.0, float(den))
        else:
            fps = float(fps_str)
        w, h = int(st0.get("width") or 0), int(st0.get("height") or 0)
        res = f"{w}x{h}" if w and h else ""
        return dur, fps, res
    except Exception:
        return 0.0, 24.0, ""


def _analyze_image(abs_path: Path) -> dict[str, Any]:
    with Image.open(abs_path) as img:
        w, h = img.size
        brightness, hex_col = _color_and_brightness_from_pil(img)
        # Edge density gives a mild visual complexity / perceived energy score (2.5 - 5.5)
        edges = img.convert("L").resize((128, 72)).filter(ImageFilter.FIND_EDGES)
        epix = edges.tobytes()
        avg_edge = sum(epix) / max(1, len(epix))
        energy = round(max(2.0, min(6.0, 2.2 + (avg_edge / 38.0) * 3.2)), 2)
    return {
        "auto_motion_energy": energy,
        "motion_curve": [],
        "best_in_sec": 0.0,
        "usable_start_sec": 0.0,
        "usable_end_sec": None,
        "avg_brightness": brightness,
        "dominant_color": hex_col,
        "resolution": f"{w}x{h}",
    }


def _analyze_video_cv2(abs_path: Path) -> dict[str, Any]:
    cap = cv2.VideoCapture(str(abs_path))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV kan video niet openen: {abs_path.name}")

    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 0)
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 0)
    duration = (frame_count / fps) if (fps > 0 and frame_count > 0) else 0.0

    if duration <= 0 or fps <= 0:
        f_dur, f_fps, f_res = _ffprobe_video_meta(abs_path)
        duration = duration or f_dur
        fps = fps or f_fps or 24.0
        if not w and "x" in f_res:
            w, h = map(int, f_res.split("x"))

    step_sec = 0.25
    frame_step = max(1, int(round(fps * step_sec))) if fps > 0 else 6

    prev_gray = None
    motion_curve: list[dict[str, float]] = []
    lumas: list[float] = []
    color_samples: list[tuple[float, float, float]] = []

    idx = 0
    while True:
        ret, frame = cap.read()
        if not ret:
            break
        if idx % frame_step == 0:
            t_sec = round(idx / max(1.0, fps), 3)
            small = cv2.resize(frame, (128, 72))
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                mad = float(np.mean(np.abs(gray.astype(np.float32) - prev_gray.astype(np.float32))))
                # Map typical MAD (0..38) to 1.0..10.0
                m_score = round(max(1.0, min(10.0, 1.0 + (mad / 32.0) * 9.0)), 2)
                motion_curve.append({"t": t_sec, "v": m_score})
            else:
                motion_curve.append({"t": 0.0, "v": 2.0})
            prev_gray = gray

            rgb_mean = np.mean(small[:, :, ::-1], axis=(0, 1))
            r, g, b = float(rgb_mean[0]), float(rgb_mean[1]), float(rgb_mean[2])
            lumas.append((0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0)
            color_samples.append((r, g, b))
        idx += 1

    cap.release()
    if duration <= 0 and idx > 0 and fps > 0:
        duration = idx / fps

    auto_energy = round(
        sum(p["v"] for p in motion_curve) / max(1, len(motion_curve)), 2
    ) if motion_curve else 3.5

    avg_b = round(sum(lumas) / max(1, len(lumas)), 4) if lumas else 0.5
    if color_samples:
        mr = sum(c[0] for c in color_samples) / len(color_samples)
        mg = sum(c[1] for c in color_samples) / len(color_samples)
        mb = sum(c[2] for c in color_samples) / len(color_samples)
        dom_hex = _rgb_to_hex(mr, mg, mb)
    else:
        dom_hex = "#333344"

    return {
        "auto_motion_energy": auto_energy,
        "motion_curve": motion_curve,
        "best_in_sec": _best_in_point(motion_curve, duration),
        "usable_start_sec": 0.0,
        "usable_end_sec": round(duration, 3) if duration > 0 else None,
        "avg_brightness": avg_b,
        "dominant_color": dom_hex,
        "duration_sec": round(duration, 3) if duration > 0 else None,
        "fps": round(fps, 3) if fps > 0 else None,
        "resolution": f"{w}x{h}" if w and h else "",
    }


def _analyze_video_pyav(abs_path: Path) -> dict[str, Any]:
    if not HAS_PYAV:
        raise RuntimeError("Noch OpenCV noch PyAV is beschikbaar om video te analyseren.")

    motion_curve: list[dict[str, float]] = []
    lumas: list[float] = []
    color_samples: list[tuple[float, float, float]] = []

    with av.open(str(abs_path)) as container:
        vstream = next((s for s in container.streams if s.type == "video"), None)
        if vstream is None:
            raise RuntimeError(f"Geen videostream in {abs_path.name}")
        fps = float(vstream.average_rate) if vstream.average_rate else 24.0
        w = int(vstream.codec_context.width or 0)
        h = int(vstream.codec_context.height or 0)
        duration = (
            float(vstream.duration * vstream.time_base)
            if (vstream.duration and vstream.time_base)
            else (float(container.duration) / av.time_base if container.duration else 0.0)
        )

        next_sample_t = 0.0
        prev_bytes: bytes | None = None
        last_t = 0.0

        for frame in container.decode(vstream):
            t = float(frame.time) if frame.time is not None else last_t + (1.0 / max(1.0, fps))
            last_t = t
            if t + 1e-6 < next_sample_t:
                continue
            next_sample_t = t + 0.25

            pil_img = frame.to_image().resize((96, 54), Image.Resampling.BILINEAR)
            gray_bytes = pil_img.convert("L").tobytes()
            if prev_bytes is not None:
                mad = sum(abs(a - b) for a, b in zip(gray_bytes, prev_bytes)) / len(gray_bytes)
                m_score = round(max(1.0, min(10.0, 1.0 + (mad / 32.0) * 9.0)), 2)
                motion_curve.append({"t": round(t, 3), "v": m_score})
            else:
                motion_curve.append({"t": round(t, 3), "v": 2.0})
            prev_bytes = gray_bytes

            rgb_bytes = pil_img.convert("RGB").resize((24, 24), Image.Resampling.BILINEAR).tobytes()
            n_px = len(rgb_bytes) // 3
            sr = sum(rgb_bytes[0::3]) / max(1, n_px)
            sg = sum(rgb_bytes[1::3]) / max(1, n_px)
            sb = sum(rgb_bytes[2::3]) / max(1, n_px)
            lumas.append((0.2126 * sr + 0.7152 * sg + 0.0722 * sb) / 255.0)
            color_samples.append((sr, sg, sb))

        if duration <= 0.0:
            duration = last_t + (1.0 / max(1.0, fps))

    auto_energy = round(
        sum(p["v"] for p in motion_curve) / max(1, len(motion_curve)), 2
    ) if motion_curve else 3.5
    avg_b = round(sum(lumas) / max(1, len(lumas)), 4) if lumas else 0.5
    if color_samples:
        mr = sum(c[0] for c in color_samples) / len(color_samples)
        mg = sum(c[1] for c in color_samples) / len(color_samples)
        mb = sum(c[2] for c in color_samples) / len(color_samples)
        dom_hex = _rgb_to_hex(mr, mg, mb)
    else:
        dom_hex = "#333344"

    return {
        "auto_motion_energy": auto_energy,
        "motion_curve": motion_curve,
        "best_in_sec": _best_in_point(motion_curve, duration),
        "usable_start_sec": 0.0,
        "usable_end_sec": round(duration, 3) if duration > 0 else None,
        "avg_brightness": avg_b,
        "dominant_color": dom_hex,
        "duration_sec": round(duration, 3) if duration > 0 else None,
        "fps": round(fps, 3) if fps > 0 else None,
        "resolution": f"{w}x{h}" if w and h else "",
    }


def analyze_media_asset(abs_path: Path, media_type: str) -> dict[str, Any]:
    """Analyze a video or still image cleanly, returning motion, color, brightness & best in-point."""
    p = Path(abs_path)
    if not p.exists():
        return {"error": f"Bestand niet gevonden: {p}"}
    try:
        if media_type == "image":
            return _analyze_image(p)
        if HAS_CV2:
            try:
                return _analyze_video_cv2(p)
            except Exception as cv_exc:
                if HAS_PYAV:
                    return _analyze_video_pyav(p)
                raise cv_exc
        return _analyze_video_pyav(p)
    except Exception as exc:
        return {"error": str(exc)}


_THUMB_MEM_CACHE: dict[str, tuple[float, str]] = {}
_MINI_PREVIEW_MEM_CACHE: dict[str, tuple[float, str]] = {}


def get_or_create_thumbnail_b64(
    abs_path: Path,
    media_type: str,
    file_id: str,
    thumbs_dir: Path | None = None,
    size: tuple[int, int] = (160, 90),
) -> str:
    """Return a cached 16:9 JPEG data-URI thumbnail using FFmpeg, OpenCV, PyAV, and macOS QuickLook."""
    import base64
    import tempfile
    from PIL import ImageOps
    import config

    t_dir = Path(thumbs_dir) if thumbs_dir is not None else config.THUMBS_CACHE_DIR
    safe_id = "".join(ch for ch in str(file_id) if ch.isalnum() or ch in ("_", "-")) or "clip"
    thumb_path = t_dir / f"{safe_id}.jpg"
    src = Path(abs_path)

    src_mtime = 0.0
    try:
        if src.exists():
            src_mtime = float(src.stat().st_mtime)
    except OSError:
        src_mtime = 0.0

    mem_key = f"{thumb_path.resolve()}::{size[0]}x{size[1]}"
    cached_mem = _THUMB_MEM_CACHE.get(mem_key)
    if cached_mem is not None and cached_mem[0] == src_mtime and cached_mem[1]:
        return cached_mem[1]

    try:
        if thumb_path.exists() and thumb_path.stat().st_size > 100:
            raw = thumb_path.read_bytes()
            uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
            _THUMB_MEM_CACHE[mem_key] = (src_mtime, uri)
            return uri
    except OSError:
        pass

    if not src.exists():
        return ""

    if media_type != "image":
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
                if Path(cand).exists():
                    ffmpeg_bin = cand
                    break
        if ffmpeg_bin:
            t_dir.mkdir(parents=True, exist_ok=True)
            for ss_val in ("0.35", "0.0"):
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-ss",
                            ss_val,
                            "-i",
                            str(src),
                            "-frames:v",
                            "1",
                            "-vf",
                            f"scale={size[0]}:{size[1]}:force_original_aspect_ratio=increase,crop={size[0]}:{size[1]}",
                            "-q:v",
                            "4",
                            str(thumb_path),
                        ],
                        capture_output=True,
                        timeout=10,
                        check=False,
                    )
                    if thumb_path.exists() and thumb_path.stat().st_size > 100:
                        raw = thumb_path.read_bytes()
                        uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
                        _THUMB_MEM_CACHE[mem_key] = (src_mtime, uri)
                        return uri
                except Exception:
                    pass
                try:
                    if thumb_path.exists() and thumb_path.stat().st_size <= 100:
                        thumb_path.unlink(missing_ok=True)
                except OSError:
                    pass

    pil_frame: Image.Image | None = None
    if media_type == "image":
        try:
            with Image.open(src) as img:
                pil_frame = img.convert("RGB")
        except Exception:
            pil_frame = None
    else:
        if pil_frame is None and HAS_CV2:
            try:
                cap = cv2.VideoCapture(str(src))
                try:
                    if cap.isOpened():
                        last_bgr = None
                        for _ in range(6):
                            ok, frame = cap.read()
                            if not ok or frame is None:
                                break
                            last_bgr = frame
                        if last_bgr is not None:
                            rgb_arr = np.ascontiguousarray(last_bgr[:, :, ::-1])
                            pil_frame = Image.fromarray(rgb_arr)
                finally:
                    cap.release()
            except Exception:
                pil_frame = None

        if pil_frame is None and HAS_PYAV:
            try:
                with av.open(str(src)) as container:
                    vstream = next((s for s in container.streams if s.type == "video"), None)
                    if vstream is not None:
                        last_img: Image.Image | None = None
                        for idx, frame in enumerate(container.decode(vstream)):
                            last_img = frame.to_image()
                            if idx >= 6:
                                break
                        pil_frame = last_img
            except Exception:
                pil_frame = None

        if pil_frame is None and Path("/usr/bin/qlmanage").exists():
            try:
                with tempfile.TemporaryDirectory() as tmp_d:
                    subprocess.run(
                        ["/usr/bin/qlmanage", "-t", "-s", "240", "-o", tmp_d, str(src)],
                        capture_output=True,
                        timeout=10,
                        check=False,
                    )
                    pngs = list(Path(tmp_d).glob("*.png"))
                    if pngs:
                        with Image.open(pngs[0]) as ql_img:
                            pil_frame = ql_img.convert("RGB")
            except Exception:
                pil_frame = None

    if pil_frame is None:
        return ""

    try:
        fitted = ImageOps.fit(pil_frame.convert("RGB"), size, method=Image.Resampling.BILINEAR)
        t_dir.mkdir(parents=True, exist_ok=True)
        fitted.save(thumb_path, format="JPEG", quality=74)
        if not thumb_path.exists() or thumb_path.stat().st_size <= 100:
            thumb_path.unlink(missing_ok=True)
            return ""
        raw = thumb_path.read_bytes()
        uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
        _THUMB_MEM_CACHE[mem_key] = (src_mtime, uri)
        return uri
    except Exception:
        return ""


def get_or_create_mini_preview_b64(
    abs_path: Path,
    media_type: str,
    file_id: str,
    cache_dir: Path | None = None,
    max_sec: float = 4.0,
    width: int = 384,
) -> str:
    """Return a cached compact base64 MP4 (or JPEG for stills) data-URI for instant sorter click-preview."""
    import base64
    from fractions import Fraction
    import config

    src = Path(abs_path)
    safe_id = "".join(ch for ch in str(file_id) if ch.isalnum() or ch in ("_", "-")) or "clip"
    c_dir = Path(cache_dir) if cache_dir is not None else (config.CACHE_DIR / "mini_previews")
    c_dir.mkdir(parents=True, exist_ok=True)

    if media_type == "image":
        return get_or_create_thumbnail_b64(
            src,
            "image",
            f"{safe_id}_still",
            thumbs_dir=c_dir,
            size=(480, 270),
        )

    mp4_path = c_dir / f"{safe_id}.mp4"
    src_mtime = 0.0
    try:
        if src.exists():
            src_mtime = float(src.stat().st_mtime)
    except OSError:
        src_mtime = 0.0

    mem_key = f"{mp4_path.resolve()}::{int(width)}::{float(max_sec):.2f}"
    cached_mem = _MINI_PREVIEW_MEM_CACHE.get(mem_key)
    if cached_mem is not None and cached_mem[0] == src_mtime and cached_mem[1]:
        return cached_mem[1]

    max_bytes = 2_500_000
    try:
        if mp4_path.exists() and mp4_path.stat().st_size > 500 and mp4_path.stat().st_mtime >= src_mtime:
            raw = mp4_path.read_bytes()
            if len(raw) <= max_bytes:
                uri = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
                _MINI_PREVIEW_MEM_CACHE[mem_key] = (src_mtime, uri)
                return uri
    except OSError:
        pass

    if not src.exists():
        return ""

    out_w = max(160, int(width) // 2 * 2)
    dur_cap = max(0.5, float(max_sec))

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
            if Path(cand).exists():
                ffmpeg_bin = cand
                break

    if ffmpeg_bin:
        try:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src),
                    "-t",
                    f"{dur_cap:.2f}",
                    "-vf",
                    f"scale={out_w}:-2",
                    "-r",
                    "20",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "28",
                    "-pix_fmt",
                    "yuv420p",
                    "-an",
                    "-movflags",
                    "+faststart",
                    str(mp4_path),
                ],
                capture_output=True,
                timeout=20,
                check=False,
            )
            if mp4_path.exists() and mp4_path.stat().st_size > 500:
                raw = mp4_path.read_bytes()
                if len(raw) <= max_bytes:
                    uri = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
                    _MINI_PREVIEW_MEM_CACHE[mem_key] = (src_mtime, uri)
                    return uri
        except Exception:
            pass
        try:
            if mp4_path.exists() and mp4_path.stat().st_size <= 500:
                mp4_path.unlink(missing_ok=True)
        except OSError:
            pass

    if HAS_PYAV:
        try:
            with av.open(str(src)) as in_c:
                vstream = next((s for s in in_c.streams if s.type == "video"), None)
                if vstream is not None:
                    src_w = int(vstream.codec_context.width or out_w)
                    src_h = int(vstream.codec_context.height or int(out_w * 9 / 16))
                    out_h = max(90, int(round(src_h * out_w / max(1, src_w))) // 2 * 2)
                    target_fps = 20
                    max_frames = max(1, int(round(dur_cap * target_fps)))
                    step_t = 1.0 / float(target_fps)
                    next_t = 0.0
                    written = 0

                    with av.open(str(mp4_path), mode="w", format="mp4") as out_c:
                        codec_name = "libx264"
                        try:
                            out_stream = out_c.add_stream(codec_name, rate=target_fps)
                        except Exception:
                            out_stream = out_c.add_stream("mpeg4", rate=target_fps)
                        out_stream.width = out_w
                        out_stream.height = out_h
                        out_stream.pix_fmt = "yuv420p"
                        out_stream.time_base = Fraction(1, target_fps)
                        if out_stream.codec_context.name == "libx264":
                            out_stream.codec_context.options = {"preset": "ultrafast", "crf": "28"}

                        last_t = 0.0
                        in_fps = float(vstream.average_rate) if vstream.average_rate else 24.0
                        for frame in in_c.decode(vstream):
                            t_val = float(frame.time) if frame.time is not None else last_t + (1.0 / max(1.0, in_fps))
                            last_t = t_val
                            if t_val > dur_cap + 0.05 or written >= max_frames:
                                break
                            if t_val + 1e-6 < next_t:
                                continue
                            next_t += step_t
                            pil_img = frame.to_image().convert("RGB").resize((out_w, out_h), Image.Resampling.BILINEAR)
                            vf = av.VideoFrame.from_image(pil_img)
                            vf.pts = written
                            for pkt in out_stream.encode(vf):
                                out_c.mux(pkt)
                            written += 1

                        for pkt in out_stream.encode():
                            out_c.mux(pkt)

            if mp4_path.exists() and mp4_path.stat().st_size > 500:
                raw = mp4_path.read_bytes()
                if len(raw) <= max_bytes:
                    uri = "data:video/mp4;base64," + base64.b64encode(raw).decode("ascii")
                    _MINI_PREVIEW_MEM_CACHE[mem_key] = (src_mtime, uri)
                    return uri
        except Exception:
            try:
                mp4_path.unlink(missing_ok=True)
            except OSError:
                pass

    return ""


