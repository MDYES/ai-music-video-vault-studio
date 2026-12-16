"""Bulletproof ingest pipeline for Downloads (macOS Shortcuts) & 00_inbox into AI Video Vault."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image

import config
import db
from video_analyzer import analyze_media_asset

VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
AI_KEYWORDS = (
    "kling",
    "flow",
    "google_flow",
    "googleflow",
    "veo",
    "kaiber",
    "imagen",
    "whisk",
    "nanobanana",
    "nano_banana",
    "image_",
    "midjourney",
    "runway",
    "sora",
    "luma",
    "hyperframes",
)


def notify(title: str, msg: str) -> None:
    """Display macOS notification cleanly if osascript is present (no-op on Linux)."""
    if not shutil.which("osascript"):
        return
    clean_title = str(title).replace("\\", "\\\\").replace('"', "'").replace("\n", " ")[:120]
    clean_msg = str(msg).replace("\\", "\\\\").replace('"', "'").replace("\n", " ")[:240]
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{clean_msg}" with title "{clean_title}"'],
            check=False,
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass


def calculate_sha256(filepath: Path) -> str:
    sha256 = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def get_video_metadata(filepath: Path) -> tuple[float, float, str]:
    """Read (duration_sec, fps, resolution) via ffprobe, with format-level fallback."""
    ffprobe = "/opt/homebrew/bin/ffprobe"
    if not Path(ffprobe).exists():
        ffprobe = shutil.which("ffprobe") or ""
    if ffprobe:
        try:
            res = subprocess.run(
                [
                    ffprobe,
                    "-v",
                    "quiet",
                    "-print_format",
                    "json",
                    "-show_streams",
                    "-show_format",
                    str(filepath),
                ],
                capture_output=True,
                text=True,
                timeout=12,
            )
            data = json.loads(res.stdout or "{}")
            fmt_dur = float((data.get("format") or {}).get("duration") or 0.0)
            for stream in data.get("streams") or []:
                if stream.get("codec_type") == "video":
                    dur = float(stream.get("duration") or fmt_dur or 0.0)
                    w = int(stream.get("width") or 0)
                    h = int(stream.get("height") or 0)
                    fps_raw = str(stream.get("r_frame_rate") or "24/1")
                    if "/" in fps_raw:
                        num, den = fps_raw.split("/", 1)
                        fps = round(float(num) / float(den), 2) if float(den) != 0 else 24.0
                    else:
                        fps = round(float(fps_raw), 2)
                    res_str = f"{w}x{h}" if (w > 0 and h > 0) else "unknown"
                    return dur, fps, res_str
        except Exception:
            pass
    return 0.0, 24.0, "unknown"


def get_image_resolution(filepath: Path) -> str:
    try:
        with Image.open(filepath) as img:
            w, h = img.size
            if w > 0 and h > 0:
                return f"{w}x{h}"
    except Exception:
        pass
    return "unknown"


def detect_platform(filename_lower: str) -> str:
    if "kling" in filename_lower:
        return "kling"
    if "flow" in filename_lower or "veo" in filename_lower:
        return "google_flow"
    if "kaiber" in filename_lower:
        return "kaiber"
    if "midjourney" in filename_lower:
        return "midjourney"
    if "runway" in filename_lower:
        return "runway"
    if "sora" in filename_lower:
        return "sora"
    if "luma" in filename_lower:
        return "luma"
    if "imagen" in filename_lower or "whisk" in filename_lower or "nanobanana" in filename_lower:
        return "google_imagen"
    return "archive"


def extract_words_from_filename(stem: str) -> list[str]:
    words = re.split(r"[_\-\s\.]+", stem.lower())
    stopwords = {
        "mp4", "png", "jpg", "jpeg", "mov", "webm", "copy", "final", "def",
        "v1", "v2", "v3", "kling", "flow", "veo", "kaiber", "creation", "video", "image",
    }
    return [w for w in words if len(w) > 2 and not w.isdigit() and w not in stopwords]


def parse_prompt_insights(prompt_text: str, clean_stem: str, raw_stem: str) -> tuple[str, str]:
    combined_text = f"{prompt_text} {raw_stem}".lower()
    camera_move = "unknown"
    moves = [
        "tracking shot", "tracking", "push in", "pull out", "pan left", "pan right",
        "tilt", "zoom in", "zoom out", "fpv", "drone", "handheld", "static", "closeup", "close-up",
    ]
    for m in moves:
        if m in combined_text:
            camera_move = m.replace(" ", "_").replace("-", "_")
            break

    mentions = re.findall(r"@\w+", combined_text)
    img_refs = re.findall(r"image_\d+\.(?:png|jpg|jpeg|webp)", combined_text)
    name_words = extract_words_from_filename(raw_stem)
    extracted = list(dict.fromkeys([w for w in ([clean_stem] + mentions + img_refs + name_words) if w]))
    return camera_move, ", ".join(extracted)


def sanitize_name(name: str) -> str:
    clean = "".join(c if c.isalnum() or c in "._-" else "_" for c in name.lower())
    clean = re.sub(r"_+", "_", clean).strip("_")
    for prefix in ("kling_", "flow_", "veo_", "kaiber_"):
        if clean.startswith(prefix):
            clean = clean[len(prefix):]
    clean = clean.strip("_") or "clip"
    return clean[:60]


def _resolve_unique_dest(dest_dir: Path, stem_name: str, ext: str, file_hash: str) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidate = dest_dir / f"{stem_name}{ext}"
    if not candidate.exists():
        return candidate
    candidate_h = dest_dir / f"{stem_name}_{file_hash[:6]}{ext}"
    if not candidate_h.exists():
        return candidate_h
    idx = 2
    while True:
        cand_n = dest_dir / f"{stem_name}_{file_hash[:6]}_{idx}{ext}"
        if not cand_n.exists():
            return cand_n
        idx += 1


def _find_sidecar(src_path: Path) -> Path | None:
    """Locate .txt sidecar even if case differs (.txt / .TXT)."""
    direct = src_path.with_suffix(".txt")
    if direct.exists() and direct.is_file():
        return direct
    upper = src_path.with_suffix(".TXT")
    if upper.exists() and upper.is_file():
        return upper
    return None


def _process_folder(
    source_folder: Path,
    conn: Any,
    vault_dir: Path,
    filter_ai_only: bool = False,
    recursive: bool = True,
    is_archive_inbox: bool = False,
    notify_mac: bool = True,
) -> tuple[int, int, int, list[str]]:
    if not source_folder.exists():
        return 0, 0, 0, []

    c = conn.cursor()
    ingested = 0
    duplicates = 0
    audio_moved = 0
    errors: list[str] = []

    raw_items = list(source_folder.rglob("*")) if recursive else list(source_folder.iterdir())
    # Deterministic sorted order so batch runs are predictable
    items = sorted(p for p in raw_items if p.is_file() and not p.name.startswith("."))

    for src_path in items:
        ext = src_path.suffix.lower()

        # Audio files dropped in 00_inbox move straight to 04_audio_stems
        if is_archive_inbox and ext in config.SUPPORTED_AUDIO_EXTS:
            try:
                f_hash = calculate_sha256(src_path)
                audio_dir = vault_dir / "04_audio_stems"
                dest_audio = _resolve_unique_dest(audio_dir, src_path.stem, ext, f_hash)
                shutil.move(str(src_path), str(dest_audio))
                audio_moved += 1
            except Exception as exc:
                errors.append(f"Audio move fout ({src_path.name}): {exc}")
            continue

        if ext not in VIDEO_EXTS and ext not in IMAGE_EXTS:
            continue

        name_lower = src_path.name.lower()
        if filter_ai_only and not any(kw in name_lower for kw in AI_KEYWORDS):
            continue

        moved_media = False
        moved_sidecar = False
        dest_path: Path | None = None
        dest_sidecar: Path | None = None
        txt_sidecar = _find_sidecar(src_path)

        try:
            file_hash = calculate_sha256(src_path)
            existing = c.execute(
                "SELECT filename FROM media_assets WHERE file_hash = ?", (file_hash,)
            ).fetchone()

            if existing:
                msg = f"Duplicaat overgeslagen: bestaat al als {existing[0]}"
                print(msg)
                if notify_mac and not is_archive_inbox:
                    notify("AI Video Vault - Duplicaat", msg)
                src_path.unlink(missing_ok=True)
                if txt_sidecar and txt_sidecar.exists():
                    txt_sidecar.unlink(missing_ok=True)
                duplicates += 1
                continue

            media_type = "video" if ext in VIDEO_EXTS else "image"
            platform = detect_platform(name_lower)
            clean_stem = sanitize_name(src_path.stem)

            mtime = datetime.fromtimestamp(src_path.stat().st_mtime)
            timestamp = mtime.strftime("%Y%m%d_%H%M%S")
            short_time = mtime.strftime("%H%M%S")

            # Hash suffix guarantees zero UNIQUE file_id collisions even when batch files share mtime
            file_id = f"{media_type[:3]}_{timestamp}_{file_hash[:8]}"
            base_out_name = f"{platform}_{clean_stem}_{short_time}"

            if media_type == "video":
                dest_dir = vault_dir / "03_video_clips" / "uncategorized_broll"
                dur, fps, res = get_video_metadata(src_path)
            else:
                dest_dir = vault_dir / "02_stills_keyframes"
                dur, fps = 0.0, 24.0
                res = get_image_resolution(src_path)

            dest_path = _resolve_unique_dest(dest_dir, base_out_name, ext, file_hash)
            new_filename = dest_path.name

            if txt_sidecar and txt_sidecar.exists():
                prompt_text = txt_sidecar.read_text(encoding="utf-8", errors="replace").strip()
            elif is_archive_inbox:
                readable_title = src_path.stem.replace("_", " ").replace("-", " ").strip()
                prompt_text = f"[Archief-omschrijving: {readable_title}]"
            else:
                prompt_text = ""

            camera_move, tags = parse_prompt_insights(prompt_text, clean_stem, src_path.stem)

            # Move files cleanly first, then analyze & commit with rollback safety
            shutil.move(str(src_path), str(dest_path))
            moved_media = True
            dest_sidecar = dest_path.with_suffix(".txt")
            if txt_sidecar and txt_sidecar.exists():
                shutil.move(str(txt_sidecar), str(dest_sidecar))
                moved_sidecar = True
            elif prompt_text:
                dest_sidecar.write_text(prompt_text, encoding="utf-8")

            # Automatic motion, brightness & dominant color enrichment (PyAV/OpenCV + Pillow)
            analysis = analyze_media_asset(dest_path, media_type)
            if "error" in analysis:
                analysis = {}

            if media_type == "video" and dur <= 0.0 and analysis.get("duration_sec"):
                dur = float(analysis["duration_sec"])
            if media_type == "video" and (not res or res == "unknown") and analysis.get("resolution"):
                res = str(analysis["resolution"])
            if analysis.get("fps"):
                fps = float(analysis["fps"])
            if media_type == "image" and (not res or res == "unknown") and analysis.get("resolution"):
                res = str(analysis["resolution"])

            rel_path = str(dest_path.relative_to(vault_dir))
            now_iso = datetime.now().isoformat()

            c.execute(
                """
                INSERT INTO media_assets (
                    file_id, file_hash, filename, rel_path, media_type, platform, prompt,
                    duration_sec, fps, resolution, camera_move, tags, created_at,
                    auto_motion_energy, motion_curve_json, best_in_sec,
                    usable_start_sec, usable_end_sec, avg_brightness, dominant_color, analyzed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    file_hash,
                    new_filename,
                    rel_path,
                    media_type,
                    platform,
                    prompt_text,
                    dur,
                    fps,
                    res,
                    camera_move,
                    tags,
                    now_iso,
                    analysis.get("auto_motion_energy"),
                    json.dumps(analysis.get("motion_curve", [])),
                    analysis.get("best_in_sec", 0.0),
                    analysis.get("usable_start_sec", 0.0),
                    analysis.get("usable_end_sec"),
                    analysis.get("avg_brightness"),
                    analysis.get("dominant_color", ""),
                    now_iso if analysis else "",
                ),
            )
            conn.commit()
            ingested += 1
        except Exception as exc:
            conn.rollback()
            # Roll back file move if DB insert failed so nothing is lost or orphaned
            if moved_media and dest_path and dest_path.exists() and not src_path.exists():
                try:
                    shutil.move(str(dest_path), str(src_path))
                except Exception:
                    pass
            if moved_sidecar and dest_sidecar and dest_sidecar.exists() and txt_sidecar and not txt_sidecar.exists():
                try:
                    shutil.move(str(dest_sidecar), str(txt_sidecar))
                except Exception:
                    pass
            err_msg = f"Fout bij {src_path.name}: {exc}"
            errors.append(err_msg)

    if ingested > 0 or duplicates > 0:
        db.sync_json_and_sidecar(conn, vault_dir=vault_dir, json_path=vault_dir / "_catalog" / "catalog.json")
        print(f"{source_folder.name}: {ingested} nieuw opgeslagen, {duplicates} duplicaten overgeslagen.")

    return ingested, duplicates, audio_moved, errors


def run_ingest(
    downloads_dir: Path | None = None,
    vault_dir: Path | None = None,
    notify_mac: bool = True,
) -> dict[str, Any]:
    """Run full ingest from Downloads (AI files) + VAULT/00_inbox (recursive archive + audio stems)."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    d_dir = Path(downloads_dir).expanduser().resolve() if downloads_dir is not None else config.DOWNLOADS_DIR

    # Ensure standard vault directories exist under v_dir
    for folder in (
        "00_inbox",
        "01_references/characters",
        "01_references/environments",
        "01_references/style_looks",
        "02_stills_keyframes",
        "03_video_clips/uncategorized_broll",
        "04_audio_stems",
        "05_exports",
        "_catalog",
    ):
        (v_dir / folder).mkdir(parents=True, exist_ok=True)

    conn = db.get_conn(v_dir / "_catalog" / "catalog.db")
    try:
        ing_d, dup_d, _, err_d = _process_folder(
            d_dir,
            conn,
            vault_dir=v_dir,
            filter_ai_only=True,
            recursive=False,
            is_archive_inbox=False,
            notify_mac=notify_mac,
        )
        ing_i, dup_i, aud_i, err_i = _process_folder(
            v_dir / "00_inbox",
            conn,
            vault_dir=v_dir,
            filter_ai_only=False,
            recursive=True,
            is_archive_inbox=True,
            notify_mac=notify_mac,
        )
    finally:
        conn.close()

    total_ing = ing_d + ing_i
    total_dup = dup_d + dup_i
    all_errs = err_d + err_i

    if notify_mac and total_ing > 0:
        notify("AI Video Vault", f"{total_ing} nieuwe clip(s) opgeslagen!")
    if notify_mac and all_errs:
        notify("AI Video Vault - Waarschuwing", all_errs[0])

    return {
        "ingested": total_ing,
        "duplicates": total_dup,
        "audio_moved": aud_i,
        "errors": all_errs,
    }


def ingest_uploaded_media(
    conn: Any,
    uploaded_files: list[tuple[str, bytes]],
    vault_dir: Path | None = None,
    scene_label: str = "",
    prompt_text: str = "",
) -> dict[str, Any]:
    """Ingest media files uploaded via the UI into the Vault & SQLite with dedup and motion/color analysis."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    for folder in (
        "00_inbox",
        "01_references/characters",
        "01_references/environments",
        "01_references/style_looks",
        "02_stills_keyframes",
        "03_video_clips/uncategorized_broll",
        "04_audio_stems",
        "05_exports",
        "_catalog",
    ):
        (v_dir / folder).mkdir(parents=True, exist_ok=True)

    stage_dir = v_dir / "00_inbox" / f"_ui_upload_{uuid4().hex[:8]}"
    stage_dir.mkdir(parents=True, exist_ok=True)

    clean_prompt = str(prompt_text or "").strip()
    clean_scene = str(scene_label or "").strip()
    prep_errors: list[str] = []
    staged_hashes: list[str] = []

    try:
        for idx, (raw_name, raw_bytes) in enumerate(uploaded_files or []):
            base_name = Path(str(raw_name or f"upload_{idx}")).name
            ext = Path(base_name).suffix.lower()
            if ext not in VIDEO_EXTS and ext not in IMAGE_EXTS:
                prep_errors.append(f"Niet-ondersteund bestandstype overgeslagen: {base_name}")
                continue
            if not raw_bytes:
                prep_errors.append(f"Leeg bestand overgeslagen: {base_name}")
                continue

            dest = stage_dir / base_name
            if dest.exists():
                dest = stage_dir / f"{Path(base_name).stem}_{idx}{ext}"
            dest.write_bytes(raw_bytes)
            staged_hashes.append(hashlib.sha256(raw_bytes).hexdigest())
            if clean_prompt:
                dest.with_suffix(".txt").write_text(clean_prompt, encoding="utf-8")

        if not staged_hashes:
            return {"ingested": 0, "duplicates": 0, "errors": prep_errors}

        ing, dups, _, proc_errors = _process_folder(
            stage_dir,
            conn,
            vault_dir=v_dir,
            filter_ai_only=False,
            recursive=False,
            is_archive_inbox=False,
            notify_mac=False,
        )

        if clean_scene and ing > 0:
            c = conn.cursor()
            for fh in staged_hashes:
                row = c.execute("SELECT file_id FROM media_assets WHERE file_hash = ?", (fh,)).fetchone()
                if row and row[0]:
                    db.assign_asset_scene(conn, str(row[0]), clean_scene)

        return {
            "ingested": int(ing),
            "duplicates": int(dups),
            "errors": [*prep_errors, *list(proc_errors or [])],
        }
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)


def scan_vault_untracked_files(conn: Any, vault_dir: Path | None = None) -> dict[str, Any]:
    """Discover new/untracked media files placed directly inside Vault folders without creating duplicates."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    discovered = 0
    duplicates = 0
    prompts_enriched = 0
    errors: list[str] = []

    c = conn.cursor()
    existing_rel_paths = {
        Path(str(r[0])).as_posix()
        for r in c.execute("SELECT rel_path FROM media_assets WHERE rel_path IS NOT NULL").fetchall()
        if r[0]
    }
    existing_file_ids = {
        str(r[0])
        for r in c.execute("SELECT file_id FROM media_assets").fetchall()
        if r[0]
    }

    scan_roots = ("01_references", "02_stills_keyframes", "03_video_clips")
    candidates: list[Path] = []
    for folder_name in scan_roots:
        root_dir = v_dir / folder_name
        if not root_dir.exists():
            continue
        for p in sorted(root_dir.rglob("*")):
            if not p.is_file():
                continue
            rel_parts = p.relative_to(v_dir).parts
            if any(part.startswith(".") or part in ("_catalog", "cache") for part in rel_parts):
                continue
            ext = p.suffix.lower()
            if ext not in VIDEO_EXTS and ext not in IMAGE_EXTS:
                continue
            candidates.append(p)

    for src_path in candidates:
        rel_posix = src_path.relative_to(v_dir).as_posix()
        if rel_posix in existing_rel_paths:
            continue

        txt_sidecar = _find_sidecar(src_path)
        prompt_text = ""
        if txt_sidecar and txt_sidecar.exists():
            try:
                prompt_text = txt_sidecar.read_text(encoding="utf-8", errors="replace").strip()
            except Exception:
                prompt_text = ""

        try:
            file_hash = calculate_sha256(src_path)
            existing = c.execute(
                "SELECT file_id, filename FROM media_assets WHERE file_hash = ?",
                (file_hash,),
            ).fetchone()
            if existing:
                duplicates += 1
                if prompt_text:
                    if db.enrich_asset_prompt_if_better(
                        conn,
                        str(existing[0]),
                        prompt_text,
                        vault_dir=v_dir,
                    ):
                        prompts_enriched += 1
                continue

            ext = src_path.suffix.lower()
            media_type = "video" if ext in VIDEO_EXTS else "image"
            name_lower = src_path.name.lower()
            platform = detect_platform(name_lower)
            clean_stem = sanitize_name(src_path.stem)

            mtime = datetime.fromtimestamp(src_path.stat().st_mtime)
            timestamp = mtime.strftime("%Y%m%d_%H%M%S")
            file_id = f"{media_type[:3]}_{timestamp}_{file_hash[:8]}"
            if file_id in existing_file_ids:
                file_id = f"{media_type[:3]}_{timestamp}_{file_hash[:12]}"

            if media_type == "video":
                dur, fps, res = get_video_metadata(src_path)
            else:
                dur, fps = 0.0, 24.0
                res = get_image_resolution(src_path)

            camera_move, tags = parse_prompt_insights(prompt_text, clean_stem, src_path.stem)
            analysis = analyze_media_asset(src_path, media_type)
            if "error" in analysis:
                analysis = {}

            if media_type == "video" and dur <= 0.0 and analysis.get("duration_sec"):
                dur = float(analysis["duration_sec"])
            if media_type == "video" and (not res or res == "unknown") and analysis.get("resolution"):
                res = str(analysis["resolution"])
            if analysis.get("fps"):
                fps = float(analysis["fps"])
            if media_type == "image" and (not res or res == "unknown") and analysis.get("resolution"):
                res = str(analysis["resolution"])

            now_iso = datetime.now().isoformat()

            def _insert(cn: Any) -> None:
                cn.execute(
                    """
                    INSERT INTO media_assets (
                        file_id, file_hash, filename, rel_path, media_type, platform, prompt,
                        duration_sec, fps, resolution, camera_move, tags, created_at,
                        auto_motion_energy, motion_curve_json, best_in_sec,
                        usable_start_sec, usable_end_sec, avg_brightness, dominant_color,
                        analyzed_at, asset_origin
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        file_id,
                        file_hash,
                        src_path.name,
                        rel_posix,
                        media_type,
                        platform,
                        prompt_text,
                        dur,
                        fps,
                        res,
                        camera_move,
                        tags,
                        now_iso,
                        analysis.get("auto_motion_energy"),
                        json.dumps(analysis.get("motion_curve", [])),
                        analysis.get("best_in_sec", 0.0),
                        analysis.get("usable_start_sec", 0.0),
                        analysis.get("usable_end_sec"),
                        analysis.get("avg_brightness"),
                        analysis.get("dominant_color", ""),
                        now_iso if analysis else "",
                        "vault_scan",
                    ),
                )
                cn.commit()

            db._run_with_io_retry(conn, _insert)
            existing_rel_paths.add(rel_posix)
            existing_file_ids.add(file_id)
            discovered += 1
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            errors.append(f"Vault scan fout ({src_path.name}): {exc}")

    if discovered > 0 or prompts_enriched > 0:
        db.sync_json_and_sidecar(
            conn,
            vault_dir=v_dir,
            json_path=v_dir / "_catalog" / "catalog.json",
        )

    return {
        "discovered": discovered,
        "duplicates": duplicates,
        "prompts_enriched": prompts_enriched,
        "errors": errors,
    }


def run_full_scan(
    downloads_dir: Path | None = None,
    vault_dir: Path | None = None,
    notify_mac: bool = False,
    include_local_mcp: bool = True,
    custom_mcp_dirs: list[str] | None = None,
) -> dict[str, Any]:
    """Scan Downloads, 00_inbox, untracked Vault folders, and local Kling/Flow MCP dirs with zero duplicates."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    d_dir = Path(downloads_dir).expanduser().resolve() if downloads_dir is not None else config.DOWNLOADS_DIR

    mcp_res: dict[str, Any] = {
        "imported": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "errors": [],
    }
    if include_local_mcp:
        conn_mcp = db.get_conn(v_dir / "_catalog" / "catalog.db")
        try:
            import mcp_importer

            mcp_res = mcp_importer.scan_local_mcp_sources(
                conn_mcp,
                vault_dir=v_dir,
                extra_dirs=custom_mcp_dirs,
                move_inbox=True,
            )
        except Exception as exc:
            mcp_res["errors"] = [f"MCP local scan fout: {exc}"]
        finally:
            conn_mcp.close()

    ing_res = run_ingest(downloads_dir=d_dir, vault_dir=v_dir, notify_mac=notify_mac)

    conn = db.get_conn(v_dir / "_catalog" / "catalog.db")
    try:
        vault_res = scan_vault_untracked_files(conn, vault_dir=v_dir)
    finally:
        conn.close()

    all_errors = (
        list(mcp_res.get("errors") or [])
        + list(ing_res.get("errors") or [])
        + list(vault_res.get("errors") or [])
    )
    return {
        "ingested": int(ing_res.get("ingested") or 0),
        "discovered": int(vault_res.get("discovered") or 0),
        "mcp_imported": int(mcp_res.get("imported") or 0),
        "duplicates": (
            int(ing_res.get("duplicates") or 0)
            + int(vault_res.get("duplicates") or 0)
            + int(mcp_res.get("duplicates") or 0)
        ),
        "prompts_enriched": (
            int(vault_res.get("prompts_enriched") or 0)
            + int(mcp_res.get("prompts_enriched") or 0)
        ),
        "audio_moved": int(ing_res.get("audio_moved") or 0),
        "errors": all_errors,
    }


if __name__ == "__main__":
    try:
        summary = run_ingest(notify_mac=True)
        if summary["errors"]:
            log_path = config.CATALOG_DIR / "ingest_error.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text("\n".join(summary["errors"]) + "\n", encoding="utf-8")
            print("Waarschuwingen tijdens ingest:", summary["errors"])
    except Exception as exc:
        tb = traceback.format_exc()
        print(tb)
        try:
            log_path = config.CATALOG_DIR / "ingest_error.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_path.write_text(tb, encoding="utf-8")
        except Exception:
            pass
        notify("AI Video Vault - FOUT", f"Fout in ingest.py: {exc}")
