"""Fast cached media path resolution and 160x90 JPEG thumbnail generation for stills & videos."""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from typing import Any

from PIL import Image, ImageOps

import config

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

IMAGE_EXTS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}
)
VIDEO_EXTS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi"}
)
STILL_MEDIA_TYPES: frozenset[str] = frozenset({"image", "still", "photo"})

_THUMB_MEM_LOCK = threading.Lock()
_THUMB_B64_MEM_CACHE: dict[str, str] = {}
_THUMB_MAX_MEM_ENTRIES = 1024


def is_icloud_documents_path(path: Path) -> bool:
    """Return True when ``path`` lives inside macOS iCloud-synced Documents or Mobile Documents."""
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        resolved = Path(path).expanduser()

    parts_lower = {p.lower() for p in resolved.parts}
    if "mobile documents" in parts_lower or "com~apple~clouddocs" in parts_lower:
        return True

    home = Path.home().resolve()
    docs_dir = home / "Documents"
    icloud_docs = home / "Library" / "Mobile Documents" / "com~apple~CloudDocs" / "Documents"
    try:
        in_docs = resolved == docs_dir or docs_dir in resolved.parents
    except Exception:
        in_docs = False
    return bool(in_docs and icloud_docs.exists())


def get_local_thumb_cache_dir(cache_dir: Path | None = None) -> Path:
    """Return a fast local `.thumb_cache` directory (outside iCloud Drive when Documents is synced)."""
    if cache_dir is not None:
        return Path(cache_dir).expanduser().resolve()
    if os.environ.get("AI_VAULT_DIR", "").strip():
        return (config.CATALOG_DIR / ".thumb_cache").resolve()
    if is_icloud_documents_path(config.CATALOG_DIR):
        return (Path.home() / ".ai_music_video_vault" / ".thumb_cache").resolve()
    return (config.CATALOG_DIR / ".thumb_cache").resolve()


def is_image_file(file_path: str | Path, media_type: str | None = None) -> bool:
    """Detect whether a media asset is a still image based on media_type or file extension."""
    mtype = str(media_type or "").strip().lower()
    if mtype in STILL_MEDIA_TYPES:
        return True
    if mtype == "video":
        return False
    ext = Path(str(file_path or "")).suffix.lower()
    return ext in IMAGE_EXTS


def resolve_media_path(
    file_path: str | Path | None,
    vault_dir: Path | None = None,
) -> Path:
    """Resolve a vault-relative or absolute media path deterministically to an absolute Path."""
    v_dir = (
        Path(vault_dir).expanduser().resolve()
        if vault_dir is not None
        else config.VAULT_DIR.expanduser().resolve()
    )
    raw = str(file_path or "").strip()
    if not raw:
        return v_dir

    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        resolved_abs = candidate.resolve()
        if resolved_abs.exists():
            return resolved_abs
        # If an absolute path from another location fails, try vault-relative suffix if present
        rel_try = (v_dir / raw.lstrip("/")).resolve()
        if rel_try.exists():
            return rel_try
        return resolved_abs

    clean_rel = raw.lstrip("/")
    direct = (v_dir / clean_rel).resolve()
    if direct.exists():
        return direct

    # Safe fallback: locate by basename inside standard vault media directories
    basename = Path(clean_rel).name
    if basename:
        for subdir in (
            v_dir / "02_stills_keyframes",
            v_dir / "03_video_clips" / "uncategorized_broll",
            v_dir / "03_video_clips",
            v_dir / "00_inbox",
            v_dir / "01_references" / "characters",
            v_dir / "01_references" / "environments",
            v_dir / "01_references" / "style_looks",
            v_dir / "05_exports",
        ):
            alt = (subdir / basename).resolve()
            if alt.is_file():
                return alt

    return direct


def _find_ffmpeg_bin() -> str | None:
    ffmpeg_bin = shutil.which("ffmpeg")
    if ffmpeg_bin:
        return ffmpeg_bin
    for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(cand).exists():
            return cand
    return None


def _extract_bright_video_frame_cv2(src: Path) -> Image.Image | None:
    """Extract the first bright/non-black frame from a video using OpenCV."""
    if not HAS_CV2:
        return None
    cap = None
    try:
        cap = cv2.VideoCapture(str(src))
        if not cap.isOpened():
            return None
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 24.0)
        if fps <= 0.0 or fps > 240.0:
            fps = 24.0
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        duration = (frame_count / fps) if frame_count > 0 else 0.0

        # Sample early timestamps to skip initial black fade-in frames quickly
        sample_secs = [0.2, 0.5, 1.0, 1.8, 0.0]
        if duration > 0.0:
            sample_secs = [min(s, max(0.0, duration * 0.6)) for s in sample_secs]

        best_bgr = None
        best_luma = -1.0
        seen_frames: set[int] = set()

        for t_sec in sample_secs:
            f_idx = max(0, int(round(t_sec * fps)))
            if f_idx in seen_frames:
                continue
            seen_frames.add(f_idx)
            cap.set(cv2.CAP_PROP_POS_FRAMES, f_idx)
            ok, frame = cap.read()
            if not ok or frame is None or frame.size == 0:
                continue
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            luma = float(np.mean(gray))
            if luma > best_luma:
                best_luma = luma
                best_bgr = frame
            if luma >= 20.0:
                break

        # Sequential fallback if seeking wasn't supported by container
        if best_bgr is None:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            for idx in range(24):
                ok, frame = cap.read()
                if not ok or frame is None or frame.size == 0:
                    break
                if idx % 3 != 0 and best_bgr is not None:
                    continue
                gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                luma = float(np.mean(gray))
                if luma > best_luma:
                    best_luma = luma
                    best_bgr = frame
                if luma >= 20.0:
                    break

        if best_bgr is not None:
            rgb_arr = np.ascontiguousarray(best_bgr[:, :, ::-1])
            return Image.fromarray(rgb_arr)
    except Exception:
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
    return None


def _extract_video_thumb_ffmpeg(
    src: Path,
    thumb_path: Path,
    size: tuple[int, int],
) -> bool:
    """Generate a bright-frame JPEG thumbnail via FFmpeg's thumbnail filter with fast fallback."""
    ffmpeg_bin = _find_ffmpeg_bin()
    if not ffmpeg_bin:
        return False

    w, h = int(size[0]), int(size[1])
    tmp_path = thumb_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.jpg")
    vf_scale = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}"
    attempts = [
        ["-ss", "0.25", "-i", str(src), "-vf", f"thumbnail=n=24,{vf_scale}", "-frames:v", "1"],
        ["-ss", "0.35", "-i", str(src), "-vf", vf_scale, "-frames:v", "1"],
        ["-i", str(src), "-vf", vf_scale, "-frames:v", "1"],
    ]
    for args in attempts:
        try:
            subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    *args,
                    "-q:v",
                    "4",
                    str(tmp_path),
                ],
                capture_output=True,
                timeout=10,
                check=False,
            )
            if tmp_path.exists() and tmp_path.stat().st_size > 100:
                os.replace(tmp_path, thumb_path)
                return True
        except Exception:
            pass
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    return False


def _extract_video_frame_pyav(src: Path) -> Image.Image | None:
    if not HAS_PYAV:
        return None
    try:
        with av.open(str(src)) as container:
            vstream = next((s for s in container.streams if s.type == "video"), None)
            if vstream is None:
                return None
            best_img: Image.Image | None = None
            best_luma = -1.0
            for idx, frame in enumerate(container.decode(vstream)):
                if idx > 20:
                    break
                if idx % 3 != 0 and best_img is not None:
                    continue
                img = frame.to_image().convert("RGB")
                small = img.convert("L").resize((24, 14), Image.Resampling.BILINEAR)
                raw = small.tobytes()
                luma = sum(raw) / max(1, len(raw))
                if luma > best_luma:
                    best_luma = luma
                    best_img = img
                if luma >= 20.0:
                    break
            return best_img
    except Exception:
        return None


def _extract_video_frame_qlmanage(src: Path) -> Image.Image | None:
    if not Path("/usr/bin/qlmanage").exists():
        return None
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
                    return ql_img.convert("RGB")
    except Exception:
        return None
    return None


def get_media_thumbnail_path(
    file_path: str | Path,
    *,
    vault_dir: Path | None = None,
    cache_dir: Path | None = None,
    size: tuple[int, int] = (160, 90),
    media_type: str | None = None,
) -> Path | None:
    """Return the local cached 160x90 JPEG thumbnail Path for any still image or video clip."""
    src = resolve_media_path(file_path, vault_dir=vault_dir)
    try:
        if not src.is_file():
            return None
        st = src.stat()
        if st.st_size <= 0:
            return None
    except OSError:
        return None

    w, h = max(16, int(size[0])), max(16, int(size[1]))
    sig_raw = f"{src}|{w}x{h}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8", errors="ignore")
    cache_key = hashlib.sha1(sig_raw).hexdigest()[:24]

    t_dir = get_local_thumb_cache_dir(cache_dir=cache_dir)
    thumb_path = t_dir / f"{cache_key}.jpg"

    try:
        if thumb_path.exists() and thumb_path.stat().st_size > 100:
            return thumb_path
    except OSError:
        pass

    try:
        t_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None

    pil_frame: Image.Image | None = None
    if is_image_file(src, media_type=media_type):
        try:
            with Image.open(src) as img:
                pil_frame = ImageOps.exif_transpose(img).convert("RGB")
        except Exception:
            pil_frame = None
    else:
        # Video: try fast OpenCV bright-frame extraction first, then FFmpeg, then PyAV / QuickLook
        pil_frame = _extract_bright_video_frame_cv2(src)
        if pil_frame is None:
            if _extract_video_thumb_ffmpeg(src, thumb_path, (w, h)):
                return thumb_path
            pil_frame = _extract_video_frame_pyav(src) or _extract_video_frame_qlmanage(src)

    if pil_frame is None:
        return None

    tmp_path = thumb_path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp.jpg")
    try:
        fitted = ImageOps.fit(pil_frame.convert("RGB"), (w, h), method=Image.Resampling.BILINEAR)
        fitted.save(tmp_path, format="JPEG", quality=78, optimize=True)
        if not tmp_path.exists() or tmp_path.stat().st_size <= 100:
            tmp_path.unlink(missing_ok=True)
            return None
        os.replace(tmp_path, thumb_path)
        return thumb_path
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        return None


def get_media_thumbnail_b64(
    file_path: str | Path,
    *,
    vault_dir: Path | None = None,
    cache_dir: Path | None = None,
    size: tuple[int, int] = (160, 90),
    media_type: str | None = None,
) -> str:
    """Return a cached `data:image/jpeg;base64,...` 160x90 thumbnail URI for any still or video."""
    src = resolve_media_path(file_path, vault_dir=vault_dir)
    try:
        if not src.is_file():
            return ""
        st = src.stat()
        if st.st_size <= 0:
            return ""
    except OSError:
        return ""

    w, h = max(16, int(size[0])), max(16, int(size[1]))
    mem_key = f"{src}|{w}x{h}|{st.st_mtime_ns}|{st.st_size}"
    with _THUMB_MEM_LOCK:
        cached = _THUMB_B64_MEM_CACHE.get(mem_key)
        if cached:
            return cached

    thumb_path = get_media_thumbnail_path(
        src,
        vault_dir=vault_dir,
        cache_dir=cache_dir,
        size=(w, h),
        media_type=media_type,
    )
    if thumb_path is None:
        return ""

    try:
        raw = thumb_path.read_bytes()
        if len(raw) <= 100:
            return ""
        uri = "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
    except OSError:
        return ""

    with _THUMB_MEM_LOCK:
        if len(_THUMB_B64_MEM_CACHE) >= _THUMB_MAX_MEM_ENTRIES:
            _THUMB_B64_MEM_CACHE.clear()
        _THUMB_B64_MEM_CACHE[mem_key] = uri
    return uri
