"""AI Video Vault — Alchemist Montage Studio (Storyboard + Dynamic Music Edit + DaVinci Resolve 4K)."""
from __future__ import annotations

import copy
import hashlib
from html import escape
import json
from pathlib import Path
import re
from typing import Any

try:
    import plotly.graph_objects as go
except ImportError:
    go = None  # type: ignore[assignment]
import streamlit as st

import config
import db
from audio_analyzer import analyze_music_track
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
    render_preview_mute_console,
    render_scene_clip_sorter,
)
from exporters import (
    EXPORT_FORMATS,
    export_fcpxml,
    is_resolve_available,
    push_to_resolve,
)
from ingest import run_full_scan, run_ingest
from hyperframes_bridge import export_hyperframes_project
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
    render_chapter_header,
    render_chapter_strip,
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

STUDIO_PAGES: list[tuple[str, str]] = [
    ("vault", "🎞️ Alle Media (Vault)"),
    ("scene_studio", "🎭 Scène-Studio & Sorter"),
    ("music", "🎵 Muziek & Dynamiek"),
    ("director", "🌀 Alchemist Regisseur"),
    ("export", "🎬 DaVinci & YouTube 4K"),
]
VALID_PAGE_KEYS = {k for k, _ in STUDIO_PAGES}

PREVIEW_RESOLUTIONS: dict[str, tuple[str, tuple[int, int]]] = {
    "640x360": ("640×360 — Snel", (640, 360)),
    "960x540": ("960×540 — Scherp", (960, 540)),
    "1280x720": ("1280×720 — HD", (1280, 720)),
}


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "montage").strip())
    return cleaned.strip("_") or "montage"


def _hex_badge(hex_col: str) -> str:
    col = hex_col if (hex_col and hex_col.startswith("#") and len(hex_col) == 7) else "#5b21b6"
    return f"<span class='color-dot' style='background:{col};' title='{col}'></span>"


def _collect_persistable_settings() -> dict[str, Any]:
    return {
        "active_page": st.session_state.get("active_page", "vault"),
        "active_preset": st.session_state.get("active_preset", "alchemist_auto"),
        "settings_dict": copy.deepcopy(st.session_state.get("settings_dict") or settings_from_preset("alchemist_auto").to_dict()),
        "active_track_id": st.session_state.get("active_track_id"),
        "project_name": st.session_state.get("project_name", "AI_Music_Video_01"),
        "export_format_key": st.session_state.get("export_format_key", "yt_4k_24"),
        "cols_per_row": int(st.session_state.get("cols_per_row", 3)),
        "sort_option": st.session_state.get("sort_option", db.SORT_OPTIONS[0]),
        "active_scene_name": st.session_state.get("active_scene_name", ""),
        "preview_stills_pct": int(st.session_state.get("preview_stills_pct", 0)),
        "preview_max_stills": int(st.session_state.get("preview_max_stills", 0)),
        "preview_clip_sec": float(st.session_state.get("preview_clip_sec", 1.8)),
        "preview_still_sec": float(st.session_state.get("preview_still_sec", 1.8)),
        "preview_still_motion": st.session_state.get("preview_still_motion", "auto"),
        "preview_res_key": st.session_state.get("preview_res_key", "640x360"),
        "board_tile_size": st.session_state.get("board_tile_size", "large"),
        "custom_mcp_dir": st.session_state.get("custom_mcp_dir", ""),
        "tile_size_v2_default": True,
    }


def _persist_now(conn) -> str:
    payload = _collect_persistable_settings()
    stamp = db.save_studio_settings(conn, payload)
    st.session_state["persisted_settings_snapshot"] = copy.deepcopy(payload)
    st.session_state["last_saved_at"] = stamp
    return stamp


def _has_unsaved_settings() -> bool:
    cur = _collect_persistable_settings()
    snap = st.session_state.get("persisted_settings_snapshot")
    if snap is None:
        return False
    return json.dumps(cur, sort_keys=True) != json.dumps(snap, sort_keys=True)


def _init_session_state(conn=None) -> None:
    defaults: dict[str, Any] = {
        "active_page": "vault",
        "active_track_id": None,
        "active_preset": "alchemist_auto",
        "settings_dict": settings_from_preset("alchemist_auto").to_dict(),
        "takes": {},
        "active_take_key": "A",
        "locked_slots": {},
        "preview_video_path": None,
        "storyboard_preview_path": None,
        "scene_preview_path": None,
        "scene_preview_sig": "",
        "master_mp4_path": None,
        "last_fcpxml_path": None,
        "last_hyperframes_dir": None,
        "project_name": "AI_Music_Video_01",
        "export_format_key": "yt_4k_24",
        "cols_per_row": 3,
        "sort_option": db.SORT_OPTIONS[0],
        "active_scene_name": "",
        "active_clip_id": "",
        "show_mini_preview": True,
        "preview_stills_pct": 0,
        "preview_max_stills": 0,
        "preview_clip_sec": 1.8,
        "preview_still_sec": 1.8,
        "preview_still_motion": "auto",
        "preview_res_key": "640x360",
        "board_tile_size": "large",
        "custom_mcp_dir": "",
        "_scan_feedback": None,
        "tile_size_v2_default": True,
        "_last_drag_event_id": "",
        "_last_preview_console_event_id": "",
        "last_saved_at": "",
        "_hydrated": False,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

    if conn is not None and not st.session_state.get("_hydrated"):
        saved = db.load_studio_settings(conn)
        if saved:
            for k in (
                "active_page",
                "active_track_id",
                "active_preset",
                "project_name",
                "export_format_key",
                "cols_per_row",
                "sort_option",
                "active_scene_name",
                "preview_stills_pct",
                "preview_max_stills",
                "preview_clip_sec",
                "preview_still_sec",
                "preview_still_motion",
                "preview_res_key",
                "board_tile_size",
                "custom_mcp_dir",
                "last_saved_at",
            ):
                if k in saved and saved[k] is not None:
                    st.session_state[k] = saved[k]
            if st.session_state.get("active_page") not in VALID_PAGE_KEYS:
                st.session_state["active_page"] = "vault"
            if not saved.get("tile_size_v2_default"):
                # One-time upgrade: older settings files get the new default "Groot" tiles.
                st.session_state["board_tile_size"] = "large"
            if st.session_state.get("board_tile_size") not in ("compact", "normal", "large"):
                st.session_state["board_tile_size"] = "large"
            if st.session_state.get("preview_res_key") not in PREVIEW_RESOLUTIONS:
                st.session_state["preview_res_key"] = "640x360"
            if st.session_state.get("preview_still_motion") != "auto" and st.session_state.get("preview_still_motion") not in STILL_MOTION_PROFILES:
                st.session_state["preview_still_motion"] = "auto"
            if isinstance(saved.get("settings_dict"), dict):
                merged = settings_from_preset(st.session_state.get("active_preset", "alchemist_auto")).to_dict()
                merged.update(saved["settings_dict"])
                st.session_state["settings_dict"] = merged
        st.session_state["persisted_settings_snapshot"] = _collect_persistable_settings()
        st.session_state["_hydrated"] = True


def _plot_music_dynamics(track: dict[str, Any]) -> Any:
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
            )
        )
    if p_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in p_curve],
                y=[p["v"] for p in p_curve],
                name="Percussie / Beats",
                line=dict(color="#22d3ee", width=1.6),
            )
        )
    if h_curve:
        fig.add_trace(
            go.Scatter(
                x=[p["t"] for p in h_curve],
                y=[p["v"] for p in h_curve],
                name="Harmonisch / Sfeer",
                line=dict(color="#f472b6", width=1.6, dash="dot"),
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
            )
        )

    fig.update_xaxes(title_text="Tijd (sec)")
    fig.update_yaxes(title_text="Dynamiek (0–10)", range=[0, 10.8])
    return style_psychedelic_figure(fig, title=f"Muziekdynamiek — {track.get('filename', '')}", height=330)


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


def _sync_local_music_files(conn) -> list[dict[str, Any]]:
    """Return analyzed music tracks safely."""
    return db.list_music_tracks(conn)


def _discover_music_files() -> list[Path]:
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


def _render_scan_feedback_banner(key_prefix: str = "sb") -> None:
    fb = st.session_state.get("_scan_feedback")
    if not isinstance(fb, dict) or not fb.get("message"):
        return
    level = fb.get("level", "success")
    msg = str(fb["message"])
    if level == "warning":
        st.warning(msg)
    elif level == "info":
        st.info(msg)
    else:
        st.success(msg)
    errs = fb.get("errors") or []
    if errs:
        with st.expander(f"Details ({len(errs)} meldingen)", expanded=False):
            for err in errs[:12]:
                st.caption(f"• {err}")
    if st.button("Verberg melding", key=f"{key_prefix}_clear_fb", use_container_width=True):
        st.session_state["_scan_feedback"] = None
        st.rerun()


def _render_ingest_btn() -> None:
    if st.button("📥 Ingest Downloads & 00_inbox", use_container_width=True, help="Verwerk nieuwe AI-video's/stills uit Downloads + 00_inbox en werk catalog.db direct bij."):
        with st.spinner("Downloads & 00_inbox verwerken..."):
            res = run_ingest(notify_mac=False)
        errs = list(res.get("errors") or [])
        msg = (
            f"Ingest klaar: {res['ingested']} nieuw, {res['duplicates']} duplicaten, "
            f"{res['audio_moved']} audio naar 04_audio_stems."
        )
        st.session_state["_scan_feedback"] = {
            "level": "warning" if errs else "success",
            "message": msg,
            "errors": errs,
        }
        st.rerun()


def _render_scanner_controls(conn, all_assets: list[dict[str, Any]], key_prefix: str = "sb") -> None:
    reanalyze_all = st.checkbox(
        "Her-analyseer ook al gescande clips",
        value=False,
        key=f"{key_prefix}_reanalyze_all",
        help="Standaard zoekt Scan Clips nieuwe bestanden en analyseert alleen nog ongescande clips.",
    )
    if st.button(
        "✨ Scan Clips (Nieuwe files + Motion & Kleur)",
        key=f"{key_prefix}_scan_btn",
        use_container_width=True,
        help="Zoek eerst nieuwe clips in Downloads, 00_inbox, Vault-mappen en lokale Kling/Flow MCP exports, en analyseer daarna beweging, kleur en beste in-points.",
    ):
        custom_dir = str(st.session_state.get("custom_mcp_dir") or "").strip()
        custom_dirs = [Path(custom_dir)] if custom_dir else None
        with st.spinner("Nieuwe files & MCP-assets scannen..."):
            scan_res = run_full_scan(
                notify_mac=False,
                include_local_mcp=True,
                custom_mcp_dirs=custom_dirs,
            )
        fresh_assets = db.fetch_assets(conn)
        targets = fresh_assets if reanalyze_all else [a for a in fresh_assets if not a.get("analyzed_at")]
        prog = st.progress(0.0, text="Clips analyseren...")
        done = 0
        scan_errors: list[str] = list(scan_res.get("errors") or [])
        for idx, item in enumerate(targets):
            full_p = config.VAULT_DIR / item["rel_path"]
            if not full_p.exists():
                scan_errors.append(f"Bestand ontbreekt: {item['filename']}")
            else:
                res = analyze_media_asset(full_p, item.get("media_type") or "video")
                if "error" not in res:
                    db.update_asset_analysis(conn, item["file_id"], res)
                    done += 1
                else:
                    scan_errors.append(f"{item['filename']}: {res['error']}")
            prog.progress((idx + 1) / max(1, len(targets)), text=f"{idx + 1}/{max(1, len(targets))}: {item['filename']}")
        db.sync_json_and_sidecar(conn)
        total_new = (
            int(scan_res.get("ingested", 0))
            + int(scan_res.get("discovered", 0))
            + int(scan_res.get("mcp_imported", 0))
        )
        dups = int(scan_res.get("duplicates", 0))
        enriched = int(scan_res.get("prompts_enriched", 0))
        msg = (
            f"Scan klaar: {total_new} nieuw ({scan_res.get('ingested', 0)} ingest, "
            f"{scan_res.get('discovered', 0)} vault, {scan_res.get('mcp_imported', 0)} MCP), "
            f"{dups} duplicaten overgeslagen, {done}/{len(targets)} geanalyseerd"
        )
        if enriched:
            msg += f", {enriched} prompts verrijkt"
        msg += "."
        st.session_state["_scan_feedback"] = {
            "level": "warning" if scan_errors else "success",
            "message": msg,
            "errors": scan_errors,
        }
        st.rerun()

    _render_scan_feedback_banner(key_prefix=key_prefix)

    with st.expander("ℹ️ Wat doet de Motion & Kleur Scanner?", expanded=False):
        st.markdown(
            """
De **Motion & Kleur Scanner** ontdekt nieuwe media-bestanden (Downloads, `00_inbox`, Vault-mappen & MCP exports), voorkomt duplicaten (SHA-256 + MCP source ID) en berekent:
- **⚡ Bewegingsenergie (`Auto E`, 1–10):** meet hoeveel beeldverandering/actie er tussen frames zit — hiermee zet *Alchemist* drukke clips op drops en rustige clips op intro's.
- **🎯 Beste In-Point (`best_in_sec`):** slaat eventuele haperende AI-startframes over en kiest automatisch het mooiste beginmoment.
- **🎨 Dominante Kleur & Helderheid:** berekent de hoofdkleur (`#hex`, zichtbaar als gekleurd bolletje) en lichtsterkte (luma) zodat scènes vloeiend of juist contrastrijk kunnen aansluiten.
- **🖼️ Foto-stills:** analyseert randscherpte en kleurtint als basisscore voor subtiele beweging.
"""
        )


def _render_mcp_sync_panel(conn, key_prefix: str = "sb") -> None:
    with st.expander("☁️ Kling & Google Flow MCP Sync", expanded=False):
        st.caption("Importeert video's, stills én bijbehorende prompts zonder duplicaten (bron-ID + SHA-256 hash).")
        custom_dir = st.text_input(
            "Extra lokale Kling/Flow export-map (optioneel)",
            value=str(st.session_state.get("custom_mcp_dir") or ""),
            placeholder="/Users/.../Downloads/kling_of_flow",
            key=f"{key_prefix}_custom_mcp_dir_inp",
        )
        st.session_state["custom_mcp_dir"] = custom_dir.strip()

        if st.button("☁️ Sync Kling & Flow (Lokaal + Deduplicatie)", key=f"{key_prefix}_mcp_local_sync", use_container_width=True):
            extra_dirs = [Path(custom_dir.strip())] if custom_dir.strip() else None
            with st.spinner("Kling & Google Flow MCP-assets synchroniseren..."):
                res = mcp_importer.scan_local_mcp_sources(
                    conn,
                    vault_dir=config.VAULT_DIR,
                    extra_dirs=extra_dirs,
                    move_inbox=False,
                )
            msg = (
                f"MCP Sync klaar: {res.get('imported', 0)} nieuw geïmporteerd, "
                f"{res.get('duplicates', 0)} duplicaten overgeslagen, "
                f"{res.get('prompts_enriched', 0)} prompts verrijkt."
            )
            st.session_state["_scan_feedback"] = {
                "level": "warning" if res.get("errors") else "success",
                "message": msg,
                "errors": list(res.get("errors") or []),
            }
            st.rerun()

        plat = st.selectbox(
            "Standaard platform bij JSON-import",
            ["auto", "kling", "google_flow"],
            key=f"{key_prefix}_mcp_plat",
        )
        json_up = st.file_uploader("Upload MCP JSON export", type=["json"], key=f"{key_prefix}_mcp_json_up")
        json_raw = st.text_area(
            "Of plak Kling / Google Flow MCP JSON output",
            height=90,
            placeholder='[{"id": "kling_123", "prompt": "cyberpunk neon portrait", "video_url": "https://..."}]',
            key=f"{key_prefix}_mcp_json_txt",
        )
        if st.button("📥 Importeer MCP JSON (Prompts + Media)", key=f"{key_prefix}_mcp_json_import", use_container_width=True):
            raw_text = ""
            if json_up is not None:
                raw_text = json_up.getvalue().decode("utf-8", errors="replace")
            elif json_raw.strip():
                raw_text = json_raw.strip()
            if not raw_text:
                st.warning("Upload eerst een JSON-bestand of plak MCP JSON output.")
            else:
                try:
                    payload = json.loads(raw_text)
                    items = mcp_importer.normalize_mcp_items(
                        payload,
                        default_platform="" if plat == "auto" else plat,
                    )
                    with st.spinner(f"{len(items)} MCP-items downloaden & dedupliceren..."):
                        imp = mcp_importer.import_mcp_assets(conn, items, vault_dir=config.VAULT_DIR)
                    msg = (
                        f"MCP JSON import klaar: {imp['imported']} nieuw, "
                        f"{imp['duplicates']} duplicaten overgeslagen, "
                        f"{imp['prompts_enriched']} prompts verrijkt."
                    )
                    st.session_state["_scan_feedback"] = {
                        "level": "warning" if imp.get("errors") else "success",
                        "message": msg,
                        "errors": list(imp.get("errors") or []),
                    }
                    st.rerun()
                except Exception as exc:
                    st.error(f"Ongeldige MCP JSON: {exc}")


def _render_sidebar(
    conn,
    active_page: str,
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    tracks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], str, int]:
    page_label = dict(STUDIO_PAGES).get(active_page, active_page)
    sort_option = st.session_state.get("sort_option", db.SORT_OPTIONS[0])
    if sort_option not in db.SORT_OPTIONS:
        sort_option = db.SORT_OPTIONS[0]
    cols_per_row = int(st.session_state.get("cols_per_row", 3))
    filtered = db.sort_assets(all_assets, sort_option)

    with st.sidebar:
        st.markdown(
            "<div style='padding:8px 0 6px 0;'>"
            "<span style='font-size:1.38rem;font-weight:700;background:linear-gradient(90deg,#f5d0fe,#67e8f9);"
            "-webkit-background-clip:text;-webkit-text-fill-color:transparent;'>🌀 AI Video Vault</span><br>"
            "<span style='font-size:0.80rem;color:#d4cef2;'>Alchemist Montage & Storyboard Studio</span>"
            "</div>",
            unsafe_allow_html=True,
        )
        st.markdown(
            f"<span class='pill-badge'>Actief tabblad: {page_label}</span>",
            unsafe_allow_html=True,
        )

        n_vids = sum(1 for a in all_assets if a.get("media_type") == "video")
        n_imgs = sum(1 for a in all_assets if a.get("media_type") == "image")
        n_ana = sum(1 for a in all_assets if a.get("analyzed_at"))
        c1, c2, c3 = st.columns(3)
        c1.metric("Video's", n_vids)
        c2.metric("Stills", n_imgs)
        c3.metric("Gescand", f"{n_ana}/{len(all_assets)}")

        dirty = _has_unsaved_settings()
        saved_at = st.session_state.get("last_saved_at") or ""
        if dirty:
            st.markdown(
                "<span class='pill-badge' style='background:rgba(245,158,11,0.22);border-color:#f59e0b;color:#fef3c7;'>"
                "● Niet-opgeslagen wijzigingen</span>",
                unsafe_allow_html=True,
            )
        else:
            lbl_time = f" ({saved_at})" if saved_at else ""
            st.markdown(
                f"<span class='pill-badge pill-cyan'>✅ Instellingen opgeslagen{lbl_time}</span>",
                unsafe_allow_html=True,
            )

        if st.button("💾 Instellingen Opslaan", key="sidebar_save_settings_btn", type="primary" if dirty else "secondary", use_container_width=True):
            stamp = _persist_now(conn)
            st.success(f"Instellingen bewaard om {stamp}!")

        st.divider()

        if active_page == "vault":
            with st.container(border=True):
                st.markdown(render_category_header("sort", "🔀", "Sorteermachine & Filters", "Alleen actief op Alle Media (Vault)"), unsafe_allow_html=True)
                sort_option = st.selectbox("Sorteer op", db.SORT_OPTIONS, index=db.SORT_OPTIONS.index(sort_option))
                st.session_state["sort_option"] = sort_option

                scene_filter_opts = ["Alle", "Niet ingedeeld"] + [s["name"] for s in scenes]
                scene_filter = st.selectbox("Scène / Hoofdstuk", scene_filter_opts)
                media_filter = st.selectbox("Mediatype", ["Alles", "video", "image"])
                min_rating = st.slider("Minimale sterren", 1, 5, 1)
                shot_filter = st.selectbox(
                    "Shot-type",
                    ["Alle", "establishing", "wide", "medium", "close_up", "extreme_close_up", "insert", "pov", "over_shoulder", "unknown"],
                )
                only_incomplete = st.checkbox("Alleen zonder volledige beschrijving", value=False)
                only_storyboarded = st.checkbox("Alleen ingedeelde clips (< 999)", value=False)
                search_query = st.text_input("Zoek op tekst, @tag, scène of sfeer", "")

                filtered = db.filter_assets(
                    all_assets,
                    media_filter=media_filter,
                    min_rating=min_rating,
                    shot_filter=shot_filter,
                    scene_filter=scene_filter,
                    only_incomplete=only_incomplete,
                    only_storyboarded=only_storyboarded,
                    search_query=search_query,
                )
                filtered = db.sort_assets(filtered, sort_option)

            st.subheader("Beeldweergave & Media")
            col_choices = [2, 3, 4]
            if cols_per_row not in col_choices:
                cols_per_row = 3
            cols_per_row = st.radio("Kolommen naast elkaar", col_choices, index=col_choices.index(cols_per_row), horizontal=True)
            st.session_state["cols_per_row"] = cols_per_row

            _render_ingest_btn()
            _render_scanner_controls(conn, all_assets, key_prefix="vault_sb")
            _render_mcp_sync_panel(conn, key_prefix="vault_mcp")
            if st.button("Exporteer selectie voor AI Agent", type="primary", use_container_width=True):
                db.export_agent_manifest(filtered, sort_option, scenes=scenes)
                st.success(f"{len(filtered)} clips + {len(scenes)} scènes geëxporteerd naar _catalog/agent_selection.json")

        elif active_page == "scene_studio":
            with st.container(border=True):
                st.markdown(render_category_header("sort", "🧩", "Scène-Studio Sorter", "Stelt het visuele sleep-bord in"), unsafe_allow_html=True)
                tile_opts = ["compact", "normal", "large"]
                cur_ts = st.session_state.get("board_tile_size", "large")
                if cur_ts not in tile_opts:
                    cur_ts = "large"
                sel_ts = st.radio(
                    "Tegelgrootte Visueel Bord",
                    tile_opts,
                    index=tile_opts.index(cur_ts),
                    format_func=lambda k: {"compact": "Klein", "normal": "Normaal", "large": "Groot"}[k],
                    horizontal=True,
                )
                st.session_state["board_tile_size"] = sel_ts

            if scenes:
                st.caption("Huidige scène-volgorde (1, 2, 3...):")
                act_cnts: dict[str, int] = {}
                mut_cnts: dict[str, int] = {}
                for a in all_assets:
                    lbl = (a.get("scene_label") or "").strip()
                    if a.get("preview_muted"):
                        mut_cnts[lbl] = mut_cnts.get(lbl, 0) + 1
                    else:
                        act_cnts[lbl] = act_cnts.get(lbl, 0) + 1
                for idx, sc in enumerate(scenes, start=1):
                    a_c = act_cnts.get(sc["name"], 0)
                    m_c = mut_cnts.get(sc["name"], 0)
                    m_txt = f", {m_c} 🔇" if m_c else ""
                    st.caption(f"**{idx}.** {sc['name']} ({a_c} actief{m_txt})")

            st.divider()
            _render_ingest_btn()
            _render_scanner_controls(conn, all_assets, key_prefix="sc_sb")
            _render_mcp_sync_panel(conn, key_prefix="sc_mcp")

        elif active_page == "music":
            with st.container(border=True):
                st.markdown(render_category_header("music", "🎵", "Muziek & Scanner", "Actief op Muziek & Dynamiek"), unsafe_allow_html=True)
                if tracks:
                    active_id = st.session_state.get("active_track_id") or tracks[0]["track_id"]
                    cur_trk = next((t for t in tracks if t["track_id"] == active_id), tracks[0])
                    st.markdown(
                        f"**{cur_trk['filename']}**  \n"
                        f"{cur_trk['bpm']:.1f} BPM • {cur_trk['duration_sec']:.1f}s"
                    )
                else:
                    st.caption("Nog geen muziektrack geselecteerd.")
            _render_scanner_controls(conn, all_assets, key_prefix="mus_sb")

        elif active_page == "director":
            with st.container(border=True):
                st.markdown(render_category_header("music", "🌀", "Regisseur Focus", "Actief op Alchemist Regisseur"), unsafe_allow_html=True)
                pr_key = st.session_state.get("active_preset", "alchemist_auto")
                st.markdown(f"**Preset:** {PRESETS.get(pr_key, PRESETS['alchemist_auto'])['label']}")
                s_pct = int((st.session_state.get("settings_dict") or {}).get("stills_ratio_target", 0))
                st.markdown(f"**Stills-Mix:** {'Alleen video clips (0%)' if s_pct <= 0 else f'{s_pct}% gemixt'}")
                if tracks:
                    active_id = st.session_state.get("active_track_id") or tracks[0]["track_id"]
                    cur_trk = next((t for t in tracks if t["track_id"] == active_id), tracks[0])
                    st.caption(f"🎵 Track: {cur_trk['filename']} ({cur_trk['bpm']:.1f} BPM)")
            _render_scanner_controls(conn, all_assets, key_prefix="dir_sb")

        elif active_page == "export":
            with st.container(border=True):
                st.markdown(render_category_header("export", "🎬", "Export Overzicht", "Actief op DaVinci & YouTube 4K"), unsafe_allow_html=True)
                st.markdown(f"**Project:** `{st.session_state.get('project_name', 'AI_Music_Video_01')}`")
                fmt_k = st.session_state.get("export_format_key", "yt_4k_24")
                st.markdown(f"**Formaat:** {EXPORT_FORMATS.get(fmt_k, EXPORT_FORMATS['yt_4k_24'])['label']}")
                takes = st.session_state.get("takes") or {}
                st.markdown(f"**Actieve Take:** Take {st.session_state.get('active_take_key', 'A')}" if takes else "**Nog geen take gegenereerd**")

    return filtered, sort_option, cols_per_row


def _render_scene_toggle_widget(
    conn,
    item: dict[str, Any],
    scenes: list[dict[str, Any]],
    key_prefix: str,
) -> None:
    """Reactive per-media 'Add scene' schuifje: choose existing scene or create & attach a new one."""
    fid = item["file_id"]
    cur_scene = (item.get("scene_label") or "").strip()
    cur_color = item.get("scene_color") or "#8b5cf6"

    c_chip, c_tog = st.columns([1.4, 1.0])
    c_chip.markdown(render_scene_chip(cur_scene, cur_color), unsafe_allow_html=True)
    show_picker = c_tog.toggle("Add scene", value=False, key=f"{key_prefix}_tg_{fid}")

    if show_picker:
        scene_names = [s["name"] for s in scenes]
        sentinel_none = "— Geen scène —"
        sentinel_new = "➕ Nieuwe scène toevoegen..."
        options = [sentinel_none] + scene_names + [sentinel_new]
        cur_idx = options.index(cur_scene) if cur_scene in scene_names else 0

        choice = st.selectbox(
            "Scène kiezen",
            options,
            index=cur_idx,
            key=f"{key_prefix}_sel_{fid}",
            label_visibility="collapsed",
        )
        if choice == sentinel_new:
            n_col1, n_col2 = st.columns([2.2, 1.1])
            new_name = n_col1.text_input(
                "Naam nieuwe scène",
                placeholder="bijv. Scène 2 - Neon Stad",
                key=f"{key_prefix}_new_{fid}",
                label_visibility="collapsed",
            )
            if n_col2.button("Toevoegen", key=f"{key_prefix}_add_{fid}", type="primary", use_container_width=True):
                if new_name.strip():
                    db.assign_asset_scene(conn, fid, new_name.strip())
                    st.rerun()
        else:
            target = "" if choice == sentinel_none else choice
            if target != cur_scene:
                db.assign_asset_scene(conn, fid, target)
                st.rerun()


def _render_scene_manager(conn, all_assets: list[dict[str, Any]], scenes: list[dict[str, Any]]) -> None:
    """High-level scene chapter overview strip + one-click link to visual drag-and-drop board."""
    counts_by_name: dict[str, int] = {}
    for a in all_assets:
        lbl = (a.get("scene_label") or "").strip()
        counts_by_name[lbl] = counts_by_name.get(lbl, 0) + 1

    c_strip, c_btn = st.columns([4.2, 1.4])
    c_strip.markdown(render_chapter_strip(scenes, counts_by_name), unsafe_allow_html=True)
    if c_btn.button("🔀 Scènes & Clips Slepen →", key="goto_scene_studio_btn", use_container_width=True, help="Open het visuele sleep-bord om scènes en clips in volgorde 1, 2, 3... te slepen."):
        st.session_state["active_page"] = "scene_studio"
        st.rerun()


def _render_grid_card(conn, item: dict[str, Any], scenes: list[dict[str, Any]], key_prefix: str = "grid") -> None:
    with st.container(border=True):
        full_path = config.VAULT_DIR / item["rel_path"]
        raw_nr = int(item.get("scene_order") if item.get("scene_order") is not None else 999)
        scene_nr = max(1, min(999, raw_nr))
        badge = f"#{scene_nr} " if scene_nr < 999 else ""
        dot = _hex_badge(item.get("dominant_color") or "")
        auto_e = item.get("auto_motion_energy")
        auto_badge = f"<span class='pill-badge pill-cyan'>⚡ {auto_e:.1f}</span>" if auto_e is not None else ""
        is_still = item.get("media_type") == "image"
        media_badge = (
            "<span class='pill-badge pill-still media-marker-still'>📷 STILL / FOTO</span>"
            if is_still
            else "<span class='pill-badge pill-video media-marker-video'>🎬 VIDEO</span>"
        )

        is_muted = bool(item.get("preview_muted"))
        muted_badge = "<span class='pill-badge pill-muted'>🔇 GEMUTE</span>" if is_muted else ""

        st.markdown(f"<div class='card-title' title='{item['filename']}'>{dot} {badge}{item['filename']}</div>", unsafe_allow_html=True)
        st.markdown(
            f"<div class='card-meta'>{media_badge} {muted_badge} {(item.get('platform') or 'vault').upper()} • {item.get('resolution') or ''} • "
            f"{round(item.get('duration_sec') or 0, 1)}s • {'★' * max(1, min(5, int(item.get('rating') or 3)))} {auto_badge}</div>",
            unsafe_allow_html=True,
        )

        if full_path.exists():
            if item["media_type"] == "video":
                st.video(str(full_path))
            else:
                st.image(str(full_path))
        else:
            st.warning("Bestand niet gevonden op schijf.")

        # Category Zone 1: Scene linking & Mute (Violet)
        st.markdown("<div class='card-zone-label card-zone-sort'>🟣 SCÈNE KOPPELING & PREVIEW MUTE</div>", unsafe_allow_html=True)
        _render_scene_toggle_widget(conn, item, scenes, key_prefix=key_prefix)
        new_mute = st.toggle(
            "🔇 Mute in preview (uitsluiten van scène-previews)",
            value=is_muted,
            key=f"{key_prefix}_mute_{item['file_id']}",
        )
        if new_mute != is_muted:
            db.set_asset_preview_muted(conn, item["file_id"], bool(new_mute))
            st.rerun()

        with st.form(key=f"form_{key_prefix}_{item['file_id']}"):
            # Category Zone 2: Text & AI Prompt (Cyan)
            st.markdown("<div class='card-zone-label card-zone-text'>🟦 TEKST & PROMPT</div>", unsafe_allow_html=True)
            prompt = st.text_area(
                "Beschrijving / Prompt",
                value=item.get("prompt") or "",
                height=82,
                placeholder="Plak hier je Gemini-prompt of scènebeschrijving...",
            )

            # Category Zone 3: Ordering & Camera metadata (Amber)
            st.markdown("<div class='card-zone-label card-zone-meta'>🟠 VOLGORDE & CAMERA</div>", unsafe_allow_html=True)
            r1c1, r1c2 = st.columns([1, 2])
            scene_order = r1c1.number_input("Volgorde # (binnen scène)", min_value=1, max_value=999, value=scene_nr, step=1)
            shot_options = ["unknown", "establishing", "wide", "medium", "close_up", "extreme_close_up", "insert", "pov", "over_shoulder"]
            cur_shot = item.get("shot_type") if item.get("shot_type") in shot_options else "unknown"
            shot_type = r1c2.selectbox("Shot-type", shot_options, index=shot_options.index(cur_shot))

            cam_options = ["unknown", "tracking_shot", "tracking", "push_in", "pull_out", "pan_left", "pan_right", "tilt", "zoom_in", "zoom_out", "handheld", "static", "closeup", "fpv", "drone"]
            cur_cam = item.get("camera_move") if item.get("camera_move") in cam_options else "unknown"
            cam_move = st.selectbox("Camerabeweging", cam_options, index=cam_options.index(cur_cam))

            still_preset_val = item.get("still_motion_preset") or "auto"
            if item["media_type"] == "image":
                still_keys = ["auto"] + list(STILL_MOTION_PROFILES.keys())
                cur_sp = still_preset_val if still_preset_val in still_keys else "auto"
                still_preset_val = st.selectbox(
                    "📷 Foto-beweging (alleen voor deze still)",
                    still_keys,
                    index=still_keys.index(cur_sp),
                    format_func=lambda k: "✨ Auto (Regisseur kiest)" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                )

            with st.expander("Meer details (Sterren, Energie, Sfeer, Tags)"):
                e1, e2 = st.columns(2)
                cur_rat = max(1, min(5, int(item.get("rating") or 3)))
                cur_eng = max(1, min(10, int(item.get("motion_energy") or 5)))
                rating = e1.slider("Sterren", 1, 5, cur_rat)
                energy = e2.slider("Energie (1-10)", 1, 10, cur_eng)
                mood = st.text_input("Sfeer / Licht", value=item.get("mood") or "", placeholder="bijv. mistig_regen_70s")
                tags = st.text_input("Tags / Personages", value=item.get("tags") or "")

            b1, b2 = st.columns([3, 1])
            save_clicked = b1.form_submit_button("Opslaan", type="primary", use_container_width=True)
            delete_clicked = b2.form_submit_button("Wis", use_container_width=True)

            if save_clicked:
                conn.execute(
                    """
                    UPDATE media_assets
                    SET prompt = ?, scene_order = ?, shot_type = ?, camera_move = ?,
                        rating = ?, motion_energy = ?, mood = ?, tags = ?, still_motion_preset = ?
                    WHERE file_id = ?
                    """,
                    (prompt, scene_order, shot_type, cam_move, rating, energy, mood, tags, still_preset_val, item["file_id"]),
                )
                conn.commit()
                db.sync_json_and_sidecar(conn, item["file_id"], prompt, item["rel_path"])
                st.rerun()

            if delete_clicked:
                if full_path.exists():
                    full_path.unlink()
                sidecar = full_path.with_suffix(".txt")
                if sidecar.exists():
                    sidecar.unlink()
                conn.execute("DELETE FROM media_assets WHERE file_id = ?", (item["file_id"],))
                conn.commit()
                db.sync_json_and_sidecar(conn)
                st.rerun()


def _render_tab_storyboard(
    conn,
    filtered: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    sort_option: str,
    cols_per_row: int,
) -> None:
    total_dur = sum((c.get("duration_sec") or 0.0) for c in filtered if c.get("media_type") == "video")
    st.markdown(
        f"**{len(filtered)}** van **{len(all_assets)}** items getoond  •  "
        f"Totale videoduur selectie: **{round(total_dur, 1)}s**  •  "
        f"Sortering: *{sort_option}*"
    )

    _render_scene_manager(conn, all_assets, scenes)

    view_mode = st.radio(
        "Weergavemodus",
        ["🎞️ Storyboard Raster", "⚡ Snelle Sorteer-Reel & Preview"],
        horizontal=True,
        label_visibility="collapsed",
    )

    if view_mode == "⚡ Snelle Sorteer-Reel & Preview":
        with st.container(border=True):
            st.markdown(
                render_category_header(
                    "preview",
                    "🎬",
                    "Snelle Preview & Stills-Mix",
                    "Uitgangspunt = alléén videoclips (0%). Schuif om foto-stills in te mengen (100% = gelijkwaardig aan films).",
                ),
                unsafe_allow_html=True,
            )
            p_c1, p_c2 = st.columns([1.4, 2.6])
            clip_preview_sec = p_c1.slider("Preview-duur per clip (sec)", 0.8, 4.0, 1.8, 0.2)
            stills_pct = p_c2.slider(
                "📷 Stills / Foto's inmengen in Preview (0% = Alleen video's → 100% = Gelijkwaardig aan video's)",
                0,
                100,
                int(st.session_state.get("preview_stills_pct", 0)),
                key="sb_preview_stills_pct",
            )
            st.session_state["preview_stills_pct"] = stills_pct

            preview_src = (
                db.order_assets_by_scene_sorter(filtered, scenes, include_unassigned=True, exclude_muted=False)
                if sort_option == db.SORT_OPTIONS[0]
                else filtered
            )
            muted_cnt = sum(1 for a in preview_src if a.get("preview_muted"))
            preview_pool = select_assets_for_preview(preview_src, stills_pct, exclude_muted=True)
            n_pv = sum(1 for a in preview_pool if a.get("media_type") != "image")
            n_pi = sum(1 for a in preview_pool if a.get("media_type") == "image")
            b_r1, b_r2, b_r3 = st.columns([1.6, 1.8, 2.2])
            m_info = f" • 🔇 {muted_cnt} gemute" if muted_cnt else ""
            b_r1.caption(f"Preview-pool: **🎬 {n_pv} video's + 📷 {n_pi} stills{m_info}**")
            if b_r2.button("🔢 Her-nummer Selectie (1, 2, 3...)", use_container_width=True):
                db.update_asset_order_batch(conn, [a["file_id"] for a in filtered])
                st.toast("Volgorde netjes genummerd: 1, 2, 3...")
                st.rerun()
            if b_r3.button("▶ Preview Storyboard Volgorde", type="primary", use_container_width=True):
                if not preview_pool:
                    st.warning("Geen actieve video's in selectie (unmute clips of zet 'Stills inmengen' > 0%).")
                else:
                    sb_sig = hashlib.sha1(
                        (f"{clip_preview_sec:.2f}|{stills_pct}|" + ",".join(a["file_id"] for a in preview_pool[:36])).encode("utf-8")
                    ).hexdigest()[:12]
                    out_p = config.CACHE_DIR / f"storyboard_preview_{sb_sig}.mp4"
                    _cleanup_old_previews("storyboard_preview", out_p.name)
                    pbar = st.progress(0.0, text="Storyboard preview renderen...")
                    render_storyboard_preview(
                        preview_pool[:36],
                        out_p,
                        clip_sec=clip_preview_sec,
                        exclude_muted=True,
                        progress_cb=lambda f, msg: pbar.progress(min(1.0, max(0.0, f)), text=msg),
                    )
                    st.session_state["storyboard_preview_path"] = str(out_p)
                    st.rerun()

        if st.session_state.get("storyboard_preview_path") and Path(st.session_state["storyboard_preview_path"]).exists():
            st.video(st.session_state["storyboard_preview_path"])

        st.caption("Gebruik ↑ / ↓ om direct de clip-volgorde te schuiven, pas het nummer (1, 2, 3...) aan of sleep alles overzichtelijk in Scène-Studio.")
        for idx, item in enumerate(filtered):
            with st.container(border=True):
                r1, r2, r3, r4, r5, r6 = st.columns([0.8, 2.4, 1.3, 1.7, 0.55, 0.55])
                raw_nr = int(item.get("scene_order") if item.get("scene_order") is not None else 999)
                scene_nr = max(1, min(999, raw_nr))
                r1.markdown(f"**#{scene_nr}**  \n{'📷 Still' if item['media_type']=='image' else '🎞️ Video'}")
                dot = _hex_badge(item.get("dominant_color") or "")
                auto_e = item.get("auto_motion_energy")
                e_txt = f"Auto E:{auto_e:.1f}" if auto_e is not None else f"E:{item.get('motion_energy',5)}"
                r2.markdown(
                    f"{dot} **{item['filename']}**  \n"
                    f"<span style='font-size:0.78rem;color:#d4cef2;'>{e_txt} • ★{item.get('rating',3)}</span>",
                    unsafe_allow_html=True,
                )
                new_ord = r3.number_input("Nr.", 1, 999, scene_nr, step=1, key=f"reel_ord_{item['file_id']}", label_visibility="collapsed")
                if new_ord != scene_nr:
                    conn.execute("UPDATE media_assets SET scene_order = ? WHERE file_id = ?", (int(new_ord), item["file_id"]))
                    conn.commit()
                    db.sync_json_and_sidecar(conn)
                    st.rerun()

                if item["media_type"] == "image":
                    keys = ["auto"] + list(STILL_MOTION_PROFILES.keys())
                    cur_p = item.get("still_motion_preset") or "auto"
                    if cur_p not in keys:
                        cur_p = "auto"
                    sel_p = r4.selectbox(
                        "Still Beweging",
                        keys,
                        index=keys.index(cur_p),
                        format_func=lambda k: "✨ Auto" if k == "auto" else STILL_MOTION_PROFILES[k]["label"],
                        key=f"reel_still_{item['file_id']}",
                        label_visibility="collapsed",
                    )
                    if sel_p != cur_p:
                        conn.execute("UPDATE media_assets SET still_motion_preset = ? WHERE file_id = ?", (sel_p, item["file_id"]))
                        conn.commit()
                else:
                    r4.caption(f"{item.get('camera_move','unknown')} • {round(item.get('duration_sec') or 0, 1)}s")

                if r5.button("↑", key=f"up_{item['file_id']}", disabled=(idx == 0)):
                    ordered = [x["file_id"] for x in filtered]
                    ordered[idx - 1], ordered[idx] = ordered[idx], ordered[idx - 1]
                    db.update_asset_order_batch(conn, ordered)
                    st.rerun()
                if r6.button("↓", key=f"dn_{item['file_id']}", disabled=(idx == len(filtered) - 1)):
                    ordered = [x["file_id"] for x in filtered]
                    ordered[idx + 1], ordered[idx] = ordered[idx], ordered[idx + 1]
                    db.update_asset_order_batch(conn, ordered)
                    st.rerun()

                _render_scene_toggle_widget(conn, item, scenes, key_prefix="reel")
        return

    # --- STORYBOARD GRID: Chapter-grouped when sorted by Scène-volgorde (default), flat otherwise ---
    if sort_option == db.SORT_OPTIONS[0] and scenes:
        grouped: dict[str, list[dict[str, Any]]] = {s["name"]: [] for s in scenes}
        unassigned: list[dict[str, Any]] = []
        for item in filtered:
            lbl = (item.get("scene_label") or "").strip()
            if lbl in grouped:
                grouped[lbl].append(item)
            else:
                unassigned.append(item)

        for ch_idx, sc in enumerate(scenes, start=1):
            items_in_sc = grouped.get(sc["name"], [])
            if not items_in_sc:
                continue
            ch_dur = sum(float(x.get("duration_sec") or 0.0) for x in items_in_sc if x.get("media_type") == "video")
            st.markdown(
                render_chapter_header(ch_idx, sc["name"], sc.get("color") or "#8b5cf6", len(items_in_sc), ch_dur),
                unsafe_allow_html=True,
            )
            cols = st.columns(cols_per_row)
            for idx, item in enumerate(items_in_sc):
                with cols[idx % cols_per_row]:
                    _render_grid_card(conn, item, scenes)

        if unassigned:
            u_dur = sum(float(x.get("duration_sec") or 0.0) for x in unassigned if x.get("media_type") == "video")
            st.markdown(
                render_chapter_header(None, "Overig / Nog niet ingedeeld", "#64748b", len(unassigned), u_dur),
                unsafe_allow_html=True,
            )
            cols = st.columns(cols_per_row)
            for idx, item in enumerate(unassigned):
                with cols[idx % cols_per_row]:
                    _render_grid_card(conn, item, scenes)
    else:
        cols = st.columns(cols_per_row)
        for idx, item in enumerate(filtered):
            with cols[idx % cols_per_row]:
                _render_grid_card(conn, item, scenes)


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
        tile = {
            "file_id": a["file_id"],
            "filename": a.get("filename") or a["file_id"],
            "media_type": a.get("media_type") or "video",
            "duration_sec": float(a.get("duration_sec") or 0.0),
            "dominant_color": a.get("dominant_color") or "",
            "prompt": (a.get("prompt") or "")[:140],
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


def _cleanup_old_previews(prefix: str, keep_filename: str) -> None:
    """Remove stale preview MP4 caches when order or mute state changes."""
    for p in config.CACHE_DIR.glob(f"{prefix}*.mp4"):
        if p.name != keep_filename:
            try:
                p.unlink()
            except OSError:
                pass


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

    top_scope_opts, top_scope_map, _ = _build_scope_options(active_sc)
    peek_force = bool(st.session_state.get("_force_preview_active_scene", False))
    top_scope = (
        top_scope_opts[0]
        if (peek_force or st.session_state.get("sc_preview_scope") not in top_scope_opts)
        else st.session_state["sc_preview_scope"]
    )
    top_mode_k, top_scope_sc = top_scope_map[top_scope]
    top_raw = db.order_assets_by_scene_sorter(
        all_assets,
        scenes,
        scope_scene=top_scope_sc if top_mode_k == "single_scene" else None,
        include_unassigned=(top_mode_k == "all_media"),
        exclude_muted=False,
    )
    top_avail_stills = sum(1 for a in top_raw if a.get("media_type") == "image" and not a.get("preview_muted"))
    top_max_s = max(
        0,
        min(
            top_avail_stills,
            int(st.session_state.get("sc_preview_max_stills_slider", st.session_state.get("preview_max_stills", 0))),
        ),
    )
    top_pool = select_assets_for_preview(top_raw, exclude_muted=True, max_stills=top_max_s)
    top_muted_cnt = sum(1 for a in top_raw if a.get("preview_muted"))
    top_csec = float(st.session_state.get("sc_preview_clip_sec", st.session_state.get("preview_clip_sec", 1.8)))
    top_ssec = float(st.session_state.get("sc_preview_still_sec", st.session_state.get("preview_still_sec", 1.8)))
    top_est_sec = round(
        sum(
            (
                top_ssec
                if a.get("media_type") == "image"
                else (
                    min(top_csec, max(0.5, float(a.get("duration_sec") or 0.0)))
                    if float(a.get("duration_sec") or 0.0) > 0.0
                    else top_csec
                )
            )
            for a in top_pool[:48]
        ),
        1,
    )

    st.markdown(
        render_studio_pipeline_bar(
            scene_count=len(scenes),
            total_clips=len(all_assets),
            active_scene_label=active_sc or top_scope,
            active_preview_clips=len(top_pool[:48]),
            muted_preview_clips=top_muted_cnt,
            est_sec=top_est_sec,
        ),
        unsafe_allow_html=True,
    )

    asset_by_id: dict[str, dict[str, Any]] = {a["file_id"]: a for a in all_assets}
    color_by_name: dict[str, str] = {s["name"]: (s.get("color") or "#22d3ee") for s in scenes}
    nav_pool = top_raw if top_raw else all_assets
    nav_ids = [a["file_id"] for a in nav_pool]
    active_fid = str(st.session_state.get("active_clip_id") or "").strip()
    if active_fid not in asset_by_id and nav_ids:
        active_fid = nav_ids[0]
        st.session_state["active_clip_id"] = active_fid
    active_clip = asset_by_id.get(active_fid) if active_fid else None

    if active_clip:
        with st.container(border=True):
            act_slot = (nav_ids.index(active_fid) + 1) if active_fid in nav_ids else None
            act_sc_col = color_by_name.get(active_clip.get("scene_label") or "", "#22d3ee")
            st.markdown(
                render_active_clip_header(active_clip, slot_idx=act_slot, scene_color=act_sc_col),
                unsafe_allow_html=True,
            )
            fc_media, fc_ctrl = st.columns([1.15, 1.85])
            act_abs_path = config.VAULT_DIR / str(active_clip.get("rel_path") or "")
            act_mt = str(active_clip.get("media_type") or "video")
            if act_abs_path.exists():
                if act_mt == "image":
                    fc_media.image(str(act_abs_path), use_container_width=True)
                else:
                    fc_media.video(str(act_abs_path))
            else:
                fc_media.caption(f"Bestand ontbreekt op schijf: {active_clip.get('rel_path')}")

            with fc_ctrl:
                b_prev, b_next, b_mute, b_dock = st.columns([0.85, 0.95, 1.05, 1.35])
                if b_prev.button("◀ Vorige", key="sc_focus_prev", use_container_width=True, disabled=(len(nav_ids) < 2)):
                    cur_i = nav_ids.index(active_fid) if active_fid in nav_ids else 0
                    st.session_state["active_clip_id"] = nav_ids[(cur_i - 1) % len(nav_ids)]
                    st.session_state["show_mini_preview"] = True
                    st.rerun()
                if b_next.button("Volgende ▶", key="sc_focus_next", use_container_width=True, disabled=(len(nav_ids) < 2)):
                    cur_i = nav_ids.index(active_fid) if active_fid in nav_ids else 0
                    st.session_state["active_clip_id"] = nav_ids[(cur_i + 1) % len(nav_ids)]
                    st.session_state["show_mini_preview"] = True
                    st.rerun()
                is_act_muted = bool(active_clip.get("preview_muted"))
                mute_lbl = "🔊 Unmute" if is_act_muted else "🔇 Mute"
                if b_mute.button(mute_lbl, key="sc_focus_mute", use_container_width=True):
                    db.set_asset_preview_muted(conn, active_fid, not is_act_muted)
                    st.session_state["scene_preview_path"] = None
                    st.session_state["scene_preview_sig"] = ""
                    st.rerun()
                dock_open = bool(st.session_state.get("show_mini_preview", True))
                dock_lbl = "✕ Mini-Preview uit" if dock_open else "👁️ Mini-Preview aan"
                if b_dock.button(dock_lbl, key="sc_focus_dock_toggle", use_container_width=True):
                    st.session_state["show_mini_preview"] = not dock_open
                    st.rerun()

                act_prompt_val = st.text_area(
                    "Clip Prompt / AI-beschrijving",
                    value=str(active_clip.get("prompt") or ""),
                    height=78,
                    key=f"sc_focus_prompt_{active_fid}",
                    placeholder="Geen prompt gevonden voor deze clip...",
                )
                if st.button("💾 Prompt opslaan", key=f"sc_focus_save_prompt_{active_fid}", use_container_width=False):
                    conn.execute(
                        "UPDATE media_assets SET prompt = ? WHERE file_id = ?",
                        (act_prompt_val.strip(), active_fid),
                    )
                    conn.commit()
                    db.sync_json_and_sidecar(conn, active_fid, act_prompt_val.strip(), str(active_clip.get("rel_path") or ""))
                    st.toast("💾 Prompt opgeslagen!")
                    st.rerun()

    # --- ZONE 1 (01 · SORT): SORTEREN, SCÈNE SELECTIE, BENAMING & BESCHRIJVING ---
    with st.container(border=True):
        st.markdown(
            render_zone_header(
                "01 · SORT",
                "sort",
                "Scène- & Clip-Sorteerder",
                "Klik een clip voor directe mini-preview, selecteer de actieve scène, hernoem direct met ✏️ en sleep scènes (⋮⋮) & clips in exacte volgorde.",
                right_badge=f"{len(scenes)} SCÈNES · {len(all_assets)} CLIPS",
            ),
            unsafe_allow_html=True,
        )

        s_ctrl1, s_ctrl2 = st.columns([1.4, 2.6])
        tile_opts = ["compact", "normal", "large"]
        cur_ts = st.session_state.get("board_tile_size", "large")
        if cur_ts not in tile_opts:
            cur_ts = "large"
        sel_ts = s_ctrl1.radio(
            "Tegelgrootte in SORT",
            tile_opts,
            index=tile_opts.index(cur_ts),
            format_func=lambda k: {"compact": "Klein", "normal": "Normaal", "large": "Groot"}[k],
            horizontal=True,
            key="sc_main_tile_size_radio",
        )
        if sel_ts != cur_ts:
            st.session_state["board_tile_size"] = sel_ts
            st.rerun()

        with s_ctrl2.expander("➕ Nieuwe Scène Aanmaken", expanded=(len(scenes) == 0)):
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
                        st.toast(f"➕ Scène '{clean_new}' toegevoegd & actief gezet voor PREVIEW!")
                        st.rerun()

        scenes_payload, clips_by_scene = _build_board_payload(all_assets, scenes)
        thumb_by_id: dict[str, str] = {
            c["file_id"]: str(c.get("thumb") or "")
            for lst in clips_by_scene.values()
            for c in lst
        }

        active_clip_preview: dict[str, Any] | None = None
        if active_clip and st.session_state.get("show_mini_preview", True):
            act_abs_p = config.VAULT_DIR / str(active_clip.get("rel_path") or "")
            act_media_t = str(active_clip.get("media_type") or "video")
            mini_b64 = (
                get_or_create_mini_preview_b64(
                    act_abs_p,
                    act_media_t,
                    active_clip["file_id"],
                    max_sec=4.0,
                    width=384,
                )
                if act_abs_p.exists()
                else ""
            )
            active_clip_preview = {
                "file_id": active_clip["file_id"],
                "filename": active_clip.get("filename") or active_clip["file_id"],
                "media_type": act_media_t,
                "video_b64": mini_b64 if act_media_t != "image" and mini_b64.startswith("data:video/") else "",
                "image_b64": mini_b64 if act_media_t == "image" and mini_b64 else "",
                "thumb": thumb_by_id.get(active_clip["file_id"], ""),
                "duration_sec": float(active_clip.get("duration_sec") or 0.0),
                "resolution": str(active_clip.get("resolution") or ""),
                "platform": str(active_clip.get("platform") or "vault"),
                "scene_label": str(active_clip.get("scene_label") or ""),
                "prompt": str(active_clip.get("prompt") or ""),
            }

        board_ev = render_drag_board(
            scenes_payload,
            clips_by_scene,
            tile_size=st.session_state.get("board_tile_size", "large"),
            key="scene_studio_drag_board",
            active_scene_name=active_sc,
            active_file_id=active_fid,
            active_clip_preview=active_clip_preview,
        )
        if board_ev and board_ev.get("event_id") and board_ev.get("event_id") != st.session_state.get("_last_drag_event_id"):
            st.session_state["_last_drag_event_id"] = board_ev["event_id"]
            act = board_ev.get("action")
            ev_scene = (board_ev.get("active_scene_name") or "").strip()
            ev_clip_id = (board_ev.get("active_file_id") or board_ev.get("file_id") or "").strip()
            if act == "board_reorder":
                db.apply_board_layout(
                    conn,
                    list(board_ev.get("scene_order") or []),
                    dict(board_ev.get("clips_by_scene") or {}),
                    muted_ids=board_ev.get("muted_ids"),
                )
                if ev_scene and ev_scene in scene_names:
                    st.session_state["active_scene_name"] = ev_scene
                if ev_clip_id and ev_clip_id in asset_by_id:
                    st.session_state["active_clip_id"] = ev_clip_id
                st.session_state["_force_preview_active_scene"] = True
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.toast("✅ SORT-volgorde & mute-status opgeslagen — PREVIEW is direct gesynchroniseerd.")
                st.rerun()
            elif act == "select_clip":
                if ev_clip_id and ev_clip_id in asset_by_id:
                    st.session_state["active_clip_id"] = ev_clip_id
                    st.session_state["show_mini_preview"] = True
                ev_sc2 = (board_ev.get("scene_name") or ev_scene).strip()
                if ev_sc2 and ev_sc2 in scene_names:
                    st.session_state["active_scene_name"] = ev_sc2
                st.rerun()
            elif act == "close_clip_preview":
                st.session_state["show_mini_preview"] = False
                st.rerun()
            elif act == "toggle_clip_mute":
                fid = (board_ev.get("file_id") or "").strip()
                muted_flag = bool(board_ev.get("muted"))
                if fid:
                    db.set_asset_preview_muted(conn, fid, muted_flag)
                if ev_scene and ev_scene in scene_names:
                    st.session_state["active_scene_name"] = ev_scene
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.toast(
                    "🔇 Clip gemute — wordt zonder lege ruimte overgeslagen in PREVIEW"
                    if muted_flag
                    else "🔊 Clip weer actief in PREVIEW"
                )
                st.rerun()
            elif act == "select_scene":
                if ev_scene and ev_scene in scene_names:
                    st.session_state["active_scene_name"] = ev_scene
                    st.session_state["_force_preview_active_scene"] = True
                    st.session_state["scene_preview_path"] = None
                    st.session_state["scene_preview_sig"] = ""
                    st.rerun()
            elif act == "save_scene_meta" and board_ev.get("scene_id"):
                final_name = (board_ev.get("name") or "").strip()
                db.update_scene_details(
                    conn,
                    board_ev["scene_id"],
                    name=final_name or None,
                    color=board_ev.get("color"),
                    notes=board_ev.get("notes") or "",
                    mood_tags=board_ev.get("mood_tags") or "",
                    target_energy=int(board_ev.get("target_energy") or 5),
                )
                if final_name:
                    st.session_state["active_scene_name"] = final_name
                    st.session_state["_force_preview_active_scene"] = True
                st.toast(f"✅ Scène '{final_name}' opgeslagen!")
                st.rerun()

    # --- VISUELE SCHEIDINGSBRUG TUSSEN SORT EN PREVIEW ---
    st.markdown(
        render_sort_preview_bridge(
            active_scene_label=active_sc or top_scope,
            active_count=len(top_pool[:48]),
            muted_count=top_muted_cnt,
        ),
        unsafe_allow_html=True,
    )

    # --- ZONE 2 (02 · PREVIEW): PRE-RENDER INSTELLINGEN, LED MUTE CONSOLE & MONITOR ---
    with st.container(border=True):
        active_sc = st.session_state.get("active_scene_name") or ""
        scope_opts, scope_map, active_rank = _build_scope_options(active_sc)
        st.markdown(
            render_zone_header(
                "02 · PREVIEW",
                "preview",
                "Preview Module — Instellingen, Mute Console & Monitor",
                "Alles uit SORT staat direct klaar op exacte volgorde. Stel eerst aantal stills & duur in, toggle clips met de LED-knoppen en render zonder lege gaten.",
                right_badge=(f"✨ {active_rank}. {active_sc}" if active_rank else "ALLE SCÈNES"),
            ),
            unsafe_allow_html=True,
        )

        # Must be set BEFORE the selectbox widget is created (Streamlit widget-key rule).
        force_active = bool(st.session_state.pop("_force_preview_active_scene", False))
        if force_active or st.session_state.get("sc_preview_scope") not in scope_opts:
            st.session_state["sc_preview_scope"] = scope_opts[0]

        st.markdown(
            "<div class='preview-settings-label'>A · RENDER-INSTELLINGEN (STEL IN VOOR HET RENDEREN)</div>",
            unsafe_allow_html=True,
        )
        pr1, pr2, pr3, pr4 = st.columns([1.8, 1.3, 1.0, 1.0])
        chosen_scope = pr1.selectbox(
            "Preview Bereik (✨ = actieve scène uit de sorteerder)",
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
            pr2.caption("📷 **Aantal stills:** 0 beschikbaar (voeg stills toe of unmute een still)")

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

        def _eff_dur(a: dict[str, Any]) -> float:
            if a.get("media_type") == "image":
                return still_sec
            tot = float(a.get("duration_sec") or 0.0)
            return min(clip_sec, max(0.5, tot)) if tot > 0.0 else clip_sec

        preview_pool = select_assets_for_preview(
            raw_ordered,
            exclude_muted=True,
            max_stills=chosen_max_stills,
        )
        included_ids = {a["file_id"] for a in preview_pool}
        render_slot_map = {a["file_id"]: idx for idx, a in enumerate(preview_pool[:48], start=1)}
        muted_fids = [a["file_id"] for a in raw_ordered if a.get("preview_muted")]
        sc_pv_v = sum(1 for a in preview_pool[:48] if a.get("media_type") != "image")
        sc_pv_i = sum(1 for a in preview_pool[:48] if a.get("media_type") == "image")
        est_sec = round(sum(_eff_dur(a) for a in preview_pool[:48]), 1)

        st.markdown(
            "<div class='preview-settings-label'>B · CLIP MUTE CONSOLE — TOGGLE MET LED'S (GEMUTE CLIPS WORDEN ZONDER LEGE RUIMTE OVERGESLAGEN)</div>",
            unsafe_allow_html=True,
        )
        console_clips: list[dict[str, Any]] = []
        for idx_c, a in enumerate(raw_ordered, start=1):
            fid = a["file_id"]
            lbl = (a.get("scene_label") or "").strip()
            is_muted = bool(a.get("preview_muted"))
            is_inc = fid in included_ids
            reason = "muted" if is_muted else ("" if is_inc else "stills_limit")
            console_clips.append(
                {
                    "file_id": fid,
                    "filename": a.get("filename") or fid,
                    "media_type": a.get("media_type") or "video",
                    "duration_sec": float(a.get("duration_sec") or 0.0),
                    "effective_sec": round(_eff_dur(a), 1),
                    "scene_label": lbl,
                    "scene_color": color_by_name.get(lbl, "#64748b"),
                    "thumb": thumb_by_id.get(fid, ""),
                    "preview_muted": is_muted,
                    "included_in_render": is_inc,
                    "render_slot": render_slot_map.get(fid),
                    "sort_index": idx_c,
                    "excluded_reason": reason,
                }
            )
        scope_color = color_by_name.get(scope_sc_name or "", "#22d3ee") if mode_k == "single_scene" else "#22d3ee"
        console_ev = render_preview_mute_console(
            console_clips,
            scope_title=chosen_scope,
            scope_color=scope_color,
            clip_sec=clip_sec,
            still_sec=still_sec,
            key="scene_preview_mute_console",
            active_file_id=active_fid,
        )
        if (
            console_ev
            and console_ev.get("event_id")
            and console_ev.get("event_id") != st.session_state.get("_last_preview_console_event_id")
        ):
            st.session_state["_last_preview_console_event_id"] = console_ev["event_id"]
            c_act = console_ev.get("action")
            if c_act == "select_clip":
                fid = (console_ev.get("file_id") or "").strip()
                if fid and fid in asset_by_id:
                    st.session_state["active_clip_id"] = fid
                    st.session_state["show_mini_preview"] = True
                sc_ev = (console_ev.get("scene_name") or console_ev.get("active_scene_name") or "").strip()
                if sc_ev and sc_ev in scene_names:
                    st.session_state["active_scene_name"] = sc_ev
                st.rerun()
            elif c_act == "preview_mute_toggle":
                fid = (console_ev.get("file_id") or "").strip()
                m_flag = bool(console_ev.get("muted"))
                if fid:
                    db.set_asset_preview_muted(conn, fid, m_flag)
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.toast(
                    "🔇 Clip gemute — wordt overgeslagen zonder lege ruimte"
                    if m_flag
                    else "🔊 Clip weer actief in render"
                )
                st.rerun()
            elif c_act == "preview_mute_batch":
                to_mute = [str(x) for x in (console_ev.get("mute_ids") or []) if x]
                to_unmute = [str(x) for x in (console_ev.get("unmute_ids") or []) if x]
                if to_mute:
                    db.set_assets_preview_muted_batch(conn, to_mute, True)
                if to_unmute:
                    db.set_assets_preview_muted_batch(conn, to_unmute, False)
                st.session_state["scene_preview_path"] = None
                st.session_state["scene_preview_sig"] = ""
                st.toast(f"🎛️ Console bijgewerkt: {len(to_unmute)} aan • {len(to_mute)} gemute")
                st.rerun()
            elif c_act == "preview_solo_clip":
                fid = (console_ev.get("file_id") or "").strip()
                scope_ids = [a["file_id"] for a in raw_ordered]
                active_now = [a["file_id"] for a in raw_ordered if not a.get("preview_muted")]
                if fid and fid in scope_ids:
                    if active_now == [fid]:
                        db.set_assets_preview_muted_batch(conn, scope_ids, False)
                        st.toast("🔊 Solo opgeheven — alle clips in bereik weer actief")
                    else:
                        others = [x for x in scope_ids if x != fid]
                        if others:
                            db.set_assets_preview_muted_batch(conn, others, True)
                        db.set_asset_preview_muted(conn, fid, False)
                        st.toast("🎧 Solo actief op 1 clip (overige clips tijdelijk gemute)")
                    st.session_state["scene_preview_path"] = None
                    st.session_state["scene_preview_sig"] = ""
                    st.rerun()

        st.caption(
            f"**Afspeelvolgorde zonder lege gaten (1 → 2 → 3...):** 🎬 {sc_pv_v} video's • 📷 {sc_pv_i} stills • "
            f"🔇 {len(muted_fids)} gemute overgeslagen • ~{est_sec:.1f}s totale preview"
        )
        st.markdown(_render_preview_queue_html(preview_pool[:48], scenes), unsafe_allow_html=True)

        st.markdown(
            "<div class='preview-settings-label'>C · PREVIEW MONITOR &amp; RENDER</div>",
            unsafe_allow_html=True,
        )
        sig_str = (
            f"{chosen_scope}|{clip_sec:.2f}|{still_sec:.2f}|{chosen_max_stills}|{still_motion}|{res_key}|"
            + ",".join(f"{a['file_id']}:{a.get('duration_sec') or 0}" for a in preview_pool[:48])
        )
        preview_sig = hashlib.sha1(sig_str.encode("utf-8")).hexdigest()[:12]

        if st.button(
            f"▶ Render & Speel Preview — {len(preview_pool[:48])} clips (🎬 {sc_pv_v} · 📷 {sc_pv_i} · ~{est_sec:.1f}s)",
            key="btn_preview_this_scene",
            type="primary",
            disabled=(len(preview_pool) == 0),
            use_container_width=True,
        ):
            # Re-fetch straight from SQLite so the render always uses the latest saved sorter & mute state.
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
                pbar = st.progress(0.0, text="Preview exact op Scène-Sorteerder volgorde renderen...")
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

        prev_path = st.session_state.get("scene_preview_path")
        if prev_path and Path(prev_path).exists() and st.session_state.get("scene_preview_sig") == preview_sig:
            st.markdown(
                f"<div class='monitor-topbar'>"
                f"<span class='monitor-status-live'><span class='monitor-led-live'></span>LIVE READY · {escape(chosen_scope)}</span>"
                f"<span>{res_wh[0]}×{res_wh[1]} · {len(preview_pool[:48])} clips (🎬 {sc_pv_v} / 📷 {sc_pv_i}) · ~{est_sec:.1f}s</span>"
                f"</div>",
                unsafe_allow_html=True,
            )
            # Raw bytes -> browser can never show a cached older MP4.
            st.video(Path(prev_path).read_bytes(), format="video/mp4")
        else:
            has_stale = bool(prev_path and Path(prev_path).exists())
            status_lbl = (
                "WIJZIGING GEDETECTEERD — KLIK OP ▶ RENDER & SPEEL PREVIEW"
                if has_stale
                else "MONITOR STANDBY — KLAAR OM TE RENDEREN"
            )
            st.markdown(
                f"<div class='monitor-standby'>"
                f"<div class='monitor-standby-title'><span class='monitor-led-standby'></span> {status_lbl}</div>"
                f"<div class='monitor-standby-meta'>"
                f"Bereik: {escape(chosen_scope)} · 🎬 {sc_pv_v} video's · 📷 {sc_pv_i} stills · "
                f"🔇 {len(muted_fids)} gemute (geen lege gaten) · ~{est_sec:.1f}s @ {res_wh[0]}×{res_wh[1]}"
                f"</div>"
                f"</div>",
                unsafe_allow_html=True,
            )


def _render_tab_music(conn, all_assets: list[dict[str, Any]], tracks: list[dict[str, Any]]) -> dict[str, Any] | None:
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

        local_files = _discover_music_files()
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

    fig_music = _plot_music_dynamics(track)
    if fig_music is not None:
        st.plotly_chart(fig_music, use_container_width=True)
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
                format_func=lambda x: "✨ Vrij (Alchemist kiest)" if not x else x,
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


def _render_tab_export(all_assets: list[dict[str, Any]], track: dict[str, Any] | None) -> None:
    st.markdown(render_banner("DaVinci Resolve Studio & YouTube 4K Export", "Exporteer je complete multi-track tijdlijn frame-nauwkeurig naar DaVinci Resolve (Pro/Studio & Free) of render een directe 4K/HD master."), unsafe_allow_html=True)

    takes = st.session_state.get("takes") or {}
    if not takes or not track:
        st.info("Genereer eerst een montage in het tabblad **🌀 Alchemist Montage-Regisseur**.")
        return

    active_key = st.session_state.get("active_take_key", "A")
    timeline = takes[active_key]
    assets_by_id = {a["file_id"]: a for a in all_assets}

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

            proj_name = st.text_input("Naam van DaVinci Timeline / Export", value=st.session_state.get("project_name", "AI_Music_Video_01"))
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
                    start_sec=0.0,
                    end_sec=None,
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
            if st.button("⚡ Exporteer HyperFrames Project (HTML)", use_container_width=True):
                hf_clips: list[dict[str, Any]] = []
                for slot in timeline.get("slots") or []:
                    item = dict(slot)
                    fid = str(item.get("v1_file_id") or item.get("file_id") or "")
                    asset = assets_by_id.get(fid) or {}
                    if not item.get("v1_rel_path") and asset.get("rel_path"):
                        item["v1_rel_path"] = asset["rel_path"]
                    if not item.get("duration_sec"):
                        s_sec = float(item.get("start_sec") or 0.0)
                        e_sec = float(item.get("end_sec") or 0.0)
                        item["duration_sec"] = max(0.1, round(e_sec - s_sec, 4) if e_sec > s_sec else 2.0)
                    hf_clips.append(item)
                audio_src = (
                    Path(track["abs_path"])
                    if track.get("abs_path") and Path(track["abs_path"]).exists()
                    else None
                )
                res_hf = export_hyperframes_project(
                    hf_clips,
                    config.EXPORTS_DIR / f"{safe_name}_{active_key}_hyperframes",
                    vault_dir=config.VAULT_DIR,
                    project_name=proj_name,
                    width=int(fmt_info["width"]),
                    height=int(fmt_info["height"]),
                    fps=int(fmt_info["fps"]),
                    audio_src_path=audio_src,
                )
                st.session_state["last_hyperframes_dir"] = res_hf["out_dir"]
                st.success(f"HyperFrames HTML-project geëxporteerd naar: `{res_hf['index_html']}`")

            hf_dir = str(st.session_state.get("last_hyperframes_dir") or "").strip()
            if hf_dir and Path(hf_dir).exists():
                st.code(f'npx hyperframes preview "{hf_dir}"', language="bash")
                st.caption(f"Open `{Path(hf_dir) / 'index.html'}` in je browser of inspecteer frame-voor-frame met HyperFrames.")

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


def main() -> None:
    conn = db.get_conn()
    try:
        _init_session_state(conn)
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
