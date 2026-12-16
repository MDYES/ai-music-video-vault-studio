"""Saved Renders gallery tab UI (`05_exports/` + export records in `media_assets`)."""
from __future__ import annotations

from datetime import datetime
from html import escape
import mimetypes
from pathlib import Path
import re
from typing import Any

import streamlit as st

import config
import db
from ui.state import resolve_tile_size_metrics
from ui_theme import render_banner

VIDEO_RENDER_EXTS: set[str] = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
_EXPORT_ORIGINS: set[str] = {"hyperframes_render", "export", "master_render"}


def _slug_match_prefix(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "").strip())
    return cleaned.strip("_").lower()


def _parse_iso_timestamp(iso_str: str) -> float:
    txt = str(iso_str or "").strip()
    if not txt:
        return 0.0
    try:
        return datetime.fromisoformat(txt.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _is_inside_dir(target: Path, parent: Path) -> bool:
    try:
        res_target = target.expanduser().resolve()
        res_parent = parent.expanduser().resolve()
        return res_target != res_parent and res_parent in res_target.parents
    except OSError:
        return False


def _is_export_asset(asset: dict[str, Any]) -> bool:
    if str(asset.get("media_type") or "").strip().lower() != "video":
        return False
    rel_p = str(asset.get("rel_path") or "").strip().replace("\\", "/")
    origin = str(asset.get("asset_origin") or "").strip().lower()
    plat = str(asset.get("platform") or "").strip().lower()
    return (
        rel_p.startswith("05_exports/")
        or origin in _EXPORT_ORIGINS
        or plat == "hyperframes"
    )


def _derive_project_and_scene_info(
    filename: str,
    db_row: dict[str, Any] | None,
    project_names: list[str],
) -> tuple[str, str]:
    scene_lbl = str((db_row or {}).get("scene_label") or "").strip()
    prompt_txt = str((db_row or {}).get("prompt") or "").strip()
    proj_name = ""

    if prompt_txt.lower().startswith("hyperframes studio render:"):
        proj_name = prompt_txt.split(":", 1)[1].strip()

    low_stem = Path(filename).stem.lower()
    if not proj_name:
        for cand in project_names:
            slug = _slug_match_prefix(cand)
            if slug and (low_stem == slug or low_stem.startswith(f"{slug}_")):
                proj_name = cand
                break

    if not proj_name and db_row:
        plat = str(db_row.get("platform") or "").strip()
        origin = str(db_row.get("asset_origin") or "").strip()
        if origin == "hyperframes_render" or plat == "hyperframes":
            proj_name = "HyperFrames Studio"
        elif origin:
            proj_name = origin

    if not proj_name:
        clean_stem = re.sub(r"_\d{8}_\d{6}(?:_\d+)?$", "", Path(filename).stem)
        clean_stem = re.sub(r"_(?:hf|hyperframes)$", "", clean_stem, flags=re.IGNORECASE)
        proj_name = clean_stem or Path(filename).stem

    return proj_name, scene_lbl


def collect_saved_renders(
    conn,
    all_assets: list[dict[str, Any]],
    *,
    exports_dir: Path | None = None,
    vault_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Collect deduplicated video renders from `05_exports/` and export records in `media_assets`, newest first."""
    exp_dir = (Path(exports_dir) if exports_dir is not None else config.EXPORTS_DIR).expanduser().resolve()
    v_dir = (Path(vault_dir) if vault_dir is not None else config.VAULT_DIR).expanduser().resolve()

    project_names: list[str] = []
    if conn is not None:
        try:
            for prj in db.list_edit_projects(conn):
                nm = str(prj.get("name") or "").strip()
                if nm and nm not in project_names:
                    project_names.append(nm)
        except Exception:
            project_names = []

    db_by_fname: dict[str, dict[str, Any]] = {}
    for asset in all_assets:
        if not _is_export_asset(asset):
            continue
        fname = str(asset.get("filename") or "").strip()
        if not fname and asset.get("rel_path"):
            fname = Path(str(asset["rel_path"])).name
        if not fname:
            continue
        key = fname.lower()
        # Prefer explicit 05_exports/ or hyperframes_render rows when duplicate filenames exist in DB
        prev = db_by_fname.get(key)
        if prev is None or str(asset.get("rel_path") or "").startswith("05_exports/"):
            db_by_fname[key] = asset

    merged: dict[str, dict[str, Any]] = {}

    if exp_dir.exists() and exp_dir.is_dir():
        for entry in exp_dir.iterdir():
            if not entry.is_file() or entry.name.startswith("."):
                continue
            if entry.suffix.lower() not in VIDEO_RENDER_EXTS:
                continue
            key = entry.name.lower()
            db_row = db_by_fname.get(key)
            try:
                st_info = entry.stat()
                size_bytes = int(st_info.st_size)
                created_ts = float(getattr(st_info, "st_birthtime", 0.0) or st_info.st_mtime)
                mtime_ts = float(st_info.st_mtime)
                # Prefer latest modification time if birthtime differs wildly or isn't meaningful
                sort_ts = max(created_ts, mtime_ts) if created_ts <= mtime_ts else created_ts
            except OSError:
                size_bytes = 0
                sort_ts = 0.0

            try:
                rel_p = entry.resolve().relative_to(v_dir).as_posix()
            except ValueError:
                rel_p = str((db_row or {}).get("rel_path") or f"05_exports/{entry.name}")

            proj_name, scene_lbl = _derive_project_and_scene_info(entry.name, db_row, project_names)
            merged[key] = {
                "key": key,
                "filename": entry.name,
                "abs_path": entry.resolve(),
                "rel_path": rel_p,
                "exists": True,
                "file_id": str((db_row or {}).get("file_id") or ""),
                "size_bytes": size_bytes,
                "size_mb": round(size_bytes / (1024.0 * 1024.0), 2),
                "created_ts": sort_ts,
                "created_display": datetime.fromtimestamp(sort_ts).strftime("%Y-%m-%d %H:%M") if sort_ts > 0 else "—",
                "duration_sec": float((db_row or {}).get("duration_sec") or 0.0),
                "resolution": str((db_row or {}).get("resolution") or "").strip(),
                "fps": float((db_row or {}).get("fps") or 0.0),
                "platform": str((db_row or {}).get("platform") or "").strip(),
                "asset_origin": str((db_row or {}).get("asset_origin") or "").strip(),
                "prompt": str((db_row or {}).get("prompt") or "").strip(),
                "tags": str((db_row or {}).get("tags") or "").strip(),
                "project_name": proj_name,
                "scene_label": scene_lbl,
                "in_db": db_row is not None,
            }

    for key, db_row in db_by_fname.items():
        if key in merged:
            continue
        fname = str(db_row.get("filename") or Path(str(db_row.get("rel_path") or "")).name).strip()
        if not fname:
            continue
        rel_p = str(db_row.get("rel_path") or f"05_exports/{fname}").strip()
        cand_path = (v_dir / rel_p).resolve()
        if not cand_path.exists():
            alt_path = (exp_dir / fname).resolve()
            if alt_path.exists():
                cand_path = alt_path
        exists_on_disk = cand_path.exists() and cand_path.is_file()
        if exists_on_disk:
            try:
                st_info = cand_path.stat()
                size_bytes = int(st_info.st_size)
                sort_ts = float(st_info.st_mtime)
            except OSError:
                size_bytes = 0
                sort_ts = _parse_iso_timestamp(str(db_row.get("created_at") or ""))
        else:
            size_bytes = 0
            sort_ts = _parse_iso_timestamp(str(db_row.get("created_at") or ""))

        proj_name, scene_lbl = _derive_project_and_scene_info(fname, db_row, project_names)
        merged[key] = {
            "key": key,
            "filename": fname,
            "abs_path": cand_path,
            "rel_path": rel_p,
            "exists": exists_on_disk,
            "file_id": str(db_row.get("file_id") or ""),
            "size_bytes": size_bytes,
            "size_mb": round(size_bytes / (1024.0 * 1024.0), 2),
            "created_ts": sort_ts,
            "created_display": datetime.fromtimestamp(sort_ts).strftime("%Y-%m-%d %H:%M") if sort_ts > 0 else "—",
            "duration_sec": float(db_row.get("duration_sec") or 0.0),
            "resolution": str(db_row.get("resolution") or "").strip(),
            "fps": float(db_row.get("fps") or 0.0),
            "platform": str(db_row.get("platform") or "").strip(),
            "asset_origin": str(db_row.get("asset_origin") or "").strip(),
            "prompt": str(db_row.get("prompt") or "").strip(),
            "tags": str(db_row.get("tags") or "").strip(),
            "project_name": proj_name,
            "scene_label": scene_lbl,
            "in_db": True,
        }

    renders = list(merged.values())
    renders.sort(key=lambda r: (float(r.get("created_ts") or 0.0), str(r.get("filename") or "").lower()), reverse=True)
    return renders


def delete_saved_render(
    conn,
    item: dict[str, Any],
    *,
    exports_dir: Path | None = None,
    vault_dir: Path | None = None,
) -> tuple[bool, str]:
    """Safely delete an exported render video (inside `05_exports/` or vault) and its `media_assets` record."""
    exp_dir = (Path(exports_dir) if exports_dir is not None else config.EXPORTS_DIR).expanduser().resolve()
    v_dir = (Path(vault_dir) if vault_dir is not None else config.VAULT_DIR).expanduser().resolve()

    fname = str(item.get("filename") or "").strip()
    abs_path = Path(item.get("abs_path") or (exp_dir / fname)).expanduser().resolve()
    removed_file = False

    if abs_path.exists() and abs_path.is_file():
        if not (_is_inside_dir(abs_path, exp_dir) or _is_inside_dir(abs_path, v_dir)):
            return False, f"Verwijderen geblokkeerd buiten Vault/05_exports: {abs_path}"
        try:
            abs_path.unlink()
            removed_file = True
        except OSError as exc:
            return False, f"Kon bestand niet verwijderen ({fname}): {exc}"
        sidecar = abs_path.with_suffix(".txt")
        if sidecar.exists() and sidecar.is_file() and (_is_inside_dir(sidecar, exp_dir) or _is_inside_dir(sidecar, v_dir)):
            try:
                sidecar.unlink()
            except OSError:
                pass

    removed_db = False
    if conn is not None:
        fid = str(item.get("file_id") or "").strip()
        if fid:
            removed_db = db.delete_media_asset(conn, fid)
        elif item.get("rel_path"):
            rel_p = str(item["rel_path"]).strip()
            db._ensure_busy_timeout(conn)

            def _del_by_rel(cn) -> bool:
                cur = cn.execute("DELETE FROM media_assets WHERE rel_path = ?", (rel_p,))
                cn.commit()
                return int(cur.rowcount or 0) > 0

            removed_db = bool(db._run_with_io_retry(conn, _del_by_rel))
        if removed_db:
            db.sync_json_and_sidecar(conn)

    if not removed_file and not removed_db:
        return False, f"Render '{fname}' niet gevonden op schijf of in catalog.db."
    return True, f"Render '{fname}' verwijderd."


def render_tab_renders(
    conn,
    all_assets: list[dict[str, Any]],
    *,
    scenes: list[dict[str, Any]] | None = None,
) -> None:
    """Render the `🎬 Opgeslagen Renders` overview gallery."""
    _ = scenes
    st.markdown(
        render_banner(
            "Opgeslagen Renders",
            "Overzicht van alle geëxporteerde video's uit 05_exports/ en HyperFrames / YouTube renders (nieuwste eerst).",
        ),
        unsafe_allow_html=True,
    )

    renders = collect_saved_renders(conn, all_assets)
    total_mb = round(sum(float(r.get("size_mb") or 0.0) for r in renders), 1)
    on_disk_cnt = sum(1 for r in renders if r.get("exists"))

    h1, h2, h3, h4 = st.columns([1.0, 1.0, 1.2, 1.0])
    h1.metric("Opgeslagen renders", len(renders))
    h2.metric("Beschikbaar op schijf", on_disk_cnt)
    h3.metric("Totale grootte", f"{total_mb:.1f} MB")
    if h4.button("🔄 Vernieuwen", key="renders_refresh_btn", use_container_width=True):
        st.session_state.pop("renders_confirm_delete", None)
        st.rerun()

    fb = st.session_state.pop("_renders_feedback", None)
    if isinstance(fb, dict) and fb.get("message"):
        if fb.get("ok"):
            st.success(str(fb["message"]))
        else:
            st.warning(str(fb["message"]))

    if not renders:
        st.info(
            "Nog geen opgeslagen video-renders gevonden in `05_exports/`. "
            "Ga naar **🎬 Render / Export** om je eerste HyperFrames- of YouTube-render aan te maken."
        )
        return

    tile_sz, _, _ = resolve_tile_size_metrics(st.session_state.get("tile_size") or "medium")
    grid_cols = 2 if tile_sz == "large" else 3
    confirm_key = str(st.session_state.get("renders_confirm_delete") or "")

    cols = st.columns(grid_cols)
    for idx, item in enumerate(renders):
        rkey = str(item["key"])
        fname = str(item["filename"])
        abs_path = Path(item["abs_path"])
        exists = bool(item.get("exists") and abs_path.exists())
        dur_val = float(item.get("duration_sec") or 0.0)
        res_txt = str(item.get("resolution") or "").strip()
        badge_parts = [p for p in (res_txt, f"{dur_val:.1f}s" if dur_val > 0 else "") if p]
        badge_txt = " · ".join(badge_parts) if badge_parts else abs_path.suffix.upper().lstrip(".")

        with cols[idx % grid_cols]:
            with st.container(border=True):
                st.markdown(
                    f"<span class='vault-card-marker'></span>"
                    f"<div class='vault-card-head'>"
                    f"<div class='vault-card-name' title='{escape(fname, quote=True)}'>🎬 {escape(fname)}</div>"
                    f"<span class='vault-card-badge is-vid'>{escape(badge_txt)}</span>"
                    f"</div>",
                    unsafe_allow_html=True,
                )

                info_parts = [
                    f"📅 {item.get('created_display') or '—'}",
                    f"💾 {float(item.get('size_mb') or 0.0):.2f} MB",
                ]
                st.caption("  •  ".join(info_parts))

                proj_scene_parts: list[str] = []
                if item.get("project_name"):
                    proj_scene_parts.append(f"Project: **{item['project_name']}**")
                if item.get("scene_label"):
                    proj_scene_parts.append(f"Scène: **{item['scene_label']}**")
                if proj_scene_parts:
                    st.caption("  •  ".join(proj_scene_parts))

                if exists:
                    try:
                        st.video(str(abs_path))
                    except Exception:
                        st.warning(f"⚠️ Kan video niet afspelen: `{fname}`")
                else:
                    st.warning("⚠️ Videobestand ontbreekt in `05_exports/` (alleen nog bekend in catalog.db).")

                if item.get("prompt"):
                    with st.expander("Details / Prompt", expanded=False):
                        st.caption(f"Pad: `{item.get('rel_path')}`")
                        st.write(item["prompt"])

                b1, b2 = st.columns(2)
                if exists:
                    mime_type = mimetypes.guess_type(fname)[0] or "video/mp4"
                    try:
                        file_bytes = abs_path.read_bytes()
                        b1.download_button(
                            "⬇️ Download",
                            data=file_bytes,
                            file_name=fname,
                            mime=mime_type,
                            key=f"rnd_dl_{idx}_{rkey}",
                            use_container_width=True,
                        )
                    except OSError:
                        b1.button("⬇️ Download", key=f"rnd_dl_err_{idx}_{rkey}", disabled=True, use_container_width=True)
                else:
                    b1.button("⬇️ Download", key=f"rnd_dl_miss_{idx}_{rkey}", disabled=True, use_container_width=True)

                if b2.button("🗑️ Verwijderen", key=f"rnd_del_{idx}_{rkey}", use_container_width=True):
                    st.session_state["renders_confirm_delete"] = rkey
                    st.rerun()

                if confirm_key == rkey:
                    st.warning(f"Weet je zeker dat je **{fname}** wilt verwijderen?")
                    c1, c2 = st.columns(2)
                    if c1.button(
                        "✅ Definitief verwijderen",
                        key=f"rnd_confirm_yes_{idx}_{rkey}",
                        type="primary",
                        use_container_width=True,
                    ):
                        ok, msg = delete_saved_render(conn, item)
                        st.session_state.pop("renders_confirm_delete", None)
                        st.session_state["_renders_feedback"] = {"ok": ok, "message": msg}
                        st.rerun()
                    if c2.button(
                        "Annuleren",
                        key=f"rnd_confirm_no_{idx}_{rkey}",
                        use_container_width=True,
                    ):
                        st.session_state.pop("renders_confirm_delete", None)
                        st.rerun()
