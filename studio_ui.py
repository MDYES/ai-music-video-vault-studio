"""AI Video Vault — Alchemist Montage Studio (Storyboard + Dynamic Music Edit + DaVinci Resolve 4K)."""
from __future__ import annotations

import hashlib
from html import escape
from pathlib import Path
from typing import Any

try:
    import plotly.graph_objects as go
except ImportError:
    go = None  # type: ignore[assignment]
import streamlit as st

import config
import db
from edit_engine import (
    PRESETS,
    EditSettings,
    generate_abc_takes,
    generate_timeline,
    override_slot_clip,
    settings_from_preset,
    swap_slot_with_v2,
)
from drag_sorter import (
    render_drag_board,
    render_hyperframes_nle_studio,
    render_preview_mute_console,
    render_scene_clip_sorter,
)
import cloud_sync
from ui.sidebar import (
    render_cloud_sync_feedback as _render_cloud_sync_feedback,
    render_cloud_sync_panel as _render_cloud_sync_panel,
    render_ingest_btn as _render_ingest_btn,
    render_scan_feedback_banner as _render_scan_feedback_banner,
    render_scanner_controls as _render_scanner_controls,
    render_sidebar as _render_sidebar,
)
from ui.state import (
    PREVIEW_RESOLUTIONS,
    STUDIO_PAGES,
    VALID_PAGE_KEYS,
    cleanup_old_previews as _cleanup_old_previews,
    collect_persistable_settings as _collect_persistable_settings,
    has_unsaved_settings as _has_unsaved_settings,
    hex_badge as _hex_badge,
    init_session_state as _init_session_state,
    persist_now as _persist_now,
    safe_slug as _safe_slug,
)
from ui.tab_export import render_tab_export as _render_tab_export
from ui.tab_music import (
    discover_music_files as _discover_music_files,
    plot_music_dynamics as _plot_music_dynamics,
    render_tab_music as _render_tab_music,
    sync_local_music_files as _sync_local_music_files,
)
from ui.tab_storyboard import (
    render_grid_card as _render_grid_card,
    render_scene_manager as _render_scene_manager,
    render_scene_toggle_widget as _render_scene_toggle_widget,
    render_tab_storyboard as _render_tab_storyboard,
)
from hyperframes_bridge import (
    detect_hyperframes_runtime,
    export_hyperframes_project,
    launch_hyperframes_studio,
    render_with_hyperframes_cli,
)
from media_server import get_media_url
import mcp_importer
from preview_renderer import (
    render_storyboard_preview,
    render_timeline_preview,
    select_assets_for_preview,
)
from still_motion import STILL_MOTION_PROFILES
from ui_theme import (
    inject_theme,
    render_active_clip_header,
    render_banner,
    render_category_header,
    render_scene_chip,
    render_sort_preview_bridge,
    render_studio_pipeline_bar,
    render_zone_header,
    style_psychedelic_figure,
)
from video_analyzer import (
    analyze_media_asset,
    get_or_create_mini_preview_b64,
    get_or_create_thumbnail_b64,
)

st.set_page_config(
    page_title="AI Video Vault — Alchemist Montage Studio",
    page_icon="🌀",
    layout="wide",
)
inject_theme(st)
config.ensure_dirs()

def _plot_nle_timeline(timeline: dict[str, Any], track: dict[str, Any]) -> Any:
    if go is None:
        return None
    fig = go.Figure()
    e_curve = track.get("energy_curve") or []
    if e_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in e_curve],
                y=[2.8 + (p["v"] / 10.0) * 1.8 for p in e_curve],
                name="Muziek Energie",
                line=dict(color="#22d3ee", width=2.2),
                fill="tozeroy",
                fillcolor="rgba(34, 211, 238, 0.10)",
            )
        )

    slots = timeline.get("slots") or []
    for s in slots:
        s_t = float(s["start_sec"])
        e_t = float(s["end_sec"])
        col = s.get("v1_color") or "#7c3aed"
        is_still = s.get("v1_media_type") == "image"
        border_col = "#f472b6" if s.get("is_strobe_burst") else ("#22d3ee" if is_still else "#e9d5ff")
        label = f"#{s['slot_idx']+1} {s.get('v1_filename','')}<br>{s['duration_sec']:.2f}s | E:{s['energy']}/10 | {s.get('section_name','')}"
        if is_still:
            label += f"<br>Still: {s.get('v1_still_motion')}"

        fig.add_shape(
            type="rect",
            x0=s_t,
            x1=e_t,
            y0=1.45,
            y1=2.35,
            fillcolor=col,
            opacity=0.88,
            line=dict(color=border_col, width=1.6 if s.get("is_strobe_burst") or s.get("locked") else 0.8),
        )
        fig.add_trace(
            go.Scatter(
                x=[(s_t + e_t) * 0.5],
                y=[1.9],
                mode="text",
                text=[f"{'📷' if is_still else '🎞️'}{s['slot_idx']+1}" if (e_t - s_t) >= 0.7 else ""],
                textfont=dict(color="#ffffff", size=10),
                hovertext=label,
                hoverinfo="text",
                showlegend=False,
            )
        )

        if s.get("v2_filename"):
            fig.add_shape(
                type="rect",
                x0=s_t,
                x1=e_t,
                y0=0.55,
                y1=1.25,
                fillcolor="rgba(109, 40, 217, 0.35)",
                line=dict(color="rgba(167, 139, 250, 0.45)", width=0.7, dash="dot"),
            )
            fig.add_trace(
                go.Scatter(
                    x=[(s_t + e_t) * 0.5],
                    y=[0.9],
                    mode="markers",
                    marker=dict(size=6, opacity=0.01),
                    hovertext=f"V2 Runner-Up: {s['v2_filename']}",
                    hoverinfo="text",
                    showlegend=False,
                )
            )

    flashes = timeline.get("v3_flashes") or []
    if flashes:
        fig.add_trace(
            go.Scatter(
                x=[float(vf["start_sec"]) for vf in flashes],
                y=[2.52] * len(flashes),
                mode="markers",
                name="V3 Beat Flashes",
                marker=dict(symbol="diamond", size=9, color="#ec4899"),
                hovertext=[f"V3 Flash: {vf.get('filename','')}" for vf in flashes],
                hoverinfo="text",
            )
        )

    fig.update_yaxes(
        tickvals=[0.9, 1.9, 2.52, 3.7],
        ticktext=["V2 Runner-Up", "V1 Montage", "V3 Flashes", "Muziek"],
        range=[0.2, 4.9],
    )
    fig.update_xaxes(title_text="Tijdlijn (sec)")
    return style_psychedelic_figure(fig, title="Alchemist Multi-Track Tijdlijn", height=320)


def _build_board_payload(
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Build lightweight thumbnail + order + mute + AI description payloads for the drag-and-drop board."""
    scene_names = {s["name"] for s in scenes}
    buckets: dict[str, list[dict[str, Any]]] = {s["name"]: [] for s in scenes}
    buckets[""] = []

    sorted_all = db.order_assets_by_scene_sorter(
        all_assets,
        scenes,
        include_unassigned=True,
        exclude_muted=False,
    )

    for a in sorted_all:
        lbl = (a.get("scene_label") or "").strip()
        target = lbl if lbl in scene_names else ""
        full_p = config.VAULT_DIR / a["rel_path"]
        thumb = get_or_create_thumbnail_b64(full_p, a.get("media_type") or "video", a["file_id"])
        m_url = get_media_url(a["rel_path"], vault_dir=config.VAULT_DIR) if full_p.exists() else ""
        tile = {
            "file_id": a["file_id"],
            "filename": a.get("filename") or a["file_id"],
            "media_type": a.get("media_type") or "video",
            "duration_sec": float(a.get("duration_sec") or 0.0),
            "dominant_color": a.get("dominant_color") or "",
            "prompt": str(a.get("prompt") or ""),
            "platform": str(a.get("platform") or "vault"),
            "resolution": str(a.get("resolution") or ""),
            "auto_motion_energy": int(a.get("auto_motion_energy") or 0),
            "scene_label": target,
            "media_url": m_url,
            "preview_muted": bool(a.get("preview_muted")),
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


def _render_preview_queue_html(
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


def _render_tab_scene_studio(
    conn,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    cols_per_row: int = 3,
) -> None:
    _ = cols_per_row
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

    h_left, h_right = st.columns([2.2, 1.8])
    h_left.markdown("### 🎭 Scène-Studio")
    with h_right.expander("➕ Nieuwe Scène Aanmaken", expanded=(len(scenes) == 0)):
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
    scenes_payload, clips_by_scene = _build_board_payload(all_assets, scenes)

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
    hf_rt = detect_hyperframes_runtime()

    nle_ev = render_hyperframes_nle_studio(
        scenes_payload,
        clips_by_scene,
        tile_size=st.session_state.get("board_tile_size", "large"),
        active_scene_name=active_sc,
        active_file_id=active_fid,
        clip_sec=cur_clip_sec,
        still_sec=cur_still_sec,
        max_stills=cur_max_stills,
        hyperframes_ready=bool(hf_rt.get("ready")),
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
            if fid and fid in asset_by_id:
                conn.execute("UPDATE media_assets SET prompt = ? WHERE file_id = ?", (new_p, fid))
                conn.commit()
                db.sync_json_and_sidecar(conn, fid, new_p, str(asset_by_id[fid].get("rel_path") or ""))
                st.session_state["active_clip_id"] = fid
                st.toast("💾 Prompt opgeslagen in DB & .txt sidecar!")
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

    # --- COMPACT RENDER, STILLS & HYPERFRAMES BAR ---
    with st.container(border=True):
        active_sc = st.session_state.get("active_scene_name") or ""
        scope_opts, scope_map, _ = _build_scope_options(active_sc)
        force_active = bool(st.session_state.pop("_force_preview_active_scene", False))
        if force_active or st.session_state.get("sc_preview_scope") not in scope_opts:
            st.session_state["sc_preview_scope"] = scope_opts[0]

        st.caption("⚙️ **Render, Stills & HyperFrames Project**")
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
            else:
                st.session_state["sc_preview_max_stills_slider"] = cur_max_s
            chosen_max_stills = int(
                pr2.slider(
                    f"📷 Aantal stills in render (max {avail_stills})",
                    0,
                    avail_stills,
                    int(st.session_state["sc_preview_max_stills_slider"]),
                    1,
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
                "🎬 Video-duur (sec)",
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

        preview_pool = select_assets_for_preview(
            raw_ordered,
            exclude_muted=True,
            max_stills=chosen_max_stills,
        )
        sc_pv_v = sum(1 for a in preview_pool[:48] if a.get("media_type") != "image")
        sc_pv_i = sum(1 for a in preview_pool[:48] if a.get("media_type") == "image")

        def _eff_dur(a: dict[str, Any]) -> float:
            if a.get("media_type") == "image":
                return still_sec
            tot = float(a.get("duration_sec") or 0.0)
            return min(clip_sec, max(0.5, tot)) if tot > 0.0 else clip_sec

        est_sec = round(sum(_eff_dur(a) for a in preview_pool[:48]), 1)
        sig_str = (
            f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{chosen_max_stills}|{still_motion}|{res_key}|"
            + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in preview_pool[:48])
        )
        preview_sig = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:12]

        ab1, ab2, ab3 = st.columns(3)
        if ab1.button(
            f"▶ Render MP4 Preview ({len(preview_pool[:48])} clips · ~{est_sec:.1f}s)",
            key="btn_preview_this_scene",
            type="primary",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            fresh_assets = db.fetch_assets(conn)
            fresh_scenes = db.list_scenes(conn)
            fresh_raw = _ordered_for_scope(fresh_assets, fresh_scenes)
            fresh_avail_stills = sum(
                1 for a in fresh_raw if a.get("media_type") == "image" and not a.get("preview_muted")
            )
            fresh_max_s = min(chosen_max_stills, fresh_avail_stills)
            fresh_pool = select_assets_for_preview(
                fresh_raw,
                exclude_muted=True,
                max_stills=fresh_max_s,
            )
            if not fresh_pool:
                st.warning("Geen actieve clips in dit bereik (unmute clips of verhoog 'Aantal stills').")
            else:
                fresh_sig_str = (
                    f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{fresh_max_s}|{still_motion}|{res_key}|"
                    + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in fresh_pool[:48])
                )
                fresh_sig = hashlib.sha1(fresh_sig_str.encode("utf-8")).hexdigest()[:12]
                out_p = config.CACHE_DIR / f"scene_preview_{fresh_sig}.mp4"
                _cleanup_old_previews("scene_preview", out_p.name)
                pbar = st.progress(0.0, text="MP4 Preview renderen...")
                render_storyboard_preview(
                    fresh_pool[:48],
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

        safe_sc_slug = _safe_slug(scope_sc_name or active_sc or "vault")
        sc_hf_dir = config.EXPORTS_DIR / f"scene_{safe_sc_slug}_hyperframes"

        if ab2.button(
            "⚡ Open in HyperFrames Studio",
            key="btn_open_hf_studio",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            res_hf = export_hyperframes_project(
                preview_pool[:48],
                sc_hf_dir,
                vault_dir=config.VAULT_DIR,
                scenes=scenes,
                project_name=f"{safe_sc_slug}_studio",
                width=res_wh[0],
                height=res_wh[1],
                fps=24,
                clip_sec=clip_sec,
                still_sec=still_sec,
                still_motion_override=(None if still_motion == "auto" else still_motion),
            )
            st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
            ok_hf, msg_hf = launch_hyperframes_studio(Path(res_hf["out_dir"]))
            if ok_hf:
                st.session_state["last_hyperframes_url"] = msg_hf
                st.success(f"HyperFrames Studio draait op: {msg_hf}")
            else:
                st.info(msg_hf)

        if ab3.button(
            "🎬 Render via HyperFrames CLI",
            key="btn_render_hf_cli",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            res_hf = export_hyperframes_project(
                preview_pool[:48],
                sc_hf_dir,
                vault_dir=config.VAULT_DIR,
                scenes=scenes,
                project_name=f"{safe_sc_slug}_studio",
                width=res_wh[0],
                height=res_wh[1],
                fps=24,
                clip_sec=clip_sec,
                still_sec=still_sec,
                still_motion_override=(None if still_motion == "auto" else still_motion),
            )
            st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
            out_hf_mp4 = config.EXPORTS_DIR / f"scene_{safe_sc_slug}_hf.mp4"
            with st.spinner("Deterministische HyperFrames render draaien..."):
                ok_r, msg_r = render_with_hyperframes_cli(Path(res_hf["out_dir"]), out_hf_mp4)
            if ok_r:
                st.session_state["scene_preview_path"] = msg_r
                st.session_state["scene_preview_sig"] = preview_sig
                st.success(f"HyperFrames render klaar: `{msg_r}`")
            else:
                st.info(msg_r)

        hf_rt = detect_hyperframes_runtime()
        if not hf_rt.get("ready"):
            st.caption(
                "ℹ️ HyperFrames Studio/CLI gebruikt Node.js 22+ — draai eenmalig 'brew install node' "
                "(of ./install_to_mac_vault.sh). '▶ Render MP4 Preview' werkt altijd direct zonder Node."
            )

        hf_url = str(st.session_state.get("last_hyperframes_url") or "").strip()
        if hf_url:
            st.caption(f"⚡ Actieve HyperFrames Studio URL: {hf_url}")

        prev_path = st.session_state.get("scene_preview_path")
        if prev_path and Path(prev_path).exists() and st.session_state.get("scene_preview_sig") == preview_sig:
            st.caption(f"🟢 MP4 Preview ({res_wh[0]}×{res_wh[1]} · {len(preview_pool[:48])} clips: 🎬 {sc_pv_v} / 📷 {sc_pv_i} · ~{est_sec:.1f}s)")
            st.video(Path(prev_path).read_bytes(), format="video/mp4")


def _ensure_pool_analyzed(conn, pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Analyze any unanalyzed clips in active_pool automatically before Automate Everything runs."""
    missing = [a for a in pool if not a.get("analyzed_at")]
    if not missing:
        return pool
    pbar = st.progress(0.0, text="Auto-analyse van nieuwe clips...")
    for idx, item in enumerate(missing):
        full_p = config.VAULT_DIR / item["rel_path"]
        res = analyze_media_asset(full_p, item.get("media_type") or "video")
        if "error" not in res:
            db.update_asset_analysis(conn, item["file_id"], res)
        pbar.progress((idx + 1) / max(1, len(missing)), text=f"Scannen {idx + 1}/{len(missing)}: {item['filename']}")
    pbar.empty()
    fresh = {a["file_id"]: a for a in db.fetch_assets(conn)}
    return [fresh.get(a["file_id"], a) for a in pool]


def _render_tab_director(
    conn,
    filtered: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    track: dict[str, Any] | None,
    scenes: list[dict[str, Any]] | None = None,
) -> None:
    st.markdown(render_banner("Alchemist Montage-Regisseur", "Laat het algoritme automatisch snijden op beats én emotionele dynamiek, met volledige regie over restricties, stills-mix en strobe-exploratie."), unsafe_allow_html=True)

    if not track:
        st.warning("Analyseer eerst een muziektrack op de pagina **🎵 Muziek & Dynamiek**.")
        return

    with st.container(border=True):
        st.markdown(
            render_category_header(
                "sort",
                "🎞️",
                "Clip-Bron Voor Montage",
                "Kies of Alchemist uit je hele Vault monteert of zich richt op één specifieke scène (of je actieve Vault-selectie).",
            ),
            unsafe_allow_html=True,
        )
        scene_list = scenes or []
        pool_opts = ["Volledige Vault"]
        if len(filtered) != len(all_assets):
            pool_opts.insert(0, f"Vault-selectie ({len(filtered)} clips)")
        for sc in scene_list:
            pool_opts.append(f"Scène: {sc['name']}")
        pool_choice = st.selectbox("Bronselectie voor Alchemist", pool_opts, key="dir_pool_src")
        if pool_choice.startswith("Vault-selectie"):
            active_pool = filtered
        elif pool_choice.startswith("Scène: "):
            tgt_sc = pool_choice.split("Scène: ", 1)[1].strip()
            active_pool = db.order_assets_by_scene_sorter(all_assets, scene_list, scope_scene=tgt_sc)
        else:
            active_pool = db.order_assets_by_scene_sorter(all_assets, scene_list, include_unassigned=True)

        excl_muted = st.checkbox(
            "🔇 Gemute clips uitsluiten van automatische montage",
            value=bool(st.session_state.get("dir_exclude_muted", True)),
            key="dir_exclude_muted",
        )
        muted_skipped = sum(1 for a in active_pool if a.get("preview_muted")) if excl_muted else 0
        if excl_muted:
            active_pool = [a for a in active_pool if not a.get("preview_muted")]

        n_v = sum(1 for a in active_pool if a.get("media_type") != "image")
        n_i = sum(1 for a in active_pool if a.get("media_type") == "image")
        m_txt = f" • 🔇 {muted_skipped} gemute overgeslagen" if muted_skipped else ""
        st.caption(f"Beschikbaar in gekozen bron: **🎬 {n_v} videoclips • 📷 {n_i} foto-stills{m_txt}**")
        if not active_pool:
            st.warning("Geen clips beschikbaar in deze bron. Kies een andere bron of unmute clips in Scène-Studio.")
            return

    with st.container(border=True):
        st.markdown(
            render_category_header(
                "music",
                "🌀",
                "Alchemist Regie, Stills-Mix & Muziek-Adherentie",
                "Uitgangspunt voor montage = videoclips (0% stills). Verhoog de stills-schuif om foto's met subtiele Ken Burns beweging mee te monteren.",
            ),
            unsafe_allow_html=True,
        )
        # Preset selector + Hero Action Buttons
        preset_keys = list(PRESETS.keys())
        col_p, col_auto, col_abc = st.columns([2.2, 1.5, 1.3])
        sel_preset = col_p.selectbox(
            "Regisseur-Stijl (Preset)",
            preset_keys,
            index=preset_keys.index(st.session_state.get("active_preset", "alchemist_auto")),
            format_func=lambda k: PRESETS[k]["label"],
        )
        if sel_preset != st.session_state.get("active_preset"):
            st.session_state["active_preset"] = sel_preset
            st.session_state["settings_dict"] = settings_from_preset(sel_preset).to_dict()

        st.caption(PRESETS[sel_preset]["description"])

        s_dict = dict(st.session_state["settings_dict"])
        kp = f"cfg_{sel_preset}"

        with st.expander("🎛️ Alchemist Restricties & Creatieve Exploratie", expanded=True):
            c1, c2, c3 = st.columns(3)
            s_dict["music_adherence"] = c1.slider(
                "Muziek-Adherentie (%)",
                0, 100, int(s_dict.get("music_adherence", 80)),
                key=f"{kp}_adherence",
                help="Hoe strak cuts op beats, drops en energie-omslagen moeten landen.",
            )
            s_dict["strobe_bpm_exploration"] = c2.slider(
                "Strobe & BPM Exploratie (%)",
                0, 100, int(s_dict.get("strobe_bpm_exploration", 35)),
                key=f"{kp}_strobe",
                help="0% = geen strobe; hoger = snellere 1/2 en 1/4-beat ritmische clusters op energiepieken.",
            )
            s_dict["story_order_lock"] = c3.slider(
                "Verhaalvolgorde Vasthouden (%)",
                0, 100, int(s_dict.get("story_order_lock", 55)),
                key=f"{kp}_story",
                help="100% = volg strikt jouw scène-volgorde 1, 2, 3...; lager = vrije montage op energie & sfeer.",
            )

            c4, c5, c6 = st.columns(3)
            s_dict["pacing_min_sec"] = c4.slider("Min. Clipduur (sec)", 0.15, 6.0, float(s_dict.get("pacing_min_sec", 0.25)), 0.05, key=f"{kp}_pmin")
            s_dict["pacing_max_sec"] = c5.slider("Max. Clipduur (sec)", 1.5, 18.0, float(s_dict.get("pacing_max_sec", 9.5)), 0.5, key=f"{kp}_pmax")
            if n_i > 0:
                s_dict["stills_ratio_target"] = c6.slider(
                    "📷 Stills / Foto's inmengen (0% = Alleen video's → 100% = Gelijkwaardig aan video's)",
                    0,
                    100,
                    int(s_dict.get("stills_ratio_target", 0)),
                    key=f"{kp}_stills",
                    help="0% = gebruik alléén videoclips (tenzij er geen video's zijn). 100% = foto-stills en videoclips even zwaar meewegen.",
                )
            else:
                s_dict["stills_ratio_target"] = 0
                c6.caption("📷 Alleen video's in deze bron (0 stills)")

            c7, c8, c9 = st.columns(3)
            if n_i > 0 and int(s_dict.get("stills_ratio_target", 0)) > 0:
                s_dict["still_subtlety"] = c7.slider("📷 Still-Beweging Kracht (alleen stills)", 0.5, 1.5, float(s_dict.get("still_subtlety", 1.0)), 0.05, key=f"{kp}_subtle")
            else:
                s_dict["still_subtlety"] = float(s_dict.get("still_subtlety", 1.0))
                c7.caption("🎞️ Video's blijven origineel (geen Ken Burns op videoclips).")
            s_dict["cross_dissolve_calm"] = c8.slider("Cross-Dissolves op Rustige Delen (%)", 0, 100, int(s_dict.get("cross_dissolve_calm", 40)), key=f"{kp}_dissolve")
            color_modes = ["smooth", "drop_contrast", "psychedelic_contrast", "neutral"]
            cur_cm = s_dict.get("color_flow_mode", "smooth")
            s_dict["color_flow_mode"] = c9.selectbox(
                "Kleur- & Lichtregie",
                color_modes,
                index=color_modes.index(cur_cm if cur_cm in color_modes else "smooth"),
                key=f"{kp}_cflow",
                format_func=lambda m: {
                    "smooth": "Vloeiende Kleurboog",
                    "drop_contrast": "Donker Couplet → Knallende Drop",
                    "psychedelic_contrast": "Psychedelisch Kleurcontrast",
                    "neutral": "Neutraal",
                }[m],
            )

            t1, t2, t3, t4, t5, t6 = st.columns(6)
            s_dict["build_up_riser"] = t1.checkbox("Build-Up Riser", value=bool(s_dict.get("build_up_riser", True)), key=f"{kp}_riser")
            s_dict["camera_grammar"] = t2.checkbox("Camera-Flow", value=bool(s_dict.get("camera_grammar", True)), key=f"{kp}_cam")
            s_dict["allow_subtle_retime"] = t3.checkbox("Subtle Retime", value=bool(s_dict.get("allow_subtle_retime", True)), key=f"{kp}_retime")
            s_dict["enable_v2_runner_ups"] = t4.checkbox("V2 Runner-Ups", value=bool(s_dict.get("enable_v2_runner_ups", True)), key=f"{kp}_v2")
            s_dict["enable_v3_flashes"] = t5.checkbox("V3 Drop Flashes", value=bool(s_dict.get("enable_v3_flashes", False)), key=f"{kp}_v3")
            s_dict["unique_clips_only"] = t6.checkbox("Unieke Clips", value=bool(s_dict.get("unique_clips_only", False)), key=f"{kp}_uniq")

            a1, a2, a3, a4 = st.columns(4)
            s_dict["artifact_guard_sec"] = a1.slider("AI Artifact Guard (s)", 0.0, 1.0, float(s_dict.get("artifact_guard_sec", 0.35)), 0.05, key=f"{kp}_guard")
            s_dict["beat_anticipation_ms"] = a2.slider("Beat Anticipation (ms)", -80, 0, int(s_dict.get("beat_anticipation_ms", -33)), 5, key=f"{kp}_anti")
            s_dict["repetition_cooldown"] = a3.slider("Anti-Herhaling (clips)", 1, 15, int(s_dict.get("repetition_cooldown", 4)), key=f"{kp}_cool")
            s_dict["seed"] = a4.number_input("Creatieve Seed", 1, 99999, int(s_dict.get("seed", 42)), key=f"{kp}_seed")

        st.session_state["settings_dict"] = s_dict
        settings = EditSettings(**s_dict)

        d_stat, d_btn = st.columns([3.0, 1.3])
        if _has_unsaved_settings():
            d_stat.caption("● Niet-opgeslagen regisseur-instellingen — druk rechts of in de zijbalk op 💾 Opslaan.")
        else:
            saved_at = st.session_state.get("last_saved_at") or "—"
            d_stat.caption(f"✅ Regisseur-instellingen veilig opgeslagen ({saved_at})")
        if d_btn.button("💾 Regisseur-Instellingen Opslaan", key="btn_save_director_cfg", use_container_width=True):
            ts = _persist_now(conn)
            st.toast(f"Instellingen opgeslagen ({ts})!")
            st.rerun()

        run_auto = col_auto.button("✨ Automate Everything (Genereer + Preview)", type="primary", use_container_width=True)
        run_abc = col_abc.button("🎲 Genereer A / B / C Takes", use_container_width=True)

    assets_by_id = {a["file_id"]: a for a in all_assets}

    if run_auto:
        active_pool = _ensure_pool_analyzed(conn, active_pool)
        assets_by_id = {a["file_id"]: a for a in db.fetch_assets(conn)}
        tl_a = generate_timeline(active_pool, track, settings, locked_slots=st.session_state["locked_slots"])
        st.session_state["takes"] = {"A": tl_a}
        st.session_state["active_take_key"] = "A"
        out_p = config.CACHE_DIR / f"preview_{track['track_id']}_A.mp4"
        pbar = st.progress(0.0, text="Alchemist bouwt jouw preview...")
        preview_end = min(float(track["duration_sec"]), 18.0) if float(track["duration_sec"]) > 22.0 else None
        render_timeline_preview(
            tl_a,
            track,
            assets_by_id,
            out_p,
            start_sec=0.0,
            end_sec=preview_end,
            progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
        )
        st.session_state["preview_video_path"] = str(out_p)
        st.rerun()
    elif run_abc:
        active_pool = _ensure_pool_analyzed(conn, active_pool)
        assets_by_id = {a["file_id"]: a for a in db.fetch_assets(conn)}
        takes = generate_abc_takes(active_pool, track, settings, locked_slots=st.session_state["locked_slots"])
        st.session_state["takes"] = takes
        st.session_state["active_take_key"] = "A"
        if not st.session_state.get("preview_video_path"):
            out_p = config.CACHE_DIR / f"preview_{track['track_id']}_A.mp4"
            pbar = st.progress(0.0, text="Preview Take A bouwen...")
            preview_end = min(float(track["duration_sec"]), 18.0) if float(track["duration_sec"]) > 22.0 else None
            render_timeline_preview(
                takes["A"],
                track,
                assets_by_id,
                out_p,
                start_sec=0.0,
                end_sec=preview_end,
                progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
            )
            st.session_state["preview_video_path"] = str(out_p)
        st.success("Take A, B en C gegenereerd!")
        st.rerun()

    takes = st.session_state.get("takes") or {}
    saved_projects = db.list_edit_projects(conn)
    if not takes:
        if saved_projects:
            with st.expander("📂 Opgeslagen Project Laden"):
                p_map = {p["project_id"]: f"{p['name']} ({p['updated_at'][:10]})" for p in saved_projects}
                sel_pid = st.selectbox("Kies project", list(p_map.keys()), format_func=lambda k: p_map[k])
                if st.button("Laad Project", type="primary"):
                    loaded = next(p for p in saved_projects if p["project_id"] == sel_pid)
                    st.session_state["project_name"] = loaded["name"]
                    if loaded.get("settings"):
                        st.session_state["settings_dict"] = loaded["settings"]
                    st.session_state["takes"] = loaded.get("takes") or ({"A": loaded["timeline"]} if loaded.get("timeline") else {})
                    st.session_state["active_take_key"] = "A"
                    if loaded.get("track_id"):
                        st.session_state["active_track_id"] = loaded["track_id"]
                    st.rerun()
        st.info("Klik op **✨ Automate Everything** om direct je eerste muziekgedreven montage te genereren en te bekijken!")
        return

    # Take switcher
    take_keys = list(takes.keys())
    if len(take_keys) > 1:
        st.session_state["active_take_key"] = st.radio(
            "Kies Regisseur-Take",
            take_keys,
            index=take_keys.index(st.session_state.get("active_take_key", "A")) if st.session_state.get("active_take_key") in take_keys else 0,
            horizontal=True,
            format_func=lambda k: f"Take {k} ({takes[k]['summary']['total_cuts']} cuts • gem. {takes[k]['summary']['avg_cut_sec']}s)",
        )
    active_key = st.session_state.get("active_take_key", take_keys[0])
    timeline = takes[active_key]
    summ = timeline["summary"]

    sm1, sm2, sm3, sm4, sm5 = st.columns(5)
    sm1.metric("Totaal Cuts", summ["total_cuts"])
    sm2.metric("Gem. Clipduur", f"{summ['avg_cut_sec']}s")
    sm3.metric("Stills Aandeel", f"{summ['stills_pct']}%")
    sm4.metric("Strobe Cuts", summ["strobe_cuts"])
    sm5.metric("Dissolves", summ["dissolves"])

    fig_nle = _plot_nle_timeline(timeline, track)
    if fig_nle is not None:
        st.plotly_chart(fig_nle, use_container_width=True)
    else:
        st.warning("Grafiek vereist 'plotly'. Start via Open_Video-Vault.command of draai: ~/setup_ai_video_vault_mac.sh --reinstall-pip")

    # Preview rendering controls
    pr1, pr2, pr3 = st.columns([2, 1.5, 1.5])
    sec_names = ["Volledige Tijdlijn"] + [f"{i+1}. {s['name']} ({s['start']:.1f}–{s['end']:.1f}s)" for i, s in enumerate(track.get("sections") or [])]
    chosen_scope = pr1.selectbox("Preview Bereik", sec_names)
    if pr2.button("▶ Render Preview van Selectie", type="primary", use_container_width=True):
        s_t, e_t = 0.0, None
        if not chosen_scope.startswith("Volledige"):
            idx = int(chosen_scope.split(".", 1)[0]) - 1
            sec = track["sections"][idx]
            s_t, e_t = float(sec["start"]), float(sec["end"])
        out_p = config.CACHE_DIR / f"preview_{track['track_id']}_{active_key}.mp4"
        pbar = st.progress(0.0, text="Preview renderen...")
        render_timeline_preview(
            timeline,
            track,
            assets_by_id,
            out_p,
            start_sec=s_t,
            end_sec=e_t,
            progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
        )
        st.session_state["preview_video_path"] = str(out_p)
        st.rerun()

    # Save & Load montage projects
    proj_name = pr3.text_input("Projectnaam", value=st.session_state.get("project_name", "AI_Music_Video_01"))
    st.session_state["project_name"] = proj_name
    ps1, ps2, ps3 = st.columns([1.4, 1.8, 1.0])
    if ps1.button("💾 Montage-Project Opslaan in Database", use_container_width=True):
        pid = _safe_slug(proj_name)
        db.save_edit_project(
            conn,
            {
                "project_id": pid,
                "name": proj_name,
                "track_id": track["track_id"],
                "fps": settings.fps,
                "settings": s_dict,
                "timeline": timeline,
                "takes": takes,
            },
        )
        st.success(f"Project '{proj_name}' opgeslagen!")
    if saved_projects:
        p_map = {p["project_id"]: f"{p['name']} ({p['updated_at'][:10]})" for p in saved_projects}
        sel_pid = ps2.selectbox("Opgeslagen projecten", list(p_map.keys()), format_func=lambda k: p_map[k], label_visibility="collapsed")
        if ps3.button("📂 Laden", use_container_width=True):
            loaded = next(p for p in saved_projects if p["project_id"] == sel_pid)
            st.session_state["project_name"] = loaded["name"]
            if loaded.get("settings"):
                st.session_state["settings_dict"] = loaded["settings"]
            st.session_state["takes"] = loaded.get("takes") or ({"A": loaded["timeline"]} if loaded.get("timeline") else {})
            st.session_state["active_take_key"] = "A"
            if loaded.get("track_id"):
                st.session_state["active_track_id"] = loaded["track_id"]
            st.rerun()

    if st.session_state.get("preview_video_path") and Path(st.session_state["preview_video_path"]).exists():
        st.video(st.session_state["preview_video_path"])

    # Interactive Shot-List Inspector & Swapper
    with st.expander("🎞️ Shot-List Inspector — Wissel Clips, Pas Still-Beweging aan of Lock Slots", expanded=False):
        asset_id_list = [a["file_id"] for a in all_assets]
        asset_label_map = {a["file_id"]: f"{a['filename']} ({'Still' if a['media_type']=='image' else 'Video'})" for a in all_assets}
        for s in timeline["slots"]:
            idx = s["slot_idx"]
            with st.container(border=True):
                sc1, sc2, sc3, sc4, sc5 = st.columns([1.2, 2.2, 1.8, 1.2, 1.0])
                sc1.markdown(
                    f"**#{idx+1}** `{s['start_sec']:.2f}–{s['end_sec']:.2f}s`  \n"
                    f"<span style='font-size:0.76rem;color:#d4cef2;'>{s['section_name']} • E:{s['energy']}</span>",
                    unsafe_allow_html=True,
                )
                cur_fid = s["v1_file_id"]
                new_fid = sc2.selectbox(
                    "V1 Clip",
                    asset_id_list,
                    index=asset_id_list.index(cur_fid) if cur_fid in asset_id_list else 0,
                    format_func=lambda k: asset_label_map.get(k, k),
                    key=f"slot_pick_{active_key}_{idx}",
                    label_visibility="collapsed",
                )
                if new_fid != cur_fid:
                    updated = override_slot_clip(timeline, idx, assets_by_id[new_fid])
                    st.session_state["takes"][active_key] = updated
                    st.session_state["locked_slots"][idx] = updated["slots"][idx]
                    st.rerun()

                if s["v1_media_type"] == "image":
                    pkeys = list(STILL_MOTION_PROFILES.keys())
                    cur_mp = s.get("v1_still_motion") if s.get("v1_still_motion") in pkeys else "drift_push_in"
                    new_mp = sc3.selectbox(
                        "Still Motion",
                        pkeys,
                        index=pkeys.index(cur_mp),
                        format_func=lambda k: STILL_MOTION_PROFILES[k]["label"],
                        key=f"slot_still_{active_key}_{idx}",
                        label_visibility="collapsed",
                    )
                    if new_mp != cur_mp:
                        timeline["slots"][idx]["v1_still_motion"] = new_mp
                        timeline["slots"][idx]["locked"] = True
                        st.session_state["locked_slots"][idx] = timeline["slots"][idx]
                        st.rerun()
                else:
                    sc3.caption(f"In: {s.get('v1_in_sec',0):.2f}s • Snelheid: {s.get('v1_speed',1.0):.2f}x")

                if s.get("v2_filename"):
                    if sc4.button(f"⇄ Swap V2 ({s['v2_filename'][:14]})", key=f"swap_{active_key}_{idx}", use_container_width=True):
                        updated = swap_slot_with_v2(timeline, idx)
                        st.session_state["takes"][active_key] = updated
                        st.session_state["locked_slots"][idx] = updated["slots"][idx]
                        st.rerun()
                else:
                    sc4.caption("Geen V2")

                is_lk = bool(s.get("locked"))
                if sc5.button("🔓 Unlock" if is_lk else "🔒 Lock", key=f"lk_{active_key}_{idx}", use_container_width=True):
                    if is_lk:
                        timeline["slots"][idx]["locked"] = False
                        st.session_state["locked_slots"].pop(idx, None)
                    else:
                        timeline["slots"][idx]["locked"] = True
                        st.session_state["locked_slots"][idx] = timeline["slots"][idx]
                    st.rerun()


def main() -> None:
    conn = db.get_conn()
    try:
        _init_session_state(conn)
        if (
            st.session_state.get("auto_sync_on_startup")
            and not st.session_state.get("_auto_sync_done")
            and (
                cloud_sync.is_platform_connected("kling")
                or cloud_sync.is_platform_connected("google_flow")
            )
        ):
            st.session_state["_auto_sync_done"] = True
            import threading

            def _bg_cloud_sync() -> None:
                bg_conn = db.get_conn()
                try:
                    cloud_sync.sync_all_sources(bg_conn, include_local_scan=True)
                except Exception:
                    pass
                finally:
                    bg_conn.close()

            threading.Thread(target=_bg_cloud_sync, daemon=True).start()
        all_assets = db.fetch_assets(conn)
        scenes = db.list_scenes(conn)
        tracks = _sync_local_music_files(conn)

        active_page = st.session_state.get("active_page", "vault")
        if active_page not in VALID_PAGE_KEYS:
            active_page = "vault"
            st.session_state["active_page"] = active_page

        nav_cols = st.columns(len(STUDIO_PAGES))
        for idx, (p_key, p_lbl) in enumerate(STUDIO_PAGES):
            btn_type = "primary" if p_key == active_page else "secondary"
            if nav_cols[idx].button(p_lbl, key=f"topnav_{p_key}", type=btn_type, use_container_width=True):
                st.session_state["active_page"] = p_key
                st.rerun()

        filtered, sort_option, cols_per_row = _render_sidebar(conn, active_page, all_assets, scenes, tracks)

        if active_page not in ("vault", "scene_studio"):
            _render_cloud_sync_feedback(key_prefix="main")

        active_track = None
        if tracks:
            tid = st.session_state.get("active_track_id") or tracks[0]["track_id"]
            active_track = next((t for t in tracks if t["track_id"] == tid), tracks[0])

        if active_page == "vault":
            _render_tab_storyboard(conn, filtered, all_assets, scenes, sort_option, cols_per_row)
        elif active_page == "scene_studio":
            _render_tab_scene_studio(conn, all_assets, scenes, cols_per_row)
        elif active_page == "music":
            active_track = _render_tab_music(conn, all_assets, tracks) or active_track
        elif active_page == "director":
            _render_tab_director(conn, filtered, all_assets, active_track, scenes=scenes)
        else:
            _render_tab_export(all_assets, active_track)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
