"""Output / Render tab UI — 5 default-collapsed destinations fed from one shared non-destructive TimelineState."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
from typing import Any

import streamlit as st

import config
import db
from edit_engine import resolve_audio_range, summarize_mute_state
from exporters.fcpxml_exporter import EXPORT_FORMATS, export_fcpxml
from filmcraft_bridge import FilmCraftBridge, check_filmcraft_status, ensure_filmcraft_running
from hyperframes_bridge import (
    EFFECT_STUDIO_CATALOG,
    build_hyperframes_render_output_path,
    count_active_effects,
    default_effect_studio_config,
    detect_hyperframes_runtime,
    export_hyperframes_project,
    get_active_effect_studio_keys,
    normalize_effect_studio,
    render_with_hyperframes_cli,
)
from media_utils import get_media_thumbnail_b64, is_image_file, resolve_media_path
from mlt_bridge import (
    apply_scoped_effect_to_timeline,
    compute_clip_selection_time_range,
    detect_kdenlive_melt,
    export_timeline_to_mlt,
    import_mlt_to_timeline,
    open_mlt_in_kdenlive,
    render_mlt_full_hd,
    render_mlt_proxy_preview,
)
from preview_renderer import render_timeline_preview
from timeline_state import (
    DIRECTOR_EFFECT_PRESETS,
    EFFECT_SCOPE_LABELS,
    ClipEffect,
    EffectScope,
    OverlaySegment,
    TimelineSegment,
    TimelineState,
    normalize_clip_effects,
)
from ui.state import persist_now, safe_slug
from ui.tab_director import (
    _compute_timeline_chart_hash,
    _count_unique_timeline_clips,
    _get_active_story_state,
    _get_cached_nle_timeline,
    _settings_from_session_state,
    build_preview_video_filename,
    compute_director_config_signature,
    compute_director_preview_signature,
    export_director_take_to_hyperframes,
    extract_chart_selection_range,
    render_mute_summary_box,
    resolve_director_scope,
    sync_active_director_take_for_export,
)
from ui_theme import render_banner, render_category_header

RENDER_TARGETS: tuple[tuple[str, str], ...] = (
    ("youtube", "📺 YouTube"),
    ("hyperframes", "⚡ HyperFrames"),
    ("filmcraft", "🎞️ FilmCraft"),
    ("davinci", "🎨 DaVinci Resolve"),
    ("kdenlive", "🎬 Kdenlive (MLT XML)"),
)
VALID_RENDER_TARGET_KEYS = {k for k, _ in RENDER_TARGETS}


def _st_cache_data(**cache_kwargs: Any):
    cache_dec = getattr(st, "cache_data", None)
    if callable(cache_dec):
        return cache_dec(**cache_kwargs)
    return lambda fn: fn


@_st_cache_data(show_spinner=False, max_entries=512)
def _cached_export_thumb_b64(resolved_path_str: str, mtime_ns: int, media_type: str) -> str:
    _ = mtime_ns
    return get_media_thumbnail_b64(resolved_path_str, media_type=media_type)


def _thumb_b64_for_segment(
    seg: TimelineSegment,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    raw_p = str(seg.source_path or seg.rel_path or "").strip()
    if not raw_p and assets_by_id and seg.file_id in assets_by_id:
        raw_p = str(assets_by_id[seg.file_id].get("rel_path") or "").strip()
    if not raw_p:
        return ""
    resolved = resolve_media_path(raw_p)
    try:
        if not resolved.is_file():
            return ""
        mtime_ns = int(resolved.stat().st_mtime_ns)
    except OSError:
        return ""
    mtype = "image" if is_image_file(resolved, media_type=seg.media_type) else "video"
    return _cached_export_thumb_b64(str(resolved), mtime_ns, mtype)


def _segment_scene_label(
    seg: TimelineSegment,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    lbl = str(seg.scene_label or seg.scene_target or "").strip()
    if not lbl and assets_by_id and seg.file_id in assets_by_id:
        lbl = str(assets_by_id[seg.file_id].get("scene_label") or "").strip()
    return lbl


def _render_visual_segment_picker(
    *,
    segments: list[TimelineSegment],
    assets_by_id: dict[str, dict[str, Any]],
    state_key: str,
    button_label: str,
    default_indices: list[int] | None = None,
    max_preview_strip: int = 6,
) -> list[int]:
    """Reusable visual 160x90 thumbnail picker (`st.popover` grid) + compact selected clip strip with timecodes."""
    valid_idxs = [i for i, s in enumerate(segments) if not s.is_gap_placeholder]
    if not valid_idxs:
        st.caption("Geen clips beschikbaar op de tijdlijn.")
        return []

    if state_key not in st.session_state:
        st.session_state[state_key] = [i for i in (default_indices or []) if i in valid_idxs]
    selected: list[int] = sorted({int(i) for i in (st.session_state.get(state_key) or []) if int(i) in valid_idxs})
    st.session_state[state_key] = selected

    popover_fn = getattr(st, "popover", None)
    lbl_with_cnt = f"{button_label} ({len(selected)} gekozen)" if selected else button_label
    picker_ctx = (
        popover_fn(lbl_with_cnt, use_container_width=True)
        if callable(popover_fn)
        else st.expander(lbl_with_cnt, expanded=False)
    )
    with picker_ctx:
        pf1, pf2, pf3 = st.columns([2.2, 0.9, 0.9])
        q_str = pf1.text_input(
            "Zoek clip",
            value="",
            placeholder="Filter op naam of scène...",
            key=f"{state_key}_q",
            label_visibility="collapsed",
        ).strip().lower()
        if pf2.button("✓ Alles", key=f"{state_key}_sel_all", use_container_width=True):
            st.session_state[state_key] = list(valid_idxs)
            st.rerun()
        if pf3.button("✕ Wis", key=f"{state_key}_sel_none", use_container_width=True):
            st.session_state[state_key] = []
            st.rerun()

        cand_idxs = [
            i
            for i in valid_idxs
            if not q_str
            or q_str
            in f"#{i + 1} {segments[i].filename} {_segment_scene_label(segments[i], assets_by_id)} {segments[i].section_name}".lower()
        ]
        if not cand_idxs:
            st.caption("Geen clips gevonden voor deze filter.")
        else:
            max_cards = 36
            if len(cand_idxs) > max_cards:
                st.caption(f"Toont eerste {max_cards} van {len(cand_idxs)} clips — typ hierboven om te filteren.")
            cols = st.columns(3)
            for pos, seg_i in enumerate(cand_idxs[:max_cards]):
                seg = segments[seg_i]
                is_picked = seg_i in selected
                sc_lbl = _segment_scene_label(seg, assets_by_id) or "Geen scène"
                is_still = is_image_file(seg.source_path or seg.filename, media_type=seg.media_type)
                dur_txt = "📷 STILL" if is_still else f"🎬 {seg.duration_sec:.1f}s"
                short_nm = (seg.filename[:21] + "…") if len(seg.filename) > 22 else seg.filename
                with cols[pos % 3]:
                    with st.container(border=True):
                        thumb_uri = _thumb_b64_for_segment(seg, assets_by_id)
                        if thumb_uri:
                            st.image(thumb_uri, use_container_width=True)
                        else:
                            st.caption(dur_txt)
                        st.caption(
                            f"**#{seg_i + 1} {short_nm}**  \n"
                            f"{dur_txt} · `{seg.in_point:.1f}–{seg.out_point:.1f}s`  \n"
                            f"🎭 {sc_lbl[:22]}"
                        )
                        if st.button(
                            "✓ Gekozen" if is_picked else "Kies",
                            key=f"{state_key}_tog_{seg_i}",
                            type="primary" if is_picked else "secondary",
                            use_container_width=True,
                        ):
                            next_sel = set(selected)
                            if is_picked:
                                next_sel.discard(seg_i)
                            else:
                                next_sel.add(seg_i)
                            st.session_state[state_key] = sorted(next_sel)
                            st.rerun()

    # Compact visual overview strip of currently selected clips with thumbnail & in/out timecodes
    if selected:
        shown = selected[:max_preview_strip]
        strip_cols = st.columns(min(len(shown), 3))
        for pos, seg_i in enumerate(shown):
            seg = segments[seg_i]
            sc_lbl = _segment_scene_label(seg, assets_by_id)
            short_nm = (seg.filename[:18] + "…") if len(seg.filename) > 19 else seg.filename
            with strip_cols[pos % len(strip_cols)]:
                with st.container(border=True):
                    c_th, c_info = st.columns([1.0, 1.8])
                    thumb_uri = _thumb_b64_for_segment(seg, assets_by_id)
                    if thumb_uri:
                        c_th.image(thumb_uri, use_container_width=True)
                    else:
                        c_th.caption("📷" if seg.media_type == "image" else "🎬")
                    sc_txt = f" · {sc_lbl[:16]}" if sc_lbl else ""
                    c_info.caption(
                        f"**#{seg_i + 1} {short_nm}**  \n"
                        f"in `{seg.in_point:.2f}s` → out `{seg.out_point:.2f}s` ({seg.duration_sec:.1f}s){sc_txt}"
                    )
        if len(selected) > max_preview_strip:
            st.caption(f"… en nog **{len(selected) - max_preview_strip}** geselecteerde clip(s).")
    return selected


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "montage").strip())
    return cleaned.strip("_") or "montage"


def _resolve_active_audio_path(track: dict[str, Any] | None = None) -> Path | None:
    """Resolve active master audio file from session_state / track, falling back to SQLite."""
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
        ) or next((p for p in projects if str(p.get("track_id") or "").strip()), None)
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
                and (
                    (isinstance(p.get("takes"), dict) and p["takes"])
                    or (isinstance(p.get("timeline"), dict) and p["timeline"].get("slots"))
                )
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


def _sync_effect_studio_from_widgets() -> dict[str, Any]:
    """Read live Effect Studio toggles/sliders from `st.session_state` into normalized config."""
    base_fx = normalize_effect_studio(st.session_state.get("effect_studio"))
    scope_val = base_fx["bpm_scope"]
    if "fx_studio_bpm_only_burst" in st.session_state:
        scope_val = "strobe_burst_only" if bool(st.session_state["fx_studio_bpm_only_burst"]) else "all"
    merged_effects: dict[str, dict[str, Any]] = {}
    for fx_key in EFFECT_STUDIO_CATALOG:
        cur_e = base_fx["effects"][fx_key]
        en_k = f"fx_studio_en_{fx_key}"
        int_k = f"fx_studio_int_{fx_key}"
        merged_effects[fx_key] = {
            "enabled": bool(st.session_state[en_k]) if en_k in st.session_state else bool(cur_e["enabled"]),
            "intensity": int(st.session_state[int_k]) if int_k in st.session_state else int(cur_e["intensity"]),
        }
    return normalize_effect_studio({"bpm_scope": scope_val, "effects": merged_effects})


def _sync_timeline_state_to_session(
    tl_state: TimelineState,
    base_timeline: dict[str, Any],
    active_key: str,
) -> dict[str, Any]:
    """Write updated TimelineState back into both `timeline_state` and `takes[active_key]`."""
    updated_tl = tl_state.to_director_timeline(base_timeline=base_timeline)
    takes_map = dict(st.session_state.get("takes") or {})
    takes_map[active_key] = updated_tl
    st.session_state["takes"] = takes_map
    st.session_state["timeline_state"] = tl_state.to_dict()
    return updated_tl


def _reveal_file_in_finder(file_path: Path) -> tuple[bool, str]:
    """Reveal a file in macOS Finder without touching any proprietary NLE scripting API."""
    resolved = Path(file_path).expanduser().resolve()
    if not resolved.exists():
        return False, f"Bestand niet gevonden: `{resolved}`"
    try:
        subprocess.Popen(["open", "-R", str(resolved)])
        return True, f"Getoond in Finder: `{resolved.name}`"
    except OSError as exc:
        return False, f"Kon Finder niet openen: {exc}"


def _render_destination_selector() -> str | None:
    """Render top row of 5 clearly separated render destination buttons, all collapsed by default."""
    if "selected_render_target" not in st.session_state:
        st.session_state["selected_render_target"] = None
    cur_target = st.session_state.get("selected_render_target")
    if cur_target is not None and cur_target not in VALID_RENDER_TARGET_KEYS:
        cur_target = None
        st.session_state["selected_render_target"] = None

    cols = st.columns(len(RENDER_TARGETS), gap="small")
    for idx, (t_key, t_label) in enumerate(RENDER_TARGETS):
        is_active = cur_target == t_key
        if cols[idx].button(
            t_label,
            key=f"render_target_btn_{t_key}",
            type="primary" if is_active else "secondary",
            use_container_width=True,
        ):
            st.session_state["selected_render_target"] = None if is_active else t_key
            st.rerun()
    return st.session_state.get("selected_render_target")


# ---------------------------------------------------------------------------
# Panel 1: YouTube
# ---------------------------------------------------------------------------

def _render_panel_youtube(
    *,
    tl_state: TimelineState,
    timeline: dict[str, Any],
    track: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    active_key: str,
    proj_name: str,
    fmt_keys: list[str],
    cur_fmt: str,
    tl_audio_start: float,
    tl_audio_end: float | None,
) -> None:
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "export",
                "📺",
                "YouTube Master Render",
                "Render rechtstreeks een hoogwaardige YouTube 4K / 1080p / Shorts Master MP4 vanuit de niet-destructieve tijdlijn.",
            ),
            unsafe_allow_html=True,
        )

        c1, c2 = st.columns([1.4, 1.2])
        with c1:
            sel_fmt = st.selectbox(
                "YouTube Doelformaat & Framerate",
                fmt_keys,
                index=fmt_keys.index(cur_fmt),
                format_func=lambda k: EXPORT_FORMATS[k]["label"],
                key="yt_export_format_select",
            )
            st.session_state["export_format_key"] = sel_fmt
            fmt_info = EXPORT_FORMATS[sel_fmt]

            proj_inp = st.text_input("Bestandsnaam / Exporttitel", value=proj_name, key="yt_project_name_inp")
            st.session_state["project_name"] = proj_inp
            safe_name = _safe_slug(proj_inp)

            if st.button("🎥 Render YouTube Master MP4", key="yt_render_master_btn", type="primary", use_container_width=True):
                mp4_out = config.EXPORTS_DIR / f"{safe_name}_{active_key}_{fmt_info['width']}x{fmt_info['height']}.mp4"
                pbar = st.progress(0.0, text="Master MP4 renderen (kan even duren voor 4K)...")
                render_timeline_preview(
                    tl_state,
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
                mp4_p = Path(st.session_state["master_mp4_path"])
                st.download_button(
                    "⬇️ Download Master MP4",
                    data=mp4_p.read_bytes(),
                    file_name=mp4_p.name,
                    mime="video/mp4",
                    key="yt_download_master_btn",
                    use_container_width=True,
                )
                st.video(str(mp4_p))

        with c2:
            st.caption(
                "💡 **YouTube 4K UHD (3840×2160)** dwingt op YouTube automatisch de hogere VP9/AV1-bitrate af zonder blokvorming."
            )
            st.markdown(
                f"""
- **Bron-tijdlijn:** `TimelineState` ({len(tl_state.segments)} segmenten · `{tl_state.total_duration_sec:.1f}s`)
- **Resolutie:** `{fmt_info['width']}×{fmt_info['height']}` @ `{fmt_info['fps']} fps`
- **Codec:** `H.264 (CRF 16)` + `AAC 48 kHz`
- **Output-map:** `05_exports/`
"""
            )


# ---------------------------------------------------------------------------
# Panel 2: HyperFrames
# ---------------------------------------------------------------------------

def _render_panel_hyperframes(
    *,
    active_conn: Any,
    tl_state: TimelineState,
    timeline: dict[str, Any],
    track: dict[str, Any],
    scene_list: list[dict[str, Any]],
    active_key: str,
    proj_name: str,
    safe_name: str,
    track_id: str,
    fmt_info: dict[str, Any],
    settings: Any,
) -> None:
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "music",
                "⚡",
                "HyperFrames Studio & Render",
                "Stel Effect Studio in, open een vlotte 720p Studio-preview of render in volledige resolutie naar 05_exports/.",
            ),
            unsafe_allow_html=True,
        )

        live_fx_cfg = _sync_effect_studio_from_widgets()
        active_fx_count = count_active_effects(live_fx_cfg)
        st.markdown(f"**🎛️ Effect Studio ({active_fx_count} actief)**")
        st.caption(
            "ℹ️ Deze Effect Studio-lagen (Film Grain, Gate Weave, Beat-Zoom, V3 Flashes, etc.) werken binnen **HyperFrames Studio & Render**."
        )

        fx_top1, fx_top2, fx_top3 = st.columns([1.4, 1.6, 1.0])
        s_dict_live = dict(st.session_state.get("settings_dict") or settings.to_dict())
        cur_v3_on = bool(s_dict_live.get("enable_v3_flashes", True))
        new_v3_on = fx_top1.toggle(
            "⚡ V3 Beat-Flashes",
            value=cur_v3_on,
            key="exp_v3_flashes_toggle",
            help="Schakelt korte V3 beat-flashes in/uit. Klik bovenaan op '🔄 Montage bijwerken' als je dit wijzigt.",
        )
        if new_v3_on != cur_v3_on:
            s_dict_live["enable_v3_flashes"] = bool(new_v3_on)
            st.session_state["settings_dict"] = s_dict_live
            persist_now(active_conn)
            st.rerun()

        bpm_only_burst_val = fx_top2.toggle(
            "BPM-effecten alleen op strobe-bursts",
            value=(live_fx_cfg["bpm_scope"] == "strobe_burst_only"),
            key="fx_studio_bpm_only_burst",
        )
        if fx_top3.button("♻️ Alle effecten uit", key="exp_fx_studio_reset", use_container_width=True):
            clean_fx = default_effect_studio_config()
            st.session_state["effect_studio"] = clean_fx
            st.session_state.pop("fx_studio_bpm_only_burst", None)
            for fx_key in EFFECT_STUDIO_CATALOG:
                st.session_state.pop(f"fx_studio_en_{fx_key}", None)
                st.session_state.pop(f"fx_studio_int_{fx_key}", None)
            persist_now(active_conn)
            st.rerun()

        new_effects_state: dict[str, dict[str, Any]] = {}
        fx_col_bpm, fx_col_film = st.columns(2)
        with fx_col_bpm:
            st.caption("**⚡ BPM-effecten**")
            for fx_key, fx_meta in EFFECT_STUDIO_CATALOG.items():
                if fx_meta["category"] != "bpm":
                    continue
                cur_entry = live_fx_cfg["effects"][fx_key]
                c_en, c_int = st.columns([1.15, 1.0])
                is_on = c_en.checkbox(
                    fx_meta["label"],
                    value=bool(cur_entry["enabled"]),
                    key=f"fx_studio_en_{fx_key}",
                    help=f"{fx_meta['description']} (`{fx_meta['css_var']}`)",
                )
                inten = c_int.slider(
                    f"{fx_meta['label']} intensiteit",
                    min_value=0,
                    max_value=100,
                    value=int(cur_entry["intensity"]),
                    step=5,
                    format="%d%%",
                    key=f"fx_studio_int_{fx_key}",
                    label_visibility="collapsed",
                    disabled=not is_on,
                )
                new_effects_state[fx_key] = {"enabled": bool(is_on), "intensity": int(inten)}

        with fx_col_film:
            st.caption("**🎞️ Analoge 70s/80s Film-overlays**")
            for fx_key, fx_meta in EFFECT_STUDIO_CATALOG.items():
                if fx_meta["category"] != "film":
                    continue
                cur_entry = live_fx_cfg["effects"][fx_key]
                c_en, c_int = st.columns([1.15, 1.0])
                is_on = c_en.checkbox(
                    fx_meta["label"],
                    value=bool(cur_entry["enabled"]),
                    key=f"fx_studio_en_{fx_key}",
                    help=f"{fx_meta['description']} (`{fx_meta['css_var']}`)",
                )
                inten = c_int.slider(
                    f"{fx_meta['label']} intensiteit",
                    min_value=0,
                    max_value=100,
                    value=int(cur_entry["intensity"]),
                    step=5,
                    format="%d%%",
                    key=f"fx_studio_int_{fx_key}",
                    label_visibility="collapsed",
                    disabled=not is_on,
                )
                new_effects_state[fx_key] = {"enabled": bool(is_on), "intensity": int(inten)}

        updated_fx_cfg = normalize_effect_studio(
            {
                "bpm_scope": "strobe_burst_only" if bpm_only_burst_val else "all",
                "effects": new_effects_state,
            }
        )
        prev_stored_fx = normalize_effect_studio(st.session_state.get("effect_studio"))
        st.session_state["effect_studio"] = updated_fx_cfg
        if updated_fx_cfg != prev_stored_fx:
            persist_now(active_conn)
        live_fx_cfg = updated_fx_cfg

        st.divider()
        active_fx_keys = get_active_effect_studio_keys(live_fx_cfg)
        fx_summary = (
            ", ".join(EFFECT_STUDIO_CATALOG[k]["label"] for k in active_fx_keys)
            if active_fx_keys
            else "Puur EDL (geen effecten)"
        )
        st.caption(f"Actieve montage: **Take {active_key}** · Effect Studio: **{fx_summary}**")

        hf_rt = detect_hyperframes_runtime()
        if not hf_rt.get("ready"):
            st.caption("ℹ️ HyperFrames Studio/CLI gebruikt Node.js 22+ — draai eenmalig `brew install node`.")

        synced_tl = tl_state.to_director_timeline(base_timeline=timeline)

        def _save_project_and_export_hf(*, render_full_res: bool, launch: bool) -> dict[str, Any]:
            live_proj = str(st.session_state.get("project_name") or proj_name or "AI_Music_Video_01").strip() or "AI_Music_Video_01"
            pid = str(safe_slug(live_proj) or "ai_music_video_01")
            live_settings = _settings_from_session_state(st.session_state)
            live_takes = dict(st.session_state.get("takes") or {})
            live_takes[str(active_key or "A")] = synced_tl
            db.save_edit_project(
                active_conn,
                {
                    "project_id": pid,
                    "name": live_proj,
                    "track_id": track_id,
                    "fps": float(getattr(live_settings, "fps", 24.0) or 24.0),
                    "settings": dict(live_settings.to_dict() or {}),
                    "timeline": dict(synced_tl),
                    "takes": live_takes,
                },
            )
            persist_now(active_conn)
            return export_director_take_to_hyperframes(
                synced_tl,
                track,
                project_name=live_proj,
                take_key=active_key,
                scenes=scene_list,
                conn=active_conn,
                width=int(fmt_info["width"]),
                height=int(fmt_info["height"]),
                strobe_style="none",
                effect_studio=live_fx_cfg,
                render_full_res=render_full_res,
                launch=launch,
            )

        hf_c1, hf_c2, hf_c3 = st.columns(3)
        if hf_c1.button("💾 Opslaan als HyperFrames-project", key="exp_hf_save_btn", use_container_width=True):
            with st.spinner("HyperFrames-project opslaan..."):
                hf_out = _save_project_and_export_hf(render_full_res=False, launch=False)
            exp_r = hf_out["export"]
            st.session_state["last_hyperframes_dir"] = exp_r["out_dir"]
            _render_hyperframes_export_warnings(exp_r)
            st.success(
                f"HyperFrames-project (Take {active_key}, {exp_r['width']}×{exp_r['height']}) "
                f"opgeslagen in `{exp_r['out_dir']}`."
            )

        if hf_c2.button("⚡ Openen in HyperFrames Studio", key="exp_hf_open_btn", use_container_width=True):
            with st.spinner("720p Studio-project voorbereiden & starten..."):
                hf_out = _save_project_and_export_hf(render_full_res=False, launch=True)
            exp_r = hf_out["export"]
            st.session_state["last_hyperframes_dir"] = exp_r["out_dir"]
            st.session_state["director_hf_last_result"] = hf_out
            _render_hyperframes_export_warnings(exp_r)
            if exp_r.get("valid_clip_count", 0) == 0 and exp_r.get("clip_count", 0) > 0:
                st.error(exp_r.get("error") or "Geen geldige bronbestanden gevonden voor HyperFrames-export.")
            elif hf_out.get("launch_ok"):
                url_hf = str(hf_out.get("launch_msg") or "").strip()
                st.session_state["last_hyperframes_url"] = url_hf
                st.success(f"HyperFrames Studio actief ({exp_r['width']}×{exp_r['height']}): {url_hf}")
            else:
                st.warning(str(hf_out.get("launch_msg") or "Kon HyperFrames Studio niet starten."))

        if hf_c3.button("🎬 Render MP4 naar 05_exports/", key="exp_hf_render_btn", type="primary", use_container_width=True):
            with st.spinner("Full-res project exporteren & renderen via HyperFrames CLI..."):
                hf_out = _save_project_and_export_hf(render_full_res=True, launch=False)
                exp_r = hf_out["export"]
                st.session_state["last_hyperframes_dir"] = exp_r["out_dir"]
                _render_hyperframes_export_warnings(exp_r)
                if exp_r.get("valid_clip_count", 0) == 0 and exp_r.get("clip_count", 0) > 0:
                    st.error(exp_r.get("error") or "Geen geldige bronbestanden gevonden voor HyperFrames-export.")
                else:
                    hf_out_mp4 = build_hyperframes_render_output_path(
                        f"{safe_name}_{active_key}",
                        exports_dir=config.EXPORTS_DIR,
                    )
                    render_res = render_with_hyperframes_cli(
                        Path(exp_r["out_dir"]),
                        hf_out_mp4,
                        project_name=f"{proj_name}_Take_{active_key}",
                        vault_dir=config.VAULT_DIR,
                        conn=active_conn,
                        register_in_vault=True,
                        return_dict=True,
                    )
                    if isinstance(render_res, dict) and render_res.get("ok"):
                        rendered_mp4 = str(render_res.get("output_mp4") or hf_out_mp4)
                        st.session_state["last_hyperframes_render_mp4"] = rendered_mp4
                        st.session_state["last_hyperframes_render_meta"] = render_res
                        rel_display = str(render_res.get("rel_path") or f"05_exports/{Path(rendered_mp4).name}")
                        st.success(f"HyperFrames MP4 gerenderd in `05_exports/`: `{rel_display}`")
                    else:
                        err_msg = render_res.get("message") if isinstance(render_res, dict) else str(render_res)
                        st.warning(str(err_msg or "HyperFrames render mislukt."))

        hf_url = str(st.session_state.get("last_hyperframes_url") or "").strip()
        if hf_url:
            if hasattr(st, "link_button"):
                st.link_button("🌐 Open HyperFrames Studio URL", hf_url)
            else:
                st.markdown(f"🌐 [Open HyperFrames Studio]({hf_url})")

        last_hf_dir = str(st.session_state.get("last_hyperframes_dir") or "").strip()
        if last_hf_dir:
            st.code(f'cd "{last_hf_dir}" && npx hyperframes preview', language="bash")

        last_hf_mp4_raw = str(st.session_state.get("last_hyperframes_render_mp4") or "").strip()
        last_hf_mp4 = Path(last_hf_mp4_raw) if last_hf_mp4_raw else None
        if last_hf_mp4 and last_hf_mp4.exists() and last_hf_mp4.is_file():
            st.markdown(f"**🎬 Laatste HyperFrames Render:** `{last_hf_mp4.name}`")
            st.video(str(last_hf_mp4))


# ---------------------------------------------------------------------------
# Panel 3: FilmCraft
# ---------------------------------------------------------------------------

def _render_panel_filmcraft(
    *,
    tl_state: TimelineState,
    timeline: dict[str, Any],
    track: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    active_key: str,
    proj_name: str,
    fmt_info: dict[str, Any],
) -> None:
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "export",
                "🎞️",
                "FilmCraft Live Montage",
                "Bouw de actieve niet-destructieve tijdlijn direct live op in FilmCraft via de lokale control-poort (9876).",
            ),
            unsafe_allow_html=True,
        )

        fc_status = check_filmcraft_status(timeout=0.5)
        fc_port = int(fc_status.get("port") or 9876)
        fc_reachable = bool(fc_status.get("reachable"))
        fc_authed = bool(fc_status.get("authenticated"))

        st_col1, st_col2 = st.columns([3.2, 1.0])
        if fc_reachable and fc_authed:
            fc_proj_lbl = fc_status.get("project_name") or "Actief project"
            st_col1.success(f"🟢 **FilmCraft verbonden** op poort `{fc_port}` — project: `{fc_proj_lbl}`")
        elif fc_reachable:
            st_col1.warning(
                f"🟡 **FilmCraft draait op poort `{fc_port}`, maar authenticatie ontbreekt:** "
                f"{fc_status.get('error') or 'controleer ~/.filmcraft_control_token of FILMCRAFT_CONTROL_TOKEN.'}"
            )
        else:
            st_col1.warning(
                f"🔴 **FilmCraft niet bereikbaar op poort `{fc_port}`.** "
                "Klik op **🚀 Start FilmCraft Live** of stuur direct de montage."
            )
        if st_col2.button("🔄 Status checken", key="exp_fc_refresh_status", use_container_width=True):
            st.rerun()

        if not fc_reachable:
            if st.button("🚀 Start FilmCraft Live", key="exp_fc_launch_btn", use_container_width=True):
                with st.spinner(f"FilmCraft Desktop starten op control-poort {fc_port}..."):
                    try:
                        ensure_filmcraft_running(port=fc_port)
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Kon FilmCraft niet automatisch starten: {exc}")

        fc_c1, fc_c2 = st.columns([1.4, 1.2])
        with fc_c1:
            transition_choices = [
                "Geen (Hard Cuts)",
                "Cross Dissolve",
                "Film Dissolve",
                "Additive Dissolve",
                "Dip to Black",
                "Dip to White",
                "Glitch",
                "Whip (Legacy)",
            ]
            fc_transition = st.selectbox(
                "Overgangstype tussen cuts",
                transition_choices,
                index=1,
                key="exp_fc_transition_type",
            )
            use_transition = fc_transition != "Geen (Hard Cuts)"
            fc_tr_col1, fc_tr_col2 = st.columns(2)
            fc_tr_frames = int(
                fc_tr_col1.number_input(
                    "Overgangsduur (frames)",
                    min_value=2,
                    max_value=60,
                    value=8,
                    step=1,
                    disabled=not use_transition,
                    key="exp_fc_transition_frames",
                )
            )
            fc_tr_scope = fc_tr_col2.selectbox(
                "Overgangen toepassen op",
                ["Alle cuts op V1", "Alleen Regisseur dissolve-cuts"],
                index=0,
                disabled=not use_transition,
                key="exp_fc_transition_scope",
            )

            fc_res_options = {
                "1920 × 1080 (Full HD)": (1920, 1080),
                "3840 × 2160 (4K UHD)": (3840, 2160),
                "1280 × 720 (HD)": (1280, 720),
            }
            fc_res_label = st.selectbox(
                "Sequence-resolutie",
                list(fc_res_options.keys()),
                index=0,
                key="exp_fc_resolution",
            )
            fc_width, fc_height = fc_res_options[fc_res_label]

            fc_seq_mode = st.radio(
                "Doel-sequence in FilmCraft",
                ["Nieuwe schone sequence aanmaken", "Actieve sequence gebruiken"],
                index=0,
                horizontal=True,
                key="exp_fc_seq_mode",
            )

        with fc_c2:
            fc_new_proj = st.checkbox("Nieuw FilmCraft-project aanmaken", value=False, key="exp_fc_new_project")
            fc_scale_to_frame = st.checkbox(
                "Clips automatisch schermvullend schalen (Scale to Frame)",
                value=True,
                key="exp_fc_scale_to_frame",
            )
            fc_inc_v2 = st.checkbox(
                "V2 Runner-Ups meesturen",
                value=False,
                key="exp_fc_inc_v2",
                help="Plaatst V2 Runner-Ups op track V2 (track V2 wordt standaard verborgen/gemute om Picture-in-Picture te voorkomen).",
            )
            fc_inc_v3 = st.checkbox(
                "V3 Beat-Flashes meenemen",
                value=bool(timeline.get("v3_flashes")),
                key="exp_fc_inc_v3",
            )
            fc_inc_markers = st.checkbox("Sectie-markers toevoegen", value=True, key="exp_fc_inc_markers")

        if st.button("🎬 Stuur naar FilmCraft (Live)", type="primary", key="exp_fc_send_live_btn", use_container_width=True):
            audio_src = _resolve_active_audio_path(track)
            eff_tr_effect = None if not use_transition else fc_transition
            eff_tr_mode = (
                "none"
                if not use_transition
                else ("dissolve_slots" if fc_tr_scope == "Alleen Regisseur dissolve-cuts" else "all_cuts")
            )
            seq_label = f"{proj_name}_Take_{active_key}"
            with st.spinner("Bezig met live opbouwen in FilmCraft (starten, importeren, beat-cuts & overgangen)..."):
                try:
                    if not (fc_reachable and fc_authed):
                        ensure_filmcraft_running(port=fc_port)
                    with FilmCraftBridge(port=fc_port, timeout=30.0) as fc:
                        fc_res = fc.assemble_timeline(
                            timeline=tl_state,
                            assets_by_id=assets_by_id,
                            audio_path=audio_src,
                            vault_dir=config.VAULT_DIR,
                            project_name=proj_name,
                            sequence_name=seq_label,
                            new_project=fc_new_proj,
                            create_sequence=(fc_seq_mode == "Nieuwe schone sequence aanmaken"),
                            width=int(fc_width),
                            height=int(fc_height),
                            fps=float(fmt_info["fps"]),
                            include_v2=fc_inc_v2,
                            hide_v2=True,
                            include_v3_flashes=fc_inc_v3,
                            scale_to_frame=fc_scale_to_frame,
                            transition_effect=eff_tr_effect,
                            transition_frames=fc_tr_frames,
                            transition_mode=eff_tr_mode,
                            add_markers=fc_inc_markers,
                        )
                    st.session_state["last_filmcraft_result"] = fc_res
                    v2_msg = ""
                    if fc_res.get("v2_placed_count"):
                        v2_msg = f", {fc_res['v2_placed_count']} V2-clips" + (
                            " (V2 verborgen)" if fc_res.get("v2_hidden") else ""
                        )
                    st.success(
                        f"✅ Montage live opgebouwd in sequence **{fc_res['sequence_name']}** "
                        f"({fc_res.get('width', fc_width)}×{fc_res.get('height', fc_height)}): "
                        f"{fc_res['v1_placed_count']} V1-clips"
                        + v2_msg
                        + (f", {fc_res['v3_placed_count']} V3-flashes" if fc_res.get("v3_placed_count") else "")
                        + (f", {fc_res['scaled_count']} geschaald" if fc_res.get("scaled_count") else "")
                        + (", audio op A1" if fc_res.get("audio_placed") else "")
                        + (f", {fc_res['transitions_applied']} overgangen" if fc_res.get("transitions_applied") else "")
                        + "."
                    )
                    if fc_res.get("warnings"):
                        with st.expander(f"⚠️ {len(fc_res['warnings'])} waarschuwing(en) tijdens montage", expanded=False):
                            for w in fc_res["warnings"][:15]:
                                st.caption(f"- {w}")
                except Exception as exc:
                    st.error(f"FilmCraft live montage mislukt: {exc}")


# ---------------------------------------------------------------------------
# Panel 4: DaVinci Resolve (Free-versie: uitsluitend niet-destructieve .fcpxml)
# ---------------------------------------------------------------------------

def _render_panel_davinci(
    *,
    tl_state: TimelineState,
    timeline: dict[str, Any],
    track: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    active_key: str,
    proj_name: str,
    fmt_keys: list[str],
    cur_fmt: str,
) -> None:
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "export",
                "🎨",
                "DaVinci Resolve (Free) — Niet-destructieve FCPXML Export",
                "Exporteer een volledige FCPXML 1.10 tijdlijn met onbewerkte bronclips (geen betaalde Studio Scripting API nodig).",
            ),
            unsafe_allow_html=True,
        )

        c1, c2 = st.columns([1.4, 1.2])
        with c1:
            sel_fmt = st.selectbox(
                "Doelformaat & Framerate",
                fmt_keys,
                index=fmt_keys.index(cur_fmt),
                format_func=lambda k: EXPORT_FORMATS[k]["label"],
                key="dr_export_format_select",
            )
            st.session_state["export_format_key"] = sel_fmt

            proj_name_inp = st.text_input("Naam van DaVinci Timeline", value=proj_name, key="dr_project_name_inp")
            st.session_state["project_name"] = proj_name_inp
            safe_name = _safe_slug(proj_name_inp)

            t1, t2 = st.columns(2)
            inc_v2 = t1.checkbox("V2 Runner-Ups meenemen", value=True, key="dr_inc_v2")
            inc_v3 = t1.checkbox("V3 Beat-Flashes meenemen", value=bool(timeline.get("v3_flashes")), key="dr_inc_v3")
            inc_mk = t2.checkbox("Sectie- & Peak-Markers exporteren", value=True, key="dr_inc_mk")
            inc_bm = t2.checkbox("Maat-Markers (Downbeats) exporteren", value=False, key="dr_inc_bm")

            xml_out = config.EXPORTS_DIR / f"{safe_name}_{active_key}.fcpxml"
            if st.button(
                "🎬 Exporteer DaVinci Resolve FCPXML (.fcpxml)",
                key="dr_export_fcpxml_btn",
                type="primary",
                use_container_width=True,
            ):
                export_fcpxml(
                    timeline=tl_state,
                    track=track,
                    assets_by_id=assets_by_id,
                    output_path=xml_out,
                    project_name=proj_name_inp,
                    format_key=sel_fmt,
                    include_v2=inc_v2,
                    include_v3=inc_v3,
                    include_markers=inc_mk,
                    include_beat_markers=inc_bm,
                )
                st.session_state["last_fcpxml_path"] = str(xml_out)
                st.success(f"Niet-destructieve FCPXML opgeslagen op: `{xml_out}`")

            last_xml_raw = st.session_state.get("last_fcpxml_path")
            if last_xml_raw and Path(last_xml_raw).exists():
                last_xml_p = Path(last_xml_raw)
                b_dl, b_open = st.columns(2)
                b_dl.download_button(
                    "⬇️ Download .fcpxml Bestand",
                    data=last_xml_p.read_bytes(),
                    file_name=last_xml_p.name,
                    mime="application/xml",
                    key="dr_download_fcpxml_btn",
                    use_container_width=True,
                )
                if b_open.button("📂 Toon .fcpxml in Finder", key="dr_reveal_fcpxml_btn", use_container_width=True):
                    ok_f, msg_f = _reveal_file_in_finder(last_xml_p)
                    if ok_f:
                        st.toast(msg_f)
                    else:
                        st.warning(msg_f)

        with c2:
            st.markdown("**DaVinci Resolve Free Workflow**")
            st.caption(
                "ℹ️ Deze export werkt 100% op **DaVinci Resolve Free** via niet-destructieve `.fcpxml` "
                "(volledige bronclips blijven volledig oprekbaar op de tijdlijn)."
            )
            st.markdown(
                """
1. **DaVinci Resolve (`⇧⌘I`)**: Kies *File → Import → Timeline…* en selecteer het `.fcpxml`-bestand.
2. Vink **Automatically import source clips into media pool** aan.
3. **Sporen**: **V1** Hoofdmontage · **V2** Runner-Ups (`D` om te testen) · **V3** Beat-Flashes · **A1** Muziek.
4. **Deliver Tab**: `MP4`/`QuickTime`, `H.265` of `ProRes 422 HQ`, `Rec.709-A`, `AAC 320 kbps / 48 kHz`.
"""
            )


# ---------------------------------------------------------------------------
# Panel 5: Kdenlive (MLT XML) — Export, Bidirectional Import & macOS `melt`
# ---------------------------------------------------------------------------

def _render_panel_kdenlive(
    *,
    tl_state: TimelineState,
    timeline: dict[str, Any],
    track: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    active_key: str,
    proj_name: str,
    fmt_keys: list[str],
    cur_fmt: str,
) -> None:
    with st.container(border=True):
        st.markdown(
            render_category_header(
                "export",
                "🎬",
                "Kdenlive (MLT XML) & Headless `melt` Render",
                "Exporteer een niet-destructieve `.mlt`-tijdlijn (incl. Frei0r/FFmpeg-effecten & overlay-track), open in Kdenlive, lees handmatige edits terug of render via `melt`.",
            ),
            unsafe_allow_html=True,
        )

        mlt_env = detect_kdenlive_melt()
        if mlt_env["available"]:
            st.success(f"🟢 {mlt_env['message']}")
        else:
            st.warning(f"🟡 {mlt_env['message']}")

        if st.session_state.get("last_mlt_import_summary"):
            st.info(f"🔄 {st.session_state['last_mlt_import_summary']}")

        kc1, kc2 = st.columns([1.4, 1.2])
        with kc1:
            sel_fmt = st.selectbox(
                "MLT Profiel (Resolutie & FPS)",
                fmt_keys,
                index=fmt_keys.index(cur_fmt),
                format_func=lambda k: EXPORT_FORMATS[k]["label"],
                key="mlt_export_format_select",
            )
            st.session_state["export_format_key"] = sel_fmt
            fmt_info = EXPORT_FORMATS[sel_fmt]

            proj_name_inp = st.text_input("Naam van Kdenlive-project (.mlt)", value=proj_name, key="mlt_project_name_inp")
            st.session_state["project_name"] = proj_name_inp
            safe_name = _safe_slug(proj_name_inp)

            inc_overlays = st.checkbox(
                "Overlay-track (V2) opnemen voor V3 flashes / transparante overlays",
                value=bool(tl_state.overlays),
                key="mlt_include_overlays",
            )
            extra_overlay_path = st.text_input(
                "Optioneel extra transparant overlay-bestand (PNG/MOV/WebM, bijv. HyperFrames-overlay)",
                value="",
                placeholder="/pad/naar/overlay.png",
                key="mlt_extra_overlay_path",
            )
            extra_ovs: list[OverlaySegment] = []
            if extra_overlay_path.strip():
                ov_p = Path(extra_overlay_path.strip()).expanduser()
                ext_ov = ov_p.suffix.lower()
                extra_ovs.append(
                    OverlaySegment(
                        overlay_id="ov_custom_0",
                        file_id="custom_overlay_0",
                        filename=ov_p.name,
                        source_path=str(ov_p.resolve()) if ov_p.exists() else str(ov_p),
                        media_type="image" if ext_ov in (".png", ".jpg", ".jpeg", ".webp") else "video",
                        source_duration=max(1.0, tl_state.total_duration_sec),
                        in_point=0.0,
                        out_point=max(1.0, tl_state.total_duration_sec),
                        timeline_start=float(tl_state.audio_start_sec or 0.0),
                        duration_sec=max(1.0, tl_state.total_duration_sec),
                        opacity=1.0,
                        kind="hyperframes_overlay",
                    )
                )

            mlt_out = config.EXPORTS_DIR / f"{safe_name}_{active_key}.mlt"

            def _do_export_mlt() -> Path:
                return export_timeline_to_mlt(
                    tl_state,
                    output_path=mlt_out,
                    include_overlays=bool(inc_overlays or extra_ovs),
                    extra_overlays=extra_ovs or None,
                    track=track,
                    assets_by_id=assets_by_id,
                    vault_dir=config.VAULT_DIR,
                    project_name=proj_name_inp,
                    take_key=active_key,
                    width=int(fmt_info["width"]),
                    height=int(fmt_info["height"]),
                    fps=float(fmt_info["fps"]),
                )

            b_gen_open, b_gen_only = st.columns([1.6, 1.0])
            if b_gen_open.button(
                "🎬 Genereer .mlt & Open in Kdenlive",
                key="mlt_gen_open_btn",
                type="primary",
                use_container_width=True,
            ):
                try:
                    written = _do_export_mlt()
                    st.session_state["last_mlt_path"] = str(written)
                    ok_open, msg_open = open_mlt_in_kdenlive(written)
                    if ok_open:
                        st.success(f"✅ `{written.name}` gegenereerd — {msg_open}")
                    else:
                        st.warning(f"`.mlt` opgeslagen op `{written}`, maar openen mislukte: {msg_open}")
                except Exception as exc:
                    st.error(f"MLT-export mislukt: {exc}")

            if b_gen_only.button("💾 Alleen .mlt opslaan", key="mlt_gen_only_btn", use_container_width=True):
                try:
                    written = _do_export_mlt()
                    st.session_state["last_mlt_path"] = str(written)
                    st.success(f"✅ Opgeslagen: `{written}`")
                except Exception as exc:
                    st.error(f"MLT-export mislukt: {exc}")

            last_mlt_raw = st.session_state.get("last_mlt_path")
            if last_mlt_raw and Path(last_mlt_raw).exists():
                last_mlt_p = Path(last_mlt_raw)
                st.download_button(
                    f"⬇️ Download {last_mlt_p.name}",
                    data=last_mlt_p.read_bytes(),
                    file_name=last_mlt_p.name,
                    mime="application/xml",
                    key="mlt_download_btn",
                    use_container_width=True,
                )

        with kc2:
            plot_cnt = sum(1 for s in tl_state.segments if s.is_plot_clip)
            seg_fx_cnt = sum(len(s.effects) for s in tl_state.segments)
            glob_fx_cnt = len(tl_state.global_effects)
            st.markdown("**Niet-destructieve MLT-status**")
            st.markdown(
                f"""
- **Segmenten op V1:** `{len(tl_state.segments)}` (waarvan `{plot_cnt}` Plot-clips)
- **Clip-effecten (V1 entries):** `{seg_fx_cnt}` · **Track-/Audio-reactieve effecten:** `{glob_fx_cnt}`
- **Overlay-items (V2):** `{len(tl_state.overlays) + len(extra_ovs)}`
- **Volledige bronclips:** elke `<entry>` verwijst niet-destructief met `in`/`out` naar het volledige bronbestand in `<producer>` en `main_bin`.
"""
            )

        st.divider()

        # --- EFFECTEN & BEREIK (EffectScope: clip/range, scène, totaal, audio-reactief) ---
        st.markdown("**✨ Kdenlive / MLT Effecten & Bereik (`EffectScope`)**")
        fx_preset_keys = list(DIRECTOR_EFFECT_PRESETS.keys())
        scope_keys = list(EFFECT_SCOPE_LABELS.keys())

        ef_top1, ef_top2 = st.columns([1.3, 2.5])
        chosen_k_fx = ef_top1.selectbox(
            "Effect-preset",
            fx_preset_keys,
            format_func=lambda k: DIRECTOR_EFFECT_PRESETS[k]["label"],
            key="mlt_fx_preset_sel",
            help="Kies een Frei0r/FFmpeg MLT-filterset om op de tijdlijn te schrijven.",
        )
        seg_ctrl = getattr(st, "segmented_control", None)
        if callable(seg_ctrl):
            chosen_scope = ef_top2.segmented_control(
                "Waar en hoe toepassen?",
                scope_keys,
                default=st.session_state.get("mlt_fx_scope_sel") or EffectScope.CLIP_OR_RANGE.value,
                format_func=lambda k: EFFECT_SCOPE_LABELS[k],
                key="mlt_fx_scope_sel",
            ) or EffectScope.CLIP_OR_RANGE.value
        else:
            chosen_scope = ef_top2.radio(
                "Waar en hoe toepassen?",
                scope_keys,
                format_func=lambda k: EFFECT_SCOPE_LABELS[k],
                horizontal=True,
                key="mlt_fx_scope_sel",
            )

        st.caption(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["description"])
        total_tl_dur_fx = max(0.5, tl_state.total_duration_sec)
        picked_fx_seg_idxs: list[int] = []
        fx_range_start: float | None = None
        fx_range_end: float | None = None
        picked_fx_scene = ""
        fx_intensity_val = float(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_intensity"])
        fx_beat_sync_val = bool(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_beat_sync"])
        fx_threshold_val = 0.45
        fx_max_intensity_val = 0.80

        if chosen_scope == EffectScope.CLIP_OR_RANGE.value:
            sub_mode = st.radio(
                "Doelselectie",
                ["🖼️ Specifieke clip(s) kiezen op beeld", "⏱️ Specifiek audio-tijdvak (sec)"],
                horizontal=True,
                key="mlt_fx_clip_or_range_submode",
            )
            if sub_mode.startswith("🖼️"):
                picked_fx_seg_idxs = _render_visual_segment_picker(
                    segments=tl_state.segments,
                    assets_by_id=assets_by_id,
                    state_key="mlt_fx_selected_segs",
                    button_label="🖼️ Kies doelclip(s) voor effect",
                    default_indices=[],
                )
            else:
                tr1, tr2 = st.columns(2)
                fx_range_start = float(
                    tr1.number_input(
                        "Start op tijdlijn (sec)",
                        min_value=0.0,
                        max_value=round(max(0.1, total_tl_dur_fx - 0.1), 2),
                        value=0.0,
                        step=0.5,
                        key="mlt_fx_rng_start",
                    )
                )
                fx_range_end = float(
                    tr2.number_input(
                        "Eind op tijdlijn (sec)",
                        min_value=round(min(total_tl_dur_fx, fx_range_start + 0.2), 2),
                        max_value=round(total_tl_dur_fx, 2),
                        value=round(min(total_tl_dur_fx, fx_range_start + 5.0), 2),
                        step=0.5,
                        key="mlt_fx_rng_end",
                    )
                )
            p_c1, p_c2 = st.columns([2.0, 1.0])
            fx_intensity_val = float(
                p_c1.slider(
                    "Effect-intensiteit",
                    0.10,
                    1.00,
                    float(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_intensity"]),
                    step=0.05,
                    key="mlt_fx_int_clip",
                )
            )
            fx_beat_sync_val = bool(
                p_c2.checkbox(
                    "🎵 Beat-sync",
                    value=bool(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_beat_sync"]),
                    key="mlt_fx_bs_clip",
                )
            )

        elif chosen_scope == EffectScope.SCENE.value:
            scene_counts: dict[str, int] = {}
            for seg in tl_state.segments:
                if seg.is_gap_placeholder:
                    continue
                sc_nm = _segment_scene_label(seg, assets_by_id)
                if sc_nm:
                    scene_counts[sc_nm] = scene_counts.get(sc_nm, 0) + 1
            sc_opts = list(scene_counts.keys())
            if sc_opts:
                sc_c1, sc_c2, sc_c3 = st.columns([2.0, 1.4, 0.9])
                picked_fx_scene = sc_c1.selectbox(
                    "Kies scène op tijdlijn",
                    sc_opts,
                    format_func=lambda nm: f"🎭 {nm} ({scene_counts[nm]} clips)",
                    key="mlt_fx_scene_sel",
                )
                fx_intensity_val = float(
                    sc_c2.slider(
                        "Intensiteit",
                        0.10,
                        1.00,
                        float(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_intensity"]),
                        step=0.05,
                        key="mlt_fx_int_scene",
                    )
                )
                fx_beat_sync_val = bool(
                    sc_c3.checkbox(
                        "🎵 Beat-sync",
                        value=bool(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_beat_sync"]),
                        key="mlt_fx_bs_scene",
                    )
                )
            else:
                st.info("Geen scènelabels op de huidige tijdlijnclips gevonden — koppel eerst clips aan een scène in Storyboard of Scène-Studio.")

        elif chosen_scope == EffectScope.GLOBAL.value:
            gl_c1, gl_c2 = st.columns([2.2, 1.0])
            fx_intensity_val = float(
                gl_c1.slider(
                    "Track-brede intensiteit (gehele film)",
                    0.10,
                    1.00,
                    float(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_intensity"]),
                    step=0.05,
                    key="mlt_fx_int_global",
                )
            )
            fx_beat_sync_val = bool(
                gl_c2.checkbox(
                    "🎵 Beat-sync",
                    value=bool(DIRECTOR_EFFECT_PRESETS[chosen_k_fx]["default_beat_sync"]),
                    key="mlt_fx_bs_global",
                )
            )
            st.caption("Wordt als track-breed `<filter>` over de volledige lengte van `playlist_video_v1` in het `.mlt`-bestand gezet.")

        else:  # EffectScope.AUDIO_REACTIVE.value
            ar_c1, ar_c2 = st.columns(2)
            fx_threshold_val = float(
                ar_c1.slider(
                    "🎚️ Gevoeligheid / Drempel (lager = subtiele ritmes, hoger = alleen zware beats)",
                    0.0,
                    1.0,
                    0.45,
                    step=0.05,
                    key="mlt_fx_reactive_thr",
                )
            )
            fx_max_intensity_val = float(
                ar_c2.slider(
                    "⚡ Max. intensiteit (piek op sterke beats)",
                    0.0,
                    1.0,
                    0.80,
                    step=0.05,
                    key="mlt_fx_reactive_max",
                )
            )
            fx_intensity_val = fx_max_intensity_val
            fx_beat_sync_val = True
            beat_cnt = len(tl_state.beats or [])
            energy_cnt = len(tl_state.energy_curve or [])
            st.caption(
                f"🎵 **Audio-reactieve MLT-keyframes:** `{beat_cnt}` beats · `{tl_state.bpm:.1f} BPM` "
                + (f"· `{energy_cnt}` energiepunten " if energy_cnt else "· berekent RMS-pieken uit audiotrack ")
                + "— direct afspeelbaar in `melt` én handmatig bij te stellen in Kdenlive."
            )

        can_apply_fx = (
            chosen_scope in (EffectScope.GLOBAL.value, EffectScope.AUDIO_REACTIVE.value)
            or (chosen_scope == EffectScope.SCENE.value and bool(picked_fx_scene))
            or (
                chosen_scope == EffectScope.CLIP_OR_RANGE.value
                and (bool(picked_fx_seg_idxs) or (fx_range_start is not None and fx_range_end is not None and fx_range_end > fx_range_start))
            )
        )
        ba1, ba2 = st.columns([1.8, 1.0])
        if ba1.button("➕ Effect toepassen op MLT-tijdlijn", key="mlt_fx_apply_btn", type="primary", disabled=not can_apply_fx, use_container_width=True):
            new_fx_obj = ClipEffect(
                effect_type=chosen_k_fx,
                intensity=fx_intensity_val,
                start_offset=0.0,
                end_offset=None,
                beat_sync=fx_beat_sync_val,
                scope=chosen_scope,
                scene_label=picked_fx_scene,
                timeline_start=fx_range_start,
                timeline_end=fx_range_end,
                threshold=fx_threshold_val,
                max_intensity=fx_max_intensity_val if chosen_scope == EffectScope.AUDIO_REACTIVE.value else fx_intensity_val,
            )
            affected = apply_scoped_effect_to_timeline(
                tl_state,
                new_fx_obj,
                segment_indices=picked_fx_seg_idxs if picked_fx_seg_idxs else None,
            )
            if affected > 0:
                _sync_timeline_state_to_session(tl_state, timeline, active_key)
                scope_lbl = EFFECT_SCOPE_LABELS.get(chosen_scope, chosen_scope)
                st.toast(f"✨ {DIRECTOR_EFFECT_PRESETS[chosen_k_fx]['label']} toegevoegd ({scope_lbl} · {affected} doel(en)).")
                st.rerun()
            else:
                st.warning("Geen overeenkomende clips gevonden voor dit bereik.")

        has_any_mlt_fx = bool(tl_state.global_effects) or any(s.effects for s in tl_state.segments)
        if ba2.button("🧹 Alle MLT-effecten wissen", key="mlt_fx_clear_all_btn", disabled=not has_any_mlt_fx, use_container_width=True):
            tl_state.global_effects = []
            for seg in tl_state.segments:
                seg.effects = []
            _sync_timeline_state_to_session(tl_state, timeline, active_key)
            st.toast("🧹 Alle MLT-effecten gewist.")
            st.rerun()

        # Compact overview of active track-wide & per-clip MLT effects
        if has_any_mlt_fx:
            with st.expander(f"📋 Actieve Kdenlive / MLT-effecten ({glob_fx_cnt} track-breed · {seg_fx_cnt} op clips)", expanded=False):
                for g_i, g_fx in enumerate(tl_state.global_effects):
                    g_meta = DIRECTOR_EFFECT_PRESETS.get(g_fx.effect_type)
                    g_title = g_meta["label"] if g_meta else g_fx.effect_type
                    g_scope_lbl = EFFECT_SCOPE_LABELS.get(g_fx.scope, g_fx.scope)
                    extra_info = (
                        f" · drempel `{g_fx.threshold:.2f}` · max `{float(g_fx.max_intensity or g_fx.intensity):.2f}`"
                        if g_fx.scope == EffectScope.AUDIO_REACTIVE.value
                        else f" · intensiteit `{int(round(g_fx.intensity * 100))}%`"
                    )
                    gc1, gc2 = st.columns([4.2, 0.7])
                    gc1.caption(f"**{g_title}** — {g_scope_lbl}{extra_info}")
                    if gc2.button("✕", key=f"mlt_del_gfx_{g_i}", help="Verwijder dit track-effect"):
                        tl_state.global_effects.pop(g_i)
                        _sync_timeline_state_to_session(tl_state, timeline, active_key)
                        st.rerun()
                for s_i, seg in enumerate(tl_state.segments):
                    for fx_i, s_fx in enumerate(seg.effects):
                        s_meta = DIRECTOR_EFFECT_PRESETS.get(s_fx.effect_type)
                        s_title = s_meta["label"] if s_meta else s_fx.effect_type
                        sc_tag = f" ({s_fx.scene_label})" if s_fx.scene_label else ""
                        sc_r1, sc_r2 = st.columns([4.2, 0.7])
                        sc_r1.caption(
                            f"**#{s_i + 1} {seg.filename}** — {s_title}{sc_tag} · "
                            f"`{int(round(s_fx.intensity * 100))}%` · `{s_fx.start_offset:.1f}–"
                            f"{(s_fx.end_offset if s_fx.end_offset is not None else seg.duration_sec):.1f}s`"
                        )
                        if sc_r2.button("✕", key=f"mlt_del_sfx_{s_i}_{fx_i}", help="Verwijder dit clip-effect"):
                            tl_state.segments[s_i].effects.pop(fx_i)
                            _sync_timeline_state_to_session(tl_state, timeline, active_key)
                            st.rerun()

        st.divider()

        # --- BIDIRECTIONELE SYNC: LEES WIJZIGINGEN TERUG UIT .MLT ---
        st.markdown("**🔄 Bidirectionele Sync (Kdenlive → Tijdlijn-state)**")
        mlt_files_in_exports = sorted(
            config.EXPORTS_DIR.glob("*.mlt"),
            key=lambda p: p.stat().st_mtime if p.exists() else 0.0,
            reverse=True,
        )
        mlt_file_opts = [str(p) for p in mlt_files_in_exports]
        default_mlt_sel = str(st.session_state.get("last_mlt_path") or "")
        if default_mlt_sel and default_mlt_sel not in mlt_file_opts and Path(default_mlt_sel).exists():
            mlt_file_opts.insert(0, default_mlt_sel)

        imp_c1, imp_c2 = st.columns([2.2, 1.2])
        picked_mlt_str = imp_c1.selectbox(
            "Kies bewerkt .mlt-bestand uit 05_exports/",
            mlt_file_opts or [""],
            index=mlt_file_opts.index(default_mlt_sel) if (default_mlt_sel in mlt_file_opts) else 0,
            format_func=lambda s: Path(s).name if s else "— Nog geen .mlt in 05_exports/ —",
            key="mlt_import_select",
        )
        uploaded_mlt = imp_c2.file_uploader(
            "Of upload .mlt",
            type=["mlt", "xml"],
            key="mlt_import_uploader",
            label_visibility="collapsed",
        )

        if st.button("🔄 Lees wijzigingen terug uit .mlt", key="mlt_import_back_btn", use_container_width=True):
            try:
                import_src: Path | None = None
                if uploaded_mlt is not None:
                    tmp_mlt = config.CACHE_DIR / f"imported_{_safe_slug(uploaded_mlt.name)}.mlt"
                    tmp_mlt.write_bytes(bytes(uploaded_mlt.getbuffer()))
                    import_src = tmp_mlt
                elif picked_mlt_str and Path(picked_mlt_str).exists():
                    import_src = Path(picked_mlt_str)

                if import_src is None:
                    st.warning("Genereer of kies eerst een `.mlt`-bestand om terug te lezen.")
                else:
                    imported_state = import_mlt_to_timeline(
                        import_src,
                        base_state=tl_state,
                        assets_by_id=assets_by_id,
                    )
                    _sync_timeline_state_to_session(imported_state, timeline, active_key)
                    fx_total = sum(len(seg.effects) for seg in imported_state.segments)
                    st.session_state["last_mlt_import_summary"] = (
                        f"Wijzigingen teruggelezen uit `{import_src.name}`: "
                        f"**{len(imported_state.segments)} clips** (`{imported_state.total_duration_sec:.2f}s`), "
                        f"**{fx_total} clip-effect(en)** — direct gesynchroniseerd met Regisseur en `.fcpxml`-export."
                    )
                    st.toast("✅ Kdenlive-edits teruggelezen naar TimelineState!")
                    st.rerun()
            except Exception as exc:
                st.error(f"Teruglezen uit `.mlt` mislukt: {exc}")

        st.divider()

        # --- HEADLESS `melt` PREVIEW (480p) & VOLLEDIGE 1080p RENDER ---
        st.markdown("**⚡ Headless `melt` Preview (480p) & 1080p Render**")
        pr_c1, pr_c2 = st.columns([1.4, 1.2])
        with pr_c1:
            proxy_mode = st.radio(
                "Bereik voor 480p Proxy Preview",
                ["Volledige tijdlijn", "Geselecteerde clips", "Specifiek tijdvak (sec)"],
                horizontal=True,
                key="mlt_proxy_scope_mode",
            )
            proxy_start: float | None = None
            proxy_end: float | None = None
            total_tl_dur = max(0.5, tl_state.total_duration_sec)
            if proxy_mode == "Geselecteerde clips" and tl_state.segments:
                seg_indices = list(range(len(tl_state.segments)))
                picked_seg_idxs = _render_visual_segment_picker(
                    segments=tl_state.segments,
                    assets_by_id=assets_by_id,
                    state_key="mlt_proxy_clip_sel",
                    button_label="🖼️ Kies clips voor 480p proxy preview",
                    default_indices=seg_indices[: min(3, len(seg_indices))],
                )
                sel_rng = compute_clip_selection_time_range(tl_state, picked_seg_idxs)
                if sel_rng is not None:
                    proxy_start, proxy_end = sel_rng
                    st.caption(f"⏱️ Geselecteerd tijdvak voor 480p `melt` preview: `{proxy_start:.2f}s – {proxy_end:.2f}s`")
            elif proxy_mode == "Specifiek tijdvak (sec)":
                t_col1, t_col2 = st.columns(2)
                proxy_start = float(
                    t_col1.number_input(
                        "Start (sec)",
                        min_value=0.0,
                        max_value=round(max(0.1, total_tl_dur - 0.1), 2),
                        value=0.0,
                        step=0.5,
                        key="mlt_proxy_start_sec",
                    )
                )
                proxy_end = float(
                    t_col2.number_input(
                        "Eind (sec)",
                        min_value=round(min(total_tl_dur, proxy_start + 0.2), 2),
                        max_value=round(total_tl_dur, 2),
                        value=round(min(total_tl_dur, proxy_start + 10.0), 2),
                        step=0.5,
                        key="mlt_proxy_end_sec",
                    )
                )

            mb1, mb2 = st.columns(2)
            if mb1.button(
                "⚡ Snelle 480p Proxy Preview (melt)",
                key="mlt_render_proxy_btn",
                disabled=not mlt_env["available"],
                use_container_width=True,
            ):
                with st.spinner("480p proxy preview renderen met `melt`..."):
                    mlt_file = _do_export_mlt()
                    st.session_state["last_mlt_path"] = str(mlt_file)
                    proxy_mp4 = config.CACHE_DIR / f"{safe_name}_{active_key}_proxy_480p.mp4"
                    res_p = render_mlt_proxy_preview(
                        mlt_file,
                        proxy_mp4,
                        start_sec=proxy_start,
                        end_sec=proxy_end,
                        fps=25.0,
                        width=854,
                        height=480,
                        melt_bin=mlt_env.get("melt_path"),
                    )
                if res_p.get("ok"):
                    st.session_state["last_mlt_proxy_mp4"] = res_p["output_mp4"]
                    st.success(res_p["message"])
                else:
                    st.error(res_p.get("message") or "480p proxy preview mislukt.")

            if mb2.button(
                "🎥 Volledige 1080p Render (melt)",
                key="mlt_render_1080p_btn",
                type="primary",
                disabled=not mlt_env["available"],
                use_container_width=True,
            ):
                with st.spinner("Volledige 1080p MP4 renderen met `melt` naar 05_exports/..."):
                    mlt_file = _do_export_mlt()
                    st.session_state["last_mlt_path"] = str(mlt_file)
                    out_1080 = config.EXPORTS_DIR / f"{safe_name}_{active_key}_kdenlive_1080p.mp4"
                    res_hd = render_mlt_full_hd(
                        mlt_file,
                        out_1080,
                        fps=float(fmt_info["fps"]),
                        melt_bin=mlt_env.get("melt_path"),
                    )
                if res_hd.get("ok"):
                    st.session_state["last_mlt_1080p_mp4"] = res_hd["output_mp4"]
                    st.success(f"✅ 1080p MP4 opgeslagen in `05_exports/`: `{Path(res_hd['output_mp4']).name}`")
                else:
                    st.error(res_hd.get("message") or "1080p `melt` render mislukt.")

        with pr_c2:
            proxy_p_raw = str(st.session_state.get("last_mlt_proxy_mp4") or "").strip()
            if proxy_p_raw and Path(proxy_p_raw).exists():
                st.caption(f"⚡ **480p Proxy Preview:** `{Path(proxy_p_raw).name}`")
                st.video(proxy_p_raw)

            hd_p_raw = str(st.session_state.get("last_mlt_1080p_mp4") or "").strip()
            if hd_p_raw and Path(hd_p_raw).exists():
                hd_p = Path(hd_p_raw)
                st.caption(f"🎥 **1080p `melt` Master:** `{hd_p.name}`")
                st.video(str(hd_p))
                st.download_button(
                    f"⬇️ Download {hd_p.name}",
                    data=hd_p.read_bytes(),
                    file_name=hd_p.name,
                    mime="video/mp4",
                    key="mlt_download_1080p_btn",
                    use_container_width=True,
                )


# ---------------------------------------------------------------------------
# Main Tab Entrypoint
# ---------------------------------------------------------------------------

def render_tab_export(
    all_assets: list[dict[str, Any]],
    track: dict[str, Any] | None,
    *,
    conn: Any = None,
    filtered: list[dict[str, Any]] | None = None,
    scenes: list[dict[str, Any]] | None = None,
) -> None:
    st.markdown(
        render_banner(
            "Output / Render",
            "Kies hieronder een export- of renderbestemming. Alle 5 opties worden gevoed door één gedeelde niet-destructieve tijdlijn.",
        ),
        unsafe_allow_html=True,
    )

    own_conn = None
    active_conn = conn
    if active_conn is None:
        own_conn = db.get_conn()
        active_conn = own_conn

    try:
        timeline, active_key, resolved_track, resolved_proj_name, take_source = _resolve_active_director_take(track)
        track = resolved_track
        if not timeline or not track:
            st.info("Genereer eerst een montage in het tabblad **🌀 Regisseur**.")
            if st.button("🌀 Ga naar Regisseur", key="exp_goto_director_btn", type="primary"):
                st.session_state["active_page"] = "director"
                st.rerun()
            return

        scene_list = list(scenes) if scenes is not None else db.list_scenes(active_conn)
        assets_by_id = {a["file_id"]: a for a in all_assets}

        takes = st.session_state.get("takes") or {}
        if isinstance(takes, dict) and len(takes) > 1:
            take_keys = list(takes.keys())
            cur_idx = take_keys.index(active_key) if active_key in take_keys else 0
            picked_take = st.radio(
                "Actieve Take uit Regisseur",
                take_keys,
                index=cur_idx,
                horizontal=True,
                format_func=lambda k: f"Take {k} ({takes[k]['summary']['total_cuts']} cuts • gem. {takes[k]['summary']['avg_cut_sec']}s)",
                key="exp_take_selector",
            )
            if picked_take != st.session_state.get("active_take_key"):
                st.session_state["active_take_key"] = picked_take
                st.rerun()
            active_key = picked_take
            timeline = takes[active_key]

        if take_source == "sqlite":
            st.caption(
                f"📂 Actieve Regisseur-Take (**Take {active_key}** uit opgeslagen project `{resolved_proj_name}`) geladen uit SQLite."
            )

        proj_name = str(st.session_state.get("project_name") or resolved_proj_name or "AI_Music_Video_01")
        safe_name = _safe_slug(proj_name)

        fmt_keys = list(EXPORT_FORMATS.keys())
        cur_fmt = st.session_state.get("export_format_key", "yt_4k_24")
        if cur_fmt not in fmt_keys:
            cur_fmt = fmt_keys[0]
        fmt_info = EXPORT_FORMATS[cur_fmt]

        # Build / synchronize the single central non-destructive TimelineState shared across all 5 destinations
        tl_state = TimelineState.from_director_timeline(
            timeline,
            track=track,
            assets_by_id=assets_by_id,
            vault_dir=config.VAULT_DIR,
            project_name=proj_name,
            take_key=active_key,
            width=int(fmt_info["width"]),
            height=int(fmt_info["height"]),
            fps=float(timeline.get("fps") or fmt_info["fps"] or 24.0),
        )
        st.session_state["timeline_state"] = tl_state.to_dict()

        track_id = str(track.get("track_id") or "")
        track_dur = max(
            1.0,
            float(track.get("duration_sec") or timeline.get("track_duration_sec") or timeline.get("duration_sec") or 10.0),
        )
        tl_audio_start = float(tl_state.audio_start_sec or 0.0)
        tl_audio_end = tl_state.audio_end_sec if tl_state.audio_end_sec > tl_audio_start else timeline.get("audio_end_sec")

        raw_work_s = float(st.session_state.get("dir_audio_start_sec") if st.session_state.get("dir_audio_track_id") == track_id else tl_audio_start)
        raw_work_e = float(
            st.session_state.get("dir_audio_end_sec")
            if st.session_state.get("dir_audio_track_id") == track_id and float(st.session_state.get("dir_audio_end_sec") or 0.0) > 0.0
            else (tl_audio_end if tl_audio_end is not None else track_dur)
        )
        work_s, work_e = resolve_audio_range(track, raw_work_s, raw_work_e)
        is_partial_work = (work_s > 0.05) or (work_e < track_dur - 0.05)

        pool_choice = str(
            st.session_state.get("director_active_pool_choice")
            or st.session_state.get("dir_pool_src")
            or timeline.get("pool_choice")
            or "Volledige Vault"
        ).strip()
        excl_muted = True
        st.session_state["director_exclude_muted"] = True
        allow_cross = bool(
            st.session_state.get("director_allow_cross_scene_stills")
            if "director_allow_cross_scene_stills" in st.session_state
            else timeline.get("allow_cross_scene_stills", False)
        )
        target_scene_name = str(
            st.session_state.get("director_active_scene_name")
            or timeline.get("scene_name")
            or (pool_choice.split("Scène: ", 1)[1].strip() if pool_choice.startswith("Scène: ") else "")
        ).strip()
        saved_filtered_ids = st.session_state.get("director_filtered_ids")
        filtered_ids_set: set[str] | None = (
            {str(fid) for fid in saved_filtered_ids}
            if isinstance(saved_filtered_ids, (list, set, tuple))
            else ({a["file_id"] for a in filtered} if filtered is not None else None)
        )
        settings = _settings_from_session_state(st.session_state)
        (
            _,
            _,
            _,
            live_story_analysis,
            live_story_unmuted,
            live_story_muted,
            live_allow_muted_flashes,
            live_include_gaps,
        ) = _get_active_story_state(active_conn, st.session_state, pool_choice, target_scene_name, scene_list)
        live_cfg_sig = compute_director_config_signature(
            track_id=track_id,
            audio_start_sec=work_s,
            audio_end_sec=work_e,
            settings=settings,
            pool_choice=pool_choice,
            exclude_muted=excl_muted,
            allow_cross_scene_stills=allow_cross,
            filtered_ids=filtered_ids_set if pool_choice.startswith("Vault-selectie") else None,
            story_hash=str((live_story_analysis or {}).get("content_hash") or ""),
            manual_unmuted_ids=live_story_unmuted,
            manual_muted_ids=live_story_muted,
            allow_muted_as_flashes=live_allow_muted_flashes,
            include_story_gaps=live_include_gaps,
        )
        stored_sig = str(timeline.get("director_config_sig") or "").strip()
        dir_live_sig = str(st.session_state.get("director_live_config_sig") or "").strip()
        config_stale = bool((stored_sig and stored_sig != live_cfg_sig) or (dir_live_sig and stored_sig and stored_sig != dir_live_sig))

        # Compact top metrics strip
        slots_list = timeline.get("slots") or []
        unique_cnt = _count_unique_timeline_clips(timeline)
        tl_dur_sec = float(tl_state.total_duration_sec)
        plot_cnt = sum(1 for s in tl_state.segments if s.is_plot_clip)
        fx_cnt = sum(len(s.effects) for s in tl_state.segments) + len(tl_state.global_effects)
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Actieve Take", f"Take {active_key}")
        m2.metric("Segmenten", len(tl_state.segments))
        m3.metric("Unieke Clips", unique_cnt)
        m4.metric("Totale duur", f"{tl_dur_sec:.1f}s")
        m5.metric("Plot / Effecten", f"{plot_cnt} / {fx_cnt}")

        if config_stale:
            sw1, sw2 = st.columns([3.0, 1.3])
            sw1.warning("⚠️ Er is in **🌀 Regisseur** iets gewijzigd sinds deze Take is gegenereerd.")
            if sw2.button("🔄 Montage bijwerken", key="exp_refresh_stale_take", type="primary", use_container_width=True):
                try:
                    sync_active_director_take_for_export(
                        active_conn,
                        st.session_state,
                        track,
                        fallback_take_key=active_key,
                        fallback_pool_choice=pool_choice,
                        fallback_scene_name=target_scene_name,
                        exclude_muted=excl_muted,
                        allow_cross_scene_stills=allow_cross,
                        audio_start_sec=work_s,
                        audio_end_sec=work_e,
                        filtered_ids=filtered_ids_set,
                        assets_by_id=assets_by_id,
                        analyze_missing=True,
                    )
                    st.toast(f"✅ Take {active_key} bijgewerkt!")
                    st.rerun()
                except ValueError as exc:
                    st.error(str(exc))

        # =====================================================================
        # BOVENAAN: 5 STRAK UITGELIJNDE BESTEMMINGSKNOPPEN (STANDAARD INGEKLAPT)
        # =====================================================================
        st.markdown("#### 🎯 Export- & Renderbestemming")
        selected_target = _render_destination_selector()

        if selected_target is None:
            st.caption(
                "Klik op één van de 5 knoppen hierboven om uitsluitend het bijbehorende instellingen- en actiepaneel te openen "
                "(opnieuw klikken klapt het paneel weer dicht)."
            )
        elif selected_target == "youtube":
            _render_panel_youtube(
                tl_state=tl_state,
                timeline=timeline,
                track=track,
                assets_by_id=assets_by_id,
                active_key=active_key,
                proj_name=proj_name,
                fmt_keys=fmt_keys,
                cur_fmt=cur_fmt,
                tl_audio_start=tl_audio_start,
                tl_audio_end=float(tl_audio_end) if tl_audio_end is not None else None,
            )
        elif selected_target == "hyperframes":
            _render_panel_hyperframes(
                active_conn=active_conn,
                tl_state=tl_state,
                timeline=timeline,
                track=track,
                scene_list=scene_list,
                active_key=active_key,
                proj_name=proj_name,
                safe_name=safe_name,
                track_id=track_id,
                fmt_info=fmt_info,
                settings=settings,
            )
        elif selected_target == "filmcraft":
            _render_panel_filmcraft(
                tl_state=tl_state,
                timeline=timeline,
                track=track,
                assets_by_id=assets_by_id,
                active_key=active_key,
                proj_name=proj_name,
                fmt_info=fmt_info,
            )
        elif selected_target == "davinci":
            _render_panel_davinci(
                tl_state=tl_state,
                timeline=timeline,
                track=track,
                assets_by_id=assets_by_id,
                active_key=active_key,
                proj_name=proj_name,
                fmt_keys=fmt_keys,
                cur_fmt=cur_fmt,
            )
        elif selected_target == "kdenlive":
            _render_panel_kdenlive(
                tl_state=tl_state,
                timeline=timeline,
                track=track,
                assets_by_id=assets_by_id,
                active_key=active_key,
                proj_name=proj_name,
                fmt_keys=fmt_keys,
                cur_fmt=cur_fmt,
            )

        # =====================================================================
        # INGEKLAPTE TIJDLIJN-INSPECTIE, PREVIEW & CLIP-EFFECTEN (OPTIEEL)
        # =====================================================================
        with st.expander("🎞️ Tijdlijn-overzicht, Snelle Preview & Clip-specifieke Effecten", expanded=False):
            scoped_raw_exp, _, _ = resolve_director_scope(
                all_assets,
                scene_list,
                pool_choice,
                filtered_ids=filtered_ids_set,
            )
            exp_mute_summary = summarize_mute_state(
                scoped_raw_exp,
                story_analysis=live_story_analysis,
                manual_unmuted_ids=live_story_unmuted,
                manual_muted_ids=live_story_muted,
            )
            render_mute_summary_box(exp_mute_summary, key_prefix="exp", assets_by_id=assets_by_id)

            tl_hash = _compute_timeline_chart_hash(timeline)
            highlight_lbl = f"🟡 Actief Bereik ({work_s:.1f}–{work_e:.1f}s)"
            fig_nle = _get_cached_nle_timeline(
                track_id=track_id,
                work_s=round(work_s, 2),
                work_e=round(work_e, 2),
                timeline_hash=tl_hash,
                highlight_label=highlight_lbl,
                _timeline=timeline,
                _track=track,
            )
            chart_ver = int(st.session_state.get("_dir_chart_ver") or 0)
            if fig_nle is not None:
                try:
                    chart_ev = st.plotly_chart(
                        fig_nle,
                        use_container_width=True,
                        key=f"export_nle_chart_{chart_ver}",
                        on_select="rerun",
                        selection_mode=("box",),
                        config={"displayModeBar": False},
                    )
                except TypeError:
                    chart_ev = st.plotly_chart(fig_nle, use_container_width=True, config={"displayModeBar": False})

                picked_range = extract_chart_selection_range(chart_ev, track_dur)
                if picked_range is not None:
                    sel_sig = f"{picked_range[0]:.2f}-{picked_range[1]:.2f}"
                    if sel_sig != st.session_state.get("_last_chart_sel_sig"):
                        st.session_state["_last_chart_sel_sig"] = sel_sig
                        st.session_state["dir_audio_track_id"] = track_id
                        st.session_state["dir_audio_start_sec"] = round(picked_range[0], 2)
                        st.session_state["dir_audio_end_sec"] = round(picked_range[1], 2)
                        st.session_state["_dir_autoplay_audio"] = False
                        st.session_state["_dir_chart_ver"] = chart_ver + 1
                        st.rerun()

            current_preview_sig = compute_director_preview_signature(
                timeline=timeline,
                audio_start_sec=work_s,
                audio_end_sec=work_e,
                settings=settings,
                pool_choice=pool_choice,
                exclude_muted=excl_muted,
                allow_cross_scene_stills=allow_cross,
                active_take_key=active_key,
            )
            pv1, pv2 = st.columns([1.8, 2.2])
            if pv1.button("▶ Preview Renderen & Afspelen", type="primary", key="exp_render_preview_btn", use_container_width=True):
                with st.status(
                    f"🎬 MP4-preview renderen voor Take {active_key} ({work_s:.1f}s – {work_e:.1f}s)...",
                    expanded=True,
                ) as render_status:
                    pbar = st.progress(0.0, text="MP4-preview renderen...")
                    out_p = config.CACHE_DIR / build_preview_video_filename(
                        track_id,
                        target_scene_name or pool_choice,
                        tl_hash,
                        take_key=active_key,
                    )
                    render_timeline_preview(
                        tl_state,
                        track,
                        assets_by_id,
                        out_p,
                        start_sec=work_s,
                        end_sec=work_e if is_partial_work else None,
                        progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                    )
                    st.session_state["preview_video_path"] = str(out_p)
                    st.session_state["preview_video_sig"] = current_preview_sig
                    render_status.update(label="✅ MP4-preview gereed!", state="complete")
                st.rerun()

            preview_path = st.session_state.get("preview_video_path")
            has_rendered_video = bool(preview_path and Path(preview_path).exists())
            rendered_sig = str(st.session_state.get("preview_video_sig") or "")
            if has_rendered_video and rendered_sig == current_preview_sig:
                pv2.caption(f"🟢 Preview actueel voor **Take {active_key}** (`{work_s:.1f}s – {work_e:.1f}s`).")
            elif has_rendered_video:
                pv2.caption("⚠️ Tijdlijn gewijzigd sinds laatste preview — klik op **▶ Preview Renderen & Afspelen**.")
            else:
                pv2.caption(f"Klik links om direct een MP4-preview te renderen voor `{work_s:.1f}s – {work_e:.1f}s`.")
            if has_rendered_video:
                st.video(preview_path)

            # Quick bulk per-clip effect assignment on TimelineState segments (visual thumbnail picker)
            st.divider()
            st.markdown("**✨ Gerichte Clip-effecten toepassen (voor Kdenlive MLT & Tijdlijn-state)**")
            if tl_state.segments:
                target_segs = _render_visual_segment_picker(
                    segments=tl_state.segments,
                    assets_by_id=assets_by_id,
                    state_key="exp_bulk_fx_segs",
                    button_label="🖼️ Kies segment(en) op beeld",
                    default_indices=[],
                )
                ef2, ef3, ef4 = st.columns([1.8, 1.2, 0.9])
                fx_keys = list(DIRECTOR_EFFECT_PRESETS.keys())
                chosen_fx_k = ef2.selectbox(
                    "Regie-effect",
                    fx_keys,
                    format_func=lambda k: DIRECTOR_EFFECT_PRESETS[k]["label"],
                    key="exp_bulk_fx_type",
                )
                chosen_fx_int = ef3.slider(
                    "Intensiteit %",
                    10,
                    100,
                    int(round(DIRECTOR_EFFECT_PRESETS[chosen_fx_k]["default_intensity"] * 100)),
                    step=5,
                    key="exp_bulk_fx_int",
                )
                chosen_fx_bs = ef4.checkbox(
                    "Beat-sync",
                    value=bool(DIRECTOR_EFFECT_PRESETS[chosen_fx_k]["default_beat_sync"]),
                    key="exp_bulk_fx_bs",
                )
                bc_add, bc_clr = st.columns([1.6, 1.0])
                if bc_add.button("➕ Effect op gekozen segmenten zetten", key="exp_bulk_fx_apply", disabled=not target_segs):
                    for s_i in target_segs:
                        seg = tl_state.segments[s_i]
                        seg.effects.append(
                            ClipEffect(
                                effect_type=chosen_fx_k,
                                intensity=float(chosen_fx_int) / 100.0,
                                start_offset=0.0,
                                end_offset=None,
                                beat_sync=bool(chosen_fx_bs),
                            )
                        )
                    _sync_timeline_state_to_session(tl_state, timeline, active_key)
                    st.toast(f"✨ {DIRECTOR_EFFECT_PRESETS[chosen_fx_k]['label']} toegevoegd aan {len(target_segs)} segment(en).")
                    st.rerun()
                if bc_clr.button("🧹 Effecten op gekozen segmenten wissen", key="exp_bulk_fx_clear", disabled=not target_segs):
                    for s_i in target_segs:
                        tl_state.segments[s_i].effects = []
                    _sync_timeline_state_to_session(tl_state, timeline, active_key)
                    st.toast("🧹 Clip-effecten gewist op gekozen segmenten.")
                    st.rerun()
    finally:
        if own_conn is not None:
            own_conn.close()
