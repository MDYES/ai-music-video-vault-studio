"""AI Video Vault — Alchemist Montage Studio (Storyboard + Dynamic Music Edit + DaVinci Resolve 4K)."""
from __future__ import annotations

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
from ui.tab_scene_studio import (
    build_board_payload as _build_board_payload,
    render_preview_queue_html as _render_preview_queue_html,
    render_tab_scene_studio as _render_tab_scene_studio,
)
from ui.tab_storyboard import (
    render_grid_card as _render_grid_card,
    render_scene_manager as _render_scene_manager,
    render_scene_toggle_widget as _render_scene_toggle_widget,
    render_tab_storyboard as _render_tab_storyboard,
)
from preview_renderer import render_timeline_preview
from still_motion import STILL_MOTION_PROFILES
from ui_theme import (
    inject_theme,
    render_banner,
    render_category_header,
    style_psychedelic_figure,
)
from video_analyzer import analyze_media_asset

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
