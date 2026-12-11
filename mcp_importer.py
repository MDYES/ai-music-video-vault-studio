"""Kling AI & Google Flow MCP asset + prompt importer with 3-layer zero-duplicate protection."""
from __future__ import annotations

import argparse
import json
import mimetypes
import re
import shutil
import sqlite3
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import config
import db
import ingest
from video_analyzer import analyze_media_asset

DEFAULT_LOCAL_MCP_SUBDIRS = (
    Path("00_inbox") / "kling",
    Path("00_inbox") / "google_flow",
)

HOME_LOCAL_MCP_DIRS = (
    Path(".flow-mcp") / "downloads",
    Path("flow-mcp") / "downloads",
    Path(".google-flow-mcp") / "downloads",
    Path("Library") / "Application Support" / "flow-mcp" / "downloads",
    Path("Downloads") / "flow-mcp",
    Path("Downloads") / "kling",
)


def _clean_tags(tags_val: Any) -> list[str]:
    if not tags_val:
        return []
    if isinstance(tags_val, str):
        raw_parts = [p.strip() for p in tags_val.split(",")]
    elif isinstance(tags_val, (list, tuple, set)):
        raw_parts = [str(p).strip() for p in tags_val]
    else:
        raw_parts = [str(tags_val).strip()]
    out: list[str] = []
    seen: set[str] = set()
    for part in raw_parts:
        if part and part.lower() not in seen:
            out.append(part)
            seen.add(part.lower())
    return out


def _infer_media_type(url_or_path: str, explicit_type: str = "") -> str:
    et = (explicit_type or "").strip().lower()
    if et in ("video", "mp4", "mov", "webm", "mkv"):
        return "video"
    if et in ("image", "still", "photo", "png", "jpg", "jpeg", "webp"):
        return "image"
    parsed_path = urllib.parse.urlparse(url_or_path).path if "://" in url_or_path else url_or_path
    ext = Path(parsed_path).suffix.lower()
    if ext in ingest.VIDEO_EXTS:
        return "video"
    if ext in ingest.IMAGE_EXTS:
        return "image"
    return "video" if "video" in url_or_path.lower() else "image"


def _infer_platform(raw_platform: str, url_or_path: str = "", default_platform: str = "") -> str:
    p = (raw_platform or "").strip().lower()
    if p in ("kling", "kling_ai", "kling-ai"):
        return "kling"
    if p in ("google_flow", "flow", "google-flow", "veo"):
        return "google_flow"
    if p:
        return p
    low = url_or_path.lower()
    if "kling" in low:
        return "kling"
    if any(k in low for k in ("flow", "veo", "labs.google", "imagen", "nanobanana", "nano_banana")):
        return "google_flow"
    return (default_platform or "google_flow").strip().lower() or "google_flow"


def _is_remote_url(src: str) -> bool:
    return src.startswith("http://") or src.startswith("https://")


def _extract_kling_element_items(el: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    el_id = str(el.get("id") or el.get("elementId") or "").strip()
    el_name = str(el.get("name") or "").strip()
    prompt = str(el.get("description") or el.get("prompt") or el_name).strip()
    tags = _clean_tags(el.get("tags"))
    if el_name and el_name.lower() not in {t.lower() for t in tags}:
        tags.append(el_name)

    resource = el.get("resource") if isinstance(el.get("resource"), dict) else {}
    cover = str(resource.get("cover") or el.get("cover") or "").strip()
    if cover:
        items.append(
            {
                "url": cover,
                "prompt": prompt,
                "platform": "kling",
                "source_id": f"kling:element:{el_id}:cover" if el_id else "",
                "filename": f"kling_{el_name or el_id or 'element'}_cover",
                "media_type": _infer_media_type(cover, "image"),
                "tags": list(tags),
                "category": "character_reference",
            }
        )

    sec_list = resource.get("secondary") if isinstance(resource.get("secondary"), list) else []
    for idx, sec in enumerate(sec_list, start=1):
        if isinstance(sec, dict):
            s_url = str(sec.get("url") or sec.get("src") or "").strip()
            s_name = str(sec.get("name") or f"ref{idx}").strip()
        else:
            s_url = str(sec or "").strip()
            s_name = f"ref{idx}"
        if not s_url:
            continue
        sec_tags = list(tags)
        if s_name and s_name.lower() not in {t.lower() for t in sec_tags}:
            sec_tags.append(s_name)
        items.append(
            {
                "url": s_url,
                "prompt": prompt,
                "platform": "kling",
                "source_id": f"kling:element:{el_id}:secondary_{idx}" if el_id else "",
                "filename": f"kling_{el_name or el_id or 'element'}_{s_name}",
                "media_type": _infer_media_type(s_url, "image"),
                "tags": sec_tags,
                "category": "character_reference",
            }
        )

    vid_url = str(resource.get("video") or "").strip()
    if vid_url:
        items.append(
            {
                "url": vid_url,
                "prompt": prompt,
                "platform": "kling",
                "source_id": f"kling:element:{el_id}:video" if el_id else "",
                "filename": f"kling_{el_name or el_id or 'element'}_video",
                "media_type": "video",
                "tags": list(tags),
                "category": "video",
            }
        )
    return items


def _extract_kling_task_items(task: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    gen_id = str(task.get("generationId") or task.get("taskId") or task.get("task_id") or task.get("id") or "").strip()
    base_prompt = str(task.get("prompt") or task.get("description") or "").strip()
    works = (
        task.get("works")
        or task.get("results")
        or task.get("outputs")
        or task.get("videos")
        or task.get("images")
        or []
    )
    if isinstance(works, dict):
        works = [works]
    if not isinstance(works, list):
        works = []

    if not works:
        direct_url = str(
            task.get("urlWithoutWatermark")
            or task.get("videoUrl")
            or task.get("video_url")
            or task.get("imageUrl")
            or task.get("image_url")
            or task.get("url")
            or ""
        ).strip()
        if direct_url:
            works = [{"url": direct_url}]

    for idx, work in enumerate(works, start=1):
        if not isinstance(work, dict):
            continue
        w_url = str(
            work.get("urlWithoutWatermark")
            or work.get("videoUrl")
            or work.get("video_url")
            or work.get("imageUrl")
            or work.get("image_url")
            or work.get("url")
            or work.get("download_url")
            or ""
        ).strip()
        if not w_url:
            continue
        w_prompt = str(work.get("prompt") or base_prompt).strip()
        w_type = _infer_media_type(w_url, str(work.get("mediaType") or work.get("type") or task.get("mediaType") or ""))
        items.append(
            {
                "url": w_url,
                "prompt": w_prompt,
                "platform": "kling",
                "source_id": f"kling:task:{gen_id}:{idx}" if gen_id else "",
                "filename": str(work.get("filename") or f"kling_{gen_id or 'task'}_{idx}"),
                "media_type": w_type,
                "tags": _clean_tags(work.get("tags") or task.get("tags")),
                "category": "still" if w_type == "image" else "video",
            }
        )
    return items


def _normalize_single_dict(obj: dict[str, Any], default_platform: str = "") -> list[dict[str, Any]]:
    # 1. Kling Element object
    if isinstance(obj.get("resource"), dict) or ("cover" in obj and "secondary" in obj):
        return _extract_kling_element_items(obj)

    # 2. Kling Task response object
    if any(k in obj for k in ("generationId", "taskId", "task_id", "works")) and not (obj.get("path") or obj.get("file_path")):
        extracted = _extract_kling_task_items(obj)
        if extracted:
            return extracted

    # 3. Nested outputs inside a Flow/generic job object
    nested_outputs = obj.get("outputs") or obj.get("media") or obj.get("videos") or obj.get("images")
    if isinstance(nested_outputs, list) and nested_outputs and not (
        obj.get("url")
        or obj.get("video_url")
        or obj.get("image_url")
        or obj.get("path")
        or obj.get("file_path")
        or obj.get("download_url")
    ):
        out: list[dict[str, Any]] = []
        parent_prompt = str(obj.get("prompt") or obj.get("text_prompt") or obj.get("description") or "").strip()
        parent_id = str(obj.get("id") or obj.get("job_id") or obj.get("asset_id") or "").strip()
        parent_plat = _infer_platform(str(obj.get("platform") or ""), default_platform=default_platform)
        for idx, sub in enumerate(nested_outputs, start=1):
            if isinstance(sub, dict):
                merged = dict(sub)
                if not merged.get("prompt"):
                    merged["prompt"] = parent_prompt
                if not merged.get("source_id") and not merged.get("id") and parent_id:
                    merged["source_id"] = f"{parent_plat}:{parent_id}:{idx}"
                if not merged.get("platform"):
                    merged["platform"] = parent_plat
                out.extend(_normalize_single_dict(merged, default_platform=parent_plat))
        return out

    # 4. Flat normalized or Google Flow item
    src = str(
        obj.get("urlWithoutWatermark")
        or obj.get("videoUrl")
        or obj.get("video_url")
        or obj.get("imageUrl")
        or obj.get("image_url")
        or obj.get("mediaUrl")
        or obj.get("media_url")
        or obj.get("url")
        or obj.get("download_url")
        or obj.get("file_path")
        or obj.get("local_path")
        or obj.get("path")
        or obj.get("src")
        or ""
    ).strip()
    if not src:
        return []

    prompt = str(
        obj.get("prompt")
        or obj.get("text_prompt")
        or obj.get("input_prompt")
        or obj.get("description")
        or ""
    ).strip()
    platform = _infer_platform(str(obj.get("platform") or obj.get("provider") or ""), src, default_platform=default_platform)
    raw_id = str(obj.get("source_id") or obj.get("asset_id") or obj.get("job_id") or obj.get("generation_id") or obj.get("id") or "").strip()
    source_id = raw_id if (":" in raw_id or not raw_id) else f"{platform}:{raw_id}"
    mtype = _infer_media_type(src, str(obj.get("media_type") or obj.get("type") or obj.get("kind") or ""))
    tags = _clean_tags(obj.get("tags"))
    category = str(obj.get("category") or ("still" if mtype == "image" else "video")).strip()

    item: dict[str, Any] = {
        "prompt": prompt,
        "platform": platform,
        "source_id": source_id,
        "filename": str(obj.get("filename") or "").strip(),
        "media_type": mtype,
        "tags": tags,
        "category": category,
    }
    if _is_remote_url(src):
        item["url"] = src
    else:
        item["path"] = src
    return [item]


def normalize_mcp_items(payload: Any, default_platform: str = "") -> list[dict[str, Any]]:
    """Parse Kling Element/Task payloads, Google Flow JSON exports, or normalized item lists."""
    if isinstance(payload, str):
        stripped = payload.strip()
        if not stripped:
            return []
        payload = json.loads(stripped)

    if isinstance(payload, list):
        out: list[dict[str, Any]] = []
        for entry in payload:
            out.extend(normalize_mcp_items(entry, default_platform=default_platform))
        return out

    if not isinstance(payload, dict):
        return []

    if isinstance(payload.get("elements"), list):
        out = []
        for el in payload["elements"]:
            if isinstance(el, dict):
                out.extend(_extract_kling_element_items(el))
        return out

    for container_key in ("assets", "items", "jobs", "generations", "tasks", "results"):
        sub = payload.get(container_key)
        if isinstance(sub, list) and "generationId" not in payload:
            plat_hint = _infer_platform(
                str(payload.get("platform") or ""),
                default_platform=default_platform or ("google_flow" if container_key in ("assets", "jobs", "generations") else ""),
            )
            out = []
            for entry in sub:
                out.extend(normalize_mcp_items(entry, default_platform=plat_hint))
            return out

    return _normalize_single_dict(payload, default_platform=default_platform)


def _guess_extension(url: str, content_type: str, data_head: bytes, media_type: str) -> str:
    parsed_path = urllib.parse.urlparse(url).path if "://" in url else url
    ext = Path(parsed_path).suffix.lower()
    if ext in ingest.VIDEO_EXTS or ext in ingest.IMAGE_EXTS:
        return ext

    ct = (content_type or "").split(";")[0].strip().lower()
    ct_map = {
        "video/mp4": ".mp4",
        "video/quicktime": ".mov",
        "video/webm": ".webm",
        "video/x-matroska": ".mkv",
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/webp": ".webp",
    }
    if ct in ct_map:
        return ct_map[ct]
    guessed = mimetypes.guess_extension(ct) if ct else None
    if guessed and (guessed.lower() in ingest.VIDEO_EXTS or guessed.lower() in ingest.IMAGE_EXTS):
        return ".jpg" if guessed.lower() == ".jpe" else guessed.lower()

    if data_head.startswith(b"\x89PNG"):
        return ".png"
    if data_head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data_head.startswith(b"RIFF") and b"WEBP" in data_head[:16]:
        return ".webp"
    if b"ftyp" in data_head[:16]:
        return ".mp4"

    return ".mp4" if media_type == "video" else ".png"


def _download_to_temp(url: str, tmp_dir: Path, timeout: int, media_type: str) -> tuple[Path, str]:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Alleen http/https URLs toegestaan: {url}")

    tmp_dir.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "AIVideoVault/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ct = resp.headers.get("Content-Type", "") if resp.headers else ""
        first_chunk = resp.read(65536)
        ext = _guess_extension(url, ct, first_chunk[:32], media_type)
        fd_path = tmp_dir / f"dl_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}{ext}"
        with open(fd_path, "wb") as out_f:
            if first_chunk:
                out_f.write(first_chunk)
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                out_f.write(chunk)
    return fd_path, ext


def _resolve_dest_folder(vault_dir: Path, media_type: str, category: str) -> Path:
    if media_type == "video":
        return vault_dir / "03_video_clips" / "uncategorized_broll"
    cat = (category or "").strip().lower()
    if cat in ("character_reference", "character", "characters", "element"):
        return vault_dir / "01_references" / "characters"
    if cat in ("environment_reference", "environment", "environments"):
        return vault_dir / "01_references" / "environments"
    if cat in ("style_reference", "style", "style_looks"):
        return vault_dir / "01_references" / "style_looks"
    return vault_dir / "02_stills_keyframes"


def import_mcp_assets(
    conn: Any,
    items: list[dict[str, Any]],
    vault_dir: Path | None = None,
    download_timeout: int = 30,
    move_local: bool = False,
    downloader: Callable[[str, Path, int, str], tuple[Path, str]] | None = None,
) -> dict[str, Any]:
    """Import Kling & Google Flow assets + prompts into Vault with 3-layer zero-duplicate safety."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    tmp_dir = v_dir / "_catalog" / "cache" / "mcp_tmp"
    imported = 0
    duplicates = 0
    prompts_enriched = 0
    errors: list[str] = []
    imported_ids: list[str] = []

    existing_file_ids = {
        str(r[0])
        for r in conn.execute("SELECT file_id FROM media_assets").fetchall()
        if r[0]
    }

    for raw_item in items:
        if not isinstance(raw_item, dict):
            continue
        url = str(raw_item.get("url") or "").strip()
        local_path_raw = str(raw_item.get("path") or raw_item.get("file_path") or "").strip()
        if not url and not local_path_raw:
            continue

        if local_path_raw.startswith("file://"):
            local_path_raw = urllib.parse.unquote(urllib.parse.urlparse(local_path_raw).path)

        source_url = url if _is_remote_url(url) else ""
        source_id = str(raw_item.get("source_id") or "").strip()
        prompt_text = str(raw_item.get("prompt") or "").strip()
        platform = _infer_platform(str(raw_item.get("platform") or ""), url or local_path_raw)
        media_type = _infer_media_type(url or local_path_raw, str(raw_item.get("media_type") or ""))
        tags_list = _clean_tags(raw_item.get("tags"))
        category = str(raw_item.get("category") or ("still" if media_type == "image" else "video")).strip()

        # Layer 1: Pre-download source_id / source_url deduplication
        if source_id or source_url:
            existing = db.find_asset_by_source_or_hash(
                conn,
                source_id=source_id,
                source_url=source_url,
            )
            if existing is not None:
                duplicates += 1
                if db.enrich_asset_prompt_if_better(
                    conn,
                    existing["file_id"],
                    prompt_text,
                    source_id=source_id,
                    source_url=source_url,
                    tags=", ".join(tags_list),
                    vault_dir=v_dir,
                ):
                    prompts_enriched += 1
                continue

        temp_file: Path | None = None
        dest_path: Path | None = None
        dest_sidecar: Path | None = None
        created_dest = False

        try:
            if source_url:
                dl_fn = downloader if downloader is not None else _download_to_temp
                temp_file, ext = dl_fn(source_url, tmp_dir, download_timeout, media_type)
                work_path = temp_file
            else:
                work_path = Path(local_path_raw).expanduser().resolve()
                if not work_path.exists() or not work_path.is_file():
                    errors.append(f"Lokaal MCP-bestand niet gevonden: {local_path_raw}")
                    continue
                ext = work_path.suffix.lower()
                if ext not in ingest.VIDEO_EXTS and ext not in ingest.IMAGE_EXTS:
                    continue

            media_type = "video" if ext in ingest.VIDEO_EXTS else "image"

            # Layer 2: Binary SHA-256 deduplication
            file_hash = ingest.calculate_sha256(work_path)
            existing_hash = db.find_asset_by_source_or_hash(conn, file_hash=file_hash)
            if existing_hash is not None:
                duplicates += 1
                if db.enrich_asset_prompt_if_better(
                    conn,
                    existing_hash["file_id"],
                    prompt_text,
                    source_id=source_id,
                    source_url=source_url,
                    tags=", ".join(tags_list),
                    vault_dir=v_dir,
                ):
                    prompts_enriched += 1
                continue

            # Layer 3: Vault routing, .txt prompt sidecar & media analysis
            raw_fname = str(raw_item.get("filename") or work_path.stem or "asset").strip()
            clean_stem = ingest.sanitize_name(Path(raw_fname).stem)
            mtime = datetime.fromtimestamp(work_path.stat().st_mtime)
            timestamp = mtime.strftime("%Y%m%d_%H%M%S")
            short_time = mtime.strftime("%H%M%S")

            file_id = f"{media_type[:3]}_{timestamp}_{file_hash[:8]}"
            if file_id in existing_file_ids:
                file_id = f"{media_type[:3]}_{timestamp}_{file_hash[:12]}"

            base_out_name = f"{platform}_{clean_stem}_{short_time}"
            dest_dir = _resolve_dest_folder(v_dir, media_type, category)
            dest_path = ingest._resolve_unique_dest(dest_dir, base_out_name, ext, file_hash)

            if temp_file is not None or move_local:
                shutil.move(str(work_path), str(dest_path))
                if temp_file is not None:
                    temp_file = None
            else:
                shutil.copy2(str(work_path), str(dest_path))
            created_dest = True

            if prompt_text:
                dest_sidecar = dest_path.with_suffix(".txt")
                dest_sidecar.write_text(prompt_text, encoding="utf-8")

            if media_type == "video":
                dur, fps, res = ingest.get_video_metadata(dest_path)
            else:
                dur, fps = 0.0, 24.0
                res = ingest.get_image_resolution(dest_path)

            camera_move, parsed_tags = ingest.parse_prompt_insights(prompt_text, clean_stem, raw_fname)
            all_tags = _clean_tags(tags_list + [t.strip() for t in parsed_tags.split(",") if t.strip()])
            tags_str = ", ".join(all_tags)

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

            rel_posix = dest_path.relative_to(v_dir).as_posix()
            now_iso = datetime.now().isoformat()
            origin = f"{platform}_mcp"

            def _insert(cn: Any) -> None:
                cn.execute(
                    """
                    INSERT INTO media_assets (
                        file_id, file_hash, filename, rel_path, media_type, platform, prompt,
                        duration_sec, fps, resolution, camera_move, tags, created_at,
                        auto_motion_energy, motion_curve_json, best_in_sec,
                        usable_start_sec, usable_end_sec, avg_brightness, dominant_color,
                        analyzed_at, source_id, source_url, asset_origin
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        file_id,
                        file_hash,
                        dest_path.name,
                        rel_posix,
                        media_type,
                        platform,
                        prompt_text,
                        dur,
                        fps,
                        res,
                        camera_move,
                        tags_str,
                        now_iso,
                        analysis.get("auto_motion_energy"),
                        json.dumps(analysis.get("motion_curve", [])),
                        analysis.get("best_in_sec", 0.0),
                        analysis.get("usable_start_sec", 0.0),
                        analysis.get("usable_end_sec"),
                        analysis.get("avg_brightness"),
                        analysis.get("dominant_color", ""),
                        now_iso if analysis else "",
                        source_id,
                        source_url,
                        origin,
                    ),
                )
                cn.commit()

            db._run_with_io_retry(conn, _insert)
            existing_file_ids.add(file_id)
            imported += 1
            imported_ids.append(file_id)
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            if created_dest and dest_path is not None and dest_path.exists():
                try:
                    dest_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if created_dest and dest_sidecar is not None and dest_sidecar.exists():
                try:
                    dest_sidecar.unlink(missing_ok=True)
                except OSError:
                    pass
            errors.append(f"MCP import fout ({url or local_path_raw}): {exc}")
        finally:
            if temp_file is not None and temp_file.exists():
                try:
                    temp_file.unlink(missing_ok=True)
                except OSError:
                    pass

    if imported > 0 or prompts_enriched > 0:
        db.sync_json_and_sidecar(
            conn,
            vault_dir=v_dir,
            json_path=v_dir / "_catalog" / "catalog.json",
        )

    return {
        "imported": imported,
        "duplicates": duplicates,
        "prompts_enriched": prompts_enriched,
        "errors": errors,
        "imported_ids": imported_ids,
    }


def discover_local_mcp_dirs(
    vault_dir: Path | None = None,
    extra_dirs: list[str] | None = None,
) -> list[Path]:
    """Return existing local Kling / Google Flow MCP download & inbox directories."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    candidates: list[Path] = [v_dir / sub for sub in DEFAULT_LOCAL_MCP_SUBDIRS]
    candidates.extend(Path.home() / sub for sub in HOME_LOCAL_MCP_DIRS)
    for raw in extra_dirs or []:
        cleaned = str(raw or "").strip()
        if cleaned:
            candidates.append(Path(cleaned).expanduser())

    out: list[Path] = []
    seen: set[Path] = set()
    for p in candidates:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp.exists() and rp.is_dir() and rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _read_mcp_sqlite_index(db_path: Path) -> dict[str, dict[str, str]]:
    """Best-effort read-only lookup of filename/path -> {prompt, id, platform} from a local Flow MCP SQLite db."""
    meta_by_key: dict[str, dict[str, str]] = {}
    try:
        uri = f"file:{db_path.as_posix()}?mode=ro"
        cn = sqlite3.connect(uri, uri=True, timeout=3.0)
        cn.row_factory = sqlite3.Row
    except Exception:
        return meta_by_key

    try:
        tables = [
            r[0]
            for r in cn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            if r[0] and not str(r[0]).startswith("sqlite_")
        ]
        for tbl in tables:
            cols = [r[1] for r in cn.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
            col_low = {c.lower(): c for c in cols}
            path_col = next(
                (col_low[k] for k in ("file_path", "local_path", "path", "filepath", "filename", "output_path") if k in col_low),
                None,
            )
            prompt_col = next(
                (col_low[k] for k in ("prompt", "text_prompt", "description", "input_prompt") if k in col_low),
                None,
            )
            if not path_col:
                continue
            id_col = next(
                (col_low[k] for k in ("source_id", "asset_id", "job_id", "generation_id", "id") if k in col_low),
                None,
            )
            plat_col = next(
                (col_low[k] for k in ("platform", "provider", "source") if k in col_low),
                None,
            )
            for row in cn.execute(f'SELECT * FROM "{tbl}"').fetchall():
                raw_p = str(row[path_col] or "").strip()
                if not raw_p:
                    continue
                rec = {
                    "prompt": str(row[prompt_col] or "").strip() if prompt_col else "",
                    "id": str(row[id_col] or "").strip() if id_col else "",
                    "platform": str(row[plat_col] or "").strip() if plat_col else "",
                }
                meta_by_key[raw_p] = rec
                meta_by_key[Path(raw_p).name] = rec
    except Exception:
        pass
    finally:
        try:
            cn.close()
        except Exception:
            pass
    return meta_by_key


def scan_local_mcp_sources(
    conn: Any,
    vault_dir: Path | None = None,
    extra_dirs: list[str] | None = None,
    move_inbox: bool = False,
) -> dict[str, Any]:
    """Scan local Kling & Google Flow MCP directories and import all assets + prompts without duplicates."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    inbox_root = (v_dir / "00_inbox").resolve()
    dirs = discover_local_mcp_dirs(vault_dir=v_dir, extra_dirs=extra_dirs)
    inbox_items: list[dict[str, Any]] = []
    external_items: list[dict[str, Any]] = []
    errors: list[str] = []

    def _belongs_to_inbox(item_path: str) -> bool:
        if not item_path:
            return False
        try:
            rp = Path(item_path).expanduser().resolve()
            return rp == inbox_root or inbox_root in rp.parents
        except Exception:
            return False

    for folder in dirs:
        folder_low = folder.as_posix().lower()
        default_plat = "kling" if "kling" in folder_low else "google_flow"
        folder_in_inbox = (folder == inbox_root or inbox_root in folder.parents)

        sqlite_meta: dict[str, dict[str, str]] = {}
        for db_p in sorted(folder.rglob("*.db")) + sorted(folder.rglob("*.sqlite")):
            sqlite_meta.update(_read_mcp_sqlite_index(db_p))

        json_sidecar_meta: dict[str, dict[str, str]] = {}
        seen_manifest_local: dict[Path, dict[str, Any]] = {}
        manifest_extra_items: list[dict[str, Any]] = []

        for jp in sorted(folder.rglob("*.json")):
            if jp.name.startswith("."):
                continue
            try:
                raw_obj = json.loads(jp.read_text(encoding="utf-8", errors="replace"))
            except Exception as exc:
                errors.append(f"JSON leesfout ({jp.name}): {exc}")
                continue

            manifest_items = normalize_mcp_items(raw_obj, default_platform=default_plat)
            for mi in manifest_items:
                p_str = str(mi.get("path") or "").strip()
                if p_str:
                    cand = Path(p_str)
                    if not cand.is_absolute():
                        rel_cand = (jp.parent / cand).resolve()
                        if rel_cand.exists():
                            cand = rel_cand
                    else:
                        cand = cand.resolve()
                    mi["path"] = str(cand)
                    if cand.exists() and cand.is_file():
                        seen_manifest_local[cand] = mi
                        continue
                manifest_extra_items.append(mi)

            if isinstance(raw_obj, dict):
                sid_prompt = str(
                    raw_obj.get("prompt")
                    or raw_obj.get("text_prompt")
                    or raw_obj.get("description")
                    or ""
                ).strip()
                sid_id = str(
                    raw_obj.get("source_id")
                    or raw_obj.get("generationId")
                    or raw_obj.get("job_id")
                    or raw_obj.get("asset_id")
                    or raw_obj.get("id")
                    or ""
                ).strip()
                sid_plat = str(raw_obj.get("platform") or raw_obj.get("provider") or "").strip()
                if sid_prompt or sid_id or sid_plat:
                    json_sidecar_meta[jp.with_suffix("").as_posix()] = {
                        "prompt": sid_prompt,
                        "id": sid_id,
                        "platform": sid_plat,
                    }

        folder_items: list[dict[str, Any]] = list(manifest_extra_items)
        for cand_path, mi in seen_manifest_local.items():
            folder_items.append(mi)

        for media_p in sorted(folder.rglob("*")):
            if not media_p.is_file() or media_p.name.startswith("."):
                continue
            ext = media_p.suffix.lower()
            if ext not in ingest.VIDEO_EXTS and ext not in ingest.IMAGE_EXTS:
                continue

            txt_sidecar = ingest._find_sidecar(media_p)
            txt_prompt = ""
            if txt_sidecar and txt_sidecar.exists():
                try:
                    txt_prompt = txt_sidecar.read_text(encoding="utf-8", errors="replace").strip()
                except Exception:
                    txt_prompt = ""

            resolved_mp = media_p.resolve()
            if resolved_mp in seen_manifest_local:
                existing_mi = seen_manifest_local[resolved_mp]
                if txt_prompt and not existing_mi.get("prompt"):
                    existing_mi["prompt"] = txt_prompt
                continue

            j_meta = json_sidecar_meta.get(media_p.with_suffix("").as_posix()) or {}
            sq_meta = sqlite_meta.get(str(media_p)) or sqlite_meta.get(media_p.name) or {}

            prompt = txt_prompt or j_meta.get("prompt") or sq_meta.get("prompt") or ""
            raw_id = j_meta.get("id") or sq_meta.get("id") or ""
            plat = _infer_platform(
                j_meta.get("platform") or sq_meta.get("platform") or "",
                media_p.as_posix(),
                default_platform=default_plat,
            )
            source_id = raw_id if (":" in raw_id or not raw_id) else f"{plat}:{raw_id}"
            mtype = "video" if ext in ingest.VIDEO_EXTS else "image"
            is_char_ref = "character" in media_p.as_posix().lower() or "element" in media_p.as_posix().lower()
            category = "character_reference" if (mtype == "image" and is_char_ref) else ("still" if mtype == "image" else "video")

            folder_items.append(
                {
                    "path": str(media_p),
                    "prompt": prompt,
                    "platform": plat,
                    "source_id": source_id,
                    "filename": media_p.stem,
                    "media_type": mtype,
                    "category": category,
                }
            )

        for it in folder_items:
            p_val = str(it.get("path") or "")
            if move_inbox and (folder_in_inbox or _belongs_to_inbox(p_val)):
                inbox_items.append(it)
            else:
                external_items.append(it)

    if not inbox_items and not external_items:
        return {
            "imported": 0,
            "duplicates": 0,
            "prompts_enriched": 0,
            "errors": errors,
            "imported_ids": [],
            "scanned_dirs": [str(d) for d in dirs],
        }

    combined_res: dict[str, Any] = {
        "imported": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "errors": list(errors),
        "imported_ids": [],
        "scanned_dirs": [str(d) for d in dirs],
    }
    for batch, do_move in ((inbox_items, True), (external_items, False)):
        if not batch:
            continue
        r = import_mcp_assets(conn, batch, vault_dir=v_dir, move_local=do_move)
        combined_res["imported"] += int(r.get("imported") or 0)
        combined_res["duplicates"] += int(r.get("duplicates") or 0)
        combined_res["prompts_enriched"] += int(r.get("prompts_enriched") or 0)
        combined_res["errors"].extend(r.get("errors") or [])
        combined_res["imported_ids"].extend(r.get("imported_ids") or [])
    return combined_res


def main() -> int:
    parser = argparse.ArgumentParser(description="Kling AI & Google Flow MCP Importer for AI Video Vault")
    parser.add_argument("--manifest", help="Path to JSON file containing Kling/Flow MCP export", default="")
    parser.add_argument("--scan-local", action="store_true", help="Scan local Kling & Google Flow MCP directories")
    parser.add_argument("--flow-dir", action="append", default=[], help="Extra Google Flow or Kling download directory")
    parser.add_argument("--vault-dir", default="", help="Override Vault directory path")
    args = parser.parse_args()

    v_dir = Path(args.vault_dir).expanduser().resolve() if args.vault_dir else config.VAULT_DIR
    conn = db.get_conn(v_dir / "_catalog" / "catalog.db")
    combined: dict[str, Any] = {
        "imported": 0,
        "duplicates": 0,
        "prompts_enriched": 0,
        "errors": [],
        "imported_ids": [],
    }
    try:
        if args.manifest:
            m_path = Path(args.manifest).expanduser().resolve()
            raw_txt = m_path.read_text(encoding="utf-8", errors="replace")
            parsed = normalize_mcp_items(raw_txt)
            r1 = import_mcp_assets(conn, parsed, vault_dir=v_dir)
            combined["imported"] += r1["imported"]
            combined["duplicates"] += r1["duplicates"]
            combined["prompts_enriched"] += r1["prompts_enriched"]
            combined["errors"].extend(r1["errors"])
            combined["imported_ids"].extend(r1["imported_ids"])

        if args.scan_local or args.flow_dir or not args.manifest:
            r2 = scan_local_mcp_sources(conn, vault_dir=v_dir, extra_dirs=args.flow_dir)
            combined["imported"] += r2["imported"]
            combined["duplicates"] += r2["duplicates"]
            combined["prompts_enriched"] += r2["prompts_enriched"]
            combined["errors"].extend(r2["errors"])
            combined["imported_ids"].extend(r2["imported_ids"])
            combined["scanned_dirs"] = r2.get("scanned_dirs", [])
    finally:
        conn.close()

    print(json.dumps(combined, indent=2, ensure_ascii=False))
    return 0 if not combined["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
