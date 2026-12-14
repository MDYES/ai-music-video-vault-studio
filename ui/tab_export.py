"""Export tab UI (DaVinci Resolve FCPXML, Master MP4 & HyperFrames project/CLI)."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import streamlit as st

import config
import db
from exporters import (
    EXPORT_FORMATS,
    export_fcpxml,
    is_resolve_available,
    push_to_resolve,
)
from hyperframes_bridge import (
    STROBE_STYLES,
    build_hyperframes_render_output_path,
    detect_hyperframes_runtime,
    export_hyperframes_project,
    launch_hyperframes_studio,
    render_with_hyperframes_cli,
)
from preview_renderer import render_timeline_preview
from ui_theme import render_banner, render_category_header


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "montage").strip())
    return cleaned.strip("_") or "montage"


def _resolve_active_audio_path(track: dict[str, Any] | None = None) -> Path | None:
    """Resolve active master audio file from Streamlit session_state / track, falling back to the project's music_track in db."""
    for key in ("active_audio_path", "audio_path"):
        val = st.session_state.get(key)
        if val and str(val).strip():
            return Path(str(val).strip())

    for key in ("active_track", "music_track"):
        tr_obj = st.session_state.get(key)
        if isinstance(tr_obj, dict):
            raw_p = str(tr_obj.get("abs_path") or tr_obj.get("path") or tr_obj.get("rel_path") or "").strip()
            if raw_p:
                return Path(raw_p)

    if isinstance(track, dict):
        raw_p = str(track.get("abs_path") or track.get("path") or track.get("rel_path") or "").strip()
        if raw_p:
            return Path(raw_p)

    conn = db.get_conn()
    try:
        for tid_key in ("active_track_id", "dir_audio_track_id"):
            tid = str(st.session_state.get(tid_key) or "").strip()
            if tid:
                tr = db.get_music_track(conn, tid)
                if tr and str(tr.get("abs_path") or "").strip():
                    return Path(str(tr["abs_path"]).strip())

        cur_proj_name = str(st.session_state.get("project_name") or "").strip()
        projects = db.list_edit_projects(conn)
        matched_proj = next(
            (
                p
                for p in projects
                if cur_proj_name
                and str(p.get("name") or "").strip() == cur_proj_name
                and str(p.get("track_id") or "").strip()
            ),
            None,
        ) or next(
            (p for p in projects if str(p.get("track_id") or "").strip()),
            None,
        )
        if matched_proj:
            tr = db.get_music_track(conn, str(matched_proj["track_id"]).strip())
            if tr and str(tr.get("abs_path") or "").strip():
                return Path(str(tr["abs_path"]).strip())

        for tr in db.list_music_tracks(conn):
            raw_p = str(tr.get("abs_path") or "").strip()
            if raw_p:
                return Path(raw_p)
    finally:
        conn.close()
    return None


def _render_hyperframes_export_warnings(res_hf: dict[str, Any]) -> None:
    """Display source-validation and audio_missing warnings returned by `export_hyperframes_project()`."""
    warnings = list(res_hf.get("warnings") or [])
    missing_files = list(res_hf.get("missing_files") or [])
    audio_missing = bool(res_hf.get("audio_missing"))
    err_msg = str(res_hf.get("error") or "").strip()
    if not warnings and not missing_files and not audio_missing and not err_msg:
        return
    audio_warnings = [w for w in warnings if "audio" in w.lower()]
    other_warnings = [w for w in warnings if "audio" not in w.lower()]
    if audio_missing and not audio_warnings:
        audio_warnings.append("Master-audiobestand niet gevonden op schijf; geëxporteerd zonder audiotrack.")
    if audio_missing:
        st.warning("🔇 " + "\n".join(audio_warnings))
    if not other_warnings and not missing_files and (not err_msg or (audio_missing and err_msg in audio_warnings)):
        return
    header = err_msg or f"{len(missing_files)} ontbrekend(e) bronbestand(en) bij HyperFrames-export."
    detail_lines = other_warnings[:5] or [
        f"Clip #{int(m.get('index', 0)) + 1} ({m.get('filename') or m.get('file_id')}): "
        f"{m.get('expected_path') or m.get('rel_path') or ''}"
        for m in missing_files[:5]
    ]
    extra = max(len(other_warnings), len(missing_files)) - len(detail_lines)
    body = "\n".join(f"- {line}" for line in detail_lines if line != header)
    if extra > 0:
        body += (("\n" if body else "") + f"- … en nog {extra} extra waarschuwing(en)")
    st.warning(f"⚠️ {header}\n{body}" if body else f"⚠️ {header}")


def _resolve_active_director_take(
    track: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None, str, str]:
    """Resolve the active Director Take timeline from `st.session_state`, falling back to SQLite `edit_projects`."""
    takes = st.session_state.get("takes") or {}
    cur_proj_name = str(st.session_state.get("project_name") or "").strip()
    if isinstance(takes, dict) and takes:
        active_key = str(st.session_state.get("active_take_key") or "A")
        if active_key not in takes:
            active_key = next(iter(takes.keys()))
        tl = takes.get(active_key)
        if isinstance(tl, dict) and tl.get("slots") is not None:
            resolved_track = track
            if not resolved_track and str(tl.get("track_id") or "").strip():
                conn = db.get_conn()
                try:
                    resolved_track = db.get_music_track(conn, str(tl["track_id"]).strip())
                finally:
                    conn.close()
            return tl, active_key, resolved_track, cur_proj_name or "AI_Music_Video_01", "session"

    conn = db.get_conn()
    try:
        projects = db.list_edit_projects(conn)
        matched_proj = next(
            (
                p
                for p in projects
                if cur_proj_name
                and str(p.get("name") or "").strip() == cur_proj_name
                and (isinstance(p.get("takes"), dict) and p["takes"] or (isinstance(p.get("timeline"), dict) and p["timeline"].get("slots")))
            ),
            None,
        ) or next(
            (
                p
                for p in projects
                if (isinstance(p.get("takes"), dict) and p["takes"])
                or (isinstance(p.get("timeline"), dict) and p["timeline"].get("slots"))
            ),
            None,
        )
        if not matched_proj:
            return None, "A", track, cur_proj_name or "AI_Music_Video_01", ""

        proj_takes = matched_proj.get("takes") if isinstance(matched_proj.get("takes"), dict) else {}
        desired_key = str(st.session_state.get("active_take_key") or "A")
        tl_out: dict[str, Any] | None = None
        active_key = "A"
        if proj_takes:
            active_key = desired_key if desired_key in proj_takes else next(iter(proj_takes.keys()))
            cand = proj_takes.get(active_key)
            if isinstance(cand, dict):
                tl_out = cand
        if tl_out is None and isinstance(matched_proj.get("timeline"), dict) and matched_proj["timeline"].get("slots"):
            tl_out = matched_proj["timeline"]
            active_key = "A"
        if tl_out is None:
            return None, "A", track, cur_proj_name or "AI_Music_Video_01", ""

        resolved_track = track
        proj_tid = str(tl_out.get("track_id") or matched_proj.get("track_id") or "").strip()
        if proj_tid and (not isinstance(resolved_track, dict) or str(resolved_track.get("track_id") or "") != proj_tid):
            db_tr = db.get_music_track(conn, proj_tid)
            if db_tr:
                resolved_track = db_tr
        proj_nm = cur_proj_name or str(matched_proj.get("name") or "").strip() or "AI_Music_Video_01"
        return tl_out, active_key, resolved_track, proj_nm, "sqlite"
    finally:
        conn.close()


def _export_active_take_to_hyperframes(
    timeline: dict[str, Any],
    track: dict[str, Any] | None,
    *,
    project_name: str,
    active_key: str,
    width: int,
    height: int,
    fps: int,
    strobe_style: str = "none",
    effect_studio: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export the full active Director Take timeline + master audio to `config.HYPERFRAMES_STUDIO_DIR`."""
    audio_src = _resolve_active_audio_path(track)
    tl_audio_start = timeline.get("audio_start_sec")
    tl_audio_end = timeline.get("audio_end_sec")
    tl_bpm = track.get("bpm") if isinstance(track, dict) else None
    clean_proj = (project_name or "AI_Music_Video_01").strip() or "AI_Music_Video_01"

    conn = db.get_conn()
    try:
        scenes_list = db.list_scenes(conn)
        res_hf = export_hyperframes_project(
            timeline,
            out_dir=config.HYPERFRAMES_STUDIO_DIR,
            vault_dir=config.VAULT_DIR,
            scenes=scenes_list,
            project_name=f"{clean_proj}_Take_{active_key}",
            width=int(width),
            height=int(height),
            fps=int(fps),
            audio_path=audio_src,
            audio_start_sec=float(tl_audio_start) if tl_audio_start is not None else None,
            audio_end_sec=float(tl_audio_end) if tl_audio_end is not None else None,
            bpm=float(tl_bpm) if tl_bpm else None,
            conn=conn,
            strobe_style=strobe_style,
            effect_studio=effect_studio,
        )
    finally:
        conn.close()
    st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
    return res_hf


def render_tab_export(all_assets: list[dict[str, Any]], track: dict[str, Any] | None) -> None:
    st.markdown(render_banner("DaVinci Resolve Studio & YouTube 4K Export", "Exporteer je complete multi-track tijdlijn frame-nauwkeurig naar DaVinci Resolve (Pro/Studio & Free) of render een directe 4K/HD master."), unsafe_allow_html=True)

    timeline, active_key, resolved_track, resolved_proj_name, take_source = _resolve_active_director_take(track)
    track = resolved_track
    if not timeline or not track:
        st.info("Genereer eerst een montage in het tabblad **🌀 Alchemist Montage-Regisseur**.")
        return

    if take_source == "sqlite":
        st.caption(
            f"📂 Actieve Regisseur-Take (**Take {active_key}** uit opgeslagen project `{resolved_proj_name}`) geladen uit SQLite."
        )
    assets_by_id = {a["file_id"]: a for a in all_assets}
    tl_audio_start = float(timeline.get("audio_start_sec") or 0.0)
    tl_audio_end = timeline.get("audio_end_sec")
    track_dur = float(track.get("duration_sec") or timeline.get("track_duration_sec") or timeline.get("duration_sec") or 0.0)
    if tl_audio_end is not None and (tl_audio_start > 0.05 or float(tl_audio_end) < track_dur - 0.05):
        st.info(
            f"🟡 **Actief audio-fragment:** `{tl_audio_start:.1f}s – {float(tl_audio_end):.1f}s` "
            f"(montageduur `{float(timeline.get('duration_sec') or 0.0):.1f}s` van `{track_dur:.1f}s` track) — "
            "zowel FCPXML als Master MP4 exporteren exact dit fragment zonder stille intro/outro."
        )

    c1, c2 = st.columns([1.4, 1.2])
    with c1:
        with st.container(border=True):
            st.markdown(
                render_category_header(
                    "export",
                    "🎬",
                    "DaVinci Resolve & YouTube 4K Export",
                    "Exporteer FCPXML met scène-notities, Ken Burns keyframes en frame-synchrone audio.",
                ),
                unsafe_allow_html=True,
            )
            fmt_keys = list(EXPORT_FORMATS.keys())
            cur_fmt = st.session_state.get("export_format_key", "yt_4k_24")
            if cur_fmt not in fmt_keys:
                cur_fmt = fmt_keys[0]
            sel_fmt = st.selectbox(
                "Doelformaat & Framerate",
                fmt_keys,
                index=fmt_keys.index(cur_fmt),
                format_func=lambda k: EXPORT_FORMATS[k]["label"],
                key="export_format_select",
            )
            st.session_state["export_format_key"] = sel_fmt
            fmt_info = EXPORT_FORMATS[sel_fmt]
            st.caption(
                "💡 **Waarom 4K UHD (3840×2160) aanbevolen voor YouTube?** "
                "Zelfs als AI-bronnen 1080p of 720p zijn, dwingt een 4K-master op YouTube de superieure VP9/AV1 codec af met veel hogere bitrate en zonder blokvorming."
            )

            proj_name = st.text_input("Naam van DaVinci Timeline / Export", value=st.session_state.get("project_name") or resolved_proj_name)
            st.session_state["project_name"] = proj_name
            t1, t2 = st.columns(2)
            inc_v2 = t1.checkbox("V2 Runner-Ups meenemen (uitgeschakeld op spoor 2)", value=True)
            inc_v3 = t1.checkbox("V3 Beat-Flashes meenemen", value=bool(timeline.get("v3_flashes")))
            inc_mk = t2.checkbox("Sectie- & Peak-Markers exporteren", value=True)
            inc_bm = t2.checkbox("Maat-Markers (Downbeats) exporteren", value=False)

            safe_name = _safe_slug(proj_name)
            xml_out = config.EXPORTS_DIR / f"{safe_name}_{active_key}.fcpxml"

            if st.button("🎬 Exporteer DaVinci Resolve FCPXML (.fcpxml)", type="primary", use_container_width=True):
                export_fcpxml(
                    timeline=timeline,
                    track=track,
                    assets_by_id=assets_by_id,
                    output_path=xml_out,
                    project_name=proj_name,
                    format_key=sel_fmt,
                    include_v2=inc_v2,
                    include_v3=inc_v3,
                    include_markers=inc_mk,
                    include_beat_markers=inc_bm,
                )
                st.session_state["last_fcpxml_path"] = str(xml_out)
                st.success(f"FCPXML opgeslagen op: `{xml_out}`")

            if st.session_state.get("last_fcpxml_path") and Path(st.session_state["last_fcpxml_path"]).exists():
                xml_bytes = Path(st.session_state["last_fcpxml_path"]).read_bytes()
                st.download_button(
                    "⬇️ Download .fcpxml Bestand",
                    data=xml_bytes,
                    file_name=Path(st.session_state["last_fcpxml_path"]).name,
                    mime="application/xml",
                    use_container_width=True,
                )

            st.divider()
            b_res, b_mp4 = st.columns(2)
            if b_res.button("🚀 Open Direct in DaVinci Resolve Studio", use_container_width=True):
                if not st.session_state.get("last_fcpxml_path"):
                    export_fcpxml(
                        timeline=timeline,
                        track=track,
                        assets_by_id=assets_by_id,
                        output_path=xml_out,
                        project_name=proj_name,
                        format_key=sel_fmt,
                        include_v2=inc_v2,
                        include_v3=inc_v3,
                        include_markers=inc_mk,
                        include_beat_markers=inc_bm,
                    )
                    st.session_state["last_fcpxml_path"] = str(xml_out)
                ok, msg = push_to_resolve(
                    Path(st.session_state["last_fcpxml_path"]),
                    proj_name,
                    assets=all_assets,
                    vault_dir=config.VAULT_DIR,
                )
                if ok:
                    st.success(msg)
                else:
                    st.info(msg)

            if b_mp4.button("🎥 Render Directe YouTube Master MP4", use_container_width=True):
                mp4_out = config.EXPORTS_DIR / f"{safe_name}_{active_key}_{fmt_info['width']}x{fmt_info['height']}.mp4"
                pbar = st.progress(0.0, text="Master MP4 renderen (kan even duren voor 4K)...")
                render_timeline_preview(
                    timeline,
                    track,
                    assets_by_id,
                    mp4_out,
                    start_sec=tl_audio_start,
                    end_sec=float(tl_audio_end) if tl_audio_end is not None else None,
                    resolution=(fmt_info["width"], fmt_info["height"]),
                    fps=float(fmt_info["fps"]),
                    crf=16,
                    preset="medium",
                    progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                )
                st.session_state["master_mp4_path"] = str(mp4_out)
                st.success(f"Master MP4 opgeslagen: `{mp4_out}`")

            if st.session_state.get("master_mp4_path") and Path(st.session_state["master_mp4_path"]).exists():
                st.download_button(
                    "⬇️ Download Master MP4",
                    data=Path(st.session_state["master_mp4_path"]).read_bytes(),
                    file_name=Path(st.session_state["master_mp4_path"]).name,
                    mime="video/mp4",
                    use_container_width=True,
                )

            st.divider()
            st.caption(
                f"⚡ **HyperFrames Studio (Take {active_key})** — gebruikt altijd de actieve Regisseur-montage "
                "(incl. herhaalde clips, snelheid, dissolves, BPM-stroboscoop, V3-flashes & audio-bereik)."
            )
            strobe_style_keys = list(STROBE_STYLES.keys())
            default_hf_style = strobe_style_keys[0]
            cur_hf_style = str(st.session_state.get("dir_hf_strobe_style") or default_hf_style)
            if cur_hf_style not in strobe_style_keys:
                cur_hf_style = default_hf_style
                st.session_state["dir_hf_strobe_style"] = default_hf_style
            if st.session_state.get("export_hf_strobe_style") not in strobe_style_keys:
                st.session_state["export_hf_strobe_style"] = cur_hf_style
            hf_exp_col1, hf_exp_col2 = st.columns([1.2, 1.8])
            exp_strobe_style = hf_exp_col1.selectbox(
                "HyperFrames Filter- / Strobe-effect",
                strobe_style_keys,
                index=strobe_style_keys.index(cur_hf_style),
                key="export_hf_strobe_style",
                format_func=lambda k: STROBE_STYLES[k]["label"],
                label_visibility="collapsed",
                help="Filter-/stroboscoopstijl voor HyperFrames-export en Studio (standaard pure EDL zonder extra filters; gesynchroniseerd met Regisseur).",
            )
            st.session_state["dir_hf_strobe_style"] = exp_strobe_style
            if hf_exp_col2.button("⚡ Exporteer HyperFrames Project (HTML)", use_container_width=True):
                res_hf = _export_active_take_to_hyperframes(
                    timeline,
                    track,
                    project_name=proj_name,
                    active_key=active_key,
                    width=int(fmt_info["width"]),
                    height=int(fmt_info["height"]),
                    fps=int(fmt_info["fps"]),
                    strobe_style=exp_strobe_style,
                    effect_studio=st.session_state.get("effect_studio") if exp_strobe_style == "none" else None,
                )
                valid_cnt = res_hf.get("valid_clip_count", res_hf.get("clip_count", 0))
                total_cnt = res_hf.get("clip_count", 0)
                st.success(
                    f"HyperFrames-project voor Take {active_key} geëxporteerd ({valid_cnt}/{total_cnt} geldige clips, "
                    f"{res_hf.get('scene_count', 1)} subcomposities): `{res_hf['index_html']}`"
                )
                _render_hyperframes_export_warnings(res_hf)

            hf_rt = detect_hyperframes_runtime()
            if not hf_rt.get("ready"):
                st.caption(
                    "ℹ️ HyperFrames Studio/CLI gebruikt Node.js 22+ — draai eenmalig 'brew install node' "
                    "(of ./install_to_mac_vault.sh). '🎥 Render Directe YouTube Master MP4' werkt altijd direct zonder Node."
                )

            default_hf_dir = config.HYPERFRAMES_STUDIO_DIR.expanduser().resolve()
            catalog_dir = config.CATALOG_DIR.resolve()
            vault_dir = config.VAULT_DIR.resolve()
            raw_hf_dir = str(st.session_state.get("last_hyperframes_dir") or "").strip()
            hf_dir_path = default_hf_dir
            reset_to_default = not raw_hf_dir
            if raw_hf_dir:
                try:
                    resolved_hf = Path(raw_hf_dir).expanduser().resolve()
                    if (
                        resolved_hf in {catalog_dir, vault_dir}
                        or resolved_hf.name == "_catalog"
                        or catalog_dir in resolved_hf.parents
                        or resolved_hf in catalog_dir.parents
                    ):
                        reset_to_default = True
                    else:
                        hf_dir_path = resolved_hf
                except OSError:
                    reset_to_default = True
            if reset_to_default:
                hf_dir_path = default_hf_dir
                st.session_state["last_hyperframes_dir"] = str(default_hf_dir)
                prev_url = str(st.session_state.get("last_hyperframes_url") or "")
                if f"#project/{catalog_dir.name}" in prev_url or f"#project/{vault_dir.name}" in prev_url:
                    st.session_state["last_hyperframes_url"] = ""
                    st.session_state["last_hyperframes_port"] = None
            hf_dir = str(hf_dir_path)

            hf_c1, hf_c2 = st.columns(2)
            with hf_c1:
                if st.button("⚡ Bewerken in HyperFrames Studio", use_container_width=True, key="export_open_hf_studio"):
                    res_hf = _export_active_take_to_hyperframes(
                        timeline,
                        track,
                        project_name=proj_name,
                        active_key=active_key,
                        width=int(fmt_info["width"]),
                        height=int(fmt_info["height"]),
                        fps=int(fmt_info["fps"]),
                        strobe_style=exp_strobe_style,
                    )
                    _render_hyperframes_export_warnings(res_hf)
                    if res_hf.get("valid_clip_count", 0) == 0 and res_hf.get("clip_count", 0) > 0:
                        st.error(res_hf.get("error") or "Geen geldige bronbestanden gevonden voor HyperFrames-export.")
                    else:
                        launch_res = launch_hyperframes_studio(Path(res_hf["out_dir"]), return_dict=True)
                        if launch_res.get("ok"):
                            url_hf = str(launch_res.get("url") or launch_res.get("message") or "").strip()
                            port_hf = launch_res.get("port")
                            st.session_state["last_hyperframes_url"] = url_hf
                            st.session_state["last_hyperframes_port"] = port_hf
                            port_suffix = f" (poort {port_hf})" if port_hf else ""
                            st.success(f"HyperFrames Studio (Take {active_key}) actief op {url_hf}{port_suffix}")
                        else:
                            st.warning(str(launch_res.get("message") or "Kon HyperFrames Studio niet starten."))
            with hf_c2:
                if st.button("🎬 Render via HyperFrames CLI", use_container_width=True, key="export_render_hf_cli"):
                    res_hf = _export_active_take_to_hyperframes(
                        timeline,
                        track,
                        project_name=proj_name,
                        active_key=active_key,
                        width=int(fmt_info["width"]),
                        height=int(fmt_info["height"]),
                        fps=int(fmt_info["fps"]),
                        strobe_style=exp_strobe_style,
                    )
                    _render_hyperframes_export_warnings(res_hf)
                    if res_hf.get("valid_clip_count", 0) == 0 and res_hf.get("clip_count", 0) > 0:
                        st.error(res_hf.get("error") or "Geen geldige bronbestanden gevonden voor HyperFrames-export.")
                    else:
                        hf_out_mp4 = build_hyperframes_render_output_path(
                            f"{safe_name}_{active_key}",
                            exports_dir=config.EXPORTS_DIR,
                        )
                        with st.spinner("Renderen via HyperFrames CLI & opnemen in Vault..."):
                            render_res = render_with_hyperframes_cli(
                                Path(res_hf["out_dir"]),
                                hf_out_mp4,
                                project_name=f"{proj_name}_Take_{active_key}",
                                vault_dir=config.VAULT_DIR,
                                register_in_vault=True,
                                return_dict=True,
                            )
                        if isinstance(render_res, dict) and render_res.get("ok"):
                            rendered_mp4 = str(render_res.get("output_mp4") or hf_out_mp4)
                            st.session_state["last_hyperframes_render_mp4"] = rendered_mp4
                            st.session_state["last_hyperframes_render_meta"] = render_res
                            rel_display = str(render_res.get("rel_path") or f"05_exports/{Path(rendered_mp4).name}")
                            if render_res.get("vault_registered"):
                                st.success(
                                    f"HyperFrames MP4 gerenderd en in Vault opgenomen: `{rel_display}` "
                                    f"(ID `{render_res.get('file_id')}`)."
                                )
                            else:
                                st.success(f"HyperFrames MP4 gerenderd: `{rel_display}`")
                                if render_res.get("vault_error"):
                                    st.warning(
                                        f"Render opgeslagen, maar Vault-registratie gaf een waarschuwing: {render_res['vault_error']}"
                                    )
                        else:
                            err_msg = render_res.get("message") if isinstance(render_res, dict) else str(render_res)
                            st.warning(str(err_msg or "HyperFrames render mislukt."))
            last_hf_mp4_raw = str(st.session_state.get("last_hyperframes_render_mp4") or "").strip()
            last_hf_mp4 = Path(last_hf_mp4_raw) if last_hf_mp4_raw else None
            if last_hf_mp4 and last_hf_mp4.exists() and last_hf_mp4.is_file():
                last_hf_meta = st.session_state.get("last_hyperframes_render_meta") or {}
                try:
                    rel_mp4_label = last_hf_mp4.relative_to(config.VAULT_DIR).as_posix()
                except ValueError:
                    rel_mp4_label = f"05_exports/{last_hf_mp4.name}"
                vault_badge = (
                    f" · Vault-ID `{last_hf_meta['file_id']}` (beschikbaar in Vault-galerij)"
                    if last_hf_meta.get("vault_registered") and last_hf_meta.get("file_id")
                    else ""
                )
                st.markdown(f"**🎬 Laatste HyperFrames Render:** `{rel_mp4_label}`{vault_badge}")
                st.caption(f"Opgeslagen pad: `{last_hf_mp4}`")
                st.video(str(last_hf_mp4))
            hf_url = str(st.session_state.get("last_hyperframes_url") or "").strip()
            hf_port = st.session_state.get("last_hyperframes_port")
            if hf_url:
                port_lbl = f" (poort {hf_port})" if hf_port else ""
                st.markdown(f"HyperFrames Studio URL{port_lbl}: [{hf_url}]({hf_url})")
            st.code(f'cd "{hf_dir}" && npx hyperframes preview', language="bash")
            st.caption(f"Open `{Path(hf_dir) / 'index.html'}` of werk frame-voor-frame in HyperFrames Studio.")

    with c2:
        with st.container(border=True):
            resolve_status = "🟢 Verbonden" if is_resolve_available() else "⚪ Klaar voor FCPXML-import"
            st.markdown(f"### DaVinci Resolve → YouTube Hoogste Kwaliteit\n**Resolve Bridge Status:** {resolve_status}")
            st.markdown(
                """
1. **Importeren in DaVinci Resolve**:
   - Ga naar **File → Import → Timeline...** (`⇧⌘I`) en kies het `.fcpxml` bestand.
   - Zorg dat *"Automatically import source clips into media pool"* aangevinkt staat.
2. **Sporen & Runner-Ups**:
   - **V1**: Hoofdmontage (incl. Ken Burns keyframes op stills).
   - **V2**: Runner-up alternatieven (standaard uit). Selecteer een clip op V2 en druk op **`D`** om het alternatief direct te testen!
   - **V3**: Korte beat-flashes (indien ingeschakeld).
   - **A1**: Jouw muziektrack frame-synchroon.
3. **Deliver Tab — Optimale YouTube-instellingen**:
   - **Format**: `QuickTime` of `MP4`
   - **Codec**: `H.265` (Main / Hardware) of `Apple ProRes 422 HQ` (YouTube accepteert ProRes direct!)
   - **Resolution**: `3840 × 2160 Ultra HD`
   - **Quality / Bitrate**: `65.000 – 80.000 Kb/s` (voor H.265/H.264 4K)
   - **Color Space Tag**: `Rec.709` / `Rec.709-A` (belangrijk op macOS!)
   - **Audio**: `Linear PCM` (bij MOV) of `AAC 320 kbps / 48 kHz`
"""
            )
