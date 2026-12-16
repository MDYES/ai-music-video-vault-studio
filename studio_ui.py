"""AI Video Vault — Regisseur Montage Studio (Storyboard + Dynamic Music Edit + DaVinci Resolve 4K)."""
from __future__ import annotations

import streamlit as st

import cloud_sync
import config
import db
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
from ui.tab_director import (
    ensure_pool_analyzed as _ensure_pool_analyzed,
    plot_nle_timeline as _plot_nle_timeline,
    render_tab_director as _render_tab_director,
)
from ui.tab_export import render_tab_export as _render_tab_export
from ui.tab_music import (
    discover_music_files as _discover_music_files,
    plot_music_dynamics as _plot_music_dynamics,
    render_tab_music as _render_tab_music,
    sync_local_music_files as _sync_local_music_files,
)
from ui.tab_renders import render_tab_renders as _render_tab_renders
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
from ui.theme import apply_studio_theme, render_hardware_status_bar
from ui_theme import inject_theme

st.set_page_config(
    page_title="AI Video Vault — Regisseur Montage Studio",
    page_icon="🌀",
    layout="wide",
)
inject_theme(st)
apply_studio_theme(st)
config.ensure_dirs()


@st.cache_data(show_spinner=False, ttl=30)
def _fetch_assets_cached(db_path_str: str, db_ver: int) -> list[dict]:
    """Cache media_assets query per (db_path, mutation_version) for instant UI reruns."""
    _ = db_ver
    c = db.get_conn(db_path_str)
    try:
        return db.fetch_assets(c)
    finally:
        c.close()


@st.cache_data(show_spinner=False, ttl=30)
def _list_scenes_cached(db_path_str: str, db_ver: int) -> list[dict]:
    """Cache ordered scenes list per (db_path, mutation_version) for instant UI reruns."""
    _ = db_ver
    c = db.get_conn(db_path_str)
    try:
        return db.list_scenes(c)
    finally:
        c.close()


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
        db_key = str(db.resolve_db_path())
        db_ver = db.get_db_version()
        all_assets = _fetch_assets_cached(db_key, db_ver)
        scenes = _list_scenes_cached(db_key, db_ver)
        tracks = _sync_local_music_files(conn)

        active_track = None
        if tracks:
            tid = st.session_state.get("active_track_id") or tracks[0]["track_id"]
            active_track = next((t for t in tracks if t["track_id"] == tid), tracks[0])

        active_takes = st.session_state.get("takes") or {}
        active_tk_key = str(st.session_state.get("active_take_key") or "") if isinstance(active_takes, dict) and active_takes else ""
        st.markdown(
            render_hardware_status_bar(
                str(st.session_state.get("project_name") or "AI_Music_Video_01"),
                active_track,
                all_assets,
                active_take_key=active_tk_key,
            ),
            unsafe_allow_html=True,
        )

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

        if active_page == "vault":
            _render_tab_storyboard(conn, filtered, all_assets, scenes, sort_option, cols_per_row)
        elif active_page == "scene_studio":
            _render_tab_scene_studio(conn, all_assets, scenes, cols_per_row)
        elif active_page == "music":
            active_track = _render_tab_music(conn, all_assets, tracks) or active_track
        elif active_page == "director":
            _render_tab_director(conn, filtered, all_assets, active_track, scenes=scenes)
        elif active_page == "renders":
            _render_tab_renders(conn, all_assets, scenes=scenes)
        else:
            _render_tab_export(all_assets, active_track, conn=conn, filtered=filtered, scenes=scenes)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
