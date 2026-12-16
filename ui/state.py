"""Shared Streamlit session state, studio settings persistence, and UI constants/helpers."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import re
from typing import Any

import streamlit as st

import config
import db
from edit_engine import settings_from_preset
from hyperframes_bridge import default_effect_studio_config, normalize_effect_studio
from still_motion import STILL_MOTION_PROFILES

STUDIO_PAGES: list[tuple[str, str]] = [
    ("vault", "🎞️ Media Vault"),
    ("scene_studio", "🎭 Scène-Studio"),
    ("music", "🎵 Muziek"),
    ("director", "🌀 Regisseur"),
    ("export", "🎬 Render / Export"),
    ("renders", "🎬 Opgeslagen Renders"),
]
VALID_PAGE_KEYS = {k for k, _ in STUDIO_PAGES}

PREVIEW_RESOLUTIONS: dict[str, tuple[str, tuple[int, int]]] = {
    "640x360": ("640×360 — Snel", (640, 360)),
    "960x540": ("960×540 — Scherp", (960, 540)),
    "1280x720": ("1280×720 — HD", (1280, 720)),
}

TILE_SIZE_OPTIONS: tuple[str, ...] = ("small", "medium", "large")
TILE_SIZE_LABELS: dict[str, str] = {"small": "Klein", "medium": "Middel", "large": "Groot"}


def resolve_tile_size_metrics(raw_value: Any) -> tuple[str, int, str]:
    """Map tile size (or legacy board_tile_size / cols_per_row) to `(tile_size, cols_per_row, board_tile_size)`."""
    if isinstance(raw_value, bool):
        return ("medium", 3, "normal")
    if isinstance(raw_value, (int, float)):
        ival = int(raw_value)
        if ival >= 4:
            return ("small", 4, "compact")
        if ival <= 2:
            return ("large", 2, "large")
        return ("medium", 3, "normal")
    tok = str(raw_value or "").strip().lower()
    if tok in ("small", "compact", "klein", "4"):
        return ("small", 4, "compact")
    if tok in ("large", "groot", "2"):
        return ("large", 2, "large")
    if tok in ("medium", "normal", "normaal", "middel", "3"):
        return ("medium", 3, "normal")
    return ("medium", 3, "normal")


def safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "montage").strip())
    return cleaned.strip("_") or "montage"


def hex_badge(hex_col: str) -> str:
    col = hex_col if (hex_col and hex_col.startswith("#") and len(hex_col) == 7) else "#5b21b6"
    return f"<span class='color-dot' style='background:{col};' title='{col}'></span>"


def cleanup_old_previews(prefix: str, keep_filename: str) -> None:
    """Remove stale preview MP4 caches when order or mute state changes."""
    for p in config.CACHE_DIR.glob(f"{prefix}*.mp4"):
        if p.name != keep_filename:
            try:
                p.unlink()
            except OSError:
                pass


def collect_persistable_settings() -> dict[str, Any]:
    tile_sz, cols_per_row, board_tile_sz = resolve_tile_size_metrics(
        st.session_state.get("tile_size")
        or st.session_state.get("board_tile_size")
        or st.session_state.get("cols_per_row", 3)
    )
    dur_mode = str(st.session_state.get("total_video_duration_mode") or "follow_audio")
    if dur_mode not in ("follow_audio", "fixed_max"):
        dur_mode = "follow_audio"
    try:
        dur_max = max(10, min(600, int(st.session_state.get("total_video_max_sec", 60) or 60)))
    except (TypeError, ValueError):
        dur_max = 60
    return {
        "active_page": st.session_state.get("active_page", "vault"),
        "active_preset": st.session_state.get("active_preset", "alchemist_auto"),
        "settings_dict": copy.deepcopy(st.session_state.get("settings_dict") or settings_from_preset("alchemist_auto").to_dict()),
        "active_track_id": st.session_state.get("active_track_id"),
        "project_name": st.session_state.get("project_name", "AI_Music_Video_01"),
        "export_format_key": st.session_state.get("export_format_key", "yt_4k_24"),
        "tile_size": tile_sz,
        "cols_per_row": cols_per_row,
        "sort_option": st.session_state.get("sort_option", db.SORT_OPTIONS[0]),
        "active_scene_name": st.session_state.get("active_scene_name", ""),
        "preview_stills_pct": int(st.session_state.get("preview_stills_pct", 0)),
        "preview_max_stills": int(st.session_state.get("preview_max_stills", 0)),
        "preview_clip_sec": float(st.session_state.get("preview_clip_sec", 1.8)),
        "preview_still_sec": float(st.session_state.get("preview_still_sec", 1.8)),
        "preview_still_motion": st.session_state.get("preview_still_motion", "auto"),
        "preview_res_key": st.session_state.get("preview_res_key", "640x360"),
        "board_tile_size": board_tile_sz,
        "total_video_duration_mode": dur_mode,
        "total_video_max_sec": dur_max,
        "auto_sync_on_startup": bool(st.session_state.get("auto_sync_on_startup", False)),
        "effect_studio": copy.deepcopy(normalize_effect_studio(st.session_state.get("effect_studio"))),
        "tile_size_v2_default": True,
        "strobe_default_v2": True,
    }


def persist_now(conn) -> str:
    payload = collect_persistable_settings()
    stamp = db.save_studio_settings(conn, payload)
    st.session_state["persisted_settings_snapshot"] = copy.deepcopy(payload)
    st.session_state["last_saved_at"] = stamp
    return stamp


def has_unsaved_settings() -> bool:
    cur = collect_persistable_settings()
    snap = st.session_state.get("persisted_settings_snapshot")
    if snap is None:
        return False
    return json.dumps(cur, sort_keys=True) != json.dumps(snap, sort_keys=True)


def init_session_state(conn=None) -> None:
    defaults: dict[str, Any] = {
        "active_page": "vault",
        "active_track_id": None,
        "active_preset": "alchemist_auto",
        "settings_dict": settings_from_preset("alchemist_auto").to_dict(),
        "takes": {},
        "active_take_key": "A",
        "locked_slots": {},
        "preview_video_path": None,
        "preview_video_sig": "",
        "dir_audio_track_id": "",
        "dir_audio_start_sec": 0.0,
        "dir_audio_end_sec": 0.0,
        "_last_dir_preview_scope": "",
        "_last_chart_sel_sig": "",
        "_dir_autoplay_audio": False,
        "storyboard_preview_path": None,
        "scene_preview_path": None,
        "scene_preview_sig": "",
        "master_mp4_path": None,
        "last_fcpxml_path": None,
        "last_mlt_path": None,
        "last_mlt_proxy_mp4": None,
        "last_mlt_1080p_mp4": None,
        "last_mlt_import_summary": "",
        "selected_render_target": None,
        "timeline_state": None,
        "last_hyperframes_dir": str(config.HYPERFRAMES_STUDIO_DIR.expanduser().resolve()),
        "last_hyperframes_url": "",
        "last_hyperframes_port": None,
        "effect_studio": default_effect_studio_config(),
        "project_name": "AI_Music_Video_01",
        "export_format_key": "yt_4k_24",
        "tile_size": "medium",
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
        "board_tile_size": "normal",
        "total_video_duration_mode": "follow_audio",
        "total_video_max_sec": 60,
        "auto_sync_on_startup": False,
        "_auto_sync_done": False,
        "_scan_feedback": None,
        "_cloud_sync_feedback": None,
        "tile_size_v2_default": True,
        "strobe_default_v2": True,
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
                "tile_size",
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
                "total_video_duration_mode",
                "total_video_max_sec",
                "auto_sync_on_startup",
                "last_saved_at",
            ):
                if k in saved and saved[k] is not None:
                    st.session_state[k] = saved[k]
            if st.session_state.get("active_page") not in VALID_PAGE_KEYS:
                st.session_state["active_page"] = "vault"
            raw_tile = saved.get("tile_size")
            if raw_tile is None:
                raw_tile = saved.get("board_tile_size") or saved.get("cols_per_row") or "medium"
            t_sz, c_row, b_sz = resolve_tile_size_metrics(raw_tile)
            st.session_state["tile_size"] = t_sz
            st.session_state["cols_per_row"] = c_row
            st.session_state["board_tile_size"] = b_sz
            if st.session_state.get("total_video_duration_mode") not in ("follow_audio", "fixed_max"):
                st.session_state["total_video_duration_mode"] = "follow_audio"
            try:
                st.session_state["total_video_max_sec"] = max(
                    10, min(600, int(st.session_state.get("total_video_max_sec", 60) or 60))
                )
            except (TypeError, ValueError):
                st.session_state["total_video_max_sec"] = 60
            if st.session_state.get("preview_res_key") not in PREVIEW_RESOLUTIONS:
                st.session_state["preview_res_key"] = "640x360"
            if st.session_state.get("preview_still_motion") != "auto" and st.session_state.get("preview_still_motion") not in STILL_MOTION_PROFILES:
                st.session_state["preview_still_motion"] = "auto"
            if isinstance(saved.get("effect_studio"), dict):
                st.session_state["effect_studio"] = normalize_effect_studio(saved["effect_studio"])
            if isinstance(saved.get("settings_dict"), dict):
                merged = settings_from_preset(st.session_state.get("active_preset", "alchemist_auto")).to_dict()
                merged.update(saved["settings_dict"])
                if not saved.get("strobe_default_v2"):
                    # One-time upgrade: enable project-still Strobe Flashes by default.
                    merged["enable_v3_flashes"] = True
                st.session_state["settings_dict"] = merged
        st.session_state["persisted_settings_snapshot"] = collect_persistable_settings()
        st.session_state["_hydrated"] = True

    default_hf_dir = config.HYPERFRAMES_STUDIO_DIR.expanduser().resolve()
    catalog_dir = config.CATALOG_DIR.resolve()
    vault_dir = config.VAULT_DIR.resolve()
    raw_hf_dir = str(st.session_state.get("last_hyperframes_dir") or "").strip()
    bad_hf_dir = not raw_hf_dir
    if raw_hf_dir:
        try:
            resolved_hf = Path(raw_hf_dir).expanduser().resolve()
            if (
                resolved_hf in {catalog_dir, vault_dir}
                or resolved_hf.name == "_catalog"
                or catalog_dir in resolved_hf.parents
                or resolved_hf in catalog_dir.parents
            ):
                bad_hf_dir = True
        except OSError:
            bad_hf_dir = True
    if bad_hf_dir:
        st.session_state["last_hyperframes_dir"] = str(default_hf_dir)
        prev_url = str(st.session_state.get("last_hyperframes_url") or "")
        if f"#project/{catalog_dir.name}" in prev_url or f"#project/{vault_dir.name}" in prev_url:
            st.session_state["last_hyperframes_url"] = ""
            st.session_state["last_hyperframes_port"] = None
