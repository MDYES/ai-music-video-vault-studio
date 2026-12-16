"""Audio & music analyzer tab UI (BPM, beat clarity, energy curve & section mapping)."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

try:
    import plotly.graph_objects as go
except ImportError:
    go = None  # type: ignore[assignment]
import streamlit as st

import config
import db
from audio_analyzer import analyze_music_track
from ui_theme import render_banner, render_category_header, style_psychedelic_figure


def plot_music_dynamics(track: dict[str, Any]) -> Any:
    if go is None:
        return None
    fig = go.Figure()
    e_curve = track.get("energy_curve") or []
    p_curve = track.get("percussive_curve") or []
    h_curve = track.get("harmonic_curve") or []

    # Shaded section bands
    sec_colors = [
        "rgba(124, 58, 237, 0.14)",
        "rgba(6, 182, 212, 0.12)",
        "rgba(236, 72, 153, 0.15)",
        "rgba(16, 185, 129, 0.12)",
    ]
    for idx, sec in enumerate(track.get("sections") or []):
        s_t, e_t = float(sec.get("start", 0)), float(sec.get("end", 0))
        fig.add_vrect(
            x0=s_t,
            x1=e_t,
            fillcolor=sec_colors[idx % len(sec_colors)],
            line_width=0,
            annotation_text=sec.get("name", ""),
            annotation_position="top left",
            annotation_font=dict(size=10, color="#e9d5ff"),
        )

    if e_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in e_curve],
                y=[p["v"] for p in e_curve],
                name="Totale Energie",
                line=dict(color="#c084fc", width=2.8),
                fill="tozeroy",
                fillcolor="rgba(192, 132, 252, 0.12)",
                hovertemplate="%{y:.1f}",
            )
        )
    if p_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in p_curve],
                y=[p["v"] for p in p_curve],
                name="Percussie / Beats",
                line=dict(color="#22d3ee", width=1.6),
                hovertemplate="%{y:.1f}",
            )
        )
    if h_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in h_curve],
                y=[p["v"] for p in h_curve],
                name="Harmonisch / Sfeer",
                line=dict(color="#f472b6", width=1.6, dash="dot"),
                hovertemplate="%{y:.1f}",
            )
        )

    # Downbeat ticks along bottom
    downbeats = track.get("downbeats") or []
    if downbeats:
        fig.add_trace(
            go.Scatter(
                x=downbeats,
                y=[0.35] * len(downbeats),
                mode="markers",
                name="Maten (Downbeats)",
                marker=dict(symbol="line-ns", size=11, line=dict(width=1.5, color="#22d3ee")),
                hoverinfo="skip",
            )
        )

    fig.update_xaxes(title_text="Tijd (sec)")
    fig.update_yaxes(title_text="Dynamiek (0–10)", range=[0, 10.8])
    styled = style_psychedelic_figure(fig, title=f"Muziekdynamiek — {track.get('filename', '')}", height=330)
    styled.update_layout(
        hovermode="x unified",
        hoverlabel=dict(
            bgcolor="rgba(18, 18, 22, 0.90)",
            bordercolor="#33333b",
            font=dict(size=11, color="#e5e5e5"),
        ),
    )
    return styled


def sync_local_music_files(conn) -> list[dict[str, Any]]:
    """Return analyzed music tracks safely."""
    return db.list_music_tracks(conn)


def discover_music_files() -> list[Path]:
    config.AUDIO_STEMS_DIR.mkdir(parents=True, exist_ok=True)
    seen: set[Path] = set()
    files: list[Path] = []
    for folder in (config.AUDIO_STEMS_DIR, config.LEGACY_MUSIC_DIR):
        if folder.exists():
            for p in sorted(folder.iterdir()):
                if p.is_file() and p.suffix.lower() in config.SUPPORTED_AUDIO_EXTS:
                    rp = p.resolve()
                    if rp not in seen:
                        seen.add(rp)
                        files.append(p)
    return files


def render_tab_music(conn, all_assets: list[dict[str, Any]], tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
    st.markdown(render_banner("Muziek & Dynamiek Analyzer", "Detecteert automatisch BPM, beats, energiecurve én cinematische sfeer-bogen (Intro / Build-up / Drop / Outro)."), unsafe_allow_html=True)

    with st.container(border=True):
        st.markdown(
            render_category_header(
                "music",
                "🎵",
                "Muziektrack Laden & Dynamiek Analyseren",
                "Upload een nummer of kies een bestand uit 04_audio_stems/.",
            ),
            unsafe_allow_html=True,
        )
        c_up, c_sel = st.columns([1.2, 1.8])
        with c_up:
            uploaded = st.file_uploader("Upload muziektrack (WAV, MP3, FLAC, M4A)", type=["wav", "mp3", "flac", "m4a", "aac", "ogg"])
            if uploaded is not None:
                dest = config.MUSIC_DIR / uploaded.name
                if not dest.exists() or dest.stat().st_size != uploaded.size:
                    dest.write_bytes(uploaded.getbuffer())
                    with st.spinner(f"Analyseren van {uploaded.name}..."):
                        trk = analyze_music_track(dest)
                        tid = db.save_music_track(conn, trk)
                        st.session_state["active_track_id"] = tid
                    st.success(f"{uploaded.name} geanalyseerd!")
                    st.rerun()

        local_files = discover_music_files()
        with c_sel:
            if local_files:
                chosen_file = st.selectbox("Of kies een track uit 04_audio_stems/", local_files, format_func=lambda p: p.name)
                col_a, col_b = st.columns([1.2, 1])
                if col_a.button("🔍 Analyseer & Activeer Track", type="primary", use_container_width=True):
                    with st.spinner(f"Muziekdynamiek berekenen voor {chosen_file.name}..."):
                        trk = analyze_music_track(chosen_file)
                        tid = db.save_music_track(conn, trk)
                        st.session_state["active_track_id"] = tid
                    st.rerun()
            else:
                st.info(f"Sleep audiobestanden naar `{config.MUSIC_DIR}` of upload er links een.")

    if not tracks:
        st.info("Nog geen muziektrack geanalyseerd. Upload een nummer hierboven om te starten.")
        return None

    track_names = {t["track_id"]: f"{t['filename']} ({t['bpm']:.1f} BPM • {t['duration_sec']:.1f}s)" for t in tracks}
    cur_id = st.session_state.get("active_track_id")
    if cur_id not in track_names:
        cur_id = tracks[0]["track_id"]
    sel_id = st.selectbox("Actieve Geanalyseerde Track", list(track_names.keys()), index=list(track_names.keys()).index(cur_id), format_func=lambda k: track_names[k])
    st.session_state["active_track_id"] = sel_id
    track = next(t for t in tracks if t["track_id"] == sel_id)

    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Tempo (BPM)", f"{track['bpm']:.1f}")
    m2.metric("Ritme-type", "Beat-Driven" if track["is_beat_driven"] else "Cinematisch / Ambient")
    m3.metric("Duur", f"{track['duration_sec']:.1f}s")
    m4.metric("Beat Duidelijkheid", f"{int(round(track['beat_clarity'] * 100))}%")

    if Path(track["abs_path"]).exists():
        st.audio(track["abs_path"])

    fig_music = plot_music_dynamics(track)
    if fig_music is not None:
        st.plotly_chart(fig_music, use_container_width=True, config={"displayModeBar": False})
    else:
        st.warning("Grafiek vereist 'plotly'. Start via Open_Video-Vault.command of draai: ~/setup_ai_video_vault_mac.sh --reinstall-pip")

    # Editable sections & scene-label mapping
    st.markdown(
        render_category_header(
            "sort",
            "🔗",
            "Sectie-Indeling & Scène-Koppeling",
            "Koppel muziekdelen (Intro, Build-up, Drop) optioneel direct aan jouw scènes of sferen.",
        ),
        unsafe_allow_html=True,
    )
    scene_choices = [""] + sorted({
        val.strip()
        for a in all_assets
        for val in (a.get("scene_label") or "", a.get("mood") or "")
        if val and val.strip()
    })

    sections = copy.deepcopy(track.get("sections") or [])
    edited_sections = []
    dur_max = max(0.5, float(track.get("duration_sec") or 10.0))
    for idx, sec in enumerate(sections):
        with st.container(border=True):
            sc1, sc2, sc3, sc4, sc5 = st.columns([1.8, 1.0, 1.0, 1.0, 2.0])
            name = sc1.text_input("Sectie", value=sec.get("name", f"Sectie {idx+1}"), key=f"sec_name_{track['track_id']}_{idx}")
            raw_sv = max(0.0, min(dur_max, float(sec.get("start", 0.0))))
            raw_ev = max(0.0, min(dur_max, float(sec.get("end", dur_max))))
            start_v = sc2.number_input("Start (s)", 0.0, dur_max, raw_sv, 0.5, key=f"sec_st_{track['track_id']}_{idx}")
            end_v = sc3.number_input("Eind (s)", 0.0, dur_max, raw_ev, 0.5, key=f"sec_en_{track['track_id']}_{idx}")
            sc4.metric("Gem. Energie", f"{sec.get('avg_energy', 5.0)}/10")
            cur_tgt = sec.get("scene_target") or ""
            opts = scene_choices if cur_tgt in scene_choices else scene_choices + [cur_tgt]
            tgt = sc5.selectbox(
                "Koppel aan Scène / Sfeer",
                opts,
                index=opts.index(cur_tgt),
                format_func=lambda x: "✨ Vrij (Regisseur kiest)" if not x else x,
                key=f"sec_tgt_{track['track_id']}_{idx}",
            )
            edited_sections.append(
                {
                    "name": name,
                    "start": round(start_v, 3),
                    "end": round(max(start_v + 0.5, end_v), 3),
                    "avg_energy": sec.get("avg_energy", 5.0),
                    "scene_target": tgt,
                }
            )

    if st.button("💾 Sectie-Indeling Opslaan", use_container_width=False):
        db.update_track_sections(conn, track["track_id"], edited_sections)
        st.success("Secties & scène-koppelingen opgeslagen!")
        st.rerun()

    return track
