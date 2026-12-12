"""Auto-Director / beat-sync montage tab UI (NLE timeline chart, presets, A/B/C takes, and shot-list inspector)."""
from __future__ import annotations

import math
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
    select_director_pools,
    settings_from_preset,
    swap_slot_with_v2,
)
from preview_renderer import render_timeline_preview
from still_motion import STILL_MOTION_PROFILES
from ui.state import (
    has_unsaved_settings,
    persist_now,
    safe_slug,
)
from ui_theme import (
    render_banner,
    render_category_header,
    style_psychedelic_figure,
)
from video_analyzer import analyze_media_asset


def plot_nle_timeline(
    timeline: dict[str, Any],
    track: dict[str, Any],
    highlight_range: tuple[float, float] | None = None,
    highlight_label: str = "",
) -> Any:
    if go is None:
        return None
    fig = go.Figure()

    slots = timeline.get("slots") or []
    flashes = timeline.get("v3_flashes") or []
    e_curve = track.get("energy_curve") or []
    total_dur = max(
        float(track.get("duration_sec") or 0.0),
        float(timeline.get("duration_sec") or 0.0),
        max((float(s["end_sec"]) for s in slots), default=1.0),
        1.0,
    )

    # Subtle track lanes & dividers so Muziek / V3 Flashes / V1 Montage / V2 Runner-Up are cleanly separated
    lane_bands = [
        (0.42, 1.38, "rgba(109, 40, 217, 0.06)"),   # V2 Runner-Up
        (1.88, 3.06, "rgba(255, 255, 255, 0.03)"),  # V1 Montage
        (3.52, 4.38, "rgba(236, 72, 153, 0.06)"),   # V3 Flashes
        (4.84, 6.96, "rgba(34, 211, 238, 0.05)"),   # Muziek
    ]
    for y0, y1, bg in lane_bands:
        fig.add_shape(
            type="rect",
            x0=0.0,
            x1=total_dur,
            y0=y0,
            y1=y1,
            fillcolor=bg,
            line=dict(color="rgba(255, 255, 255, 0.08)", width=0.6),
            layer="below",
        )

    # Highlight selected Preview Bereik zone across all tracks
    if highlight_range is not None:
        hr_s = max(0.0, float(highlight_range[0]))
        hr_e = min(total_dur, float(highlight_range[1]))
        if hr_e > hr_s:
            fig.add_vrect(
                x0=hr_s,
                x1=hr_e,
                fillcolor="rgba(34, 211, 238, 0.14)",
                line_width=1.4,
                line_dash="dot",
                line_color="rgba(34, 211, 238, 0.85)",
                annotation_text=highlight_label or f"Bereik {hr_s:.1f}–{hr_e:.1f}s",
                annotation_position="top left",
                annotation_font=dict(size=10, color="#a5f3fc"),
            )

    # Audio energy curve on the dedicated Muziek lane (baseline at y=4.90 so fill stays inside Muziek track)
    if e_curve:
        ex = [float(p["t"]) for p in e_curve]
        ey = [4.95 + (max(0.0, min(10.0, float(p["v"]))) / 10.0) * 1.90 for p in e_curve]
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=[4.90] * len(ex),
                mode="lines",
                line=dict(width=0),
                hoverinfo="skip",
                showlegend=False,
            )
        )
        fig.add_trace(
            go.Scatter(
                x=ex,
                y=ey,
                name="Muziek Energie",
                mode="lines",
                line=dict(color="#22d3ee", width=2.6),
                fill="tonexty",
                fillcolor="rgba(34, 211, 238, 0.22)",
                hovertemplate="Tijd: %{x:.1f}s<br>Energie: %{customdata:.1f}/10<extra>Muziek</extra>",
                customdata=[float(p["v"]) for p in e_curve],
            )
        )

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
            y0=1.96,
            y1=2.98,
            fillcolor=col,
            opacity=0.90,
            line=dict(color=border_col, width=1.6 if s.get("is_strobe_burst") or s.get("locked") else 0.8),
        )
        fig.add_trace(
            go.Scatter(
                x=[(s_t + e_t) * 0.5],
                y=[2.47],
                mode="text",
                text=[f"{'📷' if is_still else '🎞️'}{s['slot_idx']+1}" if (e_t - s_t) >= 0.75 else ""],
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
                y0=0.50,
                y1=1.30,
                fillcolor="rgba(109, 40, 217, 0.40)",
                line=dict(color="rgba(167, 139, 250, 0.50)", width=0.7, dash="dot"),
            )
            fig.add_trace(
                go.Scatter(
                    x=[(s_t + e_t) * 0.5],
                    y=[0.90],
                    mode="markers",
                    marker=dict(size=6, opacity=0.01),
                    hovertext=f"V2 Runner-Up: {s['v2_filename']}",
                    hoverinfo="text",
                    showlegend=False,
                )
            )

    if flashes:
        fig.add_trace(
            go.Scatter(
                x=[float(vf["start_sec"]) for vf in flashes],
                y=[3.95] * len(flashes),
                mode="markers",
                name="V3 Beat Flashes",
                marker=dict(
                    symbol="diamond",
                    size=10,
                    color="#ec4899",
                    line=dict(color="#fdf2f8", width=1.0),
                ),
                hovertext=[
                    f"V3 Strobe Flash ({'📷 Still' if vf.get('media_type') == 'image' else '🎬 Clip'}): "
                    f"{vf.get('filename', '')}<br>{float(vf.get('start_sec', 0.0)):.2f}s • "
                    f"{float(vf.get('duration_sec', 0.0)) * 1000:.0f}ms"
                    + (f" • E:{vf['energy']}/10" if vf.get("energy") is not None else "")
                    for vf in flashes
                ],
                hoverinfo="text",
            )
        )

    fig = style_psychedelic_figure(fig, title="Alchemist Multi-Track Tijdlijn", height=430)
    fig.update_yaxes(
        tickvals=[0.90, 2.47, 3.95, 5.90],
        ticktext=["V2 Runner-Up", "V1 Montage", "V3 Flashes", "Muziek"],
        range=[0.18, 7.25],
        automargin=True,
    )
    fig.update_xaxes(title_text="Tijdlijn (sec)", range=[0.0, total_dur])
    fig.update_layout(
        margin=dict(l=98, r=24, t=48, b=78),
        legend=dict(
            orientation="h",
            yanchor="top",
            y=-0.18,
            xanchor="left",
            x=0.0,
            bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f5f5f5", size=11),
        ),
    )
    return fig


def ensure_pool_analyzed(conn, pool: list[dict[str, Any]]) -> list[dict[str, Any]]:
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


def render_tab_director(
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

    # --- BLOK 1: BRON & FILTER ---
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "sort",
                "🎞️",
                "1. Bron & Filter",
                "Bepaal uit welke scènes of clips Alchemist mag kiezen en hoe gemute clips en stills worden gefilterd.",
            ),
            unsafe_allow_html=True,
        )
        scene_list = scenes or []
        pool_opts = ["Volledige Vault"]
        if len(filtered) != len(all_assets):
            pool_opts.insert(0, f"Vault-selectie ({len(filtered)} clips)")
        for sc in scene_list:
            pool_opts.append(f"Scène: {sc['name']}")

        def _resolve_scoped(assets_src: list[dict[str, Any]], choice: str) -> tuple[list[dict[str, Any]], str, str]:
            if choice.startswith("Vault-selectie"):
                f_ids = {a["file_id"] for a in filtered}
                scoped = [a for a in assets_src if a["file_id"] in f_ids] if assets_src is not all_assets else list(filtered)
                return scoped, "filtered", ""
            if choice.startswith("Scène: "):
                tgt = choice.split("Scène: ", 1)[1].strip()
                return db.order_assets_by_scene_sorter(assets_src, scene_list, scope_scene=tgt), "scene", tgt
            return db.order_assets_by_scene_sorter(assets_src, scene_list, include_unassigned=True), "vault", ""

        bf1, bf2 = st.columns([2.2, 1.8])
        pool_choice = bf1.selectbox(
            "Clipbron / Scène voor Alchemist",
            pool_opts,
            key="dir_pool_src",
            help=(
                "Kies of de regisseur uit de volledige Vault monteert, uit je huidige Vault-filterselectie "
                "of strikt uit één specifieke scène. Bij één specifieke scène worden standaard ook uitsluitend "
                "stills uit diezelfde scène gebruikt voor zowel de montage als Strobe-flashes."
            ),
        )
        excl_muted = bf2.checkbox(
            "🔇 Gemute clips uitsluiten",
            value=bool(st.session_state.get("dir_exclude_muted", True)),
            key="dir_exclude_muted",
            help=(
                "Weert alle gemute videoclips én gemute foto-stills (gemarkeerd in Scène-Studio) uit zowel "
                "de gewone montage (V1/V2) als de Strobe-flashes (V3). Niet-gemute stills in de gekozen "
                "scène of bron blijven wel gewoon beschikbaar voor montage en Strobe."
            ),
        )

        scoped_raw, scope_mode, target_scene_name = _resolve_scoped(all_assets, pool_choice)

        allow_cross_scene_stills = False
        if scope_mode != "vault":
            allow_cross_scene_stills = st.checkbox(
                "📷 Ook stills uit andere scènes gebruiken (voor Strobe)",
                value=bool(st.session_state.get("dir_allow_cross_scene_stills", False)),
                key="dir_allow_cross_scene_stills",
                help=(
                    "Standaard UIT: wanneer je één scène kiest, gebruikt Alchemist uitsluitend stills uit diezelfde "
                    "scène. Zet deze optie alleen aan als je bewust ook niet-gemute stills uit andere scènes in je "
                    "Vault wilt toelaten als Strobe-flashes (gemute stills blijven altijd geweerd als het mute-filter aanstaat)."
                ),
            )

        pools = select_director_pools(
            scoped_assets=scoped_raw,
            all_assets=all_assets,
            scope_mode=scope_mode,
            exclude_muted=excl_muted,
            allow_cross_scene_stills=allow_cross_scene_stills,
        )
        active_pool = pools["active_pool"]
        scene_own_stills = pools["scene_own_stills"]
        strobe_stills = pools["strobe_stills"]
        muted_skipped = pools["muted_skipped"]
        muted_stills_skipped = pools["muted_stills_skipped"]

        n_v = sum(1 for a in active_pool if a.get("media_type") != "image")
        n_i = len(scene_own_stills)
        m_txt = f" • 🔇 {muted_skipped} gemute overgeslagen" if muted_skipped else ""
        stills_scope_txt = (
            f"Stills voor Strobe (Vault-breed): **⚡ {len(strobe_stills)}**"
            if (scope_mode == "vault" or allow_cross_scene_stills)
            else f"Eigen stills voor Strobe: **⚡ {len(strobe_stills)}**"
        )
        st.caption(
            f"Beschikbaar in gekozen bron: **🎬 {n_v} videoclips • 📷 {n_i} foto-stills{m_txt}** · {stills_scope_txt}"
        )

        if scope_mode == "scene" and len(scene_own_stills) == 0 and not allow_cross_scene_stills:
            extra_muted = (
                f" ({muted_stills_skipped} gemute still(s) zijn uitgesloten door het mute-filter)"
                if muted_stills_skipped > 0
                else ""
            )
            st.info(
                f"ℹ️ De geselecteerde scène **'{target_scene_name}'** bevat **0 eigen actieve stills**{extra_muted}. "
                "Er worden geen willekeurige stills uit andere scènes gebruikt — voeg stills toe aan deze scène, "
                "unmute ze in Scène-Studio of vink hierboven *'Ook stills uit andere scènes gebruiken'* aan."
            )

        if not active_pool:
            st.warning("Geen clips beschikbaar in deze bron. Kies een andere bron of unmute clips in Scène-Studio.")
            return

    # --- BLOK 2: STIJL, STROBE & STILLS ---
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "music",
                "🌀",
                "2. Stijl, Strobe & Stills",
                "Kies een montage-stijl, schakel Strobe-flashes aan of uit en stem tempo, stills-mix en filmregie af op de muziek.",
            ),
            unsafe_allow_html=True,
        )
        # Preset selector + Hero Action Buttons
        preset_keys = list(PRESETS.keys())
        col_p, col_auto, col_abc = st.columns([2.2, 1.5, 1.3])
        sel_preset = col_p.selectbox(
            "Montage-Preset (Regisseur-Stijl)",
            preset_keys,
            index=preset_keys.index(st.session_state.get("active_preset", "alchemist_auto")),
            format_func=lambda k: PRESETS[k]["label"],
            help=(
                "Kiest een compleet startprofiel voor snijtempo, beat-adherentie, kleurflow en overgangen. "
                "Je kunt daarna elke slider hieronder vrij aanpassen zonder je bronselectie kwijt te raken."
            ),
        )
        if sel_preset != st.session_state.get("active_preset"):
            st.session_state["active_preset"] = sel_preset
            st.session_state["settings_dict"] = settings_from_preset(sel_preset).to_dict()

        st.caption(PRESETS[sel_preset]["description"])

        s_dict = dict(st.session_state["settings_dict"])
        kp = f"cfg_{sel_preset}"

        # Prominent Strobe toggle (ON by default): respects selected scene AND mute filter
        st_col1, st_col2 = st.columns([2.3, 2.7])
        s_dict["enable_v3_flashes"] = st_col1.toggle(
            "⚡ Strobe-Flashes (Stills op BPM & Sfeer)",
            value=bool(s_dict.get("enable_v3_flashes", True)),
            key=f"{kp}_strobe_toggle",
            help=(
                "Standaard AAN: voegt korte, BPM- en sfeer/energie-gestuurde still-flashes toe op het V3-spoor. "
                "Respecteert strikt je gekozen scène (geen stills uit andere scènes, tenzij je die optie in Blok 1 aanzet) "
                "én het filter 'Gemute clips uitsluiten': gemute stills worden nooit gebruikt, niet-gemute stills in de "
                "gekozen scène wel. Zet uit voor nul strobe-flashes."
            ),
        )
        if s_dict["enable_v3_flashes"]:
            if strobe_stills:
                scope_lbl = (
                    f"scène '{target_scene_name}'"
                    if (scope_mode == "scene" and not allow_cross_scene_stills)
                    else ("Vault-selectie" if (scope_mode == "filtered" and not allow_cross_scene_stills) else "hele Vault")
                )
                st_col2.caption(
                    f"⚡ Strobe actief — **{len(strobe_stills)} stills** uit {scope_lbl} gekoppeld aan "
                    f"**{float(track.get('bpm') or 120.0):.1f} BPM** & energie/sfeer-curve."
                )
            else:
                st_col2.caption(
                    "⚠️ Strobe staat aan, maar er zijn **0 actieve stills** beschikbaar binnen deze bron — er worden geen still-flashes geplaatst."
                )
        else:
            st_col2.caption("Strobe uitgeschakeld — er worden geen V3 strobe-flashes toegevoegd.")

        with st.expander("🎛️ Fijnafstelling: Ritme, Stills & Restricties", expanded=True):
            st.caption("**🎵 Ritme, Tempo & Verhaalboog**")
            c1, c2, c3 = st.columns(3)
            s_dict["music_adherence"] = c1.slider(
                "Muziek-Adherentie (%)",
                0, 100, int(s_dict.get("music_adherence", 80)),
                key=f"{kp}_adherence",
                help=(
                    "Bepaalt hoe strak snijpunten vastklikken op beats, maten, drops en energie-omslagen. "
                    "Hoger (80–100%) = strak op de beat; lager (0–40%) = vrijer, vloeiender filmritme."
                ),
            )
            s_dict["strobe_bpm_exploration"] = c2.slider(
                "Strobe & BPM Exploratie (%)",
                0, 100, int(s_dict.get("strobe_bpm_exploration", 35)),
                key=f"{kp}_strobe",
                help=(
                    "Regelt hoe intens ritmische 1/2- en 1/4-beat versnellingen en flash-dichtheid op "
                    "energiepieken worden ingezet. 0% = rustige opbouw zonder snelle bursts; 70–100% = maximale piek-dynamiek."
                ),
            )
            s_dict["story_order_lock"] = c3.slider(
                "Verhaalvolgorde Vasthouden (%)",
                0, 100, int(s_dict.get("story_order_lock", 55)),
                key=f"{kp}_story",
                help=(
                    "100% = volgt strikt jouw scène- en clipvolgorde 1 → 2 → 3 uit de Snelle Sorteerder; "
                    "lager = laat Alchemist vrijer springen om de beste energie- en kleurmatch bij de muziek te vinden."
                ),
            )

            c4, c5, c6 = st.columns(3)
            s_dict["pacing_min_sec"] = c4.slider(
                "Min. Clipduur (sec)",
                0.15, 6.0, float(s_dict.get("pacing_min_sec", 0.25)), 0.05,
                key=f"{kp}_pmin",
                help=(
                    "De kortst toegestane duur van een reguliere V1-clip in seconden. "
                    "Lager (0.15–0.4s) laat snelle beat-cuts toe; hoger (1.5–4.0s) houdt de montage rustig en filmisch."
                ),
            )
            s_dict["pacing_max_sec"] = c5.slider(
                "Max. Clipduur (sec)",
                1.5, 18.0, float(s_dict.get("pacing_max_sec", 9.5)), 0.5,
                key=f"{kp}_pmax",
                help=(
                    "De langst toegestane duur dat één enkele clip mag blijven staan op rustige muziekdelen. "
                    "Verlaag dit (3–6s) als je vaker wilt wisselen tijdens coupletten of intro's."
                ),
            )
            if n_i > 0:
                s_dict["stills_ratio_target"] = c6.slider(
                    "📷 Stills toestaan in hoofdspoor (%)",
                    0,
                    100,
                    int(s_dict.get("stills_ratio_target", 0)),
                    key=f"{kp}_stills",
                    help=(
                        "Bepaalt het aandeel foto-stills uit de gekozen bron in de reguliere V1-montage. "
                        "0% = V1 gebruikt alleen videoclips (stills kunnen nog wel als V3 Strobe-flash meedoen); "
                        "100% = niet-gemute stills uit deze bron wegen op V1 even zwaar mee als videoclips."
                    ),
                )
            else:
                s_dict["stills_ratio_target"] = 0
                c6.caption("📷 Alleen video's in deze bron (0 eigen stills voor V1)")

            st.caption("**🎨 Stills-Beweging, Overgangen & Kleurregie**")
            c7, c8, c9 = st.columns(3)
            if n_i > 0 and int(s_dict.get("stills_ratio_target", 0)) > 0:
                s_dict["still_subtlety"] = c7.slider(
                    "📷 Still-Beweging Kracht (alleen stills)",
                    0.5, 1.5, float(s_dict.get("still_subtlety", 1.0)), 0.05,
                    key=f"{kp}_subtle",
                    help=(
                        "Schaalt de intensiteit van de Ken Burns / camera-beweging op foto-stills in V1. "
                        "0.5 = heel subtiele ademende beweging; 1.0 = standaard cinematisch; 1.5 = sterkere zoom/pan. "
                        "Videoclips blijven altijd origineel."
                    ),
                )
            else:
                s_dict["still_subtlety"] = float(s_dict.get("still_subtlety", 1.0))
                c7.caption("🎞️ Video's blijven origineel (Ken Burns geldt alleen voor stills op V1).")
            s_dict["cross_dissolve_calm"] = c8.slider(
                "Cross-Dissolves op Rustige Delen (%)",
                0, 100, int(s_dict.get("cross_dissolve_calm", 40)),
                key=f"{kp}_dissolve",
                help=(
                    "Kans en duur van zachte overvloeiers (cross-dissolves) tussen langere clips op rustige passages. "
                    "0% = uitsluitend harde cuts; ≥50% = vloeiende overgangen in intro's, bridges en rustige delen."
                ),
            )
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
                help=(
                    "Stuurt hoe opeenvolgende clips op kleur en helderheid worden gekozen: vloeiende overgangen "
                    "(Vloeiende Kleurboog), contrast-explosies op drops, maximaal psychedelisch kleurcontrast of neutraal."
                ),
            )

            st.caption("**🎬 Filmregie & Technische Bewaking**")
            t1, t2, t3, t4, t5 = st.columns(5)
            s_dict["build_up_riser"] = t1.checkbox(
                "Build-Up Riser",
                value=bool(s_dict.get("build_up_riser", True)),
                key=f"{kp}_riser",
                help="Versnelt het kniptempo geleidelijk tijdens build-up secties zodat de spanning oploopt richting de drop.",
            )
            s_dict["camera_grammar"] = t2.checkbox(
                "Camera-Flow",
                value=bool(s_dict.get("camera_grammar", True)),
                key=f"{kp}_cam",
                help="Voorkomt schokkende tegenovergestelde camerabewegingen (bijv. pan-links direct gevolgd door pan-rechts) en kiest close-ups op pieken.",
            )
            s_dict["allow_subtle_retime"] = t3.checkbox(
                "Subtle Retime",
                value=bool(s_dict.get("allow_subtle_retime", True)),
                key=f"{kp}_retime",
                help="Laat een clip heel licht vertragen (tot ~0.72x) als hij net iets korter is dan het muzikale slot, voor vloeiende dekking zonder gaten.",
            )
            s_dict["enable_v2_runner_ups"] = t4.checkbox(
                "V2 Runner-Ups",
                value=bool(s_dict.get("enable_v2_runner_ups", True)),
                key=f"{kp}_v2",
                help="Plaatst voor elk slot het op-één-na beste alternatief op spoor V2 (in DaVinci Resolve en in de Shot-List Inspector om met 1 klik te wisselen).",
            )
            s_dict["unique_clips_only"] = t5.checkbox(
                "Unieke Clips",
                value=bool(s_dict.get("unique_clips_only", False)),
                key=f"{kp}_uniq",
                help="Probeert elke clip maximaal één keer te gebruiken in de hele montage. Handig bij grote Vaults; zet uit bij korte scènes met weinig clips.",
            )

            a1, a2, a3, a4 = st.columns(4)
            s_dict["artifact_guard_sec"] = a1.slider(
                "AI Artifact Guard (s)",
                0.0, 1.0, float(s_dict.get("artifact_guard_sec", 0.35)), 0.05,
                key=f"{kp}_guard",
                help="Snijdt de eerste en laatste fractie van AI-videoclips weg om morphing- of start/eind-artefacten buiten beeld te houden.",
            )
            s_dict["beat_anticipation_ms"] = a2.slider(
                "Beat Anticipation (ms)",
                -80, 0, int(s_dict.get("beat_anticipation_ms", -33)), 5,
                key=f"{kp}_anti",
                help="Verschuift snijpunten enkele milliseconden vóór de exacte beat (meestal -33 ms / ~1 frame), zodat cuts voor het oog strakker op de kick landen.",
            )
            s_dict["repetition_cooldown"] = a3.slider(
                "Anti-Herhaling (clips)",
                1, 15, int(s_dict.get("repetition_cooldown", 4)),
                key=f"{kp}_cool",
                help="Minimum aantal andere clips dat ertussen moet zitten voordat dezelfde videoclip opnieuw gekozen mag worden.",
            )
            s_dict["seed"] = a4.number_input(
                "Creatieve Seed",
                1, 99999, int(s_dict.get("seed", 42)),
                key=f"{kp}_seed",
                help="Vaste willekeurs-seed voor reproduceerbare montages. Verander dit getal om met exact dezelfde instellingen een frisse nieuwe variatie te genereren.",
            )

        st.session_state["settings_dict"] = s_dict
        settings = EditSettings(**s_dict)

        d_stat, d_btn = st.columns([3.0, 1.3])
        if has_unsaved_settings():
            d_stat.caption("● Niet-opgeslagen regisseur-instellingen — druk rechts of in de zijbalk op 💾 Opslaan.")
        else:
            saved_at = st.session_state.get("last_saved_at") or "—"
            d_stat.caption(f"✅ Regisseur-instellingen veilig opgeslagen ({saved_at})")
        if d_btn.button(
            "💾 Regisseur-Instellingen Opslaan",
            key="btn_save_director_cfg",
            use_container_width=True,
            help="Bewaart je huidige preset, Strobe-keuze en alle fijnafstellingen blijvend in studio_settings.json zodat ze bij herstart bewaard blijven.",
        ):
            ts = persist_now(conn)
            st.toast(f"Instellingen opgeslagen ({ts})!")
            st.rerun()

        run_auto = col_auto.button(
            "✨ Automate Everything (Genereer + Preview)",
            type="primary",
            use_container_width=True,
            help=(
                "Analyseert eventuele nieuwe clips, bouwt direct Take A op basis van je bron, Strobe-instelling "
                "en muziekdynamiek, en rendert meteen een eerste MP4-preview."
            ),
        )
        run_abc = col_abc.button(
            "🎲 Genereer A / B / C Takes",
            use_container_width=True,
            help=(
                "Genereert drie verschillende regisseur-varianten tegelijk: Take A (jouw huidige instellingen), "
                "Take B (alternatief ritme & hogere beat-exploratie) en Take C (sterker kleur- en verhaalcontrast) "
                "zodat je direct kunt vergelijken."
            ),
        )

    assets_by_id = {a["file_id"]: a for a in all_assets}

    if run_auto:
        active_pool = ensure_pool_analyzed(conn, active_pool)
        fresh_all = db.fetch_assets(conn)
        assets_by_id = {a["file_id"]: a for a in fresh_all}
        fresh_scoped, fresh_mode, _ = _resolve_scoped(fresh_all, pool_choice)
        fresh_pools = select_director_pools(
            scoped_assets=fresh_scoped,
            all_assets=fresh_all,
            scope_mode=fresh_mode,
            exclude_muted=excl_muted,
            allow_cross_scene_stills=allow_cross_scene_stills,
        )
        tl_a = generate_timeline(
            fresh_pools["active_pool"],
            track,
            settings,
            locked_slots=st.session_state["locked_slots"],
            project_stills=fresh_pools["strobe_stills"],
            exclude_muted=excl_muted,
        )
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
        active_pool = ensure_pool_analyzed(conn, active_pool)
        fresh_all = db.fetch_assets(conn)
        assets_by_id = {a["file_id"]: a for a in fresh_all}
        fresh_scoped, fresh_mode, _ = _resolve_scoped(fresh_all, pool_choice)
        fresh_pools = select_director_pools(
            scoped_assets=fresh_scoped,
            all_assets=fresh_all,
            scope_mode=fresh_mode,
            exclude_muted=excl_muted,
            allow_cross_scene_stills=allow_cross_scene_stills,
        )
        takes = generate_abc_takes(
            fresh_pools["active_pool"],
            track,
            settings,
            locked_slots=st.session_state["locked_slots"],
            project_stills=fresh_pools["strobe_stills"],
            exclude_muted=excl_muted,
        )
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
                sel_pid = st.selectbox(
                    "Kies project",
                    list(p_map.keys()),
                    format_func=lambda k: p_map[k],
                    help="Kies een eerder in de database opgeslagen montage-project om direct terug te laden.",
                )
                if st.button(
                    "Laad Project",
                    type="primary",
                    help="Herstelt de opgeslagen tijdlijn, A/B/C takes en instellingen van het gekozen project.",
                ):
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

    # --- BLOK 3: TIJDLIJN & PREVIEW ---
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "preview",
                "📊",
                "3. Tijdlijn & Preview",
                "Vergelijk takes, bekijk alle sporen op de tijdlijn, luister het gekozen muziekbereik voor en render je MP4-preview.",
            ),
            unsafe_allow_html=True,
        )

        # Take switcher
        take_keys = list(takes.keys())
        if len(take_keys) > 1:
            st.session_state["active_take_key"] = st.radio(
                "Kies Regisseur-Take",
                take_keys,
                index=take_keys.index(st.session_state.get("active_take_key", "A")) if st.session_state.get("active_take_key") in take_keys else 0,
                horizontal=True,
                format_func=lambda k: f"Take {k} ({takes[k]['summary']['total_cuts']} cuts • gem. {takes[k]['summary']['avg_cut_sec']}s)",
                help="Schakel tussen Take A (jouw instellingen), Take B (alternatief ritme) en Take C (sterker contrast) om de beste montage te kiezen.",
            )
        active_key = st.session_state.get("active_take_key", take_keys[0])
        timeline = takes[active_key]
        summ = timeline["summary"]

        sm1, sm2, sm3, sm4, sm5 = st.columns(5)
        sm1.metric("Totaal Cuts", summ["total_cuts"], help="Aantal opeenvolgende V1-clips in de gegenereerde montage.")
        sm2.metric("Gem. Clipduur", f"{summ['avg_cut_sec']}s", help="Gemiddelde duur per V1-clip over de hele track.")
        sm3.metric("Stills Aandeel", f"{summ['stills_pct']}%", help="Percentage foto-stills over V1-slots én V3 Strobe-flashes samen.")
        sm4.metric("Strobe Cuts", summ["strobe_cuts"], help="Totaal aantal ritmische strobe-bursts en V3 Strobe-flashes.")
        sm5.metric("Dissolves", summ["dissolves"], help="Aantal zachte cross-dissolve overgangen op rustige muziekdelen.")

        track_dur = float(track.get("duration_sec") or timeline.get("duration_sec") or 0.0)
        sec_list = track.get("sections") or []
        sec_names = ["Volledige Tijdlijn"] + [
            f"{i+1}. {s['name']} ({float(s['start']):.1f}–{float(s['end']):.1f}s)"
            for i, s in enumerate(sec_list)
        ]
        scope_bounds: dict[str, tuple[float, float, bool]] = {
            "Volledige Tijdlijn": (0.0, track_dur, False)
        }
        for i, s in enumerate(sec_list):
            lbl = sec_names[i + 1]
            scope_bounds[lbl] = (float(s["start"]), float(s["end"]), True)

        if st.session_state.get("dir_preview_scope") not in sec_names:
            st.session_state["dir_preview_scope"] = sec_names[0]
        pre_scope = str(st.session_state.get("dir_preview_scope") or sec_names[0])
        pre_s, pre_e, pre_partial = scope_bounds.get(pre_scope, (0.0, track_dur, False))

        fig_nle = plot_nle_timeline(
            timeline,
            track,
            highlight_range=(pre_s, pre_e) if pre_partial else None,
            highlight_label=(f"🎯 {pre_scope}" if pre_partial else ""),
        )
        if fig_nle is not None:
            st.plotly_chart(fig_nle, use_container_width=True, config={"displayModeBar": False})
        else:
            st.warning("Grafiek vereist 'plotly'. Start via Open_Video-Vault.command of draai: ~/setup_ai_video_vault_mac.sh --reinstall-pip")

        # Preview rendering controls + synced audio playbar
        pr1, pr2, pr3 = st.columns([2, 1.5, 1.5])
        chosen_scope = pr1.selectbox(
            "Preview Bereik",
            sec_names,
            key="dir_preview_scope",
            help=(
                "Kies de volledige tijdlijn of één specifieke muzieksectie (bijv. Intro, Build-up of Drop/Climax). "
                "De grafiek markeert dit tijdvak direct én de audio-playbar eronder start automatisch op het begintijdstip."
            ),
        )
        scope_s, scope_e, is_partial_scope = scope_bounds.get(chosen_scope, (0.0, track_dur, False))
        scope_dur = max(0.0, scope_e - scope_s)

        if pr2.button(
            "▶ Render Preview van Selectie",
            type="primary",
            use_container_width=True,
            help="Rendert een snelle MP4-preview voor het gekozen Preview Bereik zodat je direct het beeld op de muziek kunt beoordelen.",
        ):
            s_t = scope_s if is_partial_scope else 0.0
            e_t = scope_e if is_partial_scope else None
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
        proj_name = pr3.text_input(
            "Projectnaam",
            value=st.session_state.get("project_name", "AI_Music_Video_01"),
            help="Naam waaronder deze montage-tijdlijn en takes worden opgeslagen in de database en geëxporteerd naar DaVinci Resolve.",
        )
        st.session_state["project_name"] = proj_name

        # Synced audio playbar for the selected Preview Bereik
        audio_abs = Path(track["abs_path"]) if track.get("abs_path") else None
        if audio_abs and audio_abs.exists():
            audio_start = max(0, int(round(scope_s)))
            audio_end = max(audio_start + 1, int(math.ceil(scope_e))) if is_partial_scope else None
            st.caption(
                f"🎧 Audio-bereik: **{chosen_scope}** · `{scope_s:.1f}s – {scope_e:.1f}s` "
                f"(duur `{scope_dur:.1f}s` · `{float(track.get('bpm') or 120.0):.1f} BPM`)"
            )
            st.audio(str(audio_abs), start_time=audio_start, end_time=audio_end)

        ps1, ps2, ps3 = st.columns([1.4, 1.8, 1.0])
        if ps1.button(
            "💾 Montage-Project Opslaan in Database",
            use_container_width=True,
            help="Slaat de huidige tijdlijn, alle gegenereerde A/B/C takes en instellingen op onder bovenstaande projectnaam.",
        ):
            pid = safe_slug(proj_name)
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
            sel_pid = ps2.selectbox(
                "Opgeslagen projecten",
                list(p_map.keys()),
                format_func=lambda k: p_map[k],
                label_visibility="collapsed",
                help="Selecteer een eerder opgeslagen montage-project uit de database.",
            )
            if ps3.button(
                "📂 Laden",
                use_container_width=True,
                help="Laadt het geselecteerde montage-project inclusief opgeslagen takes en instellingen.",
            ):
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
                    help="Kies handmatig een andere clip of still voor dit tijdslot (het slot wordt automatisch gelockt).",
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
                        help="Kies het specifieke Ken Burns / camerabewegingsprofiel voor deze still.",
                    )
                    if new_mp != cur_mp:
                        timeline["slots"][idx]["v1_still_motion"] = new_mp
                        timeline["slots"][idx]["locked"] = True
                        st.session_state["locked_slots"][idx] = timeline["slots"][idx]
                        st.rerun()
                else:
                    sc3.caption(f"In: {s.get('v1_in_sec',0):.2f}s • Snelheid: {s.get('v1_speed',1.0):.2f}x")

                if s.get("v2_filename"):
                    if sc4.button(
                        f"⇄ Swap V2 ({s['v2_filename'][:14]})",
                        key=f"swap_{active_key}_{idx}",
                        use_container_width=True,
                        help="Wisselt de V1-clip om met het V2 runner-up alternatief en lockt dit slot.",
                    ):
                        updated = swap_slot_with_v2(timeline, idx)
                        st.session_state["takes"][active_key] = updated
                        st.session_state["locked_slots"][idx] = updated["slots"][idx]
                        st.rerun()
                else:
                    sc4.caption("Geen V2")

                is_lk = bool(s.get("locked"))
                if sc5.button(
                    "🔓 Unlock" if is_lk else "🔒 Lock",
                    key=f"lk_{active_key}_{idx}",
                    use_container_width=True,
                    help="Zet dit slot vast zodat het bij een volgende generatie exact behouden blijft, of ontgrendel het weer.",
                ):
                    if is_lk:
                        timeline["slots"][idx]["locked"] = False
                        st.session_state["locked_slots"].pop(idx, None)
                    else:
                        timeline["slots"][idx]["locked"] = True
                        st.session_state["locked_slots"][idx] = timeline["slots"][idx]
                    st.rerun()
