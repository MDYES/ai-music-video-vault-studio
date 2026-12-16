"""Scene Studio NLE tab UI (drag-and-drop scene/clip studio, preview queue, and MP4 preview)."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

import streamlit as st

import config
import db
from drag_sorter import render_hyperframes_nle_studio
from media_server import get_media_url
from media_utils import get_media_thumbnail_b64, is_image_file, resolve_media_path
from preview_renderer import (
    render_storyboard_preview,
    select_assets_for_preview,
)
from still_motion import STILL_MOTION_PROFILES
from ui.state import (
    PREVIEW_RESOLUTIONS,
    cleanup_old_previews,
    resolve_tile_size_metrics,
)


def _st_cache_data(**cache_kwargs: Any):
    cache_dec = getattr(st, "cache_data", None)
    if callable(cache_dec):
        return cache_dec(**cache_kwargs)
    return lambda fn: fn


@_st_cache_data(show_spinner=False, max_entries=512)
def _cached_scene_thumb_b64(resolved_path_str: str, mtime_ns: int, media_type: str) -> str:
    _ = mtime_ns
    return get_media_thumbnail_b64(resolved_path_str, media_type=media_type)


def build_board_payload(
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Build lightweight thumbnail + order + mute + AI description payloads for the drag-and-drop board."""
    scene_names = {s["name"] for s in scenes}
    buckets: dict[str, list[dict[str, Any]]] = {s["name"]: [] for s in scenes}
    buckets[""] = []
    vault_root = config.VAULT_DIR.expanduser().resolve()

    sorted_all = db.order_assets_by_scene_sorter(
        all_assets,
        scenes,
        include_unassigned=True,
        exclude_muted=False,
    )

    for a in sorted_all:
        lbl = (a.get("scene_label") or "").strip()
        target = lbl if lbl in scene_names else ""
        raw_rel = str(a.get("rel_path") or "").strip()
        full_p = resolve_media_path(raw_rel, vault_dir=vault_root)
        exists_on_disk = full_p.is_file()
        eff_mtype = "image" if is_image_file(full_p, media_type=str(a.get("media_type") or "")) else "video"
        thumb = ""
        if exists_on_disk:
            try:
                mtime_ns = int(full_p.stat().st_mtime_ns)
            except OSError:
                mtime_ns = 0
            thumb = _cached_scene_thumb_b64(str(full_p), mtime_ns, eff_mtype)

        rel_for_url = raw_rel
        if exists_on_disk:
            try:
                rel_for_url = full_p.relative_to(vault_root).as_posix()
            except ValueError:
                rel_for_url = raw_rel
        m_url = get_media_url(rel_for_url, vault_dir=vault_root) if exists_on_disk else ""
        tile = {
            "file_id": a["file_id"],
            "filename": a.get("filename") or a["file_id"],
            "media_type": eff_mtype,
            "duration_sec": float(a.get("duration_sec") or 0.0),
            "dominant_color": a.get("dominant_color") or "",
            "prompt": str(a.get("prompt") or ""),
            "actual_content_note": str(a.get("actual_content_note") or ""),
            "tags": str(a.get("tags") or ""),
            "platform": str(a.get("platform") or "vault"),
            "resolution": str(a.get("resolution") or ""),
            "auto_motion_energy": int(a.get("auto_motion_energy") or 0),
            "scene_label": target,
            "media_url": m_url,
            "missing_on_disk": not exists_on_disk,
            "preview_muted": bool(a.get("preview_muted")),
            "is_plot_clip": bool(a.get("is_plot_clip")),
            "thumb": thumb,
        }
        buckets[target].append(tile)

    scenes_payload: list[dict[str, Any]] = []
    for sc in scenes:
        sc_clips = buckets.get(sc["name"], [])
        active_clips = [c for c in sc_clips if not c.get("preview_muted")]
        sc_dur = sum(float(c.get("duration_sec") or 0.0) for c in active_clips if c.get("media_type") == "video")
        scenes_payload.append(
            {
                "scene_id": sc["scene_id"],
                "name": sc["name"],
                "color": sc.get("color") or "#8b5cf6",
                "notes": sc.get("notes") or "",
                "mood_tags": sc.get("mood_tags") or "",
                "target_energy": int(sc.get("target_energy") or 5),
                "clip_count": len(sc_clips),
                "active_count": len(active_clips),
                "muted_count": len(sc_clips) - len(active_clips),
                "duration_sec": round(sc_dur, 1),
            }
        )
    return scenes_payload, buckets


def render_preview_queue_html(
    preview_pool: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    max_show: int = 16,
) -> str:
    """Render compact playback order strip showing the exact 1 -> 2 -> 3 clip sequence."""
    if not preview_pool:
        return (
            "<div class='preview-queue-strip'>"
            "<span style='color:#fde68a;font-size:0.80rem;'>Geen actieve clips voor deze selectie (alle clips gemute of stills op 0%).</span>"
            "</div>"
        )
    color_by_name = {s["name"]: (s.get("color") or "#8b5cf6") for s in scenes}
    parts: list[str] = ["<div class='preview-queue-strip'>"]
    shown = preview_pool[:max_show]
    for idx, a in enumerate(shown, start=1):
        is_still = a.get("media_type") == "image"
        cls = "pq-chip pq-chip-still" if is_still else "pq-chip"
        ico = "📷" if is_still else "🎬"
        lbl = (a.get("scene_label") or "").strip()
        sc_col = color_by_name.get(lbl, "#64748b")
        short_nm = escape((a.get("filename") or a["file_id"])[:22])
        parts.append(
            f"<span class='{cls}' title='{escape((lbl or 'Geen scène') + ' • ' + (a.get('filename') or ''))}'>"
            f"<span class='pq-scene-dot' style='background:{sc_col};'></span>"
            f"<span>{idx}. {ico} {short_nm}</span>"
            f"</span>"
        )
        if idx < len(shown):
            parts.append("<span class='pq-arrow'>→</span>")
    if len(preview_pool) > max_show:
        parts.append(f"<span class='pq-arrow'>… +{len(preview_pool) - max_show} meer</span>")
    parts.append("</div>")
    return "".join(parts)


def render_tab_scene_studio(
    conn,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    cols_per_row: int = 3,
) -> None:
    scene_names = [sc["name"] for sc in scenes]
    active_sc = st.session_state.get("active_scene_name") or ""
    if scene_names and active_sc not in scene_names:
        active_sc = scene_names[0]
        st.session_state["active_scene_name"] = active_sc

    def _build_scope_options(act_name: str) -> tuple[list[str], dict[str, tuple[str, str | None]], int]:
        opt_all_scenes = "🎬 Alle Scènes op Volgorde (1 → 2 → 3...)"
        opt_all_media = "📦 Alle Media incl. Niet ingedeeld"
        s_map: dict[str, tuple[str, str | None]] = {}
        s_opts: list[str] = []
        act_rank = scene_names.index(act_name) + 1 if act_name in scene_names else 0
        if act_rank:
            opt_active = f"✨ {act_rank}. {act_name} (Actieve scène)"
            s_opts.append(opt_active)
            s_map[opt_active] = ("single_scene", act_name)
        s_opts.append(opt_all_scenes)
        s_map[opt_all_scenes] = ("scenes_only", None)
        for idx_sc, sc in enumerate(scenes, start=1):
            if sc["name"] == act_name:
                continue
            lbl = f"🎭 {idx_sc}. {sc['name']}"
            s_opts.append(lbl)
            s_map[lbl] = ("single_scene", sc["name"])
        s_opts.append(opt_all_media)
        s_map[opt_all_media] = ("all_media", None)
        return s_opts, s_map, act_rank

    bak_info = db.inspect_backup_scenes(conn)
    if bak_info.get("has_recoverable"):
        bc1, bc2 = st.columns([3.0, 1.3])
        bc1.info(
            f"♻️ Eerdere scène-indeling gevonden in backup ({bak_info['recoverable_scenes']} scènes, "
            f"{bak_info['recoverable_assignments']} clip-koppelingen)."
        )
        if bc2.button("♻️ Herstel scènes uit backup", key="main_restore_scenes_btn", type="primary", use_container_width=True):
            r_res = db.restore_scenes_from_backups(conn)
            st.toast(
                f"Hersteld: {r_res['restored_scenes']} scènes, "
                f"{r_res['restored_assignments']} clip-koppelingen."
            )
            st.rerun()

    st.markdown("### 🎭 Scène-Studio")
    stored_studio = db.load_studio_settings(conn)
    cur_storyboard_arc = str(stored_studio.get("storyboard_arc") or "")
    if "storyboard_arc" not in st.session_state:
        st.session_state["storyboard_arc"] = cur_storyboard_arc

    # --- BLOK 1: STORYBOARD & VERHAALLIJN ---
    with st.expander("📖 Storyboard & Verhaallijn", expanded=False):
        with st.form("sc_storyboard_and_scenes_form"):
            sb_txt = st.text_area(
                "Algemene verhaallijn (setting, personages, tijdslijn & visuele stijl)",
                value=str(st.session_state.get("storyboard_arc") or ""),
                height=90,
                key="sc_storyboard_arc_input",
                placeholder="Bijv. 1970s neon-noir thriller. Tessa zoekt Mike in een regenachtige stad vol neonlicht...",
            )
            scene_inputs: dict[str, tuple[str, str]] = {}
            if scenes:
                st.markdown("**Verhaallijn per scène**")
                for idx_sc, sc in enumerate(scenes, start=1):
                    sid = str(sc["scene_id"])
                    sc_col = str(sc.get("color") or "#8b5cf6")
                    sc_c1, sc_c2, sc_c3 = st.columns([0.45, 1.55, 3.2])
                    picked_col = sc_c1.color_picker(
                        f"Kleur {idx_sc}",
                        value=sc_col if sc_col.startswith("#") and len(sc_col) == 7 else "#8b5cf6",
                        key=f"sc_sb_col_{sid}",
                        label_visibility="collapsed",
                    )
                    sc_c2.markdown(
                        f"<div style='display:flex;align-items:center;gap:8px;padding-top:6px;'>"
                        f"<span style='display:inline-block;width:11px;height:11px;border-radius:50%;background:{escape(picked_col)};'></span>"
                        f"<strong>{idx_sc}. {escape(str(sc['name']))}</strong></div>",
                        unsafe_allow_html=True,
                    )
                    sc_note = sc_c3.text_area(
                        f"Verhaallijn — {sc['name']}",
                        value=str(sc.get("notes") or ""),
                        height=64,
                        key=f"sc_sb_notes_{sid}",
                        placeholder="Beschrijf wat er in deze scène gebeurt en hoe deze aansluit op de verhaallijn...",
                        label_visibility="collapsed",
                    )
                    scene_inputs[sid] = (picked_col, sc_note)

            if st.form_submit_button("💾 Storyboard & Scène-verhaallijnen opslaan", type="primary"):
                latest_cfg = db.load_studio_settings(conn)
                latest_cfg["storyboard_arc"] = sb_txt.strip()
                st.session_state["storyboard_arc"] = sb_txt.strip()
                db.save_studio_settings(conn, latest_cfg)
                for sc in scenes:
                    sid = str(sc["scene_id"])
                    if sid not in scene_inputs:
                        continue
                    new_col, new_notes = scene_inputs[sid]
                    old_col = str(sc.get("color") or "#8b5cf6")
                    old_notes = str(sc.get("notes") or "")
                    if new_col != old_col or new_notes.strip() != old_notes.strip():
                        db.update_scene_details(conn, sid, color=new_col, notes=new_notes.strip())
                st.toast("💾 Storyboard & scène-verhaallijnen opgeslagen!")
                st.rerun()

    # --- BLOK 2: SCÈNE- & CLIP-INDELING ---
    b2_left, b2_right = st.columns([2.2, 1.8])
    b2_left.markdown("### 🎞️ Scène- & Clip-indeling")
    with b2_right.expander("➕ Nieuwe Scène Aanmaken", expanded=(len(scenes) == 0)):
        with st.form("create_scene_form"):
            ns1, ns2, ns3, ns4 = st.columns([2.2, 0.7, 1.5, 1.4])
            ns_name = ns1.text_input("Naam nieuwe scène", placeholder="bijv. Scène 2 - Neon Regenwoud")
            ns_col = ns2.color_picker("Kleur", value=db.SCENE_COLORS[len(scenes) % len(db.SCENE_COLORS)])
            ns_mood = ns3.text_input("Sfeer-tags", placeholder="mistig, 70s, elektrisch")
            ns_eng = ns4.slider("Doel-energie", 1, 10, 5)
            ns_notes = st.text_area(
                "AI-beschrijving (optioneel)",
                height=68,
                placeholder="Beschrijf wat de AI in deze scène moet herkennen en wat de emotionele functie in je video is...",
            )
            if st.form_submit_button("➕ Nieuwe Scène Toevoegen", type="primary", use_container_width=True):
                clean_new = ns_name.strip()
                if clean_new:
                    db.create_scene(
                        conn,
                        clean_new,
                        color=ns_col,
                        notes=ns_notes.strip(),
                        mood_tags=ns_mood.strip(),
                        target_energy=int(ns_eng),
                    )
                    st.session_state["active_scene_name"] = clean_new
                    st.session_state["_force_preview_active_scene"] = True
                    st.session_state["scene_preview_path"] = None
                    st.session_state["scene_preview_sig"] = ""
                    st.toast(f"➕ Scène '{clean_new}' toegevoegd!")
                    st.rerun()

    asset_by_id: dict[str, dict[str, Any]] = {a["file_id"]: a for a in all_assets}
    scenes_payload, clips_by_scene = build_board_payload(all_assets, scenes)

    scoped_ids = [
        c["file_id"]
        for c in (clips_by_scene.get(active_sc) or [])
    ] or [a["file_id"] for a in all_assets]
    active_fid = str(st.session_state.get("active_clip_id") or "").strip()
    if active_fid not in asset_by_id and scoped_ids:
        active_fid = scoped_ids[0]
        st.session_state["active_clip_id"] = active_fid

    cur_clip_sec = float(st.session_state.get("sc_preview_clip_sec", st.session_state.get("preview_clip_sec", 1.8)))
    cur_still_sec = float(st.session_state.get("sc_preview_still_sec", st.session_state.get("preview_still_sec", 1.8)))
    cur_max_stills = int(st.session_state.get("preview_max_stills", 0))

    _, resolved_cols, board_tile_sz = resolve_tile_size_metrics(
        st.session_state.get("tile_size")
        or st.session_state.get("board_tile_size")
        or cols_per_row
    )
    nle_ev = render_hyperframes_nle_studio(
        scenes_payload,
        clips_by_scene,
        tile_size=board_tile_sz,
        cols_per_row=resolved_cols,
        active_scene_name=active_sc,
        active_file_id=active_fid,
        clip_sec=cur_clip_sec,
        still_sec=cur_still_sec,
        max_stills=cur_max_stills,
        hyperframes_ready=False,
        key="scene_nle_studio",
    )
    if nle_ev and nle_ev.get("event_id") and nle_ev.get("event_id") != st.session_state.get("_last_drag_event_id"):
        st.session_state["_last_drag_event_id"] = nle_ev["event_id"]
        act = nle_ev.get("action")
        ev_scene = (nle_ev.get("active_scene_name") or "").strip()
        ev_clip_id = (nle_ev.get("active_file_id") or nle_ev.get("file_id") or "").strip()
        if act == "board_reorder":
            db.apply_board_layout(
                conn,
                list(nle_ev.get("scene_order") or []),
                dict(nle_ev.get("clips_by_scene") or {}),
                muted_ids=nle_ev.get("muted_ids"),
            )
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
            if ev_clip_id and ev_clip_id in asset_by_id:
                st.session_state["active_clip_id"] = ev_clip_id
            st.session_state["_force_preview_active_scene"] = True
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.toast("✅ Volgorde & mute-status opgeslagen.")
            st.rerun()
        elif act == "toggle_clip_mute":
            fid = (nle_ev.get("file_id") or "").strip()
            muted_flag = bool(nle_ev.get("muted"))
            if fid:
                db.set_asset_preview_muted(conn, fid, muted_flag)
                st.session_state["active_clip_id"] = fid
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.toast("🔇 Clip gemute" if muted_flag else "🔊 Clip weer actief")
            st.rerun()
        elif act == "preview_solo_clip":
            fid = (nle_ev.get("file_id") or "").strip()
            sc_for_solo = ev_scene if ev_scene in scene_names else active_sc
            scope_assets = db.order_assets_by_scene_sorter(
                all_assets,
                scenes,
                scope_scene=sc_for_solo or None,
                include_unassigned=(not sc_for_solo),
                exclude_muted=False,
            )
            scope_ids = [a["file_id"] for a in scope_assets]
            active_now = [a["file_id"] for a in scope_assets if not a.get("preview_muted")]
            if fid and fid in scope_ids:
                if active_now == [fid]:
                    db.set_assets_preview_muted_batch(conn, scope_ids, False)
                    st.toast("🔊 Solo opgeheven — alle clips in scène actief")
                else:
                    others = [x for x in scope_ids if x != fid]
                    if others:
                        db.set_assets_preview_muted_batch(conn, others, True)
                    db.set_asset_preview_muted(conn, fid, False)
                    st.toast("🎧 Solo actief op 1 clip")
                st.session_state["active_clip_id"] = fid
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.rerun()
        elif act == "save_clip_prompt":
            fid = (nle_ev.get("file_id") or "").strip()
            new_p = str(nle_ev.get("prompt") or "").strip()
            has_note = "actual_content_note" in nle_ev
            new_note = str(nle_ev.get("actual_content_note") or "").strip() if has_note else None
            has_tags = "tags" in nle_ev
            new_tags = str(nle_ev.get("tags") or "").strip() if has_tags else None
            if fid and fid in asset_by_id:
                upd_fields: dict[str, Any] = {"prompt": new_p}
                if new_note is not None:
                    upd_fields["actual_content_note"] = new_note
                if new_tags is not None:
                    upd_fields["tags"] = new_tags
                db.update_asset_fields(
                    conn,
                    fid,
                    upd_fields,
                    sync_json=True,
                    new_prompt=new_p,
                    rel_path=str(asset_by_id[fid].get("rel_path") or ""),
                )
                st.session_state["active_clip_id"] = fid
                st.toast("💾 Clipdetails opgeslagen in DB & .txt sidecar!")
                st.rerun()
        elif act == "select_scene":
            if ev_scene and ev_scene in scene_names:
                st.session_state["active_scene_name"] = ev_scene
                st.session_state["_force_preview_active_scene"] = True
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.rerun()
        elif act == "save_scene_meta" and nle_ev.get("scene_id"):
            final_name = (nle_ev.get("name") or "").strip()
            db.update_scene_details(
                conn,
                nle_ev["scene_id"],
                name=final_name or None,
                color=nle_ev.get("color"),
                notes=nle_ev.get("notes") or "",
                mood_tags=nle_ev.get("mood_tags") or "",
                target_energy=int(nle_ev.get("target_energy") or 5),
            )
            if final_name:
                st.session_state["active_scene_name"] = final_name
                st.session_state["_force_preview_active_scene"] = True
            st.toast(f"✅ Scène '{final_name}' opgeslagen!")
            st.rerun()

    # --- PLOT-CLIP BESCHERMING (CLIPLIJST VOOR ACTIEVE SCÈNE) ---
    active_sc_assets = db.order_assets_by_scene_sorter(
        all_assets,
        scenes,
        scope_scene=active_sc if active_sc else None,
        include_unassigned=(not active_sc),
        exclude_muted=False,
    )
    if active_sc_assets:
        plot_cnt = sum(1 for a in active_sc_assets if a.get("is_plot_clip"))
        with st.expander(
            f"🎬 Plot-clip bescherming — {active_sc or 'Alle clips'} ({plot_cnt}/{len(active_sc_assets)} gemarkeerd)",
            expanded=False,
        ):
            st.caption(
                "Vink **Plot-clip** aan bij clips met belangrijke verhaalontwikkeling: de beat-matcher kapt deze "
                "clips niet af op een enkele korte maat maar reserveert een langere minimale weergaveduur."
            )
            p_cols = st.columns(3)
            for p_idx, p_asset in enumerate(active_sc_assets):
                p_fid = str(p_asset["file_id"])
                cur_p_flag = bool(p_asset.get("is_plot_clip"))
                dur_s = float(p_asset.get("duration_sec") or 0.0)
                p_full = resolve_media_path(p_asset.get("rel_path") or "")
                is_p_still = is_image_file(p_full, media_type=str(p_asset.get("media_type") or ""))
                dur_txt = "STILL" if is_p_still else f"{dur_s:.1f}s"
                lbl_txt = f"#{p_idx + 1} {p_asset.get('filename', p_fid)} ({dur_txt})"
                with p_cols[p_idx % 3]:
                    if p_full.is_file():
                        try:
                            p_mtime = int(p_full.stat().st_mtime_ns)
                        except OSError:
                            p_mtime = 0
                        p_thumb = _cached_scene_thumb_b64(str(p_full), p_mtime, "image" if is_p_still else "video")
                        if p_thumb:
                            st.image(p_thumb, use_container_width=True)
                    else:
                        st.caption(f"⚠️ Bronbestand ontbreekt: `{p_asset.get('filename', p_fid)}`")
                    upd_p_flag = st.checkbox(
                        f"Plot-clip · {lbl_txt}",
                        value=cur_p_flag,
                        key=f"sc_plot_clip_{active_sc}_{p_fid}",
                    )
                    if upd_p_flag != cur_p_flag:
                        db.set_asset_plot_clip(conn, p_fid, bool(upd_p_flag))
                        st.rerun()

    # --- COMPACT RENDER & STILLS BAR ---
    with st.container(border=True):
        active_sc = st.session_state.get("active_scene_name") or ""
        scope_opts, scope_map, _ = _build_scope_options(active_sc)
        force_active = bool(st.session_state.pop("_force_preview_active_scene", False))
        if force_active or st.session_state.get("sc_preview_scope") not in scope_opts:
            st.session_state["sc_preview_scope"] = scope_opts[0]

        st.caption("⚙️ **MP4 Preview & Stills-Instellingen**")
        pr1, pr2, pr3, pr4 = st.columns([1.8, 1.3, 1.0, 1.0])
        chosen_scope = pr1.selectbox(
            "Preview Bereik (✨ = actieve scène)",
            scope_opts,
            key="sc_preview_scope",
        )
        if chosen_scope not in scope_map:
            chosen_scope = scope_opts[0]
        picked_mode, picked_sc = scope_map[chosen_scope]
        if picked_mode == "single_scene" and picked_sc and picked_sc != active_sc:
            st.session_state["active_scene_name"] = picked_sc
            st.session_state["_force_preview_active_scene"] = True
            st.session_state["scene_preview_path"] = None
            st.session_state["scene_preview_sig"] = ""
            st.rerun()

        mode_k, scope_sc_name = scope_map[chosen_scope]

        def _ordered_for_scope(assets_src: list[dict[str, Any]], scenes_src: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return db.order_assets_by_scene_sorter(
                assets_src,
                scenes_src,
                scope_scene=scope_sc_name if mode_k == "single_scene" else None,
                include_unassigned=(mode_k == "all_media"),
                exclude_muted=False,
            )

        raw_ordered = _ordered_for_scope(all_assets, scenes)
        non_muted_stills = [
            a for a in raw_ordered if a.get("media_type") == "image" and not a.get("preview_muted")
        ]
        avail_stills = len(non_muted_stills)

        if avail_stills >= 1:
            cur_max_s = max(0, min(avail_stills, int(st.session_state.get("preview_max_stills", 0))))
            if "sc_preview_max_stills_slider" in st.session_state:
                st.session_state["sc_preview_max_stills_slider"] = max(
                    0, min(avail_stills, int(st.session_state["sc_preview_max_stills_slider"]))
                )
                chosen_max_stills = int(
                    pr2.slider(
                        f"📷 Aantal stills in render (max {avail_stills})",
                        min_value=0,
                        max_value=avail_stills,
                        step=1,
                        key="sc_preview_max_stills_slider",
                    )
                )
            else:
                chosen_max_stills = int(
                    pr2.slider(
                        f"📷 Aantal stills in render (max {avail_stills})",
                        min_value=0,
                        max_value=avail_stills,
                        value=cur_max_s,
                        step=1,
                        key="sc_preview_max_stills_slider",
                    )
                )
            st.session_state["preview_max_stills"] = chosen_max_stills
            st.session_state["preview_stills_pct"] = int(round(100 * chosen_max_stills / avail_stills))
        else:
            chosen_max_stills = 0
            st.session_state["preview_max_stills"] = 0
            st.session_state["preview_stills_pct"] = 0
            pr2.caption("📷 Alleen video's actief (0 stills)")

        has_active_stills = avail_stills >= 1 and chosen_max_stills > 0

        clip_sec = float(
            pr3.slider(
                "🎬 Max. duur per fragment (sec)",
                0.6,
                5.0,
                float(st.session_state.get("sc_preview_clip_sec", st.session_state.get("preview_clip_sec", 1.8))),
                0.2,
                key="sc_preview_clip_sec",
            )
        )
        st.session_state["preview_clip_sec"] = clip_sec

        res_opts = list(PREVIEW_RESOLUTIONS.keys())
        cur_res = st.session_state.get("preview_res_key", "640x360")
        if cur_res not in res_opts:
            cur_res = "640x360"
        if st.session_state.get("sc_preview_res_sel") not in res_opts:
            st.session_state["sc_preview_res_sel"] = cur_res

        if has_active_stills:
            still_sec = float(
                pr4.slider(
                    "📷 Still-duur (sec)",
                    0.6,
                    5.0,
                    float(st.session_state.get("sc_preview_still_sec", st.session_state.get("preview_still_sec", 1.8))),
                    0.2,
                    key="sc_preview_still_sec",
                )
            )
            st.session_state["preview_still_sec"] = still_sec

            ps1, ps2 = st.columns([1.5, 1.3])
            motion_opts = ["auto"] + list(STILL_MOTION_PROFILES.keys())
            cur_motion = st.session_state.get("preview_still_motion", "auto")
            if cur_motion not in motion_opts:
                cur_motion = "auto"
            if st.session_state.get("sc_preview_still_motion_sel") not in motion_opts:
                st.session_state["sc_preview_still_motion_sel"] = cur_motion
            still_motion = ps1.selectbox(
                "🎞️ Still-beweging (Ken Burns / Dolly — alleen stills)",
                motion_opts,
                index=motion_opts.index(str(st.session_state["sc_preview_still_motion_sel"])),
                format_func=lambda k: "Auto (per clip / 35mm Push-In)" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                key="sc_preview_still_motion_sel",
            )
            st.session_state["preview_still_motion"] = still_motion

            res_key = ps2.selectbox(
                "🖥️ Preview Resolutie",
                res_opts,
                index=res_opts.index(str(st.session_state["sc_preview_res_sel"])),
                format_func=lambda k: PREVIEW_RESOLUTIONS[k][0],
                key="sc_preview_res_sel",
            )
        else:
            still_sec = float(st.session_state.get("preview_still_sec", 1.8))
            still_motion = str(st.session_state.get("preview_still_motion", "auto"))
            res_key = pr4.selectbox(
                "🖥️ Preview Resolutie",
                res_opts,
                index=res_opts.index(str(st.session_state["sc_preview_res_sel"])),
                format_func=lambda k: PREVIEW_RESOLUTIONS[k][0],
                key="sc_preview_res_sel",
            )

        st.session_state["preview_res_key"] = res_key
        res_wh = PREVIEW_RESOLUTIONS[res_key][1]

        prev_dur_mode = str(st.session_state.get("total_video_duration_mode") or "follow_audio")
        if prev_dur_mode not in ("follow_audio", "fixed_max"):
            prev_dur_mode = "follow_audio"
        prev_dur_max = max(10, min(600, int(st.session_state.get("total_video_max_sec", 60) or 60)))

        td1, td2 = st.columns([1.8, 1.2])
        chosen_dur_mode = td1.radio(
            "⏱️ Totale videoduur",
            ["follow_audio", "fixed_max"],
            index=0 if prev_dur_mode == "follow_audio" else 1,
            format_func=lambda k: "Volg volledige audiotrack" if k == "follow_audio" else "Vaste max. totaalduur (sec)",
            horizontal=True,
            key="sc_total_dur_mode_radio",
        )
        if chosen_dur_mode == "fixed_max":
            chosen_dur_max = int(
                td2.number_input(
                    "Vaste max. totaalduur (sec)",
                    min_value=10,
                    max_value=600,
                    value=prev_dur_max,
                    step=5,
                    key="sc_total_dur_max_inp",
                )
            )
        else:
            chosen_dur_max = prev_dur_max
            td2.caption("Volgt de actieve audiotrack in Regisseur.")

        st.session_state["total_video_duration_mode"] = chosen_dur_mode
        st.session_state["total_video_max_sec"] = chosen_dur_max
        if chosen_dur_mode != prev_dur_mode or chosen_dur_max != prev_dur_max:
            dur_cfg = db.load_studio_settings(conn)
            dur_cfg["total_video_duration_mode"] = chosen_dur_mode
            dur_cfg["total_video_max_sec"] = chosen_dur_max
            db.save_studio_settings(conn, dur_cfg)

        preview_pool = select_assets_for_preview(
            raw_ordered,
            exclude_muted=True,
            max_stills=chosen_max_stills,
        )

        def _eff_dur(a: dict[str, Any]) -> float:
            if a.get("media_type") == "image":
                return still_sec
            tot = float(a.get("duration_sec") or 0.0)
            return min(clip_sec, max(0.5, tot)) if tot > 0.0 else clip_sec

        def _cap_pool_by_total_dur(pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
            capped = pool[:48]
            if chosen_dur_mode != "fixed_max" or not capped:
                return capped
            out: list[dict[str, Any]] = []
            acc = 0.0
            for item in capped:
                d = _eff_dur(item)
                if out and (acc + d) > float(chosen_dur_max):
                    break
                out.append(item)
                acc += d
            return out

        render_pool = _cap_pool_by_total_dur(preview_pool)
        sc_pv_v = sum(1 for a in render_pool if a.get("media_type") != "image")
        sc_pv_i = sum(1 for a in render_pool if a.get("media_type") == "image")

        est_sec = round(sum(_eff_dur(a) for a in render_pool), 1)
        sig_str = (
            f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{chosen_max_stills}|{still_motion}|{res_key}|{chosen_dur_mode}:{chosen_dur_max}|"
            + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in render_pool)
        )
        preview_sig = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:12]

        ab1, ab2 = st.columns([2.2, 2.0])
        if ab1.button(
            f"▶ Render MP4 Preview ({len(render_pool)} clips · ~{est_sec:.1f}s)",
            key="btn_preview_this_scene",
            type="primary",
            disabled=(len(render_pool) == 0),
            use_container_width=True,
        ):
            fresh_assets = db.fetch_assets(conn)
            fresh_scenes = db.list_scenes(conn)
            fresh_raw = _ordered_for_scope(fresh_assets, fresh_scenes)
            fresh_avail_stills = sum(
                1 for a in fresh_raw if a.get("media_type") == "image" and not a.get("preview_muted")
            )
            fresh_max_s = min(chosen_max_stills, fresh_avail_stills)
            fresh_pool = _cap_pool_by_total_dur(
                select_assets_for_preview(
                    fresh_raw,
                    exclude_muted=True,
                    max_stills=fresh_max_s,
                )
            )
            if not fresh_pool:
                st.warning("Geen actieve clips in dit bereik (unmute clips of verhoog 'Aantal stills').")
            else:
                fresh_sig_str = (
                    f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{fresh_max_s}|{still_motion}|{res_key}|{chosen_dur_mode}:{chosen_dur_max}|"
                    + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in fresh_pool)
                )
                fresh_sig = hashlib.sha1(fresh_sig_str.encode("utf-8")).hexdigest()[:12]
                out_p = config.CACHE_DIR / f"scene_preview_{fresh_sig}.mp4"
                cleanup_old_previews("scene_preview", out_p.name)
                pbar = st.progress(0.0, text="MP4 Preview renderen...")
                render_storyboard_preview(
                    fresh_pool,
                    out_p,
                    clip_sec=clip_sec,
                    still_sec=still_sec,
                    resolution=res_wh,
                    still_motion_override=(None if still_motion == "auto" else still_motion),
                    exclude_muted=True,
                    progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                )
                st.session_state["scene_preview_path"] = str(out_p)
                st.session_state["scene_preview_sig"] = fresh_sig
                st.rerun()

        ab2.caption(
            "Snelle preview van de scènevolgorde. Voor volledige montage op muziek en HyperFrames: ga naar **🌀 Regisseur**."
        )

        prev_path = st.session_state.get("scene_preview_path")
        if prev_path and Path(prev_path).exists() and st.session_state.get("scene_preview_sig") == preview_sig:
            st.caption(f"🟢 MP4 Preview ({res_wh[0]}×{res_wh[1]} · {len(render_pool)} clips: 🎬 {sc_pv_v} / 📷 {sc_pv_i} · ~{est_sec:.1f}s)")
            st.video(Path(prev_path).read_bytes(), format="video/mp4")
